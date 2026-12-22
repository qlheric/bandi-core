# RESULT-118　事件账接入 Portal（第一单）：AC/Go-Live 新签认写事件账 + 双投影安全选源

| 项 | 值 |
|---|---|
| 对应 TASK | `.handoff/inbox/TASK-118.md` |
| 基线 | HEAD `7382be0`（分支 master） |
| 状态 | 待大脑验收（手未改 TASK 状态 / 未 commit / 未 push） |

## 1. 改了哪些文件

| 文件 | 类型 | 说明 |
|---|---|---|
| `v2/fde/portal_events.py` | 新增（延续上轮） | 事件桥接 `record_approval_signoff` + 双投影选源 `select_lifecycle` + `PortalEventError` / `approval_event_payload`。本轮补丁：0 字节 `events.jsonl` 判 `status="empty"`（不调用 `load_events` 误报 corrupt）。 |
| `v2/portal/approvals.py` | 改 | 新增 `_rollback_new_record` / `_save_and_sync_event`；`approve_ac`、`approve_go_live` 改为「保存新记录 → 写事件账 → 成功后才 `_audit`」；失败删本次新建 approval 文件并抛 `ApprovalError("event_log_error")`。 |
| `v2/fde/api.py` | 改 | 新增 `_engagement_lifecycle_selection`（经 `portal_events.select_lifecycle`）；`_engagement_lifecycle` 返回 selected；`engagement_detail` 顶层 `lifecycle`=selected + 新增 `lifecycle_shadow`（内部可见，含 corrupt/mismatch 状态）。 |
| `v2/portal/http_api.py` | 改 | `engagement_view` 的 `lifecycle` 改走同一 `select_lifecycle`（只暴露 selected，不暴露 shadow）；`_APPROVAL_STATUS` 增加 `"event_log_error": 503`。 |
| `tests/unit/test_portal_event_ledger.py` | 新增 | 20 条测试覆盖 §2 判据 1–5。 |
| `tests/unit/test_fde_api.py` | 改（仅按新安全口径） | TASK-094 的 4 条旧用例按新口径更新：事件阶段与 legacy 不一致 → legacy 兜底 + shadow `mismatch`；0 字节 → shadow `empty`（内核 `load_events` 仍判 `corrupt_log`）；篡改 → shadow `corrupt`（不 500，不静默掩盖）；Portal 视图走同一选源且不暴露 shadow。未删安全断言。 |
| `docs/fde-event-ledger-portal.md` | 新增 | 范围 / 映射 / 幂等 / 失败回滚 / 双投影规则与状态表 / 未接范围 / 对账 / 回滚。 |
| `docs/fde-event-ledger-kernel.md` | 改（状态指针） | 顶部状态行追加 TASK-118 接入说明（内核语义/格式未改）。 |
| `docs/fde-portal-runbook.md` | 改 | §5.2「生命周期」已知限制按新口径更新。 |
| `docs/release-v0.1.0.md` | 改 | 增补 TASK-118 条目、事件账内核行、Known limitations 第 4/7 条。 |
| `.handoff/outbox/RESULT-118.md` | 新增 | 本回执。 |

仓外临时脚本（已用完删除，申报）：`C:/Users/38628/AppData/Local/Temp/task118_patch.py`、`task118_patch2.py`、`task118_patch3.py`（因 rm 被拦未执行成功，实际未生效；改用内联 Python 重做）、`task118_doc_patch.py`。均已 `unlink` 删除。未对 review-receipts / var/secrets 做任何读写。

## 2. 契约实现要点

### A. 事件映射（ApprovalRecord → `signoff.recorded`）
- `event_type="signoff.recorded"`，`actor="portal"`，`occurred_at=rec.created_at`；
- `scope`：`ac`（kind=ac）/ `go_live`（kind=go_live）；`target`：AC=`rec.subject_id`，Go-Live=`rec.step`（business/risk 各一条）；
- `decision=rec.decision`，`actor_email=rec.email`，`comment=rec.comment`（字符串）；
- `evidence_ref=f"portal-approval:{rec.approval_id}"`。
- 不改 `v2/fde/events.py` 内核；不改 `ApprovalRecord` 结构。

### B. 幂等 / 重复防护
- 仅新写入 ApprovalRecord 时调用桥接；AC 幂等重试（同 email+decision 返旧记录）、Go-Live 状态拒绝（already_approved / wrong_step / already_rejected）不追加事件。
- 写前 `load_events` 只读扫描同一 `evidence_ref`：已存在且 payload 一致 → 返回不追加；内容不一致 → `event_log_error`。
- 旧 ApprovalRecord / 存量历史不扫描、不补录。

### C. 失败 / 回滚
- 保存新记录后立刻写事件；事件失败（损坏 / IO / EventError / 内容不一致）→ 删除本次新建的那一份 ApprovalRecord（`path.unlink()`，仅本 approval_id），不写 `approval_recorded` 审计，抛 `ApprovalError("event_log_error", "签认事件同步失败，本次签认未生效")`。
- HTTP：`_APPROVAL_STATUS["event_log_error"]=503`，响应 code=`event_log_error`，不吐 traceback / 路径。
- Go-Live：OTP 已消费不可恢复；失败后需等冷却（60s）重新申请 OTP（测试覆盖：失败回滚 → 61s 后重新申请并成功）。

