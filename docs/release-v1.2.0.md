# Bandi FDE v1.2.0 发布说明

> **发布日期**：2026-12-24 · **基于**：`v1.1.0`（`c0ec051`）
> **主题**：私有化工业运维底座（K8s/Helm/探针/脱敏 Prometheus `/metrics`/CI 与离线供应链核查）、零破坏结构瘦身、D-031 可丢弃 SQLite 只读索引投影缓存与云派发数据分级策略收口

---

## 1. 核心变更一览

### 1.1 云原生健康探针与脱敏 Prometheus 指标（`v2/console/observability.py`）
- **内部 Console（18086）**：
  - `GET /healthz`（免鉴权，零路径/零密钥，返回 `status/ok/service/version/build/uptime_seconds`）；
  - `GET /readyz`（免鉴权，只读检查 `data_dir` 可读写性与主令牌/OIDC 静态配置可用性，失败返回 `503` 且绝不泄漏路径或凭据）；
  - `GET /metrics`（强制内部鉴权，支持 `X-Console-Token`、`Authorization: Bearer <token>` 与 OIDC SSO；输出标准 Prometheus Text Exposition 0.0.4 格式，严格仅含低基数聚合计数与状态，严禁输出客户名、`engagement_id`、邮箱、路径或密钥）。
- **客户 Portal-only（18087）**：
  - 维持 TASK-070 隔离红线，仅额外提供免鉴权 `/portal/healthz` 与 `/portal/readyz`，`/healthz` / `/readyz` / `/metrics` 全部保持 `404`。

### 1.2 PSS Restricted K8s / Helm 生产基线与离线供应链 CI
- **`deploy/k8s/`（Kustomize）** 与 **`deploy/helm/bandi-fde/`（Helm v3 Chart）**：
  - 全工作负载强制 Pod Security Standards Restricted：`runAsNonRoot: true`、`readOnlyRootFilesystem: true`、`allowPrivilegeEscalation: false`、`capabilities.drop: [ALL]`、`seccompProfile: RuntimeDefault`、`automountServiceAccountToken: false`；
  - 内置 `Default-Deny` `NetworkPolicy`（封禁任意公网出口，仅放行集群 DNS 与显式私网段）；
  - 内置 `patrol-portfolio`（每 6 小时）与 `backup-create`（每日 02:30 UTC）定时 `CronJob`；
  - 同步升级 `deploy/docker-compose.yml`（镜像标签 `bandi-fde:v1.2`、`/healthz` & `/portal/healthz` 健康检查、默认 `BANDI_STRICT_CLOUD_DATA_LEVEL=1`）与 `deploy/.env.example`。
- **`scripts/check_supply_chain.py` + `.github/workflows/ci.yml`**：
  - 纯 Python 3.12 标准库离线核查脚本，确定性校验 `pyproject.toml`/`uv.lock`、双前端 `package-lock.json`（`https://` + `integrity`）、容器安全基线与 K8s/Helm Restricted 基线（退出码 `0` 全绿、`2` 违规）；
  - 新增最小权限 GitHub Actions CI（`.github/workflows/ci.yml`），覆盖政策红线、契约漂移、凭据扫描、离线供应链审计、需求映射、Python 单测与双前端构建/prod 依赖审计。

### 1.3 零破坏结构瘦身与前端竞态 Bug 根治
| 文件 | 变更前行数 | 变更后行数 | 拆分方式 |
|---|---:|---:|---|
| `v2/console/server.py` | 4,356 | **3,233** (-1,123) | 抽离 `observability.py`、`runtime_probes.py`、`dispatch_routes.py`，保留全部兼容导出 |
| `v2/console/fde_routes.py` | 988 | **891** (-97) | 写路由分派下沉至 `fde_routes_delivery.py` / `fde_routes_governance.py`，远离 1,000 行红线 |
| `scripts/fde.py` | 1,161 | **116** (-1,045) | 拆分为 `scripts/fde_cli/{common,core_cmds,delivery_cmds,ops_cmds}.py` 模块包，CLI 100% 兼容 |
| `fde-ui/src/views/AdminView.tsx` | 908 | **872** (-36) | 纯工具函数抽至 `fde-ui/src/components/adminHelpers.tsx`，全量保留静态守护契约 |
- **顺手根治前端隐藏竞态 Bug**：修复 `fde-ui/src/components/TeamGovernancePanel.tsx` 挂载时列表刷新与创建提交共用 `opBusy` 导致按钮文案闪烁与 E2E 偶发竞态的问题（拆分独立 `opListBusy`）。

