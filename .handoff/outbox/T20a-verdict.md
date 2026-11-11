# T20a 脑侧复核（派活排队 FIFO）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-11 14:10 |
| 结论 | **通过** |

## 我亲跑的证据（重启新代码后真 HTTP + 真 dsh headless）
- 连派 3 条（`只回复数字 2/4/6`）⇒ 全部 **202**，位次 **1 / 2 / 3**。
- 轮询：三条**严格串行**（9639 running → ok 后 280f running → ok 后 00b0 running → ok）。
- 最终：`963956 … ok 30,637 ms result=2`、`280fff … ok 19,240 ms result=4`、`00b0ec … ok 42,894 ms result=6`
  —— **完成顺序 = 提交顺序**，答案也对。
- 手报：队列上限 20（第 21 条 429）、重启遗留 queued → `failed(queue_lost_on_restart)` + `job.recovered` 审计、
  取消只许 queued；Playwright 页面显示"已入队，第 2 位/排队中（第 1 位）"、0 JS 报错。

## 说明（不是缺陷）
- 位次会随队列前进而变化（未存固定 `submitted_seq`）；
- 重启后遗留 queued **不自动重跑**（按任务卡口径，要重派）。
