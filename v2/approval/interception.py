"""拦截词表 —— 「这活要不要先问一句」的**唯一判定入口**。

真源：`vendor/autoloop-contract/rules.ts` 的 `ASK_FIRST`
（七类中文项，**原样保留**；`rules.ts` 里它是 `rules.askFirst` 的缺省值）。

**这个模块是拦截判定的唯一入口** —— 后续 chain / worker 只调 `needs_ask`，
不许在别处自己抄一份词表或自己写 `if "删数据" in text`。
（抄第二份 = 词表一改就漏改，是这类系统最常见的静默失灵。）

**判定规则**（简单到能一句话说清）：

* **子串匹配**：`"要花钱了吗"` 命中 `"花钱"`。
* **大小写不敏感**：`"Deploy"` 与 `"deploy"` 等价（对中文无影响，
  但 `extra` 里可能有英文词）。
* **空 / 全空白 ⇒ 不命中**（`None`）—— 没有动作文本就没什么可拦的。
* **返回的是词表里那个词的原样写法**（不是文本里的大小写形态）——
  调用方拿到的永远是**规范词**，可以直接拿去比较或写进卡片。

词表**不因为 `extra` 而变**：`extra` 是**追加**（调用方自己的补充词），
模块常量 `ASK_FIRST` 永远不被改。
"""

from __future__ import annotations

from typing import Iterable

# 词表的**唯一真源**在 domain.rules（那里照搬 autoloop `rules.ts` 的 `ASK_FIRST`）。
# 这里再 import 一遍而不是重抄，是为了让「词表只有一份」这条纪律成立。
from ..domain.rules import ASK_FIRST

__all__ = ["ASK_FIRST", "needs_ask"]


def needs_ask(action_text: str, *, extra: Iterable[str] = ()) -> str | None:
    """这段动作文本**要不要先问一句**？要 ⇒ 返回命中的词，不要 ⇒ `None`。

    参数：

    * `action_text`：动作/请求的文本。空串或全空白 ⇒ 直接 `None`。
    * `extra`：**追加**词表（可选）。只影响本次调用，**不动**模块常量。

    返回：

    * 命中的词（词表里的原样写法），或 `None`。

    词表顺序：先 `ASK_FIRST`（七类中文项，按 `rules.ts` 的顺序），
    再 `extra`（按调用方给的顺序）—— **先到先得**，
    命中第一个就返回（同一段文本命中多个词时，返回最靠前的那个）。

    异常：

    * `TypeError`：`action_text` 不是 str，或 `extra` 里有非 str 的元素。
    * `ValueError`：`extra` 里有空串 / 全空白的词 —— 空词会匹配**一切**，
      与其让它悄悄放行，不如当场报错。
    """
    if not isinstance(action_text, str):
        raise TypeError(
            f"action_text 必须是 str，实际是 {type(action_text).__name__}"
        )

    # 空动作 ⇒ 没什么可拦的（不是"拦下来问一句"，而是"没活干"）。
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
    for word in (*ASK_FIRST, *extra_words):
        if word.casefold() in lowered:
            # 返回**词表里的原样写法**，不是文本里的大小写形态。
            return word
    return None