### 1.4 D-031 可丢弃 SQLite 只读索引投影缓存（`v2/fde/index_cache.py`）
- 严格遵循 D-031（文件永远为唯一真相源），在 `<data_dir>/fde/.index/fde_index.sqlite3` 提供可随时删除重建的纯派生只读索引投影；
- **零副作用读路径**：`list_engagements` 与 `GET /api/fde/engagements`（新增可选 `tenant_id` / `stage` / `data_level` / `customer` / `q` 过滤）仅在索引存在且实时确定性指纹一致时走 SQLite `mode=ro` 加速；索引缺失、指纹漂移（含同字节原地改写）或文件损坏时无副作用回退文件直读，绝不在 GET 中写盘；
- 新增 CLI（`fde index-status` / `index-rebuild` / `index-verify` / `index-drop`）、HTTP（`GET /api/fde/system/index`、`POST /api/fde/system/index/rebuild`）及可选写入自动刷新开关 `BANDI_FDE_INDEX_AUTO_REFRESH=1`；
- `v2/fde/airgap_ops.py` 备份打包自动排除 `.index/` 可丢弃缓存目录。

### 1.5 云派发数据分级策略收口（`v2/console/policy.py` + `v2/fde/preflight.py`）
- 封堵携带 `tenant_id` 或 `customer` 但漏传 `engagement_id` 的隐性云派发旁路（未定级一律按 L3 拒绝）；
- 新增 `BANDI_STRICT_CLOUD_DATA_LEVEL=1`（K8s/Helm/Compose/.env.example 私有化基线默认启用），开启后连无任何归属标识的遗留未定级任务也按 L3 fail-closed 禁止派发云模型（覆盖 `/api/dispatch` 与 `/api/tasks/{id}/orca`）；
- `preflight.py` 升级至 `schema_version=1.2.0`，新增 `cloud_data_level_policy` 与 `index_projection` 预检项，并将 K8s/Helm 基线纳入 `deploy_artifacts` 核查。

---

## 2. 实测验证证据（2026-12-24）

- **全仓 Python 单元测试**（`uv run pytest tests/unit/ -q`）：**3,574 passed, 0 failed, 4 skipped**；
- **真机 Chrome 浏览器 E2E**（`uv run pytest tests/e2e/ -q` + `test_fde_v04_browser` 3 连稳定性复验）：**7 passed, 0 failed**（`test_fde_v04_browser` 3/3 稳绿）；
- **隔离 PG16 Docker 反事实联调**（`uv run python scripts/smoke_v06_counterfactual_pg_docker.py`）：**PASS**（port `56433`，`-81.88%` cost，`Seq Scan → Index Scan`，`l3_acceptance=false, dba_reviewed=false`）；
- **双前端生产构建**：`fde-ui`（42 modules）与 `fde-portal`（30 modules）均 0 错误；
- **全套门禁**：`verify.py --level policy` **5/5**、`check_contract_drift.py` **48/48**、`touchstone.py` **0 命中**、`check_supply_chain.py` **5/5**、`fde.py preflight` **ready=true (schema 1.2.0, exit 0)**、`dev_gate.py --only requirements` **GREEN**；
- **OpenSpec 活规格**：`2026-12-24-v1-2-privatization-ops-slimming-index` 已严格校验并归档合并至 `openspec/specs/fde-domain/spec.md`。

---

## 3. 诚实边界声明

- 本版本未引入真实客户业务试点数据；`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0` 保持完全诚实口径。
- 零新增第三方运行依赖（`pyproject.toml` 与 `uv.lock` 零膨胀）。
