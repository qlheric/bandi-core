## ADDED Requirements

### Requirement: Cloud-Native Health Probes and Desensitized Prometheus Metrics (v1.2.0 · D-045)
系统 MUST 通过 `v2/console/observability.py` 在内部 Console 监听提供免鉴权脱敏 `GET /healthz` 与 `GET /readyz` 探针，并在内部读鉴权保护下提供符合 Prometheus Text Exposition 0.0.4 格式的 `GET /metrics`（仅输出聚合计数与状态指标，严禁包含 PII、客户名、`engagement_id`、路径或凭据）；Portal-only 监听 MUST 维持 TASK-070 隔离边界，仅暴露 `/portal/healthz` 与 `/portal/readyz`。

#### Scenario: Probes and metrics enforce auth boundaries without leaking sensitive fields
- **WHEN** 客户端无令牌访问 Console `GET /healthz`、`GET /readyz` 与 `GET /metrics`，或在 `portal_only` 模式下访问 `/portal/healthz` 与 `/metrics`
- **THEN** Console `/healthz` 与 `/readyz` MUST 返回极简脱敏 JSON 且不含密钥或绝对路径，Console `/metrics` 无令牌时 MUST 返回 401、带合法令牌时 MUST 返回 Prometheus 纯文本且不含客户名或 `engagement_id`，`portal_only` 下 `/portal/healthz` MUST 返回 200 而 `/metrics` MUST 返回 404。

### Requirement: Restricted Kubernetes/Helm Deployment Baseline and Offline Supply-Chain CI (v1.2.0 · D-045)
系统 MUST 提供符合 Pod Security Standards Restricted 基线（`runAsNonRoot`、`readOnlyRootFilesystem`、`allowPrivilegeEscalation: false`、`drop: [ALL]`、Default-Deny `NetworkPolicy` 及 `patrol-portfolio`/`backup-create` `CronJob`）的 `deploy/k8s/` 与 `deploy/helm/bandi-fde/` 清单，并提供纯标准库离线核查脚本 `scripts/check_supply_chain.py`（校验 `uv.lock`、`package-lock.json` 与部署安全基线）及 `.github/workflows/ci.yml`。

#### Scenario: Supply-chain and K8s baseline verifier passes offline and catches unsafe config
- **WHEN** 在离线环境下运行 `scripts/check_supply_chain.py`，或向临时副本注入 `readOnlyRootFilesystem: false` / 明文凭据
- **THEN** 仓库基线 MUST 退出 0 通过全部核查，被破坏基线的副本 MUST 返回非零退出码并定位违规项。

### Requirement: Disposable SQLite Read-Only Index Projection Cache (v1.2.0 · D-031)
系统 MUST 通过 `v2/fde/index_cache.py` 在 `<data_dir>/fde/.index/fde_index.sqlite3` 提供严格服从 D-031 的可丢弃 SQLite 只读索引投影缓存：`<data_dir>/fde/` 文件永远为唯一真相源；指纹失配或索引缺失/损坏时，只读查询 MUST 无副作用回退文件直读（绝不在 GET 中写盘）；提供 CLI（`index-status`/`index-rebuild`/`index-verify`/`index-drop`）与受鉴权 HTTP 接口，且备份归档 MUST 排除 `.index/`。

#### Scenario: Stale, corrupt, or deleted SQLite index falls back transparently to file truth without side effects
- **WHEN** 删除或篡改 `<data_dir>/fde/.index/fde_index.sqlite3`，或直接修改 `engagement.json` 使文件指纹漂移后调用 `list_engagements` 或 `GET /api/fde/engagements`
- **THEN** 查询结果 MUST 与文件真源直读完全一致且不向磁盘写入任何文件；执行 `rebuild_index` 后 SQLite 索引 MUST 重新命中并通过 `verify_index_parity` 零差异校验。

### Requirement: Strict Cloud Data-Level Policy Closure for Unbound Tasks (v1.2.0 · D-007)
`v2/console/policy.py` 的 `cloud_dispatch_blocker` MUST 对携带 `engagement_id`、`tenant_id` 或 `customer` 任一客户归属标识但未定级的任务按 L3 fail-closed 拒绝派云模型；当启用 `BANDI_STRICT_CLOUD_DATA_LEVEL=1`（私有化部署基线默认启用）或显式 `strict_unclassified=True` 时，MUST 同时拒绝无归属未定级遗留任务派云；`preflight` MUST 新增 `cloud_data_level_policy` 检查项，未配置时显式 `warn`、严格私有化模式下显式禁用（`=0`）时判 `fail`。

#### Scenario: Strict cloud policy and customer-scoped task metadata block unclassified cloud dispatch
- **WHEN** 启用 `BANDI_STRICT_CLOUD_DATA_LEVEL=1` 时调用 `cloud_dispatch_blocker({})`，或在常规模式下调用 `cloud_dispatch_blocker({"tenant_id": "t1"})` / `cloud_dispatch_blocker({"customer": "ACME"})`
- **THEN** 闸门 MUST 全部返回非空拒绝原因；开启严格策略且显式标注 `data_level="L1"` 时 MUST 放行。
