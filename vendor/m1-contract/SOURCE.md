# 来源：M1 run 语义契约（只读）

| 项 | 值 |
|---|---|
| 源仓 | `G:\Agentwork_mvp\m1-agent-run-control-plane` |
| 源目录 | `contract\` |
| **源仓 commit** | **`7443ec5`（2026-11-09；契约 v0.5.0：MCP ToolAnnotations 折叠 + audit result→result_digest）** |
| 文件数 | **33**（`README.md` / `CONFORMANCE.md` / `status-transitions.json` / `run_semantics.schema.json` + **28 个 fixture**：valid 14 / invalid 14） |
| 拷贝时间 | 2026-11-04 首次；2026-11-05 `57965cb`；2026-11-07 v0.3.0；2026-11-07 v0.4.0；**2026-11-09 v0.5.0** |
| 升级入口 | `scripts/pull_contract.ps1 -Which m1` |
| 指纹 | `vendor/FREEZE.sha256`（48 文件） |

## 版本沿革（只记有用的）

- v0.2.0 → v0.3.0：`step[]`、`reservations`、`ts_ms`、版本集合与可解析 `$id`、JCS（RFC 8785）哈希。
- v0.3.0 → v0.4.0：补边/删 `outcome_unknown → running` 并入 `forbidden`、`state_transition` 审计类型、`--replay` 五判据。
- **v0.4.0 → v0.5.0（本次）**：
  - `tool_entry.annotations` 四键必填，映射 **MCP ToolAnnotations**（`readOnlyHint` / `destructiveHint` / `idempotentHint` / `openWorldHint`），校验器强制与 `tier`/`side_effect` 一致（路径 `/run/tools/<i>/annotations`）；
  - `audit_payload.result`（自由文本、参与哈希）→ **`result_digest`**（`^[0-9a-f]{64}$`，sha256 of canonical bytes）；
  - fixtures 28（14 valid / 14 invalid）；golden 由 Java 实现生成 **35 项**（7 命令 + 28 digest），Python 实现逐字节一致。

## ⚠️ sha 口径纠错（别照抄交接件的 `8c1d607`）

以本文件顶部「源仓 commit」为准；每次 `pull_contract.ps1 -Which m1` 后必须更新此行 + 重生成 `FREEZE.sha256` + 跑 conformance。
