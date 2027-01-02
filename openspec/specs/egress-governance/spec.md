# egress-governance Specification

## Purpose

定义项目级持久化代码与数据出口策略、全出站通道统一拦截守卫以及面向外部 Agent 或隔离容器的洁净工作区脱敏克隆契约，确保默认严格本地且绝不承诺无法技术自证的第三方云端零留存。

## Requirements

### Requirement: Persistent Code Egress Policy Without Unprovable ZDR Claims
系统 SHALL 为每个项目维护独立侧挂持久化的代码与数据出口策略（`code_egress_policy`），默认值为 `strict_local_only`，仅允许受控枚举 `strict_local_only`、`sanitized_clone_allowed` 与 `approved_cloud_l1_only`；配置响应 MUST 显式声明不承诺且无法自证第三方云端零数据留存（ZDR），且配置文件损坏或含非法枚举时 MUST fail-closed 降级为 `strict_local_only`。

#### Scenario: Unconfigured engagement defaults to strict local only
- **WHEN** 某项目尚未写入出口策略配置并查询其生效出口策略
- **THEN** 系统 MUST 返回 `code_egress_policy="strict_local_only"`、`configured=false` 与 `zdr_claim_forbidden=true`，且不修改 `engagement.json` 字段或已有门户快照哈希

#### Scenario: Corrupt egress policy fails closed
- **WHEN** 项目的持久化出口策略文档被篡改为非法 JSON 或不在枚举内的策略名
- **THEN** 系统 MUST 将状态标记为 `corrupt` 并强制生效 `strict_local_only` 阻断所有外部出站通道

#### Scenario: Policy update requires elevated role and records event ledger
- **WHEN** `fde_lead` 或 `tenant_admin` 将某 `L1` 项目出口策略更新为 `sanitized_clone_allowed`
- **THEN** 系统 MUST 原子持久化新策略（支持 File-First 与零共享盘 HA 双模）并向项目事件账追加变更记录；普通低权限操作员尝试修改 MUST 被拒绝（HTTP 403）

### Requirement: Unified Egress Guard Across Outbound Channels
系统 SHALL 提供统一出口拦截守卫（`enforce_egress`），按“只紧不松”合并项目权威 `data_level`、已挂载插件 `requires_local_only`、持久化 `code_egress_policy` 与环境安全开关，对源码外发、外部 LLM、远程文档解析、工作区导出及外部回执入口执行统一校验。

#### Scenario: Strict local policy blocks outbound code and remote sidecars even on L1
- **WHEN** 某 `L1` 项目处于默认或显式 `strict_local_only` 策略并尝试向公网/外部 LLM、远程 Docling 或工作区外发通道发送数据
- **THEN** 统一出口守卫 MUST 拒绝放行并返回明确阻断错误码，同时对本地回环确定性执行器保持放行

#### Scenario: High data level or local-only plugin overrides permissive egress policy
- **WHEN** 某项目 `data_level` 为 `L2` 或 `L3`（或挂载了 `requires_local_only=true` 的插件），即便调用方试图设置 `approved_cloud_l1_only`
- **THEN** 系统 MUST 拒绝将非 `L1` 或本地锁定项目放宽至公网云端策略，并在出口守卫层无条件阻断任何外部出站或外部回执

#### Scenario: Explicit strict_local_only blocks inbound external CLI receipts while preserving legacy L1 compatibility
- **WHEN** 某 `L1` 项目显式配置并落盘了 `code_egress_policy="strict_local_only"` 后尝试提交 `external_cli_receipt`
- **THEN** 统一出口守卫 MUST 拒绝该外部回执；若历史未配置出口策略的 `L1` 项目仅接收不含主动源码外发的入站回执且未触发环境/插件禁令，系统 MAY 按兼容模式放行并在结果中显式标明兼容状态

### Requirement: Sanitized Clean Workspace Clone
顶层 CLI `bandi workspace-clone` SHALL 在将项目移交外部 Agent 或隔离环境前生成洁净工作区副本，物理剥离 `.git` 历史与配置、`.env` 与密钥证书、云凭据目录、数据库/转储文件、构建缓存与符号链接/目录联接，并对 fixtures/样例数据执行 PII 与密钥脱敏或整文件剥离，输出不含宿主机绝对路径的确定性 `clone-manifest.json`。

#### Scenario: Clone strips git history credentials dumps and symlinks
- **WHEN** 操作员对包含 `.git/`、`.env`、`prod.sqlite`、`id_rsa.pem`、`node_modules/` 及指向仓外的符号链接的源目录执行 `bandi workspace-clone`
- **THEN** 输出目录 MUST 不包含上述任何文件或目录，且 `clone-manifest.json` 按原因分类记录剥离数量且不包含宿主机绝对路径

#### Scenario: Fixture PII redaction and strict strip modes
- **WHEN** 源目录的 `fixtures/sample.csv` 或 `testdata/users.json` 包含手机号、邮箱或 API 密钥并分别以 `--pii-mode redact` 与 `--pii-mode strip` 执行克隆
- **THEN** `redact` 模式 MUST 将副本中敏感值替换为脱敏占位符并在清单记录命中数，`strip` 模式 MUST 直接跳过不拷贝该文件

#### Scenario: Clone rejects unsafe destination and enforces bound engagement policy
- **WHEN** 目标目录位于源工作区内部、非空，或绑定了 `strict_local_only` 项目且未获导出放行时执行 `bandi workspace-clone`
- **THEN** 命令 MUST 拒绝执行并返回非零退出码，不对目标或源目录产生半成品写入

### Requirement: Unambiguous Single-Purpose Cloud Egress Environment Flags
系统 SHALL 使用无歧义单义环境变量控制全局云端出站与未定级派发策略：`BANDI_ALLOW_APPROVED_CLOUD_L1`（`1/true/yes/on` 允许已获 `approved_cloud_l1_only` 授权的 `L1` 项目走公网出站；`0/false/off` 全局关闭所有非本地出站）与 `BANDI_REQUIRE_LOCAL_ONLY_STRICT`（`1/true/yes/on` 关闭历史无归属任务未定级豁免并强制严格私有化策略）；系统 MUST 为已弃用的双义环境变量 `BANDI_STRICT_CLOUD_DATA_LEVEL` 保留一个版本的向后兼容读取并输出明确弃用告警，消除跨模块反向语义陷阱。

#### Scenario: Single-purpose flag cleanly blocks or permits approved L1 cloud egress without cross-module inversion
- **WHEN** `BANDI_ALLOW_APPROVED_CLOUD_L1=0` 且 `BANDI_REQUIRE_LOCAL_ONLY_STRICT=1` 同时配置，并分别通过 `preflight` 检查与 `egress_guard.enforce_egress` 评估 `L1 + approved_cloud_l1_only` 项目出站
- **THEN** `preflight` MUST 判定严格私有化策略生效（`pass`），且 `enforce_egress` MUST 一致阻断非本地出站，两处模块不再产生相互矛盾的语义解释

#### Scenario: Synchronous AC worker dispatch enforces unified egress guard without bypass
- **WHEN** 调用方通过 `v2/fde/ac_worker.py` 的同步 `dispatch_ac_run` 路径派发非本地执行器或外部回执，且项目出口策略或全局环境开关禁止出站
- **THEN** 系统 MUST 经过 `egress_guard.enforce_egress()` 统一校验并 fail-closed 拒绝派发，严禁绕过出口守卫执行
