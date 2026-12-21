# TASK-117　Template Catalog 内部 Console 只读 API + FDE 管理台模板目录展示

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-22 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-22 脑验收：模板 API 15 passed；UI/管理台/存储 152 passed；4 个 Chrome E2E passed；build 成功） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`fde-ui/src/App.tsx`、`fde-ui/src/api.ts`、`fde-ui/src/types.ts`、`fde-ui/src/styles.css`、`tests/unit/test_console_fde_templates.py`（新增）、`tests/unit/test_fde_ui_admin.py`（扩展模板目录断言）、`tests/unit/test_console_read_auth.py`（只新增受保护 GET）、`tests/e2e/test_fde_templates_browser.py` + `.mjs`（可选新增）、`docs/fde-portal-runbook.md`、`docs/release-v0.1.0.md`、`.handoff/outbox/RESULT-117.md`；允许 `fde-ui/dist/**`（gitignored） |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`、Node/Chrome 本地 E2E（不联网）、`node --check`；不得 commit/push/tag、不得联网、不得改 settings、不得调其它 agent、不得改 `v2/fde/template_catalog.py` / `template_store.py` 契约/存储语义、不得改 `v2/portal/*`、`v2/fde/events.py`、`v2/console/console.js`、旧测试安全断言 |
| **_Depends:_**（依赖） | 当前 HEAD `b564372`（TASK-116 已验收）；`v2.fde.template_store` 提供 `list_templates/get_template/TemplateStoreError`；`v2.fde.template_catalog.evaluate_template`；FDE UI 管理页已由 TASK-114/115 建好；内部 Console GET 读鉴权/portal-only 404 |
| **_Commit:_**（对应提交） | cfa705e |

## 1. 目标

把 TASK-116 的本地 Template Catalog 存储接到内部 Console，并让操作员在 FDE 工作台「管理」页看到模板目录（**只读展示**；保存仍走 CLI，认证/定级仍由人工，不自动升级/降级）：
- 新增内部只读 HTTP API：模板列表（支持 level/owner/customer/eligible_only 过滤）与单模板版本详情；
- FDE UI「管理」页新增 TEMPLATES 面板：目录列表、等级/版本/owner/eligible/blocked_reasons/复用统计，查看详情/阻塞原因；从 `/api/fde/templates` 读取，不提供写入/自动认证；read-only 标注清楚；
- 不改存储/契约内核/Portal/事件账；所有新 GET 仍受内部 token 保护、portal-only 404；损坏目录/坏文件安全报错，不 500 traceback/不泄漏正文。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --short HEAD
git status --porcelain -uall
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_template_store.py tests/unit/test_fde_templates_cli.py tests/unit/test_console_fde_admin.py tests/unit/test_fde_ui_admin.py -q -p no:cacheprovider
```

HEAD `b564372`；review-receipts 不读不改不提交。先读 `v2/fde/template_store.py`（函数/错误码/返回 shape）、`v2/fde/template_catalog.py`、`v2/console/server.py` 路由/读鉴权/错误映射、`fde-ui/src/{App,api,types,styles}` 当前管理页（TASK-114/115）和 `tests/unit/test_console_fde_admin.py` 测试写 style。

## 2. 契约

### A. 内部只读 API（只改 `v2/console/server.py`）
- `GET /api/fde/templates`（内部 Console，仅 GET；portal-only 404；无/错 `X-Console-Token` 401）：
  * 可选 query 参数：`level`（pattern/accelerator/certified_solution）、`owner`（字符串）、`customer`（字符串）、`eligible_only`（`1`/`true` 之类；非法值可忽略/400 明确，文档写清）；不传则列出所有合法版本。
  * 调用 `template_store.list_templates(Path(self.app.data_dir), level=..., owner=..., customer=..., eligible_only=...)`；返回 200 `{items: [...], count: N}`（items shape 与 store list 一致/含 UI 所需字段）。
  * 目录不存在 → 空列表 200（store 行为）；`TemplateStoreError("corrupt")` → 安全错误如 409/500 `catalog_corrupt`（或与现有风格一致的稳定码；不 500 traceback，不回显模板正文）；其他 `TemplateStoreError` 安全映射；不得写文件/不自动创建目录/不改模板。
- `GET /api/fde/templates/{template_id}/{version}`（只读；内部 token；portal-only 404）：
  * path segment `unquote`（注意 template_id/version 可能含特殊字符；按 TASK-116 store 的 sha256 映射键读取；不要自己拼文件路径，直接调用 `template_store.get_template`；若用 query 形式也可但须在回执/前端一致）；
  * 返回 200 `{template: <saved data>, report: <evaluate_template(data)>}` 或等价明确 shape；不存在 404 `not_found`；损坏 `catalog_corrupt`（安全）；bad/不合理 path 安全 400/404，不 traceback；不改 level/不自动认证。
- 只新增受保护 GET（`tests/unit/test_console_read_auth.py` 如需登记只加不删）；不新增任何 POST/写接口；所有响应/错误/日志不写 token/正文/敏感内容；保持既有路由/错误行为。
- 可使用 `urllib.parse.parse_qs` 读取 query，只使用白名单参数；不要在此路由读 body（GET）。

### B. FDE UI 管理页 TEMPLATES 面板（只改 `fde-ui/src/*`）
- `types.ts`：新增 TemplateCatalogItem/TemplateDetail 等（按 TASK-116 store/evaluate 实际 shape；`eligible`, `blocked_reasons`, `successful_reuses`, `distinct_customers`, `successful_reuses` 等）。
- `api.ts`：新增 `listTemplates(filters?)`（GET `/api/fde/templates`，带 query 参数且用 encodeURIComponent/URLSearchParams）、`getTemplate(templateId, version)`（GET `/api/fde/templates/{encodeURIComponent(id)}/{encodeURIComponent(version)}`，注意路径编码；若选择 query 形式文档一致）。复用 TASK-114 的 token/错误 helper；401 仍走原 token prompt；不写日志/URL token；错误安全显示。
- `App.tsx`/`styles.css`：在 TASK-114/115 已有的管理页（对当前选中/全局均可；模板目录是全局的，放在管理页合适位置，不依赖 engagement 选择）新增 **TEMPLATES** 面板：
  * 加载模板目录（进入管理页时或“刷新模板”按钮；错误安全显示，加载中/空状态明确）；显示空状态“尚无模板（用 `scripts/fde_templates.py save` 导入）”；
  * 列表列：template_id、name、level、version、owner、eligible（用 badge/文案）、blocked_reasons（列出或稳定摘要）、复用统计（successful_reuses/distinct_customers）；不得把 `eligible=false` 的 certified 显示成“已认证/合格”；明确“eligible 是契约级评估，不等于人工认证/对外承诺”；
  * 基本过滤：level/owner/customer/仅有资格(eligible_only) 可选（至少 level/owner/eligible_only；customer 可有）；过滤调用 API/或前端按接口返回；不要求复杂；
  * 查看详情按钮/选中行：调用 `getTemplate` 展示完整模板（用 React 文本/`<pre>{JSON.stringify(...)}</pre>` 安全转义，**不要 dangerouslySetInnerHTML**）与 report/blockers/limitations/evidence 摘要；失败显示安全错误；仅只读，无“保存/认证/升级”按钮（可在面板说明保存用 CLI）；不把模板正文写 localStorage/log；
  * 保留 TASK-114/115 的 Release/Invitations/Evidence/CR 功能与安全语义、旧只读视图/hash/门禁展示；不新增客户可见入口；未授权/portal-only 后端仍拒绝。
- `fde-ui` 构建成功；dist ignored。

### C. 测试
1. `tests/unit/test_console_fde_templates.py`（新，真实 ConsoleApp + tmp_path + template_store 或 CLI save 合成模板；参考 `test_console_fde_admin.py`）：
   - GET `/api/fde/templates`：无 token 401；正确 token 200 空列表/已有模板列表 shape/稳定顺序；level/owner/customer/eligible_only 过滤生效且不改数据；portal-only GET 404；非法 query 安全行为（按实现）；不存在目录读不创建。
   - 详情 GET：存在返回 template+report（与 evaluate 一致）；不存在 404；损坏文件（手工写入坏 JSON 到 store 根 expected path 或通过公开路径）→ 安全错误不 traceback/不泄漏正文；portal-only/401 同前；path 特殊字符/encode 往返（合成 id/version）正常；只读不修改文件/不写新文件；已有 TASK-114/115 路由回归不破。
   - 源码/安全：新 GET 受 token 闸、无 POST/写操作、无 token/正文日志。
2. `tests/unit/test_fde_ui_admin.py` 扩展：TEMPLATES 面板/API 调用/过滤/只读无保存或认证按钮/不 danger innerHTML/错误安全/不写 localStorage-log；保留旧断言。
3. 真实 Chrome E2E（推荐，若做 `tests/e2e/test_fde_templates_browser.py` + `.mjs` 参考 TASK-114/115）：用真实构建 + ConsoleApp + temp data（模板用 `template_store.save_template` 合成 pattern/accelerator/certified 合法/不合格）验证面板列表、过滤/详情/blockers；无 JS/console errors；若不做，则既有 `test_fde_admin_browser.py`/`test_fde_cr_admin_browser.py`/`test_fde_gates_browser.py` 必回归。
4. 回归：`tests/unit/test_console_fde_admin.py`、`test_console_fde_cr.py`、`test_console_read_auth.py`、`test_fde_ui_admin.py`、`test_fde_template_store.py`、`test_fde_templates_cli.py`（相关）；`npm run build`。
5. 文档：`docs/fde-portal-runbook.md` 补模板目录 API/面板与只读边界/CLI 保存；`docs/release-v0.1.0.md` v0.1.x 增补/known limitations：Template Catalog 持久化+CLI+内部 API/UI 已接，**事件账仍未接 Portal、真实 L3/DBA 未做**；不要改历史 tag 事实；不写 token/密码/个人数据。
- 允许用 `tests/unit/test_fde_template_catalog.py` 等回归；不改既有模板契约/存储/旧测试安全断言。

## 3. 验收判据

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 模板目录 API 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_fde_templates.py -q -p no:cacheprovider` | 全绿 |
| 2 | UI/既有管理台/存储回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_ui_admin.py tests/unit/test_console_fde_admin.py tests/unit/test_console_fde_cr.py tests/unit/test_console_read_auth.py tests/unit/test_fde_template_store.py tests/unit/test_fde_templates_cli.py -q -p no:cacheprovider` | 全绿 |
| 3 | 控制台/Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_api.py tests/unit/test_portal_http.py tests/unit/test_console_hygiene.py -q -p no:cacheprovider` | 全绿（Windows loopback 偶发可单测复跑注明） |
| 4 | FDE UI 构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build` | 成功；dist ignored |
| 5 | 浏览器 E2E | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_fde_admin_browser.py tests/e2e/test_fde_cr_admin_browser.py tests/e2e/test_fde_gates_browser.py -q -p no:cacheprovider -s`（如新增 templates E2E 一并跑） | 通过，无 raw token/秘密输出 |
| 6 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall; git diff --check` | 仅 Boundary + 既有 receipts；无空白错误 |

## 4. 禁区

- 不 commit/push/tag；不联网（npm build 仅本地 node_modules）；不改 settings；不调其它 agent；不读/改/提交 review-receipts；不读 `var/secrets`；不改 `v2/fde/template_catalog.py`/`v2/fde/template_store.py` 存储/校验语义、`v2/portal/*`、`v2/fde/events.py`、`v2/console/console.js`；不新增写 API/不自动认证/不改 level/不伪造复用证据；不把 token/正文/秘密写日志/URL/回执；不写真实个人数据；不声称事件账/真实 L3 已完成。
## 5. 回滚

回退 Boundary 到 `b564372` 并删新增测试/回执；dist 可删；无数据/内核变更。
## 6. 回执要求

写 `.handoff/outbox/RESULT-117.md`：改了哪些文件、API/UI/过滤/错误语义、§3 真实完整输出、修复前会红理由、E2E 是否做、遗留（事件账/真实 L3 等）、下次第一件事。禁止 raw token/OTP/密码/真实凭据。
