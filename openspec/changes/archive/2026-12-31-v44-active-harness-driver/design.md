# Design

## Context

详见 `proposal.md` 的背景与目标。当前仓库在 `v4.3.3` 后已具备完整的隔离沙箱、Tier-0/Tier-1 验真、四眼 SoD、补丁交接包（`v2/fde/patch_handoff_pack.py`）、HITL 接管（`v2/fde/patch_takeover.py`）、安全 Git 落地（`v2/fde/patch_git_apply.py`）、客户驳回反向投影（`v2/portal/readiness.py`）与标准 MCP Streamable HTTP 服务端（`v2/fde/mcp_streamable_http.py`），但仍受以下硬边界约束：

- **单文件行数红线**：`ac_worker.py`（697/700）、`patch_sandbox.py`（648/650）、`worker_runtime.py`（1348/1350）已贴顶，严禁向这三个文件堆砌新功能；`AcWorkerPanel.tsx`（420/550）、`http_api.py`（391/950）、`fde_routes.py`（447/920）须维持充裕余量。
- **前端首包 Gzip 预算**：`fde-ui` 110,628 / 117,760 B（余量 7,132 B）；`fde-portal` 85,000 / 87,040 B（余量 2,040 B），本变更不对 `fde-portal` 做任何改动。
- **双模存储与制度红线**：必须同时兼容默认 File-First（`v2/fde/store.py`）与可选 PostgreSQL/SQLite HA（`v2/fde/pg_repository.py`），零新增数据库表；严守 R1（无第二状态机）、R2（非白名单 `v2/**` 不出现 `idempot`/`budget`/`audit` 标识符）、R3（危险写走 PEP/本地显式操作）、R4（`outcome_unknown` 禁自动重试）、R6（禁 `stderr` 与 `returncode`/`success` 并列判成败）及五份只读 `vendor/**` 契约零改动。
- **CLI 启动纪律**：`v2/bandi_cli.py` 顶层仅导入 Python 标准库，确保 `bandi --help` 与离线独立安装零重模块导入开销。

## Goals / Non-Goals

**Goals:**
- 以纯只读派生引擎（`v2/fde/harness_driver.py`）提供单一权威的 10 阶段交付驱动状态机，CLI（`bandi next`）、HTTP（`GET /api/fde/engagements/{eid}/next`）与 MCP（`bandi_next_action`）100% 同构同口径。
- 将一期 5 类临时脚本操作（`deliver`、`takeover`、`pack-export`、`apply-pack --dry-run`、`rework`）全部收编为原生 `bandi` CLI，复用现有领域内核而不重复造轮子。
- 建立结构化、不可自伪造运行器可信度的 `Evidence.fidelity` 元数据与诚实缺口汇总契约，为 Change 2（Portal 诚实披露卡）奠定唯一数据真相源。
- 提供懒加载 FDE UI 直接补丁导入与框架无关的外部强 Agent Skill（`skills/bandi-harness-driver/SKILL.md`）。

**Non-Goals:**
- 不新增独立进程、独立守护服务或数据库新表；不在本变更中引入 Web UI 直接在宿主机执行 `git apply/checkout` 的后门。
- 不修改 `fde-portal` 代码与客户快照 5 键白名单（留给 Change 2）。
- 不实现容器化 `bandi gate-branch` 与 `enforce_egress` 统一出口守卫（留给 Change 3）。

## Decisions

