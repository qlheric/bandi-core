# TASK-115　FDE 管理台（第二片）：Change Request 列表/FDE 评估/紧急 Lead 首签/复盘

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-22 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-22 脑验收：CR API 16 passed；UI/管理台回归 148 passed；Console/Portal 73 passed；真实 Chrome E2E 3 passed；build 成功） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`fde-ui/src/App.tsx`、`fde-ui/src/api.ts`、`fde-ui/src/styles.css`、`fde-ui/src/types.ts`、`tests/unit/test_console_fde_cr.py`（新增）、`tests/unit/test_fde_ui_admin.py`（扩展 CR 断言）、`tests/unit/test_console_read_auth.py`（只新增 GET 路由清单）、`tests/e2e/test_fde_cr_admin_browser.py` + `.mjs`（可选新增）、`docs/fde-portal-runbook.md`、`docs/release-v0.1.0.md`、`.handoff/outbox/RESULT-115.md`；允许 `fde-ui/dist/**` 构建产物（gitignored） |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`、Node/Chrome 本地 E2E（不联网）、`node --check`；不得 commit/push/tag、不得联网、不得改 settings、不得调其它 agent、不得改 `v2/portal/*`、`v2/fde/*`、`fde-portal/*`、`v2/console/console.js`、不得改旧测试的安全断言 |
| **_Depends:_**（依赖） | 当前 HEAD `649e8f9`（TASK-114 已验收；`v0.1.0` 为历史 tag）；`v2.portal.admin.list_change_requests` 可列 CR；现有内部 CR action 路由已存在：`POST /api/fde/engagements/{eid}/change-requests/{cr_id}/assess|emergency-lead|post-review`；FDE UI 已有 TASK-114 管理页 |
| **_Commit:_**（对应提交） | 0f4db5f |

## 1. 目标

完成 FDE 重型管理台第二片（**CR 管理**）：复用现有 CR 内核/action HTTP 路由，只在内部 Console 增加只读 CR 列表接口，并在 FDE UI“管理”页加 Change Requests 面板：
- 列出当前 Engagement 的 CR（状态、风险档、标题、是否需要复盘/逾期等——按 `admin.list_change_requests` 真实 shape，只读 display）；
- **FDE 评估**（risk_tier `standard|normal|high|emergency`、impact_analysis、standard 必须 catalog_ref + catalog_version）→ 调用既有 `POST .../change-requests/{cr_id}/assess`；
- **紧急 Lead 首签**（decision approved/rejected、comment；由既有路由固定 actor_role=fde_lead，不允许 UI/body 冒充 client；只对 emergency 或由后端拒绝）→ `.../emergency-lead`；
- **紧急复盘登记**（summary、evidence_refs 列表/单条；既有路由固定 actor_role=fde、后端口径；仅 emergency/批准后由后端约束）→ `.../post-review`；
- 不做客户 Portal 的 CR 决策/上传/截图；不改变任何审批状态机/权限/内核；不绕过 actor_role/self-approval/预授权/复盘逾期规则。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --short HEAD
git status --porcelain -uall
.venv/Scripts/python.exe -m pytest tests/unit/test_console_fde_admin.py tests/unit/test_fde_ui_admin.py tests/unit/test_fde_gates_ui.py -q -p no:cacheprovider
```

HEAD `649e8f9`；未跟踪 review-receipts 不读不改不提交。先读 `v2/console/server.py` 的 `_serve_fde_cr_action`/路由 dispatch、`v2/portal/admin.py`/`change_requests.py` 中 list/CR 字段、`fde-ui/src/{App.tsx,api.ts,types.ts,styles.css}`、`tests/unit/test_fde_portal_admin.py` 的 CR 用例。

## 2. 契约

### A. 后端仅加 CR 列表只读路由（改 `v2/console/server.py`）
- `GET /api/fde/engagements/{eid}/change-requests` → `v2.portal.admin.list_change_requests(Path(self.app.data_dir), eid)`；返回 `{engagement_id, change_requests: rows}`（与 CLI `cr list --json` 同 shape；仅内部 Console，portal-only 404，内部读鉴权走现有 GET 闸；不存在 engagement → 404 not_found；坏 JSON/IO 不泄漏 traceback，安全 500/已有 error shape）。不新增任何 action 路由（三个 POST 已存在，直接用；可核对现有路由支持字段/错误码，不得修改内核）。
- 只新增受保护 GET 清单（`tests/unit/test_console_read_auth.py` 如维护路径表只加，不删旧断言）。
- 保持现有 POST action 路由语义：actor_role 固定（assess=>fde、emergency-lead=>fde_lead、post-review=>fde）、标准 CR catalog 必填、紧急批准 24h 复盘、self-approval 等内核规则不弱化；body 不接受/不靠前端传 actor_role 提权（现有路由不读 actor_role，保持）。写流水不记 token/正文/summary/evidence 正文（保持既有安全）。

### B. FDE UI“管理”页加 CR 面板（改 `fde-ui/src/*`）
- `types.ts`：补 CR list/响应字段类型（按真实 admin.list_change_requests/现有 action 响应 shape；不确定用安全可选字段；不要发明与后端不一致字段）。
- `api.ts`：新增 `listChangeRequests(id)`（GET）；`assessChangeRequest(id, crId, input)`、`emergencyLeadChangeRequest(id, crId, input)`、`recordChangeRequestPostReview(id, crId, input)`（POST 既有路径，body 严格用服务端支持字段；**不要传 actor_role**；actor_email 可不传用缺省；evidence_refs 传 string[]）。复用 TASK-114 的 token/错误处理 helper；token 只走 header/localStorage 既有 key，不写日志/URL。
- `App.tsx` / `styles.css`：在 TASK-114 已有管理页（对当前选中 engagement）新增 **CHANGE REQUESTS** 面板：
  * 加载/刷新 CR 列表（管理页或 release 刷新时；错误安全显示；失败不空白/不假成功）；列表展示 cr_id、title、risk_tier、state/status/decision 等实际关键字段（若 available：`post_review_due_at`/是否逾期/`post_review` 是否已复盘；按实际 list shape 显示）。
  * **FDE 评估**表单（可每条 CR 展开或选中后操作）：risk_tier select（standard/normal/high/emergency）、impact_analysis textarea 必填、catalog_ref/catalog_version 输入（standard 时显示/必填提示；由后端做最终校验）；提交调用 assessChangeRequest；成功后刷新 CR 列表与 detail/readiness（可见逾期 blockers 更新），显示成功；失败显示后端安全 message/code（如 standard_not_preauthorized/forbidden/已决定等），不吞错/不自动重试。防重复提交中。
  * **紧急 Lead 首签**：仅对 emergency CR 显示（或可对已评估的 emergency 操作；其他 CR 可隐藏/禁用并说明）；decision select approved/rejected、comment textarea；提交前 `window.confirm` 明确“以 FDE Lead 身份记录首次签批”；成功后刷新；失败消息安全；不得出现“客户批准/代替客户签”文案；不得允许选择 client 身份。
  * **紧急复盘登记**：仅 emergency CR 显示（后端负责最终校验）；summary textarea 必填、evidence_refs textarea（按行/逗号输入 -> 过滤空值 -> string[]；允许留空则传 [] 由内核判断）；提交调用 post-review；成功后刷新；显示既有复盘结果（如有）与错误；不覆盖已有复盘（依赖内核拒绝重复覆盖）；不自动登记。
  * 明确区分内容/权限文案：FDE 评估不自动批准客户 CR；Lead 首签只对 emergency；复盘为紧急变更批准后的内部记录，不替代客户审批。保留 TASK-114 release/invite/evidence 全部功能与一次性邀请链接内存安全语义；保留旧只读视图/hash gate 展示。
- `fde-ui` 构建成功；dist ignored。

### C. 测试
1. `tests/unit/test_console_fde_cr.py`（新，真实 ConsoleApp + temp data_dir，参考 TASK-114/`test_fde_portal_admin.py`）：
   - 新 GET `/api/fde/engagements/{eid}/change-requests`：无 token→401；正确 token→200 且 `{engagement_id, change_requests}` shape 与 `admin.list_change_requests` 一致；不存在 engagement→404；portal-only GET/POST 新路径→404；坏 token/只读/写权限口径与现有一致。
   - 表单动作走真实 HTTP 既有 POST：至少覆盖 FDE assess（standard 需 catalog_ref/version 且可由 seeded catalog 匹配；high/emergency）、emergency-lead（approved/rejected；non-emergency/重复/无权限/错误角色被拒）、post-review（summary + evidence_refs；重复复盘/非 emergency 被拒）、错误安全响应、写流水不记录 token/正文/summary/evidence 正文；不得改内核；测试 fixture 用合成 token/数据，不打印。
   - 确认 GET list 不写入数据（只读）。
2. `tests/unit/test_fde_ui_admin.py` 扩展：源码检查管理页含 CR 列表与三类动作、API 路径/方法、不传 actor_role、不提供客户身份冒充、review/approve 确认、错误安全显示、不把 token 写 URL/log；保留 TASK-114 的 release/invite/evidence 安全断言。
3. 真实 Chrome E2E（推荐，若做 `tests/e2e/test_fde_cr_admin_browser.py` + `.mjs` 参考 TASK-114 管理台 E2E）：用真实构建 + ConsoleApp + synthetic seed，至少验证 CR 面板加载、assess 一条、emergency-lead + post-review 一条；检查无 JS/console 错误。若不新增真实 E2E，既有 `test_fde_admin_browser.py` + `test_fde_gates_browser.py` 必须回归通过；回执说明。
4. 回归：`tests/unit/test_console_fde_admin.py`、`tests/unit/test_fde_ui_admin.py`、`tests/unit/test_fde_gates_ui.py`、`tests/unit/test_fde_portal_admin.py`、`tests/unit/test_console_read_auth.py`、`tests/unit/test_fde_api.py`、`tests/unit/test_portal_http.py` 等；`npm run build`。
5. 文档：`docs/fde-portal-runbook.md` 增补管理页 CR 操作与权限提醒；`docs/release-v0.1.0.md` 的 v0.1.x 增补/known limitations 中“CR 管理 UI 未做”更新为已完成（保留事件账/Template Catalog/真实 L3 限制）；不改历史验收/tag 事实；不写 token/密码/个人数据。

## 3. 验收判据

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 CR API 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_fde_cr.py -q -p no:cacheprovider` | 全绿 |
| 2 | UI/既有管理台/回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_ui_admin.py tests/unit/test_console_fde_admin.py tests/unit/test_fde_gates_ui.py tests/unit/test_fde_portal_admin.py tests/unit/test_console_read_auth.py -q -p no:cacheprovider` | 全绿 |
| 3 | 控制台/Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_api.py tests/unit/test_portal_http.py tests/unit/test_console_hygiene.py -q -p no:cacheprovider` | 全绿（若 Windows loopback 偶发 ConnectionAborted，单测复跑并注明） |
| 4 | FDE UI 构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build` | 成功；dist ignored |
| 5 | 浏览器 E2E | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_fde_admin_browser.py tests/e2e/test_fde_gates_browser.py tests/e2e/test_fde_cr_admin_browser.py -q -p no:cacheprovider -s`（如新增；否则只跑既有） | 通过，不打印 raw token/秘密 |
| 6 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall; git diff --check` | 仅 Boundary + 既有 receipts；无空白错误 |

## 4. 禁区

- 不 commit/push/tag；不联网（npm build 仅本地 node_modules/不安装包）；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `v2/portal/*`、`v2/fde/*`、`fde-portal/*`、`v2/console/console.js`、旧测试安全断言；不改 CR 内核规则/权限/审批状态机；不绕过 token/portal-only/actor_role/self-approval/catalog/复盘规则；不把 token/OTP/秘密写日志/URL/回执；不写真实个人数据/凭据；不把 CR 管理写成客户可代签/自动批准；不声称真实 L3/事件账接 Portal/Template Catalog 已完成。
## 5. 回滚

回退 Boundary 到 `649e8f9` 并删新增测试/回执；dist 可删；后端仅加只读 GET。
## 6. 回执要求

写 `.handoff/outbox/RESULT-115.md`：改了哪些文件、CR 面板与动作语义、§3 真实完整输出、修复前会红理由（旧 HEAD 无 CR GET/面板/action 接线）、E2E 是否做、遗留（事件账/Template Catalog/真实 L3 等）、下次第一件事。禁止写 raw token/OTP/密码/真实凭据。
