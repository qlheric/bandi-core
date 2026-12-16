# RESULT-082　FDE 最小操作面 CLI（发布/邀请/可见性/CR）与存量首次发布前置

- 对应任务：`.handoff/inbox/TASK-082.md`
- 执行（手）：Claude Code
- 日期：2026-12-16
- 状态：待大脑验收（未 commit、未 push、未改 TASK 状态）

## 1. 探针与基线

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall   （开工时）
?? .handoff/inbox/TASK-082.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ git log --oneline -3
99bc19c docs(handoff): 验收 TASK-081
6394ac7 test(integration): TASK-081 M1 Java 自动选择与启动诊断
9e1318c docs(handoff): 收尾记录与最终验收证据
```

- HEAD = `99bc19c`，工作区无已跟踪改动（`git diff --stat` 为空）。
- 既有未跟踪 `fde-portal/review-receipts/`、`fde-ui/review-receipts/`：未读、未改、未提交。
- 实际 cwd 是 `G:/Agentwork_v2`；探针命令用 Git Bash 下的 `.venv/Scripts/python.exe`（正斜杠、无前缀）。

## 2. 改动文件

全部为新增文件（无既有业务模块改动）：

| 文件 | 行数 | 内容 |
|---|---|---|
| `v2/portal/admin.py` | 344 | Portal 最小操作面内核封装（发布预览/发布/邀请/可见性/CR/状态） |
| `scripts/fde_portal_admin.py` | 388 | 本地 CLI（argparse 子命令：release/invite/evidence/cr/status） |
| `tests/unit/test_fde_portal_admin.py` | 509 | 12 个新单测（覆盖 §C a–e） |
| `.handoff/outbox/RESULT-082.md` | — | 本回执 |

`git diff --stat`：空（无已跟踪文件被改；以上均为未跟踪新文件）。

### 关键改动 1：`v2/portal/admin.py` 导出函数

| 函数 | 要点 |
|---|---|
| `list_invites(data_dir, engagement_id)` | 验证 Engagement 存在；只用白名单 `INVITE_META_KEYS`（`invite_id,engagement_id,email,name,role,approval_role,created_at,expires_at,used_at,revoked_at,created_by`）**绝无 token / token_hash**；按 `(created_at, invite_id)` 排序 |
| `issue_client_invite(...)` | `role=="client_reviewer"` 且 `approval_role` 非空 ⇒ 先抛 `InviteError("approval_role_invalid")`（不落任何邀请）；否则调 `auth.issue_invite`（保留其审计/旧邀请自动撤销/内核校验） |
| `revoke_client_invite(...)` | 调 `auth.revoke_invite`，固定 `actor_role="fde"` |
| `set_evidence_visibility(...)` | 非 `internal/client` ⇒ `ValueError`；`load_engagement/load_evidence` 校验存在；同值幂等（不写盘不审计）；变化时只改 `visibility` 其余字段原样 → `save_evidence` + `auth.append_audit(action="evidence_visibility_changed", actor_role="fde", object_type="evidence", result=visibility, detail={"from","to","ac_ids"})`；**不自动发布** |
| `release_preview(data_dir, engagement_id)` | 只读：`build_snapshot_payload` + `canonical_json` sha256；`published` 用 `published_snapshot` 校验 + 读指针元数据；无发布 `published=None, changed=True`；candidate 只来自白名单；不写任何文件 |
| `publish_release(...)` | 薄封装 `snapshots.publish_release`（`published_by` 默认 `fde@local`） |
| `portal_status(data_dir, engagement_id)` | 只读：`snapshot_sha256`、`published_at`、`readiness=client_readiness(...)`；engagement 不存在 ⇒ `SnapshotError("engagement_missing")` |
| `list_change_requests(...)` | 验证 engagement；返回 `cr.as_dict()` 列表 |
| `assess_change_request_as_fde(...)` | 固定 `actor_role="fde"` 调 `crm.assess_change_request` |
| `emergency_lead_decide(...)` | 固定 `actor_role="fde_lead", approval_role=""` 调 `crm.decide_change_request` |

补充：`invite_meta(invite)` 是邀请元数据白名单投影（CLI 与 `list_invites` 共用）。

### 关键改动 2：`scripts/fde_portal_admin.py` CLI 子命令

全局 `--data-dir PATH`（缺省 `<仓根>/var`，与 Console 的 `DEFAULT_DATA_DIR` 一致）、`--json`（放在子命令前后均可）；`--help` 列出全部子命令：

| 子命令 | 调用 |
|---|---|
| `release preview <engagement_id>` | `admin.release_preview`；人类输出仅摘要（有/无发布、sha、changed、ARD 版本/AC 数/证据数/packet 状态），不打印内部字段 |
| `release publish <engagement_id> [--published-by fde@local]` | `admin.publish_release` |
| `invite issue <engagement_id> --email E --name N --role {client_reviewer,client_approver} [--approval-role {business,risk}] [--created-by ...] [--portal-base-url ...] [--ttl-hours N]` | `admin.issue_client_invite`；输出元数据 + `invite_url`（`urllib.parse.urlencode({"token": raw})`；默认 `http://127.0.0.1:18087/portal/?token=<raw>`）；`--json` 只含 `invite_url`（不另设 token 字段） |
| `invite list <engagement_id>` | `admin.list_invites`（无 token/hash） |
| `invite revoke <invite_id> [--actor-email fde@local] [--reason ...]` | `admin.revoke_client_invite` |
| `evidence set-visibility <engagement_id> <evidence_id> --visibility {client,internal} [--actor-email fde@local]` | `admin.set_evidence_visibility` |
| `cr list <engagement_id>` | `admin.list_change_requests` |
| `cr assess <engagement_id> <cr_id> --risk-tier {standard,normal,high,emergency} --impact-analysis TEXT [--actor-email fde@local]` | `admin.assess_change_request_as_fde`（无 `--actor-role` / `--approval-role` 选项） |
| `cr emergency-lead <engagement_id> <cr_id> [--decision {approved,rejected}] [--comment TEXT] [--actor-email fde-lead@local]` | `admin.emergency_lead_decide` |
| `status <engagement_id>` | `admin.portal_status`（published sha + readiness 摘要） |

