# TASK-105　Template Catalog 复用证据与产品回流契约（纯内核）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：模板目录契约 100 passed；FDE 回归 399 passed） |
| **_Boundary:**（只许动） | `v2/fde/template_catalog.py`（新增）、`tests/unit/test_fde_template_catalog.py`（新增）、`docs/fde-template-catalog-contract.md`（新增）、`.handoff/outbox/RESULT-105.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `1c79e50`；TASK-104 已验收；D-048/D-049 Template Catalog 三分级 |
| **_Commit:_**（对应提交） | 6002e73 |

## 1. 目标

按课程最后一条产品化方法（“只有跨客户重复出现、长期收益大于维护成本、业务人员能用的能力才值得产品化”）落一份自包含**纯契约**：
- 模板分级：`pattern`（模式）/`accelerator`（加速器）/`certified_solution`（认证方案），只有更高等级需要更严格复用证据；
- 必须含 owner/version/measured_at/limitations/evaluation_ref/upgrade_policy/deprecation_policy 等治理字段；
- 复用证据按 `engagement_id`/`customer_ref` 记录，每条需 `success`/`evidence_ref`/`verified_by`；`accelerator` 至少 1 条成功复用 + 产品回流引用，`certified_solution` 至少 2 条成功复用且来自 **2 个不同客户** + 产品回流引用；不满足返回稳定 blockers；不自动认证/不接触真实客户数据/不落盘。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `1c79e50`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只新增 Boundary 文件；纯标准库；不改旧 models/store/API/events/Portal/前端/旧测试/旧数据；不落盘；不调用外部服务。

### A. 新模块 `v2/fde/template_catalog.py`

1. 异常 `TemplateCatalogError(Exception)`（code="invalid"）；常量：
   - `TEMPLATE_LEVELS = ("pattern","accelerator","certified_solution")`
   - `MIN_SUCCESSFUL_REUSES = {"pattern":0,"accelerator":1,"certified_solution":2}`
   - `MIN_DISTINCT_CUSTOMERS = {"pattern":0,"accelerator":1,"certified_solution":2}`（或等价，按下面规则）
2. `validate_template(data)`（dict）：
   ```
   {
     "format_version": 1,
     "template_id": "tpl-...", "name": "...",
     "level": "pattern"|"accelerator"|"certified_solution",
     "owner": "product-owner@local", "version": "1.0.0",
     "measured_at": "2026-12-17",          # 非空 str（ISO 日期/时间格式可解析；不猜时区）
     "limitations": ["..."],               # 非空 list[str]，元素非空、无重复？可去重/拒绝
     "evaluation_ref": "...", "upgrade_policy": "...", "deprecation_policy": "...",
     "product_feedback": {
       "knowledge_refs": ["..."], "component_refs": ["..."], "lesson_refs": ["..."]
     },
     "reuse_evidence": [
       {"engagement_id":"e1", "customer_ref":"cust-a", "success":true,
        "evidence_ref":"ev:...", "verified_by":"reviewer@local", "notes":""}
     ]
   }
   ```
   - 顶层 format_version==1；template_id/name/owner/version/measured_at/evaluation_ref/upgrade_policy/deprecation_policy 非空 str；level ∈ TEMPLATE_LEVELS；
   - measured_at 必须是可解析的 ISO 日期或日期时间字符串（`datetime.fromisoformat` 可解析；空/非法拒）；
   - limitations 非空 list[str]、元素非空、无重复；product_feedback 必须为 dict，含三个 key `knowledge_refs`/`component_refs`/`lesson_refs`，每个是 list[str]（元素非空、可为空 list；重复元素拒/去重？固定拒重复或统一去重，测试说明）；
   - reuse_evidence 必须是 list（可为空）；每项 dict 含 `engagement_id`/`customer_ref`/`evidence_ref`/`verified_by` 非空 str；`success` 必须 bool；可选 `notes` str；未知 extra 忽略；坏类型/缺失/空串/重复 id? 不要求唯一，但 gate 的 distinct 用 `customer_ref`；重复完全相同的 engagement/customer 可允许多条但只统计成功/不同客户集合。
   - 坏输入统一 `TemplateCatalogError("invalid")`（字段路径 message，不吐大段正文）。
3. `evaluate_template(data) -> dict`（先 validate；纯函数/确定性/不改输入）：
   ```
   {"eligible": bool, "level": level, "blocked_reasons": [固定顺序],
    "successful_reuses": int, "distinct_customers": [...排序?],
    "required_successful_reuses": int, "required_distinct_customers": int,
    "feedback_ref_count": int}
   ```
   - `successful_reuses` = `reuse_evidence` 中 `success is True` 的条数（按全部，不按不同客户去重；不同客户计入 `distinct_customers` 排序列表）；`distinct_customers` = 成功记录的 `customer_ref` 去重排序列表；`feedback_ref_count` = 三个 feedback 列表元素总数（或去重？固定总数）；
   - blockers（按顺序）：
      1. 若 level 为 `accelerator` 或 `certified_solution` 且 `feedback_ref_count == 0` → `product_feedback_missing`；
      2. `successful_reuses < MIN_SUCCESSFUL_REUSES[level]` → `insufficient_successful_reuses:<actual>/<required>`（actual/required 整数）；
      3. `len(distinct_customers) < MIN_DISTINCT_CUSTOMERS[level]` → `insufficient_distinct_customers:<actual>/<required>`；
   - `eligible = len(blocked_reasons)==0`；`pattern` 无复用要求，validate 通过即 eligible True（即使 reuse_evidence 空/feedback 空）；`accelerator` 至少 1 条成功复用 + feedback 至少 1 个引用；`certified_solution` 至少 2 条成功复用且 ≥2 个不同 customer_ref + feedback 至少 1 引用；`success=False` 不计成功，不列入 distinct_customers；失败/未验证不计。
   - 不写状态/不改 level/不自动认证/不靠存在文件。
4. `__all__` 导出异常/常量/函数。

### B. 新测试 `tests/unit/test_fde_template_catalog.py`

5. 覆盖：
   - 合法 pattern（空 reuse/空 feedback）→ validate 通过、eligible True/blockers[]/required 0；
   - accelerator：1 条成功复用 + feedback 1 ref → eligible True；无成功复用（success False/空）→ `insufficient_successful_reuses:0/1`；feedback 空 → `product_feedback_missing` 且与 insufficient 同时出现按顺序；success true 但 evidence_ref/verified_by 空 → validate invalid（结构必需）；
   - certified：2 条成功复用来自 customer-a/customer-b + feedback → eligible True、distinct_customers 排序、successful_reuses 2；2 条成功复用同一客户 → insufficient_distinct_customers:1/2；0/1 条成功 → successful 与 distinct blockers 顺序/actual 正确；重复 engagement 同 customer 同 success 计 successful_reuses 2 但 distinct 1 → 阻塞；混合 success false 不计；feedback 只有一项任何 ref → count≥1；
   - invalid：非 dict、format_version!=1、空 template_id/name/owner/version/measured_at/各 policy/eval_ref、坏 level、坏 measured_at（空/不是 ISO）、limitations 空/list 非 str/重复、product_feedback 非 dict/缺 key/非 list/元素空或重复、reuse_evidence 非 list/元素非 dict/缺字段/空串/坏 success（非 bool）/engagement_id/customer_ref/evidence_ref/verified_by、notes 非 str；每类 TemplateCatalogError invalid 不崩；未知 extra 可忽略。
   - 不修改输入/deepcopy 一致、deterministic、返回 JSON 可序列化；静态无 DB/网络/subprocess/I/O；旧测试全绿。
### C. 文档 `docs/fde-template-catalog-contract.md`

6. 说明课程“知识→组件→产品”三级回流与 D-048/D-049（Pattern/Accelerator/Certified Solution）、复用证据字段/门槛（pattern 0、accelerator 1 成功+feedback、certified 2 成功且 2 个不同客户+feedback）、不自动认证/不落盘/未接 API/目录；注意这是内部可配置契约不是对外认证承诺；后续计划持久化/CLI/目录查询/产品回流 owner。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新模板目录契约测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_template_catalog.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_discovery.py tests/unit/test_fde_events.py tests/unit/test_fde_capability_handover.py tests/unit/test_fde_gate_api.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改旧模块/API/store/events/Portal/前端/旧测试；不落盘；不自动认证/不编造复用证据；不把 pattern 当 certified；不接触真实客户数据/凭据；不写 raw token/OTP/key。
## 5. 回滚

删除新增模块/测试/文档/回执；无旧行为影响。
## 6. 回执要求

写 `.handoff/outbox/RESULT-105.md`：探针/基线、新增文件+校验/门槛规则、§3 真实完整输出、新测试与修复前会红理由、未接边界/遗留、下次第一件事。禁止写 raw token/OTP/key。
