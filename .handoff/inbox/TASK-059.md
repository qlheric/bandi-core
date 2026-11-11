# TASK-059（V2；T20c）· 模型收敛到老大钦定的 6 档（去 ollama，补 deepseek 直连）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-11 23:30 脑验收：清单恰好 6 项；deepseek 真跑 61；ollama/v4.1-flash 400；1153+4skip） |
| _Boundary:_ | 改：`v2\console\registry.py`、`v2\console\executors_adapters.py`、`v2\console\index.html`、`v2\console\jobs.py`（如需）；测试 `tests\unit\test_console_registry.py`、`test_console_adapters.py`、`test_console_jobs.py`；`.handoff\outbox\RESULT-059.md` |
| _Depends:_ | TASK-058（多执行器派活）已上线 |
| 依据 | 老大 2026-11-11 20:52 拍板：**收敛、不要 ollama**，模型清单 = claude opus5.5 / fable5.2 / kimi k3.1pro / deepseek-v4.1flash / gemini4 / gpt6astra |

## 1. 最终清单（写死，UI 只显示这 6 个）

| # | 显示名 | 执行器:模型 | 状态 |
|---|---|---|---|
| 1 | Claude Opus 5.5 | `claude:claude-opus-5-5` | ✅ 已验证（34.1 s） |
| 2 | Claude Fable 5.2 | `claude:claude-fable-5-2` | ✅ 已验证（36.7 s → 41） |
| 3 | Kimi K3.1 Pro | `kimi:moonshot-cn/kimi-k3.1-pro` | ✅ 已验证（38.1 s → 9） |
| 4 | DeepSeek Flash | `deepseek:deepseek-flash` | ⚠️ 替代：**`deepseek-v4.1-flash` 在本机不可用**（DSH 2026-11-05 auto-disabled "no longer resolves"；DeepSeek 官方 API 对 `deepseek-v4.1-flash` 返回 400，仅接受 `deepseek-flash`/`deepseek-v4-pro`） |
| 5 | Gemini 4 | `claude:gemini-4-argon` | ✅ 已验证（36.3 s → 42） |
| 6 | GPT-6 Astra | `claude:gpt-6-astra` | ✅ 已验证（37.2 s → 6） |

- **ollama 从派活选项里彻底移除**（代码可留，不暴露）；worker 也不再出现在派活下拉（worker 继续用于飞书/控制台审批链路，不属于"选模型"）。
- 若以后要 `deepseek-v4-pro`，改这一张表的第 4 行即可。

## 2. 要改什么

### 2.1 `registry.py`
- 新增 `CURATED_MODELS: tuple[dict, ...]`（上面 6 行，字段 `{id, label, executor, model, note}`）；
- `list_dispatch_models()` 返回它（**不再动态拼 12 项**）；`list_available_models()` 保留（供校验/展示来源）但 UI 用 curated；
- 校验：`executor:model` 必须命中 curated（或 worker 的固定值）；其它一律 400。

### 2.2 `executors_adapters.py`：新增 `deepseek` 适配器
- `deepseek:<model>`：`POST https://api.deepseek.com/v1/chat/completions`
  `{model, messages:[{role:user,content:prompt}], stream:false, max_tokens:...}`；
- key 从环境/`G:\DSH-Home\.credentials.yaml` 读（**只进子进程/请求头，不落盘、不回显**）；无 key ⇒ 明确失败，不许假 ok；
- 模型白名单：`deepseek-flash`、`deepseek-v4-pro`；超时 120 s；返回 `choices[0].message.content`。

### 2.3 前端
- 派活下拉只显示 6 个 `label`（如 "Claude Fable 5.2"），value 用 `executor:model`；
- 下拉旁注明："分析型（只读）；DeepSeek 档为 deepseek-flash（v4.1-flash 本机不可用，见 note）"；
- 其它执行器（worker/ollama）不再出现在此下拉。

## 3. 判据（贴真实输出）
1. `GET /api/executors/settings` 返回 `dispatch_models` 恰好 **6** 项，顺序如上，**无 ollama**；
2. 真机冒烟：`claude:claude-fable-5-2`、`claude:gemini-4-argon`、`deepseek:deepseek-flash` 各派一条"只回复数字 N" ⇒ 结果 N；`kimi`/`opus`/`gpt-6-astra` 不重复烧额度（已有验证记录即可）；
3. `ollama:...` ⇒ **400**（不在 curated）；`claude:not-a-model` ⇒ 400；
4. `deepseek-v4.1-flash` ⇒ 400 且错误文案说明"本机不可用，请用 deepseek-flash"；
5. 全量 `pytest tests -q` 全绿（基线 1131+4skip）；新增测试 ≥10 条。

## 4. 纪律
只改模型清单/适配器/UI；不改 DSH/Claude/Kimi 配置；不落 token；不 commit/push/改 TASK 状态；回执贴 6 项清单、三条冒烟输出、400 证据。
