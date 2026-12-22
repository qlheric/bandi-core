# TASK-119　README 重构 + GitHub 展示内容/发布说明同步到当前 master

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-22 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-22 脑验收：README 结构重构/旧口径核对/链接校验通过；只改文档与 pyproject description） |
| **_Boundary:**（只许动） | `README.md`、`docs/release-v0.1.0.md`、`docs/fde-portal-runbook.md`、`pyproject.toml`（仅 `description` 一行，可选）、`docs/STATUS.md`（可选新增一页当前状态展示；如加需 README 链接）、`.handoff/outbox/RESULT-119.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest tests --collect-only -q -p no:cacheprovider`（只读确认收集数）、git diff/status 只读；不得 commit/push/tag、不得联网、不得改 settings、不得改业务代码/测试/配置/其它 docs/旧 `.handoff` 报告 |
| **_Depends:_**（依赖） | 当前 HEAD `f0203e0` 已推送 `origin/master`；TASK-113～118 已验收；用户要求更新 GitHub 库 README 和展示内容；最新全仓脑侧实际结果 `3924 passed, 4 skipped, 0 failed`（2026-12-22，12:20），testing collect 约 3928。 |
| **_Commit:_**（对应提交） | 0c6e9dc |

## 1. 目标

按用户“每次更新 README 必须重构”纪律，把 **README.md 全文重读、删除过时项、合并重复段、按读者视角重排**，准确展示当前 master 实际进度（含 tag 后的 v0.1.x 增量）；同步整理 `docs/release-v0.1.0.md` 的堆叠增补和 `docs/fde-portal-runbook.md` 的过时矛盾句，让 GitHub 首页/发布说明/运维文档互相一致、不夸大边界。**本轮只改文档/展示（及可选 pyproject description），不改代码/测试/行为，不新建 tag。**

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --short HEAD
git status --porcelain -uall
.venv/Scripts/python.exe -m pytest tests --collect-only -q -p no:cacheprovider | Select-Object -Last 2
```

HEAD 应为 `f0203e0`（已推送；若看到未提交代码不是本单范围，报告大脑）；review-receipts 不读不改不提交。先通读 `README.md`、`docs/release-v0.1.0.md`、`docs/fde-portal-runbook.md` 头部/已知限制/测试命令、`docs/fde-template-catalog-store.md`、`docs/fde-event-ledger-portal.md`、`.handoff/outbox/STAGE11-20261222.md`、`STAGE12-20261222.md`。

## 2. 必须准确呈现的当前状态（以代码/已验收记录为准）

- **版本口径**：`v0.1.0` 是开发第一版/内部验收 tag（`157b896`，3750 passed/4 skipped at tag）；当前 master 已包含 **v0.1.x 增量**（TASK-113～118），最新全仓 **3924 passed, 4 skipped, 0 failed**（2026-12-22，2 条既有 warning，约 12:20）；当前收集约 3928 tests（手跑 collect 确认）。**没有新建 v0.1.1 tag；不是生产正式版、不是真实 L3、不是客户上线验收**。README 可表为“当前版本：v0.1.0 开发第一版 + v0.1.x 增量（master，未另打 tag）”，不要写成生产/全部完成。
- **FDE 管理台/Portal**：v0.1.x 已补：
  * Portal Go-Live OTP 前端入口（`smtp_ready` 驱动发码/手输 6 位码/批准，challenge/code 只组件内存，未配置 fail-closed）；
  * Console SSE 改 fetch 流带 `X-Console-Token`（内部读认证下可用，未登录/失败 15s 轮询兜底）；
  * FDE 重型管理台（`/fde/` 管理页）：Release 预览+显式发布、客户邀请签发（一次性链接仅内存显示）/列表/撤销、证据可见性 client/internal（不自动发布，需发布生效）、Change Request 列表/FDE 评估/紧急 Lead 首签/紧急复盘登记、TEMPLATES 只读面板；
  * Template Catalog：契约内核 + 版本化文件存储 + CLI `scripts/fde_templates.py`（check/save/list/show）+ 内部 Console 只读 API（`GET /api/fde/templates` 及详情）+ 管理页只读 TEMPLATES 面板；**保存仍只走 CLI，不自动认证/不改 level；未接客户 Portal/事件账**；
  * 事件账：仅接 Portal **新 AC / Go-Live 签认**写 `signoff.recorded`（幂等、旧数据不自动补录、事件失败回滚本次新 approval 并 503）；双投影安全选源：事件账合法非空且阶段与 legacy 一致才选 `event_log`，否则 legacy 兜底；内部 detail 暴露 `lifecycle_shadow`；**证据/CR/交接/phase 推进仍未接事件账写入；旧数据不迁移**；
  * SMTP 真实阿里云外发已验收（2026-12-21）、ClamAV 1.5.5 接入上传扫描（默认关闭，fail-closed）；模拟 PostgreSQL synthetic 基准（source=synthetic，非 L3）。
- **当前 known limitations 必须准确留在 README 与 release notes**：
  * 开发第一版/内部验收，非生产正式版、非真实 L3、非客户上线验收；
  * 真实 L3 / 独立 DBA / 反事实 / 生产效果测量仍**未做**（模拟 PostgreSQL 产出 `source=synthetic`、`l3_acceptance=false`、`dba_reviewed=false`，ground truth 是合成预期，不能冒充 L3/DBA）；
  * 事件账只接 AC/Go-Live 新签认，其它写入未接、旧数据不迁移不补录；
  * Template Catalog 持久化/CLI/内部只读 API/UI 已完成但保存仅 CLI、不自动认证、未接 Portal/事件账；
  * 真实部署前需重设/轮换本地生成的 SMTP 密码、更新 ClamAV 病毒库并确认扫描器启用决策；本地 secrets/helper 不入库。
- **删除/改写 README 中过时口径**：旧 `3754 tests`/`2026-12-21 基线`、旧“Template Catalog 仅契约”、旧“事件账未接 Portal 写入”、旧“SSE 退化轮询”、旧“FDE 重型管理台未做”、旧“FDE 最小 CLI（只列 CLI）”；不要保留自相矛盾的“已知限制”。
- **保留并整理**：品牌定位/本仓是执行内核、三块真正要造的 + 不做（红线/不做第二状态机等）、快速开始、运行账轮转（T17a）、六条红线、命名说明与两个 GitHub 库区别（代码仓 `qlheric/bandi-core` / 产品制度仓 `qlheric/bandi`）、凭据纪律。去除过时/重复内容，按新读者能读懂的方式分节（建议：定位→当前版本与进度→核心能力/边界→快速开始→FDE/Portal/管理台→文档导航→目录→红线/治理→命名→凭据）。

### A. `README.md`（重点重构）
- 用清晰结构重写（不要只在顶部追加一段）；建议篇幅紧凑，保持现有重要信息但不堆叠历史；所有链接使用相对链接且指向实际存在文件（`docs/release-v0.1.0.md`、`fde-template-catalog-store.md`、`fde-event-ledger-portal.md` 等）。
- “现在到哪了”表/列表更新到 current master；测试数用 collect 确认数/最新全仓结果，并标明 v0.1.0 tag 3750 与 master 3924 的区别（不要混）。
- FDE 交付能力用简洁分组：管理台/管理页操作、Portal OTP/邀请/发布、Template Catalog、事件账、索引顾问/模拟库、SMTP/ClamAV、E2E。
- 明确“已知限制/Tag 说明”；不要声称未做项已完成；不要写实际密钥/邮箱/手机等个人数据。
- `pyproject.toml` 仅可选改 `description` 为更准确的当前项目描述（如“班底执行内核：dispatch⇄run 翻译、交付门禁、FDE/Client Portal 与事件治理”）；版本保持 `0.1.0`（不 bump）。

### B. `docs/release-v0.1.0.md`（整理堆叠增补，保留历史）
- 当前文件顶部堆了很多 `tag 后 v0.1.x 增补（TASK-113...TASK-118）` 长句、顺序 118 在 117 前、旧 TASK-116 说未接 API/UI 与后文矛盾；请**重构为清晰结构**：
  * 保留“v0.1.0 历史发布（tag 157b896，3750 passed/4 skipped）”事实与当时验证；
  * 新增/整理一节“当前 master 的 v0.1.x 增量（未另打 tag）”：按 TASK-113→118 顺序概括（OTP/SSE、管理台 114/115/117、Template Catalog 116/117、事件账 118），删除重复/过时的“未接 API/UI / 事件账仍未接”自相矛盾句；
  * 更新验收证据表加入**最新全仓 3924 passed, 4 skipped, 0 failed（2026-12-22）**与当前收集数；保留历史数字不篡改；
  * Known limitations 按当前真实状态整理（见 §2），不要再写 Template Catalog 仅契约/事件账未接 Portal 写入（应写仅 AC/Go-Live 签认已接、其它未接）、不要写 SSE 退化轮询/重型管理台未做；
  * 下一步 v0.1.x 列表标清已完成项与剩余（证据/CR/交接/phase 事件写入、旧数据策略、Template Catalog 事件账/人工认证、真实 L3/DBA 等）；不要承诺未做；
  * 文档链接有效，日期/提交引用准确。
- 允许改标题副标为“v0.1.0 历史发布 + v0.1.x 增量”但保留 release-v0.1.0 文件名不变（README/旧链接继续有效）。

### C. `docs/fde-portal-runbook.md`（只修过时/矛盾）
- 至少修复 §5.2/§6 等仍写“事件账未接 Portal 写入”“Template Catalog 仅契约”“FDE 重型管理台未做”的句子（当前已部分更新，以 grep 结果为准）→ 统一为当前状态（AC/Go-Live 已接事件账、证据/CR/交接/phase 未接；Template Catalog 存储+CLI+只读 API/UI 已完成、未接 Portal/事件账；管理台三片已完成）。
- 将文档头部简介/操作说明如有残留“FDE 最小 CLI…”可选更新为“最小 CLI + FDE 重型管理台”；保留安全/运维内容，不大改不相关段落。
- 确保没有 `3754`/旧测试数误导（runbook 不必列历史 tag 数字；如有则更新/标明）。
- 可选新增 `docs/STATUS.md`（一页当前状态展示，链接 README/release note 和 STAGE12；如不加也 OK；若加必须准确精简）。

## 3. 验收判据

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 基线/收集数 | `Set-Location 'G:\Agentwork_v2'; git rev-parse --short HEAD; git status --porcelain -uall; & '.\.venv\Scripts\python.exe' -m pytest tests --collect-only -q -p no:cacheprovider | Select-Object -Last 2` | HEAD 仍 f0203e0 基线；收集数回执写入 |
| 2 | 过时口径 grep | `Set-Location 'G:\Agentwork_v2'; Select-String -Path README.md,docs\release-v0.1.0.md,docs\fde-portal-runbook.md -Pattern '3754 tests|3754 条|Template Catalog 仅契约|事件账未接 Portal 写入|FDE 重型管理台未做|SSE 退化轮询|事件账仍未接 Portal|未接 API / UI'`（以最终文案为准；历史 tag 3750 可保留需标清） | 无过时/矛盾表述（如个别历史说明必须保留，回执逐条说明） |
| 3 | 链接/卫生 | `Set-Location 'G:\Agentwork_v2'; git diff --check; git status --porcelain -uall` | diff 无空白错误；仅 Boundary + 既有 receipts；无代码/测试改动 |
| 4 | 可读/准确 | 人工核对 README/release notes/runbook；链接存在；测试数/tag/提交/限制口径与 §2 一致 | 通过 |

## 4. 禁区

- 不 commit/push/tag；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts/`var/secrets`；不改业务代码/测试/配置/旧 `.handoff` 报告/旧数据；不新建 tag/不 bump version；不写真实凭据/个人数据；不把未做项说成已完成；不把开发第一版说成生产/真实 L3 验收。
## 5. 回滚

回退 Boundary 文档到 `f0203e0` 并删可选新增 `STATUS.md`/回执；不影响代码/数据。
## 6. 回执要求

写 `.handoff/outbox/RESULT-119.md`：改了哪些文档、README 重构摘要、release notes 整理摘要、runbook 矛盾修复、§3 实际输出、链接/旧口径核对结果、下次第一件事。禁止 raw token/OTP/密码/真实凭据。
