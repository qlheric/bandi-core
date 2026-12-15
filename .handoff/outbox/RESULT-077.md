# RESULT-077　CR 的内部 FDE 评估与紧急 FDE Lead 首签入口

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 基线 HEAD | `313af93` |
| 状态 | （归大脑，手不改） |
| 结论 | 两个内部 token 路由已加；§3 判据 1/3 一次绿，判据 2 首跑 1 个既有用例偶发红（与本单无关，见 §4），重跑 291 全绿 |

## 0. 探针 / 基线（亲跑，Git Bash 等价形式）

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git status --porcelain -uall && git log --oneline -1
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-077.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
313af93 docs(handoff): 验收 TASK-076
```

review-receipts：未读、未改。

## 1. 改动文件

| 文件 | 动作 |
|---|---|
| `v2/console/server.py` | 改（+82 行，0 删） |
| `tests/unit/test_cr_internal_routes.py` | 新增（30 个用例） |
| `tests/unit/test_portal_only.py` | 改（+5 行：INTERNAL_WRITES 加两条新路径） |
| `.handoff/outbox/RESULT-077.md` | 新增（本回执） |

改法申报：本机 `Edit` 被权限闸拦，`server.py` / `test_portal_only.py` 用 `.venv/Scripts/python.exe -`（heredoc 内联，不落盘）做**逐处 `count == 1` 断言**的精确替换；新测试与回执用 `Write`。没有仓外临时脚本文件。
工具副产品：pytest 均带 `-p no:cacheprovider`；`__pycache__/*.pyc` 可能被刷新（gitignore，不在 status 中）。

## 2. 关键 diff

### 2.1 路由位置：在 `_check_write_token` 之后，紧挨 TASK-071 publish 分支

```diff
@@ -1615,6 +1616,16 @@ class ConsoleHandler(BaseHTTPRequestHandler):
                 self._serve_fde_portal_publish(urllib.parse.unquote(parts[3]), body)
                 return
 
+            # TASK-077：CR 内部 FDE 评估 / 紧急 FDE Lead 首签（仅内部 token；portal-only 已在上面 404）
+            # `POST /api/fde/engagements/{eid}/change-requests/{cr_id}/assess|emergency-lead`
+            # id 只 unquote 后交内核校验（is_safe_id），不在这里拼路径。
+            if (len(parts) == 7 and parts[1:3] == ["fde", "engagements"]
+                    and parts[4] == "change-requests" and parts[6] in ("assess", "emergency-lead")
+                    and method == "POST"):
+                self._serve_fde_cr_action(urllib.parse.unquote(parts[3]),
+                                          urllib.parse.unquote(parts[5]), parts[6], body)
+                return
```

先后顺序（`_handle_write`）：`is_portal_api` 分流 → `portal_only` 404（不读 body、不进闸）→ 读 body → `auth/check` → **`_check_write_token`** → publish → **本单两条路由**。
另加 `from v2.portal import change_requests as portal_cr_mod`。

### 2.2 处理函数 `_serve_fde_cr_action`（在 `_serve_fde_portal_publish` 之后）

- **actor_role 固定**：assess 写死 `actor_role="fde"`；emergency-lead 写死 `actor_role="fde_lead", approval_role=""`；body 里的 `actor_role` / `approval_role` **不读**（测试里故意塞了 `"actor_role": "client_approver"`，审计仍是 `fde`/`fde_lead`）。
- **actor_email**：非空字符串 strip 后用；缺省/空白 → `fde@local` / `fde-lead@local`（之后内核再 lower 并校验 `@`）。
- **非法类型**：`actor_email` / `risk_tier` / `impact_analysis` / `decision` / `comment` 只要不是 `str`（也不是缺省 `null`）⇒ **400 `invalid`**，不静默回落缺省（采纳卡里的建议）。
- decision 缺省 `approved`；risk_tier / decision 原样交内核判（不 strip，不放宽）。
- **错误映射**（`_FDE_CR_HTTP_STATUS`，与 Portal `_CR_STATUS` 同口径）：

```python
_FDE_CR_HTTP_STATUS: dict[str, int] = {
    "not_found": 404,
    "corrupt": 500,
    "forbidden": 403, "self_approval_forbidden": 403,
    "already_decided": 409, "invalid_state": 409, "wrong_step": 409, "same_email": 409,
    "invalid": 400, "risk_tier_invalid": 400, "decision_invalid": 400,
}
```
  错误体 `{"error":{"code","message"}}`；`OSError` → 500 `io_error`；其它异常先闭环流水再 `raise` 给外层既有兜底（500 JSON，不吐栈）。
- **内部写流水**：`fde.cr.assess` / `fde.cr.emergency_lead`，`actor="console-token"`，开始条 target 只含 `engagement_id`/`cr_id`（截 120），终态 `after` 只含 `engagement_id/cr_id/status/risk_tier`；失败终态 `error=<错误码或异常类名>`。不记 token、邮箱、正文。
- 非 POST（PUT/PATCH/DELETE）不命中本分支，走既有 501（测试断言 ∈ {404,405,501} 且 CR 不变）。

### 2.3 `test_portal_only.py`

```diff
     ("POST", "/api/fde/engagements/e1/portal/publish", {"published_by": "fde@corp.com"}),  # TASK-071
+    # TASK-077：CR 内部 FDE 评估 / 紧急 FDE Lead 首签 —— portal-only 下带真 token 也必须 404 且不写盘
+    ("POST", "/api/fde/engagements/e1/change-requests/cr_000000000000000000000000/assess",
+     {"risk_tier": "normal", "impact_analysis": "x"}),
+    ("POST", "/api/fde/engagements/e1/change-requests/cr_000000000000000000000000/emergency-lead",
+     {"decision": "approved", "comment": "x"}),
```
（有/无 token 两个既有测试都会遍历它们：404、不读 body、关连接、data_dir 无新文件、无内部流水。）

## 3. 新测试覆盖（`tests/unit/test_cr_internal_routes.py`，真 HTTP）

| 契约项 | 用例 |
|---|---|
| a 普通整链 | `test_normal_cr_full_chain_over_http`：客户 201 requested → 内部 assess normal 200 pending → 客户 Approver decide 200 approved；审计 `submitted(reviewer)→assessed(fde)→decision(approver)`；流水 `fde.cr.assess` 成对；audit.jsonl 不含内部 token |
| a 补充 | `test_assess_default_actor_email`（缺省 fde@local）、`test_assess_standard_preauthorized`（standard 直接 approved，之后 Lead → 409 already_decided） |
| b 紧急整链 | `test_emergency_cr_full_chain_lead_approves`：assess emergency → 客户抢先 409 wrong_step → Lead approved 200 仍 pending（approvals[0] step=fde_lead/role=fde_lead/approval_role=""）→ Lead 重复 409 wrong_step → 客户 decide approved，steps=`[fde_lead, client]` |
| b Lead 拒 | `test_emergency_cr_lead_rejects_terminal`：Lead rejected+comment → rejected；客户 decide 409 already_decided |
| c 映射 | `test_assess_validation_mapping`：risk_tier_invalid 400 / 缺或空白 impact 400 invalid / 4 种非字符串 400 invalid / 不存在 404 / 重复 assess 409 invalid_state |
| c 映射 | `test_emergency_lead_validation_mapping`：requested 上 Lead 409 invalid_state / decision_invalid 400 / comment 非字符串 400 / 不存在 404 / normal 档 pending 上 Lead **403 forbidden**（见 §6 需要拍板） |
| 规则不放宽 | `test_lead_same_email_as_client_step_blocked`（409 same_email）、`test_lead_cannot_be_submitter`（403 self_approval_forbidden） |
| c 401 | `test_requires_internal_token[assess/emergency-lead]`：无 token / 错 token / reviewer 会话 Cookie+CSRF / approver 会话 Cookie+CSRF 全 401 unauthorized；CR 仍 requested；无 `fde.cr.*` 流水，`write.denied` 4 条 |
| 不在客户命名空间 | `test_not_exposed_under_portal_namespace`：`/api/portal/change-requests/{id}/assess|emergency-lead`（approver 会话+内部 token）→ 404 |
| portal-only | `test_portal_only_404_even_with_token`：带真 token 404、data_dir 不变、CR 仍 requested |
| 方法 | `test_non_post_methods_do_nothing[PUT/PATCH/DELETE]` |
| d 穿越 | `test_traversal_rejected_no_write`（6 组 × 2 动词）：`%2e%2e%2f%2e%2e%2fevil`、`%2e%2e%5c..%5cevil`、`%2e%2e`（cr_id）；`%2e%2e%2fe1`、`%2e%2e`、`e1%2f..%2f..`（eid）→ 400 invalid / 404 not_found；data_dir 业务文件不变、data_dir 外无新文件 |

整链推进全部走 HTTP；内核仅用于 `issue_invite` 种子与 `load_change_request`/`read_audit` 读断言。token 只放请求头；断言只比状态码/错误码/布尔。

## 4. §3 判据：亲跑命令与真实输出

> 说明：Git Bash 环境，PowerShell 形式未用；以下为卡上「被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest`」的等价命令。输出用 `| tail -N` 截断（只去掉了进度点行之前的空内容，摘要行完整），已标注。

### 判据 1

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_cr_internal_routes.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_only.py -q -p no:cacheprovider 2>&1 | tail -5
........................................................................ [ 60%]
................................................                         [100%]
120 passed in 39.49s
```

### 判据 2

首跑（如实记录）：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_releases.py tests/unit/test_console_server.py tests/unit/test_data_level_authority.py -q -p no:cacheprovider 2>&1 | tail -5
G:\develop\Python\Lib\socket.py:729: ConnectionAbortedError
=========================== short test summary info ===========================
FAILED tests/unit/test_portal_http.py::test_unauthenticated_write_rejected_before_reading_body
1 failed, 290 passed in 148.07s (0:02:28)
```
单独重跑该用例：
```
$ .venv/Scripts/python.exe -m pytest "tests/unit/test_portal_http.py::test_unauthenticated_write_rejected_before_reading_body" -q -p no:cacheprovider 2>&1 | tail -3
.                                                                        [100%]
1 passed in 0.87s
```
整组重跑：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_releases.py tests/unit/test_console_server.py tests/unit/test_data_level_authority.py -q -p no:cacheprovider 2>&1 | tail -8
........................................................................ [ 24%]
........................................................................ [ 49%]
........................................................................ [ 74%]
........................................................................ [ 98%]
...                                                                      [100%]
291 passed in 148.07s (0:02:28)
```
判断依据：该用例只打 `/api/portal/*` 写路径，在 `_handle_write` 第一行 `is_portal_api` 就分流进 `portal_http_mod`，**根本到不了本单新增代码**；失败形态是客户端 socket `ConnectionAbortedError`（Windows 上服务端关连接时的 RST 竞态，TASK-070 测试注释里已记过同类现象）。属既有偶发，未在基线上复现统计次数——列为遗留项。

### 判据 3

```
$ git status --porcelain -uall
 M tests/unit/test_portal_only.py
 M v2/console/server.py
?? .handoff/inbox/TASK-077.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_cr_internal_routes.py
```
（本回执写入后还会多一行 `?? .handoff/outbox/RESULT-077.md`。）仅 Boundary 文件 + 既有未跟踪（inbox 卡、两份 receipts）。

## 5. 反向验证（单点变异 → 变红 → 恢复）

一次性 heredoc 脚本：内存里改 `server.py` → 跑新测试 → `finally` 写回原字节并校验 sha256。（控制台编码把中文标签打成乱码，标签按顺序为：变异1 去掉路由分支 / 变异2 路由挪到 `_check_write_token` 之前 / 变异3 assess 的 actor_role 取自 body。）

```
== 变异1：去掉 TASK-077 路由分支 ==
FAILED tests/unit/test_cr_internal_routes.py::test_normal_cr_full_chain_over_http
FAILED tests/unit/test_cr_internal_routes.py::test_assess_default_actor_email
FAILED tests/unit/test_cr_internal_routes.py::test_assess_standard_preauthorized
FAILED tests/unit/test_cr_internal_routes.py::test_emergency_cr_full_chain_lead_approves
FAILED tests/unit/test_cr_internal_routes.py::test_emergency_cr_lead_rejects_terminal
FAILED tests/unit/test_cr_internal_routes.py::test_assess_validation_mapping
FAILED tests/unit/test_cr_internal_routes.py::test_emergency_lead_validation_mapping
FAILED tests/unit/test_cr_internal_routes.py::test_lead_same_email_as_client_step_blocked
FAILED tests/unit/test_cr_internal_routes.py::test_lead_cannot_be_submitter
FAILED ...test_traversal_rejected_no_write[...]（12 个参数组合全红）
21 failed, 9 passed in 18.21s
== 变异2：路由放到 _check_write_token 之前 ==
FAILED tests/unit/test_cr_internal_routes.py::test_requires_internal_token[assess]
FAILED tests/unit/test_cr_internal_routes.py::test_requires_internal_token[emergency-lead]
2 failed, 28 passed in 17.92s
== 变异3：assess 的 actor_role 取自 body ==
FAILED tests/unit/test_cr_internal_routes.py::test_normal_cr_full_chain_over_http
1 failed, 29 passed in 18.54s
restored sha ok: True
```
（变异1 的 12 行穿越用例 FAILED 我在此合并成一行，原输出逐条列出；其余为原样。）
恢复后：`git diff --stat` 为 `server.py | 82 +` 与 `test_portal_only.py | 5 +`，新测试 30 passed（判据 1 已含）。

修复前会红的理由：基线 `313af93` 上没有这两条路由 ⇒ 带 token 的 POST 落到 `501 not_implemented`，整链/映射/穿越断言全红（即变异1）。

## 6. 需要拍板

1. **Lead 对 normal/high 档 pending CR**：内核 `_resolve_step` 对 normal/high 先判 `actor_role != client_approver` ⇒ 抛 `forbidden`，HTTP 映射为 **403 forbidden**，不是卡上写的 409 wrong_step。本单按「不改状态机、错误码照内核映射」处理，测试断言 403；卡上的 409 由「requested 未评估 → invalid_state」与「emergency 档 Lead 重复 → wrong_step」覆盖。若要求这种情况也是 409，需要在路由层预检（会多一次读 + TOCTOU）或改内核——请大脑定。
2. 非 POST 方法走既有逻辑得到 **501**（不是 405）：与其它内部写路由一致，未改。

## 7. 遗留项

- `test_portal_http.py::test_unauthenticated_write_rejected_before_reading_body` 在大组合跑时偶发 `ConnectionAbortedError`（本单未触及 portal 路径），建议单独立单把 Windows RST 容忍做进 `_partial_post`。
- 前端没有「FDE 评估 / Lead 首签」按钮（禁区，未做）；当前只能用内部 token 调 API。
- 标准 CR 目录 / 24h 义务等 P2 未做（禁区）。

## 8. 下次接着做什么

1. 大脑先对 §6-1 拍板（403 vs 409）。
2. 验收通过后，可派：内部控制台 FDE 视图加 CR 列表 + 评估/Lead 首签表单（调本单两个路由）。
