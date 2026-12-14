# RESULT-062　对应 TASK-062（Client Portal 认证内核：邀请、兑换、会话、审计）— 打回重做版

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-15 |
| 结论 | 重做完成：5 个 Boundary 业务文件**从零整份重写**；判据 1/2/3/4/5 均已亲跑通过；另做 2 组阴性对照，都按预期变红 |
| 基线 | `5527413` |

## 0. 重做说明与基线
- 背景：老大告知上一轮 TASK-062 的产物被污染，打回重做。本轮没有沿用旧实现，按 §2.5 契约从零重写 `v2/portal/{__init__,models,store,auth}.py` 与 `tests/unit/test_portal_auth.py`，各文件都用 `Write` 整份覆盖；上一版回执也由本文件整份替换。
- 开工探针 + 基线（重写前实跑）：
```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git status --short -uall
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-062.md
?? .handoff/outbox/RESULT-062.md
?? docs/decisions/2026-12-15-client-portal-decisions.md
?? tests/unit/test_portal_auth.py
?? v2/portal/__init__.py
?? v2/portal/auth.py
?? v2/portal/models.py
?? v2/portal/store.py
```
（TASK 给的是 PowerShell 形式；我用的是本机白名单里的 Git Bash 形式 `git status`，语义相同。`docs/decisions/...` 和 `.handoff/inbox/TASK-062.md` 都是大脑侧文件，本轮未动。）

## 1. 涉及文件（均为 Boundary 内新增）
| 文件 | 内容 | 行数（`wc -l`） |
|---|---|---|
| `v2/portal/__init__.py` | 包入口，导出模型/异常/公开 API | 46 |
| `v2/portal/models.py` | `ROLES`、`Invite`、`Session`（`as_dict/from_dict`）、`IssuedInvite`、`RedeemedSession`（raw token 字段 `repr=False`）、`PortalError/InviteError/SessionError`（`code` 属性） | 112 |
| `v2/portal/store.py` | `portal_root` 及 invites/sessions/audit 路径；原子写（同目录唯一临时文件 + `os.replace`，失败时清理临时文件）；模块级 `threading.RLock`；按哈希全量扫描查找；id 白名单 `[A-Za-z0-9_-]` 防路径穿越；审计只用 `open("a")` 追加 | 173 |
| `v2/portal/auth.py` | `hash_token`、`issue_invite`、`redeem_invite`、`authenticate_session`、`verify_csrf`、`revoke_invite`、`append_audit`、`read_audit` | 408 |
| `tests/unit/test_portal_auth.py` | 31 个用例（含参数化） | 365 |
| `.handoff/outbox/RESULT-062.md` | 本回执 | — |

豁免申报：pytest 运行产生了 `v2/portal/__pycache__/`、`tests/unit/__pycache__/` 下的 `*.pyc`，已被 `.gitignore:43 __pycache__/` 忽略（证据见 §3.5）。阴性对照加了 `-p no:cacheprovider`；判据 1/2 的正常 pytest 运行可能刷新 `.pytest_cache/`（属于豁免）。

