# Change Proposal: v1.0.0-rc 交付预检引擎、私有化运维总册与全仓 RC 契约收口

## Why

经过 `v0.1.0 → v0.9.0` 九个里程碑的持续构建与双跨族安全收敛，班底 FDE 交付 OS 的全链路能力（建项准入、需求契约、证据链与 Portal 双签、多角色 RBAC/Scope 隔离、SSO/密钥托管/气隙打包/灾备演练、五岗位能力包与路由真派单、版本化 EvalRun、多项目经营驾驶舱、Operate 自动回归巡检与模板不可变升格）均已齐备。在封版 `v1.0.0-rc` 并进入最终双跨族总审前，还缺最后一块“面向客户现场上线前的总开关”：
1. 缺少一个统一、可机读、可放进 CI 与私有化上线脚本的**一键交付预检引擎**（`v2/fde/preflight.py` / `fde.py preflight` / `GET /api/fde/system/preflight`），汇总契约、安全、员工卡、能力包、模板库、组合健康与单项目发布就绪度；
2. 缺少一份完整收口的**私有化部署、灾备演练与回滚操作总册**（`docs/fde-privatization-operations-handbook.md`）；
3. SDD 契约需要正式升级定稿为 `openspec/contracts/fde-api-v1.0.schema.json`，并完成全仓测试矩阵实跑收口。

## What Changes

- 新增 `v2/fde/preflight.py`：8 项确定性预检（契约 Schema、SSO/秘密托管与严格私有化闸、AI 员工卡与零 `ollama:*` 校验、D-023 五岗位能力包、模板库完整性、多项目组合健康与权限隔离、部署制品与运维总册在位、以及可选单项目发布/事件链/L3 诚实度核查）。
- 接线 `GET /api/fde/system/preflight`（仅 `fde_lead`/`tenant_admin`，强制 `engagement_scopes` 校验）、`scripts/fde.py preflight`（有 fail 项退出码 2）与 `fde-ui` 安全卡片的一键预检视图。
- 定稿 `openspec/contracts/fde-api-v1.0.schema.json`，编写 `docs/fde-privatization-operations-handbook.md`，补齐红队单测并跑通全仓 `tests/unit/`、7/7 Chrome E2E、隔离 PG16 Docker 反事实冒烟与全部制度/契约/需求门禁。
