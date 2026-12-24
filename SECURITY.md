# Security Policy · 班底 FDE 交付 OS（bandi-core）

## 1. 安全设计红线（Fail-Closed by Default）

`bandi-core` 面向企业私有化与气隙隔离现场设计，核心安全契约如下：

| 安全域 | 强制机制 | 验证方式 |
|---|---|---|
| **双面物理隔离** | 内部 Console（`18086`）与客户 Portal-only（`18087`）进程/端口/鉴权域完全隔离；Portal-only 下所有 `/api/fde/*`、`/healthz`、`/readyz`、`/metrics` 均返回 `404` | `tests/unit/test_portal_http.py`、`tests/unit/test_fde_v12_ops_slimming_index_policy.py` |
| **数据密级闸（D-007）** | 新建项目默认按 `L3` 最高密级防护；`L2/L3` 仅允许路由至 `worker:local-*` 本地隔离执行器；开启 `BANDI_STRICT_CLOUD_DATA_LEVEL=1` 后，无归属未定级任务一律禁止派发云端模型；永久禁止 `ollama:*` 进入派单链路 | `v2/console/policy.py`、`v2/fde/local_executor.py` |
| **SSRF 与公网外泄阻断** | 本地模型执行器（`v2/fde/local_executor.py`）、OIDC JWKS 拉取（`v2/fde/sso_oidc.py`）与 ClamAV TCP 扫描器（`v2/portal/clamd_scanner.py`）默认仅放行回环地址，显式开启私网开关后仅放行 RFC1918 私网，永久硬拒公网 IP、`169.254.0.0/16` 与 IPv4-mapped IPv6 元数据地址 | `tests/unit/test_fde_v11_*.py`、`tests/unit/test_fde_v13_*.py` |
| **身份、RBAC 与防自审（SoD）** | 支持非对称 OIDC `RS256`（离线静态或私网 JWKS，`>=2048` 位 RSA，严拒 `alg=none` 与 HS256 混淆）、操作员 `engagement_scopes` 项目白名单、独立评审跨模型家族回避、客户 Go-Live 业务/风控双签邮箱 OTP 与模板两阶段独立复核 | `v2/fde/sso_oidc.py`、`v2/fde/team_auth.py`、`v2/portal/approvals.py` |
| **上传隔离与只读边界** | Portal 客户上传白名单限制、webroot 外随机命名存储，默认无扫描器 fail-closed 不可下载；支持 `clamscan`、`clamdscan --fdpass` 与 TCP `clamd` `zINSTREAM`；所有 SQL 建议仅限只读分析，严禁向生产库自动执行 DDL/DML | `v2/portal/uploads.py`、`v2/portal/scanner.py`、`v2/fde/pg_readonly_intake.py` |
| **凭据零落仓与供应链基线** | `.gitignore` 采用全排除+显式白名单机制；主令牌与密钥仅通过环境变量、只读挂卷 Secret File 或 Vault KV2 注入；K8s/Helm 强制 Pod Security Standards Restricted + Default-Deny `NetworkPolicy` | `scripts/touchstone.py`、`scripts/verify.py --level policy`、`scripts/check_supply_chain.py` |

## 2. 诚实边界声明

- 本仓库当前版本未包含任何真实外部客户业务数据；
- `l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0` 仅在真实客户脱敏回放并经客户 DBA 独立签认后方可变更，系统严禁跳级或伪造放行；
- 私有化上线前必须运行 `uv run python scripts/fde.py --data-dir <DATA_DIR> preflight --strict-privatization --json`，确保返回退出码 `0`。

## 3. 支持版本

| 版本线 | 安全维护状态 |
|---|---|
| `v1.4.x` / `v1.3.x` | 当前维护（推荐） |
| `v1.0.x` – `v1.2.x` | 建议升级至最新 `v1.x` 稳定版本 |
| `< v1.0.0` | 历史里程碑快照，不再单独修补 |

## 4. 漏洞披露与报告方式

如发现安全漏洞、权限绕过、凭据泄露隐患或隔离边界缺陷，请**不要**在公开 Issue 中直接披露可利用细节或任何密钥片段：

1. 优先通过 GitHub 仓库的 **Security Advisories（Private Vulnerability Reporting）** 提交加密报告；
2. 报告请尽量附带：受影响版本/提交号、最小离线复现步骤、影响范围（Console / Portal / CLI / Deploy）与期望安全边界；
3. 我们承诺优先复核并附带最小回归红队用例一并修复。
