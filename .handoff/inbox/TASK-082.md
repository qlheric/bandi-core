# TASK-082　FDE 最小操作面 CLI（发布/邀请/可见性/CR）与存量首次发布前置

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：新单测 12 passed；Portal 回归 133 passed；CLI --help 通过） |
| **_Boundary:**（只许动） | `v2/portal/admin.py`（新增）、`scripts/fde_portal_admin.py`（新增）、`tests/unit/test_fde_portal_admin.py`（新增）、`.handoff/outbox/RESULT-082.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本 `--help`；允许 `.venv/Scripts/python.exe` 一次性内联脚本做唯一命中精确替换（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `99bc19c`；TASK-069～081 已验收 |
| **_Commit:_**（对应提交） | e13d99a |

## 1. 目标

补“客户上线前 FDE 能操作”的最小前置，不铺重型 Admin UI（按原评审建议用最小 CLI）：
1. 发布/预览客户版本（覆盖存量项目：不自动迁移旧快照，首次显式发布生成符合白名单的新版本；旧批准自然变 outdated）。
2. 签发/列表/撤销客户邀请（角色/双签身份校验，列表不回显 hash/token）。
3. 切换 Evidence 可见性（internal/client，写审计；不重新发布前不影响客户当前版本）。
4. 查看 CR、FDE 评估 CR、紧急 FDE Lead 首签；查看 readiness 状态。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `99bc19c`；既有未跟踪 `fde-portal/review-receipts/`、`fde-ui/review-receipts/` 不读不改不提交。

## 2. 契约

只改 Boundary（全部新增文件）；不改现有业务模块/内核/前端/Console。CLI 为本地操作员入口，直接调用现有 Portal 内核（不新增网络暴露面）；不绕开审批状态机，不签发 FDE 批准票。

### A. `v2/portal/admin.py`（可单测内核操作封装）

1. 导出函数（名称可等价，但功能必须齐）：
   - `list_invites(data_dir, engagement_id) -> list[dict]`：验证 Engagement 存在；只返回 `invite_id,email,name,role,approval_role,created_at,expires_at,used_at,revoked_at,created_by` 等元数据，**绝不返回 token / token_hash**；按 created_at,invite_id 稳定排序。
   - `issue_client_invite(data_dir, *, engagement_id, email, name, role, created_by="fde@local", approval_role="", ttl_hours=24, now=None) -> IssuedInvite`：角色合法性用现有 `issue_invite`；**额外拒绝 `role=="client_reviewer"` 且 `approval_role` 非空 ⇒ `InviteError("approval_role_invalid", ...)`**（Reviewer 只评论，不得带业务/风险双签身份）；approver 可空或 business/risk。调用 `auth.issue_invite`（保留其审计/旧邀请撤销/kernel 校验）。
   - `revoke_client_invite(data_dir, invite_id, *, actor_email="fde@local", reason="", now=None) -> Invite`：调用 `auth.revoke_invite`（actor_role="fde"）。
   - `set_evidence_visibility(data_dir, *, engagement_id, evidence_id, visibility, actor_email="fde@local", now=None) -> Evidence`：
     * visibility 必须 internal/client，否则 `ValueError/Upload?` 用 `ValueError` 或 PortalError("invalid") 明确，CLI 报错非 0；
     * 校验 Engagement/证据存在（`fde_store.load_engagement/load_evidence`），保持所有其他字段不变（包括 invalidated_by/ac_ids 等），用 `fde_store.save_evidence` 落盘；
     * 若 old==new 幂等返回，不重复写/不重复审计；
     * 改变时追加 Portal 审计 `evidence_visibility_changed`：actor_email/actor_role="fde"、object_type="evidence"、object_id=evidence_id、engagement_id、result=visibility、detail={"from":old,"to":new,"ac_ids":[...]}；不写文件内容；审计失败由 outbox 恢复（append_audit 已保证）。
     * **不自动发布**：修改只影响候选 payload，客户当前已发布快照/指针保持不变；需显式 `publish_release` 才生效。
   - `release_preview(data_dir, engagement_id) -> dict` **只读、不写任何文件/指针**：
     `{"published": {"snapshot_sha256": current_sha or "", "captured_at": ... or "", "published_at": ..., "published_by": ...} or null-ish, "candidate_sha256": <build_snapshot_payload 的 canonical sha>", "changed": bool, "candidate": <白名单候选 payload>}`。
     已发布指针存在时对比 published sha；无发布 `changed=True`（候选与“无”不同）。不得读取/输出 assumptions、signoffs 等非白名单字段（candidate 只来自 `build_snapshot_payload`）；不修改 `current-release.json`/snapshots。
   - `portal_status(data_dir, engagement_id) -> dict`：`{"snapshot_sha256": current_sha, "published_at"?, "readiness": client_readiness(...)}` 只读；engagement 不存在抛 KeyError/SnapshotError 由 CLI 报错。
   - `list_change_requests(data_dir, engagement_id)`（返回 `cr.as_dict()` 列表；验证 engagement 存在）。
   - `assess_change_request_as_fde(data_dir, *, engagement_id, cr_id, risk_tier, impact_analysis, actor_email="fde@local", now=None)` → 固定 `actor_role="fde"` 调内核 `assess_change_request`。
   - `emergency_lead_decide(data_dir, *, engagement_id, cr_id, decision="approved", comment="", actor_email="fde-lead@local", now=None)` → 固定 `actor_role="fde_lead", approval_role=""` 调 `decide_change_request`。
   - 可复用 `v2.portal.readiness.client_readiness`、`snapshots.published_snapshot/build_snapshot_payload/canonical_json` 等；不要重实现状态机。

### B. `scripts/fde_portal_admin.py`（本地 CLI）

2. 参数：全局 `--data-dir PATH`（缺省 `REPO_ROOT/var` 与 Console 一致）、`--json`（机器可读输出；默认人类可读摘要）。子命令至少：
   - `release preview <engagement_id>`：打印/JSON 输出 current（无则 null/空）、candidate sha、changed、candidate 摘要（含 `candidate` 白名单 payload 可放 JSON；人类输出只摘要计数/版本，不打印内部字段）；
   - `release publish <engagement_id> [--published-by fde@local]` → `snapshots.publish_release`，返回 sha/captured_at；
   - `invite issue <engagement_id> --email E --name N --role {client_reviewer,client_approver} [--approval-role {business,risk}] [--created-by fde@local] [--portal-base-url URL] [--ttl-hours N]`：输出 invite 元数据 + `invite_url`（默认 `http://127.0.0.1:18087/portal/?token=<raw>`，token 只用 `urllib.parse.urlencode` 编进 URL；人类模式输出 URL 供操作员发送，**不把 raw token 写到任何文件/审计**；`--json` 内可含 `invite_url` 一次，不额外回显 token 字段可选）；
   - `invite list <engagement_id>`（绝无 token/hash）；
   - `invite revoke <invite_id> [--actor-email fde@local] [--reason ...]`；
   - `evidence set-visibility <engagement_id> <evidence_id> --visibility {client,internal} [--actor-email fde@local]`；
   - `cr list <engagement_id>`；
   - `cr assess <engagement_id> <cr_id> --risk-tier {standard,normal,high,emergency} --impact-analysis TEXT [--actor-email fde@local]`；
   - `cr emergency-lead <engagement_id> <cr_id> [--decision {approved,rejected}] [--comment TEXT] [--actor-email fde-lead@local]`；
   - `status <engagement_id>`（published sha + readiness 摘要）。
3. 行为：参数/内核错误 → stderr 简洁错误、非 0 退出码（不要 traceback 泄露）；成功 exit 0。CLI 不联网、不自行改文件（除调用内核操作）；`--help` 列出全部子命令。`data-dir` 不存在/engagement 不存在给清晰报错。
4. 保持既有 `scripts/verify.py` 等不被影响；新脚本不要 import 控制台服务器启动逻辑/不要拉起服务。

### C. 新测试 `tests/unit/test_fde_portal_admin.py`

5. 至少覆盖：
   a. **发布预览/存量首次发布**：seed Engagement + locked ARD（带 assumptions + acceptance）+ internal/client evidence + ready packet（signoffs 等）；`release_preview` 无发布时 `published` 空、`candidate_sha256` 64hex、`changed True`，candidate 含 locked ARD/仅 client & valid evidence/白名单键，无 `assumptions`/`signoffs`；只读检查（不写 snapshots/current-release）。`set_evidence_visibility` 把 internal→client 后：返回 Evidence、其他字段不变、审计 `evidence_visibility_changed` 1 条、**已发布指针/快照仍为空且 preview candidate 变化**；同值重设幂等不增审计。之后 CLI `release publish`（或 admin publish调用）写指针；再 preview `changed False`、published sha==candidate；把已发布证据改回 internal 后当前已发布快照内容/sha不变，再 publish 才生成新 sha。非法 visibility 报错。
   b. **邀请**：`issue_client_invite` reviewer + approval_role="business" → `InviteError.code=="approval_role_invalid"` 不落邀请；approver+business 成功；CLI `invite issue --json` 输出 `invite_url` 含 `token=`，但数据目录内所有文件不包含 raw token（只断言路径列表/布尔，不打印 token），且邀请可用该 token 兑换成功（或 mock 前直接 auth.redeem 验证）；`invite list --json` 条目键不含 token/token_hash；`invite revoke --json` 后原邀请兑换失败 revoked；`invite list` 可见 revoked_at/used_at；不给 reviewer 带 approval_role。
   c. **CR CLI**：客户用 `submit_change_request` 提交 CR；CLI `cr list` 能列出；CLI `cr assess --risk-tier emergency --impact-analysis ...` → status pending_approval/risk_tier emergency；CLI `cr emergency-lead --decision approved --actor-email lead@vendor.com` → approvals 含 step=fde_lead/role=fde_lead；普通 normal 评估也可；错误参数/非法 tier 返回非 0 且不改状态；验证 `actor_role` 固定（body/CLI 无法通过参数改成 client_approver；CLI 没有该选项）。
   d. **status**：无发布状态 published false/unpublished/ready False；发布后 snapshot_sha 64/published True；摘要不调用写。
   e. CLI `--help` 与关键主流程（可用模块 import 调 `main([...])` + capsys，或只测 admin 函数 + CLI 解析；至少 2 条经 CLI 真入口的 JSON 主流程与错误退出）。不要把 raw token 写进断言失败输出/回执。
6. 不修改旧测试；所有新逻辑必须有能变红断言（例如 reviewer 带 approval_role、preview 写盘、visibility 改动直接改 published sha、invite list 含 hash、emergency-lead actor_role 错，都应让测试红）。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 FDE admin CLI 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_portal_admin.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 相关回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_releases.py tests/unit/test_portal_readiness.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_auth.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider` | 全绿 |
| 3 | CLI 帮助 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\fde_portal_admin.py --help` | exit 0，列出 release/invite/evidence/cr/status |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交任何 review-receipts。
- 不改现有 Portal/FDE/Console 业务文件；不新增网络监听/路由；不绕开 `approvals/app/change_requests` 状态机；不允许 FDE 签客户票（CLI 只有 FDE 评估与 Lead 首签，没有 client 决定命令）。
- `release preview` 不得写指针/快照/outbox；发布只能显式 `release publish`；不得自动采用旧快照（避免旧快照里的未发布内容泄露）。存量策略：首次显式 publish 生成当前白名单候选；旧快照/旧批准保留但变 outdated，需客户重新批准。
- 不把 raw invite token/OTP/key 写入代码/日志/审计/回执；CLI 输出 invite_url 是操作员发送用途，测试失败输出不得包含它。

## 5. 回滚

删除 3 个新增文件（及回执）；不影响数据。若已实际用 CLI 发布/邀请，运营数据由 Portal 数据层保留，需按 TASK-078 审计追踪，不在代码回滚自动撤销。

## 6. 回执要求

写 `.handoff/outbox/RESULT-082.md`：探针/基线、改动文件+关键 diff（admin 函数/CLI 子命令/审计算子）、§3 三条命令真实完整输出、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
