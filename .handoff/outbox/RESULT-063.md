# RESULT-063　对应 TASK-063

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-14（本机日期；TASK 卡标注 2026-12-15） |
| 结论 | 完成 |

## 0. 基线（开工前）
```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-063.md
$ git log --oneline -1
fbfc21c docs(handoff): 验收 TASK-062
```
（唯一未跟踪的是大脑放的 TASK 卡本身，属 `.handoff/` 豁免。）

## 1. 改了哪些文件
| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/fde/models.py` | Evidence 新增 `visibility: str = "internal"`（放在末尾、带默认值）+ 校验 ∈ (`internal`,`client`)；新增 `EVIDENCE_VISIBILITIES`、`client_visible` 属性 | +11 |
| `v2/portal/models.py` | 新增 `APPROVAL_ROLES = ("", "business", "risk")`；`Invite`/`Session` 新增 `approval_role: str = ""` | +11 / -2 |
| `v2/portal/auth.py` | `issue_invite` 新增可选参数 `approval_role`（非法 → `InviteError("approval_role_invalid")`）；`redeem_invite` 遇非法值拒绝（且**不**标记已使用），会话继承 `approval_role`；`invite_issued` 审计仅在 approval_role 非空时多带该键 | +18 / -2 |
| `v2/portal/snapshots.py`（新） | `Snapshot`、`SnapshotError`、`SnapshotStale`、`canonical_json`、`build_snapshot_payload`、`current_snapshot_sha`、`seal_snapshot`、`load_snapshot`、`latest_ac_ids` | ~200 |
| `v2/portal/otp.py`（新） | `IssuedOtp`、`OtpError`、`request_otp`、`verify_otp`（成功即消费） | ~175 |
| `v2/portal/approvals.py`（新） | `ApprovalRecord`、`ApprovalError`、`approve_ac`、`request_go_live_otp`、`approve_go_live`、`go_live_status`、`list_approvals` | ~330 |
| `tests/unit/test_portal_approvals.py`（新） | 30 个测试 | ~460 |
| `.handoff/outbox/RESULT-063.md`（新） | 本回执 | — |

豁免项申报：跑 pytest 产生的 `__pycache__/`、`.pytest_cache/`（已被 gitignore，`git status` 不显示）。阴性对照时曾在仓库根临时生成 `var_snapshots.bak`，恢复后已删除（见 §3.5）。
说明：对已存在的 `v2/portal/auth.py` 用 `.venv/Scripts/python.exe` 脚本做的「断言唯一后精确替换」，没有整份重写；diff 见 §2。

## 2. 关键 diff 摘要
```diff
# v2/fde/models.py — Evidence
+    # 向后兼容：旧数据无该键时 load 走默认值 internal（store.load_evidence 用 **data 构造）
+    visibility: str = "internal"
 ...
+        _require(self.visibility in EVIDENCE_VISIBILITIES, f"visibility 必须是 {EVIDENCE_VISIBILITIES}")

# v2/portal/auth.py
     ttl_hours: float = INVITE_DEFAULT_TTL_HOURS,
+    approval_role: str = "",
     now: datetime | None = None,
 ...
+    if approval_role not in APPROVAL_ROLES:
+        raise InviteError("approval_role_invalid", ...)
 ...（redeem_invite，在标记 used 之前）
+        if invite.approval_role not in APPROVAL_ROLES:
+            raise InviteError("approval_role_invalid", "邀请的 approval_role 非法")
 ...
+            approval_role=invite.approval_role,  # TASK-063：继承邀请的审批身份
```
核心设计：
- **快照 payload** = `{engagement(6 字段), ard(最新版本), acceptance, evidence(仅 client 且未作废，按 id 排序), packet(evidence_ids 过滤到客户可见；无则 null)}`，再递归剔除 `created_at/captured_at/used_at/updated_at/last_seen_at/ts`。`sha256 = sha256(canonical_json(payload))`。文件已存在则不覆盖（captured_at 保持首次值）；`load_snapshot` 会重算哈希，被篡改报 `corrupt`。
- **OTP**：文件只存 `code_hash`；校验顺序 not_found → mismatch(项目/邮箱/用途) → used → locked → expired → 比对（`hmac.compare_digest`）。错码 `failed_attempts+1`，达到 5 次写 `locked_at`；成功写 `consumed_at`。mismatch 不计失败次数。
- **Go-Live**：在 `store.LOCK` 下按「当前快照校验（并确保已封存）→ 已拒绝？→ 已双签？→ 期望步骤 → 同邮箱」全部前置校验通过后，**批准**才调 `verify_otp` 消费 OTP，最后写 append-only 记录 + `approval_recorded` 审计（version=快照 sha，detail 只含 approval_id/step/otp_verified）。
- **状态**：`go_live_status` 只从 `approvals/` 记录推导；旧快照记录保留，状态为 `outdated` 但 business/risk 历史可见。

## 3. 我亲跑过的自测（真实输出）

### 3.1 判据 1：新单测
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py -q
..............................                                           [100%]
30 passed in 1.68s
```
### 3.2 判据 2：旧认证测试
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_auth.py -q
...............................                                          [100%]
31 passed in 1.41s
```
### 3.3 判据 3：旧 FDE 测试
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_models.py tests/unit/test_fde_api.py -q
......                                                                   [100%]
6 passed in 0.55s
```
### 3.4 额外回归（console 引用了 v2.fde）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_server.py tests/unit/test_console_api_misc.py -q
（输出已用 tail -3 截断，只保留末 3 行）
........................................................................ [ 50%]
.......................................................................  [100%]
143 passed in 101.67s (0:01:41)
```
### 3.5 阴性对照（V2 纪律：回退 → 变红 → 恢复 → 变绿）
临时删掉 `snapshots._client_evidence` 里的两行可见性过滤：
```python
        if str(row.get("visibility") or "internal") != "client":
            continue
