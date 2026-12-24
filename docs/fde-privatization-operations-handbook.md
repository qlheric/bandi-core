# 班底 FDE 交付 OS — 私有化部署、灾备演练与回滚运维总册（v1.3.0）

> 适用范围：客户现场私有化 / 气隙离线环境部署 `bandi-core` FDE 交付工作台与客户验收 Portal。
> **核心铁律**：双面物理隔离（内部 Console `18086` 绝不对客户开放；客户 Portal `18087` `portal-only` 绝不暴露 `/api/fde/*`）、密钥零落代码/零落日志、所有变更先备份再演练、不伪造 `l3_acceptance=true`。

---

## 1. 架构与隔离拓扑

| 组件 | 默认端口 | 运行形态 | 访问对象 | 权限与数据面 |
|---|---|---|---|---|
| 内部 FDE Console (`fde-ui` + `/api/fde/*`) | `18086` | 非 root 只读容器 + `/app/var` 持久化卷 | 内部 FDE / FDE Lead / 审计员 | 强制 `X-Console-Token` 或 OIDC/SSO JWT + RBAC + `engagement_scopes` 项目级白名单 |
| 客户验收 Portal (`fde-portal` + `/api/portal/*`) | `18087` | 独立非 root 只读容器（`--portal-only`） | 客户 Reviewer / Approver（业务/风控双签） | 一次性邀请链接 + 邮箱 OTP + 仅读已显式发布的不可变快照（`published.json`） |
| 共享数据目录 | `/app/var` | 仅挂载读写卷（宿主机权限 `0700`） | 两容器共享 | 通过 `v2/fde/fs_lock.py` 跨进程文件锁 + 统一锁序（`portal.lock → .fde.lock`）防 ABBA 死锁与并发损毁 |

---

## 2. 受控密钥注入与 SSO/OIDC 配置（D-045）

1. **禁止默认本地明文令牌文件**：生产/私有化部署必须通过 Docker/K8s Secret 挂卷、Vault KV2 或环境变量提供主令牌：
   - 推荐：`BANDI_CONSOLE_TOKEN_FILE=/run/secrets/bandi_console_token`（只读 `0400` 挂载，预检会真实校验文件存在、可读且非空）
   - Vault KV2 启动期直连（v1.1.0 新增）：配置 `BANDI_SECRET_PROVIDER=vault_kv2`、`VAULT_ADDR`、`VAULT_TOKEN` 与 `BANDI_CONSOLE_TOKEN_VAULT_PATH=secret/data/bandi/console`（默认字段 `console_token`），启动时直接从 Vault 加载且失败 fail-closed 拒降级
   - 备选：环境变量 `BANDI_CONSOLE_TOKEN`
2. **启用企业 OIDC/SSO（v1.1.0 首推非对称 RS256/JWKS）**：
   - **推荐（企业标准）**：`BANDI_SSO_MODE=oidc_rs256`
     - 必填：`BANDI_SSO_ISSUER`、`BANDI_SSO_AUDIENCE`
     - 公钥来源二选一：离线气隙推荐 `BANDI_SSO_JWKS_FILE=/run/secrets/idp-jwks.json`；内网在线 IdP 使用 `BANDI_SSO_JWKS_URL=https://idp.corp.internal/.well-known/jwks.json`（强制 >=2048 位 RSA 公钥，严拒 `alg=none` 与 HS256 混淆攻击）
   - **备选**：`BANDI_SSO_MODE=oidc_hs256`（支持 `BANDI_SSO_HS256_SECRET` / `BANDI_SSO_HS256_SECRET_FILE` / Vault）或受控代理 `BANDI_SSO_MODE=trusted_proxy`
   - 角色映射遵循最小权限：默认映射不包含 `tenant_admin`，且通过 JWT claim 继承 `engagement_scopes` 实现项目级隔离。
