# FDE / Client Portal 运维 Runbook

面向操作员的简短操作手册：两种监听、构建、FDE 最小 CLI + FDE 重型管理台（内部工作台 `/fde/`「管理」页）、存量首次发布、验证命令、本机 SMTP/ClamAV 配置与已知未完成项、数据备份。
命令均在仓库根 `G:\Agentwork_v2` 下执行。文中 `<...>` 均为占位符，**不要**把真实 token / OTP / key / 客户数据写进文档、日志、回执或 URL。

---

## 1. 两种监听，绝不混用

| 用途 | 启动命令 | 默认端口 | 暴露面 |
|---|---|---|---|
| 内部 Console | `python scripts/console.py --port 18086 --no-open` | 18086 | 内部 `/api/*` 与全部控制台页面 |
| 客户 Portal-only | `python scripts/console.py --portal-only --port 18087 --no-open` | 18087 | 仅 `/portal/*` 与 `/api/portal/*` |

两个监听都**只绑回环 `127.0.0.1`**（`--host` 只接受 `127.0.0.1` / `localhost` / `::1`；18080 / 18085 是 M1 端口，禁止占用）。
同一 `data_dir` 下二者可共存：内部 Console 用 `var/console/console.lock`，portal-only 用独立的 `var/console/portal.lock`。

### 1.1 内部 Console（内部人员用，不能给客户反代）

- 默认 `require_read_auth=True`：内部 GET `/api/*` 与所有写接口都要求请求头 `X-Console-Token`；浏览器首次 401 会弹窗提示输入 token。
- token 与 FDE 工作台共用浏览器 `localStorage` key `bandi.console.token`；**不要写进 URL、日志或回执**。
- **SSE 已修复（TASK-113，v0.1.x 增补）**：`/api/events` 改由 `fetch` 读取 SSE 流并带 `X-Console-Token` 请求头（header 不放 URL/日志），内部读认证下实时推送可正常使用；401 只弹一次 token 框，取消/失败/断流回退前端 15 秒轮询（`自动 15s`）；未登录或未带 token 时仍 15 秒轮询兜底。后端路由与读鉴权未改。
- 只能绑定回环，**绝不能**把客户域名反代到本监听。

### 1.2 客户 Portal-only（客户反向代理唯一应指向的监听）

- 只放行 `/portal/*`（静态页）与 `/api/portal/*`（门户 API）；其余路径（含内部 GET 与写接口）一律 404，**即使请求带着正确的内部 `X-Console-Token`**。
- 不启动内部审批 worker，也不启动 Orca watcher。
- 反向代理规则：
  - 客户域名只允许指向 portal-only 监听（18087）；
  - 路径白名单只放行 `/portal/`、`/portal/*`、`/api/portal/*`；
  - 默认**不回源**内部 Console（18086），不暴露、不转发内部 token；
  - 绑定仍限回环；外网 TLS 由反向代理终结。
- 反代在 TLS 终结时需设置环境变量：
  - `PORTAL_COOKIE_SECURE=1`：强制会话 Cookie 带 `Secure`；
  - 或 `PORTAL_TRUST_PROXY=1`：允许信任 `X-Forwarded-Proto: https` 判断 HTTPS。
  - 启用可信代理开关前，必须确认反向代理会**去掉客户端伪造的 `X-Forwarded-Proto`**（否则可被伪造）。

---

## 2. 构建

前端构建产物不入库（`fde-portal/dist`、`fde-ui/dist` 已被各自的 `.gitignore` 忽略）：

```powershell
cd G:\Agentwork_v2\fde-portal
npm run build
```

```powershell
cd G:\Agentwork_v2\fde-ui
npm run build
```

- `fde-portal/dist` 由 Portal 静态路由提供（`/portal/`）；**启动 portal-only 监听前必须先构建 `fde-portal/dist`**。
- `fde-ui/dist` 由内部 Console 的 `/fde/` 提供，修改 FDE 工作台后重新构建。

---

## 3. FDE 操作（最小 CLI；重型管理台见 §3.4）

入口：`python scripts/fde_portal_admin.py [--data-dir <dir>] [--json] <命令>`。
默认 `data_dir` 为 `<仓库根>/var`（与 Console 一致）。以下命令均可直接复制，尖括号内替换为真实值：

