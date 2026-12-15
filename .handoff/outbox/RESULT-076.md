# RESULT-076　OTP 频控/加盐/旧挑战作废与 AC 幂等改票

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 基线 | HEAD `e6a08f5` |
| 结论 | §3 判据 1/2/3 全部通过；反向验证 12 条新用例在回退源码后变红、恢复后变绿 |
| 需要拍板 | 1 项（见 §6-1，不阻塞验收） |

## 1. 探针 / 基线（亲跑，Git Bash 等价命令）

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git log --oneline -1
G:/Agentwork_v2
Python 3.14.7
e6a08f5 docs(handoff): 验收 TASK-075
```

开工时 `git status --porcelain -uall`：除 2 条既有 review-receipts 未跟踪文件外，只有 `?? .handoff/inbox/TASK-076.md`。
（receipts 只按 grep 计了数，**没读、没改**。）

## 2. 改动文件（全部在 Boundary 内）

| 文件 | 改动 |
|---|---|
| `v2/portal/otp.py` | 加盐摘要、频控、新申请作废旧挑战、缺 salt 旧记录 fail-closed；新增常量 `OTP_COOLDOWN` / `OTP_RATE_WINDOW` / `OTP_RATE_LIMIT` |
| `v2/portal/approvals.py` | `approve_ac` 幂等只认当前快照上**最新一条**记录 |
| `v2/portal/http_api.py` | `_map_kernel_error`：`rate_limited` → 429 `otp_rate_limited`；其它 OtpError 仍是 400 `otp_<code>`（含 `otp_superseded`） |
| `tests/unit/test_portal_approvals.py` | 改 1 处旧用例时间 + 新增 12 条用例（F/G 两节） |
| `tests/unit/test_portal_http.py` | 新增 `_shift_otp_clock` 夹具；改 1 处旧用例 + 新增 4 条用例 |
| `.handoff/outbox/RESULT-076.md` | 本回执 |

### 2.1 otp.py 关键语义

- **加盐**：每个 challenge 用 `secrets.token_hex(16)` 生成盐，存 `salt`；`code_hash = sha256(salt + ":" + code)` 的 64 位 hex；
  `verify_otp` 用同一盐重算后 `hmac.compare_digest`。不再导入或使用 `hash_token`，盘上不再有无盐 `sha256(code)`。
- **频控**（锁内，按 engagement + 规范化 email，统计该邮箱全部 challenge，含已消费 / 已作废 / 已过期）：
  - 任一记录 `ts - created_at < 60s` → `OtpError("rate_limited")`；正好 60s 放行。
  - 满足 `ts - created_at < 1h` 的记录 `>= 10` 条 → `rate_limited`；正好 1h 算窗口外。
  - `created_at` 晚于 ts（差值为负）按窗口内处理（fail-closed）；`created_at` 解析不了的坏记录跳过（这种记录本身也校验不过）。
  - 频控拒绝时：不写 challenge、不写审计、不作废旧挑战，所以失败请求不会推后窗口。
  - 顺序：参数 / binding / engagement 校验 → `store.LOCK`（RLock，可重入）里做频控 → 作废旧挑战 → 签发 + 审计。
    `request_go_live_otp` 的快照 / 步骤校验仍在它自己的锁里、在调用 `request_otp` 之前，所以 wrong_step 等业务错误不占频控额度。
- **作废**：签发新 challenge 时，同 (engagement, email) 下所有 `consumed_at` 和 `superseded_at` 都为空的旧记录写 `superseded_at = ISO(ts)`。
  已消费的记录不动，仍按 `used` 处理。`otp_issued` 审计的 detail 增加 `superseded: <条数>`（不含 code）。
- **verify 顺序**：not_found → mismatch（项目 / 邮箱 / 用途 / 快照 / 步骤）→ used → **superseded** → locked → expired → **缺 salt → invalid** → 比对。
  superseded 和缺 salt 两种情况都不消费、不计失败次数、不写 otp_failed。
- 新记录 schema 增加 `salt` 和 `superseded_at`（新签发时为 `""`）。

### 2.2 approvals.py / http_api.py 关键 diff（`git diff` 原文节选）

```diff
-        for old in list_approvals(data_dir, engagement_id, kind="ac", subject_id=ac_id):
-            if old.email == email and old.snapshot_sha256 == snapshot_sha256 and old.decision == decision:
-                return old  # 幂等：不重复写、不重复审计
+        current = [r for r in list_approvals(data_dir, engagement_id, kind="ac", subject_id=ac_id)
+                   if r.snapshot_sha256 == snapshot_sha256]
+        if current and current[-1].email == email and current[-1].decision == decision:
+            return current[-1]  # 幂等：只认“当前有效决定”的同值重试，不重复写、不重复审计
```
```diff
     if isinstance(exc, portal_otp.OtpError):
