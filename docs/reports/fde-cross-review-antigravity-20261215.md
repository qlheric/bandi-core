老大，本次只读评审已全部完成（全程未修改任何文件，未执行写操作；已亲跑只读单测验证基线）。以下是严格按 brief 两轨格式整理的完整报告。

---

# FDE Cross Review — Antigravity

评审日期：2026-12-15  
范围/基线：仓库 `G:\Agentwork_v2`，HEAD `8977ac4`（Portal 范围 `e5ea6d0..8977ac4`）；覆盖账：可审核心文件 28 份，已审 28 份（决策台账 2 份、12-11 评审报告 2 份、回执 `RESULT-062..068` 共 7 份、`v2/fde/*` 3 份、`v2/portal/*` 10 份、`fde-portal/src/*` 4 份、`fde-ui/src/{App,api,types}.ts`、`v2/console/{server,policy,router,merge_queue,agenthub,agent_adapters,orchestrator,orchestrator_roles,model_catalog}.py` 及全部 `test_fde_*.py` / `test_portal_*.py` 8 份），跳过 0 份。亲跑只读测试：`.venv\Scripts\python.exe -m pytest tests/unit/test_fde_*.py tests/unit/test_portal_*.py -q -p no:cacheprovider` → **267 passed in 20.78s**。

---

## A. 全量设计评审

### 结论（≤120 字）
FDE 方向与安全意识扎实，但 **v0.1 已被 16 条 Portal 决策重新推向过重且出现“假闭环”**：同进程免鉴权内部 GET 破坏隔离、数据分级闸可绕过、FDE 工作台与 Portal 断链、Go-Live 被无 SMTP 自锁、模型路由三处口径分裂。应立即止血安全缺口，冻结 Portal 扩张，先跑通首个真实 L3 交付闭环。

### 发现（按严重度）

