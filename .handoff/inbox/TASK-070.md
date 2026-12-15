# TASK-070　Client Portal portal-only 监听（收敛客户暴露面，P0/P1）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：portal-only 42 passed；Portal+Console 260 passed；CLI --help 含参数） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`scripts/console.py`、`tests/unit/test_portal_only.py`（新增）、`.handoff/outbox/RESULT-070.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、本仓 `.venv/Scripts/python.exe -m pytest`、读/运行 `scripts/console.py --help`；**允许**用 `.venv/Scripts/python.exe` 运行一次性内联脚本对 Boundary 内已存在文件（尤其 `v2/console/server.py`）做“每处唯一命中”的精确片段替换，替换后核对 diff 且不落临时文件（沿用 TASK-069 已验收做法）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-069 已验收（`137daf5`） |
| **_Commit:_**（对应提交） | b31a30e |

## 1. 目标

在不破坏内部本地控制台的前提下，提供明确的 **portal-only 监听/入口**：只暴露 `/portal`（含 `/portal/...`）与 `/api/portal/*`，其余路径（包括内部 GET `/api/fde/*`、`/api/runs*`、`/api/artifacts*`、`/`、`/fde/` 与内部写接口）在 portal-only 服务器上一律返回 404，即使请求带正确内部 token 也 404。这是客户反向代理唯一应指向的监听。不得假装默认内部端口已经全鉴权（本单不改默认内部 GET 行为）。

## 1.5 基线（开工第一件事，贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

基线 HEAD `137daf5`；未跟踪 `fde-portal/review-receipts/receipts.jsonl` 为既有文件，**不读、不改、不提交**。基线 FDE+Portal 测试 286 passed。

## 2. 范围与契约

只改 Boundary 文件。不要改 HTTP API / Portal 内核 / 前端逻辑。

### A. `v2/console/server.py`

1. `ConsoleHTTPServer` 增加实例属性 `portal_only: bool`（默认 `False`）。
2. `make_server(app, *, host=..., port=..., portal_only: bool = False)` 接受关键字参数并传给 server；默认 `False`，既有调用行为完全不变。仍只允许回环 host、原端口校验不变。
3. `ConsoleHandler.do_GET`：
   - 保持现有优先顺序：`/api/portal/*` → `portal_http_mod.handle_get`；`/portal` 或 `/portal/...` → `portal_http_mod.serve_static`；
   - 若 `self.server.portal_only` 为 True：其它任何路径直接返回 **404** JSON `{"error":{"code":"not_found","message":"没有这个路由"}}`（`_send_coded_error(404, "not_found", ...)`），**不**继续提供 `/`、`/fde/`、静态 console 资源、`/api/health`、`/api/runs`、`/api/artifacts/*`、`/api/fde/*`、`/api/tasks*` 等任何内部 GET。
4. `ConsoleHandler._handle_write`：
   - 保持 `/api/portal/*` 先走 `portal_http_mod.handle_write`；
   - 若 `portal_only` 为 True，非 portal API 的写请求（无论 method、有无 `X-Console-Token`）一律 **404** 且不得进入内部 token 校验/路由/写流水。为避免未读 body 污染 keep-alive，先 `self.close_connection = True` 再回 404（可在响应前/后设置；不得读取 body）。
5. HEAD/OPTIONS 等未实现方法不得在 portal-only 下返回内部内容；如被 BaseHTTPRequestHandler 默认处理只要不泄内部数据/不执行内部动作即可。不要改内部默认模式的鉴权语义。
6. 关连接行为只需 `close_connection = True`；不要求 `_send_coded_error` 增加 `Connection: close` 响应头。测试若要验证连接关闭，请用原始 socket/读取 EOF 等方式，不把「必须带该响应头」写成契约。

### B. `scripts/console.py`