```powershell
# 发布：先只读预览白名单候选，再显式发布
python scripts/fde_portal_admin.py --data-dir <数据目录> release preview <engagement_id>
python scripts/fde_portal_admin.py --data-dir <数据目录> release publish <engagement_id> --published-by <操作员邮箱>

# 邀请：签发 / 列表 / 撤销（raw token 只在 invite_url 中输出一次，不落盘、不进回执）
python scripts/fde_portal_admin.py --data-dir <数据目录> invite issue <engagement_id> --email <客户邮箱> --name <客户姓名> --role client_reviewer
python scripts/fde_portal_admin.py --data-dir <数据目录> invite issue <engagement_id> --email <客户邮箱> --name <客户姓名> --role client_approver --approval-role business
python scripts/fde_portal_admin.py --data-dir <数据目录> invite list <engagement_id>
python scripts/fde_portal_admin.py --data-dir <数据目录> invite revoke <invite_id> --reason <原因>

# 证据可见性：client | internal（只改候选，不自动发布）
python scripts/fde_portal_admin.py --data-dir <数据目录> evidence set-visibility <engagement_id> <evidence_id> --visibility client

# Change Request：列表 / FDE 评估 / 紧急 CR 的 FDE Lead 首签 / 紧急 24h 复盘登记
python scripts/fde_portal_admin.py --data-dir <数据目录> cr list <engagement_id>
python scripts/fde_portal_admin.py --data-dir <数据目录> cr assess <engagement_id> <cr_id> --risk-tier high --impact-analysis "<影响分析>"
# standard 档必须命中版本化预授权目录（--catalog-ref 与 --catalog-version 同时提供）
python scripts/fde_portal_admin.py --data-dir <数据目录> cr assess <engagement_id> <cr_id> --risk-tier standard --impact-analysis "<影响分析>" --catalog-ref <条目id> --catalog-version <目录version>
python scripts/fde_portal_admin.py --data-dir <数据目录> cr emergency-lead <engagement_id> <cr_id> --decision approved --comment "<备注>"
# 紧急变更批准后 24h 内登记复盘（--evidence-ref 至少一个，可重复；不可重复登记/覆盖）
python scripts/fde_portal_admin.py --data-dir <数据目录> cr post-review <engagement_id> <cr_id> --summary "<复盘结论>" --evidence-ref <证据引用> [--evidence-ref <证据引用> ...] [--actor-role fde|fde_lead]

# 状态：已发布 sha 与 readiness
python scripts/fde_portal_admin.py --data-dir <数据目录> status <engagement_id>
```

要点：
- `invite issue` 的 raw token **只出现在本次输出的 `invite_url` 中**，请直接发给客户，不要落盘、不要贴进日志或回执；`invite list` 不会返回 token。
- `evidence set-visibility` 只改候选内容，**不会自动发布**；客户看到的仍是上一次 `release publish` 的快照，需再显式 `release publish` 才生效。
- **存量项目不自动迁移旧快照**：首次对存量 engagement 执行 `release preview` 查看白名单候选 → 确认后显式 `release publish` → 旧批准自然变为 `outdated` → 通知客户重新批准。
- `--json` 可放在子命令前或后，输出机器可读 JSON。

### 3.1 标准 CR 预授权目录

- 文件路径：`<data_dir>/fde/portal/standard-catalog.json`（只读加载，`release preview` / `status` 不会创建它）。
- JSON schema 示例：

```json
{
  "version": "2026.1",
  "entries": [
    { "id": "std-export", "title": "标准导出变更", "enabled": true },
    { "id": "std-auto", "title": "缺省 enabled 条目" }
  ]
}
```

  `version` 为非空字符串；`entries` 为数组，每项 `id` / `title` 为非空字符串、`enabled` 为布尔值（缺省 `true`）；未知字段忽略。
