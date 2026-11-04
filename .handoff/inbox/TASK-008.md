# TASK-008（V2；T4b-2b）· 真 headless 端到端审批闭环 + 卡片 ID

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 04:30 脑验收：213 绿；3 条真 M1+真 headless 用例逐条过；card_id 1→2 递增；见 `T4b-2b-verdict.md`） |
| _Boundary:_ | 只许改：`v2\chain.py`（加卡片 ID 分配）、`v2\approval\context.py`（加 `next_card_id`）、`tests\integration\test_approval_headless.py`（新建）、`.handoff\outbox\RESULT-008.md` |
| _Depends:_ | T4b-2a（`210` 测试绿）· T3b（`v2/worker/headless.py` 真跑可用）· T4a（M1 resume 可用） |
| 依据 | 审批闭环 = 拦截 → ask → 人工决定 → M1 resume → worker → 落账 |

## 1. 目标（一句话）

用**真 headless worker** 把审批闭环跑通一次：`run_dispatch_guarded` 命中拦截 ⇒ 建 `waiting_approval` + ask（带真实卡片 ID）⇒ `resolve_approval("approve", worker=run_headless)` ⇒ M1 `running` + worker 真跑成功（`reason_kind=completed`）+ 双库三行齐。

## 2. 要改什么

### 2.1 `v2/approval/context.py`：加 `next_card_id(item_id) -> int`

- 读该 item 已出现的所有 `answer`/`decided` 行的 `card`，返回 `max+1`；没有则 `1`。
- 只读，不写。

### 2.2 `v2/chain.py`：`run_dispatch_guarded` 用真实卡片 ID

- 命中拦截时：`card_id = context_store.next_card_id(item_id)`（无 store 时退回 1），
  ask 返回体里加 `"card_id": card_id`，`append_event` 里也带 `card: card_id`；
- `resolve_approval(..., card_id=...)` 用它写 `answer`/`decided`（不再写死 1）。
- **向后兼容**：不传 `card_id` 时行为与现在一致（用 1）。

### 2.3 `tests/integration/test_approval_headless.py`（真 M1 + **真 headless**，≥3 条）

1. **完整闭环**：prompt 含 `"删数据"` ⇒ guarded 返回 `needs_approval=True`、`card_id==1`、M1 `waiting_approval`、worker 未跑；
   `resolve_approval("approve", worker=run_headless, prompt="只回复两个字符：OK")` ⇒
   M1 `running`；worker `success=True`、`reason_kind=="completed"`；双库 `event/answer/decided` 各 1 且 `answer.card==decided.card==1`；
2. **第二张卡**：同 item 再走一次拦截（新 dispatch）⇒ `card_id==2`（递增正确）。
3. **deny 不跑 worker**：deny ⇒ `failed` + worker 未调用（用计数器假函数），双库 `decided.choice=="deny"`。

> 真 headless 会真实调用一次 API（短 prompt，一次即可；key 从 credentials 读进子进程 env，不打印）。
> 若拿不到 key ⇒ 该条 `pytest.skip` 并写明（不许假绿）。

## 3. 判据
1. `pytest tests -q` 全绿（210 不许红）。
2. drift exit 0；vendor 零改动。
3. 闭环真实输出：`card_id`、M1 状态、`reason_kind`、`text` 片段、双库三行。
4. 回执 `.handoff/outbox/RESULT-008.md` 七节 + 真实输出。

## 4. 纪律
- 不新增依赖；第一步 Write 改 `context.py`；真跑一次即可，别循环烧 token。
- 不改 vendor/、M1 仓、既有测试断言；不 commit/push/改 TASK 状态；遇到 API 错误原样报停。
- 端口随机/19xxx；结束杀 M1 进程。