1. `build_parser()` 增加 `--portal-only`（`action="store_true"`，帮助文案说明只暴露 `/portal/` 与 `/api/portal/*`，默认仍是内部控制台）。
2. `main()`：
   - `make_server(..., portal_only=args.portal_only)`；
   - portal-only 时使用**独立实例锁文件**（如 `console/portal.lock`），不得与内部控制台的 `console/console.lock` 互斥，方便两监听同 data_dir 共存；默认模式锁路径不变；
   - portal-only 时不要启动内部审批 worker、不要启动 Orca watcher（它在 portal-only 上打内部 API 会失败/添噪）；默认模式保持原行为不变；
   - 启动输出/自动打开的 URL：portal-only 用 `http://<host>:<port>/portal/`，并明确打印“仅暴露 /portal/ 与 /api/portal/*”；默认模式仍打开 `/`；`--no-open` 语义保持。
   - 保留既有默认模式退出提示原文“控制台停了。”与文件尾换行；不要顺手改无关文案。既有 `logging` 未导入问题不属于本单，不修，仅在回执建议项中记录。
3. 仍只绑回环地址，不新增对外网绑定。

### C. 新测试 `tests/unit/test_portal_only.py`

必须有下列实质断言（可直接复用 `test_portal_http.py` 的 `call/Client/_login` 思路，但文件独立）：
1. **默认模式回归**：`make_server(...)` 不传 `portal_only` 时 `server.portal_only is False`，`GET /api/fde/engagements`（或 `/api/health`）仍返回 200；证明不是把默认内部服务器一起关掉。
2. **portal-only 阻断内部 GET**：`portal_only=True` 服务器下，对 `/`、`/index.html`、`/fde/`、`/api/health`、`/api/runs`、`/api/tasks`、`/api/fde/engagements`、`/api/fde/engagements/e1`、`/api/artifacts`、`/api/artifacts/content?path=x`、`/api/agents`、`/api/audit` 等逐个 GET → 404 `not_found`，响应体**不含**测试种入的内部标记（如内部 evidence 的 SECRET 文案）；不能返回 console HTML。
3. **portal-only 阻断内部写，即使带正确内部 token**：用 `app.get_token()` 取真实内部 token（不回显进断言失败消息），POST `/api/tasks`、`/api/auth/check`、`/api/dispatch` 等 → 404 `not_found`；断言没有创建 task / 没有进入内部写流水。
4. **portal-only 仍能服务工作面**：用临时 `PORTAL_DIST`（monkeypatch `http_api.PORTAL_DIST`）放 index.html：`GET /portal/` 200 返回 index；签发邀请 → POST `/api/portal/auth/redeem` 200；用会话 Cookie `GET /api/portal/engagement` 200；带 CSRF POST `/api/portal/change-requests` 201（证明 portal API 未被误杀）。
5. **CLI 契约**：`build_parser().parse_args(["--portal-only"]).portal_only is True`，默认 args 为 False；如 `scripts.console` 不好 import，可用 `importlib.util.spec_from_file_location` 或断言源码 + `--help`，但必须有测试证据。

## 3. 验收判据（PowerShell 单条可复制）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 portal-only 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿且含 5 类断言 |
| 2 | Portal + Console 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_approvals.py tests/unit/test_console_server.py tests/unit/test_console_auth.py -q -p no:cacheprovider` | 全绿 |
| 3 | CLI 参数可见 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\console.py --help` | 输出含 `--portal-only`，exit 0 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 4 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不改 Boundary 外业务文件；不 commit/push；不联网；不调其它 agent。
- 不读取/改/提交 `fde-portal/review-receipts/receipts.jsonl`；不把任何内部 token/raw OTP/key 写进测试输出、回执或文件。
- 不给默认内部 GET 加全局鉴权（会破坏现有 console/tests；本单只交付 portal-only 入口；内部 GET 认证另论，不在本单声称已解决）。
- 不做客户发布白名单（下一单）、不动前端/Portal HTTP。
- 本机 Edit 权限受限时按 CLAUDE.md 用 Write 整文件重写，禁自创权限。

## 5. 回滚

回退 Boundary 四文件（新测试文件删除）；不影响数据与既有内部 console。

## 6. 回执要求

写 `.handoff/outbox/RESULT-070.md`：探针/基线原文、改动文件与关键 diff、§3 三条命令真实完整输出、5 类新测试与修复前会红的理由（可附临时回退反向验证输出）、遗留项（内部 GET 仍未鉴权、白名单下一单等）、下次第一件事。不得写 raw token；断言失败输出也不要包含 token 值。
