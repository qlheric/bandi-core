# Change Proposal: v0.5 企业私有化安全基础设施（OIDC/SSO、受控密钥托管、离线气隙包与备份恢复演练）及 SDD 机器契约

## Why

在 `v0.4.0` 覆盖完整 FDE 交付业务生命周期后，当前阶段暂不接入真实客户试点，最适合把《班底 FDE 产品决策台账》中与企业私有化落地（`D-045`、`D-047`）及 SDD 机器可执行契约（审计报告 §7 剩余半达标项）补齐：
1. **OIDC / SSO 企业身份映射（D-045）**：支持受控 `Authorization: Bearer <jwt>`（默认关闭 fail-closed，HS256 验签 + `iss`/`aud`/`exp`/`nbf` 校验 + 拒绝 `alg=none` + 角色与 `engagement_scopes` 白名单映射），无缝衔接既有多 FDE 角色与项目级隔离。
2. **受控密钥托管适配器（D-045 Vault/KMS）**：提供统一、零明文日志的秘密解析器（`env` / Docker-K8s `file` 挂载卷 / HashiCorp `vault_kv2` HTTP API），接入 Console 主令牌加载链，fail-closed 不回退。
3. **离线气隙安装包与备份可恢复演练（D-045 / D-047）**：支持打包和离线验真 air-gapped 交付包（严禁夹带 `.env`/密钥/`var/` 客户数据），以及跨进程一致性备份 + 沙箱恢复演练（校验事件链哈希、Portal 快照指针与 SolutionManifest，绝不覆盖生产目录）。
4. **SDD 机器可执行 JSON Schema 契约**：提供 `openspec/contracts/fde-api-v0.5.schema.json`，对 `engagement_detail` 与关键领域投影做双向确定性校验，且配阴性对照证明契约门禁真能红。

## What Changes

- 新增 `v2/fde/sso_oidc.py`（D-045）：纯标准库 OIDC HS256 JWT / 可信代理身份解析，默认 `disabled` fail-closed，接入 `v2/console/server.py` 读写鉴权链。
- 新增 `v2/fde/secret_provider.py`（D-045）：`env` / `file` / `vault_kv2` 受控秘密解析器，接入 `v2/console/auth.py`。
- 新增 `v2/fde/airgap_ops.py`（D-045 / D-047）：离线气隙安装包构建与验真 + 一致性备份与独立沙箱恢复演练，接入 `scripts/fde.py` 子命令（`airgap-build`/`airgap-verify`/`backup-create`/`backup-drill`）。
- 新增 `openspec/contracts/fde-api-v0.5.schema.json` 与 `tests/unit/test_fde_contract_schema_compliance.py`（SDD 机器契约校验 + 阴性对照）。
- 新增 `tests/unit/test_fde_v05_sso_secrets_airgap.py`，更新 `deploy/.env.example`、`docs/self-hosted-deploy.md`、`docs/requirements-map.json`。

## Impact

- 不触碰 `vendor/**`，不改变 `l3_acceptance=false` 诚实口径，不引入第三方运行时依赖。
