# T20d 脑侧复核（自动路由 + 失败回退链）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-12 01:20 |
| 结论 | **通过** |

## 我亲跑的证据（重启新代码后真 HTTP + 真模型）
- `GET /api/routing` ⇒ **5 条规则**齐全（code/review/long/fast/default），链路与任务卡一致；
  `max_attempts=3`、`max_fallbacks=2`。
- 真派 `kind=fast`（`只回复数字 71`）⇒ job ok，`executor=deepseek:deepseek-flash`、`attempt=1`、
  `route=deepseek:deepseek-flash>claude:claude-fable-5-2`、**结果 71**。
- 显式 `executor=deepseek:deepseek-flash` + `kind=code` ⇒ 按**显式**执行（job ok，exec 仍是 deepseek），
  kind 只做记录 —— 与设计"显式覆盖 kind"一致。
- UI（Playwright，0 JS 报错）：2 个下拉 —— 任务类型 5 项（自动/代码/审查/长文/快速）、模型下拉
  "按任务类型自动选" + 6 档；job 列表显示 kind/attempt。
- 全量 **1208 passed + 4 skipped**（基线 1153，+55），与手报一致。

## 过程说明（为什么你看到"还没做完"）
手其实 **00:58 就已写完 RESULT-060**，但 `claude` CLI 进程**收尾时不退出**（挂住），
导致派它的 shell job 一直显示 running —— 与 2026-11-08 TASK-051 同款现象。
我已停掉挂住的进程树并自己完成验收；**活没卡住，是进程没收尾**。
**操作教训（待办）**：以后派手，看到 RESULT 落盘即可 `job_kill` + 清进程，不必等 shim 退出。

## 回退链验证口径
回退（失败→自动入队下一档）由 jobs 层 15 条测试覆盖（含上限 2 次、`fallback_of`、审计）；
真机未人为制造模型失败（避免烧额度）。如需真机演练，可做一次"指定不存在模型"的注入测试。
