# Change Proposal: v0.8.0 执行闭环（D-023 岗位能力包 + 路由真派单 + 版本化 EvalRun 证据链）

## Why

`v0.1.0 → v0.7.0` 已将 FDE 治理、安全隔离、交付诚实度与架构底座收敛至可信基线，但实查源码仍有三条执行闭环断点：
1. `v2/fde/agent_routing.py` 的 `select_agent_for_role` 仅用于只读试算面板，尚未真正接入 Console 任务派发与密级护栏；
2. D-023 五岗位 Capability Pack 与既有只读知识源 `v2/knowledge/superbrain.py` 尚未组装成可执行、可挂载的能力包；
3. `v2/eval/runner.py` 尚未与 FDE `Evidence` 及 `agent_routing` 的 `verified` 晋级打通，评测产物 SHA-256 仍需人工录入，且缺少基线回归对比与失败聚类。

## What Changes

- 新增 `v2/fde/capability_packs.py`（D-023 五岗位能力包：工具白名单、只读边界、跨家族要求、SuperBrain 只读知识指针解析与工作区挂载）。
- 增强 `v2/fde/agent_routing.py`（增加 `executor_ref` 执行器映射）并新增 `v2/fde/dispatch_bridge.py`，接入 `v2/console/policy.py` 与 `v2/console/server.py`（`POST /api/dispatch` 支持 `fde_role` 真派单，强制 D-003 Draft 禁派单、权威 `effective_data_level` 本地隔离放行/云端阻断、跨家族回避与只读岗位禁写）。
- 加固 `v2/eval/runner.py` 路径边界（`is_relative_to`），新增 `v2/fde/eval_evidence.py` 实现版本化不可变 `EvalRun` 账本、基线回归 diff、失败聚类、真实落盘字节 SHA-256 验真、通过后一键转 `Evidence` 与凭实测 `EvalRun` 晋级 `AgentCard` 为 `verified`。
- 新增对应 HTTP API、CLI 命令、前端 `AgentRoutingPanel`/`EvidenceView` 视图、升级 `openspec/contracts/fde-api-v0.8.schema.json`，并补全红队对抗与端到端回归测试。
