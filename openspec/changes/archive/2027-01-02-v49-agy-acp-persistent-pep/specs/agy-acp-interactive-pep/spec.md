# agy-acp-interactive-pep Specification

## Purpose

定义班底轨道 2 对 `Antigravity (agy acp --stdio --sandbox)` 的持久 JSON-RPC 2.0 协议客户端、双向交互式 PEP 权限桥接（将 `session/request_permission` 接入班底命令级 PEP 与人类现时审批卡）、有界 TTL 热会话池及同沙箱多轮续跑与洁净影子树重验契约。

## ADDED Requirements

### Requirement: Stdlib JSON-RPC ACP Client Under Unified Egress and Sandbox Isolation
`v2/harness_track2/acp_bridge.py` SHALL 仅使用 Python 标准库启动 `agy acp --stdio --sandbox --disable-telemetry`（严禁 `--dangerously-skip-permissions`），完成 `initialize`、`session/new`、`session/prompt`、`session/close` 握手，并严格复用既有 `egress_guard`（L2/L3 密级硬拒）、`BANDI_TRACK2_DEPTH <= 1` 防套娃深度闸、`sanitized_clone` 脱敏副本隔离与最小权限环境变量剥离。

#### Scenario: L2 engagement blocks agy acp while L1 approved executes inside sanitized clone
- **WHEN** 在 `L2` 敏感项目或 `BANDI_TRACK2_DEPTH=1` 下请求启动 `agy` `acp_stdio` 会话，或在 `L1` 审批外发项目启动 `agy` `acp_stdio` 会话
- **THEN** `L2` 与嵌套深度超限 MUST 立即 fail-closed 拒启；`L1` 审批项目 MUST 在 `sanitized_clone` 脱敏副本中完成 ACP 握手与执行且原仓零改动

### Requirement: Bidirectional Interactive PEP Bridge for ACP Permission Requests
当 `agy acp` 发出 `session/request_permission` 请求时，桥接层 MUST 先经 `v2.harness.sandbox_pep.evaluate_shell_pep` 裁决：`deny` 类命令 MUST 立即自动回复 `reject_once`；`allow` 类安全只读/测试命令 MUST 仅回复单次 `allow_once`（严禁 `allow_always`）；`prompt_user` 类高危命令 MUST 挂起当前回合、将 `session.phase` 置为 `awaiting_permission` 并写入 `pending_permission`，待人类经 `POST .../permission` 现时批准或拒绝后实时回传 `allow_once` 或 `reject_once` 续跑。

#### Scenario: Deny auto-rejects, safe unittest auto-allows once, and high-risk command pauses for human PEP
- **WHEN** `agy acp` 依次请求执行 `cat .env`、`python -m unittest discover -s tests` 与 `curl https://example.com`
- **THEN** `cat .env` MUST 被自动拒绝（`reject_once`）；安全单测 MUST 获单次放行（`allow_once`）；`curl` MUST 暂停并产出 `awaiting_permission` 待人类审批，批准后才放行本次、拒绝或超时则阻断执行

### Requirement: Bounded Persistent ACP Session Pool, Follow-Up Turns, and Clean Shadow Re-Verification
桥接层 SHALL 维护有界内存 ACP 会话池（默认最多 `4` 个活跃进程、空闲 `300s` 自动 `session/close` 并强杀进程树、进程退出 `atexit` 全清防孤儿）；支持对同一活跃 `agy_acp` 会话经 `followup` 发送多轮追问复用既有 `sanitized_clone` 与 `acp_session_id`，且每一轮结束 MUST 零信用继承送入全新洁净影子树重跑 `patch_sandbox`/`noncode_eval` 并停在 `awaiting_review`；遇超时、断连或进程异常退出 MUST 按 R4 落 `outcome_unknown`（`retryable=false`）且零自动重试。

#### Scenario: Follow-up turn reuses warm ACP session and re-verifies in fresh clean shadow tree
- **WHEN** 首轮 `agy` ACP 会话停在 `awaiting_review` 后，操作员发送 `followup` 追问补充边界校验，或会话超时/被申请中止
- **THEN** 追问 MUST 复用同一热 ACP 会话与沙箱并在完成后于全新洁净影子树重验最新 Diff；超时或中止 MUST 强杀整棵进程树并清理会话池句柄，绝不遗留孤儿进程
