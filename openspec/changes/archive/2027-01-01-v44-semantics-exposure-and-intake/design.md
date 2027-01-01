# Change 4 技术设计：`v44-semantics-exposure-and-intake`

## 1. 架构原则与红线约束

1. **绝不造第二套账本 / 第二状态机（R1）**：
   - 轻量语义层直接以可选字段 `semantic_meta` / `contract_meta` 落于既有 `v2/fde/context_ledger.py`（`business_facts` / `system_interfaces`），旧记录 100% 兼容；
   - `runtime_feedback`、`human_review_zones`、`pre_cutover_checklist` 全部登记进 `v2/fde/state_io.py:PERSISTENT_STATE_REGISTRY`（`61 → 64` 域，`100%` 零共享盘 HA，0 新增 PG 表），`repository.py` 增补 `WIRED_HA_MODULES`，`pg_snapshot.py` 补齐导出。
2. **严守 R2 / R4 / R6 与只读契约**：
   - `vendor/**` 48 份文件零修改；
   - 所有新增 Python 标识符与字段名绝不包含 R2 违禁词根（`idempot`、`budget`、`audit`）；写接口重放安全字段命名为 `retry_safety`（`safe_replay` / `non_replayable` / `requires_approval`）；
   - `outcome_status == "outcome_unknown"` 在 `semantics_feedback.py` 内硬性派生 `auto_retry_allowed = False`（R4）；
   - 不混用 `stderr` 与退出码判成败（R6），全部纯 Python 标准库（零新增第三方依赖）。
3. **不破坏 3,259 条既有单测与模块行数预算**：
   - 新 CLI 子命令独立封装至 `v2/bandi_cli_layer3.py`（`bandi_cli.py` 仅薄挂载）；
   - 新 HTTP 路由独立封装至 `v2/console/fde_routes_layer3.py`（`fde_routes.py` 保持 ≤ 560/760 行）；
   - `portal_exposure_guard` 仅在开启 `PORTAL_ALLOW_NON_LOOPBACK=1` 或显式配置 `PORTAL_ALLOWED_HOSTS`/`PORTAL_ALLOWED_ORIGINS` 时激活，默认本地回环测试 100% 无感兼容。

## 2. 模块设计与数据契约

### 2.1 `v2/fde/context_ledger.py`（增量扩展） + `v2/fde/semantics_feedback.py`（新建）
- **`context_ledger.py`**：
  - `add_business_fact` / `revise_business_fact` 增加可选 `semantic_meta: Mapping[str, Any] | None = None`（规范校验 `term_key`、`aliases`、`metric_formula`、`entity_domain`、`boundary_rules`），默认 `{}`，读取旧文档缺字段自动兼容；
  - `add_system_interface` 增加可选 `contract_meta: Mapping[str, Any] | None = None`（规范校验 `http_method`、`path_pattern`、`side_effect_level` ∈ `{"read_only", "append_only", "mutating_write"}`、`retry_safety` ∈ `{"safe_replay", "non_replayable", "requires_approval"}`、`owner_system`）。
- **`semantics_feedback.py`**：
  - `build_semantic_view(data_dir, engagement_id)`：只读聚合 `context_ledger`，产出 `terms`、`term_conflicts`（同 `term_key` 多条不同 `statement`/`metric_formula` 活跃事实）、`interfaces`（含副作用与重放安全统计）；
  - `record_runtime_feedback(...)` & `list_runtime_feedback(...)`：三态 `FEEDBACK_LAYERS = ("model_error", "tool_error", "business_outcome")`、`OUTCOME_STATUSES = ("known_failure", "known_success", "outcome_unknown")`，写入 `state_io` `jsonl_stream` 域 `runtime_feedback`；当 `outcome_status == "outcome_unknown"` 或关联 `interface_id` 为 `non_replayable` 时，强制 `auto_retry_allowed = False`；
  - 三区隔离人审飞轮（`human_review_zones` `json_doc` 域，带 HA CAS 锁 + 进程文件锁）：
    - `ingest_raw_feedback_sample` → `raw_zone`（只读快照 + `sample_sha256` + PII 脱敏）；
    - `annotate_feedback_sample` → `annotation_zone`（标注员 `annotator` 填三态归因、断言类型、`target_path` 经 `golden_eval._validate_target_path` 预检）；
    - `review_feedback_sample` → `review_zone`（独立复核人 `reviewer`，硬拦截 `reviewer.lower() == annotator.lower()` 抛 `sod_violation`）；
    - `promote_reviewed_sample_to_golden` → 仅允许 `review_zone` `decision == "approved"` 样本调用 `golden_eval.register_golden_case`（候选工作区对齐、幂等回填 `promoted_golden_case_id`）。

### 2.2 `v2/portal/exposure_guard.py`（新建） + `server_entry.py` / `http_app.py` / `asgi_app.py` / `v2/portal/http_support.py`
- **环境变量契约**：
  - `PORTAL_ALLOW_NON_LOOPBACK=1`（或 CLI `--allow-portal-non-loopback`）：仅作用于 `--portal-only`，绝不放宽内部工作台；
  - `PORTAL_TLS_CERTFILE` + `PORTAL_TLS_KEYFILE`：原生 TLS 证书/私钥路径；
  - `PORTAL_TRUST_PROXY=1` + `PORTAL_TRUSTED_PROXIES=<ip/cidr 逗号分隔>` + `PORTAL_PUBLIC_BASE_URL=https://...`：受信反向代理 TLS 终结模式；
  - `PORTAL_COOKIE_SECURE=1`、`PORTAL_ALLOWED_HOSTS=<host 逗号分隔>`、`PORTAL_ALLOWED_ORIGINS=<origin 逗号分隔>`。
