**班底 Bandi · 给老板的 AI 员工经营系统** —— 事件进来 → 派给 AI 员工 → 干完有证据 → 危险动作问人 → 代码经门禁上线，且**崩了能续、重复不会扣两次钱**。

# 班底 · 执行内核（bandi-core）

> 本仓是**引擎**（原名 Agentwork V2）：`dispatch`（派单）⇄ `run`（执行）之间的翻译层 + 交付门禁 + 治理 + 飞书触达 + FDE / 客户 Portal。
> 人类的使用入口在飞书与桌面控制台；本仓不面向最终用户，但**所有可靠性语义都在这里**。
> 品牌名「班底」；协议层历史名「点将台」仅存于冻结契约（`vendor/djt-contract`，**不改**）。

## 1. 定位与范围

品牌的完整产品在 [`qlheric/bandi`](https://github.com/qlheric/bandi)（产品/制度仓）；本仓 `qlheric/bandi-core` 只放执行内核。**真正要造的只有三块**，其余明确不做：

| # | 要造的 | 为什么已有资产替代不了 |
|:--|:--|:--|
| ① 翻译层 | `dispatch` ⇄ `run` 映射 + `M1Client` + 状态收敛 | 派单是文件队列、无常驻状态；M1 是单 run 语义 |
| ② CI 门禁 | 漂移 → 范围 → 凭据 → 测试 → M1 → 文档 → 回滚 → verdict（八步） | 派单只派活、不管代码上线；M1 也不管 |
| ③ 跨 run 调度 | 排队 / 并发池 / 优先级 / 死信重放 | M1 明确不做跨 run 资源治理；文件队列无并发控制 |

**不做**：agent 框架、编排引擎、trace/eval 平台、通用 AI 网关、多租户配额、**第二个 run 状态机**、多租户 SaaS 控制台。本地只读业务台 `127.0.0.1:18086` 是入口，不是第二套状态机。

## 2. 当前版本与进度（master）

- **当前版本口径**：`v0.1.0` 是开发第一版 / 内部验收 tag（`157b896`，当时全仓 3750 passed / 4 skipped）；此后 master 又合入了 **v0.1.x 增量**（TASK-113～118），**未另打 tag**（没有 v0.1.1）。
- **不是生产正式版、不是真实 L3、不是客户上线验收**。使用合成数据与本地模拟库，详见 [`docs/release-v0.1.0.md`](docs/release-v0.1.0.md)。
- **测试规模**：当前 master 收集 **3928 tests**（2026-12-22 手侧 `pytest tests --collect-only -q`）；最近一次全仓实跑 **`3924 passed, 4 skipped, 0 failed`**（2026-12-22，2 条既有 warning，耗时 12:20，脑侧 TASK-118 验收后）。v0.1.0 tag 当时是 `3750 passed, 4 skipped`，两个数字不要混用。

| 层 | 状态（master） |
|---|---|
| 引擎 T0–T10 | ✅ 翻译层 / 真 HTTP / headless 事件链 / 审批 ask-card / 治理 / 八步门禁 / 两级验收 / 可装配包 |
| 飞书触达 | ✅ 真连接、接单卡、结果卡、文件附件、失败状态回写；真实单已跑通；运行账按大小轮转 |
| 本地控制台 | ✅ `127.0.0.1:18086`：今日经营台、业务流转、看板、团队、工具、自动化、交付物、经验库；FDE 工作台 `/fde/`（含「管理」页三片面板）；SSE 改 `fetch` 流带 `X-Console-Token`（未登录/失败 15s 轮询兜底） |
| FDE / 客户 Portal | ✅ 最小 CLI + **FDE 重型管理台「管理」页**（Release 预览/显式发布、客户邀请签发/撤销、证据可见性、Change Request 列表/评估/紧急 Lead 首签/紧急复盘、TEMPLATES 只读面板）；客户 Portal-only 监听（18087，`/portal/*` 与 `/api/portal/*`）；Portal Go-Live OTP 前端入口（`smtp_ready` 驱动，未配置 fail-closed） |
| 门禁与事件账 | ✅ FDE gates / `next_action` 派生；事件账内核（追加 + 哈希链 + 只读投影）；**Portal 新 AC / Go-Live 签认写事件账**（`signoff.recorded`，幂等；双投影安全选源，否则 legacy 兜底；内部 detail 暴露 `lifecycle_shadow`） |
| Template Catalog | ✅ 契约内核 + 版本化文件存储 + CLI（`scripts/fde_templates.py` check/save/list/show）+ 内部 Console 只读 API + 管理页只读 TEMPLATES 面板；**保存仍只走 CLI、不自动认证/不改 level、未接 Portal/事件账** |
| 索引顾问与回放 | ✅ 合成实验 → L3 入场包校验/导入（`l3_acceptance=false`）→ 本地模拟 PostgreSQL 18.1 真实 `EXPLAIN` 的 synthetic 基准（`source=synthetic`，**非 L3**） |
| SMTP / 上传扫描 | ✅ 阿里云 DirectMail 真实外发已验收（2026-12-21）；ClamAV 1.5.5 已接入 Portal 上传扫描（默认关闭，fail-closed） |
| 前端与 E2E | ✅ 内部 Console / FDE 工作台 / 客户 Portal 构建与真实浏览器 E2E（环境不满足明确 skip，不假绿） |

### 已知限制（如实）

- **非生产正式版、非真实 L3、非客户上线验收**；开发阶段，合成数据与本地模拟库。
- **真实 L3 / 独立 DBA / 反事实 / 生产效果测量未做**：模拟 PostgreSQL 产出 `source=synthetic`、`l3_acceptance=false`、`dba_reviewed=false`，ground truth 是合成预期，不能冒充 L3 / DBA。
- **事件账只接 Portal 新 AC / Go-Live 签认**：证据 / CR / 交接 / phase 推进仍未接事件账写入；存量旧数据不迁移、不自动补录；旧项目阶段不一致时自然走 legacy 兜底。
- **Template Catalog** 持久化 / CLI / 内部只读 API / UI 已完成，但保存仅 CLI、不自动认证、不改 level、未接 Portal / 事件账。
- **真实部署前**需重设 / 轮换本地生成的 SMTP 密码、更新 ClamAV 病毒库并确认扫描器是否启用；本地 secrets / helper 不入库。
- 完整列表见 [`docs/release-v0.1.0.md`](docs/release-v0.1.0.md) §3。

## 3. FDE 交付能力一览

- **管理台 / 管理页**（内部 Console `/fde/`「管理」，`X-Console-Token`）：Release 只读预览 + 人工确认发布；客户邀请签发（一次性链接仅在组件内存显示）/ 列表 / 撤销；证据可见性 client / internal（只改候选，需发布生效）；Change Request 只读列表、FDE 评估、紧急 Lead 首签、紧急复盘登记；TEMPLATES 只读面板。
- **Portal OTP / 邀请 / 发布**：客户 Portal-only 监听（18087）；邀请 raw token 只输出一次；Go-Live OTP 前端入口（`smtp_ready=true` 发码→手输 6 位码→批准，`challenge`/验证码只在组件内存）；SMTP 未配置 fail-closed。
- **Template Catalog**：契约内核 `v2/fde/template_catalog.py`；版本化不可变文件存储 `v2/fde/template_store.py`（sha256 路径映射、幂等/冲突/损坏不覆盖、原子写 + 跨进程锁）；CLI `scripts/fde_templates.py`；只读 API `GET /api/fde/templates` 与详情；管理页只读面板。见 [`docs/fde-template-catalog-store.md`](docs/fde-template-catalog-store.md)、[`docs/fde-template-catalog-contract.md`](docs/fde-template-catalog-contract.md)。
- **事件账**：内核 `v2/fde/events.py`；桥接 `v2/fde/portal_events.py`——仅 `approve_ac` / `approve_go_live` 新签认写 `signoff.recorded`（`actor=portal`、`evidence_ref=portal-approval:<approval_id>`，事件失败回滚本次新记录并返回 503 `event_log_error`）；`lifecycle` 双投影安全选源。见 [`docs/fde-event-ledger-portal.md`](docs/fde-event-ledger-portal.md)、[`docs/fde-event-ledger-kernel.md`](docs/fde-event-ledger-kernel.md)。
- **索引顾问 / 模拟库**：合成实验、L3 回放入场包、本地模拟 PostgreSQL synthetic 基准。见 [`docs/fde-index-advisor-experiment.md`](docs/fde-index-advisor-experiment.md)、[`docs/fde-l3-replay-intake.md`](docs/fde-l3-replay-intake.md)、[`docs/fde-simulated-postgres-replay.md`](docs/fde-simulated-postgres-replay.md)。
- **SMTP / ClamAV**：见 [`docs/fde-mail-adapter.md`](docs/fde-mail-adapter.md)、[`docs/fde-aliyun-directmail-setup.md`](docs/fde-aliyun-directmail-setup.md)、[`docs/fde-scanner-adapter.md`](docs/fde-scanner-adapter.md)。
- **E2E**：`tests/e2e/` 真实 Chrome/Edge 驱动 Portal、Portal OTP、FDE 门禁、管理台三片（环境不满足时明确 skip）。

运维与安全边界见 [`docs/fde-portal-runbook.md`](docs/fde-portal-runbook.md)。

## 4. 快速开始

```powershell
# 0) 环境：Python 3.12+（本仓 .venv）、JDK 25、Maven 3.9.16、pwsh 7
python -m venv .venv
.\.venv\Scripts\pip install -e .

# 1) 起 M1（默认 18085；用 pwsh 跑，PS5.1 会因 UTF-8 无 BOM 报语法错）
pwsh -NoProfile -File scripts\dev_up.ps1 -CheckOnly
pwsh -NoProfile -File scripts\dev_up.ps1

# 2) 两级验收（运行层 + 制度层）
.\.venv\Scripts\python.exe scripts\verify.py --level all

# 3) 凭据扫描
.\.venv\Scripts\python.exe scripts\touchstone.py

# 4) 交付门禁（干净树跑）
.\.venv\Scripts\python.exe scripts\delivery_gate.py --base <上一提交>

# 5) 飞书网关
.\.venv\Scripts\python.exe scripts\feishu_gateway.py start

# 6) 本地业务台（只绑 127.0.0.1:18086）
.\.venv\Scripts\python.exe scripts\console.py --no-open

# 7) 客户 Portal-only（只绑 127.0.0.1:18087；先构建 fde-portal/dist，见 runbook）
.\.venv\Scripts\python.exe scripts\console.py --portal-only --port 18087 --no-open
```

- 跑测试：`.\.venv\Scripts\python.exe -m pytest tests -q -p no:cacheprovider`；全量收集：`.\.venv\Scripts\python.exe -m pytest tests --collect-only -q -p no:cacheprovider`。
- 装配到新机器见 [`docs/备用机装配步骤.md`](docs/备用机装配步骤.md)；门禁细节见 [`docs/delivery-gate.md`](docs/delivery-gate.md)；飞书触达设计见 [`docs/feishu-touch.md`](docs/feishu-touch.md)。

## 5. 文档导航

| 主题 | 文档 |
|---|---|
| 发布说明 / 版本口径 / 已知限制 | [`docs/release-v0.1.0.md`](docs/release-v0.1.0.md) |
| FDE / Portal 运维、安全边界、管理台 | [`docs/fde-portal-runbook.md`](docs/fde-portal-runbook.md) |
| FDE 门禁 API | [`docs/fde-gates-api.md`](docs/fde-gates-api.md) |
| Template Catalog 契约 / 存储与 CLI | [`docs/fde-template-catalog-contract.md`](docs/fde-template-catalog-contract.md)、[`docs/fde-template-catalog-store.md`](docs/fde-template-catalog-store.md) |
| 事件账内核 / Portal 接入 | [`docs/fde-event-ledger-kernel.md`](docs/fde-event-ledger-kernel.md)、[`docs/fde-event-ledger-portal.md`](docs/fde-event-ledger-portal.md) |
| SMTP / 扫描器 | [`docs/fde-mail-adapter.md`](docs/fde-mail-adapter.md)、[`docs/fde-aliyun-directmail-setup.md`](docs/fde-aliyun-directmail-setup.md)、[`docs/fde-scanner-adapter.md`](docs/fde-scanner-adapter.md) |
| 索引顾问 / L3 回放 / 模拟 PostgreSQL | [`docs/fde-index-advisor-experiment.md`](docs/fde-index-advisor-experiment.md)、[`docs/fde-l3-replay-intake.md`](docs/fde-l3-replay-intake.md)、[`docs/fde-simulated-postgres-replay.md`](docs/fde-simulated-postgres-replay.md) |
| 交付门禁 / 飞书 / 装配 | [`docs/delivery-gate.md`](docs/delivery-gate.md)、[`docs/feishu-touch.md`](docs/feishu-touch.md)、[`docs/备用机装配步骤.md`](docs/备用机装配步骤.md) |
| 契约提案 | [`docs/contract-proposal.md`](docs/contract-proposal.md) |
| 文档总入口 | [`docs/README.md`](docs/README.md) |

## 6. 目录

```
vendor/              五份契约的只读冻结件（升级走 scripts/pull_contract.ps1）
  m1-contract/       ① run 语义（status-transitions.json 权威转移表 + 14 fixtures，18 文件）
  djt-contract/      ② dispatch ③ receipt（历史名「点将台」派单总线）
  autoloop-contract/ ④ 协议 schema ⑤ 规则校验 rules.ts + conformance 用例
scripts/             check_contract_drift / pull_contract / dev_up / verify / touchstone /
                     delivery_gate / governance / sync_public_contract / feishu_gateway /
                     console / fde_portal_admin / fde_gates / fde_index_review / fde_l3_replay /
                     fde_sim_pg / fde_templates / fde_event_reconcile 等
v2/bridge/           dispatch⇄run 映射 + M1 客户端（真 HTTP / resume / 幂等键）
v2/chain.py          一条链：dispatch → run → worker → 事实日志；审批闸 + 治理闸
v2/worker/           dsh headless 适配层（R6：只按 turn_end.reason.kind 判成败）
v2/approval/         ask/card 契约层 + 拦截词表 + 事项级双库
v2/governance/       三态开关/墙钟/死人开关（fail-closed）+ usage 5 字段 + 打回率
v2/touch/            飞书触达：卡片/事件映射 + 网关 + 发送 API
v2/console/          本地控制台（只读业务台 + 内部 API + FDE 管理台路由）
v2/fde/              FDE 领域模型 / 门禁 / 事件账 / 索引顾问 / L3 回放入口 / Template Catalog（契约 + 存储）
v2/portal/           客户 Portal API + 邀请 / 快照 / 审批 / OTP / 上传隔离 / SMTP 发信 / ClamAV 适配器
fde-portal/          客户 Portal 前端（构建产物 dist 不入库）
fde-ui/              FDE 工作台前端（含「管理」页；构建产物 dist 不入库）
docs/                发布说明 release-v0.1.0 / FDE Portal runbook / SMTP·扫描器·索引顾问·模拟 PostgreSQL·L3 回放 / delivery-gate / 备用机装配 / feishu-touch 等
tests/               3928 tests collected（master）/ 3924 passed, 4 skipped（2026-12-22 全仓）；conformance + integration + e2e + unit
```

## 7. 运行账轮转（T17a）

飞书网关有两个**只追加**的账本，跑久了会无限长 ⇒ 都**按大小轮转**：

| 账本 | 文件 | 阈值 | 备份保留 |
|:--|:--|:--|:--|
| 去重表 | `var/feishu-events.jsonl` | 8 MB | 7 天 |
| 审批状态账 | `var/feishu-approvals.jsonl` | 2 MB | 7 天 |

- **轮转口径**：超阈值 ⇒ 改名成 `<原名>.YYYY-MM-DD.<n>.bak`，当前文件重新建空；超过保留期的 `.bak` 自动删掉（`--keep-days` 可调，`0` ⇒ 不删）。
- **原子**：`os.replace` 改名 ⇒ 失败时原文件**原封不动**（账本服务不因轮转失败而停摆）。
- **去重判定**：去重键**进程内缓存** ⇒ 判重是 O(1)，不每条消息读盘。
- **轮转后重启仍判旧键**：去重表读取会连同 `.bak` 一起加载（T17c）⇒ 进程重启后旧键仍参与判重；同一事件重投不会重复派单，也不会把旧键当新消息。

## 8. 红线与治理

| # | 红线 |
|:--|:--|
| R1 | **不得有第二个 run 状态机**：`run.status` 只许出现在 `v2/bridge/` 与只读展示处 |
| R2 | 不得自己实现幂等 / 预算扣减 / 审计链 —— 只在 `bridge/` 里调 M1 |
| R3 | 危险动作必须经 M1 的 PEP（按 `capability_tier` 过滤 + 审批 ask/card） |
| R4 | `outcome_unknown` **禁自动重试**（副作用账本检出执行中失联 ⇒ 标 unknown + 审计） |
| R5 | skills 不得自写重试 / 自宣布超时 |
| R6 | 判 Agent 成败只许看 `turn_end.reason.kind`，**禁用「stderr 非空 = 失败」** |

机器可核：`python scripts/verify.py --level policy` 检查 R1/R2/R6 + 回执完整性 + 凭据零命中。

## 9. 命名说明与两个 GitHub 库

- **对外品牌**：班底（Bandi）—— 给老板的 AI 员工经营系统。
- **本仓**：`qlheric/bandi-core`（执行内核）；**产品 / 制度仓**：[`qlheric/bandi`](https://github.com/qlheric/bandi)。两者不是同一个仓，代码、提交、发布都只在本仓。
- **协议层历史名**：点将台（`vendor/djt-contract` 是冻结件，改名要重拉契约 + 重生成 FREEZE，故**保留不改**）。
- 对外契约提案：[`docs/contract-proposal.md`](docs/contract-proposal.md) · 公开仓 [agent-run-semantics-contract](https://github.com/qlheric/agent-run-semantics-contract) · 回应入口 [Issue #1](https://github.com/qlheric/agent-run-semantics-contract/issues/1)。

## 10. 凭据纪律

所有 key 只在 `G:\DSH-Home\.credentials.yaml` 与各 agent 自有位置。
本机部署配置（如 Portal SMTP / ClamAV 的环境与本地密钥、启动 helper）只放在 gitignored 的本机位置（如 `var\secrets\`），**不入库、不进日志/回执/聊天**。
**本仓的代码、日志、提交、交接件一律不写 key** —— `.gitignore` 走「先全排除再白名单」；`touchstone.py` 可机器复验。
