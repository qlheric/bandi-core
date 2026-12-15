# TASK-069　Client Portal 批准快照与 OTP 绑定修复（P0）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：核心 101 passed；FDE+Portal 286 passed；前端构建成功） |
| **_Boundary:**（只许动） | `v2/portal/http_api.py`、`v2/portal/approvals.py`、`v2/portal/otp.py`、`v2/portal/snapshots.py`、`fde-portal/src/api.ts`、`fde-portal/src/App.tsx`、`fde-portal/src/types.ts`、`tests/unit/test_portal_approvals.py`、`tests/unit/test_portal_http.py`、`tests/unit/test_portal_static.py`、`.handoff/outbox/RESULT-069.md`；另允许被 `.gitignore` 忽略的构建产物 `fde-portal/dist/**`（不提交） |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、本仓 `.venv/Scripts/python.exe -m pytest`、`fde-portal` 下 `npm run build`；不得 commit/push、不得联网装包、不得调其它 agent、不得改 `~/.claude/settings.json` |
| **_Depends:_**（依赖） | `f652144`（评审文档 HEAD；实现与 `8977ac4` 相同） |
| **_Commit:_**（对应提交） | 7958824 |

## 1. 目标

把批准从“服务端现场封存当前内容后替客户签”改为“客户提交自己审阅过的快照 SHA，服务端只验不接受代换”，并把 OTP 绑定到同一快照、步骤、邮箱；补上损坏快照不被覆盖、Go-Live 历史过期可显示、前端回传 snapshot SHA。只修这些阻断项，不扩大 Portal 功能。

## 1.5 基线（开工第一件事）

在项目根 `G:\Agentwork_v2` 先跑并贴入回执：

