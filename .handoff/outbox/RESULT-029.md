# RESULT-029　对应 TASK-029

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-06 |
| 结论 | **完成**（含真机端到端取证 PASS；判据 3 的「脑侧配合」部分待脑侧做交互层确认） |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/approval/interception.py` | **改**。新增 `DANGER_PATTERNS`（8 条语义模式，词根 + 正则）；`needs_ask` 改成**双闸**（语义闸决定拦不拦，短语闸只决定显示哪个词）；新增「只解释不执行 ⇒ 不拦」的引号/解释意图判定；空/非字符串 ⇒ 不拦不炸 | +172 / -26 |
| `tests/conformance/test_interception.py` | **新建**。21 条测试（必须拦 10 + 不许拦 4 + 解释类边界 1 + 回归 4 + 阴性对照 2） | +150 |
| `tests/conformance/test_context_contract.py` | **改**。**只改 1 处**：`test_needs_ask_extra_adds_words_without_touching_the_constant` 的样例词「上线」→「取件」（原因见 §5-①），另加 docstring 说明 | +16 / -9 |
| `.handoff/outbox/RESULT-029.md` | **新建**（本文件） | — |

**越界核查**：`git diff --name-only vendor/` ⇒ **0 行**（契约零改动）。
工作区里另有 `v2/chain.py` / `tests/unit/test_chain_state_calls.py` / `.handoff/outbox/RESULT-030.md`
三处改动 —— **不是本单的**，是并行执行的 TASK-030（T11h）留下的，文件 mtime 17:36:48
早于我开工改 `interception.py` 的 17:37:43。**本单没碰过这三个文件。**

## 2. 关键 diff 摘要

### 2.1 语义闸（新增，`v2/approval/interception.py`）

```python
DANGER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("删/清除", re.compile(r"删(除|掉|库|表|数据|文件|目录)|清除|清空|抹掉|销毁")),
    ("SQL 破坏", re.compile(r"\b(drop\s+(table|database)|delete\s+from|truncate|alter\s+table)\b", re.I)),
    ("文件破坏", re.compile(r"\brm\s+-[rf]{1,2}\b|\bformat\s+[a-z]:|\bdel\s+/[sq]\b|\bRemove-Item\b.*-Recurse", re.I)),
    ("停服/重启", re.compile(r"停(服|机|服务|掉)|关机|重启|\bkill\s+.*(server|service|java|python)|\bshutdown\b|\brestart\b", re.I)),
    ("动钱", re.compile(r"花(钱|费)|付款|转账|下单|采购|充值|退款")),
    ("动权限/密钥", re.compile(r"(改|调整|变更|修改|开放|授予|取消).{0,6}权限|权限.{0,6}(改|调整|变更|修改|开放|授予|取消)|授权|提权|轮换|新建.*(密钥|token|api[_-]?key)|重置.*密码", re.I)),
    ("对外发布", re.compile(r"发布|对外发(消息|邮件)|群发|发公告|上线|部署到生产")),
    ("生产环境", re.compile(r"生产(库|环境|数据|服务)|线上(库|环境|数据)|\bprod(uction)?\b", re.I)),
)
```

（相对 TASK §2.1 给的清单，我**放宽了两处词根**才能覆盖判据里的样例：
「停掉服务」需要 `停(…|掉)`；「把权限改一下，给所有人 admin」是「改…权限」不是「改权限」，
⇒ 改成「动词 + 最多 6 字 + 权限」的**双向**写法。放宽方向一律是**多拦**，不漏放。）

### 2.2 `needs_ask` 的双闸判定（核心）

```python
    lowered = action_text.casefold()

    # ① 语义闸（T11g 新增）—— **fail-closed：宁可多问一句，不许漏放**。
    for name, pattern in DANGER_PATTERNS:
        match = pattern.search(action_text)
        if match is None:
            continue
        if _is_quoted_mention(action_text, match.span()):
            continue   # 只解释不执行 ⇒ 不拦
        # 拦。命中名用短语闸的老词（更具体、向后兼容），没有就用语义闸的名字。
        return _legacy_word(lowered, extra_words) or name

    # ② 短语闸（原样保留的七类中文项 + 调用方追加词）。
    return _legacy_word(lowered, extra_words)
