# 执行器全清单 · 模型统一 · 分工与自动化流程 v0.1（2026-11-11）

> 触发：老大问"本机能干活的手都有哪些、都调用一下、配的什么模型、能不能统一选择模型、分工怎么明确、自动化流程怎么设计"。
> 本文件全部数字来自**本机实测**（2026-11-11 12:30–12:50），未验证的明确标注"未验证"。

## 一、本机执行器实测清单

| 执行器 | 调用方式 | 模型 | 实测结果 | 适合干什么 |
|---|---|---|---|---|
| **DSH 脑（我）** | 本会话 | `deepseek-flash`（harness 当前会话） | 正在干活 | 拆单、验收、决策、跨仓编排、契约/文档、发布 |
| **Claude Code 手** | `cc-with-allow.ps1 -Pick 14` | `claude-opus-5-5` @ llmapi.pro | ✅ 探针：**34.1 s** 返回 `3` | 业务代码、复杂重构、多文件改动 |
| **Claude Code 手（换模型）** | 同上，`ANTHROPIC_MODEL` 覆盖 | **`gpt-6-astra`**（llmapi 中转） | ✅ 探针：**37.2 s** 返回 `6` | 用同一套手跑不同模型（**统一选择模型的关键证据**） |

| **DSH headless worker** | `dsh --profile headless`（网关/控制台派活） | 未钉死；默认走 deepseek 路由 | ✅ 控制台 2D 派活：**37.2 s** 返回 `7`；⚠️ 直接 CLI 不注入 `DEEPSEEK_API_KEY` 会报 `no API key`（生产由 worker 工厂注入） | 轻任务、查询、单步执行、飞书接单、控制台派活 |
| **Ollama 本地** | `ollama run qwen3.5:0.8b` | `qwen3.5:0.8b`（1.0 GB） | ✅ 探针：**13.3 s** 返回 `5` | 免费/离线/隐私敏感的小分类、摘要 |
| **Ollama embedding** | REST `/api/embeddings` | `qwen3-embedding:0.6b`（639 MB） | 未调用（仅列模型） | 检索/向量化 |
| **Kimi CLI** | `kimi -p "<prompt>" [-m <model>]` | 默认 `kimi-k2.7-code-highspeed`；可选 `kimi-k3.1-pro`（1M 上下文）、`kimi-k3`、`kimi-k2.6` 等（均 moonshot 直连） | ✅ 探针：默认 **31.1 s** 返回 `8`；`kimi-k3.1-pro` **38.1 s** 返回 `9` | 长上下文代码/文档、国产线路、与 Claude 交叉 |
| **OpenCode CLI** | `G:\opencode\resources\opencode-cli.exe --prompt …` | 未配置模型（v2.2.1，需要 provider 登录） | ⚠️ **未验证**：非交互 prompt 5 分钟无输出，已停止（疑似需登录/网络） | 备选，暂不接 |
| **Cursor（GUI）** | `cursor` 只能开文件/合并，无 headless agent | 自带 agent（GUI 内） | ❌ 不可脚本化（GUI 手工） | 人工 IDE 使用 |
| **豆包 / 豆包工作（GUI）** | 无 CLI | 豆包模型（GUI 内） | ❌ 不可脚本化（GUI 手工） | 人工使用 |
| **Codex CLI** | `codex exec` | `gpt-6-astra`（官方线） | ⚠️ 老大明确"太慢"，**不接入自动化**（仅保留安装） | 不再评估 |
| CB-Worker | — | — | ❌ 本机无 `cb-worker` 二进制 | （历史方案，未装） |

**llmapi.pro 可用模型：40 个**（实查 `/v1/models`），含 `claude-opus-5-5 / claude-sonnet-5-5 / claude-haiku-5-5 / gpt-6.1-sol / gpt-6-astra / gpt-5.6-codex / gemini-4-argon / grok-4.7` 等。
⇒ **"统一选择模型"在技术上成立**：Claude Code 手可以驱动 llmapi 上任意模型（已验证跨厂商 `gpt-6-astra` 跑通），不需要为每个模型装一套手。

## 二、统一选择模型（设计）

### 结论
**能统一**，但分两层：

1. **Claude Code 手 = 通用执行器**：同一个 `claude`，靠 `ANTHROPIC_MODEL` 切换模型（llmapi 中转）；模型清单从 `/v1/models` 拉，人工筛成"精选清单"（不建议把 40 个全塞进下拉）。
2. **注册表 = 唯一开关**：`var/console/executors.json` 扩成 `executors: [{id, kind, model, profile, enabled}]`，控制台按执行器选模型；**派活时把 model 写进环境变量**，不靠改全局配置。

