# TASK-006（V2 编号；= 交接件 **T4b-1**）· 审批与决策：ask / card / 拦截 / 双库（照 autoloop 契约）

| 项 | 值 |
|---|---|
| 状态 | **已拆单**（改为 `TASK-006a`（ask+card）+ `TASK-006b`（interception+context）；原因：首派 70 分钟零产出卡死） |
| _Boundary:_ | 只许**新建**：`G:\Agentwork_v2\v2\approval\__init__.py`、`v2\approval\ask.py`、`v2\approval\card.py`、`v2\approval\interception.py`、`v2\approval\context.py`、`tests\conformance\test_approval_contract.py`、`.handoff\outbox\RESULT-006.md` |
| _Depends:_ | T3（146 测试绿）· `vendor/autoloop-contract/`（只读；`vendor/FREEZE.sha256` 有指纹，**一个字都不许改**） |
| 依据 | `vendor/autoloop-contract/schema.json` 的 `$defs/ask` / `$defs/card` / `$defs/context-answer` / `$defs/context-decided`；`rules.ts` 的 `ASK_FIRST` 默认值；交接件 §五 T4 |

## 1. 目标（一句话）

在 V2 侧落**审批与决策的契约层**：能按 autoloop 契约**生成合法的 `ask`**、维护 `card` 状态机、判断哪些动作**必须先问**（拦截清单）、并把「事件 / 回答 / 已决定」写进**事项级双库**（`context-event` + `context-decided`）。**本单不做 chain 接线**（T4b-2 做），也不起 HTTP。

## 2. 契约事实（从 vendor 抄，别发明）

### 2.1 `$defs/ask`（被 `add`/`ask` 事件引用）

- 必填：`title`（1–200，含非空白）、`text`（1–4000，含非空白）、`options`（**2–5** 个字符串，每个 1–200、含非空白）
- 选填：`recommend`（整数，**上限 = options.length - 1**；契约用 `oneOf` 把两者绑定）、`about`（≤4000）、`key`（≤100）
- `additionalProperties: false`

### 2.2 `$defs/card`

- 字段：`id`(≥1) `version`(≥1) `kind`("ask"|"notice") `state`("open"|"decided"|"done"|"closed") `title` `text` `options` `ref` `recommend` `choice` `answer` `by` `result` `link`
- 全部 required（可为 null 的字段显式写 null），`additionalProperties: true`；`kind=ask` 时 options 2–5。

### 2.3 `$defs/context-decided` / `$defs/context-answer`

- `context-decided` 必填：`card`(≥1) `title` `choice`(string|null) `at`(string)
- `context-answer` 必填：`card` `title` `options` `choice`(int|null) `text`(string|null) `about` `by`(string|null) `at`

### 2.4 拦截清单（`rules.ts` 默认 `ASK_FIRST`）

`["删数据","停服","花钱","对外发消息","改产品方向","新建或轮换密钥","修改权限"]` —— **7 项**（交接件写"六类"，以 vendor 为准；**在回执里记一笔这个差异**）。

## 3. 要交付什么

### 3.1 `v2/approval/ask.py`

- `build_ask(title, text, options, *, recommend=None, about=None, key=None) -> dict`
  - 参数不合法 ⇒ `ValueError`（**别等到 schema 校验才报**）：options 少于 2 / 多于 5、元素空白或超 200、recommend 越界（含 `recommend > len(options)-1`）、title/text 空或超长、key 超 100。
  - 返回的 dict **必须**过 `vendor/autoloop-contract/schema.json` 的 `$defs/ask`（`jsonschema` 已在依赖里）。
- `validate_ask(obj) -> None`：用 vendored schema 校验（含 `oneOf` 的 options/recommend 耦合）。

### 3.2 `v2/approval/card.py`

- `Card` dataclass（字段同 §2.2；`to_dict()` 输出**全字段齐**，可选默认 null）。
- 状态机：`open → decided`（必须有 `choice` 或 `answer`）→ `done` / `closed`；`notice` 可 `open → closed`。
- 非法转移 ⇒ `IllegalCardTransition`（消息带当前/目标状态）。
- `validate_card(obj)`：过 `$defs/card`。

### 3.3 `v2/approval/interception.py`

- `ASK_FIRST`（§2.4 的 7 项；模块级常量，构造时可覆盖）。
- `needs_ask(action_text: str, *, extra=()) -> str | None`：命中返回命中的词，否则 None（子串匹配，大小写不敏感；blank ⇒ None）。
- 说明：这是**拦截判定的唯一入口**，后续 chain/worker 只调它，不自己写词表。

### 3.4 `v2/approval/context.py`（事项级双库）

- `ContextStore(base_dir)`：每个事项一个 append-only JSONL：`base_dir/<item_id>.jsonl`
- 事件类型：`{"kind":"event", ...}`（自由但必须有 `at`）、`{"kind":"answer", ...}`（过 `$defs/context-answer`）、`{"kind":"decided", ...}`（过 `$defs/context-decided`）
- API：`append_event(item_id, payload, at)`, `append_answer(item_id, card, choice, text, about, by, at)`, `append_decided(item_id, card, title, choice, at)`, `load(item_id) -> list[dict]`
- **双库口径**：`event` 行是原始线索；`decided` 行是已定事实；`load()` 原样返回两份混合序列（调用方按 kind 分）。
- 写入 `flush + fsync`；同 item 并发 append 用文件锁或进程内锁（测试单进程即可）。

## 4. 判据（写进回执）

| # | 判据 | 期望 |
|---|---|---|
| 1 | `.\.venv\Scripts\python.exe -m pytest tests -q` | 全绿（现有 146 不许红） |
| 2 | `scripts\check_contract_drift.py` | exit 0（**vendor 不许动**） |
| 3 | `build_ask` 生成的 5 种合法样例（2/3/4/5 options + 无 recommend）**全部过 `$defs/ask`** | 5/5 |
| 4 | 非法输入逐条被拒（6 options、recommend 越界、空白 title、超长 key 等 ≥6 条） | 全拒且报原因 |
| 5 | `Card` 状态机：合法 3 条通过、非法 3 条抛错 | 6/6 |
| 6 | 拦截：7 个词各命中；无关文本不命中；可覆盖 | 全过 |
| 7 | 双库：`event`/`answer`/`decided` 各写一条 → `load()` 混序读回；`answer`/`decided` 过契约 | 过 |
| 8 | 回执 `RESULT-006.md` 七节 + 真实输出 | 齐 |

## 5. 纪律

- Python `.venv/Scripts/python.exe`；只加 `jsonschema`（已在 `pyproject.toml` 依赖，别新增）作为**校验**用。
- **`vendor/**` 一字不许改**；不改既有测试；不 commit/push/改 TASK 状态。
- 写文件用 `Write`；先写代码再跑测试。
- 在回执 §6 记：交接件说"六类"、`rules.ts` 实为 **7 项**（以 vendor 为准）。