3. **私有化本地隔离模型执行器（v1.1.0，D-007 / TASK-059）**：
   - L2/L3 任务强制路由至 `worker:local-*` 并由 `v2/fde/local_executor.py` 对接内网 OpenAI-compatible 推理服务（vLLM / SGLang / llama.cpp）：
     - `BANDI_LOCAL_LLM_BASE_URL=http://127.0.0.1:8000/v1`、`BANDI_LOCAL_LLM_MODEL=<本地模型名>`、可选 `BANDI_LOCAL_LLM_API_KEY_FILE`
     - 默认仅放行回环地址；私网部署须显式设置 `BANDI_LOCAL_LLM_ALLOW_PRIVATE_NET=1` 或 `BANDI_LOCAL_LLM_ALLOWED_HOSTS`（公网域名、公网 IP 与 `169.254` 元数据地址一律 fail-closed 拦截）
     - 上线前只读探针：`python scripts/fde.py local-probe --json` 或 `python scripts/fde.py preflight --strict-privatization --probe-local-llm --json`
4. **部署前参考模板**：见 [deploy/.env.example](../deploy/.env.example) 与 [deploy/docker-compose.yml](../deploy/docker-compose.yml)，绝不将真实 `.env` 提交进仓库或打入镜像。

---

## 3. 气隙离线打包与校验流程（D-045）

在构建侧执行（自动剔除 `.env`、私钥、本地 `var/` 客户数据，逐文件写入 SHA-256 清单）：

```bash
python scripts/fde.py airgap-build --out dist/bandi-airgap-v1.0.0.zip --version 1.0.0
```

拷贝至客户气隙内网后，部署前**必须先独立离线验真**：

```bash
python scripts/fde.py airgap-verify dist/bandi-airgap-v1.0.0.zip --json
```

> 若出现 `integrity_error` 或 `unsafe_archive`，立即停止部署并重新核对传输介质。

---

## 4. 上线前一键预检（v1.0.0 `preflight`）

客户现场启动服务前，执行严格私有化预检（任一 `fail` 项返回退出码 `2`，可直接挂入 CI / 上线脚本）：

```bash
# 全仓 + 严格私有化硬门（要求非 local_file 主令牌、secret_file 真实可读、SSO 配齐且事件链完好）
python scripts/fde.py --data-dir /app/var preflight --strict-privatization --json

# 针对单个待发布项目追加发布门禁、事件哈希链与回归状态核查
python scripts/fde.py --data-dir /app/var preflight --engagement <ENGAGEMENT_ID> --strict-privatization --json
```

预检覆盖 8 项分级门禁（`ready=true` 仅当 `fail == 0`）：
- **发布阻断硬门（不满足即 `fail`，退出码 `2`）**：
  1. `contract_schema`：`openspec/contracts/fde-api-v1.0.schema.json` JSON Schema 结构与版本验真通过且带 SHA-256；
  2. `sso_and_secrets`：主令牌文件真实可读、Vault KV2 配置自洽；启用 `--strict-privatization` 时，禁止 `local_file` 主令牌且强制 SSO/OIDC 配齐；
  3. `agent_routing_integrity`：员工卡无损坏、本地 L2/L3 均为 `worker:local-*` 且零 `ollama:*` 残留；
  4. `capability_packs`：D-023 固定五岗位集合完整且 `independent_reviewer` 强制只读与跨家族回避；
  5. `template_catalog_integrity`：不可变模板目录零损坏文件；
  6. `deploy_artifacts`：非空容器编排件与本运维总册齐全；
  7. `portfolio_integrity`：授权范围内零损坏项目、零紧急 CR 复盘逾期、零巡检/EvalRun 回归告警；
  8. `engagement_release_readiness`（指定 `--engagement` 时）：`events.jsonl` 哈希链验真（严格私有化模式缺失即 `fail`）、无评测/巡检回归且满足 `delivery_gates.release_ready`。
