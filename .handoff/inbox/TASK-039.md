# TASK-039（V2；T13-3c）· 结果卡补「耗时 + tokens」+ 审批卡超时提醒

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-07 03:10 脑验收：24 新测试；全量 642+4skip+1 已知漂移红（T13-3 修）；缺值不显示已确认） |
| _Boundary:_ | 改：`v2\touch\cards.py`（仅 `build_result_card` 及新增 helper）、`v2\touch\gateway.py`、`scripts\feishu_gateway.py`（新增配置项）、`tests\unit\test_touch_cards.py`、`tests\unit\test_feishu_gateway.py`（或对应既有测试）、`.handoff\outbox\RESULT-039.md` |
| _Depends:_ | T11 全链真机（604+3skip 基线，当前 V2 619+4skip）；T13-2b（三常驻） |
| 依据 | 老板体验：结果卡只回文字，看不到"花了多久/多少 token"；审批卡点开后如果忘了点，**没有任何再提醒** |

## 1. 要交付什么

### 1.1 结果卡补两项（**取不到就不显示，绝不造数**）
- `build_result_card(...)` 增加可选 `tokens: int | None`、`duration_s: float | None`；
- 卡片正文追加一行（有值才加）：`耗时 37.4s · 用量 19,618 tokens`（千分位；耗时一位小数）；
- 网关在 worker 完成后：`duration_s` = 网关侧实测（run 开始→worker 结束）；`tokens` = **best-effort** `GET M1 /runs/{run_id}` 的 `budget.used_tokens`；
  - M1 不可达/字段缺失 ⇒ 传 `None`（卡片不显示该行），**不许填 0**；
- 测试：有值显示/None 不显示/千分位/耗时格式/缺字段不崩。

### 1.2 审批卡超时提醒（每张卡最多提醒 1 次）
- 网关内后台线程（daemon，随网关启停）每 60s 扫 `var/feishu-approvals.jsonl`（或既有审批状态文件）里 `pending` 且**创建超过 `--approval-remind-minutes`（默认 15）**的卡；
- 每条只提醒一次：发送「审批卡提醒（原审批卡仍在等你）」卡（复用 `build_approval_card` 或新增轻量提醒卡），并记 `reminded_at`（**幂等键：card_id + reminded_at 为空**）；
- 已 approved/rejected/expired 的不提醒；
- 线程崩溃不许拖垮网关（try/except + 日志）；
- 测试（假时钟，不真等）：过期阈值内不提醒/超阈值提醒一次/第二次扫描不再提醒/已决策不提醒/时间源可注入。

### 1.3 配置
- `scripts\feishu_gateway.py start` 新增 `--approval-remind-minutes`（默认 15，0 = 关闭）；启动摘要里打印。

## 2. 判据
1. `pytest tests -q` 全绿（619+4skip 基线不许红）。
2. 新增测试 ≥10 条，逐条贴名与结果。
3. 卡片文本断言（不依赖真机）：含 `tokens` 时不出现 `0 tokens`（缺值必须整行不显示）。
4. 契约零改动；`git status` 只涉及上述文件 + 回执。
5. **真机**（脑侧）：发一条任务 ⇒ 结果卡出现「耗时/用量」行；发一条被拦任务不点 ⇒ ≥15 分钟后收到提醒（或临时把阈值设 1 分钟验证）。

## 3. 纪律
先写代码再跑测试；**不许造数**（缺 tokens 就不显示）；不改日报/审批主流程语义；不 commit/push/改 TASK 状态。
