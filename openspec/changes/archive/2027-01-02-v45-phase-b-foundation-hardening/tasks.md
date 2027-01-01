# Tasks

## 1. P1 止血：`B-007` 容器测试 fail-closed 与 `B-015` 分支门禁证据落盘闭环

- [x] 1.1 修复 `B-007`：`v2/bandi_cli_harness.py`（`deliver` / `takeover`）、`v2/fde/patch_docker_runner.py` 与 `v2/fde/worker_spi.py` 在显式传入 `--docker` / `run_docker_tests=True` 时自动启用容器验真（无需手设 `BANDI_PATCH_DOCKER_VERIFIER=1`），并在容器不可用/镜像缺失/0 测试执行时 fail-closed 返回 `failed` 与非零退出码；补充红→绿回归单测（`tests/unit/test_v45_phase_b_hardening.py`）并运行通过
- [x] 1.2 修复 `B-015`：`v2/fde/evidence_fidelity.py` 新增向后兼容三态 `verification_source` 与标点/空白归一化缺口去重；`v2/fde/gate_branch.py` 收紧 `_load_trusted_receipt_json` 强制校验 40 位匹配 `head_sha` 与可选 `artifact_sha256` 并新增 `record_gate_branch_evidence`；`v2/bandi_cli.py` + `v2/bandi_cli_layer3.py` 暴露 `bandi gate-branch --record-evidence --engagement <eid> --ac <ac_id>`；补充正/阴性单测（含篡改回执、缺失 `head_sha` 拒录与 `summarize_fidelity_gaps` 转绿）并运行通过

## 2. P2 后端与验证脚手架缺陷（`B-017` 后端 / `B-005` / `B-003` / `B-009` / `B-010` / `B-012` / `B-016` 后端）

- [x] 2.1 修复 `B-017` 后端与 `B-010`：`v2/portal/accounts.py:issue_offline_go_live_code` 允许同快照预签 `business` 与 `risk` 离线核验码且提交核验时继续严格执行先 `business` 后 `risk` 顺序；`scripts/fde_portal_admin.py:_build_invite_url` 剥离末尾 `/portal` 防 `/portal/portal/` 双路径；补充正/阴性单测并运行通过
- [x] 2.2 修复 `B-005`：`v2/fde/intake_radar.py` 对 `.db`/`.sqlite`/`.sqlite3` 只读元数据扫描豁免 32 MB 整文件大小上限（保留表数上限、只读 `PRAGMA` 与文本文件 32 MB 上限，跳过整文件 SHA-256 读盘）；补充超 32 MB SQLite 与超 32 MB CSV 对照单测并运行通过
- [x] 2.3 修复 `B-003` 与 `B-009`：`v2/fde/verifier_scaffold.py` 将 `dep_lock_check` 锁文件与 `runner` 强绑定，且 `dist/` 未被 Git 跟踪时生成外部受信 `build_dist` 回执配置；`v2/fde/gate_branch.py` 扩展 `build_dist` 支持受信 `receipts_dir` 构建回执核验（`head_sha` + `dist_sha256` + `source_tree_sha256`）；补充混编仓与 gitignored `dist/` 正/阴性单测并运行通过
- [x] 2.4 修复 `B-012` 与 `B-016` 后端：`v2/fde/exec_brief.py:build_client_honesty_disclosure` 增加 `client_valid_evidence_count`、`internal_valid_evidence_count`、`self_declared_dimensions`、`verification_sources` 与归一化去重；`v2/portal/admin.py:release_preview` 输出残留“待执行/待复跑/TODO”客户可见证据提醒（`publish_warnings`）；`scripts/fde_cli/core_cmds.py:evidence-add` 对存在本地文件 `--ref` 自动计算 64 位 SHA-256；补充单测并运行通过

## 3. P3 后端与 CLI 细节打磨（`B-001` / `B-002` / `B-004` / `B-006` / `B-008`）

- [x] 3.1 修复 `B-001`、`B-006` 与 `B-004`：统一 `v2/bandi_cli.py`、`v2/fde/server_entry.py` 与 `v2/fde/asgi_app.py` 版本号为 `4.5.0`；`scripts/fde_cli/core_cmds.py` 为 `create` 新增 `--activate` 开关在齐备 4 项准入材料时一步激活；补充单测并运行通过
- [x] 3.2 修复 `B-002` 与 `B-008`：`v2/fde/patch_docker_runner.py:validate_container_tmp_env` 白名单放行 `sqlite:////tmp/<safe-path>` 并拒绝非 `/tmp` 与含 `..`/凭据连接串；`v2/fde/patch_tier0_ast.py` 报告 `DP-02-PII` 与 `DP-02-PATH-WARN` 实际命中行号；补充正/阴性单测并运行通过

## 4. 双前端整改（`B-017` 前端 / `B-011` / `B-012` 前端 / `B-013` / `B-014` / `B-016` 前端）

- [x] 4.1 修复 `fde-portal`（`B-017` / `B-014` / `B-012` / `B-016`）：`App.tsx` 顶部 `GOL` 卡片无 SMTP 时直接内联懒加载离线核验码 / TOTP 表单并移除误导红字；`PortalBossExtras.tsx` 的 `HON` 卡明确白话区分团队自报与运行器实证、分列客户可见与内部留痕证据数，`CLS` 条款号列加 `white-space: nowrap`；`portalPages.tsx` 的 `EVD` 表 `SHA-256` 列 `title` 填完整 64 位哈希；构建 `fde-portal` 验证零错且首包 Gzip `<= 87,040 B`
- [x] 4.2 修复 `fde-ui`（`B-011` / `B-012` / `B-013`）：在 `AdminView.tsx` 新增只读 `Pre-Cutover 5 项门禁卡` 状态面板（复用后端 `/pre-cutover` 接口）并在 `ReleasePanel.tsx` 渲染 `publish_warnings` 过期客户证据收敛提示；修复 `styles.css` 顶栏与侧栏长标题省略及窄屏防遮挡；构建 `fde-ui` 验证零错且首包 Gzip `<= 117,760 B`

## 5. 文档同步与全量回归验收

- [x] 5.1 同步 `CHANGELOG.md`、`README.md`、`docs/README.md`、`docs/showcase/{index,architecture}.html` 与 `scripts/v36_visual_cdp_audit.mjs` 版本至 `v4.5.0` 并通过 `test_v36_injection_defense.py` 与 `test_fde_v111_slimming_and_standalone_server.py`
- [x] 5.2 运行全量回归（`pytest -n 8 tests/unit tests/conformance -q`）、5/5 硬门禁（`check_contract_drift.py`、`audit_legacy_retirement.py`、R2/R6/Credentials、6 核心文件行数红线、双前端体积预算）及真实无头 Chrome CDP 抽验双端页面，确认全部 exit 0

## Workflow follow-up

- 使用 `openspec-archive-change` 同步 7 份 delta specs 至主规范并归档 `v45-phase-b-foundation-hardening`。
- 本地提交 `v4.5.0`（暂不推送，等待老大确认后推进或进入 `v4.6` Harness 共同设计）。
