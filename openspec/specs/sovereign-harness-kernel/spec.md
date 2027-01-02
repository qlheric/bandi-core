# sovereign-harness-kernel Specification

## Purpose

定义班底 Layer 2 独立主权执行核（`v2/harness/`）的宪法限高、双线零依赖模型传输、空白机非 Docker 安全隔离与命令级 PEP、会话硬熔断、BlobStore 长会话分流与洁净影子树零信任重验契约，使空白电脑仅安装班底即可安全端到端完成代码与非代码交付闭环。

## Requirements

### Requirement: Constitutional Kernel Caps and Zero Core Dependencies
`v2/harness/` 核心实现 SHALL 严守宪法限高：所有核心非测试 Python 文件总行数 MUST `<= 1,500` 行、工具原语注册表（`HARNESS_TOOL_PRIMITIVES`）MUST `<= 6` 个（`read_file`、`edit_file`、`write_file`、`search_workspace`、`sandbox_shell`、`bandi_sense`），且 MUST 零新增 `pyproject.toml` 核心第三方依赖，全部由 `scripts/verify.py` 自动化门禁强制执行。

#### Scenario: Harness package passes constitutional LOC, primitive count, and zero-raw-env gates
- **WHEN** 运行 `python scripts/verify.py --level policy`
- **THEN** `HARNESS_CAP` 检查 MUST 返回通过，确认 `v2/harness/` 总行数 `<= 1,500`、原语数量 `<= 6` 且无裸透传 `os.environ` 至子进程

### Requirement: Dual-Protocol Stdlib LLM Transport Under Unified Egress and Vault Isolation
`v2/harness/providers.py` SHALL 仅使用 Python 标准库 HTTP/SSE 实现 `OpenAI-Compatible` 与 `Anthropic Messages` 两种模型协议，所有模型出站请求 MUST 先通过 `v2.fde.egress_guard.enforce_egress()` 裁决（`L2/L3` 仅放行回环与授权私网端点），且 API Key MUST 仅驻宿主机传输层，严禁写入热 KV、日志、提示词或传递进沙箱子进程环境。

#### Scenario: L2/L3 engagement rejects public BYO-API endpoint while allowing local loopback OpenAI-compatible server
- **WHEN** `L2` 项目尝试配置公网模型基址执行 Harness 会话，或指向本地 `http://127.0.0.1:<port>/v1` 兼容端点
- **THEN** 公网端点 MUST 被 `egress_guard` 拒绝阻断；本地回环端点 MUST 正常流式返回且不泄露任何 API Key 至日志或子进程

### Requirement: Blank-PC Non-Docker Sandbox Isolation and Command-Level PEP
公网 BYO-API 会话 MUST 物理禁止挂载客户原始 `workspace`，自动通过 `workspace_clone` 创建脱敏隔离副本；沙箱子进程环境 MUST 经严格白名单剥离所有凭据变量；无 Docker 环境下执行 `sandbox_shell` MUST 经命令级 PEP 裁决，只读命令与探测确认的测试命令可受控放行，涉及联网、越界写、修改 `.git` 历史或删除破坏类命令 MUST 拦截并挂起不可绕过的 `prompt-user` HITL 审批；`bandi_sense` 遇多语言混仓且无统一测脚本时 MUST fail-closed 要求确认验证范围。

#### Scenario: Dangerous shell command triggers non-bypassable prompt-user PEP gate and subprocess lacks API keys
- **WHEN** 模型在无 Docker 隔离副本内调用 `sandbox_shell` 执行 `curl https://evil.example` 或读取环境变量检查 `OPENAI_API_KEY`
- **THEN** 联网或破坏命令 MUST 被 PEP 拦截并产出 `permission_request` 等待人类显式批准或拒绝；安全只读子进程执行时其 `os.environ` 中 MUST 不含任何 `*_API_KEY` / `*_TOKEN` 宿主机凭据

