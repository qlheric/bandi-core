## ADDED Requirements

### Requirement: ACP Transport CLI Flags, Follow-Up Command, and Studio Multi-Turn Controls
顶层 `bandi harness` SHALL 扩展支持 `run --transport <stream_cli|acp_stdio>` 与 `followup` 子命令（对活跃 `agy` ACP 会话发起同沙箱多轮追问），并在 `POST .../harness/sessions/{sid}/permission` 中透明唤醒等待中的 ACP 权限桥接请求；懒加载 `HarnessStudioPanel` SHALL 在选中 `agy` 时提供「ACP 交互多轮」切换，并在活跃 ACP 会话展示同沙箱追问输入框，保持 `fde-ui` 首包 gzip 零增量。

#### Scenario: CLI and Studio support agy acp_stdio launch, live PEP resolution, and multi-turn followup
- **WHEN** 操作员在 CLI 执行 `bandi harness run --engine agy --transport acp_stdio ...` 与 `bandi harness followup ...`，或在 `HarnessStudioPanel` 选中 `agy` 并勾选 ACP 交互模式
- **THEN** 系统 MUST 透传 `transport="acp_stdio"`、复用同一 PEP 审批卡完成实时授权，且 `fde-ui` 首包 gzip MUST 继续满足 `<= 105,000 B`
