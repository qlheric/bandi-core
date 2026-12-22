# 事件账接入 Portal（第一单）：AC / Go-Live 签认写入 + 双投影安全选源（TASK-118）

> 代码：`v2/fde/portal_events.py`（桥接 + 选源 helper）、`v2/portal/approvals.py`、`v2/fde/api.py`、`v2/portal/http_api.py`
> 测试：`tests/unit/test_portal_event_ledger.py`（新/回滚/双投影）、`tests/unit/test_fde_api.py`（TASK-094 用例按新口径更新）
> 状态：**仅 AC / Go-Live 新签认接事件账写入**；证据 / CR / 交接 / phase 推进仍未接入（保留 legacy / 后续单）。
> 存量旧 ApprovalRecord **不自动补录**，旧数据不迁移；事件账内核 `v2/fde/events.py` 未改。

## 1. 范围

| 已接入 | 未接入 |
|---|---|
| `approve_ac` 新写入 ApprovalRecord（approved / rejected）→ 一条 `signoff.recorded` | 证据 `evidence.recorded` / `evidence.invalidated` |
| `approve_go_live` 新写入（business / risk，approved / rejected）→ 一条 `signoff.recorded` | Change Request 决定、交接触发、phase 推进签认 |
| 读侧：FDE API（列表/详情）与 Portal 客户视图的 `lifecycle` 双投影安全选源 | 存量 approvals 补录 / 旧 histories 迁移 |

## 2. 事件映射（ApprovalRecord → `signoff.recorded`）

| 字段 | 取值 |
|---|---|
| `event_type` | `signoff.recorded` |
| `actor` | `portal` |
| `occurred_at` | `rec.created_at` |
| `scope` | `ac`（kind=ac）/ `go_live`（kind=go_live） |
| `target` | AC：`rec.subject_id`（ac_id）；Go-Live：`rec.step`（`business` / `risk`，每步一条） |
| `decision` | `rec.decision`（approved / rejected） |
| `actor_email` | `rec.email` |
| `comment` | `rec.comment` |
| `evidence_ref` | `portal-approval:<approval_id>`（幂等/追溯键；不放 raw token / OTP / 密码） |

## 3. 幂等与重复防护

- 只在调用方确认“新写入 ApprovalRecord”时调用桥接；**幂等重试（AC 同值返回旧记录、Go-Live 状态拒绝）不追加事件**。
- 写前用 `load_events` 只读扫描同一 `evidence_ref` 的 `signoff.recorded`：
  - 已存在且 payload 一致 → 视为已同步，返回（不 append）；
  - 已存在但内容不一致 → `PortalEventError("event_log_error")`（ApprovalRecord append-only，不应出现）；
  - 不存在 → `append_event` 追加。
- 旧 ApprovalRecord / 存量历史不扫描、不补录。

## 4. 失败与回滚语义

- 新 ApprovalRecord 保存后立刻写事件；事件失败（账本损坏 / IO / EventError / 内容不一致）时：
  1. **删除本次新建的这一条 ApprovalRecord**（只删本次 approval_id，不碰旧记录，不覆盖旧文件）；
  2. **不写** `approval_recorded` 成功审计；
  3. 抛 `ApprovalError("event_log_error", "签认事件同步失败，本次签认未生效")`（消息不含路径 / 正文 / token）。
- Portal HTTP 映射：`event_log_error` → **503**（`_APPROVAL_STATUS`），不吐 traceback / 异常详情。
- Go-Live：OTP 在写记录前已校验并消费，**失败后不可恢复**，需等冷却（60s）后重新申请 OTP 再签；重新申请并成功后行为与正常一致（有测试）。
- 极端场景（如进程在保存记录与写事件间崩溃导致 approval 无事件）：不自动补旧，留待人工 / `scripts/fde_event_reconcile.py` 只读对账发现，后续单处理。

## 5. 双投影安全选源（`portal_events.select_lifecycle(data_dir, engagement_id, legacy_stage)`）

纯读，不写任何文件；返回 `{"selected", "source", "shadow"}`。`shadow` 固定字段：
`legacy` / `event_log` / `event_log_present` / `status` / `phase_match` / `event_phase` / `legacy_phase` / `error`。

| 场景 | selected | source | shadow.status |
|---|---|---|---|
| 无 `events.jsonl`（不调用 `load_events`，不建 `events.lock`） | legacy | `legacy_stage_mapping` | `no_event_log` |
| `events.jsonl` 0 字节 / 0 事件 | legacy | `legacy_stage_mapping` | `empty` |
| 事件账损坏 / 校验失败（坏 JSON、哈希断链、篡改等） | legacy | `legacy_stage_mapping` | `corrupt`，`error`=安全错误码（如 `corrupt_log`） |
| 合法非空，事件阶段 == legacy 阶段 | event_log | `event_log` | `event_log_selected`，`phase_match=true` |
| 合法非空，事件阶段 != legacy 阶段 | legacy | `legacy_stage_mapping` | `mismatch`，`shadow.event_log` 保留对照 |
| engagement_id 非法 | legacy | legacy 的 source | `legacy_fallback`，`error=invalid_engagement_id` |

- 只比较 lifecycle **阶段**（`internal_phase.key`），不比较证据 / 其它投影字段来选源（`scripts/fde_event_reconcile.py` 仍为独立只读工具）。
- 旧项目 case：旧项目（如 `stage=prove` → phase2）第一条 Portal 新签认事件使事件投影为 phase0 ≠ legacy phase2 → 自然 `mismatch` → legacy 兜底，不跳段、不误显示。
- 不返回整份事件日志 / 未脱敏 payload 给客户。

## 6. 接入点

- **FDE internal API**：`list_engagements` 每项 `lifecycle` = selected；`engagement_detail` 的 `lifecycle` = selected，并新增顶层 `lifecycle_shadow`（含 legacy / event_log / status / phase_match / error），仅内部暴露。损坏不再 500，但 shadow 显式 `corrupt`，不静默掩盖。
- **Portal 客户视图**：`http_api.engagement_view` 的 `lifecycle` 用同一 helper（stage 取已发布 payload / 安全壳的 `engagement.stage`），**只暴露 selected**，不暴露 shadow / 事件 payload / 错误堆栈；响应顶层字段不变。
- 不改快照 payload / 哈希 / 发布逻辑；不写回、不迁移、不创建 events 文件 / 锁。

## 7. 如何对账

`scripts/fde_event_reconcile.py`（只读）核对旧 stage 与事件投影；本单引入的 `portal-approval:<approval_id>` 事件可在对账/排查中按 approval_id 追溯。

## 8. 上游内核与回滚

- 上游：`docs/fde-event-ledger-kernel.md`（`v2/fde/events.py` 未改）。
- 回滚：回退本单改动文件到 `7382be0` 并删 `tests/unit/test_portal_event_ledger.py`、本文件；已写入的新事件 / 审批文件**保留不回滚**（append-only），旧数据未迁移。