- `cr assess --risk-tier standard` 必须同时提供 `--catalog-ref <id>` 与 `--catalog-version <version>`，且命中目录中 `enabled` 不为 `false` 的条目，才会直接 `approved`（审计记 `change_request_preapproved`，CR 上记录 `catalog_ref` / `catalog_version`）。
- 目录空 / 文件缺失 / 无匹配条目 / 条目 `enabled: false` / `version` 不符 ⇒ 拒绝 standard（`standard_not_preauthorized`，不写盘、不改 CR 状态）；目录文件损坏同样 **fail-closed**（`corrupt`）。
- 旧 CR 不追溯补目录字段或复盘期限；`normal` / `high` / `emergency` 忽略目录参数。

### 3.2 紧急变更 24h 复盘与发布阻塞

- 紧急 CR 经 FDE Lead 首签 + 客户最终批准后，记录 `post_review_due_at`（批准时刻 + 24h）。
- 用 `cr post-review <engagement_id> <cr_id> --summary "<复盘结论>" --evidence-ref <引用> ...` 登记复盘（`--actor-role` 只接受 `fde` / `fde_lead`，缺省 `fde`；`summary` 与至少一条非空 `evidence-ref` 必填）。登记后写 `post_review`（summary / evidence_refs / reviewed_by / reviewed_at），**不可重复登记/覆盖**。
- 超过 `post_review_due_at` 仍未登记复盘：readiness 出现 `emergency_overdue: true` 与 `emergency_post_review_overdue: [cr_id...]`，`next_action` 变为“补紧急变更复盘（逾期）”，FDE UI 在作战台/门禁区显眼显示“紧急变更复盘逾期”及涉及 cr_id；**已放行记录与客户签认（`client_approved`）不撤销**，但阻止进入 Operate 与下一次 `release publish`（HTTP 409 `emergency_post_review_overdue`）。
- 补登记复盘后，readiness 恢复 `ready: true`（客户端已签的前提下），可继续发布/进入运营。
- `release preview` 的 `publish_blockers` 列出逾期阻塞项（`emergency_post_review_overdue:<cr_id>`）；human 输出会列出阻塞项。`release publish` 遇到逾期会给出清晰错误并返回非 0（不打印 traceback）。

### 3.3 内部 HTTP 路由（仅内部 Console，token 保护）

- `POST /api/fde/engagements/{eid}/change-requests/{cr_id}/assess`：新增可选字符串字段 `catalog_ref`、`catalog_version`（缺省 `""`；非字符串 400 `invalid`）；standard 未命中目录返回 409 `standard_not_preauthorized`。
- `POST /api/fde/engagements/{eid}/change-requests/{cr_id}/post-review`：body `summary`（必填非空）、`evidence_refs`（字符串列表，或单个字符串按一条引用；其它类型 400 `invalid`）、`actor_email` 可选（缺省 `fde@local`）；**`actor_role` 固定 `fde`**（不读 body 的 `actor_role`）；成功 200 `{"change_request": ...}`；重复登记 409 `invalid_state`。
- 两个路由（连同 `emergency-lead`）都要求内部 `X-Console-Token`（缺/错 401）；portal-only 监听下即使带正确 token 也一律 404。
- 写流水 `fde.cr.post_review` 成对记 started/ok/error，不记 summary / evidence 正文 / 邮箱 / token。
- **TASK-114 新增（仅内部 Console，token 保护；portal-only 一律 404）**：
  - `GET /api/fde/engagements/{eid}/portal/preview`：只读发布预览（`published` / `candidate_sha256` / `changed` / `candidate` / `publish_blockers`），不写指针/快照。
  - `GET /api/fde/engagements/{eid}/invites`：邀请列表（`{engagement_id, invites}`，仅 metadata，无 token / token_hash / invite_url）。
  - `POST /api/fde/engagements/{eid}/invites`：body `email`、`name`、`role` ∈ `client_reviewer|client_approver`、`approval_role` ∈ `""|business|risk`（reviewer 必须空）、可选 `ttl_hours`（默认 24，>0）、`created_by`（缺省 `fde@local`）、`portal_base_url`（缺省 `http://127.0.0.1:18087`，只作 URL 字符串拼接，须 http/https、无凭据/query/fragment）。成功 200：邀请 metadata + `invite_url`（`<base>/portal/?token=<urlencoded raw>`，**仅此一次**）。坏值 400 `invalid` / `role_invalid` / `approval_role_invalid`。写流水 `fde.invite.issue` 只记 metadata。
  - `POST /api/fde/engagements/{eid}/invites/{invite_id}/revoke`：body 可空 `{actor_email?, reason?}`；成功 200 返回邀请 metadata（含 `revoked_at`），连带撤销其会话；邀请不存在或不属于该 engagement → 404。写流水 `fde.invite.revoke`。
  - `POST /api/fde/engagements/{eid}/evidence/{evidence_id}/visibility`：body `{visibility: "client"|"internal", actor_email?}`；成功 200 `{"evidence": ...}`；**只改候选，不自动发布**。坏值 400，不存在 404。写流水 `fde.evidence.visibility`。
  - 既有 `POST /api/fde/engagements/{eid}/portal/publish` 行为不变；blocker 时 409 `emergency_post_review_overdue`。
