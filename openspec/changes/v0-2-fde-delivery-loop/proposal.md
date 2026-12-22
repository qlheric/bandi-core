# Proposal: v0.2 FDE 真实交付闭环（写作入口 + Task↔AC 追溯链 + 飞书通知回流）

## Why

审计确认 v0.1.x 的 Client Portal 与门禁治理壳已高度成熟，但真实 FDE 现场交付主干存在三处关键断层：
1. 除演示种子 `scripts/seed_fde_demo.py` 外，缺少创建/激活 Engagement（含 D-003 准入）、起草/修订/锁定 ARD、登记/作废通用 Evidence、组装 GoLivePacket 的生产写入口（CLI + 内部 API + FDE UI）；
2. 班底执行内核（`v2/console/tasks.py`）与 FDE 交付对象（`v2/fde/`）断链，AI 员工完成的任务、commit SHA 与验收结论无法自动汇入对应 Engagement 的 AC 证据链；
3. Portal 侧客户提交 CR / 审批 AC / Go-Live 签认后，未复用班底已有飞书触达（`v2/touch/`）实时通知 FDE。

## What Changes

1. **FDE 领域写入内核（`v2/fde/writer.py`）与统一 CLI（`scripts/fde.py`）**：
   - `create_engagement`（默认 `stage="draft"`、`data_level="L3"`，可选写入 `intake` 准入元数据：`sow_ref`/`nda_ref`/`client_dri`/`compliance_path`）
   - `activate_engagement`（落实 D-003 准入硬门：缺 `nda_ref` / `sow_ref` / `client_dri` / `compliance_path` 一律拒绝激活，激活后推进至 `discovery` 并可同步写事件账）
   - `save_ard_version` / `lock_ard`（自动递增版本号、校验 AC/non_goals、锁版前校验非空并标记旧版 `superseded`）
   - `record_evidence` / `invalidate_evidence`（校验 AC 存在、拒绝重复 ID、只作废不删除、默认 `visibility="internal"`）
   - `upsert_packet`（组装 `GoLivePacket`，校验引用的 `evidence_ids` 有效且未作废）
2. **Task ↔ AC ↔ Commit SHA ↔ Evidence 追溯链（`v2/console/tasks.py` + `v2/fde/trace.py` + `v2/fde/api.py`）**：
   - `v2/console/tasks.py` 新增向后兼容可选字段 `ac_ids`（list[str]）；
   - `v2/fde/trace.py` 提供 `engagement_tasks(data_dir, engagement_id)`、`ac_task_trace(...)` 与 `promote_task_to_evidence(...)`（仅允许 `done`/`verified` 任务且绑定 `engagement_id` + `ac_ids` 转为 `internal` Evidence，附 `commit_sha`/产物引用）；
   - `v2/fde/api.py:engagement_detail` 新增派生只读字段 `linked_tasks` 与 `ac_trace`（不改 raw `engagement` 键集）。
3. **内部 Console FDE 写 API（`v2/console/fde_routes.py`）与 FDE UI 集成（`fde-ui/`）**：
   - 新增 token 保护（portal-only 404）的内部写端点：新建 Engagement、激活、建/锁 ARD、录/作废 Evidence、组装 Packet、任务转 Evidence；
   - FDE UI 补齐“新建项目 / ARD 起草与锁版 / 证据登记与任务转证据 / 关联任务展示”面板（所有写操作均受 `X-Console-Token` 保护，绝不自动发布到客户 Portal）。
4. **Portal 客户动作 → 飞书脱敏通知（`v2/portal/notifier.py`）**：
   - 客户完成 AC 审批、Go-Live 签认或提交/决策 CR 后，fail-open 发送仅含脱敏元数据（`engagement_id`、动作、对象 ID、结论）的飞书提醒；未配置飞书时静默跳过，绝不阻断 Portal 主流程，绝不泄露正文/邮箱/OTP/token。

## Out of Scope

- 不改 `vendor/**` 五份冻结契约；
- 不新增第二套 run 状态机（严守 R1）；
- 不自动发布到客户 Portal（仍需 FDE 显式点击/CLI `release publish`）；
- 不冒充真实 L3 索引验收（真实 L3 仍等待经授权脱敏数据与独立 DBA 复核）。
