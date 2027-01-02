# Design: `v4.7.0` 轨道 2 平行隔离包 `v2/harness_track2/` 架构设计

## 1. 单向包边界与宪法限高（`TRACK2_CAP`）
- `v2/harness/`（轨道 1，上限 `1,500` 行）严禁导入 `v2/harness_track2/`；
- `v2/harness_track2/`（轨道 2，上限 `1,000` 行，零新增第三方依赖）仅复用 `v2.harness`（`EngineSession`、`TurnEndReason`、`save_session_state`、`prepare_isolated_sandbox`、`_verify_in_fresh_shadow`）与 `v2.fde`（`egress_guard`、`patch_sandbox`、`security_primitives`）；
- `scripts/verify.py` 的 `run_architecture` 新增 `TRACK2_CAP` 守卫：校验 `v2/harness_track2/` 总行数 `<= 1,000`、零反向导入、零 `--dangerously-skip-permissions` / `--dangerously-bypass-approvals-and-sandbox` 禁用参数、零裸透传 `os.environ`。

## 2. 四大引擎规范与原生安全约束（拒绝 OpenCode）
| `engine_id` | `model_family` | 默认写模式（Builder，仅限隔离副本） | 只读盲审模式（Evaluator） | 密级边界 |
|---|---|---|---|---|
| `agy` | `gemini` | `agy -p <prompt> --output-format stream-json --sandbox --mode accept-edits --print-timeout <sec>s` | `--mode plan --sandbox` | 云端（仅 L1 审批放行；预留 `acp_stdio` 扩展字段） |
| `claude` | `anthropic` | `claude -p <prompt> --output-format stream-json --verbose --bare --permission-mode acceptEdits --allowedTools "Read,Edit,Write,Glob,Grep,Bash(python -m unittest *)"` | `--bare --permission-mode plan --allowedTools "Read,Glob,Grep"` | 云端（仅 L1 审批放行） |
| `codex` | `openai` | `codex exec --json --sandbox workspace-write --skip-git-repo-check -C <sandbox> -` | `--sandbox read-only --skip-git-repo-check -C <sandbox> -` | 云端（仅 L1 审批放行） |
| `dsh` | `deepseek` | `dsh --profile headless --json --permission-mode workspace-write --approval-policy never -` | `--permission-mode read-only --approval-policy never -` | 依策略与 `egress_guard` 裁决（L2/L3 仅放行显式本地端点） |

## 3. Windows 进程树托管、防挂死哨兵与 R4/R6 合规
- **防套娃深度闸**：检查并递增环境变量 `BANDI_TRACK2_DEPTH`（`>= 1` 直接 fail-closed 拒启 `recursion_depth_exceeded`）。
- **子进程隔离环境**：仅保留引擎执行必需的系统路径与对应引擎登录家目录（`PATH`、`HOME`、`USERPROFILE`、`APPDATA`、`LOCALAPPDATA`、`SYSTEMROOT`、`TEMP` 等），物理剥离宿主机无关 `*_API_KEY`/`*_TOKEN`/`BANDI_MASTER_TOKEN`（防止凭据跨引擎串漏）。
- **Windows 进程树强杀**：超时或取消时在 Windows 调用 `taskkill /PID <pid> /T /F`（非 Windows 用 `os.killpg`），杜绝 `cmd.exe` / `node.exe` / `agy.exe` 孤儿进程残留。
- **R6 严格口径**：stdout 与 stderr 分通道独立读取线程，**仅以 stdout NDJSON 终态事件与返回码结合判定，绝不因 stderr 出现插件警告（如 `dsh` 跳过不兼容插件提示）误判失败**；超时或异常断流无终态事件一律落 `TurnEndReason("outcome_unknown", retryable=False)`（R4 零自动重试）。

## 4. 零信用重验与真跨家族只读盲审闭环
- Builder 结束后立即提取相对 `baseline_snapshot` 的真实变更，销毁探索沙箱并在**全新洁净影子树**重跑 `patch_sandbox` / `noncode_eval`（diff 落 `BlobStore`，热 KV 头 `< 4 KiB`），停在 `awaiting_review`；
- `run_track2_blind_review` 核查 `reviewer.model_family != builder_family`（同家族直接 fail-closed 拒绝自审），在临时只读沙箱内仅提供脱敏 ARD AC、洁净 Diff 与 Tier-0 摘要（**彻底剥离 `builder_agent_id` / `builder_family` / 会话 ID**），调用异构引擎只读模式产出结构化 `cross_family_llm_blind` 审查结论并写入 BlobStore。
