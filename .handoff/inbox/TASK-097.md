# TASK-097　Discovery 契约内核：五份进场地图 / PSF / 结果指标 / 证据分层门禁

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：Discovery 120 passed；FDE 回归 314 passed） |
| **_Boundary:**（只许动） | `v2/fde/discovery.py`（新增）、`tests/unit/test_fde_discovery.py`（新增）、`docs/fde-discovery-contract.md`（新增）、`.handoff/outbox/RESULT-097.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得连任何数据库 |
| **_Depends:_**（依赖） | 当前 HEAD `99967ee`；用户要求按课程启发计划开始逐项补完；D-003/D-005/D-029/D-035/D-043 |
| **_Commit:_**（对应提交） | 8aedd18 |

## 1. 目标

把课程中 FDE 发现阶段的硬方法落成**纯 Domain 契约 + 可测试门禁**（本单不接 API/store/Portal/事件账，先钉内核）：
- Brief/ARD 前必须有五份进场地图：干系人、业务流程、系统与数据、风险与权限、价值与决策；
- 干系人必须含：业务负责人（business_owner）、真实使用者（real_user）、数据解释/责任人（data_owner）、最终裁决人（decision_maker）；
- PSF：具体 / 值钱 / 可行 + AI 适用性判断；可行性任一项 false 或 AI 不适用即阻塞；
- 结果约定：至少一条指标，每条含名称/基线/目标/数据源/统计窗口/裁决人；必须有停止条件、暂停条件（暂定可空但结构需要；停止条件非空为 gate 硬条件）；
- 证据分层门：**PoC → MVD → Shadow → Production 累积**；MVD/Shadow/Production 只接受 `source=="real"` 的有效证据，`synthetic`/`desensitized_replay` 不能通过；PoC 可接受 synthetic。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `99967ee`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只新增 Boundary；纯标准库；不改旧 `models.py`/`store.py`/`api.py`/Portal/前端/旧测试/旧数据。

### A. 新模块 `v2/fde/discovery.py`

1. 常量与异常：
   - `DiscoveryError(Exception)`，消息清晰，带 `code` 为 `"invalid"` 或按需；不写敏感内容。
   - `STAKEHOLDER_ROLES = ("business_owner","real_user","data_owner","it_system","risk_security","decision_maker","other")`；
   - `REQUIRED_STAKEHOLDER_ROLES = ("business_owner","real_user","data_owner","decision_maker")`（按此固定顺序）；
   - `DATA_LEVELS` 可直接复用 `v2.fde.models.DATA_LEVELS`（L1/L2/L3）；
   - `FEASIBILITY_KEYS = ("data","technology","system","security","people","time")`；
   - `EVIDENCE_TIERS = ("poc","mvd","shadow","production")`；`EVIDENCE_SOURCES = ("synthetic","desensitized_replay","real")`；
   - `AI_FIT_VALUES = ("suitable","not_suitable")`。
2. `validate_brief(data) -> None`（或返回归一化 dict，但必须严格校验；失败抛 `DiscoveryError("invalid")`）：
   输入为 JSON 可序列化 dict：
   ```
   {
     "format_version": 1,
     "engagement_id": "e1",
     "version": 1,
     "problem": {"statement","target_user","task","frequency","consequence"}  # 全非空 str
     "maps": {
       "stakeholders": [{"role": <STAKEHOLDER_ROLES>, "name": nonempty, "responsibility": nonempty}, ...],
       "process": {"steps": [str,...], "exceptions": [str,...], "pain_points": [str,...]},
       "systems_data": {
         "systems": [{"name": nonempty, "interface": nonempty, "owner": nonempty}, ...],
         "data_sources": [{"name": nonempty, "authoritative": bool, "fields": [str,...], "quality": nonempty, "access_owner": nonempty, "update_mode": nonempty}, ...]
       },
       "risk_permissions": {"data_level": "L1|L2|L3", "allowed_scope": nonempty, "prohibited": [str,...], "human_review": nonempty, "rollback": nonempty},
       "value_decision": {
         "metrics": [{"name","baseline","target","source","window","decision_owner"} 全非空 str/int/float（bool 不算数字；name 唯一）, ...],
         "decision_owner": nonempty, "continue_criteria": [str,...], "stop_conditions": [str,...], "pause_conditions": [str,...]
       }
     },
     "psf": {
       "specific": {"who","task","frequency","consequence"} 全非空 str,
       "valuable": {"time","quality","revenue","risk","adoption"} 5 个 key 都必须是 str（可为空，但 gate 要求至少一个非空）,
       "feasible": {"data","technology","system","security","people","time"} 全是 bool（6 个 key 必须齐）,
       "ai_fit": "suitable"|"not_suitable", "ai_fit_reason": nonempty str
     }
   }
   ```
   - 顶层未知键可忽略（向前兼容）；各对象/list 类型严格，字段缺失/类型错误/string 全空白/重复 metric name/非法 `data_level`/非法 `ai_fit`/feasible 缺 key → `DiscoveryError("invalid")`；错误 message 指明字段路径但不吐整段敏感正文。
   - `engagement_id` 非空 str；`version` 是 int>=1（bool 不算）；`format_version==1`。
   - `stakeholders` 可以有多人同 role；不因缺必需 role 在 `validate_brief` 报 invalid（这是 gate blocker）；但 role 本身必须合法。
   - 列表元素为 str 的字段拒绝非 str；空列表结构合法（由 gate 决定）。
3. `evaluate_brief_gate(brief) -> dict`（先 `validate_brief`；纯函数、JSON 可序列化、不改输入）：
   返回固定字段：
   ```
   {
     "ready_for_ard": bool,
     "blocked_reasons": [按固定顺序],
     "stakeholder_roles_present": [...],
     "missing_required_roles": [...],
     "outcome_metrics_count": int,
     "psf": {"specific": bool, "valuable": bool, "feasible": bool, "ai_fit": bool}  # 各自通过与否，
     "psf_feasibility_failed": [false 的 key，按 FEASIBILITY_KEYS 顺序]
   }
   ```
   blockers 规则（顺序固定，至少含）：
   - 每个缺的必需干系人 role → `stakeholder_missing:<role>`（按 REQUIRED_STAKEHOLDER_ROLES 顺序）；
   - process.steps 全空 → `process_steps_missing`；
   - systems 为空 → `systems_missing`；
   - 没有 authoritative==True 的 data_source → `authoritative_data_source_missing`；
   - metrics 为空 → `outcome_metrics_missing`；
   - stop_conditions 为空 → `stop_conditions_missing`；
   - `psf.valuable` 全为空字符串 → `psf_valuable_missing`（`specific` 已在 validate 全非空，psf.specific 通过）；
   - 每个 feasible false → `psf_feasibility_false:<key>`（按 FEASIBILITY_KEYS）；
   - ai_fit=="not_suitable" → `psf_ai_not_suitable`；
   - `ready_for_ard = len(blocked_reasons)==0`。
   - `psf` 汇总：specific=validate通过固定 True？可按字段全非空计算；valuable=有至少一项非空；feasible=所有 6 为 True；ai_fit=(ai_fit=="suitable")。
4. `evaluate_evidence_gate(claims, target) -> dict`：
   - `claims`: list[dict]，每项字段：`tier` ∈ EVIDENCE_TIERS、`source` ∈ EVIDENCE_SOURCES、`valid` bool、`ref` 非空 str、可选 `note` str；未知 extra 可忽略；坏形状/非 list/未知 tier/source/valid 非 bool/ref 空 → `DiscoveryError("invalid")`。
   - `target` ∈ EVIDENCE_TIERS，否则 `DiscoveryError("invalid")`；
   - 累积 required tiers = `EVIDENCE_TIERS[:index(target)+1]`（poc; poc+mvd; poc+mvd+shadow; 全部）；
   - 接受规则：`valid is True`，且 `tier=="poc"` 时任何 source 都可；**`mvd`/`shadow`/`production` 必须 `source=="real"`**；desensitized_replay、synthetic 不能充当这些层的通过证据；
   - 返回：
     ```
     {"target": target, "gate_satisfied": bool, "required_tiers":[...],
      "accepted_by_tier": {"poc":[...refs...], ...} (仅被接受的? 或所有 tier list),
      "missing": [尚无被接受证据的 required tier，按顺序],
      "rejected_claims": [{"tier","source","ref","reason"}]}
     ```
     accepted_by_tier 至少列出每个 required tier 被接受 refs（没有则空 list）；rejected 每项只含 tier/source/ref/reason（reason 如 `invalid`/`source_not_real_for_tier`/`not_required`? 只列目标 required 内的 rejected，或所有 claims 内 invalid/rejected；规则写清、测试固定）。建议：对不在 required tiers 的 claim 不参与判定（可忽略，不列入 rejected）；required tier 内 valid=False → reason `invalid`；valid=True 但 tier!="poc" 且 source!="real" → `source_not_real_for_tier`。
   - 纯函数不改输入、确定性；`gate_satisfied = not missing and...`（ignored claims outside tiers don't matter）；重复 claims 去重 refs 保序。
5. `__all__` 导出常量/异常/函数。

### B. 新测试 `tests/unit/test_fde_discovery.py`

6. 构造一个合法合成 brief helper；覆盖：
   - 合法 brief：validate 通过；gate `ready_for_ard True`、blockers []、missing roles []、metrics_count 正确、psf 全 True；重复调用 deterministic、不修改输入（deepcopy 比较）。
   - validate invalid 场景至少：非 dict、format_version!=1、version 0/bool、空 engagement_id、缺 problem 字段/空白、stakeholders 非 list/坏 role/缺 name、process 非对象/steps 含非 str、systems/data_sources 字段缺失或坏 bool/空 quality/access_owner/update_mode、risk data_level 非法、allowed_scope/human_review/rollback 空、metrics 非 list/缺字段/bool 当 baseline/重复 name、stop_conditions 非 list、psf specific 缺/空、valuable 非 str、feasible 缺 key/非 bool、ai_fit 非法、reason 空。每种 `DiscoveryError("invalid")`（或 code 属性）不崩。
   - gate blockers 逐项：缺 business_owner/real_user/data_owner/decision_maker（顺序符合 REQUIRED_* 顺序）；steps 空；systems 空；无 authoritative source；metrics 空；stop_conditions 空；valuable 全空；每个 feasible false key（及多个 false 顺序）；ai_fit not_suitable。验证只含该 blocker、其他正常；ready false；添加后恢复 true（至少核心几项）。
   - evidence gate：poc synthetic valid → target poc satisfied；target mvd missing mvd；无 poc 仅 mvd real → missing poc（累积）；poc synthetic + mvd real → mvd satisfied；mvd synthetic/desensitized → rejected reason source_not_real_for_tier 且 missing mvd；shadow 需 poc+mvd+shadow 全 real（除 poc）；production 需全部；invalid claim 被 rejected `invalid`；target 未知/claims 非 list/坏 tier/source/valid/ref → DiscoveryError；不修改输入、去重 refs/顺序。
   - 静态：模块标准库、无 DB/网络/subprocess；旧测试全绿。

### C. 文档 `docs/fde-discovery-contract.md`

7. 简明设计说明：课程来源（FDE工程师训练营的进场地图/PSF/目标约定/PoC vs MVD）→本项目落点（Brief/ARD 前门禁内核，不改旧 schema/API 未接）；五份地图和必填干系人；PSF 与可行性/AI 适用；结果指标/裁决人/停止条件；证据分层累积与 real-only 规则；`validate_brief`/`evaluate_brief_gate`/`evaluate_evidence_gate` 输入输出；当前未集成/未落盘，后续计划（持久化/CLI/API/事件账）。不夸大课程是官方规范；明确这是可配置内部契约。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 Discovery 契约测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_discovery.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_index_review.py tests/unit/test_fde_events.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改旧 `models.py`/`store.py`/API/Portal/前端/旧测试/旧数据；本单不落盘、不改事件账；不把合成/脱敏证据标为 real 或允许通过 MVD/Shadow；不降低现有安全/审批规则；不写 raw token/OTP/key；不把课程内容当权威/抄工具提示词。

## 5. 回滚

删除新增模块/测试/文档/回执；无旧行为影响。

## 6. 回执要求

写 `.handoff/outbox/RESULT-097.md`：探针/基线、新增文件+关键校验/门禁规则、§3 命令真实完整输出、新测试与修复前会红理由、未接边界/遗留、下次第一件事。禁止写 raw token/OTP/key。
