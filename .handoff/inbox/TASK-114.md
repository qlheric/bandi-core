# TASK-114　FDE 重型管理台（第一片）：release 预览/发布、客户邀请、证据可见性

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-22 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-22 脑验收：后端管理 API 16 passed；FDE UI/回归 79 passed；Console/Portal 回归 73 passed；真实 Chrome E2E 2 passed；build 成功） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`fde-ui/src/App.tsx`、`fde-ui/src/api.ts`、`fde-ui/src/styles.css`、`fde-ui/src/types.ts`、`tests/unit/test_console_fde_admin.py`（新增）、`tests/unit/test_fde_ui_admin.py`（新增，或扩展现有 FDE UI 静态测试）、`tests/unit/test_console_read_auth.py`（如需更新路由清单）、`tests/e2e/test_fde_admin_browser.py` + `.mjs`（可选新增）、现有 `tests/e2e/test_fde_gates_browser.py`（如需回归更新，不得弱化）、`docs/fde-portal-runbook.md`、`docs/release-v0.1.0.md`、`.handoff/outbox/RESULT-114.md`；另允许 `.gitignore` 的 `fde-ui/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`、Node/Chrome 本地 E2E（不联网）、`node --check`/静态检查；不得 commit/push/tag、不得联网、不得改 settings、不得调其它 agent、不得改 `v2/portal/*`（接口契约若确需改另开单）、不得改 `v2/fde/*`、`fde-portal`、`v2/console/console.js`、旧测试的安全断言 |
| **_Depends:_**（依赖） | 当前 HEAD `eadb440`（TASK-113 已验收）；`v2.portal.admin` 已有 release_preview/publish_release/issue_client_invite/list_invites/revoke_client_invite/set_evidence_visibility 等内核；`v2.console.server.py` 已有 FDE 只读查询、`POST .../portal/publish`、`POST .../change-requests/{cr}/...` 与内部 token 鉴权；FDE UI 现只读 |
| **_Commit:_**（对应提交） | 2c92873 |

## 1. 目标

把 FDE 管理操作从最小 CLI 搬进内部 FDE 工作台的第一片（**重型管理台核心**），复用现有内核/规则，不改变审批/快照/邀请语义：
- **内部 Console API**（只对内部 Console 暴露；portal-only 一律 404；内部读/写都要 `X-Console-Token`）：
  * release 预览（只读）与既有 release publish 的 UI 操作；
  * 客户邀请：issue（**raw token 仅响应中的 invite_url 一次性返回**）、list（绝无 token/token_hash）、revoke；
  * 证据可见性：切换 client/internal（不自动发布；需 release publish 生效）。
