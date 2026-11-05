**dispatch（点将台：工作流契约）⇄ run（M1：可靠性契约）之间的翻译层。**

# Agentwork V2

事件进来 → 自动派给 agent → 干完有证据 → 危险动作问人 → 代码经门禁上线，且**崩了能续、重复不会扣两次钱**。

> 施工顺序与每单判据的唯一权威是交接件（内部，不入开源）：`G:\Obsidian\AI_Project_Memory\03-Knowledge\2026-11-04-会话交接-新V2开发-START-HERE-dsh.md`。
> 本 README 只讲**怎么用、怎么验、边界在哪**。

## 现在到哪了（2026-11-05）

- **T0–T10a 已完成**：五契约 vendor + 翻译层 + 真 HTTP M1 客户端 + headless worker 事件链 + 审批 ask/card + 治理（总开关/墙钟/死人开关/用量/打回率）+ 八步交付门禁 + 两级验收（verify/touchstone）+ 可装配包（copier + 备用机装配步骤）。
- **测试**：V2 **364**、M1 控制面 **182**；关键行为均有阴性对照（篡改审计链必被检出、`outcome_unknown` 绝不自动重试、降级态拒写放读）。
- **T10b 进行中**：M1 run 语义契约对外提案已发布为 [`docs/contract-proposal.md`](docs/contract-proposal.md)，**等待 ≥2 位外部技术回应**；回应会逐条记入本文「提案状态」。

## 真正要造的只有三块（其余明确不做）

| # | 要造的 | 为什么已有资产替代不了 |
|:--|:--|:--|
| ① 翻译层 | `dispatch` ⇄ `run` 映射 + `M1Client` + 状态收敛 | 点将台是文件队列、无常驻状态；M1 是单 run 语义 |
| ② CI 门禁 | 漂移 → 范围 → 凭据 → 测试 → M1 → 文档 → 回滚 → verdict（八步） | 点将台只派活、不管代码上线；M1 也不管 |
| ③ 跨 run 调度 | 排队 / 并发池 / 优先级 / 死信重放 | M1 明确不做跨 run 资源治理；点将台文件队列无并发控制 |

**不做**：agent 框架、编排引擎、trace/eval 平台、通用 AI 网关、多租户配额、**第二个 run 状态机**、Web 仪表盘（初期）。

## 快速开始

```powershell
# 0) 环境：Python 3.14（本仓 .venv）、JDK 25、Maven 3.9.16、pwsh 7
python -m venv .venv
.\.venv\Scripts\pip install -e .

# 1) 起 M1（默认 18085；用 pwsh 跑，PS5.1 会因 UTF-8 无 BOM 报语法错）
pwsh -NoProfile -File scripts\dev_up.ps1 -CheckOnly   # 先探，不启动
pwsh -NoProfile -File scripts\dev_up.ps1              # 真起（常驻）

# 2) 两级验收（运行层 + 制度层）
.\.venv\Scripts\python.exe scripts\verify.py --level all
#   期望 exit 0：contract / conformance / m1 / event-e2e(<30s) + R1/R2/R6/回执/凭据
#   M1 不在时 --level runtime ⇒ exit 2（FAIL，不会 SKIP 假绿）

# 3) 凭据扫描（只报位置，不回显内容）
.\.venv\Scripts\python.exe scripts\touchstone.py          # 默认跳过 .handoff
.\.venv\Scripts\python.exe scripts\touchstone.py --include-handoff  # 人工审计时全扫

# 4) 交付门禁（八步，干净树跑；脏树 rollback 会正确判红）
.\.venv\Scripts\python.exe scripts\delivery_gate.py --base <上一提交>
```

装配到新机器：见 [`docs/备用机装配步骤.md`](docs/备用机装配步骤.md)（一页八步）；或用 `copier copy <本仓> <目标>`。
门禁细节与已知边界：[`docs/delivery-gate.md`](docs/delivery-gate.md)。

## 目录