## 2. 关键实现要点（对照 §2.5 契约）
- **令牌**：邀请、会话、CSRF 三种令牌都用 `secrets.token_urlsafe(32)` 生成（256-bit）；落盘只存 `sha256(raw).hexdigest()`。raw token 只出现在返回值里，返回对象的 `repr` 也不显示。
- **时间**：所有公开函数都能注入 `now`；naive 时间按 UTC 处理；落盘统一用 UTC ISO8601。到期判定是 `now >= expires_at`，即到期那一刻就算过期。
- **issue_invite**：按 role 校验（`role_invalid`）→ email 先 trim 再 lower，且必须含 `@`，`@` 不能在首尾（`invalid`）→ name 去空白后不能为空、`ttl_hours > 0`（`invalid`）→ 调用 `v2.fde.store.load_engagement`，抛 `ValueError` 时报 `engagement_missing`（含 `../e1` 这类非法 id）。持锁期间，同一 engagement+email 下未用且未撤销的旧邀请先标 `revoked_at`，并写 `invite_reissued`（`detail.replaced_by` 指向新邀请），然后保存新邀请并写 `invite_issued`。
- **redeem_invite**：空令牌或哈希查不到时报 `not_found`；之后依次判定 `revoked` → `used` → `expired`。先把 `used_at` 落盘，再建会话（中途失败也不会被二次兑换，fail-closed）；`absolute = now+8h`，`idle = now+30m`；写审计 `invite_redeemed`、`session_created`，带 IP/UA。
- **authenticate_session**：依次判定 `not_found` → `revoked`（会话本身已撤销，或所属邀请已撤销，后者是纵深防御）→ `expired`（absolute 或 idle 任一到期）。无效时直接抛错，不写文件。有效且 `touch=True` 时，更新 `last_seen_at=now`、`idle=min(now+30m, absolute)` 并落盘；`touch=False` 时不写盘。
- **verify_csrf**：`hmac.compare_digest(sha256(raw), csrf_token_hash)`；空值或非字符串直接返回 False。
- **revoke_invite**：invite 不存在或 id 非法时报 `InviteError(not_found)`。首次撤销会标 `revoked_at` 并写 `invite_revoked`；重复撤销时 `revoked_at` 不变，也不重复写审计。之后都会把该邀请名下仍未撤销的会话逐个撤销，每个写一条 `session_revoked`。
- **审计**：一行一条 JSON，字段为 `ts/action/engagement_id/actor_email/actor_role/object_type/object_id/version/result/ip/user_agent/detail`；`ip/user_agent` 截断到 128 字符。`detail` 递归脱敏：键名含 `token`（不区分大小写）且不以 `hash` 结尾的值替换成 `[redacted]`。`read_audit` 跳过坏行、空行和非对象行，文件不存在时返回 `[]`。
- 没有新增第三方依赖；`v2/fde/**` 只读调用，没有修改。

## 3. 我亲跑过的自测（真实输出）

### 3.1 判据 1：认证内核单测
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_auth.py -q
...............................                                          [100%]
31 passed in 1.27s
```
（完整输出，未截断）

### 3.2 判据 2：回归 FDE/控制台
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_models.py tests/unit/test_fde_api.py tests/unit/test_console_server.py -q
........................................................................ [ 48%]
........................................................................ [ 97%]
....                                                                     [100%]
148 passed in 100.85s (0:01:40)
```
（完整输出，未截断；退出码 0）

### 3.3 阴性对照 A：令牌改为明文存储，测试应变红
只在 `python -c` 进程内存里把 `hash_token` 替换成恒等函数，不改任何文件。加 `--tb=no` 是为了不让断言回显打印 raw token：
```
$ .venv/Scripts/python.exe -c "import sys; sys.path.insert(0,'.'); import v2.portal.auth as a; a.hash_token=lambda raw: str(raw); import pytest; sys.exit(pytest.main(['tests/unit/test_portal_auth.py','-q','-p','no:cacheprovider','--tb=no']))"
F..F.......F..................F                                          [100%]
=========================== short test summary info ===========================
FAILED tests/unit/test_portal_auth.py::test_hash_token_is_sha256_hex - Assert...
FAILED tests/unit/test_portal_auth.py::test_issue_invite_normalizes_and_stores_only_hash
FAILED tests/unit/test_portal_auth.py::test_redeem_creates_session_with_8h_and_30m_limits
FAILED tests/unit/test_portal_auth.py::test_full_flow_audit_never_contains_raw_tokens
4 failed, 27 passed in 1.62s
```
（完整输出，Exit code 1）

### 3.4 阴性对照 B：绝对期限改为 9h，测试应变红
```
$ .venv/Scripts/python.exe -c "import sys; sys.path.insert(0,'.'); from datetime import timedelta; import v2.portal.auth as a; a.SESSION_ABSOLUTE_DELTA=timedelta(hours=9); import pytest; sys.exit(pytest.main(['tests/unit/test_portal_auth.py','-q','-p','no:cacheprovider','--tb=no']))"
...........F.....F.F...........                                          [100%]
=========================== short test summary info ===========================
FAILED tests/unit/test_portal_auth.py::test_redeem_creates_session_with_8h_and_30m_limits
FAILED tests/unit/test_portal_auth.py::test_touch_extends_idle_but_never_past_absolute
FAILED tests/unit/test_portal_auth.py::test_absolute_expiry_even_if_idle_window_open
3 failed, 28 passed in 0.86s
```
（完整输出，Exit code 1）两组对照的替换只在各自的 `python -c` 进程内生效，进程退出后就没了，不需要恢复；正常状态下的绿色结果见 §3.1。