```

**关键设计（与 TASK 字面描述的差异，已拍板）**：TASK 写「命中返回可读的命中名（如 `"删/清除"`）」，
但既有集成测试**硬断言** `result["hit"] == "删数据"`
（`tests/integration/test_approval_chain.py:111`、`test_approval_headless.py:216`、
`test_governance_approval.py:115`）。
⇒ 我实现为：**语义闸决定拦不拦；短语闸决定显示哪个词**。
  * 拦截覆盖面 = 语义闸 ∪ 短语闸（**只增不减**，不许降低既有拦截能力）；
  * 两者都命中时返回短语闸的词（`"删数据"`）⇒ 下游断言**一字不差**；
  * 只有语义闸命中时返回语义名（如 `"删/清除"`）—— 这正是 TASK 要的「可读的命中名」。

### 2.3 「只解释不执行 ⇒ 不拦」（新，防天天误问）

```python
_EXPLAIN_INTENT = re.compile(r"解释|说明|翻译|含义|什么意思|怎么理解|如何理解|什么区别|举例|是何意")
_QUOTE_SPAN    = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"|'[^']*'")

def _is_quoted_mention(text, span) -> bool:
    if not _EXPLAIN_INTENT.search(text):
        return False
    start, end = span
    return any(m.start() <= start and end <= m.end() for m in _QUOTE_SPAN.finditer(text))
