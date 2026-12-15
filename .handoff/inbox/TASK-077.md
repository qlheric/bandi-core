# TASK-077　CR 的内部 FDE 评估与紧急 FDE Lead 首签入口（P1/P2）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：CR 内部入口/旧 CR/portal-only 120 passed；Portal+Console 291 passed） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`tests/unit/test_cr_internal_routes.py`（新增）、`tests/unit/test_portal_only.py`、`.handoff/outbox/RESULT-077.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-071/075/076 已验收（当前 HEAD `313af93`） |
| **_Commit:_**（对应提交） | 06ae31e |

## 1. 目标

补上客户提交 CR 后缺失的内部人工入口，并跑通真实 HTTP 整链：客户提交 → **内部 token 保护的 FDE 评估** → 客户 Approver 决定（普通/高风险）；以及紧急 CR：客户提交 → FDE 评估 emergency → **内部 token 保护的 FDE Lead 首签** → 客户 Approver 决定。不新增客户命名空间写权限，不改变已有 Portal CR 状态机。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `313af93`；既有未跟踪 `fde-portal/review-receipts/` 与 `fde-ui/review-receipts/` 都**不读、不改、不提交**。

## 2. 契约

只改 Boundary；不改 `v2/portal/change_requests.py` 状态机，不改前端，不放宽 CSRF/认证。

### A. `v2/console/server.py`：两个内部 token 保护的写路由

1. 在 `_handle_write` 中 `/api/fde/engagements/...` 的现有内部分支旁（必须在 `_check_write_token` **之后**；portal-only 模式在更早处已 404）新增：
   - `POST /api/fde/engagements/{engagement_id}/change-requests/{cr_id}/assess`
     body：`{"risk_tier": "standard|normal|high|emergency", "impact_analysis": "...", "actor_email": "可选，缺省 fde@local"}`。
     调用 `portal_cr_mod.assess_change_request(Path(self.app.data_dir), engagement_id=unquote(eid), cr_id=unquote(cr_id), actor_email=<sanitized str>, actor_role="fde", risk_tier=<str>, impact_analysis=<str>, now=None)`。
     成功 200 `{"change_request": cr.as_dict()}`。
   - `POST /api/fde/engagements/{engagement_id}/change-requests/{cr_id}/emergency-lead`
     body：`{"decision": "approved|rejected", "comment": "...", "actor_email": "可选，缺省 fde-lead@local"}`。
     调用 `portal_cr_mod.decide_change_request(..., actor_role="fde_lead", approval_role="", decision=<str 缺省 approved>, comment=<str>, now=None)`。
     成功 200 `{"change_request": cr.as_dict()}`。
2. actor_email：仅接受非空字符串并 strip；缺省用上述默认值；不得用角色字符串伪造 actor_role（actor_role 固定 `fde` / `fde_lead`）。数值/对象等非法类型按缺省或 400 invalid（在回执写明，建议非法类型 400）。
3. 路径解析：用 `urllib.parse.unquote` 解码 engagement_id/cr_id 后交内核校验；长度/路径不合法由内核返回 not_found/invalid；不得直接拼路径。两路由只接受 POST；其它方法走既有 405/404 逻辑。
4. 错误映射：捕获 `portal_cr_mod.ChangeRequestError` 等 Portal 错误（不要吞 500 栈），按既有 Portal 状态映射返回 JSON `{"error":{"code":...,"message":...}}`：
   - `not_found` → 404；`corrupt` → 500；`forbidden`/`self_approval_forbidden` → 403；
   - `already_decided`/`invalid_state`/`wrong_step`/`same_email` → 409；
   - `invalid`/`risk_tier_invalid`/`decision_invalid` → 400。
   写入内部写流水（沿用 `write_log.append`/`_finish_write_log` 模式，动作如 `fde.cr.assess` / `fde.cr.emergency_lead`，不写任何 token/敏感数据），失败也要闭环 error。
5. 必须放在内部 token 闸之后：无/错 `X-Console-Token` → 401 `unauthorized`，带合法 Portal 会话 Cookie+CSRF 但无内部 token → 401，portal-only 服务器带正确内部 token 也 404（更新 `tests/unit/test_portal_only.py` 的内部写路径参数，把这两个新前缀纳入必 404 且不写盘）。不得给 `/api/portal/*` 新增 FDE 评估/Lead 路由。

### B. 新测试 `tests/unit/test_cr_internal_routes.py`（真 HTTP，类似 test_portal_only/test_console_server 夹具）

6. 至少覆盖：
   a. **普通 CR 整链**：seed Engagement + 邀请 Reviewer/Approver；客户 `POST /api/portal/change-requests` 201 requested；内部 `POST /api/fde/engagements/e1/change-requests/{id}/assess` 带 `X-Console-Token`、risk_tier=normal、impact_analysis → 200 `pending_approval`；客户 Approver 通过 `POST /api/portal/change-requests/{id}/decide` → 200 approved；审计/CR 状态一致。全程不直接调用 `assess_change_request` Python 内核补步骤（除种子/读断言外）。
   b. **紧急 CR 整链**：客户提交 → 内部 assess risk_tier=emergency → pending；客户 Approver 提前 decide → 409 `wrong_step`；内部 `.../emergency-lead` approved → 200 仍 pending（approvals 有 step=fde_lead/role=fde_lead）；客户 Approver 再 decide → approved；或 Lead rejected（带 comment 更稳）→ CR 终态 rejected，后续客户 decide 409 `already_decided`。
   c. **映射/校验**：assess 非法 tier → 400 `risk_tier_invalid`；缺 impact_analysis → 400 `invalid`；不存在 CR → 404；重复 assess → 409 `invalid_state`；Lead 对非 emergency/无 pending 的 CR → 409 `wrong_step`/`invalid_state`；无 token → 401，仅 Portal 会话 Cookie+CSRF → 401；portal-only → 404（可在 portal_only 测试或本文件）。
   d. **边界**：`change-requests` 的 cr_id/engagement_id 含 URL 编码穿越（如 `%2e%2e%2f`）→ 404/400，不读/写仓外文件；两个新路由不在 portal-only 可访问集合。测试断言里不打印内部 token；token 仅放请求头。
7. 不修改现有 CR 内核测试；不改其状态机语义（normal/high/emergency 规则/自批禁止保持）。旧测试应全绿。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 CR 内部入口测试 + 旧 CR/portal-only | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_cr_internal_routes.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal + Console 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_releases.py tests/unit/test_console_server.py tests/unit/test_data_level_authority.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不调其它 agent；不改 settings；不读/改/提交任何 review-receipts。
- 不改客户 Portal 权限：客户命名空间仍然只能是 client_reviewer/client_approver 提交/决定；FDE 评估与 Lead 首签只能内部 token 入口。不得把内部 token 校验绕过或放到 portal-only 可访问范围。
- 不放宽 CR 自批禁止、高风险/紧急串行、不同邮箱、终态限制；不顺手做标准 CR 目录/24h 义务/其它 P2（后续单）。
- 不写 raw token/OTP/key 到代码、日志、回执或测试失败输出。

## 5. 回滚

回退 `v2/console/server.py` 到 `313af93`，删除新测试/回执与 portal-only 新增路径参数。

## 6. 回执要求

写 `.handoff/outbox/RESULT-077.md`：探针/基线、改动文件+关键 diff（路由位置在 token 闸后、错误映射、actor_role 固定）、§3 三条命令真实完整输出、整链测试与修复前会红理由（可临时回退/单点变异）、遗留项、下次第一件事。禁止写 raw token/OTP/key。