### 精选模型清单（建议先上 6 个，双线路）
| 档 | 执行器:模型 | 用途 |
|---|---|---|
| 重活 | `claude:claude-opus-5-5` | 主代码、复杂重构（默认） |
| 均衡 | `claude:claude-sonnet-5-5` | 日常改动、批量（降本） |
| 长上下文 | `kimi:kimi-k3.1-pro`（1M ctx） | 大仓/长文档/契约审查 |
| 快速代码 | `kimi:kimi-k2.7-code-highspeed` | 国产线、日常改码（默认 Kimi 模型） |
| 轻任务 | `worker`（deepseek） | 查询、单步、飞书/控制台派活 |
| 本地 | `ollama:qwen3.5:0.8b` | 离线/免费/隐私小任务 |

### 风险与闸
- 模型质量差异大 ⇒ 派活必须**记录实际模型**（jobs.jsonl / audit 里写 model）；
- 未知模型 id Claude Code 会告警（实测仍能跑）⇒ 下拉只放精选，避免乱填；
- 计价/额度不透明 ⇒ 每次派活保留耗时与结果摘要，超时 300 s 硬杀。

## 三、分工（谁干什么，判据写死）

| 角色 | 负责 | 不负责 | 判据（路由规则） |
|---|---|---|---|
| **脑（DSH）** | 拆单、写判据、验收、拍板、跨仓编排、契约/文档/发布 | 不亲自写大段业务代码 | 任何"需要判断/验收/多仓"的活 |
| **Claude 手（opus）** | 业务代码、复杂重构、多文件改动 | 不碰凭据/家目录/生产进程 | 改动 ≥2 文件或需跑全量测试 |
| **Claude 手（sonnet/haiku）** | 小改、批量、文案、格式 | 不碰高风险改动 | 单文件、有明确判据、失败可回退 |
| **Codex（gpt-6-astra）** | 第二意见、交叉审查、GPT 线任务 | 不做唯一执行者 | 需要"另一个模型看一遍"时 |
| **worker（headless）** | 查询、单步执行、定时、飞书接单 | 不做多步开发 | 一句话、≤300 s、无代码改动 |
| **Ollama（qwen 0.8b）** | 分类/摘要/离线小任务 | 不做需要准确性的判断 | 无网/隐私/极低成本 |

**回退链**：`claude-opus → claude-sonnet → gpt-6-astra(Codex/Claude) → worker → ollama`；每级失败记录原因，不静默降级。

## 四、自动化流程（现状 → 目标）

### 现状（已跑通）
```
老大（对话/飞书/控制台）
  ├─ 对话 → 脑：拆 TASK 卡 → Claude 手 → RESULT → 脑验收 → commit
  ├─ 飞书 → 网关 → M1 run →（危险词）审批卡 → worker 真跑 → 结果卡
  └─ 控制台 → /api/dispatch → worker（单条，忙时 409）
```

### 目标（三步）
1. **统一任务单**：任何入口都落成一条 job：`{goal, 判据, 执行器链, 模型, 超时, 依赖}`；
2. **排队 + 路由**：FIFO 队列（可设优先级），按 §三 规则自动挑执行器+模型；手/worker 各并发 1，ollama 可多；
3. **验收即真相**：job 必须带"怎么算过"（exit/断言/文件/人工确认）；过则落库 commit，不过则按回退链重试，全链路写审计。

### 本期落地顺序
- **TASK-057（在跑）**：派活**排队**（FIFO，最多 20 条，忙不再 409，显示排位）。
- **TASK-058（下一步）**：执行器扩展——`worker:*` 之外支持 `claude:<model>`（同手不同模型）与 `ollama:<model>`，派活时注入模型；
- **TASK-059（再下一步）**：Codex 打通（先解决登录/代理），加 `codex:gpt-6-astra` 与"第二意见"任务类型；
- **TASK-060**：自动路由规则 + 回退链 + 依赖（B 等 A 完成），脑只处理例外与验收。

## 五、判据（每步都要）
1. 派活排队：提交 3 条 ⇒ 队列显示 3 条按序执行；忙时不再 409；全量绿。
2. 模型可切：同一 prompt 分别用 opus / gpt-6-astra / qwen 本地跑，jobs.jsonl 记录真实模型与耗时（贴 3 行）。
3. 分工明确：路由规则表进代码（可测），乱指定（hand 给 worker 任务）要能拦住或提示。
4. 自动化验收：job 带判据字段；不满足判据 ⇒ 状态 failed 且原因可读，不许报 ok。