- **FDE UI** 新增“管理”页（或等价 rail 项）针对当前选中 Engagement，提供上述操作的可用表单/列表/按钮/错误提示，不要求操作员记 CLI 参数。
- 暂不做 CR 评估/紧急首签/复盘 UI（放 TASK-115）；不碰 Portal 客户面/后端业务内核。
- 所有安全语义保持：raw invite token 不写 localStorage/sessionStorage/cookie/URL/log/write-log/审计/文件（磁盘只存哈希由内核保证）；邀请链接只在本次 UI 内存中显示一次；release 必须显式点击发布；evidence visibility 不发布；未授权/portal-only/坏输入 fail-closed。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --short HEAD
git status --porcelain -uall
.venv/Scripts/python.exe -m pytest tests/unit/test_console_read_auth.py tests/unit/test_fde_gates_ui.py tests/unit/test_fde_portal_admin.py -q -p no:cacheprovider
```

HEAD `eadb440`；未跟踪 review-receipts 不读不改不提交。先读 `v2/console/server.py` 的 FDE 路由/`_serve_fde_portal_publish`/`_serve_fde_cr_action`/`_check_write_token`/`_check_read_token` 与 `v2.portal.admin`、`fde-ui/src/{api.ts,App.tsx,styles.css,types.ts}`。

## 2. 契约

### A. 内部 Console HTTP 路由（只改 `v2/console/server.py`，不改 `v2/portal/*`）
1. **Release preview**：`GET /api/fde/engagements/{eid}/portal/preview` → 调用 `v2.portal.admin.release_preview(Path(self.app.data_dir), eid)`，返回其 JSON 可序列化结果（200）。只读不写指针/快照/outbox；内部 GET 走现有 read token 闸（默认 `require_read_auth=True` 必须鉴权；portal-only 404）。
2. **Invites**：
   - `GET /api/fde/engagements/{eid}/invites` → `admin.list_invites(data_dir, eid)`，返回 `{engagement_id, invites: [...]}`（仅 metadata；不含 raw token/token_hash；内部读鉴权）。
   - `POST /api/fde/engagements/{eid}/invites` body（JSON object，字段类型/长度校验安全）：`email`（必填非空）、`name`（必填非空）、`role` ∈ `client_reviewer|client_approver`、`approval_role` ∈ `""|business|risk`（reviewer 必须空；approver 可按规则；依赖 admin 内核校验）、可选 `ttl_hours`（数值，交给内核范围校验）、可选 `created_by`（缺省 `fde@local`）、可选 `portal_base_url`（缺省 `http://127.0.0.1:18087`，只作 URL 字符串拼接，不发请求；若允许需 http/https 简单校验且不泄漏凭据；如实现复杂可固定默认值，由 UI 说明）。调用 `admin.issue_client_invite(...)`（注意构造 `IssueInvite` 返回）；响应 200 JSON：`admin.invite_meta(invite)` 的 metadata + `invite_url`（`<base>/portal/?token=<urlencoded raw token>`，仅此一次）。**绝不把 raw token/token_url 写日志/写流水/错误体/审计**；写流水仅元数据（action 如 `fde.invite.issue`、object invite_id/email/role 可接受，不要 token）。
   - `POST /api/fde/engagements/{eid}/invites/{invite_id}/revoke` body 可空对象 `{actor_email?, reason?}` → `admin.revoke_client_invite(data_dir, invite_id, actor_email=..., reason=...)`；返回 metadata（`admin.invite_meta`）；写流水安全元数据；id 用 unquote 后交内核校验，不拼路径。
3. **Evidence visibility**：`POST /api/fde/engagements/{eid}/evidence/{evidence_id}/visibility` body `{visibility:"client"|"internal", actor_email?}` → `admin.set_evidence_visibility(data_dir, engagement_id=eid, evidence_id=..., visibility=..., actor_email=...)`；返回 `{"evidence": ev.as_dict()}` 或 kernel 等价；写流水 `fde.evidence.visibility` 安全元数据；不自动调用 release publish；id 先 unquote，不在路由里拼文件路径；不存在/坏值等映射到现有 PortalError 安全错误码（404/400/409，不 traceback、不 500 原始 message）。
4. **既有 `POST /api/fde/engagements/{eid}/portal/publish`** 保持其现有行为/鉴权/错误映射；UI 可直接用；不要破坏旧测试。
5. 所有上述写路由必须在 `_read_body()` 后进入 `_check_write_token` 既有闸（portal-only 在前已 404）；GET 预览/邀请列表必须走现有内部读鉴权（`portal-only` 404；无/错 token 401）。校验 body 非对象/非法字段返回 400 `invalid`（或与内核一致安全码），不 500、不回显 raw body；异常仅记录安全错误码/通用信息，不记录 token/raw invite URL/invite token。不要新增未受 token 保护的 GET/POST。
6. 如需更新 `tests/unit/test_console_read_auth.py` 的受保护路由清单，只新增新路径并保留所有旧断言；不得削弱认证断言。

### B. FDE UI 管理页（只改 `fde-ui/src/*`）
- `types.ts`：补管理相关类型（ReleasePreview/InviteMeta/InviteIssueResponse/UpdateEvidenceResponse 等，按实际内核 JSON）；`View` 增加管理视图或等价；不改原 `EngagementDetail` 字段语义。
- `api.ts`：有 token 的 GET/POST helper（可扩展 `requestJson` 支持 method/body）；从响应错误 JSON 提取安全错误码/消息供 UI 显示（不要吞掉 401 prompt 逻辑，token 仍只走 `X-Console-Token` 与既有 localStorage key，不打印/不 URL）；新增：`previewRelease(id)`、`publishRelease(id, publishedBy?)`（调用现有 POST；按现有响应 shape 返回）、`listInvites(id)`、`issueInvite(id, input)`、`revokeInvite(id, inviteId, input?)`、`setEvidenceVisibility(id, evidenceId, visibility)`。
- `App.tsx` & `styles.css`：新增 rail/主页面“管理（ADMIN）”或等价视图（现有 `View`/`VIEW_META`；保留原 list/overview/ard/evidence 与门禁展示、路由 hash 兼容；更新 `LOCAL / READ-ONLY` 标注避免误导有写操作）。对应当前选中 Engagement：
  * **Release**：显示当前已发布 sha（若有）与预览候选 sha/是否变化/`publish_blockers`（若有就列出并禁用发布或由后端拒绝后提示）；“刷新预览”调用 preview；“发布到客户 Portal”按钮（必须用户显式点击；可 `window.confirm` 确认；调用 publish，成功后重新加载详情/列表；错误显示安全 message/code，如 `emergency_post_review_overdue` 等）；不要自动发布/不在 mount 自动 publish。
  * **Invitations**：创建表单（email/name/role/approval_role/ttl_hours；ttl 默认 24）；提交 issue；成功后**仅在组件内存**显示一次性邀请链接（如只读 `<textarea>`/`<code>`/复制按钮 + 说明“只显示一次，刷新/切走后不再显示，请立即发送；不要写入仓库/日志/聊天”）—不写 localStorage/sessionStorage/cookie/URL/console；列表显示 metadata（email/name/role/approval_role/状态：撤销/使用/未使用/过期时间）与撤销按钮（未撤销可撤；点击确认后调用 revoke → 刷新列表）；列表刷新或切页后清空本地上一次邀请链接；表单提交中防重复点击；错误显示安全错误码/消息。
  * **Evidence visibility**：显示证据列表（evidence_id/kind/visibility/是否失效）；对 `internal`/`client` 提供切换按钮（或 select+保存），调用 setEvidenceVisibility 后刷新 detail；明确提示“仅修改候选，需到 Release 显式发布才会进入客户 Portal 当前版本”；错误安全显示；不要自动发布。无效/已失效证据按钮可禁用或由后端拒绝。
  * 保留/更新 `VIEW_META` 序号/标题；确保 rail 在窄宽度可用（CSS 别破原有）；不把该页做成“只读假按钮”。
  * 规范 UI 文案强调操作仅内部 Console 有权限；无权限/401 仍走原 token prompt/错误；不把 token/invite URL 写入任何持久存储/log/console。
- `fde-ui` 构建 `npm run build` 成功；`fde-ui/dist/**` 忽略不提交。

### C. 测试（新增/更新）
1. `tests/unit/test_console_fde_admin.py`（新）：用真实 `ConsoleApp` + temp data_dir + `make_server`（参考 `test_console_read_auth.py`、`test_fde_portal_admin.py` fixtures）：
   - 新 GET preview/invites 无 token → 401；正确 token 200；portal-only 同类路径 → 404。
   - release preview 不写/不发布（比较文件/当前指针前后；preview 结果含 published/candidate/changed/publish_blockers）；publish 既有路由仍工作；blocker 情况下报错不发布（可按已有 admin 测试造 emergency overdue）；不经 preview 不能变当前发布。
   - invite issue：响应含 `invite_url` 及 metadata、无单独 token/token_hash；list 永不包含 token/token_hash/invite_url？list 可无 invite_url；用响应 invite_url 的 token 可走 Portal redeem（或验证 admin digest 可查）证明有效；list/写流水/审计/服务端错误/日志中没有 raw token 或 URL token；role/approval_role/ttl 坏值被拒且不写；revoke 后 list 状态/会话失效/再次撤销行为符合 kernel；未经 token 的 POST 401；portal-only 404。
   - evidence visibility：client/internal 切换成功；不自动发布（发布指针/客户视图不变，需 publish 才生效）；不存在/坏值/无 token 401/403/400/404 正确；写流水无敏感。
   - 文本静态：server 新路由返回/写日志不把 invite_url token 放进写流水/错误（grep/源码断言），portal-only 防护不绕过。
2. `tests/unit/test_fde_ui_admin.py`（新，或扩展已有 UI 静态测试）：检查 UI 源码/构建引用新 API、管理页存在、显式 publish 按钮、邀请一次性链接只在内存（不写 storage/cookie/URL/log）、证据可见性提示“需发布”、保留原只读门禁页面、未用 `innerHTML` 注入 raw token 等；具体细节按实现断言，别只测字符串存在而无行为。
3. 真实 Chrome E2E（推荐；若做 `tests/e2e/test_fde_admin_browser.py` + .mjs 参考现有 `test_fde_gates_browser.py`/TASK-104，使用真实构建页面 + ConsoleApp + temp data seed；验证管理页加载、release preview/发布、invite issue 显示一次性链接且刷新消失不持久化、evidence 切换候选→发布后生效；不打印 raw invite token）。若时间/环境不允许可选，但必须在回执说明；既有 `tests/e2e/test_fde_gates_browser.py` 必须回归通过。
4. 回归：`tests/unit/test_fde_gates_ui.py`、`test_fde_portal_admin.py`、`test_console_read_auth.py`、`test_console_hygiene.py`、`test_fde_api.py`、`test_portal_http.py` 等；`npm run build`；`node --check`（如新增 .mjs）。
5. 文档：`docs/fde-portal-runbook.md` 更新重型管理台操作（发布/邀请/证据可见性）与“CR 管理仍待 TASK-115”限制；`docs/release-v0.1.0.md` 在 tag 后增补/known limitations 更新（不要改历史验收数据/tag 事实）；不写 token/invite URL/密码/真实个人数据。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新后台管理 API 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_fde_admin.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE UI/既有回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_ui_admin.py tests/unit/test_fde_gates_ui.py tests/unit/test_fde_portal_admin.py tests/unit/test_console_read_auth.py -q -p no:cacheprovider` | 全绿 |
| 3 | 控制台/Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_fde_api.py tests/unit/test_console_hygiene.py -q -p no:cacheprovider` | 全绿 |
| 4 | FDE UI 构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build` | 成功；dist 被 gitignore |
| 5 | 浏览器 E2E | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_fde_gates_browser.py tests/e2e/test_fde_admin_browser.py -q -p no:cacheprovider -s`（若新增；否则只跑 gates） | 通过，不打印 raw invite token |
| 6 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall; git diff --check` | 仅 Boundary + 既有 receipts；无空白错误 |

## 4. 禁区

- 不 commit/push/tag；不联网（npm build 只用本地 node_modules/不安装包）；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `v2/portal/*`、`v2/fde/*`、`fde-portal/*`、`v2/console/console.js`、旧测试安全断言；不绕过 token/portal-only/CSRF/secret 规则；不把 raw invite token/URL 写入 localStorage/sessionStorage/cookie/URL/log/write-log/audit/文件/回执（UI 内存中展示一次除外；测试 fixture token 如为合成可放在测试内，但不能打印到失败输出）；不自动发布/自动接受邀请/自动改可见性；不写真实个人数据/凭据；不声称 CR 管理/真实 L3 已完成。
## 5. 回滚

回退 Boundary 到 `eadb440` 并删新增测试/回执；dist 可删；后端仅加路由不改内核/数据迁移。
## 6. 回执要求

写 `.handoff/outbox/RESULT-114.md`：改了哪些文件、新路由/前端交互/安全语义、§3 真实完整输出、修复前会红理由、真实 Chrome E2E 是否做、遗留（CR 管理/事件账/Template Catalog/真实 L3 等）、下次第一件事。禁止写 raw token/invite URL/OTP/密码。