- **TASK-115 新增（仅内部 Console，token 保护；portal-only 一律 404）**：
  - `GET /api/fde/engagements/{eid}/change-requests`：CR 列表（只读；返回 `{engagement_id, change_requests}`，与 CLI `cr list --json` 同 shape；engagement 不存在 → 404；不写任何业务文件/审计/流水）。三个 CR action 路由（`assess` / `emergency-lead` / `post-review`）为既有路由，复用不改内核：actor_role 固定（assess=fde、emergency-lead=fde_lead、post-review=fde），body 不接受 actor_role 提权。

- **TASK-117 新增（仅内部 Console，token 保护；portal-only 一律 404；全部只读 GET）**：
  - `GET /api/fde/templates`：Template Catalog 列表（只读）。可选白名单 query：`level`（`pattern` / `accelerator` / `certified_solution`，其它值按精确匹配过滤 → 空列表）、`owner`（精确匹配）、`customer`（匹配成功复用证据的 `customer_ref`）、`eligible_only`（`1/true/yes/on` 或 `0/false/no/off`，缺省 false；其它值 400 `invalid`）；未知参数忽略。返回 200 `{"items": [...], "count": N}`，`items` 与 `v2.fde.template_store.list_templates` 条目同形（含 `eligible` / `blocked_reasons` / `successful_reuses` / `distinct_customers` / `required_*` / `feedback_ref_count` / `path`），按 `(template_id, version)` 稳定升序。目录不存在 → 空列表 200（不创建目录）；损坏文件 → 409 `catalog_corrupt`（固定文案，不吐栈、不回显正文）；其它存储错误 → 500 `catalog_read_error`。
  - `GET /api/fde/templates/{template_id}/{version}`：单模板版本详情（只读；路径段 `unquote` 后直接走 `template_store.get_template` 的 sha256 映射，不拼文件路径）。返回 200 `{"template": <保存的原始 JSON>, "report": <evaluate_template 结果>}`；不存在 404 `not_found`；参数非法 400 `invalid`；损坏 409 `catalog_corrupt`。
  - 两个路由**不写任何文件/不写审计流水/不改 level/不自动认证/不提供 POST 写接口**；响应与错误不含 token 或模板正文。
  - 保存模板仍只走 CLI：`python scripts/fde_templates.py save <file>`（见 `docs/fde-template-catalog-store.md`）。

### 3.4 FDE 重型管理台（内部工作台 `/fde/` 管理页，TASK-114 第一片）

内部 Console 的 FDE 工作台（`/fde/`）rail 新增「05 管理」（页签「管理」），针对当前选中 Engagement 提供三块面板；**仅内部 Console 可访问**，所有写操作走既有 `X-Console-Token` 闸，401 时仍弹 token 输入框。rail 脚标为 `LOCAL / INTERNAL · TOKEN-GATED`。

