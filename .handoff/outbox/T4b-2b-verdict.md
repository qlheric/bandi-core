# T4b-2b 脑侧复核（真 headless 审批闭环 + 卡片 ID）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 04:30 |
| 结论 | **通过（T4 到此收口）** |

## 我亲跑的结果
- `pytest tests -q` ⇒ **213 passed**（210 基线 + 3 新增；含真 headless 真烧 token 的三条）。
- 新用例逐条 PASSED：
  - `test_full_approval_loop_with_real_headless_worker`：`card_id=1` → M1 `waiting_approval` → approve → `running`；`reason_kind='completed'`、`worker.text='OK'`；双库三行齐且 `answer.card==decided.card==1`；
  - `test_second_card_id_increments`：第二张卡 `card_id=2`；
  - `test_deny_fails_run_and_never_calls_worker`：deny ⇒ `failed` + worker 未调用。
- drift ⇒ `OK`；vendor 零改动；工作树只含本单 4 个文件。

## 三处口径（脑侧已定）

1. **`card_id` 不放 `ask` 里**：契约 `$defs/ask` 是 `additionalProperties:false` 且无此字段；放 `run_dispatch_guarded` 返回体顶层。要进 ask 必须先升契约（不划算）。
2. **`resolve_approval(card=)` 改名 `card_id=`**：仓内唯一调用方未传该参数；外部若按旧名传会 `TypeError`——属可接受的内部 API 演进，已在回执记。
3. **模型输出不作断言对象（脑侧直接改的测试修复）**：同一个 `test_live_run_completes` 第二次 flaky——上一轮改大小写不敏感，这轮模型直接回「好的」（不含 ok）。**删掉内容断言，只断言文本非空 + 结构事实**。教训：模型自然语言输出 **不可作为断言对象**，连"包含某词"都不行。

## T4 总览（四段全过）

| 段 | 内容 | 证据 |
|---|---|---|
| T4a | M1 resume + 状态按契约推进 | 42 测试；真 HTTP 14/14 |
| T4b-1a | ask + card 契约层 | 34 测试；我独立 11 样例 |
| T4b-1b | 拦截 + 双库 | 24 测试；我独立 20 断言 |
| T4b-2a | 审批闸接 chain | 6 集成（真 M1） |
| T4b-2b | 真 headless 闭环 + 卡片 ID | 3 集成（真 M1 + 真模型） |

**剩余已知项（不属于 T4）**：拦截是字面匹配，语义/别名扩展归 T6 治理；契约缺单一权威状态转移边表（待修订）；M1 无「完成/结算」端点（写回在 T7 审计链一并做）。
