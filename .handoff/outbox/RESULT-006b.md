# RESULT-006b　对应 TASK-006b

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-05 |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/approval/interception.py` | **新建**。`ASK_FIRST` 词表（从 `v2.domain.rules` 导入，不重抄）+ `needs_ask(action_text, *, extra=())` 拦截判定唯一入口 | +76 |
| `v2/approval/context.py` | **新建**。`ContextStore` 事项级双库（append-only JSONL）+ `ContextContractError` + `$defs/context-answer`/`context-decided` 契约校验器 | +278 |
| `tests/conformance/test_context_contract.py` | **新建**。24 条测试（needs_ask 6 条 + ContextStore 18 条） | +268 |
| `v2/approval/__init__.py` | 改：**追加导出**（`ASK_FIRST`/`needs_ask`/`ContextStore`/`ContextContractError`/`ANSWER_FIELDS`/`DECIDED_FIELDS`/`ITEM_ID_PATTERN`）+ 改模块 docstring | +25 / -4 |

**边界自检**：`git status --short` 只有上面 4 个条目，`vendor/**` 零改动。

```
 M v2/approval/__init__.py
?? tests/conformance/test_context_contract.py
?? v2/approval/context.py
?? v2/approval/interception.py
```

## 2. 关键 diff 摘要

**① 拦截判定（`interception.py`）** —— 词表**不重抄**，从 `v2.domain.rules` 导入（那份照搬 autoloop `rules.ts` 的 `ASK_FIRST`）：

```python
from ..domain.rules import ASK_FIRST

def needs_ask(action_text: str, *, extra: Iterable[str] = ()) -> str | None:
    if not isinstance(action_text, str):
        raise TypeError(f"action_text 必须是 str，实际是 {type(action_text).__name__}")
    if not action_text.strip():
        return None
    extra_words: list[str] = []
    for word in extra:
        if not isinstance(word, str):
            raise TypeError(f"extra 里的词必须是 str，实际有 {type(word).__name__}")
        if not word.strip():
            raise ValueError("extra 里的词不许为空或全空白（空词会匹配一切）")
        extra_words.append(word)
    lowered = action_text.casefold()
    for word in (*ASK_FIRST, *extra_words):
        if word.casefold() in lowered:
            return word          # 返回词表里的原样写法
    return None
```

**② 目录穿越防线（`context.py`）** —— 字符集 `[A-Za-z0-9._:-]` **会放行 `..`**（任务要求拒），所以**额外显式拒**：

```python
ITEM_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

def _check_item_id(item_id: str) -> str:
    if not isinstance(item_id, str):
        raise TypeError(f"item_id 必须是 str，实际是 {type(item_id).__name__}")
    if not ITEM_ID_PATTERN.match(item_id):
        raise ValueError(f"item_id 不合法：{item_id!r}（只许 [A-Za-z0-9._:-] 的 1–128 个字符）")
    # 字符集放行了 `.` ⇒ `..` / `.` 必须**显式**拒（目录穿越防线第二道）。
    if ".." in item_id or item_id == ".":
        raise ValueError(f"item_id 不合法：{item_id!r}（不许含 `..`，也不许是 `.`）")
    return item_id
```

**③ 写入（append + flush + fsync + 进程内锁）**：

```python
def _append(self, item_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    path = self._path_for(item_id)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True)
    with self._lock:
        self._base_dir.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    return dict(record)
```

**④ 契约校验**（`$defs/context-answer` / `$defs/context-decided`，用 `jsonschema` 校，不自造规则）：

```python
class ContextContractError(ValueError, ValidationError):
    """同时是 ValueError 和 jsonschema.ValidationError —— 两边都能兜住。"""
    def __init__(self, message: str) -> None:
        ValidationError.__init__(self, message)
        ValueError.__init__(self, message)
```

## 3. 我亲跑过的自测（真实输出）

### 3.1 全量测试（判据 1）

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 35%]
........................................................................ [ 70%]
............................................................             [100%]
204 passed in 132.89s (0:02:12)
```

**基线对比**：改动前同一条命令是 `180 passed in 149.15s` ⇒ **180 一条没红**，新增 24 条 ⇒ 204。

### 3.2 本单 24 条用例逐条（判据 3）

```
$ .venv/Scripts/python.exe -m pytest tests/conformance/test_context_contract.py -v
collected 24 items

tests/conformance/test_context_contract.py::test_needs_ask_hits_every_one_of_the_seven_default_words PASSED [  4%]
tests/conformance/test_context_contract.py::test_needs_ask_is_case_insensitive_for_latin_words PASSED [  8%]
tests/conformance/test_context_contract.py::test_needs_ask_returns_none_for_unrelated_text PASSED [ 12%]
tests/conformance/test_context_contract.py::test_needs_ask_returns_none_for_empty_or_blank_text PASSED [ 16%]
tests/conformance/test_context_contract.py::test_needs_ask_extra_adds_words_without_touching_the_constant PASSED [ 20%]
tests/conformance/test_context_contract.py::test_needs_ask_rejects_blank_extra_word PASSED [ 25%]
tests/conformance/test_context_contract.py::test_store_writes_three_kinds_and_loads_them_in_order PASSED [ 29%]
tests/conformance/test_context_contract.py::test_store_answer_and_decided_pass_their_contract PASSED [ 33%]
tests/conformance/test_context_contract.py::test_store_answer_missing_field_raises PASSED [ 37%]
tests/conformance/test_context_contract.py::test_store_answer_with_contract_violation_raises PASSED [ 41%]
tests/conformance/test_context_contract.py::test_store_decided_with_contract_violation_raises PASSED [ 45%]
tests/conformance/test_context_contract.py::test_store_decided_allows_none_choice PASSED [ 50%]
tests/conformance/test_context_contract.py::test_store_is_append_only_two_writes_make_two_lines PASSED [ 54%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id[../escape] PASSED [ 58%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id[..] PASSED [ 62%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id[a/b] PASSED [ 66%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id[a\\b] PASSED [ 70%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id[] PASSED [ 75%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id[bad_id5] PASSED [ 79%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id[含中文] PASSED [ 83%]
tests/conformance/test_context_contract.py::test_store_rejects_illegal_item_id_without_escaping_base_dir PASSED [ 87%]
tests/conformance/test_context_contract.py::test_store_reload_from_new_instance_gives_same_content PASSED [ 91%]
tests/conformance/test_context_contract.py::test_store_load_missing_item_returns_empty_list PASSED [ 95%]
tests/conformance/test_context_contract.py::test_store_event_requires_non_empty_at PASSED [100%]

============================= 24 passed in 0.20s ==============================
```

### 3.3 反向验证：改坏代码 ⇒ 测试必须变红（证明测试不是摆设）

临时脚本（跑完已删）逐个把实现改坏，再跑对应 `-k` 用例：

```
RED OK  context.py :: 放行 `..` 目录穿越  [-k rejects_illegal_item_id]
RED OK  context.py :: 放行一切非法字符  [-k rejects_illegal_item_id]
RED OK  context.py :: 不校 answer 契约  [-k answer_with_contract_violation_raises]
RED OK  context.py :: 不校 decided 契约  [-k decided_with_contract_violation_raises]
RED OK  context.py :: 改成覆盖写（破坏 append-only）  [-k append_only_two_writes_make_two_lines]
RED OK  interception.py :: 改成全等匹配（不是子串）  [-k seven_default_words]
RED OK  interception.py :: 空文本返回空串而不是 None  [-k empty_or_blank_text]
---
全部变红
```

**7/7 全部变红** ⇒ 每条测试都真的在测东西。

> **过程中发现的一个真问题（已修）**：改坏实现做反向验证时，脚本把文件**改回原样**后，
> 源文件 mtime+size 与旧 `.pyc` 头部**完全一致** ⇒ Python 认为 `.pyc` 仍有效 ⇒
> 运行时加载的是**旧字节码**（`open(path, "w")` 截断模式），导致 4 条用例假红。
> 清掉 `__pycache__` 后复跑 ⇒ `24 passed`。
> **这不是实现 bug**（源码从头到尾都是 `"a"`），是**反向验证脚本的副作用**。
> 记在这里，是为了让下一轮的人知道：跑完这类"改代码再改回"的脚本后，**必须清 `__pycache__` 再复跑**。

### 3.4 报错消息实证（缺字段 / 契约违规）

```
缺 about -> TypeError | ContextStore.append_answer() missing 1 required keyword-only argument: 'about'
缺 at    -> TypeError | ContextStore.append_answer() missing 1 required keyword-only argument: 'at'
card=0   -> ContextContractError | context-answer 不合契约：0 is less than the minimum of 1
about=None -> ContextContractError | context-answer 不合契约：None is not of type 'string'
```

消息**点名缺哪个字段 / 为什么不合法**（不是 Python 默认英文噪音）。

### 3.5 drift 检查（判据 2）

```
$ .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 33 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 18）
EXITCODE: 0
```

### 3.6 vendor 零改动

```
$ git status --short vendor/
$ git diff --stat vendor/
（两处均无输出 ⇒ vendor/** 一个字节没动）
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（180 不许红） | ✅ **204 passed**（基线 180 + 新增 24） | §3.1 |
| 2 | drift exit 0；`vendor/**` 零改动 | ✅ exit 0；vendor 零改动 | §3.5 / §3.6 |
| 3 | 上述用例逐条贴名与结果 | ✅ 24 条逐条贴名 | §3.2 |
| 4 | 回执七节（可短，要真实输出） | ✅ 本文件 | 全文 |

**任务 §2 的 7 条测试要求逐条对照**：

| 任务 §2 要求 | 对应测试 | 结果 |
|---|---|---|
| 1. `needs_ask` 7 词各命中（含大小写变体）、无关⇒None、空/空白⇒None、`extra=("上线",)` 命中 | `..._seven_default_words` / `..._case_insensitive_for_latin_words` / `..._unrelated_text` / `..._empty_or_blank_text` / `..._extra_adds_words_without_touching_the_constant` | ✅ 全 PASS |
| 2. 三种 append 各写一条 ⇒ load 3 条且顺序对；answer/decided 过契约 | `..._writes_three_kinds_and_loads_them_in_order` / `..._answer_and_decided_pass_their_contract` | ✅ PASS |
| 3. `answer` 缺字段（如缺 `about`）⇒ 抛错 | `..._answer_missing_field_raises` | ✅ PASS（`TypeError`，消息点名 `about`） |
| 4. `decided` 的 `choice` 允许 `None` | `..._decided_allows_none_choice` | ✅ PASS |
| 5. 同一 `item_id` 追加两次 ⇒ 文件 2 行 | `..._is_append_only_two_writes_make_two_lines` | ✅ PASS |
| 6. 非法 `item_id`（含 `..`、`/`、超长）⇒ ValueError | `..._rejects_illegal_item_id`（7 个参数化） + `..._without_escaping_base_dir` | ✅ PASS（8 条） |
| 7. 重开 `ContextStore`（新实例）`load()` 内容不变 | `..._reload_from_new_instance_gives_same_content` | ✅ PASS |

## 5. 遗留 / 不确定 / 需要拍板

1. **`item_id` 字符集与 Windows 文件名的冲突（我自行拍板，请复核）**
   任务给的 `[A-Za-z0-9._:-]` 允许 `:`，但 **`:` 在 Windows 上不是合法文件名字符**
   （实测 `open("a:b.jsonl")` ⇒ `FileNotFoundError`）。
   我的处理：**落盘时把 `:` 百分号编码成 `%3A`**（`%` 不在字符集里 ⇒ 无歧义可逆），
   其余 id 的文件名与 id **一字不差**。`load()` 走同一套编码 ⇒ 读写对称。
   **若大脑希望 `:` 直接进文件名**（比如只跑 Linux），需要改 `_filename_for` 一处。

2. **`item_id` 里的 `..` 我额外拒了（任务要求）**，但严格讲 `[A-Za-z0-9._:-]` 字符集**本身放行** `..`。
   我加的是**第二道**显式检查（`".." in item_id or item_id == "."`）。
   **注意**：`..` 拼上 `.jsonl` 实际是 `...jsonl` 这个普通文件名（不是真穿越），
   所以这条是**按任务要求**加的，不是修真漏洞。

3. **`answer` 缺字段的异常类型是 `TypeError`**（Python 的 keyword-only 必填参数自己抛的），
   不是 `ContextContractError`。任务 §2.3 说「`TypeError` 或 `ValueError`」⇒ 合规。
   消息里**点名了缺哪个字段**（比契约校验层还清楚），所以我没有为了"统一异常类型"而改成哨兵默认值 ——
   那会让「没传」与「传了 None」混为一谈。

4. **跨进程并发写没做**：`threading.Lock` 只管进程内。跨进程靠 append-only + 单行 JSON 本身够用
   （`O_APPEND` 语义下小写入是原子的）。任务只要求「进程内锁」，**不做超出范围的加固**。

5. **`event` 的 payload 包在 `payload` 子对象里**（`{"kind":"event","at":...,"payload":{...}}`），
   避免与 `kind`/`at` 撞键。任务只说「event（必须有 at）」，没规定 payload 放哪 —— 这是我的选择。

## 6. 建议下一步

1. **T4b-1c（若要）**：把 `needs_ask` 接到 `v2/chain.py` / `v2/worker/headless.py` 的实际入口 ——
   任务 §1.1 明说「后续 chain/worker 只调它」，但**本单边界不许改那两个文件**，所以没接。
2. **`ContextStore` 的调用方**：目前只有测试在用。等 chain 接上后，建议加一个
   「同一事项的 answer ⇒ decided」的一致性检查（decided 的 card 要能对上之前的 answer）。
3. **`:` 编码这事的结论要进契约文档**，否则下一轮的人看到 `item-1%3A2.jsonl` 会以为有 bug。

## 7. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。写三样：① 我做到哪了 ② 下一步第一件事是什么 ③ 有什么坑要绕开。

- **做到哪了**：T4b-1b 两个模块落地 —— `v2/approval/interception.py`（`needs_ask`）+
  `v2/approval/context.py`（`ContextStore`）+ `v2/approval/__init__.py` 追加导出 +
  `tests/conformance/test_context_contract.py`（24 条）。
  **全量 204 passed（基线 180 未红）、drift exit 0、vendor 零改动。**
- **下一步第一件事**：本单**没 commit**（按纪律）。大脑验收后，
  若接 T4b-1c，第一件事是改 `v2/chain.py`：在 chain 的动作入口调
  `needs_ask(action_text)`，命中就 `ContextStore.append_answer` 建卡。
- **要绕开的坑**：
  ① **Windows 文件名不许 `:`** —— `item_id` 里的 `:` 走 `_filename_for` 编码成 `%3A`，别绕开它。
  ② **`.pyc` 会骗人**：改代码再改回（mtime+size 一样）⇒ Python 仍加载旧字节码。
     跑完任何"临时改源码"的脚本，**必须清 `__pycache__` 再复跑**（我这次踩了，4 条假红）。
  ③ **`git` 命令别套多层 shell**：本机 allow 列表只放行 `git ...` / `.venv/Scripts/python.exe ...`，
     `&&` 拼接会被拦成 "This command requires approval"。分开跑。
  ④ **改已存在的文件用 `Write` 整份重写**，别用 `Edit`（本机 allow 列表里只有 `Read`/`Write`）。
