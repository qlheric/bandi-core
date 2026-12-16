# TASK-093　D-002/D-039：append-only 事件账 + 阶段/证据投影内核

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：事件账 93 passed；FDE 回归 140 passed） |
| **_Boundary:**（只许动） | `v2/fde/events.py`（新增）、`tests/unit/test_fde_events.py`（新增）、`docs/fde-event-ledger-kernel.md`（新增）、`.handoff/outbox/RESULT-093.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `b44d392`；D-002/D-039/D-043 已 ACCEPTED；TASK-089 生命周期投影已验收 |
| **_Commit:_**（对应提交） | 6926888 |

## 1. 目标

为后续彻底替代旧 `stage` 字段打下**独立内核**：每个 Engagement 一条只追加、哈希链保护的事件账（JSONL），以及从事件确定推导阶段/客户步与证据状态的只读投影。
本单不做旧数据迁移、不改 `models.py`/`store.py`/Portal/API/前端；新内核独立可测试。目标事件源：`signoff.recorded`（D-002/D-043）、`evidence.recorded`/`evidence.invalidated`（D-039，证据不删除只失效）。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `b44d392`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只新增 Boundary 文件；纯标准库；不触碰现有对象/业务/API/Portal/旧测试。日志/投影/错误不写 raw token/OTP/key/敏感客户正文；payload 只存结构化引用/标识。

### A. `v2/fde/events.py`

1. 路径与存储：
   - `event_log_path(data_dir, engagement_id) -> Path`：必须复用 `fde_store.engagement_dir` 的安全 id 规则；日志 `<data_dir>/fde/engagements/<eid>/events.jsonl`；不得把 id 直接拼未校验路径。
   - 只追加：每条事件一行 UTF-8 JSON（`ensure_ascii=False, separators=(",",":")` 或稳定写法）；新事件只 append（`open("a", encoding="utf-8", newline="\n")` + flush/fsync 可选）；**绝不重写/截断/删除旧行**。
   - 跨进程安全：模块级 `threading.RLock` + 跨进程文件锁（标准库；可参考 `v2/portal/store.py` 的 msvcrt/fcntl 写法，锁文件 `<...>/events.lock`）；`append_event` 在锁内读全量校验→计算→append；并发 append 不产生交错/重复 sequence/断链。
   - 读文件缺失（合法 Engagement 尚无事件）→ 空列表；空行/坏 JSON/尾行截断/非对象/未知字段/链断/序号不连续/重复/超长异常 payload → `EventLogError`（fail-closed，不静默跳过）；`append_event` 遇到损坏日志必须拒绝写入（不覆盖/不修复）。
2. 事件记录结构（每行）：
   ```
   {"sequence": 1, "event_id": "evt_<hex>", "engagement_id": "e1", "event_type": "...",
    "actor": "fde@local", "occurred_at": "2026-12-17T...+00:00", "payload": {...},
    "prev_hash": "<64hex or 64 zeros for first>", "hash": "<64hex>"}
   ```
   - `sequence` 从 1 连续递增；`event_id` 唯一（`evt_` + uuid4 hex 或 secrets，足够随机）。
   - `hash = sha256(canonical_json(event_without_hash, sort_keys=True, ensure_ascii=False, separators=(",",":")))` 的 hex；`prev_hash` 指向上一条 `hash`，第一条用 64 个 `"0"`；`verify` 重算并与链/prev 比对。
   - `occurred_at` 默认 UTC iso（`datetime.now(timezone.utc).isoformat()`）；允许传入确定值（测试冻结）；必须能被 `datetime.fromisoformat` 解析；actor 非空 str。
3. 事件类型与 payload 校验（最小集合）：
   - **`signoff.recorded`**：payload 必须有 `scope` ∈ `{"phase","ac","go_live","handover"}`、`target` 非空 str、`decision` ∈ `{"approved","rejected"}`；可选 `actor_email` 非空 str/`comment` str/`evidence_ref` str（不存敏感正文？comment 可短文本，允许但校验 str）。
        * 仅 `scope=="phase"` 且 `decision=="approved"` 可推进阶段：`target` 必须等于当前内部段的下一个（`INTERNAL_PHASES` 顺序 next key）；否则 `EventError("phase_out_of_order", ...)`；不允许跳过/回退/重复进入（重复当前段也是 out_of_order）；阶段只前进，不能通过事件回退（回退需新事件类型/后续设计，不在本单）。
        * `scope=="phase"` 且 `decision=="rejected"`：记录签认历史，不推进阶段；target 仍须为合法 phase key；
        * 非 phase 的签认只记录，不改变阶段（内核不实现 AC/GoLive 语义解析；后续投影再消费）。
   - **`evidence.recorded`**：payload 必须有 `evidence_id`（安全 id 非空）、`ac_ids`（非空 list[str] 去重保序、每个非空）、`kind`（非空）、`ref`（非空）、可选 `sha256` str、`visibility` ∈ `{"internal","client"}` 缺省 `"internal"`；重复 `evidence_id`（无论是否已 invalidated）→ `EventError("duplicate_evidence", ...)`。
   - **`evidence.invalidated`**：payload 必须有 `evidence_id`（必须已 recorded 且尚未 invalidated）、`reason`（非空 str）、`invalidated_by`（非空 str）；投影标记该证据 invalidated（保留记录），重复失效/未知 id → `EventError`。
   - 未知 `event_type` → `EventError("unknown_event_type", ...)`（不写入）；payload 必须是 JSON 对象（dict）。
   - 错误类 `EventLogError(PortalError?)` 或独立 `FDE` 错误：至少 `EventLogError` 与 `EventError`（可继承）；导出 `__all__`；错误 message 不写敏感内容。
4. 公共 API（名称可微调但契约测试固定）：
   - `append_event(data_dir, engagement_id, event_type, payload, *, actor="fde@local", occurred_at=None) -> dict`：先 `fde_store.load_engagement` 校验存在（不存在/非法 → `EventError("not_found")`，不建目录/文件）；在锁内 `load_events` 验证现有账（损坏→拒写）；用当前投影验证本事件（非法→不写）；构造记录并 append；返回新事件 dict。
   - `load_events(data_dir, engagement_id) -> list[dict]`：校验 Engagement 存在/合法；逐行解析+结构校验+哈希链校验（含 sequence/prev_hash/hash/event_id/engagement_id）；损坏→`EventLogError`（不抛裸 JSONDecodeError/KeyError）；合法空账→[]；返回事件列表（每项 dict）。
   - `project_events(engagement_id, events) -> dict`（纯函数，也可选 `project_engagement(data_dir, engagement_id)` 便捷）：
       * 初始 `internal_phase=phase0`、`customer_step=requirements`（用 `v2/fde/lifecycle.py` 常量/映射；phase→customer 映射：phase0/phase1→requirements、phase2→poc、phase3→privatization、phase4→handover；阶段推进按 `INTERNAL_PHASES` 顺序）。
       * 输出 JSON 可序列化：
         ```
         {
           "engagement_id": eid,
           "source": "event_log",
           "internal_phase": {"key":"phaseN","label":...,"short":...},
           "customer_step": {"key":"...","label":...,"short":...},
           "phase_index": N,
           "evidence": { "<evidence_id>": {"evidence_id","ac_ids":[...],"kind","ref","sha256","visibility","valid":true/false,"recorded_sequence":seq,"invalidated_by":"","invalidated_at":"","invalidation_reason":""} },
           "evidence_count": total, "valid_evidence_count": valid,
           "signoff_count": total_signoff_events,
           "last_sequence": n, "last_hash": "<last hash or zeros>"
         }
         ```
         证据 dict 保留被 invalidated 的条目（valid=false，不删除）；`project_events` 也校验事件顺序/类型/payload（不信任外部传入 list），失败抛 `EventError`/`EventLogError`。
       * `project_engagement(data_dir, engagement_id)` = load_events + project_events。
   - `verify_events(events, engagement_id=None) -> bool` 或 `load_events` 内部验证；至少提供损坏检测的公开方式/测试能观测；`project_events` 需拒绝篡改/乱序（可以调用验证）。
5. 阶段推进依赖事件，不手改：append 只接受合法下一段签认；不回退/不跳段；拒绝的签认可记录但不推进；投影 `source="event_log"`（与 TASK-089 的 `legacy_stage_mapping` 区分）。不改 `models.Engagement.stage`。

### B. 新测试 `tests/unit/test_fde_events.py`

6. 必须覆盖（真实读/写 tmp_path，不 mock 核心）：
   - `append_event` 首个事件（seq1/prev zeros/64hex hash/唯一 id/occurred_at 确定）；第二/第三事件 prev 链、hash 验证；`load_events` 返回一致；换行/UTF-8 中文正常。
   - 阶段：初始 projection phase0/requirements；phase0→phase1 approved 成功（customer 仍 requirements），phase1→phase2（customer poc），phase2→phase3（privatization），phase3→phase4（handover）；approve 跳过/回退/重复/未知 target/非法 decision/非法 scope → 拒绝且日志未变（计数/字节不变）；rejected 签认记录但不推进；ac/go_live/handover 签认只记签认不改 phase。
   - 证据：recorded 默认 internal、client 可选、ac_ids 去重校验；重复 evidence_id 拒绝；invalidated 后 `valid=false` 保留记录且 valid_evidence_count 下降、evidence_count 不变、invalidated_by/at/reason 正确；重复失效/未知 id 拒绝；再 recorded 同 id 仍拒绝。
   - 篡改/损坏检测：修改某行 payload/event_id/prev_hash/hash/sequence、删除中间行、交换两行、追加假行、截断末行、坏 JSON/空行/非对象 → `load_events` 抛 `EventLogError`；发现损坏后 `append_event` 必须拒绝且原文件字节不变；未知 event_type/payload 非 dict 不写。
   - Engagement：不存在/路径穿越 id → not_found/错误且不建目录/events.jsonl；已有 e1 文件其他数据不被触碰。
   - 并发：多线程并发 append 20 条（如新增 20 个不同 evidence 或合法签认）最终 seq 1..N 连续、链完整、无半行/JSON 损坏；可加跨进程锁存在性检查（至少线程测试）。
   - 确定性投影：同一 logs 重复 project 相等；`project_engagement` 与 load+project 一致；返回字典 JSON 可序列化；没有修改日志文件（只读投影）。
7. 旧测试全绿（尤其 `test_fde_lifecycle.py`；新模块不改旧行为）。

### C. 文档 `docs/fde-event-ledger-kernel.md`

8. 简短设计说明：D-002/D-039 意图、文件路径/行结构/哈希链/append-only 与并发锁、事件类型/阶段推进规则、证据失效不删除、投影输出、当前边界（独立内核尚未接入旧 `stage`/Portal approval 数据；不做旧数据迁移；哈希链不能防整文件回滚/截尾+外部锚定，后续考虑锚点/检查点；旧 stage 仍 legacy 映射）。迁移建议（先读旧 stage/approvals 生成迁移事件或保留只读兼容，后续单）。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新事件账/投影测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_events.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE 既有回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_index_review.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `models.py`/`store.py`/旧数据/API/前端/Portal；不做迁移、不手改旧 stage；不删除/覆盖旧事件行；不忽略损坏/篡改；不引入第三方依赖；不把事件日志当客户可见/不写审计（本内核独立）。
- 不写 raw token/OTP/key/敏感客户正文到 payload/日志/错误/测试输出。

## 5. 回滚

删除新增模块/测试/文档与回执；无现有数据/代码路径影响。

## 6. 回执要求

写 `.handoff/outbox/RESULT-093.md`：探针/基线、新增文件+关键记录结构/哈希/锁/事件规则、§3 命令真实完整输出、新测试与修复前会红理由、设计边界/迁移后续、下次第一件事。禁止写 raw token/OTP/key。
