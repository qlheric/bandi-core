# TASK-118　事件账接入 Portal（第一单）：新 AC/Go-Live 签认写入事件账 + 双投影安全选源（legacy 兜底）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-22 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-22 脑验收：事件桥接/双投影 20 passed；Portal 回归 144 passed；FDE 回归 182 passed；失败回滚/双投影选源测试通过） |
| **_Boundary:**（只许动） | `v2/portal/approvals.py`、`v2/fde/portal_events.py`（新增，桥接/双投影 helper）、`v2/fde/api.py`、`v2/portal/http_api.py`、`tests/unit/test_portal_event_ledger.py`（新增）、`tests/unit/test_portal_approvals.py`/`test_portal_http.py`/`test_fde_api.py`（只按新行为更新/补测试，不删安全断言）、`docs/fde-event-ledger-portal.md`（新增）、`docs/fde-event-ledger-kernel.md`（只追加状态指针）、`docs/fde-portal-runbook.md`、`docs/release-v0.1.0.md`、`.handoff/outbox/RESULT-118.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、只读 `git diff`/`git status`；不得 commit/push/tag、不得联网、不得改 settings、不得调其它 agent、不得改 Template Catalog/UI/Console/旧测试安全断言/`v2/fde/events.py` 内核语义 |
| **_Depends:_**（依赖） | 当前 HEAD `7382be0`（v0.1.0 tag + v0.1.x 可选功能 + 管理台 + Template Catalog 已验收）；事件账内核 `v2/fde/events.py`（append_event/load_events/project_events/EventError）、`v2/fde/api.py` `_engagement_lifecycle`、Portal approvals `approve_ac`/`approve_go_live`；用户已同意策略：**存量旧项目不自动补录；新项目和后续签认操作写事件账；先双投影对照；有疑义/不一致继续 legacy 兜底；可回滚** |
| **_Commit:_**（对应提交） | 036b163 |

## 1. 目标

按已同意策略做事件账接入 Portal 的第一片（只做 AC / Go-Live 签认写入与生命周期双投影安全选源，不做存量补录/不迁移旧数据）：
1. **新签认写事件账**：Portal 客户批准/驳回 AC、Go-Live 签认（approved/rejected）在**新写入** ApprovalRecord 时，向该 Engagement 的事件账追加对应 `signoff.recorded` 事件；**幂等重试/旧记录不重复、不自动补录旧项目**。
2. **双投影对照 + 安全选源**：读取生命周期时同时计算 legacy stage 映射与 event_log 投影；只有事件账存在、非空、合法且事件内部阶段与 legacy 阶段一致时，才选用 event_log；否则使用 legacy（并在内部暴露 shadow 状态/差异，不静默吞掉损坏/不一致）。Portal/客户视图与 FDE internal detail 都走该安全 helper；不改快照 payload/哈希；不迁移旧数据。
3. 写桥接/双投影失败语义安全可回滚：事件追加失败时不返回成功、不留下未同步的新 ApprovalRecord（见 §2A 语义）；旧项目不自动补录；所有测试/文档明确范围：仅 AC/Go-Live 新签认；证据/CR/交接/phase 推进仍未接入事件账写入（保留 legacy 兜底/后续单）。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --short HEAD
git status --porcelain -uall
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py tests/unit/test_fde_api.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_events.py tests/unit/test_fde_event_reconcile.py -q -p no:cacheprovider
```

HEAD `7382be0`；review-receipts 不读不改不提交。**先读** `v2/fde/events.py`（append_event/`signoff.recorded` payload 严格字段、锁、`evidence_ref` 可选 str、seq/hash）、`v2/portal/approvals.py`（`approve_ac`/`approve_go_live` 幂等/OTP/审计/锁顺序）、`v2/fde/api.py` `_engagement_lifecycle`/engagement_detail、`v2/portal/http_api.py` `engagement_view`/错误映射、`v2/fde/lifecycle.py`、`docs/fde-event-ledger-kernel.md` §8/§9、`tests/unit/test_fde_api.py`/`test_fde_lifecycle.py`/`test_portal_approvals.py`。

