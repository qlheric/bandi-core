# Design

## Context

详见 `proposal.md` 的背景与动机。截至 `v4.4` Change 1（`f39043f`）完成后，当前仓库具备以下真实代码基线与硬约束：

- **前端体积与行数红线（极紧！）**：
  - `fde-portal` 当前首包 gzip 为 **`85,000 / 87,040 B`（仅剩 2,040 B 余量！）**，`fde-portal/src/App.tsx` 为 `506 / 600` 行；
  - `fde-ui` 当前首包 gzip 为 `110,954 / 117,760 B`（余量 6,806 B）；
  - `v2/portal/http_api.py` 为 `391 / 840` 行（已于 `v4.3.3` 拆出 `http_read.py` 353 行、`http_write.py` 413 行）。
- **静态安全与三方 Schema 守卫**：
  - `tests/unit/test_portal_static.py` 强制 `fde-portal/src` 零 `localStorage`/`sessionStorage`、零 `console.*`、零外网 URL、仅调用 `/api/portal/*`；
  - `scripts/check_fde_schema_sync.py` 强制 `fde-portal/src/types.ts` `EngagementView` 严禁包含 `portal_forbidden`（`fidelity_summary`/`vendor_governance`/`context_ledger`/`ac_runs_summary`/`plugin_mount` 等）；
  - `tests/unit/test_portal_auth.py` 显式断言未设环境变量时 `issue_invite` 默认 24h、`redeem_invite` 默认 30m 空闲 / 8h 绝对超时。
- **双模存储与制度红线**：
  - 所有新持久化文档必须复用 `v2/portal/store.py` 与 `v2/fde/state_io.py`，同时兼容 File-First 与 PostgreSQL/SQLite HA（零新增数据库表）；
  - 严守 R1（无第二 run 状态机）、R2（非白名单 `v2/**` 绝不新增含 `idempot`/`budget`/`audit` 的 Python 标识符；Portal 侧写审计继续沿用 `http_api._RECORD_EVENT` / `auth.append_audit` 既有接口）、R6（禁 `stderr` + `returncode`/`success` 并列）与 `vendor/**` 只读零改动。

## Goals / Non-Goals

**Goals:**
- 以三分离端点与侧挂存储实现全部 Layer 1 老板体验（诚实环境披露卡、条款↔AC 注册表、沙箱原型、`MilestoneSignoff`、双视角 + 3 步向导、离线一页纸简报 `exec_brief`），保持不可变快照 `snapshot_sha256` 与 `EngagementView` 100% 兼容。
- 根治一期终验三大身份认证痛点：可配 `72h` 激活票据 + 已激活客户口令/TOTP 自助续登、可配 `4h/8h` 工作日空闲超时、无公网 SMTP 下的绑定式离线 TOTP / 预共享核验码 Go-Live 双签。
- 落地 FDE 代客起草 CR 双审计机制，根治单老板小微客户自审死锁。
- 将 `fde-portal` 新增 UI 100% 拆入 `React.lazy` 独立分包，确保首包 gzip 严格保持 `≤ 87,040 B`。

**Non-Goals:**
- 不实现网页端多轮自由聊天信箱或个人微信自动化（仅强化现有企微/飞书/钉钉/通用脱敏 Webhook）。
- 不在本变更中修改 `--portal-only` 网络监听暴露开关或反代真实 IP 限流（留给 Change 4）。
- 不修改 `vendor/**` 五份只读契约或 `fde-portal` 审批快照 5 键白名单。

## Decisions

