# 班底 v0.1.0（历史发布）+ master 上的 v0.1.x 增量（未另打 tag）

**定位：开发阶段 / 内部验收第一版；使用合成数据与本地模拟库；不是生产正式版，不是真实 L3，不是客户上线验收。**

- **v0.1.0 历史发布**：tag `v0.1.0` → 提交 `157b896`（2026-12-21），封版基线 `cc936e3`（TASK-111 验收后；TASK-069～111 已验收），当时全仓 `3750 passed, 4 skipped, 0 failed`（2 条既有 warning，耗时 11:44）。
- **当前 master**：在 `v0.1.0` 之上合入了 v0.1.x 增量（TASK-113～118），**未新建 tag**（没有 v0.1.1）。当前收集 **3928 tests**，最近一次全仓实跑 **`3924 passed, 4 skipped, 0 failed`**（2026-12-22，2 条既有 warning，耗时 12:20）。

---

## 1. v0.1.0 历史发布（tag `157b896`）

这一版包含的能力（当时口径）：

| 领域 | 已完成内容 | 说明 / 入口 |
|---|---|---|
| 引擎 T0–10 | `dispatch` ⇄ `run` 翻译层、真 HTTP、headless 事件链、审批 ask-card、治理（三态开关 / 墙钟 / 死人开关 / usage）、八步交付门禁、两级验收、可装配包 | `README.md`、`docs/delivery-gate.md` |
| 飞书触达 | 真连接、接单卡、结果卡、文件附件、失败状态回写；真实单已跑通；运行账按大小轮转 | `v2/touch/`、`docs/feishu-touch.md` |
| 本地控制台 | `127.0.0.1:18086` 只读业务台与内部 API；FDE 工作台 `/fde/` | `scripts/console.py` |
| FDE 交付门禁 | FDE API 派生 gates / `next_action`；CR 评估、标准 CR 版本化预授权目录、紧急变更 FDE Lead 首签与 24h 复盘阻塞、readiness；FDE 最小 CLI（`scripts/fde_portal_admin.py`） | `docs/fde-gates-api.md`、`docs/fde-portal-runbook.md` §3 |
| 事件账内核 | 追加式事件账 + 哈希链 + 只读投影（签认 / 证据记录与失效 / 决策 / 交付物签认 / 采用观测 / 交接演练）；**v0.1.0 时尚未接 Portal 写入** | `v2/fde/events.py`、`docs/fde-event-ledger-kernel.md` |
| Template Catalog | 契约内核（三级治理与「知识 → 组件 → 产品」回流）；**v0.1.0 时只有契约内核** | `v2/fde/template_catalog.py`、`docs/fde-template-catalog-contract.md` |
| 索引顾问与回放 | 自包含合成实验（`synthetic_only`）→ L3 脱敏回放入场包校验 / 导入（`l3_acceptance=false`）→ 本地模拟 PostgreSQL 18.1 + 真实 `EXPLAIN` 的 synthetic 基准（`source=synthetic`） | `docs/fde-index-advisor-experiment.md`、`docs/fde-l3-replay-intake.md`、`docs/fde-simulated-postgres-replay.md`、`scripts/fde_sim_pg.py` |
| 客户 Portal 安全 | 两种监听（内部 Console 18086 / 客户 portal-only 18087）、邀请与 raw token 只显示一次、OTP 绑定与频控、快照发布与显式发布、证据可见性、审批与审计（append-only + outbox）、上传隔离（clean 唯一可下载） | `v2/portal/`、`docs/fde-portal-runbook.md` |
| 真实 SMTP / 上传扫描 | SMTP 适配器接入 Go-Live OTP（未配置 fail-closed）；2026-12-21 阿里云 DirectMail 真实外发已验收；ClamAV 1.5.5 已安装并接入 Portal 上传扫描（默认关闭，未配置/配置非法 fail-closed） | `docs/fde-mail-adapter.md`、`docs/fde-aliyun-directmail-setup.md`、`docs/fde-scanner-adapter.md` |
| 前端与 E2E | 内部 Console、FDE 工作台、客户 Portal 构建；真实 Chrome/Edge E2E（环境不满足时明确 skip，不假绿） | `fde-portal/`、`fde-ui/`、`tests/e2e/` |

