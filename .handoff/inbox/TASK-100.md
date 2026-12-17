# TASK-100　岗位能力验收矩阵与交接备份/恢复演练契约（纯内核）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：新能力/交接 134 passed；FDE 回归 257 passed） |
| **_Boundary:**（只许动） | `v2/fde/capability_matrix.py`（新增）、`v2/fde/handover_drill.py`（新增）、`tests/unit/test_fde_capability_handover.py`（新增）、`docs/fde-capability-handover-contract.md`（新增）、`.handoff/outbox/RESULT-100.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `fdc4a99`；用户批准按计划逐项补完；TASK-097/098/099 已验收 |
| **_Commit:_**（对应提交） | 6a5d591 |

## 1. 目标

把课程最后两条可落地方法补齐为自包含纯内核：
- **岗位能力验收矩阵**：按角色记录能力测试与阴性对照；全部能力 `passed=True` 且每个角色至少一个通过能力才 `ready`。不绑定短视频角色，通用供 FDE AgentCard/Capability Pack 使用。
- **交接备份/恢复演练契约**：客户操作者亲手演练 `use/troubleshoot/restore/train` 四动作，提供备份/恢复/交付清单引用、证据引用，并声明恢复已验证、凭据已轮换；全过才 `ready_for_handover`。只校验结构化契约，不执行真实备份/恢复、不接触密钥。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `fdc4a99`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只新增 Boundary；纯标准库；不改旧模块/API/store/events/Portal/前端/旧测试/旧数据；不落盘、无 CLI。

### A. `v2/fde/capability_matrix.py`

1. `CapabilityError(Exception)`（code="invalid"）；常量 `CAPABILITY_CHECKS = ("single_task","batch_task","negative_control","artifact_trace","human_review")`。
2. `validate_matrix(data)` 输入：
```
{
 "format_version": 1, "engagement_id": "e1", "version": 1,
 "roles": [
   {"role": "builder",
    "capabilities": [
      {"capability":"index_review", "test_id":"cap-1",
       "checks":["single_task","negative_control","artifact_trace"],
       "input_ref":"fixture:...", "expected_ref":"...", "observed_ref":"...",
       "negative_control_ref":"neg:...", "reviewer":"reviewer@local", "passed":true}
    ]}
 ]
}
```
   - 顶层 format_version==1、engagement_id 非空 str、version 正整数（bool 不算）、roles 非空 list；
   - role：role 非空 str、capabilities 非空 list、role 不重复；
   - capability：capability/test_id/input_ref/expected_ref/observed_ref/negative_control_ref/reviewer 全非空 str；test_id 全局唯一；`checks` 非空 list[str] 元素非空、属于 CAPABILITY_CHECKS、无重复；`passed` 是 bool；未知 extra 可忽略；坏类型/缺失/空串 → `CapabilityError("invalid")`（消息带字段路径，不吐大段正文）。
3. `evaluate_matrix(data) -> dict`（先 validate；纯函数/确定性/不改输入）：
```
{"ready":bool,"blocked_reasons":[...固定顺序],"role_count":int,"capability_count":int,
 "passed_count":int,"failed_capabilities":[{"role","capability","test_id"}...],
 "roles_without_passing":[role,...]}
