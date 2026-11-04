# TASK-004（V2 编号；= 交接件 **T3b**）· dsh headless worker 适配层

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 脑验收：全量 140 绿（134+6，含真跑 headless）；drift 0；R6：`stderr`/`returncode` 在 `v2/worker/` 零命中；新文件无 key 泄漏。实测坑已写进注释：prompt 走 stdin、`.cmd` 用 `cmd /c call`） |
| _Boundary:_ | 只许**新建/修改**：`G:\Agentwork_v2\v2\worker\__init__.py`（新建）、`G:\Agentwork_v2\v2\worker\headless.py`（新建）、`G:\Agentwork_v2\tests\integration\test_worker_headless.py`（新建）、`G:\Agentwork_v2\.handoff\outbox\RESULT-004.md` |
| _Depends:_ | T3a（V2 `d7ee1c5`…T3a 提交；`v2/chain.py` 真 HTTP 通）· 交接件 §三.3（`dsh --profile headless --json` 已验：exit 0 / 3.4s / 含 `sessionId`+`final.text`+`usage`） |
| 依据 | 交接件 §五 T3「含 headless worker 适配层」；§三.3 Agent 接入方式 |

## 1. 目标（一句话）

写一个**真跑**的 worker 适配层：把一条 prompt 交给 `dsh --profile headless --json` 跑，解析出**最终文本 / session id / usage / `turn_end.reason.kind`**，并用 `reason.kind` 判成败（**R6：禁用 stderr 判失败**）。

## 2. 要交付什么

### 2.1 `v2/worker/headless.py`

```python
@dataclass(frozen=True)
class WorkerResult:
    text: str          # final.text（无则 ""）
    session_id: str    # session.sessionId（无则 ""）
    usage: dict        # usage 5 字段（缺的键不补 0）
    success: bool      # 只看 turn_end.reason.kind == "completed"
    reason_kind: str   # 原始 reason.kind（缺失 ⇒ ""）
    events: int        # 收到的 JSON 行数

def run_headless(prompt: str, *, profile="headless", timeout_s=300, env_extra=None) -> WorkerResult
```

- 调 **`dsh --profile headless --json "<prompt>"`**（Windows 用 `G:\DSH-official\resources\runtime\cli\bin\dsh.cmd`；subprocess 里 `.cmd` 需 `cmd /c` 或 `shell=True`，写清）。
- 输出是**逐行 JSON 事件**：逐行解析，取 `final.text` / `session.sessionId` / `usage`（5 字段：input/output/cached/cost/token 之类，按实际事件键名） / `turn_end.reason.kind`。
- **R6 硬纪律**：`success` 只由 `reason_kind == "completed"` 决定；**代码里不许出现 `stderr` 判断**（注释说明 s385 警告会往 stderr 打、功能正常）。
- 失败分类：缺 `turn_end` 事件 ⇒ `success=False, reason_kind=""`；进程超时 ⇒ 杀掉并 `success=False`；非零退出但 `reason.kind=="completed"` ⇒ **仍算成功**（这正是 R6 的意义），并在 docstring 写明。
- 环境变量：调用方可传 `env_extra`；**测试里**从 `G:\DSH-Home\.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY` 读 key 传给子进程（**绝不打印、不落盘到仓库**）。

### 2.2 `tests/integration/test_worker_headless.py`（**真跑，不许 mock**）

至少 3 条：
1. **真跑一次**：prompt `"只回复两个字符：OK"` ⇒ `success=True`、`reason_kind=="completed"`、`text` 含 `OK`、`session_id` 非空、`events>0`。
2. **失败路径（真失败，不 mock）**：用不存在的 profile（如 `--profile headless-does-not-exist`）⇒ `success=False`，且**不抛未捕获异常**。
3. **R6 回归**：断言源码里不存在 `stderr` 判成败逻辑（grep 自身模块源码，`pytest.raises` 之类不算）。

> 真跑可能要 10–60s；允许放宽 timeout，但**不许改成 mock**。若本机 `DEEPSEEK_API_KEY` 取不到 ⇒ 测试 **skip 并写明原因**（不许假绿）。

## 3. 判据（写进回执）

| # | 判据 | 期望 |
|---|---|---|
| 1 | 全量测试 `.\.venv\Scripts\python.exe -m pytest tests -q` | 全绿（现有 134 不许变红） |
| 2 | 契约漂移 `... scripts\check_contract_drift.py` | exit 0 |
| 3 | 真跑证据：用例 1 的 `success/reason_kind/text 片段/session_id/events` | 贴真实输出 |
| 4 | R6：`grep stderr v2/worker/` | 零命中（注释里提到 s385 不算，说明清楚） |
| 5 | 回执 `RESULT-004.md` 七节 + 真实输出 | 齐 |

## 4. 环境与纪律

- Python：`.venv/Scripts/python.exe`；不新增依赖（标准库 subprocess/json 够）。
- `dsh.cmd` 路径已实测存在；**headless 会走真实 API（DeepSeek 官方线路）**，一次短跑即可，别循环烧 token。
- 写文件用 `Write`；**先写代码再跑测试**。
- 不 commit/push；不改 `vendor/**`、M1 仓、点将台 vault、`v2/chain.py`、既有测试。
- 凭据红线：key 只在进程环境里，不打印、不写入任何文件。

## 5. 回滚

只新增 `v2/worker/` + 一个测试 + 回执：删掉即可。
