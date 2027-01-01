# Proposal

## Why

2026-12-31 `stock-tool` 一期真实终验实锤了客户门户（Layer 1）的五大实战硬摩擦：`D-076`/`D-079` 门户仅展示“绿灯通过项”而缺乏环境真伪诚实披露卡（甲方老板警句“像是证明自己过，不是找自己死”）；`D-067`/`D-072`/`D-038` 单次 24h 邀请 + 30min 空闲踢出 + 无公网 SMTP 硬锁死 Go-Live 双签迫使终验单日补发 3 次链接并退回微信签字；`D-048` 单老板小微客户自提 CR 触发四眼自审死锁；`D-065`/`D-068` 手写合同条款编号与工程 AC 串号；以及 `D-060`/`D-061`/`D-045` 缺乏非技术老板白话双视角、首屏 3 步向导、可点击沙箱原型、分期里程碑签收与单文件零外链老板一页纸简报。现在 Change 1 已把 `Evidence.fidelity` 与 `summarize_fidelity_gaps` 落盘为唯一真源，正需在 Change 2 中彻底闭环 Layer 1 客户体验与认证契约。

## What Changes

- **三分离只读/写契约（严守不可变快照 5 键白名单）**：保持客户审批快照 `EngagementView` 与 `snapshot_sha256` 零污染；将「环境真伪诚实披露卡（`honesty_disclosure`，脱敏不泄内部证据 ID）」、「合同业务条款 `A1–D5 ↔ AC-1..8` 单一结构化注册表」、「受鉴权沙箱原型端点（`Content-Security-Policy: sandbox` + PII 扫描 + 哈希锚入 AC 审阅）」与「分期里程碑签收（`MilestoneSignoff`，明示阶段确认非合同终验）」全部落在独立端点与侧挂存储，绝不塞入不可变审批快照。
- **首次邀请激活 → 自助续登 + 可配工作日空闲超时 + 无 SMTP 离线双签（`D-067`/`D-072`/`D-038`）**：
  - 支持环境变量与 `bandi up --profile solo` 默认配置的邀请有效期（默认 `72h`，向后兼容未设环境变量时内核 24h 基线测试）与工作日空闲超时（默认 `4h`，支持 `30m`/`4h`/`8h`）；
  - 一次性邀请链接升级为**首次激活票据**：客户激活后可设高强度个人口令（≥12 位，加盐 PBKDF2-HMAC-SHA256 哈希，零明文落盘，带登录失败限频）并可选绑定离线 RFC 6238 TOTP，实现同项目多轮复验自助续登；FDE 撤销邀请或账号立即级联失效所有会话；
  - 无公网 SMTP 时支持**离线 TOTP 或 FDE 签发的预共享双人核验码**（同样严格绑定 `engagement_id + snapshot_sha256 + step + email` 与一次性消费）完成 Go-Live 串行双签；两者皆未配置时仍 fail-closed。
- **FDE 代客起草 CR 打破单老板自审死锁（`D-048`）**：新增 FDE 内部侧代客起草 CR 入口（强制记录 `drafted_by_fde` 与 `on_behalf_of_email` 双审计字段，不冒充客户提交），草稿流转至 `pending_approval` 后由客户老板独立批准，依然严禁同一自然人既起草又批准。
- **懒加载老板极简双视角 + 首屏 3 步向导 + 离线一页纸高管简报 + 企微/飞书/钉钉脱敏通知（`D-060`/`D-061`/`D-065`/`D-045`）**：
  - `fde-portal` 在严守 `≤ 87,040 B` 首包 gzip 预算前提下，通过 `React.lazy` 独立拆包交付 `boss_plain` / `tech_audit` 双视角切换、首屏 3 步上手引导条、诚实环境披露卡、条款↔AC 对照、沙箱原型预览与分期里程碑签收面板；
  - 拔雷移植 `G:\fde-workbench\src\fde_workbench\exec_brief.py` 到 `v2/fde/exec_brief.py`（剔除 SQLite 明细抽样与硬编码 160h ROI，强制内嵌诚实环境披露摘要与单文件零外链 CSP，可离线验真）；
  - 将 Portal 脱敏通知全面覆盖 AC/Go-Live/CR/里程碑签收与新快照发布（支持企微/飞书/钉钉/通用 Webhook，绝不碰个人微信自动化）。

## Capabilities

### New Capabilities
- `portal-boss-experience`: 老板极简验收双视角（`boss_plain`/`tech_audit`）、首屏 3 步向导、脱敏环境真伪诚实披露卡（`D-076`/`D-079`）、合同条款↔AC 单一结构化注册表（`D-065`/`D-068`）、受鉴权沙箱原型端点（`CSP: sandbox` + PII 扫描 + 哈希锚定）、分期里程碑签收（`MilestoneSignoff`）及单文件零外链离线高管一页纸简报（`exec_brief`）。

### Modified Capabilities
- `client-portal`: 扩展现有客户门户能力，包括：① 不可变审批快照 / 签认事件 / 沙箱原型三分离契约；② 首次邀请激活与自助续登及可配工作日空闲超时（`D-067`/`D-072`）；③ 无公网 SMTP 下的绑定式离线 TOTP / 预共享核验码 Go-Live 双签（`D-038`）；④ FDE 代客起草 CR 双审计机制（`D-048`）；⑤ 多渠道（企微/飞书/钉钉/通用）脱敏通知扩展。

## Impact

- **后端新增模块**：`v2/portal/accounts.py`（客户账号激活、口令/TOTP 校验与限频）、`v2/portal/milestones.py`（分期里程碑签收）、`v2/portal/prototypes.py`（沙箱原型托管、PII 扫描与 `CSP: sandbox` 响应）、`v2/fde/clause_registry.py`（合同条款↔AC 注册表与防串号校验）、`v2/fde/exec_brief.py`（拔雷移植单文件零外链离线高管一页纸简报）。
- **后端增量改动**：`v2/portal/auth.py`、`v2/portal/approvals.py`、`v2/portal/change_requests.py`、`v2/portal/http_read.py`、`v2/portal/http_write.py`、`v2/portal/http_support.py`、`v2/portal/http_api.py`（≤840 行）、`v2/portal/admin.py`、`v2/portal/notifier.py`、`v2/console/fde_routes_portal_admin.py`、`v2/bandi_cli.py`、`scripts/fde_portal_admin.py`、`scripts/fde_cli/core_cmds.py`。
- **前端改动（零首包超预算）**：`fde-portal/src/` 新增懒加载组件（`PortalBossExtras.tsx`、`PortalAccountPanel.tsx`），微调 `App.tsx`（保持 `< 600` 行）、`PortalAuthGate.tsx`、`api.ts`、`types.ts`；`fde-portal` 首包 gzip 严格守住 `≤ 87,040 B`（当前 85,000 B，余量 2,040 B，新增 UI 全部走 `React.lazy` 独立分包）；`fde-ui` 同步提供条款注册表、代客起草 CR 与离线双签核验码签发最小入口。
- **契约与红线**：不修改 `vendor/**` 五份只读契约；不改动 `EngagementView` 既有 10 项核心键与 `portal_forbidden` 隔离禁区；新增可选存储均同时支持 File-First 与 PostgreSQL/SQLite HA（零新增数据库表）；严格遵守 R1/R2/R6 与 `test_portal_static.py` 零 `localStorage`/零 `console.*`/零外链红线。
