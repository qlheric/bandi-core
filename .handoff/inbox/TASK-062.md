# TASK-062　Client Portal 认证内核：邀请、兑换、会话、审计

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-15 |
| 执行（手） | Claude Code（subagent_claude_code） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-15 脑验收：认证单测 31 passed；回归 148 passed） |
| **_Boundary:**（只许动） | 新增 `v2/portal/__init__.py`、`v2/portal/models.py`、`v2/portal/store.py`、`v2/portal/auth.py`、`tests/unit/test_portal_auth.py`、`.handoff/outbox/RESULT-062.md`；不改其它文件 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、跑本地 pytest；不得 commit/push、不得联网、不得调其它 agent |
| **_Depends:_**（依赖） | 无（基线 `5527413`；FDE 五对象 `v2/fde/` 已有） |
| **_Commit:_**（对应提交） | e5ea6d0 |

## 1. 目标（一句话）
在 `v2/portal/` 实现 Client Portal 的**邀请/会话/审计内核**：一次性邀请令牌、服务端哈希、兑换为独立会话、8h/30m 到期、撤销、append-only 审计；本单不做批准、CR、上传、HTTP 路由或前端。

## 1.5 基线（开工前第一件事，必须做）
在 `G:\Agentwork_v2` 跑并贴回执：
```powershell
& 'C:\Program Files\Git\cmd\git.exe' status --porcelain -uall
```
预期：干净（或仅有已知未跟踪）；把实际输出贴回执。

## 2. 范围（只许动这些）
- 新增 `v2/portal/__init__.py`、`v2/portal/models.py`、`v2/portal/store.py`、`v2/portal/auth.py`
- 新增 `tests/unit/test_portal_auth.py`
- 新增 `.handoff/outbox/RESULT-062.md`
- 其它一律不许动（不改 `v2/console/server.py`、`v2/fde/*`、前端、docs）。

## 2.5 契约（照此实现）

### 数据与路径
- `portal_root(data_dir) = Path(data_dir) / "fde" / "portal"`
- 邀请文件：`portal_root/invites/<invite_id>.json`；会话文件：`portal_root/sessions/<session_id>.json`；审计：`portal_root/audit.jsonl`。
- 全部 JSON UTF-8；原子写（临时文件 + replace）；并发保护用模块级 `threading.RLock`（或等价锁）。
- 令牌：`secrets.token_urlsafe(32)`；存储只存 `sha256(token).hexdigest()`；**任何 JSON 不得出现 raw token**。
- 时间：UTC ISO8601（`datetime.now(timezone.utc)`）；函数需可注入 `now` 便于测试。

### models.py（dataclass，至少这些字段）
- `ROLES = ("client_reviewer", "client_approver")`
- `Invite`: `invite_id, engagement_id, email, name, role, token_hash, expires_at, used_at="", revoked_at="", created_at, created_by`
- `Session`: `session_id, invite_id, engagement_id, email, name, role, token_hash, csrf_token_hash, created_at, last_seen_at, absolute_expires_at, idle_expires_at, revoked_at=""`
- 异常：`PortalError`、`InviteError(PortalError)`、`SessionError(PortalError)`；错误码字符串建议 `not_found/invalid/expired/used/revoked/role_invalid/engagement_missing`，通过 `code` 属性暴露。

### auth.py（公开 API；本单必须实现）
```python
def issue_invite(data_dir: Path, *, engagement_id: str, email: str, name: str, role: str, created_by: str, ttl_hours: float = 24, now: datetime | None = None) -> IssuedInvite
```
- 校验 role ∈ ROLES；邮箱 trim/lower，至少含 `@`；检查 `v2.fde.store.load_engagement(data_dir, engagement_id)` 存在，否则 `engagement_missing`。
- 同一 engagement+email 的旧邀请若未使用且未撤销：先自动撤销并写审计 `invite_reissued`；再生成新邀请。
- 返回 `IssuedInvite(invite, token)`（提供 raw `token` 仅此一次）；写审计 `invite_issued`。

