# T20c 脑侧复核（模型收敛 6 档）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-11 23:30 |
| 结论 | **通过** |

## 我亲跑的证据（重启新代码后真 HTTP）
- `GET /api/executors/settings.dispatch_models` ⇒ **恰好 6 项**（顺序与老大清单一致）：
  Claude Opus 5.5 / Claude Fable 5.2 / Kimi K3.1 Pro / DeepSeek Flash / Gemini 4 / GPT-6 Astra；
  **无 ollama、无 worker**。
- 真机派 `deepseek:deepseek-flash` ⇒ job ok，`result=61`，**1,002 ms**（新适配器官方直连，最快的一档）。
- 非法/退役：`ollama:qwen3.5:0.8b`、`deepseek-v4.1-flash`、`deepseek:deepseek-v4.1-flash` ⇒ 全部 **400**。
- 浏览器（Playwright，0 JS 报错）：下拉 **6 项**，label 正确（"Claude Opus 5.5" … "GPT-6 Astra"），value = `执行器:模型`。
- `~/.claude/settings.json` **未被改动**（mtime 仍是 2026-10-29），符合老大明令。
- 全量：见收尾 pytest（手报 1153+4skip）。

## 重要发现（已记入长期记忆）
`~/.claude/settings.json` 的 `env` 把 `ANTHROPIC_BASE_URL` 指向 `api.deepseek.com/anthropic`，
**settings 的 env 优先级高于进程环境变量** ⇒ 直接给子进程注入 `ANTHROPIC_BASE_URL` 会被悄悄覆盖
（第一轮 gemini 400 的根因）。修法：子进程隔离 `CLAUDE_CONFIG_DIR` 到空临时目录（已实装）。
**不改那个 settings 文件**。

## 遗留
- 手把 `tests/unit/test_console_server.py` 还原到 HEAD，T20b 期间未 commit 的那批 server 用例丢失
  （adapters 层仍有覆盖；server 层 T20b 用例建议在 060 一并补回）。
