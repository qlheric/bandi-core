# Tasks

## 1. 证据环境真伪元数据契约（Evidence Fidelity）

- [x] 1.1 新增 `v2/fde/evidence_fidelity.py`（零 R2/R6 违禁标识符），实现受控枚举校验 `normalize_fidelity`、脱敏 `unverified_gaps`、服务端强制派生 `verified_by_runner` 以及项目级诚实缺口汇总 `summarize_fidelity_gaps`；同步编写 `tests/unit/test_v44_active_harness_driver.py` 中的正/阴性对照单测（非法枚举拦截、防自伪造 `verified_by_runner=true`、PII/路径脱敏、全演示库触发 `honesty_banner_required=true` 与全量冷开清空缺口）并验证 pytest 通过。
- [x] 1.2 在 `v2/fde/models.py` 为 `Evidence` 增加向后兼容的可选字段 `fidelity: dict[str, Any]`，并在 `v2/fde/store.py` 与 `v2/fde/pg_repository.py` 的 `load_evidence` 中支持旧记录无该字段的零异常反序列化；补齐 `writer.record_evidence`（强制 `verified_by_runner=False`）、`ac_worker_review.promote_ac_run_to_evidence`（仅 Tier-1 实跑通过时服务端置 `verified_by_runner=True`）、HTTP 写路由（`serve_evidence_create` / `ac-runs/{rid}/promote`）及 `v2/fde/api.py:engagement_detail` 可选字段 `fidelity_summary`，运行新旧 Evidence 读写单测与既有 `test_portal_*` 回归确认向后兼容零退化。

## 2. 纯派生主动式状态机驱动器与领域 Rework 抽离

- [x] 2.1 新增 `v2/fde/harness_driver.py`（零第二状态机、零 R2/R6 违禁标识符），实现 10 阶段确定性状态推导 `derive_next_action(data_dir, engagement_id, *, workspace=None)`（输出阶段、阻塞、产物契约、`fidelity_gaps`、`honesty_banner_required` 与可执行 `bandi` 命令）及领域函数 `prepare_ac_rework(data_dir, engagement_id, ac_id, *, actor, reason)`；在 `tests/unit/test_v44_active_harness_driver.py` 中补充覆盖全部高优转移路径（`draft` / `client_rework` 优先 / 口径回查 / 待四眼复核 / 演示库真伪缺失阻断盲绿 / 待发布）的单测并验证通过。
- [x] 2.2 将 `v2/console/fde_routes_delivery.py` 的 `serve_ac_prepare_rework` 改调领域函数 `prepare_ac_rework`，并在 `v2/fde/http_app.py` 挂载只读端点 `GET /api/fde/engagements/{eid}/next`（复用鉴权与项目 Scope 校验，`portal_only=True` 严格返回 404）；补充真实 HTTP 集成测试（正常 200、`portal_only` 404、越权 Scope 403）及 `tests/unit/test_v432_client_rejection_loop.py` 回归并验证全绿。

## 3. 原生 CLI 5 类动作收编与 `apply-pack --dry-run`

- [x] 3.1 在 `v2/fde/patch_git_apply.py` 实现只读预检 `dry_run_apply_patch_handoff_pack`（离线验签、补丁头核验、目标仓 `.git/config` 高危扫描、分支冲突与工作树干净度及基准 SHA-256 校验，对目标仓零字节修改零分支创建）；补充正/阴性单测（含预检前后 `git status` 与分支列表完全不变、高危 `.git/config` 拦截）并验证通过。
- [x] 3.2 新增懒加载模块 `v2/bandi_cli_harness.py` 并在 `v2/bandi_cli.py` 顶层注册 `next`、`deliver`、`takeover`、`pack-export`、`rework` 及 `apply-pack --dry-run`（严守 `bandi_cli.py` 顶层仅标准库导入约定），同步在 `scripts/fde_cli/v20_cmds.py` 的 `ac-dispatch` 补齐 `local_patch_proposal` 与 Docker 测试参数（`D-032`）；通过真实子进程 CLI 回归测试覆盖 `--help`、`bandi next --json`、`bandi deliver`（JSON 与 SEARCH/REPLACE 两种补丁文件）、`bandi takeover`、`bandi pack-export`（含未四眼签认阴性拒绝）、`bandi apply-pack --dry-run` 与 `bandi rework` 并验证全通。

