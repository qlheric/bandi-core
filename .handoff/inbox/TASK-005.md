# TASK-005（V2 编号；= 交接件 **T3c**）· 把 worker 接进 chain（T3 收口）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 脑验收：全量 **146 绿**；drift 0；端到端真跑 `run_5454ac98-…`/`created=True`/`success=True`/`reason_kind=completed`、事实日志 2 行；chain 内 `stderr`/`returncode` 零命中；`worker=None` 向后兼容由既有用例锁住） |
| _Boundary:_ | 只许**新建/修改**：`G:\Agentwork_v2\v2\chain.py`、`G:\Agentwork_v2\tests\integration\test_chain_worker.py`（新建）、`G:\Agentwork_v2\.handoff\outbox\RESULT-005.md` |
| _Depends:_ | T3a（chain 真 HTTP 通，`da0b2bb`）· T3b（worker 适配层，待提交；140 测试绿） |
| 依据 | 交接件 §五 T3「端到端最小链（一条规则跑通，含 headless worker 适配层）」 |

## 1. 目标（一句话）

把 `v2/worker/headless.py` 接进 `v2/chain.py`，让**一条派单真正跑完**：Event → M1 起 run → **worker 真跑 prompt** → 结果写事实日志；并用 `reason.kind` 判成败（R6）。

## 2. 要改什么

### 2.1 `v2/chain.py`（在现有 `run_dispatch` 上扩展，**保持向后兼容**）

- 新参数 `worker: Callable[[str], WorkerResult] | None = None`、`prompt: str | None = None`。
- `worker=None` ⇒ 行为与现在**完全一致**（现有 16 条集成测试不许变红）。
- `worker` 不为 None 时：
  1. 先起 run（现有逻辑不变，`run_id`/`created` 拿到）；
  2. `prompt` 取值优先级：显式参数 → `dispatch["prompt"]` → `dispatch["title"]` → 都没有 ⇒ `ValueError`（**不许编一个空 prompt 去跑**）；
  3. `result = worker(prompt)`；
  4. 事实日志**追加第二行**（同一 `dispatch_id`/`run_id`）：`{ts, dispatch_id, run_id, terminal: "worker_result", success, reason_kind, session_id, events}`；
  5. 返回 dict 增加 `worker`: `{success, reason_kind, session_id, text_len, events}`。
- **不写 M1 状态**：M1 目前没有完成/resume 端点（T4 才做），**不许假装写回**；docstring 写明。

### 2.2 `tests/integration/test_chain_worker.py`（**真起 M1 + 真跑 headless，不许 mock**）

至少 2 条：
1. **端到端一条链**：临时目录起真 M1（复用 `tests/integration/conftest.py` 的启停夹具）→
   `run_dispatch(dispatch={"type":"dispatch","status":"pending","prompt":"只回复两个字符：OK"}, dispatch_id="t3c-1", client=真 HTTP client, worker=run_headless)` ⇒
   `run_id` 非空、`created=True`、`worker.success=True`、`worker.reason_kind=="completed"`；事实日志里**两行**（create + worker_result）。
2. **失败不吞**：worker 传一个真实失败（`profile="headless-does-not-exist"` 的 run_headless）⇒
   `worker.success=False`，但 **chain 不抛异常**（结果如实返回），事实日志仍写 `success=false`。

## 3. 判据（写进回执）

| # | 判据 | 期望 |
|---|---|---|
| 1 | 全量测试 `.\.venv\Scripts\python.exe -m pytest tests -q` | 全绿（现有 140 不许变红） |
| 2 | 契约漂移 | exit 0 |
| 3 | 端到端真跑 | 用例 1 的真实输出（run_id / created / success / reason_kind / 事实日志两行） |
| 4 | R6 | `v2/chain.py` 里无 `stderr`/`returncode` 判成败；成败只在 worker 的 `reason_kind` |
| 5 | 回执 `RESULT-005.md` 七节 | 齐 |

## 4. 环境与纪律

- Python `.venv/Scripts/python.exe`；不新增依赖。
- 真跑 headless 一次即可（"只回复两个字符：OK"），别循环烧 token；key 从 credentials 读进子进程 env，**不打印不落盘**。
- 写文件用 `Write`；**先写代码再跑测试**。
- 不改 `vendor/**`、M1 仓、`v2/worker/**`、既有测试；不 commit/push。
- 端口：M1 用随机端口或 18086+（18080/18085 可能被占）。

## 5. 回滚

`git checkout -- v2/chain.py` + 删 `tests/integration/test_chain_worker.py`。