```
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py -q
（输出已用 tail -6 截断）
tests\unit\test_portal_approvals.py:210: AssertionError
=========================== short test summary info ===========================
FAILED tests/unit/test_portal_approvals.py::test_snapshot_changes_when_ard_or_evidence_changes
FAILED tests/unit/test_portal_approvals.py::test_snapshot_payload_visibility_filters
2 failed, 28 passed in 1.53s
```
用备份字节原样恢复后：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py -q
（输出已用 tail -2 截断）
..............................                                           [100%]
30 passed in 1.54s
```

### 3.6 判据 7：边界
```
$ git status --porcelain -uall
 M v2/fde/models.py
 M v2/portal/auth.py
 M v2/portal/models.py
?? .handoff/inbox/TASK-063.md
?? tests/unit/test_portal_approvals.py
?? v2/portal/approvals.py
?? v2/portal/otp.py
?? v2/portal/snapshots.py
```
（该输出采于写本回执之前；写完后会多一行 `?? .handoff/outbox/RESULT-063.md`。`TASK-063.md` 是大脑放的，非本单产物。）

## 4. 逐条对照验收判据
| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 新单测全绿 | 30 passed | §3.1 |
| 2 | 旧认证测试不破 | 31 passed | §3.2 |
| 3 | 旧 FDE 测试不破 | 6 passed | §3.3 |
| 4 | 快照不可变/可见性 | 通过：`test_snapshot_same_content_same_sha_and_idempotent_file`、`test_snapshot_sha_is_sha256_of_canonical_json`、`test_snapshot_changes_when_ard_or_evidence_changes`、`test_snapshot_volatile_fields_do_not_affect_sha`、`test_snapshot_payload_visibility_filters`、`test_load_snapshot_detects_tamper`；阴性对照 §3.5 | §3.1 / §3.5 |
| 5 | 批准顺序/双人/OTP | 通过：`test_go_live_risk_first_is_wrong_step`、`test_go_live_same_email_cannot_take_both_steps`、`test_go_live_without_or_wrong_otp_writes_nothing`、`test_go_live_business_then_risk_approved`、`test_go_live_rejected_terminates`、`test_go_live_old_snapshot_outdated_and_history_kept`、`test_otp_expired`、`test_otp_locks_after_five_failures`、`test_otp_success_then_used`、`test_go_live_otp_cannot_be_reused` | §3.1 |
| 6 | 令牌/OTP 不落盘 | 通过：`test_raw_otp_never_written_to_disk_or_audit`（固定两个 code，扫描整个 data_dir 0 命中；otp 文件无 `code` 键；审计 detail 无 code） | §3.1 |
| 7 | 边界 | 仅 Boundary 内文件 | §3.6 |

## 5. 遗留 / 不确定 / 需要拍板
- **Go-Live 拒绝必须填原因**：我实现为 `decision="rejected"` 且 comment 为空 → `ApprovalError("comment_required")`（依据契约「记录拒绝原因」）。AC 拒绝**不**强制写原因。需要拍板是否保留。
- **拒绝也走顺序**：risk 不能在 business 之前拒绝（报 `wrong_step`）；business 拒绝即终止。如果希望任一方随时可拒，需要改。
- **双签完成后再投**报 `already_approved`（契约未写此码，我补的）。
- **审批时会顺手封存快照**：`approve_ac`/`approve_go_live` 校验当前快照通过后会调 `seal_snapshot`（幂等），保证批准锚定的内容在磁盘上可回溯。
- **`verify_otp` 新增可选参数** `engagement_id` / `email`（不一致报 `mismatch`，不计入失败次数）；返回 dict（契约允许 `OtpChallenge | dict`）。
- **VOLATILE_KEYS 含 `ts`**：packet.signoffs 里若有 `ts` 也会被剔除、不进哈希。
- `approval_role` 与 `role` 未做强绑定（client_reviewer 也能拿到 business 的 approval_role，但 approvals 层会以 `forbidden` 拦住）。
- 锁仍是进程内 RLock（复用 `v2.portal.store.LOCK`），多进程部署不保证互斥——与 TASK-062 同口径。
- `v2/portal/__init__.py` 不在 Boundary，所以新模块**没有**从包根再导出；调用方用 `from v2.portal import approvals, otp, snapshots`。

## 6. 建议下一步
- 下一单加 HTTP 路由时：`approval_role` 应从 Session 取，而不是信任请求体；`actor_role` 同理。
- 给 `v2/portal/__init__.py` 补导出（需放进 Boundary）。
- OTP 请求加频控（同邮箱 N 分钟内只能申请 M 次），本单未做。
- `approvals.py` 里 `_new_approval_id` 的 `import secrets` 写在函数内，可挪到模块顶部（纯风格）。

## 7. 下次接着做什么
- 做到哪了：TASK-063 内核完成；新模块 `v2/portal/{snapshots,otp,approvals}.py`，测试 `tests/unit/test_portal_approvals.py` 30 绿。
- 下一步第一件事：等大脑验收；若打回，先看 §5 的拍板项（comment_required / 拒绝顺序）。
- 要绕开的坑：对 `auth.py` 只做增量修改，`invite_issued` 审计的 detail 形状在 approval_role 为空时必须保持不变（TASK-062 测试依赖）。
