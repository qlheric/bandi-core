老大，评审完成：**当前可作内部演示，不能验收为客户交付闭环。** 已确认权限隔离、草稿外发、批准版本绑定等 P1 问题；全程未修改文件、未 commit/push。

# FDE Cross Review — Codex

评审日期：2026-12-16。已完整读取指定 brief，并按 A、B 两轨审查决策、实现、测试及 RESULT-062～068。

范围锁定：`8977ac4`，Portal 实现比较范围 `e5ea6d0..8977ac4`。现场 HEAD 为 `8838552`，其后仅新增评审文档，目标实现无差异。未读取其他交叉评审报告；预先存在的 `fde-portal/review-receipts/` 未读取、未改动。

> 🧠 **From Hindsight memory (未决事项与开放问题)** — 记忆将 TASK-062～068 登记为已交付、验收；本次据此定位回执，并重新核对固定提交中的实现。

**严重度口径：**本次未发现已证实的 P0；以下 P1 阻止客户数据接入或可信批准，P2 为功能、完整性及恢复缺口，P3 为记录与配置口径问题。

## A. 全量设计评审

### 结论（≤120 字）

五对象与只读四页已经成形，但密级权威、只读评审、客户发布版本及上线签认尚未贯通。门户增加的认证、批准、CR、上传链路明显扩大了 v0.1；应先完成单客户、单交付物的可核证闭环。

### 发现（按严重度）

**A1 · P1｜请求能够降低任务密级，Engagement 分级未成为权威。**

- **证据：**[server.py:2765](/G:/Agentwork_v2/v2/console/server.py:2765) 先复制任务，再以请求体的 `data_level` 覆盖；[policy.py:60](/G:/Agentwork_v2/v2/console/policy.py:60) 仅检查这个字典，没有读取 Engagement。亲跑结果：L3 被阻止，覆盖为 L1 后不再阻止。
- **影响：**已有 L3 任务可被一次派单请求降为 L1，违反 D-007 的默认拒绝及分级路由要求。
- **建议：**服务端读取 Engagement 权威等级；任务只能收紧，降低密级必须经过独立授权与审计。

**A2 · P1｜评审换了模型家族，却仍获得工作区写权限。**

- **证据：**[router.py:122](/G:/Agentwork_v2/v2/console/router.py:122) 将 review 路由给 Codex/Antigravity；[server.py:1014](/G:/Agentwork_v2/v2/console/server.py:1014) 调用 `run_agent` 未传 `readonly`。其[默认值为 False](/G:/Agentwork_v2/v2/console/agent_adapters.py:473)，Codex 因而使用 [`workspace-write`](/G:/Agentwork_v2/v2/console/agent_adapters.py:411)，Antigravity 也不会启用 plan 模式。
- **影响：**评审者能够改变待审实现，职责分离只有模型路由，没有执行权限保障。
- **建议：**评审角色显式传递只读权限，绑定冻结 SHA，并检查前后源码身份；人工 pin 后也应核对实际模型家族。

**A3 · P1｜内部上线判断与客户双签各有一套权威，存在假闭环。**

- **证据：**[Portal 状态](/G:/Agentwork_v2/v2/portal/approvals.py:287) 从批准记录推导；[FDE 下一步](/G:/Agentwork_v2/v2/fde/api.py:64) 仅凭 `packet.status == "signed"` 提示“进入运营复查”。[模型校验](/G:/Agentwork_v2/v2/fde/models.py:146) 只要求证据、签字列表非空，不核客户双签、当前 SHA 或 Handover。
- **影响：**内部可以显示已签、进入运营，客户门户仍待批或已拒绝；反方向也没有可靠收尾链。
- **建议：**两面消费同一签认事件，统一推导 readiness。审批元数据应与被批准内容分离：当前 packet 状态、signoffs 参与[快照哈希](/G:/Agentwork_v2/v2/portal/snapshots.py:148)，直接回写它们会让刚完成的批准立即过期。

**A4 · P2｜CR 正常入口不能完成 FDE 评估，紧急首签也不可达。**

- **证据：**[写路由清单](/G:/Agentwork_v2/v2/portal/http_api.py:530) 没有评估入口；`assess_change_request` 的运行消费者搜索只命中定义、示例。唯一[决定入口](/G:/Agentwork_v2/v2/portal/http_api.py:635) 只允许 `client_approver`，而紧急单[第一步要求 FDE Lead](/G:/Agentwork_v2/v2/portal/change_requests.py:302)。亲跑：评估路由未注册，Lead 投票返回 `403 forbidden`。
- **影响：**客户提交后停在 `requested`；单测通过不能证明用户能走完整流程。[HTTP 测试](/G:/Agentwork_v2/tests/unit/test_portal_http.py:322) 直接调用 Python 内核补做评估，绕开了缺失入口。
- **建议：**提供受内部身份保护的评估与 Lead 首签入口，再从客户提交起验证整条链。

**A5 · P2｜证据“存在”被显示成“验证通过”。**

- **证据：**[fde-ui/App.tsx:573](/G:/Agentwork_v2/fde-ui/src/App.tsx:573) 发现未作废的 `eval/shadow` 引用就显示 `PASS`；[同文件:701](/G:/Agentwork_v2/fde-ui/src/App.tsx:701) 只要 packet 存在就标记“Runbook 实测”。
- **影响：**失败评测、未验证引用也能制造绿色交付信号，违反 D-020 的零假完成。
- **建议：**引用存在显示“已关联”；PASS、实测、独立操作必须消费对应结果和验证记录，缺失时显示未验证。

**A6 · P2｜已废止的七段生命周期仍是实际 schema 和页面口径。**

- **证据：**[D-021/D-043](/G:/Agentwork_v2/docs/decisions/2026-12-11-fde-product-decisions.md:12) 已改为客户四步、内部五段；[models.py:23](/G:/Agentwork_v2/v2/fde/models.py:23)、[fde-ui/types.ts:2](/G:/Agentwork_v2/fde-ui/src/types.ts:2)、[Portal 阶段条](/G:/Agentwork_v2/fde-portal/src/App.tsx:35) 仍使用旧七段。
- **影响：**Phase 0 准入、Draft/Active 与页面阶段无法对应；阶段仍可作为普通字段直接构造。
- **建议：**冻结准入资格与交付阶段的映射，阶段消费签认事件，统一两个前端口径。

**A7 · P2｜candidate 标记没有限制自动路由资格。**