### 3.5 判据 5：边界（写本回执之前实跑）
```
$ git status --porcelain -uall && git diff --name-only && git check-ignore -v v2/portal/__pycache__/auth.cpython-314.pyc
?? .handoff/inbox/TASK-062.md
?? .handoff/outbox/RESULT-062.md
?? docs/decisions/2026-12-15-client-portal-decisions.md
?? tests/unit/test_portal_auth.py
?? v2/portal/__init__.py
?? v2/portal/auth.py
?? v2/portal/models.py
?? v2/portal/store.py
.gitignore:43:__pycache__/	v2/portal/__pycache__/auth.cpython-314.pyc
```
`git diff --name-only` 输出为空，说明没有改动任何已跟踪文件。

## 4. 逐条对照验收判据
| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | 认证内核单测全绿 | ✅ 31 passed | §3.1 |
| 2 | 回归 FDE/控制台 | ✅ 148 passed | §3.2 |
| 3 | 令牌不入库 | ✅ `test_issue_invite_normalizes_and_stores_only_hash`、`test_redeem_creates_session_with_8h_and_30m_limits`、`test_full_flow_audit_never_contains_raw_tokens` 对 data_dir 下所有文件做字节扫描，断言三种 raw token 都没有命中（断言只比较路径列表，不回显令牌）；`test_audit_append_only_...` 验证 detail 脱敏；对照 A 能让它变红 | §3.1、§3.3 |
| 4 | 一次性/过期/撤销 | ✅ 二次兑换报 `used`；邀请到期前 1 秒可兑换、到期那一刻报 `expired`；撤销 invite 后会话报 `revoked`；idle 到期报 `expired` 且文件字节不变；absolute 到期（即使 idle 窗口未关）报 `expired`；每 25 分钟 touch 一次一直到 absolute，idle 被封顶在 absolute；`touch=False` 文件字节不变；对照 B 能让它变红 | §3.1、§3.4 |
| 5 | 边界 | ✅ 只有 Boundary 内的新增路径（外加大脑侧的两个未跟踪文件，均未动）；`git diff` 为空；pyc 已申报且被忽略 | §3.5 |

## 5. 遗留 / 不确定 / 需要拍板
- **需要拍板（小）**：契约没有要求 `name` 非空，本实现把空 name 视为 `invalid`（依据 D-052「绑定姓名」）。如果不需要这条，删掉 `auth.py` 里对应的那条校验即可。
- **需要拍板（小）**：审计里 `invite_issued/invite_reissued` 的 `actor_role` 固定写成 `"fde"`，因为签发人是 FDE，契约没有规定。
- 按哈希查找是全量扫描（`O(n)`），v0.1 体量够用；规模变大后可以加哈希索引。
- 锁只在**进程内**生效（RLock）；多进程部署需要文件锁，契约只要求 RLock。
- 兑换时先落 `used_at` 再建会话：如果建会话那一步磁盘写失败，这张邀请就作废了，需要 FDE 重发（选择 fail-closed）。

## 6. 建议下一步
- HTTP 路由单接入时：会话 Cookie 按 D-054 设 `HttpOnly; Secure; SameSite=Lax`，写操作统一走 `verify_csrf`；鉴权失败用 `append_audit(result="denied")` 留痕。
- 邀请或会话过期被拒时，可以补一条 `invite_expired` / `session_expired` 审计（D-065 列了“过期”），本单的内核没有写这两类，建议放到路由层。

## 7. 下次接着做什么
- 做到哪了：`v2/portal/` 认证内核和 `tests/unit/test_portal_auth.py` 已重写完，判据 1–5 均已亲跑通过；回执就是本文件。
- 下一步第一件事：等大脑验收 TASK-062（`git diff --name-only` / `git status --porcelain -uall` 核对边界）。
- 要绕开的坑：pytest 断言失败时的回显可能打印 raw token，跑对照请带 `--tb=no`，回执只贴 summary；命令一律用 `.venv/Scripts/python.exe`（不带 `./`）。
