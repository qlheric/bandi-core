# 阶段 0～2 全流程复盘、真机非破坏性实测与关联仓只读审计报告

> **文档角色**：Doc 1（班底 `Bandi v4.3.2` × `stock-tool` 一期阶段 0～2 全流程第一次验收前复盘、运行态非破坏性实测与跨仓只读核查总报告）  
> **目标工作区**：[bandi_kernel_freeze_handover](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover)  
> **审计时间**：2026-12-30 06:55 CST（严格零源码改动、零状态写操作、零 `.env`/Token 读取）  
> **配套文档**：  
> - Doc 2（6 路公网 DeepSearch 行业对标）：[phase-a-deepsearch-industry-benchmarks.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-deepsearch-industry-benchmarks.md)  
> - Doc 3（`v4.4+` 可派单整改方案与门禁）：[phase-a-remediation-dispatch-plan.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-remediation-dispatch-plan.md)  
> - 原始试炼台账：[phase-a-stock-tool-trial-ledger.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-stock-tool-trial-ledger.md)  
> - 38 张实机过程截屏：[phase-a-screenshots](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/reports/phase-a-screenshots/)

---

## 1. 结论先行（一屏总览）

**老大，先给总裁决：**  
经过阶段 0～2 全流程实战检验与本次运行态非破坏性复核，**班底 `v4.3.2` 已经是一套“强验证与防篡改内核”，但仍远不是一套“脱离原开发者后同事/助理或客户老板能独立跑通的工作台与封装交付端”。**