- **运营就绪提醒门（记 `warn`，不阻断 `release_ready` 但建议进入 Operate 前清零）**：
  - 常规模式下的本地 `local_file` 令牌/未启 SSO、历史项目缺失 `events.jsonl`（显式标未验链）、组合级变更配额待重谈/过时证据、以及已达 `release_ready` 但尚未齐备七维记分卡的 `operate_ready=false` 项。

---

## 5. 一致性备份、沙箱恢复演练与回滚（D-047）

### 5.1 日常备份与独立沙箱演练
```bash
# 1. 创建按 portal.lock → .fde.lock 锁序的一致性校验备份
python scripts/fde.py --data-dir /app/var backup-create --out /backups/bandi-$(date +%Y%m%d).zip

# 2. 在独立空沙箱目录执行恢复演练（校验 ZIP SHA-256、events.jsonl 哈希链、Portal 已发布快照摘要与 SolutionManifest）
python scripts/fde.py backup-drill /backups/bandi-$(date +%Y%m%d).zip --sandbox /tmp/bandi-drill-sandbox --json
```
> 亦可在 FDE 管理台 `SECURITY & BACKUP DRILL` 卡片一键触发备份与空沙箱演练（仅 `fde_lead` / `tenant_admin`）。

### 5.2 生产故障回滚步骤
1. **立即冻结写入**：停止 `bandi-console` 与 `bandi-portal` 容器（`docker compose -f deploy/docker-compose.yml stop`）。
2. **保留故障现场**：将当前 `/app/var` 归档移至 `/backups/incident-<timestamp>/`（**严禁直接 `rm -rf` 覆盖取证现场**）。
3. **验证目标备份包**：对最近一次演练通过的备份包再次执行 `fde.py backup-drill <backup.zip> --sandbox /tmp/verify-before-restore`，确认 `drill_passed=true` 且 `corrupt_items=[]`。
4. **版本镜像回退**：将容器镜像标签切回 `SolutionManifest.rollback_ref` 记录的上一稳定版本（如 `v0.9.0`），并把已验真的备份解压至 `/app/var`（恢复 `0700` 属主权限）。
5. **拉起并复检**：重启双容器后立即运行 `fde.py --data-dir /app/var preflight --strict-privatization` 与关键项目 `handover-verify` 确认恢复正常。

---

## 6. Operate 自动回归巡检调度（D-028 / D-037 / D-041）

上线进入 Operate 后，建议在客户内网定时任务（cron / systemd timer / K8s CronJob）中每日定时跑组合巡检：

```bash
# 为单个项目配置只读确定性回归用例（工作区严格囚禁在项目目录内）
python scripts/fde.py --data-dir /app/var patrol-config <ENGAGEMENT_ID> \
  --suite operate-daily --cases /path/to/cases.json --workspace-subdir artifacts --schedule daily

# 每日定时触发全组合巡检（检出回归/漂移时经 PORTAL_FEISHU_WEBHOOK_URL 推送纯脱敏告警，绝不外发客户数据）
python scripts/fde.py --data-dir /app/var patrol-portfolio --json
```

---

## 6.5 Kubernetes / Helm 生产基线、云原生探针与 D-031 只读索引（v1.2.0）

- **Kustomize / Helm 生产清单**：仓内已提供符合 Pod Security Standards Restricted（`runAsNonRoot`、`readOnlyRootFilesystem: true`、`allowPrivilegeEscalation: false`、`drop: [ALL]`、`seccompProfile: RuntimeDefault`）的 `deploy/k8s/` 与 `deploy/helm/bandi-fde/`，内置 Default-Deny `NetworkPolicy`（封禁任意公网出口，仅放行 DNS 与显式内网私网段）及 `patrol-portfolio` / `backup-create` 定时 `CronJob`。
- **云原生探针与脱敏指标**：
  - 内部 Console（18086）提供免鉴权脱敏 `GET /healthz` / `GET /readyz`，以及强鉴权（`X-Console-Token` 或 `Authorization: Bearer`）的 Prometheus Text 0.0.4 `GET /metrics`（仅输出低基数聚合计数，严禁包含客户名、`engagement_id`、路径或密钥）；
  - 客户 Portal-only（18087）维持 TASK-070 隔离边界，仅额外暴露 `/portal/healthz` 与 `/portal/readyz`（`/healthz`、`/readyz`、`/metrics` 均保持 404）。
