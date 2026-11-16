**班底 Bandi · 给老板的 AI 员工经营系统** —— 事件进来 → 派给 AI 员工 → 干完有证据 → 危险动作问人 → 代码经门禁上线，且**崩了能续、重复不会扣两次钱**。

# 班底 · 执行内核（bandi-core）

> 本仓是**引擎**（原名 Agentwork V2）：`dispatch`（派单）⇄ `run`（执行）之间的翻译层 + 交付门禁 + 治理 + 飞书触达。
> 人类的使用入口在飞书与桌面控制台；本仓不面向最终用户，但**所有可靠性语义都在这里**。
> 品牌名「班底」；协议层历史名「点将台」仅存于冻结契约（`vendor/djt-contract`，**不改**）。
> 施工顺序与每单判据的唯一权威是交接件（内部，不入开源）：`G:\Obsidian\AI_Project_Memory\03-Knowledge\2026-11-04-会话交接-新V2开发-START-HERE-dsh.md`。

## 现在到哪了（2026-11-17）

| 层 | 状态 |
|---|---|
| 引擎：T0–T10 | ✅ 翻译层 / 真 HTTP / headless 事件链 / 审批 ask-card / 治理 / 八步门禁 / 两级验收 / 可装配包 |
| 飞书触达 | ✅ 真连接、接单卡、结果卡、文件附件、失败状态回写；真实单已跑通 |
| 本地控制台 | ✅ `127.0.0.1:18086`：今日经营台、业务流转、看板、团队、工具、自动化、交付物、经验库 |
| 测试 | V2 **938 unit passed / 4 skipped；1369 full passed / 4 skipped**（2026-11-17 全量） |
| 备用机验证 | ✅ 独立机器（PS5.1 / 离线 / JDK21）两级验收 4/4 + 5/5、事件 0.10s |
| 对外契约提案 | 🟡 已发布公开仓，待 ≥2 家外部技术回应 |

> 现在的短板不是“能不能跑”：本地 Agent 的 token/成本预算无法从 CLI 读取（M1 + Claude CLI 硬预算；Codex/Cursor 无 usage），以及真实飞书长单尚未在 900s 超时修复后复验。

## 真正要造的只有三块（其余明确不做）

| # | 要造的 | 为什么已有资产替代不了 |
|:--|:--|:--|
| ① 翻译层 | `dispatch` ⇄ `run` 映射 + `M1Client` + 状态收敛 | 派单是文件队列、无常驻状态；M1 是单 run 语义 |
| ② CI 门禁 | 漂移 → 范围 → 凭据 → 测试 → M1 → 文档 → 回滚 → verdict（八步） | 派单只派活、不管代码上线；M1 也不管 |
| ③ 跨 run 调度 | 排队 / 并发池 / 优先级 / 死信重放 | M1 明确不做跨 run 资源治理；文件队列无并发控制 |

**不做**：agent 框架、编排引擎、trace/eval 平台、通用 AI 网关、多租户配额、**第二个 run 状态机**、多租户 SaaS 控制台。本地只读业务台 `127.0.0.1:18086` 是入口，不是第二套状态机。

## 快速开始

```powershell
# 0) 环境：Python 3.12+（本仓 .venv）、JDK 25、Maven 3.9.16、pwsh 7
python -m venv .venv
.\.venv\Scripts\pip install -e .

# 1) 起 M1（默认 18085；用 pwsh 跑，PS5.1 会因 UTF-8 无 BOM 报语法错）
pwsh -NoProfile -File scripts\dev_up.ps1 -CheckOnly
pwsh -NoProfile -File scripts\dev_up.ps1

# 2) 两级验收（运行层 + 制度层）
.\.venv\Scripts\python.exe scripts\verify.py --level all

# 3) 凭据扫描
.\.venv\Scripts\python.exe scripts\touchstone.py

# 4) 交付门禁（干净树跑）
.\.venv\Scripts\python.exe scripts\delivery_gate.py --base <上一提交>

# 5) 飞书网关
.\.venv\Scripts\python.exe scripts\feishu_gateway.py start

# 6) 本地业务台（只绑 127.0.0.1:18086）
.\.venv\Scripts\python.exe scripts\console.py --no-open
```

装配到新机器见 [`docs/备用机装配步骤.md`](docs/备用机装配步骤.md)；门禁细节见 [`docs/delivery-gate.md`](docs/delivery-gate.md)；飞书触达设计见 [`docs/feishu-touch.md`](docs/feishu-touch.md)。

## 目录

