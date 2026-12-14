# RESULT-064　对应 TASK-064（修复 Go-Live approved_emails 非确定顺序）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code（cc 10） |
| 日期 | 2026-12-14（本机日期；TASK 卡标 2026-12-15） |
| 结论 | 完成 |

## 0. 探针
```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
```

## 1. 改了哪些文件
| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/approvals.py` | 新增 `_approved_emails_in_step_order()`；`go_live_status` 的 `approved_emails` 改用它；模块 docstring 加一条规则说明 | +22 / -1 |
| `tests/unit/test_portal_approvals.py` | 新增 2 个参数化测试（共 9 个用例），其余用例未改 | +45 |
| `.handoff/outbox/RESULT-064.md` | 本回执 | 新增 |

两文件都是 TASK-063 的未跟踪文件（`??`），无法用 `git diff` 对比；均按项目规矩用 `Write` 整份重写，未改动的部分与改前逐字一致。

## 2. 根因与关键 diff 摘要

**根因**：`list_approvals` 的排序键是 `(created_at, approval_id)`。测试里两票都用同一个 `now=NOW`，所以 `created_at` 相同，
`approval_id` = `apr_<同一时间戳>_<secrets.token_hex(4)>`，先后只看随机后缀 → 约 50% 概率 risk 排在 business 前面。
原代码 `approved_emails = [r.email for r in records if r.decision == "approved"]` 直接继承了这个随机顺序。

**修复**（`v2/portal/approvals.py`）：
```python
def _approved_emails_in_step_order(records: list[ApprovalRecord]) -> list[str]:
    order = {step: i for i, step in enumerate(GO_LIVE_STEPS)}
    approved = [r for r in records if r.decision == "approved"]
    approved.sort(key=lambda r: order.get(r.step, len(GO_LIVE_STEPS)))  # sort 是稳定排序
    emails: list[str] = []
    for r in approved:
        if r.email not in emails:
            emails.append(r.email)
    return emails
...
-        "approved_emails": [r.email for r in records if r.decision == "approved"],
+        "approved_emails": _approved_emails_in_step_order(records),
```
- 显式按 `GO_LIVE_STEPS`（business → risk）排序；同一步骤内保持原有 `(created_at, approval_id)` 顺序；邮箱去重。
- 没改：错误码、`state` 推导、`_first_by_step`、`list_approvals` 排序、快照哈希、OTP、审计、认证。

**新增测试**（`tests/unit/test_portal_approvals.py`，“E3. approved_emails 顺序稳定（TASK-064）”一节）：
1. `test_go_live_approved_emails_follow_step_order[risk_id_sorts_first × repeat]`（2×3=6 个用例）：monkeypatch `_new_approval_id`，
   把 id 固定成“risk 字典序更小 / 更大”两种情况，走完整流程（OTP + approve_go_live），断言 `approved_emails == [BIZ, RISK]`。
2. `test_go_live_approved_emails_ignore_file_creation_order_and_dedupe[repeat]`（3 个用例）：直接 `_save` 写入顺序相反的记录
   （risk 先建文件、created_at 更早、id 更小），外加一条重复的 business 批准 → 断言仍是 `[BIZ, RISK]`（顺序 + 去重）。

## 3. 我亲跑过的自测（真实输出）

### 3.1 复现（修复前）
按 TASK §2 的命令单独跑一次碰巧通过：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py::test_go_live_business_then_risk_approved -q
.                                                                        [100%]
1 passed in 0.55s
```
再跑一次（同一命令，加了 `-p no:cacheprovider`，nodeid 写 3 遍，pytest 会去重成 1 个用例）就失败了：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py::test_go_live_business_then_risk_approved tests/unit/test_portal_approvals.py::test_go_live_business_then_risk_approved tests/unit/test_portal_approvals.py::test_go_live_business_then_risk_approved -q -p no:cacheprovider
F                                                                        [100%]
...（已截断：中间是测试源码回显）
>       assert st["approved_emails"] == [BIZ, RISK]
E       AssertionError: assert ['risk@client...z@client.com'] == ['biz@client....k@client.com']
E         At index 0 diff: 'risk@client.com' != 'biz@client.com'
tests\unit\test_portal_approvals.py:343: AssertionError
FAILED tests/unit/test_portal_approvals.py::test_go_live_business_then_risk_approved
1 failed in 0.19s
```

### 3.2 反向验证：先加新测试、未改 approvals.py → 变红
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py -q -p no:cacheprovider -k approved_emails
FFF...FFF                                                                [100%]
...（已截断：失败详情约 9KB，只保留摘要）
E       AssertionError: assert ['risk@client...z@client.com'] == ['biz@client....k@client.com']
E         At index 0 diff: 'risk@client.com' != 'biz@client.com'
E         Left contains one more item: 'biz@client.com'          ← 去重用例
FAILED tests/unit/test_portal_approvals.py::test_go_live_approved_emails_follow_step_order[True-0]
FAILED tests/unit/test_portal_approvals.py::test_go_live_approved_emails_follow_step_order[True-1]
FAILED tests/unit/test_portal_approvals.py::test_go_live_approved_emails_follow_step_order[True-2]
FAILED tests/unit/test_portal_approvals.py::test_go_live_approved_emails_ignore_file_creation_order_and_dedupe[0]
FAILED tests/unit/test_portal_approvals.py::test_go_live_approved_emails_ignore_file_creation_order_and_dedupe[1]
FAILED tests/unit/test_portal_approvals.py::test_go_live_approved_emails_ignore_file_creation_order_and_dedupe[2]
6 failed, 3 passed, 30 deselected in 0.97s
```
（3 个 passed 是 `risk_id_sorts_first=False` 组：旧代码碰巧也对，符合预期；`True` 组必红 = 稳定复现原 bug。）

