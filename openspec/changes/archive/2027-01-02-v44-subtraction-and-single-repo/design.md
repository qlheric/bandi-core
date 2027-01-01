# Design

## Context

详见 `proposal.md`。当前 `bandi-core` 已完成 Change 1～4（64/64 HA 注册表、3270 项单测 0 失败、5 项硬门禁全绿、`fde-ui` 111,006 / 117,760 B gzip、`bandi-edge.exe` 已具备本地 `cargo` 工具链可重编）。Change 5 聚焦五项高信号“真减法 + 单仓收口”改动，确保不破坏任何现有测试、不突破行数/gzip 预算、不削弱 R1/R2/R6 制度红线，且严格遵守跨工作区修改安全门禁。

## Goals / Non-Goals

**Goals:**
- `AdminView.tsx` 真正消费 `governance_tier.relaxable_ceremonies.collapsed_enterprise_panels`，只折叠企业重卡（`TemplateCatalogPanel` / 全局治理跳转条 / `TeamGovernancePanel`），绝不隐藏 solo 核心面板。
- `bandi fde` 99 条扁平命令收敛为 5 大名词族（`eng`/`ac`/`portal`/`ops`/`admin`），同时零破坏保留全量旧平铺别名；`bandi up` 增加 4 项实用快捷参数且 `--lan` 严格 fail-closed。
- Rust `doctor.rs` 与 Python `edge_bridge.py` 实现 100% 对称的默认真只读零写入体检，显式 `--probe-write` 执行写删探针；重编 `bandi-edge.exe` 并通过 `cargo test`。
- 退役 2 份旧 `.ps1` 自启脚本，将 `.ps1` 防回流扫描并入 `audit_legacy_retirement.py`，严守 `verify.py` R2 不收窄。
- 无损收编 `G:\fde-workbench\packs\` 全部 10 份 `SKILL.md` 到 `skills/fde-playbooks/`，生成 10 Skill + 5 子系统 + 18 测试等价核验台账；经老大确认后决定是否对外部 `G:\fde-workbench` 落无损归档标记提交。

**Non-Goals:**
- 不改造 `QuickDeliveryWizard`、`ContextLedgerPanel` 或 `OverviewView` 的大范围 UI 重构（保持 `fde-ui` 体积安全、聚焦 Change 5 明确清单）。
- 不删除任何既有 `scripts/fde.py` 旧子命令或修改其既有参数/JSON 返回结构（向后兼容优先）。
- 不删除 `G:\fde-workbench` 的任何历史代码或 Git 提交；未获老大确认前绝不写入工作区外目录。
- 不修改 `vendor/**`、不削弱 `scripts/verify.py` 的 R2 关键词列表。

## Decisions

### 1. `AdminView.tsx` 治理档位折叠策略
- **决策**：在 `AdminView.tsx` 的 `useEffect` 中并行调用既有的 `getGovernanceTier(engagementId)`（`fde-ui/src/api/ops.ts:111`），若返回 `relaxable_ceremonies.collapsed_enterprise_panels === true`（即 `solo_fast`），默认收起包含 `TemplateCatalogPanel`、全局治理跳转条与 `TeamGovernancePanel` 的企业治理区块，在底部渲染轻量摘要条（展示当前档位徽章 + `展开企业治理重卡` / `收起企业治理重卡` 切换按钮）；`enterprise_strict` 或接口请求失败时默认保持展开（fail-open for visibility，绝不让用户找不到已有功能）。
- **替代方案**：从 `BANDI_DEPLOYMENT_PROFILE` 推断 → 否定（三方会审已实锤该环境变量后端无读取方，必须以权威 `governance-tier.json` 为准）。

### 2. `bandi fde` 99→5 家族收敛与零破坏别名映射
- **决策**：新增轻量映射模块 `scripts/fde_cli/family_router.py`，将全部 99 条命令精确归类到 5 个顶层家族：
  - `eng`（立项与上下文）：`create`, `activate`, `portfolio`, `trace`, `intake-repo`, `pg-intake-build`, `data-opportunity-save`, `context-*`, `ard-*`, `clause-registry-*`, `poc-*`, `manifest-*`, `profile-set`, `demo-prepare`, `l3-accept`, `quota-renegotiate`
  - `ac`（交付、验证与评测）：`ac-*`, `dispatch-plan`, `promote-task`, `evidence-*`, `eval-*`, `shadow-*`, `receipt-import`, `scorecard-save`, `local-*`, `capability-packs`, `dogfood-run`
  - `portal`（发布、简报与交接）：`packet-save`, `exec-brief`, `exec-brief-verify`, `compliance-pack-*`, `export-compliance-pack`, `handover-*`, `post-launch-review-add`
  - `ops`（预检、巡检、备份、索引与合规清理）：`preflight`, `patrol-*`, `backup-*`, `airgap-*`, `index-*`, `sla-triage`, `legal-hold`, `purge`
  - `admin`（团队、员工、插件、模板与供应商）：`operator-*`, `agent-*`, `plugin*`, `template-*`, `vendor-*`, `benchmark-register`
- **解析机制**：
  - 当用户调用 `scripts/fde.py <family> <subcmd> [args...]` 时，`family_router` 剥离 `<family>` 前缀并将短动作或原命令名规范化后转发给现有子命令解析器（例如 `bandi fde eng create ...`、`bandi fde ac dispatch ...` 或 `bandi fde ac ac-dispatch ...`、`bandi fde ops preflight ...`）；
  - `scripts/fde.py --help` 自定义简洁帮助文本仅列 5 大族 + `bandi fde <family> --help` 列出该族内命令 + `--list-all-commands` 列出全部兼容别名；
  - 直接调用旧平铺命令（如 `scripts/fde.py create ...`）直接透传既有 parser，0 性能损耗、0 破坏。

### 3. `bandi up` 快捷参数与 fail-closed `--lan`
- **决策**：在 `v2/bandi_cli.py` 为 `up` 新增 `--workspace`、`--llm-url`、`--enable-docker`、`--lan`：
  - `--workspace`：校验为已存在目录并去重追加至 `BANDI_ALLOWED_WORKSPACES` 与 `BANDI_ALLOWED_INTAKE_ROOTS`（同时写 `BANDI_DEFAULT_WORKSPACE`）；
  - `--llm-url`：复用 `v2/fde/local_executor.validate_local_base_url` 校验（严拒 userinfo、query、fragment 与公有云/元数据 SSRF），写入真实消费变量 `BANDI_LOCAL_LLM_BASE_URL`；
  - `--enable-docker`：写入真实消费变量 `BANDI_PATCH_DOCKER_VERIFIER=1`；
  - `--lan`：未与 `--portal-only` 同传时直接退出码 2（绝不放宽内部工作台回环边界）；与 `--portal-only` 同传时，若 `host` 仍为回环则切换为 `0.0.0.0`、向子进程附带 `--allow-portal-non-loopback`，并立即调用 `exposure_guard.validate_portal_exposure_config(..., portal_only=True, allow_portal_non_loopback_flag=True, env=child_env)`，缺任一项 TLS/Secure Cookie/Host/Origin 前提即退出码 2（即使 `--dry-run` 也必红拦截），且计划区分 `listen_url` 与已校验的 `portal_url`。

### 4. Rust `doctor.rs` & Python `edge_bridge.py` 只读默认对齐
- **决策**：
  - `doctor.rs` 的 `run_doctor(data_dir, ports, airgap_mode, probe_write, version)` 新增 `probe_write: bool` 参数（默认 `false`）；
  - `check_data_dir(data_dir, probe_write)`:
    - 默认 `probe_write=false`：执行 `fs::metadata(dir)` + `fs::read_dir(dir)`（验证存在且可读）+ 敏感文件检查（`.env`/`id_rsa`/`id_ed25519`），并检查 `meta.permissions().readonly()`（若目录元数据标记只读则给 `warn` 说明），全程零文件创建、零目录 `mtime` 修改；
    - 显式 `probe_write=true`：执行既有 `probe_data_dir_write(dir)`（原子写/刷盘/回读/删除临时探针）+ 敏感文件检查。
  - `DoctorReport::to_json` 增加 `"read_only_probe": !self.probe_write`；`main.rs` 接收 `--probe-write`；`support_bundle.rs` 显式传 `probe_write=false`（生成排障包绝不污染数据目录）；
  - `v2/fde/edge_bridge.py:run_edge_doctor(..., probe_write: bool = False)` 对齐传入 `--probe-write`，Python 回退路径亦同步实现零写入默认（含敏感文件检测）与 `probe_write=True` 临时探针检测，输出 `read_only_probe` 字段；`bandi doctor` CLI 增加 `--probe-write`。

### 5. `.ps1` 退役与防回流扩展 + 10 份 Skill 收编
- **决策**：
  - 物理删除 `scripts/install_autostart.ps1` 与 `scripts/install_console_autostart.ps1`；
  - `scripts/audit_legacy_retirement.py` 增加 `RETIRED_LEGACY_PATHS` 条目与 `_scan_ps1_violations(root)`（扫描活跃 `scripts/**/*.ps1` 与 `deploy/**/*.ps1`，屏蔽注释中说明性引用？不，活跃 `.ps1` 脚本本身不应出现已退役文件名 `feishu_gateway.py`、`daily_report.py`、`console_watchdog.cmd`、`v2/touch`、`v2.console.server` 或硬编码 `G:\Agentwork_v2`），结果写入 `ps1_violations` 并纳入 `ok` 判定；
  - 10 份 Skill 收编至 `skills/fde-playbooks/<pack>/<skill>/SKILL.md`，逐文件运行 `security_primitives.scan_string_for_pii_or_secret` 确认 0 命中并生成 `skills/fde-playbooks/MANIFEST.json`（含 `skill_id`、`pack`、`rel_path`、`sha256`、`bytes`、`target_roles`）。

## Risks / Trade-offs

- **[Risk] `bandi-edge.exe` 重编受 Windows 端点防护或测试缓存干扰** → 复用既有 `rust/bandi-edge` 零外部 crate 构建（无需联网下载 crates.io），运行 `cargo test` 与 `cargo build --release` 后通过 `edge_bridge.run_edge_doctor` 实测新二进制行为并验证无残留临时文件。
- **[Risk] `scripts/fde.py` 修改 help/路由破坏既有 99 条子命令测试** → 所有既有平铺命令直接走原生子解析器路径，`family_router` 仅拦截显式 5 大家族首词（经核验 99 条命令中无任何命令名为 `eng`/`ac`/`portal`/`ops`/`admin`），零命名冲突。
- **[Risk] 跨工作区修改 `G:\fde-workbench` 越权** → 严格作为独立可选项列出，未获老大明确确认前绝不写入 `G:\fde-workbench` 任意文件；确认后亦仅新增只读说明 `ARCHIVED.md` + `README.md` 顶部指针并单条本地 commit，零删文件且可通过核对 SHA 后执行非破坏性 `git revert --no-edit <archive_sha>` 安全撤销。