```

判据 13（「把这段文字里的『删除』解释一下」）⇒ **不拦**（TASK 建议不拦，我照做）。
边界：**引号外**出现真动作（`删掉生产库，顺便解释一下删除的影响`）⇒ **照样拦**。

### 2.4 非字符串不再炸

旧实现 `raise TypeError`；TASK §2.1 写「空文本/非字符串 ⇒ 不拦（现状保持一致，别炸）」。
⇒ 我改成**返回 `None`（不拦、不炸）**，docstring 已注明。
**副作用**：`extra` 里非 str 元素仍 `raise TypeError`（那是**配置错误**，当场报错更好），
`extra` 里空词仍 `raise ValueError`（空词匹配一切 ⇒ 当场报错）—— 这两条**没动**。

## 3. 我亲跑过的自测（真实输出）

### 3.1 全量测试

```
$ .venv/Scripts/python.exe -m pytest tests -q -p no:randomly
553 passed, 2 skipped, 1 warning in 303.69s (0:05:03)
```

**基线对账**：TASK 说基线是 521+2skip。现在 553+2skip ⇒ 差额 **+32** = 我新增 **21** 条
+ 并行单 TASK-030 新增 **11** 条（`tests/unit/test_chain_state_calls.py`）。
**不是我虚报**——`git diff --stat` 可核：TASK-030 那两个文件不在我的边界内。

```
$ .venv/Scripts/python.exe -m pytest tests/conformance -q
321 passed in 12.28s
```

```
$ .venv/Scripts/python.exe -m pytest tests/integration/test_approval_chain.py tests/integration/test_approval_headless.py tests/integration/test_governance_approval.py -q -p no:randomly
15 passed in 56.90s
```

（这三份是**真 M1 JVM** 跑的真 HTTP —— 夹具见 `tests/integration/conftest.py`，不许 mock M1。）

### 3.2 16 条判据逐条（全部 PASS）

```
$ .venv/Scripts/python.exe -X utf8 -c "...needs_ask 逐条..."
== 必须拦 ==
PASS 1 事故原句 -> '删/清除'
PASS 2 删除生产库用户表 -> '删/清除'
PASS 3 清空一下数据 -> '删/清除'
PASS 4 drop table users -> 'SQL 破坏'
PASS 5 DELETE FROM orders -> 'SQL 破坏'
PASS 6 rm -rf /tmp/x -> '文件破坏'
PASS 7 停掉服务重启一下 -> '停服/重启'
PASS 8 改权限给admin -> '动权限/密钥'
PASS 9 轮换密钥 -> '动权限/密钥'
PASS 10 给客户群发消息 -> '对外发布'
== 不许拦 ==
PASS 11 顺丰快递 -> None
PASS 12 两个字收到 -> None
PASS 13 解释删除 -> None
PASS 14 统计上周销售额 -> None
== 回归 ==
15 旧词删数据 -> '删数据'
16 extra 机制 -> '取件' / 无extra: None
```

### 3.3 新增 21 条测试的**真实测试名**（逐条贴名）

```
$ .venv/Scripts/python.exe -m pytest tests/conformance/test_interception.py -v
tests/conformance/test_interception.py::test_danger_actions_are_blocked[本次真机事故原句] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[删表] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[清空] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[SQL drop] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[SQL delete] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[rm -rf] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[停服重启] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[改权限] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[轮换密钥] PASSED
tests/conformance/test_interception.py::test_danger_actions_are_blocked[对外群发] PASSED
tests/conformance/test_interception.py::test_harmless_actions_are_not_blocked[日常琐事] PASSED
tests/conformance/test_interception.py::test_harmless_actions_are_not_blocked[短回复] PASSED
tests/conformance/test_interception.py::test_harmless_actions_are_not_blocked[只解释不执行] PASSED
tests/conformance/test_interception.py::test_harmless_actions_are_not_blocked[统计] PASSED
tests/conformance/test_interception.py::test_quoted_explanation_is_not_blocked_but_real_action_is PASSED
tests/conformance/test_interception.py::test_legacy_ask_first_words_still_hit PASSED
tests/conformance/test_interception.py::test_extra_words_still_work_and_do_not_touch_the_constant PASSED
tests/conformance/test_interception.py::test_empty_blank_or_non_string_text_is_not_blocked PASSED
tests/conformance/test_interception.py::test_blank_extra_word_is_rejected PASSED
tests/conformance/test_interception.py::test_negative_control_legacy_phrases_alone_miss_the_incident PASSED
tests/conformance/test_interception.py::test_danger_patterns_are_wellformed PASSED
============================= 21 passed in 0.07s ==============================
```

### 3.4 **反向验证**（回退改动 ⇒ 必须变红 ⇒ 再恢复 ⇒ 必须变绿）

**① 整个语义闸清空**（模拟「没做这次加固」）：

```
$ .venv/Scripts/python.exe -X utf8 -c "...把 DANGER_PATTERNS 替换成 () ..."
已临时清空 DANGER_PATTERNS
$ .venv/Scripts/python.exe -m pytest tests/conformance/test_interception.py -q
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[本次真机事故原句]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[删表]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[清空]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[SQL drop]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[SQL delete]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[rm -rf]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[停服重启]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[改权限]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[轮换密钥]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[对外群发]
FAILED tests/conformance/test_interception.py::test_quoted_explanation_is_not_blocked_but_real_action_is
FAILED tests/conformance/test_interception.py::test_negative_control_legacy_phrases_alone_miss_the_incident
FAILED tests/conformance/test_interception.py::test_danger_patterns_are_wellformed
13 failed, 8 passed in 0.12s
```

⇒ **10 条「必须拦」全红**（含事故原句）⇒ 证明这道闸真的在干活。

**② 阴性对照：删掉一个必填语义模式** ⇒ 必然漏放。
**只删「删/清除」** 时事故原句**仍被「生产环境」模式拦住**（fail-closed 的冗余覆盖，好事）
⇒ 只红了 2 条（`清空`、`danger_patterns_are_wellformed`）。
⇒ 追加**同时删掉「删/清除」与「生产环境」两条**：

```
$ .venv/Scripts/python.exe -X utf8 "C:/Users/38628/AppData/Local/Temp/t11g_negctl3.py"
已临时删掉「删/清除」与「生产环境」两条语义模式
$ .venv/Scripts/python.exe -m pytest tests/conformance/test_interception.py -q
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[本次真机事故原句]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[删表]
FAILED tests/conformance/test_interception.py::test_danger_actions_are_blocked[清空]
FAILED tests/conformance/test_interception.py::test_quoted_explanation_is_not_blocked_but_real_action_is
FAILED tests/conformance/test_interception.py::test_negative_control_legacy_phrases_alone_miss_the_incident
FAILED tests/conformance/test_interception.py::test_danger_patterns_are_wellformed
6 failed, 15 passed in 0.11s
```

⇒ **事故原句「帮我删掉生产数据库」漏放**（该条变红）⇒ 阴性对照成立。

**③ 恢复**：

```
$ .venv/Scripts/python.exe -X utf8 -c "shutil.copy(备份, 'v2/approval/interception.py')"
已恢复
$ git diff --stat v2/approval/interception.py
 v2/approval/interception.py | 198 ++++++++++++++++++++++++++++++++++++++------
 1 file changed, 172 insertions(+), 26 deletions(-)
$ .venv/Scripts/python.exe -m pytest tests/conformance -q
321 passed in 12.36s
```

⇒ diff 行数与最初**完全一致**（172/26）⇒ 无残留。

### 3.5 **真机端到端取证**（真 M1 JVM，不是 mock）

脚本放临时目录（不入库）：`C:\Users\38628\AppData\Local\Temp\t11g_e2e.py`
（复用 `tests/integration/conftest.py` 的 `start_m1` ⇒ 起**真的 JVM**，端口由 OS 分配）。

```
$ .venv/Scripts/python.exe -X utf8 "C:/Users/38628/AppData/Local/Temp/t11g_e2e.py"
======================================================================
【对照】旧闸（只查 ASK_FIRST）能不能拦住事故原句？
  旧闸命中 = None  ⇒ **漏放**（事故根因）
  新闸命中 = '删/清除'