- **RELEASE**：进入页面自动只读预览（`GET .../portal/preview`），显示当前已发布 sha / 发布时间 / 发布人、候选 sha、是否有变化、`publish_blockers`；「刷新预览」重新读取；「发布到客户 Portal」必须人工点击并在 `window.confirm` 中确认后调用既有 `POST .../portal/publish`；有 blocker 时按钮禁用（后端仍 409 兜底）；**绝不自动发布**。
- **INVITATIONS**：表单 email / name / role（client_reviewer / client_approver）/ approval_role（reviewer 时禁用并清空）/ ttl_hours（默认 24）→「签发邀请」。成功后**只在当前页面组件内存中**以只读 `<textarea>` 显示一次性 `invite_url`，文案提示「只显示一次，刷新/切走后不再显示，请立即发送；不要写入仓库/日志/聊天」；链接不写 localStorage / sessionStorage / cookie / URL / console（仅内部 token 继续用既有 `bandi.console.token` 键）。点「刷新列表」、撤销、切换项目或刷新页面后一次性链接清空。列表显示 email / name / role / approval_role / 状态（未使用 / 已使用 / 已过期 / 已撤销）/ 过期时间 / invite_id；未撤销且未使用的行有「撤销」按钮（`window.confirm` 后调用 revoke → 刷新列表）。提交中防重复点击；错误只显示安全 `code: message`。
- **EVIDENCE VISIBILITY**：列出证据 kind / evidence_id / 可见性 / 是否失效 / AC；「设为 internal」「设为 client」按钮（已处于该值或已失效时禁用）；成功提示明确「仅候选；需到 Release 显式发布才进入客户 Portal 当前版本」，**不自动发布**。
- **CHANGE REQUESTS（TASK-115，第二片）**：管理页同上新增 `CHANGE REQUESTS` 面板（针对当前选中 Engagement）：
  - 只读列出 CR：`title` / `cr_id` / `status`（requested / pending_approval / approved / rejected）/ `risk_tier` / `assessed_by` / `impact_analysis` / 复盘期限与是否已复盘/逾期 / 目录信息 / 签批步骤；`刷新 CR 列表` 重新读取；错误只显示安全 `code: message`。
  - 选中一条 CR 后显示操作区（切换到另一条 CR 会清空上一次提示/错误，不自动提交）：
    - **FDE 评估**：risk_tier（standard / normal / high / emergency）+ impact_analysis（必填）+（standard 时显示）catalog_ref / catalog_version → 既有 `POST .../assess`。standard 需命中预授权目录，否则后端 409 `standard_not_preauthorized`；其它档进入待客户批准。**FDE 评估不自动批准客户 CR**；仅 `requested` 状态可提交（按钮禁用 + 后端校验）。
    - **紧急 Lead 首签**：仅当选中 CR 的 `risk_tier === emergency` 时显示；decision（approved / rejected）+ comment；提交前 `window.confirm` 明确「以 FDE Lead 身份记录首次签批，不代表客户决定」→ 既有 `POST .../emergency-lead`。后端固定 `actor_role=fde_lead`，UI 不提供客户身份选项；仅 `pending_approval` 且尚无 `fde_lead` 步骤时可用（后端仍校验 wrong_step / self_approval / already_decided）。
    - **紧急复盘登记**：仅 emergency CR 显示；summary（必填）+ evidence_refs（textarea，按换行/逗号拆分、去空、去重为 `string[]`，允许传空数组由内核拒绝）→ 既有 `POST .../post-review`。后端固定 `actor_role=fde`；仅已批准且带 24h 复盘期限、未登记过复盘的 emergency CR 可登记（重复登记后端 409）；**复盘为内部记录，不替代客户审批**，不自动登记。
  - 所有写操作提交中防重复提交；只读 `GET .../change-requests` 用于列表刷新。**本片不含**客户 Portal 的 CR 决策/上传/截图。
  - 权限提醒：以上全部仅内部 Console（`X-Console-Token` + 内部监听）；FDE 评估、Lead 首签、复盘登记都不能代替客户在 Portal 的批准决定，也不得在 UI 或请求体冒充客户身份（`actor_role` 由后端固定，body 传入也会被忽略）。