行为：`main(argv)` 可被测试直接调用；`PortalError` / `ValueError` / `KeyError` / `TypeError` / `OSError` → stderr 简洁 `错误：...` 或 `code: msg`、返回 2（无 traceback）；argparse 错误返回非 0；成功返回 0。数据目录不存在先报错；不 import 控制台服务器、不联网、不起服务。stdout/stderr 非 UTF-8 时包 UTF-8。

### 关键改动 3：测试 `tests/unit/test_fde_portal_admin.py`（12 个用例）

- `test_release_preview_unpublished_stock_and_read_only`：存量项目无发布 → `published None / changed True / candidate_sha256 64hex`；candidate 白名单键、locked ARD、仅 client evidence、无 `assumptions/signoffs/owner-secret`；只读检查整目录字节不变。
- `test_visibility_change_only_changes_candidate_then_explicit_publish`：internal→client 返回 Evidence 其余字段不变、审计 `evidence_visibility_changed` 1 条、指针/快照仍空、candidate sha 变化；同值幂等不增审计；CLI `release publish --json` 写指针；再 preview `changed False`、published sha==candidate；改回 internal 后已发布快照/指针字节不变，再 publish 得新 sha。
- `test_set_visibility_rejects_invalid_and_missing`：非法 visibility / 不存在 engagement / 不存在 evidence 报错；CLI 非法值非 0。
- `test_issue_client_invite_rejects_reviewer_with_approval_role`：reviewer+business → `approval_role_invalid` 不落邀请不写审计；approver+business 成功；reviewer 无 approval_role 成功。
- `test_cli_invite_issue_list_redeem_revoke`：CLI `invite issue --json` 输出 `invite_url`（含 `token=`），`_files_containing(data_dir, token) == []`（只断言路径列表，不打印 token）；`auth.redeem_invite` 成功且继承 approval_role；`invite list --json` 条目无 `token/token_hash/invite_url`；`invite revoke --json` 后兑换 `revoked`，list 可见 `revoked_at/used_at`。
- `test_list_invites_requires_engagement_and_sorts`：不存在 engagement ⇒ `SnapshotError`；排序与键白名单。
- `test_cli_cr_flow_assess_and_emergency_lead`：`submit_change_request` 提交 → CLI `cr list` → `cr assess --risk-tier emergency` → status `pending_approval`/`risk_tier emergency`；`cr emergency-lead --decision approved --actor-email lead@vendor.com` → `approvals[0].step=="fde_lead"`、`role=="fde_lead"`、`approval_role==""`、仍 pending_approval；审计 actor_role 为 `fde` / `fde_lead`；normal 评估也可。
- `test_cli_cr_errors_do_not_change_state_and_roles_fixed`：非法 tier / 不存在 CR 非 0 且 CR 文件字节不变；`--actor-role` 被 argparse 拒绝（无该选项）；未评估时 emergency-lead 报 `invalid_state`；内核侧 `actor_role="fde"` 决定 emergency 被拒（`forbidden`）。
- `test_portal_status_unpublished_then_published_read_only`：无发布 `snapshot_sha256 ""`、`published False/go_live_state "unpublished"/ready False`；发布后 64hex + `published_at` + readiness published True；整个调用 status 前后目录字节不变；不存在 engagement 报错且 CLI 非 0。
- `test_cli_help_lists_all_subcommands`、`test_cli_missing_data_dir_and_bad_engagement`、`test_cli_json_flag_after_subcommand`：`--help` 含 release/invite/evidence/cr/status；缺数据目录/缺 engagement 非 0 无 traceback；`--json` 放子命令后可用。

