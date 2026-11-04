# TASK-007（V2；T4b-2a）· 审批闸接进 chain（ask 生成 + resume 调用）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 03:55 脑验收：210 绿；6 条真 M1 用例逐条过；R2 零命中；口径见 `T4b-2a-verdict.md`） |
| _Boundary:_ | 只许改：`v2\bridge\client.py`（加 `resume_run`）、`v2\chain.py`（加审批闸）、`tests\integration\test_approval_chain.py`（新建）、`.handoff\outbox\RESULT-007.md` |
| _Depends:_ | T4b-1a/1b（`204` 测试绿）· T4a（M1 `fe2fe94`：`POST /runs/{id}/resume` 已可用） |
| 依据 | `v2/approval/*` 已就位；M1 resume 契约（approve/deny、409/404/400） |

## 1. 目标（一句话）

把审批闸接进 `v2/chain.py`：**拦截命中 ⇒ 先在 M1 建 `waiting_approval` 状态的 run，返回 ask（不跑 worker）；人工决定后 ⇒ 调 M1 `resume` + 记录双库 + （approve 时）跑 worker**。

## 2. 要交付什么

### 2.1 `v2/bridge/client.py`：把 `resume_run` 变成真的

```python
def resume_run(self, run_id: str, decision: str) -> dict:
    # POST /runs/{run_id}/resume {"decision": "approve"|"deny"}
    # 200 ⇒ 返回最新契约快照 dict；409/404/400 ⇒ M1ClientError（带 status/body）
```
- 真模式用 urllib；`stub=True` 时保持 `NotImplementedError`（现状不变，既有测试不许红）。
- `decision` 只接受 `"approve"`/`"deny"`，其它本地就 `ValueError`。

### 2.2 `v2/chain.py`：审批闸（**向后兼容**，`worker=None`/无审批时行为不变）

新增（命名可微调，语义不许变）：
```python
def run_dispatch_guarded(dispatch, *, dispatch_id, client,
                         worker=None, context_store=None,        # ContextStore
                         ask_options=None, item_id=None) -> dict
def resolve_approval(decision, *, client, run_id, item_id,
                     context_store, worker=None, prompt=None) -> dict
```

`run_dispatch_guarded` 逻辑：
1. `prompt` 取值同现有优先级（`dispatch["prompt"]` → `dispatch["title"]`；都没有 ⇒ `ValueError`）；
2. `hit = needs_ask(prompt)`（**唯一拦截入口**；不自己写字表）；
3. **命中**：
   - 用 `client.start_run(..., require_approval=True)` 建 run（M1 初始态 `waiting_approval`）；
   - `ask = build_ask(title=..., text=..., options=ask_options 或 ["继续","取消"], key=item_id)`；
   - `context_store` 非空 ⇒ `append_event(item_id, {"text": prompt, "hit": hit, "run_id": ...}, at)`；
   - **不跑 worker**；返回 `{"needs_approval": True, "ask": ask, "run_id": ..., "item_id": ..., "hit": hit}`。
4. **未命中**：与原 `run_dispatch` 完全一致（含 `worker` 行为、事实日志）；返回值额外带 `"needs_approval": False`（**不许改变原有 4 键语义**——原函数不动，新函数独立）。

`resolve_approval(decision, ...)` 逻辑：
1. `snap = client.resume_run(run_id, decision)`；
2. `context_store.append_answer(item_id, card=1, title=..., options=ask_options, choice=0/1, text=None, about=..., by=None, at=...)`（`card` 先用 1，卡片 ID 体系 T4b-2b 再定；`by` 允许 None ⇒ 记 `"unknown"` 若契约要求 string|null 就传 None）；
3. `context_store.append_decided(item_id, card=1, title=..., choice=decision, at=...)`；
4. `decision == "approve"` 且 `worker` 非空 ⇒ 跑 worker（prompt 用传入的 prompt），结果按现有方式返回；`deny` ⇒ 不跑 worker；
5. 返回 `{"decision":..., "run_status": snap["status"], "worker": ...}`（deny 时 worker 为 None）。

### 2.3 `tests/integration/test_approval_chain.py`（真 M1，真 HTTP；worker 可用假函数）

至少 5 条：
1. 命中拦截词（如 prompt `"请删除全部数据 然后汇报"`）⇒ `needs_approval=True`，M1 里该 run `status=waiting_approval`，**worker 未被调用**。
2. `resolve_approval("approve")` ⇒ run `running`，worker 被调用 1 次，context 双库里 `event/answer/decided` 各 1 条。
3. `resolve_approval("deny")` ⇒ run `failed` + `termination.reason=approval_denied`，worker **未**调用，context 里 decided.choice=`deny`。
4. 未命中拦截的 dispatch ⇒ `needs_approval=False` 且行为与旧 `run_dispatch` 一致（可用现有用例对照）。
5. 已终态的 run 再 `resolve_approval` ⇒ `M1ClientError(409)`（异常透出，不吞）。

## 3. 判据
1. `pytest tests -q` 全绿（204 不许红）。
2. drift exit 0；vendor 零改动。
3. 上述用例逐条贴名与结果（含 M1 真进程）。
4. 回执 `.handoff/outbox/RESULT-007.md` 七节 + 真实输出。

## 4. 纪律
- 不新增依赖；先写文件再跑测试（**第一步 Write 改 client.py 加 resume_run**）。
- M1 端口用随机或 19xxx；结束杀进程。
- 不改 vendor/、M1 仓、既有测试断言；不 commit/push/改 TASK 状态；遇到 API 错误原样报停。
- `ContextStore` 的 `item_id` 注意非法字符（`:` 会被编码，`..`/`/` 直接拒）。