-        return HttpError(400, f"otp_{code}", message)
+        if code == "rate_limited":   # TASK-076：申请频控 → 429
+            return HttpError(429, "otp_rate_limited", message)
+        return HttpError(400, f"otp_{code}", message)   # 含 otp_superseded / otp_invalid_code 等
```
snapshot_stale → ac_not_found → 角色 / decision 的校验顺序没变（这些校验都在幂等判定之前，代码位置未动）。

### 2.3 旧用例调整（只改时间，没放宽任何断言）

- `test_go_live_otp_for_snapshot_a_cannot_be_used_on_b_or_risk`：BIZ 第二次申请 OTP 的时间改成 `NOW + 61s`，以避开新的 60s 冷却。
- `test_http_go_live_outdated_shows_history`：在 B 上第二次申请前调用 `_shift_otp_clock(monkeypatch, 61)`。这个夹具只把 OTP 模块里**未注入 now**
  的调用前拨 61s，显式传入的 now 不受影响，测试不会真等。

## 3. 新增测试（及修复前会红的理由）

`test_portal_approvals.py`：
| 用例 | 修复前为何红 |
|---|---|
| `test_otp_code_hash_is_salted_per_challenge` | 原实现无盐：同码两次 hash 相同，且等于 `hash_token(code)`；记录里也没有 salt |
| `test_otp_same_email_cooldown_60s` | 原实现无频控，<60s 的第二次申请直接签发 |
| `test_otp_hourly_limit_10_rolling_window` | 原实现无小时上限，第 11 次签发成功 |
| `test_new_otp_request_supersedes_old_unconsumed` | 原实现不作废旧挑战，旧码照样能校验通过 |
| `test_superseded_go_live_otp_cannot_approve` | 旧 OTP 仍能完成 Go-Live 批准 |
| `test_go_live_otp_business_errors_do_not_consume_rate_quota` | 1s 后的第二次申请原本不会报 `rate_limited` |
| `test_legacy_otp_without_salt_fails_closed` | 原实现用无盐 hash 比对，旧记录配正确码就能通过 |
| `test_ac_approve_reject_approve_appends_and_latest_wins` | 原实现第三次命中历史里的第一条 approve 并直接返回，只有 2 条记录，最终状态是 rejected |
| `test_ac_same_email_reject_is_new_record` | 回归护栏（修复前也绿） |
| `test_ac_other_approver_appends_and_other_ac_independent` | 回归护栏（修复前也绿） |
| `test_ac_old_snapshot_record_not_used_for_idempotency` | 回归护栏（修复前也绿） |

`test_portal_http.py`：
| 用例 | 修复前为何红 |
|---|---|
| `test_map_kernel_error_otp_codes` | 原实现把 rate_limited 映射成 400 `otp_rate_limited`，不是 429 |
| `test_http_otp_cooldown_is_429_and_writes_nothing` | 第二次申请返回 200 并落了文件 |
| `test_http_superseded_otp_is_400_and_new_one_works` | 旧 challenge 批准返回 200 |
| `test_http_ac_vote_change_status_follows_latest` | 第三次 approve 返回旧记录，最新状态仍是 rejected |

raw OTP：测试只比较“含该码的文件列表 / 审计 action 列表为空”，失败时不会把码打到输出里。本回执里没有任何 raw OTP / token / key。

### 3.1 反向验证（亲跑）

```
$ git stash push -m task076-src -- v2/portal/otp.py v2/portal/approvals.py v2/portal/http_api.py
Saved working directory and index state On master: task076-src
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py -q -p no:cacheprovider 2>&1 | grep -E "^(FAILED|[0-9]+ (passed|failed))"
FAILED tests/unit/test_portal_approvals.py::test_otp_code_hash_is_salted_per_challenge
FAILED tests/unit/test_portal_approvals.py::test_otp_same_email_cooldown_60s
FAILED tests/unit/test_portal_approvals.py::test_otp_hourly_limit_10_rolling_window
FAILED tests/unit/test_portal_approvals.py::test_new_otp_request_supersedes_old_unconsumed
FAILED tests/unit/test_portal_approvals.py::test_superseded_go_live_otp_cannot_approve
FAILED tests/unit/test_portal_approvals.py::test_go_live_otp_business_errors_do_not_consume_rate_quota
FAILED tests/unit/test_portal_approvals.py::test_legacy_otp_without_salt_fails_closed
FAILED tests/unit/test_portal_approvals.py::test_ac_approve_reject_approve_appends_and_latest_wins
FAILED tests/unit/test_portal_http.py::test_map_kernel_error_otp_codes - Asse...
FAILED tests/unit/test_portal_http.py::test_http_otp_cooldown_is_429_and_writes_nothing
FAILED tests/unit/test_portal_http.py::test_http_superseded_otp_is_400_and_new_one_works
FAILED tests/unit/test_portal_http.py::test_http_ac_vote_change_status_follows_latest
12 failed, 95 passed in 30.00s
$ git stash pop        # 已恢复；stash 已 drop
```
（上面的输出经 grep 过滤，只保留 FAILED 行和汇总行。）

另外：只改了源码、旧测试还没调整时，跑出 2 个旧用例失败（就是 §2.3 那两条，原因是同邮箱 60s 内第二次申请），属于新契约下的预期结果。

## 4. §3 验收判据（亲跑，真实完整输出）

在 Git Bash 下用等价的 `.venv/Scripts/python.exe -m pytest` 运行，参数与卡片一致。

**判据 1**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py -q -p no:cacheprovider
........................................................................ [ 67%]
...................................                                      [100%]
107 passed in 31.04s
```

