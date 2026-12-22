# Template Catalog 复用证据与产品回流契约（TASK-105）

> 文件：`v2/fde/template_catalog.py`（纯内核） · 测试：`tests/unit/test_fde_template_catalog.py`
> 状态：**纯 Domain 契约内核**（**未**接入 API / CLI / 目录查询 / 持久化 / 事件账；不改旧 modules / store / API / events / Portal / 前端 / 旧测试 / 旧数据）
>
> **实现状态（2026-12-22，TASK-116 / TASK-117）**：持久化 + 最小 CLI（`v2/fde/template_store.py`、`scripts/fde_templates.py`）与内部 Console 只读 API（`GET /api/fde/templates`、`GET /api/fde/templates/{id}/{version}`）及管理页只读 TEMPLATES 面板均已落地，详见 `docs/fde-template-catalog-store.md` 与 `docs/fde-portal-runbook.md` §3.3–3.4。
> 本契约内核 `v2/fde/template_catalog.py` 未改动；Portal / 事件账 / 非 CLI 写入仍未接入。
> 依赖：HEAD `1c79e50`；TASK-104 已验收；D-048 / D-049（`docs/decisions/2026-12-11-fde-product-decisions.md`）。

## 1. 课程来源与决策依据

课程最后一条产品化方法：**只有跨客户重复出现、长期收益大于维护成本、业务人员能用的能力才值得产品化**。
本模块把这条方法与以下两条产品决策落成自包含、可测试的纯契约：

- **D-048**：先建 Template Catalog（模板目录），再开发模板；模板不是预制答案，是
  Solution Accelerator（解决方案加速器）。
- **D-049**：模板三级治理——**Pattern（模式）/ Accelerator（加速器）/ Certified Solution（认证方案）**；
  只有 Certified 能对客户承诺；模板必须有 owner、版本、实测日期、评测、限制、升级/弃用策略。

### 知识 → 组件 → 产品 三级回流

`product_feedback` 对应课程「知识 → 组件 → 产品」的回流路径：

| 回流引用 | 含义 |
|---|---|
| `knowledge_refs` | 回流的**知识**条目引用（方法论 / 模式笔记等） |
| `component_refs` | 回流的**组件**引用（可复用实现 / 构件等） |
| `lesson_refs` | 回流的**经验教训**引用（踩坑 / 复盘等） |

三级回流不是三选一：`accelerator` / `certified_solution` 至少需要有 **1 个**回流引用（三者合计），
`pattern` 不要求。

> 课程内容只作工程方法参考，不是官方标准；字段、门槛以本模块常量与本文为准，可按项目需要调整。
> **这是内部可配置契约，不是对外认证承诺。**

## 2. `v2/fde/template_catalog.py`

导出（`__all__`）：`TemplateCatalogError`、`TEMPLATE_LEVELS`、`MIN_SUCCESSFUL_REUSES`、
`MIN_DISTINCT_CUSTOMERS`、`validate_template`、`evaluate_template`。

### 2.1 常量与异常

- `TEMPLATE_LEVELS = ("pattern", "accelerator", "certified_solution")`
- `MIN_SUCCESSFUL_REUSES = {"pattern": 0, "accelerator": 1, "certified_solution": 2}`
- `MIN_DISTINCT_CUSTOMERS = {"pattern": 0, "accelerator": 1, "certified_solution": 2}`
- `TemplateCatalogError(Exception)`：`code` 缺省 `"invalid"`；消息只含**字段路径**（如
  `reuse_evidence[0].evidence_ref: 必须是非空字符串`），不回显正文。

### 2.2 输入 schema（`validate_template(data) -> None`）

```json
{
  "format_version": 1,
  "template_id": "tpl-1",
  "name": "index review template",
  "level": "accelerator",
  "owner": "product-owner@local",
  "version": "1.0.0",
  "measured_at": "2026-12-17",
  "limitations": ["仅适用于索引评审"],
  "evaluation_ref": "eval:1",
  "upgrade_policy": "语义化版本，破坏性变更升主版本",
  "deprecation_policy": "弃用前提前一个版本公告",
  "product_feedback": {
    "knowledge_refs": ["kb:1"],
    "component_refs": [],
    "lesson_refs": []
  },
  "reuse_evidence": [
    {"engagement_id": "e1", "customer_ref": "cust-a", "success": true,
     "evidence_ref": "ev:1", "verified_by": "reviewer@local", "notes": ""}
  ]
}
```

校验规则（坏类型 / 缺失 / 空串 → `TemplateCatalogError("invalid")`）：