### 新测试「修复前会红」理由（能变红断言）

| 断言点 | 若逻辑错（如未实现/被改坏）如何变红 |
|---|---|
| `issue_client_invite` reviewer+approval_role 抛 `approval_role_invalid` 且不落邀请 | 去掉守卫 → 不抛异常/落邀请 → 红（已反向验证） |
| 可见性改动不自动发布 + preview 不写盘 | 若 set-visibility 顺带 publish 或 preview 写文件 → 指针非空/目录字节变化 → 红（已反向验证） |
| `invite list` 不含 token_hash | 若元数据投影把 token_hash 带出 → `INVITE_FORBIDDEN_KEYS` 命中 → 红（已反向验证） |
| `emergency-lead` actor_role 固定 `fde_lead` | 若用 client_approver/client 角色决定 → step/role 断言失败 → 红（已反向验证） |
| published sha 与 candidate 对比 / 改可见性后已发布快照不变 | 若可见性修改直接改已发布 sha → 断言 `current_snapshot_sha == pub_sha` 或字节对比红 |

反向验证（临时 monkeypatch，仅进程内，不改源码）结果，均为 `FAILED ... 1 failed`：
- 去掉 reviewer 守卫 → `test_issue_client_invite_rejects_reviewer_with_approval_role` FAILED（pytest rc 1）
- set_evidence_visibility 自动 publish → `test_visibility_change_only_changes_candidate_then_explicit_publish` FAILED（rc 1）
- list_invites 泄露 token_hash → `test_cli_invite_issue_list_redeem_revoke` FAILED（rc 1）
- emergency_lead_decide 用 `client_approver` → `test_cli_cr_flow_assess_and_emergency_lead` FAILED（rc 1）

开发中修正 1 处测试断言：`test_cli_cr_errors_do_not_change_state_and_roles_fixed` 原写内核错误码 `wrong_step`，实际内核在 `actor_role="fde"` 且非 `fde_lead/client_approver` 时先报 `forbidden`（`_resolve_step` 第 303 行），改为 `forbidden` 后全绿。

## 3. 验收判据真实输出

### 判据 1（新测试）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_portal_admin.py -q -p no:cacheprovider
............                                                             [100%]
12 passed in 0.65s
```

### 判据 2（Portal 回归）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_releases.py tests/unit/test_portal_readiness.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_auth.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider
........................................................................ [ 54%]
.............................................................            [100%]
133 passed in 19.31s
```

### 判据 3（CLI 帮助）

```
$ .venv/Scripts/python.exe scripts/fde_portal_admin.py --help
exit 0
usage: fde_portal_admin [-h] [--data-dir DATA_DIR] [--json] <command> ...
（列出 release / invite / evidence / cr / status 及各自说明）
```

（已确认退出码 0；完整帮助文本见上文命令输出，含 release/invite/evidence/cr/status 五个子命令。）

### 判据 4（边界与卫生）

```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-082.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_portal_admin.py
?? tests/unit/test_fde_portal_admin.py
?? v2/portal/admin.py
```

仅 Boundary 三个新文件 + 既有未跟踪 `fde-portal/review-receipts/`、`fde-ui/review-receipts/` + 本单任务卡（既有的，不在本回执改动内）。

## 4. 遗留项 / 申报

- 未写任何 raw token/OTP/key 到回执；测试中 token 只在内存里用于 `auth.redeem_invite`，断言失败路径只输出路径列表/布尔。
- 未 commit / push；未改 settings.json；未读/改任何 review-receipts；未联网；未调其它 agent。
- 未修改既有 Portal/FDE/Console 业务文件、未新增路由/监听。
- 工具副产品：`__pycache__/`、`.pytest_cache`（`-p no:cacheprovider` 本单未产生）属豁免；未产生其他仓库外临时文件。
- 本单未对 T3/真实 Portal 监听做端到端验证（本单为本地 CLI + 内核封装，按契约不联网、不起服务）。
- 未把 `fde_store.load_evidence` 的 `ValueError` 映射为 `PortalError`：按契约 `set_evidence_visibility` 对不存在证据抛 `ValueError`，CLI 已捕获并转 stderr 非 0。

## 5. 下次第一件事

等大脑验收本单；若需要运营数据实跑，先 `release preview` 看候选摘要（只读），确认后显式 `release publish`，再按需 `invite issue` 发邀请；旧批准/旧快照按 TASK-071 语义自然 outdated，需客户重新批准。
