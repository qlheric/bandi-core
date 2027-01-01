# Tasks

## 1. 可配超时、账号激活自助续登与离线 Go-Live 双签（`D-067` / `D-072` / `D-038`）

- [x] 1.1 在 `v2/portal/auth.py` 与 `v2/bandi_cli.py` 实现环境变量可配邀请 TTL（`PORTAL_INVITE_DEFAULT_TTL_HOURS`，缺省保持 24h，`solo` 模式默认 72h）与工作日空闲/绝对超时（`PORTAL_SESSION_IDLE_MINUTES` / `PORTAL_SESSION_ABSOLUTE_HOURS`，缺省保持 30m/8h，`solo` 模式默认 240m/12h），并在 `tests/unit/test_v44_portal_ux_and_auth.py` 验证新配置与既有 `test_portal_auth.py` 零回归通过
- [x] 1.2 新建 `v2/portal/accounts.py`（兼容 File-First 与 SQLite/PG HA，严守 R2 命名红线），实现已兑换邀请客户激活强口令（≥12 位、加盐 PBKDF2-HMAC-SHA256、失败限频）、纯标准库 RFC 6238 TOTP 绑定/防重放校验、自助登录签发会话及与 `revoke_invite` 联动的级联吊销，并在单测中覆盖弱口令拦截、限频锁定、自助续登与撤销级联必红阴性对照
- [x] 1.3 在 `v2/portal/approvals.py` 与 `v2/portal/admin.py` 新增离线 Go-Live 双签核验通道（FDE 签发的绑定式一次性预共享双人核验码 + 客户已绑定 TOTP），接入 `POST /api/fde/engagements/{eid}/portal/offline-codes`、`POST /api/portal/approvals/go-live` 与 `scripts/fde_portal_admin.py go-live-code issue`，并补齐无 SMTP 离线双签通过、跨快照/错步骤/重放必拒与全无配置仍返回 503 的正反例测试

## 2. FDE 代客起草 CR 与多渠道脱敏通知（`D-048`）

- [x] 2.1 在 `v2/portal/change_requests.py` 扩展向后兼容字段 `drafted_by_fde` 与 `on_behalf_of_email` 并实现 `draft_change_request_for_client`，在 `v2/console/fde_routes_portal_admin.py` 与 `scripts/fde_portal_admin.py cr draft-for-client` 暴露受鉴权内部入口，补齐单老板批准代草 CR 成功与起草人自批 403 `self_approval_forbidden` 回归测试
- [x] 2.2 在 `v2/portal/http_write.py`、`v2/portal/milestones.py` 与 `v2/console/fde_routes_portal_admin.py`（发布新快照）统一挂载 `v2/portal/notifier.py` 多渠道（企微/飞书/钉钉/通用）fail-open 脱敏提醒，并通过单测验证多渠道载荷零 PII/零正文/零凭据且异常不阻断主流程

## 3. 三分离契约：条款注册表、沙箱原型、分期里程碑与诚实披露（`D-076` / `D-079` / `D-065` / `D-045`）

- [x] 3.1 新建 `v2/fde/clause_registry.py`（合同条款 `A1–D5 ↔ AC-1..8` 唯一真源存储与防重复/防孤儿 AC 校验，支持 File-First 与 HA），挂接内部路由与 `scripts/fde.py clause-registry-save/show`，并补齐孤儿 AC 与重复条款号必拒单测
- [x] 3.2 新建 `v2/portal/prototypes.py`（原型登记、≤512 KiB 上限、PII/密钥/外链拦截、SHA-256 哈希与 AC 锚定），并在 `v2/portal/http_read.py` 挂接受鉴权 `GET /api/portal/prototypes/{prototype_id}` 强制返回 `Content-Security-Policy: sandbox`、`X-Content-Type-Options: nosniff` 与 `Cache-Control: no-store`，补齐响应头校验与含 PII/外链原型拒收单测
- [x] 3.3 新建 `v2/portal/milestones.py`（`MilestoneSignoff` 定义与客户 `client_approver` 不可变签认，固定 `contract_final_acceptance=false`），挂接内部定义入口与 `POST /api/portal/milestones/{milestone_id}/decide`，并验证签认后不解锁 Go-Live 且 `client_reviewer` 返回 403
- [x] 3.4 扩展 `v2/portal/http_support.py:build_attestation_view`（`GET /api/portal/attestation`）输出脱敏版 `honesty_disclosure`（剥离内部证据 ID）、`clause_registry`、`milestones`、`prototypes` 元数据与 `go_live_auth_capabilities`，同时用单测锁定不可变审批快照 `snapshot_sha256` 与 `EngagementView` 逐字节零变化

## 4. 拔雷移植单文件零外链离线高管一页纸简报（`exec_brief`）

- [x] 4.1 移植并加固 `v2/fde/exec_brief.py`（剔除硬编码 160h ROI 与 SQLite 明细抽样，嵌入脱敏诚实环境披露卡、条款↔AC 进度表、零外链 CSP 头与正文 64 位 SHA-256 `verify_exec_brief_html`），接入 `scripts/fde.py exec-brief`、`GET /api/fde/engagements/{eid}/exec-brief` 与脱敏客户版 `GET /api/portal/exec-brief`，并补齐零外链/零 `<script>`/篡改 1 字节验真必红单测

## 5. `fde-portal` 懒加载老板双视角/账号 UI 与 `fde-ui` 最小操作入口

- [x] 5.1 在 `fde-portal/src/` 新增按需懒加载组件 `PortalBossExtras.tsx`（`boss_plain`/`tech_audit` 双视角切换、首屏 3 步引导、诚实环境披露卡、条款对照、沙箱原型弹窗与分期里程碑签收、离线一页纸下载）与 `PortalAccountPanel.tsx`（账号激活设密/绑定 TOTP、自助口令续登、无 SMTP 离线核验码 Go-Live 双签），微调 `App.tsx`（保持 `< 600` 行）、`PortalAuthGate.tsx`、`api.ts`、`types.ts`（零新增 `portal_forbidden` 字段），运行 `npm run build` 验证 `fde-portal` 首包 gzip 严格 `≤ 87,040 B` 且 `test_portal_static.py` 全绿
- [x] 5.2 在 `fde-ui/src/` 增量提供 72h 默认邀请选项、离线 Go-Live 核验码签发与 FDE 代客起草 CR 最小交互入口（不突破首包 `117,760 B` 与 `AcWorkerPanel.tsx ≤ 420` 行），并跑通 `fde-ui` `npm run build`

## 6. 跨端集成验证与门禁收口

- [x] 6.1 运行全部 5 道仓库硬门禁（`verify.py --level policy`、`check_contract_drift.py`、`audit_legacy_retirement.py --check-retired-clean`、`check_fde_schema_sync.py`、`node scripts/check_frontend_budgets.mjs`）及全量 `pytest -n auto tests/unit tests/conformance -q`，确认 0 失败、0 契约漂移、0 预算超标

## Workflow follow-up

- 完成 12/12 项实现后，按项目纪律发起三方独立代码会审（Codex + Claude Code + DSH `deepseek-v4-flash` `max`）并修复全部核实问题。
- 全量验收通过后归档 OpenSpec 变更 `v44-layer1-portal-ux-and-auth` 并创建干净本地提交。
