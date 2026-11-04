# TASK-006b（V2；T4b-1b）· 拦截词表 + 事项级双库（仅两个模块）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 03:35 脑验收：204 绿；我独立 20 条断言全过（7 词拦截/双库契约/目录穿越/冒号往返）；口径见 `T4b-1b-verdict.md`） |
| _Boundary:_ | 只许**新建**：`v2\approval\interception.py`、`v2\approval\context.py`、`tests\conformance\test_context_contract.py`、`.handoff\outbox\RESULT-006b.md`；允许改 `v2\approval\__init__.py`（追加导出） |
| _Depends:_ | T4b-1a（`180` 测试绿；`Card`/`ask` 已就位） |
| 依据 | `vendor/autoloop-contract/schema.json` 的 `$defs/context-answer` / `$defs/context-decided`；`rules.ts` 默认 `ASK_FIRST` |

## 1. 做什么（两个模块，第一步就写文件）

### 1.1 `v2/approval/interception.py`

```python
ASK_FIRST = ("删数据","停服","花钱","对外发消息","改产品方向","新建或轮换密钥","修改权限")
def needs_ask(action_text: str, *, extra=()) -> str | None
```
- 命中返回命中的词（原样），否则 `None`；空/全空白 ⇒ `None`。
- 子串匹配、大小写不敏感；`extra` 追加词表（不改模块常量）。
- 说明：**拦截判定的唯一入口**，后续 chain/worker 只调它。

### 1.2 `v2/approval/context.py`（事项级双库）

```python
class ContextStore:
    def __init__(self, base_dir: Path)
    def append_event(self, item_id: str, payload: dict, at: str) -> dict
    def append_answer(self, item_id: str, *, card: int, title: str, options: list[str],
                      choice: int | None, text: str | None, about: str, by: str | None, at: str) -> dict
    def append_decided(self, item_id: str, *, card: int, title: str, choice: str | None, at: str) -> dict
    def load(self, item_id: str) -> list[dict]
```
- 每个事项一个 append-only JSONL：`base_dir/<item_id>.jsonl`；`item_id` 只许 `[A-Za-z0-9._:-]{1,128}`（非法 ⇒ `ValueError`）。
- 三 kind：`event`（必须有 `at`）、`answer`（**必须过 `$defs/context-answer`**）、`decided`（**必须过 `$defs/context-decided`**）。
- 写：`open(append)` + `write` + `flush` + `os.fsync`；进程内锁（`threading.Lock`）。
- 读：原样返回混合序列（调用方按 `kind` 分）；文件不存在 ⇒ `[]`。
- `answer` 的必填字段照契约全给（`card,title,options,choice,text,about,by,at`）；`decided` 必填 `card,title,choice,at`。

## 2. 测试（`tests/conformance/test_context_contract.py`，≥10 条）

1. `needs_ask`：7 个词各命中一次（含大小写变体，如 `"删数据"`、`"花钱"` 等）；无关文本 ⇒ None；空串/全空白 ⇒ None；`extra=("上线",)` 命中 `"上线"`。
2. `ContextStore.append_event/append_answer/append_decided` 各写一条 ⇒ `load()` 返回 3 条且顺序对；`answer`/`decided` 过对应契约。
3. `answer` 缺字段（如缺 `about`）⇒ 抛错（`TypeError` 或 `ValueError`，消息说清）。
4. `decided` 的 `choice` 允许 `None`（契约允许）。
5. 同一 `item_id` 追加两次 ⇒ 文件 2 行（append-only，不覆盖）。
6. 非法 `item_id`（含 `..`、`/`、超长）⇒ `ValueError`（**目录穿越防线**）。
7. 重开 `ContextStore`（新实例）`load()` 内容不变（落盘可读）。

## 3. 判据

1. `.\.venv\Scripts\python.exe -m pytest tests -q` 全绿（180 不许红）。
2. drift exit 0；`vendor/**` 零改动。
3. 上述用例逐条贴名与结果。
4. 回执 `.handoff/outbox/RESULT-006b.md` 七节（可短，要真实输出）。

## 4. 纪律
- 不新增依赖；先写文件再跑测试；不改既有测试；不 commit/push/改 TASK 状态；遇到 API 错误原样报停。
