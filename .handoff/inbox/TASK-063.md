# TASK-063　Portal 封存快照 + AC/Go-Live 批准 + 邮箱 OTP

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-15 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已打回（2026-12-15 脑验收：`test_go_live_business_then_risk_approved` 因 approved_emails 目录顺序不稳定而失败；见 TASK-064） |
| **_Boundary:**（只许动） | 改 `v2/fde/models.py`、`v2/portal/models.py`、`v2/portal/auth.py`；新增 `v2/portal/snapshots.py`、`v2/portal/approvals.py`、`v2/portal/otp.py`、`tests/unit/test_portal_approvals.py`、`.handoff/outbox/RESULT-063.md`；不改其它文件 |
| **_Capability:**（只许用） | 读写 Boundary 文件、跑本地 pytest；不得 commit/push、不得联网、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-062 已验收（`e5ea6d0` / `fbfc21c`） |
| **_Commit:_**（对应提交） | 脑验收后填 |

## 1. 目标（一句话）
实现客户门户的**封存快照、AC 单签、Go-Live 串行双签、邮箱 OTP**核心服务；本单不做 CR、上传、HTTP 路由、SMTP 发送、前端。

## 1.5 基线（开工前第一件事）
在 `G:\Agentwork_v2` 跑并贴回执：
```powershell
& 'C:\Program Files\Git\cmd\git.exe' status --porcelain -uall
```
预期干净；实际输出贴回执。

## 2. 范围（只许动这些）
- 改 `v2/fde/models.py`：Evidence 增加 `visibility` 字段（见契约）。
- 改 `v2/portal/models.py`、`v2/portal/auth.py`：Invite/Session 增加可选 `approval_role`（见契约）。
- 新增 `v2/portal/snapshots.py`、`v2/portal/approvals.py`、`v2/portal/otp.py`。
- 新增 `tests/unit/test_portal_approvals.py`。
- 新增 `.handoff/outbox/RESULT-063.md`。
- 其它一律不许动（不改 `v2/console/server.py`、`fde-ui/**`、`docs/**`、`scripts/**`）。

## 2.5 契约（照此实现）

### A. Evidence.visibility（向后兼容）
`v2/fde/models.py` 的 `Evidence` 增加字段：`visibility: str = "internal"`；校验值只能是 `internal` 或 `client`（默认 internal）。`as_dict()` 自动含它。旧数据没有该键时按 `internal` 处理（load 时默认）。
- 客户可见证据仅 `visibility == "client"` 且未 invalidated；原始内部证据不得进入客户快照。

### B. Invite/Session.approval_role（向后兼容）
`v2/portal/models.py` 的 `Invite` 与 `Session` 增加字段 `approval_role: str = ""`（值：`""` / `business` / `risk`；非法值在 issue/redeem 时报错 `approval_role_invalid`）。
`v2/portal/auth.py`：
- `issue_invite(..., approval_role: str = "", ...)`：可选参数，默认空；写入 invite。
- `redeem_invite` 创建 session 时继承 invite.approval_role。
- 旧数据无该键用默认空；现有 31 个认证测试必须继续通过（可补参数但不得破坏）。

### C. snapshots.py
```python
@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str          # 完整 sha256 hex
    sha256: str               # 同 snapshot_id
    payload: dict             # 规范化后的客户可见内容
    captured_at: str          # UTC ISO；不参与哈希
```
```python
def canonical_json(payload: dict) -> str   # sort_keys=True, separators=(",", ":"), ensure_ascii=False
def build_snapshot_payload(data_dir: Path, engagement_id: str) -> dict
def seal_snapshot(data_dir: Path, engagement_id: str, *, now: datetime | None = None) -> Snapshot
def load_snapshot(data_dir: Path, snapshot_id: str) -> Snapshot
```
- payload 只含客户可见内容：`engagement`（tenant_id, engagement_id, customer, title, stage, data_level）、`ard`（最新版本原始客户可见内容）、`acceptance`（AC 列表）、`evidence`（仅 `visibility == "client"` 且未 invalidated）、`packet`（仅保留客户可见 evidence_ids 的 packet；无 packet 则 null）。**不含**内部任务、模型 trace、成本、内部聊天、未分享证据。
- payload 去掉所有易变字段：`created_at`、`captured_at`、`used_at` 等不进哈希；必须包含版本号、内容、状态与证据哈希。
- `sha256 = sha256(canonical_json(payload).encode("utf-8"))`；`snapshot_id = sha256`。
- 文件：`<data_dir>/fde/engagements/<id>/portal/snapshots/<sha256>.json`，内容 `{"payload": ..., "captured_at": ...}`；同内容重复 seal 返回同 sha；写文件原子。
- 当前快照：`current_snapshot_sha(data_dir, engagement_id)` 或 `seal_snapshot(...).sha256`（可二者都提供）。`load_snapshot` 不存在抛 `SnapshotError("not_found")`；`SnapshotError(PortalError)`。