- **证据：**[agenthub.py:188](/G:/Agentwork_v2/v2/console/agenthub.py:188) 将 Antigravity 标为 `verified=False`、candidate，并写明未验证不进主链；[router.py:128](/G:/Agentwork_v2/v2/console/router.py:128) 已将其放进自动回退链。[run_agent](/G:/Agentwork_v2/v2/console/agent_adapters.py:478) 不检查激活资格。
- **影响：**D-022 的 candidate→verified→active 没有成为执行门。
- **建议：**candidate 只允许显式评测；生产自动路由检查激活状态、能力、数据权限和实际模型家族。

**A8 · P2｜标准、紧急 CR 缺少批准依据与后续义务。**

- **证据：**[change_requests.py:263](/G:/Agentwork_v2/v2/portal/change_requests.py:263) 只凭 FDE 传入 `standard` 就直接批准，没有预授权目录条目、版本引用。[CR 模型](/G:/Agentwork_v2/v2/portal/change_requests.py:63) 没有紧急单复盘期限、补证据及逾期字段；[第二票](/G:/Agentwork_v2/v2/portal/change_requests.py:351) 直接进入批准终态。
- **影响：**程序只能证明“FDE 标成标准”，不能证明命中预授权；D-064 的 24h 补复盘没有闭环。
- **建议：**标准单绑定目录依据；紧急单区分“允许实施”与“补证完成”，记录期限、责任人和逾期状态。

**A9 · P3｜实现模型线路文档冲突，实际 provider 未验证。**

- **证据：**[brief:12](/G:/Agentwork_v2/docs/reports/fde-cross-review-brief-20261215.md:12) 指定 `cc 10`；[AGENTS.md:44](/G:/Agentwork_v2/AGENTS.md:44) 指定 `cc14opus5.5`、另一线路。Codex 默认值则已明确为 [`gpt-6.1-sol`](/G:/Agentwork_v2/v2/console/agent_adapters.py:69)。
- **影响：**同为 Opus 5.5 不能证明线路、权限及计费来源相同，回执中的“Claude Code”也不足以辨认。
- **建议：**统一生效配置来源，在回执保留非敏感的线路、模型和权限证据。本次未调用真实模型核对。

### 决策一致性与范围判断

- **对象范围尚未正式收口：**[D-038](/G:/Agentwork_v2/docs/decisions/2026-12-11-fde-product-decisions.md:14) 仍写九个 v0.1 对象；实现采用五个对象族。旧合成报告中的“五对象”是建议，本次所查记录未找到替代 D-038 的 ACCEPTED 决策。五对象内核、只读四页可以是阶段交付，不能等价为全部决策已经落实。
- **已有明确兼容关系：**单 FDE 与两个客户批准人不冲突；人工发送邀请与 Go-Live 必须邮箱 OTP 不冲突；禁止客户直接编辑 ARD 与提交结构化 CR 不冲突。
- **仍需定义：**D-004 的 10% 预算分母和耗尽处理；D-035 的 E0–E4 可执行判据；D-052 Reviewer“只评论”与 CR、上传权限矩阵；D-057 对 CR 批准版本的适用范围。后者不能直接套用“整个 Engagement 变化就作废 CR”，否则实施已批准变更本身又会使授权失效。
- **旧评审部分问题已修：**[policy.py:80](/G:/Agentwork_v2/v2/console/policy.py:80) 已默认禁止自动验收；[merge_queue.py:127](/G:/Agentwork_v2/v2/console/merge_queue.py:127) 已按签字 SHA 合并；review 已换成真实跨家族通道。不能继续沿用旧报告的“完全没有闸门”结论。

### 建议 v0.1 保留 / 延期

保留单客户、单交付物、文件导入的只读顾问，以及 AC→Task→Evidence→签认的证据链；四页先准确展示已发布、已验证内容。

针对 Portal 新增负担，建议延期以下三项，**这是本次范围建议，尚非已接受决策**：

1. **在线 Go-Live OTP 双签：**保留禁用和明确提示，待真实发送、版本绑定、双面状态消费完成后启用。
2. **标准/高风险/紧急 CR 自动流程：**先完成普通 CR 的提交→评估→单人批准；其他类别通过人工留证据处理。
3. **在线上传与扫描服务：**首轮用人工受控导入；真实扫描器、资源限制及故障恢复验证后开放上传。

已明确排除的委托审批、SSO、法律电子签、完整管理台和多租户计费，属于已接受延期，不列为实现 bug。SMTP 发信、comments、客户可见演示、真实浏览器 E2E 是 brief 已披露未完成项；披露本身不构成验收证据。

## B. Portal 代码安全评审

### 结论

认证、OTP、可见性过滤和批准内核具备实质控制；**HTTP 接线与跨模块消费破坏了其中部分保证**。目前不应接客户机密数据或将门户状态作为可信验收结果。

### Findings（P0–P3）

**B1 · P1｜同一服务的内部 GET 绕过门户权限。**

- **位置/证据：**[server.py:1532](/G:/Agentwork_v2/v2/console/server.py:1532) 直接分派内部 GET；[FDE 路由](/G:/Agentwork_v2/v2/console/server.py:1834) 不校验会话、内部令牌或 Engagement；[消费者](/G:/Agentwork_v2/v2/fde/api.py:124) 原样返回内部证据。无凭据内存请求得到 `HTTP=200 internal_evidence=internal`。
- **影响：**客户来源只要能访问这些路径，就能绕过 Portal 的跨项目限制及 internal/client 过滤；tasks、traces 也存在同类未鉴权读取。
- **建议：**内部 GET 也鉴权，或客户入口严格只转发 `/portal/*`、`/api/portal/*`。
- **边界：**[服务器默认限制回环](/G:/Agentwork_v2/v2/console/server.py:3940)；本次未验证远程代理暴露，不能据此声称已发生公网泄露。

**B2 · P1｜未发布 ARD 草稿和内部扩展字段进入客户响应。**

- **位置/证据：**[snapshots.py:143](/G:/Agentwork_v2/v2/portal/snapshots.py:143) 直接取最新 ARD，不检查发布状态；[payload](/G:/Agentwork_v2/v2/portal/snapshots.py:156) 原样包含 ARD、packet。[HTTP:388](/G:/Agentwork_v2/v2/portal/http_api.py:388) 直接返回。探针确认 `draft`、内部 assumption、packet signoff 备注均进入客户 payload。
- **影响：**Evidence 默认 internal 的控制无法保护其他对象，违反 D-061。
- **建议：**建立显式客户发布版本及字段白名单，默认排除 draft 和内部扩展字段；前端不显示不等于未外发。

