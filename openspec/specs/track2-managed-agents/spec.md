# track2-managed-agents Specification

## Purpose

定义班底 Layer 2 轨道 2 平行隔离包（`v2/harness_track2/`）的架构限高、四大本机托管引擎（`Antigravity (agy)`、`Claude Code`、`Codex`、`DeepSeek Harness (dsh)`）无状态流式调度、密级与防套娃硬闸、Windows 进程树防挂死哨兵、洁净影子树零信任重验及跨家族只读盲审契约。

## Requirements

### Requirement: Unidirectional Track-2 Isolation and Constitutional Safety Caps
`v2/harness_track2/` SHALL 作为独立平行包存在，非测试核心代码总行数 MUST `<= 1,400` 行（含 `acp_bridge.py` 交互式 ACP 桥接层）且零新增 `pyproject.toml` 核心依赖；`v2/harness/` MUST 严禁导入 `v2/harness_track2/`；`v2/harness_track2/` MUST 仅注册 `agy`、`claude`、`codex`、`dsh` 四大引擎（不接入 OpenCode），且源码中 MUST 严禁出现 `--dangerously-skip-permissions` 或 `--dangerously-bypass-approvals-and-sandbox` 禁用参数与裸 `os.environ` 透传，以上全部由 `scripts/verify.py` `TRACK2_CAP` 强制校验。

#### Scenario: Architecture gate enforces Track-2 LOC cap, unidirectional isolation, and banned dangerous flags
- **WHEN** 运行 `python scripts/verify.py --level policy`
- **THEN** `TRACK2_CAP` 检查 MUST 返回通过，证实 `v2/harness_track2/` 总行数 `<= 1,400`、`v2/harness/` 零反向导入且不含危险跳过权限开关

### Requirement: Unified Egress Governance, Recursion Guard, and Zero-Trust Sandbox Execution
所有轨道 2 引擎调用 MUST 统一经过 `egress_guard.enforce_egress()` 与项目密级检查（`L2/L3` 敏感项目默认硬拒全部云端外部 CLI，对 `agy` 同样不豁免）；调用前 MUST 校验并递增 `BANDI_TRACK2_DEPTH`（`>= 1` 直接 fail-closed 拒启防套娃）；执行目录 MUST 严格限定于 `sanitized_clone` 脱敏副本（剥离 `.git`/`.env`/PII），且严禁原仓被修改；结束后 MUST 丢弃探索信用并在全新洁净影子树重跑 `patch_sandbox` 或 `noncode_eval`，停在 `awaiting_review`。

#### Scenario: L2 engagement blocks cloud Track-2 engines including agy while L1 approved runs in sanitized clone
- **WHEN** 在 `L2` 敏感项目或 `BANDI_TRACK2_DEPTH=1` 嵌套环境下请求启动 `agy`/`claude`/`codex`
- **THEN** 系统 MUST 以 `egress_blocked` 或 `recursion_depth_exceeded` 硬拒启动；在 `L1` 审批外发项目运行时 MUST 使用 `sanitized_clone` 脱敏副本并经洁净影子树重验后停在 `awaiting_review`

### Requirement: Windows Process-Tree Sentinel and R4/R6 Stream Protocol Discipline
轨道 2 子进程调度器 SHALL 独立分离 stdout 与 stderr 管道，仅依据结构化协议事件与退出态判定结果，严禁因 stderr 告警（如插件跳过提示）误判失败（R6）；遇到超时、取消或协议流异常截断 MUST 清理整棵子进程树（Windows 使用进程树强杀）并将终态落为 `TurnEndReason("outcome_unknown", retryable=False)`，严禁自动重试（R4）。

#### Scenario: Timeout or stderr warning obeys R4 and R6 without leaving orphan processes
- **WHEN** 外部引擎向 stderr 输出兼容告警但正常完成任务，或执行超过墙钟上限挂起
- **THEN** 仅输出 stderr 告警且正常产出的会话 MUST 正常完成重验；超期挂起会话 MUST 终止整棵子进程树并落 `outcome_unknown`（`retryable=false`）且零自动重试

### Requirement: Cross-Family Readonly Blind Review via Track-2 Engines
轨道 2 SHALL 提供跨家族只读盲审接口，强制核验审阅引擎 `model_family` 与 Builder 家族不同（同家族自审 MUST fail-closed 拒绝）；送审提示词与只读目录 MUST 剥离 `builder_agent_id`、`builder_family` 与原始会话标识，仅以各引擎只读模式（如 `agy --mode plan`、`claude --permission-mode plan`、`codex --sandbox read-only`、`dsh --permission-mode read-only`）审查洁净影子树 Diff 与 ARD AC，产出 `cross_family_llm_blind` 审查记录落入 `BlobStore`。

#### Scenario: Same-family self-review is rejected and cross-family readonly review records blind verdict
- **WHEN** Builder 为 `agy`（`gemini` 家族）并请求由 `agy` 自审，或请求由异构只读引擎（如 `claude`/`codex`/`dsh`）执行盲审
- **THEN** 同家族自审 MUST 返回 `same_family_forbidden` 拒绝；异构盲审 MUST 在剥离构建者身份后以只读模式执行并产出 `review_verification_tier="cross_family_llm_blind"` 记录

### Requirement: Live Incremental Event Flushing and Cooperative Cancellation for Track-2 Runs
轨道 2 异步启动（`run_sync=false`）SHALL 同步预分配 `session_id` 并落盘初始 `running` 会话头立即返回 `202 {"session", "events"}` 供前端即时挂接 SSE；运行期 `execute_managed_cli` MUST 支持节流实时事件刷盘（工具调用或每 `0.6s` 增量落盘）并轮询会话取消标记，一旦感知 `cancel_requested=true` MUST 立即调用进程树强杀终止子进程树并将终态落为 `cancelled`（`retryable=false`）。

#### Scenario: Async Track-2 session returns session header immediately and flushes live events before exit
- **WHEN** 客户端以 `run_sync=false` 启动轨道 2 引擎并挂接 `GET .../harness/sessions/{sid}/stream`
- **THEN** `POST .../harness/sessions` MUST 立即返回 HTTP `202` 与完整 `session.session_id`，且在子进程尚未退出前即经 `BlobStore` SHA-256 校验（`verify`）向 SSE 推送增量工具与文本事件

#### Scenario: Cancelling a running Track-2 session terminates its process tree promptly
- **WHEN** 客户端对正在运行的轨道 2 会话调用 `POST .../harness/sessions/{sid}/cancel`
- **THEN** 调度器 MUST 在协作检查周期内强杀整棵外部进程树，并将终态落盘为 `phase="cancelled"` 与 `turn_end_reason.kind="cancelled"`

### Requirement: Selectable ACP Transport for Antigravity Engine
轨道 2 启动入口 SHALL 支持 `transport` 参数（`stream_cli` 默认值，保持全量兼容；对 `agy` 引擎可选 `acp_stdio`），选择非 `agy` 引擎搭配 `acp_stdio` 时 MUST fail-closed 返回明确参数错误。

#### Scenario: Selecting acp_stdio routes agy to persistent ACP bridge and rejects unsupported engines
- **WHEN** 以 `engine="agy", transport="acp_stdio"` 或 `engine="codex", transport="acp_stdio"` 请求启动会话
- **THEN** `agy` MUST 经 `acp_bridge` 启动持久 JSON-RPC 会话；`codex` 等非 ACP 引擎 MUST 返回 `invalid` 错误而非静默降级
