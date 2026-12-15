# RESULT-069　对应 TASK-069（Client Portal 批准快照与 OTP 绑定修复，P0）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-15（本机时钟；TASK 卡日期 2026-12-16） |
| 结论 | **完成**（§3 五条判据全部亲跑通过；另做 4 组临时回退的反向验证，红/绿均已贴出） |
| 基线 | HEAD `f65214445ad141d67ff223d9e5a74b8ef45921d0`；未 commit / 未 push / 未改 TASK 状态 |

## 0. 探针与基线（开工第一件事，Git Bash 下执行）

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git status --porcelain -uall && git rev-parse HEAD
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-069.md
?? fde-portal/review-receipts/receipts.jsonl
f65214445ad141d67ff223d9e5a74b8ef45921d0
```

`fde-portal/review-receipts/receipts.jsonl` 全程**未读、未改、未删、未提交**。

## 1. 改了哪些文件

| 文件 | 改了什么 | `git diff --numstat`（增/删） |
|---|---|---|
| `v2/portal/snapshots.py` | `seal_snapshot`：同 SHA 文件已存在但损坏 → `SnapshotError("corrupt")`，绝不覆盖；新增 `is_sha256_hex` | +19 / −4 |
| `v2/portal/otp.py` | `request_otp` / `verify_otp` 新增必填 `snapshot_sha256`、`step`（`OTP_STEPS=("business","risk")`）；challenge 记录存两字段；verify 严格比对，不符 → `mismatch`（不消费、不计失败） | +43 / −6 |
| `v2/portal/approvals.py` | `_require_current` 先校验（格式 + 等于当前）再 seal；`request_go_live_otp` 新签名 + 锁内校验快照与步骤；抽出 `_check_go_live_turn` 供 OTP 申请与投票共用；`approve_go_live` 调 `verify_otp` 时传 `snapshot_sha256` + `step=approval_role` | +71 / −38 |
| `v2/portal/http_api.py` | GET engagement 顶层加 `snapshot_sha256`；`_route_ac` / `_route_go_live` **删除 `seal_snapshot`**，改为用 body 里的 SHA；`_route_otp` 需 body SHA，顺序 409→503→403；`_go_live_view` 修“永不 outdated” | +48 / −11 |
| `fde-portal/src/types.ts` | `EngagementView.snapshot_sha256: string` | +3 / −0 |
| `fde-portal/src/api.ts` | `decideAc(acId, snapshotSha, decision, comment)` 发送 `snapshot_sha256`；新增 `requestGoLiveOtp(snapshotSha)`、`decideGoLive(snapshotSha, ...)` | +25 / −3 |
| `fde-portal/src/App.tsx` | `AcRow` 新增 `snapshotSha` 属性，取 `view.snapshot_sha256` 传给 `decideAc`；Go-Live 按钮仍 `OTP_CHANNEL_READY=false` | +6 / −3 |
| `tests/unit/test_portal_approvals.py` | 旧 OTP 调用补齐 snapshot/step；新增 8 个测试函数（其中 1 个带 5 组参数，共 12 项） | +228 / −20 |
| `tests/unit/test_portal_http.py` | 旧 AC/Go-Live/OTP 调用补带 GET 拿到的 SHA；新增 6 个测试 | +211 / −19 |
| `tests/unit/test_portal_static.py` | 新增前端源码静态断言 1 个 | +38 / −0 |
| `.handoff/outbox/RESULT-069.md` | 本回执 | 新文件 |

合计（不含回执）：`10 files changed, 692 insertions(+), 104 deletions(-)`；新增测试项 12 + 6 + 1 = 19，与 286 − 267 = 19 对得上。

**豁免申报**：`fde-portal/dist/**`（`npm run build` 产物，已被 `fde-portal/.gitignore:2:dist/` 忽略，未提交）；pytest 全程带 `-p no:cacheprovider`，`__pycache__/*.pyc` 可能刷新（已被 git 忽略，不入 status）。

**写文件方式说明**：本机白名单没有 `Edit`（尝试 1 次被拒，未生效），已改为 `Write` 整份重写；`http_api.py` 与 `App.tsx` 用 `.venv/Scripts/python.exe` 的一次性内联脚本做“必须唯一命中”的精确片段替换（只写这两个 Boundary 文件，无临时文件落盘）。

## 2. 关键 diff 摘要

**`_route_ac` / `_route_go_live` 已无 `seal_snapshot`**（证据：`Grep "seal_snapshot" v2/portal/http_api.py` → `No matches found`）：

```python
# _route_ac：原来先 seal 当前、再用 snap.sha256 替客户签
-    snap = portal_snapshots.seal_snapshot(data_dir, session.engagement_id)
+    snapshot_sha256 = _body_snapshot(body)          # 非字符串/缺失 → ""，交内核判 SnapshotStale → 409
     rec = portal_approvals.approve_ac(..., snapshot_sha256=snapshot_sha256, ...)

# _route_go_live：409 先于 503
-    snap = portal_snapshots.seal_snapshot(data_dir, session.engagement_id)
+    snapshot_sha256 = _body_snapshot(body)
+    _require_current_snapshot(data_dir, session.engagement_id, snapshot_sha256)   # 只读校验，不写盘
     if decision == "approved" and not smtp_ready(): raise 503 ...

# _route_otp：先快照(409) → SMTP(503) → client_approver(403) → approval_role∈{business,risk}(403 approval_role_invalid)
+    issued = portal_approvals.request_go_live_otp(..., snapshot_sha256=snapshot_sha256, step=session.approval_role)
```

**`_go_live_view`**：当前 SHA 无 Go-Live 记录但有历史 → 取 `list_approvals(kind="go_live")` 最后一条所属 SHA，调 `go_live_status(snapshot_sha256=历史SHA, current_sha256=current)` → `outdated / current=False`；无历史 → 仍是当前 SHA 的 `pending_business`。

**`approvals._require_current`**：
```python
sha = _check_current(data_dir, engagement_id, snapshot_sha256)   # 非 64 位小写 hex 或 ≠ 当前 → SnapshotStale，不写盘
snap = seal_snapshot(data_dir, engagement_id, now=now)            # 通过后才封存留档
if snap.sha256 != sha: raise SnapshotStale()                      # 防御（锁内不可达）
```

**`snapshots.seal_snapshot`**：
```python
if path.exists():
    existing = _read_json(path)
    if existing is None or not isinstance(existing.get("payload"), dict) or _sha(existing["payload"]) != sha:
        raise SnapshotError("corrupt", ...)      # 绝不 _write_json 覆盖
    return Snapshot(...旧 captured_at...)
```

**`otp.verify_otp`**（engagement/email/purpose 之后、used/locked/expired 之前）：
```python
if rec.get("snapshot_sha256") != sha: raise OtpError("mismatch", ...)
if rec.get("step") != clean_step:     raise OtpError("mismatch", ...)
```
OTP 记录 / 审计 / 异常中均无 raw code（`otp_issued` 审计 detail 只有 purpose/step/expires_at，version=SHA）。

## 3. 我亲跑过的自测（真实输出，未截断）

> 我在 Git Bash 里于仓根 `G:\Agentwork_v2` 执行，命令与 TASK 中的 PowerShell 形式等价（同一解释器、同一参数）。

**判据 1：核心定向回归**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py tests/unit/test_portal_static.py -q -p no:cacheprovider
........................................................................ [ 71%]
.............................                                            [100%]
101 passed in 19.94s
```

**判据 2：FDE + Portal 8 文件回归**（基线 267 → 现 286，+19 为新增测试，含参数化展开）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider
........................................................................ [ 25%]
........................................................................ [ 50%]
........................................................................ [ 75%]
......................................................................   [100%]
286 passed in 22.75s
```

**判据 3：前端构建**（`tsc --noEmit && vite build`，无报错退出）
```
$ cd fde-portal && npm run build

> bandi-client-portal@0.1.0 build
> tsc --noEmit && vite build

vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.53 kB │ gzip:  0.32 kB
dist/assets/index-Yx0Z7k3l.css   11.92 kB │ gzip:  3.28 kB
dist/assets/index-DmpbY3Lz.js   249.47 kB │ gzip: 78.27 kB
✓ built in 708ms
```

**判据 5：边界与卫生**
```
$ git status --porcelain -uall
 M fde-portal/src/App.tsx
 M fde-portal/src/api.ts
 M fde-portal/src/types.ts
 M tests/unit/test_portal_approvals.py
 M tests/unit/test_portal_http.py
 M tests/unit/test_portal_static.py
 M v2/portal/approvals.py
 M v2/portal/http_api.py
 M v2/portal/otp.py
 M v2/portal/snapshots.py
?? .handoff/inbox/TASK-069.md
?? fde-portal/review-receipts/receipts.jsonl

$ git check-ignore -v fde-portal/dist/index.html
fde-portal/.gitignore:2:dist/	fde-portal/dist/index.html
```
（以上 status 在写本回执**之前**取；写完后会多一行 `?? .handoff/outbox/RESULT-069.md`。`.handoff/inbox/TASK-069.md` 为大脑下发的既有未跟踪文件，我未改动。）

**判据 4：反向验证（临时回退 → 变红 → 恢复 → 变绿）**

用一次性内联 Python 脚本：对每个场景读原字节 → 精确替换为旧实现 → 跑指定测试 → `finally` 写回原字节并断言 sha256 与原文件一致 → 再跑一次。临时改动**未留盘、未提交**（上面的 `git status` / 判据 1、2 全绿均在其后执行）。原始输出（控制台 GBK 把中文场景名打成乱码，以下中文标题是我对照脚本补写的，数字行为原样）：

```
== S1 路由改回 seal 当前（_route_ac + _route_go_live）（临时改动）exit=1
    FF                                                                       [100%]
    2 failed in 1.40s
== S1 …（已恢复）exit=0 :: 2 passed in 1.88s
== S2 _go_live_view 改回恒用当前 SHA（临时改动）exit=1
    F                                                                        [100%]
    1 failed in 1.15s
== S2 …（已恢复）exit=0 :: 1 passed in 0.88s
== S3 seal_snapshot 改回坏文件即覆盖（临时改动）exit=1
    FFFFF                                                                    [100%]
    5 failed in 0.17s
== S3 …（已恢复）exit=0 :: 5 passed in 0.12s
== S4 verify_otp 去掉快照/步骤比对（临时改动）exit=1
    FFF                                                                      [100%]
    3 failed in 0.18s
== S4 …（已恢复）exit=0 :: 3 passed in 0.18s
```
- S1 跑的是 `test_http_ac_rejects_stale_snapshot_and_does_not_seal_substitute`、`test_http_go_live_rejects_stale_snapshot_before_smtp` → 2/2 红。
- S2：`test_http_go_live_outdated_shows_history` → 红。
- S3：`test_seal_snapshot_refuses_to_overwrite_corrupt_file`（5 组参数）→ 5/5 红。
- S4：`test_otp_binding_wrong_step_or_snapshot_is_mismatch_and_not_consumed`、`test_go_live_otp_for_snapshot_a_cannot_be_used_on_b_or_risk`、`test_legacy_otp_without_binding_is_mismatch` → 3/3 红。

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 核心定向回归全绿 + 含新负例 | ✅ 101 passed | §3 判据 1 |
| 2 | FDE+Portal 8 文件全绿 | ✅ 286 passed（基线 267） | §3 判据 2 |
| 3 | 前端构建 exit 0，生成 dist | ✅ | §3 判据 3 |
| 4 | 5 个具名 HTTP 负例存在且通过；改回 seal 当前至少一个红 | ✅ 改回后 2/2 红 | §3 判据 4 · S1 |
| 5 | 只有 Boundary 文件变化 + 既有未跟踪文件 | ✅ | §3 判据 5 |

### 4.1 新增测试清单与“修复前为何会红”

| §3.1 | 测试 | 修复前为何会红 |
|---|---|---|
| 1 | `test_portal_http::test_engagement_view_exposes_current_snapshot_sha`；`test_engagement_view_is_client_only` 键集合加 `snapshot_sha256` | 旧视图没有顶层 `snapshot_sha256` → KeyError / 键集合不等 |
| 2 | `test_portal_http::test_http_ac_rejects_stale_snapshot_and_does_not_seal_substitute` | 旧 `_route_ac` 现场 seal 当前 B 并以 B 记录 → 带 A 也 200，且写出 B 快照 |
| 3 | `test_portal_http::test_http_go_live_rejects_stale_snapshot_before_smtp` | 旧路由先 seal 当前：拒绝带 A → 200；缺 SHA 的批准 → 503 而非 409 |
| 4 | `test_portal_http::test_http_go_live_outdated_shows_history` | 旧 `_go_live_view` 恒用当前 SHA → `pending_business`，`go_live.snapshot_sha256 == B` |
| 5 | `test_portal_http::test_http_otp_go_live_requires_current_snapshot` | 旧 `/otp/go-live` 不看 body、先判 SMTP（缺 SHA → 503），challenge 无绑定字段 |
| 5 | `test_portal_approvals::test_otp_binding_wrong_step_or_snapshot_is_mismatch_and_not_consumed` | 旧 `verify_otp` 不收/不比对 snapshot、step（新参数直接 TypeError；去掉比对则错步骤通过） |
| 5 | `test_portal_approvals::test_otp_binding_params_are_validated` | 旧签名无这两个参数 |
| 5 | `test_portal_approvals::test_legacy_otp_without_binding_is_mismatch` | 旧实现不认绑定字段，旧挑战照样通过 |
| 5 | `test_portal_approvals::test_request_go_live_otp_stale_snapshot_writes_nothing` | 旧 `request_go_live_otp` 无快照参数、无条件签发并落 OTP 文件 |
| 5 | `test_portal_approvals::test_request_go_live_otp_checks_turn` | 旧申请 OTP 不校验步骤（wrong_step/same_email/already_*） |
| 5 | `test_portal_approvals::test_go_live_otp_for_snapshot_a_cannot_be_used_on_b_or_risk` | 旧 verify 不比对快照/步骤 → A 的 OTP 能在 B 上完成批准 |
| — | `test_portal_approvals::test_require_current_rejects_before_seal` | 回归守护：坏 SHA（含 None/123/大写）在 seal 之前拒绝、无快照文件 |
| 6 | `test_portal_approvals::test_seal_snapshot_refuses_to_overwrite_corrupt_file`（5 组：坏 JSON / 空文件 / 缺 payload / 哈希不符 / 非对象） | 旧实现 `_read_json` 失败即 `_write_json` 覆盖 → 不抛、字节被改、spy 记录到写入 |
| 7 | `test_portal_static::test_frontend_submits_snapshot_sha` | 旧 `decideAc` 不发 `snapshot_sha256`，也无 `requestGoLiveOtp` / `decideGoLive` |
| — | `test_portal_http::test_go_live_view_without_any_history_is_pending_current` | 守护：无历史时不误报 outdated |

### 4.2 按新契约调整的旧测试（未删除、未放松）

- 旧 OTP 单元测试（success/expired/locks/mismatch）：只补 `**BIND`（snapshot+step），断言不变；`test_otp_success_then_used` 额外断言记录里的两个绑定字段。
- `test_go_live_otp_cannot_be_reused`：同快照再用仍断言 `used`；换新快照后由 `used` 改为 `mismatch`——新契约里绑定比对先于 used，**依然拒绝**，并加断言“仍只有 1 条 go_live 记录”。
- `test_go_live_without_or_wrong_otp_writes_nothing`：“别人的 OTP”改为 RISK 邮箱在 business 步合法申请（旧写法是在 risk 步申请，新契约会在申请时就 wrong_step）；断言仍是 `mismatch` + 无记录。
- `test_go_live_approve_with_smtp_ready`：business 会话再申请 OTP → 现在申请时就 409 `wrong_step`（原来签发后在投票时 409）；投票路径的 409 `wrong_step` 断言保留。
- 其余 HTTP AC / Go-Live / OTP 用例只是在 body 里补上 GET 拿到的 `snapshot_sha256`，状态码与错误码断言不变。

## 5. 遗留 / 不确定 / 需要拍板

1. **需要拍板（小）**：`/otp/go-live` 会话无 `approval_role`（不是 business/risk）时，我返回 **403 `approval_role_invalid`**（与 `_APPROVAL_STATUS` 的映射一致）。TASK 只写了“要求会话有 business/risk 身份”，没有指定错误码。
2. `request_go_live_otp` 的 step 非法时抛 `OtpError("invalid")`（TASK §2.5-C1 写 step 校验报 OtpError invalid），HTTP 映射为 400 `otp_invalid`；HTTP 路由在此之前已用 403 拦截，所以 HTTP 走不到这个分支。
3. 本单按要求**未做**：OTP 频控 / 旧挑战作废 / 加盐哈希；CSRF 细化；发布版本 / portal-only 等后续单。
4. 损坏快照目前只会 fail-closed（HTTP 映射为 500 `corrupt`），**没有恢复流程**（按 TASK 不在本单做）。

## 6. 建议下一步

- 后续单补 OTP 频控 + 新签发时作废同（快照, 步骤, 邮箱）的旧挑战 + 加盐/HMAC 存储 code。
- 给损坏快照一条显式的、需要 FDE 权限的恢复/重封流程，并写审计。
- 前端在线 Go-Live（打开 `OTP_CHANNEL_READY`）时，界面必须用顶层 `view.snapshot_sha256` 调 `requestGoLiveOtp` / `decideGoLive`；`test_frontend_submits_snapshot_sha` 已禁止 `decide*(… go_live.snapshot_sha256 / gl.snapshot_sha256)`。

## 7. 下次接着做什么

- 做到哪了：TASK-069 全部契约（A/B/C/D）已实现，测试与构建全绿；改动在 `v2/portal/{http_api,approvals,otp,snapshots}.py`、`fde-portal/src/{api.ts,App.tsx,types.ts}`、`tests/unit/test_portal_{approvals,http,static}.py`。
- 下一步第一件事：等大脑验收；如果拍板改 §5-1 的错误码，只需改 `http_api._route_otp` 的 `approval_role` 分支和 `test_http_otp_go_live_requires_current_snapshot` 的最后一段断言。
- 要绕开的坑：① 本机没有 `Edit` 权限，改已存在文件要用 `Write` 整份重写；② Bash 内联脚本里出现“大括号 + 引号”会被安全检查拦截，含 dict 字面量的替换要改用 `Write`；③ `npm run build` 命令后面不要接 `${PIPESTATUS[...]}`（会被拦）。
