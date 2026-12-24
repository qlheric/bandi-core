# Proposal: Bandi FDE v1.2.0 — 私有化工业运维底座、结构瘦身、D-031 SQLite 只读索引投影与云派发策略收口

## Why
`v1.1.0` 已打通私有化本地 OpenAI-compatible 推理执行桥与纯标准库 OIDC `RS256`/JWKS 鉴权，但面向企业大规模集群私有化运维与长期工程演进仍存在 4 个核心工程债：
1. **Kubernetes / Helm 与标准云原生可观测缺口**：仅有 Docker Compose 单机示例，缺少 PSS Restricted 级别 K8s/Helm 清单、Default-Deny `NetworkPolicy`、`patrol-portfolio`/`backup-create` 定时 `CronJob`，以及无敏感信息泄漏的标准 `/healthz`、`/readyz` 与脱敏 Prometheus `/metrics`。
2. **CI 自动化与供应链锁文件离线审计缺口**：缺少 `.github/workflows/ci.yml` 与覆盖 `uv.lock`、`package-lock.json`、容器/K8s 安全基线的自动化供应链核查脚本。
3. **单文件膨胀与维护瓶颈**：`v2/console/server.py`（4,356 行）、`scripts/fde.py`（1,161 行）、`v2/console/fde_routes.py`（988 行，距 1,000 行守护阈值仅余 12 行）与 `fde-ui/src/views/AdminView.tsx` 存在单文件过长问题，急需在不破坏任何现有契约、导出符号与静态守护测试的前提下进行安全模块化瘦身。
4. **D-031 索引投影未落地与历史策略豁免债**：多 Engagement 场景下每次列表均全量扫描并重算 JSON/门禁，缺少 D-031 规定的“文件真源 + 可丢弃 SQLite 只读索引投影缓存”；同时 `v2/console/policy.py:96` 仍存在未绑定 `engagement_id` 的历史云派发豁免债，缺少生产级严格收敛开关与跨字段（`tenant_id`/`customer`）封堵。

## What Changes
1. **私有化可观测探针与脱敏指标（`v2/console/observability.py`）**：
   - Console 监听提供免认证极简脱敏 `GET /healthz`（存活）与 `GET /readyz`（就绪，零路径/密钥泄漏），以及需内部读鉴权的标准 Prometheus Text Exposition `GET /metrics`（同时支持 `X-Console-Token` 与 `Authorization: Bearer`，严格聚合计数、零 PII/零高基数/零 engagement_id）；
   - Portal-only 监听（18087）维持 TASK-070 隔离边界，仅额外暴露 `/portal/healthz` 与 `/portal/readyz` 供 K8s 探针使用。
2. **K8s / Helm 生产部署基线与 CI 供应链门禁**：
   - 新增 `deploy/k8s/`（Kustomize 基线：Namespace、ConfigMap、Secret 占位模板、PVC、Console/Portal 双 Deployment、Service、Default-Deny NetworkPolicy、Patrol/Backup CronJob）与 `deploy/helm/bandi-fde/` Helm v3 Chart，全部强制 `runAsNonRoot: true`、`readOnlyRootFilesystem: true`、`allowPrivilegeEscalation: false`、`drop: [ALL]`、`seccompProfile: RuntimeDefault`；同步升级 `deploy/docker-compose.yml` 健康探针与默认严格策略环境变量；
   - 新增 `scripts/check_supply_chain.py`（纯标准库离线校验 `uv.lock`、`package-lock.json`、容器与 K8s/Helm 安全基线）与 `.github/workflows/ci.yml`。
3. **零破坏结构瘦身**：
   - `v2/console/server.py` 抽离观测逻辑（`observability.py`）与高内聚业务/路由处理器模块（`dispatch_handler.py`、`task_routes.py` 等），保持 `ConsoleApp` / `ConsoleHandler` 全部公开与测试引用符号兼容；
   - `v2/console/fde_routes.py` 将路由分派下沉至 `fde_routes_delivery.py` / `fde_routes_governance.py` / `fde_routes_operations.py`，稳健回落至 < 820 行且 100% 满足既有静态源码守护；
   - `scripts/fde.py` 拆分为 `scripts/fde_cli/` 模块包，保留薄入口与 100% CLI 兼容；
   - `fde-ui/src/views/AdminView.tsx` 抽出纯工具函数至独立 `.tsx` 辅助模块（保持 `test_fde_ui_admin.py` 全部静态守护与 DOM 结构 100% 兼容）。
4. **D-031 可丢弃 SQLite 只读索引投影与云派发策略收口**：
   - 新增 `v2/fde/index_cache.py`：在 `<data_dir>/fde/.index/fde_index.sqlite3` 维护纯派生只读索引投影（文件系统永远为唯一真相源）；基于轻量目录指纹（`relpath/size/mtime_ns` SHA-256）实现零陈旧读；GET 读路径被动加速且绝不写盘，索引缺失/过期/损坏时自动无缝回退文件直读；提供 CLI（`index-status`/`index-rebuild`/`index-verify`/`index-drop`）与 HTTP（`GET /api/fde/system/index`、`POST /api/fde/system/index/rebuild`）；`airgap_ops.create_data_backup` 排除 `fde/.index/`；
   - 升级 `v2/console/policy.py`：封堵携带 `tenant_id`/`customer` 但缺 `engagement_id` 的隐性旁路；新增 `BANDI_STRICT_CLOUD_DATA_LEVEL=1` 开关（K8s/Helm/Compose/.env.example 默认开启）彻底关闭历史无归属任务云派发豁免；在 `preflight.py` 新增 `cloud_data_level_policy` 与 `index_projection` 预检项。

## Impact
- 零新增第三方运行依赖（全纯 Python 标准库 `sqlite3` / `urllib` / `json` / `hashlib`）。
- 严格维持诚实度量：`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`，不引入任何真实客户试点数据。
- 所有既有门禁（`verify.py --level policy`、`check_contract_drift.py`、`touchstone.py`、`dev_gate.py --only requirements`、Chrome E2E、PG16 Docker 反事实烟雾）全部保持 GREEN。
