# Tasks: v0.2 FDE 真实交付闭环

## 1. FDE 生产写入内核与统一 CLI
- [ ] 1.1 实现 `v2/fde/writer.py`：新建 Engagement（含 `intake` 准入元数据）、D-003 Draft→Active 激活硬门、ARD 版本创建/锁定、Evidence 录入/作废、GoLivePacket 组装
- [ ] 1.2 实现统一 CLI `scripts/fde.py`（create / activate / ard-save / ard-lock / evidence-add / evidence-invalidate / packet-save / promote-task）
- [ ] 1.3 补充单测 `tests/unit/test_fde_writer.py`（正例 + D-003 缺件拒绝 + 锁版覆盖旧版 + 重复/无效引用拒绝 + CLI 退出码）

## 2. Task ↔ AC ↔ Commit SHA ↔ Evidence 追溯链
- [ ] 2.1 在 `v2/console/tasks.py` 增加向后兼容可选字段 `ac_ids`（`create_task` / `append_event`）
- [ ] 2.2 实现 `v2/fde/trace.py`：`engagement_tasks`、`ac_task_trace`、`promote_task_to_evidence`（仅允许 `done`/`verified` 任务转内部证据，绝不自动公开/自动发布）
- [ ] 2.3 在 `v2/fde/api.py` 的 `engagement_detail` 增加只读派生字段 `linked_tasks` 与 `ac_trace`（不改 raw `engagement` 键集）
- [ ] 2.4 补充单测 `tests/unit/test_fde_trace.py`

## 3. 内部 Console FDE 写 API 与前端工作台集成
- [ ] 3.1 在 `v2/console/fde_routes.py` 新增 token 保护（portal-only 404）的建项/激活/ARD/Evidence/Packet/任务转证据 POST 端点
- [ ] 3.2 在 `fde-ui/src/`（`types.ts`、`api.ts`、`ListView.tsx`、`ArdView.tsx`、`EvidenceView.tsx`、`OverviewView.tsx`）接入建项、ARD 录入/锁版、证据录入、关联任务与任务转证据
- [ ] 3.3 补充 API 与静态守护测试

## 4. Portal 客户动作 → 飞书脱敏通知
- [ ] 4.1 实现 `v2/portal/notifier.py`（fail-open、仅发脱敏元数据、零 token/OTP/正文泄露）并接入 AC / Go-Live / CR 写路径
- [ ] 4.2 补充单测 `tests/unit/test_portal_notifier.py`（配置开启发送、未配置静默跳过、发送异常绝不阻断 Portal 写入、无 PII/token 泄露）

## 5. SDD 归档与全量验证
- [ ] 5.1 更新 `docs/requirements-map.json`、`docs/signoff.json` 与 OpenSpec 规格
- [ ] 5.2 亲跑 `verify.py --level policy`、`check_contract_drift.py`、`touchstone.py`、`dev_gate.py --only requirements` 与全量 FDE/Portal 单测