- **严格云派发数据分级策略（D-007）**：私有化生产环境必须配置 `BANDI_STRICT_CLOUD_DATA_LEVEL=1`（K8s/Helm/Compose 基线默认开启），彻底关闭无归属未定级任务的云端模型派发历史豁免；未配置时 `preflight` 报 `warn`，严格模式显式禁用（`=0`）判 `fail`。
- **D-031 可丢弃 SQLite 只读索引投影**：`<data_dir>/fde/.index/fde_index.sqlite3` 仅作为可随时删除重建的只读查询加速层，文件系统 `<data_dir>/fde/` 永远为唯一真相源；运维可通过 `fde.py index-rebuild` / `index-status` / `index-verify` / `index-drop` 或 `GET /api/fde/system/index`、`POST /api/fde/system/index/rebuild` 管理（备份归档自动排除 `.index/`）。
- **离线供应链审计**：部署或 CI 前运行 `python scripts/check_supply_chain.py`，离线核验 `uv.lock`、`package-lock.json` 与容器/K8s/Helm 安全基线（退出码 `0` 全绿，`2` 违规）。

---

## 6.6 离线交付报告、ClamAV 守护进程加速、只读排障加速器与内部自举回归（v1.3.0）

- **ClamAV 守护进程上传扫描加速（零冷启动）**：
  - 本地同机/Sidecar：`PORTAL_SCANNER_EXECUTABLE=/usr/bin/clamdscan` + `PORTAL_SCANNER_MODE=clamdscan`（自动附加 `--fdpass`）；
  - 容器间私网 TCP 直连（无进程 fork）：`PORTAL_SCANNER_CLAMD_ADDR=clamd:3310` + `PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET=1`（默认仅回环，硬拒公网与 `169.254` 元数据段；详见 [`docs/fde-scanner-adapter.md`](fde-scanner-adapter.md) §10）。
- **单文件离线 HTML 客户交付/验收报告**：
  - 零外链、零内联 `<script>`、全量 HTML 转义、自动剔除 `visibility != "client"` 内部证据与原始路径/邮箱，并内嵌 `<meta name="bandi-report-sha256">` 完整性摘要；
  - CLI：`python scripts/fde.py --data-dir /app/var handover-report <ENGAGEMENT_ID> --out /tmp/report.html` 与离线验真 `python scripts/fde.py handover-report-verify /tmp/report.html --json`；
  - HTTP / UI：`GET /api/fde/engagements/<EID>/handover-report?format=html`（严格遵守 `engagement_scopes` 隔离）及 `fde-ui` 项目概览页「导出离线 HTML 报告」一键下载。
- **第二个只读诊断加速器与诚实内置模板种子**：
  - 只读日志/接口延迟与 SLA 排障分析：`python scripts/fde.py --json sla-triage --input samples.json`（确定性 P50/P95/P99 漂移、错误率突刺、失败签名聚类与只读排障清单，保持 `readonly_only=true`、`l3_acceptance=false`、`dba_reviewed=false`）；
  - 幂等写入内置双只读 `pattern` 模板草案（`pg-readonly-index-advisor` + `readonly-log-sla-triage`，`reuse_evidence=[]` 绝不伪造客户复用）：`python scripts/fde.py --data-dir /app/var template-seed-builtins --json`。