1. **内核真硬核，且 `v4.3.1` + `v4.3.2` 26 项热修已真机兜底**：
   - 影子沙箱隔离、Tier-0 反作弊/AST 锁、断网 Docker 单测、四眼 SoD 防自批、Rust 离线验签、防篡改 HTML 交接报告、单 AC 指纹沿用（`D-043`）与客户驳回反向投影（`D-039`/`D-040`）全部在 `eng-2026-01` 真机跑通；
   - 隔离交付副本 [stock-tool-trial](file:///G:/tmp/bandi-phase-a/stock-tool-trial)（`phase1-delivery`）已完成 8/8 AC 覆盖、12 套后端测试断网 Docker **`80 passed, 2 skipped`**、7 大阶段二演练全绿（[run_stage2_full_rehearsal.py](file:///G:/tmp/bandi-phase-a/deliverables/run_stage2_full_rehearsal.py)）、第 5 版不可变快照已封存，且生产仓 [stock-tool](file:///G:/workagent1/stock-tool) 与 [quant-lens](file:///G:/workagent1/quant-lens) 保持零损伤。
2. **残酷能力实况（25% / 25% / 50% 拆账）**：
   - 本次一期真实交付中，**约 25%** 由班底 Web UI 原生点通（建项、审阅、发布快照、门户批准/驳回、CR 评估、离线 HTML 导出），**约 25%** 由外脑写临时脚本直调班底内核 API 完成（`export_pack.py`、`run_hitl_takeover.py` 等），**约 50%** 完全由外脑（Antigravity + Claude/DSH）在班底之外代工完成（售前盘底与翻译 ARD、搭建隔离 Docker 验证环境、手写 48+ 条先红后绿回归单测、生成全部业务补丁代码、双模型跨文件盲审、浏览器 E2E 与 13 份交付物/演练切换脚本）。
   - **脱离原操作者后的真实后果**：同事或助理只有班底时，会在「口语翻 ARD → 建 Docker 验证镜像 → 写业务代码（本地 8B 写不动）→ 跨文件盲审 → 客户现场封装与远程自愈」环节成片卡死。
3. **本次实测新揪出 1 项阻断级门禁回归 + 2 项残留/隐患**：
   - **🔴 新回归（门禁已红）**：[v2/portal/http_api.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/http_api.py) 因 `v4.3.2` 合入 `D-041`/`D-043` 膨胀至 **961 行**，突破 `< 950` 行模块化硬上限，导致 `pytest tests/unit/test_fde_v16_runtime_modular_schema_stress.py::test_portal_http_api_modular_slimming_targets` 直接报红失败；同时 [v2/console/fde_routes.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/console/fde_routes.py)（917/920）、[AcWorkerPanel.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/AcWorkerPanel.tsx)（550/550）、[patch_sandbox.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_sandbox.py)（648/650）、[ac_worker.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/ac_worker.py)（697/700）、[worker_runtime.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_runtime.py)（1348/1350）及 `fde-portal` 首包（84,602 / 87,040 B，仅余 2,438 B）均已逼近红线。
   - **🟡 代码残留**：[fde-portal/src/portalRequestsPanels.tsx:132](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalRequestsPanels.tsx#L132) 对 CR 确认弹窗备注仍保留 `.slice(0, 80)` 截断（`D-041` 仅移除了 AC 弹窗截断）；[fde-portal/src/portalHelpers.ts:146](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalHelpers.ts#L146) 仍把客户本人无权批准的 CR 列入首屏 TODO（`D-049`）。
   - **🟡 历史遗留脚本陷阱**：[scripts/install_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_autostart.ps1) 仍指向已退役的 `feishu_gateway.py` 与 `m1_serve.ps1`，[scripts/install_console_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_console_autostart.ps1) 硬编码 `G:\Agentwork_v2`，整改时**严禁复活旧模块**。
4. **后续去向与跨文档分工**：
   - 跨行业标杆解法详见 Doc 2（[phase-a-deepsearch-industry-benchmarks.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-deepsearch-industry-benchmarks.md)）；
   - 按 Wave 0（先解堵 `http_api.py` 961 行回归）→ Wave 1（P0 双端信件+CR解锁+白话引导+桌面服务封装+并发扫描/迁移）→ Wave 2（受管 Builder SPI+一键交付+Red-First+口语Pre-Mortem）→ Wave 3（CLI/UI 减法）的可派单蓝图详见 Doc 3（[phase-a-remediation-dispatch-plan.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-remediation-dispatch-plan.md)）。

---

## 2. 阶段 0～2 全流程复盘

### 2.1 阶段 0：售前摸底、三封商务确认信与需求落底（2026-12-29～12-30）

1. **原始输入与“做不到”的诚实摸底**：
   - 业务老板发来 **14 条口语想法 + 验收三句话 + 五条红线**；
   - 只读核查 [bandi_kernel_freeze_handover](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover) 当时 `v4.3.0` 内核发现：班底没有「口语需求分析 / 现状对照 / 矛盾排雷 / 分期」引导能力（**`D-001`**），也没有结合具体仓生成报价工期、白话验收清单、上下游切换回滚方案与通道成本封顶表这“开工前置四件套”的能力（**`D-002`**）。
   - 外脑只读摸底生产仓 [G:\workagent1\stock-tool](file:///G:/workagent1/stock-tool) 确认核心风险：认证中间件与首页仅靠单一口令 `access_token`（[main.py:142-217](file:///G:/workagent1/stock-tool/backend/app/main.py#L142-L217)），且下游 [G:\workagent1\quant-lens](file:///G:/workagent1/quant-lens) 通过每日只读物理快照消费 `stock_tool.db`。
2. **三封商务确认信与 9 笔硬修订锁定**：
   - **第一封**：甲方认可“敢说做不到”和“查数型人话助手”，拍板**隐私 A（持仓交易绝不出内网）**、10 人起 3 角色 + 唯一超管、增加**老板队伍页**、早间推送附一句话实操摘要、先免费企微/微信并附升级价目。
   - **第二封（9 笔硬修订）**：锁定 **¥24,000** 包干价与逾期违约口径、**09:15 昨夜结论与 09:26 早盘宝分两条推**、**旧口令全废 401**、完整自然交易周试用、**独立侧挂库 `team_portal.db` 备份恢复演练**（彻底隔离 `stock_tool.db` 与 `quant-lens`）、21 项关键数字一项一数且停更红标上首页/推荐页、隐私 A 默认拒绝+白名单+独立自验脚本交付、3 个月免费质保与知识产权归属、停用会话口径统一。
   - **第三封签字锁版**：同意 `2027-01-04` 开工基线（后在阶段 2 调整节奏），锁定 **20 条验收清单（≥16/20 + 5 红线零踩）**与双门禁，并提醒先拉清“谁还在用旧口令”。

### 2.2 阶段 1：一期构建、双模型盲审、B2 首轮打回与 `v4.3.1`/`v4.3.2` 双热修（2026-12-30）

| 子阶段 | 关键动作与产出 | 真实踩坑与热修闭环 | 过程实证 |
|---|---|---|---|
| **1A. 隔离建境与摸底** | 用 `git clone --no-hardlinks` 建 [stock-tool-trial](file:///G:/tmp/bandi-phase-a/stock-tool-trial)（`09cfe5e`，零碰原仓与 2.3GB 生产库）；扫清 5 类旧口令残余；拉起 `bandi up --port 18086` 建项 `eng-2026-01`；`bandi discover` 757ms 扫 1,222 文件。 | 暴露 `bandi doctor` 印 `status=None`（`D-003`）及 Windows `data_dir_rw` 误报（`D-004`）、后台重定向 stdout 不 flush 吞掉 `?bootstrap=`（`D-005`）、顶栏按钮折行与命名漂移（`D-006`）、1,000 符号全被 `.py` 吃光且漏扫 `AGENTS.md`/`briefs`/FastAPI 路由（`D-007`）。 | 截屏 `01`～`03` |
| **1B. 沙箱前置与 `AC-1` 首战** | 补建隔离 `bandi-verifier:stock-tool` 镜像与 `10/10` 红灯基线；锁 `ARD v1`；派 `qwen3:8b` 跑 `AC-1`（B2 `apply_dq_gate`）。 | 暴露 Docker 默认关且无子目录/只读重定向（`D-008/009`）、6 组隐式 env（`D-012`）、`qwen3:8b` 长思考 8m57s 腰斩不落 `ac_run`（`D-014/016`）、Red 阶段计 0 条失败（`D-015`）、UI 审阅器点不开 Docker 输出且截丢尾部 `KeyError`（`D-019/022`）、UI 人工接管缺 `test_targets` 误扫 `frontend/e2e` P0 阻断（`D-023/024`）。 | 截屏 `04`～`09` |
| **1C. `v4.3.1` 18 项止血热修** | 由 `agent-cast` Claude + DSH 分 Wave 1/2 施工并合入 `D-030`/`D-031` 收口，总计修清 **18 项**卡脖子缺陷（含 HITL 继承父 `runner`/`test_targets`/预填、Windows CRLF/LF `apply-pack`、失败落盘 `ac_run`、`max_tokens=3072`+`reasoning_effort=none`、`bandi doctor` Rust `30/30` 绿、前端单行防撑爆、Portal 门禁去黑话）。 | `v4.3.1` 亲跑验真：`test_v431_phase_a_field_fixes.py` 9/9 PASS、`verify.py` 5/5、`check_contract_drift.py` 48/48、`check_frontend_budgets.mjs` ok；纯 UI 跑通 `AC-2` 6/6 全绿并 `apply-pack --worktree` 落地。 | 截屏 `10`～`11` |
| **1D. `AC-3`～`AC-8` 全量交付与双盲审** | 推进剩余全量功能并完成 Claude + DSH **32 文件独立盲审**，揪出 **8 颗高危生产雷**（RBAC 漏路由、微信推持仓、`sim_position` 缺 `user_id`、09:26 并发抢跑、B2 分两层、审计链 `BEGIN IMMEDIATE`、旧口令全清理、¥100 计量）全部先红后绿加固。 | 暴露 CLI 缺 `local_patch_proposal`（`D-032`）、8B 写不动多文件并撞 4 步熔断（`D-033`）、单补丁 800 行上限（`D-034`）、`1.07 MB` L0 大屏超 512 KiB 静默跳过误报 `search_not_found`（`D-035`）、客户库 `pyproject.toml` 缺 7 个包（`P-004`）。全量联跑 `42 passed in 22.32s`，发布首批不可变快照。 | 截屏 `12`～`22` |
| **1E. 客户门户首轮打回 B2 与 `v4.3.2` 8 项热修** | 甲方演示实测批准 `AC-2/3/4/6`，但**正式驳回 `AC-1`、`AC-5`、`AC-8`**（`stale` 下 `daily_brief` 结论残留 `建议仓位40%`、推荐接口与页面未彻底清空）。随后通过班底重修 `AC-1/5/8` 至 `44 passed in 26.27s` 并重发布。 | 打回压测揪出 `D-036`～`D-044`：FDE 端看不到客户驳回仍亮 100% 假绿灯（`D-039`）、无一键重修（`D-040`）、全局快照 SHA 粗粒度重审误伤已批的 `AC-2/3/4/6` 暴涨回 8 待批（`D-043`）、端口硬编码 `18087`（`D-037`）、交接报告证据数口径 `9` vs `13` 冲突（`D-044`）。**`v4.3.2` 当场热修上述 8 项**，`AC-2/3/4/6` 按内容指纹沿用，待批降回准确状态。 | 截屏 `23`～`32` |
| **1F. 演示验收 40% 里程碑签字** | 甲方演示复验全票通过（`s5_banner` 8/8、深查 15/15、旧口令 12/12、老板 29/29），按合同释放 40%（¥9,600）款项；门户正式归档 **`7/8` 已批准，诚实保留 `AC-7` 待终验**。 | 暴露缺少分期里程碑签收 `MilestoneSignoff`（`D-045`）、窄屏长英文未换行（`D-046`）、及核心缺口 **FDE↔Portal 缺双向收发信与自动信件总结（`D-047`）**。 | 截屏 `33`～`34` |

### 2.3 阶段 2：单日终验 CR 死锁、Snapshot #5 封存与上线前 6 雷清零（2026-12-30）

1. **单日终验变更请求（CR）与单老板 SoD 死锁（`D-048`～`D-049`）**：
   - 甲方决定取消单独一周试用（删 C5，20→19 条），改为单个真实交易日（Plan B：2026-12-31）按真实时点一次终验；
   - 在客户门户提交 [cr_478b66db62d6d89476088617.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/portal/change-requests/cr_478b66db62d6d89476088617.json)（`submitted_by_email="boss@stocktool.local"`），FDE 评估 `normal` 进入 `pending_approval`（截屏 `35`），回门户批准时被 [v2/portal/change_requests.py:511-512](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/change_requests.py#L511-L512) `self_approval_forbidden` 强拦死锁（截屏 `36`）——**因为 FDE 端没有“代客起草 CR 提案”入口（`D-048`）**，且门户 TODO 仍将该不可自批的 CR 推成首屏待办（`D-049`）。
2. **阶段二加固证据落盘与 Snapshot #5 正式封存**：
   - `AC-7` / `AC-8` 新增 4 条四眼核准证据入账：
     - [ev-acrun_e480a4c877bd.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/evidence/ev-acrun_e480a4c877bd.json)（`AC-7`：09:15/09:26 双推隔离、`watchdog.py` 参数化、断网补推、`trade_calendar` 修复、`dashboard` 自愈/推送/费用聚合）；
     - [ev-acrun_6805841a8857.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/evidence/ev-acrun_6805841a8857.json)（`AC-8`：老板队伍页运维三联板 + `vite build` 零报错）；
     - [ev-acrun_c55302fb6bb6.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/evidence/ev-acrun_c55302fb6bb6.json) & [ev-acrun_f12a33e6d91d.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/evidence/ev-acrun_f12a33e6d91d.json)（`AC-7` 生产并跑 6 雷加固 + 甲方 4 项补充硬规矩）；
   - **Snapshot #5 封存实况**：[current-release.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/portal/current-release.json) 已指向不可变快照 [07329e3d26d03eda09dd88c13672929788a5a1099f2bc576c89cc12e0ef2dc0d.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/portal/snapshots/07329e3d26d03eda09dd88c13672929788a5a1099f2bc576c89cc12e0ef2dc0d.json)（`published_at="2026-12-29T22:02:00.916803+00:00"` 即 12-30 06:02 CST）；交接报告 [bandi-eng-2026-01-handover-report.html](file:///G:/tmp/bandi-phase-a/deliverables/bandi-eng-2026-01-handover-report.html) 更新至 **当前有效 13 条 · 历史已作废 4 条 · 合计 17 条**。
3. **Plan B 并跑 6 颗雷 + 甲方 4 项补充硬规矩 + 7 大演练全绿**：
   - 上线前巡检揪出 **6 颗生产并跑/真实时点雷**：① `jobs.py:_run_morning()` 旧推与 `on_morning_screen_complete` 造成 09:26 双推；② `watchdog.py` 调用硬编码 `LOGS = r"G:\workagent1\stock-tool\logs"` 的 `rotate_logs.py`；③ `refine_shadow_service.py` 硬编码写生产影子库与 Obsidian 记忆库；④ `scheduler.py` 21:35 起服 60s 后因空 `backups/` 触发 2.5GB 补备份告警；⑤ 旧 `push_service.push_message()` 与生产 `8765` 重复发旧告警；⑥ `09:15` 异常与 `09:26` 源故障 L1 告警文案对齐；
   - 随后落地 **甲方 4 项补充硬规矩**：① `STOCKTOOL_PUSH_TITLE_PREFIX=【团队版·终验】`（[team_push_orchestrator.py:27](file:///G:/tmp/bandi-phase-a/stock-tool-trial/backend/app/services/team_push_orchestrator.py#L27)）；② `STOCKTOOL_ORCHESTRATED_PUSH_ALLOW_CATEGORIES` / `ALLOW_CHANNELS` + `muted_trial_sink` 测试期其余全静音（[team_push_orchestrator.py:39-47,105](file:///G:/tmp/bandi-phase-a/stock-tool-trial/backend/app/services/team_push_orchestrator.py#L39-L47)）；③ [cutover_and_rollback_production.ps1](file:///G:/tmp/bandi-phase-a/deliverables/cutover_and_rollback_production.ps1) 切后停旧并跑唯一进程+防双推快检；④ [prepare_20261231_final_acceptance.ps1](file:///G:/tmp/bandi-phase-a/deliverables/prepare_20261231_final_acceptance.ps1) 输出昨夜四表拷贝明细；
   - 全量演练 [run_stage2_full_rehearsal.py](file:///G:/tmp/bandi-phase-a/deliverables/run_stage2_full_rehearsal.py) 输出 `ALL_STAGE2_DRILLS_PASS: true`（18766 杀进程 **6.47s** 自愈、`quant-lens` 81 表 `quick_check=ok`、`team_portal.db` 339 条审计链恢复、切生产 3.51s / 回滚 0.28s 逐字节一致），并紧急补写 13 份交付物中的 [08](file:///G:/tmp/bandi-phase-a/deliverables/08-终验完整证据包与单交易日终验方案.md)、[09（给老板纯人话一页纸）](file:///G:/tmp/bandi-phase-a/deliverables/09-给老板的明天终验一页纸（纯人话·零术语版）.md)、[10（给甲方技术 5 分钟速查）](file:///G:/tmp/bandi-phase-a/deliverables/10-给甲方技术同事的验收端操作速查（5分钟上手）.md)，同时引出 **`D-058`～`D-064`** 终极产品化缺口。

---

## 3. 真实使用与部署场景差距分析

班底的问题不是实验室跑不通，而是**在以下 4 个真实运行与部署场景下暴露出系统性断层**：

| 真实场景 | 现实约束与当前实际跑法 | 暴露出的班底差距与根因锚点 |
|---|---|---|
| **场景 1：本机开发与双系统隔离并跑** | `18086`（班底 FDE+Portal，PID `9220`）与 `18765`（隔离 `stock-tool`，PID `71132`）同机并跑，与生产 `8765` 共存；全靠人工设置 6+ 个环境变量及改造 [stock-tool-trial/scripts/watchdog.py:28-48](file:///G:/tmp/bandi-phase-a/stock-tool-trial/scripts/watchdog.py#L28-L48) 按端口跳过日志轮转才未误伤生产。 | **差距**：班底没有针对多环境并跑的 Tier-0 副作用静态扫描器（**`D-058`**），也没有 `bandi up --workspace --enable-docker` 一站式启动（**`D-012`**）；生产版 [G:\workagent1\stock-tool\scripts\watchdog.py:26](file:///G:/workagent1/stock-tool/scripts/watchdog.py#L26) 硬编码绝对路径的隐患在代码接入阶段未被班底发现。 |
| **场景 2：老板异地真实用法链路（UU 远程 + Tailscale + SSH）** | 老板现实中**通过 UU 远程操控本机看前端页面，同时通过 Tailscale + SSH 连入查看 DSH 定时任务产出与日志**；平时根本不看代码、也不在电脑前敲启动命令，只要一眼能看懂的页面与手机微信结果。 | **差距**：① 班底既未做“纯大白话老板视角”（**`D-060`**），[bandi-eng-2026-01-handover-report.html](file:///G:/tmp/bandi-phase-a/deliverables/bandi-eng-2026-01-handover-report.html) 仍满屏 `l3_acceptance=false`、`SolutionManifest`、`ShadowRun`、`21 CFR Part 11`；② 服务默认死绑 `127.0.0.1`（[v2/fde/http_app.py:49,1421-1423](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/http_app.py#L49)），未利用 Tailscale Serve/LAN 暴露安全预览门户（**`D-063`**）；③ 缺双端异步信件盒，无法把阶段汇报推到老板随手可读的轻量页面（**`D-047`/`D-057`**）。 |
| **场景 3：`quant-lens` 每日 `21:20` 只读耦合与切换黑窗** | [quant-lens](file:///G:/workagent1/quant-lens) 通过计划任务 [install_daily_task.ps1:2-26](file:///G:/workagent1/quant-lens/scripts/install_daily_task.ps1#L2-L26) 每个交易日 **`21:20`** 调用 [snapshot_sync.py:60-180](file:///G:/workagent1/quant-lens/src/quant_lens/core/snapshot_sync.py#L60-L180) 以 SQLite URI `mode=ro` + `PRAGMA query_only=ON` 执行 `Connection.backup` 并锁定 SHA256 清单。 | **差距**：`stock-tool` 一期严禁改动 `stock_tool.db` 表结构，且**任何切生产/复制动作必须严格避开 `21:10–21:35` 黑窗**；班底目前既无“跨仓只读契约检查”，也无“时间黑窗/切换门禁”（**`D-058`/`D-059`**），全靠外脑人工在 [cutover_and_rollback_production.ps1](file:///G:/tmp/bandi-phase-a/deliverables/cutover_and_rollback_production.ps1) 手写拦截。 |
| **场景 4：明日（12/31）员工到本机测试 vs 脱离本机去客户公司运行** | **明日（12/31）**：客户 3 位员工到开发机本机测试，可以勉强靠提前拉好的 `18765`/`18086` + 昨晚连夜补写的 [09](file:///G:/tmp/bandi-phase-a/deliverables/09-给老板的明天终验一页纸（纯人话·零术语版）.md)/[10](file:///G:/tmp/bandi-phase-a/deliverables/10-给甲方技术同事的验收端操作速查（5分钟上手）.md) 一页纸完成；<br>**一旦离开本机搬去客户公司电脑**：无物理邻居在场、换用客户受限 Windows 账号、终端关闭或电脑重启，服务立刻彻底瘫痪。 | **差距（P0 生存断层）**：① 客户门户缺首屏 3 步向导与 19↔8 映射及系统直达（**`D-061`**）；② FDE 工作台与 Portal 完全未做桌面/Windows 服务封装与开机自愈，现有 [install_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_autostart.ps1) 还是已退役飞书+M1 遗留脚本（**`D-062`**）；③ 缺异机体检与环境打包（**`D-064`**）。 |

---

## 4. 25% / 25% / 50% 能力拆账与 R1 五大深层根因痛点

### 4.1 9 大交付环节三元能力对账表（原生 UI 25% / 脚本调核 25% / 外脑代工 50%）

> **本次目录审计实锤**：核查 `G:\tmp\bandi-phase-a\` 磁盘实况，台账中曾提及的临时驱动脚本 `bandi_deliver_ac.py` 甚至已未留存在磁盘，现场仅留有 [export_pack.py](file:///G:/tmp/bandi-phase-a/export_pack.py)（24 行，直调 `build_patch_handoff_pack`）、[export_ac2_pack.py](file:///G:/tmp/bandi-phase-a/export_ac2_pack.py)（401 B）与 [run_hitl_takeover.py](file:///G:/tmp/bandi-phase-a/run_hitl_takeover.py)（63 行，直调 `takeover_ac_run_patch`）——这从物理文件层面直接印证了老大指出的**“操作过程在班底之外、对同事与助理完全黑盒不透明”**问题。

| 序号 | 交付环节 | 归类（A/B/C） | 实际由谁完成 | 同事/助理只靠班底会卡死在哪？ | 关联缺陷 |
|---:|---|---|---|---|---|
| 1 | 售前盘底、14 条口语翻译 ARD/AC、3 封信与四件套 | **C 类（外脑 100%）** | 外脑手读 `stock-tool`、算工期报价、手写 `ard-v2.json` | 面对空白 ARD 表单写不出可机测 AC，也不会提前盘出 `quant-lens`/单口令/微信持仓矛盾 | `D-001, D-002, D-050, D-059` |
| 2 | 目标项目隔离克隆与 Docker 验证镜像搭建 | **C 类（外脑 100%）** | 外脑手建克隆、补 7 个缺失包、构建 `bandi-verifier:stock-tool` | 一跑断网 Docker 单测即撞 `ModuleNotFoundError` 与只读文件系统报错 | `D-008, D-009, D-051, P-004` |
| 3 | 11 套共 48+ 条先红后绿验收测试基线编写 | **C 类（外脑 100%）** | 全部 `test_*.py` 由外脑手写并冻结 | 班底只管跑已有单测、禁止补丁改测试，没有 Red-First 考卷生成/审阅工位 | `D-052` |
| 4 | 核心业务代码编写与沙箱补丁投递（`AC-1`～`AC-8`+加固） | **C 类生成 + B 类投递** | `qwen3:8b` 写不动多文件并撞 4 步熔断；代码由外脑生成，靠脚本调内核注入沙箱 | ① 本地 8B 写不动真实工程，强模型无受管 SPI；② Web UI 无可视化导入补丁一键入沙箱入口 | `D-032, D-033, D-034, D-035, D-053` |
| 5 | 沙箱去 `.git` 隔离、Tier-0/1 验真、四眼 SoD、验签、Worktree 应用 | **A/B 类（班底内核真扛大梁）** | 内核拦截了多次异常吞错与回归；但 `pack → apply → merge` 仍靠脚本串联 | 内核极稳，但缺 UI 一键 `Pack → Verify → Apply → Merge` 流水线导致后台过程不可见 | `D-054` |
| 6 | 全分支 32 文件跨文件双模型盲审（揪出 8 颗生产雷） | **C 类（外脑 100%）** | 手动 `agent-cast` 调 Claude + DSH 只读审 32 文件 | 班底内置盲审只看单次 Diff 且受限于 8B，漏抓跨路由/定时回调/值层泄密隐患 | `D-055` |
| 7 | 拉起 `18765` 预览、真机浏览器 E2E、7 大实战演练 | **C 类（外脑 100%）** | 外脑启停进程、CDP 截屏取证、手写 `run_stage2_full_rehearsal.py` | 班底无目标系统预览托管、无浏览器真机冒烟与切换/自愈演练 Runner | `D-056, D-058` |
| 8 | 客户门户快照发布、AC 批准/驳回、指纹沿用、CR、离线报告 | **A 类（班底 UI 原生）** | 全程可在班底 Web UI 鼠标点通（除阶段二提速调了一次 API） | 卡在缺双端收发信、无 `MilestoneSignoff`、单老板 CR 自审死锁、无白话与首屏引导 | `D-045, D-047, D-048, D-049, D-060, D-061` |
| 9 | 13 份人话交付物、沟通草稿及班底自身 26 项热修 | **C 类（外脑 100%）** | 外脑编写 `01`～`10` 交付物、老板信件及修复班底源码 | 班底只会生成偏工程术语的 HTML 报告，无法自动生成面向上级老板的纯人话信件与指南 | `D-057, D-060` |

### 4.2 R1 五大深层根因痛点深度解剖

1. **痛点 1：前期调研方向笼统，未能提前触及真实用法与客户隐性关切（`D-001/002/007/050/059`）**  
   - **根因**：[v2/fde/field_discovery.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/field_discovery.py) 与 [v2/fde/repo_intake.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/repo_intake.py) 的世界观停留在“只扫代码文件与已有结构化 Brief”，完全没有**运行环境拓扑盘点**与**干系人真实用法访谈**维度。结果 09:15/09:26 拆推、B2 停更必须“闭嘴”、并跑标题前缀、测试期全静音、节后首日质保、`quant-lens` 21:20 避让窗口等 8 条核心运维红线，**全部是在后期被懂业务的老板倒逼提醒才补齐**，而非班底在阶段 0 主动通过 Pre-Mortem 反问出来。
2. **痛点 2：FDE 端与客户验收端缺乏双端自动总结信件与结构化收发机制（`D-047/048/057`）**  
   - **根因**：班底把双方沟通简化成了“FDE 发冰冷 Snapshot + 客户点 Approve/Reject”。全仓库检索 `portal_messages` / `letter_draft` 返回 0 结果；[v2/portal/mailer.py:425-491](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/mailer.py#L425-L491) 只有单向 OTP 邮件。没有双向消息线程，所有打回解释、变更背景与阶段总结只能由老大在微信里“人肉传话”，同时直接引发**单老板 CR 四眼自审死锁（`D-048`）**——因为 FDE 连在门户里“替客户起草变更提案供老板点同意”的信道都不存在。
3. **痛点 3：25%/25%/50% 能力边界不透明，脱离原操作者无法复制（`D-032/033/052~055`）**  
   - **根因**：班底把本地 8B（`qwen3:8b`）当默认执行器，而真实全栈仓一旦遇到跨 3+ 文件重构或 TSX 构建就必撞格式截断与 4 步循环熔断（`worker_runtime.py:278`）。既没有合规接入 Claude/Codex/DSH/强模型的**受管 Builder SPI**，也没有 UI 导入补丁与操作轨迹 **Playbook 回放**，逼得原开发者写一次性脚本从侧门把补丁灌进沙箱，导致班底 UI 看不到“怎么一步步做出来的”，同事接手两眼一抹黑。
4. **痛点 4：非技术老板与甲方技术面对发送/验收材料与门户上手门槛过高（`D-027/049/060/061`）**  
   - **根因**：门户 [fde-portal/src/App.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx) 与 [portalPages.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalPages.tsx) 仍按“合规审计员控制台”设计，首页即抛 `21 CFR Part 11`、`SHA-256`、`AC-7`、`CR`，既缺少**“大白话老板视角 vs 技术审计视角”**切换，也缺少**“① 去哪打开被测系统试 → ② 合同 19 条如何对上 8 条 AC → ③ 回来点哪个按钮”**的首屏 3 步向导，直接导致老板抱怨“得找技术人员翻译半天”，连甲方技术人员拿到指南也不知如何下手，被迫连夜手工补写 [09](file:///G:/tmp/bandi-phase-a/deliverables/09-给老板的明天终验一页纸（纯人话·零术语版）.md) 与 [10](file:///G:/tmp/bandi-phase-a/deliverables/10-给甲方技术同事的验收端操作速查（5分钟上手）.md) 救火。
5. **痛点 5：FDE 与 Portal 未封装且无服务自启自愈，脱离本机即瘫痪（`D-005/012/062~064`）**  
   - **根因**：当前启动班底高度依赖程序员终端 + 6～10 个环境变量 + `127.0.0.1` 硬编码回环绑定（[v2/bandi_cli.py:54,525](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py#L54)）。既没有针对 FDE 的“托盘 + Windows Service”一键安装包（仓库仅存废弃的 Feishu/M1 [install_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_autostart.ps1)），也没有让客户“零安装打开即验”的云端托管/安全远程穿透 Portal，更缺乏搬到客户公司裸机前的环境 Pre-flight 检查包。

---

## 5. `D-001`～`D-064`、`P-001`～`P-004` 与新暴露项全量归并状态矩阵

> 状态口径说明：  
> - **`已热修且已复验`**：已在 `v4.3.1`/`v4.3.2` 修复，且经本次源码 `file:line` 或回归测试/真机 CDP 确认无回退；  
> - **`部分缓解`**：局部症状已修，但底层根因或跨场景约束仍需在 `v4.4+` 根治；  
> - **`未解决/新暴露`**：当前代码实证确认仍未修复，或为本次审计新抓出的回归/残留。

| 编号 | 缺陷 / 环境坑简述 | 当前状态 | 实证依据（`file:line` / 命令输出 / 截图） | 映射整改 ID（Doc 3） |
|---|---|---|---|---|
| **D-001** | 无法接住非技术老板口语想法转 Brief/ARD/AC | **未解决/新暴露** | [field_discovery.py:1-1047](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/field_discovery.py) / [discovery.py:350-465](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/discovery.py#L350-L465) / [copilot_engine.py:90-128](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/copilot_engine.py#L90-L128) 无口语引导向导 | `REM-10` |
| **D-002** | 缺面向非技术甲方的开工前置四件套生成能力 | **未解决/新暴露** | 全仓无结合目标仓自动生成报价/清单/切换回滚/封顶表的生成器 | `REM-10` |
| **D-003** | `bandi doctor` 人读输出 `status=None` 且隐藏失败项 | **已热修且已复验** | [v2/bandi_cli.py:174-187](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py#L174-L187) 改由 `report.get("ok")` 推导并逐项打印 | 已闭环（归档） |
| **D-004** | `bandi-edge doctor` Windows `data_dir_rw` 误报 & 写临时探针 | **部分缓解** | [doctor.rs:187-305](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/rust/bandi-edge/src/doctor.rs#L187-L305) 已修 Windows 误报并清理探针，但默认仍短暂写删 `.tmp` 非真零写入 | `REM-15` |
| **D-005** | `bandi up` 后台 stdout 未 flush 吞掉 `?bootstrap=` 链接 | **已热修且已复验** | [v2/bandi_cli.py:60](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py#L60) `PYTHONUNBUFFERED=1` + [server_entry.py:219-228,270-275](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/server_entry.py#L219-L228) `flush=True`（封装自启见 `REM-05`） | `REM-05`（封装延伸） |
| **D-006** | 顶栏按钮竖折、两排重复入口、命名漂移、建项缺仓路径 & 双 POST | **部分缓解** | CDP 实测 `18086/fde/` 顶栏 `极简引导` 已单行、统一 `3 步向导`；建项缺目标仓路径/目标及重复 POST 仍待收口 | `REM-11`, `REM-14` |
| **D-007** | `repo_intake` 1,000 符号全被 `.py` 吃光、漏 `AGENTS.md`/`briefs`/FastAPI 路由 | **未解决/新暴露** | [repo_intake.py:449,605,627-628,682](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/repo_intake.py#L449) 硬上限 1000 且仅 JSON 抽接口 | `REM-11` |
| **D-008** | Docker 沙箱默认关闭且缺业务仓依赖镜像构建引导 | **未解决/新暴露** | [patch_docker_runner.py:26,29,40-41](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_docker_runner.py#L26-L41) 仍默认裸 `python:3.14-slim` 且关闭 | `REM-09` |
| **D-009** | Monorepo `backend/` 子目录与只读容器路径重定向受阻 | **部分缓解** | `v4.3.1` 已把 monorepo 顶层子目录加进 `sys.path`（`test_v431` 9/9 PASS）；只读容器自动 env/依赖预制待补 | `REM-09` |
| **D-010** | `bandi fde --help` 扁平堆叠大量子命令 | **未解决/新暴露** | `scripts/fde_cli/*.py` 实盘命中 `add_parser(` 含子解析器定义共 **94** 处（高于此前估算的 74 个） | `REM-13` |
| **D-011** | `02 资料与需求` 无 Brief 表单、机会地图错位、原始资料仅看 120 字 | **未解决/新暴露** | [ArdView.tsx:271](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/views/ArdView.tsx#L271) & [ContextLedgerPanel.tsx:432,782-852](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/ContextLedgerPanel.tsx#L782-L852) 仍仅 `.slice(0, 120)` | `REM-14` |
| **D-012** | `bandi up --profile solo` 缺 `--workspace`/`--llm-url`/`--enable-docker` 需配 6 组 env | **未解决/新暴露** | [v2/bandi_cli.py:522-531](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py#L522-L531) `up` 参数仍缺上述快捷项 | `REM-05`, `REM-13` |
| **D-013** | Toast 遮挡按钮、高级选项深藏、全局复选框错位、无 Brief 可锁 ARD | **部分缓解** | [styles.css:1488-1502](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/styles.css#L1488-L1502) 已修复选框对齐；其余 Toast/流程门禁待 `REM-10`/`REM-14` | `REM-10`, `REM-14` |
| **D-014** | Ollama `qwen3:8b` 长思考吃爆 `max_tokens` 截断 JSON | **部分缓解** | [worker_spi.py:78-108,872,889,1162](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_spi.py#L78-L108) 默认 3072 + `reasoning_effort=none`；8B 本身多文件仍写不动 | `REM-07` |
| **D-015** | Red 阶段 `pytest` 漏数 `failed`/`error` 误报 0 条失败 | **已热修且已复验** | [patch_docker_runner.py:71,405-406](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_docker_runner.py#L405-L406) 统一汇总 `passed\|failed\|errors?` | 已闭环 |
| **D-016** | 补丁解析失败不落 `ac_run` 致 HITL 接管入口消失 | **已热修且已复验** | [ac_worker.py:531-566](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/ac_worker.py#L531-L566) & [worker_runtime.py:905](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_runtime.py#L905) | 已闭环 |
| **D-017** | 实时 SSE 运行期间徽章卡死 `排队中 / 步骤 0/4` 且流框缺折叠 | **未解决/新暴露** | 未对 `AcWorkerPanel` 流式框增加可折叠与增量 step 进度（核心文件已 550/550 行） | `REM-14` |
| **D-018** | TDRL 配置 2 轮自修（3 次尝试）在第 2 轮提前终止 | **未解决/新暴露** | `patch_anchor_repair` 连续格式失败后未进入第 3 次尝试（`worker_runtime` / `worker_spi`） | `REM-09` |
| **D-019** | 补丁审阅器「查看 Tier-1 隔离 Docker 输出」按钮点不开 | **已热修且已复验** | `v4.3.1` 修复展示开关并在截屏 `10` 真机复验通过 | 已闭环 |
| **D-020** | TDRL 轮次日志与 `tdrl_attempts` / `tdrl_stopped_reason` 展示矛盾 | **已热修且已复验** | [worker_spi.py:1040-1047,1297-1298](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_spi.py#L1040-L1047) 完整留存每轮轨迹 | 已闭环 |
| **D-021** | `1123×805` 窄屏下补丁审阅器右上角导出与徽章向右溢出 | **已热修且已复验** | `v4.3.1` 修复样式并在 `1366×860` CDP 验证完整显示（`<1000px` 窄屏统归 `REM-14`） | 已闭环（窄屏见 `REM-14`） |
| **D-022** | TDRL 失败摘要只截头部 stderr 警告、截丢尾部真 `KeyError` | **已热修且已复验** | [worker_spi.py:782-784,1085-1089](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_spi.py#L782-L784) 改取尾部 360/1600 字符 | 已闭环 |
| **D-023** | **P0**：HITL 接管缺 `test_targets` 输入且未继承父 `test_targets` | **已热修且已复验** | [patch_takeover.py:107-135,302-471](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_takeover.py#L107-L135) & [PatchDiffViewer.tsx:262,292](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/PatchDiffViewer.tsx#L262) | 已闭环 |
| **D-024** | HITL 表单不预填父补丁也不继承父 Docker 配置 | **已热修且已复验** | [PatchDiffViewer.tsx:552,603](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/PatchDiffViewer.tsx#L552) & `patch_takeover.py` 自动预填继承 | 已闭环 |
| **D-025** | 复核遇 409 SoD 拦截直接关窗只留页顶红条 | **已热修且已复验** | [AcWorkerPanel.tsx:78-82](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/AcWorkerPanel.tsx#L78-L82) 同步触发 Toast 提示 | 已闭环 |
| **D-026** | `04 发布与签收` 下半部堆满 6 个全局治理重卡片且导出不在本页 | **未解决/新暴露** | 单项目发布页仍混杂全局卡片，需配合减法收纳 | `REM-14` |
| **D-027** | 甲方门户 `/portal/` 裸入口残留 `FDE`/`?token=`/`纯邀请令牌` 黑话 | **已热修且已复验** | CDP 实测 `18086/portal/` 门禁已改白话 `客户专属验收入口 / 需要项目邀请凭证`（登录后白话化见 `D-060`） | `REM-04`（登录后延伸） |
| **D-028** | 实时 SSE 单行长 JSON 横向撑爆 1366px 布局 | **已热修且已复验** | [styles.css:851-854](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/styles.css#L851-L854) 已加 `overflow-wrap: anywhere`，CDP 验证零溢出 | 已闭环 |
| **D-029** | 缺前端 React/TSX Tier-1 编译验真通道（`npm test --offline` 失败） | **未解决/新暴露** | [patch_docker_runner.py:35,43,361-370,577-579](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_docker_runner.py#L361-L370) 仍仅跑 `npm test --offline` | `REM-09` |
| **D-030** | HITL 接管抽屉 `只读工作区` 默认填 `.` 而非父 run 外部白名单仓 | **已热修且已复验** | `v4.3.1` 补丁已修并经 `AC-3` 真机截屏 `11` 验证自动选中 `stock-tool-trial` | 已闭环 |
| **D-031** | Windows `autocrlf=false` 检出导致 CRLF 文件 `apply-pack` 假 `base_drift` | **已热修且已复验** | [patch_git_apply.py:384-467](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_git_apply.py#L384-L467) 兼容纯与混合行尾且保防篡改红线 | 已闭环 |
| **D-032** | CLI 缺 `local_patch_proposal`、`--docker-runner/test-targets`、`ac-takeover` | **未解决/新暴露** | [v20_cmds.py:25-29,94-97,129-132](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/fde_cli/v20_cmds.py#L25-L29) `_EXECUTION_MODES` 仍无该模式 | `REM-07`, `REM-13` |
| **D-033** | 本地 8B 对 monorepo 漏 `backend/` 前缀且多文件撞 4 步硬熔断 | **未解决/新暴露** | [worker_runtime.py:278,476,512,1276](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_runtime.py#L278) 默认 `max_steps=4` | `REM-07` |
| **D-034** | 沙箱单补丁 `MAX_DIFF_CHANGED_LINES = 800` 硬上限易阻断新模块 | **未解决/新暴露** | [patch_sandbox.py:58,516-517](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_sandbox.py#L58) 仍硬锁 800 行 | `REM-09` |
| **D-035** | 沙箱静默跳过 `>512 KiB` 大文件却抛误导性 `search_not_found` | **未解决/新暴露** | [patch_sandbox.py:55,263-265,429-430](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_sandbox.py#L55) 仅记 `skipped_large` 未透传报错 | `REM-09` |
| **D-036** | 0 客户可见证据时 `04 发布与签收` 误亮「100% 验收就绪」假绿灯 | **已热修且已复验** | [NextActionBar.tsx:256](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/NextActionBar.tsx#L256) & [ReleasePanel.tsx:127,161](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/ReleasePanel.tsx#L127) | 已闭环 |
| **D-037** | `solo` 单端口模式下邀请链接硬编码错位为 `18087` | **已热修且已复验** | [v2/bandi_cli.py:68](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py#L68) & [v2/console/fde_routes.py:660](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/console/fde_routes.py#L660) + `test_v432` PASS | 已闭环 |
| **D-038** | `solo` 无 SMTP OTP 时 Go-Live 在线签字禁用且无阶段签认替代 | **部分缓解** | [fde-portal/src/App.tsx:450-457](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx#L450-L457) 安全 fail-closed 合理，但缺 `solo` 指引与 `MilestoneSignoff` | `REM-03` |
| **D-039** | **P0**：客户驳回 AC 后 FDE 控制台失明且仍亮 100% 假绿灯 | **已热修且已复验** | [readiness.py:121-170](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/readiness.py#L121-L170), [api.py:33,357,689,763](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/api.py#L33), [portfolio.py:202-205](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/portfolio.py#L202-L205) + 截屏 `32` | 已闭环 |
| **D-040** | 缺「客户打回 → 作废旧证据 → 带驳回原文一键重修」闭环 | **已热修且已复验** | [fde_routes_delivery.py:161-243,835-836](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/console/fde_routes_delivery.py#L161-L243) + `test_v432` PASS | 已闭环 |
| **D-041** | 客户门户 AC 卡片不回显驳回原因且弹窗截断备注 | **已热修且已复验** | [http_api.py:264-280](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/http_api.py#L264-L280) & [portalPages.tsx:419-428,861](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalPages.tsx#L861)（CR 弹窗残留见 `NEW-02`） | `REM-03`（CR 对齐） |
| **D-042** | 门户已决 AC 按钮未禁用 & 概览 KPI 未突出「已驳回 N 项」 | **已热修且已复验** | [portalPages.tsx:740-870](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalPages.tsx#L740-L870) 已修复并真机截屏 `31` 复验 | 已闭环 |
| **D-043** | 局部重发布后全局 SHA 粗粒度重审误伤未改动已批 AC | **已热修且已复验** | [snapshots.py:544-595](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/snapshots.py#L544-L595) + [readiness.py:47-118](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/readiness.py#L47-L118) + 截屏 `31` | 已闭环 |
| **D-044** | 门户与 HTML 交接报告证据总数口径冲突（9 vs 13） | **已热修且已复验** | [handover_report.py:343-345](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/handover_report.py#L343-L345) & 实机 HTML（13 有效 · 4 作废 · 17 合计） | 已闭环 |
| **D-045** | 缺少分期里程碑签收 `MilestoneSignoff` 对象（如 40% 演示签字） | **未解决/新暴露** | 全仓搜 `MilestoneSignoff` / `milestone_signoff` 为 0 匹配 | `REM-03` |
| **D-046** | `01 态势总览` 窄屏长英文未换行 & 门户 Toast 停留时间 | **未解决/新暴露** | `OverviewView.tsx` 窄屏（`<1000px`）AC 标识仍缺 `overflow-wrap: anywhere` | `REM-04`, `REM-14` |
| **D-047** | 缺 FDE ↔ Client Portal 内置双端结构化收发信/AI 自动草稿 | **未解决/新暴露** | 全仓搜 `portal_messages` / `letter_draft` 为 0 匹配；[mailer.py:425-491](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/mailer.py#L425-L491) 仅外发 OTP | `REM-02` |
| **D-048** | **P1**：单老板客户场景 CR 四眼自审拦截造成 `pending_approval` 死锁 | **未解决/新暴露** | [change_requests.py:511-512](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/change_requests.py#L511-L512) 禁自批 + [ChangeRequestPanel.tsx:1-402](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/ChangeRequestPanel.tsx) 无 FDE 代提入口；活体 `cr_478b66db62d6d89476088617.json` 仍卡在 `pending_approval` | `REM-03` |
| **D-049** | 门户 TODO 误列本人无权批准的 CR & 状态中英混用 | **未解决/新暴露** | [portalHelpers.ts:146](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalHelpers.ts#L146) 未过滤 `submitted_by_email === session.email` | `REM-03` |
| **D-050** | 售前口语需求翻译 ARD/AC 引导向导缺失 | **未解决/新暴露** | 同 `D-001`，全仓无口语→EARS/ARD 向导 | `REM-10` |
| **D-051** | 项目验证环境与 Docker 镜像一键托管缺失 | **未解决/新暴露** | 同 `D-008`/`P-004`，无自动按依赖构建 `bandi-verifier:<project>` 流水线 | `REM-09` |
| **D-052** | 先红后绿测试基线（Red-First）生成/审核工位缺失 | **未解决/新暴露** | 沙箱无“补丁前实跑必红基线”绑定工位 | `REM-09` |
| **D-053** | **P0**：缺受管强模型/本机编程助手 Builder SPI 与 UI 可视化补丁投递 | **未解决/新暴露** | 强模型代码只能靠外脑手工写脚本侧灌内核，UI 缺导入/受管派单工位 | `REM-07` |
| **D-054** | Web UI 一键走完 `Pack → Verify → Apply → Merge` 黑盒化 | **未解决/新暴露** | `G:\tmp\bandi-phase-a\export_pack.py` 证明交付流水线仍靠零散脚本串联 | `REM-08` |
| **D-055** | 缺少整仓跨文件（含调用方）双模型盲审门禁 | **未解决/新暴露** | 内置审阅器仅看单次补丁 Diff，未自动拉取 callers 与关联测试 | `REM-08` |
| **D-056** | 缺目标系统预览启动、浏览器真机取证与运维/切换演练 Runner | **未解决/新暴露** | 18765 服务与 [run_stage2_full_rehearsal.py](file:///G:/tmp/bandi-phase-a/deliverables/run_stage2_full_rehearsal.py) 全靠外脑手写与手工拉起 | `REM-08` |
| **D-057** | 缺面向非技术老板的白话交付物与阶段信件自动生成 | **未解决/新暴露** | [handover_report.py:1-407](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/handover_report.py) 仅导工程 HTML，不产人话手册与老板信 | `REM-02`, `REM-12` |
| **D-058** | 缺生产并跑副作用静态扫描与窗口化切换门禁 | **未解决/新暴露** | 阶段 2 六颗并跑雷全靠外脑 `grep` 揪出，切换黑窗靠手工脚本保护 | `REM-06` |
| **D-059** | 缺按风险域触发的前瞻性 Pre-Mortem 风险反问机制 | **未解决/新暴露** | 立项/并跑/切换前无强制反问卡，关键运维红线全靠老板倒逼 | `REM-10` |
| **D-060** | **P0**：缺「非技术老板白话层」，交接报告与门户满屏工程术语 | **未解决/新暴露** | 门户与 [handover-report.html](file:///G:/tmp/bandi-phase-a/deliverables/bandi-eng-2026-01-handover-report.html) 仍含 `21 CFR`/`SolutionManifest`/`OTP`/`SHA-256`，靠手工写 [09](file:///G:/tmp/bandi-phase-a/deliverables/09-给老板的明天终验一页纸（纯人话·零术语版）.md) 救火 | `REM-04` |
| **D-061** | **P0**：客户验收端缺首屏 3 步上手向导、19↔8 映射与被测系统直达 | **未解决/新暴露** | [fde-portal/src/App.tsx:250-506](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx#L250-L506) & [portalPages.tsx:380-882](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalPages.tsx#L380-L882) 均缺失，靠 [10](file:///G:/tmp/bandi-phase-a/deliverables/10-给甲方技术同事的验收端操作速查（5分钟上手）.md) 救火 | `REM-04` |
| **D-062** | **P0**：FDE 与 Portal 完全未封装，无桌面端/系统服务/开机自启与自愈 | **未解决/新暴露** | 现存 [install_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_autostart.ps1) 为退役 Feishu+M1 旧脚本，[install_console_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_console_autostart.ps1) 硬编码 `G:\Agentwork_v2` | `REM-05`, `REM-15` |
| **D-063** | **P0**：默认死绑 `127.0.0.1` 回环，无法局域网/异地安全访问 | **未解决/新暴露** | [bandi_cli.py:54,525](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py#L54)、[http_app.py:49,1421-1423](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/http_app.py#L49) 与 `18086`/`18765` 实机监听均死绑 `127.0.0.1` | `REM-05` |
| **D-064** | 缺客户异机部署体检与离线打包流水线（`Client-Machine Preflight`） | **未解决/新暴露** | 脱离本机到客户裸机缺少端口/依赖/权限体检与一键部署包 | `REM-05`, `REM-06` |
| **P-001** | `bandi_kernel_freeze_handover` 沙箱内 `git` worktree `.git` 指针越界报错 | **未解决/新暴露** | Worktree `.git` 指向主仓外，需预先环境体检与提示 | `REM-15` |
| **P-002** | 只读扫描生产路径偶发权限或文件锁冲突 | **未解决/新暴露** | 需统一由 Preflight 与克隆隔离规范约束 | `REM-09`, `REM-15` |
| **P-003** | `bandi.exe`、`dist` 与 `docker.exe` 不在默认 PATH 需手工注入 | **未解决/新暴露** | 需桌面端打包与 Preflight 自动探测引导 | `REM-05`, `REM-09`, `REM-15` |
| **P-004** | 目标仓 `backend/pyproject.toml` 漏声明 `akshare`/`tushare` 等 7 个包 | **未解决/新暴露** | [stock-tool-trial/backend/pyproject.toml:6-18](file:///G:/tmp/bandi-phase-a/stock-tool-trial/backend/pyproject.toml#L6-L18) 实证缺失，需 `bandi env-build` 扫描 import 自动补全 | `REM-09` |
| **NEW-01** | **🔴 本次新抓门禁回归**：[v2/portal/http_api.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/http_api.py) 膨胀至 **961 行**（上限 `<950`） | **未解决/新暴露** | `pytest tests/unit/test_fde_v16_runtime_modular_schema_stress.py -q` 当场 **1 FAILED**（`AssertionError: 961 < 950`） | **`REM-01`（Wave 0 首修）** |
| **NEW-02** | **🟡 本次新抓代码残留**：CR 确认弹窗备注仍保留 `.slice(0, 80)` 截断 | **未解决/新暴露** | [portalRequestsPanels.tsx:132](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalRequestsPanels.tsx#L132)（`v4.3.2` `D-041` 仅去掉了 `portalPages.tsx:861` 的 AC 弹窗截断） | `REM-03` |

---

## 6. 运行态非破坏性实测与关联仓只读审计实证

### 6.1 运行态服务（`18086` & `18765`）非破坏性走查实证

1. **端口监听与进程拓扑（实锤 `D-063`）**：
   - 经 `Get-NetTCPConnection -LocalPort 18086,18765` + `Win32_Process` 核查：
     - `18086` 仅监听 `127.0.0.1`（PID `9220`，运行 `scripts/fde_server.py --host 127.0.0.1 --port 18086 --data-dir G:\tmp\bandi-phase-a\bandi-data --no-open`）；
     - `18765` 仅监听 `127.0.0.1`（PID `71132`，运行 `uvicorn app.main:app --host 127.0.0.1 --port 18765 --no-access-log`）。
2. **只读 HTTP GET 与 fail-closed 阴性核验**：

| 探测端点 | 状态码 | 脱敏实测返回摘要 | 判定 |
|---|---:|---|---|
| `GET http://127.0.0.1:18086/healthz` | `200` | `{"status":"ok","ok":true,"service":"bandi-fde-server","version":"3.2.0","build":"2026-12-26-v2.4-fde-enterprise","uptime_seconds":8467.42}` | 健康存活 |
| `GET http://127.0.0.1:18086/readyz` | `200` | `{"status":"ready","ready":true,"service":"bandi-fde-server","version":"3.2.0","checks":{"data_dir":"ok","auth_config":"ok"}}` | 就绪 |
| `GET http://127.0.0.1:18086/fde/` | `200` | `<title>BANDI // FDE OPERATIONS</title>`，加载 `/fde/assets/index-B7XKyceX.js` | 预构建 SPA 正常 |
| `GET http://127.0.0.1:18086/portal/` | `200` | `<title>BANDI // CLIENT PORTAL</title>`，加载 `/portal/assets/index-0V-Cn58v.js` | 预构建 SPA 正常 |
| `GET http://127.0.0.1:18086/api/fde/projects`（无 Token） | **`401`** | `{"error":{"code":"unauthorized","message":"缺少或错误的 X-Console-Token。"}}` | fail-closed 阴性 PASS |
| `GET http://127.0.0.1:18086/api/fde/health` & `/overview`（无 Token） | **`401`** | 同上 | fail-closed 阴性 PASS |
| `GET http://127.0.0.1:18765/` | `200` | `<title>股票智能监控 · 选股 · 波段交易辅助工具</title>`（无 `localStorage.stockpulse_token` 注入） | 旧口令注入已清零 |
| `GET http://127.0.0.1:18765/api/v1/health` | `200` | `{"code":0,"msg":"ok","data":{"status":"ok","app":"stock-tool-backend","db":"ok","time":"2026-12-30T06:49:52"}}` | 健康存活 |
| `GET http://127.0.0.1:18765/api/v1/system/status`（未认证） | **`401`** | `{"code":401,"msg":"登录已失效或未授权，请使用个人账号重新登录（旧口令已作废）","data":null}` | 旧单口令已作废 |

3. **无头 Chrome CDP（`1366×860`）只读巡检**：
   - `18086/fde/`：`consoleErrors=[]`、`exceptions=[]`、`scrollWidth === innerWidth`（1366px 零溢出）；门禁弹窗 `BANDI // INTERNAL ACCESS GATE` 后可见顶栏单行 `极简引导` 与统一 `3 步向导`。
   - `18086/portal/`：`consoleErrors=[]`、`exceptions=[]`、零横向溢出；门禁文案已改大白话（`客户专属验收入口 / 需要项目邀请凭证`，`D-027` 生效），未认证 `/api/portal/session` 返回 `401`；但登录前/后均缺少首屏 3 步引导、19↔8 映射与直达系统卡片（`D-060`/`D-061`）。
   - `18765/`：`consoleErrors=[]`、`exceptions=[]`、零横向溢出；渲染 `StockPulse 团队版登录`。
4. **非涉密运行元数据核查（[eng-2026-01](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01)）**：
   - [engagement.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/engagement.json)：`data_level="L2"`、`stage="discovery"`；[ard-v2.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/ard-v2.json) 锁定 `AC-1`～`AC-8`；
   - `ac-runs/` 含 **28** 个运行记录，`evidence/` 含 **17** 条证据文件，`portal/snapshots/` 含 **5** 份不可变快照，[go-live-packet.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/go-live-packet.json) `status="ready"`、`signoffs=[]`（含 11 条快照前打包证据，随后 `ev-acrun_c55302fb6bb6` 与 `ev-acrun_f12a33e6d91d` 入账并封存 Snapshot #5 `07329e3d...`）；[cr_478b66db62d6d89476088617.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/portal/change-requests/cr_478b66db62d6d89476088617.json) 仍处 `pending_approval`（实证 `D-048` 死锁）。

### 6.2 班底主仓门禁回归与实证留痕对账

1. **自动化门禁实测输出**：
   - `scripts/verify.py --level policy`：**5/5 PASS**（`R1`, `R2`, `R6`, `RECEIPTS`, `CREDENTIALS`）；
   - `scripts/check_contract_drift.py`：**OK**（48 份文件匹配 `FREEZE.sha256`）；
   - `scripts/audit_legacy_retirement.py --check-retired-clean`：**`{"ok": true, "lingering_paths": [], "import_violations": [], "has_legacy_feishu_extra": false}`**；
   - `node scripts/check_frontend_budgets.mjs`：**`ok: true`**（`fde-ui` `110,634 / 117,760 B`；`fde-portal` `84,602 / 87,040 B`）；
   - `pytest tests/unit/test_v431_phase_a_field_fixes.py tests/unit/test_v432_client_rejection_loop.py -q`：**15 passed in 4.83s**；
   - `pytest tests/unit/test_portal_static.py tests/unit/test_console_fde_admin.py -q`：**58 passed in 3.22s**；
   - `pytest tests/unit/test_fde_v07_integrity_and_convergence.py tests/unit/test_fde_v33_ha_pool_mcp_edge_part11_csa.py tests/unit/test_v42_wave1_repomap_tdrl_handoff.py -q`：**22 passed in 18.84s**；
   - **🔴 失败项**：`pytest tests/unit/test_fde_v16_runtime_modular_schema_stress.py tests/unit/test_fde_v12_ops_slimming_index_policy.py tests/unit/test_fde_v15_metallic_ui_workflow_portal.py -q` → **1 failed, 13 passed**（`test_portal_http_api_modular_slimming_targets`: `AssertionError: v2/portal/http_api.py 仍过大：961 行`，`assert 961 < 950`）。
2. **核心文件行数水位（7 预算文件实测）**：
   - `v2/portal/http_api.py` = **961 / 950 🔴**；`v2/console/fde_routes.py` = `917 / 920`；`fde-ui/src/components/AcWorkerPanel.tsx` = `550 / 550`；`v2/fde/patch_sandbox.py` = `648 / 650`；`v2/fde/ac_worker.py` = `697 / 700`；`v2/fde/worker_runtime.py` = `1348 / 1350`；`fde-portal/src/App.tsx` = `506 / 600`（外加 `v2/fde/http_app.py` = `1449 / 1500`）。
3. **38 张截图一致性**：[docs/reports/phase-a-screenshots/](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/reports/phase-a-screenshots/) 目录实盘存在 `01`～`38` 共 **38 张 PNG**，与 [phase-a-stock-tool-trial-ledger.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-stock-tool-trial-ledger.md) 逐一对应一致。

### 6.3 交付物与关联仓只读审计证据及零额外改动基线

1. **交付物目录 13 项文件 SHA-256 基线（[G:\tmp\bandi-phase-a\deliverables](file:///G:/tmp/bandi-phase-a/deliverables/)）**：

| 文件 | 字节 | SHA-256 | 反映的班底缺失 |
|---|---:|---|---|
| [01-可运行新版与备份恢复脚本说明.md](file:///G:/tmp/bandi-phase-a/deliverables/01-可运行新版与备份恢复脚本说明.md) | 2,831 | `762C3B307FE76004C71D3EC09B6AB0631713F12B78E1681CCC8CC6FAB93FF994` | 缺人话运维/切换手册（`D-057`/`D-064`） |
| [02-人话使用说明书-权限说明与故障处置.md](file:///G:/tmp/bandi-phase-a/deliverables/02-人话使用说明书-权限说明与故障处置.md) | 3,547 | `D0DFA3B625843BB5DF6EA525B70C20AE200BC0E387A63D82DBB21CFB5281BCF4` | 缺白话用户文档（`D-057`/`D-060`） |
| [03-一期已做未做与边界诚实清单.md](file:///G:/tmp/bandi-phase-a/deliverables/03-一期已做未做与边界诚实清单.md) | 4,205 | `4F862F162D5C03B8E04A8BCB591AC459F07399F87F6289637A4222EDED741DA3` | 实证 `1.07MB` L0 大屏因 `D-035` 跳过 |
| [04-验收演练记录与quant-lens零损伤证明.md](file:///G:/tmp/bandi-phase-a/deliverables/04-验收演练记录与quant-lens零损伤证明.md) | 8,054 | `635C1C3201E9FEE822B8A9066D112E0004061A6E0F66B5208402D5E2EE5A523F` | 人工补演练取证报告（`D-056`/`D-057`） |
| [05-06-07-隐私自验-质保SLA-归属与零后门承诺.md](file:///G:/tmp/bandi-phase-a/deliverables/05-06-07-隐私自验-质保SLA-归属与零后门承诺.md) | 3,073 | `EEC58A622DEBAA7E5063F794963CA67C638DF501E5F9B1142071F4BE7936E252` | 人工补商务 SLA/归属（`D-002`/`D-057`） |
| [08-终验完整证据包与单交易日终验方案.md](file:///G:/tmp/bandi-phase-a/deliverables/08-终验完整证据包与单交易日终验方案.md) | 9,745 | `9F1BDE7F7A79C7FC423000110CDEA22845135475623D36E2E4797A5066DD4212` | Plan B 9 项演练与单日终验总账 |
| [09-给老板的明天终验一页纸（纯人话·零术语版）.md](file:///G:/tmp/bandi-phase-a/deliverables/09-给老板的明天终验一页纸（纯人话·零术语版）.md) | 6,360 | `C3B1199515891AD5BB694C3780E3390BC0FF479310806DC16235EBD50B67B5BB` | **直接人工兜底 `D-060`**（致歉黑话并给零术语 6 步） |
| [10-给甲方技术同事的验收端操作速查（5分钟上手）.md](file:///G:/tmp/bandi-phase-a/deliverables/10-给甲方技术同事的验收端操作速查（5分钟上手）.md) | 6,446 | `BADAD5EED6D65A6EDF977D423659CC724231699009197C3872AE2DA4C47B3896` | **直接人工兜底 `D-061`**（拆清 18765 vs 18086 与 19↔8） |
| [bandi-eng-2026-01-handover-report.html](file:///G:/tmp/bandi-phase-a/deliverables/bandi-eng-2026-01-handover-report.html) | 19,757 | `4CD98579628D2D53A8D8E49DE5E4596CCBFB5136B79A8A502DC2A5150B3F85E3` | 验真 `D-044` 修复，但暴露 `D-060` 工程黑话 |
| [cutover_and_rollback_production.ps1](file:///G:/tmp/bandi-phase-a/deliverables/cutover_and_rollback_production.ps1) | 13,331 | `96BE2805BC6683C6BFAEB7E789C5987CCBD2BF019AB6B85A59079C1F2DE77FEC` | **兜底 `D-058`/`D-064`**（避 `21:10–21:35` 窗口与停旧防双推） |
| [prepare_20261231_final_acceptance.ps1](file:///G:/tmp/bandi-phase-a/deliverables/prepare_20261231_final_acceptance.ps1) | 16,595 | `3E9764B17B5FAFDD026669194D9E62E900859F8EEB4C798A7004296961DFFC53` | **兜底 `D-058`/`D-064`**（白名单内存读配置、表新鲜度检查） |
| [run_stage2_full_rehearsal.py](file:///G:/tmp/bandi-phase-a/deliverables/run_stage2_full_rehearsal.py) | 22,649 | `15FA4BA8C473B1030F1B8897DF0C5CC24F24792D5DAAE2F32014C29CD784C732` | **兜底 `D-056`**（7 大实战演练总 Runner） |
| [toggle_demo_dq_banner.ps1](file:///G:/tmp/bandi-phase-a/deliverables/toggle_demo_dq_banner.ps1) | 2,065 | `79279243B2DB3EEE379261D9D379B9C9EDC7FA487AAA3A99117E32E846DCF50E` | B2 `ok`/`stale` 现场演示切换器 |

2. **关联仓只读核查与零额外改动基线**：
   - [stock-tool-trial](file:///G:/tmp/bandi-phase-a/stock-tool-trial)（`phase1-delivery`）：`git status --short` 为空；`team_push_orchestrator.py:27,39-47,105`、`verify_privacy_a_egress.py`（112 行 6 项核验）、`watchdog.py:28-48`（端口≠8765 跳过轮转）全部在位。
   - [stock-tool](file:///G:/workagent1/stock-tool)（生产基准）：`git status --short` 仅含甲方确认 2 份 `briefs/*.md`；跟踪代码/配置/DB **0 修改**；`main.py:142-217` 确认旧单口令与回环注入原貌，`watchdog.py:26` 确认硬编码生产路径。
   - [quant-lens](file:///G:/workagent1/quant-lens)：`git status --short` 为空；`install_daily_task.ps1:2-26` + `snapshot_sync.py:49-180` 确认每日 `21:20` `mode=ro` + `Connection.backup` + SHA256 物理快照契约 100% 完好。
   - **班底主仓相对任务前基线零额外改动证明**：`git status --short` 除本次新建的 `docs/phase-a-*.md` 报告文档外，任务前既有的 43 个 `v4.3.1`/`v4.3.2` 跟踪文件改动与 5 个既有未跟踪路径（`docs/phase-a-stock-tool-trial-ledger.md`、`docs/reports/phase-a-screenshots/`、`fde-ui/review-receipts/`、`tests/unit/test_v431_phase_a_field_fixes.py`、`tests/unit/test_v432_client_rejection_loop.py`）均保持原样、零额外改动。
