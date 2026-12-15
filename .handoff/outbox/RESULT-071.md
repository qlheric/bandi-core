# RESULT-071　对应 TASK-071（客户发布版本与字段白名单）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-15（任务卡日期 2026-12-16） |
| 结论 | 完成（§3 判据 1–3 全绿；判据 4 只有 Boundary 文件 + 新测试 + 原有未跟踪文件；§D15 a–e 都有会变红的测试，已做反向验证和定点变异验证） |

## 0. 探针 / 基线（开工第一件事）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall
?? .handoff/inbox/TASK-071.md
?? fde-portal/review-receipts/receipts.jsonl
$ git log --oneline -1
2e2d60b docs(handoff): 验收 TASK-070
```
> 用的是 Git Bash 的等价命令（cwd 已是仓根）。`fde-portal/review-receipts/receipts.jsonl` 没读、没改。

## 1. 改了哪些文件

| 文件 | 改了什么 | 行数（git diff --numstat） |
|---|---|---|
| `v2/portal/snapshots.py` | 新增显式发布 `publish_release`、发布指针 `current-release.json`、`published_snapshot`、安全壳 `unpublished_payload`、`ac_ids_of`、`release_pointer_path`；`build_snapshot_payload` 改成严格白名单投影；`current_snapshot_sha` / `latest_ac_ids` 改为只读已发布版本；`seal_snapshot` 改为委托 `publish_release` | +294 / −71 |
| `v2/portal/approvals.py` | `_check_current` / `_require_current` 只认已发布版本，并**删除批准链路里的 `seal_snapshot`**；`approve_ac` 先校验版本、再校验 ac_id（ac_id 取自该已发布 payload） | +28 / −23 |
| `v2/portal/http_api.py` | `engagement_view` 只用 `published_snapshot`，未发布时返回安全壳、顶层 `snapshot_sha256=""`；`_go_live_view` 在无发布且无历史时返回 `state="unpublished"` 空态 | +19 / −6 |
| `v2/console/server.py` | 新增 `POST /api/fde/engagements/{id}/portal/publish`，放在 token 闸之后，handler 是 `_serve_fde_portal_publish`，会写内部写流水 | +46 |
| `tests/unit/test_portal_releases.py`（新增） | 覆盖 §D15 a–e，另加指针语义和损坏后 fail-closed，共 18 个用例（含参数化） | 新文件 |
| `tests/unit/test_portal_approvals.py` | 按新语义修正：过期场景改为“发布 A → 改 → 发布 B”，拒绝时断言快照目录和指针逐字节不变；白名单键集合断言变严；新增 3 个守护测试 | +96 / −11 |
| `tests/unit/test_portal_http.py` | 夹具种完数据后显式 `_publish`；所有“内容变化后旧 SHA 应 stale”的用例都在改动后显式再发布；“GET 不写快照”“批准不封存”改为断言快照目录不变（**没有放宽**） | +29 / −10 |
| `tests/unit/test_portal_only.py` | `INTERNAL_WRITES` 加一条发布路由，portal-only 下带真 token 也必须 404、不写盘（只增不减） | +1 |

**豁免申报**：跑 pytest 产生了 `__pycache__/`、`*.pyc`（已被 gitignore，`git status` 里看不到）。另外在**仓库外**系统临时目录写了 4 个一次性脚本：`%TEMP%\t071_patch_approvals.py`、`%TEMP%\t071_patch_http.py`（测试文件的逐处唯一命中替换；内联写法太长被 shell 解析器拒绝，所以改成落文件），以及 `%TEMP%\t071_red.py`、`%TEMP%\t071_mut.py`（反向验证/变异验证，都在临时副本里跑，跑完自删，**不碰工作区**）。仓内没有残留临时文件。

## 2. 关键 diff 摘要

### 2.1 发布指针格式（`<engagement>/portal/current-release.json`）
```json
{"snapshot_sha256": "<64hex>", "published_at": "<UTC ISO>", "published_by": "<str ≤200>"}
```
- 指针不进快照 payload，也不参与 hash。
- 同一个 sha 重复发布时复用原 `captured_at`，指针**不刷新**；sha 变了才原子写新指针。
- 同 sha 的快照文件已损坏 → `SnapshotError("corrupt")`，**快照和指针都不写**（沿用 TASK-069 的“不覆盖”保证）。
- engagement 不存在 → `engagement_missing`，不写任何文件。
- `published_snapshot`：没有指针返回 `None`。指针坏、快照缺失、哈希不符都抛 `corrupt`，**不回退 live 数据**。engagement 路径一律走 `fde_store.engagement_dir` 校验，非法 id 抛 `engagement_missing`。

### 2.2 白名单键集合（`snapshots.py` 常量；投影函数逐键构造，不拷 raw dict）
```python
ENGAGEMENT_FIELDS = ("tenant_id","engagement_id","customer","title","stage","data_level")
ARD_FIELDS      = ("engagement_id","version","problem","scope","non_goals","acceptance","status")  # 无 assumptions/created_at
AC_FIELDS       = ("ac_id","statement","verification")                                            # 无 owner
EVIDENCE_FIELDS = ("evidence_id","ac_ids","kind","ref","sha256")   # sha256 缺省 ""；ac_ids 统一 list
PACKET_FIELDS   = ("status","evidence_ids")                         # 仅 ready/signed；无 signoffs/备注
```
- ARD 用 `_latest_locked_ard`：按版本号降序遍历，**只取 `status == "locked"`**，draft / superseded / 未知状态一律跳过。
- packet 用 `_packet_view`：状态不属于 `("ready","signed")` 就返回 `None`；`evidence_ids` 只留客户可见证据，保持原序并去重。

### 2.3 批准不再发布（approvals.py）
```diff
-def _require_current(data_dir, engagement_id, snapshot_sha256, now) -> None:
-    sha = _check_current(data_dir, engagement_id, snapshot_sha256)
-    snap = seal_snapshot(data_dir, engagement_id, now=now)
+def _require_current(data_dir, engagement_id, snapshot_sha256) -> Snapshot:
+    """批准前置：只校验客户提交的是当前已发布版本。**不发布、不封存、不改指针**（TASK-071）。"""
+    return _check_current(data_dir, engagement_id, snapshot_sha256)
 ...
