**dispatch（点将台：工作流契约）⇄ run（M1：可靠性契约）之间的翻译层。**

# Agentwork V2

事件进来 → 自动派给 agent → 干完有证据 → 危险动作问人 → 代码经门禁上线，且**崩了能续、重复不会扣两次钱**。

## 真正要造的只有三块（其余明确不做）

| # | 要造的 | 为什么已有资产替代不了 |
|:--|:--|:--|
| ① 翻译层 | `dispatch` ⇄ `run` 映射 + `M1Client` + 状态收敛 | 点将台是文件队列、无常驻状态；M1 是单 run 语义 |
| ② CI 门禁 | draft 快检 → 审查 → 检查 → 合并 → 灰度 → 健康 → 回滚 | 点将台只派活、不管代码上线；M1 也不管 |
| ③ 跨 run 调度 | 排队 / 并发池 / 优先级 / 死信重放 | M1 明确不做跨 run 资源治理；点将台文件队列无并发控制 |

**不做**：agent 框架、编排引擎、trace/eval 平台、通用 AI 网关、多租户配额、**第二个 run 状态机**、Web 仪表盘（初期）。

## 现在到哪了

**T0 已完成**：仓库骨架、五份契约进 `vendor/` 且有 sha256 指纹、`M1Client` stub、conformance 测试。
**还没接** M1 真 HTTP、还没接 dsh headless worker。

施工顺序与每单判据的**唯一权威**是交接件：
`G:\Obsidian\AI_Project_Memory\03-Knowledge\2026-11-04-会话交接-新V2开发-START-HERE-dsh.md`（§五 十单表）。
**纪律：一次只开一单，上一单验收通过才开下一单。**

## 目录

```
vendor/           五份契约的只读冻结件（不许就地改；升级走 scripts/pull_contract.ps1）
  m1-contract/     ① run 语义（M1，17 文件含正/负 fixtures）
  djt-contract/    ② dispatch ③ receipt（点将台派单总线）
  autoloop-contract/ ④ 协议 schema ⑤ 规则校验 rules.ts + conformance 用例
  FREEZE.sha256    逐文件 sha256 指纹
scripts/
  check_contract_drift.py  漂移检查（exit 0 一致 / exit 2 漂移）
  pull_contract.ps1        显式升级契约（唯一合法变更入口）
  dev_up.ps1               一键起 M1 + V2（T0 仅骨架，不伪造成功）
  verify.py                两级验收（T10 填；现在故意 exit 3，防假绿）
v2/
  bridge/client.py         M1 控制面客户端 —— T0 是 stub，T2 换真 HTTP（硬门）
  bridge/mapping.py        dispatch ⇄ run 的可执行映射（字段映射见施工方案，不在此重复）
  store/db.py              SQLite WAL 连接骨架
tests/conformance/         契约一致性：M1 正/负样本 + autoloop event 正/负对照
```

## 怎么跑

```powershell
# 1) 契约漂移（只读校验，无第三方依赖）
python scripts/check_contract_drift.py

# 2) 契约一致性测试（需要 jsonschema + pytest；用本仓 .venv，别污染别的仓的 venv）
.\.venv\Scripts\python.exe -m pytest tests/conformance -q

# 3) stub 冒烟
python -c "from v2.bridge.client import M1Client; print(M1Client().get_run('x'))"
```

> 判据命令、期望输出与"阴性对照"以交接件 §4.4 为准；本文件只是索引。

## 红线（违反即停，代码评审必查）

| # | 红线 |
|:--|:--|
| R1 | **不得有第二个 run 状态机**：`run.status` 只许出现在 `v2/bridge/` 与只读展示处 |
| R2 | 不得自己实现幂等 / 预算扣减 / 审计链 —— 这三件事只许在 `bridge/` 的注释里（调用 M1） |
| R3 | 危险动作必须经 M1 的 PEP（T4 判据：6 类 + 1 未知动作全判对） |
| R4 | `outcome_unknown` **禁自动重试** |
| R5 | skills 不得自写重试 / 自宣布超时 |
| R6 | 判 Agent 成败只许看 `turn_end.reason.kind`，**禁用「stderr 非空 = 失败」** |

## 凭据纪律

所有 key 只在 `G:\DSH-Home\.credentials.yaml` 与各 agent 自有位置。
**本仓的代码、日志、提交、交接件一律不写 key** —— `.gitignore` 用「先全排除再白名单」强制这一点。