### Decision 1: 严格三分离端点设计（护住 `snapshot_sha256` 与 `EngagementView`）
- **选择**：
  1. **不可变审批快照**（`GET /api/portal/engagement`）：保持 5 键白名单与 `EngagementView` 既有结构零变更，确保 `snapshot_sha256` 不受外围披露或原型变更扰动；
  2. **独立脱敏证明与披露聚合端点**（扩展既有 `GET /api/portal/attestation`）：增加以下纯只读脱敏块（均为可选字段，不进 `EngagementView`，不触发 `portal_forbidden`）：
     - `honesty_disclosure`：由 Change 1 的 `v2/fde/evidence_fidelity.summarize_fidelity_gaps()` 派生，**剥离内部证据 ID**（不暴露 `demo_only_evidence_ids` 中的内部 ID 名称，仅输出计数与脱敏维度/显式缺口列表）；
     - `clause_registry`：来自 `v2/fde/clause_registry.py`（只读加载 `<engagement>/clause-registry.json`），返回按条款号排序的 `{clause_id, title, ac_ids, notes}`；
     - `milestones`：来自 `v2/portal/milestones.py`，返回各分期里程碑定义与签认状态（每条显式携带 `contract_final_acceptance: false`）；
     - `prototypes`：来自 `v2/portal/prototypes.py`，仅返回脱敏元数据 `{prototype_id, title, linked_ac_ids, sha256, preview_url, created_at}`（不含 HTML 正文）；
     - `go_live_auth_capabilities`：返回 `{smtp_ready, offline_code_available, totp_enrolled}`，供前端决定是否开放离线核验码双签表单；
  3. **独立沙箱原型预览端点**（`GET /api/portal/prototypes/{prototype_id}`）：需有效客户会话且严格归属 `session.engagement_id`，返回 `text/html; charset=utf-8` 并强制附带响应头 `Content-Security-Policy: sandbox`、`X-Content-Type-Options: nosniff`、`Cache-Control: no-store`、`Referrer-Policy: no-referrer`；登记原型时在服务端强制执行大小上限（≤512 KiB）、`security_primitives.scan_string_for_pii_or_secret` PII/密钥拦截及外链 URL（`http://`/`https://`/`//`）阻断。
- **备选方案与取舍**：备选为将诚实披露、条款映射与原型正文直接塞入 `snapshots.build_snapshot_payload`。**拒绝原因**：会导致更新一份简报或原型就刷新 `snapshot_sha256`、使已签 AC 失效，且将大 HTML 塞进 JSON 快照破坏 5 键白名单与离线验真性能。

### Decision 2: 首次邀请激活 + 客户自助续登 + 兼容式可配超时（`v2/portal/accounts.py` + `v2/portal/auth.py`）
- **选择**：
  - **可配超时（100% 兼容旧单测）**：在 `v2/portal/auth.py` 新增环境变量读取辅助：
    - `PORTAL_INVITE_DEFAULT_TTL_HOURS`（默认 `24`，合法范围 `1..168`）；
    - `PORTAL_SESSION_IDLE_MINUTES`（默认 `30`，合法范围 `15..480`）；
    - `PORTAL_SESSION_ABSOLUTE_HOURS`（默认 `8`，合法范围 `1..24`）；
    - 在 `v2/bandi_cli.py:_cmd_up(profile="solo")` 缺省注入 `PORTAL_INVITE_DEFAULT_TTL_HOURS=72`、`PORTAL_SESSION_IDLE_MINUTES=240`（4h 工作日空闲）与 `PORTAL_SESSION_ABSOLUTE_HOURS=12`，且 FDE Console 邀请签发表单默认选 `72h`（提供 `24h / 72h / 168h` 选项）。
  - **客户账号激活与自助续登**（新增独立模块 `v2/portal/accounts.py`，存储于 `<data_dir>/fde/portal/accounts/<account_id>.json` 及 HA 命名空间 `portal_account`）：
    - 客户使用一次性邀请链接兑换会话后，可通过 `POST /api/portal/auth/activate-account` 为当前 `(engagement_id, email)` 设置高强度个人口令（≥12 字符、至少含字母+数字、拒常见弱口令，使用 `hashlib.pbkdf2_hmac("sha256", ..., iterations=260_000)` + 独立 16 字节随机盐落盘，零明文）并可选启用纯标准库 RFC 6238 TOTP（HMAC-SHA1，30s 步长，±1 窗口防时钟微偏 + 防同窗口重放 `last_used_step`）；
    - 后续会话过期后，客户可在门户入口页通过 `POST /api/portal/auth/login` 凭 `(engagement_id, email, password[, totp_code])` 自助续登签发新会话（继承账号绑定的 `role` 与 `approval_role`，且受登录失败限频保护：连续 5 次失败锁 15 分钟）；
    - **强制撤销级联**：`auth.revoke_invite` 或新增 `accounts.revoke_account` 时，同步标记对应 `(engagement_id, email)` 的 `portal_account.revoked_at` 并级联撤销其全部未撤销会话；`authenticate_session` 与 `login_with_password` 均实时校验账号未撤销且原激活邀请未被撤销。