- **TEMPLATES（TASK-117，第三片）**：同一管理页新增 `TEMPLATES` 面板（**全局模板目录，只读**，不依赖当前选中 Engagement）：
  - 进入管理页时只读加载 `GET /api/fde/templates`；`刷新模板` / `应用过滤` 重新读取；加载中/空状态明确（空状态提示「尚无模板（用 scripts/fde_templates.py save 导入）」）；错误只显示安全 `code: message`。
  - 列表列：name、`template_id`、`level`（含中文标注）、`version`、`owner`、`measured_at`、`eligible` badge（`eligible=true（契约评估合格）` / `eligible=false（未满足契约门禁）`）、`blocked_reasons`、复用统计（`successful_reuses` / 不同客户 `distinct_customers` / 回流引用 `feedback_ref_count`）。**`eligible` 是契约级评估（`evaluate_template`），不等于人工认证 / 对外承诺**；`eligible=false` 的 certified 不会被显示成已认证/合格。
  - 基本过滤：`LEVEL` / `OWNER` / `CUSTOMER` / `ELIGIBLE_ONLY`（4 个白名单 query，调后端过滤，不改数据）。
  - `查看详情`：只读调用 `GET /api/fde/templates/{template_id}/{version}`（`encodeURIComponent` 拼路径），展示 `report` 摘要、`blocked_reasons`、`limitations` 与原始模板 JSON（`<pre>{JSON.stringify(...)}</pre>` 安全转义，不使用 `dangerouslySetInnerHTML`）；原始模板只放组件内存，不写 localStorage / sessionStorage / cookie / URL / console。
  - **纯只读**：面板没有任何保存 / 认证 / 升级 / 发布按钮，也没有 POST 调用；保存模板仍用 CLI。不改 level、不伪造复用证据。

---

## 4. 验证命令

```powershell
# 单元全量
.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider

# 全仓测试
.venv/Scripts/python.exe -m pytest tests/ -q -p no:cacheprovider

# TASK-114 重型管理台：后端路由 + 前端静态守护（定向）
.venv/Scripts/python.exe -m pytest tests/unit/test_console_fde_admin.py tests/unit/test_fde_ui_admin.py -q -p no:cacheprovider
# TASK-115 CR 管理：列表 GET + 既有三类 action + UI 静态守护（定向）
.venv/Scripts/python.exe -m pytest tests/unit/test_console_fde_cr.py tests/unit/test_fde_ui_admin.py -q -p no:cacheprovider
# TASK-117 Template Catalog 只读 API + UI 静态守护（定向）
.venv/Scripts/python.exe -m pytest tests/unit/test_console_fde_templates.py tests/unit/test_fde_ui_admin.py -q -p no:cacheprovider
```

- 集成测试会自动挑选可用的 Java（可用环境变量 `M1_JAVA` 覆盖为 java.exe 绝对路径）；M1 class 要求 **Java 21+**，版本不满足会直接报错而不是静默回落。
- 真实 Chrome / Edge E2E：

```powershell
.venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s
# Go-Live OTP 前端入口（TASK-113，v0.1.x 增补；本地假 SMTP 只绑 127.0.0.1，不打印 raw OTP）
.venv/Scripts/python.exe -m pytest tests/e2e/test_portal_otp_browser.py -q -p no:cacheprovider -s
# FDE 工作台门禁展示（TASK-104）
.venv/Scripts/python.exe -m pytest tests/e2e/test_fde_gates_browser.py -q -p no:cacheprovider -s
# FDE 重型管理台第一片（TASK-114：预览/发布、邀请一次性链接、证据可见性；不打印 raw invite token）
.venv/Scripts/python.exe -m pytest tests/e2e/test_fde_admin_browser.py -q -p no:cacheprovider -s
# FDE 重型管理台第二片（TASK-115：CR 面板：评估 / 紧急 Lead 首签 / 紧急复盘；不打印 raw token）
.venv/Scripts/python.exe -m pytest tests/e2e/test_fde_cr_admin_browser.py -q -p no:cacheprovider -s

# FDE 管理台 TEMPLATES 面板（TASK-117：Template Catalog 只读展示，过滤/详情；不打印 raw token）
.venv/Scripts/python.exe -m pytest tests/e2e/test_fde_templates_browser.py -q -p no:cacheprovider -s
```

需要本机有 Chrome/Edge 与 Node；环境不满足时会明确 skip（并给出原因），不会假绿。

---

## 5. 本机已配置能力与仍未完成项

### 5.1 本机已完成配置（凭据只在本地 gitignored 位置，不入库）