-        if ac_id not in latest_ac_ids(data_dir, engagement_id):
-            raise ApprovalError("ac_not_found", ...)
-        _require_current(data_dir, engagement_id, snapshot_sha256, ts)
+        snap = _require_current(data_dir, engagement_id, snapshot_sha256)   # 先版本
+        if ac_id not in ac_ids_of(snap.payload):                            # 再 ac_id
+            raise ApprovalError("ac_not_found", ...)
```
`_check_current`：先要求 SHA 是 64hex，再调 `published_snapshot`。结果为 None 或不相等 → `SnapshotStale`；损坏 → 抛 `corrupt`。
证据：`grep -n "seal_snapshot\|publish_release" v2/portal/approvals.py v2/portal/http_api.py` 只命中 approvals.py 第 5、22 行的 docstring，没有调用点。

### 2.4 客户视图（http_api.py）
```diff
-        payload = portal_snapshots.build_snapshot_payload(data_dir, engagement_id)
-    current_sha = portal_snapshots.current_snapshot_sha(data_dir, engagement_id)
+        shell = portal_snapshots.unpublished_payload(data_dir, engagement_id)      # 404 语义保留
+    snap = portal_snapshots.published_snapshot(data_dir, engagement_id)           # corrupt → 500 corrupt
+    payload = snap.payload if snap is not None else shell
+    current_sha = snap.sha256 if snap is not None else ""
```

### 2.5 内部发布入口（server.py，位于 `_check_write_token` 之后）
```python
if (len(parts) == 6 and parts[1:3] == ["fde", "engagements"]
        and parts[4:] == ["portal", "publish"] and method == "POST"):
    self._serve_fde_portal_publish(urllib.parse.unquote(parts[3]), body)
