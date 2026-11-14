# M2/M3 + Super Brain 融入班底 · 新计划 v1

基线：`43868a7`；设计原文：`docs/M2-M3-融入班底-设计方案.md`（已过 `dev_gate` 1 文件 GREEN）。
本计划只做**融入班底**，不另起平台；首跑仍在临时仓库 + Codex 上完成。

## 0. 目标与边界

**目标**
1. Super Brain 成为班底的**只读知识/能力源**，所有 Agent 同一入口，带 id/hash/版本/审核状态。
2. M2 多角色编排以**一个 Agent 适配器**接入；一个 Task 只对应一个 M1 run，内部 stage 不暴露给 A2A。
3. M3 先做 **trace（本地 JSONL + traceparent）**；eval 独立、judge 不进硬门禁。
4. 不碰 git/worktree/merge/审批/状态机的地方，仍归 Task Kernel。

**不做**
- 不做独立编排服务、独立任务表、第二套状态机。
- 不把 Super Brain 正文复制进 memory；只存指针/manifest。
- 不在 P0 接 Phoenix/Langfuse；OTLP 后置、可配。
- 不把 LLM judge 当门禁。

## 1. 关键修正（相对原设计）

| 原设计 | 新计划 |
|---|---|
| `run(prompt, model, cwd)` | 新增 `run_task(TaskContext)`：task_id/acceptance/depends/budget/context_pack/traceparent |
| executor 返回 commit_sha，适配器禁止碰 git | Task Kernel 提供 `freeze_stage`；适配器只提交 artifact 清单，不 commit |
| 每个 stage 一次 M1 run | **一个 Task 一个 M1 run**；stage 写 Task Event，不嵌套 run/审批 |
| reviewer 在适配器内部 | reviewer 必须是独立身份/独立 Agent；同模型自评直接拒绝 |
| M3 直接 Phoenix | P0 本地 JSONL + W3C traceparent；OTLP/Phoenix 是 P1 |
| eval 趋势写 requirements-map | 独立 eval ledger + artifact 冻结；不污染需求表 |

## 2. 工作包

### S1 · Super Brain Source（DONE）
- `v2/knowledge/superbrain.py`：只读扫描 `10-岗位/20-能力域/30-工程/40-治理/90-来源与审查`；解析 frontmatter；hash。
- `GET /api/superbrain/catalog|search|entries/{id}`；CLI `scripts/superbrain.py`；MCP `superbrain_*` 工具。
- `mount_pointers(workspace, ids)`：只写 `.bandi/knowledge/<id>.md` 指针 + hash，不复制正文。
- 默认只取 `status=live`；跳过模板/草稿/未审；不写 vault。
- 判据：同 query 同结果；改文件 hash 变；指针不含正文；越界路径被拒。

### S2 · M2 契约（T22-P0）
- `TaskContext` 与 `StageEvent` schema；`AdapterResult` 扩展 `stop_reason/artifact_ref/trace_ref/stage_events`。
- `freeze_stage` Task Kernel API（artifact hash/commit）；适配器不可 git。
- fake planner/executor/reviewer/router，全流程 stage_events 可回放。
- 判据：去掉 reviewer 独立性 ⇒ 红；executor 试图 git ⇒ 拒；stage 不产生第二个 Task/M1 run。

### S3 · M2 适配器骨架（P1）
- `OrchestratedAgentAdapter` 实现 `probe/run_task`；接真实 Agent 时按 capability/role 选。
- 预算/最大 stage/重试/UNKNOWN 升级；路由四动作。
- 判据：FAIL→fix 子任务；UNKNOWN→human；超限→dead_letter。

### S4 · M3 trace（T23-P0）
- 4 个 span 产生点（dispatch/agent/gate/review）；`var/trace/<task_id>.jsonl`；W3C traceparent 注入子进程。
- trace 写失败只 warning，不阻塞主流程。
- 判据：任意 task 导出 span 树；拔掉 trace 目录权限主流程仍 exit 0。

### S5 · Eval（T26-P0）
- 独立 eval schema/ledger；只读冻结 artifact；确定性 assertion 先做；judge 后置且不进硬门禁。
- 判据：改工作区不影响 eval；同 seed 两次一致。

### S6 · 首跑
- 临时仓库 + Codex 改 README；手动合并；飞书测试群；最后接生产。

## 3. 验收矩阵

| 节点 | 阳性 | 阴性/反例 |
|---|---|---|
| Super Brain | live 文档可按 trigger 命中 | 草稿/模板不可见；改正文 hash 变 |
| M2 契约 | plan→execute→verify 可回放 | 去掉 reviewer 独立性 ⇒ 红 |
| M2 边界 | executor 写 worktree | 适配器执行 git/merge ⇒ 拒 |
| 预算 | 一个 Task 一个 run | stage 超限 ⇒ dead_letter，不加 run |
| trace | span 树完整 | trace 目录不可写 ⇒ 主流程不失败 |
| eval | 冻结 artifact 可复算 | 同 seed 两次不一致 ⇒ 红 |
| 首跑 | 真实 Codex 改 README | 写后 diff 为空 ⇒ 判假成功 |

## 4. 顺序

S1 → S2 → S4（trace 先于真实编排，便于调试）→ S3 → S5 → S6。

## 5. 需要老大/后续确认

- Super Brain 的 `reviewDue` 过期条目是否默认排除（建议：排除，进 search 需显式 `include_stale`）。
- M2 reviewer 由哪个独立 Agent 担任（建议：DSH 或不同模型，不能与被测同一实例）。
- P1 编排库选型（LangGraph/Agno/Agents SDK）留到 S3，不在 P0 锁定。
- Phoenix 是否 P1；本计划 P0 不依赖它。