### D. otp.py
```python
@dataclass(frozen=True)
class IssuedOtp:
    challenge_id: str
    code: str = field(repr=False)  # 6 位数字，仅此一次返回
```
```python
def request_otp(data_dir: Path, *, engagement_id: str, email: str, now: datetime | None = None) -> IssuedOtp
def verify_otp(data_dir: Path, *, challenge_id: str, code: str, now: datetime | None = None) -> OtpChallenge | dict
def consume_otp(...)?  # 由 verify 成功后原子消费；approvals 可直接调 verify
```
- 存储目录：`<data_dir>/fde/engagements/<id>/portal/otp/<challenge_id>.json`；只存 `sha256(code)`，不存 raw；`email` trim/lower；`purpose="go_live"`；10 分钟有效；最多 5 次失败；成功后一次性消费（`consumed_at`），重复校验失败 `used`；失败超 5 次 `locked`；过期 `expired`。`OtpError(PortalError)`。
- `verify_otp` 校验 email 由调用方匹配（challenge 里存 email，approval 层传 email 比对）；本函数至少返回 challenge/记录。
- 审计通过 `v2.portal.auth.append_audit` 写 `otp_issued` / `otp_failed` / `otp_verified`；**不得把 raw code 写审计/文件/回执**。

### E. approvals.py
```python
@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    engagement_id: str
    kind: str                  # "ac" | "go_live"
    subject_id: str            # ac_id 或 "go_live"
    snapshot_sha256: str
    step: str                  # "ac" / "business" / "risk"
    email: str
    role: str                  # "client_approver"
    decision: str              # "approved" | "rejected"
    comment: str
    otp_verified: bool
    created_at: str
```
存储：`<data_dir>/fde/engagements/<id>/portal/approvals/<approval_id>.json`；每个决定 append-only 记录（不改旧记录；状态由查询函数计算）；`ApprovalError(PortalError)`。
```python
def approve_ac(data_dir, *, engagement_id: str, ac_id: str, actor_email: str, actor_role: str, snapshot_sha256: str, decision: str = "approved", comment: str = "", now: datetime | None = None) -> ApprovalRecord
def request_go_live_otp(data_dir, *, engagement_id: str, email: str, now: datetime | None = None) -> IssuedOtp
def approve_go_live(data_dir, *, engagement_id: str, actor_email: str, actor_role: str, approval_role: str, snapshot_sha256: str, decision: str = "approved", comment: str = "", otp_challenge_id: str = "", otp_code: str = "", now: datetime | None = None) -> ApprovalRecord
def go_live_status(data_dir, *, engagement_id: str, snapshot_sha256: str, current_sha256: str | None = None) -> dict
def list_approvals(data_dir, engagement_id: str, kind: str | None = None, subject_id: str | None = None) -> list[ApprovalRecord]
```
- `approve_ac`：仅 `actor_role == "client_approver"`；actor_email 非空；ac_id 必须存在于最新 ARD；必须提交当前快照（`current_sha == snapshot_sha256`，否则 `SnapshotStale`）；记录 `kind="ac", subject_id=ac_id, step="ac"`；重复同一邮箱/AC/快照的同一决定幂等返回已有记录（不重复写）。
- `approve_go_live`：
  - 仅 `actor_role=="client_approver"`、`approval_role ∈ {business,risk}`；必须提交当前快照。
  - 顺序：先 business 再 risk；如果下一步不匹配当前 approval_role → `ApprovalError("wrong_step")`；若已有 rejected → `ApprovalError("already_rejected")`；每个步骤只能一票；相同邮箱不能占据两个步骤；如果 biz 已批，risk 不能再用同邮箱（不同邮箱）。
  - 只有 `decision="approved"` 才可继续；`decision="rejected"` 记录并终止（不要求 OTP？为安全：拒绝不需要 OTP；但记录拒绝原因）。
  - 批准前必须校验邮箱 OTP：调用方先 `request_go_live_otp(email)`，再把 `otp_challenge_id/otp_code` 传入；challenge 必须属于该 engagement、该 email、未消费、有效且 code 正确；`approve_go_live` 内调用 verify 并消费；失败则 `OtpError`，不写批准记录。审批记录 `otp_verified=True`。
  - 每个步骤写审计 `approval_recorded`（含 subject/version/result；不含 code/raw token）。