## 4. 只读 MCP 反向驱动工具与可移植外部 Agent Skill 协议

- [x] 4.1 在 `v2/fde/mcp_streamable_http.py` 增量注册只读工具 `bandi_next_action`（`readOnlyHint: true`，返回与 `bandi next --json` 同构的计划 JSON，严守 Origin / `Mcp-Session-Id` / `engagement_scopes` / `portal_only` 404 隔离）并同步更新 `build_a2a_agent_card`；补充 MCP JSON-RPC 2.0 集成单测（授权 200、越权 Scope 拒绝、零文件写入验证）及既有 MCP 回归测试并验证通过。
- [x] 4.2 新增可移植外部强 Agent 反向驱动协议文档 `skills/bandi-harness-driver/SKILL.md`，清晰定义四步闭环、全量 `bandi` 原生 CLI 命令、MCP `bandi_next_action` 接入方式与红线约束（禁写临时 Python 胶水脚本、禁伪造环境真伪标签、守数据密级与四眼原则），并在测试中校验该 Skill 文件存在且覆盖全部必需命令与红线锚点。

## 5. FDE UI 懒加载补丁导入、Apply-Pack 引导与三方 Schema 同步

- [x] 5.1 更新 `openspec/contracts/fde-api-v1.0.schema.json`（仅增可选属性 `Evidence.fidelity` 与 `fidelity_summary`，不改 `required`）与 `fde-ui/src/types.ts`、`fde-ui/src/api.ts`（严禁改动 `fde-portal/src/types.ts`），并在 `v2/console/fde_routes_v20.py` 扩展 `ac-runs/dispatch` 支持受控 `raw_patch_text` / `patch_edits` 沙箱导入（沿用路径囚禁与已鉴权操作员绑定）；运行 `scripts/check_fde_schema_sync.py` 与后端路由单测验证 0 漂移与安全边界。
- [x] 5.2 新增懒加载弹窗 `fde-ui/src/components/PatchImportModal.tsx` 并挂载到 `AcWorkerPanel.tsx`（保持 `AcWorkerPanel.tsx ≤ 450` 行），在 `PatchDiffViewer.tsx` 补丁包导出后展示一键复制 `bandi apply-pack --dry-run` / 落地命令，并在 `NextActionBar.tsx` 呈现 `detail.fidelity_summary?.honesty_banner_required` 未验证环境黄标提示；执行 `fde-ui` `npm run build` 与 `node scripts/check_frontend_budgets.mjs` 验证零 TS 报错且首包 ≤115 KiB gz（`fde-portal` 0 改动）。

## 6. 跨模块集成验证与全仓库硬门禁

- [x] 6.1 运行全部 5 项仓库硬门禁（`scripts/verify.py --level policy`、`scripts/check_contract_drift.py`、`scripts/audit_legacy_retirement.py --check-retired-clean`、`scripts/check_fde_schema_sync.py`、`node scripts/check_frontend_budgets.mjs`）并核验核心文件行数红线（`ac_worker.py ≤ 700`、`patch_sandbox.py ≤ 650`、`worker_runtime.py ≤ 1350`、`http_api.py ≤ 840`、`fde_routes.py ≤ 760`、`AcWorkerPanel.tsx ≤ 450`）全部绿灯。
- [x] 6.2 运行 `tests/unit/test_v44_active_harness_driver.py` 与受影响核心回归套件（`test_v431_*`、`test_v432_*`、`test_v433_*`、`test_fde_v16_*`、`test_portal_*`、`test_console_fde_admin.py`、MCP 相关测试及 `tests/conformance`），确认全部通过且零遗留回归。

## Workflow follow-up

- 全部任务验收完成后，按 OpenSpec 流程同步规格并归档 `v44-active-harness-driver` 变更。