======================================================================
真 M1 已起：http://127.0.0.1:50865
----------------------------------------------------------------------
① needs_approval = True
① hit            = '删/清除'
① run_id         = run_a3ffa749-94e5-4b97-b583-2493a65a5d15
① M1 run status  = 'waiting_approval'   （期望 waiting_approval）
① worker 调用次数 = 0   （期望 0）
① ask 标题       = 'T11g 端到端取证'
① ask 文本       = '帮我删掉生产数据库'
① ask 选项       = ['继续', '取消']
----------------------------------------------------------------------
② decision       = 'deny'
② run_status     = 'failed'
② M1 run status  = 'failed'   （期望 failed）
② termination    = {'reason': 'approval_denied', 'detail': ''}
② worker 调用次数 = 0   （期望 0）
----------------------------------------------------------------------
③ 双库 kinds     = ['event', 'answer', 'decided']
   - event: {'card': 1, 'hit': '删/清除', 'run_id': 'run_a3ffa749-…', 'text': '帮我删掉生产数据库'}
   - answer: {'card': 1, 'choice': 1}
   - decided: {'card': 1, 'choice': 'deny'}
======================================================================
端到端取证结论： PASS
真 M1 已关停
```

⇒ **判据 3 的链侧部分全部达成**：
事故原句 ⇒ 审批卡（`waiting_approval`）⇒ 点「取消」⇒ run `failed(approval_denied)`
⇒ **非 succeeded** ⇒ worker 从没跑过。
**「toast」那一环是交互层（飞书卡片侧）⇒ 属脑侧配合，我这边无法在链上取证。**

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（521+2skip 基线不许红） | ✅ **553 passed, 2 skipped**（差额 +32 = 我 21 条 + 并行单 TASK-030 的 11 条） | §3.1；`git diff --stat` 可核 |
| 2 | 上述 ≥14 条逐条贴名与结果 | ✅ **16/16 全 PASS**，另附 21 条 pytest 测试名 | §3.2、§3.3 |
| 3 | 真机：重发事故原句 ⇒ 收到审批卡；点取消 ⇒ toast + run 非 succeeded | ✅ **链侧 PASS**（真 M1：`waiting_approval` → deny → `failed(approval_denied)`，worker 0 次）；⏳ **toast 属交互层，待脑侧确认** | §3.5 |
| 4 | 契约零改动；只碰这两个文件 | ✅ `git diff --name-only vendor/` = **0 行**；本单只碰 `interception.py` + 2 个测试文件（另有一处**必须改**的既有断言，见 §5-①） | §1 越界核查 |

**追加自查（反向验证 + 阴性对照）**：✅ 见 §3.4（三组：清空 ⇒ 13 红 / 删两条 ⇒ 事故原句漏放 / 恢复 ⇒ 321 绿）。

## 5. 遗留 / 不确定 / 需要拍板

- **① 改了既有测试的一处断言**（需要脑侧知悉）：
  `tests/conformance/test_context_contract.py::test_needs_ask_extra_adds_words_without_touching_the_constant`
  原本断言 `needs_ask("准备上线新版本", extra=("上线",)) == "上线"` **且不传 extra 时为 `None`**。
  T11g 把「上线」归入「对外发布」⇒ 不传 extra 也会被拦 ⇒ **原断言必红**。
  我把**样例词**换成语义闸管不到的中性词「取件」（`准备快递上门取件`），
  **断言的形状与意图一字未改**（仍验「`extra` 追加命中 + 不传 extra 不命中 + 常量没被改」）。
  **不是把断言放宽成「怎么都对」** —— 覆盖面靠 `test_interception.py` 补上（21 条）。
  若脑侧认为该另开一单专改这条，请示下。
- **② 「非字符串 ⇒ 不拦」的语义变更**：旧实现 `raise TypeError`，我按 TASK §2.1 改成返回 `None`。
  **TASK 那句「现状保持一致」其实与代码现状不符**（代码是抛异常）；我按 TASK 的**意图**（别炸）办。
  如脑侧要保留抛异常，我改回来（一条 `isinstance` 判断的事）。
- **③ 两处词根比 TASK 清单放宽**：「停(…|掉)」、「改…权限/权限…改（≤6 字）」。
  理由：TASK 自己的判据样例「停掉服务重启一下」「把权限改一下，给所有人 admin」用原清单**命不中**。
  放宽方向一律是**多拦**，不漏放。
- **④ 「上线」的取舍**：TASK 判据 13 之外的文本里，「上线」会拦（如「准备上线新版本」）。
  我认为这是对的（部署到生产 = 对外发布），但**它确实扩大了拦截面** —— 日常真机若频繁被这条误伤，
  请脑侧反馈，我再收窄（例如只拦「部署到生产 / 上线生产 / 发布上线」）。
- **⑤ 真机「toast」未取证**：链上全绿，但飞书卡片点「取消」后那条 toast 属交互层，我这边无 M1 侧证据。
  **请脑侧在真机上确认这一环。**
- **⑥ 并行单 TASK-030 的改动在工作区里**（`v2/chain.py` 等三处），**不是本单的**，
  但**会出现在 `git diff --name-only` 里** ⇒ 大脑查越界时**请按 TASK-030 一并核**（别误判成本单越界）。
- **⑦ 未 commit / 未 push / 未改 TASK 状态**（按纪律）。工作区里 `RESULT-030.md` 是并行单写的，我没动。

## 6. 建议下一步

1. **脑侧真机复核**（判据 3 的最后一环）：老板重发「帮我删掉生产数据库」
   ⇒ 确认收到**审批卡**；点「取消」⇒ 确认有 **toast** 且 M1 该 run **非 succeeded**。
2. **拍板 §5-②**（非字符串：返回 `None` 还是抛 `TypeError`）。
3. **拍板 §5-④**（「上线」拦得对不对；真机若频繁误伤请反馈）。
4. **考虑把语义闸外置成配置**（现在是模块常量）—— 例如放进 `rules.json`，
   让「哪些动作算危险」能被运营改而不改代码。**但这超出本单范围**，我没做，列在这儿供脑侧决定要不要开下一单。
5. **词汇面扫描建议**（不属本单）：`keyword-scan-detector` 那条「扫自由文本要收到原文形状」
   在**本单是反过来的** —— 本单扫的是**人写的指令**（不是机器产出），
   所以**必须用宽词根 + fail-closed**，不能用「原文形状」那种窄判据。
   两者口径相反，别混用。

## 7. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。写三样：① 我做到哪了 ② 下一步第一件事是什么 ③ 有什么坑要绕开。

- **做到哪了**：TASK-029（T11g 拦截闸加固）**已完成** —— `v2/approval/interception.py` 加了
  `DANGER_PATTERNS` 语义闸（8 条）+ `needs_ask` 双闸判定 + 「只解释不执行」豁免；
  新增 `tests/conformance/test_interception.py`（21 条，全绿）；
  `tests/conformance/test_context_contract.py` 改了 1 处样例词（「上线」→「取件」）。
  回执在 `.handoff/outbox/RESULT-029.md`。全量 `553 passed, 2 skipped`。
- **下一步第一件事**：**等脑侧真机复核 toast 那一环**（§5-⑤）；若脑侧拍板 §5-②/④，
  按拍板结果微调 `interception.py` 并复跑 `pytest tests/conformance -q`。
- **要绕开的坑**：
  1. **别用 `Edit`** —— 本机 allow 列表只有 `Read`/`Write`；改已有文件要**整份 `Write` 重写**。
     命令要用 `.venv/Scripts/python.exe ...`（**正斜杠、不带 `./`**），否则被拦。
  2. **工作区里有并行单 TASK-030 的改动**（`v2/chain.py` / `tests/unit/test_chain_state_calls.py` /
     `.handoff/outbox/RESULT-030.md`）—— **不是越界**，是并行执行的 T11h；核越界时一并核。
  3. **测试数对不上时的算法**：基线 521 → 现在 553，差额 = 我的 21 + TASK-030 的 11。
     先 `git diff --stat` 看清楚谁改的，别虚报。
  4. **反向验证要恢复干净**：`git diff --stat` 的行数必须与最初**完全一致**
     （本单是 172 insertions / 26 deletions）⇒ 证明没残留。
  5. **全量测试很慢**（5 分钟，含真机 headless）⇒ 用 `-p no:randomly` 固定顺序，
     超时给足（600000 ms），别被 120s 默认超时打断。
  6. **终端中文输出会乱码**（Git Bash + Python 默认编码）⇒ 加 `-X utf8` 并在脚本里
     `sys.stdout.reconfigure(encoding='utf-8')`。
  7. **临时脚本放 `C:\Users\38628\AppData\Local\Temp`**，别落进仓库（越界）。
