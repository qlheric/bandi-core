# Release v1.0.0-rc — FDE 交付 OS 候选正式版（交付预检 + 私有化运维总册 + 全仓 3,559 单测收口）

- **日期**：2026-12-23
- **分支 / 基线**：`master`（承接 `v0.9.0` `bc89bf6`）
- **里程碑定位**：完成从 `v0.1.0` 到 `v1.0.0-rc` 的完整 FDE 交付 OS 架构、能力闭环、私有化安全底座与全仓总验收矩阵收口，正式就绪进入 `v1.0.0` GA 前的最终双跨族（Codex `gpt-6.3-astra` high + Claude Code Opus 5.5 high）总审。

## 1. 本版新增与收口内容

1. **一键交付与严格私有化预检引擎（`v2/fde/preflight.py`）**
   - 收敛 8 项只读、确定性、fail-closed 预检项：`contract_schema`（`v1.0`）、`sso_and_secrets`（支持 `--strict-privatization` 硬阻断默认本地明文令牌与未配齐 SSO）、`agent_routing_integrity`（零 `ollama:*` 残留 + 本地 L2/L3 严格 `worker:local-*`）、`capability_packs`、`template_catalog_integrity`、`deploy_artifacts`、`portfolio_integrity` 及单项目 `engagement_release_readiness`（含 `events.jsonl` 哈希链完整性与 `delivery_gates` 检查）。
   - 接线 `GET /api/fde/system/preflight`（仅 `fde_lead`/`tenant_admin`、强制 `engagement_scopes` 边界）、`scripts/fde.py preflight`（有 fail 项退出码 `2`）及 `fde-ui` 管理台 `SECURITY & BACKUP DRILL` 卡片内双按钮（常规预检 / 严格私有化预检）。
2. **SDD v1.0 稳定契约定稿**
   - 发布 `openspec/contracts/fde-api-v1.0.schema.json`（覆盖全部 23 个核心根字段与元素级严格契约），同步 `GET /api/fde/system/security-status` 至 `v1.0`。
3. **私有化部署、灾备演练与回滚运维总册**
   - 新增 `docs/fde-privatization-operations-handbook.md`，涵盖双容器物理隔离拓扑、受控密钥与 OIDC/SSO 配置、气隙离线打包与验真、上线前一键预检、一致性备份与空沙箱演练、故障回滚 SOP、Operate 定时回归巡检与诚实交付边界声明。

## 2. 全仓总验收矩阵（真实命令与实测结果）

| 验收维度 | 执行命令 | 实测结果 |
|---|---|---|
| 全仓单元测试（含 v1.0-rc 新测与全历史回归） | `uv run pytest tests/unit/ -q` | **3,559 passed, 0 failed**, 4 skipped（485.87s） |
| 真 Chrome 端到端测试 | `uv run pytest tests/e2e/ -q` | **7 passed**（26.22s，0 非预期网络错误） |
| 隔离 PG16 Docker 反事实联调 | `uv run python scripts/smoke_v06_counterfactual_pg_docker.py` | **PASS**（`-81.87%` cost，`Seq Scan → Index Scan`，`l3_acceptance=false, dba_reviewed=false`） |
| 双前端生产构建 | `fde-ui` & `fde-portal`: `npm run build` | **双 0 错误**（`fde-ui` 41 modules / `fde-portal` 30 modules） |
| 冻结契约 / 红线 / 制度 / 需求映射门禁 | `check_contract_drift.py` / `touchstone.py` / `verify.py --level policy` / `dev_gate.py --only requirements` | **全绿（exit 0）**：48/48 契约一致、0 命中、5/5 制度通过、需求映射 GREEN |

## 3. 诚实边界声明（未宣称项）

- 严格遵守当前阶段边界：**不拿真实客户业务进行试点**；`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0` 保持完全诚实口径，不跳级、不假绿。
- 本版为 **`v1.0.0-rc`** 候选正式版；经最终双跨族安全与架构总审并清零审出项后，再正式封版 `v1.0.0` GA。
