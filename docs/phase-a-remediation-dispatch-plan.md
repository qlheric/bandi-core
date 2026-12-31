# 班底（Bandi）v4.4+ 可派单执行整改方案与验收门禁

> **文档角色**：Doc 3（基于一期 `stock-tool` 真实试运行复盘、非破坏性实测与 6 路公网 DeepSearch 标杆对标的可执行整改派单蓝图）  
> **目标工作区**：[bandi_kernel_freeze_handover](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover)  
> **配套文档**：  
> - Doc 1：[阶段 0～2 全流程复盘、真机非破坏性实测与关联仓只读审计报告](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-retrospective-and-live-audit.md)  
> - Doc 2：[多路公网 DeepSearch 跨行业对标调研与可迁移机制报告](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-deepsearch-industry-benchmarks.md)  
> - 原始试运行台账：[phase-a-stock-tool-trial-ledger.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-stock-tool-trial-ledger.md)

---

## 1. 结论先行 & 仓库硬门禁红线

**结论先行**：老大，班底（Bandi）在 `v4.3.1` + `v4.3.2` 实战热修后已跑通「单仓库 AC 交付、不可变快照发布、AC 细粒度指纹沿用与打回返工」的内核闭环，但本次实测同时暴露了一个**已发生的门禁回归**（[v2/portal/http_api.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/http_api.py) 膨胀至 **961 行**，击穿 `< 950` 行上限，导致 `test_portal_http_api_modular_slimming_targets` 失败）以及 **5 大结构性短板**（口语需求无 Pre-Mortem 向导、FDE 与 Portal 无双向信件及单人 CR 死锁、非技术老板白话 UX 缺失、无桌面/服务化封装与远程/异机预检包、无受管强模型 Builder SPI 与多环境并发副作用扫描）。

因此，**班底 `v4.4+` 整改不采取推倒重来，而采用「Wave 0 先止血解锁 → Wave 1 打通异机独立交付与双端闭环（P0）→ Wave 2 补齐受管 AI 工程闭环与售前 Pre-Mortem（P1）→ Wave 3 推进 CLI/UI 减法收口（P2–P3）」的四波次渐进演进策略**：
1. **Wave 0（前置立刻执行，`REM-01`）**：优先对 `v2/portal/http_api.py`（961 → ≤840 行）、`v2/console/fde_routes.py`（917/920 仅余 3 行）、`fde-ui/src/components/AcWorkerPanel.tsx`（550/550 零余量）做纯模块化拆解，并确立 `fde-portal`（当前 `index-*.js.gz` 为 `84,602 B / 87,040 B`，仅余 ~2.4 KiB）新增页面一律异步懒加载的架构约束。**Wave 0 不绿，严禁向 Wave 1 合并任何新增逻辑。**
2. **Wave 1（P0 主干，可分 3 条并行泳道，`REM-02`～`REM-06`）**：直接解除“脱离原操作者 + 脱离本机就跑不转”的生存阻断——打通 FDE↔Portal 异步双端收发信与 AI 人审白话信件（L2 气隙外发 fail-closed）、FDE 代提 CR 解锁单人审批 SoD 死锁与阶段 `MilestoneSignoff`、Portal 首屏 3 步向导+双视角切换+19↔8 映射+被测系统直达、FDE Tauri+WinSW 封装与 Portal 双模安全暴露（含 `0.0.0.0` LAN 扫码 / Tailscale Serve / Cloudflare Tunnel / `frp` 与 `Client-Machine Preflight`）、以及 Tier-0 并发副作用静态扫描 + 窗口化切生产门禁 + `eng-2026-01` 既有 `bandi-data` 无损向后兼容迁移/回滚器。
3. **Wave 2（P1 提效，可分 2 条并行泳道，`REM-07`～`REM-12`）**：把「50% 人工/外脑代工」正式纳入班底受控平台——受管外部 Builder SPI（Claude/Codex/DSH/本地强模型 + 四眼 SoD + L2 气隙外网强拒）与可复跑 Playbook 轨迹、UI 一键 `Pack → Verify → Apply → Merge` 与跨文件盲审门禁、Red-First 测试基线与项目级 Docker 验证镜像构建（含 React/Vite `tsc/build` 与 `>512 KiB` 大文件透明诊断）、口语→EARS/ARD/AC 向导与动态 Pre-Mortem 反问卡、以及多语言 `repo_intake` 与分受众交付包导出。
4. **Wave 3（P2–P3 收口，`REM-13`～`REM-15`）**：将 94 个扁平 CLI 子命令收敛为 5 大动词族、拆分 `ContextLedgerPanel` 与修复窄屏样式、将 `bandi-edge doctor` 探针升级为真零写入并清理/归档历史残留的 Feishu/M1 自启脚本。

### 仓库硬门禁红线（所有后续执行会话必须无条件遵守）

任何派单执行会话在提交代码或宣告通过前，均须逐条核对以下 **6 条不可违背的仓库红线**：

