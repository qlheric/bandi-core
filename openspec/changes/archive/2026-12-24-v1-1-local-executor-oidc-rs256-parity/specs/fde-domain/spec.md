## ADDED Requirements

### Requirement: Private Isolated Local OpenAI-Compatible Worker Bridge (v1.1.0 · D-007 / TASK-059)
系统 MUST 通过 `v2/fde/local_executor.py` 为 `worker:local-*` 执行器提供私有化本地 OpenAI-compatible 推理执行桥与只读 `/v1/models` 健康探针，并接入 `ConsoleApp._make_job_worker`；端点校验 MUST fail-closed 拦截公网主机、已知云端模型域名、云元数据地址（`169.254.0.0/16`）、内嵌凭据 URL 与已退役 `ollama:*`，默认仅允许回环地址（仅在显式配置白名单时允许 RFC1918 私网地址），且绝不执行模型返回文本中的任意命令或泄露 API 密钥。

#### Scenario: Local L3 worker executes against private loopback OpenAI-compatible endpoint while cloud endpoints fail closed
- **WHEN** L3 任务经 `worker:local-qwen-airgap` 指向回环 `http://127.0.0.1:<port>/v1` 执行，或尝试将本地执行器配置指向 `https://api.openai.com/v1` / `http://169.254.169.254/v1`
- **THEN** 回环私有端点 MUST 正常完成推理并返回结构化结果（及隔离工作区内只读输出产物），任何公网/云端/元数据端点 MUST 被 fail-closed 拒绝并返回 `unsafe_endpoint`。

### Requirement: Enterprise OIDC RS256 JWKS Verification and Startup Secret Bridge (v1.1.0 · D-045)
系统 MUST 在 `v2/fde/sso_oidc.py` 中提供纯标准库 `BANDI_SSO_MODE=oidc_rs256` 非对称验签（支持离线静态 JWKS 文件 `BANDI_SSO_JWKS_FILE` 与受控 HTTPS/回环 JWKS URL `BANDI_SSO_JWKS_URL`、`kid` 精确匹配、>=2048 位 RSA 模长硬门与严格抗 `alg=none`/HS256 算法混淆）；同时 MUST 通过 `v2/fde/secret_provider.py` 与 `v2/console/auth.py` 打通 `env` / `secret_file` / `vault_kv2` 启动期主令牌与 SSO 密钥加载（失败即 fail-closed，绝不静默降级为本机明文文件）。

#### Scenario: RS256 token verified by offline JWKS while alg confusion and weak keys are rejected
- **WHEN** 使用 2048 位 RSA 私钥签发带 `kid` 的 RS256 JWT 并通过 `BANDI_SSO_JWKS_FILE` 鉴权，或尝试用 `HS256`/`alg=none`/弱密钥/篡改载荷绕过
- **THEN** 合法 RS256 令牌 MUST 解析出对应角色与 `engagement_scopes` 的 `ActorContext`，全部伪造或混淆令牌 MUST 被 fail-closed 拒绝返回 `None`。

### Requirement: Full HTTP, CLI, Preflight, and UI Parity for Two-Party Review and EvalRun Evidence (v1.1.0)
系统 MUST 提供 `POST /api/fde/engagements/{eid}/eval-runs/{run_id}/record-evidence`、CLI 子命令（`eval-record-evidence`、`template-review`、`local-probe`、`preflight --probe-local-llm`）及 `fde-ui` 对应操作面板（`TemplateLifecyclePanel` 两阶段复核签认与严格模式勾选、`EvidenceView` EvalRun 一键补登记内部证据），确保全部终审加固能力在 HTTP、CLI 与前端工作台口径完全一致。

#### Scenario: Operator completes two-party review and standalone EvalRun evidence promotion via HTTP and CLI
- **WHEN** 独立复核人通过 `template-review` 或 `/api/fde/catalog-lifecycle/review` 签认后由发起人启用 `require_verified_review` 升格，或通过 `eval-record-evidence` / `/eval-runs/{run_id}/record-evidence` 为已验真全通批次补登记 AC 证据
- **THEN** 模板升格 MUST 记录 `verified_two_party` 与 64 位凭证摘要，补登记证据 MUST 锚定 `ard_version`/`ac_digests` 且对未全通/篡改批次返回 409。
