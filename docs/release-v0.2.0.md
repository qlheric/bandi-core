# 班底 FDE 专属版 v0.2.0 里程碑发布说明

> **里程碑 Tag**：`v0.2.0`（2026-12-23，基于 `v0.1.0` + `v0.1.1` 清债包 + `v0.2` / `v0.2-b` / `v0.2-c` 迭代）
> **定位**：具备完整端到端 FDE 生产写入闭环、双进程安全隔离、OpenSpec SDD 活规格与可离线验真交接能力的 FDE 交付操作系统里程碑版本；真实 L3 历史脱敏回放与独立 DBA 复核仍待外部真实数据入场（`l3_acceptance=false`）。

---

## 1. 自 `v0.1.0` 以来的核心交付

| 阶段 | 核心提交 | 交付内容 |
|---|---|---|
| **v0.1.1 清债与 SDD 基线** | `4295765` | 制度门禁 `verify.py --level policy` 拉绿（5/5）；抽象 `v2/fde/fs_lock.py` 跨进程文件锁 + UUID 原子写覆盖 `v2/fde/store.py` 与 `v2/portal/store.py` 全业务写路径；拆分 `v2/console/fde_routes.py` 与 `fde-ui/src/views/*`（5 视图 + 共享组件）；启用 OpenSpec SDD（4 份活规格）并修复 `docs/requirements-map.json`。 |
| **v0.2 真实交付闭环** | `744ac51` | 落地 `v2/fde/writer.py`（建项、D-003 准入硬门激活、ARD 建版/锁版、Evidence 登记/作废、GoLivePacket 组装）、统一 CLI `scripts/fde.py`、8 个内部 token 保护写接口（portal-only 404）；打通班底 `Task ↔ AC ↔ Commit SHA ↔ Evidence` 追溯与一键转内部证据（`v2/fde/trace.py`）；落地 `v2/portal/notifier.py` Portal→飞书脱敏 fail-open 通知。 |
| **v0.2-b 写入工作台 + 清单 + 事件账** | `6c725e9` | 新增 `SolutionManifest`（`v2/fde/solution_manifest.py`，D-014/D-015/D-038，L0–L3 与 L3 `upgrade_supported=false` 强派生）；扩展事件账写路径（`activate_engagement`/`record_evidence`/`invalidate_evidence` 同步追加哈希链，激活后双投影自动选中 `event_log`，损坏账本 fail-closed）；补齐 `OverviewView`/`ArdView`/`EvidenceView` 完整浏览器内写操作。 |
| **v0.2-c 离线交接包 + 性能 + 索引顾问** | `6a14b52` | 新增离线可验真交接包（`v2/fde/handover_bundle.py`，默认脱敏、逐文件与整包 SHA-256、事件链校验、防 Zip Slip/Bomb）；消除 `select_lifecycle` 重复哈希重验（`mtime_ns+size` 缓存）与 Portal `find_*_by_hash` 目录全扫（O(1) 内存定位 + 直读最新磁盘）；强化索引顾问 CTE 隐藏写拦截、新增只读词法 `extract_sql_predicates` 与 6+ 索引写放大风险提示。 |

---

## 2. 实测验证基线

| 检查项 | 命令 | 实测结果 |
|---|---|---|
| 契约指纹防漂移 | `scripts/check_contract_drift.py` | **PASS（exit 0）**：48/48 一致 |
| 凭据扫描 | `scripts/touchstone.py` | **PASS（exit 0）**：命中 0 处 |
| 制度层红线门禁 | `scripts/verify.py --level policy` | **PASS（exit 0）**：5/5 通过（109 卡齐备） |
| 需求覆盖账门 | `scripts/dev_gate.py --only requirements` | **GREEN（exit 0）**：覆盖率 100% |
| 契约一致性测试 | `pytest tests/conformance` | **PASS**：365 passed |
| 真 M1 HTTP 集成 | `pytest tests/integration` | **PASS**：68 passed（真 M1 JVM） |
| 真浏览器 E2E | `pytest tests/e2e` | **PASS**：6 passed（含 `fde-ui` / `fde-portal` 生产构建） |
| v0.2-c 关联回归套件 | 8 份 FDE/Portal/索引顾问/门禁/认证单测 | **PASS**：504 passed |

---

## 3. 已知限制（保持诚实口径）

1. **真实 L3 / 独立 DBA 复核未完成**：`l3_acceptance` 恒为 `false`，`dba_reviewed` 在无真实 DBA 签认前为 `false`；合成基准与模拟 PostgreSQL 均不替代真实脱敏历史回放。
2. **外部真实基础设施依赖**：阿里云 DirectMail SMTP、ClamAV 病毒库、飞书 Webhook 均按 fail-closed / fail-open 契约在环境变量未配置时保持安全静默或拒绝，真实生产部署需按 Runbook 注入受控密钥。
3. **后续规划（v0.2-d / v0.3）**：只读 PostgreSQL 采样转换入场包（D-027）、私有化容器部署产物与数据生命周期/Legal Hold（D-045/D-047）、从已完成 Engagement 一键脱敏沉淀 `Template Catalog` `pattern` 模板（D-048/D-049）。
