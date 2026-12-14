# RESULT-068　对应 TASK-068

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-15 |
| 结论 | **代码与测试完成**；判据 5 有一项**需要拍板**（根 `.gitignore` 白名单不含 `fde-portal/**`，源码当前进不了 git，详见 §5） |

## 0. 开工探针

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git log --oneline -3
G:/Agentwork_v2
Python 3.14.7
d4518b6 docs(handoff): 验收 TASK-067
03b372c feat(portal): TASK-067 API 路由、独立会话与 CSRF 接线
02751a3 docs(handoff): 验收 TASK-066
```

## 1. 改了哪些文件（全部新增，未改任何已有文件）

| 文件 | 内容 | 行数 |
|---|---|---|
| `fde-portal/package.json` | react/react-dom 19 + vite 7 + TS 5.9（版本与 fde-ui 一致，走本机缓存） | 22 |
| `fde-portal/index.html` | 入口；`referrer=no-referrer`；无外链 | 14 |
| `fde-portal/tsconfig.json` | strict + noUnused*（同 fde-ui）+ `vite/client` 类型 | 21 |
| `fde-portal/vite.config.ts` | `base: '/portal/'`；`/api` 代理到 `VITE_API_TARGET` ‖ `http://127.0.0.1:18086` | 22 |
| `fde-portal/src/main.tsx` | 挂载 | 10 |
| `fde-portal/src/App.tsx` | 启动/认证流 + 外壳 + 四页 | 918 |
| `fde-portal/src/styles.css` | 枪灰金属/青色数据光/等宽仪表，响应式 960px 断点 | 435 |
| `fde-portal/src/types.ts` | 与 `http_api.engagement_view()/session_view()` 一一对应的类型 | 176 |
| `fde-portal/src/api.ts` | 只走 `/api/portal`；CSRF 存 sessionStorage；统一 `error.code/message` | 199 |
| `fde-portal/README.md` | 四页、认证流、构建/开发命令、已知限制 | 51 |
| `fde-portal/.gitignore` | `node_modules/` `dist/` `*.log` | 3 |
| `tests/unit/test_portal_static.py` | 20 个用例：静态入口 + 越界 + 源码扫描 | 227 |
| `.handoff/outbox/RESULT-068.md` | 本回执 | — |

**工具副产品申报（豁免清单）**：
- `fde-portal/node_modules/`（npm install 产物，被 `fde-portal/.gitignore` 排除）
- `fde-portal/dist/`（npm run build 产物，被 `fde-portal/.gitignore` 排除）
- `fde-portal/package-lock.json`（npm install 自动生成，**不在 Boundary**；我未删，当前被根 `.gitignore` 的 `*` 排除；是否入库见 §5）
- `tests/unit/__pycache__/test_portal_static*.pyc`、`.pytest_cache/`（pytest 产物）

## 2. 关键 diff 摘要

**认证（App.tsx）**——token 先从地址栏抹掉再兑换；模块级标记防 StrictMode 二次兑换（一次性 token）：
```ts
function takeInviteToken(): string {
  const url = new URL(window.location.href)
  const token = url.searchParams.get('token') || ''
  if (url.searchParams.has('token')) {
    url.searchParams.delete('token')
    window.history.replaceState(null, '', url.pathname + (query ? `?${query}` : '') + url.hash)
  }
  return token
}
// 有 token → api.redeem(token)；否则 api.getSession()；非网络错误一律显示：
const DENIED_MESSAGE = '邀请链接无效/已过期，请联系 FDE 重发'
```

**API（api.ts）**——CSRF 只进 sessionStorage；写请求带头；错误读 `error.code/message`：
```ts
const API_BASE = '/api/portal'
const CSRF_KEY = 'portal_csrf'
...
if (method !== 'GET' && opts.csrf !== false) { const token = getCsrf(); if (token) headers['X-Portal-CSRF'] = token }
res = await fetch(API_BASE + path, { method, headers, credentials: 'same-origin', cache: 'no-store', body })
...
export async function redeem(token) { const res = await request('POST', '/auth/redeem', { token }, { csrf: false }); setCsrf(res.csrf_token); return res }
export function decideChangeRequest(crId, decision, approvalRole, comment) // approval_role 由调用方传 session.approval_role
export async function uploadFile(file) // 前端先拦 >25MB；FileReader → base64 → {filename, content_type, content_base64}
```

