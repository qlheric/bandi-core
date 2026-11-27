# 班底 × 对标项目近期 PR 对照（2026-11-27）

## 0. 范围与结论

- 对标 `KKKKhazix/agent-autoloop`：最近 13 个已合并 PR（#404–#421），以 Windows 运行、状态机不变量、长检查等待、长历史性能、CLI 参数与用量可解释为主。
- 对标 `deepseek-ai/dsh-superagent-prototype`：没有近期 PR；仅 2026-10-31 一次提交，本次不作为新鲜输入。
- 结论：班底不需要再抄一套 Agent 内核；最值得迁移的是**“静默失败可见、状态可解释、进程不骚扰桌面、慢检查不误判、长历史不拖慢”**这些工程约束。

## 1. 对标 PR → 班底可迁移点

| 对标 PR | 做法 | 班底对应缺口 | 建议 |
|---|---|---|---|
| [#419](https://github.com/KKKKhazix/agent-autoloop/pull/419) | console-less 进程的 4 处 spawn 补 `windowsHide`，并加桌面窗口回归测试 | 控制台模块约 15 处 `subprocess.run/Popen`，没有统一的 `CREATE_NO_WINDOW/windowsHide` 约束 | 新增统一 spawn helper；Windows 下默认隐藏窗口，补一条“桌面不弹窗”测试 |
| [#421](https://github.com/KKKKhazix/agent-autoloop/pull/421) | `install.ps1` 保留 UTF-8 BOM，兼容 Windows PowerShell 5.1 的 `irm \| iex` | 班底 `.vbs` 已用 UTF-16 修复；但安装/启动脚本没有跨 PowerShell 版本的自动验证 | 把启动器编码/Windows 5.1 纳入冒烟；文档写清编码要求 |
| [#417](https://github.com/KKKKhazix/agent-autoloop/pull/417) | 测试只钉“已取消的 round 不留下 stop pending”这一不变量 | 班底有终止状态、lane、run_id、依赖等状态，但缺少“终态不得残留 pending/doing”的不变量测试 | 加任务账终态不变量测试：done/blocked/rejected 不得有 pending 动作或残留依赖等待 |
| [#410](https://github.com/KKKKhazix/agent-autoloop/pull/410) | `unknown` round 允许 owner 明确结束，措辞区分“我不等了”≠“工作停了” | 班底 blocked 长单刚出现“M1 超时、报告已交”但需人工关闭；关闭语义靠口头约定 | 把“人工停止等待”做成受控事件/状态，禁止假装工作已完成 |
| [#407](https://github.com/KKKKhazix/agent-autoloop/pull/407) | 重复 receipt 从静默丢弃改为进入 `rejected` 留痕 | 班底任务事件/回执的“重复/未生效”是否有统一 rejected 账？需审计 | 任何“收到但没生效”的事件必须可查；不能静默丢弃 |
| [#406](https://github.com/KKKKhazix/agent-autoloop/pull/406) | 为长历史状态汇总加索引，p50 从 1.3s 降到 ~0.2s | 班底任务账目前小（15 条），但 API 仍是全量读；历史增长后会重演 | 任务账查询加投影/分页；先测 1k/10k 条历史再决定索引/快照 |
| [#411](https://github.com/KKKKhazix/agent-autoloop/pull/411) + [#413](https://github.com/KKKKhazix/agent-autoloop/pull/413) | 慢检查“仍在跑”继续等且不耗次数；已跑完但永远过不了的检查不许无限等 | 班底 M1 900s 超时、长审计、Orca worker 检查有类似“还在跑 vs 不可能通过”的模糊区 | 区分 `running` / `impossible` / `stalled` 三种等待；只有前者顺延，后者明确失败 |
| [#414](https://github.com/KKKKhazix/agent-autoloop/pull/414) | 新增 `wakeups`：按触发原因核对 Agent 唤醒次数与用量 | 班底能看到 job/tokens，但没有按触发原因归因（人回复/定时/复查/重试） | 给任务/job 增加 `trigger_reason`，控制台加“为什么醒、花了多少”小面板 |
| [#416](https://github.com/KKKKhazix/agent-autoloop/pull/416) | 本地目标闭环：起草→固定测试→独立审查→修正→复审→验收 | 班底有 tasks/M1/Orca/门禁，但没有“目标闭环”模板；容易停在单轮派活 | 用现有任务账做 `goal-loop` 模板，不要把内核再写一遍 |
| [#415](https://github.com/KKKKhazix/agent-autoloop/pull/415) | 无效中台地址在写配置前拒绝，错误不回显账号 | 班底控制台/Orca 配置有校验，但启动器和配置写入是否原子/可回滚需核 | 配置校验前置；失败不留坏配置；错误脱敏 |
| [#404](https://github.com/KKKKhazix/agent-autoloop/pull/404) | 统一布尔 flag 解析，支持 `--flag=value`，拒绝 `--yes=false` | 班底 CLI/脚本参数分散，部分命令可能吞位置参数 | 中央参数解析；加 CLI 参数回归表 |

## 2. 六类优化建议（按班底现状）

### A. 前端交互（P1）

**A1. 任务卡/抽屉加“Why / Next / Evidence”三段。**
- Why：为什么现在这个状态（等依赖/等验收/超时/需要登录）。
- Next：下一步谁做什么，不写“看详情”。
- Evidence：最近一条真实回执或事件，点开可查。
- 依据：对标 `wakeups`/`why` 的可解释性；班底已有阶段提示，继续把“原因+下一步”结构化。
- 成本：1–2 天；错了只影响文案，不动状态机。

**A2. 全局页加“模型/Agent 唤醒与用量”摘要。**
- 不是再画 3D，而是在作战室侧栏或业务页顶部显示：按触发原因（人回复/定时/重试/复查）的 job 数、tokens、失败率。
- 依据 #414；班底已有 M1 budget 字段，只缺归因维度。

### B. 新增设计（P2，产品决定）

**B1. `goal-loop` 任务模板。**
- 起草 → 固定测试 → 独立审查 → 修正 → 复审 → 验收；直接复用班底 tasks/M1/Orca/门禁，不新增第二个状态机。
- 依据 #416；价值是让“长目标”有闭环，不是再加一个执行器。
- 成本：2–4 天；产品不做就不做，不建议先动内核。

### C. 冗余内容删减（P1）

- **C1. 统一 Windows spawn**：15 处 `subprocess` 各自传参，是重复而不是能力；合并 helper 后删重复 flags。
- **C2. 删不可达的等待/配置**：对照 #411/#413，班底的 `timeout`、`blocked`、`human` 分支里如果有“永远不会再变”的等待，改成明确失败或人工结束。
- **C3. 文档收口**：`docs/` 里状态/修复/报告多份重叠；保留“当前状态 + 最新报告 + 历史归档”三层，旧报告只进 archive，不再进主索引。
- 不建议为了“看起来丰富”保留 Tauri/agenthub 双壳；产品不点头就不动，但要在文档里标成待决，不混进主链。

### D. 结构优化（P1）

- **D1. `server.py` 继续拆路由**：前端已拆 module，但 `server.py` 仍 ~186KB；先拆 health/executors/tasks/orca 四组 handler，不改协议。
- **D2. 任务账查询层**：把“读全量 + Python 过滤”收敛为 store 查询接口，为分页/索引留口。
- **D3. 统一 spawn/命令层**：`agent_adapters`、`executors_adapters`、`server`、`worktrees` 共用一套“Windows 隐藏窗口 + 超时 + 错误”的 helper。

### E. 测试调优（P0–P1）

- **E1. 终态不变量**（#417 同型）：done/blocked/rejected 不得残留 doing/pending/stop 标记；lane 不得自动跨线。
- **E2. Windows 桌面回归**（#419 同型）：用临时 profile 起隐藏进程，断言不弹控制台窗口；可只在 Windows 跑。
- **E3. 冒烟进 CI**：`scripts/console_smoke.mjs` 已有，下一步加 `--no-shots` 并在 CI/夜间跑；失败保留截图。
- **E4. 参数表**（#404 同型）：给 CLI/启动器参数做表驱动测试，避免 `--flag value` 吞位置参数。

### F. 运维方案（P0–P1）

- **F1. 静默失效告警**：网关心跳已有 fail-closed；再补“心跳正常但长时间无任务推进/无事件”的告警，避免假绿。
- **F2. 慢检查语义**：按 #411/#413 把长时间 M1/Orca 检查分成“仍在跑/已卡死/不可能通过”，避免重复计失败或无限挂起。
- **F3. 额度与退避**：派单前检查订阅额度/频率；额度耗尽时停止盲派并明确原因（#356 同型）。
- **F4. 安装/启动幂等**：控制台/看门狗重复启动不产生双实例；启动脚本编码和 PowerShell 5.1 纳入验收（#421、#364 同型）。
- **F5. 时区/日界**：日报和“今日”统计要用“当天第一个存在的本地时刻”，不能假设 00:00 一定存在（#420）。

## 3. 建议的执行顺序

1. **P0（本周，低风险）**：E1 终态不变量；F1 静默失效告警；A1 Why/Next/Evidence；`console_smoke` 进 CI。
2. **P1（下一轮）**：C1/D3 统一 spawn；D1 server 路由拆分；F2 慢检查语义；A2 用量归因。
3. **P2（产品点头再做）**：B1 goal-loop；C3 文档/旧壳收口；D2 任务账索引。

## 4. 不照搬的东西

- 不新增第二个 run 状态机；班底的 M1 仍是 run 真相。
- 不为每个等待加配置开关（#411 的教训：能改默认行为就不要加 `poll_seconds/max_wait_minutes`）。
- 不把对标项目的 CLI/TS 实现搬进 Python 控制台；只搬约束和交互。
- `dsh-superagent-prototype` 没有近期 PR，不能拿它当“最新设计”的证据。

## 5. 撤回记录

- `qlheric/agent-run-semantics-contract#1` 已于 2026-11-26 关闭（NOT_PLANNED）：两次征询均无外部回复，撤回等待，历史保留。

## 6. 执行状态（2026-11-27）

已完成并验收：
- 终态不变量：`late_after_terminal` 留痕 + 14 项任务测试。
- 静默停滞：`metrics.stalled_tasks` + cockpit「静默停滞」卡（2h 无更新）。
- 任务三分诊：抽屉显示「为什么 / 下一步 / 证据」；浏览器冒烟通过。
- Windows 隐藏窗口：`spawn.hidden_kwargs()` 接入 adapters、控制台探针/git 合并。
- 触发归因：job `trigger_reason` + `GET /api/wakeups`。
- 任务查询：`GET /api/tasks?status=` 过滤。\n- 结构：wakeups 汇总抽到 `api_misc.py`；job 增加 `wait_state`（running/timed_out/failed/done）。
- 全量 **1431 passed / 4 skipped**；verify 制度 5/5、运行 4/4。

仍待产品/后续决定（未冒充完成）：
- `server.py` 路由拆分（结构性，不影响当前功能）。
- `goal-loop` 只落了模板设计，尚未做成 UI 入口。
- 长历史任务账索引（当前 15 条，未到需要）。
- 旧壳/旧文档的实际删除（需保留历史还是归档，需拍板）。

