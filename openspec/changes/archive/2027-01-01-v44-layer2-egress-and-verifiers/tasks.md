# Tasks

## 1. 统一出口守卫与洁净工作区克隆（`egress-governance`）

- [x] 1.1 在 `v2/fde/state_io.py` 与 `v2/fde/repository.py` 注册新持久化状态域 `egress_policy` 与 `cutover_windows`（`migrated_by_registry=True`，总计 61/61 = 100% HA，0 新增 PG 表），更新 `tests/unit/test_v44_portal_ux_and_auth.py` 精确域数断言为 `>= 59`；通过 `pytest tests/unit/test_v36_state_io_registry.py tests/unit/test_v44_portal_ux_and_auth.py -q` 验证。
- [x] 1.2 新增 `v2/fde/egress_guard.py`，实现侧挂 `egress-policy.json` 读写（默认 `strict_local_only`、损坏 fail-closed、恒定 `zdr_claim_forbidden=true`、事件账留痕）与统一 `enforce_egress` 出口守卫，接入 `dispatch_bridge.py`、`worker_spi.py`、`docling_bridge.py` 与 `local_executor.py`（保持 `ac_worker.py` ≤700 行与 `worker_runtime.py` ≤1350 行）；补充正反例与 `sqlite_ha` File↔HA 往返单测至 `tests/unit/test_v44_layer2_egress_and_clone.py` 并跑通。
- [x] 1.3 新增 `v2/fde/patch_filter.py`，从 `v2/fde/patch_sandbox.py` 拆出路径/符号链接/NTFS Junction 过滤、`.bandi-patch-ignore` 规则解析与 `skipped_large_files` 明细（将 `patch_sandbox.py` 瘦身至 ≤540 行并 100% 保持原 `__all__` 重导出），修复 `D-035` 使编辑超过 `512 KiB` 文件精确返回 `file_skipped_too_large` 而非 `search_not_found`；在 `tests/unit/test_v44_layer2_egress_and_clone.py` 跑通正反例及 `tests/unit/test_v41_wave2_patch_sandbox.py` 回归。
- [x] 1.4 新增 `v2/fde/workspace_clone.py` 与顶层 CLI `bandi workspace-clone`（`v2/bandi_cli.py`），实现 `.git`/凭据/数据库转储/构建缓存/符号链接物理剥离、fixtures PII `redact`/`strip` 两档脱敏、目标路径防呆、绑定项目 `enforce_egress` 校验及无宿主机绝对路径的 `clone-manifest.json`；补齐正反例与 CLI 退出码测试并跑通。

## 2. 容器化断网非 root 分支门禁与切服黑窗（`branch-verification-gate`）

- [x] 2.1 在 `v2/fde/gate_branch.py` 实现不可变 40 位 Commit SHA 锁定、复用 `patch_git_apply` 的 `.git/config` 防 RCE 扫描、工作树干净校验、`git archive <head_sha>` 无 `.git` 洁净导出与 `merge-base` 既有测试冻结（允许新增测试、阻断未授权既有测试修改/删除与劫持文件、支持绑定 SHA 且四眼复核的 `--approved-test-upgrade` 放行并披露），遵守 R6 纪律零扩大 `R6_ALLOWED`；在 `tests/unit/test_v44_layer2_gate_branch.py` 用真实临时 Git 仓跑通正反例。
- [x] 2.2 在 `v2/fde/gate_branch.py` 接入断网非 root 容器测试执行（复用 `patch_docker_runner.py` 镜像白名单与 `--network=none --read-only --user 65534:65534 --cap-drop=ALL` 硬参数）及声明式 `.bandi/verify.json` 钩子解析与核验（`build_dist`、`dep_lock_check`、`cold_browser_smoke`、`full_scale_smoke`，零宿主机 `shell=True`，四态输出），并在 `v2/fde/evidence_fidelity.py` 新增 `derive_fidelity_from_gate_report` 实现未跑钩子自动入诚实缺口；在 `tests/unit/test_v44_layer2_gate_branch.py` 跑通钩子绿灯、过期 `dist`/依赖漂移阻断与诚实映射单测。
- [x] 2.3 在 `v2/fde/gate_branch.py` 实现侧挂持久化 `cutover-windows.json`（支持周周期+跨午夜时段、绝对 ISO 窗口、Windows 兼容时区解析与损坏 fail-closed 阻断）并接入 `bandi gate-branch --action cutover` 与顶层 CLI `bandi gate-branch`、`bandi egress-policy`；在 `tests/unit/test_v44_layer2_gate_branch.py` 验证黑窗内退出码 2 阻断、窗外放行及 `sqlite_ha` File↔HA 往返无损。