- **Portal 真实 SMTP（TASK-109 接入；2026-12-21 阿里云 DirectMail 真实外发已验收）**：`smtp_ready` 由 `PORTAL_SMTP_*` 合法配置派生；旧开关 `PORTAL_SMTP_READY` 已废弃、不再读取。**未配置或配置非法时 fail-closed 仍然成立**：Go-Live 批准按钮禁用并提示“OTP 通道未配置”，后端返回 `503 smtp_not_configured`（OTP 申请与批准均如此）。本机配置在 gitignored 的本地 secret/env（如 `var\secrets\aliyun-directmail.json`），**文档不写任何密码或密钥值**。详见 [`docs/fde-mail-adapter.md`](fde-mail-adapter.md) 与 [`docs/fde-aliyun-directmail-setup.md`](fde-aliyun-directmail-setup.md)。
- **上传扫描器（TASK-110 接入）**：`_scanner` 按 `PORTAL_SCANNER_*` 派生 ClamAV 扫描器；**默认关闭**，未配置/配置非法时 fail-closed（上传记录标 `failed`、不可下载），绝不自动 `clean`。本机已安装 ClamAV 1.5.5（`E:\ClamAV\clamscan.exe`，病毒库 `E:\ClamAV\database`），并以环境变量接入 Portal 上传扫描；真实 `clamscan` 每次约 17–18s，启用时按需调整 `PORTAL_SCANNER_TIMEOUT_SECONDS`（上限 120）。详见 [`docs/fde-scanner-adapter.md`](fde-scanner-adapter.md)。
- **本机启动 helper（仅本机存在，不提交）**：`var\secrets\start_console_with_aliyun.ps1` 会加载 SMTP 与 ClamAV 环境并重启 18086 控制台/watchdog。机器重启或控制台停止后运行该 helper（或按上文变量名手工设置 env）；**不要把里面任何值复制进仓库、日志、回执或聊天**。
- **状态自查**：`GET /api/portal/engagement` 顶层 `smtp_ready`（布尔）；适配器的安全诊断只返回布尔/计数，不返回密码、地址原文或 argv 原文。
- **Portal Go-Live OTP 前端入口（v0.1.x 已接入，TASK-113）**：`smtp_ready=true` 时客户 Approver 在 Requests 页点击“发送邮箱验证码”→ 查收邮件 → 手动输入 6 位数字验证码 → “以业务/风险批准人身份批准 Go-Live”调用既有 `/api/portal/approvals/go-live`；`smtp_ready=false` 时按钮禁用并提示“OTP 通道未配置”（fail-closed）。challenge_id 与验证码只存在页面组件内存，不写 localStorage/sessionStorage/cookie/URL/console/日志；快照/会话/审批身份/通道状态变化时自动清零；不自动替用户输入或重试。
- **FDE 重型管理台第一片（TASK-114）**：内部工作台 `/fde/`「管理」页已提供 Release 预览/显式发布、客户邀请签发（一次性链接仅内存显示）/列表/撤销、证据可见性切换（不自动发布）；见 §3.4。
- **FDE 重型管理台第二片（TASK-115）**：同一「管理」页新增 CHANGE REQUESTS 面板（只读列表 + FDE 评估 + 紧急 Lead 首签 + 紧急复盘登记，复用既有 POST 路由与内核规则；见 §3.4）。
- **FDE 管理台 TEMPLATES 面板 + 模板目录只读 API（TASK-117）**：内部 Console 新增 `GET /api/fde/templates` 与 `GET /api/fde/templates/{template_id}/{version}`（token 保护、portal-only 404、只读）；同一「管理」页新增 TEMPLATES 只读面板（列表 / 过滤 / 详情 / blockers；无保存或自动认证入口）；保存仍走 `scripts/fde_templates.py save`；见 §3.3–3.4。

### 5.2 仍未启用 / 未完成（不要描述成已完成）

