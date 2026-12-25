# 飞书长单压测与修复记录（2026-11-18）

## 结果

- 任务：`task_cd5c868203`（飞书【班底长单 · 代码审计】）
- M1 run：`run_29d989be-cba4-4e5a-b75b-5a653165390a`
- 开始：2026-11-18 03:32:15；worker 结束：03:47:17
- 耗时：**900.9s**；结果：`failed` / `tool_error`；报告仍生成：
  `docs/reports/bandi-long-audit-20261118.md`（38,983 bytes）
- 任务账原本停在 `todo`（只有 created/assigned），已补 `started → failed`，当前 `blocked`，run_id 已绑定。

## 本次修的两个真 bug

1. **失败没回写任务账**：`v2/touch/gateway.py` 的 runner 异常分支只发错误文本，不写任务事件；长单超时后任务一直 `todo`。
   - 修：worker 开始写 `started`；runner/retry 异常写 `failed`（带 task_id/run_id）。
   - 测试：`tests/unit/test_touch_gateway.py`（71→72 通过）。
2. **超时被判成 tool_error 且会自动重试**：`v2/worker/headless.py` 超时只把 success 置 false，reason_kind 仍为空；`scripts/feishu_gateway.py` 对所有失败自动重试。
   - 修：超时显式 `reason_kind="timeout"`；网关遇到 timeout 不自动重试。
   - 测试：`tests/unit/test_worker_headless_timeout.py`。

## 审计报告已指出的后续 blocker（未在本次修）

报告 `docs/reports/bandi-long-audit-20261118.md` 的 P0-1/P0-2/P0-3：

- 飞书 replay 用原 message_id 重放会被去重吃掉，静默丢单；
- 超时/未知结果的重试边界仍需继续收口（本次已堵 timeout 自动重试）；
- R6 制度层白名单与本地 Agent 真实判定仍有缺口。

## 验证

`test_touch_gateway.py + test_worker_headless_timeout.py` = **72 passed**；`verify.py` 制度 **5/5**、运行 **4/4**。网关已重启，WS 已恢复。