**B3 · P1｜旧页面批准会落到客户未审阅的新快照。**

- **位置/证据：**[AC 路由:654](/G:/Agentwork_v2/v2/portal/http_api.py:654)、[Go-Live 路由:680](/G:/Agentwork_v2/v2/portal/http_api.py:680) 自行封存当前 SHA，忽略客户提交的 SHA；[前端:146](/G:/Agentwork_v2/fde-portal/src/api.ts:146) 甚至不发送审阅 SHA。
- **复现：**客户看 A→内容变 B→提交 A；亲跑两个路由均返回 `200`，记录 B。内核 stale 校验存在，但调用方替换了输入。OTP [绑定项目、邮箱、purpose](/G:/Agentwork_v2/v2/portal/otp.py:90)，没有绑定快照。
- **影响：**批准证据不能证明批准人审阅过被签内容，直接破坏 D-057。
- **建议：**GET 返回内容身份；POST 必须提交同一 SHA，缺失或过期拒绝，禁止自动代换；批准授权同时绑定项目、邮箱、快照及步骤。

**B4 · P2｜CSRF 丢失后写操作无法恢复，退出仍显示成功。〔已知未解决项〕**

- **位置/证据：**[api.ts:42](/G:/Agentwork_v2/fde-portal/src/api.ts:42) 仅从 sessionStorage 取 CSRF；[GET session](/G:/Agentwork_v2/v2/portal/http_api.py:474) 不提供恢复机制。新标签页可读、写请求 403。[logout:129](/G:/Agentwork_v2/fde-portal/src/api.ts:129) 无论失败都清 CSRF；[App:206](/G:/Agentwork_v2/fde-portal/src/App.tsx:206) 吞掉全部退出错误后显示“已安全退出”。
- **影响：**会话实际仍有效，用户却获得已撤销的错误反馈；重新打开已经消费的一次性邀请也不能修复。
- **建议：**为有效会话提供受保护的 CSRF 恢复/轮换；服务端确认撤销后才显示安全退出。

**B5 · P2｜AC 历史幂等匹配导致“批准成功，最终仍拒绝”。**

- **位置/证据：**[approvals.py:173](/G:/Agentwork_v2/v2/portal/approvals.py:173) 扫描全部历史，同决定就返回旧记录；[状态消费者](/G:/Agentwork_v2/v2/portal/http_api.py:334) 取最后决定。亲跑“批准→拒绝→批准”，第三次返回第一次批准，记录仍两条，状态仍 `rejected`。
- **影响：**成功响应与当前有效决定不一致。
- **建议：**采用请求幂等键；明确改票规则，仅把当前有效决定的同值重试视为幂等。

**B6 · P2｜损坏的封存快照会被重新封存覆盖。**

- **位置/证据：**[snapshots.py:176](/G:/Agentwork_v2/v2/portal/snapshots.py:176) 已有文件内容损坏或哈希不符时，继续 `_write_json` 覆盖。亲跑：`overwrite_count=1 original_capture_preserved=False`。
- **影响：**抹掉原始封存字节、时间和篡改痕迹，与文件声明的不可变保证冲突。
- **建议：**已存在路径损坏即报 `corrupt` 并保留原字节；恢复走显式流程。

**B7 · P2｜查看、过期和部分拒绝路径缺少审计。**

- **位置/证据：**[GET 分派](/G:/Agentwork_v2/v2/portal/http_api.py:470)、[错误处理](/G:/Agentwork_v2/v2/portal/http_api.py:518) 直接响应；[OTP 拒绝路径](/G:/Agentwork_v2/v2/portal/otp.py:133) 直接抛错。内存探针中，邀请过期和成功查看的审计增量均为 0；[上传拒绝测试](/G:/Agentwork_v2/tests/unit/test_portal_uploads.py:418) 还明确断言审计为空。
- **影响：**D-065 要求的查看、过期及异常访问轨迹不能重建。
- **建议：**统一记录读取、拒绝和失败事件，包含操作者、对象、结果；禁止记录原始凭据。

**B8 · P2｜业务决定已保存、审计失败后无法恢复。**

- **位置/证据：**[approvals.py:182](/G:/Agentwork_v2/v2/portal/approvals.py:182)、[change_requests.py:358](/G:/Agentwork_v2/v2/portal/change_requests.py:358) 均先保存业务，再追加审计。注入审计 `OSError` 后重试：`records=1 audit_attempts=1 returned_success=True`，没有补写审计。
- **影响：**存在永久缺失审计的有效批准；CR 终态重试则直接拒绝。
- **建议：**持久化待审计事件，提供幂等补写、重启恢复及故障判据。

**B9 · P2｜内核允许的 25MiB 文件无法通过 HTTP 上传。**

- **位置/证据：**[uploads.py:55](/G:/Agentwork_v2/v2/portal/uploads.py:55) 允许 26,214,400 bytes；[api.ts:188](/G:/Agentwork_v2/fde-portal/src/api.ts:188) 转 base64；[HTTP 上限](/G:/Agentwork_v2/v2/portal/http_api.py:53) 为 33,554,432 bytes。文件仅 base64 就需 34,952,536 bytes，亲跑返回 `413 payload_too_large`。
- **影响：**实际文件上限略低于 24MiB，与界面、内核及边界测试口径不一致。
- **建议：**按编码膨胀及 JSON 开销设置上限，或采用受限二进制上传；补 HTTP 层真实边界用例。

**B10 · P3｜审计上下文缺失，截断被当作脱敏。**

- **位置/证据：**[auth.py:134](/G:/Agentwork_v2/v2/portal/auth.py:134) 仅截断 IP/UA；[兑换](/G:/Agentwork_v2/v2/portal/http_api.py:587) 和[退出](/G:/Agentwork_v2/v2/portal/http_api.py:611) 之外的批准、CR、OTP、上传未传 HTTP 上下文，通常为空。
- **影响：**无法可靠关联请求；短 IP/UA 仍保持原文，不满足 D-065 的脱敏要求。
- **建议：**统一传递请求上下文，定义明确的脱敏规则。

CR 的入口、标准目录及紧急义务问题见 A4、A8，同属本轨代码缺口，不重复计数。

### 已核实无问题的关键控制

以下结论限于对应内核或路径，不能覆盖上述集成缺陷。

