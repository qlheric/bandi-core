# Change 4 提案：`v44-semantics-exposure-and-intake`（轻量语义层与反馈飞轮 + 安全门户暴露与自启 + 拔雷摸底与切服门禁）

## Why

完成 Change 1（主动式 Harness 驱动）、Change 2（Layer 1 客户体验与认证三分离）与 Change 3（Layer 2 出口治理与双形态验真门禁）后，`v4.4` 闭环仍存在三处来自 12/31 实战与信通院高质量数据集复盘的关键缺口：
1. **业务口径与线上失败缺乏轻量闭环沉淀**：`context_ledger` 尚缺结构化术语/公式与接口副作用/重试安全元数据；运行期失败未按模型/工具/业务三态分层且缺乏 R4 `outcome_unknown` 禁自动重试的显性运行反馈账本与“原始区/标注区/复核区”三区隔离回流黄金集飞轮；
2. **远程客户门户安全暴露与无管理员常驻运维断层**：`--portal-only` 仍混用容器级 `BANDI_ALLOW_CONTAINER_BIND=1`，缺少独立于内部工作台的非回环门户暴露开关、TLS/Secure Cookie/`Host`/`Origin` 强门禁及受信反代真实客户端 IP 限流；Windows/Linux/macOS 缺少无管理员纯 Python 用户级自启看门狗（`D-066` 后台进程随 Agent Shell Job Object 被杀）；
3. **Day-1 摸底盲区、旧仓雷区与切服 Day-0 事故复发风险**：`repo_intake.py` 存在 `D-007` 三处盲区（1,000 符号上限被 `.py` 吃光致前端 TS/React 0 符号、漏扫 `AGENTS.md`/`HANDOFF`/`briefs`、代码路由 0 提取）；`G:\fde-workbench\intake_radar.py` 含 SQLite 明细行抽样、强绑 `zhclean` 与硬编码 ROI 等旧雷；`D-075/078/073/066` 与非 IT 多行业现场追问尚未固化为轻量 Pre-Cutover 必答门禁卡与 Skill/Rubric 包。

## What Changes

1. **轻量语义层 + 运行反馈三态 + 人审三区隔离飞轮（`semantics-and-feedback-flywheel`）**：
   - 直接向后兼容扩展 `v2/fde/context_ledger.py` 的 `business_facts`（可选 `semantic_meta`）与 `system_interfaces`（可选 `contract_meta`含 `side_effect_level`/`retry_safety`），不造第二套语义账本；
   - 新增 `v2/fde/semantics_feedback.py`：提供只读语义视图聚合与口径冲突检测、运行反馈三态记录（`model_error`/`tool_error`/`business_outcome`，严守 R4 `outcome_unknown` 与 `non_replayable` 禁止自动重试）、以及 `raw_zone` → `annotation_zone` → `review_zone`（独立四眼签认）→ 黄金集回流飞轮；接入 `state_io` HA 注册表（0 新增 PG 表）。
2. **独立 `--portal-only` 非回环安全暴露 + 无管理员用户级自启 + `preflight.py` 扩展（`portal-exposure-and-autostart`）**：
   - 新增 `v2/portal/exposure_guard.py` 并接入 `server_entry.py`、`http_app.py`、`asgi_app.py`、`v2/portal/http_support.py`：新增独立 `PORTAL_ALLOW_NON_LOOPBACK=1`（绝不放宽内部工作台），强制 TLS 或受信代理 HTTPS、`PORTAL_COOKIE_SECURE=1`、`Host`/`Origin` 白名单校验，并升级 `client_ip()` 为仅信任 `PORTAL_TRUSTED_PROXIES` CIDR 网段内 `X-Forwarded-For` 的防欺骗真实 IP 解析；
   - 新增 `v2/fde/user_autostart.py` 与 `bandi autostart` CLI：纯 Python 标准库、零管理员权限的跨平台用户级自启与脱离 Shell 看门狗（Windows 纯 ASCII `.vbs` + Python 看门狗 / Linux `systemd --user` / macOS `LaunchAgents`）；
   - 扩展既有 `v2/fde/preflight.py`：新增门户公网暴露安全基线核查与项目级 Pre-Cutover 必答门禁核查。
3. **修复 `repo_intake.py`（`D-007`）+ 拔雷移植 `intake_radar.py` + Pre-Cutover 必答门禁与 4 行业 Skill/Rubric 包（`field-intake-and-precutover`）**：
   - 升级 `v2/fde/repo_intake.py`：按语言桶均衡符号采样消除前端 0 符号、扩大优先文档扫描覆盖 `AGENTS.md`/`CLAUDE.md`/`HANDOFF`/`briefs`/`sops`、新增 FastAPI/Flask/Express/Spring 只读代码路由静态提取；
   - 新增净化版 `v2/fde/intake_radar.py`：彻底剥离 SQLite 明细行抽样（复用只读无痕 schema 探测）、将 `zhclean` 改为可选增强（缺失时纯内建引擎降级不崩溃）、移除硬编码 ROI 与单一药企假设，支持多行业 5 件套与 4 类 SOP 隐患体检；
   - 新增 `v2/fde/pre_cutover.py`（接入 `state_io` HA 注册表，全仓 `64/64 = 100%` HA，0 新增 PG 表）、CLI 子命令与 HTTP 端点（`v2/bandi_cli_layer3.py`、`v2/console/fde_routes_layer3.py`），以及 `skills/bandi-field-discovery-and-cutover/`（`SKILL.md` + `industry-interview-rubrics.md`）。

## Capabilities

### New Capabilities
- `semantics-and-feedback-flywheel`: 轻量语义层扩展（直接复用 `context_ledger`）、运行反馈三态（严守 R4）与人审三区隔离失败回流黄金集飞轮。
- `portal-exposure-and-autostart`: 独立 `--portal-only` 非回环安全暴露门禁、受信反代真实 IP 限流、无管理员跨平台用户级自启看门狗与 `preflight` 扩展。
- `field-intake-and-precutover`: `repo_intake` `D-007` 盲区修复、拔雷净化版多源 `intake_radar`、持久化 Pre-Cutover 必答门禁卡与 4 行业现场追问 Skill/Rubric 包。

### Modified Capabilities
- None

## Impact

- **持久化与 HA 契约**：`PERSISTENT_STATE_REGISTRY` 由 61 域增至 64 域（`runtime_feedback`、`human_review_zones`、`pre_cutover_checklist`），全部经 `state_io` 复用 `bandi_kv_documents` / `bandi_run_events`，0 新增 PG 表，不改 `engagement.json` 与客户 Portal 不可变快照结构。
- **契约与红线**：`vendor/**` 五份只读契约 0 修改；严守 R1–R6（零第二状态机、零 R2 违禁标识符、R4 `outcome_unknown` 禁自动重试、零 stderr 判成败）；不触碰 `18086` 运行服务与 `G:\fde-workbench` 源文件（只读参考）。
