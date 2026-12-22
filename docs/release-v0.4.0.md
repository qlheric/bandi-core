# 班底 FDE 专属版 v0.4.0 里程碑发布说明

> **里程碑 Tag**：`v0.4.0`（2026-12-23，基于 `v0.3.0` + `v0.4` + `v0.4-b` 实战验证与收口）
> **定位**：覆盖《班底 FDE 产品决策台账（D-001～D-049）》完整端到端交付生命周期（进场数据机会评估 → ARD/AC 追溯 → POC/四段渐进灰度 → 10% 变更配额 → 七维记分卡与 30/60/90 天 Operate 复盘 → 真实度阶梯诚实看板 → 项目级数据范围硬隔离），并经本机隔离只读 PostgreSQL 16 Docker 容器与 7 条真 Chrome 浏览器 E2E 实跑验证；真实客户 L3 历史脱敏回放与独立 DBA 签认仍保持诚实口径 `l3_acceptance=false`。

---

## 1. 自 `v0.3.0` 以来的核心交付

| 阶段 | 核心提交 | 交付内容 |
|---|---|---|
| **v0.4 核心全生命周期能力** | `50a787b` | 新增 **Data Opportunity Map**（`v2/fde/data_opportunity.py`，D-029，缺省密级 `L3` fail-closed、质量×机会优先级排序、版本递增）；新增 **七维验收记分卡 + Adoption 成熟度 + 30/60/90 天 Operate 复盘**（`v2/fde/value_operate.py`，D-035/D-033/D-037，E0–E4、三类门、Goodhart 防刷分护栏、无监控/回归即 `operate_readiness=false`）；扩展 **D-046 四段渐进灰度硬门**（`v2/fde/poc_shadow.py`，防跳段 + `high_risk_irreversible=true` 硬阻断自动 `full_cutover`）；扩展 **D-012 Engagement 级权限隔离**（`v2/fde/team_auth.py` + `v2/console/fde_routes.py`，跨项目 GET/POST 403 `engagement_scope_forbidden` + 列表自动过滤）；全栈接入 API/CLI/`V04DeliveryPanels.tsx` 与 `TeamGovernancePanel.tsx`。 |
| **v0.4-b 变更配额、真实度阶梯、隔离 PG 实测与真浏览器 E2E** | 本次封版提交 | 新增 **D-004 10% 变更配额与 D-019 L0→L6 真实度阶梯**（`v2/fde/change_quota_realism.py`，超限触发 `renegotiation_required=true` 且仅 `fde_lead`/`tenant_admin` 可签认重谈；无真实 L3 签认绝不越级跳 L4）；新增可复现隔离只读 PG16 Docker 端到端联调脚本（`scripts/smoke_pg_readonly_docker.py`，端口 `56432`、原生验证 `5432`/`55432` 拦截、只读角色 `ro_sampler` 实采 150k 行表 `EXPLAIN (FORMAT JSON)` → 脱敏零泄露 → 命中复合索引 `["tenant_code", "status", "created_at"]` → CTE 隐藏写拦截 → `l3_acceptance=false`）；新增覆盖 `v0.3/v0.4` 工作台与操作员范围的新真 Chrome 浏览器 E2E（`tests/e2e/test_fde_v04_browser.*`）；归档 OpenSpec 并将全部新增 Requirement 自动同步回写至 `openspec/specs/fde-domain/spec.md`。 |

---

## 2. 实测验证基线

| 检查项 | 命令 / 范围 | 实测结果 |
|---|---|---|
| 契约指纹防漂移 | `scripts/check_contract_drift.py` | **PASS（exit 0）**：48/48 一致 |
| 凭据扫描 | `scripts/touchstone.py` | **PASS（exit 0）**：命中 0 处 |
| 制度层红线门禁 | `scripts/verify.py --level policy` | **PASS（exit 0）**：5/5 通过（109 卡齐备） |
| 需求覆盖账门 | `scripts/dev_gate.py --only requirements` | **GREEN（exit 0）**：变更文件 100% 覆盖 |
| 真机隔离只读 PG16 Docker 联调 | `scripts/smoke_pg_readonly_docker.py`（`postgres:16-alpine` / `127.0.0.1:56432`） | **PASS**：150k 行只读角色采样、字面量脱敏、真实 EXPLAIN 推荐复合索引、CTE 隐藏写拒绝、`l3_acceptance=false` 诚实拦截 |
| v0.3/v0.4 单测 + UI 守卫 + 全量真 Chrome E2E | `pytest tests/unit/test_fde_v04_* tests/unit/test_fde_v03_* tests/unit/test_fde_ui_admin.py tests/unit/test_fde_gates_ui.py tests/e2e` | **PASS**：**55 passed**（含 **7/7** 真 Chrome 浏览器 E2E） |
| 前端生产构建 | `fde-ui` & `fde-portal` `npm run build` | **PASS**：`tsc --noEmit && vite build` 零报错 |

---

## 3. 已知限制（保持诚实口径）

1. **真实客户 L3 / 独立 DBA 复核未完成**：本仓只读 PG16 联调使用的是本地生成的 150k 行隔离测试表，不冒充真实生产脱敏历史回放；`l3_acceptance` 与 `dba_reviewed` 恒为 `false`，D-019 真实度阶梯严格停留在 L2 并明示阻塞项。
2. **外部真实基础设施依赖**：阿里云 DirectMail SMTP、ClamAV 病毒库、飞书 Webhook 按 fail-closed / fail-open 契约在环境变量未配置时保持安全静默或拒绝。
3. **后续演进方向（v0.5）**：接入真实首单客户试点（或独立只读库脱敏历史包 + 独立 DBA 签认跨过 L3）、按 D-045 补齐企业 SSO/OIDC 与 Vault/KMS 适配器及离线气隙包（air-gapped bundle）分发。