### Decision 1: 纯只读派生状态机（`v2/fde/harness_driver.py`）替代持久化流程表
- **选择**：新增独立模块 `v2/fde/harness_driver.py`，输入 `data_dir` + `engagement_id`（及可选只读 `workspace` 提示），调用既有 `api.engagement_detail()` 与 `evidence_fidelity.summarize_fidelity_gaps()`，纯函数确定性推导出 `HarnessNextAction` JSON（含 `schema_version="bandi-harness-next/1.0"`、`phase`、`priority`、`headline`、`why`、`blockers`、`fidelity_gaps`、`honesty_banner_required`、`required_artifacts`、`recommended_commands`、`target_ac_ids`、`pending_run_ids`）。三端外层信封明确约定：CLI `bandi next --json` 输出 `{"ok": true, "next": <plan>}`，HTTP `GET /api/fde/engagements/{eid}/next` 输出 `{"next": <plan>}`，MCP `bandi_next_action` 的 `structuredContent` 直接返回 `<plan>`（核心 `<plan>` 载荷 100% 同构同源）。
- **10 阶段确定性优先级顺序**：
  1. `intake_gate`（`stage == "draft"`）
  2. `client_rework`（存在尚未作废旧快照证据的被驳回 AC；执行 `bandi rework` 作废旧证据后自动流转进入 `ac_delivery` → `independent_review` → `pack_and_apply` → `portal_publish_and_signoff`，避免重修死循环）
  3. `impact_backcheck`（`context_ledger.open_impact_alerts_count > 0`）
  4. `discovery_and_ard`（Discovery Brief 门禁未过、无 ARD 或 ARD 未锁；若无 raw_sources 同时提示先跑 `bandi discover --apply`）
  5. `independent_review`（存在 `completed` 且 `review is None` 的活跃 `ac_runs`，排除已被人类驳回与旧 ARD 过时运行，引导跨家族 AI 实审 + 独立人类 SoD 签认）
  6. `pack_and_apply`（存在已通过四眼复核但尚未晋升证据的活跃 `ac_run`，优先引导 `ac-promote` 晋升覆盖对应 AC，并对补丁类运行同步给出 `bandi pack-export` / `bandi apply-pack --dry-run` 命令）
  7. `ac_delivery`（存在 `ac_uncovered` 或失败待接管的补丁运行，分别给出 `bandi deliver` 或 `bandi takeover` 命令；若包含客户驳回重修中的 AC 则优先置顶）
  8. `fidelity_and_packet`（所有 AC 已覆盖，但缺 `GoLivePacket`、重修后上线包未刷新，或存在未验证环境真伪维度/显式缺口，强制显性列出缺口并给出补证/组装上线包指引，绝不默认报“全绿”）
  9. `portal_publish_and_signoff`（重修补证后待切可见性并重发快照 / 未发布快照 / ARD 领先已发布快照 / 紧急变更复盘逾期 / 等待客户双签）
  10. `cutover_and_handover`（交付放行就绪或进入灰度/交接演练阶段 → 提示 ShadowRun、交接演练与离线交接报告导出）
- **备选方案与取舍**：备选为在 `<engagement_dir>/harness-state.json` 持久化工作流状态机。**拒绝原因**：直接违反 R1（第二状态机）且极易与 `events.jsonl` / `readiness` / `ac_runs` 漂移分叉；纯只读派生天然零漂移、零迁移、File-First 与 PG-HA 零差异。

### Decision 2: `Evidence.fidelity` 可选字段 + 服务端派生 `verified_by_runner`
- **选择**：
  - 新增 `v2/fde/evidence_fidelity.py` 定义受控常量与校验器 `normalize_fidelity(raw, *, verified_by_runner=False)`：
    - `data_scale`: `unknown | synthetic_demo | partial_sample | full_prod_mirror`
    - `surface`: `unknown | unit | api | cold_browser | real_schedule`
    - `time_regime`: `unknown | intraday | post_market | cross_regime | n_a`
    - `dep_lock_verified`: `bool`
    - `verified_by_runner`: `bool`（**强制由服务端调用点决定，忽略外部传入值**）
    - `unverified_gaps`: `list[str]`（经 `security_primitives.scrub_text_pii_and_secrets` 脱敏，最多 20 条、每条 ≤240 字符）
  - 在 `v2/fde/models.py:Evidence` 增加可选字段 `fidelity: dict[str, Any] = field(default_factory=dict)`，`as_dict()` 始终安全拷贝；在 `v2/fde/store.py:load_evidence` 与 `v2/fde/pg_repository.py:load_evidence` 同步做旧记录向后兼容反序列化（无该字段时默认 `{}`，绝不抛错）。
  - `writer.record_evidence(..., fidelity=...)` 固定传入 `verified_by_runner=False`；`ac_worker_review.promote_ac_run_to_evidence(..., fidelity=...)` 仅当 `record.patch_proposal.tier1_report` 实跑通过且调用方未声明超出单元测试边界的高规格生产维度（`partial_sample`/`full_prod_mirror`/`api`/`cold_browser`/`real_schedule`/`dep_lock_verified=true`）时，才由服务端将 `verified_by_runner=True` 并默认 `surface="unit"`（`deterministic_workspace_check` 仅文件枚举不置 `verified_by_runner=True`；任何超出 Tier-1 边界的自报维度强制降级为 `verified_by_runner=False`）。同时 `summarize_fidelity_gaps` 要求每项生产维度须与 `verified_by_runner=True` 落在同一条证据上，杜绝跨证据“拼图漂绿”。
  - 在 `v2/fde/api.py:engagement_detail` 仅以**可选非必填字段**附加 `fidelity_summary`（与 `openspec/contracts/fde-api-v1.0.schema.json` `properties`、`fde-ui/src/types.ts` 同步，**绝不加入 `required`，绝不暴露进 `fde-portal/src/types.ts`**）。
