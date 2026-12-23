# Release v1.1.0 — 私有化本地模型执行器桥、企业 OIDC RS256/JWKS 与全量 CLI/UI 对齐

- **日期**：2026-12-24
- **分支 / 基线**：`master`（承接 `v1.0.0` GA `3e36110` 与文档同步 `1c4e14e`）
- **定位**：落实方案 1（生产可执行与企业接入收口），补齐 L2/L3 本地隔离推理执行器的最后一公里、政企主流非对称 OIDC `RS256`/JWKS 验签、Vault KV2/File 启动期密钥桥接，以及 `v1.0.0` GA 终审加固能力在 HTTP / CLI / `fde-ui` / `preflight` 的全量对齐。

---

## 1. 本版核心交付

1. **私有化本地隔离模型执行器桥（`v2/fde/local_executor.py` + `v2/console/server.py`）**
   - 将 `ConsoleApp._make_job_worker` 中所有 `worker:local-*` 执行器直接接入纯标准库 OpenAI-compatible 推理适配器（兼容私有化部署的 vLLM / SGLang / llama.cpp），支持 `/v1/chat/completions` 确定性推理与只读 `/v1/models` 连通探针。
   - **D-007 & SSRF 硬边界**：默认仅放行回环地址（`127.0.0.1` / `localhost` / `::1`）；仅在显式开启 `BANDI_LOCAL_LLM_ALLOW_PRIVATE_NET=1` 或登记 `BANDI_LOCAL_LLM_ALLOWED_HOSTS` 时放行 RFC1918 私网；任何情况下均 fail-closed 拦截公网 IP、已知公有云模型域名、云元数据地址（`169.254.0.0/16` 与 `::ffff:169.254.169.254`）、内嵌凭据 URL 与已退役的 `ollama:*`（TASK-059）。
   - 严禁执行模型输出中的任意命令；隔离工作区传入 `cwd` 时，校验 `.bandi` 不越界后原子写入 `.bandi/local-worker-output.md`，可直接接入确定性 `EvalRun` 断言验真。
2. **纯标准库企业 OIDC `RS256` / JWKS 与启动期密钥桥接（`v2/fde/sso_oidc.py`、`v2/fde/secret_provider.py`、`v2/console/auth.py`）**
   - 新增 `BANDI_SSO_MODE=oidc_rs256`：零第三方密码学依赖实现 RFC 7515 / RFC 7517 / RFC 8017 EMSA-PKCS1-v1_5 SHA-256 常量时间验签，并与本机 `OpenSSL 3.0.17` 真实 RSA-2048 签名完成字节级交叉验真。
   - 同时支持离线气隙静态 JWKS 文件（`BANDI_SSO_JWKS_FILE`）与受控 HTTPS/回环 JWKS URL（`BANDI_SSO_JWKS_URL`，含 TTL 缓存与限速 `kid` 轮换刷新）；硬拒 `alg=none`、HS256 算法混淆与 `< 2048` 位弱 RSA 公钥。
   - 新增 `secret_provider.resolve_console_master_token` 与 `resolve_managed_secret`：`v2/console/auth.py` 支持按 `env → secret_file → vault_kv2`（`BANDI_CONSOLE_TOKEN_VAULT_PATH`）顺序启动加载主令牌，Vault 失败即 fail-closed 拒降级；`oidc_hs256` 与 `trusted_proxy` 同步支持 `*_FILE` / Vault 秘密加载。
3. **HTTP / CLI / Preflight / `fde-ui` 全量对齐**
   - **HTTP**：新增 `POST /api/fde/engagements/{eid}/eval-runs/{run_id}/record-evidence`（保持 `fde_routes.py` 维持 988 行 `< 1000`）；`GET /api/fde/system/preflight` 支持 `?probe_local=1` 可选只读本地模型运行时探针。
   - **CLI（`scripts/fde.py`）**：新增 `eval-record-evidence`、`template-review`、`local-probe`，`template-promote` 新增 `--require-verified-review`，`preflight` 新增 `--probe-local-llm`。
   - **前端（`fde-ui`）**：`TemplateLifecyclePanel` 新增「独立复核签认」页签与严格模式勾选，`EvidenceView` 新增 EvalRun「补登记内部证据」动作，`TeamGovernancePanel` 新增「含本地模型探针」预检勾选；同步更新 `deploy/.env.example` 与运维总册。

---

## 2. 实测验证矩阵

| 验收维度 | 执行命令 | 实测结果 |
|---|---|---|
| FDE / Console / Eval 全量回归单测（含 v1.1 专项 4 组与 OpenSSL RS256 交叉验真） | `uv run pytest tests/unit/test_fde_*.py tests/unit/test_console_fde*.py tests/unit/test_console_{auth,jobs,server}.py tests/unit/test_eval_runner.py -q` | **1,789 passed, 0 failed**（199.90s） |
| 真机 Chrome 端到端测试 | `uv run pytest tests/e2e/ -q` | **7 passed, 0 failed**（32.14s） |
| 隔离 PG16 Docker 反事实联调 | `python scripts/smoke_v06_counterfactual_pg_docker.py` | **PASS**（port `56433`，`-81.87%` cost，`Seq Scan → Index Scan`，`l3_acceptance=false, dba_reviewed=false`） |
| 双前端生产构建 | `fde-ui` & `fde-portal`: `npm run build` | **双 0 错误**（`fde-ui` 41 modules / `fde-portal` 30 modules） |
| 预检 & 本地探针 CLI 实跑 | `python scripts/fde.py --json preflight [--probe-local-llm]` & `local-probe` | **`schema_version=1.1.0`, `ready=true`（exit 0）**；未配端点 `local-probe` 诚实返回 `not_configured`（exit 2） |
| 制度 / 契约 / 红线 / 需求映射门禁 & OpenSpec 归档 | `verify.py --level policy` / `check_contract_drift.py` / `touchstone.py` / `dev_gate.py --only requirements` / `openspec archive` | **全绿（exit 0）**：制度 5/5、48/48 契约一致、红线 0 命中、`2026-12-24-v1-1-local-executor-oidc-rs256-parity` 已归档至 `openspec/specs/fde-domain/spec.md` |

---

## 3. 诚实边界声明

- 仍未开展真实客户业务试点；全仓保持 **`l3_acceptance=false`**、**`dba_reviewed=false`**、**`l3_real_acceptance_count=0`**。
- 本版验证了回环 OpenAI-compatible 真实 HTTP 服务闭环与 OpenSSL 3.0.17 真实 RSA-2048 签名验真；现场接入真实 vLLM/Keycloak/Vault 时须在客户内网运行 `fde.py preflight --strict-privatization --probe-local-llm` 验收。