## 2. 契约

### A. 事件桥接（建议新模块 `v2/fde/portal_events.py` 或等价；只用于 Portal 新签认）
- 事件映射（`ApprovalRecord` → `append_event`）：
  * `event_type="signoff.recorded"`；`actor="portal"`；`occurred_at=rec.created_at`；
  * `scope="ac"`（rec.kind=="ac"）或 `"go_live"`（rec.kind=="go_live"）；
  * `target`：AC 用 `rec.subject_id`（ac_id）；Go-Live 用 `rec.step`（`business`/`risk`；每步各一条事件，便于区分两份票）；非空 string；不要改名/若你选别的稳定映射必须写文档/测试；
  * `decision=rec.decision`（approved/rejected）；`actor_email=rec.email`；`comment=rec.comment`（如空字符串可不传或传，保持一致）；
  * `evidence_ref=f"portal-approval:{rec.approval_id}"`（**幂等/追溯键**，用已允许的 evidence_ref 字段，不改事件内核 schema；不得放 raw token/OTP/密码）。
- **新记录才写**：`approve_ac` 新写入 ApprovalRecord 时写一条事件；`approve_go_live` 新写入时写一条事件（business/risk 各一条）。幂等重试（同 AC/当前快照/同 email+decision 返回旧记录；Go-Live 状态幂等返回旧记录？现有 go_live 可能先因为 already_approved 拒绝，需按现有语义）**不追加事件**；旧 ApprovalRecord/存量历史**不自动补录**（不要全量扫描旧 approvals 补写）。
- **重复防护/幂等**：桥接写前用 `load_events`（只读）扫描已存在 `signoff.recorded` 中 `evidence_ref` 等于本条 `portal-approval:<approval_id>` 的事件；已存在 → 视为已同步直接返回（不 append）；不存在 → `append_event` 追加。若同 approval_id 内容不同不应出现（ApprovalRecord append-only），安全报错。
- **失败/回滚语义（请按此实现并测试）**：新 ApprovalRecord 保存后立刻尝试写事件；若事件追加失败（如事件账损坏/IO/EventError），**不要返回成功**：删除刚创建的这一条新 ApprovalRecord 文件（仅本次新建的 approval_id；不得删旧记录/覆盖旧文件；不要 `_audit` 成功记录），然后抛出安全 `ApprovalError("event_log_error", ...)`（或等价 code；消息不含模板/正文/路径敏感/token）；对 Go-Live 注意 OTP 已消费不可恢复（文档/回执明确，失败后可重新申请 OTP）；写审计只在该 approval 与事件都成功后（如现有流程是在 `_save` 后 `_audit`，请调整为先保存+事件→成功→审计；失败删记录不写成功审计，可写一条安全 `approval_event_sync_failed` 审计吗？可选，若写必须不含 OTP/edit正文，建议不必写以免旧测试数审计变更；按现有测试兼容优先）。旧项目 legacy approval 不应被此回滚路径影响。
  * `ApprovalError("event_log_error")` 的 HTTP 映射：在现有 Portal 错误处理中映射为安全状态（建议 503 `event_log_error` 或现有 5xx 风格；不能 traceback/泄露异常消息）；更新/新增测试验证。
  * 若事件追加中途失败但已有部分行？`append_event` 写入是单行 fsync；桥接无需重写。若不慎出现 approval 无事件（极端 crash），文档说明可后续人工/对账处理；不自动补旧。
- 不改 `v2/fde/events.py` 内核（不改 hash/schema/错误语义）；不改 `ApprovalRecord` 结构/旧文件格式。
- 其他写入（CR 决定/证据/交接/phase）本单不接；在文档明确未接。

