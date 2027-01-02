# Design: `v4.9.0` `agy acp` 持久多轮 JSON-RPC 协议与交互式 PEP 桥接

## Context

参见 [proposal.md](proposal.md)。基于本机对 `Antigravity ACP Server 1.6.4`（`agy acp --stdio --sandbox`）的实机报文探测：
- `initialize` 返回 `protocolVersion: 1`、`agentCapabilities.sessionCapabilities.{resume,close,fork}`；
- `session/new` 返回 `sessionId`；
- `session/prompt` 实时推送 `session/update`（`tool_call`、`tool_call_update`、`usage_update`、`agent_message_chunk`）并最终返回 `{"stopReason": "end_turn", "usage": {...}}`；
- `session/request_permission` 提供固定双单次选项：`[{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}]`；
- `session/close` 正常关闭会话。

## Goals / Non-Goals

**Goals:**
- 将 `agy` 的受控工具权限请求接入班底统一的 `evaluate_shell_pep` + 人类 PEP 审批卡，让 `agy` 在**不启用 `--dangerously-skip-permissions`** 的前提下可安全运行单测，高危命令实时暂停等人类单次放行；
- 支持同沙箱热会话多轮 `followup`，且每轮结束仍在全新洁净影子树零信用重验；
- 严防 Windows 孤儿进程与内存泄漏（有界容量 + 空闲 TTL 回收 + `atexit` 全清 + `taskkill /T /F`）。

**Non-Goals:**
- 不为 `claude`/`codex`/`dsh` 造假 ACP 适配层（继续保持其原生 `stream_cli` 零妥协）；
- 不支持跨服务器重启恢复内存热管道（重启后会话句柄不存在，请求 `followup` 返回明确 `acp_session_closed` 引导开启新会话或用 checkpoint-fork，守 R4 绝不猜测重放）；
- 不发 `allow_always`，所有自动放行与人工批准均严格单次 `allow_once`。

## Decisions

### Decision 1: 将 `acp_bridge.py` 放在 `v2/harness_track2/` 内并明示将 `TRACK2_CAP` 调至 `1,400` 行
- **选型**：直接置于 `v2/harness_track2/acp_bridge.py`，在 `scripts/verify.py` 中显式将 `TRACK2_CAP` 由 `1,000` 调整为 `1,400` 行（仍严守 `< 1,500` 宪法天花板）。
- **理由**：让 `acp_bridge.py` 100% 受 `TRACK2_CAP` 的四大硬守卫（行限、零反向导入、禁危险开关、禁裸 `os.environ`）监管，绝不另起未受控目录规避限高。

### Decision 2: 复用既有 `POST .../harness/sessions/{sid}/permission` 端点统一裁决 ACP PEP
- **选型**：当 ACP 线程在 `session/request_permission` 命中 `prompt_user` 时，在全局线程安全 `_PENDING_ACP_PERMS[permission_id]` 登记 `threading.Event` 与决策槽，同时把 `session.phase="awaiting_permission"` 与 `pending_permission` 落盘；`POST .../permission` 优先检查 `_PENDING_ACP_PERMS` 并唤醒 ACP 线程直接向 `agy` 回写 `allow_once` / `reject_once` JSON-RPC 响应。
- **理由**：前端既有的 PEP 审批卡（`HarnessStudioPanel.tsx`）与 `bandi harness decide` 零改造即可原生审批 `agy` 的高危命令，彻底遵守“同一件事，处处一样”。

### Decision 3: 有界 TTL 热会话池与洁净影子树零信用重验
- **选型**：`_ACP_POOL` 最多保活 `MAX_ACP_SESSIONS = 4` 个句柄（超出时按 LRU 淘汰最久未用的空闲句柄），后台守护线程或每次操作顺带清理超过 `ACP_IDLE_TTL_S = 300` 秒的空闲句柄；清理时先发 `session/close` 再 `_kill_process_tree` 并删除对应 `sanitized_clone` 临时目录。每轮 `session/prompt` 结束照旧调用 `_verify_in_fresh_shadow` 并在 `artifact_delta` 落盘最新 `unified_diff` 与 `file_hashes`，保证直接衔接 `v4.8.0` 的 `promote` 与 `export-pack`。

## Risks / Trade-offs

- **[Risk] 人类久未审批导致 ACP 线程长期阻塞占槽** → Mitigation：PEP 等待上限受 `max_wall_seconds`（最长 900s，或独立 `pep_wait_timeout_s` 默认 180s）硬约束，超时自动回 `reject_once`、清理句柄并落 `outcome_unknown`（R4 禁自动重试）。
- **[Risk] 非 `run_command` 的 ACP 权限请求（如沙箱外写文件）误放行** → Mitigation：仅当 `toolCall.kind == "execute"` / `run_command` 走 `evaluate_shell_pep`；对沙箱内文件读写由 `--sandbox` 限制，未知高危工具默认 fail-closed 走 `prompt_user`。
- **[Risk] 多 worker 部署下 HTTP 请求落到不同进程找不到内存句柄** → Mitigation：无活跃本地句柄时对 `permission`/`followup` 返回明确 `acp_session_unavailable`（HTTP 409），提示单实例本地运行或重开会话，严禁静默丢失或自动重试。
