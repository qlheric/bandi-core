# T20b 脑侧复核（按「执行器:模型」派分析任务）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-11 16:00 |
| 结论 | **通过** |

## 我亲跑的证据
- `/api/executors/settings.options.models` 含三组：`claude` / `kimi` / `ollama`（白名单来源合法）。
- 真 HTTP 连派 3 条（同一队列）：
  `claude:claude-haiku-5-5` ⇒ **ok 31**；`kimi:moonshot-cn/kimi-k2.7-code-highspeed` ⇒ **ok 32**；
  `ollama:qwen3.5:0.8b` ⇒ **ok 33**；位次 1/2/3，**严格串行**（haiku→kimi→ollama）。
- 非法模型 `claude:not-a-model` ⇒ **400**（白名单外拒）。
- 浏览器（Playwright，0 JS 报错）：执行器下拉 **12 项** =
  `worker:headless` + claude×4（opus/sonnet/haiku/gpt-6-astra）+ kimi×6 + ollama×1；
  页面已提交过 ollama 活并显示"完成 / 模型 qwen3.5:0.8b / 耗时 40009 ms / 结果 33"。
- 全量 **1131 passed + 4 skipped**（基线 1087，+44）。
- 安全（我读代码确认）：Claude 临时 settings **只含权限**（deny `Write/Edit/NotebookEdit/Bash`，plan 模式），
  token 只进子进程环境变量；Kimi 用只读 agent（`Read, Glob, Grep`）——手侧做了阴性对照：
  **去掉 tools 白名单后它真把文件建出来了**，证明写隔离真实生效，不是靠提示词。

## 口径偏离（我裁定：接受）
任务卡写"走 `cc-with-allow.ps1 -Pick N`"，但 `-Pick` 是序号、选不了模型名；
手改为直接调 `claude --model <model> --settings <临时权限文件>`。**接受**：权限更明确（deny 写/Bash）、凭据零落盘。

## 小瑕疵（不阻塞）
- 前端"模型下拉"目前是占位（"（worker 不选模型）"），实际是**单个合并下拉**列出 12 个执行器:模型；
  可用，但与任务卡"级联下拉"不一致，记作 Phase 2D+1 打磨项。

## 全链路自动化验收状态
- 11-11 **08:30 简报 1 条**（08:30:30）、**09:00 日报 1 条**（09:00:01）——两次去重修复均生效。
