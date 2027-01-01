# `G:\fde-workbench` 单仓收口迁移等价核验台账（v4.4 Change 5）

> **核验日期**：2027-01-02  
> **目标主仓**：`bandi-core`（当前工作区 `bandi_kernel_freeze_handover`）  
> **被封存实验仓**：`G:\fde-workbench`（最后功能提交 `d4e7bc2`，归档声明提交 `ac9e9f8`）  
> **核验口径说明**：本台账逐项区分「**已无损收编 / 已原生覆盖**」与「**单仓架构收敛后不再迁移（不适用）**」，绝不将已淘汰的双仓外置胶水能力冒充为 100% 逐功能复制。

---

## 一、全部 10 份领域 Skill 无损收编核验矩阵（10/10 = 100%）

已全部经 `v2/fde/security_primitives.py` PII/密钥/宿主机绝对路径零命中校验后无损收编至 `skills/fde-playbooks/`，由 [MANIFEST.json](../skills/fde-playbooks/MANIFEST.json) 记录确定性 SHA-256 指纹与目标角色：

| # | 原包名 | Skill 名称 | 主仓落点 | 目标角色（与 MANIFEST/原件一致） | 脱敏/路径零泄露 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: | :---: |
| 1 | `disc.db-pg@0.1.0` | `pg-index-governance` | `skills/fde-playbooks/disc.db-pg@0.1.0/pg-index-governance/SKILL.md` | `discovery_ard`, `independent_reviewer`, `ops_handover` | PASS | 已收编校验 |
| 2 | `disc.fde-core@0.1.0` | `adversarial-code-review` | `skills/fde-playbooks/disc.fde-core@0.1.0/adversarial-code-review/SKILL.md` | `independent_reviewer` | PASS | 已收编校验 |
| 3 | `disc.fde-core@0.1.0` | `codebase-archaeology` | `skills/fde-playbooks/disc.fde-core@0.1.0/codebase-archaeology/SKILL.md` | `discovery_ard`, `independent_reviewer` | PASS | 已收编校验 |
| 4 | `disc.fde-core@0.1.0` | `dirty-data-remediation` | `skills/fde-playbooks/disc.fde-core@0.1.0/dirty-data-remediation/SKILL.md` | `discovery_ard`, `builder`, `independent_reviewer` | PASS | 已收编校验 |
| 5 | `disc.fde-core@0.1.0` | `pg-index-perf-triage` | `skills/fde-playbooks/disc.fde-core@0.1.0/pg-index-perf-triage/SKILL.md` | `discovery_ard`, `independent_reviewer`, `ops_handover` | PASS | 已收编校验 |
| 6 | `disc.fde-core@0.1.0` | `privacy-pii-guard` | `skills/fde-playbooks/disc.fde-core@0.1.0/privacy-pii-guard/SKILL.md` | `discovery_ard`, `independent_reviewer` | PASS | 已收编校验 |
| 7 | `disc.fde-core@0.1.0` | `sla-incident-triage` | `skills/fde-playbooks/disc.fde-core@0.1.0/sla-incident-triage/SKILL.md` | `independent_reviewer`, `ops_handover` | PASS | 已收编校验 |
| 8 | `disc.sre-sla@0.1.0` | `sre-sla-triage` | `skills/fde-playbooks/disc.sre-sla@0.1.0/sre-sla-triage/SKILL.md` | `independent_reviewer`, `ops_handover` | PASS | 已收编校验 |
| 9 | `vert.pharma-gxp@0.1.0` | `gxp-alcoa-audit` | `skills/fde-playbooks/vert.pharma-gxp@0.1.0/gxp-alcoa-audit/SKILL.md` | `discovery_ard`, `independent_reviewer`, `ops_handover` | PASS | 已收编校验 |
| 10 | `vert.pharma-gxp@0.1.0` | `pharma-cn-compliance` | `skills/fde-playbooks/vert.pharma-gxp@0.1.0/pharma-cn-compliance/SKILL.md` | `discovery_ard`, `independent_reviewer` | PASS | 已收编校验 |

> **主仓同步新增的实战 Skill（超出原仓）**：`skills/bandi-harness-driver/`（Change 1 主动式驱动器协议）与 `skills/bandi-field-discovery-and-cutover/`（Change 4 四行业现场追问 Rubric 与 Pre-Cutover 门禁）。

---

## 二、原 5 大子系统处置与拔雷核验（5/5 均有明确落点或收敛理由）

