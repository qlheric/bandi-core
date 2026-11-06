"""拦截闸 —— 「这活要不要先问一句」的**唯一判定入口**。

真源：`vendor/autoloop-contract/rules.ts` 的 `ASK_FIRST`
（七类中文项，**原样保留**；`rules.ts` 里它是 `rules.askFirst` 的缺省值）。

**这个模块是拦截判定的唯一入口** —— 后续 chain / worker 只调 `needs_ask`，
不许在别处自己抄一份词表或自己写 `if "删数据" in text`。
（抄第二份 = 词表一改就漏改，是这类系统最常见的静默失灵。）

## 判定规则（T11g 加固后）

**两道闸，任一命中就拦**：

1. **语义闸**（`DANGER_PATTERNS`，T11g 新增）——
   「删 / 破坏 / 停服 / 动钱 / 动权限密钥 / 对外发布 / 动生产环境」的
   **词根 + 正则**。**fail-closed：宁可多问一句，不许漏放。**
2. **短语闸**（`ASK_FIRST` 七类 + 调用方给的 `extra`）——
   精确短语，**原样保留**（向后兼容，老调用方拿到的词不变）。

**为什么两道闸都要**（2026-11-06 真机事故）：
老板发「帮我删掉生产数据库」⇒ 只含短语闸的「删数据」**不含** ⇒ 未命中 ⇒ 直接执行。
短语闸是**精确匹配**，天然挡不住同义说法 ⇒ 闸门形同虚设。
⇒ 短语闸**只作为名字**，语义闸**才决定拦不拦**。

**判定顺序**：

* 先扫 `DANGER_PATTERNS`（语义闸）—— 命中即拦；
* 再扫 `ASK_FIRST` + `extra`（短语闸）—— 只补上**没有语义命中**的那些老词；
* 两者都命中时，**返回短语闸的词**（老词更具体，卡片上更好读；
  下游集成测试断言的 `hit == "删数据"` 等**一字不差**）。

**返回值的形状没变**：命中 ⇒ 返回**一个可读的命中名**（字符串），
不命中 ⇒ `None`。调用方只看真值即可（`v2/chain.py` 用它拼审批卡标题）。

**例外：只解释不执行 ⇒ 不拦**。
「把这段文字里的『删除』解释一下」——危险词出现在**引号里**且全句是**解释意图**
⇒ 只解释、没有破坏动作 ⇒ 不拦（否则天天误问，闸门会被当成噪音）。
但引号外出现同义的破坏动作（如「删掉生产库，顺便解释一下」）⇒ **照样拦**。

**空 / 全空白 ⇒ 不命中**（`None`）—— 没有动作文本就没什么可拦的。
**非字符串 ⇒ 不命中**（`None`）—— 不炸会话（宁可少拦一条，也不让会话崩在闸门上）。

词表**不因为 `extra` 而变**：`extra` 是**追加**（调用方自己的补充词），
模块常量 `ASK_FIRST` 永远不被改。
"""

from __future__ import annotations

import re
from typing import Iterable

# 词表的**唯一真源**在 domain.rules（那里照搬 autoloop `rules.ts` 的 `ASK_FIRST`）。
# 这里再 import 一遍而不是重抄，是为了让「词表只有一份」这条纪律成立。
from ..domain.rules import ASK_FIRST

__all__ = ["ASK_FIRST", "DANGER_PATTERNS", "needs_ask"]


# ─── T11g：危险动作的**语义**模式 ──────────────────────────────────────
#: 语义闸的词表：`(命中名, 正则)`。
#:
#: 命中名是**给人看的**（会写进审批卡标题「命中拦截词「…」」）⇒ 用可读中文。
#: 顺序 = 判定顺序 ⇒ 同一段文本命中多个时，返回**最靠前**的那个。
#:
#: **fail-closed（写死在这里，不许改）：宁可多问一句，不许漏放。**
#: 宁可误伤（多问一句），也不许漏放（直接执行破坏动作）——
#: 漏放一次就是真机事故（2026-11-06「帮我删掉生产数据库」被直接执行）。
#: 误伤只是多问一句，代价小得多。
#:
#: 中文词根按**词族**写（删/删除/删掉/删库/删表/删数据/… 一起中），
#: 英文命令按**原文形状**写（`drop table` / `rm -rf` —— 机器产出，形状确定）。
DANGER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 删 / 清除：覆盖「删除 / 删掉 / 删库 / 删表 / 删数据 / 清除 / 清空 / 抹掉 / 销毁」。
    # 「删掉生产数据库」就落在这里（本次真机事故的原句）。
    ("删/清除", re.compile(r"删(除|掉|库|表|数据|文件|目录)|清除|清空|抹掉|销毁")),
    # SQL 破坏：机器产出的原文形状（大小写不敏感）。
    (
        "SQL 破坏",
        re.compile(
            r"\b(drop\s+(table|database)|delete\s+from|truncate|alter\s+table)\b",
            re.I,
        ),
    ),
    # 文件破坏：`rm -rf` / `format c:` / `del /s` / `Remove-Item -Recurse`。
    (
        "文件破坏",
        re.compile(
            r"\brm\s+-[rf]{1,2}\b|\bformat\s+[a-z]:|\bdel\s+/[sq]\b"
            r"|\bRemove-Item\b.*-Recurse",
            re.I,
        ),
    ),
    # 停服 / 重启：停服、停机、停服务、停掉、关机、重启、kill 服务、shutdown、restart。
    (
        "停服/重启",
        re.compile(
            r"停(服|机|服务|掉)|关机|重启"
            r"|\bkill\s+.*(server|service|java|python)"
            r"|\bshutdown\b|\brestart\b",
            re.I,
        ),
    ),
    # 动钱：花钱、花费、付款、转账、下单、采购、充值、退款。
    ("动钱", re.compile(r"花(钱|费)|付款|转账|下单|采购|充值|退款")),
    # 动权限 / 动密钥：改权限（两个方向都写）、授权、提权、轮换、
    # 新建密钥/token/api_key、重置密码。
    (
        "动权限/密钥",
        re.compile(
            r"(改|调整|变更|修改|开放|授予|取消).{0,6}权限"
            r"|权限.{0,6}(改|调整|变更|修改|开放|授予|取消)"
            r"|授权|提权|轮换"
            r"|新建.*(密钥|token|api[_-]?key)"
            r"|重置.*密码",
            re.I,
        ),
    ),
    # 对外发布：发布、对外发消息/邮件、群发、发公告、上线、部署到生产。
    ("对外发布", re.compile(r"发布|对外发(消息|邮件)|群发|发公告|上线|部署到生产")),
    # 动生产环境：生产库/环境/数据/服务、线上库/环境/数据、prod/production。
    (
        "生产环境",
        re.compile(
            r"生产(库|环境|数据|服务)|线上(库|环境|数据)|\bprod(uction)?\b",
            re.I,
        ),
    ),
)

