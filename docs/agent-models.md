# Agent 模型目录与前端选择

## 现在能做的

- `GET /api/models` 只读聚合各 Agent CLI 的可用模型，**不返回 token/baseUrl/密钥**。
- 前端派活下拉按 **Agent → 供应商** 用 `<optgroup>` 分组折叠；精选 6 档在前，完整目录在后。
- 选中后提交 `agent:<id>|<model>`，后端 `_make_agent_job_worker` 把 model 传给 CLI。

## 各 CLI 现状

| Agent | 模型来源 | 选择方式 | 备注 |
|---|---|---|---|
| Claude Code | `G:\CodexData\claude-providers.json`（`cc` 同一份） | `agent:claude-code\|model` | 当前 adapter 仍用现有 Claude settings；**真正切供应商/中转站仍靠 `cc` 写 settings** |
| OpenCode | `opencode models` | `agent:opencode\|provider/model` | 已支持 `-m` |
| Codex CLI | `~/.codex/config.toml` 当前 model | `agent:codex-cli\|model` | 当前账号对 gpt-6-astra 等报 model_not_found；需配中转站/profile |
| Kimi Code | adapter 默认 | `agent:kimi-code\|model` | 只读分析 |
| Hermes | adapter 默认 | `agent:hermes\|model` | 未做模型目录 |
| Cursor | 待登录后探活 | 待接 | `cursor-agent` 当前不在 PATH |

## 明确没做

- 不把 token/密钥写进前端或 API；
- 不在 UI 里改各 CLI 全局配置；
- 不做“任意 base_url + key”的在线编辑（安全/审计风险）；
- Claude 的 `cc` 供应商切换尚未自动接进 dispatch。