```
- 成功返回 200 `{"ok": true, "snapshot_sha256", "captured_at"}`，不回内部路径，也不回发布内容。
- `engagement_missing` 或非法 id → 404 `not_found`；快照损坏 → 409 `snapshot_corrupt`；其它 SnapshotError → 500 `publish_<code>`；OSError → 500 `io_error`。
- `published_by` 只接受字符串，strip 后截断 200 字符，缺省 `"fde"`。
- 写流水记 `fde.portal.publish`，只含 engagement_id / sha，不含 token。
- portal-only 模式下，在 token 闸之前就已 404（TASK-070 原有分流）。

## 3. 我亲跑过的自测（真实输出）

> 任务卡里的 PowerShell 形式（`powershell -NoProfile -Command "Set-Location ...; & '.\.venv\Scripts\python.exe' ..."`）在本机被权限闸拦成 “requires approval”，所以改用白名单形式 `.venv/Scripts/python.exe -m pytest`，参数逐字相同，cwd = `G:\Agentwork_v2`。输出未截断。

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_releases.py -q -p no:cacheprovider
..................                                                       [100%]
18 passed in 6.09s
```
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_only.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider
........................................................................ [ 22%]
........................................................................ [ 44%]
........................................................................ [ 66%]
........................................................................ [ 88%]
.....................................                                    [100%]
325 passed in 44.74s
```
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_console_server.py tests/unit/test_console_auth.py -q -p no:cacheprovider
........................................................................ [ 43%]
........................................................................ [ 87%]
.....................                                                    [100%]
165 passed in 99.16s (0:01:39)
```
```
$ git status --porcelain -uall
 M tests/unit/test_portal_approvals.py
 M tests/unit/test_portal_http.py
 M tests/unit/test_portal_only.py
 M v2/console/server.py
 M v2/portal/approvals.py
 M v2/portal/http_api.py
 M v2/portal/snapshots.py
?? .handoff/inbox/TASK-071.md
?? fde-portal/review-receipts/receipts.jsonl
?? tests/unit/test_portal_releases.py
```
> 写回执之前跑的，所以回执文件 `.handoff/outbox/RESULT-071.md` 还没出现在上面；它在 Boundary 内。`TASK-071.md` 和 `receipts.jsonl` 都是开工前就有的未跟踪文件。

改测试前，先拿新源码跑了一遍旧测试，用来定位哪些用例需要按新语义适配：`12 failed, 110 passed`。全部是“没显式发布 / 改了内容但没再发布”这一类，属于卡上 §D14 预期的语义变化，已逐个改为显式发布，没有删用例也没有放宽断言。

### 3.1 反向验证：在临时副本里把 4 个源码文件回退到基线 `2e2d60b`，跑新测试 → 全红（工作区不动）
```
$ .venv/Scripts/python.exe C:/Users/38628/AppData/Local/Temp/t071_red.py tests/unit/test_portal_releases.py "tests/unit/test_portal_approvals.py::test_unpublished_engagement_rejects_every_approval" "tests/unit/test_portal_approvals.py::test_approve_ac_checks_snapshot_before_ac_id" "tests/unit/test_portal_approvals.py::test_approvals_never_publish_or_touch_pointer" "tests/unit/test_portal_approvals.py::test_snapshot_payload_visibility_filters"
（首行为 GBK 乱码的中文提示：临时副本路径 / 已回退到 2e2d60b）
FFFFFFFFFFFFFFFFFFFFFF                                                   [100%]
=========================== short test summary info ===========================
FAILED tests/unit/test_portal_releases.py::test_a_unpublished_view_is_safe_shell_and_leaks_nothing
FAILED tests/unit/test_portal_releases.py::test_b_publish_payload_is_exact_whitelist
FAILED tests/unit/test_portal_releases.py::test_b_packet_only_ready_or_signed[draft-None]
FAILED tests/unit/test_portal_releases.py::test_b_packet_only_ready_or_signed[weird-None]
FAILED tests/unit/test_portal_releases.py::test_b_packet_only_ready_or_signed[ready-ready]
FAILED tests/unit/test_portal_releases.py::test_b_packet_only_ready_or_signed[signed-signed]
FAILED tests/unit/test_portal_releases.py::test_c_draft_ard_never_enters_release
FAILED tests/unit/test_portal_releases.py::test_c_only_draft_ard_publishes_empty_ard
FAILED tests/unit/test_portal_releases.py::test_d_explicit_publish_semantics_end_to_end
FAILED tests/unit/test_portal_releases.py::test_e_internal_publish_endpoint_requires_internal_token
FAILED tests/unit/test_portal_releases.py::test_e_publish_endpoint_is_404_on_portal_only
FAILED tests/unit/test_portal_releases.py::test_e_publish_endpoint_corrupt_snapshot_is_409
FAILED tests/unit/test_portal_releases.py::test_publish_pointer_same_sha_keeps_metadata
FAILED tests/unit/test_portal_releases.py::test_publish_missing_engagement_writes_nothing
FAILED tests/unit/test_portal_releases.py::test_published_snapshot_corruption_fails_closed[pointer_json]
FAILED tests/unit/test_portal_releases.py::test_published_snapshot_corruption_fails_closed[pointer_sha]
FAILED tests/unit/test_portal_releases.py::test_published_snapshot_corruption_fails_closed[snapshot_missing]
FAILED tests/unit/test_portal_releases.py::test_published_snapshot_corruption_fails_closed[snapshot_tampered]
FAILED tests/unit/test_portal_approvals.py::test_unpublished_engagement_rejects_every_approval
FAILED tests/unit/test_portal_approvals.py::test_approve_ac_checks_snapshot_before_ac_id
FAILED tests/unit/test_portal_approvals.py::test_approvals_never_publish_or_touch_pointer
FAILED tests/unit/test_portal_approvals.py::test_snapshot_payload_visibility_filters
22 failed in 5.98s
（末行 GBK 乱码：pytest exit=1；临时副本已删除）
```
基线源码没有 `publish_release`，有人会因此怀疑“红只是 AttributeError”。所以下面又做了 **11 个单点变异**：新代码其余部分保持不动，每次只回退一个保护点，跑对应测试。