### D. 双投影选源（`select_lifecycle`，纯读）
- 返回 `{"selected","source","shadow"}`；shadow 固定字段：`legacy`/`event_log`/`event_log_present`/`status`/`phase_match`/`event_phase`/`legacy_phase`/`error`。
- 无 `events.jsonl` → legacy，`status=no_event_log`（不调用 `load_events`，不建 `events.lock`）；
- 0 字节 / 0 事件 → legacy，`status=empty`；
- 损坏 / 校验失败 → legacy，`status=corrupt`，`error` 安全码（如 `corrupt_log`）；
- 合法非空：`phase_match` 为真 → `event_log_selected`（selected=event_log）；否则 → `mismatch`（selected=legacy，`shadow.event_log` 保留）。
- 只比较 `internal_phase.key`；不比较证据/其它投影字段。
- FDE detail 暴露 `lifecycle_shadow`；Portal `engagement_view` 只暴露 selected。

## 3. §3 验收判据真实输出

### 判据 1：新事件桥接/双投影测试
命令：
```
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_event_ledger.py -q -p no:cacheprovider
```
输出（截尾）：
```
....................                                                     [100%]
20 passed in 1.61s
```

### 判据 2：Portal 审批/HTTP 回归
命令：
```
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py tests/unit/test_portal_otp_delivery.py tests/unit/test_portal_releases.py -q -p no:cacheprovider
```
输出（截尾，含进度行）：
```
........................................................................ [ 50%]
........................................................................ [100%]
144 passed in 62.17s (0:01:02)
```

### 判据 3：FDE API/生命周期/事件回归
命令：
```
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_api.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_events.py tests/unit/test_fde_event_reconcile.py tests/unit/test_fde_gates_ui.py -q -p no:cacheprovider
```
输出（截尾）：
```
........................................................................ [ 79%]
......................................                                   [100%]
182 passed in 5.09s
```

### 判据 4：边界与卫生
命令：
```
git status --porcelain -uall
git diff --check
```
输出（`git diff --check` 无输出）：
```
 M docs/fde-event-ledger-kernel.md
 M docs/fde-portal-runbook.md
 M docs/release-v0.1.0.md
 M tests/unit/test_fde_api.py
 M v2/fde/api.py
 M v2/portal/approvals.py
 M v2/portal/http_api.py
?? .handoff/inbox/TASK-118.md
?? docs/fde-event-ledger-portal.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_event_ledger.py
?? v2/fde/portal_events.py
```
（`fde-portal/review-receipts/`、`fde-ui/review-receipts/` 为会话开始前既有未跟踪项，未读未改；`.handoff/inbox/TASK-118.md` 为任务卡。）

### 基线（开工前）
```
git rev-parse --short HEAD → 7382be0
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py tests/unit/test_fde_api.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_events.py tests/unit/test_fde_event_reconcile.py -q -p no:cacheprovider
→ 286 passed in 52.69s
```

## 4. 修复前会红理由
- 旧 HEAD 无事件桥接：`approve_ac` / `approve_go_live` 新写入后 `events.load_events` 为空或文件不存在 → 新测试 1/2/3 必红。
- 旧 `v2/fde/api.py` 在事件账损坏/不一致时会抛 `EventLogError` 或无条件选 event_log（旧 TASK-094 语义）→ 双投影 mismatch / corrupt 用例必红。
- 旧 `http_api.engagement_view` 直接 `lifecycle_for(stage)`，不遵循双投影安全选源 → 选源一致性用例必红。

## 5. 未接范围 / 遗留
- 证据 `evidence.recorded` / `evidence.invalidated`、CR 决定、交接触发、phase 推进签认**仍未接事件账写入**（保留 legacy/后续单）；旧数据不迁移、存量旧 approvals 不自动补录。
- 极端场景（保存 approval 后、写事件前进程崩溃）可能留 approval 无事件：不自动补旧，留人工 / `scripts/fde_event_reconcile.py` 只读对账（文档已写）。
- Go-Live 事件同步失败后原 OTP 已消费，需等冷却后重新申请（文档与测试已覆盖）。
- `lifecycle_shadow` 仅内部 `engagement_detail` 暴露；`list_engagements` 项未加 shadow（按契约仅详情）。
- 既有未跟踪 `fde-portal/review-receipts/receipts.jsonl`、`fde-ui/review-receipts/receipts.jsonl` 未动。

## 6. 下次接着做什么
1. 大脑验收本单后可派下一单：把证据 / phase 推进签认写入事件账（或先做 `event_reconcile` 影子对账报表）。
2. 视需要决定是否为极端 crash 留 approval 无事件提供只读核对脚本/人工流程。