| 子系统 | 原 `fde-workbench` 模块 | `bandi-core` v4.4 落点 | 处置口径与拔雷说明 |
| :--- | :--- | :--- | :--- |
| **01 MCP 网格** | `01-mcp-mesh/`, `mcp_mesh.py` | `v2/fde/mcp_readonly_host.py`, `v2/fde/mcp_streamable_http.py`, `v2/fde/harness_driver.py` | **部分原生替代 + 设计收敛不再迁移**：主仓已原生提供 Streamable HTTP MCP 服务端与 `bandi next` 驱动协议；旧仓面向多宿主机配置文件写片段（`plan_or_apply_snippet`）与 5 外置工具探活（`run_mcp_doctor`）属双仓私有胶水，单仓收敛后刻意不迁入主仓。 |
| **02 现场摸底与立项** | `02-intake-radar/`, `intake_radar.py` | `v2/fde/intake_radar.py`, `v2/fde/repo_intake.py`, `v2/fde/field_discovery.py`, `bandi radar` / `bandi discover` | **已拔雷吸收**：禁用 SQLite 业务行抽样（仅只读 Schema+行数+疑似 PII 列名）、`zhclean` 改为可选降级、立项 5 件套清除硬编码 `$1200`/假 ROI 并支持多行业预设。 |
| **03 施工与回执闭环** | `03-harness-pipeline/`, `harness_pipeline.py`, `bandi_client.py`, `workflow_engine.py` | `v2/fde/harness_driver.py`, `v2/fde/ac_worker.py`, `v2/fde/gate_branch.py`, `v2/fde/egress_guard.py`, `v2/fde/golden_eval.py`, `v2/fde/noncode_eval.py` | **已原生升级并淘汰双仓胶水**：消灭独立 `BandiClient` 双仓同步漂移债；原生落齐 `deliver`/`takeover`/`pack-export`/`apply-pack`/`rework`/`gate-branch`/`workspace-clone` 与统一出口守卫。 |
| **04 随身值班幕僚** | `04-hermes-ops/`, `hermes_ops.py` | `v2/fde/operate_patrol.py`, `v2/fde/golden_eval.py`（`shadow-diff`）, `v2/fde/template_catalog.py`, `v2/fde/semantics_feedback.py` | **核心能力已原生承接 + 外部 cron 胶水收敛不迁移**：巡检/影子回归/模板目录/三区飞轮已入主仓 64/64 HA 注册表；旧仓依赖外置 Hermes cron 的 `daily-brief.py`/`drift-watchdog.py`/`playbook-sync.py` 私有脚本刻意不迁入主仓。 |
| **05 高管简报与演示** | `05-exec-brief-and-demo/`, `exec_brief.py` | `v2/fde/exec_brief.py`, `v2/fde/handover_report.py`, `fde-portal` 双视角 + 诚实披露卡 | **已拔雷吸收**：零外链 CSP 硬校验、清除外部 CDN、自动附带《自测未覆盖与环境诚实披露卡》（`D-076`/`D-079`）。 |

---

## 三、原 18 份历史测试逐项处置台账（18/18 透明核验）

