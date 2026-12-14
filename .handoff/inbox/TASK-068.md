# TASK-068　Client Portal 独立前端四页（React + TS + Vite）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-15 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：静态+HTTP 43 passed；前端构建成功） |
| **_Boundary:**（只许动） | 新增 `fde-portal/package.json`、`fde-portal/index.html`、`fde-portal/tsconfig.json`、`fde-portal/vite.config.ts`、`fde-portal/src/main.tsx`、`fde-portal/src/App.tsx`、`fde-portal/src/styles.css`、`fde-portal/src/types.ts`、`fde-portal/src/api.ts`、`fde-portal/README.md`、`fde-portal/.gitignore`、`tests/unit/test_portal_static.py`、`.handoff/outbox/RESULT-068.md`；不改其它文件 |
| **_Capability:**（只许用） | 读文件、写 Boundary 文件、`npm install`/`npm run build` 在 `fde-portal/`、本地 pytest；不得 commit/push、不得联网、不得调其它 agent（npm 依赖安装可用本机缓存/registry） |
| **_Depends:_**（依赖） | TASK-067 已验收（`d4518b6`） |
| **_Commit:_**（对应提交） | 9e305a7 |

## 1. 目标
新增独立客户前端 `fde-portal/`，构建到 `fde-portal/dist`，由 Bandi `/portal/` 静态入口提供；四页 **Overview / Requirements / Evidence / Requests & Approvals**，视觉沿金属/黑客/青色数据光，只走客户 API。

## 2. 范围
- 仅新增 Boundary 列出的文件（`fde-portal/node_modules`、`dist` 不提交，用 `.gitignore` 排除）。
- 不改 `v2/**`、`fde-ui/**`、`docs/**`、`.gitignore`。

## 2.5 契约

### API 使用（全部用相对路径，独立门户命名空间）
- 邀请链接：`/portal/?token=<raw>`（FDE 发送的链接）；页面加载时若有 `token`，POST `/api/portal/auth/redeem` `{token}`；成功后保存响应 `csrf_token` 到 `sessionStorage`（`portal_csrf`），并移除 URL query（history.replaceState）。
- 无 token：GET `/api/portal/session`；401 显示“邀请链接无效/已过期，请联系 FDE 重发”。
- 会话校验：GET `/api/portal/engagement` 返回见 `v2/portal/http_api.py`（读它确认精确字段）。
- 写请求带 `X-Portal-CSRF: <sessionStorage.portal_csrf>`（redemption 响应/csrf_token；若 GET session 也返回则取之）；`credentials: 'same-origin'`。
- AC 批准：POST `/api/portal/approvals/ac` `{ac_id, decision, comment}`（仅 client_approver）。
- CR 提交：POST `/api/portal/change-requests` `{title,description,rationale,expected_date,affected_ac_ids}`。
- CR 批准：POST `/api/portal/change-requests/{id}/decide` `{decision, approval_role, comment}`（approval_role 必须等于会话的 approval_role）。
- 上传：POST `/api/portal/uploads` `{filename, content_type, content_base64}`；显示状态（scan failed 等如实展示，不假装成功）。
- Go-Live：GET 视图展示状态/步骤；未配置 SMTP 时按钮禁用并提示“OTP 通道未配置”，不调用或展示 503；若 OTP 可用路径可留（不必实现发信）。
- 错误：读 `error.code/message` 展示；不把 raw token/OTP 写 console/localStorage。

### 页面（四页，必须可达）
- 顶部/侧栏：客户名/项目名、数据等级徽标、当前角色（Reviewer/Approver）、用户姓名、退出按钮。
- **Overview**：阶段条、当前下一步、AC 覆盖/有效证据数、Go-Live 批准状态（business/risk 两步）、待办提示。
- **Requirements**：ARD 问题/范围/非目标/假设、AC 列表及批准状态（Approver 可批准，Reviewer 只读）。
- **Evidence**：只显示 API 返回的 client-visible 证据（kind/ref/ac_ids/sha 前 12 位/显式 invalidated 灰显），不显示内部任务/模型/成本。
- **Requests & Approvals**：CR 列表+状态；客户提交 CR 表单（标题/描述/理由/期望日期/影响 AC）；Approver 可按角色决定；上传文件区+上传记录；Go-Live 区（OTP 未配置禁用提示）；不做法律电子签。
- 空态/错误态/加载态；地址栏 hash 或本地 state 导航即可；不引入 router 依赖；无 CDN/外链字体。
- 视觉：枪灰金属、青色数据光、等宽仪表、高密度、响应式基础；不要紫色渐变/通用 SaaS 紫白。

### 静态与构建
- Vite `base: '/portal/'`；`vite.config.ts` 代理 `/api` 到 `http://127.0.0.1:18086`（可 env 覆盖）；`npm run build` 产出 `fde-portal/dist/index.html` + assets。
- 新增 `tests/unit/test_portal_static.py`：确认 `/portal/` 路由在 `fde-portal/dist` 存在时返回 index（若 dist 不存在按实现返回 404 提示）；可用临时目录/假 app，不要依赖构建产物必须入库。测试至少验证路由不读取内部文件、静态路径不会越界（可测 `serve_static` 函数/或 HTTP）。

## 3. 验收判据
| # | 判据 | 怎么验 | 期望 |
|---|---|---|---|
| 1 | 依赖与构建 | `cd G:\Agentwork_v2\fde-portal; npm install --no-audit --no-fund; npm run build` | 构建成功，dist 生成 |
| 2 | 静态测试 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_static.py -q` | passed |
| 3 | 旧测试回归 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_console_server.py -q` | passed |
| 4 | 页面完整性 | 人工检查源码/构建：四页文字与 API 调用均存在；无外部 CDN URL；无 raw token 写 localStorage/console | 通过 |
| 5 | 边界 | `git status --porcelain -uall` | 仅 Boundary 文件 |

## 4. 禁区
- 不改后端/旧 FDE 前端/文档/`.gitignore`；不提交 `node_modules`/`dist`；不写 key/token；不联网跑外部服务；不调其它 agent。

## 5. 回滚
删除 `fde-portal/`、`tests/unit/test_portal_static.py`、`RESULT-068.md`。

## 6. 回执
`RESULT-068.md`：改动/构建输出/测试真实输出/已知未做项（如通知、comments）/回滚。

