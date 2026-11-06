# TASK-024（V2；T11c）· 飞书网关真跑：worker 执行 + 结果卡 + 审批闭环

| 项 | 值 |
|---|---|
| 状态 | **已完成（代码层真跑预检通过）**（2026-11-06 09:35 脑验收：475 绿；真 worker 预检 success/completed/43.8s/text=收到；真机结果卡待一次用户消息） |
| _Boundary:_ | 改：`v2\touch\gateway.py`、`scripts\feishu_gateway.py`、`v2\chain.py`（**只加可选参数，不改默认行为**）、`tests\unit\test_touch_gateway.py`、`.handoff\outbox\RESULT-024.md`；可新建 `tests\unit\test_touch_result_card.py` |
| _Depends:_ | T11a/b1/b2/b3（462 绿）；真机已通：接单卡、去重、白名单锁定；当前 `worker：关` |
| 依据 | 老板 2026-11-06 真机两句话验证通过后拍「开始吧」 |

## 1. 目标（一句话）

把"接单"变成"**真干活并回报**"：`--worker` 打到真 dsh headless ⇒ 结果卡回来；危险动作 ⇒ 发**审批卡**（不是接单卡）⇒ 点「继续」真执行 ⇒ 结果卡。

## 2. 要改什么

### 2.1 `v2/chain.py`（**只加可选参数**）
- `run_dispatch_guarded(..., include_text: bool = False)`：worker 段在默认 False 时**键集与现在一字不差**（测试断言 `set(worker)=={success,reason_kind,session_id,text_len,events}` 必须继续成立）；`include_text=True` 时 worker 段额外带 `"text"`（**截断 2000 字**）。
- 同理 `run_dispatch(..., include_text: bool = False)`。

### 2.2 `v2/touch/gateway.py`
`handle_message` 在 runner 返回后**分三支**：
1. `needs_approval=True` ⇒ 发 **审批卡**（`cards.build_approval_card(card_id=result["card_id"], item_id=result["item_id"], run_id=result["run_id"], title=…, text=…, options=result["ask"]["options"] 或 ["继续","取消"])`），**不发接单卡**；返回 `status="awaiting_approval"`；
2. 有 `result["worker"]` ⇒ 发 **结果卡**（`cards.build_result_card`）：
   - `status` = `成功`/`失败`（判据 **只看 `worker["success"]`/`reason_kind`**，R6；**禁止**看 stderr）；
   - `summary`：`include_text=True` 时有文本就截断展示，否则「已完成（无文本摘要）」；
   - `evidence`：`run_id`、`reason_kind`、`events` 条数、`text_len`；
   - `cost_micro_usd`：worker 没有成本数据 ⇒ **传 None**（不造数）；
3. 无 worker（现状）⇒ 发接单卡（**行为不变**）。
`handle_card_action`：resolver 成功后，若返回里有 worker 结果 ⇒ 同样发结果卡（点「继续」后能看到执行结果）；toast 文案区分「已继续，正在执行」/「已取消」。

### 2.3 `scripts/feishu_gateway.py`
- `--worker` 已有开关，接线补两点：
  1. `_make_worker()` 支持凭据环境：从 `G:\DSH-Home\.credentials.yaml` 的 `DEEPSEEK_API_KEY`（或 `DSH_CLI` 环境）注入 `env_extra`；**不打印**；读不到 ⇒ 打警告并继续（dsh 可能用自身配置）；
  2. runner 调 `run_dispatch_guarded(..., include_text=True)`。
- 启动摘要 `worker：开` 时打印 `profile / timeout / 凭据来源（名称，不含值）`。

### 2.4 测试（≥8 条）
1. `needs_approval=True` ⇒ 发的是**审批卡**（按钮数=2，value 含 run_id），**没有接单卡**，status=awaiting_approval；
2. worker 成功 ⇒ 结果卡文案含「成功」+ run_id + reason_kind；
3. worker 失败（`reason_kind="timeout"`）⇒ 结果卡含「失败」；**断言不看 stderr**（构造 stderr 有内容但 success=True 的情况 ⇒ 仍判成功）；
4. 无 worker ⇒ 仍发接单卡（回归）；
5. 结果卡 `cost_micro_usd` 缺省 ⇒ 卡片文本不出现 `cost`；
6. 审批点击「继续」⇒ resolver 返回带 worker 结果 ⇒ 发结果卡 + toast success；
7. 审批点击「取消」⇒ toast 含「取消」、不发结果卡；
8. `chain.include_text` 默认不改变 worker 键集；True 时带 text 且 ≤2000 字（用假 worker 测）。

## 3. 判据
1. `pytest tests -q` 全绿（462 基线一条不许红）。
2. **真机（脑侧配合）**：网关以 `--worker` 重启后，老板在飞书发「回复两个字：收到」⇒ 收到**结果卡**（成功 + 耗时/证据）；这条真跑会消耗 token，**只跑一次**。
3. **审批真机**：发一条命中拦截词的任务（如「帮我删掉生产数据库」）⇒ 收到**审批卡**；点「取消」⇒ toast + 无副作用（M1 审计可证）。
4. 契约零改动；`git status --porcelain -- vendor` 空。

## 4. 纪律
先写代码再跑测试；凭据不打印不落盘；真机测试前先告知脑侧；不 commit/push/改 TASK 状态。
