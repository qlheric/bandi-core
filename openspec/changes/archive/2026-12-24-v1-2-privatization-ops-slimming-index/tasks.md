# Tasks: v1.2.0 Privatization Ops, Structural Slimming, D-031 SQLite Index & Policy Closure

- [x] 1. OpenSpec 变更建档并通过 `openspec validate` 校验
- [x] 2. 新增 `v2/console/observability.py` 并接入 `/healthz`、`/readyz`、脱敏 Prometheus `/metrics` 及 Portal-only `/portal/healthz`、`/portal/readyz`
- [x] 3. 落地 `deploy/k8s/`（Kustomize）、`deploy/helm/bandi-fde/`（Helm Chart）与 `deploy/docker-compose.yml` / `deploy/.env.example` 安全与探针基线
- [x] 4. 新增 `scripts/check_supply_chain.py` 供应链与容器/K8s 基线离线校验脚本及 `.github/workflows/ci.yml`
- [x] 5. 零破坏结构瘦身：`v2/console/server.py`、`v2/console/fde_routes.py`、`scripts/fde.py`（`scripts/fde_cli/`）与 `fde-ui/src/views/AdminView.tsx`
- [x] 6. 落地 D-031 可丢弃 SQLite 只读索引投影缓存 `v2/fde/index_cache.py`、被动读加速、CLI/HTTP 接口及备份排除
- [x] 7. 升级 `v2/console/policy.py` 与 `v2/fde/preflight.py` 收口历史无归属任务云派发绕过债（`BANDI_STRICT_CLOUD_DATA_LEVEL` + `tenant_id`/`customer` 阻断）
- [x] 8. 补齐 `tests/unit/test_fde_v12_ops_slimming_index_policy.py` 全面单测与负例测试，完成全套验证（pytest / E2E / PG16 smoke / 双前端构建 / 门禁 / 供应链检查）
- [x] 9. 同步 `docs/release-v1.2.0.md`、`docs/requirements-map.json`、`docs/signoff.json`、`README.md`、`docs/README.md`、`docs/fde-privatization-operations-handbook.md`，归档 OpenSpec 并本地封板 `v1.2.0`
