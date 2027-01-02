## ADDED Requirements

### Requirement: Non-Code Suite Fail-Closed Gate, Auto-Discovery, and Patch Proof Metadata Retention
`v2/harness/loop.py` 在 `noncode_eval` 轨道下 MUST 拒绝无合法确定性试点套件时的假绿放行（未指定或文件不存在时返回 `passed=false, reason="noncode_suite_required"`），并在真实运行试点套件时回传 `pass_rate`、`total_cases`、`redline_violations`、`failed_redline_cases`、`failed_abstention_cases`、`failed_core_cases` 与 `eval_artifact_sha256`；`bandi_sense` SHALL 自动探测工作区 `.bandi/noncode-suite.json` 与 `noncode-suite.json`；`code_patch` 洁净重验 MUST 在 `artifact_delta` 中保留 `file_hashes`、`diff_stats` 与完整 Tier-0/1 报告供交接包验签。

#### Scenario: Non-code track without deterministic suite fails closed instead of passing on file diff
- **WHEN** `artifact_track="noncode_eval"` 会话在未提供合法 `noncode_suite_rel` 的情况下修改了沙箱文档
- **THEN** `_verify_in_fresh_shadow` MUST 返回 `passed=false` 与 `reason="noncode_suite_required"`，严禁仅凭文件有改动即判通过

#### Scenario: bandi_sense discovers scaffolded non-code pilot suites automatically
- **WHEN** 工作区根目录或 `.bandi/` 下存在 `noncode-suite.json` 并调用 `bandi_sense`
- **THEN** 返回结果 MUST 包含 `detected_noncode_suites` 相对路径列表供前端与 CLI 一键选用
