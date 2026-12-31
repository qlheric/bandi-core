# Proposal

## Why

在 `stock-tool` 一期真实 B2B 交付复盘中，班底（Bandi）的能力使用呈现「原生 Web UI 15% + 外脑写一次性 Python 脚本直调内核 20% + 外脑脱离班底代工 55% + 人工救火 10%」的严重割裂：一方面，`bandi_deliver_ac.py`、`run_hitl_takeover.py`、`export_pack.py` 等 5 类核心动作缺少原生 CLI/UI 入口导致普通 FDE 同事无法复跑（`D-032`/`D-053`/`D-054`）；另一方面，班底被动等待人工点按钮，无法用权威状态机反向指挥本机强 Agent（Claude Code / Codex / Antigravity / DSH）按阶段走完交付，且证据模型缺少环境真伪标签导致演示小库 53ms 掩盖 3.6GB 全量库 27s 与冷开首屏 68.59s（`D-076`/`D-079`）。在 `v4.3.3` 完成纯止血后，亟需通过本变更建立 **v4.4 主动式 Bandi Harness 底座（形态 3：先收编原生动作 + 形态 1 反向驱动强 Agent）** 与 **证据环境真伪元数据契约**，使“班底 + 任意本机强 Agent”成为任何 FDE 可 100% 复跑的闭环整机。

## What Changes

- **纯派生主动式交付状态机驱动器（零第二状态机，严守 R1）**：新增 `v2/fde/harness_driver.py`，基于现有真实账本（Engagement、ARD、Evidence、AC Runs、Client Feedback、Delivery Gates、Context Ledger、Handover/Operate 门禁及证据环境真伪缺口）纯只读派生权威下一动作计划（10 阶段模型、阻塞原因、所需产物契约、缺失的环境真伪维度与可直接复制/执行的 `bandi` 命令），同步暴露：
  - 原生 CLI：`bandi next --engagement <eid> [--data-dir <dir>] [--workspace <dir>] [--json]`
  - 内部 Console HTTP：`GET /api/fde/engagements/{eid}/next`（复用既有 Token/RBAC/Scope 隔离，`portal_only=True` 严格 404）
  - 只读 MCP 工具：在 `v2/fde/mcp_streamable_http.py` 增量注册 `bandi_next_action`（`readOnlyHint: true`，零写越权，严守 Origin/Session/Scope 隔离），并在 A2A Agent Card 中声明该只读能力。
- **消灭 20% 临时脚本：收编 5 类核心交付动作到原生 CLI 与 FDE UI**：
  - `bandi deliver`：原生补丁/AC 投递子命令（支持 `local_patch_proposal`、`--patch-file` JSON 或 SEARCH/REPLACE 文本、`--workspace`、`--docker`/`--docker-runner`/`--test-target`/`--max-repair-rounds`、`--json`），同步补齐 `scripts/fde_cli/v20_cmds.py` 的 `ac-dispatch` 缺失模式与 Docker 参数（`D-032`）；
  - `bandi takeover`：原生 HITL 接管与异构模型升级续跑子命令（复用 `v2/fde/patch_takeover.py`，零信用继承、铁血四眼 SoD）；
  - `bandi pack-export`：原生 SoD 门控补丁交接包导出子命令（复用 `v2/fde/patch_handoff_pack.py`，支持 `--out` 与 `--verify` 离线双引擎验签）；
  - `bandi apply-pack --dry-run`：保留既有 `bandi apply-pack` 安全分支/Worktree 落地能力，补齐只读 `--dry-run` 预检模式（离线验签 + 目标仓 `.git/config` 与干净度预检，零字节写入）；
  - `bandi rework`：将现有 `v2/console/fde_routes_delivery.py` 内联的 `serve_ac_prepare_rework` 逻辑抽为领域函数 `prepare_ac_rework`，供 HTTP 路由与 `bandi rework` CLI 共用（作废指定 AC 旧证据并带客户驳回原文生成重修指令）；
  - FDE UI 收口：在 `fde-ui` 新增按需懒加载的「导入补丁入沙箱」弹窗组件（`PatchImportModal.tsx`，零首包增重）与 `PatchDiffViewer.tsx` 一键复制/预检 `bandi apply-pack` 指引，同时让 `NextActionBar` 可展示后端驱动的环境真伪缺口提示。
- **证据环境真伪标签与诚实缺口契约（`D-076`/`D-079` 底层数据契约）**：
  - 在 `v2/fde/models.py:Evidence` 新增向后兼容的可选字段 `fidelity: dict[str, Any]`（默认 `{}`，兼容 File-First `store.py` 与 HA `pg_repository.py` 既有历史记录，零数据库迁移）；
  - 新增 `v2/fde/evidence_fidelity.py`，校验受控枚举（`data_scale`、`surface`、`time_regime`、`dep_lock_verified`、`unverified_gaps`）并由服务端客观派生 `verified_by_runner`（区分确定性 Runner/Docker 实测与人工自述），产出 `summarize_fidelity_gaps` 诚实缺口摘要供 `bandi next` 与后续 Change 2（Portal 诚实披露卡）统一消费。
