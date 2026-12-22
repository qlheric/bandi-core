# 班底 v0.1.0 — 开发第一版（2026-12-21）

**定位：开发阶段 / 内部验收第一版；使用合成数据与本地模拟库；不是生产正式版，不是真实 L3，不是客户上线验收。**

封版基线：`cc936e3`（TASK-111 验收后；TASK-069～111 已验收）。最终提交 / tag 与全仓最终验证记录由脑侧在 v0.1.0 tag 上落盘，本文件不预写尚未产生的最终全仓数。

> **tag 后 v0.1.x 增补（2026-12-22，TASK-113）**：补掉两个可选小闭环——Portal Go-Live OTP 前端入口（按 `smtp_ready` 驱动：发码 → 手输 6 位码 → 批准，未配置 fail-closed）与内部 Console SSE 实时流改 fetch + `X-Console-Token` 请求头（未认证/401 取消仍 15 秒轮询兜底）。不改后端接口/OTP 规则/安全契约，详见 `docs/fde-portal-runbook.md` §1.1 / §5.1 与 `.handoff/outbox/RESULT-113.md`。

> **tag 后 v0.1.x 增补（2026-12-22，TASK-114）**：FDE 重型管理台第一片——内部工作台 `/fde/` 新增「管理」页（Release 只读预览 + 显式确认发布、客户邀请签发/列表/撤销且一次性链接仅在组件内存显示一次、证据可见性 client/internal 切换且不自动发布），后端仅加内部 Console 路由（复用既有 `v2.portal.admin` 内核与 `X-Console-Token` 鉴权；portal-only 仍 404）。不含 CR 管理 UI（待 TASK-115）。详见 `docs/fde-portal-runbook.md` §3.3–3.4 与 `.handoff/outbox/RESULT-114.md`。

> **tag 后 v0.1.x 增补（2026-12-22，TASK-115）**：FDE 重型管理台第二片——同一「管理」页新增 CHANGE REQUESTS 面板（只读 CR 列表 + FDE 评估 + 紧急 Lead 首签 + 紧急复盘登记），后端仅加内部 Console 只读 `GET /api/fde/engagements/{eid}/change-requests`，三个写动作复用既有 POST 路由与内核规则（actor_role 固定：assess=fde / emergency-lead=fde_lead / post-review=fde，body 不能提权；standard 需预授权目录；紧急 24h 复盘不可重复覆盖）。不含客户 Portal 的 CR 决策/上传/截图；事件账 / Template Catalog / 真实 L3 限制不变。详见 `docs/fde-portal-runbook.md` §3.3–3.4 与 `.handoff/outbox/RESULT-115.md`。

> **tag 后 v0.1.x 增补（2026-12-22，TASK-116）**：Template Catalog 持久化 + 最小 CLI——新增 `v2/fde/template_store.py`（版本化不可变文件存储：`<data-dir>/fde/template-catalog/`，sha256 路径映射、同版本同内容幂等、不同内容 conflict、损坏不覆盖、原子写 + 跨进程锁）与 `scripts/fde_templates.py`（`check/save/list/show`）。**不自动认证、不改 level、不写事件账、未接 API / UI / Portal**；契约内核 `v2/fde/template_catalog.py` 未改动。详见 `docs/fde-template-catalog-store.md` 与 `.handoff/outbox/RESULT-116.md`。

---

## 1. 这一版包含什么（已完成能力摘要）

