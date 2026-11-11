# TASK-060（V2；T20d）· 自动路由 + 失败回退链（附：补回 T20b server 用例）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-12 01:20 脑验收：1208+4skip；kind=fast 真跑 71；显式优先；UI 5 类型+6 模型；0 JS 报错） |
| _Boundary:_ | 改：`v2\console\router.py`（新）、`v2\console\jobs.py`、`v2\console\server.py`、`v2\console\index.html`；测试 `tests\unit\test_console_router.py`（新）、`test_console_jobs.py`、`test_console_server.py`（**含补回 T20b 丢失的 server 用例**）；`.handoff\outbox\RESULT-060.md` |
| _Depends:_ | TASK-059（6 档 curated 清单已上线） |
| 依据 | 老大 2026-11-11 要求"分工明确 + 自动化流程"；设计见 `docs/executor-routing-v0.1.md` §三/§四 |

## 1. 路由表（写死，可测）

| kind | 链路（优先 → 回退） | 说明 |
|---|---|---|
| `code` | `claude:claude-opus-5-5` → `claude:claude-fable-5-2` → `kimi:moonshot-cn/kimi-k3.1-pro` | 重活/多文件 |
| `review` | `claude:claude-opus-5-5` → `claude:gpt-6-astra` | 交叉审查 |
| `long` | `kimi:moonshot-cn/kimi-k3.1-pro` → `claude:claude-opus-5-5` | 1M 上下文/长文档 |
| `fast` | `deepseek:deepseek-flash` → `claude:claude-fable-5-2` | 快问快答/摘要 |
| `default` | `deepseek:deepseek-flash` | 未指定 |
| 显式 `executor` | 用户指定，覆盖 kind | 不自动回退（除非带 kind） |

- `GET /api/routing`：返回上表（只读）。
- `POST /api/dispatch` 新增可选 `kind`：
  - 给了 `executor` ⇒ 按显式执行（`kind` 只做记录）；
  - 只给 `kind` ⇒ 用链路第一项；
  - 执行失败/超时且 job 来自 kind ⇒ **自动入队下一项**（最多回退 2 次，总尝试 ≤3），记录 `fallback_of` / `attempt` / `route`；
  - 回退也要审计（`job.fallback`）。
- 队列语义不变（FIFO、上限 20）；回退 job 排到队尾。

## 2. 前端

- 派活卡片加「任务类型」下拉：自动（默认）/ 代码 / 审查 / 长文 / 快速；
- 选类型时显示将使用的链路（如 "code → Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro"）；
- job 列表显示 `kind`、`attempt`、是否 `fallback_of`；失败原因可读。

## 3. 补回丢失用例

`tests/unit/test_console_server.py` 补回 T20b 的 server 层用例（用假 runner，不真烧额度）：
- `claude:<model>` / `deepseek:<model>` 通过 API 派活，job 的 executor/model 正确；
- `ollama:*` / `deepseek-v4.1-flash` ⇒ 400；
- 至少 6 条。

## 4. 判据（贴真实输出）
1. `GET /api/routing` 5 条规则齐全；
2. `kind=fast` 派一条 ⇒ 用 `deepseek:deepseek-flash`（真跑 1 秒级）；
3. 回退：注入假 runner 让第一项失败 ⇒ 自动出第二项 job（`fallback_of` 指向父 job），审计有 `job.fallback`；最多 2 次回退，不无限重试；
4. 显式 `executor` + `kind` ⇒ 用显式，不回退；
5. 全量 `pytest tests -q` 全绿（基线 1153+4skip）；新增测试 ≥20 条。

## 5. 纪律
不改 DSH/Claude/Kimi 配置；不落 token；不 commit/push/改 TASK 状态；回执贴路由表、回退证据、补回用例名。