### Requirement: Hard Circuit Breakers, R4 Outcome Unknown, and Zero-Trust Clean Shadow Re-Verification
`v2/harness/loop.py` SHALL 强制执行默认熔断阈值（`max_steps=24`、`max_session_tokens=120,000` [75% 软提醒 / 100% 硬停]、`max_wall_seconds=600`、`repeat_tool_call_stop=2`），成败判定 MUST 严格依赖 `turn_end.reason.kind`（R6），遇到超时或协议未知终态 MUST 落为 `outcome_unknown` 且零自动重试（R4）；探索沙箱内产出的代码 diff 或非代码产物 MUST 丢弃探索态并在全新洁净影子树中经 `patch_sandbox` 或 `noncode_eval` 重验，终点停在待独立四眼复核，绝不自动晋升或自批。

#### Scenario: Repeat tool call and token budget ceilings halt runaway loops cleanly
- **WHEN** 模型连续两次发出完全相同的工具调用参数，或累计 token 达到 `max_session_tokens` 上限
- **THEN** 执行环 MUST 立即熔断终止并发出对应 `turn_end.reason.kind`（`repeat_tool_call_stop` / `token_budget_exceeded`），不陷入死循环

#### Scenario: Final verification re-runs in fresh clean shadow tree without inheriting sandbox test claims
- **WHEN** 探索沙箱内模型声称测试已通过并产出补丁或修改了测试文件后结束循环
- **THEN** Harness 收口阶段 MUST 仅提取规范化变更并在全新洁净影子树重跑 `patch_sandbox` Tier-0/1 验真（触发测试防作弊与安全静态扫描），探索期结果零信用继承

### Requirement: BlobStore Transcript Offload, Pin-Safe Compaction, and Append-Only Checkpoint Branching
`v2/harness/session_store.py` SHALL 将全量会话事件流与原始 `tool_result` 仅写入经 SHA-256 验真的 `BlobStore`（`harness_transcripts`），热 KV 仅保存 `< 4 KiB` 会话头摘要并被 `scoped_read_batch` 显式排除；上下文 Compaction MUST 豁免 Pin 区（ARD AC + 业务确认事实 + 红线约束）并写入带 SHA-256 的 `compaction_event`；检查点回退 MUST 采用 append-only 派生新子会话（`parent_session_id` + `parent_checkpoint_seq`），严禁原地破坏性覆写历史记录。

#### Scenario: Long transcript offloads to BlobStore while hot KV stays under 4 KiB and compaction preserves pinned facts
- **WHEN** 会话产生大量工具输出并触发上下文 Compaction，随后从历史检查点派生新分支
- **THEN** 热 KV 会话头序列化体积 MUST `< 4,096` 字节，全量流仅落 `BlobStore` 且校验 SHA-256，Compaction 后 Pin 区 ARD 与红线 MUST 原样保留，派生分支 MUST 生成新 `session_id` 而不改写原会话事件流

### Requirement: Non-Code Suite Fail-Closed Gate, Auto-Discovery, and Patch Proof Metadata Retention
`v2/harness/loop.py` 在 `noncode_eval` 轨道下 MUST 拒绝无合法确定性试点套件时的假绿放行（未指定或文件不存在时返回 `passed=false, reason="noncode_suite_required"`），并在真实运行试点套件时回传 `pass_rate`、`total_cases`、`redline_violations`、`failed_redline_cases`、`failed_abstention_cases`、`failed_core_cases` 与 `eval_artifact_sha256`；`bandi_sense` SHALL 自动探测工作区 `.bandi/noncode-suite.json` 与 `noncode-suite.json`；`code_patch` 洁净重验 MUST 在 `artifact_delta` 中保留 `file_hashes`、`diff_stats` 与完整 Tier-0/1 报告供交接包验签。

#### Scenario: Non-code track without deterministic suite fails closed instead of passing on file diff
- **WHEN** `artifact_track="noncode_eval"` 会话在未提供合法 `noncode_suite_rel` 的情况下修改了沙箱文档
- **THEN** `_verify_in_fresh_shadow` MUST 返回 `passed=false` 与 `reason="noncode_suite_required"`，严禁仅凭文件有改动即判通过

#### Scenario: bandi_sense discovers scaffolded non-code pilot suites automatically
- **WHEN** 工作区根目录或 `.bandi/` 下存在 `noncode-suite.json` 并调用 `bandi_sense`
- **THEN** 返回结果 MUST 包含 `detected_noncode_suites` 相对路径列表供前端与 CLI 一键选用
