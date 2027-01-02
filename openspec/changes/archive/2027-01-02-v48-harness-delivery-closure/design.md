# Design: `v4.8.0` Harness 交付闭环最后一公里

## Context

参见 [proposal.md](proposal.md)。当前仓库约束如下：
- `v2/harness/` 已占用 `1,373 / 1,500` 行（余量 127 行）；`v2/harness_track2/` 已占用 `864 / 1,000` 行（余量 136 行）；
- `vendor/**`、`v2/fde/http_app.py`、`v2/console/fde_routes.py` 与 `pyproject.toml` 核心依赖不可改动；
- 既有 `v2/fde/patch_handoff_pack.py` 已实现 `bandi-patch-handoff-pack/1.0` 格式、离线防篡改校验与 Rust `bandi-edge` 兼容，既有 `v2/fde/noncode_eval.py` 已实现 5 行业 24 条确定性模板。

## Goals / Non-Goals

**Goals:**
- 打通 `HarnessSession -> 独立四眼晋升正式 Evidence（含 events.jsonl 签收锚点） -> 离线防篡改补丁交接包导出 -> bandi apply-pack` 全链路；
- 消除轨道 2 异步静默窗（预建 `session_id` + 节流实时刷盘 + 协作中止强杀进程树）；
- 打通 `bandi harness run --docker` 与非代码 5 行业套件一键脚手架 + 无套件 fail-closed 防假绿。

**Non-Goals:**
- 本期不引入 `agy acp` 持久 JSON-RPC 常驻进程池（规划为 `v4.9.0`）；
- 本期不修改 `vendor/**` 五份契约，不破坏既有 `ac_run` 晋升与补丁包接口；
- 绝不允许同人自批或跳过洁净重验直接晋升。

## Decisions

### Decision 1: 将晋升、补丁包导出与非代码脚手架独立置于 `v2/fde/harness_bridge.py`
- **选型**：新建薄桥接模块 `v2/fde/harness_bridge.py`，单向读取 `v2/harness/session_store` 并复用 `v2/fde/{events,writer,evidence_fidelity,patch_handoff_pack,noncode_eval,change_quota_realism}`。
- **理由**：`v2/harness/` 与 `v2/harness_track2/` 均为宪法限高包，负责隔离执行核而非 FDE 证据账本/签收交接；放在 `v2/fde/` 既守住 `<= 1,500` / `<= 1,000` 行红线，又零反向耦合。
- **备选方案**：塞进 `v2/harness/session_store.py`（会击穿 1,500 行限高并污染执行核职责，否决）。

### Decision 2: 复用 `bandi-patch-handoff-pack/1.0` 格式而非自造第二种补丁包
- **选型**：`export_harness_session_patch_pack` 严格产出与 `build_patch_handoff_pack` 完全同构的 6 文件 ZIP（`patch.diff`、`tier0-tier1-proof.json`、`sod-approval-anchor.json`、`apply-safe.sh`、`apply-safe.ps1`、`patch-manifest.json`），直接复用 `patch_handoff_pack` 的路径校验、脚本渲染与 `verify_patch_handoff_pack`。
- **理由**：`bandi apply-pack --dry-run/--worktree` 与 Rust `bandi-edge verify-patch-pack` 零修改即可验签并安全应用，彻底消除双格式漂移。

### Decision 3: 诚实证据保真度（`verified_by_runner` 不刷假绿）
- **选型**：`code_patch` 仅在 `tier1_executed=True and tier1_passed=True` 时 `verified_by_runner=True`（仅过 Tier-0 静态扫时诚实记为 `False` 并写明待 Tier-1 实测）；`noncode_eval` 仅在确定性试点 `release_gate_passed=True and redline_violations==0` 时记为 `True`。
- **理由**：严守 B-007 / B-015 与老板端诚实告知原则，绝不把静态检查伪装成容器实测。

### Decision 4: 轨道 2 节流增量刷盘 + 协作中止轮询
- **选型**：`POST /harness/sessions` 异步分流轨道 2 时同步预建 `session_id` 并写盘初始 `running` 头；`execute_managed_cli` 新增 `on_event` 与 `should_cancel` 回调，每有 `tool_call` 或间隔 `>= 0.6s` 刷盘最新事件，主等待循环每 `0.4s` 检查取消信号，命中则立即 `_kill_process_tree(proc)` 并落 `cancelled`。
- **理由**：兼顾前端 SSE 实时响应、低磁盘写放大与 Windows 下进程树零孤儿回收。

## Risks / Trade-offs

- **[Risk] `v2/harness/` 或 `v2/harness_track2/` 逼近宪法限高** → Mitigation：重逻辑全部沉入 `v2/fde/harness_bridge.py`；核内增量控制在 `+25` / `+35` 行以内，每次改动后跑 `scripts/verify.py --level policy` 复核。
- **[Risk] 轨道 2 频繁刷盘导致 `BlobStore` I/O 抖动** → Mitigation：严格节流（仅 `tool_call` 或 `>= 0.6s` 批量刷盘）且单会话上限 200 条事件。
- **[Risk] `--docker` 在无 Docker 宿主机上误报成功** → Mitigation：沿用 `B-007` fail-closed 纪律，显式注入 `BANDI_PATCH_DOCKER_VERIFIER=1`，容器不可用或 0 测试执行直接判 `passed=false`。
