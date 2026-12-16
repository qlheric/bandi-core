# TASK-083　内部只读 GET 默认 token 认证（Console/ FDE UI 适配；Portal 客户面不受影响）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：读认证+portal-only 61 passed；Console+Portal 276 passed；fde-ui 构建成功） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`v2/console/console.js`、`scripts/console.py`、`fde-ui/src/api.ts`、`tests/unit/test_console_read_auth.py`（新增）、`tests/unit/test_portal_only.py`、`.handoff/outbox/RESULT-083.md`；另允许忽略的 `fde-ui/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `77bac54`；TASK-070 portal-only 已验收 |
| **_Commit:_**（对应提交） | e53b0cc |

## 1. 目标

把内部读接口从“只靠回环/网关自律”提升为**生产 Console 默认要求内部写 token**（同一个 `X-Console-Token`，不新造凭据）：除 Portal 客户命名空间与静态壳/资源外，所有内部 GET `/api/*` 无正确 token 返回 401 `unauthorized`。Console JS 与 FDE Workspace 前端自动带已存 token，遇到 401 弹一次共享 token 输入并重试；portal-only 监听与 `/api/portal/*` 客户面完全不走内部 token 闸。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `77bac54`；既有未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改变 Portal 客户认证/审批/发布；不改 M1 契约/CLI 其它命令。

### A. `v2/console/server.py`

1. `ConsoleApp` 新增 dataclass 字段 `require_read_auth: bool = False`（默认 False 保持现有直接构造 ConsoleApp 的测试/嵌入兼容；生产 CLI 显式打开，见 C）。
2. `ConsoleHandler.do_GET`：在 Portal 分流（`handle_get`/`serve_static`）之后、在提供任何内部 `/api/*` 数据之前（`_serve_api` 前）检查：
   - 仅当 `self.app.require_read_auth` 为 True 且 `parsed.path` 以 `/api/` 开头（`/api/portal` 已在前面分流）→ `auth_mod.require_token(self.headers, self.app.get_token())`；
   - 缺/错 token → **401** `{"error":{"code":"unauthorized","message":"缺少或错误的 X-Console-Token。"}}`；记一条写流水 `read.denied`（actor anonymous，target method GET/path，result denied，error 仅说明 token 缺失/不对，**不写 token 原值**）；不得调用 `_serve_api`/不得读取/返回内部数据。
   - `/`、`/console.js`、`/fde/`、`/fde/assets/*` 等静态壳/资源不要求 header（浏览器导航无法带自定义头；静态壳本身不含数据）；`/portal/*` 与 Portal API 不走此闸。
   - 其它内部 GET（`/api/health`、`/api/runs*`、`/api/tasks*`、`/api/fde/*`、`/api/artifacts*`、`/api/agents`、`/api/audit` 等）全部受保护；`require_read_auth=False` 时行为完全不变。
3. 既有的 `/api/portal/*` 401 错误码 `unauthenticated` 保持（不要被内部 `unauthorized` 替代）；portal-only 模式（TASK-070）仍先 404 内部路径。

### B. Console JS `v2/console/console.js`

4. `getJSON(path, retried)`：请求头带 `Accept: application/json`，若 `consoleToken` 非空则带 `X-Console-Token: consoleToken`；响应 401 且未重试过 → `await requestToken()`；用户确认保存后重试一次 `getJSON(path, true)`；取消/重试仍 401 则把 401 原样返回给调用方；其它状态原样返回。
5. `requestToken()` 改为共享进行中 Promise（多个并发 GET/POST 同时 401 只弹一个 token 框，保存后全部继续/重试）；token-save / token-cancel 时清空共享 Promise 与 resolver。不要改变 token 只存 localStorage 的既有口径，不打印 token。
6. `postJSON` 既有行为保持；它的 401 也复用同一个 `requestToken` 共享机制（避免并发写+读同时弹框覆盖 resolver）。若 `getJSON` 调用方在别文件模块（console-task/theater/board 通过注入 getJSON），它们自动受益，不需要改。

### C. `scripts/console.py`

7. 默认模式（非 portal-only）构造 `ConsoleApp(..., require_read_auth=True)`；`--portal-only` 模式 `require_read_auth=False`（客户面无内部读接口）并保留 TASK-070 portal-only 全部行为/锁/watcher 分流。
8. `scripts/console.py` 启动输出可提示“内部读接口已要求写 token（浏览器首次会提示输入）”，但不得打印 token 内容。`--no-open`、端口/回环校验、实例锁不变。