#### [P0-A1] 同进程同端口暴露破坏 D-055/D-061 权限面隔离（跨面全量只读越权）
- **证据**：[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L1490-L1534)、[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L1793-L1855) 与 [server.py](file:///G:/Agentwork_v2/v2/console/server.py#L1586-L1587)。
- **事实**：D-055 约定“v0.1 与 Bandi 共用同一进程/data_dir，但权限面隔离”；D-061 要求客户不可看内部任务、模型/工具 trace、成本、未分享草稿或内部证据。当前实现里，只有写接口 `POST/PUT/DELETE/PATCH /api/*` 经过 `_check_write_token`，所有内部读接口（`GET /api/fde/engagements`、`GET /api/fde/engagements/{id}`、`GET /api/runs`、`GET /api/runs/{id}/trace`、`GET /api/artifacts/content`、`GET /api/tasks`、`/fde/`、`/`）**零鉴权**。虽然当前 `make_server` 限制绑定回环（[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L3940-L3941)），但只要通过反代/隧道把 Portal 暴露给外部客户且未在网关层硬性阻断非 `/portal/*` 与非 `/api/portal/*` 路径，客户即可直接读取全仓内部数据与其他客户 Engagement。
- **建议**：在架构口径上明文禁止将 Bandi 端口直接反代暴露，网关必须采用路径白名单（仅放行 `/portal/` 与 `/api/portal/`），或给内部 `GET /api/*` 与 `/fde/` 增加认证/独立监听端口。

#### [P0-A2] D-007 数据分级路由闸存在调用方绕过与旁路，且 L2/L3 仍无本地出口
- **证据**：[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L2765-L2774)、[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L2955-L2979)、[policy.py](file:///G:/Agentwork_v2/v2/console/policy.py#L60-L78)、[router.py](file:///G:/Agentwork_v2/v2/console/router.py#L111-L157)。
- **事实**：相比 12-11 评审，仓库已补 `policy.cloud_dispatch_blocker` 与 `merge_queue.commit_sha`（这两项进步已核实）。但数据分级闸仍有 4 处缺口：① `server.py:2768-2769` 用请求体 `body.get("data_level")` 直接覆写 `bound_task["data_level"]`，调用方传 `"L1"` 即可绕过 L3 任务拦截；② 闸门不从 `v2/fde/store.py` 查 `Engagement.data_level` 作为唯一真相源；③ `POST /api/tasks/{id}/orca`（`server.py:2955`）只过 `orca_dispatch_blocker`，**未过** `cloud_dispatch_blocker`；④ 全仓 `router.py` / `agenthub.py` 仍无任何本地/离线模型出口，导致按 D-007 规则，所有 L2/L3 客户项目实际上无法派活。
- **建议**：`cloud_dispatch_blocker` 必须以 `Engagement.data_level` 为真相源且禁止 body 降级覆盖；Orca 派单与 orchestrator 接入同一道闸；v0.1 明确只跑 L1 脱敏样本或补齐本地模型出口。

#### [P1-A1] FDE Workspace ↔ Client Portal 构成“假闭环”：无 FDE 操作面、无审批回写
- **证据**：[api.py](file:///G:/Agentwork_v2/v2/fde/api.py#L69-L130)、[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L1831-L1836)、[App.tsx](file:///G:/Agentwork_v2/fde-ui/src/App.tsx#L505-L709)、[approvals.py](file:///G:/Agentwork_v2/v2/portal/approvals.py#L229-L284)。
- **事实**：全仓搜索 `issue_invite` / `revoke_invite` / `assess_change_request` / `fde_lead` / `visibility` 在 `v2/console/` 中均 0 接线——FDE 没有任何 HTTP API 或 UI 可以签发/撤销邀请、把 Evidence 切为 `visibility="client"`、评估 CR、或投 `emergency` CR 的 `fde_lead` 票（全部只能靠手写 Python 脚本操作文件）。同时，客户在 Portal 完成 AC 批准或 Go-Live 双签后，**不会写回 `GoLivePacket.signoffs`、`packet.status` 或 `Engagement.stage`**，`fde-ui/` 四页也完全看不到 Portal 的审批、CR 和上传记录。
- **建议**：短期提供最小只读投影（`fde-ui` 展示 Portal 的 AC/CR/Go-Live/上传状态）与最小 CLI 工具完成 FDE 侧签发/评估/切换可见性，避免再铺重型 Admin UI。

#### [P1-A2] D-001～D-066 存在 4 处显式矛盾或未收口口径
1. **生命周期双口径复活（D-043 vs 实现）**：[2026-12-11-fde-product-decisions.md](file:///G:/Agentwork_v2/docs/decisions/2026-12-11-fde-product-decisions.md#L12-L13) 已标 D-021 `SUPERSEDED by D-043`（客户 4 步 + 内部 5 段），但 [models.py](file:///G:/Agentwork_v2/v2/fde/models.py#L23)、[fde-ui/src/App.tsx](file:///G:/Agentwork_v2/fde-ui/src/App.tsx#L13-L21) 与 [fde-portal/src/App.tsx](file:///G:/Agentwork_v2/fde-portal/src/App.tsx#L35-L43) 仍硬编码旧 7 段 `STAGES`；且 D-002/D-039 要求阶段由 append-only event log 推导，当前无事件账，`stage` 仍是静态可改字段。
2. **D-050 与 D-059 在 v0.1 自锁**：D-050 决定“v0.1 不接自动发信 SMTP”，D-059 又要求“Go-Live 批准前必须邮箱 OTP，无 SMTP fail-closed 禁止批准”。结果 [fde-portal/src/App.tsx](file:///G:/Agentwork_v2/fde-portal/src/App.tsx#L87) 把 `OTP_CHANNEL_READY = false` 写死，导致耗时 7 个 TASK 建成的 Portal 在 v0.1 **根本无法在线完成 Go-Live 批准**。
3. **角色定义漂移（D-012 / D-052 / D-058 / D-064）**：D-012 固定 6 角色；D-058/D-064 额外引入 `business`/`risk` 审批子身份与 `fde_lead`（[models.py](file:///G:/Agentwork_v2/v2/portal/models.py#L18)、[change_requests.py](file:///G:/Agentwork_v2/v2/portal/change_requests.py#L51)），且 `issue_invite` 允许给 `client_reviewer` 绑定 `approval_role="business"`（[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L176-L179)）。
4. **变更分类双轨（D-004 vs D-063/D-064）**：D-004 定“澄清/小变更/重大 CR + 10% 预算”，D-064 改用 ITIL 4 四档（standard/normal/high/emergency）且无“预授权目录”定义与“10% 预算”映射；D-064 的紧急变更“24h 内补复盘与完整证据”在代码中无任何字段或状态支撑。

#### [P1-A3] 模型与 Agent 政策三处分裂，评审/实现职责分离未自动化落地
- **证据**：[2026-12-11-fde-product-decisions.md](file:///G:/Agentwork_v2/docs/decisions/2026-12-11-fde-product-decisions.md#L62-L65)、[router.py](file:///G:/Agentwork_v2/v2/console/router.py#L112-L130)、[agenthub.py](file:///G:/Agentwork_v2/v2/console/agenthub.py#L180-L191)、[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L981-L986)、[orchestrator_roles.py](file:///G:/Agentwork_v2/v2/console/orchestrator_roles.py#L24-L55)。
- **事实**：
  1. **三处分工互相矛盾**：台账 MODEL-ROLE 说 Builder=Claude、Reviewer=Codex/Antigravity；`router.py` 配 `code=claude`、`review=codex-cli -> antigravity`；但真实 `OrchestratorAdapter`（`server.py:981-986`）挂的是 `FakePlanner` + `AgentExecutor(codex-cli)` + `MinimaxReviewer(MiniMax-M3)` + `FakeRouter`。
  2. **candidate 进主链违背门禁**：`agenthub.py:188-190` 明确写 `antigravity` 为 `verified=False`（“未验证不进主链”），但 `router.py:128` 已将其写入 `KIND_REVIEW` 回退链。
  3. **当前交付的职责分离依赖人工**：`RESULT-062..068` 均为 Claude Opus 5.5 写码 + DSH 跑单测验收（`RESULT-067` 因权限受阻还出现大脑直接补改 `server.py` 与 `_route_cr_decide` 业务代码的破例），跨家族代码评审直到本次人工发起才发生，并未绑定到任务验收门禁。
  4. **仍缺实测的结论**：D-019 L3 历史脱敏回放、D-026/D-028 索引优化顾问三层评测、Antigravity 能力/成本/数据分级 candidate 评测、Client Portal 真实浏览器点击 E2E、本地 L2/L3 模型跑通实测。

#### [P2-A1] 16 条 Portal 决策把 v0.1 重新拉回“重平台优先”，偏离 12-11 迭代共识
- **证据**：[fde-decision-review-synthesis-20261211.md](file:///G:/Agentwork_v2/docs/reports/fde-decision-review-synthesis-20261211.md#L57-L63) vs [2026-12-15-client-portal-decisions.md](file:///G:/Agentwork_v2/docs/decisions/2026-12-15-client-portal-decisions.md#L8-L31)。
- **影响**：12-11 两路评审已达成“30 天不做客户门户、先做底座止血 + 索引顾问 L3 证据包”的共识；但 12-15 一次性落了 16 条企业级合规控制（双签 OTP、四档 ITIL CR、AV 隔离上传、独立 SPA），结果核心业务（索引顾问交付物 + L3 脱敏回放）零推进，而 Portal 自身又因缺 SMTP/扫描器/FDE 管理面无法独立端到端运转。

### 建议 v0.1 保留 / 延期

- **建议保留（修完 P0/P1 后冻结）**：
  1. 五对象 file-first 存储 + 数据分级硬闸（修完绕过）；
  2. Portal 的一次性邀请/会话/CSRF、封存快照 SHA-256（修完 HTTP 绑定）、AC 单签、只读 Evidence 过滤；
  3. 索引优化顾问首场景与 L3 脱敏回放（尽早交付核心价值，验证 FDE OS 骨架）。
- **明确建议从 v0.1 砍掉或延期的 3 件事**：
  1. **Go-Live 邮箱 OTP 通道（D-059）**：与 D-050（不接 SMTP）天然矛盾且把 Go-Live 锁死；v0.1 延期至接企业邮件/SSO 阶段，v0.1 阶段 Go-Live 改用“双人独立一次性高熵确认链接”或人工线下签字回填证据。
  2. **ITIL 四档 CR 中的 `standard` 预授权与 `emergency` 24h 补复盘（D-064）**：v0.1 无预授权目录管理与 FDE Lead 审批路由，保留 `normal`（1 人）+ `high`（2 人串行）两档即可。
  3. **客户文件上传隔离区 + 恶意软件扫描器（D-066）**：无实际 AV 扫描器（ClamAV）接入时全量上传必定 `failed` 不可读，徒增攻击面（32MB base64、OOXML 宏/炸弹）；v0.1 客户材料走既有安全网盘/线下交付，FDE 落盘后挂 Evidence 引用即可。
- **已接受的已知延期项（不计为 bug）**：SMTP/OTP 实际发信、comments 评论系统、client-visible 演示数据准备、真实浏览器点击 E2E、委托审批、企业 SSO、短信/TOTP、法律电子签、多租户计费、完整 Admin 治理台。

---

## B. Portal 代码安全评审

### 结论
**当前 Portal 代码不可对外暴露，存在 2 个 P0 阻塞级安全漏洞**：① HTTP 批准接口（AC / Go-Live）绕过快照版本校验、现场重新封存最新快照，导致盲批（TOCTOU）且 `SnapshotStale` 失效；② 同进程/同端口下内部只读 `/api/*` 零鉴权。另有 5 项 P1（Go-Live 视图永不报 `outdated`、OTP 缺快照指纹绑定与频控、未认证 32MB 请求体内存 DoS、无条件信任 `X-Forwarded-Proto`、审计缺失查看/下载/失败路径与 IP 脱敏）需在上线前修复。

### Findings（P0..P3）

#### P0-1：HTTP 批准接口绕过快照绑定，存在 TOCTOU 盲批漏洞，`SnapshotStale` 死代码
- **位置**：[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L650-L659)（`_route_ac`）、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L678-L688)（`_route_go_live`）、[api.ts](file:///G:/Agentwork_v2/fde-portal/src/api.ts#L146-L148)。
- **证据**：
  ```python
  # v2/portal/http_api.py:654-658
  snap = portal_snapshots.seal_snapshot(data_dir, session.engagement_id)
  rec = portal_approvals.approve_ac(
      ..., snapshot_sha256=snap.sha256, ...
  )
  ```
  `_route_go_live`（L680-688）同样直接现场 `seal_snapshot` 后传给 `approve_go_live`，完全不读取请求体中的 `snapshot_sha256`；前端 `decideAc` 也没传 `snapshot_sha256`。
- **影响**：客户在浏览器审阅 v1 快照期间，若 FDE 修改了 ARD/AC/证据生成 v2，客户点“批准”时服务端会现场生成 v2 快照并把客户的批准签在客户从未看过的 v2 上。D-057 “批准绑定封存快照、内容修改必须重批”在 HTTP 入口完全失效，且 `_map_kernel_error` 中的 `SnapshotStale → 409` 在 HTTP 路径永不触发。
- **修复建议**：`GET /api/portal/engagement` 顶层显式返回 `snapshot_sha256`；`POST /approvals/ac` 与 `POST /approvals/go-live` 必须强制要求请求体提供 `snapshot_sha256` 并透传给内核校验（不匹配立即 409 `snapshot_stale`，且校验角色/SMTP 之前不要 `seal_snapshot` 写盘）；前端把当前视图的 `snapshot_sha256` 回传并在 409 时强制刷新。

#### P0-2：同进程同端口部署下，内部读 API 零鉴权导致客户可跨面读取全部内部数据
- **位置**：[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L1490-L1534)、[server.py](file:///G:/Agentwork_v2/v2/console/server.py#L1793-L1855)。
- **证据**：`do_GET` 在 `/api/portal/*` 分流之后，对 `/fde/`、`/` 和全部内部 `GET /api/*`（`runs`、`runs/{id}/trace`、`artifacts/content`、`fde/engagements`、`fde/engagements/{id}`、`tasks`、`agents`）不做任何鉴权检查。
- **影响**：一旦将本服务通过反代暴露给客户访问 `/portal/`，任何拿到邀请链接（甚至未登录）的客户只要访问同源的 `/api/fde/engagements` 或 `/api/artifacts/content`，即可绕过 D-055/D-061 读取所有内部任务、trace、内部证据和其他客户的 Engagement。
- **修复建议**：① 短期在文档与启动参数层拆出独立 `--portal-only` 监听模式（只挂载 `/portal/` 与 `/api/portal/`），禁止把 Console 端口暴露给外部网络；② 对内部 `GET /api/*` 与 `/fde/` 补上认证边界，并加回归测试验证 Portal 服务端口访问 `/api/fde/engagements` 与 `/api/runs` 返回 404/401。

#### P1-1：Go-Live 视图始终传 `current_sha`，内容修改后永远无法向客户展示 `outdated`
- **位置**：[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L356-L360)。
- **证据**：
  ```python
  raw = portal_approvals.go_live_status(
      data_dir, engagement_id=engagement_id,
      snapshot_sha256=current_sha, current_sha256=current_sha,
  )
  ```
  `snapshot_sha256 == current_sha256` 恒为 `True`，因此 `approvals.py:302-303` 的 `state = "outdated"` 永远不会被触发；一旦 business 批准 v1 后内容变更成 v2，视图直接回到 `pending_business` 且 `business=None`，丢失“旧批准已因内容更新失效”的提示（与同文件 L334-342 `_ac_status` 的 `outdated` 语义矛盾）。
- **影响**：违背 D-057（旧批准自动 `OUTDATED` 并留痕提示重批），前端 `GO_LIVE_STATE.outdated` 与 `gl.current ? '' : ' · 已过期'` 成死分支。
- **修复建议**：当当前快照无 Go-Live 记录但历史上存在其他快照的 Go-Live 记录时，在 `go_live` 视图中显式返回 `state: "outdated"`（或附带 `previous_snapshot` / `outdated_records`），提示客户需针对新快照重新双签。

#### P1-2：OTP 未绑定快照指纹、无申请频控、且无盐 SHA-256 哈希 6 位数字
- **位置**：[otp.py](file:///G:/Agentwork_v2/v2/portal/otp.py#L73-L110)、[otp.py](file:///G:/Agentwork_v2/v2/portal/otp.py#L95)、[otp.py](file:///G:/Agentwork_v2/v2/portal/otp.py#L113-L164)、[approvals.py](file:///G:/Agentwork_v2/v2/portal/approvals.py#L272-L273)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L668-L675)。
- **证据**：`request_otp` / `verify_otp` 仅校验 `(engagement_id, email, purpose="go_live")`，不接受也不校验 `snapshot_sha256`；`POST /api/portal/otp/go-live` 无任何速率/冷却限制且不作废同邮箱旧 challenge；`code_hash = hash_token(code)` 为无盐 `sha256(6位数字)`。
- **影响**：① 针对快照 A 申请的 OTP 可被用于批准变更后的快照 B（违背“指纹/邮箱绑定”）；② 攻击者或失陷会话可无限调用 `/otp/go-live` 生成海量 challenge 文件（绕过单 challenge 5 次锁并造成邮件轰炸/磁盘 DoS）；③ 6 位数字仅 $10^6$ 空间，无盐 SHA-256 文件一旦被读取可毫秒级查表还原。
- **修复建议**：① OTP 记录绑定 `snapshot_sha256` 并在 `verify_otp` 强校验；② 申请新 OTP 时撤销同 `(engagement_id, email)` 未消费旧 OTP，并加冷却/每小时上限（如 60s 间隔、10 次/小时）；③ 使用 `hmac.new(challenge_id + per_challenge_salt, code, "sha256")` 加盐存储。

#### P1-3：写路由在会话鉴权与 CSRF 校验之前读取 32MB 请求体（未认证内存 DoS）
- **位置**：[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L548-L558)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L212-L234)。
- **证据**：
  ```python
  limit = MAX_UPLOAD_BODY_BYTES if parts == ["uploads"] else MAX_BODY_BYTES
  ...
  body = _read_json_body(handler, limit)
  session = _authenticate(handler)
  _require_csrf(handler, session)
  ```
  此外，`_read_json_body` 对无 `Content-Length`（如 `Transfer-Encoding: chunked`）直接返回 `{}`。
- **影响**：未认证攻击者向 `POST /api/portal/uploads` 并发发送 32MB 请求体，服务端在校验 Cookie 前即全量读入内存并 `json.loads`（Python 内存占用放大数倍），多线程 `ThreadingHTTPServer` 下极易耗尽内存；遇 `chunked` 请求则会把未消费 body 留在 keep-alive 连接中污染后续请求。
- **修复建议**：将 `_authenticate` 与 `_require_csrf` 提前到 `_read_json_body` 之前；鉴权失败时直接设 `handler.close_connection = True` 并回 401/403（无需为了 keep-alive 替未认证请求读 32MB 垃圾数据）；对 `Transfer-Encoding: chunked` 显式返回 411 `length_required` 并断开连接。

#### P1-4：无条件信任 `X-Forwarded-Proto: https` 影响 Cookie `Secure` 标志
- **位置**：[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L120-L124)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L179-L194)。
- **证据**：`_is_https` 直接检查 `handler.headers.get("X-Forwarded-Proto") == "https"`，未校验是否处于受信任反代之后。
- **影响**：在本地/明文 HTTP 环境若伪造该头会导致发出带 `Secure` 的 Cookie 使会话失效或异常；在生产部署若依赖反代但未强制 `PORTAL_COOKIE_SECURE=1`，配置疏漏时会静默降级为无 `Secure` 的 Cookie。
- **修复建议**：仅当显式开启 `PORTAL_TRUST_PROXY=1` 时才读取 `X-Forwarded-Proto`；非 loopback/生产模式默认强制 `PORTAL_COOKIE_SECURE=1`（fail-closed）。

#### P1-5：审计轨迹未达到 D-065 要求（缺查看/下载/失败路径、IP 未脱敏、缺 IP/UA 与角色）
- **位置**：[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L134-L135)、[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L258-L274)、[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L326-L343)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L277-L291)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L477-L486)、[uploads.py](file:///G:/Agentwork_v2/v2/portal/uploads.py#L65)、[uploads.py](file:///G:/Agentwork_v2/v2/portal/uploads.py#L243-L249)、[approvals.py](file:///G:/Agentwork_v2/v2/portal/approvals.py#L140-L148)、[change_requests.py](file:///G:/Agentwork_v2/v2/portal/change_requests.py#L171-L178)。
- **证据**：
  1. `auth.py:134` 把 `ip` 原样截断写入，**未脱敏**（与 D-065“IP/UA（脱敏）”不符）；
  2. `GET /api/portal/engagement`（查看）、`GET /api/portal/uploads/{id}/download`（下载/导出）、`redeem_invite` 失败（`expired`/`revoked`/`used`/`not_found`）、`authenticate_session` 失败、`verify_csrf` 失败、上传校验拒绝（宏/非法类型/超限）均**无任何审计记录**；
  3. 审批、CR、上传调用 `append_audit` 时均未传入 `ip` 与 `user_agent`（全部为空串）；`uploads.py:65` 把 `actor_role` 写死为 `"client"` 而非 `session.role`。
- **影响**：发生暴力撞 token、越权访问、恶意文件上传试探或敏感文件下载时，审计日志无迹可查，无法满足 D-065 追溯与合规要求。
- **修复建议**：对 IP 做网段掩码脱敏（IPv4 `/24`、IPv6 `/48` 或带盐哈希）；在 HTTP 层为查看、下载及所有 401/403/400 安全拒绝路径补审计；给内核函数透传 `ip`/`user_agent` 与真实 `actor_role`。

#### P2-1：CR 风险治理与数据完整性缺口（无预授权目录、未校验 engagement 存在、邮箱脱敏不一致）
- **位置**：[change_requests.py](file:///G:/Agentwork_v2/v2/portal/change_requests.py#L201)、[change_requests.py](file:///G:/Agentwork_v2/v2/portal/change_requests.py#L263-L269)、[uploads.py](file:///G:/Agentwork_v2/v2/portal/uploads.py#L268)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L397-L398)。
- **证据**：① `assess_change_request` 允许 FDE 对任意 CR 标 `standard` 直接 `approved`，无预授权目录校验；② `submit_change_request` 与 `receive_upload` 未调用 `fde_store.load_engagement` 校验项目存在（直接传不存在的 `engagement_id` 会在磁盘创建孤儿目录）；③ `engagement_view` 直接返回 `cr.as_dict()`（暴露 `assessed_by` 内部 FDE 邮箱、`submitted_by_email`、`approvals[*].email`）与 `uploaded_by_email`，与 `_approval_view` 隐藏邮箱的脱敏口径不一致。
- **修复建议**：`standard` 需校验预授权模板 ID（或 v0.1 禁用）；内核提交/上传前校验 Engagement 存在；`engagement_view` 对 CR 和上传的内部人员邮箱做投影映射（仅返回显示名与 `is_mine` 布尔值）。

#### P2-2：OOXML 宏与 Zip Bomb 检查可被绕过
- **位置**：[uploads.py](file:///G:/Agentwork_v2/v2/portal/uploads.py#L197-L213)。
- **证据**：`_check_ooxml` 只查 `vbaProject.bin` 文件名，未检查 Excel 4.0 XLM 宏（`xl/macrosheets/*`、`xl/dialogsheets/*`）、ActiveX 控件（`*/activeX/*`）或 `[Content_Types].xml` 中的 `macroEnabled` 内容类型；Zip Bomb 检查仅累加 `info.file_size`（zip 目录头声明值，恶意构造包可伪造极小 `file_size`），且未限制压缩比与条目总数（如 10 万空条目 zip）。
- **修复建议**：增加 `macrosheets`/`dialogsheets`/`activeX` 路径拦截、条目数上限（如 ≤5000）和单/总压缩比检查；真正放行前必须接入真实杀毒引擎或文档重渲染（CDR）。

#### P2-3：副作用顺序、状态语义与前后端契约瑕疵
- **位置**：[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L654)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L680)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L728-L739)、[approvals.py](file:///G:/Agentwork_v2/v2/portal/approvals.py#L165-L184)、[App.tsx](file:///G:/Agentwork_v2/fde-portal/src/App.tsx#L696)。
- **证据**：
  1. `_route_ac` / `_route_go_live` 在校验角色与 `smtp_ready()` 之前先执行 `seal_snapshot` 写盘（Reviewer 调接口也能触发写盘）；
  2. `approve_ac` 允许同/不同 Approver 在同快照上反复在 `approved` 与 `rejected` 间互相覆盖，无明确终态或冲突规则；
  3. `serve_static` 未对 URL 做百分号解码校验，`GET /portal/assets/%2e%2e/secret.txt` 不会越界读文件，但会落入 SPA fallback 返回 200（而 `test_portal_static.py:152` 的 `..%5c` 仅因以 `.` 开头才返回 404）；
  4. `http_api.py:184-185` 下发的 `bandi_portal_csrf` Cookie 因 `Path=/api/portal` 页面 JS 完全无法读取，属于无效 Cookie，而真实 CSRF 仅依赖 `sessionStorage`（新开标签页写操作必 403，为已知问题）；
  5. 前端 `CrCard` 对 `high` 档非当前步骤的 Approver 和 `emergency` 档 `fde_lead` 未批前的 Approver 仍展示可点击按钮（点击才 409）。
- **修复建议**：先鉴权/校验再封存快照；明确 AC 审批互斥/变更策略；`serve_static` 对解码后的路径段再做一次穿越检查；移除无用的 `bandi_portal_csrf` Cookie 或把 `GET /api/portal/session` 改为返回会话绑定的 CSRF（需配套严格 `SameSite=Lax` 与禁用 CORS）；前端按步骤计算 `canDecide`。

#### P2-4：测试存在关键安全负例盲区与一处弱断言
- **位置**：[test_portal_http.py](file:///G:/Agentwork_v2/tests/unit/test_portal_http.py#L359-L428)、[test_portal_uploads.py](file:///G:/Agentwork_v2/tests/unit/test_portal_uploads.py#L158-L178)、[test_portal_static.py](file:///G:/Agentwork_v2/tests/unit/test_portal_static.py#L190-L194)。
- **证据**：
  1. `test_portal_http.py` **零测试** HTTP 层 `snapshot_stale`（409）和内容更新后的 `go_live` `outdated` 状态（直接漏掉了 P0-1 和 P1-1）；
  2. `test_portal_http.py` 只测了客户 Cookie 打 `POST /api/tasks`（401），未测客户直接打 `GET /api/fde/engagements` / `/api/runs`（漏掉 P0-2）；
  3. `test_portal_http.py` 未测未认证 32MB `/uploads` 请求、未测 HTTP `high`/`emergency` CR 与自批 403；
  4. `test_portal_uploads.py` 缺 OOXML zip bomb（>200MB）测试用例；
  5. `test_portal_static.py:192-193` 若 `fde-portal/src` 缺失会静默 `pytest.skip`，违背“禁静默 skip”纪律。
- **修复建议**：针对上述 5 项补齐能红的阴性用例，把 `pytest.skip` 改为 `pytest.fail`。

#### P3-1：代码卫生与扩展性小项
- **位置**：[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L381-L385)（L384 死赋值 `current_sha = portal_snapshots.canonical_json`，且 `engagement_view` 重复读盘算两次快照）、[approvals.py](file:///G:/Agentwork_v2/v2/portal/approvals.py#L77)（函数内 `import secrets`）、[models.py](file:///G:/Agentwork_v2/v2/fde/models.py#L26)（注释误写 `D-066`，实为 `D-061`）、[store.py](file:///G:/Agentwork_v2/v2/portal/store.py#L102-L135)（`O(N)` 全目录扫描 + 仅进程内 `RLock`）。

### 已核实无问题的控制
以下控制点已逐行核验源码及单测，确认实现符合设计口径：
1. **邀请/会话令牌生成与哈希存储**：`secrets.token_urlsafe(32)`（≥256-bit），磁盘仅存 `sha256` 哈希，返回对象 `IssuedInvite`/`RedeemedSession` 设 `repr=False`；兑换时先写 `used_at` 再建会话（fail-closed）；24h 邀请 TTL、8h 绝对过期、30m 空闲超时且不越过绝对上限（[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L42-L60)、[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L262-L348)）。
2. **撤销级联与纵深防御**：`revoke_invite` 幂等，同时撤销名下所有会话；`authenticate_session` 即使会话漏标也会回查所属邀请的 `revoked_at`（[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L334-L339)、[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L360-L409)）。
3. **CSRF 常量时间比对与跨 Engagement 隔离（Portal 命名空间内）**：`verify_csrf` 用 `hmac.compare_digest` 比对哈希；Portal 所有读写操作以 `session.engagement_id` 为作用域，显式传不同 `engagement_id` 统一 403，跨项目 `cr_id`/`upload_id` 查不到返回 404；actor/role 均取自会话，忽略 body 冒充（[auth.py](file:///G:/Agentwork_v2/v2/portal/auth.py#L351-L355)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L287-L300)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L623-L647)）。
4. **内核级 Go-Live 串行双签与 CR 状态机**：内核层 `approve_go_live` 强制 `business → risk`、两步邮箱不同、拒绝需原因且终止、审批记录 append-only、`approved_emails` 按步骤确定性排序（[approvals.py](file:///G:/Agentwork_v2/v2/portal/approvals.py#L212-L284)）；内核层 `change_requests` 阻止提交人自批（`self_approval_forbidden`）、`high`/`emergency` 串行与不同邮箱校验均严密（[change_requests.py](file:///G:/Agentwork_v2/v2/portal/change_requests.py#L281-L364)）。
5. **上传隔离路径与下载响应头安全**：字节以 `up_<128bit>.bin` 存放在 `<data_dir>/fde/portal/uploads`（webroot 外），不落原始文件名/扩展名；无扫描器或扫描器抛异常/未知返回值均 fail-closed 标 `failed`，未 `clean` 禁止 `read_upload_bytes`，读取时重校验 SHA-256；下载强制 `Content-Type: application/octet-stream`、`X-Content-Type-Options: nosniff` 及清洗后的 `Content-Disposition: attachment`（[uploads.py](file:///G:/Agentwork_v2/v2/portal/uploads.py#L124-L138)、[uploads.py](file:///G:/Agentwork_v2/v2/portal/uploads.py#L304-L358)、[http_api.py](file:///G:/Agentwork_v2/v2/portal/http_api.py#L490-L507)）。
6. **前端无 XSS / 无明文落盘 / 无内部 token 触碰**：`fde-portal/src/*` 全程使用 React 文本转义，0 处 `dangerouslySetInnerHTML`/`innerHTML`/`eval`/`localStorage`/`console.*`；加载即用 `history.replaceState` 擦除 URL 中的 `?token=`；`index.html` 设 `referrer=no-referrer` 且无外部 CDN 资源（[App.tsx](file:///G:/Agentwork_v2/fde-portal/src/App.tsx#L157-L166)、[index.html](file:///G:/Agentwork_v2/fde-portal/index.html#L7)）。

### 未验证/局限
1. **未做真实浏览器点击 E2E 与真实并发压测**：仅审查源码、静态产物路径与单线程/本地回环单测，未启动浏览器验证实际 Cookie 交互、样式布局、并发双签/重放竞态。
2. **未验证多进程部署锁行为**：`v2/portal/store.py` 仅使用进程内 `threading.RLock`，多 worker 部署下的竞态与写覆盖未验证（且当前不安全）。
3. **未验证 `fde-portal/dist` 实际构建产物字节与前端依赖供应链**：仅核验源码、`vite.config.ts`、`package.json` 声明及回执记录，未执行 `npm run build` 或 `npm audit`。
4. **未独立核验外部参考链接与外部 Obsidian 学习笔记**：`fde-decision-review-brief-20261211.md` 引用的外部 URL（Anthropic / FDE Field Guide / 腾讯云）未联网核验；仅围绕仓库内决策文档与真实代码取证。
5. **未运行全仓 `test_console_server.py`**：仅运行了 `tests/unit/test_fde_*.py` 与 `tests/unit/test_portal_*.py`（267 passed），Console 其余非 Portal 路由回归未在本轮重跑。
