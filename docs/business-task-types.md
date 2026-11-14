# 非开发业务任务（报表 / 总结 / 产品分析 / 调研）

## 为什么补

原任务模型偏开发：`implement/test/fix/integrate` 之外只有 `general`。报表、总结、产品分析、调研不是“代码任务”，不应被写权限、分支/合并、开发验收口径硬套。

## 新任务类型

| 类型 | 典型输入 | 典型产物 | 默认执行者 | 是否需要写代码 |
|---|---|---|---|---|
| `report` | 数据源/指标口径/时间范围 | 报表文件、图表、口径说明 | worker / Codex（可写文件） | 否 |
| `summary` | 会议/项目/事件材料 | 摘要、行动项、结论 | Claude/Kimi（只读分析） | 否 |
| `analysis` | 产品/用户/竞品/指标 | 分析文档、假设、证据 | Claude/Kimi / Codex | 否 |
| `research` | 问题、范围、来源要求 | 调研报告、引用、开放问题 | Claude/Kimi（只读） | 否 |

`implement/fix/integrate` 仍要求写能力；`test` 仍要求只读能力。Agent dispatch 现在按任务类型校验：
- 只读 Agent（Claude/Kimi）接开发类型 ⇒ 400；
- 非只读 Agent（Hermes/OpenCode）接 test ⇒ 400；
- 报表/总结/分析/调研不受开发写权限限制。

## 交付与验收

- 统一走 `Result Envelope`：`summary / verdict / artifacts / commands / context_delta`。
- 非开发产物用 `artifacts` 指到产物中心（文件/链接/hash），**不强制进 MergeQueue**。
- 验收仍按四权：执行者不能自验/自签；Lead 验收后才 done。
- 调研必须带出处；报表必须带口径与时间范围；总结必须带行动项；分析必须带假设与证据。

## 记忆

- 任务结束的决策/事实进 repo 候选；
- 项目结束整理为全局候选；
- 可复用方法沉淀为 `playbook`，不要只存一份报告。

## 还没做

- 报表模板/图表生成器；
- 调研的来源质量评分；
- 非开发产物的专用预览器；
- 业务类型的专属 acceptance checklist。