### D. `fde-ui/src/api.ts`

9. FDE Workspace 的内部分析 API 请求（`/api/fde/engagements*`，及静态资产之外的 `/api/*`）自动带上 `X-Console-Token`：从 localStorage 的现有 key **`bandi.console.token`** 读取（与 Console 共用，不新 key；不写日志）。
10. 遇到 401：若尚未重试，弹一次浏览器 `window.prompt` 让 FDE 操作员输入 token（说明文字不含错误/敏感信息）；输入非空则存 localStorage 同 key 并重试一次；取消/仍 401 则抛明确错误 `401 Unauthorized`。保留原有 `listEngagements/getEngagement` 签名；不要改 App 布局/视觉，不改 `fde-portal`。
11. 构建 `fde-ui` 成功；`fde-portal` 不受影响。

### E. 测试

12. 新 `tests/unit/test_console_read_auth.py`（真起 ConsoleApp 本地服务器，类似 test_portal_only 夹具）：
   - `require_read_auth=True`：GET `/api/fde/engagements`、`/api/health`、`/api/runs`、`/api/tasks`、`/api/artifacts` 无 token/错 token → 401 `unauthorized` 且响应不含内部数据；正确 token → 200（至少 `/api/fde/engagements` 返回 seeded item）；`/api/fde/engagements/{id}` 正确 token 200；
   - 静态壳 `GET /` / `GET /fde/`（可 seed 临时 dist/实际 dist 或用 `_serve_fde_ui` 可用即可）无需 header 不是 401（没有数据要求）；portal-only `portal_only=True` 仍对内部 GET 404（不因 read auth 变 401）；
   - Portal 客户面不被内部 token 闸误伤：无内部 token 下 `POST /api/portal/auth/redeem`、`GET /api/portal/session/engagement`（带会话 Cookie）、`GET /portal/`（临时 dist）正常；无会话仍 401 `unauthenticated` 非 `unauthorized`；
   - 默认 `ConsoleApp(require_read_auth=False)` 下 GET `/api/fde/engagements` 仍 200（兼容回归，旧测试不红）；错误 GET 产生 `read.denied` 写流水且不包含 token 值；`require_read_auth=True` 下 POST 写接口认证语义保持原有 token 闸。
   - 前端静态源码守护：`console.js::getJSON` 带 `X-Console-Token`、401 走 `requestToken` 并只重试一次、`requestToken` 并发共享；`scripts/console.py` 默认 `require_read_auth=True`/portal-only False；`fde-ui/src/api.ts` 读取 `bandi.console.token`、带 header、401 prompt 后重试一次。
13. 更新 `tests/unit/test_portal_only.py` 的 CLI main 记录断言（若需要）确认默认模式传 `require_read_auth=True`、portal-only 传 False；保留原 portal-only/锁/watcher/URL 断言不放宽。
14. 旧 `test_console_server.py` 等直接构造 ConsoleApp 默认 False 应全绿；若发现实际依赖，保持默认兼容并说明。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新读认证 + portal-only 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_read_auth.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 2 | Console + Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_server.py tests/unit/test_console_auth.py tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py -q -p no:cacheprovider` | 全绿 |
| 3 | FDE UI 构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build` | exit 0 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不把 Portal 客户面/portal-only 绑定到内部 token；不改变 portal-only 404 优先；不把 `/portal/*`、`/api/portal/*` 走内部 attest；不给静态壳加无法实现的 header 要求。
- 不把 token 写 URL/日志/控制台输出/回执/测试失败输出；不改 token 生成/存储 key 语义（localStorage `bandi.console.token` 既有）。
- 不修改旧业务/审批/审计/数据分级逻辑；不删弱旧测试；不改 `fde-portal`。

## 5. 回滚

回退 Boundary 文件到 `77bac54` 并删新测试/回执；无数据迁移。

## 6. 回执要求

写 `.handoff/outbox/RESULT-083.md`：探针/基线、改动文件+关键 diff（GET 闸位置/静态壳例外/JS+TS 401 流程/CLI 默认值）、§3 三条命令真实完整输出、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