| 控制 | 核实结果与证据 |
|---|---|
| 邀请、会话 | 256-bit 随机邀请、仅存哈希、24h、单次；会话 8h/空闲30m，撤销阻止关联会话。[auth.py:193](/G:/Agentwork_v2/v2/portal/auth.py:193) |
| OTP 内核 | 项目/邮箱绑定、10分钟、五错锁定、消费后拒绝重放成立。[otp.py:133](/G:/Agentwork_v2/v2/portal/otp.py:133) |
| Go-Live 内核 | business→risk、不同邮箱、拒绝原因、任一拒绝终止成立；HTTP 版本错绑另见 B3。[approvals.py:252](/G:/Agentwork_v2/v2/portal/approvals.py:252) |
| CR 内核 | 禁自批、顺序及不同邮箱、终态限制、禁止重新评估降风险成立。[change_requests.py:338](/G:/Agentwork_v2/v2/portal/change_requests.py:338) |
| Evidence | 默认 internal，仅显式 client 且未作废进入快照，packet 的内部证据 ID 被过滤。[snapshots.py:117](/G:/Agentwork_v2/v2/portal/snapshots.py:117) |
| 上传 | 扩展名白名单、`vbaProject.bin` 检测、声明解压体积限制、随机存储名；扫描器缺失/异常为 failed；非 clean 禁读，下载复核哈希。[uploads.py:197](/G:/Agentwork_v2/v2/portal/uploads.py:197)、[uploads.py:347](/G:/Agentwork_v2/v2/portal/uploads.py:347) |
| 静态与前端 | 静态路径 resolve 后检查目录边界；邀请 token 从 URL 移除；源码扫描未见 localStorage、console 泄露或危险 HTML 注入点，证据引用按文本呈现。[http_api.py:720](/G:/Agentwork_v2/v2/portal/http_api.py:720)、[App.tsx:157](/G:/Agentwork_v2/fde-portal/src/App.tsx:157) |

默认缺 SMTP 时，Go-Live 批准返回 503，属于正确的 fail-closed。但 [`smtp_ready()`](/G:/Agentwork_v2/v2/portal/http_api.py:106) 仅检查开关，[OTP 路由](/G:/Agentwork_v2/v2/portal/http_api.py:673) 没有发送器调用；置开关不能证明邮箱验证可用。[前端恒禁用](/G:/Agentwork_v2/fde-portal/src/App.tsx:87) 是已披露未完成项，不是本次发现的 OTP 绕过。

### 亲跑证据与测试可信度

只运行不需要文件夹具的测试，使用 `-B` 禁止字节码、`-p no:cacheprovider` 禁止 pytest 缓存、`-s` 关闭临时文件捕获。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -s -q tests/unit/test_portal_static.py::test_route_matchers tests/unit/test_portal_static.py::test_default_dist_points_to_fde_portal tests/unit/test_portal_static.py::test_frontend_has_no_external_urls_or_leaky_storage tests/unit/test_portal_static.py::test_frontend_uses_portal_api_only tests/unit/test_portal_static.py::test_frontend_four_pages_present tests/unit/test_portal_uploads.py::test_constants_and_error_hierarchy tests/unit/test_portal_uploads.py::test_validate_filename_cleans tests/unit/test_portal_uploads.py::test_validate_filename_rejects tests/unit/test_portal_uploads.py::test_validate_filename_length_boundary
```

真实输出：

```text
.......................
23 passed in 0.11s
```

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -s -q tests/unit/test_fde_models.py::test_engagement_requires_valid_ids_and_level tests/unit/test_fde_models.py::test_ard_requires_unique_acceptance_ids tests/unit/test_fde_models.py::test_signed_packet_requires_evidence_and_signoff tests/unit/test_portal_auth.py::test_hash_token_is_sha256_hex tests/unit/test_portal_auth.py::test_roles_contract tests/unit/test_portal_approvals.py::test_evidence_visibility_default_and_validation
```

真实输出：

```text
......
6 passed in 0.05s
```

关键故障探针通过 `python.exe -B -` 在内存执行，存储边界替换为内存容器；版本、泄漏及封存探针另安装禁写审计钩子。主评审亲跑输出：

```text
stale_AC: requested=aaaaaaaa recorded=bbbbbbbb HTTP=200
stale_GoLive: requested=aaaaaaaa recorded=bbbbbbbb HTTP=200
AC_vote=approved returned=approved records=1 projected=approved
AC_vote=rejected returned=rejected records=2 projected=rejected
AC_vote=approved returned=approved records=2 projected=rejected
unauthenticated_internal_GET HTTP=200 internal_evidence=internal
reseal_corrupt_snapshot overwrite_count=1 original_capture_preserved=False
audit_failure_retry records=1 audit_attempts=1 returned_success=True
CR_assess_route_registered=False
emergency_lead_vote HTTP=403 code=forbidden
```

这些探针执行了实际路由/内核，并替换 I/O；**不等于真实 HTTP 或浏览器 E2E**。

现有测试存在具体盲区：

- [前端四页测试](/G:/Agentwork_v2/tests/unit/test_portal_static.py:221) 检查字符串，不证明页面数据加载、按钮可用或处理器执行。
- [AC 幂等测试](/G:/Agentwork_v2/tests/unit/test_portal_approvals.py:300) 未覆盖决定往返。
- [快照篡改测试](/G:/Agentwork_v2/tests/unit/test_portal_approvals.py:238) 未覆盖正常批准前重新封存。
- [SMTP 成功测试](/G:/Agentwork_v2/tests/unit/test_portal_http.py:402) 使用测试已知验证码，不证明送达。
- 缺少旧页面提交、审计失败恢复、评估真实入口、紧急24h义务及跨进程并发的有效负例。

### 未验证 / 局限

- 未复跑需要落盘夹具的完整 pytest；原回执中的全量通过不能算本轮复验。
- 默认 pytest 捕获启动曾因临时目录不可写失败，改用 `-s` 后上述用例通过；该失败属于环境限制。
- 未验证真实浏览器、多标签恢复、SMTP 送达、真实扫描器、TLS/代理路径隔离、磁盘故障恢复及跨进程并发。
- Cookie 在普通 HTTP 上不带 Secure，见 [http_api.py:179](/G:/Agentwork_v2/v2/portal/http_api.py:179)；本地适配有依据，客户部署的 HTTPS/Secure 配置未验证。
- 未调用真实模型，未证明实际 provider、回退家族、CLI 权限或未授权云调用计数；未取得 D-019 要求的 L3 脱敏回放、DBA ground truth、客户独立操作和回滚证据。
- 收尾目标代码差异检查 exit 0；stderr 有 Git 全局 ignore 权限警告。**没有代码改动、评审文件落盘或提交；以上 P1 与验证缺口仍待处理。**
hook: Stop
hook: Stop
hook: Stop Completed
hook: Stop Completed
tokens used
237,589
老大，评审完成：**当前可作内部演示，不能验收为客户交付闭环。** 已确认权限隔离、草稿外发、批准版本绑定等 P1 问题；全程未修改文件、未 commit/push。