- **备选方案与取舍**：备选为把一次性邀请改成可重复使用的永久免密链接。**拒绝原因**：永久免密 URL 一旦在聊天记录泄漏无法区分设备与持有人，且违反最小凭据暴露原则；“一次性激活票据 → 强口令/TOTP 自助续登”兼顾低摩擦与高安全。

### Decision 3: 无公网 SMTP 下的绑定式离线 Go-Live 双签（`v2/portal/offline_verify.py` / `approvals.py`）
- **选择**：
  - 保留既有邮箱 OTP 作为 SMTP 就绪时的首选通道；
  - 新增两种严格绑定的离线强核验通道，均受 `approvals.approve_go_live` 统一校验：
    1. **FDE 签发的一次性预共享双人核验码**（`POST /api/fde/engagements/{eid}/portal/offline-codes` 与 CLI `scripts/fde_portal_admin.py go-live-code issue <eid> --email <client> --step business|risk`）：在服务端以 CSPRNG 生成 8 位核验码，与 `(engagement_id, snapshot_sha256, step, email)` 强绑定，加盐 SHA-256 落盘于 `<engagement>/portal/offline-codes/<code_id>.json`（HA 命名空间 `portal_offline_code`），有效期 2 小时、最多 5 次输错锁定、验证通过即一次性消费，raw code 仅返回一次给 FDE 线下/加密渠道核对；
    2. **已激活客户的绑定离线 TOTP**：若客户账号已启用 TOTP，提交 Go-Live 批准时可传 `auth_mode="totp"` + `totp_code` + `snapshot_sha256` + `step`，校验通过并记录防重放 `last_used_step` 与审计轨迹；
  - 当 `smtp_ready()` 为 `False` 且既未提供有效离线核验码也未通过已绑定 TOTP 时，`approve_go_live` 仍 fail-closed 返回 503 `smtp_not_configured`（保持 100% 既有单测兼容）。

### Decision 4: FDE 代客起草 CR 双审计机制（`v2/portal/change_requests.py` + `fde_routes_portal_admin.py`）
- **选择**：
  - 在 `ChangeRequest` 新增可选向后兼容字段 `drafted_by_fde: str = ""` 与 `on_behalf_of_email: str = ""`（旧 JSON 缺失默认 `""`）；
  - 新增 `draft_change_request_for_client(...)`（仅允许 `actor_role in ("fde", "fde_lead")` 调用，挂载于内部路由 `POST /api/fde/engagements/{eid}/change-requests/draft-for-client` 与 CLI `scripts/fde_portal_admin.py cr draft-for-client`）：
    - 强制记录 `drafted_by_fde = fde_email`、`on_behalf_of_email = client_email`、`submitted_by_email = fde_email`（因为真实提交人是 FDE，绝不冒充客户提交！），直接带影响评估与分档进入 `pending_approval`（或合规范 `standard` 目录）；
    - 在 `decide_change_request` 中检查 SoD：禁止与 `submitted_by_email` 或 `drafted_by_fde` 同自然人的账户批准；因此代表单老板起草的 CR 可由客户老板（`client_approver`，邮箱 ≠ `drafted_by_fde`）顺利独立批准，彻底化解 `D-048` 死锁而不破坏四眼隔离。

