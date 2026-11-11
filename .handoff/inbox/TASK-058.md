# TASK-058（V2；T20b）· 控制台按「执行器:模型」派分析任务（claude / kimi / ollama）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-11 16:00 脑验收：真机 claude→31 / kimi→32 / ollama→33 串行；非法模型 400；1131+4skip） |
| _Boundary:_ | 改：`v2\console\jobs.py`、`v2\console\registry.py`、`v2\console\server.py`、`v2\console\index.html`；新增 `v2\console\executors_adapters.py`；测试 `tests\unit\test_console_adapters.py`（新）、`test_console_jobs.py`、`test_console_server.py`；`.handoff\outbox\RESULT-058.md` |
| _Depends:_ | TASK-057 排队（已上线）；TASK-054 2A 闸门 |
| 依据 | 老大 2026-11-11 要求"统一选择模型"；实测：Claude Code 可切 llmapi 40 模型、Kimi CLI 可切 moonshot 模型、Ollama 本地可跑（见 `docs/executor-routing-v0.1.md`） |

## 1. 目标（只做「分析型」派活，不做代码修改派活）

控制台派活现在只支持 `worker`。本单让 `executor` 支持：
`worker` / `claude:<model>` / `kimi:<model>` / `ollama:<model>`，**全部按"只分析/回答，不允许改文件"口径**（capability = `advisory`）。
代码改动仍然走脑侧 TASK 卡，不进控制台。

## 2. 适配器（`v2/console/executors_adapters.py`）

统一接口：`run(prompt, *, model, timeout_s, cwd) -> AdapterResult{ok, exit, text, duration_ms, error}`。

| 执行器 | 命令 | 模型注入 | 超时 |
|---|---|---|---|
| `claude:<model>` | `cc-with-allow.ps1 -Pick <registry 手 profile> -PromptFile <tmp> -WorkDir <repo> -Allow @()`（**无写权限**） | 环境变量 `ANTHROPIC_MODEL=<model>`（llmapi 40 模型，精选清单见 registry） | 300 s |
| `kimi:<model>` | `kimi -m <model> -p <prompt>` | `-m` 参数（moonshot 模型：默认 `moonshot-cn/kimi-k2.7-code-highspeed`、`moonshot-cn/kimi-k3.1-pro` 等，**从 `~/.kimi-code/config.toml` 的 `[models.*]` 读**） | 300 s |
| `ollama:<model>` | `POST http://127.0.0.1:11434/api/generate` `{model, prompt, stream:false}` | body `model`（从 `ollama list` 读） | 120 s |
| `worker` | 现有 `make_approval_worker` | 沿用 | 300 s |

- 模型白名单：`registry.py` 提供 `list_available_models()`：claude→精选 5 个（opus/sonnet/haiku/gpt-6-astra/gpt-5.6-codex？**先精选 3 个 claude：opus/sonnet/haiku**，gpt-6-astra 也放；可从 `/v1/models` 读但只取白名单）、kimi→config.toml 里的 model 名、ollama→`ollama list` 解析；**非法模型 ⇒ 400**。
- 每个 job 记录 `executor`、`model`、`capability="advisory"`。

## 3. 接口与前端

- `POST /api/dispatch` body 增加可选 `executor`（缺省 `worker`）；`model` 由 executor 字符串携带（`claude:claude-opus-5-5`）。
- `GET /api/executors/settings` 返回 `models: {claude:[...], kimi:[...], ollama:[...]}`（只读；来源合法文件/接口）。
- 前端派活卡片：执行器下拉分组（worker / claude / kimi / ollama）+ 模型下拉级联；提交后仍走队列；列表显示 `executor` 与 `model`。
- 文案明说：**这些是分析型执行器，不改代码**。

## 4. 判据（贴真实输出）

1. `POST /api/dispatch {"executor":"claude:claude-sonnet-5-5","prompt":"只回复数字 3"}` ⇒ 202；job 的 `executor`/`model` 正确；真跑返回 3（或明确失败原因，不许假 ok）。
2. `kimi:moonshot-cn/kimi-k3.1-pro` 真跑返回预设数字；`ollama:qwen3.5:0.8b` 真跑返回数字。
3. 非法：`claude:not-a-model` / `kimi:xxx` / `ollama:xxx` ⇒ 400（白名单外）；`hand:*` 仍 400。
4. 队列兼容：3 条不同执行器排队，按序执行，互不覆盖状态。
5. 全量 `pytest tests -q` 全绿（基线 1087+4skip）；新增测试 ≥15 条（含假 runner 注入；真跑只做 3 条冒烟）。

## 5. 纪律
只做分析型；不改 DSH/Claude/Kimi 配置；不落完整 prompt；不 commit/push/改 TASK 状态；回执贴 3 条真跑（claude/kimi/ollama）与白名单 400 证据。