### 3.2 定点变异：每个保护点单独回退 → 对应测试红（临时副本，工作区不动）
```
$ .venv/Scripts/python.exe -X utf8 C:/Users/38628/AppData/Local/Temp/t071_mut.py
== M1 视图回退为 live 现场组装（a） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_a_unpublished_view_is_safe_shell_and_leaks_nothing
== M2 ARD 透传 raw dict（b） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_b_publish_payload_is_exact_whitelist
== M3 证据透传 raw dict（b） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_b_publish_payload_is_exact_whitelist
== M4 packet 透传 signoffs 且不看状态（b） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_b_publish_payload_is_exact_whitelist
== M5 ARD 不看 status 取最大版本（c） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_c_draft_ard_never_enters_release
== M6 当前版本回退为 live 现算（d） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_d_explicit_publish_semantics_end_to_end
== M7 批准时顺手发布（d / 批准不发布守护） ⇒ exit=1
    FAILED tests/unit/test_portal_approvals.py::test_approvals_never_publish_or_touch_pointer
== M8 去掉内部发布路由（e） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_e_internal_publish_endpoint_requires_internal_token
== M9 发布路由挪到 token 闸之前（e） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_e_internal_publish_endpoint_requires_internal_token
== M10 ac_id 校验先于版本校验 ⇒ exit=1
    FAILED tests/unit/test_portal_approvals.py::test_approve_ac_checks_snapshot_before_ac_id
== M11 指针损坏时回退 live（fail-closed） ⇒ exit=1
    FAILED tests/unit/test_portal_releases.py::test_published_snapshot_corruption_fails_closed[pointer_json]
== 汇总： M1=红, M2=红, M3=红, M4=红, M5=红, M6=红, M7=红, M8=红, M9=红, M10=红, M11=红
```
> 已过滤：每个变异体原本还会多打两行 `stopping after 1 failures` 和 `1 failed in Xs`，这里删掉了，其余逐字保留。恢复：变异只发生在临时副本里，工作区没动过；变异前后都跑了上面的判据 1–3，全绿。

## 4. 逐条对照验收判据

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | 新发布/白名单测试全绿，含 §D15 a–e | ✅ 18 passed | §3 第 1 条 |
| 2 | Portal 全量定向全绿 | ✅ 325 passed（基线 FDE+Portal 286；新增 18+3 个用例，另外 portal-only 参数化多 1 条） | §3 第 2 条 |
| 3 | FDE + Console 回归全绿 | ✅ 165 passed | §3 第 3 条 |
| 4 | 只动 Boundary 文件，外加原有未跟踪 receipts | ✅ | §3 `git status` |

### §D15 a–e 对应测试，以及修复前为什么会红

