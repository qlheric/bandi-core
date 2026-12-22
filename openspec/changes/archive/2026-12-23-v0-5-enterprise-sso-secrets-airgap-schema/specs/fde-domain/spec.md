## ADDED Requirements

### Requirement: Enterprise OIDC/SSO Identity Mapping Adapter (D-045)
系统 MUST 通过 `v2/fde/sso_oidc.py` 提供默认关闭（fail-closed）的私有化 SSO 身份映射适配器；启用 `oidc_hs256` 模式时 MUST 常量时间校验 HS256 JWT 签名、`iss`、`aud`、`exp`、`nbf` 并硬拒绝 `alg=none` 及未在白名单内的角色声明，解析成功后产出标准 `ActorContext`（自动继承角色 SoD 与 `engagement_scopes` 项目级隔离）。

#### Scenario: JWT alg=none or expired token rejected fail-closed
- **WHEN** 请求携带 `alg=none`、篡改签名、已过期或角色不在内部白名单的 `Authorization: Bearer` 令牌
- **THEN** `resolve_sso_actor` MUST 返回 `None`，服务端返回 401 `unauthorized`。

### Requirement: Controlled Secret Provider (Env / File / Vault KV2) (D-045)
系统 MUST 通过 `v2/fde/secret_provider.py` 为私有化部署提供统一秘密解析接口，支持 `env`、Docker/K8s Secret 挂载 `file` 与 HashiCorp `vault_kv2` 后端；缺失配置、路径非法或 Vault 请求失败时 MUST fail-closed 抛出 `SecretProviderError`，且异常与日志中绝不回显明文秘密或 Vault Token。

#### Scenario: Vault failure fails closed without leaking token
- **WHEN** `vault_kv2` 后端返回 403/404 或网络不可达
- **THEN** 系统 MUST 抛出 `SecretProviderError` 且异常文本不包含 `VAULT_TOKEN` 或明文密钥。

### Requirement: Air-Gapped Installer Bundle and Backup Restore Drill (D-045 / D-047)
系统 MUST 通过 `v2/fde/airgap_ops.py` 提供离线气隙部署包构建与独立验真（逐文件与整包 SHA-256、防 Zip Slip/Zip Bomb、严禁夹带 `.env`/私钥/`var/` 客户数据），以及一致性数据备份与沙箱恢复演练（验证 `events.jsonl` 哈希链、Portal 快照与 `SolutionManifest`，绝不覆盖源生产目录）。

#### Scenario: Tampered backup or airgap bundle fails verification
- **WHEN** 离线气隙包或数据备份包内任一成员被篡改字节或夹带路径穿越条目
- **THEN** `verify_airgap_bundle` / `verify_and_restore_drill` MUST 拒绝并返回明确失败状态。

### Requirement: Machine-Executable JSON Schema Contract Compliance (SDD)
系统 MUST 在 `openspec/contracts/fde-api-v0.5.schema.json` 维护核心 FDE API 投影的 JSON Schema 契约，并通过自动化契约测试校验真实 `engagement_detail` 输出符合契约且畸形载荷必被拒绝。

#### Scenario: Missing required field fails JSON Schema contract check
- **WHEN** 契约校验输入缺少 `engagement`、`realism_ladder` 或 `change_quota` 必填字段，或包含非法枚举值
- **THEN** JSON Schema 校验器 MUST 抛出 `ValidationError`。