- `go_live_status` 返回至少：
```python
{"snapshot_sha256": ..., "current": bool, "state": "pending_business"|"pending_risk"|"approved"|"rejected"|"outdated",
 "business": {...}|None, "risk": {...}|None, "approved_emails": [...]}
```
  - 无 business 批准 `pending_business`；有 business 无 risk `pending_risk`；两步 approved 且不同邮箱 `approved`；任一 rejected `rejected`；`current_sha256` 不等于传入快照（或旧快照）→ `outdated`（但仍可看到历史 biz/risk 记录）。
  - 不要求持久化 status；由 approval 记录推导。
- **所有 approval 记录必须从 `approvals/` 读取并归并；旧快照记录保留，不删。**

### F. 审计/通用
- 使用 `v2.portal.auth.append_audit`；`actor_role` 存 `client_approver`；`version=snapshot_sha256`；`object_type` 如 `ac`/`go_live`；不写 raw OTP/明文 token。
- 时间注入 `now`；UTC ISO；文件原子写；模块级锁避免并发写。
- 不新增第三方依赖。

## 3. 验收判据（必须可执行）
| # | 判据 | 怎么验（命令） | 期望结果 |
|---|---|---|---|
| 1 | 新单测全绿 | `& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py -q` | 全部 passed |
| 2 | 旧认证测试不破 | `& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_auth.py -q` | 全部 passed |
| 3 | 旧 FDE 测试不破 | `& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_models.py tests/unit/test_fde_api.py -q` | 全部 passed |
| 4 | 快照不可变/可见性 | 测试：同内容 sha 相同；改 ARD/evidence 后 sha 变；internal 证据不进 payload；packet 只保留 client 证据 | 通过 |
| 5 | 批准顺序/双人/OTP | 测试：risk 先批 wrong_step；同邮箱第二票拒绝；无 OTP/错 OTP 不写批准；biz→risk 成功；rejected 终止；旧快照 outdated；OTP 过期/5 次锁定/重复消费失败 | 通过 |
| 6 | 令牌/OTP 不落盘 | 测试扫描 portal 数据目录，断言 raw OTP/code 不出现；审计无 code | 通过 |
| 7 | 边界 | `git -C 'G:\Agentwork_v2' status --porcelain -uall` 仅 Boundary 文件 | 仅新增/修改范围内的文件 |

## 4. 禁区（碰了即作废）
- 不改 `v2/console/server.py`、`fde-ui/**`、`docs/**`、`v2/portal/auth.py` 既有函数行为（只允许新增 `approval_role` 可选参数/字段与校验）；不改 `vendor/**`、`.gitignore`。
- 不写 raw OTP/token 到磁盘/审计/回执；不联网；不 commit/push；不调其它 agent。
- 不做 CR、上传、HTTP、SMTP、前端。

## 5. 回滚方式
删除新增的 `v2/portal/snapshots.py`、`approvals.py`、`otp.py`、`tests/unit/test_portal_approvals.py`、`RESULT-063.md`；恢复 `v2/fde/models.py`、`v2/portal/models.py`、`v2/portal/auth.py` 到基线 `fbfc21c`。

## 6. 备注
- 决策依据：`docs/decisions/2026-12-15-client-portal-decisions.md`（D-056～D-060、D-066 关于证据可见性）。
- 现有 `v2/portal/auth.py` 已有 `append_audit`/`read_audit`/哈希/UTC 工具，优先复用；先读再改。
- 机器上 `cc 10` = 词元 Claude 20x 专线 Opus 5.5；本单由它执行。
- 回执必须贴真实命令输出；不要声称未跑的验证。