| 领域 | 已完成内容 | 说明 / 入口 |
|---|---|---|
| 引擎 T0–T10 | `dispatch` ⇄ `run` 翻译层、真 HTTP、headless 事件链、审批 ask-card、治理（三态开关 / 墙钟 / 死人开关 / usage）、八步交付门禁、两级验收、可装配包 | 见 `README.md`、`docs/delivery-gate.md` |
| 飞书触达 | 真连接、接单卡、结果卡、文件附件、失败状态回写；真实单已跑通；运行账按大小轮转 | `v2/touch/`、`docs/feishu-touch.md` |
| 本地控制台 | `127.0.0.1:18086` 只读业务台与内部 API；FDE 工作台 `/fde/` | `scripts/console.py` |
| FDE 交付门禁 | FDE API 派生 gates / `next_action`；CR 评估、标准 CR 版本化预授权目录、紧急变更 FDE Lead 首签与 24h 复盘阻塞、readiness；FDE 重型管理台第一片（v0.1.x 增补，TASK-114）与第二片 CR 管理（v0.1.x 增补，TASK-115） | `docs/fde-gates-api.md`、`docs/fde-portal-runbook.md` §3.1–3.4 |
> **tag 后 v0.1.x 增补（2026-12-22，TASK-118）**：事件账接入 Portal 第一单——Portal 的 AC / Go-Live 新签认写入 `signoff.recorded` 事件（`actor=portal`、`evidence_ref=portal-approval:<approval_id>`，幂等不重复，事件失败回滚新记录并返回 503 `event_log_error`）；FDE API / 客户 Portal `lifecycle` 经双投影安全选源（仅事件账合法非空且阶段与 legacy 一致选 `event_log`，否则 legacy 兜底；损坏经内部 detail `lifecycle_shadow` 暴露，不再 500）。**证据 / CR / 交接 / phase 未接；存量未迁移、不自动补录**。详见 `docs/fde-event-ledger-portal.md` 与 `.handoff/outbox/RESULT-118.md`。
>
> **tag 后 v0.1.x 增补（2026-12-22，TASK-117）**：Template Catalog 内部 Console 只读 API + FDE 管理页只读 TEMPLATES 面板——新增 `GET /api/fde/templates`（level/owner/customer/eligible_only 过滤）与 `GET /api/fde/templates/{template_id}/{version}`（`template` + `report`），均受 `X-Console-Token` 保护、portal-only 404、损坏目录安全 409 `catalog_corrupt`；管理页新增 TEMPLATES 面板（列表 / 过滤 / 详情 / blockers，纯只读，无保存或自动认证入口）。**保存仍走 CLI（`scripts/fde_templates.py save`）；不自动认证、不改 level；事件账仍未接 Portal、真实 L3 / 独立 DBA 未做**。详见 `docs/fde-portal-runbook.md` §3.3–3.4 与 `.handoff/outbox/RESULT-117.md`。

| 事件账内核 | 追加式事件账 + 哈希链 + 只读投影（签认 / 证据记录与失效 / 决策 / 交付物签认 / 采用观测 / 交接演练） | `v2/fde/events.py`、`v2/fde/portal_events.py`、`docs/fde-event-ledger-kernel.md`、`docs/fde-event-ledger-portal.md`（**TASK-118 起 AC / Go-Live 新签认写事件账；其它写入未接**） |
| Template Catalog | 模板三级治理与「知识 → 组件 → 产品」回流契约内核；版本化文件存储 + 最小 CLI（v0.1.x 增补，TASK-116）；内部 Console 只读 API + FDE 管理台只读 TEMPLATES 面板（v0.1.x 增补，TASK-117） | `v2/fde/template_catalog.py`、`v2/fde/template_store.py`、`scripts/fde_templates.py`、`docs/fde-template-catalog-contract.md`、`docs/fde-template-catalog-store.md`、`docs/fde-portal-runbook.md` §3.3–3.4（**只读展示；保存仍走 CLI；未接 Portal / 事件账**） |
| 索引顾问与回放 | 自包含合成实验（`synthetic_only`）→ L3 脱敏回放入场包校验 / 导入（`l3_acceptance=false`）→ 本地模拟 PostgreSQL 18.1 + 真实 `EXPLAIN` 的 synthetic 基准（`source=synthetic`） | `docs/fde-index-advisor-experiment.md`、`docs/fde-l3-replay-intake.md`、`docs/fde-simulated-postgres-replay.md`、`scripts/fde_sim_pg.py` |
| 客户 Portal 安全 | 两种监听（内部 Console 18086 / 客户 portal-only 18087）、邀请与 raw token 只显示一次、OTP 绑定与频控、快照发布与显式发布、证据可见性、审批与审计（append-only + outbox）、上传隔离（clean 唯一可下载） | `v2/portal/`、`docs/fde-portal-runbook.md` |
| 真实 SMTP / 上传扫描 | SMTP 适配器接入 Go-Live OTP（未配置 fail-closed）；2026-12-21 阿里云 DirectMail 真实外发已验收；ClamAV 1.5.5 已安装并接入 Portal 上传扫描（默认关闭，未配置/配置非法 fail-closed） | `docs/fde-mail-adapter.md`、`docs/fde-aliyun-directmail-setup.md`、`docs/fde-scanner-adapter.md` |
| 前端与 E2E | 内部 Console、FDE 工作台、客户 Portal 构建；真实 Chrome/Edge E2E（环境不满足时明确 skip，不假绿） | `fde-portal/`、`fde-ui/`、`tests/e2e/` |