```
vendor/              五份契约的只读冻结件（升级走 scripts/pull_contract.ps1）
  m1-contract/       ① run 语义（status-transitions.json 权威转移表 + 14 fixtures，18 文件）
  djt-contract/      ② dispatch ③ receipt（历史名「点将台」派单总线）
  autoloop-contract/ ④ 协议 schema ⑤ 规则校验 rules.ts + conformance 用例
scripts/             check_contract_drift / pull_contract / dev_up / verify / touchstone /
                     delivery_gate / governance / sync_public_contract / feishu_gateway
v2/bridge/           dispatch⇄run 映射 + M1 客户端（真 HTTP / resume / 幂等键）
v2/chain.py          一条链：dispatch → run → worker → 事实日志；审批闸 + 治理闸
v2/worker/           dsh headless 适配层（R6：只按 turn_end.reason.kind 判成败）
v2/approval/         ask/card 契约层 + 拦截词表 + 事项级双库
v2/governance/       三态开关/墙钟/死人开关（fail-closed）+ usage 5 字段 + 打回率
v2/touch/            飞书触达：卡片/事件映射 + 网关 + 发送 API
docs/                contract-proposal（对外提案）/ delivery-gate / 备用机装配 / feishu-touch
tests/               400 条（conformance + integration + unit；真起 M1 / 真起 headless / 真跑门禁）
```

## 运行账轮转（T17a）

飞书网关有两个**只追加**的账本，跑久了会无限长 ⇒ 都**按大小轮转**：

| 账本 | 文件 | 阈值 | 备份保留 |
|:--|:--|:--|:--|
| 去重表 | `var/feishu-events.jsonl` | 8 MB | 7 天 |
| 审批状态账 | `var/feishu-approvals.jsonl` | 2 MB | 7 天 |

- **轮转口径**：超阈值 ⇒ 改名成 `<原名>.YYYY-MM-DD.<n>.bak`，当前文件重新建空；
  超过保留期的 `.bak` 自动删掉（`--keep-days` 可调，`0` ⇒ 不删）。
- **原子**：`os.replace` 改名 ⇒ 失败时原文件**原封不动**（账本服务不因轮转失败而停摆）。
- **去重判定**：去重键**进程内缓存** ⇒ 判重是 O(1)，不每条消息读盘。
- ⚠️ **轮转后重启只判新文件**：轮转把旧键挪进了 `.bak`，**本进程内**旧键仍在内存
  （照样判重）；但**进程重启后只加载当前文件** ⇒ `.bak` 里的旧键**不再参与判重**
  （同一事件重投可能被当成新消息 —— 后果是一次重复派单，不丢数据）。

## 红线（违反即停，评审必查）

| # | 红线 |
|:--|:--|
| R1 | **不得有第二个 run 状态机**：`run.status` 只许出现在 `v2/bridge/` 与只读展示处 |
| R2 | 不得自己实现幂等 / 预算扣减 / 审计链 —— 只在 `bridge/` 里调 M1 |
| R3 | 危险动作必须经 M1 的 PEP（按 `capability_tier` 过滤 + 审批 ask/card） |
| R4 | `outcome_unknown` **禁自动重试**（副作用账本检出执行中失联 ⇒ 标 unknown + 审计） |
| R5 | skills 不得自写重试 / 自宣布超时 |
| R6 | 判 Agent 成败只许看 `turn_end.reason.kind`，**禁用「stderr 非空 = 失败」** |

机器可核：`python scripts/verify.py --level policy` 检查 R1/R2/R6 + 回执完整性 + 凭据零命中。

## 命名说明

- **对外品牌**：班底（Bandi）—— 给老板的 AI 员工经营系统。
- **本仓**：`bandi-core`（执行内核）；产品/制度仓：[`qlheric/bandi`](https://github.com/qlheric/bandi)。
- **协议层历史名**：点将台（`vendor/djt-contract` 是冻结件，改名要重拉契约 + 重生成 FREEZE，故**保留不改**）。
- 对外契约提案：[`docs/contract-proposal.md`](docs/contract-proposal.md) · 公开仓 [agent-run-semantics-contract](https://github.com/qlheric/agent-run-semantics-contract) · 回应入口 [Issue #1](https://github.com/qlheric/agent-run-semantics-contract/issues/1)。

## 凭据纪律

所有 key 只在 `G:\DSH-Home\.credentials.yaml` 与各 agent 自有位置。
**本仓的代码、日志、提交、交接件一律不写 key** —— `.gitignore` 走「先全排除再白名单」；`touchstone.py` 可机器复验。