| # | 原 `G:\fde-workbench\tests\` 文件 | 核心验证意图 | `bandi-core` 对应测试落点 | 处置口径 |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `test_ecosystem_e2e_real_repos.py` | 外置三仓（zhclean/zh-agent-bench/bandi）离线串联 E2E | `tests/unit/test_v44_intake_radar_and_precutover.py` + `tests/unit/test_v44_portal_ux_and_auth.py` | **分模块等价覆盖**（原三仓跨目录串联随单仓收敛不再保留） |
| 2 | `test_harness_pipeline_and_spi.py` | L1 Worker SPI 与密级防降级 | `tests/unit/test_v44_active_harness_driver.py` + `tests/unit/test_v44_layer2_egress_and_clone.py` | 已增强覆盖 |
| 3 | `test_hermes_ops_and_exec_brief.py` | 外置 Hermes 晨报/漂移脚本 + 零外链高管简报 | `tests/unit/test_v44_portal_ux_and_auth.py` + `tests/unit/test_fde_v09_portfolio_patrol_template_lifecycle.py` | **简报/巡检已覆盖；Hermes 外置脚本收敛不迁移** |
| 4 | `test_intake_radar_and_discover.py` | 数据/文档 4 类隐患体检与立项 5 件套 | `tests/unit/test_v44_intake_radar_and_precutover.py` | 已拔雷增强 |
| 5 | `test_mcp_mesh.py` | 外置 MCP 网格五工具探活与宿主机配置片段 dry-run | `tests/unit/test_fde_v31_ha_wiring_mcp_blob_otel.py` + `tests/unit/test_fde_v34_ha_dr_mcp2026_edge.py` | **MCP 服务端已覆盖；私有宿主机配置写入收敛不迁移** |
| 6 | `test_v22_packs_ab_workflows.py` | 能力包注册、只读专员与评测防幻觉 | `tests/unit/test_fde_v22_plugin_slots.py` + `tests/unit/test_v44_subtraction_and_consolidation.py` | 已等价覆盖 |
| 7 | `test_v23_local_forge_and_stress.py` | 只读红线阴性对照与本地端点门禁 | `tests/unit/test_fde_v23_local_reasoning_and_portal_attestation.py` + `tests/unit/test_v44_layer2_gate_branch.py` | **核心安全门禁已覆盖；实验性 ToolForge 收敛不迁移** |
| 8 | `test_v25_bandi_client_and_packs.py` | 双仓客户端 HTTP/CLI 回退与 `db-pg`/`sre-sla` 能力包 | `tests/unit/test_fde_v25_rust_edge_mcp_docling_and_tier.py` + `tests/unit/test_v44_subtraction_and_consolidation.py` | **Skill 已收编校验；旧双仓客户端退场不适用** |
| 9 | `test_v30_ha_and_wasm_sandbox.py` | HA 存储状态与 Rust WASM 沙箱客户端联调 | `tests/unit/test_fde_v30_pg_active_active_and_wasm_sandbox.py` | 已原生覆盖 |
| 10 | `test_v31_mcp_streamable_client.py` | MCP Streamable HTTP 离线自证 | `tests/unit/test_fde_v31_ha_wiring_mcp_blob_otel.py` | 已原生覆盖 |
| 11 | `test_v33_bandi_client_enterprise.py` | MCP 留痕与 HA/Edge Doctor 适配 | `tests/unit/test_fde_v33_ha_pool_mcp_edge_part11_csa.py` + `tests/unit/test_v44_subtraction_and_consolidation.py` | 已增强覆盖 |
| 12 | `test_v34_bandi_client_mcp2026_dr.py` | MCP 2026 无状态核、PEP 与 HA 灾备 | `tests/unit/test_fde_v34_ha_dr_mcp2026_edge.py` | 已原生覆盖 |
| 13 | `test_v35_bandi_client_a2a_trail_proposal.py` | MCP 提案、Part 11 留痕与 A2A 只读投影 | `tests/unit/test_fde_v35_migrate_restore_mcp_a2a_trail.py` | 已原生覆盖 |
| 14 | `test_v36_bandi_client_ha_coverage_injection.py` | 全域零共享盘 HA 覆盖与防注入遥测 | `tests/unit/test_v36_zero_shared_disk_domains.py` + `tests/unit/test_v36_injection_defense.py` + `tests/unit/test_v44_semantics_and_feedback.py` | 已升至 64/64 |
| 15 | `test_v40_keepalive_authority_and_mcp_mesh.py` | 旧外置 `BandiClient` HTTP Keep-Alive 复用与 MCP 网格 | `tests/unit/test_v40_wave3_frontend_cli_bootstrap.py` | **单仓直调后外部 Keep-Alive 客户端与私有 MCP 网格已退场（不适用）** |
| 16 | `test_v41_field_discovery_and_patch_client.py` | Day-1 摸底、补丁提案与验真 | `tests/unit/test_v41_wave3_field_discovery.py` + `tests/unit/test_v41_wave2_patch_sandbox.py` + `tests/unit/test_v44_intake_radar_and_precutover.py` | 已原生覆盖 |
| 17 | `test_v42_golden_shadow_and_handoff_client.py` | 补丁交接包导出、黄金用例与 Shadow-Diff | `tests/unit/test_v42_wave1_repomap_tdrl_handoff.py` + `tests/unit/test_v42_wave2_rich_eval_shadow_diff.py` + `tests/unit/test_v44_layer2_golden_noncode.py` | 已原生覆盖 |
| 18 | `test_v43_hitl_takeover_and_escalate_client.py` | HITL 补丁接管与异构模型升级续跑 | `tests/unit/test_v43_wave2_multifile_hitl_git_apply.py` + `tests/unit/test_v43_wave3_ui_takeover_and_release_guards.py` + `tests/unit/test_v44_active_harness_driver.py` | 已原生覆盖 |

---

## 四、旧仓只读封存与安全无损回滚口径

- **封存策略（方案 A · 已获老大确认）**：不删除 `G:\fde-workbench` 任何历史代码、测试或 Git 提交，仅在旧仓根目录写入 `ARCHIVED.md` 并在 `README.md` 顶部补充只读归档指向，形成可审计本地提交；
- **安全回滚步骤（严禁盲跑 `git reset --hard HEAD~1` 防丢后续提交或未提交改动）**：
  1. 先执行 `git -C G:\fde-workbench status --short` 与 `git -C G:\fde-workbench log -n 3 --oneline` 核对工作区干净及归档提交 SHA；
  2. 针对确认后的归档提交 SHA 执行非破坏性反向提交：`git -C G:\fde-workbench revert --no-edit <archive_commit_sha>`。