- **可移植外部强 Agent 反向驱动 Skill 协议**：在仓库内提供框架无关的标准 Skill 文档（`skills/bandi-harness-driver/SKILL.md`），规范 Claude Code / Codex / Antigravity / DSH 等外部强 Agent 以 `bandi next` / MCP `bandi_next_action` 为指挥中枢、严禁绕过原生 CLI 写内部临时脚本、并诚实回填环境真伪标签的标准作业流程。

### Out of Scope（明确不在本变更范围）

- 客户门户（`fde-portal`）三分离重构、诚实披露卡渲染、激活续登与离线 TOTP（归属 Change 2 `v44-layer1-portal-ux-and-auth`；本变更对 `fde-portal` 代码与首包 **0 改动**）；
- 统一出口守卫 `enforce_egress`、`workspace-clone`、容器化 `bandi gate-branch` 与 `golden_eval.py` 修复（归属 Change 3 `v44-layer2-egress-and-verifiers`）；
- FDE Web UI 正向调起本机外部 CLI 进程（形态 2，锁在 Phase 2 客户触发门禁 N≥2–3）。

## Capabilities

### New Capabilities
- `active-harness-driver`: 主动式交付状态驱动器（`bandi next` / `GET /api/fde/engagements/{eid}/next` / MCP `bandi_next_action`）、5 类原生交付动作 CLI 收编（`deliver`/`takeover`/`pack-export`/`apply-pack --dry-run`/`rework`）、FDE UI 懒加载直接补丁导入及可移植外部强 Agent 反向驱动 Skill 协议。
- `evidence-fidelity`: 证据环境真伪元数据标签（`data_scale`、`surface`、`time_regime`、`dep_lock_verified`、`verified_by_runner`、`unverified_gaps`）与项目级诚实缺口汇总契约，识别并显性暴露仅在演示库/局部单测/自述模式下通过的未验证维度。

### Modified Capabilities
- `fde-domain`: 扩展既有 `Context-Constrained AC Worker Dispatch, Cross-Family Review, and Evidence Promotion`、`内部工作台阶段驱动下一动作牵引条与快捷命令面板（v1.5.0）` 与 `Stage-Focused Workbench UI and Optional Subdomain Contract Isolation` 需求，纳入向后兼容的 `Evidence.fidelity` 存储、`ac-dispatch` 补丁提案与 Docker 参数、领域函数 `prepare_ac_rework`、只读 MCP `bandi_next_action` 工具及 `fde-ui` 可选非必填扩展字段的三方 Schema 与首包预算守卫。

## Impact

- **后端新增模块**：`v2/fde/evidence_fidelity.py`、`v2/fde/harness_driver.py`、`v2/bandi_cli_harness.py`（懒加载，严守 `v2/bandi_cli.py` 顶层仅标准库导入约定，不触碰 `ac_worker.py` 697/700、`patch_sandbox.py` 648/650、`worker_runtime.py` 1348/1350 行红线）。
- **后端增量改动**：`v2/fde/models.py`、`v2/fde/store.py`、`v2/fde/pg_repository.py`、`v2/fde/writer.py`、`v2/fde/ac_worker_review.py`、`v2/fde/patch_git_apply.py`、`v2/fde/api.py`、`v2/fde/http_app.py`、`v2/fde/mcp_streamable_http.py`、`v2/console/fde_routes_delivery.py`、`v2/console/fde_routes_v20.py`、`v2/bandi_cli.py`、`scripts/fde_cli/v20_cmds.py`。
- **前端与契约**：`fde-ui/src/components/PatchImportModal.tsx`（新增懒加载）、`fde-ui/src/components/AcWorkerPanel.tsx`（保持 ≤450 行）、`fde-ui/src/components/PatchDiffViewer.tsx`、`fde-ui/src/components/NextActionBar.tsx`、`fde-ui/src/api.ts`、`fde-ui/src/types.ts`、`openspec/contracts/fde-api-v1.0.schema.json`（仅增可选属性，不改 `required`，保持 `fde-portal` 零改动与三方 Schema 0 漂移）。
- **Skill 与测试**：`skills/bandi-harness-driver/SKILL.md` 及新增正/阴性回归单测套件 `tests/unit/test_v44_active_harness_driver.py`。
- **硬边界零破坏**：`vendor/**` 五份只读契约 0 改动；严守 R1/R2/R3/R4/R6；`fde-ui` 首包 ≤115 KiB gz，`fde-portal` 0 字节增重。