```
   - 按输入 roles/capabilities 顺序：每个 `passed is False` → blocker `capability_failed:<role>:<capability>:<test_id>` 并列入 failed_capabilities；某 role 没有任何 passed capability → 追加 blocker `role_without_passing:<role>` 并列入 roles_without_passing；
   - `ready = len(blocked_reasons)==0`；全部 passed true 时 ready true/blockers []。
4. `__all__` 导出异常/常量/函数。

### B. `v2/fde/handover_drill.py`

5. `HandoverError(Exception)`（code="invalid"）；`HANDOVER_ACTIONS=("use","troubleshoot","restore","train")`。
6. `validate_handover_drill(data)` 输入：
```
{
 "format_version":1,"engagement_id":"e1","version":1,
 "operator":"客户运维-角色/姓名",
 "performed":["use","troubleshoot","restore","train"],
 "backup_ref":"...","restore_ref":"...","solution_manifest_ref":"...",
 "evidence_refs":["..."],
 "restore_verified":true,"secrets_rotated":true,
 "verified_by":"fde@local","verified_at":"2026-12-17T..."
}
```
   - format_version==1；engagement_id/operator/verified_by/verified_at 非空 str；version 正整数（bool 不算）；
   - performed：list[str]、元素属于 HANDOVER_ACTIONS、不得重复、可为子集但非空（空 list 结构性允许？固定：非空 list）；未知/重复/非 str → invalid；
   - backup_ref/restore_ref/solution_manifest_ref 必须是 str 且 key 存在（允许空串，由 gate 报 missing）；evidence_refs 是 list[str]，元素非空（允许空 list，由 gate 报 missing）；
   - restore_verified/secrets_rotated 是 bool；未知 extra 忽略；坏类型/缺字段 → HandoverError("invalid")。
7. `evaluate_handover_drill(data) -> dict`（先 validate；纯函数）：
```
{"ready_for_handover":bool,"blocked_reasons":[固定顺序],"missing_actions":[...],
 "performed":[...],"operator":str,"evidence_count":int}
```
   blockers 顺序：
   - 缺每个动作按 HANDOVER_ACTIONS 顺序 → `missing_action:<action>`；
   - backup_ref 空/全空白 → `backup_ref_missing`；restore_ref 空 → `restore_ref_missing`；solution_manifest_ref 空 → `solution_manifest_ref_missing`；evidence_refs 空 → `evidence_refs_missing`（非空元素已由 validate 保证）；
   - restore_verified False → `restore_not_verified`；secrets_rotated False → `secrets_not_rotated`。
   `ready_for_handover = len(blocked_reasons)==0`；不检查引用真实存在/不读文件/不执行备份恢复。
8. `__all__` 导出。

### C. `tests/unit/test_fde_capability_handover.py`

9. 覆盖：
   - capability_matrix：合法两角色多能力 → validate 通过、gate ready true、counts、failed/roles_without空；任一 passed false → ready false、精确 blocker、failed项；某角色全失败 → `role_without_passing:<role>`（即使另一角色全通过仍 false）；多失败顺序固定；重复 role、重复 test_id（跨角色）、空 roles/空 capabilities、checks 空/未知/重复/非 str、缺任一 ref/reviewer/negative_control_ref/空串、passed 非 bool、坏 format/version/engagement_id → CapabilityError invalid；不修改输入/deepcopy 一致、deterministic；extra 忽略。
   - handover_drill：合法全动作 → ready true/blockers[]/missing_actions[]/operator/evidence_count；逐项缺动作 blocker 与 missing_actions 顺序；refs 各自空字符串 blocker；evidence_refs 空 blocker；restore_verified False/secrets_rotated False；组合 blocker 顺序固定；validate 拒重复/未知动作/非 list/非 str/空 evidence 元素/坏 bool/坏 version/format/空 operator/verified_by/verified_at；refs 允许空字符串通过 validate 但 gate 阻塞；不修改输入/deterministic；extra 忽略。
   - 两模块静态无 DB/网络/subprocess/I/O，旧测试全绿。
### D. 文档 `docs/fde-capability-handover-contract.md`

10. 说明课程来源（岗位能力逐项测试、交接四动作与备份恢复演练）、本契约落点（纯内核，未接 API/存储/事件账/实际备份）；schema/门禁/错误码；不执行真实备份恢复/不保存密钥；后续计划：与 Discovery 同风格持久化/CLI、接入 Handover/Evidence/GoLive 门与 SolutionManifest；不冒充真实演练通过。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新能力/交接契约测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_capability_handover.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_discovery.py tests/unit/test_fde_events.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改旧 modules/API/store/events/Portal/前端/旧测试；不实际执行备份/恢复/不接触密钥；不落盘；不把未齐全的演练/能力算 ready；不编造证据；不写 raw token/OTP/key。

## 5. 回滚

删除新增模块/测试/文档/回执；无旧行为影响。

## 6. 回执要求

写 `.handoff/outbox/RESULT-100.md`：探针/基线、新增文件+校验/门禁规则、§3 真实完整输出、新测试与修复前会红理由、未接边界/遗留、下次第一件事。禁止写 raw token/OTP/key。
