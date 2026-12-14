# TASK-065　Portal 结构化 Change Request（客户提交 / FDE 评估 / 风险分档批准）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-15 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-15 脑验收：118 passed） |
| **_Boundary:**（只许动） | 新增 `v2/portal/change_requests.py`、`tests/unit/test_portal_change_requests.py`、`.handoff/outbox/RESULT-065.md`；不改其它文件 |
| **_Capability:**（只许用） | 读文件、写 Boundary 文件、跑本地 pytest；不得 commit/push、不得联网、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-062/063/064 已验收（`210abfb`） |
| **_Commit:_**（对应提交） | fb1c6dd |

## 1. 目标（一句话）
在 `v2/portal/change_requests.py` 实现客户 CR 的**提交 → FDE 影响评估 → 风险分档批准**状态机；不做上传、HTTP/API、前端、SMTP。

## 1.5 基线
在 `G:\Agentwork_v2` 跑 `git status --porcelain -uall` 并贴回执（预期干净）。

## 2. 范围（只许动这些）
- 新增 `v2/portal/change_requests.py`
- 新增 `tests/unit/test_portal_change_requests.py`
- 新增 `.handoff/outbox/RESULT-065.md`
- 不改 `v2/portal/auth.py`、`models.py`、`snapshots.py`、`approvals.py`、`otp.py`、`v2/fde/**`、`v2/console/server.py`、`docs/**`、`fde-ui/**`、`.gitignore`。

## 2.5 契约（照此实现）

### 数据模型（dataclass 或同类）
`ChangeRequest` 至少含：
`cr_id, engagement_id, title, description, rationale="", expected_date="", affected_ac_ids: tuple[str,...]=(), submitted_by_email="", status="requested", risk_tier="", impact_analysis="", assessed_by="", created_at, updated_at, approvals: tuple[dict,...]=()`
- `status` 允许：`requested | pending_approval | approved | rejected`
- `risk_tier` 允许：`"" | standard | normal | high | emergency`
- 存储：`<data_dir>/fde/engagements/<id>/portal/change-requests/<cr_id>.json`；JSON 原子写；锁保护；时间用 UTC ISO；函数注入 `now`。
- 异常：`ChangeRequestError(PortalError)`，`code` 可读。
- ID：`cr_` + 足够随机；文件不得包含 raw token/OTP（本单无 token）。

### 公开函数
```python
def submit_change_request(data_dir: Path, *, engagement_id: str, actor_email: str, actor_role: str, title: str, description: str, rationale: str = "", expected_date: str = "", affected_ac_ids: Sequence[str] = (), now: datetime | None = None) -> ChangeRequest
```
- 仅 `client_reviewer` / `client_approver` 可提交；`title`、`description` 非空；email 非空并 trim/lower。
- 初始 `status="requested"`、`risk_tier=""`；`affected_ac_ids` 去重保序；审计 `change_request_submitted`。
- 返回保存后的 CR。

```python
def assess_change_request(data_dir: Path, *, engagement_id: str, cr_id: str, actor_email: str, actor_role: str, risk_tier: str, impact_analysis: str, now: datetime | None = None) -> ChangeRequest
```
- 仅 `actor_role == "fde"`；`impact_analysis` 非空；`risk_tier` ∈ standard/normal/high/emergency；仅 `requested` 状态可评估（其它 `invalid_state`）。
- 设 `assessed_by=actor_email`、`risk_tier`、`impact_analysis`、updated_at。
- `standard`（预授权低风险）：直接 `status="approved"`，审计 `change_request_preapproved`（approvals 可追加 `{"step":"preauthorized","email":actor_email,"role":"fde","decision":"approved","at":...}`）。
- 其它：`status="pending_approval"`；审计 `change_request_assessed`。

```python
def decide_change_request(data_dir: Path, *, engagement_id: str, cr_id: str, actor_email: str, actor_role: str, approval_role: str = "", decision: str = "approved", comment: str = "", now: datetime | None = None) -> ChangeRequest
```
- `decision` ∈ `approved|rejected`；仅 `pending_approval` 可决定。
- 禁止自批：`actor_email == submitted_by_email` → `ChangeRequestError("self_approval_forbidden")`（即使角色是 approver）。
- 普通 `normal`：`actor_role=="client_approver"`，一人即可；`approved` → `approved`，`rejected` → `rejected`。
- 高风险 `high`：`actor_role=="client_approver"`；**串行**：先 `approval_role="business"`，再 `approval_role="risk"`；下一步不匹配 `wrong_step`；两步邮箱必须不同；都 approved → `approved`；任一 rejected → `rejected`。
- 紧急 `emergency`：先 `actor_role=="fde_lead"` 批准（不需要 approval_role）；再 `actor_role=="client_approver"` 批准（`approval_role` 可为空或 "business"，不接受 "risk"？为简化：任意 client_approver，但邮箱必须为非提交人；两步邮箱不能相同；都 approved → `approved`；任一 rejected → `rejected`）；若先来 client 则 `wrong_step`。
- 每次决定 append 到 `approvals`（含 step/email/role/approval_role/decision/comment/at），更新状态/updated_at；写审计 `change_request_decision`。
- 已 terminal 状态再决定 → `already_decided`；高风险/紧急重复同一步 → `already_decided` 或 `wrong_step`（清晰即可）。
- 拒绝后不再接受批准。

```python
def load_change_request(data_dir: Path, engagement_id: str, cr_id: str) -> ChangeRequest
def list_change_requests(data_dir: Path, engagement_id: str, status: str | None = None) -> list[ChangeRequest]
```
- `load` 不存在 `not_found`；`list` 按 created_at/cr_id 稳定排序。

### 审计/一致
- 复用 `v2.portal.auth.append_audit`（`from v2.portal.auth import append_audit`）；每个动作写审计，actor_role 按实际；不写 raw token/OTP。
- 不新增第三方依赖；不修改旧模块。

## 3. 验收判据（必须可执行）
| # | 判据 | 怎么验 | 期望 |
|---|---|---|---|
| 1 | CR 单测全绿 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_change_requests.py -q` | 全部 passed |
| 2 | 旧门户认证/审批不破 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_auth.py tests/unit/test_portal_approvals.py -q` | 全部 passed（70） |
| 3 | 状态/风险分档 | 测试覆盖：client 提交→requested；FDE 评估→standard approved / normal pending；normal 一人；high 串行 business→risk 且不同邮箱；emergency FDE Lead→client；拒绝终止；自批拒绝 | 通过 |
| 4 | 边界 | `git status --porcelain -uall` | 仅新增 Boundary 文件 |

## 4. 禁区
- 不改 `v2/console/server.py`、`fde-ui/**`、`docs/**`、`v2/fde/**`、`.gitignore`、TASK-062/063/064 的代码。
- 不联网、不 commit/push、不写 raw OTP/token、不调其它 agent。

## 5. 回滚
删除 `v2/portal/change_requests.py`、`tests/unit/test_portal_change_requests.py`、`.handoff/outbox/RESULT-065.md`。

## 6. 回执
写 `.handoff/outbox/RESULT-065.md`：目标/边界核对/每条验收真实输出/已知问题/回滚；不写未跑验证。