### 3.3 修复后（判据 1，连跑 3 次）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py -q -p no:cacheprovider
.......................................                                  [100%]
39 passed in 1.82s
```
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py -q -p no:cacheprovider
.......................................                                  [100%]
39 passed in 1.68s
```
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py -q -p no:cacheprovider
.......................................                                  [100%]
39 passed in 2.17s
```
39 = 原 30 + 新增 9。

### 3.4 判据 2
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_auth.py -q -p no:cacheprovider
...............................                                          [100%]
31 passed in 1.06s
```

### 3.5 判据 3：边界
```
$ git status --porcelain -uall
 M v2/fde/models.py
 M v2/portal/auth.py
 M v2/portal/models.py
?? .handoff/inbox/TASK-063.md
?? .handoff/inbox/TASK-064.md
?? .handoff/outbox/RESULT-063.md
?? tests/unit/test_portal_approvals.py
?? v2/portal/approvals.py
?? v2/portal/otp.py
?? v2/portal/snapshots.py
```
（这是写本回执**之前**的输出；写完后多一行 `?? .handoff/outbox/RESULT-064.md`。）
与开工时 `git status --short` 的清单完全一致——除 Boundary 两个文件外，其余都是 TASK-063 既有改动，本单未碰。

## 4. 逐条对照验收判据
| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 审批单测全过（原 30 + 新增顺序测试） | 39 passed，连跑 3 次都绿；修复前新测试 6 红 | §3.2、§3.3 |
| 2 | 旧认证不破 | 31 passed | §3.4 |
| 3 | 边界只有 Boundary 文件 | 本单只动 `approvals.py`、`test_portal_approvals.py`、`RESULT-064.md` | §3.5 |

**豁免申报**：跑 pytest 会产生/刷新 `__pycache__/`、`*.pyc`（git 已忽略，不出现在 porcelain 输出里）。大部分运行加了 `-p no:cacheprovider`，但 §3.1 第一条和 §2 复现命令没加，可能刷新了 `.pytest_cache/`。
没做的：没 commit/push，没联网，没调用其它 agent，没写任何 raw OTP/token。

## 5. 遗留 / 不确定 / 需要拍板
- 去重语义：同一邮箱如果出现在多个步骤（写入侧 `same_email` 已经拦了，理论上不会发生），只在**第一个步骤的位置**出现一次。
- `_first_by_step` / `list_approvals` 在“同一时刻、同一步骤多条记录”时仍按随机后缀决定先后；写入侧“每步一票”已经保证不会出现，本单没改（超出范围）。

## 6. 建议下一步
- 可以考虑让 `_new_approval_id` 在同一时刻下也单调（比如加进程内计数器），从根上去掉 `list_approvals` 的同刻随机序；需要另开一单。

## 7. 下次接着做什么
- 做到哪了：TASK-064 已完成；修复在 `v2/portal/approvals.py::_approved_emails_in_step_order`，测试在 `tests/unit/test_portal_approvals.py` 的 E3 节。
- 下一步第一件事：等大脑验收 TASK-063 + 064 后一起提交；需要的话按 §6 另开单。
- 要绕开的坑：pytest 会对命令行里重复的 nodeid 去重，想“重复跑 N 次”要用参数化或者分几次单独跑；在 Bash 里写 for 循环加管道会触发审批拦截。

## 回滚
用 TASK-063 交付版本覆盖回 `v2/portal/approvals.py` 和 `tests/unit/test_portal_approvals.py`（两者都没被 git 跟踪，大脑提交前没有 git 基线可还原；本单改动只在 §2 列出的那几处，手工撤回即可），然后删除 `.handoff/outbox/RESULT-064.md`。
