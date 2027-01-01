# Tasks

## 1. FDE AdminView 治理档位渐进折叠

- [x] 1.1 在 `fde-ui/src/views/AdminView.tsx` 接入 `getGovernanceTier(engagementId)`，在 `solo_fast`（`collapsed_enterprise_panels=true`）默认仅折叠 `TemplateCatalogPanel`、全局治理跳转条与 `TeamGovernancePanel` 并提供一键展开/收起按钮，确保 4 个 solo 核心面板（发布/邀请/证据可见性/变更单）始终渲染；同步补前端单测并执行 `npm run build` 与 `node scripts/check_frontend_budgets.mjs` 验证 `fde-ui` 首包 gzip ≤ 115 KiB 且构建零报错。

## 2. CLI 99→5 家族收敛与 `bandi up` 一站式参数

- [x] 2.1 新增 `scripts/fde_cli/family_router.py` 并更新 `scripts/fde.py`：将全部 99 条扁平子命令收敛映射至 5 大顶层族（`eng`/`ac`/`portal`/`ops`/`admin`），精简 `scripts/fde.py --help` 仅展示 5 大族入口，同时 100% 保留全部旧扁平子命令隐藏别名；补充单测验证 99 条命令无遗漏归族、新旧双语法路由结果一致且默认 `--help` 不刷屏。
- [x] 2.2 在 `v2/bandi_cli.py` 为 `bandi up` 补齐 `--workspace`、`--llm-url`、`--enable-docker` 与 `--lan` 参数（校验路径存在性、复用 D-007 规则校验本地/私网 LLM URL、注入 `BANDI_ALLOWED_WORKSPACES`/`BANDI_ALLOWED_INTAKE_ROOTS`/`BANDI_LOCAL_LLM_BASE_URL`/`BANDI_PATCH_DOCKER_VERIFIER=1` 真实下游变量，`--lan` 严限 `--portal-only` 并前置 `exposure_guard.validate_portal_exposure_config` fail-closed）；补充正反例单测覆盖 `--dry-run --json`、`--lan` 缺 `--portal-only` 拒收及 `--portal-only --lan` 缺 TLS 前提拒收。

## 3. Rust `doctor.rs` 与 Python `edge_bridge.py` 真只读默认对齐

- [x] 3.1 更新 `rust/bandi-edge/src/doctor.rs`、`main.rs` 与 `support_bundle.rs`：默认 `probe_write=false` 执行严格零写入只读体检（仅查目录存在/可读/权限元数据与根目录 `.env`/`id_rsa`/`id_ed25519` 敏感文件，输出 `read_only_probe: true`，绝不创建 `.tmp` 文件或改动目录 `mtime`），显式传 `--probe-write` 时执行临时写删回读探针；运行 `cargo test` 与 `cargo build --release` 验真通过并更新原生单二进制。
- [x] 3.2 对齐 `v2/fde/edge_bridge.py`（`run_edge_doctor(..., probe_write=False)`）与 `v2/bandi_cli.py`（`bandi doctor --probe-write`），补齐 Python 回退分支的敏感文件检测、`read_only_probe` 字段与 `probe_write=True` 写删探针；在单测中分别验证 Rust 原生与 Python 回退双引擎在默认只读模式下目录 `mtime` 零变化、无临时文件残留、脏 `.env` 告警以及 `--probe-write` 真实写探针生效。

## 4. 退役遗留 `.ps1` 自启脚本、扩展防回流扫描与 R2 防削弱守卫

- [x] 4.1 经老大确认后移除已过时的 `scripts/install_autostart.ps1` 与 `scripts/install_console_autostart.ps1`，扩展 `scripts/audit_legacy_retirement.py`（将两文件纳入 `RETIRED_LEGACY_PATHS` 并新增活跃 `.ps1` 文本防回流扫描 `ps1_violations`）；运行 `python scripts/audit_legacy_retirement.py --check-retired-clean` 验真 `ok: true` 并补阴性单测验证伪造含 `feishu_gateway.py` / `console_watchdog.cmd` / 硬编码开发机路径的 `.ps1` 必红拦截。
- [x] 4.2 核查并锁定 `scripts/verify.py` R2 扫词规则（`R2_KEYWORDS == ("idempot", "budget", "audit")` 零收窄），补充防削弱单测并运行 `python scripts/verify.py --level policy` 确认 5/5 通过。

## 5. `G:\fde-workbench` 10 份 Skill 收编、等价核验台账与单仓收口

- [x] 5.1 将 `G:\fde-workbench\packs\` 全部 4 包 10 份 `SKILL.md`（`disc.fde-core` 6 份、`disc.db-pg` 1 份、`disc.sre-sla` 1 份、`vert.pharma-gxp` 2 份）经 PII/密钥/宿主机绝对路径零命中校验后无损收编至 `skills/fde-playbooks/`，生成含确定性 SHA-256 的 `skills/fde-playbooks/MANIFEST.json`，并在单测中验证 10/10 完整性、哈希一致与零敏感泄露。
- [x] 5.2 产出 `docs/fde-workbench-migration-equivalence-ledger.md` 逐项映射全部 10 份 Skill、5 大子系统与 18 份历史测试在 `bandi-core` 中的等价落点与验证状态；如老大确认执行外部封存（方案 A），则在 `G:\fde-workbench` 新增无损 `ARCHIVED.md` 与 `README.md` 顶部归档说明并本地提交可回滚归档 commit（如选方案 B 则仅保留台账记录、不改动外部目录）。

## 6. 跨模块整合验收与三方会审

- [x] 6.1 运行全部 5 项仓库硬门禁（`verify.py --level policy`、`check_contract_drift.py`、`audit_legacy_retirement.py --check-retired-clean`、`check_fde_schema_sync.py`、`check_frontend_budgets.mjs`）、模块行数预算、`cargo test` 与全量 `pytest -n auto tests/unit tests/conformance -q` 确认 0 失败。
- [x] 6.2 通过 `agent-cast` 组织 Claude Code + Codex + DSH（`deepseek-v4-flash max`）三方独立代码会审，修复所有合理发现并复验全绿。

## Workflow follow-up

- 三方会审与全量回归通过后，执行 `openspec-archive-change` 同步 2 份新主规格并归档 `v44-subtraction-and-single-repo`。
- 本地提交 Change 5 并按老大指令决定是否推送远端及打 `v4.4.0` 标签。
