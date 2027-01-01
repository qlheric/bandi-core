## MODIFIED Requirements

### Requirement: Native CLI Consolidation for Core Delivery Actions
顶层 `bandi` CLI SHALL 原生提供五类核心交付动作子命令：`deliver`、`takeover`、`pack-export`、`apply-pack --dry-run` 与 `rework`，统一支持 `--json` 机器可读输出与明确非零失败退出码，且 MUST 严格继承数据密级、路径囚禁、测试防作弊锁与四眼独立复核红线。显式传入 `--docker` 执行 `deliver`/`takeover` 时 MUST 自动启用 Tier-1 容器验真并在不可用或 0 测试执行时 fail-closed 返回 `failed` 与非零退出码。

#### Scenario: Native patch delivery via bandi deliver
- **WHEN** 操作员或外部 Agent 执行 `bandi deliver --engagement <eid> --ac <ac_id> --mode local_patch_proposal --patch-file <file> --workspace <dir> --docker --docker-runner pytest --test-target <target> --json`
- **THEN** 系统 MUST 在隔离沙箱中应用补丁并运行 Tier-0/Tier-1 验真，输出包含 `run_id`、`status`、`artifact_sha256` 与补丁审阅摘要的 JSON，且不对原始目标工作区执行直接写入

#### Scenario: Native HITL takeover and pack export preserve four-eyes SoD
- **WHEN** 操作员对失败的 AC 执行运行 `bandi takeover` 生成派生子运行，或对未通过四眼独立复核的运行执行 `bandi pack-export`
- **THEN** `bandi takeover` MUST 派生新 `run_id` 并强制重走完整沙箱验真（零信用继承），而 `bandi pack-export` 对未通过独立四眼签认的运行 MUST 拒绝导出并返回非零退出码

#### Scenario: Read-only dry-run precheck for apply-pack
- **WHEN** 操作员执行 `bandi apply-pack <pack.zip> --target-repo <repo> --git-branch <branch> --dry-run --json`
- **THEN** 系统 MUST 完成补丁包离线验签、补丁头安全校验、目标仓 `.git/config` 高危项扫描及分支/工作树状态预检，且对目标仓库保持零字节修改与零分支创建

#### Scenario: Native rework invalidates stale AC evidence with client reason
- **WHEN** 操作员对被客户驳回的 AC 执行 `bandi rework --engagement <eid> --ac <ac_id> --json`
- **THEN** 系统 MUST 作废该 AC 下尚未作废的关联证据并同步追加事件账，输出作废列表与包含客户驳回原文的整改指令

#### Scenario: Explicit docker flag enforces fail-closed verification without env var
- **WHEN** 操作员在未设置环境变量 `BANDI_PATCH_DOCKER_VERIFIER` 的 Shell 中执行 `bandi deliver --docker` 或 `bandi takeover --docker`，且本机 Docker daemon 不可用或镜像缺失
- **THEN** 系统 MUST 自动尝试启用容器验真并因容器不可用而 fail-closed 失败，返回 `ac_run.status="failed"`、`ok=false` 与非零退出码，绝不静默返回 `status="disabled"` 与 `completed`

#### Scenario: Explicit docker flag runs container verification without pre-exporting env var
- **WHEN** 操作员在未手设 `BANDI_PATCH_DOCKER_VERIFIER` 的环境下执行 `bandi deliver --docker --docker-runner pytest` 且有效验证器运行通过
- **THEN** 系统 MUST 实际执行 Tier-1 隔离测试并在 `tier1_report` 中记录 `executed=true` 与 `passed=true`