| 字段 | 规则 |
|---|---|
| `format_version` | 必须等于 1（bool 不算） |
| `template_id` / `name` / `owner` / `version` / `evaluation_ref` / `upgrade_policy` / `deprecation_policy` | 非空 str（strip 后非空） |
| `level` | ∈ `TEMPLATE_LEVELS` |
| `measured_at` | 非空 str，且可被 `datetime.fromisoformat` 解析（ISO 日期或日期时间；不猜时区） |
| `limitations` | 非空 `list[str]`，元素非空、无重复 |
| `product_feedback` | dict，必须含 `knowledge_refs` / `component_refs` / `lesson_refs` 三个 key；每个是 `list[str]`（可为空 list），元素非空、**无重复**（固定拒绝重复，不做自动去重，避免静默吞掉输入问题） |
| `reuse_evidence` | list（可为空）；每项 dict 含 `engagement_id` / `customer_ref` / `evidence_ref` / `verified_by` 非空 str；`success` 必须 bool；可选 `notes` 必须 str（缺省可省略）；未知 extra 忽略 |

- 重复的 engagement / customer **不报错**：结构合法即可，统计口径见 `evaluate_template`。
- 顶层未知键忽略（向前兼容）。

### 2.3 门禁 `evaluate_template(data) -> dict`

先 `validate_template`；纯函数 / 确定性 / 不修改输入。返回（JSON 可序列化）：

```json
{
  "eligible": true,
  "level": "accelerator",
  "blocked_reasons": [],
  "successful_reuses": 1,
  "distinct_customers": ["cust-a"],
  "required_successful_reuses": 1,
  "required_distinct_customers": 1,
  "feedback_ref_count": 1
}
```

统计口径：

- `successful_reuses`：`reuse_evidence` 中 `success is True` 的条数（**按全部条数，不按客户去重**）；
- `distinct_customers`：成功记录的 `customer_ref` 去重后**排序**的列表；`success is False` 的记录不计成功、不进入该列表；
- `feedback_ref_count`：`knowledge_refs` + `component_refs` + `lesson_refs` 三个列表元素总数（**不去重**；结构校验已拒绝列表内重复）；
- `required_successful_reuses = MIN_SUCCESSFUL_REUSES[level]`，`required_distinct_customers = MIN_DISTINCT_CUSTOMERS[level]`。

blockers 固定顺序：

1. `level` 为 `accelerator` 或 `certified_solution` 且 `feedback_ref_count == 0` → `product_feedback_missing`；
2. `successful_reuses < MIN_SUCCESSFUL_REUSES[level]` → `insufficient_successful_reuses:<actual>/<required>`；
3. `len(distinct_customers) < MIN_DISTINCT_CUSTOMERS[level]` → `insufficient_distinct_customers:<actual>/<required>`。

`eligible = len(blocked_reasons) == 0`。

### 2.4 三级门槛一览

| level | 成功复用 | 不同客户 | 产品回流引用 | 空 `reuse_evidence` / 空 feedback |
|---|---|---|---|---|
| `pattern` | 0 | 0 | 0 | 仍 `eligible=True`（validate 通过即可） |
| `accelerator` | ≥1 | ≥1 | ≥1 | 阻塞（按上面固定顺序报 blockers） |
| `certified_solution` | ≥2 | ≥2（来自 2 个不同 `customer_ref`） | ≥1 | 阻塞 |

- 不写状态、不改 level、**不自动认证**；不靠文件存在与否判断；不接触真实客户数据、不落盘。

## 3. 边界与未接范围

- 纯标准库（`datetime` 仅用于解析 `measured_at`）；**无 DB / 网络 / 子进程 / I/O**，不改任何旧模块。
- **未接入 API / UI / CLI / 目录查询 / 事件账 / 持久化**；不做自动升级/降级/认证动作。
- 不校验 `evaluation_ref` / `evidence_ref` / `product_feedback.*` 指向的内容是否真实存在，只校验契约结构与计数。
- **不把 `pattern` 当 `certified_solution`**：门禁只按声明的 `level` 与证据计数判定，升级/定级由 owner 维护并由大脑验收。
- **这是内部可配置契约，不是对外认证承诺**；只有未来经人工审核并持久化到目录后，`certified_solution` 才可作为对客户承诺的依据。

## 4. 后续计划

- 持久化：模板目录的版本化文件存储（文件优先 D-031，风格参考 TASK-101），带不可变版本与冲突检测；
- CLI：`template check` / `template save`（风格参考 `scripts/fde_gates.py`）；
- 目录查询：按 level / owner / customer 过滤与「可认证候选」列表；
- 产品回流 owner：为 `knowledge_refs` / `component_refs` / `lesson_refs` 指定责任人，并与事件账投影衔接；
- 接入 FDE API / 工作台展示模板等级与阻塞原因（只读）。
