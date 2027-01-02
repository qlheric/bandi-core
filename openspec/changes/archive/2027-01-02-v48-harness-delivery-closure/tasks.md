# Tasks: `v4.8.0` Harness 交付闭环最后一公里

## 1. 核内元数据完备、非代码防假绿与轨道 2 实时流式刷盘
- [x] 1.1 升级 `v2/harness/loop.py`、`v2/harness/tools.py` 与 `v2/harness/abi.py`：`code_patch` 重验保留 `file_hashes`/`diff_stats`/`tier0_report`/`tier1_report` 写入 `artifact_delta`；`noncode_eval` 无合法套件时 fail-closed 返回 `passed=false, reason="noncode_suite_required"` 并在真跑套件时回传三层红线明细与 `eval_artifact_sha256`；`bandi_sense` 自动发现 `.bandi/noncode-suite.json` / `noncode-suite.json`（验证：`python scripts/verify.py --level policy` 确认 `HARNESS_CAP <= 1,500` 行且单测覆盖非代码无套件阴性对照）
- [x] 1.2 升级 `v2/harness_track2/runner.py` 与 `v2/fde/routes/harness.py`：轨道 2 `run_sync=false` 同步预建 `session_id` 并落盘 `running` 头立返 `202 {"session", "events"}`；`execute_managed_cli` 新增节流实时事件回调与协作取消检查（命中 `cancel_requested` 立即 `_kill_process_tree` 并落 `cancelled`）（验证：`TRACK2_CAP <= 1,000` 行且单测证实退出前已刷新中间事件、取消后子进程树被强杀）

## 2. FDE 桥接层：四眼晋升正式 Evidence、补丁交接包导出与非代码脚手架
- [x] 2.1 新建 `v2/fde/harness_bridge.py`：实现 `promote_harness_session_to_evidence`（校验 `passed=true`、双人四眼 `reviewer != session.actor`、最新盲审非 `changes_requested`、先写 `events.jsonl` `signoff.recorded` 锚点再落正式 `Evidence` 与诚实 `verified_by_runner`/`evidence_fidelity`、置 `phase="promoted"`）（验证：单测覆盖同人自批被拒、未通过/盲审驳回被拒与独立复核人晋升入账）
- [x] 2.2 在 `v2/fde/harness_bridge.py` 实现 `export_harness_session_patch_pack` 与 `scaffold_noncode_pilot_suite`：复用 `bandi-patch-handoff-pack/1.0` 格式并校验 `events.jsonl` 锚点与 `file_hashes`；脚手架复用 `noncode_eval.build_noncode_pilot_template`（验证：导出的 ZIP 直接通过 `verify_patch_handoff_pack` 与 `bandi apply-pack --dry-run`，未晋升会话与篡改包均判红）

## 3. 原生 FastAPI 路由、纯 Wheel CLI 与 `HarnessStudioPanel` 闭环
- [x] 3.1 在 `v2/fde/routes/harness.py` 挂载 `POST .../harness/sessions/{sid}/promote` 与 `GET .../harness/sessions/{sid}/patch-pack`（含 `portal_only=True` 404 隔离），升级版本号至 `4.8.0` 并同步 `README.md`、`CHANGELOG.md`、`docs/README.md`（验证：FastAPI TestClient 正反单测与 `test_v111_cleanup_dockerfile_and_changelog_version_sync` 全绿）
- [x] 3.2 在 `v2/bandi_cli.py` 与 `v2/bandi_cli_harness.py` 新增 `bandi harness run --docker --docker-runner`、`bandi harness promote`、`bandi harness export-pack [--verify]` 与 `bandi init-noncode-suite`（验证：CLI 单测与真实 `--docker` 阴性/阳性测试通过）
- [x] 3.3 在 `fde-ui/src/api/harness.ts` 与懒加载 `fde-ui/src/components/HarnessStudioPanel.tsx` 接入独立四眼晋升按钮、已晋升证据标签、离线补丁包下载按钮、自动发现非代码套件下拉与三层红线明细并重建 `fde-ui`（验证：`npm --prefix fde-ui run build`、`check_frontend_budgets.mjs` 确认首包 gzip `<= 105,000 B` 且 `VISIBLE_COPY` 零违规）

## 4. 端到端集成实测与全仓门禁验收
- [x] 4.1 补齐 `tests/unit/test_v48_harness_delivery_closure.py` 并在隔离目录实跑两条真实闭环：① 代码交付全闭环（真实引擎/Docker Tier-1 -> 四眼晋升 `Evidence` -> 导出补丁包 -> `bandi apply-pack --dry-run/--worktree`）；② 非代码多行业全闭环（`bandi init-noncode-suite` -> `noncode_eval` 24 条确定性重验 -> 四眼晋升）
- [x] 4.2 跑通全部 6 项仓库硬门禁、`pytest -n 6`、`tests/conformance/` 365 项与真 Chrome CDP 校验（含右栏晋升与非代码展示检查）

## Workflow follow-up
- 全部验收通过后同步主规格并归档 `v48-harness-delivery-closure`，本地提交并打标 `v4.8.0`（推远端前请示确认）。