```powershell
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

已知基线：HEAD `f65214445ad141d67ff223d9e5a74b8ef45921d0`；未跟踪 `fde-portal/review-receipts/receipts.jsonl` 是既有文件，**绝对不许读取、修改、删除或提交**。开工前 FDE+Portal 8 个测试文件实测 `267 passed`。

## 2. 范围

只许改 `_Boundary:` 列出的文件。测试必须更新到新契约，**不许删测试或放松断言来变绿**；本项目旧测试中不传 snapshot/step 的 OTP 调用要按新必填参数补齐。不得改 `v2/portal/models.py`、`v2/portal/auth.py`、`v2/portal/change_requests.py`、`v2/portal/uploads.py`、`v2/console/**`、`fde-ui/**`、文档或 `.gitignore`。

## 2.5 契约

### A. GET 给出审阅版本，POST 只接受同一版本

1. `GET /api/portal/engagement` 的顶层响应新增 `snapshot_sha256`（小写 64 位 hex），必须等于 `portal_snapshots.current_snapshot_sha(data_dir, engagement_id)`。其余既有键保持。
2. `POST /api/portal/approvals/ac`：请求体必须带字符串 `snapshot_sha256`，原样传给 `portal_approvals.approve_ac`。**删除 `_route_ac` 里的 `seal_snapshot`**，路由不得再自行封存“当前”替代客户提交的版本。缺失、空、格式不对或与当前内容不一致，都按 `SnapshotStale` 映射为 HTTP 409 `{"error":{"code":"snapshot_stale",...}}`；不得写批准记录、不得写新快照文件。
3. `POST /api/portal/approvals/go-live`：同样必须带 `snapshot_sha256` 并原样传 `approve_go_live`，**删除 `_route_go_live` 里的 `seal_snapshot`**。缺失/过期 → 409 `snapshot_stale`，且应在 SMTP 503 判断之前先返回 409（即没有有效快照时不能靠 SMTP 状态绕过）。
4. 内核 `_require_current` 仍允许在“提交 SHA == 当前内容 SHA”后把该快照封存留档；但任何不匹配、缺失必须在 `seal_snapshot` 之前抛 `SnapshotStale`，不得写盘。不要改成无条件自动通过。
5. `_go_live_view(data_dir, engagement_id, current_sha, names)` 修“永不 outdated”：先看当前 SHA 的 Go-Live 记录；若没有当前记录但历史上有 Go-Live 记录，取最近一条历史记录所属的 `snapshot_sha256`（按 `list_approvals` 的 `(created_at, approval_id)` 顺序取最后一条），用 `go_live_status(snapshot_sha256=历史SHA, current_sha256=current_sha)` 返回 `state="outdated"`、`current=False`，并显示该历史快照的 business/risk；若连历史都没有，仍返回当前 SHA 的 `pending_business`。`go_live.snapshot_sha256` 是“当前正在展示的批准所属快照”；顶层 `snapshot_sha256` 永远是当前客户版本。前端提交必须用顶层 SHA，不要用可能指向旧历史的 `go_live.snapshot_sha256`。

### B. 损坏快照不可被重新封存覆盖

`seal_snapshot` 在同一 SHA 文件已存在时：
- 文件能解析为合法对象且 payload 哈希等于目标 SHA → 原样返回旧记录（保持 `captured_at` 不变）；
- 文件存在但读不出/JSON 损坏/缺 payload/哈希不符 → 抛 `SnapshotError("corrupt", ...)`；**绝不 `_write_json` 覆盖**，原文件字节必须逐字节保留。恢复必须走显式流程，不在本单加恢复功能。

### C. OTP 绑定快照 / 步骤 / 邮箱

1. `otp.request_otp(data_dir, *, engagement_id, email, snapshot_sha256, step, now=None)` 与 `otp.verify_otp(data_dir, *, challenge_id, code, engagement_id=None, email=None, snapshot_sha256, step, now=None)` 新增必填 `snapshot_sha256`、`step` 关键字参数；`step` 只能是 `"business"` 或 `"risk"`（常量放 otp.py 或 approvals.py 均可）；`snapshot_sha256` 必须是 64 位小写 hex，否则 `OtpError("invalid", ...)`。
2. OTP 挑战记录新增 `snapshot_sha256` 与 `step`；`verify_otp` 必须校验这两个字段与传入完全相等，同时继续校验 engagement_id、email、purpose；不匹配抛 `OtpError("mismatch", ...)`，不消费、不计错误次数。旧的没有绑定字段的挑战不能被新契约通过（按 mismatch 处理）。
3. `approvals.request_go_live_otp(data_dir, *, engagement_id, email, snapshot_sha256, step, now=None)`：
   - 在 `store.LOCK` 内验证 `snapshot_sha256 == current_snapshot_sha(...)`，否则 `SnapshotStale`；不 seal；
   - 验证该快照上 Go-Live 当前状态：已 rejected → `already_rejected`，已双签 → `already_approved`，当前应签步骤由已有 business/risk 记录推导；`step` 不符 → `wrong_step`；risk 步骤邮箱若等于 business 批准邮箱 → `same_email`；
   - 通过后调用 `otp.request_otp(..., snapshot_sha256=snapshot_sha256, step=step)`。
4. `approvals.approve_go_live` 在批准分支调用 `verify_otp` 时必须传 `snapshot_sha256=snapshot_sha256, step=approval_role`；这样 A 快照/business 步骤的 OTP 不能用于 B 快照/risk 步骤。拒绝分支仍不需要 OTP。不得在 OTP 记录、审计或异常里写 raw code。
5. HTTP `POST /api/portal/otp/go-live`：改为需要 JSON 请求体 `{"snapshot_sha256": "<64hex>"}`。顺序要求：先校验快照存在且为当前（缺失/过期 → 409 `snapshot_stale`，在 SMTP 判断前）；再 `smtp_ready()` 检查（未配置 503 `smtp_not_configured`）；再要求 `client_approver` 且会话有 business/risk 身份；调用 `portal_approvals.request_go_live_otp(..., snapshot_sha256=..., step=session.approval_role)`。只返回 `{"challenge_id": ...}`，绝不回 code。响应错误码沿用 `_map_kernel_error`（OtpError → 400 `otp_*`，ApprovalError 按 `_APPROVAL_STATUS`，SnapshotStale → 409 `snapshot_stale`）。
6. 本单**不做** OTP 频控、旧挑战作废、加盐哈希（另单）；但接口/记录现在必须先把 snapshot/step 存对。

### D. 前端

1. `types.ts`：`EngagementView` 增加 `snapshot_sha256: string`。
2. `api.ts`：`decideAc` 增加 `snapshotSha` 参数并在 body 发送 `snapshot_sha256: snapshotSha`；补 `requestGoLiveOtp(snapshotSha)`（POST `/otp/go-live` 带 `snapshot_sha256`）与 `decideGoLive(snapshotSha, ...)`（POST `/approvals/go-live` 带 `snapshot_sha256`）——Go-Live 按钮仍保持禁用（`OTP_CHANNEL_READY=false`），本单不启用在线 OTP 功能。
3. `App.tsx`：AcRow 从当前 `EngagementView` 拿顶层 `snapshot_sha256` 传给 `decideAc`；仍用既有 `act()` 的 `snapshot_stale` 自动 reload 行为，不要吞错。不得把 raw token/OTP 写 localStorage 或 console。
4. 构建必须成功；不要提交 `fde-portal/dist`。

## 3. 验收判据（必须可执行，PowerShell 单条可复制）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 核心定向回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py tests/unit/test_portal_static.py -q -p no:cacheprovider` | 全绿，且包含下列新负例 |
| 2 | FDE + Portal 8 文件回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider` | 全绿 |
| 3 | 前端构建 | `Set-Location 'G:\Agentwork_v2\fde-portal'; npm run build` | exit 0，生成 dist |
| 4 | HTTP 盲批负例（能变红） | 见 §3.1 的 `test_http_ac_rejects_stale_snapshot_and_does_not_seal_substitute` 等 5 个具名新测试 | 测试存在且通过；手工把 `_route_ac`/`_route_go_live` 改回 seal 当前 SHA 时至少一个会失败 |
| 5 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件变化 + 既有未跟踪 `fde-portal/review-receipts/receipts.jsonl`；无临时文件入库 |

### 3.1 必须新增的回归测试（名字可微调，但断言必须实质覆盖且修复前会红）

1. `GET /api/portal/engagement` 返回顶层 `snapshot_sha256`，等于 `snapshots.current_snapshot_sha`，64 位小写 hex；原 `test_engagement_view_is_client_only` 更新键集合。
2. HTTP AC：登录 approver，先 GET 拿 SHA A；修改 ARD/证据产生 B；POST AC 带 A → 409 `snapshot_stale`，approvals 列表仍为空；POST 不带 `snapshot_sha256` → 409 `snapshot_stale`；修复前用旧路由会 200 并记录 B，所以会红。另测 GET 后 SHA 变 B，带 B 的 POST 成功。
3. HTTP Go-Live：登录 approver（business），GET 拿 A；改内容成 B；POST go-live（rejected + 原因，避免依赖 OTP）带 A → 409 `snapshot_stale`；缺失 SHA 且 SMTP 未配置时也先返回 409 `snapshot_stale`（不是 503）；mutation 前 GET 的 A 提交应成功。修复前旧路由会 seal 当前并返回 200/503，所以会红。
4. HTTP Go-Live outdated：SMTP 就绪、OTP 绑定 A 完成 business 批准；改 ARD 产生 B；GET 后顶层 `snapshot_sha256 == B`，`approvals.go_live.state == "outdated"`、`current is False`、`business` 仍显示历史批准人，`go_live.snapshot_sha256 == A`；修复前恒为当前 SHA → pending_business，所以会红。
5. OTP 绑定：同一 challenge 用错 `step` 或错 `snapshot_sha256` 调 `verify_otp` → `mismatch` 且不消费；`request_go_live_otp` 用过期快照 → `SnapshotStale` 且不落 OTP 文件；A/business 的 OTP 不能用于 B 或 risk。修复前没有这两个字段/校验，会红。
6. 损坏快照：`seal_snapshot` 后把目标文件字节写坏；再次 `seal_snapshot` 必须抛 `SnapshotError.code == "corrupt"` 且文件字节不变、`overwrite` 未发生。修复前 `_write_json` 会覆盖，所以会红。
7. 前端源码静态断言：`decideAc` 调用包含 `snapshot_sha256`，`api.ts` 对 `/otp/go-live` 与 `/approvals/go-live` 的请求体带 `snapshot_sha256`；保持无外链/localStorage/console。

## 4. 禁区

- 不改 Boundary 外业务文件；不 commit/push；不跑联网/安装命令；不调其它 agent。
- 不读取或改动 `fde-portal/review-receipts/receipts.jsonl`；不打印 raw token/OTP/密钥到日志或回执。
- 不删除/跳过任何测试；不把断言弱化成只查状态码；不启用 Go-Live 按钮；不顺手做 OTP 频控/加盐/发布版本/portal-only（后续 TASK）。
- 不改 `~/.claude/settings.json`、不写 `.claude`。

## 5. 回滚

回退本单对 Boundary 文件的改动（`git checkout -- <files>`）；`fde-portal/dist` 是忽略产物可重新构建。回执保留以便追溯。

## 6. 回执要求

写 `.handoff/outbox/RESULT-069.md`（模板见 `G:\Agentwork_mvp\m1-agent-run-control-plane\.handoff\RESULT模板.md`），四项必填：判据、命令、输出、证据。逐条贴：
- 探针与基线（`git status --porcelain -uall` 原文）；
- 改了哪些文件 + 关键 diff 摘要（含 `_route_ac`/`_route_go_live` 已无 `seal_snapshot`）；
- §3 三条命令的**真实完整输出**（若长只可标注截断；测试输出不允许编造）；
- 每个新增测试名与“修复前为何会红”的说明；如做过临时回退验证，贴红绿输出（不要提交临时改动）；
- 已知未做项（OTP 频控/加盐、CSRF、发布版本等后续单）与下次第一件事。
