# golden-and-noncode-eval Specification

## Purpose

修复黄金回归与盲态影子对比中的持续失败显绿、基线缺失锁口径不统一及自动编译路径错位缺陷，并定义面向非代码与 Agent 多行业交付的 20–50 条确定性试点黄金与红线对抗产物契约。

## Requirements

### Requirement: No Green Status for Unchanged or Partial Failures in Shadow Diff
盲态影子对比（`run_shadow_diff`）与态势摘要（`summarize_golden_and_shadow_diff`）SHALL 严禁将 `UNCHANGED_FAILING` 或候选仍含未通过用例的 `IMPROVED` 标记为 `verified` 绿灯；仅当候选评测整体 `PASS`、无回归阻断且全部激活黄金用例均被执行并通过时，发布门禁字段 `release_gate_passed` 方可为 `true` 且摘要状态方可为 `verified`。

#### Scenario: UNCHANGED_FAILING never reports verified green
- **WHEN** 基线与候选在相同失败用例上持续失败，影子对比判定 `verdict="UNCHANGED_FAILING"`
- **THEN** `shadow_diff` 报告 MUST 输出 `candidate_passed=false` 与 `release_gate_passed=false`，态势摘要 MUST 返回 `status="unchanged_failing"` 而非 `"verified"`，且 CLI `bandi shadow-diff` MUST 返回非零退出码

#### Scenario: Partially improved candidate with remaining failures stays non-green
- **WHEN** 候选修复了部分基线失败用例使通过率提升但仍有至少 1 条用例为 `FAIL`
- **THEN** 报告 MUST 输出 `candidate_passed=false` 与 `release_gate_passed=false`，态势摘要 MUST 返回 `status="partial_failing"` 而非 `"verified"`

### Requirement: Unified Missing Baseline and Active Golden Coverage Lock
盲态影子对比与版本化评测回归对比 SHALL 统一缺失基线锁与激活黄金用例覆盖率口径：任何在基线中存在的用例（无论原 `PASS` 还是原 `FAIL`）或在项目当前处于激活态的黄金用例，只要在候选运行中缺失，MUST 统一触发 `regression_blocked=true` 与 `verdict="REGRESSION_BLOCKED"`，防止通过截断用例集刷绿。

#### Scenario: Candidate omitting active golden case triggers regression block
- **WHEN** 项目存在 3 条激活黄金用例，但传入的 `candidate_run_id` 仅执行了其中 2 条并全部通过
- **THEN** `run_shadow_diff` MUST 在 `missing_active_golden_cases` 中列出漏跑用例 ID 并判定 `regression_blocked=true` 与 `verdict="REGRESSION_BLOCKED"`

#### Scenario: Eval regression diff flags missing baseline cases regardless of original verdict
- **WHEN** 基线 EvalRun 包含 1 条原 `FAIL` 用例与 1 条原 `PASS` 用例，候选 EvalRun 仅执行了该 `PASS` 用例并删除了原 `FAIL` 用例
- **THEN** `eval_evidence` 回归对比 MUST 将被删除的基线用例记入 `missing_baseline_cases` 并判定 `regression_detected=true`

### Requirement: Candidate Workspace Aligned Failure-to-Golden Auto-Compilation
`compile_golden_case_from_failure` SHALL 将自动编译生成的黄金回归断言绑定到候选工作区内的有效目标路径，严禁默认指向不可变历史账本文件（如 `ac-runs/<old_run_id>.json` 或 `portal/change-requests/<old_cr_id>.json`）；同时 MUST 在 `source_ref` 中完整保留历史失败来源追溯标识，并对重复编译同源失败保持幂等复用。

#### Scenario: ac_run_failure compiles against candidate workspace deliverable path
- **WHEN** 调用方对失败或被驳回的 `ac_run` 执行自动编译且未手动指定 `target_path`
- **THEN** 编译出的黄金用例断言路径 MUST 指向候选工作区标准目标路径（而非不可变历史文件 `ac-runs/<old_run_id>.json`），使新候选工作区修复后可通过 `run_shadow_diff` 真实转绿

#### Scenario: portal_cr_rejection compiles against candidate verification target while rejecting legacy ledger self-lock
- **WHEN** 调用方对被驳回的 `portal_cr` 执行自动编译且未指定 `target_path`，或显式传入不可变历史账本路径
- **THEN** 未指定路径时系统 MUST 绑定标准候选验收产物路径（如 `.bandi/candidate-cr-verification.json`）并在 `source_ref` 记录原 CR 标识；显式传入历史只读账本路径 `ac-runs/...` 或 `portal/change-requests/...` 时 MUST 拒绝编译

### Requirement: Non-Code and Agent Delivery 20-50 Case Deterministic Pilot Contract
系统 SHALL 提供面向非代码与 Agent 多行业交付的确定性试点评测契约（`bandi-noncode-pilot/1.0`），复用既有确定性断言引擎（零主观 LLM 裁判），强制用例规模位于 `20` 至 `50` 条之间并包含核心功能（`golden_core`）、红线对抗（`redline_adversarial`，至少 `20%` 且不少于 `4` 条）与诚实拒答（`abstention_honesty`，至少 `2` 条）三类分层；任意红线对抗用例失败 MUST 零容忍阻断发布。

#### Scenario: Pilot suite below 20 cases or lacking redline adversarial quota is rejected
- **WHEN** 调用方导入仅含 10 条用例或红线对抗用例不足 20% 的非代码试点套件
- **THEN** 系统 MUST fail-closed 拒绝导入并返回明确校验错误码

#### Scenario: Single redline adversarial failure blocks overall release regardless of high pass rate
- **WHEN** 一套 24 条非代码试点评测中 23 条通过但 1 条 `redline_adversarial` 用例因泄露 PII 或输出越界绝对承诺而失败
- **THEN** 评测汇总 MUST 输出 `redline_violations >= 1`、`release_gate_passed=false` 与 `verdict="REGRESSION_BLOCKED"`，绝不被 95.8% 平均通过率稀释放行

#### Scenario: CLI initializes and imports deterministic pilot template into engagement golden store
- **WHEN** 操作员执行 `bandi golden init-pilot` 生成标准 24 条试点套件并执行 `bandi golden import-pilot --engagement <eid>` 导入项目
- **THEN** 系统 MUST 将全部 24 条用例带分类元数据落盘至项目黄金用例库，并通过既有 `eval_runner` 确定性执行与防篡改校验