- **备选方案与取舍**：备选为独立 sidecar 文件 `evidence-fidelity.json`。**拒绝原因**：证据作废/跨进程锁/PG-HA 迁移需要额外维护一套文档命名空间与一致性清理；直接挂在 `Evidence` 可选字段上随既有锁与 `evidence` 文档原子存取，零新增命名空间且 100% 兼容历史文件。

### Decision 3: 顶层 `bandi` 懒加载分发（`v2/bandi_cli_harness.py`）+ `prepare_ac_rework` 领域抽离
- **选择**：
  - 将新增的 5 个顶层 CLI 处理器（`next`、`deliver`、`takeover`、`pack-export`、`rework`）集中实现在 `v2/bandi_cli_harness.py`，由 `v2/bandi_cli.py` 在命中对应子命令时再懒导入，确保 `bandi --help` 顶层仅标准库零重依赖。
  - `bandi deliver` 支持 `--patch-file` 自动识别两种格式：① JSON（列表或含 `edits`/`patch_edits` 键的对象）；② `FILE: <path>` + `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` 文本块（复用既有解析能力），传入 `ac_worker.dispatch_ac_run(..., mode="local_patch_proposal", patch_edits=...)`，绝不绕过沙箱、数据密级或测试文件锁；同时同步把 `local_patch_proposal` 与 Docker 参数补入 `scripts/fde_cli/v20_cmds.py`（解决 `D-032`）。
  - `bandi apply-pack` 在既有 `v2/fde/patch_git_apply.py` 新增只读预检函数 `dry_run_apply_patch_handoff_pack(pack_zip, target_repo, git_branch, worktree_dir=None)`：执行离线验签 + `extract_unified_diff_paths` + 分支名安全检查 + 目标仓 `.git/config` 危险项扫描 + 分支不存在校验 + 原地工作树干净度检查 + 基准文件 SHA-256 核验，**零字节修改、零分支创建**。
  - 将 `v2/console/fde_routes_delivery.py` 内联的 `serve_ac_prepare_rework` 核心逻辑抽离为 `v2/fde/harness_driver.py:prepare_ac_rework()`，HTTP 路由与 `bandi rework` CLI 共用同一真相实现。
- **命名红线守卫（R2 / R6）**：所有新增 `v2/**` 文件严格避免出现含 `idempot` / `budget` / `audit` 子串的 Python `NAME` 标识符，也不在同一文件并列使用 `stderr` 与 `returncode`/`success`，确保 `scripts/verify.py --level policy` 一次 5/5 绿灯。

### Decision 4: 复用既有 MCP Streamable HTTP 服务端新增 `bandi_next_action`（零写越权）
- **选择**：直接在 `v2/fde/mcp_streamable_http.py` 的 `build_mcp_tool_definitions()` 与 `tools/call` 分发中增量注册 `bandi_next_action`（入参仅 `engagement_id`，`annotations.readOnlyHint = True`），复用既有 Origin DNS Rebinding 校验、`Mcp-Session-Id` 绑定、`engagement_scopes` 越权阻断与 `portal_only=True` 404 隔离，并在 `build_a2a_agent_card` 中增补该只读 Skill 宣言。
- **配套便携 Skill**：在 `skills/bandi-harness-driver/SKILL.md` 固化外部强 Agent 反向驱动协议，覆盖 4 步循环与红线约束，供 Claude Code / Codex / Antigravity / DSH 直接加载。
- **备选方案与取舍**：备选为新增独立 stdio MCP Server 脚本。**拒绝原因**：会导致鉴权与作用域规则出现第二套实现且与已有 `POST /mcp`（MCP 2025/2026 标准）分裂；HTTP 复用既有四重安全闸，CLI 侧强 Agent 同时可直接调 `bandi next --json` 零网络启动。