```
vendor/              五份契约的只读冻结件（升级走 scripts/pull_contract.ps1，不许就地改）
  m1-contract/       ① run 语义（含 status-transitions.json 权威转移表 + 14 fixtures，18 文件）
  djt-contract/      ② dispatch ③ receipt（点将台派单总线）
  autoloop-contract/ ④ 协议 schema ⑤ 规则校验 rules.ts + conformance 用例
  FREEZE.sha256      逐文件 sha256 指纹（34 文件）
scripts/
  check_contract_drift.py  漂移检查（exit 0 一致 / exit 2 漂移）
  pull_contract.ps1        显式升级契约（唯一合法变更入口）
  dev_up.ps1               起 M1（探测 + 真启动，常驻）
  verify.py                两级验收：运行层（drift/conformance/M1/事件<30s）+ 制度层（R1/R2/R6/回执/凭据）
  touchstone.py            凭据扫描（占位符白名单、只报位置不加内容）
  delivery_gate.py         八步交付门禁（读回真状态/fail-fast/--resume/幂等/verdict）
  governance.py            治理 CLI（status/switch/heartbeat/metrics）
v2/
  bridge/               dispatch⇄run 映射 + M1 客户端（真 HTTP；resume；幂等键唯一）
  chain.py              一条链：dispatch → M1 run → worker → 事实日志；审批闸 + 治理闸
  worker/headless.py    dsh headless worker 适配层（R6：只按 turn_end.reason.kind 判成败）
  approval/             ask/card 契约层 + 拦截词表 + 事项级双库（event/answer/decided）
  governance/           三态开关/墙钟/死人开关（fail-closed）+ usage 5 字段 + 打回率
  domain/ gate/ scheduler/ store/   事件层、验签闸、调度队列、朴素存储
docs/
  contract-proposal.md      M1 run 语义契约对外提案（等待外部回应）
  delivery-gate.md          八步门禁设计、口径与已知边界
  备用机装配步骤.md          新机器装配与验收八步
tests/                 364 条（conformance + integration，真起 M1/真起 headless/真跑门禁）
```

## 红线（违反即停，代码评审必查）

| # | 红线 |
|:--|:--|
| R1 | **不得有第二个 run 状态机**：`run.status` 只许出现在 `v2/bridge/` 与只读展示处 |
| R2 | 不得自己实现幂等 / 预算扣减 / 审计链 —— 这三件事只许在 `bridge/` 里调用 M1 |
| R3 | 危险动作必须经 M1 的 PEP（按 `capability_tier` 过滤 + 审批 ask/card） |
| R4 | `outcome_unknown` **禁自动重试**（副作用账本检出执行中失联 ⇒ 标 unknown + 审计） |
| R5 | skills 不得自写重试 / 自宣布超时 |
| R6 | 判 Agent 成败只许看 `turn_end.reason.kind`，**禁用「stderr 非空 = 失败」**（dsh 每次成功都会往 stderr 打插件告警） |

机器可核：`python scripts/verify.py --level policy` 会检查 R1/R2/R6 与回执完整性。

## 提案状态（M1 契约对外提案）

| 项 | 状态 |
|---|---|
| 提案稿 | [`docs/contract-proposal.md`](docs/contract-proposal.md)（内部稿 v0.1，2026-11-05） |
| **公开仓（对外版）** | **https://github.com/qlheric/agent-run-semantics-contract**（契约件 + Python 参考校验器 + CI，**CI 已绿**） |
| 回应入口 | https://github.com/qlheric/agent-run-semantics-contract/issues/1 |
| 已获外部技术回应 | **0 家**（等待中；目标 ≥2 家） |
| 已知分歧/未验项 | 见提案稿 §7（README grep 依据、OTel/JCS/Spring 支持矩阵未核等） |
| 同步入口 | `scripts/sync_public_contract.ps1`（契约件/校验器单源；推送前自动跑 conformance） |

> 回应会逐条列名并写清采纳/不采纳理由；**V2 同作者不算外部采纳**。

## 凭据纪律

所有 key 只在 `G:\DSH-Home\.credentials.yaml` 与各 agent 自有位置。
**本仓的代码、日志、提交、交接件一律不写 key** —— `.gitignore` 用「先全排除再白名单」强制；`touchstone.py` 可机器复验。
