# 班底 · 月度能力报告索引

> 汇报人：DSH（大脑侧）。用途：向老大汇报「AI 员工能力底座」的月度增量（技能库 / 工具链 / 插件 / 版本矩阵）。
> 节奏：每月 1 日 09:00 由 DSH 定时任务自动生成并落库；失败必须在报告里写「未完成 + 原因 + 时间」，不许编。
> 归属：属于「大脑」的文档产出，不改班底业务代码；只提交 `docs/reports/` 下文件。

## 执行方式（2026-11-08 接上定时器）

- **定时任务**：DSH 内置调度器 `schedule-703dd43b-e5e7-4ea2-b19e-9407b05fe668`（RRULE `FREQ=MONTHLY;BYMONTHDAY=1`，`Asia/Shanghai` 09:00，下一次 2026-12-01）。
- **生成依据**：本文件 + 最新一期报告 + `_模板-月度能力报告.md`。
- **验收三个数**（必须写进报告）：`build-catalog.py --measure` 字符数（≤20,000）、`check-drift.py` exit 0、AgentSkills commit sha。
- **失败处理**：定时任务若拿不到数据/推不出去，必须在报告里写「未完成 + 原因 + 时间」，并在会话里明说；**不许静默、不许编数字**。
- **撤销**：删除该 schedule 即可（`schedule_edit action=delete`）。

| 月份 | 报告 | 一句话 |
|---|---|---|
| 2026-11 | [java-capability-2026-11.md](java-capability-2026-11.md) | 首版 Java/Spring 能力底座交付（stack-decider + 123 技能 + JDK21/Maven），并定下月度增量机制 |
