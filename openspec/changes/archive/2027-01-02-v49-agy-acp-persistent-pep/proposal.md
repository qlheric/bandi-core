# Proposal

## Why

`v4.7.0` 与 `v4.8.0` 已以无状态流式 CLI 接入 `agy`、`claude`、`codex`、`dsh` 并打通最后一公里交付闭环，但 `agy -p --mode accept-edits` 存在两处固有上限：一旦 `agy` 需在沙箱内执行受控命令（如跑单测）会被无头模式直接拒绝退出，且每次多轮追问都必须冷启新进程并重建上下文。实机探测 `Antigravity ACP Server 1.6.4`（`agy acp --stdio --sandbox`）已证实其原生支持 JSON-RPC 2.0 `initialize`、`session/new`、`session/prompt`、`session/close` 及单次 `allow_once` / `reject_once` 的 `session/request_permission` 回调，适合在不触碰任何 `--dangerously-skip-permissions` 的前提下实现交互式 PEP 桥接与同沙箱多轮续跑。

## What Changes

- **新增 `v2/harness_track2/acp_bridge.py`（全量纳入 `TRACK2_CAP` 安全守卫，明示上调限高至 `<= 1,400` 行）**：
  - 实现纯 Python 标准库 JSON-RPC 2.0 `stdio` 客户端，启动 `agy acp --stdio --sandbox --disable-telemetry`（严禁 `--dangerously-skip-permissions`），完成 `initialize`、`session/new`、`session/prompt`、`session/close` 与实时 `session/update`（`tool_call` / `tool_call_update` / `usage_update` / `agent_message_chunk`）事件归一与节流刷盘；
  - **交互式 PEP 桥接（`session/request_permission`）**：
    - 收到 `agy` 的权限请求后，对 `run_command` 等命令执行统一经 `v2.harness.sandbox_pep.evaluate_shell_pep()` 三态裁决：
      - `deny`（读取 `.env`、越界路径、破坏命令）→ 零打扰自动回 `reject_once` 并记录 `permission_resolved(denied_by_pep)`；
      - `allow`（隔离沙箱内只读命令或安全单测 `python -m unittest/pytest`）→ 自动回单次 `allow_once`（永不发 `allow_always`）；
      - `prompt_user`（联网、`pip install`、任意脚本等高风险命令）→ 暂停当前 ACP 回合，将 `session.phase` 落为 `awaiting_permission` 并写入 `pending_permission`，阻塞等待人类经既有 `POST .../harness/sessions/{sid}/permission`（或 `bandi harness decide`）现时审批后实时回传 `allow_once` 或 `reject_once` 续跑（超时或进程重启按 R4 落 `outcome_unknown` 零自动重试）；
  - **有界存活多轮续跑池与孤儿进程树清零**：维护带空闲 TTL 与上限（默认最多 4 个并发热会话、空闲 5 分钟自动 `session/close` + `_kill_process_tree`、进程退出 `atexit` 全清）的内存句柄池，支持对同一隔离 `sanitized_clone` 内的 `agy_acp` 会话发起多轮追问（`followup`），且**每轮结束均零信用继承送入全新洁净影子树重验并停在 `awaiting_review`**。
- **路由、CLI 与前端无缝接入**：
  - `POST /api/fde/engagements/{eid}/harness/sessions` 支持可选 `transport="stream_cli" | "acp_stdio"`（默认 `stream_cli` 保持 100% 兼容，对 `agy` 可选 `acp_stdio`）；
  - 新增 `POST /api/fde/engagements/{eid}/harness/sessions/{sid}/followup` 与 `bandi harness run --engine agy --transport acp_stdio`、`bandi harness followup --session <sid> --goal "..."`；
  - `POST .../permission` 自动识别活跃 ACP 等待锁并唤醒实时 JSON-RPC 回复，无需新增第二套审批端点；
  - 懒加载 `HarnessStudioPanel` 在选中 `agy` 时提供轻量「ACP 交互多轮」勾选，在 `awaiting_review` 会话提供同沙箱追问输入框（首包 gzip 0 B 增量）。
- **门禁更新**：`scripts/verify.py` `TRACK2_CAP` 显式将 `v2/harness_track2/` 上限由 `1,000` 调整为 `1,400` 行，继续强制单向隔离、零危险跳过参数与零裸 `os.environ` 透传。

## Capabilities

### New Capabilities
- `agy-acp-interactive-pep`: `agy acp --stdio --sandbox` 持久 JSON-RPC 2.0 客户端、`session/request_permission` 与班底 `evaluate_shell_pep` + 人类 PEP 审批卡双向桥接、有界 TTL 会话池与同沙箱多轮续跑（每轮洁净影子树重验）。

### Modified Capabilities
- `track2-managed-agents`: 显式将 `v2/harness_track2/` 宪法限高由 `1,000` 行调整为 `1,400` 行以将 `acp_bridge.py` 纳入同一门禁监管，并支持 `agy` 启用 `transport="acp_stdio"`。
- `ui-and-cli-ergonomics`: 扩展 `bandi harness` 支持 `--transport acp_stdio` 与 `followup` 子命令，以及 `HarnessStudioPanel` 同沙箱多轮追问与 `agy` ACP 模式勾选（零首包增量）。

## Impact

- **受影响后端**：新增 `v2/harness_track2/acp_bridge.py`；增量修改 `v2/harness_track2/{__init__,registry,runner}.py`、`v2/fde/routes/harness.py`、`v2/fde/asgi_app.py`、`v2/bandi_cli.py`、`v2/bandi_cli_harness.py`、`scripts/verify.py`。
- **受影响前端**：增量修改 `fde-ui/src/api/harness.ts`、`fde-ui/src/components/HarnessStudioPanel.tsx`（懒加载分包，首包 0 B 增量）。
- **不变量**：零新增 `pyproject.toml` 核心依赖；`v2/harness/` 零改动且零反向导入；`vendor/**`、`v2/fde/http_app.py`、`v2/console/fde_routes.py` 零改动；严禁 `--dangerously-skip-permissions` 与 `allow_always`；`L2/L3` 密级对 `agy acp` 同样 fail-closed 拦阻。