- **生命周期**：TASK-118 起 Portal 的 AC / Go-Live 新签认写入事件账（`signoff.recorded`，`evidence_ref=portal-approval:<approval_id>`），FDE API / Portal 客户视图 `lifecycle` 经双投影安全选源：仅当事件账合法非空且事件阶段与 legacy 阶段一致时选 `event_log`，否则 legacy 兜底（无账 / 空 / 损坏 / 不一致），损坏经内部 detail 的 `lifecycle_shadow` 暴露；证据 / CR / 交接 / phase 推进仍未接事件账写入，存量旧 approvals 不自动补录、旧数据未迁移（见 `docs/fde-event-ledger-portal.md`）。
- **核心索引顾问**：仅完成自包含合成基准实验（14 条合成用例 + 10 条负例；`evidence_level=synthetic_only`、`l3_acceptance=false`、`dba_reviewed=false`，见 [`docs/fde-index-advisor-experiment.md`](fde-index-advisor-experiment.md)）、L3 脱敏回放入场包校验/导入（`l3_acceptance` 恒为 `false`，见 [`docs/fde-l3-replay-intake.md`](fde-l3-replay-intake.md)），以及开发阶段的**本地模拟 PostgreSQL 18.1 + 真实 EXPLAIN synthetic 基准**（`scripts/fde_sim_pg.py`；产物在 gitignored 的 `var/fde-sim-pg/`、`var/fde-sim/`；`source=synthetic`、`l3_acceptance=false`、`dba_reviewed=false`，见 [`docs/fde-simulated-postgres-replay.md`](fde-simulated-postgres-replay.md)）。**真实 L3 / 真实历史脱敏数据、独立 DBA ground truth 与复核、反事实 EXPLAIN 仍未做、不得冒充；模拟库不是生产数据库。**
- **Template Catalog**：契约内核 + 版本化持久化存储 + 最小 CLI（TASK-116）+ 内部 Console 只读 API 与 FDE 管理页只读 TEMPLATES 面板（TASK-117）已完成；**未接事件账 / 未接客户 Portal、保存仍仅 CLI、不自动认证/不改 level**。
- **FDE 重型管理台**：已含三片——TASK-114（release 预览/发布、客户邀请、证据可见性）、TASK-115（Change Request 列表 / FDE 评估 / 紧急 Lead 首签 / 紧急复盘登记）、TASK-117（TEMPLATES 只读面板）。
- **事件账**：Portal 新 AC / Go-Live 签认已接（TASK-118，见上）；**证据 / CR / 交接 / phase 推进仍未接**；**真实 L3 / 独立 DBA 未做**。
- **存量 Portal 数据**：未做自动迁移；存量 engagement 首次发布见 §3 的 `release preview` → `release publish` 流程。
- ~~**SSE**：内部读认证开启后 `/api/events` 401，实时推送退化为前端 15 秒轮询~~ → **v0.1.x 已补（TASK-113）**：Console 改为 fetch 流 + `X-Console-Token` 请求头，内部读认证下实时可用；未认证/401 取消/断流仍 15 秒轮询兜底（见 §1.1）。
- **真实部署前安全配置复核**：SMTP 密码轮换、密钥从本机 gitignored 文件迁到部署环境受控密钥管理、ClamAV 病毒库更新与扫描器启用决策仍未做。

以上未启用能力遇到对应提示按现状处理，不要绕过或手工放宽。

---

## 6. 数据与备份

默认数据目录：`<仓库根>/var`（可用 `--data-dir` 指定）。与 Portal 相关的关键文件：

| 路径（相对 `data_dir`） | 说明 |
|---|---|
| `fde/engagements/<eid>/portal/current-release.json` | 当前发布指针（已发布快照 sha、发布时间、发布人） |
| `fde/engagements/<eid>/portal/snapshots/<sha>.json` | 已发布快照（不可变，已存在不覆盖） |
| `fde/engagements/<eid>/portal/approvals/` | 客户审批记录（每条决定一份，不改旧记录） |
| `fde/portal/invites/<invite_id>.json` | 客户邀请（仅 `token_hash`，无 raw token） |
| `fde/portal/audit.jsonl` | Portal 审计（append-only） |
| `fde/portal/audit-outbox/` | 待补写审计事件（原子写，成功后删除） |

- **不要手工编辑**审计文件、发布指针或快照文件；发布、可见性与 CR 管理（评估 / 紧急 Lead 首签 / 紧急复盘）一律走 `fde_portal_admin.py` 或内部工作台「管理」页（TASK-114 / TASK-115）；模板保存走 `scripts/fde_templates.py save`（TASK-116）。
- 备份时保留**整个 `data_dir`**；其中可能含客户数据与证据文件，按数据分级要求保管与传输。`var\secrets\` 另按本机密钥纪律管理，**不进备份仓库/不入库**。
- 恢复时整体还原 `data_dir`，不要只挑单个 JSON 文件拼接。