```python
def redeem_invite(data_dir: Path, raw_token: str, *, ip: str = "", user_agent: str = "", now: datetime | None = None) -> RedeemedSession
```
- 按 token hash 找邀请；过期/已用/已撤销分别抛 `InviteError` code `expired/used/revoked`；不存在抛 `not_found`。
- 原子标记 `used_at`，创建会话：`absolute_expires_at = now+8h`，`idle_expires_at = now+30m`。
- 生成 raw session token + raw csrf token（各自 >=256/192-bit）；只存哈希。
- 返回 `RedeemedSession(session, session_token, csrf_token)`。
- 写审计 `invite_redeemed`、`session_created`。

```python
def authenticate_session(data_dir: Path, raw_session_token: str, *, now: datetime | None = None, touch: bool = True) -> Session
```
- 按 token hash 查会话；不存在 `SessionError(not_found)`；撤销 `revoked`；绝对或空闲过期 `expired`；无效则不改文件。
- 有效时 `last_seen_at=now`，`idle_expires_at=min(now+30m, absolute_expires_at)`；`touch=False` 时不写文件；返回 Session。

```python
def verify_csrf(session: Session, raw_csrf: str) -> bool  # hmac.compare_digest(sha256(raw), session.csrf_token_hash)
def revoke_invite(data_dir: Path, invite_id: str, *, actor_email: str, actor_role: str = "", reason: str = "", now: datetime | None = None) -> Invite
```
- 标 `revoked_at`；撤销该 invite 的所有未撤销会话；写审计 `invite_revoked`、`session_revoked`（每个）。重复撤销幂等，不重复写撤销时间（可仍返回）。
- `revoke_invite` 对不存在的 invite 抛 `InviteError(not_found)`。

```python
def append_audit(data_dir: Path, *, action: str, engagement_id: str, actor_email: str, actor_role: str = "", object_type: str = "", object_id: str = "", version: str = "", result: str = "ok", ip: str = "", user_agent: str = "", detail: dict | None = None, now: datetime | None = None) -> dict
def read_audit(data_dir: Path) -> list[dict]
```
- 每行一条 JSON；append-only（只追加，不覆盖/不删除）；不写 raw token；`ip/user_agent` 截断到 128 字符；`read_audit` 跳过坏行。

### 其它
- 提供 `hash_token(raw: str) -> str`（sha256 hex）供测试/后续复用。
- 所有公开函数可在测试注入 `now`；不要依赖真实时钟做断言。
- 不新增第三方依赖。

## 3. 验收判据（必须可执行）
| # | 判据 | 怎么验（命令） | 期望结果 |
|---|---|---|---|
| 1 | 认证内核单测全绿 | `& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_auth.py -q` | 全部 passed，0 failed |
| 2 | 回归旧 FDE/控制台相关 | `& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_models.py tests/unit/test_fde_api.py tests/unit/test_console_server.py -q` | 全部 passed（无破坏） |
| 3 | 令牌不入库 | 检查测试输出/临时 JSON 中不存在 raw token（测试断言） | 通过 |
| 4 | 一次性/过期/撤销 | 测试覆盖：二次兑换失败、过期失败、撤销 invite 后会话失效、idle/absolute 过期、touch 延长但不超过 absolute | 通过 |
| 5 | 边界 | `git -C 'G:\Agentwork_v2' diff --name-only` 仅 Boundary 文件（若尚无提交，用 `git status --porcelain -uall` 核对） | 仅新增范围的路径 |

## 4. 禁区（碰了即作废）
- 不改 `v2/fde/**`、`v2/console/server.py`、`fde-ui/**`、`docs/**`、`.gitignore`、`vendor/**`。
- 不写 raw token 到磁盘/日志/回执；不联网；不 `git commit/push`；不调其他 agent。
- 不实现批准/CR/上传/OTP/HTTP/前端（后续 TASK）。

## 5. 回滚方式
本单只新增文件：删除新增的 `v2/portal/`、`tests/unit/test_portal_auth.py`、`.handoff/outbox/RESULT-062.md` 即回到基线。

## 6. 备注
- 背景口径：`docs/decisions/2026-12-15-client-portal-decisions.md`（D-050～D-055）。
- 现有 FDE 存储风格：`v2/fde/store.py`（原子写、JSON 文件为真相）。可复用其思路，但不要修改它。
- 不要声称完成了未运行的验证；回执必须贴命令与真实输出/关键断言。
- 完成后写 `.handoff/outbox/RESULT-062.md`（目标/范围与边界/验收结果/已知问题/回滚）。

