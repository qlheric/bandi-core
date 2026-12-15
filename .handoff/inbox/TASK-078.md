# TASK-078　审计持久化补写、上下文脱敏、查看/失败路径审计与静态路径二次解码（P1/P2）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：审计/认证/HTTP/静态 134 passed；Portal 全量 407 passed） |
| **_Boundary:**（只许动） | `v2/portal/auth.py`、`v2/portal/store.py`、`v2/portal/http_api.py`、`tests/unit/test_portal_audit_recovery.py`（新增）、`tests/unit/test_portal_auth.py`、`tests/unit/test_portal_http.py`、`tests/unit/test_portal_static.py`、`.handoff/outbox/RESULT-078.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-069～077 已验收（当前 HEAD `b7b8fcc`） |
| **_Commit:_**（对应提交） | 236a4bb |

## 1. 目标

把审计从“best effort、失败即永久丢失”改为**先持久化 outbox、失败可幂等补写/重启恢复**；为 HTTP 请求注入审计上下文（IP/UA）并真正脱敏；补查看/下载、认证/CSRF/邀请兑换/上传/OTP 拒绝路径审计；静态路径做百分号解码后的二次穿越检查。业务状态绝不因审计暂时失败而丢，也不得用重复审计冒充恢复。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `b7b8fcc`；既有未跟踪 `fde-portal/review-receipts/`、`fde-ui/review-receipts/` 不读不改不提交。

## 2. 契约

只改 Boundary；不改业务判定/发布/审批/CR/OTP 状态机语义（除审计调用外）。

### A. 审计 outbox 与恢复（`auth.py`、`store.py`）

1. 目录：`<data_dir>/fde/portal/audit-outbox/`（每个待补写事件一个 JSON 文件，原子写）。
2. 每条新审计记录生成稳定 `event_id`（如 `aud_<随机hex>`，非 secret）并随记录写入 audit.jsonl 与 outbox；旧 audit 行无 event_id 仍可读。
3. `append_audit(...)`：
   - 先在锁内构造并脱敏 record、原子写 outbox 文件（这一步失败才允许抛异常）；
   - 再尝试 `store.append_audit_line`；成功则删除该 outbox 文件；若追加 OSError：**保留 outbox 不抛给业务调用方**（业务已落盘时不得因审计临时故障让调用方误以为业务失败/重试覆盖；审计未丢，待恢复）。返回 record（可附 `event_id`）。
   - 调 append 前可 best-effort flush 旧 pending（flush 的 OSError 不得影响本次新事件写入 outbox）。
4. 新增公开 `flush_pending_audits(data_dir) -> int`：
   - 在锁内扫描 outbox；已存在于 audit.jsonl（按 event_id 判定）的 pending 只删除、不重复追加；不存在则追加一行后删除；返回实际补写条数；
   - 幂等：连续两次调用第二次返回 0；崩溃窗口“audit 已写但 outbox 未删”也不得重复；
   - 追加 OSError：保留 pending 并上抛或返回 0？**必须不删除 pending**（上抛 OSError 由调用方决定）；测试注入后恢复再 flush 成功恰好 1 条。
   - `read_audit` 可 best-effort 先 flush（OSError 忽略），保证读取时旧 pending 能恢复；不得影响坏行跳过语义。
5. 重启恢复判据：手工/进程结束留下 pending + 同 data_dir 新调用 `flush_pending_audits`（或任意下一次 append/read）能补写且审计账中恰好一条。

### B. 审计上下文与真正脱敏（`auth.py`、`http_api.py`）

6. `auth.py` 新增请求上下文（如 `contextvars.ContextVar` + `audit_request_context(ip, user_agent)` contextmanager；线程/请求隔离）。`append_audit` 的 `ip`/`user_agent` 未显式提供（None/空）时从上下文取；显式传值仍生效。直接内核调用无上下文保持空串。
7. 脱敏规则（存入 audit 的 ip/user_agent 字段必须脱敏，不能是原值/仅截断）：
   - IPv4 → 网络/24 表示（如 `203.0.113.0/24`）；IPv6 → /48 网络表示；非法非空 IP → `"invalid"`；空 → `""`；
   - User-Agent → 稳定不可逆摘要标记（如 `"ua:" + sha256(ua)[:16]`；空保持 ""）；不得存 raw UA；
   - 现有 `detail` 递归 token 脱敏保持；不得把 raw token/csp/otp 写入任何审计/outbox/日志。
8. `http_api`：在 `handle_get`/`handle_write` 入口绑定请求上下文（client_address IP、`User-Agent`，finally reset），使审批/CR/上传/OTP 等内核 `append_audit` 自动带脱敏 IP/UA。保留显式传参兼容。

### C. 查看/下载与失败路径审计（`http_api.py`）

9. 成功查看/下载：
   - `GET /api/portal/engagement` 成功 → 追加 `engagement_viewed`（actor=session.email/role、engagement_id、object_type="engagement"、object_id=engagement_id、result="ok"、带上下文 IP/UA）；
   - 上传下载成功 → `upload_downloaded`（object_type="upload"、object_id=upload_id、带 sha256/原始文件名等非敏感元数据，不写字节）；上传元数据 GET 可加 `upload_viewed`。
10. 失败路径（不吞原错误响应；审计失败不得掩盖原错误）：
   - 未认证/会话失效（`_authenticate` 失败 401）→ `portal_auth_failed` result="unauthenticated"；CSRF 失败 403 → `portal_csrf_failed`（带已有 session 的 actor/role/engagement）；均带 IP/UA 上下文；
   - 邀请兑换失败（`_route_redeem` 的 InviteError 各 code：not_found/used/expired/revoked/approval_role_invalid 等）→ `invite_redeem_failed`，result 写码（如 `invite_expired`），**不得记录 raw token**；
   - 上传校验/类型/超限/无效 base64 等拒绝（HTTP 层异常）→ `upload_rejected` result=错误码、object_type="upload"；不得写文件内容；
   - OTP 拒绝（批准 OTP invalid_code/used/expired/locked/mismatch/superseded/rate_limited 等冒泡到 HTTP）→ `otp_rejected`（或统一在 HTTP 层记录 action 如 `portal_write_failed` 需可区分）result=错误码，不写 code；已有 `otp_failed` 保持不重复也可；至少 `used`/`expired`/`rate_limited` 等路径有审计。
11. 更新受影响旧测试（如 `test_redeem_creates_session_with_8h_and_30m_limits` 期望的 ip/ua 原文、`test_audit_append_only...` 的 128 截断断言）到新脱敏口径；不得删弱安全断言。旧测试若因新增审计行导致精确 action 列表断言变化，按新增事件合理更新并在回执说明（保留原事件存在/顺序断言）。

### D. 静态路径二次解码（`http_api.py`、`test_portal_static.py`）

12. `serve_static`：对 `/portal/` 后路径每段做至少两次 `urllib.parse.unquote` 后再检查危险形态（`.`、`..`、以 `.` 开头、含 `/` 或 `\\`、盘符 `:`、空字节等）→ 命中即 404 且不读文件；正常编码（如 `%20`）合法路径不应误伤常规 SPA。目标：`/portal/%2e%2e/secret.txt`、`/portal/%2e%2e%2fsecret.txt`、`/portal/%252e%252e%252fsecret.txt`、`/portal/%5c..%5csecret.txt` 等任何解码阶段出现穿越都 404、不泄露 dist 外文件，不回退 200 index。
13. 扩展 `test_portal_static.py` 与/或 HTTP traversal 用例覆盖双编码；现有 traversal 用例保持并新增；`test_portal_http.py` traversal 保持。

### E. 新测试 `tests/unit/test_portal_audit_recovery.py`

14. 至少覆盖：
   - **outbox 失败恢复**：seed 已发布 engagement；monkeypatch `store.append_audit_line` 让首次追加 OSError；调用 `approvals.approve_ac`（或测试 approuver 流程）业务成功/记录已保存，audit.jsonl 暂缺，但 outbox 有 pending；恢复原函数后 `flush_pending_audits` 返回 1，audit 出现恰好 1 条 `approval_recorded`；再 flush 返回 0、无重复；重试同一审批保持幂等且审计仍 1 条。
   - **崩溃窗口/重启恢复**：构造 pending + audit 已有同 event_id（模拟已写未删）→ flush 不重复；仅有 pending 的文件 → 新调用 flush 补写一次、pending 清空。
   - **脱敏**：IPv4/6/非法/空、UA 变成非原文摘要（与旧测试兼容更新）；audit detail 中 `session_token`/`csrfToken` 仍 `[redacted]`。
   - **请求上下文**：真 HTTP（类似 test_portal_http 夹具）完成批准/CR/上传等，其内核审计条目 IP 是 /24 形式、UA 非 raw 且非空；`GET engagement` 产生 `engagement_viewed`；下载 clean 上传产生 `upload_downloaded`；失败兑换/错 CSRF/上传拒绝/OTP 失败各产生对应失败审计且无 raw token/code。
15. 旧 `test_portal_auth.py`/`test_portal_http.py` 按新口径更新并全绿；不得降低旧断言。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 审计/认证/HTTP/静态测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_audit_recovery.py tests/unit/test_portal_auth.py tests/unit/test_portal_http.py tests/unit/test_portal_static.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 全量回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_only.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不调其它 agent；不改 settings；不读/改/提交任何 review-receipts。
- 不改变审批/CR/OTP/发布/上传的业务结果与既有安全错误码；不改前端；不改 Console。
- 不把 raw token/OTP/code/CSRF/完整 IP/UA/文件字节写入 audit、outbox、日志、测试失败输出或回执；必须保留 `detail` 的脱敏能力。
- 不能让 `flush_pending_audits` 因重复调用/崩溃窗口产生重复审计行；不得删除仍失败 pending。

## 5. 回滚

回退 Boundary 到 `b7b8fcc` 并删新测试/回执；outbox/pending 目录为运行产物（可保留，不迁移）。

## 6. 回执要求

写 `.handoff/outbox/RESULT-078.md`：探针/基线、改动文件+关键 diff（outbox 状态机、脱敏规则、上下文注入点、审计动作列表、静态解码）、§3 两条命令真实完整输出、新测试与修复前会红理由（可临时回退/单点变异）、遗留项、下次第一件事。禁止写 raw token/OTP/key。