---

## 2. 当前 master 的 v0.1.x 增量（未另打 tag，TASK-113 → 118）

> 以下各项均已脑侧验收并提交到 `master`；详细实现与判据见对应 `docs/` 与 `.handoff/outbox/RESULT-<编号>.md`。

| TASK | 增量 | 入口 / 说明 |
|---|---|---|
| 113 | **Portal Go-Live OTP 前端入口**：按 `smtp_ready` 驱动发码 → 手输 6 位码 → 批准，`challenge`/验证码只在组件内存，未配置 fail-closed。**Console SSE 改 `fetch` 流带 `X-Console-Token`**：内部读认证下实时可用，未登录 / 401 / 失败仍 15s 轮询兜底 | `docs/fde-portal-runbook.md` §1.1、§5.1；`.handoff/outbox/RESULT-113.md` |
| 114 | **FDE 重型管理台第一片**：内部工作台 `/fde/` 新增「管理」页——Release 只读预览 + 人工确认发布；客户邀请签发（一次性链接仅组件内存显示）/ 列表 / 撤销；证据可见性 client/internal（只改候选，需发布生效）。后端仅加内部 Console 路由（复用既有 `v2.portal.admin` 内核与 `X-Console-Token`，portal-only 404） | `docs/fde-portal-runbook.md` §3.3–3.4；`.handoff/outbox/RESULT-114.md` |
| 115 | **FDE 重型管理台第二片（CHANGE REQUESTS 面板）**：只读 CR 列表 + FDE 评估（standard 需预授权目录）+ 紧急 Lead 首签 + 紧急复盘登记；复用既有 POST 路由与内核规则（actor_role 固定，body 不能提权） | `docs/fde-portal-runbook.md` §3.3–3.4；`.handoff/outbox/RESULT-115.md` |
| 116 | **Template Catalog 持久化 + 最小 CLI**：`v2/fde/template_store.py`（版本化不可变文件存储，sha256 路径映射、同版本同内容幂等、不同内容 conflict、损坏不覆盖、原子写 + 跨进程锁）与 `scripts/fde_templates.py`（`check/save/list/show`）。契约内核未改动；不自动认证、不改 level、不写事件账 | `docs/fde-template-catalog-store.md`；`.handoff/outbox/RESULT-116.md` |
| 117 | **Template Catalog 内部 Console 只读 API + 管理页只读 TEMPLATES 面板**：`GET /api/fde/templates`（level/owner/customer/eligible_only 过滤）与 `GET /api/fde/templates/{template_id}/{version}`（`template` + `report`），均受 `X-Console-Token` 保护、portal-only 404、损坏目录 409 `catalog_corrupt`；面板纯只读（列表 / 过滤 / 详情 / blockers），保存仍走 CLI，不自动认证 / 不改 level | `docs/fde-portal-runbook.md` §3.3–3.4；`.handoff/outbox/RESULT-117.md` |
| 118 | **事件账接入 Portal（第一单）**：Portal 新 AC / Go-Live 签认写入 `signoff.recorded`（`actor=portal`、`evidence_ref=portal-approval:<approval_id>`，幂等不重复；事件失败回滚本次新 approval 并返回 503 `event_log_error`）；`lifecycle` 双投影安全选源（仅事件账合法非空且阶段与 legacy 一致才选 `event_log`，否则 legacy 兜底；损坏经内部 detail `lifecycle_shadow` 暴露，不再 500）。**证据 / CR / 交接 / phase 推进仍未接写入；存量未迁移、不自动补录** | `docs/fde-event-ledger-portal.md`；`.handoff/outbox/RESULT-118.md` |

