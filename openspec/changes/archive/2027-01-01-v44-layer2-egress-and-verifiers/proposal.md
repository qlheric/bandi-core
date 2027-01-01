# Proposal

## Why

一期真实 B2B 实战（`stock-tool` 19/19 交付）与三方独立架构会审暴露了班底在 Layer 2（数据出口安全与交付验真）上的四类结构性缺口：代码/文档出站缺乏统一持久化策略与脱敏克隆前置门禁；外部 Agent 分支合入缺乏断网非 root 容器门禁、多轮 TDD 既有测试冻结与切服黑窗保护，且 `>512 KiB` 大文件被静默跳过后报误导性 `search_not_found`（`D-035`）；交付验证缺少面向构建/`dist/` 新鲜度、依赖锁漂移、冷开首屏与全量镜像冒烟的轻量声明式钩子（`D-070`/`D-071`/`D-074`）；`golden_eval.py` 存在 `UNCHANGED_FAILING` 显绿、基线与激活黄金集覆盖锁口径不统一、自动编译指向不可变历史路径错位三个源码级漏洞，且缺少面向非代码/Agent 多行业交付的 20–50 条确定性试点黄金+红线对抗契约。当前 Change 1（主动式驱动）与 Change 2（门户体验与认证）已合入封板，现在正是补齐 Layer 2 出口守卫与双形态交付验真门禁的最佳时机。

## What Changes

- **统一出口守卫与洁净工作区克隆（`egress-governance`）**：
  - 新增项目侧挂持久化配置 `egress-policy.json`（默认 `strict_local_only`，绝不承诺无法技术自证的第三方云端 ZDR），注册至 `PERSISTENT_STATE_REGISTRY` 实现 100% 零共享盘 HA 覆盖，并零改动 `engagement.json` 7 字段结构与 Portal 快照 SHA-256。
  - 新增统一出口拦截器 `enforce_egress`，按“只紧不松”汇总 `engagement.data_level`、已挂载插件 `requires_local_only`、`code_egress_policy` 与环境策略开关，统一接入派单桥、Worker SPI、本地/远程执行器、Docling sidecar 与外部回执/导出路径。
  - 新增 `bandi workspace-clone` CLI 与内核 `v2/fde/workspace_clone.py`，在移交外部 Agent 或容器前物理剥离 `.git/` 历史与配置、`.env`/私钥/云凭据目录、数据库/转储文件、构建缓存与符号链接/NTFS Junction，并对 fixtures/样例数据执行 PII/密钥脱敏或整文件剥离，输出无宿主机绝对路径的 `clone-manifest.json`。
- **容器化断网非 root 分支门禁与大文件透明过滤（`branch-verification-gate`）**：
  - 新增 `v2/fde/patch_filter.py`，从 `v2/fde/patch_sandbox.py` 拆出路径过滤、`.bandi-patch-ignore` 规则与 `>512 KiB` 大文件跳过明细（同时将 `patch_sandbox.py` 瘦身回安全余量）；编辑被跳过的超大文件时精确返回 `file_skipped_too_large`（含实际字节数、上限与忽略规则指引），根治 `D-035`。
  - 新增 `bandi gate-branch` CLI 与内核 `v2/fde/gate_branch.py`：全程锁定不可变 40 位 Commit SHA（防可变分支引用与脏工作树 TOCTOU）、复用 `.git/config` 防 RCE 扫描并以 `git archive <head_sha>` 导出洁净树、冻结 `merge-base` 既有测试同时放行新增测试与经独立四眼签名复核的测试升级（解除多轮 TDD 死锁）、在 `--network=none --read-only --user 65534:65534 --cap-drop=ALL` 断网非 root 容器中运行项目显式声明的验证镜像。
  - 支持项目可选声明 `.bandi/verify.json` 钩子（`build_cmd` + `dist_freshness`、`dep_lock_check`、`cold_browser_smoke`、`full_scale_smoke`，零宿主机任意 shell 注入），覆盖 `D-070`/`D-071`/`D-074`，并将未声明/未执行/失败状态自动接入 `evidence_fidelity` 诚实披露。
  - 新增项目侧挂持久化 `cutover-windows.json`（注册至 `PERSISTENT_STATE_REGISTRY` 实现 100% HA），在 `gate-branch` 切服/合并检查命中活跃业务或跨仓黑窗（如盘中交易或 `21:10–21:35` 快照窗）时 fail-closed 阻断（退出码 2）。
