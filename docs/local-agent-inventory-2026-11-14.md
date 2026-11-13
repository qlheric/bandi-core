# 本机 Agent 应用全量实测（2026-11-14）

> 范围：本机实际安装、能找到入口、并尽量做一次非交互探活的 Agent 应用/CLI/桌面端。
> **Grokbot 按要求不审计、不讨论**（后续单做）。
> 证据口径：版本号来自 `--version`；可用性来自真实非交互调用（不是“看到图标就算可用”）；凭据不回显。

## 0. 一句话结论

**真正能自动派活（本机亲验）**：DSH、Claude Code、Kimi Code、Hermes（降级）、Codex CLI、OpenCode（限免费模型）。
**装了但当前不能自动派活**：Cursor Agent（未登录）、MiniMax Code（桌面端；mmx 未认证）、CodeBuddy/TRAE/WorkBuddy/豆包等（GUI 为主，未发现稳定 headless 入口）。
**已退役/不是 Agent**：Ollama（模型运行器）、mmx（MiniMax API 工具，不是编码 Agent）。

## 1. CLI Agent（可脚本/可 headless）

| Agent | 入口 / 版本 | 非交互能力 | 亲验结果 | 结论 |
|---|---|---|---|---|
| **DSH** | `dsh` · 0.2.2-rc.2 | `dsh --profile headless`、会话/插件/skills | 本仓长期使用；headless 可跑 | ✅ 可自动派活（编排/审查/打包） |
| **Claude Code** | `claude` · 2.1.309 | `-p`、`--model`、`--agents`、MCP/skills | `claude --model claude-opus-5-5 -p "Reply OK"` ⇒ `OK`（exit 0） | ✅ 可自动派活；默认模型被 `~/.claude/settings.json` 指到 `deepseek-flash`（会有 unrecognized_model 警告，显式 `--model` 可解） |
| **Kimi Code** | `kimi` · 2.4.1 | `-p`、`-m`、`--agent-file`、`--skills-dir`、ACP | 在受信目录 `G:\Agentwork_v2` 跑 `kimi -p ... -m moonshot-cn/kimi-k3.1-pro` ⇒ `OK`（exit 0） | ✅ 可自动派活；**必须受信 cwd + 只读 agent-file**（裸跑会写文件；未受信目录会弹 Trust 提示） |
| **Hermes** | `hermes` · v0.23.1（git 安装） | `chat -q ... -Q`、`-m/--provider`、skills、cron、subagent | `hermes chat -q ... -Q` ⇒ 主认证失败后 fallback `minimax-cn / MiniMax-M3`，返回 `OK`（exit 0） | ⚠️ 可自动派活但**降级**：主认证需修；当前不是主线路 |
| **Codex CLI** | `codex` · 0.156.1 | `codex exec`（非交互）、review、resume | `codex exec "Reply OK"` ⇒ 启动 `gpt-6-astra`/openai，exit 0 | ✅ 可自动派活；但老大明确“太慢、不想用”，列为备用 |
| **OpenCode** | `G:\opencode\resources\opencode-cli.exe` · 2.2.1 | `run`、`models`、MCP、ACP | `run -m opencode/deepseek-v4.1-flash-free "Reply OK"` ⇒ `OK`（exit 0）；`beam-free` ⇒ “not available in your country” | ✅ 可自动派活（限可用模型）；非免费/地区模型会拒 |
| **Cursor Agent** | `cursor-agent.cmd` · 2026.10.01-e373342 | `-p`、`--list-models`、MCP | `-p "..."` ⇒ `Authentication required`（exit 1） | ⛔ 已安装、CLI 真实存在，但**未登录**；登录后可用 |

## 2. 桌面端 Agent（GUI，未证明可 headless）

