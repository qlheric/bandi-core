# Proposal

## Why

`v4.6.0` 与 `v4.7.0` 已打通内置主权执行核（轨道 1）与四大外部托管引擎（`agy`/`claude`/`codex`/`dsh`）+ 跨家族只读盲审，但在真实端到端交付中仍存在三处影响全部 5 个引擎与非 IT 行业的最后一公里断层：
1. 经过洁净影子树验真与跨家族盲审通过的 `HarnessSession` 产物被困在会话 BlobStore 中，缺少受双人四眼（SoD）保护的一键晋升为正式 `Evidence` 能力，也缺少直接导出标准离线防篡改补丁交接包（`bandi-patch-handoff-pack/1.0`）直连 `bandi apply-pack` 的闭环；
2. 轨道 2 引擎异步运行时未预先分配 `session_id` 且在进程结束前不落盘增量事件，导致 50–70 秒执行期内前端 SSE 完全静默且无法协作中止；
3. `bandi harness run` CLI 未暴露 `--docker` / `--docker-runner` 接通 Tier-1 断网容器真测，且非代码多行业轨道（`noncode_eval`）缺少套件脚手架自动发现、无套件时存在 `len(changes) > 0` 假绿风险。

## What Changes

- **新增 `v2/fde/harness_bridge.py`（FDE 最后一公里桥接层，零膨胀 `v2/harness/` 与 `v2/harness_track2/`）**：
  - 实现 `promote_harness_session_to_evidence`：严格校验 `verification_summary.passed == True`、双人四眼独立身份（`reviewer_actor != session.actor`，经 `_same_identity` 归一化）、最新跨家族盲审不得为 `changes_requested`、先写 `events.jsonl` 哈希链权威 `signoff.recorded` 事件再登记正式 `Evidence`（诚实派生 `verified_by_runner` 与 `evidence_fidelity`，严禁假绿），并将 `session.phase` 标记为 `promoted`（防重复晋升）；
  - 实现 `export_harness_session_patch_pack`：强制校验已完成四眼晋升与 `events.jsonl` 签收锚点，校验 `patch.diff` 路径集合与 `file_hashes` 应用前后 64 位 SHA-256，复用既有 `bandi-patch-handoff-pack/1.0` 格式生成可被 `bandi apply-pack --dry-run/--worktree` 与 Rust `bandi-edge` 直接离线验签的 ZIP；
  - 实现 `scaffold_noncode_pilot_suite`：复用 `v2/fde/noncode_eval.py` 五大行业 24 条确定性模板，在目标工作区生成 `.bandi/noncode-suite.json`。
- **升级 `v2/harness/` 核内确定性与元数据完备（严格保持 `<= 1,500` 行）**：
  - `_verify_in_fresh_shadow` 在 `code_patch` 轨道保留 `file_hashes` / `diff_stats` / `tier0_report` / `tier1_report` 到 `artifact_delta`；
  - `noncode_eval` 轨道无合法确定性试点套件时改为 fail-closed（`passed=False, reason="noncode_suite_required"`），彻底消除无套件假绿，并在执行真实套件时回传三层用例失败明细与 `eval_artifact_sha256`；
  - `bandi_sense` 自动探测工作区内 `.bandi/noncode-suite.json` / `noncode-suite.json`（`detected_noncode_suites`）。
- **升级 `v2/harness_track2/` 实时流式刷盘与协作中止（严格保持 `<= 1,000` 行）**：
  - `POST /api/fde/engagements/{eid}/harness/sessions` 对轨道 2 异步请求同步预建 `session_id` 并落盘 `running` 头立返 `202 {"session", "events"}` 供前端立即订阅 SSE；
  - `execute_managed_cli` 支持节流实时事件回调（每 `0.6s` 或工具事件实时刷盘）与协作中止检查（感知 `cancel_requested` 立即调用 `_kill_process_tree` 强杀进程树并落 `cancelled`）。
- **补齐 API、CLI 与懒加载 `HarnessStudioPanel` 闭环**：
  - 新增 `POST /api/fde/engagements/{eid}/harness/sessions/{sid}/promote` 与 `GET /api/fde/engagements/{eid}/harness/sessions/{sid}/patch-pack`；
  - 新增 `bandi harness run --docker --docker-runner`、`bandi harness promote`、`bandi harness export-pack` 与 `bandi init-noncode-suite`；
  - 在懒加载 `HarnessStudioPanel.tsx` 右栏补齐独立四眼「晋升为正式证据」按钮、「下载离线补丁包」按钮、自动发现的非代码套件下拉与三层红线明细（首包 gzip 0 B 增量）。

## Capabilities

### New Capabilities
- `harness-delivery-closure`: 受双人四眼（SoD）与 `events.jsonl` 哈希链门控的 Harness 会话晋升为正式 `Evidence` 契约，以及复用 `bandi-patch-handoff-pack/1.0` 格式离线防篡改补丁包导出直连 `bandi apply-pack` 契约。

### Modified Capabilities
- `track2-managed-agents`: 轨道 2 异步预建会话头、运行期节流增量事件实时刷盘供 SSE 推送，以及协作中止触发 Windows/POSIX 进程树强杀。
- `sovereign-harness-kernel`: 非代码轨道无确定性套件时 fail-closed 禁止假绿、`bandi_sense` 自动探测非代码试点套件，以及 `code_patch` 重验保留 `file_hashes` 与 Tier-0/1 报告供下游交接包验签。
- `ui-and-cli-ergonomics`: 扩展 `bandi harness` 支持 `--docker`/`--docker-runner`/`promote`/`export-pack`、新增 `bandi init-noncode-suite`，并在懒加载 `HarnessStudioPanel` 提供同屏独立四眼晋升、补丁包下载与非代码三层红线明细（零首包增量）。

## Impact

- **受影响后端**：新增 `v2/fde/harness_bridge.py`；增量修改 `v2/harness/{abi,loop,sandbox_pep,tools}.py`、`v2/harness_track2/runner.py`、`v2/fde/routes/harness.py`、`v2/fde/asgi_app.py`、`v2/bandi_cli.py`、`v2/bandi_cli_harness.py`。
- **受影响前端**：增量修改 `fde-ui/src/api/harness.ts`、`fde-ui/src/components/HarnessStudioPanel.tsx`（均属懒加载分包，首包 0 B 增量）。
- **不变量**：零新增 `pyproject.toml` 核心依赖；`vendor/**`、`v2/fde/http_app.py`、`v2/console/fde_routes.py` 零改动；`v2/harness/ <= 1,500` 行、`v2/harness_track2/ <= 1,000` 行；`fde-ui` 首包 gzip 保持 `<= 105,000 B`。
