# fde-domain Specification

## Purpose

定义班底 FDE（Forward Deployed Engineer）交付内核的领域对象、文件优先存储、门禁派生、模板目录与跨进程并发安全边界。

## Requirements

### Requirement: File-First Domain Storage and Cross-Process Safety
系统 MUST 以 `<data_dir>/fde/` 下的 JSON/JSONL 文件为唯一真相源（D-031），且 MUST 保证多线程与双进程（内部 Console 18086 与客户 Portal-only 18087）共享同一 `data_dir` 时的写入原子性与互斥性。

#### Scenario: Concurrent writes under shared data_dir
- **WHEN** 多个线程或独立进程并发写入同一 Engagement 或 Portal 业务状态
- **THEN** 系统 MUST 通过 `v2/fde/fs_lock.py` 的跨进程文件锁串行化读写，并通过 UUID 唯一临时文件 + `fsync` + `os.replace` 原子落盘，不残留 `.tmp` 文件且不丢失更新。

### Requirement: Engagement Lifecycle and Derived Gates
系统 MUST 按 D-043 将内部五段（`phase0`～`phase4`）与客户四步（`requirements`/`poc`/`privatization`/`handover`）作为唯一生命周期投影，并只读派生 Discovery / Capability Matrix / Handover Drill 三块门禁摘要。

#### Scenario: Gate file corrupt or missing
- **WHEN** 任一门禁文件缺失
- **THEN** 对应门禁摘要为 `null`，不阻断旧行为。
- **WHEN** 最新版本门禁文件损坏或形状非法
- **THEN** 系统 MUST 返回 `status="corrupt", ready=false, blocked_reasons=["gate_file_corrupt"]`（fail-closed），且不拖垮其它门禁块或列表接口。

### Requirement: Engagement Data Level Authority
系统 MUST 将 Engagement 的 `data_level`（L1/L2/L3，未定级按 L3）作为云端模型派单的唯一权威；L2/L3 禁止派云端模型（D-007）。

#### Scenario: Cloud dispatch guard with engagement binding
- **WHEN** 任务绑定了 `engagement_id` 且所属 Engagement 为 L2/L3 或无法读取
- **THEN** 派单闸门 MUST 拒绝路由至云端模型。

### Requirement: Template Catalog Governance
系统 MUST 按 D-048 / D-049 提供三级模板契约（`pattern` / `accelerator` / `certified_solution`）与版本化不可变文件存储（`v2/fde/template_store.py`）；`eligible` 仅为契约评估，不自动认证或修改 `level`。

#### Scenario: Immutable template version conflict
- **WHEN** 重复保存相同 `(template_id, version)` 且规范化内容不同
- **THEN** 存储层 MUST 拒绝覆盖并返回 `version_conflict`。