# FDE Cross Review — Codex

评审日期：2026-12-16。已完整读取指定 brief，并按 A、B 两轨审查决策、实现、测试及 RESULT-062～068。

范围锁定：`8977ac4`，Portal 实现比较范围 `e5ea6d0..8977ac4`。现场 HEAD 为 `8838552`，其后仅新增评审文档，目标实现无差异。未读取其他交叉评审报告；预先存在的 `fde-portal/review-receipts/` 未读取、未改动。

> 🧠 **From Hindsight memory (未决事项与开放问题)** — 记忆将 TASK-062～068 登记为已交付、验收；本次据此定位回执，并重新核对固定提交中的实现。

**严重度口径：**本次未发现已证实的 P0；以下 P1 阻止客户数据接入或可信批准，P2 为功能、完整性及恢复缺口，P3 为记录与配置口径问题。

## A. 全量设计评审

### 结论（≤120 字）

五对象与只读四页已经成形，但密级权威、只读评审、客户发布版本及上线签认尚未贯通。门户增加的认证、批准、CR、上传链路明显扩大了 v0.1；应先完成单客户、单交付物的可核证闭环。

### 发现（按严重度）

**A1 · P1｜请求能够降低任务密级，Engagement 分级未成为权威。**

- **证据：**[server.py:2765](/G:/Agentwork_v2/v2/console/server.py:2765) 先复制任务，再以请求体的 `data_level` 覆盖；[policy.py:60](/G:/Agentwork_v2/v2/console/policy.py:60) 仅检查这个字典，没有读取 Engagement。亲跑结果：L3 被阻止，覆盖为 L1 后不再阻止。
- **影响：**已有 L3 任务可被一次派单请求降为 L1，违反 D-007 的默认拒绝及分级路由要求。
- **建议：**服务端读取 Engagement 权威等级；任务只能收紧，降低密级必须经过独立授权与审计。

**A2 · P1｜评审换了模型家族，却仍获得工作区写权限。**

- **证据：**[router.py:122](/G:/Agentwork_v2/v2/console/router.py:122) 将 review 路由给 Codex/Antigravity；[server.py:1014](/G:/Agentwork_v2/v2/console/server.py:1014) 调用 `run_agent` 未传 `readonly`。其[默认值为 False](/G:/Agentwork_v2/v2/console/agent_adapters.py:473)，Codex 因而使用 [`workspace-write`](/G:/Agentwork_v2/v2/console/agent_adapters.py:411)，Antigravity 也不会启用 plan 模式。
- **影响：**评审者能够改变待审实现，职责分离只有模型路由，没有执行权限保障。
- **建议：**评审角色显式传递只读权限，绑定冻结 SHA，并检查前后源码身份；人工 pin 后也应核对实际模型家族。

**A3 · P1｜内部上线判断与客户双签各有一套权威，存在假闭环。**

- **证据：**[Portal 状态](/G:/Agentwork_v2/v2/portal/approvals.py:287) 从批准记录推导；[FDE 下一步](/G:/Agentwork_v2/v2/fde/api.py:64) 仅凭 `packet.status == "signed"` 提示“进入运营复查”。[模型校验](/G:/Agentwork_v2/v2/fde/models.py:146) 只要求证据、签字列表非空，不核客户双签、当前 SHA 或 Handover。
- **影响：**内部可以显示已签、进入运营，客户门户仍待批或已拒绝；反方向也没有可靠收尾链。
- **建议：**两面消费同一签认事件，统一推导 readiness。审批元数据应与被批准内容分离：当前 packet 状态、signoffs 参与[快照哈希](/G:/Agentwork_v2/v2/portal/snapshots.py:148)，直接回写它们会让刚完成的批准立即过期。

**A4 · P2｜CR 正常入口不能完成 FDE 评估，紧急首签也不可达。**

- **证据：**[写路由清单](/G:/Agentwork_v2/v2/portal/http_api.py:530) 没有评估入口；`assess_change_request` 的运行消费者搜索只命中定义、示例。唯一[决定入口](/G:/Agentwork_v2/v2/portal/http_api.py:635) 只允许 `client_approver`，而紧急单[第一步要求 FDE Lead](/G:/Agentwork_v2/v2/portal/change_requests.py:302)。亲跑：评估路由未注册，Lead 投票返回 `403 forbidden`。
- **影响：**客户提交后停在 `requested`；单测通过不能证明用户能走完整流程。[HTTP 测试](/G:/Agentwork_v2/tests/unit/test_portal_http.py:322) 直接调用 Python 内核补做评估，绕开了缺失入口。
- **建议：**提供受内部身份保护的评估与 Lead 首签入口，再从客户提交起验证整条链。

**A5 · P2｜证据“存在”被显示成“验证通过”。**

- **证据：**[fde-ui/App.tsx:573](/G:/Agentwork_v2/fde-ui/src/App.tsx:573) 发现未作废的 `eval/shadow` 引用就显示 `PASS`；[同文件:701](/G:/Agentwork_v2/fde-ui/src/App.tsx:701) 只要 packet 存在就标记“Runbook 实测”。
- **影响：**失败评测、未验证引用也能制造绿色交付信号，违反 D-020 的零假完成。
- **建议：**引用存在显示“已关联”；PASS、实测、独立操作必须消费对应结果和验证记录，缺失时显示未验证。

**A6 · P2｜已废止的七段生命周期仍是实际 schema 和页面口径。**

- **证据：**[D-021/D-043](/G:/Agentwork_v2/docs/decisions/2026-12-11-fde-product-decisions.md:12) 已改为客户四步、内部五段；[models.py:23](/G:/Agentwork_v2/v2/fde/models.py:23)、[fde-ui/types.ts:2](/G:/Agentwork_v2/fde-ui/src/types.ts:2)、[Portal 阶段条](/G:/Agentwork_v2/fde-portal/src/App.tsx:35) 仍使用旧七段。
- **影响：**Phase 0 准入、Draft/Active 与页面阶段无法对应；阶段仍可作为普通字段直接构造。
- **建议：**冻结准入资格与交付阶段的映射，阶段消费签认事件，统一两个前端口径。

**A7 · P2｜candidate 标记没有限制自动路由资格。**

