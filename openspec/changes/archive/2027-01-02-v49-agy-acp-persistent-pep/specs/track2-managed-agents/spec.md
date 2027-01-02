## MODIFIED Requirements

### Requirement: Unidirectional Track-2 Isolation and Constitutional Safety Caps
`v2/harness_track2/` SHALL 作为独立平行包存在，非测试核心代码总行数 MUST `<= 1,400` 行（含 `acp_bridge.py` 交互式 ACP 桥接层）且零新增 `pyproject.toml` 核心依赖；`v2/harness/` MUST 严禁导入 `v2/harness_track2/`；`v2/harness_track2/` MUST 仅注册 `agy`、`claude`、`codex`、`dsh` 四大引擎（不接入 OpenCode），且源码中 MUST 严禁出现 `--dangerously-skip-permissions` 或 `--dangerously-bypass-approvals-and-sandbox` 禁用参数与裸 `os.environ` 透传，以上全部由 `scripts/verify.py` `TRACK2_CAP` 强制校验。

#### Scenario: Architecture gate enforces Track-2 LOC cap, unidirectional isolation, and banned dangerous flags
- **WHEN** 运行 `python scripts/verify.py --level policy`
- **THEN** `TRACK2_CAP` 检查 MUST 返回通过，证实 `v2/harness_track2/` 总行数 `<= 1,400`、`v2/harness/` 零反向导入且不含危险跳过权限开关

## ADDED Requirements

### Requirement: Selectable ACP Transport for Antigravity Engine
轨道 2 启动入口 SHALL 支持 `transport` 参数（`stream_cli` 默认值，保持全量兼容；对 `agy` 引擎可选 `acp_stdio`），选择非 `agy` 引擎搭配 `acp_stdio` 时 MUST fail-closed 返回明确参数错误。

#### Scenario: Selecting acp_stdio routes agy to persistent ACP bridge and rejects unsupported engines
- **WHEN** 以 `engine="agy", transport="acp_stdio"` 或 `engine="codex", transport="acp_stdio"` 请求启动会话
- **THEN** `agy` MUST 经 `acp_bridge` 启动持久 JSON-RPC 会话；`codex` 等非 ACP 引擎 MUST 返回 `invalid` 错误而非静默降级