- **零外部客户数据内部 Shadow Dogfooding（15 步全链路自举回归）**：
  - 在隔离空沙箱内让 `bandi-core` 对自身执行立项→激活→Discovery/能力矩阵→ARD 锁版→Data Opportunity→POC 14 天契约与 ShadowRun→EvalRun→Portal 显式发布与客户双签→离线交接 ZIP 验真→离线 HTML 报告验真→SLA 排障与模板沉淀→一致性备份沙箱演练→Operate 巡检→多项目经营台→`preflight` 15 步端到端自举验收：
  - 运行：`python scripts/smoke_v13_internal_dogfood.py` 或 `python scripts/fde.py dogfood-run --sandbox /tmp/bandi-dogfood --json`（绝不接触真实客户数据，保持 `l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`）。

---

## 6.7 运行稳态、本地受控只读工具循环、深度加速器与多渠道脱敏告警（v1.6.0 – v1.7.0）

- **有界线程池与优雅排空关停（v1.6.0）**：
  - Console（18086）与 Portal-only（18087）均运行于 `v2/console/http_runtime.py` 有界工作线程池（默认 `BANDI_HTTP_MAX_WORKERS=32`、请求超时 `BANDI_HTTP_REQUEST_TIMEOUT_S=30`）；
  - 收到 `SIGTERM` 或触发优雅排空时，`/readyz` 与 `/portal/readyz` 立即返回 `503 draining` 供 K8s/网关摘流，同时等待在途请求完成（最长 `BANDI_HTTP_DRAIN_TIMEOUT_S=10` 秒），`/metrics` 暴露脱敏低基数 `bandi_http_draining`、`bandi_http_inflight_requests` 与 `bandi_http_max_workers`；
  - 离线契约与规模验证：`python scripts/check_fde_schema_sync.py`（三方 Schema 零漂移）与 `python scripts/stress_v16_concurrency_recovery.py`（100 项目规模 + 跨线程并发锁序 + R4 中断恢复演练）。
- **私有化本地模型受控只读工具循环（v1.7.0）**：
  - 在 `v2/fde/local_executor.py` + `v2/fde/local_readonly_tools.py` 中支持 OpenAI-compatible 多轮 `tool_calls`，仅开放囚禁于隔离工作区内的 4 个纯只读工具（`list_files` / `read_file` / `search_text` / `check_json_file`），硬拒路径逃逸、`.env`/密钥文件与任何写/shell 工具调用，内置步数/字节/token/总超时熔断器并生成带 `output_sha256` 的结构化回执；
  - 默认关闭（保持单轮兼容）；可通过 `BANDI_LOCAL_LLM_READONLY_TOOLS=1` 开启或通过 `python scripts/fde.py --json local-tool-run --workspace <dir> --prompt <text>` 显式执行。
- **深度双只读加速器导入（v1.7.0，始终 `readonly_only=true`, `l3_acceptance=false`, `dba_reviewed=false`）**：
  - 脱敏 `pg_stat_statements` CSV/JSON 写放大与存储上限排序：`python scripts/fde.py --json index-stat-analyze --input pg_stat.csv --schema tables.json --max-storage-mb 512`（自动脱敏字面量/邮箱/IP，拒写/DDL）；
  - Nginx/Envoy/KV/JSONL 访问日志流自动去 PII 排障：`python scripts/fde.py --json sla-triage --baseline-log base.log --current-log curr.log`（自动剥离 IP/邮箱/query 令牌并泛化路径数字/UUID）。
- **多渠道企业群脱敏通知（v1.7.0）**：
  - `v2/portal/notifier.py` 原生并行支持飞书（`PORTAL_FEISHU_WEBHOOK_URL`）、企业微信（`PORTAL_WECOM_WEBHOOK_URL`）、钉钉（`PORTAL_DINGTALK_WEBHOOK_URL`）与通用脱敏 JSON Webhook（`PORTAL_GENERIC_WEBHOOK_URL`），公网默认强制 `https://`，永久拦截 `169.254.0.0/16` 元数据 IP 与内嵌凭据，严格 fail-open 不阻断主流程。

