# TASK-042（V2；T16a）· 本地控制台 MVP（浏览器版，零安装）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-07 04:45 脑验收：24 测试；真浏览器截图确认；修复单线程饿死真 bug；R2 词名误伤已改） |
| _Boundary:_ | 新建：`v2\console\__init__.py`、`v2\console\server.py`、`v2\console\index.html`、`scripts\console.py`、`tests\unit\test_console_server.py`、`.handoff\outbox\RESULT-042.md` |
| _Depends:_ | `M1Client.list_runs`（TASK-041，已就绪，接口未落地时返回 None）；M1 `GET /runs/{id}`、`/audit`（已有） |
| 依据 | 老板要"偶尔打开看全局"的控制台；**本机没有 Rust/cargo（Tauri 需另装工具链）**，先用零安装的浏览器版 MVP，Tauri 作为后续可选壳 |

## 1. 目标
一条命令起本地控制台（`python scripts\console.py`），浏览器打开就能看：**run 列表 → 详情 → 审计链校验**，全离线、不引入任何第三方前端依赖。

## 2. 要交付什么

### 2.1 `v2\console\server.py`（stdlib `http.server`，无 Flask）
路由（全部 JSON，除 `/` 与静态资源）：
- `GET /` ⇒ 返回 `v2\console\index.html`（单文件，内联 CSS/JS，**不许引用 CDN**）；
- `GET /api/health` ⇒ `{m1: {...healthz 摘要}, gateway: {running: bool}, daily: {running: bool}}`（进程探测用 `psutil` 不可用则用 `subprocess` 查 tasklist，失败就给 null，**不假装 true**）；
- `GET /api/runs?limit=50` ⇒ 优先 `M1Client.list_runs`；返回 None（404/405）⇒ **退回** `var/feishu-chain.jsonl` 派生的列表（字段：run_id/ts/status=未知），并在响应里带 `"source":"chain_log"`；两者都失败 ⇒ 503 + JSON 错误；
- `GET /api/runs/{id}` ⇒ 透传 M1 快照；404 ⇒ 404 JSON；
- `GET /api/runs/{id}/audit` ⇒ 透传审计 + `verify`；
- `GET /api/runs/{id}/audit/verify` ⇒ 调 M1 verify，返回 `{ok, entries, reason}`；
- 只监听 `127.0.0.1`；默认端口 **18086**（严禁 18080/18085）；`--port` 可改。

### 2.2 `v2\console\index.html`
- 深色、无框架：左侧 run 列表（id 短写/状态徽标/时间/tokens），右侧详情（状态、termination、budget、审计条目表、`校验审计链` 按钮 → 显示 ok/reason）；
- 页面顶部显示三条常驻健康（M1/网关/日报）与数据来源（`m1`/`chain_log`）；
- 刷新按钮 + 10 秒自动刷新（可关）；
- **不显示任何凭据**（页面只打 M1 地址与数据源）。

### 2.3 `scripts\console.py`
- `python scripts\console.py [--port 18086] [--no-open]`：起服务、打印 URL、默认 `webbrowser.open`。

### 2.4 测试（≥8 条）
1. `/` 返回 200 且含 `<title>`；
2. `/api/runs` 在 M1 不可用（fake client 返回 None）⇒ 200 + `source="chain_log"`；
3. `/api/runs` 两次都失败 ⇒ 503 + `{"error":...}`；
4. `/api/runs/{id}` 透传/404；
5. `/api/runs/{id}/audit/verify` 返回 ok 字段；
6. 只绑定 127.0.0.1（断言 handler 地址）；
7. 端口不得为 18080/18085（参数校验直接拒绝）；
8. 响应不包含凭据（扫描 `app_secret`/`Bearer` 等）。

## 3. 判据
1. `pytest tests -q` ⇒ 只允许既有契约漂移红（T13-3 修）外全绿。
2. 起服务后 `curl http://127.0.0.1:18086/api/runs` 返回 JSON（贴输出）。
3. 浏览器打开截图或 HTML 片段（脑侧做）。
4. 契约零改动。

## 4. 纪律
不引 CDN/第三方 UI 库；不把凭据写进 HTML/日志；不 commit/push/改 TASK 状态；完成后写 RESULT-042.md，贴路由与 curl 输出、测试结果、"如何在真机打开"一句话。