- **核心函数**：
  - `validate_portal_exposure_config(host, *, portal_only, env=None)`：返回 `{ok, mode, non_loopback, tls_mode, allowed_hosts, allowed_origins, trusted_proxy_networks, errors}`；非回环且 `portal_only=True` 时必须满足 4 项前提，否则返回详细 `errors` 供 `server_entry.py` 拒启动与 `preflight.py` 判 `fail`；
  - `resolve_trusted_client_ip(peer_ip, x_forwarded_for, *, env=None)`：解析 `PORTAL_TRUSTED_PROXIES` IP/CIDR，仅当 `PORTAL_TRUST_PROXY=1` 且 `peer_ip` 属于受信代理网段时，从右向左剔除受信代理 IP 取真实客户端 IP；否则直接返回 `peer_ip`；接入 `v2/portal/http_support.py:client_ip`；
  - `validate_portal_request_headers(method, host_header, origin_header, referer_header, *, env=None)`：当显式配置白名单或开启 `PORTAL_ALLOW_NON_LOOPBACK=1` 时，校验 `Host`（含端口规范化）与写方法 `Origin`/`Referer`，分别返回 `(421, "invalid_host", ...)` 或 `(403, "forbidden_origin", ...)`；接入 `asgi_app.py` 中间件与 `http_app.py` `FdeHandler`。

### 2.3 `v2/fde/user_autostart.py`（新建） + `v2/fde/preflight.py`（扩展）
- **`user_autostart.py`**：
  - 支持 `role ∈ ("console", "portal")`、`platform_override`（便于在 Windows CI 中完整单测 Windows/Linux/macOS 三平台渲染逻辑！）；
  - 生成用户目录 `bandi_watchdog_<role>.py`（独立进程组 `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS`、崩溃指数退避重启、单日志 5 MiB 轮转、零密钥写入）；
  - Windows 生成纯 ASCII `bandi-<role>.vbs`（严格断言 `isascii()`）写入用户级 Startup 目录；Linux 生成 `systemd --user` unit；macOS 生成 `LaunchAgents` plist；
  - `uninstall_autostart` 仅删除启动入口，保留 `data_dir` 与日志。
- **`preflight.py`**：
  - 接入 `_check_portal_exposure_security(strict_privatization)` 与 `_check_pre_cutover_readiness(data_dir, engagement_id, strict_privatization, allowed_engagements)`（单项目检查同受 `allowed_engagements` 隔离）。

### 2.4 `v2/fde/repo_intake.py`（修复 D-007） + `v2/fde/intake_radar.py`（拔雷移植） + `v2/fde/pre_cutover.py`（新建） + `skills/bandi-field-discovery-and-cutover/`
- **`repo_intake.py`**：
  - `_summarize_code_symbols`：先跑 `edge_bridge.list_symbols_fast(..., max_symbols=2000)`，再检查工作区前端/多语言文件扩展名（`.ts`/`.tsx`/`.js`/`.jsx`/`.vue`/`.java`/`.go`/`.rs`），若某语言家族在被截断或未覆盖集合中符号数为 0，执行按扩展名均衡配额的只读补扫并合并统计（输出 `by_language_family` 与 `coverage_balanced=True`）；
  - `_is_priority_doc`：显式纳入 `agents.md`、`claude.md`、`handoff*.md`、`brief*.md`、`runbook*.md`、`sop*.md`、`contract*.md`、`sow*.md` 及 `briefs/**`、`handoff/**`、`sops/**`、`specs/**`；
  - `_extract_code_api_routes`：在扫描 `.py`/`.ts`/`.tsx`/`.js`/`.jsx`/`.java` 源码文件（`<= 256 KiB`）时纯正则静态提取 FastAPI/Flask/Express/Spring 路由，区分 `read_only`（GET/HEAD/OPTIONS）与 `write_action_candidate`（POST/PUT/PATCH/DELETE，写入 `context_ledger` 时仍走安全 `open_questions` 提示补 `approval_policy`，不旁路写门禁）。
- **`intake_radar.py`**：
  - `run_radar_data`：完全剥离 SQLite `SELECT ... LIMIT` 导出逻辑，改为调用 `field_discovery._inspect_sqlite_schema_readonly`；`zhclean_exe` 为可选参数，未配置/不存在时使用内建 `field_discovery._profile_csv_file`/`_profile_jsonl_file` + `edge_bridge` 产出同构 `data_radar_card.json`/`.md`（`engine="builtin_readonly"`）；
  - `run_radar_docs`：复用 `security_primitives` + 跨平台 symlink/NTFS junction 逃逸阻断，扫描 4 类 SOP 隐患（版本/作废混排、不可解析/扫描件占比、缺失元数据、PII 类别告警）；
  - `run_discover_pack`：支持 `general`/`manufacturing_erp`/`creative_studio`/`pharma_gxp`/`finance` 5 预设，03 模板为纯待填参数 YAML（零硬编码 `$1200` / 假占比），`requires_human_ard_lock=True`。
- **`pre_cutover.py`**：
  - 5 项必答门禁卡模板（`D-075`、`D-078a`、`D-078b`、`D-073`、`D-066`），支持 `load_pre_cutover_checklist`、`save_pre_cutover_checklist`（`fde_lead`/`tenant_admin` 权限 + HA CAS + 事件账记录）、`evaluate_pre_cutover_readiness`。
- **`skills/bandi-field-discovery-and-cutover/`**：
  - `SKILL.md` + `industry-interview-rubrics.md`（4 行业追问话术 + Pre-Mortem 雷区反问清单）。