### Decision 5: `fde-ui` 懒加载补丁导入与引导式 `apply-pack` 衔接
- **选择**：
  - 新增 `fde-ui/src/components/PatchImportModal.tsx`，在 `AcWorkerPanel.tsx` 中以 `React.lazy(() => import('./PatchImportModal'))` 按需加载（零首包增重，且 `AcWorkerPanel.tsx` 保持 ≤450 行）。
  - 复用既有 `POST /api/fde/engagements/{eid}/ac-runs/dispatch`（扩展其允许接收 `raw_patch_text` 或 `patch_edits` 并在 `local_patch_proposal` 模式下走完全一致的沙箱 + Tier-0/1 验真与已鉴权 `actor` 绑定），拒绝任何越权工作区路径（继续沿用 `_resolve_http_jailed_dir` 路径囚禁）。
  - 在 `PatchDiffViewer.tsx` 导出补丁交接包后展示可一键复制的 `bandi apply-pack <zip> --target-repo <repo> --git-branch <branch> --dry-run` 与正式落地命令，严守 R3 不从 Web UI 直接对宿主机任意 Git 仓执行写操作。
  - 在 `NextActionBar.tsx` 消费可选字段 `detail.fidelity_summary`，当 `honesty_banner_required` 为 `true` 时在顶栏显示醒目的未验证环境黄标提示。

## Risks / Trade-offs

- **[Risk] `v2/fde/ac_worker.py`（697/700 行）或 `patch_sandbox.py`（648/650 行）触及行数红线** → **Mitigation**：所有新逻辑落入 `v2/fde/harness_driver.py`、`v2/fde/evidence_fidelity.py` 与 `v2/bandi_cli_harness.py`；`ac_worker.py` / `patch_sandbox.py` / `worker_runtime.py` 保持 **0 行新增**。
- **[Risk] 既有历史证据 JSON 缺少 `fidelity` 字段导致老项目加载失败或三方 Schema 漂移** → **Mitigation**：`Evidence.fidelity` 默认空字典，同时在 `store.py` 与 `pg_repository.py` 做防御性兼容反序列化；`fde-api-v1.0.schema.json` 仅增可选 `properties` 不改 `required`，每次改动必跑 `check_fde_schema_sync.py`。
- **[Risk] 新增模块误触 R2 命名守卫（`idempot`/`budget`/`audit`）或 `fde-ui` 首包突破 115 KiB** → **Mitigation**：新模块命名严格避开 R2 敏感词，前端新弹窗强制 `React.lazy` 分包；实施阶段每步跑 `verify.py --level policy` 与 `check_frontend_budgets.mjs`。
- **[Risk] 外部 Agent 滥用 `fidelity` 字段自称 `full_prod_mirror` 欺骗披露门禁** → **Mitigation**：`verified_by_runner` 强制由服务端派生、人工登记恒为 `false`，`fidelity_summary` 显式区分 `self_declared_only`（人工自述无运行器实证），在 `bandi next` 与 UI 中如实标注。

## Migration Plan

- **向后兼容部署**：本变更零数据库 Schema 变更、零破坏性 API 改动、零旧文件迁移；升级代码并重编 `fde-ui` 即可平滑启用，已有 File-First 与 PG-HA 历史项目零感知继续运行。
- **回滚策略**：若需回退，仅需切回 `v4.3.3` 标签；新增写入的 `Evidence.fidelity` 字段在旧版 `load_evidence` 若遇未知字段需注意——因此在 Change 1 实现阶段应在 `v2/fde/models.py` / `store.py` 保持字段扁平简洁，回滚前可通过单行脚本剥离 `fidelity` 键（如在 `v4.4` 期间已写入新证据）。