- **黄金评测漏洞修复与非代码/Agent 试点契约（`golden-and-noncode-eval`）**：
  - 修复 `v2/fde/golden_eval.py` 三项实锤缺陷：① 禁止 `UNCHANGED_FAILING` 或候选未全过的 `IMPROVED` 在态势摘要与发布门禁中返回 `verified` 绿灯；② 统一基线缺失与激活黄金用例漏跑锁定（任何 `active_golden` 用例在候选缺失均触发 `REGRESSION_BLOCKED`，并同步统一 `eval_evidence._compute_regression_diff` 缺失基线口径）；③ 修复 `compile_golden_case_from_failure` 默认将断言绑定到不可变历史账本路径 `ac-runs/<old>.json` / `portal/change-requests/<old>.json` 的路径与语义错位，改为默认绑定候选工作区标准交付物/轨迹路径或调用方显式路径。
  - 新增 `v2/fde/noncode_eval.py` 与 CLI `bandi golden init-pilot` / `import-pilot`，复用既有 `v2/eval/runner.py` 9 类纯确定性断言（零主观 LLM Judge），提供 20–50 条规模门禁的跨行业非代码/Agent 交付试点黄金+红线对抗产物契约，并强制红线对抗用例 0 容忍阻断。

## Capabilities

### New Capabilities
- `egress-governance`: 持久化代码与数据出口策略（默认 `strict_local_only` 且禁止虚构 ZDR 承诺）、全出站通道统一 `enforce_egress` 拦截，以及剥离 `.git`/凭据/数据库转储/缓存并扫描脱敏 fixtures PII 的 `workspace-clone` 洁净工作区克隆。
- `branch-verification-gate`: 基于不可变 Commit SHA 的容器化断网非 root 分支门禁（`gate-branch`）、`merge-base` 既有测试冻结与受控测试升级、声明式 `bandi-verify` 项目钩子、`cutover_windows` 黑窗阻断，以及 `patch_filter` 大文件透明诊断（`D-035`）。
- `golden-and-noncode-eval`: 黄金回归与盲态影子对比门禁语义修复（禁 `UNCHANGED_FAILING`/未全过显绿、统一基线与激活黄金覆盖锁、修失败自动编译候选目标路径）及非代码/Agent 20–50 条确定性试点黄金+红线对抗契约。

### Modified Capabilities
- `evidence-fidelity`: 扩展环境真伪元数据与诚实缺口汇总的运行器自动映射约束，要求 `gate-branch` 声明式 `bandi-verify` 钩子与非代码试点评测结果如实回填 `data_scale`、`surface`、`dep_lock_verified`、`verified_by_runner` 及未执行钩子的 `unverified_gaps`。

## Impact

- **后端新增模块**：`v2/fde/egress_guard.py`、`v2/fde/workspace_clone.py`、`v2/fde/patch_filter.py`、`v2/fde/gate_branch.py`、`v2/fde/noncode_eval.py`、`v2/console/fde_routes_layer2.py`（独立路由子模块，零挤压 `fde_routes.py` 行数预算）。
- **后端改动模块**：`v2/fde/patch_sandbox.py`（瘦身至 ≤540 行并保持 `__all__` 100% 向后兼容）、`v2/fde/worker_spi.py`、`v2/fde/dispatch_bridge.py`、`v2/fde/ac_worker.py`、`v2/fde/worker_runtime.py`、`v2/fde/local_executor.py`、`v2/fde/docling_bridge.py`、`v2/fde/golden_eval.py`、`v2/fde/eval_evidence.py`、`v2/fde/state_io.py`、`v2/fde/repository.py`、`v2/console/fde_routes.py`、`v2/bandi_cli.py`。
- **持久化与 HA 覆盖**：`PERSISTENT_STATE_REGISTRY` 新增 2 个 `migrated_by_registry=True` 状态域（`egress_policy`、`cutover_windows`），全仓持久化域升至 **61/61 = 100% 零共享盘 HA**，0 新增 PostgreSQL 表，File↔SQLite-HA/PG 迁移与导出自动覆盖。
- **CLI 与 API**：新增顶层子命令 `bandi egress-policy`、`bandi workspace-clone`、`bandi gate-branch` 与 `bandi golden init-pilot`/`import-pilot`；新增受鉴权内部 FDE API 端点 `/api/fde/engagements/{eid}/egress-policy`、`/api/fde/engagements/{eid}/cutover-windows` 与 `/api/fde/engagements/{eid}/golden-cases/pilot-import`（`portal_only` 模式 404，严格作用域与角色控制）。
- **契约与红线影响**：零修改 `vendor/**`（48/48 只读契约字节不变）、零引入 `idempot`/`budget`/`audit`（R2 5/5 绿灯）、零扩大 `R6_ALLOWED` 白名单、零改动 `engagement.json` 7 字段与既有 Portal 快照 SHA-256、双前端零超预算（本 Change 聚焦 Layer 2 后端与 CLI/API，不增加前端首包体积）。
