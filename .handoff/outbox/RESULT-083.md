# RESULT-083　内部只读 GET 默认 token 认证（Console/FDE UI 适配；Portal 客户面不受影响）

- 对应任务：`.handoff/inbox/TASK-083.md`
- 执行（手）：Claude Code
- 日期：2026-12-16
- 状态：待大脑验收（未 commit、未 push、未改 TASK 状态）

## 1. 探针与基线（开工时）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall
?? .handoff/inbox/TASK-083.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ git rev-parse --short HEAD
77bac54
```

- HEAD = `77bac54`；工作区无已跟踪改动。
- 既有未跟踪 `fde-portal/review-receipts/`、`fde-ui/review-receipts/`：未读、未改、未提交。

## 2. 改动文件

| 文件 | 性质 | 要点 |
|---|---|---|
| `v2/console/server.py` | 改 | `ConsoleApp.require_read_auth: bool = False`；`do_GET` 在 `_serve_api` 前闸；`_check_read_token()` 401 `unauthorized` + `read.denied` 流水；docstring 更新 |
| `v2/console/console.js` | 改 | `getJSON(path, retried)` 带 `X-Console-Token`、401 走 `requestToken()` 只重试一次；`requestToken()` 共享 `tokenRetryPromise`；token-save/token-cancel 清空共享 Promise 与 resolver |
| `scripts/console.py` | 改 | `ConsoleApp(..., require_read_auth=not portal_only)`；默认模式启动输出增加提示（不打印 token）；docstring 更新 |
| `fde-ui/src/api.ts` | 改 | 读 localStorage `bandi.console.token` 带 `X-Console-Token`；401 → `window.prompt` 一次 → 存同 key 重试一次 → 仍 401 抛 `401 Unauthorized`；签名不变 |
| `tests/unit/test_console_read_auth.py` | 新增 | 读认证/静态壳/Portal 面/portal-only 404 优先/兼容/写闸/前端源码守护 |
| `tests/unit/test_portal_only.py` | 改 | CLI main 记录断言：默认 `require_read_auth=True`，portal-only `False`（原有断言未放宽） |
| `.handoff/outbox/RESULT-083.md` | 新增 | 本回执 |

`fde-ui/dist/**` 为允许的构建产物（`.gitignore` 已忽略，`git check-ignore` 确认 `fde-ui/.gitignore:2:dist/`）。

### 关键 diff 1：`v2/console/server.py` GET 闸位置 / 静态壳例外

```python
@dataclass
class ConsoleApp:
    ...
    #: TASK-083：内部只读 GET `/api/*` 是否要求 `X-Console-Token`
    #: （默认 False 保持直接构造 ConsoleApp 的测试/嵌入兼容；生产 CLI 默认模式显式打开）。
    require_read_auth: bool = False
```

```python
    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        parts = [part for part in parsed.path.split("/") if part != ""]
        try:
            if portal_http_mod.is_portal_api(parsed.path):      # Portal API 先分流（不走内部闸）
                portal_http_mod.handle_get(self); return
            if portal_http_mod.is_portal_static(parsed.path):   # /portal/* 静态（不走内部闸）
                portal_http_mod.serve_static(self, parsed.path); return
            if getattr(self.server, "portal_only", False):      # portal-only 仍先 404
                self._send_coded_error(404, "not_found", "没有这个路由"); return
            if parsed.path in ("/fde", "/fde/") ...: _serve_fde_ui()  # 静态壳/资源（/、/console.js、/fde/*）在闸前返回
            ...
            if parts[:1] == ["api"]:
                # TASK-083：内部只读 GET 闸（Portal 已分流；静态壳/资源在更前面已返回；
                # portal-only 已在上面 404 ⇒ 这里只保护内部 /api/*）。
                if (self.app.require_read_auth and parsed.path.startswith("/api/")
                        and not self._check_read_token(parsed.path)):
                    return
                self._serve_api(parts[1:], urllib.parse.parse_qs(parsed.query))
                return
```

```python
    def _check_read_token(self, path: str) -> bool:
        token = self.app.get_token()
        if auth_mod.require_token(self.headers, token):
            return True
        self.app.get_write_log().append(
            "read.denied",
            actor="anonymous",
            target={"method": "GET", "path": path},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="token 缺失或不对",
        )
        self._send_coded_error(401, "unauthorized", "缺少或错误的 X-Console-Token。")
        return False
```

- 顺序保证：Portal API/静态 → portal-only 404 → `/fde`、`/`、`/console.js` 等静态壳 → 仅内部 `/api/*` 在 `require_read_auth=True` 时过闸 → `_serve_api`（拦截时不调用，不读取内部数据）。
- Portal API 的 401 仍为 `unauthenticated`（由 `portal_http_mod` 产生，未被内部闸替代）。
- 写接口 `_check_write_token` 未改（`write.denied` 行为保持）。

### 关键 diff 2：`v2/console/console.js` JS 401 流程

```js
async function getJSON(path, retried) {
  const headers = { "Accept": "application/json" };
  if (consoleToken) { headers["X-Console-Token"] = consoleToken; }
  const resp = await fetch(path, { headers: headers });
  let payload = null;
  try { payload = await resp.json(); } catch (err) { payload = null; }
  const res = { status: resp.status, ok: resp.ok, payload: payload };
  if (resp.status !== 401) { return res; }
  if (retried) { return res; }         // 已重试过一次还 401 ⇒ 原样返回（不许死循环）
  const gave = await requestToken();
  if (!gave) { return res; }           // 老大取消了 ⇒ 如实把 401 带回去
  return getJSON(path, true);          // 带 token 重试一次
}
```

```js
let tokenRetryPromise = null;
function requestToken() {
  if (tokenRetryPromise) { return tokenRetryPromise; }   // 并发 401 共享一个框
  tokenRetryPromise = new Promise(function (resolve) { ... });
  return tokenRetryPromise;
}
// token-save / token-cancel: tokenRetryResolve = null; tokenRetryPromise = null; 再 resolve(true/false)
```

- `postJSON` 未改（仍复用 `requestToken`，现在与 `getJSON` 共享同一进行中 Promise）。
- token 仍只存 localStorage `bandi.console.token`，未新增打印。

### 关键 diff 3：`scripts/console.py` CLI 默认值

```python
app = console_server.ConsoleApp(
    m1_base_url=m1_base_url,
    approval_worker=approval_worker,
    # TASK-083：默认内部模式要求内部读 token；portal-only 客户面不启用内部读闸。
    require_read_auth=not portal_only,
)
```

默认模式启动输出新增一行：`内部读接口已要求写 token（浏览器首次会提示输入）。`（不打印 token）。`--no-open`、端口/回环校验、实例锁、portal-only 锁/watcher 分流均未改。

### 关键 diff 4：`fde-ui/src/api.ts` 401 流程

```ts
const CONSOLE_TOKEN_KEY = 'bandi.console.token'
async function requestJson<T>(path: string, retried: boolean): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = storedConsoleToken()
  if (token) { headers['X-Console-Token'] = token }
  const response = await fetch(path, { headers })
  if (response.status === 401) {
    if (!retried) {
      const entered = window.prompt('请输入内部操作 token（与本地控制台共用）')
      const value = entered === null ? '' : entered.trim()
      if (value) { storeConsoleToken(value); return requestJson<T>(path, true) }
    }
    throw new Error('401 Unauthorized')
  }
  if (!response.ok) { throw new Error(`${response.status} ${response.statusText}`) }
  return (await response.json()) as T
}
```

`listEngagements` / `getEngagement` 签名不变；未改 App 布局/视觉；未动 `fde-portal`。

## 3. 验收判据真实输出

### 判据 1（新读认证 + portal-only 测试）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_read_auth.py tests/unit/test_portal_only.py -q -p no:cacheprovider
.............................................................            [100%]
61 passed in 28.61s
```

### 判据 2（Console + Portal 回归）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_server.py tests/unit/test_console_auth.py tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py -q -p no:cacheprovider
........................................................................ [ 26%]
........................................................................ [ 52%]
........................................................................ [ 78%]
............................................................             [100%]
276 passed in 143.45s (0:02:23)
```

### 判据 3（FDE UI 构建）

```
$ cd fde-ui && npm run build
> bandi-fde-workspace@0.1.0 build
> tsc --noEmit && vite build

vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.47 kB │ gzip:  0.31 kB
dist/assets/index-DL61dtr4.css   22.17 kB │ gzip:  5.42 kB
dist/assets/index-I1nKxdMc.js   241.50 kB │ gzip: 75.56 kB
✓ built in 904ms
```

### 判据 4（边界与卫生）

```
$ git status --porcelain -uall
 M fde-ui/src/api.ts
 M scripts/console.py
 M tests/unit/test_portal_only.py
 M v2/console/console.js
 M v2/console/server.py
?? .handoff/inbox/TASK-083.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_console_read_auth.py
```

（写本回执后新增 `?? .handoff/outbox/RESULT-083.md`，属 Boundary。）仅 Boundary 文件 + 既有未跟踪 receipts + 本单任务卡。

## 4. 新测试与「修复前会红」理由

| 断言 | 若未实现/被改坏如何变红 |
|---|---|
| `test_internal_get_requires_token`（8 条路径 × 无/错 token） | 未加 GET 闸 ⇒ 200/非 `unauthorized` ⇒ 红；`require_read_auth=False` 默认仍会被 `read_auth` 夹具显式 True 抓到 |
| `test_internal_get_with_valid_token_returns_data` | 闸写成永远 401 或漏放正确 token ⇒ 非 200 / 无 seeded `e1` ⇒ 红 |
| `test_read_denied_audit_entry_has_no_token_value` | 不写 `read.denied`、动作名/actor/result/target 不符、或把错 token 落进流水/响应 ⇒ 红 |
| `test_static_shell_not_401_without_header` | 把闸放在静态壳前 ⇒ `/`、`/console.js`、`/fde/` 401 ⇒ 红 |
| `test_portal_surface_not_hit_by_internal_read_auth` | 错误地让 Portal API/静态过内部闸 ⇒ redeem/engagement/`/portal/` 401 或错误码变 `unauthorized` ⇒ 红 |
| `test_portal_only_404_precedes_read_auth` | 先读闸后 portal-only 404 ⇒ 无/带 token 均变 401 ⇒ 红 |
| `test_default_require_read_auth_false_is_compatible` | 默认改成 True ⇒ 旧调用 GET 401 ⇒ 红（对应 §2-14 兼容） |
| `test_write_auth_semantics_unchanged` | 写闸被读闸顺手改坏（如 `write.denied` 消失或写 401 不被拦） ⇒ 红 |
| 前端源码守护（`console.js` / `scripts/console.py` / `fde-ui/src/api.ts`） | 去掉 header、去掉 401 重试一次、去掉 `tokenRetryPromise` 共享/保存取消清空、CLI 默认值写反、api.ts 不读 `bandi.console.token` / 不 prompt ⇒ 红 |

（未单独跑"回退源码再跑红"的反向验证；以上为逐条失败路径的推演，源码守护断言为静态精确匹配。）

## 5. 遗留项 / 申报

- 工具副产品：`__pycache__/`、`fde-ui/dist/**` 构建产物（已被 `.gitignore` 忽略）属豁免；未产生仓外临时文件（回执外无新文件）。
- 未写任何 raw token / OTP / key / 回执；测试中 token 只放请求头，断言消息只比状态码/错误码。
- 未 commit / push；未改 settings.json；未读/改任何 review-receipts；未联网装包；未调其它 agent。
- 契约外的观察（未改）：`console.js` 的 `startLiveStream()` 用原生 `EventSource("/api/events")`，浏览器原生 EventSource 不能带自定义头；`require_read_auth=True` 时 SSE 连接会被 401。JS 侧已有 `onerror` 自动 10s 重连 + 15s 轮询保底，但 SSE 实时推送会失效。任务卡 §B 只要求改 `getJSON`/`requestToken`，未要求改 EventSource，故未动 —— 建议下一步由大脑拍板是否加 token 查询参数或改用 fetch 流。
- 直接构造 `ConsoleApp` 的旧测试/嵌入默认 `require_read_auth=False` 全绿（判据 2 已证）。

## 6. 下次第一件事

等大脑验收本单；若验收通过，可评估 SSE `/api/events` 在 `require_read_auth=True` 下的实时推送适配（当前退化为 15s 轮询）。
