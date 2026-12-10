# FDE × 班底 三模型联合规划合成（2026-12-11）

## 0. 安装与分发回执

- Skill：`agent-cast`，MIT，无第三方依赖，无 postinstall，无联网/读凭据；来源 `KKKKhazix/khazix-skills`。
- 共享源：`C:\Users\38628\.agents\skills\agent-cast`
- 已挂载：
  - DSH `C:\Users\38628\.dsh\skills\agent-cast`
  - Claude Code `C:\Users\38628\.claude\skills\agent-cast`
  - Codex `C:\Users\38628\.codex\skills\agent-cast`
  - Antigravity/Gemini `C:\Users\38628\.gemini\config\skills\agent-cast`
  - Kimi Code `C:\Users\38628\.kimi-code\skills\agent-cast`
  - ZCode `C:\Users\38628\.zcode\skills\agent-cast`
- `cast.py setup` 识别 8 个本机成员；三路实际调用成功：
  - Codex：`gpt-6.2-astra`（high）
  - Antigravity：`gemini-4-neon-high`
  - Claude Code：`claude-opus-5-5`（high）
- **`cc10` 本机 PATH 未找到**；本轮用 `claude` 等价参数启动，未伪造 `cc10`。若它是某个 profile 的 wrapper，需要补路径/别名后再按 cc10 复核。
- 三份原始输出：`G:\Agentwork_v2\var\fde-plan\{codex,antigravity,claude}.log`
- 分发 brief：`G:\Agentwork_v2\docs\reports\fde-global-plan-brief-20261211.md`

## 1. 三家共识

1. **方向成立**：班底应做 FDE 的“交付 OS”，不是又一个 IDE/CRM/Agent 编排器。
2. **不要先造大平台**：不要新建第二套 run 状态机/重型对象库/完整桌面 IDE。
3. **先做 4 周 MVP**：Engagement + ARD/AC + 证据链 + 最小交付视图；用一次真实/内部影子演练验证。
4. **文件即真源 + 班底薄投影**：客户/ARD/验收/证据先落 Git/Markdown/JSONL，班底做只读聚合与关联，避免过早数据库化。
5. **三条硬红线**：客户数据隔离/密级 fail-closed；产出方≠评审方（同模型家族回避）；客户交付禁用自动验收。
6. **首个试点低风险、只读**：内部材料完整性预检/研报辅助/工单审阅，优先不写回业务系统。

## 2. 三家差异

| 维度 | Codex | Antigravity | Claude |
|---|---|---|---|
| 4 周重点 | ARD + AC→Task→SHA→门禁→eval 单链追溯 + shadow | Engagement/密级 + ARD/ac_hash + 反自审 + 控制台项目条 | 模板包 + 交付 tab + 内部影子演练 |
| 存储 | 围绕签版事件/证据 | 推荐文件真源，班底薄投影 | 外挂 `var/engagements/` 台账，不改内核 |
| 风险重点 | 合并队列按分支名，签后分支移动窗口 | 客户数据隔离/跨客污染；内网禁云模型 | 对象/门禁过度设计；无真实客户导致 eval/shadow 架空 |
| 模型分工 | Claude 实现；Codex 审 AC/diff；Antigravity 探流程/培训/差异 | Claude 主力；Codex 审+eval；Antigravity 异源评审 | Claude 主脑；Codex 构建/eval；Antigravity 独立评审/UI |
| 首个试点 | 内部材料完整性预检（只读） | 非核心内部流程，样本可脱敏 | 本仓自身/点将台影子客户 |

## 3. 已核实的关键现状

- `v2/console/policy.py:14-15`：`test`/`report` 的 `PASS` 会自动接受；客户交付任务必须禁用或加人工闸。
- `v2/console/router.py:117-128`：`code` 与 `review` 首选都是 Claude，存在同源自审；需跨模型家族评审。
- `v2/console/merge_queue.py:118-131`：按 branch 合并，不是按签字候选 SHA；签后分支移动有窗口。
- `v2/console/tasks.py:294/422/479`：已有 `project_id` 字段，但没有客户/Engagement/数据密级/租户隔离语义。
- `v2/console/agenthub.py`：尚无 Antigravity AgentCard；先 candidate 探针，不假装可用。
- `docs/quality-gates.md`：`dep_vuln_scan` 不覆盖 `uv.lock`；供应链审计需补。

## 4. 建议的 4 周 MVP

### Week 1：Engagement + ARD/AC 模板
- 客户/项目、干系人、SOW 引用、数据密级、系统权限、基线指标。
- ARD：问题、现状流程、范围/非目标、AC/DoD、假设台账（负责人+验证日期）、风险、eval 计划。
- 确定性校验：无客户可执行 AC 必红；假设无验证日期必红；缺非目标必红。

### Week 2：一条可追溯链
- `AC 编号 → Task → worktree/commit SHA → 八步门 → eval 证据`。
- 任务抽屉增加“证据链”与候选 SHA；合并队列改为核对签字 SHA。
- 关闭 `test/report` 自动接受，客户交付必须人确认。

### Week 3：最小交付视图 + 数据隔离底线
- 复用现有“交付”页，不重写 8 页签；顶部项目/密级/阶段条，主体显示阶段、阻塞、AC 就绪度、证据、待签字。
- Engagement 未定级/未授权时，禁止派云端模型；证据/审计只存脱敏索引。

### Week 4：影子演练
- 拿本仓自身或点将台当“客户”，走 `ARD → 任务 → 代码/门禁 → eval → shadow → GoLivePacket`。
- 不接真实客户数据；目标是证明“同一候选版本 + 同一 AC + 证据包”可被独立复核。
- 验收：一次完整演练、一个可签字包、零客户数据外泄、内核零重写。

## 5. 30/60/90 天

- **30 天**：MVP 三件；建立 1 个真实/内部 Engagement；100% 任务挂 project_id；0 次无授权云端调用；代码任务 100% 跨家族评审。
- **60 天**：eval 版本化（冻结 + held-out + 回归对比）、ShadowRun 账、GoLivePacket、签字闸；一次真实回归/失败聚类。
- **90 天**：首个低风险客户试点；handover/runbook/回滚/owner/价值报告；第二客户复用 ≥2 个脱敏模板/评测框架；0 合规 P0。

## 6. 需要老大拍板

1. **存储**：文件真源 + 班底薄投影（推荐） vs 新建独立 SQLite 交付库。
2. **数据策略**：默认 fail-closed，未定级禁止云端模型（推荐） vs 默认放行+告警。
3. **UI**：保留 8 页签渐进加“交付”视图（推荐） vs 直接重写 FDE 作战台。
4. **首个试点**：内部只读材料完整性预检（推荐） vs 写回业务系统。
5. **Antigravity**：先 candidate 探针（推荐） vs 直接进 AgentCard。
6. **cc10**：给路径/别名后再按指定启动器复核；否则本机继续用 `claude` 等价参数。