---

## 3. 验收证据（已有记录，不夸大）

| 项 | 结果 | 来源 |
|---|---|---|
| TASK-109（SMTP 接入 Portal） | `tests/unit/test_portal_otp_delivery.py` 9 passed；Portal 回归 304 passed；Chrome E2E 1 passed | `.handoff/outbox/RESULT-109.md`、`STAGE7-20261219.md` |
| TASK-110（ClamAV 接入上传） | `tests/unit/test_portal_scanner_integration.py` 18 passed；Portal 回归 297 passed；Chrome E2E 1 passed；真实 ClamAV smoke：合成 clean 文件 → clean，临时自定义 `.ndb` 合成签名 → rejected（非 EICAR） | `.handoff/outbox/RESULT-110.md`、`STAGE7-20261219.md` |
| TASK-111（模拟 PostgreSQL synthetic 基准） | 新单测 78 passed（不依赖 PostgreSQL）；旧回归 408 passed；真实 `sim-001` 运行：PostgreSQL 18.1、`bandi_sim` 6 表共 1,250,012 行、8 条 SELECT 真实 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`、synthetic bundle + `review_report.json`；`metrics` tp=3 fp=0 fn=0、`negative_controls` 7/7；`source=synthetic`、`l3_acceptance=false`、`dba_reviewed=false` | `.handoff/outbox/RESULT-111.md`、`docs/fde-simulated-postgres-replay.md` |
| 真实外部 SMTP（2026-12-21） | 阿里云 DirectMail 真实外发成功并确认收到；临时隔离 Portal HTTP 的 `/api/portal/otp/go-live` 返回 200、`smtp_ready=true`、响应只含 `challenge_id`（文档不写域名/地址值） | `STAGE7-20261219.md`、`docs/fde-mail-adapter.md` |
| 全仓（TASK-110 后脑侧运行，2026-12-21） | `3672 passed, 4 skipped, 0 failed`（2 条既有 warning，耗时 11:48） | `.handoff/outbox/STAGE7-20261219.md` |
| 封版基线收集（2026-12-21） | `tests --collect-only -q`：**3754 tests collected**（v0.1.0 封版当时） | 历史记录 |
| **v0.1.0 最终全仓**（2026-12-21，tag 前脑侧亲跑） | **`3750 passed, 4 skipped, 0 failed`**（2 条既有 warning，耗时 11:44） | tag `v0.1.0`（`157b896`）验证记录 |
| TASK-113（v0.1.x：OTP 前端 + SSE） | 见 RESULT-113（含 §3 判据真实输出与 Chrome E2E） | `.handoff/outbox/RESULT-113.md` |
| TASK-114（v0.1.x：管理台第一片） | 见 RESULT-114（含 §3 判据真实输出与 Chrome E2E） | `.handoff/outbox/RESULT-114.md` |
| TASK-115（v0.1.x：管理台第二片 CR） | 见 RESULT-115（含 §3 判据真实输出与 Chrome E2E） | `.handoff/outbox/RESULT-115.md` |
| TASK-116（v0.1.x：Template Catalog 存储 + CLI） | 见 RESULT-116（含 §3 判据真实输出与临时 data-dir CLI 烟雾） | `.handoff/outbox/RESULT-116.md` |
| TASK-117（v0.1.x：Template Catalog 只读 API + TEMPLATES 面板） | 见 RESULT-117（含 §3 判据真实输出与 Chrome E2E） | `.handoff/outbox/RESULT-117.md` |
| TASK-118（v0.1.x：事件账接入 Portal 签认 + 双投影选源） | 见 RESULT-118（含 §3 判据真实输出） | `.handoff/outbox/RESULT-118.md`、`STAGE12-20261222.md` |
| 全仓（TASK-115 验收后脑侧运行，2026-12-22） | `3824 passed, 4 skipped, 0 failed`（2 条既有 warning，耗时 11:22） | `.handoff/outbox/STAGE11-20261222.md` |
| **最新全仓（TASK-118 验收后脑侧运行，2026-12-22）** | **`3924 passed, 4 skipped, 0 failed`**（2 条既有 warning，耗时 12:20，工作树干净，仅既有未跟踪 receipts） | `.handoff/outbox/STAGE12-20261222.md` |
| 当前 master 收集数（2026-12-22） | `pytest tests --collect-only -q`：**3928 tests collected** | 本文件同步时手侧只读收集 |

> 口径说明：定向测试与全仓数字均来自对应 TASK 的真实运行记录；模拟 PostgreSQL 的 `metrics` 只是合成 workload 在合成数据上的规则一致性结果，**不是生产效果、不是真实 L3、不是独立 DBA 结论**。v0.1.0 tag 的 3750 / 封版收集 3754 与 master 的 3924 / 3928 属于不同时点，不混用。

---

## 4. Known limitations（已知限制，必须如实对外说明）

1. **不是生产正式版，不是真实 L3，不是客户上线验收。** 本版是开发阶段 / 内部验收第一版；使用合成数据与本地模拟数据库，没有生产环境验证，也没有客户生产效果测量。当前 master 未另打 v0.1.x tag。
2. **真实 L3 / 独立 DBA 未做。** `l3_replay` 已交付入场包校验与导入，但 `l3_acceptance` 恒为 `false`：没有经授权的真实脱敏回放包、没有独立 DBA ground truth 与复核、没有隔离 EXPLAIN 反事实。`scripts/fde_sim_pg.py` 的产物是 `source=synthetic`、`dba_reviewed=false`、`independent_dba_signoff=false`，其 `ground_truth.jsonl` 是**合成预期**，不能冒充真实 L3 或 DBA 意见。
3. **Template Catalog 已到持久化 + CLI + 内部 Console 只读 API + FDE 管理页只读 TEMPLATES 面板（TASK-116 / 117）；未接客户 Portal / 事件账。** 保存仍仅走 CLI（`scripts/fde_templates.py save`）；不自动认证、不改 level、不写事件账；`eligible` 只是契约级评估（`evaluate_template`），不等于人工认证 / 对外承诺。
4. **事件账仅接入 Portal 新 AC / Go-Live 签认（TASK-118）；其它写入与推导仍未接。** Portal 新写入的 AC / Go-Live 签认会追加 `signoff.recorded` 事件（`actor=portal`，`evidence_ref=portal-approval:<approval_id>`；事件写入失败回滚本次新 approval 并返回 503 `event_log_error`）；FDE API / 客户 Portal 的 `lifecycle` 走双投影安全选源（仅事件账合法非空且阶段与 legacy 一致才选 `event_log`，否则 legacy 兜底；损坏经内部 detail 的 `lifecycle_shadow` 暴露）。**证据 / CR / 交接 / phase 推进仍未接事件账写入；存量旧 approvals 不自动补录、旧数据未迁移；不声称已由事件账完全推导**（见 `docs/fde-event-ledger-portal.md`）。
5. **旧数据未迁移。** 存量 engagement 不自动迁移旧快照（首次需 `release preview` → 显式 `release publish`，旧批准变为 `outdated`）；事件账也不迁移旧数据；Template Catalog 无旧数据可迁移。
6. **SSE 认证已在 v0.1.x 补上（TASK-113）。** 内部 Console 读认证下，`/api/events` 改由 `fetch` 流并带 `X-Console-Token` 请求头，实时推送可用；未登录 / 401 取消 / 断流仍回退前端 15 秒轮询兜底。后端路由与读鉴权未改。
7. **FDE 重型管理台已完成三片（TASK-114 / 115 / 117）。** 内部工作台 `/fde/`「管理」页提供 Release 预览/显式发布、客户邀请签发（一次性链接仅组件内存显示）/列表/撤销、证据可见性 client/internal（不自动发布）、Change Request 只读列表 / FDE 评估 / 紧急 Lead 首签 / 紧急复盘登记，以及 TEMPLATES 只读面板。均仅内部 Console（`X-Console-Token`），不提供客户 Portal 的 CR 决策/上传/截图，也不替代客户审批。
8. **真实部署前必须复核安全配置。** 需重设 / 轮换本地生成的 SMTP 密码（当前凭据只在本机 gitignored 密钥文件；本地启动 helper 仅本机存在、不提交）；确认 ClamAV 病毒库已更新（`freshclam`），并明确决定是否启用上传扫描器以及是否使用 EICAR / 自定义签名测试（当前真实 smoke 用临时自定义 `.ndb` 合成签名，非 EICAR；真实 `clamscan` 每次约 17–18s）。未配置时 SMTP 与上传扫描均按 fail-closed 处理，不要绕过或手工放宽。
9. **其他已知限制。** 本地 Agent 的 token / 成本预算无法从 CLI 读取（M1 + Claude CLI 硬预算；Codex / Cursor 无 usage）。

---

## 5. 下一步（v0.1.x 剩余项）

已完成（不再重复）：TASK-113（OTP 前端 + SSE 认证）、TASK-114（管理台第一片）、TASK-115（管理台第二片 CR）、TASK-116（Template Catalog 存储 + CLI）、TASK-117（Template Catalog 只读 API + TEMPLATES 面板）、TASK-118（Portal AC/Go-Live 新签认写事件账 + 双投影选源）。

剩余（未做，不承诺）：

- **事件账写入扩展**：证据 `evidence.recorded` / `evidence.invalidated`、CR 决定、交接触发、phase 推进签认接入事件账写入；确定并落地存量旧 approvals / 旧 histories 的迁移或补录策略；替换客户生命周期的 `legacy_stage_mapping` 仍待上述完成后再讨论。
- **Template Catalog 后续**：事件账/人工认证边界、客户 Portal 接入、保存入口扩展（当前仅 CLI）。
- **真实 L3 / DBA**：拿到经授权的脱敏回放包、独立 DBA ground truth 与复核、隔离 EXPLAIN 反事实后才讨论升级口径。
- **真实部署前安全配置复核**：SMTP 密码轮换、ClamAV 更新与 EICAR / 扫描器启用决策、密钥从本机 gitignored 文件迁到部署环境受控密钥管理。
- **版本**：v0.1.1 等下次封版再决定，当前 master 未另打 tag。

---

## 6. 参考

- 运维与安全边界：[`docs/fde-portal-runbook.md`](fde-portal-runbook.md)
- SMTP 适配器 / 阿里云接入：[`docs/fde-mail-adapter.md`](fde-mail-adapter.md)、[`docs/fde-aliyun-directmail-setup.md`](fde-aliyun-directmail-setup.md)
- 上传扫描器：[`docs/fde-scanner-adapter.md`](fde-scanner-adapter.md)
- 索引顾问 / L3 回放 / 模拟 PostgreSQL：[`docs/fde-index-advisor-experiment.md`](fde-index-advisor-experiment.md)、[`docs/fde-l3-replay-intake.md`](fde-l3-replay-intake.md)、[`docs/fde-simulated-postgres-replay.md`](fde-simulated-postgres-replay.md)
- 事件账 / Template Catalog：[`docs/fde-event-ledger-kernel.md`](fde-event-ledger-kernel.md)、[`docs/fde-event-ledger-portal.md`](fde-event-ledger-portal.md)、[`docs/fde-template-catalog-contract.md`](fde-template-catalog-contract.md)、[`docs/fde-template-catalog-store.md`](fde-template-catalog-store.md)
- 交付门禁 / FDE 门禁 API：[`docs/delivery-gate.md`](delivery-gate.md)、[`docs/fde-gates-api.md`](fde-gates-api.md)
