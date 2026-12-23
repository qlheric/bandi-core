# 班底 FDE 专属版 v0.7.0 里程碑发布说明（安全加固、交付诚实度与架构收敛）

> **里程碑 Tag**：`v0.7.0`（2026-12-23，基于 `v0.6.0` + 跨族独立审查 + 包 A/B/C 收敛 + 双跨族复审二次闭环）
> **定位**：冻结新治理功能横向扩张，专项清零首轮双跨族审查（Codex `0.179.0` `gpt-6.3-astra` high + Claude Code `cc 10` Opus 5.5 high）发现的 **6 项 P0 与 10 项 P1** 隐患，并完成第二轮双跨族轻量复审揪出的全部残余缺口（含 Portal 可见性切换剥离 AC 摘要、备份/Portal ABBA 锁序、`SELECT INTO`/侧写函数与 HTTP 路径探测等）；继续严守 `l3_acceptance=false`、`dba_reviewed=false` 诚实口径。

---

## 1. 自 `v0.6.0` 以来的核心交付

| 收敛包 | 核心落点 | 修复内容 |
|---|---|---|
| **包 A：安全与权限硬加固（P0-1~3, P1-1~3, P1-10, P2）** | `v2/fde/team_auth.py`、`v2/fde/store.py`、`v2/fde/sso_oidc.py`、`v2/fde/index_advisor.py`、`v2/fde/pg_readonly_intake.py`、`v2/console/server.py`、`v2/console/fde_routes*.py` | 1. 操作员管理强分权：`fde_lead` 仅可管理 `{fde, reviewer, auditor}`，带 `engagement_scopes` 操作员仅可管理非空子集范围（防提权与跨项目逃逸）。<br>2. `_actor_context` fail-closed：写入口缺 `_console_actor` 一律 401/PermissionError，不再兜底为 `fde_lead`；`require_read_auth=False` 仅给最低权 `reviewer`。<br>3. 清零 FDE 路由全部 16 处硬编码 `actor="console-token"`，非 `master_token` 身份强制绑定令牌邮箱禁请求体冒名覆盖（含 `record_evidence` 事件账 actor）；POC 外部签认显式落盘 `client_signoff_source="fde_recorded_external_ref"`。<br>4. 统一 `validate_safe_id` 拦截 Windows `C:foo` 盘符相对逃逸与 `CON/NUL` 保留设备名，配合 `resolve().is_relative_to`；OIDC `oidc_hs256` 强制 `issuer` + `audience` 且默认映射移除 `tenant_admin`。<br>5. 只读 SQL 护栏改为剥离注释/引号/`$$...$$`/`$tag$...$tag$` 后的单语句白名单，拦截 CTE 写、`FOR UPDATE/SHARE`、`SELECT ... INTO`、侧写函数（`nextval`/`setval`/`set_config`/`pg_advisory_lock`/`lo_import` 等）、`COPY`/`DO`/`CALL`/`MERGE` 与多语句。<br>6. 敏感路由收紧：`include_internal=true` 导出、`standard` CR 定级、`security-status` 限 lead/admin，`operators` 列表对 `auditor` 邮箱掩码；补齐安全响应头与 500 脱敏。 |
| **包 B：交付诚实度与跨文件一致性（P0-4~6, P1-4~9）** | `v2/fde/agent_routing.py`、`v2/fde/models.py`、`v2/fde/writer.py`、`v2/fde/index_review.py`、`v2/portal/admin.py`、`v2/fde/api.py`、`v2/fde/events.py`、`v2/fde/airgap_ops.py`、`v2/fde/poc_shadow.py`、`v2/fde/change_quota_realism.py`、`fde-ui/src/**` | 1. Agent 评测防自证：`candidate → verified` 禁自审（`self_review_forbidden` 409）+ 强制 64 位 `eval_artifact_sha256`（HTTP 入口禁传任意本机 `eval_artifact_path`），默认基线卡标明 `origin="baseline_seeded"` 与 `eval_backed=false`，删除前端写死 `0.92`。<br>2. ARD 修订防假覆盖：Evidence 全路径（`writer.record_evidence`、`index_review.save_review`、`portal/admin.set_evidence_visibility`）保留 `ard_version` 与 `ac_digests`，AC 内容变更后旧证据自动标 `stale_after_ard_revision=true` 并从覆盖率、L1 阶梯、`upsert_packet(ready)` 及前端 `validEvidence` 剔除；同时检测 `ard_revision_ahead_of_published`。<br>3. 三段交付门禁 `delivery_gates`：拆分 `client_approved` / `release_ready` / `operate_ready` 与阻塞项清单，消除单一 `readiness.ready` 过载误导。<br>4. 事件账一致性：统一带点号 ID（如 `ev.1`）不再静默跳过；业务 JSON 与 `events.jsonl` 同锁同步且追加失败自动回滚。<br>5. 备份与演练：统一 `portal.lock → .fde.lock` 锁序消除与 Portal 写路径的 ABBA 死锁；沙箱演练实测校验 Portal 发布指针与全量快照 SHA-256。<br>6. 灰度与配额诚实度：`stage=canary` 读写双端强制 `canary_pct (1..25)`，每阶段取最新批次（新失败即回落）；配额区分 `exhausted`/`exceeded` 并按 UTC `datetime` 比较时间戳；L6 仅看最新复盘结论；前端七维记分卡改为逐维显式填分（默认 E0、监控/漂移默认关），`SolutionManifest` 保留完整多扩展及 `repo_ref`/`test_ref`。 |
| **包 C：架构收敛与 SDD 契约升级** | `v2/console/fde_routes{,_common,_delivery,_governance}.py`、`openspec/contracts/fde-api-v0.7.schema.json`、`v2/fde/pg_readonly_intake.py`、`fde-ui/src/views/OverviewView.tsx`、`deploy/{Dockerfile,docker-compose.yml}` | 1. `v2/console/fde_routes.py` 从 2,388 行收敛拆分为 956 行主门面 + 3 个职责子模块（`common` / `delivery` / `governance`）并提炼 `run_logged_write`，100% 兼容既有静态守卫与导出。<br>2. 升级 SDD 契约至 `fde-api-v0.7.schema.json`，补齐 `acceptance` / `evidence` / `ard.acceptance` / `linked_tasks` / `ac_trace` 元素级约束与 `delivery_gates`，阴性对照全覆盖。<br>3. 修复多表三表同名列与自连接 EXPLAIN 计划列归属串表问题；收敛 Overview 为核心主视区 + 可折叠进阶治理面板；`deploy/Dockerfile` 补充复制 `openspec/specs`。 |