- **证据：**[agenthub.py:188](/G:/Agentwork_v2/v2/console/agenthub.py:188) 将 Antigravity 标为 `verified=False`、candidate，并写明未验证不进主链；[router.py:128](/G:/Agentwork_v2/v2/console/router.py:128) 已将其放进自动回退链。[run_agent](/G:/Agentwork_v2/v2/console/agent_adapters.py:478) 不检查激活资格。
- **影响：**D-022 的 candidate→verified→active 没有成为执行门。
- **建议：**candidate 只允许显式评测；生产自动路由检查激活状态、能力、数据权限和实际模型家族。

**A8 · P2｜标准、紧急 CR 缺少批准依据与后续义务。**

- **证据：**[change_requests.py:263](/G:/Agentwork_v2/v2/portal/change_requests.py:263) 只凭 FDE 传入 `standard` 就直接批准，没有预授权目录条目、版本引用。[CR 模型](/G:/Agentwork_v2/v2/portal/change_requests.py:63) 没有紧急单复盘期限、补证据及逾期字段；[第二票](/G:/Agentwork_v2/v2/portal/change_requests.py:351) 直接进入批准终态。
- **影响：**程序只能证明“FDE 标成标准”，不能证明命中预授权；D-064 的 24h 补复盘没有闭环。
- **建议：**标准单绑定目录依据；紧急单区分“允许实施”与“补证完成”，记录期限、责任人和逾期状态。

**A9 · P3｜实现模型线路文档冲突，实际 provider 未验证。**

- **证据：**[brief:12](/G:/Agentwork_v2/docs/reports/fde-cross-review-brief-20261215.md:12) 指定 `cc 10`；[AGENTS.md:44](/G:/Agentwork_v2/AGENTS.md:44) 指定 `cc14opus5.5`、另一线路。Codex 默认值则已明确为 [`gpt-6.1-sol`](/G:/Agentwork_v2/v2/console/agent_adapters.py:69)。
- **影响：**同为 Opus 5.5 不能证明线路、权限及计费来源相同，回执中的“Claude Code”也不足以辨认。
- **建议：**统一生效配置来源，在回执保留非敏感的线路、模型和权限证据。本次未调用真实模型核对。

### 决策一致性与范围判断

- **对象范围尚未正式收口：**[D-038](/G:/Agentwork_v2/docs/decisions/2026-12-11-fde-product-decisions.md:14) 仍写九个 v0.1 对象；实现采用五个对象族。旧合成报告中的“五对象”是建议，本次所查记录未找到替代 D-038 的 ACCEPTED 决策。五对象内核、只读四页可以是阶段交付，不能等价为全部决策已经落实。
- **已有明确兼容关系：**单 FDE 与两个客户批准人不冲突；人工发送邀请与 Go-Live 必须邮箱 OTP 不冲突；禁止客户直接编辑 ARD 与提交结构化 CR 不冲突。
- **仍需定义：**D-004 的 10% 预算分母和耗尽处理；D-035 的 E0–E4 可执行判据；D-052 Reviewer“只评论”与 CR、上传权限矩阵；D-057 对 CR 批准版本的适用范围。后者不能直接套用“整个 Engagement 变化就作废 CR”，否则实施已批准变更本身又会使授权失效。
- **旧评审部分问题已修：**[policy.py:80](/G:/Agentwork_v2/v2/console/policy.py:80) 已默认禁止自动验收；[merge_queue.py:127](/G:/Agentwork_v2/v2/console/merge_queue.py:127) 已按签字 SHA 合并；review 已换成真实跨家族通道。不能继续沿用旧报告的“完全没有闸门”结论。

### 建议 v0.1 保留 / 延期

保留单客户、单交付物、文件导入的只读顾问，以及 AC→Task→Evidence→签认的证据链；四页先准确展示已发布、已验证内容。

针对 Portal 新增负担，建议延期以下三项，**这是本次范围建议，尚非已接受决策**：

1. **在线 Go-Live OTP 双签：**保留禁用和明确提示，待真实发送、版本绑定、双面状态消费完成后启用。
2. **标准/高风险/紧急 CR 自动流程：**先完成普通 CR 的提交→评估→单人批准；其他类别通过人工留证据处理。
3. **在线上传与扫描服务：**首轮用人工受控导入；真实扫描器、资源限制及故障恢复验证后开放上传。

已明确排除的委托审批、SSO、法律电子签、完整管理台和多租户计费，属于已接受延期，不列为实现 bug。SMTP 发信、comments、客户可见演示、真实浏览器 E2E 是 brief 已披露未完成项；披露本身不构成验收证据。

## B. Portal 代码安全评审

### 结论

认证、OTP、可见性过滤和批准内核具备实质控制；**HTTP 接线与跨模块消费破坏了其中部分保证**。目前不应接客户机密数据或将门户状态作为可信验收结果。

### Findings（P0–P3）

**B1 · P1｜同一服务的内部 GET 绕过门户权限。**

- **位置/证据：**[server.py:1532](/G:/Agentwork_v2/v2/console/server.py:1532) 直接分派内部 GET；[FDE 路由](/G:/Agentwork_v2/v2/console/server.py:1834) 不校验会话、内部令牌或 Engagement；[消费者](/G:/Agentwork_v2/v2/fde/api.py:124) 原样返回内部证据。无凭据内存请求得到 `HTTP=200 internal_evidence=internal`。
- **影响：**客户来源只要能访问这些路径，就能绕过 Portal 的跨项目限制及 internal/client 过滤；tasks、traces 也存在同类未鉴权读取。
- **建议：**内部 GET 也鉴权，或客户入口严格只转发 `/portal/*`、`/api/portal/*`。
- **边界：**[服务器默认限制回环](/G:/Agentwork_v2/v2/console/server.py:3940)；本次未验证远程代理暴露，不能据此声称已发生公网泄露。

**B2 · P1｜未发布 ARD 草稿和内部扩展字段进入客户响应。**

- **位置/证据：**[snapshots.py:143](/G:/Agentwork_v2/v2/portal/snapshots.py:143) 直接取最新 ARD，不检查发布状态；[payload](/G:/Agentwork_v2/v2/portal/snapshots.py:156) 原样包含 ARD、packet。[HTTP:388](/G:/Agentwork_v2/v2/portal/http_api.py:388) 直接返回。探针确认 `draft`、内部 assumption、packet signoff 备注均进入客户 payload。
- **影响：**Evidence 默认 internal 的控制无法保护其他对象，违反 D-061。
- **建议：**建立显式客户发布版本及字段白名单，默认排除 draft 和内部扩展字段；前端不显示不等于未外发。

