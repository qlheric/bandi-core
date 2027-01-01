# Proposal

## Why

完成 `v4.4` Change 1～4 的全部核心能力后，班底（`bandi-core`）内部已吸收并硬化原外部实验仓 `G:\fde-workbench` 的核心能力，但仍遗留五处结构性复杂度与历史债：`AdminView` 未接线 `governance_tier` 导致小微项目仍满屏堆砌企业治理重卡；`bandi fde` 暴露 99 条扁平子命令且 `bandi up` 缺少常用一站式参数；`rust/bandi-edge/src/doctor.rs` 默认仍向 `--data-dir` 写删临时探针文件、与 `edge_bridge.py` 口径不一致；仓内仍残留指向已退役 `feishu_gateway.py`/`m1_serve.ps1` 与硬编码路径的旧 `.ps1` 自启脚本且 `audit_legacy_retirement.py` 未覆盖 `.ps1` 扫描；同时 `G:\fde-workbench\packs\` 下的 10 份领域 Skill 尚未完成无损收编与等价核验，无法正式收口为单一主仓。本变更（Change 5）通过“真减法 + 单仓收口”消除上述冗余与双仓分裂，为 `v4.4` 划上清爽句号。

## What Changes

- **FDE `AdminView` 治理档位渐进披露**：[fde-ui/src/views/AdminView.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/views/AdminView.tsx) 接入 `getGovernanceTier(engagementId)`，在 `solo_fast` 档位（`relaxable_ceremonies.collapsed_enterprise_panels === true`）默认仅折叠企业治理重卡（`TemplateCatalogPanel`、全局治理跳转条与 `TeamGovernancePanel`），并提供一键展开切换与当前档位徽章；**严禁折叠**小微核心操作面板（`ReleasePanel`、`InvitationsPanel`、`EvidenceVisibilityPanel`、`ChangeRequestPanel`），`enterprise_strict` 默认全展开。
- **CLI 99→5 家族收敛与 `bandi up` 一站式快捷参数**：
  - 将 `scripts/fde.py`（`bandi fde`）当前 99 条扁平子命令收敛为 **5 大顶层名词族**（`eng`、`ac`、`portal`、`ops`、`admin`），默认 `--help` 仅展示 5 大族与核心入口；所有旧扁平子命令保留为隐藏向后兼容别名（100% 兼容既有脚本与单测，零破坏）。
  - 为 `bandi up` 补齐常用一键参数：`--workspace`（工作区路径校验并注入 `BANDI_ALLOWED_WORKSPACES` 与 `BANDI_ALLOWED_INTAKE_ROOTS`）、`--llm-url`（复用 `local_executor.validate_local_base_url` 拒绝凭据/query/fragment/公有云及元数据 SSRF 并注入 `BANDI_LOCAL_LLM_BASE_URL`）、`--enable-docker`（注入 `BANDI_PATCH_DOCKER_VERIFIER=1`）与 `--lan`（仅限 `--portal-only` 联用且强制经 `exposure_guard` 校验四项非回环安全前提，优先展示已校验公网 `PORTAL_PUBLIC_BASE_URL`，绝不放宽内部工作台回环边界）。
- **`doctor.rs` 只读默认对齐 `edge_bridge.py`**：
  - 将 `rust/bandi-edge/src/doctor.rs` 与 `main.rs` 升级为**默认真只读零写入**（校验目录存在、可读、只读元数据与根目录敏感文件 `.env`/`id_rsa`/`id_ed25519`，绝不落盘 `.tmp` 探针改变目录 `mtime`），仅在显式传 `--probe-write` 时执行临时写删探针；JSON 报告补充 `read_only_probe` 字段；同步对齐 `support_bundle.rs`、`v2/fde/edge_bridge.py`（`run_edge_doctor(..., probe_write=False)`）与 `bandi doctor --probe-write`，并重跑 `cargo test` 与 `cargo build --release`。
- **退役旧 PowerShell 自启脚本 + 扩 `.ps1` 防回流扫描 + 严守 R2 红线**：
  - 移除已过时且指向已退役 `feishu_gateway.py`/`m1_serve.ps1` 或硬编码 `G:\Agentwork_v2` 的 `scripts/install_autostart.ps1` 与 `scripts/install_console_autostart.ps1`（由 Change 4 跨平台无管理员 `bandi autostart` 全面取代）。
  - 扩展 `scripts/audit_legacy_retirement.py --check-retired-clean`：纳入两份已退役 `.ps1` 路径，并新增活跃 `.ps1` 文本防回流扫描（检出 `feishu_gateway.py`、`daily_report.py`、`console_watchdog.cmd`、`v2/touch`、`v2.console.server` 或硬编码开发机仓路径即报错返回码 2）。
  - 保持 `scripts/verify.py` R2 扫词规则（`idempot`/`budget`/`audit`）**原样不收窄、不削弱**，并增加回归断言防止误改。
- **10 份 Skill 无损收编、等价核验台账与单仓收口**：
  - 将 `G:\fde-workbench\packs\` 全部 4 包 **10 份 `SKILL.md`**（`disc.fde-core` 6 份、`disc.db-pg` 1 份、`disc.sre-sla` 1 份、`vert.pharma-gxp` 2 份）经 PII/密钥/硬编码绝对路径清洗后收编至仓内 `skills/fde-playbooks/`，保留来源元数据与确定性 SHA-256 清单。
  - 生成全量迁移等价核验台账 `docs/fde-workbench-migration-equivalence-ledger.md`（覆盖 10 份 Skill、5 大子系统与 18 份测试文件的逐项映射与验收口径）。
  - **外部旧仓封存（需老大显式确认）**：在全部核验通过后，按老大确认的方式对工作区外的 `G:\fde-workbench` 执行无损只读封存标记（推荐：仅新增 `ARCHIVED.md` 并在 `README.md` 顶部加归档指针，本地单条可经 `git revert` 撤销的 commit，零删文件；或保持外部目录完全不动仅落盘台账）。

## Capabilities

### New Capabilities
- `ui-and-cli-ergonomics`: 定义 FDE `AdminView` 依据 `governance_tier` 渐进折叠企业重卡（同时保持小微核心发布/邀约/CR 面板常显）、`bandi fde` 99→5 家族命令收敛及向后兼容别名，以及 `bandi up` 一站式快捷参数与 fail-closed `--lan` 安全门禁契约。
- `readonly-doctor-and-single-repo-consolidation`: 定义 `bandi-edge doctor` 与 `edge_bridge.py` 默认真只读零写入体检（`--probe-write` 显式写探针）、退役旧 `.ps1` 自启脚本及 `.ps1` 防回流扫描、R2 扫词不可收窄守护，以及 10 份领域 Skill 无损收编与 `G:\fde-workbench` 单仓等价核验契约。

### Modified Capabilities
<!-- 本变更均为新增收口与渐进披露契约，不破坏既有 13 份主规格的既有行为条款。 -->

## Impact

- **前端**：`fde-ui/src/views/AdminView.tsx`（及少量配套样式），须维持 `fde-ui` 首包 gzip `<= 115 KiB`（当前 111,006 / 117,760 B，增幅预期 < 500 B）。
- **CLI**：`v2/bandi_cli.py`、`scripts/fde.py`、新增 `scripts/fde_cli/family_router.py`（零破坏保留全部 99 条旧平铺别名）。
- **Rust & Python 边缘诊断**：`rust/bandi-edge/src/doctor.rs`、`rust/bandi-edge/src/main.rs`、`rust/bandi-edge/src/support_bundle.rs`、`v2/fde/edge_bridge.py`（重新运行 `cargo test` 并编译 `bandi-edge.exe`）。
- **治理守卫与脚本退役**：删除 `scripts/install_autostart.ps1` 与 `scripts/install_console_autostart.ps1`；扩展 `scripts/audit_legacy_retirement.py`；严守 `scripts/verify.py` R2 不变。
- **单仓资产收编**：新增 `skills/fde-playbooks/`（4 组 10 份 `SKILL.md` + `MANIFEST.json`）与 `docs/fde-workbench-migration-equivalence-ledger.md`；新增回归测试 `tests/unit/test_v44_subtraction_and_consolidation.py`。
- **外部工作区边界**：严格遵守安全边界，未经老大明确确认前**绝不修改工作区外的 `G:\fde-workbench`**；确认后亦仅做无损可回滚归档声明提交，不删除历史记录。
