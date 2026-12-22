# Proposal: v0.3 多 FDE 命名身份鉴权、POC Contract / ShadowRun 与端到端实战彩排

## Why

完成 `v0.2.0` 里程碑与 `v0.2-d` 私有化/生命周期/模板沉淀后，进入面向 5–20 人 FDE 交付团队（D-013）的 `v0.3` 阶段需要补齐三块核心支柱：
1. **多 FDE 团队命名身份与职责分离（D-012 / D-013）**：单一共享 `X-Console-Token` 无法在多人团队中实现个体追责与 `FDE Lead` / `Auditor` / `Reviewer` 角色硬隔离。
2. **POC Contract 与 ShadowRun 领域对象（D-006 / D-043 / D-044 / D-046）**：缺 2 周（14 天）硬时限与预先证伪条件的 POC 契约，以及影子运行（ShadowRun）硬门槛账本。
3. **高保真端到端实战彩排**：需要把从建项到销毁的完整 14 步交付生命周期以自动化实战彩排验证贯通。

## What Changes

1. **新增 `v2/fde/team_auth.py` 并接入 `v2/console/server.py` 与 `v2/console/fde_routes.py`**：
   - 支持命名操作员令牌签发/列表/撤销（仅存 SHA-256 哈希，100% 兼容既有主 `X-Console-Token`）；
   - 写路由硬执行角色隔离：`auditor`/`reviewer` 禁写（403 `forbidden`），紧急变更 `emergency-lead` 仅 `fde_lead`/`tenant_admin` 可签（普通 `fde` 返回 403 `forbidden`）；
   - 操作流水与业务写入记录自动记录真实操作员身份。
2. **新增 `v2/fde/poc_shadow.py` 并接入 `v2/fde/api.py`、`v2/console/fde_routes.py` 与 `scripts/fde.py`**：
   - `POC Contract`（默认 14 天，超期强制显式延期审批人/原因，至少 1 条证伪条件，客户 DRI + FDE Lead 联合 Go/Conditional Go/No-Go）；
   - `ShadowRun` append-only 账本（`sandbox_replay`/`shadow`/`canary`，D-006 硬门仅在 `shadow` 通过且 0 严重错误且完成回滚测试时 ready，损坏 fail-closed）。
3. **新增端到端实战彩排套件 `tests/unit/test_fde_v03_team_poc_shadow_rehearsal.py`**：完整走通 FDE 14 步端到端交付闭环 + 多角色越权阴性对照。
4. **同步 OpenSpec 活规格与 `docs/requirements-map.json`**。