**四页要点**：
- Overview：7 段阶段条（与 `v2/fde/models.py STAGES` 一致）、当前下一步（按 ARD/待批 AC/待批 CR/Go-Live 步骤推导）、4 个指标（AC 覆盖=有有效证据的 AC 数/AC 总数、有效证据数、待批 AC、进行中 CR）、Go-Live business→risk 两步、待办提示。
- Requirements：ARD 问题/范围/非目标/假设；AC 列表 + 状态（pending/approved/rejected/outdated）；Approver 有批准/驳回+备注，Reviewer 只读。
- Evidence：只渲染 API 的 `evidence[]` 的 kind/ref/ac_ids/sha 前 12 位/状态；`invalidated_by` 非空灰显+删除线；不渲染 evidence_id 之外的内部字段。
- Requests & Approvals：CR 卡片（状态/风险分档/影响评估/审批步骤）；Approver 对 `pending_approval` 且非本人提交的 CR 可决定；CR 提交表单（标题/描述/理由/期望日期/影响 AC 勾选）；上传区 + 上传记录（`failed`→“扫描失败 · 未放行”、`rejected` 如实红色展示，只有 `clean` 才给下载链接）；Go-Live 区（按钮恒禁用 + “OTP 通道未配置”，不调用 `/otp/go-live`，不会出现 503）；注明“不构成法律电子签名”。
- 空态/加载态/错误态均有；导航用 `location.hash`，无 router 依赖。

## 3. 我亲跑过的自测（真实输出）

### 3.1 依赖安装（判据 1）
```
$ cd /g/Agentwork_v2/fde-portal && npm install --no-audit --no-fund --prefer-offline 2>&1 | tail -15
added 69 packages in 6s
npm warn install-scripts 1 package has install scripts not yet covered by allowScripts:
npm warn install-scripts   esbuild@0.28.2 (postinstall: node install.js)
npm warn install-scripts
npm warn install-scripts Run `npm install-scripts ls` to review, or `npm install-scripts approve <pkg>` to allow.
```
> 注：我多加了 `--prefer-offline`（优先本机缓存，符合“不联网”）；esbuild postinstall 未执行，但其平台二进制 `@esbuild/win32-x64` 作为可选依赖已装，构建正常（见 3.2）。

### 3.2 构建（判据 1）
```
$ npm run build        # cwd = G:\Agentwork_v2\fde-portal

> bandi-client-portal@0.1.0 build
> tsc --noEmit && vite build

vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.53 kB │ gzip:  0.32 kB
dist/assets/index-Yx0Z7k3l.css   11.92 kB │ gzip:  3.28 kB
dist/assets/index-DSMFivlv.js   249.40 kB │ gzip: 78.25 kB
✓ built in 746ms
```
`dist/index.html` 中的资源路径（Read 工具读取原文）：
```
<script type="module" crossorigin src="/portal/assets/index-DSMFivlv.js"></script>
<link rel="stylesheet" crossorigin href="/portal/assets/index-Yx0Z7k3l.css">
```

### 3.3 静态测试（判据 2）
```
$ cd /g/Agentwork_v2 && .venv/Scripts/python.exe -m pytest tests/unit/test_portal_static.py -q
....................                                                     [100%]
20 passed in 0.13s
```
> 首跑曾 2 failed：源码扫描把 api.ts **注释**里的“不写 localStorage / 绝不触碰 X-Console-Token”当成使用。已改为扫描前去注释（外链 URL 仍扫原文含注释），重跑 20 passed（即上面输出）。