---

## 2. 实测验证基线与双跨族复审记录

| 检查项 | 命令 / 范围 | 实测结果 |
|---|---|---|
| 双跨族轻量复审（v0.7.0 终审） | Codex `0.179.0`（`gpt-6.3-astra` / `high` / `--sandbox read-only`）+ Claude Code `cc 10`（词元 `claude-opus-5-5` / `high` / 只读） | 首轮复审精准捕获 `set_evidence_visibility` 剥离 `ac_digests`、备份/Portal ABBA 锁序、`index_review` 未锚定、`SELECT INTO`/侧写函数、`eval_artifact_path` HTTP 探测、历史无 `canary_pct`、`ard.acceptance` 缺 `items` 等残余项；**全部已定点修复并补齐专项回归断言** |
| 全量单测、红队、一致性与契约套件 | 19 套件（含 `test_fde_v07_security_redteam.py`、`test_fde_v07_integrity_and_convergence.py`、`test_fde_contract_schema_compliance.py`、`test_fde_event_reconcile.py`、`test_fde_index_review.py`、`test_fde_portal_admin.py` 等）+ 全量 Conformance | **PASS**：**485 passed**（复审补丁后全量重跑，0 failed）；Conformance + 全 `test_fde_*.py` 1,865 项全绿 |
| 真浏览器 Chrome E2E | `pytest tests/e2e/ -q`（含改造后逐维填分记分卡的 `test_fde_v04_browser.mjs`） | **PASS**：**7/7 passed**（24.60s） |
| 前端生产构建 | `fde-ui` & `fde-portal` `tsc --noEmit && vite build` | **PASS**（0 错误） |
| 真机隔离 PG16 反事实联调 | `scripts/smoke_v06_counterfactual_pg_docker.py`（端口 `56433`） | **PASS**：优化器成本 `3335.1 → 604.51`（`-81.87%`），`l3_acceptance=false` |
| 契约指纹 / 凭据 / 制度 / 需求覆盖门 | `check_contract_drift.py` / `touchstone.py` / `verify.py --level policy` / `dev_gate.py --only requirements` | **ALL GREEN**：48/48 一致、0 凭据命中、5/5 制度门通过、需求覆盖门 exit 0 |

---

## 3. 诚实已知限制

1. **真实客户 L3 / 独立 DBA 复核未完成**：本里程碑仍不接触真实业务试点，`l3_acceptance` 与 `dba_reviewed` 恒为 `false`。
2. **`smoke_v05_sso_secret_docker.py` 本轮未重构建镜像**：封版时本机网络访问 `auth.docker.io` 超时导致 `docker build` 拉取基础镜像元数据失败；SSO / Secret / Backup Drill 核心逻辑已通过 `test_fde_v05_sso_secrets_airgap.py`、`test_fde_v07_security_redteam.py` 与 `test_fde_v07_integrity_and_convergence.py`（含并发 ABBA 锁压测与篡改快照演练）全量实跑验证，待外网恢复可随时重跑 `smoke_v05_sso_secret_docker.py`。
3. **v0.6 历史未锚定旧证据**：历史未带 `ac_digests` 的旧证据在 ARD v2+ 场景下通过 `unanchored_legacy_evidence=true` 显式标记提醒复核（向后兼容旧数据，不静默破坏旧单测）。