**B3 · P1｜旧页面批准会落到客户未审阅的新快照。**

- **位置/证据：**[AC 路由:654](/G:/Agentwork_v2/v2/portal/http_api.py:654)、[Go-Live 路由:680](/G:/Agentwork_v2/v2/portal/http_api.py:680) 自行封存当前 SHA，忽略客户提交的 SHA；[前端:146](/G:/Agentwork_v2/fde-portal/src/api.ts:146) 甚至不发送审阅 SHA。
- **复现：**客户看 A→内容变 B→提交 A；亲跑两个路由均返回 `200`，记录 B。内核 stale 校验存在，但调用方替换了输入。OTP [绑定项目、邮箱、purpose](/G:/Agentwork_v2/v2/portal/otp.py:90)，没有绑定快照。
- **影响：**批准证据不能证明批准人审阅过被签内容，直接破坏 D-057。
- **建议：**GET 返回内容身份；POST 必须提交同一 SHA，缺失或过期拒绝，禁止自动代换；批准授权同时绑定项目、邮箱、快照及步骤。

**B4 · P2｜CSRF 丢失后写操作无法恢复，退出仍显示成功。〔已知未解决项〕**

- **位置/证据：**[api.ts:42](/G:/Agentwork_v2/fde-portal/src/api.ts:42) 仅从 sessionStorage 取 CSRF；[GET session](/G:/Agentwork_v2/v2/portal/http_api.py:474) 不提供恢复机制。新标签页可读、写请求 403。[logout:129](/G:/Agentwork_v2/fde-portal/src/api.ts:129) 无论失败都清 CSRF；[App:206](/G:/Agentwork_v2/fde-portal/src/App.tsx:206) 吞掉全部退出错误后显示“已安全退出”。
- **影响：**会话实际仍有效，用户却获得已撤销的错误反馈；重新打开已经消费的一次性邀请也不能修复。
- **建议：**为有效会话提供受保护的 CSRF 恢复/轮换；服务端确认撤销后才显示安全退出。

**B5 · P2｜AC 历史幂等匹配导致“批准成功，最终仍拒绝”。**

- **位置/证据：**[approvals.py:173](/G:/Agentwork_v2/v2/portal/approvals.py:173) 扫描全部历史，同决定就返回旧记录；[状态消费者](/G:/Agentwork_v2/v2/portal/http_api.py:334) 取最后决定。亲跑“批准→拒绝→批准”，第三次返回第一次批准，记录仍两条，状态仍 `rejected`。
- **影响：**成功响应与当前有效决定不一致。
- **建议：**采用请求幂等键；明确改票规则，仅把当前有效决定的同值重试视为幂等。

**B6 · P2｜损坏的封存快照会被重新封存覆盖。**

- **位置/证据：**[snapshots.py:176](/G:/Agentwork_v2/v2/portal/snapshots.py:176) 已有文件内容损坏或哈希不符时，继续 `_write_json` 覆盖。亲跑：`overwrite_count=1 original_capture_preserved=False`。
- **影响：**抹掉原始封存字节、时间和篡改痕迹，与文件声明的不可变保证冲突。
- **建议：**已存在路径损坏即报 `corrupt` 并保留原字节；恢复走显式流程。

**B7 · P2｜查看、过期和部分拒绝路径缺少审计。**

- **位置/证据：**[GET 分派](/G:/Agentwork_v2/v2/portal/http_api.py:470)、[错误处理](/G:/Agentwork_v2/v2/portal/http_api.py:518) 直接响应；[OTP 拒绝路径](/G:/Agentwork_v2/v2/portal/otp.py:133) 直接抛错。内存探针中，邀请过期和成功查看的审计增量均为 0；[上传拒绝测试](/G:/Agentwork_v2/tests/unit/test_portal_uploads.py:418) 还明确断言审计为空。
- **影响：**D-065 要求的查看、过期及异常访问轨迹不能重建。
- **建议：**统一记录读取、拒绝和失败事件，包含操作者、对象、结果；禁止记录原始凭据。

**B8 · P2｜业务决定已保存、审计失败后无法恢复。**

- **位置/证据：**[approvals.py:182](/G:/Agentwork_v2/v2/portal/approvals.py:182)、[change_requests.py:358](/G:/Agentwork_v2/v2/portal/change_requests.py:358) 均先保存业务，再追加审计。注入审计 `OSError` 后重试：`records=1 audit_attempts=1 returned_success=True`，没有补写审计。
- **影响：**存在永久缺失审计的有效批准；CR 终态重试则直接拒绝。
- **建议：**持久化待审计事件，提供幂等补写、重启恢复及故障判据。

**B9 · P2｜内核允许的 25MiB 文件无法通过 HTTP 上传。**

- **位置/证据：**[uploads.py:55](/G:/Agentwork_v2/v2/portal/uploads.py:55) 允许 26,214,400 bytes；[api.ts:188](/G:/Agentwork_v2/fde-portal/src/api.ts:188) 转 base64；[HTTP 上限](/G:/Agentwork_v2/v2/portal/http_api.py:53) 为 33,554,432 bytes。文件仅 base64 就需 34,952,536 bytes，亲跑返回 `413 payload_too_large`。
- **影响：**实际文件上限略低于 24MiB，与界面、内核及边界测试口径不一致。
- **建议：**按编码膨胀及 JSON 开销设置上限，或采用受限二进制上传；补 HTTP 层真实边界用例。

**B10 · P3｜审计上下文缺失，截断被当作脱敏。**

- **位置/证据：**[auth.py:134](/G:/Agentwork_v2/v2/portal/auth.py:134) 仅截断 IP/UA；[兑换](/G:/Agentwork_v2/v2/portal/http_api.py:587) 和[退出](/G:/Agentwork_v2/v2/portal/http_api.py:611) 之外的批准、CR、OTP、上传未传 HTTP 上下文，通常为空。
- **影响：**无法可靠关联请求；短 IP/UA 仍保持原文，不满足 D-065 的脱敏要求。
- **建议：**统一传递请求上下文，定义明确的脱敏规则。

CR 的入口、标准目录及紧急义务问题见 A4、A8，同属本轨代码缺口，不重复计数。

### 已核实无问题的关键控制

以下结论限于对应内核或路径，不能覆盖上述集成缺陷。

