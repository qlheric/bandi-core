# TASK-053（V2；T16c）· 控制台 Phase 1：驾驶舱 + 产物中心 + 执行器只读

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-10 01:45 脑验收：924+4skip；四 API 12/12 验收；Playwright 截图无 JS 报错；只读 16 组合 501） |
| _Boundary:_ | 改：`v2\console\server.py`、`v2\console\index.html`、新增 `v2\console\artifacts.py`、`v2\console\executors.py`、`v2\console\schedules.py`、测试 `tests\unit\test_console_artifacts.py`（新）、`tests\unit\test_console_executors.py`（新）、`tests\unit\test_console_schedules.py`（新）、`tests\unit\test_console_server.py`、`.handoff\outbox\RESULT-053.md` |
| _Depends:_ | 控制台 MVP（T16a）与 `/runs` 摘要（T15b）；**只读**，不引入任何写操作 |
| 依据 | 老大 2026-11-10 拍板「选 A」：驾驶舱 + 产物中心 + 执行器只读，2 天内可用；计划见 `docs/console-ui-plan-v0.1.md` |

## 1. 目标（只读，别做写操作）

`127.0.0.1:18086` 变成老板驾驶舱：三个新 API + 一个四页签页面。**不许**出现"切换/启停/审批/派活"按钮（Phase 2 才做）。

## 2. 新 API（全部 GET，只读，不碰凭据）

### 2.1 `GET /api/artifacts?kind=all|daily|brief|report|handoff&limit=50`
统一返回 `{items: [...], source: "files"|"log", truncated: bool}`，每项：
`{kind, date, title, summary, path, size, mtime, available}`。

| kind | 来源 | 规则 |
|---|---|---|
| `daily` | `var\daily-report.log` 里 `^\{"ts"` 的 JSON 行 | `date=line.date`，`title="班底日报 · " + date`，`summary="共 N 项 / 成功 x / 失败 y / 来源 z"`；无反序列（按日期倒序） |
| `brief` | `var\ai-briefs\YYYY-MM-DD.md` | 标题/摘要取文件首个 `# ` 标题与首段；`path` 为相对仓根 |
| `report` | `docs\reports\*.md`（排除 `_模板*`） | 标题取首个 `# ` |
| `handoff` | `.handoff\outbox\*.md` | 标题取首个 `# `，没有则用文件名；kind 细分为 `RESULT`/`verdict`/`other`（放 `summary` 或额外字段） |

- `limit` 默认 50、上限 200；`truncated` 表示是否被截断。
- 任一来源不可读 ⇒ 该 kind 返回 `available:false` 并在顶层 `errors` 里写原因，**不许整体 500、不许编**。

### 2.2 `GET /api/artifacts/content?path=<相对仓根>`
- **白名单根**：`docs/reports`、`.handoff/outbox`、`var/ai-briefs`、以及单文件 `var/daily-report.log`；
- 用 `Path.resolve()` 后校验仍在白名单根内（防 `..` 逃逸）；非 `.md`/`.json`/`.log` 或 >256KB ⇒ 400/413；
- 返回 `{path, size, mtime, content}`（UTF-8 text）；读不到 ⇒ 404 并说明。

### 2.3 `GET /api/executors`
返回 `{executors: [...], errors: [...]}`，每个执行器：
`{id, name, kind, model, model_source, profile, status, last_seen, note}`。

| id | name | model 来源 | 禁止 |
|---|---|---|---|
| `dsh-session` | DSH 会话（脑） | `~/.dsh/profiles/desktop/cordis.patch.yml` 里能解析到就填，解析不到写 `"由 harness 默认（patch 未指定）"` | 不许猜具体模型名 |
| `claude-hand` | Claude Code 手 | 读 `G:\CodexData\claude-profiles\allow-*.json` 的 `env.ANTHROPIC_MODEL` / `ANTHROPIC_BASE_URL` 主机名 | **绝不返回 token/key/secret 字段**；只取 model 与 base_url 的 host |
| `feishu-worker` | 飞书 worker | 读 `~/.dsh/profiles/headless` 配置；解析不到写 `"由 headless profile 决定"` | 同上 |

- `status`：`running`/`stopped`（进程探测复用现有 `probe_processes` 逻辑，**不新增 PowerShell 调用**）；
- `last_seen`：从对应日志（gateway/loop.log/daily-report.log）取最近一行时间戳，取不到写 `null`；
- 整体 30s 缓存（复用 T17a 的缓存思路或简单 dict 时间戳），避免页面轮询打爆。

### 2.4 `GET /api/schedules`
只读列出调度：DSH 内置（`~/.dsh/storages/schedule.json` 若有）+ cron 任务（`~/.dsh/data/cron/tasks.json` 的 `tasks`），字段：`{id, source, title, expression, timezone, status, last_run_at, next_run_at}`（没有的字段写 null）。读不到 ⇒ 空列表 + `errors`，不许编。

## 3. 前端（`index.html` 重做，零新依赖）

- 四个页签：**驾驶舱 / 产物中心 / 执行器 / 调度**；默认驾驶舱；
- **浅色**主题（老大偏好浅色长坐面板，别用深色）：米白底 `#f7f8fa`、白卡片、细边框、一个强调色（靛蓝 `#3b5bdb` 系）；
- 字体：标题用衬线（`"Source Han Serif SC","Songti SC",serif`），正文 `"PingFang SC","Microsoft YaHei",sans-serif`；正文 16–17px，标题 ≥28px，辅助文字 ≥13.5px——**别再把字做小**；
- 驾驶舱：状态条（M1/网关/日报/简报调度/待审批数）+ 今日运行卡片 + 异常区（失败/审计坏/数据源不可用要**明说**）；
- 产物中心：kind 筛选（全部/日报/简报/报告/回执）+ 列表（日期、标题、大小、mtime）+ 右侧 Markdown 预览（`content` API；用 `<pre>` 等宽渲染即可，不需要 markdown 解析库）；
- 执行器：三张卡（名称、模型、来源、状态、last_seen、note）；**只读**，无按钮；
- 调度：表格（来源/名称/表达式/时区/状态/上次/下次）；
- 空数据/不可用：显示具体原因文案，不用空白框；页面每 15s 刷新当前页签数据；
- 响应式：≥1200px 三栏；<900px 单栏堆叠。

## 4. 判据（贴真实输出）

1. `pytest tests -q` 全绿（基线 856+4skip 不许红）；新增测试 ≥15 条，覆盖：artifacts 各 kind、content 白名单/逃逸/超限、executors **无 secret 泄漏断言**、schedules 解析、不可读来源不 500。
2. 起服务后真机 curl：
   - `GET /api/artifacts` ⇒ 至少 daily/brief/report/handoff 四类有数据（贴条数与第一条）；
   - `GET /api/artifacts/content?path=<日报 md>` ⇒ 200 且内容前 80 字；
   - `GET /api/executors` ⇒ 3 个执行器、`claude-hand.model` 必须含 `claude-`、**响应全文 grep 不到 token/key/secret**（贴 grep 结果）；
   - `GET /api/schedules` ⇒ 条数 ≥1（cron 有 61 条）。
3. 页面：浏览器（或 curl 页面）加载无 JS 报错；四页签切换正常；产物预览能打开文件。
4. 端口仍 `127.0.0.1:18086`；无写接口。

## 5. 纪律

只读；不改 M1/vendor/契约；不 commit/push/改 TASK 状态；不打印任何凭据；完成后写 RESULT-053.md（贴上述 curl 输出、测试名、页面截图路径或文字描述）。