**判据 2**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_only.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider
........................................................................ [ 19%]
........................................................................ [ 39%]
........................................................................ [ 58%]
........................................................................ [ 78%]
........................................................................ [ 97%]
.........                                                                [100%]
369 passed in 58.90s
```

**判据 3**（在写本回执之前跑的；回执写完后会多一行 `?? .handoff/outbox/RESULT-076.md`）
```
$ git status --porcelain -uall
 M tests/unit/test_portal_approvals.py
 M tests/unit/test_portal_http.py
 M v2/portal/approvals.py
 M v2/portal/http_api.py
 M v2/portal/otp.py
?? .handoff/inbox/TASK-076.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

## 5. 豁免申报

- 测试用 `-p no:cacheprovider`，没生成 `.pytest_cache`。运行时可能在 `v2/`、`tests/` 下产生 `__pycache__/*.pyc`（已被 gitignore，判据 3 里看不到）。
- 仓外临时脚本：`C:\Users\38628\AppData\Local\Temp\task076_patch_a.py` 和 `task076_patch_h.py`，用来对两个测试文件做唯一命中替换和追加。跑完已用 python `os.remove` 删除，复核列表为 `removed []`。
- 反向验证用过一次 `git stash push/pop`，只涉及 3 个源码文件，已 pop 并 drop，没有残留 stash。
- 没有 commit / push、没有联网、没改 settings、没调其它 agent、没读或改 review-receipts。

## 6. 遗留项 / 需要拍板

1. **需要拍板（AC 幂等的字面口径）**：按卡片“只看最新一条有效记录”实现，最新一条是**全体审批人**里的最后一条，不按邮箱分。
   所以 A approve → B approve → A 再 approve 时，最新一条是 B 的，A 这次会**追加**一条新记录，不算幂等。
   这符合卡片字面“不同审批人追加 → 追加”，但同一个人的重复点击也可能因此多一条记录。如果希望按“该邮箱的最新决定”判幂等，需要大脑拍板后另开单。本单没有为这种情况写断言。
2. 冷却 / 上限对 `created_at` 晚于当前时间的记录按窗口内处理（fail-closed）。如果服务器时钟回拨，同邮箱会被暂时限流，直到回到正常时间。
3. 前端还没对 429 `otp_rate_limited` / 400 `otp_superseded` 做专门文案（卡片规定本单不改前端），目前会走通用错误展示。
4. 已有的无盐旧 challenge 在升级后统一报 `invalid`，用户需要重新申请。按卡片 §5，这是 fail-closed，没有数据迁移。

## 7. 下次接着做什么

- 大脑验收后，第一件事是对 §6-1 的 AC 幂等口径拍板（全体最新 vs 按邮箱最新）。
- 建议另开前端小单：给 `otp_rate_limited`（提示 60 秒后重试）和 `otp_superseded`（提示使用最新验证码）配专门文案。