| 控制 | 核实结果与证据 |
|---|---|
| 邀请、会话 | 256-bit 随机邀请、仅存哈希、24h、单次；会话 8h/空闲30m，撤销阻止关联会话。[auth.py:193](/G:/Agentwork_v2/v2/portal/auth.py:193) |
| OTP 内核 | 项目/邮箱绑定、10分钟、五错锁定、消费后拒绝重放成立。[otp.py:133](/G:/Agentwork_v2/v2/portal/otp.py:133) |
| Go-Live 内核 | business→risk、不同邮箱、拒绝原因、任一拒绝终止成立；HTTP 版本错绑另见 B3。[approvals.py:252](/G:/Agentwork_v2/v2/portal/approvals.py:252) |
| CR 内核 | 禁自批、顺序及不同邮箱、终态限制、禁止重新评估降风险成立。[change_requests.py:338](/G:/Agentwork_v2/v2/portal/change_requests.py:338) |
| Evidence | 默认 internal，仅显式 client 且未作废进入快照，packet 的内部证据 ID 被过滤。[snapshots.py:117](/G:/Agentwork_v2/v2/portal/snapshots.py:117) |
| 上传 | 扩展名白名单、`vbaProject.bin` 检测、声明解压体积限制、随机存储名；扫描器缺失/异常为 failed；非 clean 禁读，下载复核哈希。[uploads.py:197](/G:/Agentwork_v2/v2/portal/uploads.py:197)、[uploads.py:347](/G:/Agentwork_v2/v2/portal/uploads.py:347) |
| 静态与前端 | 静态路径 resolve 后检查目录边界；邀请 token 从 URL 移除；源码扫描未见 localStorage、console 泄露或危险 HTML 注入点，证据引用按文本呈现。[http_api.py:720](/G:/Agentwork_v2/v2/portal/http_api.py:720)、[App.tsx:157](/G:/Agentwork_v2/fde-portal/src/App.tsx:157) |

默认缺 SMTP 时，Go-Live 批准返回 503，属于正确的 fail-closed。但 [`smtp_ready()`](/G:/Agentwork_v2/v2/portal/http_api.py:106) 仅检查开关，[OTP 路由](/G:/Agentwork_v2/v2/portal/http_api.py:673) 没有发送器调用；置开关不能证明邮箱验证可用。[前端恒禁用](/G:/Agentwork_v2/fde-portal/src/App.tsx:87) 是已披露未完成项，不是本次发现的 OTP 绕过。

### 亲跑证据与测试可信度

只运行不需要文件夹具的测试，使用 `-B` 禁止字节码、`-p no:cacheprovider` 禁止 pytest 缓存、`-s` 关闭临时文件捕获。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -s -q tests/unit/test_portal_static.py::test_route_matchers tests/unit/test_portal_static.py::test_default_dist_points_to_fde_portal tests/unit/test_portal_static.py::test_frontend_has_no_external_urls_or_leaky_storage tests/unit/test_portal_static.py::test_frontend_uses_portal_api_only tests/unit/test_portal_static.py::test_frontend_four_pages_present tests/unit/test_portal_uploads.py::test_constants_and_error_hierarchy tests/unit/test_portal_uploads.py::test_validate_filename_cleans tests/unit/test_portal_uploads.py::test_validate_filename_rejects tests/unit/test_portal_uploads.py::test_validate_filename_length_boundary
```

真实输出：

```text
.......................
23 passed in 0.11s
```

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -s -q tests/unit/test_fde_models.py::test_engagement_requires_valid_ids_and_level tests/unit/test_fde_models.py::test_ard_requires_unique_acceptance_ids tests/unit/test_fde_models.py::test_signed_packet_requires_evidence_and_signoff tests/unit/test_portal_auth.py::test_hash_token_is_sha256_hex tests/unit/test_portal_auth.py::test_roles_contract tests/unit/test_portal_approvals.py::test_evidence_visibility_default_and_validation
```

真实输出：

```text
......
6 passed in 0.05s
```

关键故障探针通过 `python.exe -B -` 在内存执行，存储边界替换为内存容器；版本、泄漏及封存探针另安装禁写审计钩子。主评审亲跑输出：

```text
stale_AC: requested=aaaaaaaa recorded=bbbbbbbb HTTP=200
stale_GoLive: requested=aaaaaaaa recorded=bbbbbbbb HTTP=200
AC_vote=approved returned=approved records=1 projected=approved
AC_vote=rejected returned=rejected records=2 projected=rejected
AC_vote=approved returned=approved records=2 projected=rejected
unauthenticated_internal_GET HTTP=200 internal_evidence=internal
reseal_corrupt_snapshot overwrite_count=1 original_capture_preserved=False
audit_failure_retry records=1 audit_attempts=1 returned_success=True
CR_assess_route_registered=False
emergency_lead_vote HTTP=403 code=forbidden
```

这些探针执行了实际路由/内核，并替换 I/O；**不等于真实 HTTP 或浏览器 E2E**。

现有测试存在具体盲区：

- [前端四页测试](/G:/Agentwork_v2/tests/unit/test_portal_static.py:221) 检查字符串，不证明页面数据加载、按钮可用或处理器执行。
- [AC 幂等测试](/G:/Agentwork_v2/tests/unit/test_portal_approvals.py:300) 未覆盖决定往返。
- [快照篡改测试](/G:/Agentwork_v2/tests/unit/test_portal_approvals.py:238) 未覆盖正常批准前重新封存。
- [SMTP 成功测试](/G:/Agentwork_v2/tests/unit/test_portal_http.py:402) 使用测试已知验证码，不证明送达。
- 缺少旧页面提交、审计失败恢复、评估真实入口、紧急24h义务及跨进程并发的有效负例。

### 未验证 / 局限

- 未复跑需要落盘夹具的完整 pytest；原回执中的全量通过不能算本轮复验。
- 默认 pytest 捕获启动曾因临时目录不可写失败，改用 `-s` 后上述用例通过；该失败属于环境限制。
- 未验证真实浏览器、多标签恢复、SMTP 送达、真实扫描器、TLS/代理路径隔离、磁盘故障恢复及跨进程并发。
- Cookie 在普通 HTTP 上不带 Secure，见 [http_api.py:179](/G:/Agentwork_v2/v2/portal/http_api.py:179)；本地适配有依据，客户部署的 HTTPS/Secure 配置未验证。
- 未调用真实模型，未证明实际 provider、回退家族、CLI 权限或未授权云调用计数；未取得 D-019 要求的 L3 脱敏回放、DBA ground truth、客户独立操作和回滚证据。
- 收尾目标代码差异检查 exit 0；stderr 有 Git 全局 ignore 权限警告。**没有代码改动、评审文件落盘或提交；以上 P1 与验证缺口仍待处理。**
