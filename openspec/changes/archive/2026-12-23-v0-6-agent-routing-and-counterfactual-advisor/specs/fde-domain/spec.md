## ADDED Requirements

### Requirement: Five-Role AI Agent Capability Routing and Lifecycle Promotion (D-022 / D-024)
系统 MUST 通过 `v2/fde/agent_routing.py` 维护 D-024 五大固定岗位（`fde_lead`/`discovery_ard`/`builder`/`independent_reviewer`/`ops_handover`）与 D-022 `AgentCard` 状态机（`candidate → verified → active → degraded → retired`）；`candidate` 严禁直接跃迁为 `active` 且必须提供有效评测记录（`pass_rate >= 0.85`、`eval_suite_ref`、`reviewed_by`）方能晋级为 `verified`；自动路由与人工 pin MUST 仅选 `active` 员工、强制 `L2`/`L3` 数据仅路由至 `deployment="local"` 本地员工，并在 `independent_reviewer` 岗位强制回避 `builder` 所属模型家族（`same_family_review_forbidden`）。

#### Scenario: Candidate agent cannot skip verification or bypass cross-family review guard
- **WHEN** 尝试将 `candidate` 直接跃迁为 `active`，或将 `independent_reviewer` 路由/pin 至与 `builder_model_family` 相同的模型家族
- **THEN** 系统 MUST 拒绝并返回明确错误码（`invalid_transition` / `same_family_review_forbidden`）。
