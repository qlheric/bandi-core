# TASK-076　OTP 频控/加盐/旧挑战作废与 AC 幂等改票（P1/P2）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：approvals+http 107 passed；Portal 全量 369 passed） |
| **_Boundary:**（只许动） | `v2/portal/otp.py`、`v2/portal/approvals.py`、`v2/portal/http_api.py`、`tests/unit/test_portal_approvals.py`、`tests/unit/test_portal_http.py`、`.handoff/outbox/RESULT-076.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-069/071/075 已验收（当前 HEAD `e6a08f5`） |
| **_Commit:_**（对应提交） | c9589bc |

## 1. 目标

强化 OTP（加盐摘要、同邮箱 60 秒冷却与每小时 10 次上限、新申请作废旧未用挑战）并修正 AC 表决幂等语义（仅“当前有效决定”的同值重试算幂等；改票追加新记录且最终状态以最新决定为准）。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `e6a08f5`；既有未跟踪 `fde-portal/review-receipts/` 与 `fde-ui/review-receipts/` 不读不改不提交。

## 2. 契约

只改 Boundary；不改前端、Console、发布/ready/CR/upload。

### A. OTP 硬化（`v2/portal/otp.py`）

1. **加盐摘要**：每次 challenge 生成随机盐（如 `secrets.token_hex(16)`）存 `salt`；`code_hash` 改为对 `salt + ":" + code`（或等价带盐 HMAC）的 SHA-256 hex，仍 64 位 hex；`verify_otp` 用同一 salt 重算并 `hmac.compare_digest`。绝不再存 `sha256(code)` 无盐值；raw code 仍只在 `IssuedOtp.code`（repr 隐藏），不写盘/审计/日志/异常。
2. **申请频控**（按 engagement_id + 规范化 email；统计该 engagement 的 OTP challenge 记录，包含已消费/已作废/过期）：
   - 同邮箱两次成功申请间隔 **< 60 秒** → `OtpError("rate_limited", ...)`，不写新 challenge、不写审计（失败请求也不得绕过窗口）；`>=60s` 允许；
   - 任意滚动 **1 小时** 内成功签发已 **>=10 次** → `rate_limited`；窗口外不计。测试用注入 `now`，不要真等。
   - 顺序：先参数/engagement 校验，再频控，再签发；`request_go_live_otp` 的快照/步骤校验仍在锁内，业务错误（wrong_step 等）不消耗频控额度（因为未写 challenge）。频控错误码 `rate_limited`。
3. **新申请使同 (engagement,email) 之前未消费的 challenge 作废**：给旧记录写 `superseded_at`（ISO）；`verify_otp` 对 `superseded_at` 非空（且未消费）抛 `OtpError("superseded", ...)`，不消费不计失败次数。旧挑战不能再批准。已消费记录保持原 `used` 语义。
4. 旧挑战缺 `salt`/`superseded_at` 字段：`verify_otp` 对缺 salt 的旧记录不得通过（`invalid_code` 或 `mismatch`/`invalid` 均可，说明测试）；不得崩溃。记录新 schema 含 `salt`、`superseded_at`。
5. `v2/portal/http_api.py::_map_kernel_error`：`OtpError("rate_limited")` → HTTP **429** 错误码 **`otp_rate_limited`**；`OtpError("superseded")` → 400 `otp_superseded`；其它 OtpError 保持 400 `otp_<code>`。现有 `otp_invalid_code` 等不能变。

### B. AC 幂等 / 改票（`v2/portal/approvals.py`）

6. `approve_ac`：幂等判定只看该 AC+当前快照上**最新一条有效记录**：
   - 若最新记录 `email == 当前 email` 且 `decision == 请求 decision` → 返回该最新记录（不新增记录/审计）；
   - 否则（包括同邮箱改票、不同审批人追加）→ 追加一条新 `ApprovalRecord` 并审计。历史记录保留不改（append-only）。
   - 绝不能因更早历史里存在同决定记录就返回旧记录；典型 `approve→reject→approve` 第三次必须追加新 approve，`list_approvals` 共 3 条，最新/最终状态 `approved`（HTTP `_ac_status` 已取最后一条）。
   - 同快照/跨快照语义保持：旧快照记录不参与当前版本幂等；snapshot_stale/AC 不存在/角色/decision 校验顺序保持 TASK-071。
7. 前端/HTTP 合同不变（AC 响应 status 按最新状态）。

### C. 测试（更新 `test_portal_approvals.py` / `test_portal_http.py`，不得删弱）

8. 更新因新的频控/作废/加盐而需要调整的旧用例（OTP 测试 helper 需注入时间/不同邮箱或正确等待窗口；不得放宽安全断言；如需多请求同邮箱，使用 `now + 61s` 递增）。
9. 新增：
   - 同码两次签发（不同时刻）`code_hash` 不同且都不等于 `hash_token(code)`；记录有 `salt`；全盘/审计仍不含 raw code。
   - 同邮箱 `<60s` 第二次 `request_otp` → `rate_limited` 且无新 challenge 文件；`+60s` 成功；1 小时内第 11 次 `rate_limited`（窗口外恢复）。不同邮箱不共享冷却。HTTP `POST /otp/go-live` 在冷却中返回 429 `otp_rate_limited`。
   - 新申请作废旧 challenge：旧 code 调 verify → `superseded`（不消费）；新 code 成功；HTTP 按映射 400 `otp_superseded`（可直接内核/映射单测）。
   - AC `approve→reject→approve`：返回第三条新审批、记录 3 条、审计 3 条、状态 approved；重复第三次同值 approve 幂等不新增；同邮箱 reject 改票为新增记录；其它审批人追加行为保持。
10. 全部既有 portal 测试在按新契约合理更新时间/夹具后必须全绿；前端无需构建改动。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | approvals + http 定向 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 全量定向 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_only.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不调其它 agent；不改 settings；不读/改/提交任何 review-receipts。
- 不放宽 OTP 绑定（快照/步骤/邮箱）、5 次失败锁定、10 分钟 TTL、一次性消费、哈希不落 raw、portal-only、发布白名单等任何既有保证。
- 不改前端/Console/CR/审计/上传；不写 raw token/OTP/key 到代码、日志、失败输出或回执。

## 5. 回滚

回退 Boundary 到 `e6a08f5` 并删新测试/回执；无数据迁移（旧 challenge 不通过新盐校验，属 fail-closed）。

## 6. 回执要求

写 `.handoff/outbox/RESULT-076.md`：探针/基线、改动文件+关键 diff、§3 两条命令真实完整输出、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
