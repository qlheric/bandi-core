# TASK-088　CR 新口径操作面：FDE CLI/内部路由/FDE UI/运维手册（用户已拍板）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：CLI/路由/portal-only 112 passed；CR/Portal/FDE 150 passed；fde-ui 构建成功） |
| **_Boundary:**（只许动） | `v2/portal/admin.py`、`scripts/fde_portal_admin.py`、`v2/console/server.py`、`fde-ui/src/types.ts`、`fde-ui/src/App.tsx`、`docs/fde-portal-runbook.md`、`tests/unit/test_fde_portal_admin.py`、`tests/unit/test_cr_internal_routes.py`、`tests/unit/test_portal_only.py`、`tests/unit/test_cr_policy_surface.py`（新增）、`.handoff/outbox/RESULT-088.md`；另允许忽略的 `fde-ui/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-087 已验收（`f66ea94`）；用户已批准 D-064 推荐口径 |
| **_Commit:_**（对应提交） | d1885ce |

## 1. 目标

把 TASK-087 的 CR 新口径接通到 FDE 实际能用的操作面与内部可见状态：CLI 支持 `--catalog-ref/--catalog-version` 与 `cr post-review`；内部 HTTP 路由透传目录参数、新增 post-review 路由、错误码 409、发布逾期 409；FDE Workspace 区分“客户已签但复盘逾期”（不把逾期显示成客户没签字）；runbook 写清目录 schema/复盘命令/逾期后果。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `77cb373`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改 TASK-087 的内核语义（除非发现 bug 需在回执标明）。不改客户前端 `fde-portal`。

### A. `v2/portal/admin.py`

1. `assess_change_request_as_fde(...)` 增加可选 `catalog_ref: str = ""`, `catalog_version: str = ""` 并传给内核；仍固定 actor_role="fde"。错误/非字符串由内核或显式校验按 invalid 处理。
2. 新增 `record_emergency_post_review(data_dir, *, engagement_id, cr_id, summary, evidence_refs, actor_email="fde@local", actor_role="fde", now=None)`：只允许 actor_role fde/fde_lead（其余 forbidden）；调用内核 `record_post_review`；返回 ChangeRequest。只读/写边界沿用内核。
3. `release_preview(...)` 增加 `publish_blockers: list[str]`（来自 `change_requests.emergency_post_review_state` 的 overdue：如 `"emergency_post_review_overdue:<cr_id>"`；可加 `now=None` 可选用于测试）；其它返回结构保持兼容。`publish_release` 直接用快照内核（逾期抛 SnapshotError 由 CLI/route 呈现）。
4. 其它已有命令/行为不变。

### B. `scripts/fde_portal_admin.py`

5. `cr assess` 新增 `--catalog-ref`、`--catalog-version`（默认 ""）并传给 admin；human/JSON 输出保持。
6. 新增子命令 `cr post-review <engagement_id> <cr_id> --summary TEXT --evidence-ref REF [--evidence-ref REF ...] [--actor-email fde@local] [--actor-role {fde,fde_lead}]`（`--evidence-ref` 可重复/`action="append"`，至少一个）；调用 admin.record_emergency_post_review；成功输出 CR JSON/human 摘要；错误非 0 无 traceback。
7. `release preview` 显示 publish_blockers（JSON 字段已有；human 输出列出逾期阻塞项，若无显示“无”或省略）。`release publish` 遇到 `emergency_post_review_overdue` 给清晰错误+非 0（不打印 traceback）。
8. `cr list` 的 JSON 已自动含新字段；human 摘要可简要显示 emergency 的 due/是否已复盘（可选），但不要回显任何敏感内容。
9. `--help` 更新列出新选项/新子命令。

### C. `v2/console/server.py`

10. `_serve_fde_cr_action` 路由支持 verbs `assess | emergency-lead | post-review`（路径 `/api/fde/engagements/{eid}/change-requests/{cr_id}/post-review`，内部 token 闸之后、portal-only 仍 404）：
    - `assess`：新增可选 string 字段 `catalog_ref`、`catalog_version`（缺省 ""；非字符串 400 invalid）传 admin/kernel；现有字段规则保持。
    - `post-review`：body `summary`（str 必填非空由内核校验）、`evidence_refs`（字符串 list，或单个 str 按一条引用；其它类型 400 invalid）、`actor_email` 可选默认 `fde@local`；**actor_role 固定 `"fde"`**（不读 body 的 actor_role）；调用 `portal_cr_mod.record_post_review(...)`；成功 200 `{"change_request": cr.as_dict()}`。
    - 错误映射表 `_FDE_CR_HTTP_STATUS` 增加 `standard_not_preauthorized: 409`；`invalid`/`invalid_state`/`forbidden`/`not_found` 等既有映射保持。
    - 写流水 action `fde.cr.post_review` 成对 started/ok/error（不记 summary/evidence 正文/邮箱/token）；输入类型非法先 400 invalid 且流水闭环。
11. `_serve_fde_portal_publish`：捕获 `SnapshotError` code `emergency_post_review_overdue` → HTTP 409 `{"error":{"code":"emergency_post_review_overdue","message":...}}`；不写指针/快照；其它既有映射保持。
12. `tests/unit/test_portal_only.py` 的内部写路径列表加入 post-review 路由（portal-only + 正确内部 token 仍 404、不落盘）。

### D. `fde-ui`（内部分析工作台）

13. `types.ts` 的 `Readiness` 增加：`emergency_post_review_pending: string[]`、`emergency_post_review_overdue: string[]`、`emergency_overdue: boolean`。
14. `App.tsx`：
    - 客户签认展示（Overview 的 `SIGN-OFF`、Handover 的“客户 owner 签字”/GO-LIVE 区）改用 `readiness.client_approved`（实际是否双签），**不要因 `ready=false`（复盘逾期）显示客户未签**；
    - 当 `readiness.emergency_overdue` 为 true，在 Overview/Gate 或 GO-LIVE 区显眼显示逾期提示（含“紧急变更复盘逾期”文案与涉及 cr_id 列表），让操作员知道“阻止进入 Operate/下一次发布、已放行不撤销”；不重做布局、不加依赖；
    - 原有 readiness/next_action 显示保留。`npm run build` 成功。

### E. `docs/fde-portal-runbook.md`

15. 在现有运维手册中合理增补（不要重复堆叠，保持可读）：
    - 标准 CR 预授权目录：路径 `<data_dir>/fde/portal/standard-catalog.json`；JSON schema 示例（version/entries id/title/enabled）；空/缺/无匹配/disabled 拒绝 standard；`cr assess ... --risk-tier standard --catalog-ref ... --catalog-version ...` 示例；目录损坏 fail-closed；旧 CR 不补目录/due。
    - 紧急 CR：最终批准后 24h `post_review_due_at`；`cr post-review ... --summary ... --evidence-ref ...` 登记；超时 readiness `emergency_overdue`、next_action “补紧急变更复盘（逾期）”、FDE UI 显示复盘逾期、**不撤销已放行**，阻止进入 Operate 与下一次 `release publish`；补复盘后恢复；`release preview` 显示 publish_blockers。
    - 新 HTTP 内部路由说明（post-review + assess 支持 catalog 字段，token 保护）。

### F. 测试

16. 更新/扩展 `tests/unit/test_fde_portal_admin.py`：CLI/admin standard 无目录失败（exit 非0）不写状态；合法目录+ref/version 成功 approved 且字段落盘；合法目录错误 ref/version 被拒；emergency 评估/Lead/客户批准后 due；CLI `cr post-review` 成功并清 overdue、重复登记失败；`release preview` blockers 展示（用 now 注入）；`release publish` 逾期失败并给错误（可经 admin/kernel 时间注入后调 CLI? CLI 用真实 now，可构造 due 过期 CR 后用 CLI 测；见实际可行实现）；`cr list` JSON 含新字段。
17. 更新/扩展 `tests/unit/test_cr_internal_routes.py`：原 `test_assess_standard_preauthorized` 改为带 catalog 字段成功 200；无目录/缺字段 → 409 `standard_not_preauthorized`；`post-review` 无内部 token 401、仅 Portal Cookie 401、带 token 成功 200 且审计/字段正确、重复 409 invalid_state、非列表 refs 400、portal-only 404；`_FDE_CR_HTTP_STATUS` 409 映射；publish 逾期 409 路径可测（可通过先建逾期 CR 后请求 publish 或等价真实设置，注意不要改生产时钟）。
18. 新 `tests/unit/test_cr_policy_surface.py`：静态/接口守护——CLI `--help` 含 `--catalog-ref/--catalog-version/post-review`；runbook 含目录 schema 与 post-review/24h/不撤销说明；`fde-ui/src/types.ts` 有 3 新字段；`App.tsx` 使用 `client_approved`/`emergency_overdue` 且不再仅以 `readiness.ready` 判客户未签；portal-only 列表含新路径（若已由 test_portal_only 覆盖可只做其余）。
19. 旧测试更新仅为新契约必要项，不删弱；`fde-ui` 构建成功。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新操作面 + CLI/路由/portal-only | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_cr_policy_surface.py tests/unit/test_fde_portal_admin.py tests/unit/test_cr_internal_routes.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 2 | CR/Portal/FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_cr_policy.py tests/unit/test_portal_change_requests.py tests/unit/test_fde_api.py tests/unit/test_portal_http.py tests/unit/test_portal_readiness.py -q -p no:cacheprovider` | 全绿 |
| 3 | FDE UI 构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build` | exit 0 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 TASK-087 内核既有规则/不撤销已放行/不自动补旧 CR；不改客户前端 `fde-portal`；不改 admin 其它已有命令语义；不放宽既有测试断言。
- 不把 raw token/OTP/key 写代码/日志/回执；post-review summary/evidence_refs 不写写入流水（只存 CR 文件与内核审计元数据）。

## 5. 回滚

回退 Boundary 到 `77cb373` 并删除新测试/回执；数据字段有默认值，旧 CR/旧发布不受影响。

## 6. 回执要求

写 `.handoff/outbox/RESULT-088.md`：探针/基线、改动文件+关键 diff、§3 命令真实完整输出、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