## 3. 黄金回归三漏洞修复与非代码/Agent 试点契约（`golden-and-noncode-eval`）

- [x] 3.1 修复 `v2/fde/golden_eval.py` 与 `v2/fde/eval_evidence.py`：① 禁止 `UNCHANGED_FAILING` 与候选未全过的 `IMPROVED` 返回 `verified` 绿灯，新增 `candidate_passed`/`release_gate_passed` 并令 `bandi shadow-diff` 对未过发布门禁返回非零退出码；② 统一 `missing_active_golden_cases` 与 `missing_baseline_cases`（覆盖基线全部用例）防截断刷绿；③ 修复 `compile_golden_case_from_failure` 默认绑定不可变历史路径错位，改为默认绑定候选工作区标准路径并拒绝历史只读账本路径；在 `tests/unit/test_v44_layer2_golden_noncode.py` 与既有 `tests/unit/test_v42_wave2_rich_eval_shadow_diff.py` 全部跑通。
- [x] 3.2 新增 `v2/fde/noncode_eval.py` 与 CLI `bandi golden init-pilot` / `import-pilot`，实现 `bandi-noncode-pilot/1.0` 契约（强制 20–50 条规模、`golden_core`/`redline_adversarial` ≥20% 且 ≥4 条/`abstention_honesty` ≥2 条分层、100% 复用 `v2/eval/runner.py` 确定性断言、单条红线对抗失败即零容忍阻断发布、并映射至 `evidence_fidelity`）；在 `tests/unit/test_v44_layer2_golden_noncode.py` 验证 24 条模板生成、导入、规模/配比拒单与 1/24 红线阻断阴性对照。

## 4. 内部 FDE API 接线与全仓集成验收

- [x] 4.1 新增独立路由子模块 `v2/console/fde_routes_layer2.py` 并在 `v2/console/fde_routes.py` 注册 `/api/fde/engagements/{eid}/egress-policy`（GET/PUT）、`/api/fde/engagements/{eid}/cutover-windows`（GET/PUT）与 `/api/fde/engagements/{eid}/golden-cases/pilot-import`（POST），严格执行 `portal_only` 404、`engagement_scopes` 403 与角色鉴权，同步核查 `openspec/contracts/fde-api-v1.0.schema.json`；在 `tests/unit/test_v44_layer2_golden_noncode.py` 补齐 HTTP 端到端与越权/隔离回归测试。
- [x] 4.2 执行全套 5 项仓库硬门禁（`verify.py --level policy`、`check_contract_drift.py`、`audit_legacy_retirement.py --check-retired-clean`、`check_fde_schema_sync.py`、`check_frontend_budgets.mjs`）、`pytest tests/unit/test_fde_v16_runtime_modular_schema_stress.py -q` 与全量 `pytest -n auto tests/unit tests/conformance -q`，确认 0 失败、61/61 HA 覆盖、7 核心文件行数与双前端预算全部绿灯。

## Workflow follow-up

- 通过 `agent-cast` 发起 Claude Code + Codex + DSH（`deepseek-v4-flash` `max`）三方独立代码评审，核查并修复全部经验证的发现项，复跑 5 项硬门禁与全量 `pytest`。
- 使用 `openspec-archive-change` 将 Delta Spec 同步至主规格、验证 `--strict` 并归档本变更，随后完成本地干净提交（未经明确指令不执行 `git push`）。
