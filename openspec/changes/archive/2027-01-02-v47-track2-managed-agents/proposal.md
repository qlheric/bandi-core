# Proposal: `v4.7.0` 轨道 2 隔离外部强 Agent 适配层（Antigravity / Claude Code / Codex / DSH）与跨家族真盲审

## Why
- `v4.6.x` 已用轨道 1 主权核（`v2/harness/`）解决“空白电脑零外挂也能独立交付”的底线；但在 FDE 本机已安装强编码 Agent（`Antigravity (agy)`、`Claude Code`、`Codex`、`DeepSeek Harness (dsh)`）的场景下，仍缺少受班底密级、脱敏沙箱、防挂死哨兵与洁净影子树重验统一托管的**轨道 2（Track 2）**。
- 此前若直接手工调外部 CLI，存在四类真实风险：可能越密级在 L2/L3 泄露原仓、裸奔 `--dangerously-skip-permissions` 逃出目录、Windows 子进程管道不 EOF 挂死或孤儿进程残留、以及缺少跨家族只读盲审闭环。

## What Changes
- 新建平行隔离包 **`v2/harness_track2/`**（独立宪法限高 `<= 1,000` 行、零新增核心依赖、单向复用 `v2/harness/` 与 L0/L1 且严禁反向被 `v2/harness/` 导入），支持四大本机引擎：**`agy`（Antigravity，首选主力）**、**`claude`（Claude Code）**、**`codex`（OpenAI Codex）**、**`dsh`（DeepSeek Harness）**（明确不接 OpenCode）。
- 统一采用无状态流式 CLI + Windows 进程树防挂死哨兵（终态事件 + 墙钟双保险，超时/断流按 R4 落 `outcome_unknown` 零自动重试，预留 `acp_stdio` 扩展口）；强制在 `sanitized_clone` 隔离目录启动，**严禁传 `--dangerously-skip-permissions`**，设防套娃深度闸 `BANDI_TRACK2_DEPTH <= 1`，对 `L2/L3` 敏感项目一视同仁硬阻断云端引擎。
- 探索结束后丢弃外部 Agent 信用，提取相对基线变更送入班底全新洁净影子树重跑 `patch_sandbox` / `noncode_eval`，并同步打通**跨家族只读盲审 Evaluator**（自动回避 `builder_family` 并剥离 `builder_id`）。
- 扩展原生 FastAPI 路由（`GET .../harness/engines`、`POST .../harness/track2/sessions`、`POST .../harness/sessions/{sid}/blind-review`）、纯 wheel CLI（`bandi harness engines` / `bandi harness run --engine ...` / `bandi harness review`）与 `fde-ui` `HarnessStudioPanel` 极简引擎选择器（0 B 首包增量）。

## Impact
- 新增能力规范：`openspec/specs/track2-managed-agents/spec.md`；增量更新 `openspec/specs/ui-and-cli-ergonomics/spec.md`。
- 不修改 `vendor/**`、`tests/conformance/`、`v2/fde/http_app.py`、`v2/console/fde_routes.py`、`pyproject.toml` 核心依赖，且 `v2/harness/` 严守 `<= 1,500` 行单向隔离。