| 应用 | 版本 | 形态 | 自动化结论 |
|---|---|---|---|
| **Cursor** | 3.27.22 | 桌面 IDE + Agent | GUI；自带 Cursor Agent CLI 需登录（见上），IDE 本身不纳入自动派活 |
| **MiniMax Code** | 3.1.6.193 | 桌面 Agent（Agent Team/工作区/浏览器/远程） | GUI；`mmx` CLI 是 API 工具且 `auth status=not authenticated`；无稳定 headless 入口 ⇒ **人机协同工位** |
| **CodeBuddy CN** | 1.106.1 | 桌面 IDE/Agent | GUI；未发现稳定 agent CLI（`buddycn.cmd` 是编辑器入口） |
| **TRAE CN** | 3.4.4 | 桌面 IDE/Agent | GUI；`trae-cn.cmd` 是编辑器入口，不是 headless agent |
| **WorkBuddy** | 5.9.3 | 桌面工作台/Agent | GUI；内置 `agently-cli` 是消息/协作工具，不是编码 Agent |
| **豆包** | 2.30.4 | 桌面助手 | GUI；不可脚本化 |
| **豆包工作** | 2.36.15 | 桌面工作台 | GUI；不可脚本化 |
| **Claude 桌面** | claude.exe 2.1.260 | 桌面 | GUI；与 Claude Code CLI 分开 |
| **Kimi 桌面** | 已安装（kimi-desktop） | 桌面 | GUI；与 Kimi CLI 分开 |
| **Codex 桌面** | 已安装（AppData） | 桌面 | GUI；与 Codex CLI 分开 |
| **OpenCode 桌面** | 2.2.1 | 桌面 | GUI；CLI 另见上 |

## 3. 专用工具/运行器（不是通用 Agent）

| 工具 | 版本 | 用途 | 结论 |
|---|---|---|---|
| **Ollama** | 0.34.2 | 本地模型运行器 | 不是 Agent；已从派活退役 |
| **mmx** | 1.0.22 | MiniMax API 工具（text/image/video/search） | 配置里有 API key，但 `auth status` 未认证；不是编码 Agent |
| **browser-use**（uv tool） | 0.1.13 | 浏览器自动化 Agent | 可用工具；适合“网页操作”专项，不是通用编码手 |
| **agently-cli**（WorkBuddy 内置） | — | 消息/协作 CLI | 不是编码 Agent |
| **hol-guard / plugin-scanner** | 3.3.0 | 治理/扫描 | 不是 Agent |

## 4. 对 Agent Hub 的直接影响

1. **AgentCard 字段要加“可用状态”语义**：`verified / auth_required / degraded / gui_only / blocked`，不能只有 true/false。
2. 当前可纳入自动派活的 Agent：**DSH、Claude Code、Kimi Code、Hermes（降级）、Codex（备用）、OpenCode（限模型）**。
3. **Cursor Agent** 只差登录；登录后可成为候选，不重装。
4. **MiniMax Code 不做 headless 假设**：先做“人机协同工位 + 远程/IM 接入验证”；`mmx` 认证另修。
5. **CodeBuddy/TRAE/WorkBuddy/豆包** 暂不纳入自动派活，作为人工工位/未来 GUI 自动化候选。
6. Hermes 主人线路（DeepSeek）当前失败，走 MiniMax M3 fallback；要作为代码手必须先修主认证。
7. OpenCode 需要地区可用模型白名单（beam 被拒），不能把所有 free 模型当可用。

## 5. 复现命令（不打印凭据）

```powershell
dsh --version
claude --model claude-opus-5-5 -p "Reply with OK only"
kimi -p "Reply with OK only" -m moonshot-cn/kimi-k3.1-pro      # 在受信目录
hermes chat -q "Reply with OK only" -Q
codex exec "Reply with OK only"
G:\opencode\resources\opencode-cli.exe run -m opencode/deepseek-v4.1-flash-free "Reply with OK only"
# Cursor（未登录会报 Authentication required）
cursor-agent -p "Reply with OK only"
```