| 项 | 测试 | 修复前（或单点回退）为什么红 |
|---|---|---|
| a | `test_portal_releases::test_a_unpublished_view_is_safe_shell_and_leaks_nothing`；`test_portal_approvals::test_unpublished_engagement_rejects_every_approval` | 旧 `engagement_view` 从 live 现场组装，draft ARD、证据扩展字段、signoffs 原样外泄，`snapshot_sha256` 也不是 `""`。旧 `current_snapshot_sha` 现算 live，带 live sha 就能批准（M1 / 基线红） |
| b | `test_b_publish_payload_is_exact_whitelist`、`test_b_packet_only_ready_or_signed[*]`；`test_portal_approvals::test_snapshot_payload_visibility_filters`（断言变严） | raw dict 透传，键集合会多出 assumptions / visibility / signoffs / internal_task 等；draft packet 也会进客户版本（M2/M3/M4 / 基线红） |
| c | `test_c_draft_ard_never_enters_release`、`test_c_only_draft_ard_publishes_empty_ard` | 旧 `_latest_ard` 取文件名版本号最大的那份，不看 status，于是发布了 v9 superseded 或 v2 draft（M5 / 基线红） |
| d | `test_d_explicit_publish_semantics_end_to_end`；`test_portal_approvals::test_approvals_never_publish_or_touch_pointer`；`test_approve_ac_checks_snapshot_before_ac_id` | 旧语义下“存 v2 不发布”就已经让 A 过期；批准时会 seal 写盘（哨兵会抛错）；ac_id 校验先于版本校验（M6/M7/M10 / 基线红） |
| e | `test_e_internal_publish_endpoint_requires_internal_token`、`test_e_publish_endpoint_is_404_on_portal_only`、`test_e_publish_endpoint_corrupt_snapshot_is_409`；`test_portal_only` 的 `INTERNAL_WRITES` 新增发布路由 | 旧代码没有这条路由，带 token 时是 501。路由挪到 token 闸之前，无 token 就成了 200（M8/M9 / 基线红） |
| 附 | `test_publish_pointer_same_sha_keeps_metadata`、`test_publish_missing_engagement_writes_nothing`、`test_published_snapshot_corruption_fails_closed[4 组]` | 指针坏了回退 live 会让视图变成 200（M11 红） |

## 5. 遗留 / 不确定 / 需要拍板

- **需要拍板①（前端）**：无发布且无 Go-Live 历史时，`approvals.go_live.state` 我返回的是新值 `"unpublished"`（`current=false`、`snapshot_sha256=""`），用意是让前端 `myTurn` 为假、不出“批准”按钮，免得用户点了白吃 409。`fde-portal` 的状态文案表里没有这个键，可能会直接显示原始串。本单禁止改前端，建议后续单补一条文案“FDE 尚未发布”。如果大脑倾向沿用 `pending_business`，改 `http_api._go_live_view` 一行即可。
- **需要拍板②（数据迁移）**：上线后，已有 engagement 在 FDE 首次发布前，客户只能看到安全壳，所有批准都会 409；旧快照文件保留但没有指针，不会自动迁移（与卡上 §5 一致）。旧的 AC/Go-Live 批准记录在首次发布后会显示 outdated，除非发布出来的 sha 恰好等于旧快照 sha。要不要做“把最近一次批准锚定的快照设为初始发布”的迁移脚本，请大脑决定。
- **判据命令形式**：卡上的 PowerShell 判据在本机被权限闸拦了，我改用等价白名单形式，参数相同。建议以后卡上的判据直接写 `.venv/Scripts/python.exe -m pytest ...`。
- `build_snapshot_payload` 仍然是公开函数，只给 `publish_release` 用；它的 docstring 写明了“客户视图绝不能直接调用”，`http_api.py` 里已经没有调用点。
- 内部 GET `/api/fde/engagements/{id}` 仍然返回 live 全量数据（内部视图）。按禁区，本单没碰内部 GET 鉴权和 readiness 权威。

## 6. 建议下一步

- 前端：`fde-portal` 加 `unpublished` 状态文案；FDE 工作台（`fde-ui`）加“发布到客户 Portal”按钮，调用 `POST /api/fde/engagements/{id}/portal/publish`，并展示当前发布 sha / published_at / published_by（需要一个只读的内部 GET 来读指针，可以和后续“内部 GET 鉴权”单一起做）。
- 发布前给 FDE 一个预览（diff“候选 payload vs 当前发布”），避免误发布。

## 7. 下次接着做什么

- 做到哪了：TASK-071 全部完成。核心在 `v2/portal/snapshots.py`（发布 / 白名单 / 指针）、`v2/portal/approvals.py`（只认已发布版本）、`v2/portal/http_api.py`（视图只读发布版本），发布入口在 `v2/console/server.py::_serve_fde_portal_publish`，测试在 `tests/unit/test_portal_releases.py`。
- 下一步第一件事：等大脑验收，并对 §5 的两项拍板（`unpublished` 状态值、存量数据迁移）给结论；如果被打回，先跑 §3 三条判据确认基线。
- 要绕开的坑：① 本机 Bash 工具对超长内联 heredoc 会报 “Parser aborted”，长补丁写成仓外临时脚本再执行；② PowerShell 判据形式会被权限闸拦，用 `.venv/Scripts/python.exe -m pytest`；③ `fde_store.load_engagement` 不接受未知键，所以测试里 engagement 扩展字段只能在内核级用例中加，不能用在要发邀请的 HTTP 用例里；④ 变异/反向验证脚本输出中文要加 `-X utf8`，否则是 GBK 乱码。
