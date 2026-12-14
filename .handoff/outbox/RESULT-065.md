# RESULT-065　对应 TASK-065

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-14 |
| 结论 | 完成 |

## 0. 目标
在 `v2/portal/change_requests.py` 实现客户 CR 的“提交 → FDE 影响评估 → 风险分档批准”状态机（不做上传、HTTP/API、前端、SMTP）。

## 1. 改了哪些文件
| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/change_requests.py` | 新增：`ChangeRequest` 模型、`ChangeRequestError`、submit/assess/decide/load/list | ~370 |
| `tests/unit/test_portal_change_requests.py` | 新增：48 条用例（含参数化展开） | ~390 |
| `.handoff/outbox/RESULT-065.md` | 本回执 | — |

工具副产品（豁免，申报）：`v2/portal/__pycache__/change_requests.cpython-314.pyc`、`tests/unit/__pycache__/test_portal_change_requests.cpython-314-pytest-9.2.0.pyc`，以及跑判据 2 时刷新的旧 `__pycache__`（均被 .gitignore 忽略）。测试数据只写在 pytest 的 `tmp_path` 里，不落仓。
未改动任何旧模块（auth/models/store/snapshots/approvals/otp、v2/fde/**、server.py、docs/**、fde-ui/**、.gitignore）。

## 2. 关键 diff 摘要
- 存储：`<data_dir>/fde/engagements/<id>/portal/change-requests/<cr_id>.json`，复用 `store._write_json`（同目录临时文件 + `os.replace`），读-改-写都在 `store.LOCK` 里；时间来自 `auth._now/_iso`（UTC ISO，`now` 可注入）。
- ID：`cr_` + `secrets.token_hex(12)`（96 bit），万一碰撞就重新生成；`engagement_id`/`cr_id` 走 `store.is_safe_id` 白名单（防路径穿越）。
- 状态机：
  - `submit`：只允许 `client_reviewer/client_approver`；`title/description` 不能为空；email 做 trim+lower；`affected_ac_ids` 去重且保持原顺序 → `requested`；审计 `change_request_submitted`。
  - `assess`：只允许 `fde`；`risk_tier` ∈ standard/normal/high/emergency，否则报 `risk_tier_invalid`；`impact_analysis` 不能为空；只有 `requested` 能评估，否则报 `invalid_state`。`standard` → `approved` 并追加一条 `preauthorized` 记录，审计 `change_request_preapproved`；其它档 → `pending_approval`，审计 `change_request_assessed`。
  - `decide`：检查顺序为 decision 合法性 → email → 加锁 load → 终态报 `already_decided` → 不是 pending 报 `invalid_state` → 自批报 `self_approval_forbidden` → 按分档判 step（`_resolve_step`）。
    - normal：只能 `client_approver`，step=`approver`，一票定。
    - high：只能 `client_approver`，先 business 后 risk（按已批准票数决定当前应走哪步），步骤不对报 `wrong_step`，同一邮箱报 `same_email`。
    - emergency：先 `fde_lead`（step=`fde_lead`），再 `client_approver`（step=`client`）；顺序或角色不对报 `wrong_step`，`fde/client_reviewer` 报 `forbidden`，同一邮箱报 `same_email`。
    - 任一 rejected → `rejected`（终态）。每一票都 append `{step,email,role,approval_role,decision,comment,at}`，审计 `change_request_decision`，`actor_role` 记实际角色。
- `load`：id 非法或不存在报 `not_found`，文件损坏报 `corrupt`。`list`：按 `(created_at, cr_id)` 排序，坏文件跳过，status 可过滤（status 非法报 `invalid`）。

## 3. 我亲跑过的自测（真实输出）
基线（开工前，cwd = `G:\Agentwork_v2`）：
```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-065.md
```
（只有大脑放进来的任务卡，没有其它改动。）

判据 1：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_change_requests.py -q
................................................                         [100%]
48 passed in 1.36s
```

判据 2：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_auth.py tests/unit/test_portal_approvals.py -q
......................................................................   [100%]
70 passed in 2.49s
```

判据 4（写本回执之前跑的；写完后会多出 `.handoff/outbox/RESULT-065.md` 这一行）：
```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-065.md
?? tests/unit/test_portal_change_requests.py
?? v2/portal/change_requests.py
```

## 4. 逐条对照验收判据
| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | CR 单测全绿 | 48 passed | §3 判据 1 |
| 2 | 旧认证/审批不破 | 70 passed | §3 判据 2 |
| 3 | 状态/风险分档 | 已覆盖 | 用例：`test_submit_creates_requested_and_persists`、`test_assess_standard_preapproves`、`test_assess_non_standard_goes_pending`、`test_normal_single_approver_approves`、`test_high_serial_business_then_risk`、`test_high_risk_first_is_wrong_step`、`test_high_same_email_rejected`、`test_emergency_lead_then_client`、`test_emergency_client_first_is_wrong_step`、`test_*_reject_*terminat*`、`test_self_approval_forbidden`（normal/high/emergency 三档） |
| 4 | 边界 | 只新增了 Boundary 内的文件（外加大脑放的 TASK-065.md） | §3 判据 4 |

## 5. 遗留 / 不确定 / 需要拍板
- **emergency 第二步的 approval_role**：卡面原话是“为简化：任意 client_approver”，我照这个实现——不校验 approval_role（risk 也接受），只原样记进 approvals。如果要禁 "risk"，需要大脑拍板。
- **拒绝是否必须填 comment**：卡面没要求，我就没强制（Go-Live 那边是强制的）。要不要对齐，需要拍板。
- **high 档拒绝时邮箱不同的约束**：`same_email` 只和已经批准的步骤比。因为任何一步拒绝都会直接进入终态，这个约束等价于卡面的“两步邮箱必须不同”。
- 没有校验 `affected_ac_ids` 是否真的存在于 ARD 里（卡面没要求）。
- 没做反向验证（回退改动 → 变红）：本单不是“要求变红”的单子；阴性对照由错误路径用例承担（自批 / wrong_step / same_email / forbidden 等）。

## 6. 建议下一步
- 接 HTTP/API 层时：`actor_role` 必须从会话 / FDE 身份里取，不能信任请求体。
- 拒绝必须填原因，可以考虑和 Go-Live 统一。

## 7. 回滚
删除 `v2/portal/change_requests.py`、`tests/unit/test_portal_change_requests.py`、`.handoff/outbox/RESULT-065.md`。

## 8. 下次接着做什么
- 做到哪了：CR 状态机内核和单测已完成（`v2/portal/change_requests.py`）。
- 下一步第一件事：等大脑验收；如果拍板了 §5 的两项，就改 `_resolve_step` / `decide_change_request`。
- 要绕开的坑：本机白名单里没有 `Edit`，改已有文件要用 `Write` 整份重写；命令用 `.venv/Scripts/python.exe`（不加 `./`）。