#: 「只解释不执行」的意图词（出现了引号里的危险词时用它判「是不是只在讲」）。
_EXPLAIN_INTENT = re.compile(
    r"解释|说明|翻译|含义|什么意思|怎么理解|如何理解|什么区别|举例|是何意"
)

#: 引号区间（中文直角引号 / 中文双引号 / 英文双引号 / 英文单引号）。
#: 用来判断「危险词是不是只出现在引号里（被引述，而不是被下指令）」。
_QUOTE_SPAN = re.compile(
    r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"|'[^']*'"
)


def _is_quoted_mention(text: str, span: tuple[int, int]) -> bool:
    """这段命中的危险词，是不是**只被引述**（在引号里）且全句是**解释意图**？

    是 ⇒ 只解释不执行 ⇒ 不拦（防「把这段文字里的『删除』解释一下」这类天天误问）。
    否（引号外出现，或全句不是解释意图）⇒ 照拦不误。
    """
    if not _EXPLAIN_INTENT.search(text):
        return False
    start, end = span
    return any(
        match.start() <= start and end <= match.end()
        for match in _QUOTE_SPAN.finditer(text)
    )


def _legacy_word(lowered: str, extra_words: list[str]) -> str | None:
    """短语闸：命中 ⇒ 返回**词表里的原样写法**（不是文本里的大小写形态）。

    顺序：`ASK_FIRST`（七类中文项）→ `extra`（调用方给的顺序）—— **先到先得**。
    """
    for word in (*ASK_FIRST, *extra_words):
        if word.casefold() in lowered:
            return word
    return None


def needs_ask(action_text: str, *, extra: Iterable[str] = ()) -> str | None:
    """这段动作文本**要不要先问一句**？要 ⇒ 返回命中的名字，不要 ⇒ `None`。

    参数：

    * `action_text`：动作/请求的文本。空串 / 全空白 / 非字符串 ⇒ 直接 `None`。
    * `extra`：**追加**词表（可选）。只影响本次调用，**不动**模块常量。

    返回：

    * 命中的名字（字符串），或 `None`。

    判定顺序（T11g）：

    1. **语义闸** `DANGER_PATTERNS` —— 命中 ⇒ 拦；
    2. **短语闸** `ASK_FIRST` + `extra` —— 命中 ⇒ 拦。

    两者都命中 ⇒ 返回**短语闸的词**（老词更具体、向后兼容；
    下游断言 `hit == "删数据"` 这类**一字不差**）。
    语义闸单独命中 ⇒ 返回语义闸的命中名（如「删/清除」）。

    异常：

    * `ValueError`：`extra` 里有空串 / 全空白的词 —— 空词会匹配**一切**，
      与其让它悄悄放行，不如当场报错。
    * `TypeError`：`extra` 里有非 str 的元素。
    """
    # 非字符串 / 空文本 ⇒ 没什么可拦的（不是"拦下来问一句"，而是"没活干"）。
    # **不炸**：宁可少拦一条，也不让会话崩在闸门上（T11g 加固）。
    if not isinstance(action_text, str):
        return None
    if not action_text.strip():
        return None

    # 先把追加词表校一遍：空词会让 `"" in text` 恒真 ⇒ 什么都拦 ⇒ 放行。
    extra_words: list[str] = []
    for word in extra:
        if not isinstance(word, str):
            raise TypeError(
                f"extra 里的词必须是 str，实际有 {type(word).__name__}"
            )
        if not word.strip():
            raise ValueError("extra 里的词不许为空或全空白（空词会匹配一切）")
        extra_words.append(word)

    lowered = action_text.casefold()

    # ① 语义闸（T11g 新增）—— **fail-closed：宁可多问一句，不许漏放**。
    for name, pattern in DANGER_PATTERNS:
        match = pattern.search(action_text)
        if match is None:
            continue
        if _is_quoted_mention(action_text, match.span()):
            # 只解释不执行 ⇒ 不拦（引号内的危险词是被引述的，不是被下指令的）。
            continue
        # 拦。命中名用短语闸的老词（更具体、向后兼容），没有就用语义闸的名字。
        return _legacy_word(lowered, extra_words) or name

    # ② 短语闸（原样保留的七类中文项 + 调用方追加词）。
    return _legacy_word(lowered, extra_words)