### Decision 5: `fde-portal` 零首包增重懒加载架构 + `exec_brief` 拔雷移植
- **选择**：
  - **严格预算守卫**：当前 `fde-portal` 首包 `85,000 / 87,040 B`（仅剩 2,040 B）。所有 Change 2 新增客户界面（双视角切换条 + 3 步引导 + 诚实环境披露卡 + 条款↔AC 表 + 沙箱原型预览弹窗 + 里程碑签收区 + 账号激活/自助登录/离线核验码表单）全部拆分到独立懒加载组件 `fde-portal/src/PortalBossExtras.tsx` 与 `fde-portal/src/PortalAccountPanel.tsx`，经 `React.lazy(() => import(...))` 按需加载；`App.tsx` 仅增加极简 lazy 引用与 1 个纯内存 `viewMode: 'boss_plain' | 'tech_audit'` state（增重 < 400 B gzip，总首包稳控在 ≤ 85.8 KiB，且 `App.tsx < 560` 行）。
  - **拔雷移植 `v2/fde/exec_brief.py`**：从 `G:\fde-workbench\src\fde_workbench\exec_brief.py` 移植并彻底清理三颗雷：① 移除硬编码 `roi_hours_saved_per_month=160`（改为可选显式实测指标，未提供则显示“待上线后 30/60/90 天复盘实测”）；② 移除任何数据库明细行抽样逻辑；③ 强制嵌入 Change 1 诚实环境披露摘要、条款↔AC 映射表与类似 `handover_report.py` 的 64 位正文 SHA-256 离线防篡改校验（`verify_exec_brief_html`），并通过 `scripts/fde.py exec-brief` 与 `GET /api/portal/exec-brief`（脱敏客户版）输出。
  - **增强多渠道脱敏通知**：在 `v2/portal/http_write.py`、`v2/portal/milestones.py` 与 `v2/console/fde_routes_portal_admin.py`（发布新快照）统一触发 `notifier.notify_portal_action`（已支持飞书/企微/钉钉/通用 4 通道与 SSRF 防护，保持严格 fail-open 与纯元数据脱敏）。

## Risks / Trade-offs

- **[Risk] `fde-portal` 首包 gzip 仅有 2,040 B 余量，稍有静态 import 即可突破 87,040 B** → **Mitigation**：全部新增 UI 组件强制走 `React.lazy` 独立分包，不在 `App.tsx`/`portalPages.tsx` 引入重文案常量；每次前端改动立即跑 `node scripts/check_frontend_budgets.mjs` 核验首包字节数。
- **[Risk] 调整默认邀请/会话超时破坏 `test_portal_auth.py` 既有时间断言** → **Mitigation**：内核未设环境变量时严格维持 `24h` / `30m` / `8h` 既有默认，由 `bandi up --profile solo` 与显式配置/表单默认提供 `72h` / `240m` / `12h`，实现 100% 零回归。
- **[Risk] 新增沙箱原型预览引入 XSS 或同源 Cookie 窃取风险** → **Mitigation**：① 登记时静态拦截外链与敏感信息；② 响应头强制 `Content-Security-Policy: sandbox`（不带 `allow-same-origin`、不带 `allow-scripts`），浏览器把原型隔离在唯一不透明源中，即便内容含恶意标记也完全无法访问 Portal Cookie、DOM 或执行脚本。
- **[Risk] 新增模块误触 R2 命名守卫（`idempot`/`budget`/`audit`）** → **Mitigation**：`accounts.py`、`milestones.py`、`prototypes.py`、`clause_registry.py`、`exec_brief.py` 与路由层严禁定义含 R2 禁词的 Python 标识符，审计调用复用既有 `http_api._RECORD_EVENT` / `portal_auth` 入口，每步跑 `scripts/verify.py --level policy`。

## Migration Plan

- **向后兼容部署**：全部新功能均采用可选独立文件/命名空间与向后兼容默认字段（`ChangeRequest.drafted_by_fde=""`、`on_behalf_of_email=""`），零数据库新表、零历史快照格式变动；既有项目升级后自动呈现诚实环境披露卡（缺失标签按 `unknown` 如实披露），老邀请与老会话平滑继续工作。
- **回滚策略**：回退至 Change 1 提交（`f39043f`）即可恢复；旧版代码忽略新侧挂文件（`accounts/`、`milestones/`、`prototypes/`、`clause-registry.json`、`offline-codes/`），`ChangeRequest.from_dict` 已具备忽略未知键能力，回退零数据损坏。
