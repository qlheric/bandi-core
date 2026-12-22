# Tasks: v0.5 企业私有化安全基础设施与 SDD 机器契约

- [x] 1. 实现 `v2/fde/sso_oidc.py`（D-045 OIDC HS256 JWT + 可信代理，默认关闭 fail-closed，角色与 scope 白名单映射）并接入 `v2/console/server.py`
- [x] 2. 实现 `v2/fde/secret_provider.py`（D-045 `env` / `file` / `vault_kv2` 受控密钥托管解析器）并接入 `v2/console/auth.py`
- [x] 3. 实现 `v2/fde/airgap_ops.py`（D-045 离线气隙包构建/验真 + D-047 备份与沙箱恢复演练）并接入 `scripts/fde.py`
- [x] 4. 建立 `openspec/contracts/fde-api-v0.5.schema.json` 与 `tests/unit/test_fde_contract_schema_compliance.py`（含阴性对照）
- [x] 5. 补齐 `tests/unit/test_fde_v05_sso_secrets_airgap.py`、更新 `deploy/.env.example`、`docs/self-hosted-deploy.md`、`docs/requirements-map.json`
- [x] 6. 实跑全部单测、真浏览器 E2E 与契约/凭据/制度/需求门禁，提交并推送