---

## 2. 验收证据（已有记录，不夸大）

| 项 | 结果 | 来源 |
|---|---|---|
| TASK-109（SMTP 接入 Portal） | `tests/unit/test_portal_otp_delivery.py` 9 passed；Portal 回归 304 passed；Chrome E2E 1 passed | `.handoff/outbox/RESULT-109.md`、`STAGE7-20261219.md` |
| TASK-110（ClamAV 接入上传） | `tests/unit/test_portal_scanner_integration.py` 18 passed；Portal 回归 297 passed；Chrome E2E 1 passed；真实 ClamAV smoke：合成 clean 文件 → clean，临时自定义 `.ndb` 合成签名 → rejected（非 EICAR） | `.handoff/outbox/RESULT-110.md`、`STAGE7-20261219.md` |
| TASK-111（模拟 PostgreSQL synthetic 基准） | 新单测 78 passed（不依赖 PostgreSQL）；旧回归 408 passed；真实 `sim-001` 运行：PostgreSQL 18.1、`bandi_sim` 6 表共 1,250,012 行、8 条 SELECT 真实 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`、synthetic bundle + `review_report.json`；`metrics` tp=3 fp=0 fn=0、`negative_controls` 7/7；`source=synthetic`、`l3_acceptance=false`、`dba_reviewed=false` | `.handoff/outbox/RESULT-111.md`、`docs/fde-simulated-postgres-replay.md` |
| 真实外部 SMTP（2026-12-21） | 阿里云 DirectMail 发信域名 `mail.qinlihang.com` 验证通过、发信地址 `no-reply@mail.qinlihang.com` 经 `smtpdm.aliyun.com:465` 真实外发成功并确认收到；临时隔离 Portal HTTP 的 `/api/portal/otp/go-live` 返回 200、`smtp_ready=true`、响应只含 `challenge_id` | `STAGE7-20261219.md`、`docs/fde-aliyun-directmail-setup.md`、`docs/fde-mail-adapter.md` |
| 全仓（TASK-110 后脑侧运行） | `3672 passed, 4 skipped, 0 failed`（2 条既有 warning，耗时 11:48） | `.handoff/outbox/STAGE7-20261219.md` |
| 封版基线收集（2026-12-21） | `tests --collect-only -q`：**3754 tests collected** | 本单基线命令 |
| v0.1.0 最终全仓（2026-12-21，tag 前脑侧亲跑） | **`3750 passed, 4 skipped, 0 failed`**（2 条既有 warning，耗时 11:44） | 本文件 + tag 验证记录 |
| TASK-113（v0.1.x 增补） | 见 `.handoff/outbox/RESULT-113.md` | `.handoff/outbox/RESULT-113.md` |
| TASK-114（v0.1.x 增补：FDE 重型管理台第一片） | 见 `.handoff/outbox/RESULT-114.md`（含 §3 判据真实输出与真实 Chrome E2E） | `.handoff/outbox/RESULT-114.md` |
| TASK-115（v0.1.x 增补：FDE 重型管理台第二片：CR 管理） | 见 `.handoff/outbox/RESULT-115.md`（含 §3 判据真实输出与真实 Chrome E2E） | `.handoff/outbox/RESULT-115.md` |
| TASK-116（v0.1.x 增补：Template Catalog 持久化 + 最小 CLI） | 见 `.handoff/outbox/RESULT-116.md`（含 §3 判据真实输出与临时 data-dir CLI 烟雾） | `.handoff/outbox/RESULT-116.md` |
| TASK-117（v0.1.x 增补：Template Catalog 内部只读 API + FDE 管理台 TEMPLATES 面板） | 见 `.handoff/outbox/RESULT-117.md`（含 §3 判据真实输出与真实 Chrome E2E） | `.handoff/outbox/RESULT-117.md` |

> 口径说明：定向测试与全仓数字均来自对应 TASK 的真实运行记录；模拟 PostgreSQL 的 `metrics` 只是合成 workload 在合成数据上的规则一致性结果，**不是生产效果、不是真实 L3、不是独立 DBA 结论**。

---

## 3. Known limitations（已知限制，必须如实对外说明）

1. **不是生产正式版，不是真实 L3，不是客户上线验收。** 本版是开发阶段 / 内部验收第一版；使用合成数据与本地模拟数据库，没有生产环境验证，也没有客户生产效果测量。
2. **真实 L3 / 独立 DBA 未做。** `l3_replay` 已交付入场包校验与导入，但 `l3_acceptance` 恒为 `false`：没有经授权的真实脱敏回放包、没有独立 DBA ground truth 与复核、没有隔离 EXPLAIN 反事实。`scripts/fde_sim_pg.py` 的产物是 `source=synthetic`、`dba_reviewed=false`、`independent_dba_signoff=false`，其 `ground_truth.jsonl` 是**合成预期**，不能冒充真实 L3 或 DBA 意见。
3. **Template Catalog 已到持久化 + CLI + 内部 Console 只读 API 与 FDE 管理页只读 TEMPLATES 面板（v0.1.x 增补，TASK-116 / TASK-117）；仍未接 Portal / 事件账。** `v2/fde/template_catalog.py` 仍是纯契约内核；`v2/fde/template_store.py` + `scripts/fde_templates.py` 提供版本化文件存储与 `check/save/list/show` 最小 CLI（不可变版本、幂等、冲突/损坏不覆盖、原子写 + 文件锁）；内部 Console 新增只读 `GET /api/fde/templates` 与 `GET /api/fde/templates/{template_id}/{version}`（token 保护、portal-only 404），FDE 管理页新增只读 TEMPLATES 面板（列表 / 过滤 / 详情）。**保存仍仅走 CLI；不自动认证、不改 level、不写事件账；`eligible` 只是契约级评估，不等于人工认证 / 对外承诺**；未接客户 Portal。
4. **事件账仅接入 AC / Go-Live 新签认（v0.1.x 增补，TASK-118）；其它写入与推导仍未接。** Portal 新写入的 AC / Go-Live 签认会追加 `signoff.recorded` 事件（`actor=portal`，`evidence_ref=portal-approval:<approval_id>`；事件写入失败回滚新审批并返回 503 `event_log_error`）；FDE API / 客户 Portal 的 `lifecycle` 走双投影安全选源（仅事件账合法非空且阶段与 legacy 一致才选 `event_log`，否则 legacy 兜底；损坏经内部 detail `lifecycle_shadow` 暴露）。**证据 / CR / 交接 / phase 推进仍未接事件账写入；存量旧 approvals 不自动补录、旧数据未迁移；不声称已由签认事件账完全推导**（见 `docs/fde-event-ledger-portal.md`）。
5. **旧数据未迁移。** 存量 engagement 不自动迁移旧快照（首次需 `release preview` → 显式 `release publish`，旧批准变为 `outdated`）；事件账也不迁移旧数据；Template Catalog 无旧数据可迁移。
6. **SSE 在内部读认证下退化轮询 —— v0.1.x 已补（TASK-113）。** 内部 Console 默认 `require_read_auth=True` 时，原先浏览器 `EventSource` 不能带 `X-Console-Token` 导致 `/api/events` 401；现改为 `fetch` 流并带该请求头，实时推送可用；未登录 / 401 取消 / 断流仍回退前端 15 秒轮询兜底。后端路由与读鉴权未改。
7. **FDE 重型管理台已完成三片（v0.1.x 增补，TASK-114 / TASK-115 / TASK-117）。** 内部工作台 `/fde/`「管理」页已提供 Release 预览/显式发布、客户邀请签发（一次性链接仅组件内存显示一次）/列表/撤销、证据可见性 client/internal 切换（不自动发布），以及 Change Request 只读列表、FDE 评估（standard 需预授权目录）、紧急 CR FDE Lead 首签、紧急 CR 24h 复盘登记；均仅内部 Console（`X-Console-Token`），不提供客户 Portal 的 CR 决策/上传/截图，也不替代客户审批。另含 TEMPLATES 只读面板（Template Catalog 列表 / 过滤 / 详情，保存仍走 CLI，不自动认证/不改 level）。**事件账仅接 AC / Go-Live 新签认（TASK-118），其它写入仍未接；Template Catalog 已接内部只读 API / UI 但未接 Portal / 事件账；真实 L3 / 独立 DBA 未做**（见第 2–4 条）。
8. **真实部署前必须复核安全配置。** 需重设 / 轮换本地生成的 SMTP 密码（当前凭据只在本机 gitignored 密钥文件；本机 helper `var\secrets\start_console_with_aliyun.ps1` 仅本机存在、不提交）；确认 ClamAV 病毒库已更新（`freshclam`），并明确决定是否启用上传扫描器以及是否使用 EICAR / 自定义签名测试（当前真实 smoke 用临时自定义 `.ndb` 合成签名，非 EICAR；真实 `clamscan` 每次约 17–18s）。未配置时 SMTP 与上传扫描均按 fail-closed 处理，不要绕过或手工放宽。
9. **其他已知限制。** 本地 Agent 的 token / 成本预算无法从 CLI 读取（M1 + Claude CLI 硬预算；Codex / Cursor 无 usage）；Portal 前端 Go-Live OTP 入口已于 v0.1.x 接入（TASK-113：`smtp_ready=true` 时发码 / 手输 6 位码 / 批准，未配置 fail-closed），FDE 工作台管理页已完成两片（TASK-114 / TASK-115）。

---

## 4. 下一步（v0.1.x）

- **真实数据 / DBA 之前不宣称 L3**：先用合成 / 模拟库验证；拿到经授权的脱敏回放包、独立 DBA ground truth 与复核报告后才讨论升级口径。
- ~~**Template Catalog 接入**：内部 Console 只读 API + FDE 管理页模板目录（TASK-117）~~ → 已完成（v0.1.x 增补，TASK-117）；事件账投影接入另排（仍需人工认证边界）。
- **事件账接 Portal 写入 / 快照**：把签认事件账接入 Portal 写入路径与快照，替换客户生命周期的 `legacy_stage_mapping`，并补旧数据迁移方案。
- **真实部署前安全配置复核**：SMTP 密码轮换、ClamAV 更新与 EICAR / 扫描器启用决策、密钥管理从本机 gitignored 文件迁移到部署环境受控密钥管理。
- 已完成（v0.1.x 增补，TASK-113）：SSE 认证方式（fetch + `X-Console-Token`）与 Portal 前端 Go-Live OTP 入口。
- 已完成（v0.1.x 增补，TASK-114）：FDE 重型管理台第一片（release 预览/发布、客户邀请、证据可见性）。
- 已完成（v0.1.x 增补，TASK-115）：FDE 重型管理台第二片——Change Request 列表 / FDE 评估 / 紧急 CR 首签 / 紧急复盘登记 UI（复用既有 POST 路由与内核规则）。
- 已完成（v0.1.x 增补，TASK-116）：Template Catalog 持久化（`v2/fde/template_store.py`）与最小 CLI（`scripts/fde_templates.py`）。
- 已完成（v0.1.x 增补，TASK-117）：Template Catalog 内部 Console 只读 API + FDE 管理台只读 TEMPLATES 面板。

---

## 5. 参考

- 运维与安全边界：[`docs/fde-portal-runbook.md`](fde-portal-runbook.md)
- SMTP 适配器 / 阿里云接入：[`docs/fde-mail-adapter.md`](fde-mail-adapter.md)、[`docs/fde-aliyun-directmail-setup.md`](fde-aliyun-directmail-setup.md)
- 上传扫描器：[`docs/fde-scanner-adapter.md`](fde-scanner-adapter.md)
- 索引顾问 / L3 回放 / 模拟 PostgreSQL：[`docs/fde-index-advisor-experiment.md`](fde-index-advisor-experiment.md)、[`docs/fde-l3-replay-intake.md`](fde-l3-replay-intake.md)、[`docs/fde-simulated-postgres-replay.md`](fde-simulated-postgres-replay.md)
- 事件账 / Template Catalog：[`docs/fde-event-ledger-kernel.md`](fde-event-ledger-kernel.md)、[`docs/fde-template-catalog-contract.md`](fde-template-catalog-contract.md)、[`docs/fde-template-catalog-store.md`](fde-template-catalog-store.md)
- 交付门禁：[`docs/delivery-gate.md`](delivery-gate.md)、[`docs/fde-gates-api.md`](fde-gates-api.md)
