# TASK-006a（V2；T4b-1a）· ask + card 契约层（仅两个模块）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 03:10 脑验收：全量 180 绿；我独立造 11 组样例 5 合法全过契约 / 6 非法全被拒；vendor 零改动；口径见 `T4b-1a-verdict.md`） |
| _Boundary:_ | 只许**新建**：`v2\approval\__init__.py`、`v2\approval\ask.py`、`v2\approval\card.py`、`tests\conformance\test_approval_contract.py`、`.handoff\outbox\RESULT-006a.md` |
| _Depends:_ | T3（146 测试绿）· `vendor/autoloop-contract/schema.json` 只读 |
| 依据 | `$defs/ask` / `$defs/card`（下方 §2 已把要点抄全，**不必通读 vendor 大文件**） |

## 1. 你要做什么（只做两件事）

**第一步就写文件**：先 `Write` 建 `v2/approval/__init__.py`（导出下面 API），再写 `ask.py`、`card.py`，最后写测试。

### 1.1 `v2/approval/ask.py`

```python
def build_ask(title, text, options, *, recommend=None, about=None, key=None) -> dict
def validate_ask(obj) -> None   # 用 jsonschema 校验 vendored schema 的 $defs/ask
```

规则（**参数层面先拒，别等 schema**）：
- `title`：str，1–200 字符，必须含非空白。
- `text`：str，1–4000 字符，必须含非空白。
- `options`：**2–5** 个 str，每个 1–200 字符、含非空白。
- `recommend`：None 或 int，`0 <= recommend <= len(options)-1`。
- `about`：None 或 str ≤4000；`key`：None 或 str ≤100。
- 非法 ⇒ `ValueError`（消息说清哪个参数、为什么）。
- 返回 dict 只含传了的键 + 必填三键（不塞 None 键）。

`validate_ask` 用 `jsonschema.validate(obj, <schema>["$defs"]["ask"], resolver=<schema $defs>)`；
vendored 文件路径：`<repo>/vendor/autoloop-contract/schema.json`（只读，别改）。注意 §defs/ask 用 `oneOf` 绑定 options 长度与 recommend 上限。

### 1.2 `v2/approval/card.py`

```python
@dataclass
class Card:
    # 字段全 14 个：id, version, kind, state, title, text, options,
    # ref, recommend, choice, answer, by, result, link
    def to_dict(self) -> dict      # 14 个键全给，可为 null 的写 None
    def transition_to(self, new_state) -> "Card"  # 返回新实例或原地改（写清）
def validate_card(obj) -> None     # 过 $defs/card
```

状态机（非法 ⇒ `IllegalCardTransition`，消息带 from/to）：
- `kind="ask"`：`open → decided`（**必须**先有 `choice` 或 `answer` 非 None）、`decided → done`、`decided → closed`。
- `kind="notice"`：`open → closed`。
- 终态 `done/closed` 不许再变。
- `id>=1`、`version>=1`；`kind=ask` 时 options 2–5。

## 2. 契约要点（已抄全，照此实现）

**$defs/ask**：`{title, text, options, recommend?, about?, key?}`，required `[title,text,options]`，`additionalProperties:false`；`options` 2–5；`oneOf`：options 长 2 ⇒ recommend ≤1；长 3 ⇒ ≤2；长 4 ⇒ ≤3；长 5 ⇒ ≤4。

**$defs/card**：14 字段全 required（可 null 的显式 null）：`id`(int≥1) `version`(int≥1) `kind`("ask"|"notice") `state`("open"|"decided"|"done"|"closed") `title`(str) `text`(str) `options`(array str) `ref`(str|null) `recommend`(int|null≥0) `choice`(int|null≥0) `answer`(str|null) `by`(str|null) `result`(str|null) `link`(str|null)；`additionalProperties:true`；`kind=ask` ⇒ options 2–5。

## 3. 测试（`tests/conformance/test_approval_contract.py`，≥12 条）

- `build_ask` 合法 4 组（2/3/4/5 options；含/不含 recommend）→ 全部过 `$defs/ask`。
- 非法拒：6 options、1 option、空 title、空白 text、recommend 超上限、key 101 字符、options 元素 201 字符 ⇒ ≥7 条各自 `ValueError`。
- `Card.to_dict()` 过 `$defs/card`；ask 卡 options 2–5。
- 状态机：`open→decided`（有 choice）通过、无 choice 抛错、`decided→done` 通过、`done→closed` 抛错。
- `kind="notice"`：`open→closed` 通过。

## 4. 判据

1. `.\.venv\Scripts\python.exe -m pytest tests -q` 全绿（146 不许红）。
2. `scripts\check_contract_drift.py` exit 0（vendor 零改动）。
3. 上述测试逐条贴名与结果。
4. 回执 `.handoff/outbox/RESULT-006a.md` 七节（可短，要有真实输出）。

## 5. 纪律

- Python `.venv/Scripts/python.exe`；`jsonschema` 已是依赖（**不要新增依赖、不要 pip install**）。
- `vendor/**` 一字不许改；不改既有测试；不 commit/push/改 TASK 状态。
- **先写文件再跑测试**；不要把 vendor 21KB schema 通读一遍再动手。