### 3.4 阴性对照（源码扫描会变红）
在内存中给 App.tsx 注入违规代码再调用测试函数（未改任何文件）：
```
$ .venv/Scripts/python.exe -c "<见下方说明>"
localStorage => 变红 OK: App.tsx 使用了 localStorage
console => 变红 OK: App.tsx 写 console
外链 => 变红 OK: App.tsx 含外链 URL
恢复原源码 => 绿
```
> 脚本内容：`import test_portal_static as t`，分别把 `t._sources` 替换为“原源码 + `localStorage.setItem('k', token)` / `console.log(token)` / `fetch('https://cdn.example.com/x.js')`”，调用 `t.test_frontend_has_no_external_urls_or_leaky_storage()` 捕获 AssertionError，最后还原再调用一次。
> 越界防护的“红”由参数化用例本身覆盖：9 条恶意路径（`..`、`.env`、反斜杠、`%5c`、盘符 `C:`）断言 404 且响应体不含诱饵内容；`test_only_reads_inside_dist` 用 spy 记录 `Path.read_bytes` 的实际路径，全部落在 dist 内。

### 3.5 旧测试回归（判据 3）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_console_server.py -q 2>&1 | tail -5
........................................................................ [ 43%]
........................................................................ [ 87%]
.....................                                                    [100%]
165 passed in 115.96s (0:01:55)
```
> 已用 `tail -5` 截断，只保留进度行与汇总行。

### 3.6 构建产物外链/存储扫描（判据 4）
Grep 工具（content 模式，`-o`），路径 `fde-portal/dist/assets/index-DSMFivlv.js`，正则
`https?://[A-Za-z0-9./_-]{0,40}|localStorage|console\.(log|info|debug)|/api/portal|portal_csrf|X-Portal-CSRF`，结果（去重汇总）：
```
https://react.dev/errors/                 ×2   ← React 运行时错误信息里的文档链接字符串，不加载任何资源
http://www.w3.org/2000/svg 等 XML 命名空间 ×17  ← React DOM 的命名空间常量，不发请求
/api/portal  portal_csrf  X-Portal-CSRF  各 1
localStorage / console.log|info|debug    0
```
CSS（`index-Yx0Z7k3l.css`）扫 `https?://|url\(|@import`：No matches。
> ⚠️ 坑：ripgrep 默认遵守 .gitignore，对 `dist/` 目录扫描会**静默返回 0**；必须直接指定文件路径。

### 3.7 边界（判据 5）
```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-068.md
?? fde-portal/.gitignore
?? tests/unit/test_portal_static.py

$ git check-ignore -v fde-portal/package.json fde-portal/src/App.tsx fde-portal/dist/index.html fde-portal/node_modules
.gitignore:6:*	fde-portal/package.json
.gitignore:6:*	fde-portal/src/App.tsx
fde-portal/.gitignore:2:dist/	fde-portal/dist/index.html
fde-portal/.gitignore:1:node_modules/	fde-portal/node_modules
```
（`.handoff/inbox/TASK-068.md` 为大脑放入的任务单，开工前就是未跟踪状态，非我所建。）

## 4. 逐条对照验收判据

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | 依赖与构建 | ✅ 通过 | §3.1、§3.2：`tsc --noEmit` 无错，dist/index.html + 2 个 assets 生成 |
| 2 | 静态测试 | ✅ 20 passed | §3.3；阴性对照 §3.4 |
| 3 | 旧测试回归 | ✅ 165 passed | §3.5 |
| 4 | 页面完整性 | ✅ 通过（待大脑人工复核） | 四页文案 + API 调用由 `test_frontend_four_pages_present` / `test_frontend_uses_portal_api_only` 断言；产物扫描见 §3.6；源码无 localStorage/console/外链 |
| 5 | 边界 | ⚠️ **需要拍板** | 未改任何 Boundary 外文件；但 `fde-portal/` 下除 `.gitignore` 外全部被根 `.gitignore:6 *` 排除，git 看不到（§3.7） |

## 5. 遗留 / 不确定 / 需要拍板