| 红线编号 | 门禁条款与源码锚点 | 强制约束与避坑警示 | 必跑验收命令 |
|---|---|---|---|
| **G-1** | **五份契约只读**（`vendor/**`） | `vendor/**` 维持 `-text` 字节身份，**严禁手改且 V2 绝不定义第六份契约**；48 个冻结文件哈希必须与 `FREEZE.sha256` 逐字节一致。 | `python scripts/check_contract_drift.py`（exit 0，48/48 OK） |
| **G-2** | **退役防回流**（[scripts/audit_legacy_retirement.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/audit_legacy_retirement.py)） | **严禁复活**已退役的 `v2/touch`（飞书）、M1、`v2/console/server.py`、旧 3D 剧院前端或 `scripts/install_autostart.ps1` 中的 Feishu/M1 单元；极简 `v2/bridge/` 与 `v2/chain.py` 仅作只读契约翻译核，新功能不得依赖它们。 | `python scripts/audit_legacy_retirement.py --check-retired-clean`（`ok: true`） |
| **G-3** | **R1 / R2 / R6 制度红线**（[scripts/verify.py:120-175](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/verify.py#L120-L175)） | **① R1**：`v2/**`（除 `v2/bridge/**`）禁建第二个 `run.status` / `RunState` 状态机。<br>**② R2（高危踩坑预警！）**：`v2/**`（除 `v2/bridge/**` 与 `R2_ALLOWED` 显式白名单）**禁止出现任何含 `idempot`、`budget`、`audit` 子串的 Python 代码标识符**（`tokenize` 扫描 `NAME` token，含函数名、变量名、参数名、类名）。新增双端信件/预检/签署/去重模块时，**严禁使用 `idempotency_key`、`audit_log`、`token_budget` 等命名**，请改用 `dedup_key`、`event_journal`、`signoff_record`、`max_output_tokens`。<br>**③ R6**：同一 `.py` 文件内禁止同时出现 `stderr` 与 `returncode`/`success=` 判定成败。 | `python scripts/verify.py --level policy`（5/5 PASS，exit 0） |
| **G-4** | **7 核心文件行数上限 & 双前端 gzip 预算**（[scripts/check_frontend_budgets.mjs](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/check_frontend_budgets.mjs)、[test_fde_v16_runtime_modular_schema_stress.py:98-105](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/tests/unit/test_fde_v16_runtime_modular_schema_stress.py#L98-L105)） | **7 核心文件硬上限（当前实测行数）**：<br>• `v2/fde/patch_sandbox.py <= 650`（当前 648，余 2 行）<br>• `v2/fde/ac_worker.py <= 700`（当前 697，余 3 行）<br>• `v2/fde/worker_runtime.py <= 1350`（当前 1348，余 2 行）<br>• `v2/console/fde_routes.py <= 920`（当前 917，余 3 行）<br>• `v2/portal/http_api.py < 950`（当前 **961 🔴 已越界**）<br>• `fde-ui/src/components/AcWorkerPanel.tsx <= 550`（当前 550，余 0 行）<br>• `fde-portal/src/App.tsx <= 600`（当前 506，余 94 行）<br>**双前端首包 gzip 上限**：`fde-ui <= 115 KiB`（当前 110,634 / 117,760 B，须保留 `PatchDiffViewer`、`GoldenShadowEvalPanel` 懒加载 chunk）；`fde-portal <= 85 KiB`（当前 84,602 / 87,040 B，**仅余 2,438 B**，须保留 `portalDeliveryProof` 懒加载 chunk）。**新增功能一律落入独立新文件 + 前端 `React.lazy()` 异步分包！** | `node scripts/check_frontend_budgets.mjs` + `pytest tests/unit/test_fde_v16_runtime_modular_schema_stress.py -q` |
| **G-5** | **三方 Schema 一致性守卫**（[scripts/check_fde_schema_sync.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/check_fde_schema_sync.py)） | `openspec/contracts/fde-api-v1.0.schema.json`、`fde-ui/src/types.ts`、`fde-portal/src/types.ts` 与 `v2/fde/api.py:get_engagement_detail` 四方必须同步；严禁向 `fde-portal` 泄漏内部供应商、盲审或工作区绝对路径字段。 | `python scripts/check_fde_schema_sync.py`（exit 0） |
| **G-6** | **`openspec/` 规格优先流程** | 按仓库协作约定，凡涉及系统级新能力/新状态机/跨端协议的整改项（`REM-02` 双端收发信、`REM-03` `MilestoneSignoff`/FDE 代提 CR、`REM-05` 桌面与服务封装、`REM-06` 并发扫描与数据迁移、`REM-07` 受管 Builder SPI、`REM-10` 口语向导与 Pre-Mortem），**开工编码前须先走 `openspec/` 提案与 Delta Spec，再进入 TDD 实施**（调用 OpenSpec CLI 时附带 `OPENSPEC_TELEMETRY=0`）。 | `openspec validate` / `openspec/changes/` 规格齐备 |

---

## 2. 根因七大归类与 Wave 0/1/2/3 演进拓扑

### 2.1 七大深层根因归类体系（100% 映射 `D-001`～`D-064`、`P-001`～`P-004` 与 R1(1～5)）

| 根因归类枚举 | 统领痛点与核心症结 | 覆盖缺陷编号与 R1 痛点 | 对应整改项 |
|---|---|---|---|
| **`[需求与Pre-Mortem]`** | 前期调研方向停留在纯仓库静态扫描，未能提前反问「真实用户怎么打开/谁在哪里看/跨仓谁读我的库/怎么切生产」，且口语需求到 ARD/AC 全靠外脑手写。 | `D-001, D-002, D-007, D-050, D-059`<br>（**R1-1**） | `REM-10`, `REM-11` |
| **`[双端通信与白话UX]`** | FDE 端与 Client Portal 之间只有单向“发布快照 + 点赞/驳回”，没有双向信件沟通、AI 白话总结草稿、FDE 代提 CR 解锁、阶段性里程碑签认与非技术老板首屏向导（被迫靠手工写 `09`/`10` 一页纸兜底）。 | `D-027, D-038, D-041 / NEW-02, D-045, D-046, D-047, D-048, D-049, D-057, D-060, D-061`<br>（**R1-2, R1-4**） | `REM-02`, `REM-03`, `REM-04`, `REM-12` |
| **`[受管AI与透明工作流]`** | 本地 8B 模型写不动多文件业务代码，强模型（Claude/Codex/DSH）又游离于系统之外，导致 50% 人工/外脑代工路径无法留痕复用；同事/助理接盘缺乏 UI 补丁导入、盲审与一键交付通道。 | `D-014, D-032, D-033, D-053, D-054, D-055, D-056`<br>（**R1-3**） | `REM-07`, `REM-08` |
| **`[沙箱与验证环境]`** | 沙箱默认裸镜像缺项目依赖、未适配 React/Vite `tsc/build`、无“先红后绿”测试基线工位、TDRL 轮次早停，且 `>512 KiB` 大文件被静默跳过后引发误导性 `search_not_found`。 | `D-008, D-009, D-018, D-029, D-034, D-035, D-051, D-052`, `P-001`～`P-004` | `REM-09` |
| **`[打包封装与远程访问]`** | FDE 与 Portal 依赖人工敲命令行、`127.0.0.1` 硬编码绑定、无托盘/Windows Service 自愈自启、无安全远程暴露与异机预检/迁移打包，脱离原开发者和本机即瘫痪。 | `D-004, D-005, D-012, D-062, D-063, D-064`<br>（**R1-5**） | `REM-05`, `REM-15` |
| **`[并发隔离与切换门禁]`** | 多环境同机并跑缺少仓级静态副作用扫描器（硬编码生产路径/双推/日志轮转），缺少切生产窗口防撞门禁（如 `quant-lens` `21:10–21:35`）与 `bandi-data` 版本化兼容迁移机制。 | `D-058, D-064` + 阶段 2 六颗雷与四条硬规矩 | `REM-06` |
| **`[UI减法与CLI治理]`** | 关键文件逼近或突破行数/gzip 预算上限；94 个扁平 CLI 子命令让非原开发者无从下手；FDE 工作台存在 Toast 遮挡、SSE 进度/折叠卡滞、`04` 页重卡堆砌与 Context 台账混排。 | `D-010, D-011, D-013, D-017, D-026, D-046` + `http_api.py` **961 行回归** | `REM-01`, `REM-13`, `REM-14` |

### 2.2 Wave 0～3 并发与串行依赖拓扑图

```text
[Wave 0 · 门禁解堵 (串行前置，1 单先落)]
  REM-01: http_api.py (961→~820) + fde_routes.py (917→~750) + AcWorkerPanel.tsx (550→~420) + Portal 懒加载基线
       │
       ├──(解锁 Portal 路由扩展 & 前端分包)──────────────────────────────┐
       ▼                                                                ▼
[Wave 1 · P0 生存闭环 (3 条并行泳道)]                              [同步并行泳道 C/F]
  泳道 A (双端协同数据核):                                           泳道 C (封装与远程):
    REM-02 (双端消息 + AI信件草稿, L2 fail-closed)                     REM-05 (Tauri+WinSW + Portal双模 + 远程安全暴露 + 异机Preflight)
       │ (提供信件联动与消息挂载点)                                      │ (调用迁移后的安全路径与服务探针)
       ▼                                                           泳道 F (并发防雷与数据兼容):
    REM-03 (FDE代提CR解SoD死锁 + MilestoneSignoff + todo过滤)          REM-06 (Tier-0副作用静态扫描 + 窗口切换门禁 + eng-2026-01兼容迁移)
       │ (提供 CR/里程碑/信件 数据源)
       ▼
    REM-04 (Portal 白话双视角 UX + 首屏3步向导 + 19↔8 + 深链)
       │
       ├───────────────────────────────────────────────────────────┘
       ▼
[Wave 2 · P1 工程透明与售前防盲区 (2 条并行泳道)]
  泳道 D (受管 AI 与验证闭环):                                       泳道 E (售前与交付文档):
    REM-07 (受管Builder SPI + 四眼SoD + L2气隙 + Playbook轨迹)       REM-10 (口语→EARS/ARD向导 + 四件套 + 动态Pre-Mortem)
       │                                                                │
       ├──▶ REM-08 (UI补丁导入 + 一键Pack→Verify→Apply→Merge + 盲审)   └──▶ REM-11 (repo_intake多语言配额 & 全仓文档/FastAPI扫漏)
       │                                                                │
       └──▶ REM-09 (Red-First基线 + 项目Docker构建 + >512KB诊断)         └──▶ REM-12 (分受众一键交付包导出, 复用REM-02信件模板)
       │
       ▼
[Wave 3 · P2–P3 减法与长治久安 (可全并行)]
  REM-13 (94条CLI收敛至5动词族 + bandi up一站式参数)
  REM-14 (FDE台账拆分 + 全文查看 + 窄屏换行与Toast调优)
  REM-15 (rust doctor真零写入探针 + 清理/取代旧install_autostart遗留脚本)
```

---

## 3. 核心架构改造详设（可交接级别）

### 3.1 Wave 0：模块化即时拆解（`REM-01`，阻塞所有后续开发）

1. **修复 `v2/portal/http_api.py`（961 → ~820 行，恢复 `< 950` 绿灯）**：
   - 将只读投影与 GET 路由处理函数（`engagement_view`、`_ac_statuses`、`_go_live_view`、`_dispatch_get`、`_route_session`、`_serve_download`）迁入新增模块 `v2/portal/http_read.py`；
   - 将写路由分发（`_dispatch_write`、`_dispatch_write_route`、`_route_redeem`、`_route_cr_*`、`_route_ac`、`_route_otp`、`_route_go_live`、`_route_upload`）迁入新增模块 `v2/portal/http_write.py`；
   - `v2/portal/http_api.py` 保留对外公开门面、`__all__`（`handle_get`、`handle_write`、`serve_static`、`engagement_view`、`session_view`、`PORTAL_DIST`、`UPLOAD_SCANNER`、`smtp_ready` 等 100% 向后兼容）及上下文封装，确保既有测试 monkeypatch `portal_http.PORTAL_DIST` / `UPLOAD_SCANNER` 零失效。
2. **为逼近上限的核心文件释放安全余量**：
   - `v2/console/fde_routes.py`（917/920 → ~750 行）：将健康/安全/演练/系统操作路由收拢至既有的 `v2/console/fde_routes_operations.py`；
   - `fde-ui/src/components/AcWorkerPanel.tsx`（550/550 → ~410 行）：将独立复核表单与近期作业列表拆出为 `fde-ui/src/components/AcRunReviewBox.tsx`；
   - `fde-portal`（当前 `84,602 / 87,040 B`）：确立**“Portal 任何新面板/向导/信箱/映射表必须走 `React.lazy()` 独立 chunk”**硬约定，严防主包突破 85 KiB。

### 3.2 Track A+B：双端收发信、CR 解锁、里程碑签认与白话双视角 UX（`REM-02`～`REM-04`）

1. **双端结构化收发信中心与 AI 白话总结草稿（`REM-02`）**：
   - **存储契约**：新增 `v2/portal/portal_messages.py`（**注意 R2 避讳**：所有函数/字段命名禁止出现 `idempot`/`budget`/`audit`，统一使用 `message_id`、`dedup_key`、`journal_ref`、`max_output_tokens`），落盘于 `<data_dir>/fde/engagements/<eid>/portal/messages/threads/<thread_id>.jsonl`，与 `portal_store.portal_process_lock` 对齐原子写。
   - **线程绑定模型（Thread-to-Object）**：每条线程强制绑定 `object_type`（`engagement` | `ac` | `cr` | `milestone` | `stage_letter`）与 `object_id`，附带 `sender_side`（`fde` | `client`）、`audience`（`boss_plain` | `tech_audit`）、`visibility`（`client_visible` | `internal_draft`）、`status`（`draft` | `sent` | `acknowledged`）与可选 `attachment_refs`。
   - **AI 自动总结草拟（Human-Reviewed Auto-Draft）**：新增 `v2/fde/letter_drafter.py`，从 `engagement`、`ard`、`ac_runs`、近期 `events.jsonl` 与 `change_requests` 聚合状态变更，按「今天完成了什么 / 还有哪件卡点 / 下一步要您点哪里」三段式生成纯大白话草稿（仅 `draft` 态，必须经 FDE 在 UI 编辑确认点“发送至客户门户”才转为 `client_visible` + `sent`，**绝不自动对外群发**）。
   - **L2 气隙安全硬边界**：`letter_drafter.py` 在调用模型前必须读取权威 `engagement.data_level` 并复用 `v2/fde/worker_spi.py` 密级策略——当 `data_level in ("L2", "L3")` 或 `BANDI_STRICT_CLOUD_DATA_LEVEL=local_only` 时，**强制只允许本地确定性模板组装或本地隔离 Ollama/vLLM 端点；任何外部云端 LLM 出站请求在网关层直接 fail-closed 拦截（抛出 `letter_cloud_blocked`）**。
2. **FDE 代提 CR 解锁单人客户死锁 + `MilestoneSignoff`（`REM-03`）**：
   - **On-Behalf-Of CR 提案**：在 `v2/portal/change_requests.py` 保留原有 `if email == cr.submitted_by_email: raise ChangeRequestError("self_approval_forbidden", ...)` **四眼原则不变**，新增 `submit_fde_proposal(...)` 与内部路由 `POST /api/fde/engagements/{eid}/change-requests/propose`（及 `ChangeRequestPanel.tsx`“替客户起草变更单”表单）。由 FDE 以 `submitted_by_email=<fde_email>`、`submitted_by_role="fde"`、`proposal_source="fde_on_behalf"`、`requested_by_client_email=<boss_email>` 发起提案，经影响评估进入 `pending_approval` 后，客户唯一 `client_approver` 即可独立完成 `decide_change_request`（`fde_email != client_email`，100% 合规通过 SoD 校验）。
   - **待办过滤与截断修复**：修复 `fde-portal/src/portalHelpers.ts:146` `computeTodos`，过滤掉 `c.submitted_by_email === session.email` 的待决 CR（不再把不可自批的 CR 推成首屏待办），并移除 `fde-portal/src/portalRequestsPanels.tsx:132` 的 `.slice(0, 80)` 截断。
   - **阶段性 `MilestoneSignoff`（解耦无 SMTP 演示卡点）**：新增 `v2/portal/milestone_signoff.py`（存储于 `portal/milestones/<milestone_id>.json`），用于「一期 40% 演示签字」「单日终验预检确认」等非最终 Go-Live 里程碑签认——允许在无需外部 SMTP OTP 的前提下，由已认证 `client_approver` 输入明确签字含义（`signature_meaning`）+ 确认口令/会话二次确认完成电子签收，并同步写入 `events.jsonl`；同时在 `fde-portal` Go-Live 区域 `!smtpReady` 提示下补充明确的 `solo` 演示引导与阶段签认入口（`D-038`）。
3. **Portal 白话双视角 UX、首屏 3 步向导、19↔8 映射与被测系统直达（`REM-04`）**：
   - **双视角切换器（Dual-Persona Toggle）**：`fde-portal` 顶部切换 `大白话老板视图 (boss_plain)`（默认对非技术账号启用）与 `技术审计视图 (tech_audit)`（保留 `21 CFR Part 11`、`SHA-256`、`AC`/`CR` 原文与原始日志）。
   - **首屏 3 步动态引导条（`PortalOnboardingWizard`，独立懒加载 chunk）**：首屏固定展示「① 看这版能用什么（信件摘要）→ ② 点这里打开被测系统试一试（直达 URL + 测试账号角色卡）→ ③ 回来点批准或提问题（1-Click 跳转）」。
   - **19↔8 合同条款映射与被测系统 Deep Link**：扩展 `Snapshot` 附属元数据（向后兼容旧快照，缺失字段按空数组降级），支持 FDE 在 `ReleasePanel` 配置 `contract_clause_map`（业务条款号 ↔ `AC-1..AC-8` ↔ 人话验证口令「怎么试 / 看到什么算过」）与 `target_system_links`（被测系统 URL、体验账号提示——**严禁存入明文密码**，仅存账号名与角色说明）。

### 3.3 Track C：FDE 桌面/服务封装、Portal 零安装暴露与异机 Preflight（`REM-05`、`REM-15`）

1. **FDE 桌面托盘 + Windows Service 守护（非管理员兼容）**：
   - **架构分层（规避 Windows Session 0 隔离）**：
     - 后端守护层：通过 `WinSW v3`（`packaging/winsw/bandi-fde.xml`）将 `bandi-fde-server` 注册为受管服务（`<onfailure action="restart" delay="10sec"/>` + 滚动日志 + 优雅 `/readyz` draining）；
     - 桌面托盘层：新增轻量 `Tauri v2` 托盘壳（`rust/bandi-desktop/`，WebView2 原生窗口），开机/登录自启，托盘图标展示绿/黄/红健康灯语（轮询 `/healthz` & `/readyz`），提供「打开工作台」「打开客户门户」「复制局域网访问码」「一键导出故障诊断包」菜单。
   - **Windows 非管理员降级策略**：安装脚本 `packaging/windows/install_bandi_desktop.ps1` 自动探测当前进程是否具备管理员权限（`WindowsBuiltInRole::Administrator`）：
     - 有管理员权限 → 安装 WinSW 系统服务（开机即起，不依赖登录）+ 写入防火墙按端口放行提示；
     - **无管理员权限（客户办公电脑受限账户）** → 自动切换至 **Per-User 模式**（安装至 `%LOCALAPPDATA%\Bandi\`，通过用户级计划任务 `AtLogOn` + 托盘进程直接拉起本地 `bandi-fde-server` 子进程，零 UAC 弹窗、零 `Program Files` 写入失败）。
2. **Portal 双模与远程安全暴露**：
   - **Mode A（独立托管 HTTPS Portal）**：支持 `--portal-only` 部署于云端/DMZ 反代后（Caddy / Nginx / Cloudflare Tunnel），通过安全快照同步通道推送脱敏交付包，客户浏览器零安装直接打开；
   - **Mode B（现场一体包 / 局域网扫码 + 远程通道适配）**：`bandi up` 新增 `--lan` / `--bind 0.0.0.0` 模式，在工作台生成本机局域网 URL + 二维码，并集成三类远程适配器向导（仅输出可复制配置与健康探针，不捆绑第三方二进制）：① `Tailscale Serve`（Tailnet 团队私密看版）；② `Cloudflare Tunnel`（`cloudflared` 公网 HTTPS）；③ `frp`（国内自建公网节点穿透）。
   - **暴露面安全硬约束（缺一不可）**：只要绑定地址非 `127.0.0.1`/`::1` 或启用反代头，服务端必须在启动前与运行时强制校核：① `require_read_auth=True` 禁止关闭；② `PORTAL_TRUST_PROXY=1` 仅在显式声明可信反代时才采信 `X-Forwarded-Proto: https`（否则一律忽略防伪造降级）；③ TLS 或 `PORTAL_COOKIE_SECURE=1` 下强制 Cookie `Secure; HttpOnly; SameSite=Lax`；④ 写请求强制 `X-Portal-CSRF` + `Origin`/`Host` 校验；⑤ 对 `/api/auth/check`、`/api/portal/auth/redeem` 与 `/api/portal/otp/go-live` 强制启用滑动窗口限流（复用 `v2/fde/rate_limit.py` 与 `http_support.enforce_portal_redeem_rate_limit`）。
3. **异机预检与交付运行包（`Client-Machine Preflight & Deploy Pack`）**：
   - 新增 `v2/fde/client_preflight.py` 与 CLI `bandi preflight` / `bandi pack-deploy`：在客户新电脑上只读/最小探针检查 OS 版本、Python/Node/Docker 可用性、目标端口冲突、磁盘剩余空间、`data_dir` 可写性、与目标系统（如 `stock-tool`）静态依赖齐备度；支持 `--support-bundle` 导出自动脱敏（剥离 `.env`/Token/PII）的诊断压缩包，100% 适配完全断网气隙环境。

### 3.4 Track D：受管 Builder SPI、一键交付流、盲审与环境/大文件修复（`REM-07`～`REM-09`）

1. **受管外部 Builder SPI（`REM-07`）**：
   - 新增 `v2/fde/builder_spi.py`，继承 `v2/fde/worker_spi.py` 的 `WorkerAdapter` 协议，正式接管三类受控强模型 Builder：① 本地强模型（如 `qwen2.5-coder:32b` / `deepseek-coder` Ollama/vLLM）；② 本地 CLI 受管适配（`Claude Code` / `Codex` / `DSH`，仅通过标准补丁 JSON/Unified Diff 回执交付）；③ 工作区人工导入包。
   - **L2 气隙安全硬边界**：在 `builder_spi.py` 入口调用 `enforce_spi_data_level`——**当项目 `data_level` 为 `L2`/`L3` 或 `BANDI_STRICT_CLOUD_DATA_LEVEL` 为 `local_only`/`deny_all` 时，任何云端 API/云端 CLI Builder 适配器在派单瞬间直接 fail-closed 拦截，仅允许离线本地模型或已本地授权且数据不出境的隔离适配器**。
   - **四眼职责分离（SoD）与 Playbook 轨迹沉淀**：Builder 产生的补丁一律进入 `patch_sandbox` 影子沙箱，必须经过「独立 Reviewer 账号 / 跨家族模型盲审」通过后才能触发 `apply`；同时将每轮指令、上下文指纹、沙箱测试结果与修复动作沉淀为结构化 `AcDeliveryPlaybook`（`<eid>/playbooks/<ac_id>.json`），供同事/助理一键重放（`replay`）。
2. **UI 补丁导入工位 + 一键 `Pack → Verify → Apply → Merge` + 跨文件盲审（`REM-08`）**：
   - 在 `fde-ui` 新增懒加载弹窗 `PatchImportWizardModal.tsx`，支持 FDE 直接粘贴/上传 Unified Diff 或结构化 Edit JSON，在沙箱内自动跑通 Tier-1 并展示行级 Diff；
   - 新增 `v2/fde/delivery_pipeline.py` 与路由 `POST /api/fde/engagements/{eid}/ac/{ac_id}/ship`（严格走状态机：确认四眼盲审通过 → 运行目标仓 Tier-1/E2E → `patch_git_apply` 精确落盘并带 `base_sha256` 防漂移 → 可选提交/合并），彻底淘汰外部散落脚本 `run_hitl_takeover.py` 与 `export_pack.py`；
   - 新增跨文件盲审模式（`CrossFileBlindReviewer`）：盲审器不再只看单条 diff，而是强制把被改函数的**直接调用方（callers）**与**关联测试文件**摘要一并注入独立跨家族审稿上下文，阻断“局部补丁改坏邻近调度/推送链路”的问题。
3. **Red-First 测试基线、项目 Docker 镜像构建器与 `>512 KiB` 大文件诊断（`REM-09`）**：
   - **先红后绿（Red-First）**：`ac_worker` 运行前可绑定/生成复现测试（`red_baseline_run`），要求补丁前实跑必红（`failed >= 1`），补丁后同一测试集合必绿（`passed >= 1, failed == 0`），防假绿。
   - **项目级验证环境构建**：扩展 `v2/fde/patch_docker_runner.py`，提供 `bandi env-build --engagement <eid>` 自动从目标仓 `pyproject.toml`/`requirements.txt`/`package.json` 构建本地缓存镜像 `bandi-verifier:<project>`；修复 `npm_test` 硬编码 `npm test --offline` 导致 React/Vite 仓报错的问题（自动探测 `package.json` scripts：优先 `test` → 降级 `npx tsc --noEmit && npm run build`，并只读/挂载缓存 `node_modules`）。
   - **`>512 KiB` / `>800 行` 透明诊断（`D-034`, `D-035`）**：修改 `v2/fde/patch_sandbox.py`（通过将大文件检查与排除列表逻辑抽取至 `v2/fde/patch_filter.py` 以严守 `<=650` 行预算），当目标文件因超过 `512 KiB` 被跳过时，把具体文件名、实际字节数与建议 `.bandi-patch-ignore` 规则显式写入结果与 UI 提示，绝不再返回误导性的 `search_not_found`。

### 3.5 Track E+F：口语向导、Pre-Mortem、并发副作用扫描与既有 `bandi-data` 兼容迁移（`REM-06`, `REM-10`～`REM-12`）

1. **Tier-0 并发副作用静态扫描 + 窗口切生产门禁（`REM-06`）**：
   - 新增 `v2/fde/side_effect_scanner.py`（AST + 正则静态扫描），在沙箱验真阶段或切换前自动揪出 5 类“阶段 2 六颗雷”：① 硬编码绝对生产路径（如 `r"G:\workagent1\..."`）；② 硬编码生产端口（如 `8765`）与无条件日志轮转；③ 未经 `APP_ENV` / 白名单/Sink 守卫的外部推送调用；④ 与主库同名的定时任务双写/抢跑；⑤ 大规模离线补备份/全表扫描无确认门禁。
   - 新增 `v2/fde/cutover_gate.py`：支持在 `engagement` 中声明**跨仓只读耦合避让窗口**（如 `quant-lens` `21:10–21:35` 物理快照窗口）与交易时段门禁，切生产前/后自动校验目标端口唯一 PID 监听、旧口令零注入与测试出口静音。
2. **既有 `bandi-data`（`eng-2026-01`）向后兼容迁移与回滚器（`REM-06`）**：
   - **向后兼容读（Zero-Breakage Reader）**：所有新增结构（`portal/messages/`、`portal/milestones/`、`change_requests[].proposal_source`、`snapshot.payload.contract_clause_map`、`target_system_links`）在读取旧版 `eng-2026-01` JSON 时一律采取缺省安全填充，**不改写现有 `ard-v2.json` / `snapshots/` SHA-256 指纹**。
   - **显式迁移与一键回滚 CLI**：新增 `v2/fde/data_migration.py`（`bandi migrate-data --data-dir ... --dry-run / --apply / --rollback <backup_id>`）：执行前先对目标 `data-dir` 创建带时间戳与清单哈希的只读备份目录 `backups/pre-v44-<ts>/`，写入 `schema_version: "4.4"` 元数据标记并校验全部 5 版已有快照可读与哈希一致；任何校验异常或手工触发 `--rollback` 时秒级原子还原至迁移前目录状态。
3. **口语→ARD/AC 向导与动态 Pre-Mortem 风险反问（`REM-10`）**：
   - 新增 `v2/fde/intake_wizard.py` 与 `v2/fde/premortem.py`：引导售前/FDE 把老板口语想法、验收三句话、红线约束结构化为 EARS 句式需求、ARD + AC 草案及开工四件套骨架（工期报价单、白话验收清单、切换/回滚计划、通道成本封顶表），并根据领域标签（`cron_scheduler` / `parallel_run` / `external_push` / `cross_repo_db` / `remote_client`）动态弹出不可跳过的 Pre-Mortem 强制反问卡。

---

## 4. 9 列标准可派单整改任务总表（`REM-01`～`REM-15`）

> **派单阅读说明**：下表共 **15 条**可独立派单的任务卡，按 **Wave 0 → Wave 1 → Wave 2 → Wave 3** 顺序编排。每一条均已明确标出**前置依赖**、**避坑边界（含 R2 命名、行数/体积预算、L2 气隙、代理暴露安全与 `eng-2026-01` 向后兼容/回滚）**以及**可复制的客观验收命令与能红阴性对照**。

| 整改ID | 映射缺陷/痛点 | 根因归类 | 行业对标参考 | 优先级 | 前置依赖 / 所属波次 | 目标模块/文件路径 | 具体架构与设计改造方案 | 客观核验标准（供执行会话逐条验收） |
|---|---|---|---|---|---|---|---|---|
| **`REM-01`** | `http_api.py` 961 行回归失败；`fde_routes.py`(917)、`AcWorkerPanel.tsx`(550)、`fde-portal` gzip(84.6/85 KiB) 逼近上限 | `[UI减法与CLI治理]` | 模块化门面 + 前端动态拆包规范 | **P0** | **无前置**<br>**Wave 0（必须最先串行完成）** | • [v2/portal/http_api.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/http_api.py)<br>• 新增 `v2/portal/http_read.py`, `http_write.py`<br>• [v2/console/fde_routes.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/console/fde_routes.py)<br>• [fde-ui/src/components/AcWorkerPanel.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/AcWorkerPanel.tsx) | 1. 将 `http_api.py` 的 GET 投影/读取拆至 `http_read.py`，POST 写分发拆至 `http_write.py`，保留 `http_api.py` 原有 `__all__` 与 `PORTAL_DIST`/`UPLOAD_SCANNER` 注入兼容，使 `http_api.py` 降至 **≤840 行**。<br>2. 将 `fde_routes.py` 运维/系统子路由迁入 `fde_routes_operations.py`，降至 **≤760 行**。<br>3. 将 `AcWorkerPanel.tsx` 复核框与作业历史列表拆至 `AcRunReviewBox.tsx`，降至 **≤420 行**。<br>4. 严禁引入 `idempot`/`budget`/`audit` 标识符。 | ① **正例**：`pytest tests/unit/test_fde_v16_runtime_modular_schema_stress.py tests/unit/test_portal_static.py tests/unit/test_v432_client_rejection_loop.py -q` 全绿；7 核心文件均严格低于各自上限；双前端 `npm run build` 成功。<br>② **阴性对照**：向测试夹具临时注入模拟 `>950` 行副本时，`test_portal_http_api_modular_slimming_targets` 必须精确报红失败。<br>③ **安全/兼容**：旧测试对 `http_api.PORTAL_DIST` 与 `UPLOAD_SCANNER` 的 monkeypatch 行为 100% 保持。<br>④ **基线回归**：`verify.py --level policy`、`check_contract_drift.py`、`check_frontend_budgets.mjs`、`audit_legacy_retirement.py --check-retired-clean` 全绿。 |
| **`REM-02`** | `D-047`, `D-057`, **R1-2**（FDE 与 Portal 无双向收发信及 AI 总结草稿） | `[双端通信与白话UX]` | **Track A**: Rocketlane Client Portal / AI Updates + Zendesk Human-Reviewed Auto-Draft + Moxo 结构化线程 | **P0** | 依赖 `REM-01` & `openspec/` 提案<br>**Wave 1（泳道 A 第 1 站）** | • 新增 `v2/portal/portal_messages.py`（避开 R2 禁用词）<br>• 新增 `v2/fde/letter_drafter.py`<br>• 新增 `v2/console/fde_routes_messages.py`<br>• `v2/portal/http_read.py`, `http_write.py`<br>• 新增懒加载组件 `fde-ui/src/components/PortalMessagesDrawer.tsx`, `fde-portal/src/PortalInboxPanel.tsx` | 1. 建立 `Thread-to-Object`（绑定 `engagement`/`ac`/`cr`/`milestone`）消息内核，落盘 `<eid>/portal/messages/threads/*.jsonl`，支持 FDE/客户双向留言、已读回执与 `dedup_key` 去重（**禁用 R2 关键词**）。<br>2. 新增 `letter_drafter.py`：汇总当前 `ac_runs`/`evidence`/`cr` 生成三段式大白话信件草稿（`status="draft"`），强制经过 FDE 编辑审阅点击发送后才变成 `client_visible`。<br>3. Portal 仅在登录后拉取本 `engagement_id` 线程，未认证或跨项目请求一律 401/403。 | ① **正例**：新增单测+浏览器 E2E 实测 FDE 生成 AI 信件草稿→编辑发送→Portal 端展示信件→客户回复问题→FDE 收到并归档。<br>② **阴性对照**：① `draft` 态信件绝不出现在未发送前的 Portal `/api/portal/messages` 响应中（断言为空/404）；② 跨 `engagement_id` 读取消息返回 `403`。<br>③ **L2 气隙安全**：对 `data_level="L2"` 项目强制拦截任何外部云端 LLM 出站请求（mock 外网 URL 触发 `letter_cloud_blocked`），仅允许本地模板或本地 Ollama 端点。<br>④ **基线回归**：`verify.py --level policy`（重点校验 R2 无新禁用标识符）、`check_contract_drift.py`、`check_frontend_budgets.mjs`（Portal 首包 ≤85 KiB）、`audit_legacy_retirement.py --check-retired-clean` 全绿。 |
| **`REM-03`** | `D-038`, `D-041 / NEW-02`（`.slice(0,80)`）, `D-045`, `D-048`, `D-049`, **R1-2/4**（单人客户 CR 死锁、无阶段签认、待办提示矛盾） | `[双端通信与白话UX]` | **Track A**: SoD On-Behalf-Of Proposal Pattern + Rocketlane Milestone Approvals | **P0** | 依赖 `REM-01` & `openspec/` 提案（可与 `REM-02` 并行核对后合入）<br>**Wave 1（泳道 A 第 2 站）** | • [v2/portal/change_requests.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/change_requests.py)<br>• 新增 `v2/portal/milestone_signoff.py`<br>• [v2/console/fde_routes_delivery.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/console/fde_routes_delivery.py)<br>• [fde-ui/src/components/ChangeRequestPanel.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/ChangeRequestPanel.tsx)<br>• [fde-portal/src/portalHelpers.ts](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalHelpers.ts), `portalRequestsPanels.tsx` | 1. 在 `change_requests.py` 保留 `self_approval_forbidden` 底线，新增 `submit_fde_proposal(...)`（`submitted_by_role="fde"`, `proposal_source="fde_on_behalf"`）及 FDE UI 发起表单，解锁单老板客户自批死锁。<br>2. 修复 `portalHelpers.ts:146` `computeTodos` 过滤 `submitted_by_email === session.email`，移除 `portalRequestsPanels.tsx:132` `.slice(0, 80)`。<br>3. 新增 `milestone_signoff.py` 支持「40% 演示/预检确认」阶段签认（无需 SMTP OTP，保留签字含义与会话绑定）；在 `!smtpReady` 提示下增加阶段签认入口与 `solo` 指引（`D-038`）。 | ① **正例**：重演与 `cr_478b66db62d6d89476088617.json` 同场景：FDE 代提 CR → 评估 `normal` → 唯一 `client_approver` 成功 `approved`；无 SMTP 条件下成功签收 `MilestoneSignoff`。<br>② **阴性对照**：① 客户本人提交的 CR 仍被 `self_approval_forbidden`（403）硬拦截；② `computeTodos` 对本人提交的 CR 不再生成“待您审批”误导待办；③ 未认证或非 `client_approver` 调用里程碑签认返回 401/403。<br>③ **兼容**：旧版无 `proposal_source` 的 CR JSON（含实机已有 `cr_*.json`）零异常加载。<br>④ **基线回归**：`pytest tests/unit/test_portal_*.py tests/unit/test_v432_client_rejection_loop.py -q` + 全套 4 门禁脚本全绿。 |
| **`REM-04`** | `D-027`, `D-046`, `D-060`, `D-061`, **R1-4**（Portal 非技术老板门槛过高、缺少 19↔8 映射与系统直达） | `[双端通信与白话UX]` | **Track B**: Vanta Trust Center vs Auditor Portal (`boss_plain` / `tech_audit`) + Drata Audit Portal + JSM UAT Checklist | **P0** | 依赖 `REM-02`, `REM-03`<br>**Wave 1（泳道 A 第 3 站）** | • [v2/portal/snapshots.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/snapshots.py)<br>• `v2/portal/http_read.py`<br>• [fde-portal/src/App.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx), `portalPages.tsx`, 新增懒加载 `PortalPlainGuide.tsx` | 1. 顶部增加角色视角切换：`大白话老板视图 (boss_plain)`（默认）vs `技术审计视图 (tech_audit)`（隐藏 21 CFR Part 11/SHA-256 等术语仅在审计视图展示）。<br>2. 首屏懒加载 3 步动态引导条：「看摘要 → 去被测系统试用 → 回来点批准/留言」。<br>3. 扩展快照可选元数据 `contract_clause_map`（19↔8 条款映射+“怎么试/看到什么算过”）与 `target_system_links`（URL + 角色账号提示，**禁止存密码**）。 | ① **正例**：无头浏览器 E2E 在 `1366x860` 与窄屏下验证：默认进入 `boss_plain` 模式无 `21 CFR`/`SHA-256`/`OTP` 黑话，3 步向导与 19↔8 映射表、被测系统跳转按钮正常渲染；切换 `tech_audit` 后完整显示哈希与合规锚点。<br>② **阴性对照**：向 `target_system_links` 尝试传入含 `password` / `secret` 键时被服务端校验拒绝（400）；未认证访问新视图字段仍 401。<br>③ **体积/兼容**：`check_frontend_budgets.mjs` 实测 `fde-portal` `index-*.js.gz <= 85 KiB`；旧 Snapshot #5 无映射元数据时优雅降级隐藏空模块不报错。<br>④ **基线回归**：`pytest tests/unit/test_portal_static.py`、`check_fde_schema_sync.py`、`verify.py --level policy` 全绿。 |
| **`REM-05`** | `D-005`, `D-012`, `D-062`, `D-063`, `D-064`, **R1-5**（无桌面/服务化封装、仅绑 `127.0.0.1`、脱离本机无法在客户电脑独立运行） | `[打包封装与远程访问]` | **Track C**: Tauri v2 Tray + WinSW v3 Service + Tailscale Serve / Cloudflare Tunnel / `frp` + Replicated `troubleshoot.sh` Preflight | **P0** | 依赖 `REM-01` & `openspec/` 提案<br>**Wave 1（泳道 C 并行）** | • 新增 `rust/bandi-desktop/`（Tauri v2 托盘壳）<br>• 新增 `packaging/winsw/bandi-fde.xml`, `packaging/windows/install_bandi_desktop.ps1`<br>• 新增 `v2/fde/client_preflight.py`, `v2/fde/remote_access.py`<br>• [v2/fde/http_app.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/http_app.py), [v2/bandi_cli.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py) | 1. **FDE 桌面+服务**：WinSW 服务守护（Session 0 后台自启/崩溃重启）+ Tauri 托盘（健康灯/一键开工作台/局域网 QR）；无管理员权限时自动降级 Per-User `%LOCALAPPDATA%` + 登录自启任务。<br>2. **Portal 双模与远程暴露**：支持独立托管 HTTPS 与本地 `0.0.0.0` LAN 二维码；提供 Tailscale Serve / Cloudflare Tunnel / `frp` 配置向导。<br>3. **异机 Preflight**：`bandi preflight` 检查端口/依赖/磁盘/权限，并支持一键生成脱敏离线 `SupportBundle`。 | ① **正例**：`bandi preflight --json` 在纯净模拟目录返回全绿；模拟非管理员环境安装脚本无 UAC 报错并落地用户级配置；`--host 0.0.0.0` 启动后带有效 Token 可访问。<br>② **阴性对照（安全红线必测）**：① 绑定 `0.0.0.0` 时尝试传 `require_read_auth=False` 必须在启动阶段直接拒绝退出（fail-closed）；② 未设 `PORTAL_TRUST_PROXY=1` 时伪造 `X-Forwarded-Proto: https` 绝不附加 `Secure` 或信任伪造 IP；③ 错误 CSRF 头、非法 `Origin` 或高频触发 `/api/portal/auth/redeem` 分别返回 `403`/`429`；④ `SupportBundle` 导出的日志中绝不含 Token/私钥。<br>③ **基线回归**：`verify.py --level policy`、`audit_legacy_retirement.py --check-retired-clean`（绝不引用旧 `v2/touch`/M1 单元）、`cargo test` 全绿。 |
| **`REM-06`** | `D-058`, `D-064` + 阶段 2 六颗并跑雷、四条硬规矩、`eng-2026-01` 存量兼容 | `[并发隔离与切换门禁]` | **Track F**: Signadot Env Isolation / Outbox Sink Intercept / Production Cutover Gate | **P0** | 依赖 `REM-01` & `openspec/` 提案<br>**Wave 1（泳道 F 并行）** | • 新增 `v2/fde/side_effect_scanner.py`<br>• 新增 `v2/fde/cutover_gate.py`<br>• 新增 `v2/fde/data_migration.py`<br>• `v2/console/fde_routes_operations.py`<br>• `scripts/fde_cli/` 新增 `preflight`/`migrate-data` | 1. **Tier-0 副作用静态扫描**：扫描目标仓硬编码生产路径/端口、无条件日志轮转、未经 Sink/白名单守卫的推送外发与重复 cron，作为 `ac_worker` 前置与发版阻断门。<br>2. **窗口化切换门禁**：支持配置跨仓只读黑窗（如 `21:10–21:35` `quant-lens` 快照窗口）与交易时段门禁，及切后唯一监听进程/防双推快检。<br>3. **`bandi-data` 向后兼容迁移**：支持 `eng-2026-01` 无损升级至 `4.4` 布局（自动全量备份至 `backups/pre-v44-<ts>/`），并内置 `--rollback` 秒级原子还原。 | ① **正例**：将临时克隆的 `eng-2026-01` 副本执行 `bandi migrate-data --apply`，全部 5 版历史快照、28 个 run、17 份证据、Pending CR 100% 可读且原 SHA-256 不变；执行 `--rollback` 后目录与迁移前逐字节一致。<br>② **阴性对照**：① 把生产未参数化 `watchdog.py`（硬编码 `G:\workagent1\stock-tool` 与 `8765`）喂给 `side_effect_scanner`，必须准确命中并判红阻断；② 在模拟 `21:20` 黑窗内调用 `cutover_gate` 必须被阻断并输出避让提示。<br>③ **基线回归**：`pytest` 全套新增回归 + `verify.py --level policy` + `check_contract_drift.py` 全绿。 |
| **`REM-07`** | `D-014`, `D-032`, `D-033`, `D-053`, **R1-3**（本地 8B 写不动多文件、强模型无受管入口、50% 人工代工无法沉淀复用） | `[受管AI与透明工作流]` | **Track D**: GitHub Agent HQ + OpenHands Sandbox + Langfuse Session Trace + Devin Playbooks | **P1** | 依赖 `REM-01`, `REM-06` & `openspec/` 提案<br>**Wave 2（泳道 D 第 1 站）** | • 新增 `v2/fde/builder_spi.py`, `v2/fde/playbook_store.py`<br>• [v2/fde/worker_spi.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_spi.py)<br>• `v2/console/fde_routes_operations.py`<br>• 新增懒加载 `fde-ui/src/components/PlaybookTraceDrawer.tsx` | 1. 基于 `WorkerAdapter` 新增受管外部 Builder SPI（统一适配 `Claude Code`/`Codex`/`DSH`/本地 32B 强模型），所有产出强制限于 Patch/Diff 格式进入 `patch_sandbox`。<br>2. 强制执行 **4-Eyes SoD**：Builder 执行身份不得与 Reviewer/Promoter 相同。<br>3. 自动将每次成功的提示词、工具调用、报错与人工修补动作沉淀为可分享/重放的 `AcDeliveryPlaybook`（含脱敏 Trace 树），供同事或助理直接一键复跑。 | ① **正例**：用受管本地/mock Builder 适配生成多文件 Diff → 经独立 Reviewer 复核通过 → 生成脱敏 `Playbook` 并在新目录重放通过。<br>② **阴性对照（L2 气隙 + SoD 必红）**：① 对 `data_level="L2"` 项目派发云端 `Claude`/`Codex` 外部联网适配器，必须在 SPI 入口 `enforce_spi_data_level` 直接 fail-closed 拒单（`data_level_blocked`）；② Builder 与 Reviewer 同邮箱/同家族尝试直接 promote 必须返回 `403/409`。<br>③ **基线回归**：`verify.py --level policy`（`R1/R2/R6` 全绿）、`check_contract_drift.py`、`check_frontend_budgets.mjs` 全绿。 |
| **`REM-08`** | `D-054`, `D-055`, `D-056`, **R1-3**（缺少 UI 补丁导入、一键验证落地流水线、跨文件盲审与 E2E 演练入口） | `[受管AI与透明工作流]` | **Track D**: GitHub Copilot PR Review Gate + Palantir AI FDE Lineage | **P1** | 依赖 `REM-07`<br>**Wave 2（泳道 D 第 2 站）** | • 新增 `v2/fde/delivery_pipeline.py`, `v2/fde/cross_file_reviewer.py`<br>• `v2/console/fde_routes_delivery.py`<br>• 新增懒加载 `fde-ui/src/components/PatchImportWizardModal.tsx` | 1. UI 增加“导入/粘贴补丁”弹窗，直接生成沙箱 `ac_run`（消灭 `run_hitl_takeover.py` 等手工脚本）。<br>2. 封装一键流水线 `Pack → Verify → Apply → Merge` API 与 UI 步骤条，严格检验前置门禁（含 Tier-0 副作用扫、盲审结论与 `base_sha256`）。<br>3. 升级盲审器：自动抓取被改函数的直接调用方与关联测试送入跨家族审稿，并将靶机浏览器 E2E 冒烟脚本挂载为可选 Tier-2 验证步。 | ① **正例**：UI 上传外部 Diff → 自动过沙箱 Tier-1 → 跨文件盲审给出结构化意见 → 一键 `ship` 成功落盘隔离 Git 分支并生成证据。<br>② **阴性对照**：① 跳过盲审或盲审为 `rejected` 时调 `ship` 接口返回 `409` 阻断；② 目标仓在审阅期间发生文件漂移（`base_sha256` 不符）时拒绝 apply 并告警；③ L2 气隙项目禁止触发云端盲审模型。<br>③ **基线回归**：`pytest tests/unit/test_v431_phase_a_field_fixes.py tests/unit/test_fde_v42_*.py -q` + `check_frontend_budgets.mjs` + `verify.py --level policy` 全绿。 |
| **`REM-09`** | `D-008`, `D-009`, `D-018`, `D-029`, `D-034`, `D-035`, `D-051`, `D-052`, `P-001`～`P-004` | `[沙箱与验证环境]` | **Track D**: OpenHands Project Container Builder + TDD Red-First Gate | **P1** | 依赖 `REM-01`（可与 `REM-07` 并行）<br>**Wave 2（泳道 D 并行）** | • [v2/fde/patch_docker_runner.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_docker_runner.py)<br>• 新增 `v2/fde/patch_filter.py`（从 `patch_sandbox.py` 拆出保 ≤650 行）<br>• 新增 `v2/fde/red_baseline.py`<br>• `fde-ui/src/components/PatchDiffViewer.tsx` | 1. 新增 `bandi env-build`：从项目 `pyproject.toml`/`requirements.txt`/`package.json` 生成缓存镜像 `bandi-verifier:<project>`。<br>2. 修复 `npm_test`：若无 `test` script 则自动降级 `tsc --noEmit && npm run build`，并安全挂载 `node_modules`。<br>3. 新增 Red-First 工位与 TDRL 轮次计数修复（`D-018`：格式解析失败不提前吞掉剩余自修轮次）。<br>4. 将 `patch_sandbox.py` 大文件跳过清单抽至 `patch_filter.py`，UI 明确展示 `skipped_large_files`（含字节数与 `.bandi-patch-ignore` 引导），消灭假 `search_not_found`。 | ① **正例**：对含 `1.07MB` HTML 大文件与 React/Vite 前端的测试仓跑沙箱：前端走 `tsc/build` 绿灯，大文件列出具体跳过原因；Red-First 工位验证“补丁前红 → 补丁后绿”闭环。<br>② **阴性对照**：① 补丁前测试已全绿（无法复现缺陷）时，Red-First 门禁判为无效基线并提示；② 尝试编辑被 `>512 KiB` 过滤的文件时明确返回 `file_skipped_too_large` 而非 `search_not_found`。<br>③ **行数/回归**：`patch_sandbox.py <= 650` 行；`pytest` + `verify.py --level policy` + `check_frontend_budgets.mjs` 全绿。 |
| **`REM-10`** | `D-001`, `D-002`, `D-050`, `D-059`, **R1-1**（售前口语无向导、缺开工四件套、无主动式 Pre-Mortem 反问） | `[需求与Pre-Mortem]` | **Track E**: AWS Kiro (`EARS`) / GitHub Spec Kit + Google PRR / AWS ORR + Gary Klein Pre-Mortem | **P1** | 依赖 `REM-01` & `openspec/` 提案<br>**Wave 2（泳道 E 第 1 站）** | • 新增 `v2/fde/intake_wizard.py`, `v2/fde/premortem.py`<br>• [v2/fde/discovery.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/discovery.py)<br>• 新增懒加载 `fde-ui/src/components/PreMortemModal.tsx` | 1. 新增「口语→EARS/ARD/AC」引导向导：输入老板口语想法+红线+验收三句话，生成标准 `Brief`、`ARD`、`AC` 草案与开工四件套骨架（报价人天、白话清单、切生产回滚单、通道成本封顶表）。<br>2. 新增 `Pre-Mortem` 风险引擎：根据项目标签（定时任务/跨库只读/外发通道/远程单人老板）强制弹出不可静默跳过的反问清单，回答落盘后方允许锁版 `ard-lock`。 | ① **正例**：输入一段口语需求 + `cross_repo_db` 标签 → 生成结构化 EARS ARD + 开工四件套草稿 → 答完跨库快照窗口反问后成功锁版 ARD。<br>② **阴性对照**：① 高风险标签（如 `external_push`）下的强制 Pre-Mortem 反问未答复时，调用 `ard-lock` 必须被阻断（409 `premortem_incomplete`）；② L2 气隙项目禁止调用云端 LLM 辅助转写。<br>③ **基线回归**：`check_fde_schema_sync.py`、`verify.py --level policy`、`check_frontend_budgets.mjs` 全绿。 |
| **`REM-11`** | `D-006`, `D-007`（`repo_intake` 符号配额被 `.py` 吃光、`AGENTS.md`/FastAPI 路由漏扫） | `[需求与Pre-Mortem]` | **Track E**: Spec-Driven Codebase Discovery | **P1** | 依赖 `REM-10`（可独立并发）<br>**Wave 2（泳道 E 第 2 站）** | • [v2/fde/repo_intake.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/repo_intake.py)<br>• [v2/fde/field_discovery.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/field_discovery.py) | 1. 将 `max_symbols=1000` 改为按语言/扩展名分桶配额（`.py` / `.ts,.tsx` / `.rs` 各保底额），防止前端 TSX 符号被挤爆。<br>2. 扩展 `_is_priority_doc` 纳入 `AGENTS.md`、`CLAUDE.md`、`briefs/**`、`knowledge/**`、`deliverables/**`。<br>3. 增加 Python FastAPI `@router.(get\|post\|put\|delete)` AST 路由提取器，补全后端接口盘点。 | ① **正例**：对混合 Python FastAPI + React TSX + `AGENTS.md` + `briefs/` 的测试仓运行 `bandi discover`，输出中同时存在 TSX 组件符号、`AGENTS.md` 摘要与 FastAPI 路由清单。<br>② **阴性对照**：即使仓内存在 2,000 个 `.py` 符号，`.tsx` 符号桶仍能保留非空采样且不截断优先文档。<br>③ **基线回归**：`pytest tests/unit/test_fde_v42_wave1_repomap_tdrl_handoff.py -q` + `verify.py --level policy` 全绿。 |
| **`REM-12`** | `D-057`, **R1-2/4**（缺少面向上级老板与甲方技术同事的白话交付包一键导出） | `[双端通信与白话UX]` | **Track A/B**: Audience-Aware Handover Packager | **P1** | 依赖 `REM-02`, `REM-04`<br>**Wave 2（泳道 E 第 3 站）** | • [v2/fde/handover_report.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/handover_report.py)<br>• 新增 `v2/fde/handover_templates.py` | 扩展 `handover_report.py` 导出双套交付包：① **老板纯人话一页纸 + 诚实边界清单 + 质保 SLA**（零 `AC`/`SHA`/`FDE` 术语）；② **甲方技术速查卡 + 运维/备份/回滚指令单 + 全量证据 HTML**，并自动关联 `REM-02` 生成发送草稿。 | ① **正例**：为 `eng-2026-01` 导出副本执行导出，生成完整老板版 HTML/MD 与技术版包，13 条有效/4 条作废证据账目准确。<br>② **阴性对照**：老板版导出物做正则术语扫描（`AC-`、`FDE`、`SHA-256`、`21 CFR`、`OTP`）命中数必须为 `0`；脱敏检查绝不含本地绝对路径或秘钥。<br>③ **基线回归**：`pytest` + `verify.py --level policy` 全绿。 |
| **`REM-13`** | `D-010`, `D-012`（CLI 94 条扁平命令过载、`bandi up` 缺少一键参数） | `[UI减法与CLI治理]` | **Track C/D**: Git/Cloudflare-style Noun-Verb CLI Hierarchy | **P2** | 依赖 Wave 1 完成<br>**Wave 3（并行收口）** | • [v2/bandi_cli.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py)<br>• `scripts/fde_cli/`（`core_cmds.py`, `delivery_cmds.py`, `ops_cmds.py`, `v20_cmds.py`） | 1. 将 94 个扁平命令收敛为 5 大顶层命令族（`94 → 5`）：`bandi init/up/preflight`（启停运维）、`bandi eng`（建项/摸底/ARD）、`bandi ac`（派单/导入/盲审/交付）、`bandi portal`（信件/快照/CR/签名）、`bandi admin`（迁移/备份/环境）。<br>2. 旧平铺子命令保留弃用别名 + 引导提示，防破坏既有脚本。<br>3. 为 `bandi up` 补齐 `--workspace`、`--llm-url`、`--enable-docker`、`--lan`。 | ① **正例**：`bandi --help` 顶层仅展示 5 大族 + 核心命令；`bandi up --workspace <dir> --llm-url <url> --dry-run --json` 校验通过。<br>② **阴性对照**：`bandi up --lan --no-auth` 组合在参数校验期直接 fail-closed 报错退出（非零码）；旧命令别名仍能正常调用并打印迁移提示。<br>③ **基线回归**：`pytest tests/unit/test_v431_phase_a_field_fixes.py -q` + `verify.py --level policy` 全绿。 |
| **`REM-14`** | `D-011`, `D-013`(残余), `D-017`, `D-026`, `D-046`（FDE 工作台混合排版、Toast 遮挡、SSE 徽章卡滞/无折叠、`04` 页重卡堆砌、窄屏换行） | `[UI减法与CLI治理]` | **Track B**: Progressive Disclosure UI Cleanup | **P2** | 依赖 `REM-01`<br>**Wave 3（并行收口）** | • [fde-ui/src/views/ArdView.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/views/ArdView.tsx)<br>• [fde-ui/src/components/ContextLedgerPanel.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/ContextLedgerPanel.tsx)<br>• [fde-ui/src/views/OverviewView.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/views/OverviewView.tsx), `AcJobStreamView.tsx`, `ReleasePanel.tsx` | 1. 在 `ArdView.tsx` 恢复结构化 Discovery Brief 表单并关联 `REM-10` 向导（未填 Brief 时对锁版 ARD 给显式警示）。<br>2. 拆分 `ContextLedgerPanel.tsx` 的“原始资料”与“原型注册”为独立标签页，新增只读全文抽屉（支持大文本分段加载）。<br>3. 为 `OverviewView.tsx` AC 行强制加 `overflow-wrap: anywhere`，优化 Toast 锚点避让操作按钮；修复 `AcJobStreamView` 步骤进度实时刷新与流式框折叠；将 `04` 页全局治理重卡收敛进独立 `#/admin` 抽屉。 | ① **正例**：无头浏览器 E2E 在 `900px` 窄屏下巡检 `OverviewView` 无横向溢出（`scrollWidth <= innerWidth`）；点击原始资料可查看完整正文。<br>② **阴性对照**：注入 `180` 字符无空格连续英文 ID 时页面布局不得撑破横向滚动条。<br>③ **体积/回归**：`check_frontend_budgets.mjs`（`fde-ui <= 115 KiB`）+ `verify.py --level policy` 全绿。 |
| **`REM-15`** | `D-004`, `D-062`, `P-001`～`P-003`（`doctor` 仍有临时写删探针；旧自启脚本残存 Feishu/M1 单元与硬编码路径） | `[打包封装与远程访问]` | **Track C**: Zero-Write Health Probe & Legacy Installer Retirement | **P3** | 依赖 `REM-05` 落地<br>**Wave 3（并行收口）** | • [rust/bandi-edge/src/doctor.rs](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/rust/bandi-edge/src/doctor.rs)<br>• [scripts/install_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_autostart.ps1), [scripts/install_console_autostart.ps1](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_console_autostart.ps1)<br>• [scripts/audit_legacy_retirement.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/audit_legacy_retirement.py) | 1. 将 `doctor.rs` `data_dir` 检查分为只读模式（默认仅查目录存在与权限元数据，不落盘临时文件）与显式 `--probe-write` 模式（用于安装期自检）。<br>2. 正式退役/移除包含已退役 `feishu_gateway.py`/`m1_serve.ps1` 与硬编码 `G:\Agentwork_v2` 的旧自启脚本，将其纳入 `audit_legacy_retirement.py` 防回流清单，统一收敛至 `REM-05` 新版安装脚本。 | ① **正例**：`bandi doctor --json` 在只读挂载目录上默认 `exit 0` 且目录 `mtime` 零变化；`audit_legacy_retirement.py --check-retired-clean` 扩展检查脚本零旧引用。<br>② **阴性对照**：在测试目录临时放入含 `feishu_gateway` 或 `m1_serve` 的自启脚本时，`audit_legacy_retirement.py` 必须精准报红拦截。<br>③ **基线回归**：`cargo test` + `verify.py --level policy` + `check_contract_drift.py` 全绿。 |

---

## 5. 跨会话快速派单接力指南（Quick-Start Dispatch Guide）

后续任何执行会话接手本方案时，请严格按以下 4 步接力执行，避免撞锁、超行或触碰红线：

1. **Step 0 · 起手体检（1 分钟确认基线）**：
   - 运行 4 条基线门禁确认当前环境清晰：`python scripts/verify.py --level policy`、`python scripts/check_contract_drift.py`、`python scripts/audit_legacy_retirement.py --check-retired-clean`、`node scripts/check_frontend_budgets.mjs`。
   - **优先单独派发 `REM-01`（Wave 0）**，直到 `pytest tests/unit/test_fde_v16_runtime_modular_schema_stress.py -q` 全绿，方可并行开启 Wave 1。
2. **Step 1 · 按波次建 `openspec` 提案并切隔离支线**：
   - 对标为“依赖 `openspec/` 提案”的任务（`REM-02`, `REM-03`, `REM-05`, `REM-06`, `REM-07`, `REM-10`），先在 `openspec/changes/` 建立变更提案并校验（加 `OPENSPEC_TELEMETRY=0`），再写测试与代码。
   - **并行派单纪律**：Wave 1 中泳道 A（`REM-02 → REM-03 → REM-04` 串行）可与泳道 C（`REM-05`）、泳道 F（`REM-06`）**同时并行派给 3 个独立执行者**（三者修改文件几乎零重叠，仅需约定统一在 `v2/bandi_cli.py` 与 `v2/console/fde_routes_operations.py` 末尾追加注册）。
3. **Step 2 · 执行期三条高频防踩坑自检**：
   - **防 R2 误杀**：每写完一个 `.py` 文件，立刻检查是否无意写了 `audit_id` / `budget_limit` / `idempotency_key`——统一用 `journal_id` / `max_output_tokens` / `dedup_key` 替代。
   - **防体积超标**：改完 `fde-portal` 或 `fde-ui` 必须跑 `npm run build && node scripts/check_frontend_budgets.mjs`；所有新弹窗/面板一律 `React.lazy()`。
   - **防真实环境污染**：严禁针对 `G:\workagent1\stock-tool`、`G:\workagent1\quant-lens` 或运行中的 `G:\tmp\bandi-phase-a\bandi-data` 直接跑破坏性迁移测试——所有迁移与并跑演练必须先拷贝到 `tmp_path` 或隔离临时目录执行。
4. **Step 3 · 交付回执统一口径**：
   - 每张单据交付时必须附带：**① 正例实跑命令+真实输出、② 阴性对照能红实证、③ 适用安全/兼容断言（L2 气隙 / 非本地暴露鉴权 / `eng-2026-01` 备份回滚）、④ 全量 5 门禁回归输出（`pytest`、`verify.py --level policy`、`check_contract_drift.py`、`check_frontend_budgets.mjs`、`audit_legacy_retirement.py --check-retired-clean`）**。

---

## 6. 架构定调与非 IT 多行业 Harness 补充设计约束（2026-12-30 07:12 增补）

> 本节沉淀老大在复盘讨论中拍板的架构定位与客观纠偏边界，作为后续会话实施 `REM-02`、`REM-04`、`REM-05`、`REM-07`、`REM-10`、`REM-11` 时的强制设计输入（优先于早期探索性设想）。

1. **路线 A 定位定锚（治理内核 + 上层 Harness + 宿主机能力解耦）**：
   - 班底明确采用 **路线 A**：以现有 `bandi-core` 为硬核验真与审计地基，上层以 Harness 编排可插拔强“手”（`REM-07` Builder SPI），不与强编程助手卷自研小模型编码。
   - **能力归属红线**：`REM-05`（Preflight）与 `REM-07`（Builder SPI）必须显式区分「班底原生自带能力」与「当前宿主机已安装的外部工具/模型能力」，禁止把开发者本机私房环境隐性算作班底自身能力。
2. **反模式硬约束：客户验收端禁止做成“纯对话式”交互（客观风险依据，约束 `REM-02` / `REM-04`）**：
   - **风险依据**：非技术老板之所以联想到“豆包”，仅因其日常只接触过对话式 AI；但在严肃 B2B FDE 交付与验收中，**纯自由对话属于高风险交互**——易引发范围漂移、承诺边界含糊、事后难以追责以及模型编造数据（本次 `stock-tool` 一期甲方也已认可将“随便聊”收敛为“受控查数型助手”）。
   - **正确形态**：结合 Doc 2（Rocketlane / Dock / Moxo / Vanta）标杆证据，客户门户主交互必须以 **「结构化白话卡片 + 明确红绿签认门 + 可点击引导步骤 + 编码前假原型」** 为主干；自然语言问答仅作辅助解释或原始诉求记录，且必须固化为客户可点选确认的结构化条目才生效。
3. **反过度设计边界：FDE 端不单独建设“助理分级审批/多级内部权限”子系统**：
   - 不为“小助理配合老大”在 FDE 端额外堆砌复杂内部 RBAC 或代班审批流；提升非开发同事/助理可用性的正确路径是做好 **`REM-05`（一键桌面封装自启）**、**`REM-08`（可视化操作流水线）** 与 **`REM-10`（售前追问话术 + 假界面原型）**。
4. **国内多行业非 IT / 非 Python 客户剧本与两件高杠杆售前产出（挂载至 `REM-10` / `REM-11`）**：
   - **四类国内真实 FDE 场景画像**（纳入 `REM-10` 模板与 `REM-11` 多栈摸底，防止再把“纯 Python 仓库 + 懂技术甲方”当默认假设）：
     1. 零研发纯原生/SaaS 工具团队（如游戏原画公司全员使用即梦/飞书，无代码仓库，交付物以工作流与工具链为主）；
     2. 非技术传统/硬件老板想用 Agent 封装既有商业软件（如金蝶/用友 ERP）却不清楚系统/接口边界的场景；
     3. 存量庞大稳定的传统 Java 微服务团队（全员无 Python/LangGraph 经验，严禁强绑 Python 栈，需优先无侵入外挂/API 集成与 Java 侧可维护交接）；
     4. 现有单机个人工具升级为多人可靠系统的场景（如本次 `stock-tool` + `quant-lens` 跨仓只读耦合）。
   - **`REM-10` Harness 新增两件高杠杆售前标准产出**（在写第一行正式业务代码前完成范围对齐）：
     - **① 现场追问话术清单（On-Site Discovery Script）**：按上述客户画像自动生成的白话逐条追问提纲，帮助 FDE/助理在现场把天马行空的想法追问落到真实工作流、不可行红线、既有软件耦合点与靠谱替代方案；
     - **② 编码前可演示的假界面原型（Pre-Build Clickable Mockup）**：在进入正式编码前快速产出轻量、可点击浏览的静态假界面原型（仅作需求确认与交互演示，零真数据/零后端逻辑），让没耐心读长文档的非技术老板 3 分钟直接点着看“做完长什么样、点哪干嘛”，先拍板界面与边界再锁 `ARD` 开工。
5. **合同条款唯一真源注册表与防串号机械门禁（`D-065`，挂载至 `REM-04` / `REM-10` / `REM-12`）**：
   - **实战教训（2026-12-31 00:51 老大复核揪出）**：交付物 `10` 曾误把早期意向稿旧编号（`E2/E4/B4/F1-F3`）写进正式合同（`A1`～`A7`/`B1`～`B3`/`C1`～`C4`/`D1`～`D5`）的 `AC-1`～`AC-8` 映射表，交付物 `08` 亦出现 `D2`/`D3` 互换，且非技术老板看不懂未指出。
   - **强制门禁**：`REM-10` 锁版 ARD 时同步落盘结构化 `contract_clauses[]`（含 `clause_id`、`title`、`status: active|canceled`、`mapped_ac_ids`）；`REM-04` 门户映射表与 `REM-12` 导出交付物**禁止人工手写条款编号**，一律机械引用 `contract_clauses[]` 并过校验器（校验：引用编号 100% 合法存在、所有 `active` 条款覆盖率 100%、0 孤儿/旧稿编号）。
6. **服务拉起脱离调用 Shell 作业对象与二次探活校验（`D-066`，挂载至 `REM-05`）**：
   - **实战教训（2026-12-30 22:05 实测拦截）**：脚本内 `Start-Process` 拉起的服务在 Agent Shell 退出时被 Windows Job Object 回收，险些导致次日 09:15 调度静默失联。`REM-05` 的 WinSW/系统服务封装与任何后台启动脚本必须以独立服务进程托管，且自检必须包含「调用者退出后的独立二次探活」。
7. **客户门户邀请生命周期与续期/防断联机制（`D-067` / `D-068` / `D-038` 实测升级，挂载至 `REM-03` / `REM-04` / `REM-02`）**：
   - **实战教训（2026-12-31 11:08 & 11:17 终验当天连续真实阻塞）**：① 默认 24h 单次邀请于终验日凌晨 03:46 过期；② `SESSION_IDLE_DELTA = 30min` 叠加单次邀请不可复用，导致“上午验盘中 → 下午 15:05 验复盘”跨午休必然断线、被迫反复手工补发邀请；③ `solo`/私有化场景未配 `PORTAL_SMTP_*` 且使用占位邮箱时，Go-Live 在线双签被硬锁死。
   - **强制改进**：① 提高默认验收周期邀请 TTL（72h～168h），并将单日验收空闲超时放宽（可配 4h～8h）或支持安全续期；② 门户过期页新增「一键向交付顾问请求重发邀请」按钮，FDE 端新增过期预警；③ `REM-03` 必须提供**无公网 SMTP 场景的合规离线/本地签字通道**（如本地硬件/口令二次确认或可核验线下签字回执上传，不得因缺公网邮箱彻底卡死私有化客户 Go-Live）；④ 邀请指引由系统按真实 `?token=` 入口自动生成。
8. **全量生产数据体量复跑门禁（`D-069`，挂载至 `REM-06` / `REM-09`）**：
   - **实战教训（2026-12-31 11:24 甲方技术复跑抓现行）**：演练在小样本演示库跑出 `53ms`，换入真实 3.60 GB（439 万行）生产全量快照后未强制复跑演练脚本，导致甲方现场实跑 `run_stage2_full_rehearsal.py` 撞上 20s 超时失败（实测冷重算 26.98s），且暴露出 `drill_7` 中 `.read_bytes()` 读 3.6GB 大文件爆内存隐患。
   - **强制改进**：凡切换到生产全量数据快照后的终验前准备，必须强制复跑一次端到端演练回归；演练与交付物中任何耗时读数必须显式标注「数据体量（样本库 vs 全量库）」与「冷生成 vs 缓存命中」口径，大文件校验一律流式分块哈希。
9. **真机清缓存浏览器首屏 DOM 渲染预算门禁（`D-070`，挂载至 `REM-09`）**：
   - **实战教训（2026-12-31 15:16 甲方真机测 D3 打回）**：后端 19 个常规 API 全部实测 `<200ms`，但真机冷登录首页「今日结论/建议仓位」整整卡了 **68.59s**（叠加 4 层根因：`MarketOverview.tsx` 挂载漏调 `load()`、`daily-brief` 串行+`akshare` 漂移重试、`base.css` `fonts.googleapis.com` 阻塞国内绘制 2.5s、`Promise.all` 里 `emotion` 拖慢 `overview` 至 4.57s）。
   - **强制改进**：`REM-09` 端到端演练 Runner 必须内置无头浏览器（清缓存冷登录）探针，校验关键业务文案 DOM 可见耗时 `≤ SLA`（如 `≤3s`）及零阻塞公网外链资源，禁止仅凭后端 API 耗时宣告页面速度达标。
10. **隔离演练与生产依赖锁版本一致性门禁（`D-071`，挂载至 `REM-06`）**：
    - **实战教训（2026-12-31 12:06 / 15:16）**：生产 `.venv` 为 `akshare 1.18.94`，隔离演练 `.venv` 拉了最新 `1.21.1`（接口改名直接抛 `AttributeError`），引发隔离端额外 3–5s 重试与盘中任务报错。
    - **强制改进**：`REM-06` 建隔离环境必须默认从客户生产 `pip freeze` / lockfile 精确复刻版本，并输出“依赖版本漂移 diff 报告”。
11. **客户门户已激活用户自助续登机制（`D-072`，挂载至 `REM-04` / `REM-08`）**：
    - **实战教训（2026-12-31 全日 3 次手工补发技术邀请）**：多轮“测 → 打回 → 重发新快照 → 复验”叠加单次邀请 + 30 分钟空闲踢出，单日被迫向同一名甲方技术同事补发 3 次全新邀请链接。
    - **强制改进**：拆分为「首次邀请激活 → 已激活客户凭口令/一次性码自助重登」，并在 FDE 发布新快照后自动保留或无缝续期审阅会话。
12. **生产切换脚本全段只读预演 + Day-0 初始化/超管引导 + Windows PS 5.1 兼容红线（`D-073` / `D-075`，挂载至 `REM-09`）**：
    - **实战教训（2026-12-31 15:26～15:47 连环拦截）**：① 原脚本 Dry-Run 提前退出跳过切后快检，藏住了 `quant-lens` 路径与参数签名写错；② 生产切服脚本遗漏 Day-0 `team_portal.db` 初始化、唯一老板超管幂等 bootstrap 与切后老板真登录校验（被甲方技术切前审脚本当场拦下）；③ 生产旧服跑在提权/计划任务会话，非管理员 Shell 无法杀旧 PID；④ Windows PowerShell 5.1 下中文花引号解析报错、`-c $multiLine` 吞双引号、以及只读属性临时文件无法被 `shutil.rmtree` 清理（险留 7.2GB 垃圾）。
    - **强制改进**：`REM-09` 切换 Runbook 模板强制要求：① 管理员提权前置门禁；② 零竞态顺序（先留底备份 → 停隔离端 → 合码/拷产物/Day-0 建库与超管幂等 bootstrap [密码隐藏输入且不泄漏给子进程环境] → 再杀旧服拉新服）；③ Dry-Run 必须真实跑通全段只读校验（含下游联动与临时库 bootstrap）并做 PS 5.1 语法与只读临时目录回收验真。
13. **前端构建产物新鲜度后置门禁（`D-074`，挂载至 `REM-06` / `REM-09`）**：
    - **实战教训（2026-12-31 15:22 / 15:26 两轮前端整改）**：`bandi apply-pack` 合并 `.tsx/.css` 源码后不会自动跑 `npm run build`，需人工补跑否则线上仍跑旧 `dist/`。
    - **强制改进**：项目画像声明前端构建命令，在 `apply-pack` 后自动执行构建并校验 `dist` mtime ≥ `src` mtime 且 `tsc` 零报错。
14. **《自测失败与未验证清单》强制披露、门户备注入档修复与 Day-0 安全/上岗闭环（`D-076`～`D-079`，源自 2026-12-31 甲方三方真实评价，挂载至 `REM-03` / `REM-04` / `REM-09` / `REM-12`）**：
    - **`D-076` + `D-079`（反“把演示当生产”与“证明自己过”）**：终验快照与离线交付报告必须强制附带《自测失败与未验证清单》+ 每条证据的运行环境标签（`demo-db` / `prod-scale` / `real-browser` / `mock`）+ 跨时段冷登录破坏性自查记录，禁止仅交“通过清单”。
    - **`D-077`（门户 `comment_len=0` 查盘实锤）**：将审批备注框内置进确认弹窗可编辑，前后端硬拦截空备注驳回（`decision == "rejected"` 且 `comment.strip() == ""` 返回 400），消除 `App.tsx:438` Go-Live 硬编码空备注。
    - **`D-078`（生产安全与员工上岗闭环）**：Day-0 切服模板强制检查密码复杂度 + `must_change_password` 首登强制改密 + 禁止聊天明文传递初始口令 + 同步产出首批员工生产账号与《员工上岗一页卡》。