---

## 6.8 甲乙双视角生态插槽、ALCOA+ 离线合规包与框架无关知识资产包（v1.8.0 – v1.9.0）

- **双视角独立侧挂配置（`operating-profile.json`，零侵入 `engagement.json`）**：
  - 支持 `delivery`（乙方交付，缺省）、`buyer_governance`（甲方自建/供应商治理）与 `hybrid` 三种模式，以及 `standard` / `alcoa_plus` / `finance_strict` 合规口径；
  - `vendor_gate_required` 默认 `false`，老项目行为零回归；CLI：`python scripts/fde.py profile-set <EID> --mode buyer_governance --compliance alcoa_plus --vendor-gate-required`。
- **买方冻结基准登记与外部只读回执三态验真（零 `import zhclean` / `zh_agent_bench`）**：
  - 冻结基准：`python scripts/fde.py benchmark-register <EID> --id <BID> --scenario pharma_compliance --split blind --dataset-sha256 <64hex> --manifest-sha256 <64hex> --task-count 32`；
  - 外部回执导入：`python scripts/fde.py receipt-import <EID> --kind data_quality|vendor_eval --file <receipt.json> [--candidate-id <CID>] [--source-id <SID>]`（按原始字节算 SHA-256 不可变落盘，自动剥离原始 PII 与 `task_catalog`，`VendorEvalReceipt` 逐条重算 `records` 并按买方基准重评 `verified`/`unverified`/`rejected`）；
  - 供应商准入闭环：`vendor-submit` → `vendor-bind`（强主键防串台）→ `vendor-adjudicate`（强制 `fde_lead`/`tenant_admin` + 独立复核人 SoD，镜像写入 `events.jsonl` 合法事件）。
- **ALCOA+ 离线合规证据包（100% 复用交接脱敏与哈希链原语）**：
  - 导出：`python scripts/fde.py compliance-pack-export <EID> --out /tmp/compliance.zip --profile alcoa_plus --audience client [--html-out /tmp/report.html]`（兼容别名 `export-compliance-pack`）；
  - 独立离线验真：`python scripts/fde.py compliance-pack-verify /tmp/compliance.zip --json`（全量校验 ZIP 清单、完整 HTML 零外链零脚本与 SHA-256、`events.jsonl` 哈希链，诚实标注 `regulatory_certification=false`、`l3_acceptance=false`）。
- **框架无关便携知识资产包（纯标准库 JSON + JSONL + Markdown 审阅页）**：
  - 导出：`python scripts/fde.py template-export --out /tmp/templates-pack.zip`；
  - 导入：`python scripts/fde.py template-import /tmp/templates-pack.zip --actor fde@local`（全量内存预校验、PII 拦截、强制降级 `level="pattern"`、外部复用证据绝不计入本地晋升、不可变 `version_conflict` 防覆盖）；
  - 备份演练（`fde.py backup-drill`）自动叠加核验恢复沙箱内的 `operating-profile.json`、`vendor-governance/*.json` 与 `external-receipts/raw/<sha>.json` 字节级 SHA-256。

---

## 7. 诚实交付边界声明（D-019 / D-007）

- 本系统默认将所有客户项目按 `L3` fail-closed 防护，未显式通过 D-003 四项准入前处于 `draft` 态且禁止派单。
- **L3 真实度口径**：未经客户 DBA 独立签认的脱敏 L3 数据回放前，系统始终保持 `l3_acceptance=false`、`dba_reviewed=false`，真实度阶梯绝不跳级假绿。
- **高风险不可逆操作**：D-046 四段灰度强制阻断高风险不可逆动作的自动 `full_cutover`，且所有 SQL 建议仅限只读分析，**严禁系统自动在客户生产数据库执行 DDL/DML**。