1. **【需要拍板】根 `.gitignore` 白名单缺 `fde-portal/**`。** 根 `.gitignore` 是“先全排除再白名单”，只有 `!fde-ui/**`，没有 `fde-portal`。TASK 禁止我改 `.gitignore`，所以当前 `fde-portal/` 源码**无法被 commit**（只有 `fde-portal/.gitignore` 因 `!.gitignore` 规则可见）。
   建议大脑在根 `.gitignore` 的 `!fde-ui/**` 下加一行（`dist/`、`node_modules/` 已由 `fde-portal/.gitignore` 排除，同 fde-ui 做法）：
   ```
   !fde-portal/**
   ```
   加完后用 `git status --porcelain -uall` 应看到 12 个 Boundary 文件 + `fde-portal/package-lock.json`，且没有 `dist/`、`node_modules/`。
2. **【需要拍板】`fde-portal/package-lock.json`** 是 npm install 自动生成的，不在 Boundary。fde-ui 的 lock 是入库的（同口径建议入库以锁版本）；若不入库，需删掉或在 `fde-portal/.gitignore` 里排除。我没动它。
3. **Go-Live OTP 可用性无法由前端得知。** 后端 `smtp_ready()` 只看环境变量，没有任何 GET 接口暴露它；按 TASK“未配置时禁用、不调用、不展示 503”，前端用常量 `OTP_CHANNEL_READY = false`，按钮恒禁用并提示“OTP 通道未配置”。要做动态启用，需要后端在 `engagement_view` 或 `session` 里加 `otp_ready` 字段（后端改动，超出本单）。
4. **会话 GET 不返回 csrf_token。** 若用户在新标签页打开 `/portal/`（无 token），sessionStorage 里没有 CSRF，读能成功但写会 403 `csrf_failed`；前端已把这个错误翻译成“请重新打开 FDE 发送的邀请链接”。若要支持多标签，后端需在 `GET /session` 里返回 csrf（api.ts 已预留：响应有 `csrf_token` 就会存）。
5. **未做项（按 TASK 不要求）**：Go-Live 驳回入口（后端支持无 OTP 驳回+原因，但本单只要求展示状态）、评论（comments）、通知、法律电子签、浏览器端 E2E（未起真浏览器点页面，四页可达性靠源码断言 + 构建通过 + 静态入口测试证明）。
6. CR 列表展示了后端返回的 `impact_analysis`（FDE 的影响评估，属于 API 已给客户的字段）；不展示 `assessed_by`/`submitted_by_email` 原文（只用于判断“本人提交”）。

## 6. 建议下一步

- 大脑：根 `.gitignore` 加 `!fde-portal/**`，并决定 `package-lock.json` 是否入库，再 commit。
- 后端小单：`GET /api/portal/session` 增加 `otp_ready`（和可选的 `csrf_token` 轮换），前端即可动态启用 Go-Live 批准流程（申请 OTP → 输入验证码 → 提交）。
- 起一次真控制台 + 浏览器冒烟：issue_invite → 打开 `/portal/?token=…` → 走四页（本单未做浏览器级验证）。

## 7. 下次接着做什么（写给下一轮的你）

- 做到哪了：`fde-portal/` 完整前端已建、可构建（`fde-portal/dist`），`tests/unit/test_portal_static.py` 20 passed，回归 165 passed；只差根 `.gitignore` 白名单（大脑拍板）。
- 下一步第一件事：确认大脑已加 `!fde-portal/**` 后，跑 `git status --porcelain -uall` 核对文件清单；若接 OTP 单，先读 `v2/portal/http_api.py::_route_otp/_route_go_live`，再改 `App.tsx` 的 `GoLiveZone` 与 `OTP_CHANNEL_READY`。
- 要绕开的坑：① ripgrep/Grep 工具对 `dist/` 目录会因 .gitignore 静默 0 命中，需直接指定文件；② 在 Git Bash 里 `cd fde-portal` 会持续影响后续命令，跑 pytest 前要回到仓根；③ 邀请 token 只能兑换一次，StrictMode 开发态会双跑 effect，已用模块级 `redeemStarted` 防护，别删。

## 回滚

删除 `fde-portal/`（含 node_modules/dist/package-lock.json）、`tests/unit/test_portal_static.py`、`.handoff/outbox/RESULT-068.md`。
