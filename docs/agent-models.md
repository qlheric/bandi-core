# Agent 模型目录与前端选择

## 现在能做的

- `GET /api/models` 只读聚合各 Agent CLI 的可用模型，**不返回 token/baseUrl/密钥**。
- 前端派活下拉按 **Agent → 供应商** 用 `<optgroup>` 分组折叠；精选 6 档在前，完整目录在后。
- 选中后提交 `agent:<id>|<model>`，后端 `_make_agent_job_worker` 把 model 传给 CLI。

## 各 CLI 现状

| Agent | 模型来源 | 选择方式 | 备注 |
|---|---|---|---|
| Claude Code | `G:\CodexData\claude-providers.json`（`cc` 同一份） | `claude:<provider>@<model>` | 只读档；provider 选择已接，`claude:llmapi@claude-opus-5-5` 实测 OK |
| Claude Code（写） | 同上 | `agent:claude-code-write\|<provider>@<model>` | 独立临时 settings 允许 Write/Edit/Bash + acceptEdits；不改全局配置；实测写入 OK |
| OpenCode | `opencode models` | `agent:opencode\|provider/model` | 已支持 `-m` |
| Codex CLI | `~/.codex/*.config.toml` profiles + provider `/v1/models` | `agent:codex-cli\|profile@model` | 默认已切 `llmapi / gpt-6.1-sol`（2026-11-15，备份 `config.toml.bak-bandi-20261115-043033`）； 实测 `llmapi@gpt-6.1-sol` / `llmapi@gpt-5.5` / `deepseek@deepseek-flash` 可用；官方 `gpt-6-astra` 报 model_not_found；`4sapi` 需 API key 登录 |
| Kimi Code | adapter 默认 | `agent:kimi-code\|model` | 只读分析 |
| Hermes | adapter 默认 | `agent:hermes\|model` | 未做模型目录 |
| Cursor | `cursor-agent --list-models`（扩展内置） | `agent:cursor-agent\|model` | CLI 2026.11.13 已登录；PTY 包装后可 headless；36 个模型 |
| MiniMax Code | `mmx text chat`（TokenPlan） | `agent:minimax-code\|model` | `MiniMax-M3` 实测 OK；只读文本/评审，不能改文件 |

## 明确没做

- 不把 token/密钥写进前端或 API；
- 不在 UI 里改各 CLI 全局配置；
- 不做“任意 base_url + key”的在线编辑（安全/审计风险）；
- Cursor 的 API key/登录态留在 Cursor 自己的凭据存储，不进班底配置。
- Claude 的 `cc` 供应商切换尚未自动接进 dispatch。


| ZCode | `D:\ZCode\resources\glm\zcode.cjs` | `agent:zcode\|GLM-5.3` | headless CLI 已接；只读 plan / 写入 edit；需先 `zcode login`。CLI 缺 provider 时适配器自动补 `resources/glm/provider/zcode-builtin.json` |


| Z.AI GLM | `https://api.z.ai/api/anthropic/v1/messages` | `agent:zai|GLM-5.3` | 原生 API（Anthropic 兼容），只读文本；key 在 `~/.zcode/zai-api-key`，不落库 |
