# Change 4 实施任务清单（`v44-semantics-exposure-and-intake`）

- [x] 1. 注册 3 个新持久化状态域至 HA 注册表（`runtime_feedback`、`human_review_zones`、`pre_cutover_checklist` → 64/64 = 100% HA，0 新增 PG 表），同步更新 `v2/fde/state_io.py`、`v2/fde/repository.py` 与 `v2/fde/pg_snapshot.py`
- [x] 2. 向后兼容扩展 `v2/fde/context_ledger.py`：`business_facts` 增加可选 `semantic_meta`、`system_interfaces` 增加可选 `contract_meta`（含 `side_effect_level` / `retry_safety`，严守 R2 命名红线）
- [x] 3. 实现 `v2/fde/semantics_feedback.py`：只读语义视图与同 `term_key` 冲突检测、运行反馈三态（严守 R4 `outcome_unknown` 与 `non_replayable` 禁自动重试 + PII 脱敏）及 `raw_zone` → `annotation_zone` → `review_zone`（独立四眼签认）→ `golden_eval` 回流飞轮
- [x] 4. 实现 `v2/portal/exposure_guard.py` 并接入 `v2/fde/server_entry.py`、`v2/fde/http_app.py`、`v2/fde/asgi_app.py`、`v2/portal/http_support.py`：独立 `PORTAL_ALLOW_NON_LOOPBACK=1`、四项非回环启动门禁、原生 TLS、`Host`/`Origin` 运行时拦截及基于 `PORTAL_TRUSTED_PROXIES` CIDR 的防欺骗真实 IP 限流
- [x] 5. 实现 `v2/fde/user_autostart.py`：无管理员权限纯 Python 跨平台用户级自启与脱离 Shell 看门狗（Windows 纯 ASCII `.vbs` + 看门狗 / Linux `systemd --user` / macOS `LaunchAgents`）
- [x] 6. 修复 `v2/fde/repo_intake.py` 的 `D-007` 三处盲区：多语言均衡符号提取、`AGENTS.md`/`CLAUDE.md`/`HANDOFF`/`briefs`/`sops` 优先文档与冲突扫描、FastAPI/Flask/Express/Spring 静态代码路由提取
- [x] 7. 拔雷移植净化版 `v2/fde/intake_radar.py`：剥离 SQLite 明细行抽样（仅只读无痕 schema 探测）、`zhclean` 可选平滑降级、多行业去硬编码 ROI 立项 5 件套与 4 类 SOP 文档隐患体检
- [x] 8. 实现 `v2/fde/pre_cutover.py`（`D-075`/`D-078a`/`D-078b`/`D-073`/`D-066` 必答门禁卡，HA 双模 + 角色鉴权 + 事件账）并扩展既有 `v2/fde/preflight.py` 接入 `portal_exposure_security` 与 `pre_cutover_checklist` 预检项
- [x] 9. 实现 `v2/bandi_cli_layer3.py`（`bandi feedback`、`bandi review-zone`、`bandi autostart`、`bandi radar`、`bandi pre-cutover`）与 `v2/console/fde_routes_layer3.py`（薄挂载至 `bandi_cli.py` 与 `fde_routes.py`，受 `portal_only` 404、`engagement_scopes` 403 与 RBAC 保护）
- [x] 10. 沉淀便携 Skill 与四行业现场追问 Rubric 资产包：`skills/bandi-field-discovery-and-cutover/SKILL.md` 与 `skills/bandi-field-discovery-and-cutover/industry-interview-rubrics.md`
- [x] 11. 编写正反例单元与集成回归测试（`tests/unit/test_v44_semantics_and_feedback.py`、`tests/unit/test_v44_portal_exposure_autostart.py`、`tests/unit/test_v44_intake_radar_and_precutover.py`），跑通 5 项硬门禁、全量 pytest、独立多方代码会审与整改闭环
