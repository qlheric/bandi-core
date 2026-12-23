## ADDED Requirements

### Requirement: Unified Delivery and Strict Privatization Preflight Gate (v1.0.0-rc · D-038 / D-045 / D-047)
系统 MUST 通过 `v2/fde/preflight.py`、`GET /api/fde/system/preflight`（仅 `fde_lead`/`tenant_admin`）与 `scripts/fde.py preflight` 提供只读、确定性、fail-closed 的一键上线预检报告，覆盖 8 项核心核查（`v1.0` JSON Schema 契约、`sso_and_secrets`、AI 员工卡完整与零 `ollama:*` 残留、D-023 五岗位能力包、模板库完整性、私有化部署制品与运维总册、组合健康及可选单项目发布就绪度与 `events.jsonl` 哈希链）；在 `strict_privatization=true` 模式下，主令牌来自本地默认文件或 SSO 未配置完整 MUST 判 `fail`（`ready=false`，CLI 退出码 `2`）；预检报告 MUST 绝不回显明文令牌/密钥，严格遵守操作员 `engagement_scopes` 边界，并诚实暴露 `l3_acceptance` 状态。

#### Scenario: Strict privatization preflight fails closed without secrets/SSO and blocks out-of-scope access
- **WHEN** 在缺失环境变量/Secret 文件主令牌或未启用 OIDC/SSO 时执行 `fde.py preflight --strict-privatization`，或 `scoped` 操作员请求越界项目的 `/api/fde/system/preflight?engagement_id=...`
- **THEN** 预检 MUST 返回 `ready=false` 与 CLI 退出码 `2`（且报告绝不包含明文密钥），越界 HTTP 请求 MUST 返回 403 `engagement_scope_forbidden`。