### B. 双投影安全选源 helper（建议 `v2/fde/portal_events.py` 或独立 module；纯读，不改文件/不创建 events.lock）
- 输入 `data_dir`, `engagement_id`, `legacy_stage`（或 engagement dict）；输出至少：
  ```
  {
    "selected": <lifecycle projection>,
    "source": "event_log" | "legacy_stage_mapping",
    "shadow": {
      "legacy": <legacy lifecycle projection>,
      "event_log": <event lifecycle projection or null>,
      "event_log_present": bool,
      "status": "event_log_selected" | "legacy_fallback" | "no_event_log" | "corrupt" | "mismatch" | "empty",
      "phase_match": bool,
      "event_phase": str, "legacy_phase": str,
      "error": "" / safe code
    }
  }
  ```
  （字段名可按实际实现调整但必须包含 selected/source/shadow legacy/event_log/status/phase_match；文档 + 测试固定。不要返回整份事件日志/未脱敏 payload 给客户。）
- 规则：
  * 无 events.jsonl → legacy selected（source=legacy_stage_mapping），status=no_event_log；**不要调用 load_events 以免创建 events.lock**。
  * events.jsonl 存在但空文件/0 事件 → legacy fallback，status=empty（不崩，不选 event_log）。
  * 事件账损坏/校验失败 → legacy fallback，status=corrupt，shadow.error 安全 code（不 500 崩客户 Portal；内部 shadow 可见损坏状态；不要静默假绿）。
  * 合法非空 → `events.project_events` 得 `internal_phase.key`，用 `lifecycle_for_phase(..., source="event_log")` 得 event lifecycle；legacy = `lifecycle_for(legacy_stage)`；`phase_match = event_phase == legacy_phase`。
  * `phase_match == true` → selected=event_log，source=event_log，status=event_log_selected；
  * `phase_match == false` → selected=legacy，source=legacy_stage_mapping，status=mismatch；shadow.event_log 保留以供内部对照；旧项目第一次新事件导致 event phase0 vs legacy 后续阶段 → 自然 mismatch → legacy 兜底，不跳段/不误显示。
  * 不比较/不要求 evidence/其他投影字段一致来选源（本单只 lifecycle 阶段；文档写清；event_reconcile 仍独立只读工具）。
- **接入**：
  * `v2/fde/api.py` `engagement_detail` 的 `lifecycle` 改为使用该 helper（返回 selected + source）；内部 detail 可新增顶层 `lifecycle_shadow`（不破坏原字段/shape 的旧消费者；或放合适字段并在文档/测试明确）；events 损坏不再在 internal API 抛 500（fallback legacy + shadow status corrupt）——如现有测试期望抛异常，请按新安全口径更新并在回执说明；不隐藏损坏（shadow 暴露）。
  * `v2/portal/http_api.py` `engagement_view` 的 `lifecycle` 用同一 helper（`eng_view`/published stage + engagement_id）；不改快照 payload/hash/发布逻辑；Portal 客户响应**不要暴露 shadow 详细事件 payload/内部错误堆栈**（可只暴露 selected lifecycle；shadow 只在内部 API/调试/测试中）；若当前响应没有 engagement_id 传入 helper，请从 route/data_dir 构造；保持响应现有顶层字段，尽量不新增客户敏感诊断（如要加只读 diagnostic 字段仅内部 API）。
  * FDE API 详情/gates/next_action 使用 `lifecycle` 的地方保持传入 selected；不破坏旧有 source=legacy_stage_mapping 行为在无事件/不一致时。
  * 不迁移旧数据、不自动创建 events 文件/锁/不写回；读路径只读。
- 文档 `docs/fde-event-ledger-portal.md`：范围、映射表、幂等/失败回滚、存量为不自动补录、双投影选源规则/状态含义、旧项目 case、未接范围（证据/CR/交接/phase/旧 histories）、如何对账（`scripts/fde_event_reconcile.py` 只读）、上游内核/回滚。更新 `docs/fde-event-ledger-kernel.md` 状态指针、`docs/fde-portal-runbook.md` 已知限制（事件账 AC/Go-Live 已写，其他未接；legacy 兼容仍在）、`docs/release-v0.1.0.md` v0.1.x 增补/known limitations。
- 测试 `tests/unit/test_portal_event_ledger.py`（新）至少覆盖：
  1. `approve_ac` 新 approved/rejected 写事件：event_type/scope/target/decision/actor_email/comment/evidence_ref/occurred_at/actor；`events.verify_events` 校验；`load_events` count；event action 后 `project_events` 合法；幂等重试不新增事件；改票/他人追加新增事件不同 approval_id/evidence_ref；旧 projects/旧 approval 不补录。
  2. `approve_go_live` business→risk 批准写两条事件（target business/risk；decision approved；evidence_ref 各自 approval_id）；reject 写 rejected 事件；OTP 失败/失败前校验失败不写事件；幂等/重复不会重复事件；verification chain valid。
  3. 失败回滚：事件账损坏或 monkeypatch append_event 抛错 → 新 ApprovalRecord 文件不残留、无成功审计；`ApprovalError` code event_log_error；HTTP map 安全（可用 real server 或 mapper unit）；Go-Live 失败后可重新申请 OTP 并成功（或用 test 确认行为文档；如 OTP 消费有特殊可说明）。
  4. 旧项目/新事件 + 双投影：无事件 legacy source/status no_event_log 不创建 events.lock；空/损坏/合法 phase match/mismatch/旧项目后续阶段首条新事件 → selection 正确；`v2/fde/api.py engagement_detail` lifecycle + shadow；Portal `engagement_view` lifecycle same selection & snapshot payload/hash 不变；不写回/不迁移。
  5. 读 helper 不修改 events/approval 文件字节。
- 回归：`tests/unit/test_portal_approvals.py`、`test_portal_http.py`、`test_fde_api.py`、`test_fde_lifecycle.py`、`test_fde_events.py`、`test_fde_event_reconcile.py`、`test_portal_otp_delivery.py`、`test_portal_releases.py`、`test_fde_gates_ui.py` 等；若更新旧测试只按新行为/安全断言，不弱化。
- 文档/回执不写真实 token/OTP/密码/个人数据；测试 fixture 只用合成 email（如 `reviewer@example.test`）。

## 3. 验收判据

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新事件桥接/双投影测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_event_ledger.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 审批/HTTP 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py tests/unit/test_portal_otp_delivery.py tests/unit/test_portal_releases.py -q -p no:cacheprovider` | 全绿 |
| 3 | FDE API/生命周期/事件回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_api.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_events.py tests/unit/test_fde_event_reconcile.py tests/unit/test_fde_gates_ui.py -q -p no:cacheprovider` | 全绿 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall; git diff --check` | 仅 Boundary + 既有 receipts；无空白错误 |

## 4. 禁区

- 不 commit/push/tag；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts；不读 `var/secrets`。
- 不改 `v2/fde/events.py` 内核 schema/hash/错误语义；不改 Template Catalog/UI/Console/旧数据/旧 ApprovalRecord/快照哈希/发布逻辑；不自动补录旧 approvals/不迁移旧数据；不绕过 token/OTP/CSRF/self-approval/防重复；不写 raw token/OTP/密码/个人真实数据进事件/日志/回执；不把事件失败伪装成功；不静默掩盖损坏（shadow 可见/安全错误）；不声称证据/CR/交接/phase 已接入。
## 5. 回滚

回退 Boundary 到 `7382be0` 并删新增文件/测试/回执；已写入的新事件/审批文件保留不回滚（append-only），旧数据未迁移；文档说明回滚不删事件账。
## 6. 回执要求

写 `.handoff/outbox/RESULT-118.md`：改了哪些文件、事件映射/幂等/失败回滚/双投影选源规则、§3 真实完整输出、修复前会红理由（旧 HEAD 无事件写入/无不安全选源保护）、未接范围、下次第一件事。禁止写 raw token/OTP/密码/真实凭据。
