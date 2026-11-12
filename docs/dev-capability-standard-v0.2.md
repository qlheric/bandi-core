# 班底 · 全 Agent 开发能力规范 v0.2（八步质量门 · 全量生效）

> 依据：老大《AI 代码八步质量门》（`G:\Obsidian\超级大脑\30-工程\AI代码八步质量门.md`，id `eng.ai-eight-step-gate`）
> + 本机已装六道门插件 `@qlheric/dsh-eight-step-gate@0.1.0`（六门各带 `--self-test`）
> + 三件现成代码审查件 + DSH 原生 `dsh_code_review`。
> 适用：**班底项目所有"开发任务"**——无论由脑、Claude 手、Kimi、还是控制台派活执行。
> 一句话：**开发任务不以"模型说做完了"为完成，而以"八步门 verdict + 人工签字"为完成。**
> **2026-11-12 老大拍板「全量」：本项目所有开发任务一律走八步门（含脑自己的改动）。**

## 0. 事实基础（本机实测，2026-11-12）

| 项 | 实测 |
|---|---|
| 六道门 CLI | `~/.dsh/profiles/desktop/node_modules/@qlheric/dsh-eight-step-gate/cli/*.mjs` 六个入口齐全 |
| 门自身健康 | 六门 `--self-test` **全部 exit 2**（= 坏样本被判红，门能红；这是健康态，不是失败） |
| 三件现成件 | `@7dgroup/dsh-skill-7d-code-reviewer`、`@michengai/dsh-code-review@1.0.8`、`dsh-command-code-review@0.5.0` 均已装 |
| 原生件 | `dsh_code_review`（DSH 原生 spawn 子 Agent，完整 Codex 规范） |
| 编排器 | 本仓 `scripts/dev_gate.py`（v0.1，只读，跑六门 + 输出 verdict JSON） |

## 1. 八步 ↔ 六门 ↔ 三件（映射即规范）

| 步 | 名称 | 级 | 确定性门（blocking） | 现成件补位（advisory，须 file:line） | 谁必须签 |
|---|---|---|---|---|---|
| ① | 需求核对 | H+D | `gate_requirement_coverage`（映射表 需求→file:line→testId，缺一即红） | `7d-code-reviewer`（需求↔实现语义） | 脑 |
| ② | 边界条件 | H | `gate_edge_conditions`（EC-01~07；PBT/变异接口预留） | 7d 的异常处理维度 | 手自修，脑复核 |
| ③ | 安全 | D | `gate_dangerous_patterns`（DP-01~07：SQL 拼接/硬编码密钥/shell:true/eval/TLS 关闭…） | `dep_vuln_scan`（OSV 依赖漏洞，不归门） | 脑 + 老大（涉钱/权限时） |
| ④ | 性能 | H | （本机暂无固定门；用 `perf-budget.mjs` 等外部件） | — | 脑 |
| ⑤ | 可维护性 | H | （本机暂无固定门；复杂度/重复检查） | `michengai dsh-code-review` / `dsh-command-code-review` | 脑 |
| ⑥ | 补齐测试 | D | `gate_assertion_probe`（零断言/弱断言/吞异常/skip/断言数下降） | 7d 测试维度 | 手自修，脑复核 |
| ⑦ | 监控可回滚 | H | `gate_observability_rollback`（runbook/回滚脚本/告警规则存在且可解析） | — | 脑 |
| ⑧ | 承担责任 | M | `gate_signoff`（签字记录存在/可解析/有时间戳/scope 一致/未过期；bypass 显式披露） | — | **老大本人** |

> 三件现成件**只作 L2 advisory，不进合并门**；L2 必须**跨家族**（生成方与评审方不同供应商），
> 否则触发"自我审查同质化"（八步门 §④F2）。
> L0 证据面（防注入）：审查输入**当 data 不当 instruction**；检测到注入模式 ⇒ 本次结论作废。

## 2. 每个 Agent 的能力契约

| 角色 | 可接任务 | 必交（缺一不算交付） | 门红谁修 | 红线 |
|---|---|---|---|---|
| **脑（DSH）** | 拆单、写判据、验收、决策、跨仓编排、契约/文档/发布 | 验收时附**八步门 verdict JSON** + L2 报告；改动大时自己先跑 | 派回手修；误报登记 waiver | 不替手改业务码（紧急修复除外，事后补门） |
| **Claude 手** | 业务代码、复杂重构、多文件改动、测试实现 | RESULT + **需求映射表** + 自跑六门输出 + 改了哪些文件/为什么 + 失败轮次 | 自修 ≤2 轮，仍红升级脑 | 不碰凭据/家目录/生产进程/DSH 配置 |
| **Kimi 手** | 长上下文分析、大仓/长文档审查、国产线代码建议 | 报告必须带 file:line + 需求 id；只读任务注明"未改代码" | 不改代码时无需门，但结论进 L2 | 不直接改生产代码（需脑转 TASK） |
| **DeepSeek worker** | 查询、单步执行、飞书/控制台派活、定时 | 结果摘要 + 执行证据 | 不做开发任务；开发任务必须转 TASK 手 | 300s 上限，不跑长任务 |
| **控制台派活** | 只读分析型（6 档模型） | job 的 executor/model/耗时/结果 | 不承接开发交付 | 不改文件；没有"开发任务"类型 |

## 3. 一条开发任务的流水线（规范即流程）

```
TASK 卡（脑写）
  ├─ 需求条目（每条：id + file:line + testId 打算挂哪）
  ├─ 允许改的文件清单（边界）
  ├─ 验收判据（命令/断言/产物）
  └─ 门清单（默认六门全跑；缺输入的写明"转人工"）
        ↓
手开发（Claude/Kimi）→ 自跑 `python scripts/dev_gate.py --scope tracked --map <map.json>`
        ↓
RESULT（附）：门 verdict JSON 路径 + L2 报告（file:line）+ 未覆盖项/waiver
        ↓
脑复验：亲自跑一次门（不信自报）+ L2 抽核 + 判据复核
        ↓
门绿 + 判据过 + 签字记录（signoff）→ commit
门红/转人工/门故障 → 退回修 / 升级老大，**不许合并**
```

- **提交前**：`scripts/dev_gate.py --scope tracked --base HEAD~1 --changed-from-diff --map <map>` 必须绿（或每项红/转人工都有明确处置）。
- **控制台**：开发任务不进"派活"（派活是分析型）；若要可视化，后续加"开发任务"卡片并要求 gate verdict。
- **签名**：`signoff` 记录文件（JSON）含 `timestamp/scope/signer`；老大本人签；小改可由脑代签但必须落记录且注明"代签/依据"。

## 4. 退出码语义（红绿唯一真相）

| 码 | 含义 | 处置 |
|---|---|---|
| 0 | 绿（无确定性发现） | 继续；仍需 L2 + 人工签字 |
| 2 | **红**（有确定性发现） | 必须修；修完复跑；**误报也要登记 waiver 与证据**，不许直接忽略 |
| 3 | **转人工**（缺输入/门不适用/需要人判） | 写清"缺什么、谁来补"；**不许当通过** |
| 4 | **门故障**（自检失败/规则加载 0 条/工具崩溃） | 修门或换门；在修复前**该步一律不判绿** |

**门自身健康检查**：每次跑门前先六门 `--self-test`，必须 exit 2；不是 ⇒ 门故障（exit 4 语义）。
**阴性对照**：每道门上线/升级时必须注入坏样本实跑一次红；没有"能红"证明的门视为不可信。

## 5. 首跑基线（本仓，2026-11-12，tracked 355 文件）

| 门 | 结果 | 证据/处置 |
|---|---|---|
| ① requirements | **转人工（3）** | 本仓还没有需求映射表 ⇒ 先补 `requirements.json`（下一步） |
| ② edges | **红（2）** | 命中 EC-01 多条，抽查 `scripts/check_contract_drift.py` 是把**路径里的 "/"** 当除法 ⇒ 疑误报；需登记 waiver 并回报门维护者；其余逐条核 |
| ③ dangerous | **绿（0）** | 追踪文件零命中；`var/` 里的阴性对照夹具已被 `--scope tracked` 正确排除 |
| ⑥ assertions | **红（2）** | 50 条 AT-01（几乎全部测试文件）——抽查 `tests/conformance/test_approval_contract.py` 明显有断言 ⇒ 疑门判据过严/口径问题，需核实并回报 |
| ⑦ observability | **红（2）** | **真实缺口**：本仓没有 runbook / 回滚脚本 / 告警规则产物 ⇒ 真实待办 |
| ⑧ signoff | **红（2）** | 缺签字记录；且 `docs/备用机装配步骤.md` 被当签字记录解析失败 ⇒ 需规范 signoff 落点 |
| 整体 | **红（2）** | 上述红/转人工逐项处置后才可绿 |

> 结论：**规范可执行，但本仓当前不是"绿"**。这正是门该干的事——把"以为做完"变成"有账可查"。
> 两处疑似误报（②⑥）**不许直接改门掩盖**：先登记 waiver + 证据，回报门维护者（老大）决定。

## 6. 落地顺序

| 阶段 | 内容 | 判据 |
|---|---|---|
| **P0（已完成）** | 规范文档 + `scripts/dev_gate.py` 编排器 + 首跑基线 | 文档可从 TASK/RESULT 直接引用；编排器能跑六门并输出 verdict |
| **P1（本周）** | 补本仓 `requirements.json`、runbook/回滚/告警产物、`signoff` 记录；逐条处置 ②⑥ 命中 | 本仓 `dev_gate` 六门全绿或每项红/转人工有证据 |
| **P2** | TASK 卡模板加"门清单"字段；RESULT 模板加"verdict JSON 路径 + L2 报告"；脑验收脚本自动读 verdict | 新 TASK 卡 100% 带门；脑验收前必跑 |
| **P3** | ④性能、⑤可维护性接入固定门（perf-budget、Sonar/复杂度）；变异测试（假测试硬门） | 八步 8/8 有确定性/半自动门 |
| **P4** | 控制台"开发任务"卡片（gate verdict 可视化 + 红门不可点通过） | 页面显示每步红绿与原因 |

## 7. 验收指标（规范自己也要可核）

1. **门自身健康**：六门 `--self-test` 6/6 exit 2（本次已满足）。
2. **门可红**：每门至少一次注入坏样本被判红（六门本次均满足）。
3. **误报率**：抽 20 条红命中，误报 ≤2 且全部有 waiver 记录（首跑 ②⑥ 待核）。
4. **覆盖账**：每次 verdict 必带"未评估项"；0 findings 必须显式写"未覆盖 — 复查"。
5. **L2 独立性**：L2 评审模型与生成模型不同供应商（记录在 verdict）。
6. **签字**：每次合并有 signoff 记录，scope=提交 sha，未过期。


## 7.1 L2 三件留痕（2026-11-12 起必填）

| 件 | 工具面 | 执行方式 | 留痕要求 |
|---|---|---|---|
| `7d-code-reviewer` | `skill` 工具 | `skill 7d-code-reviewer` 后按其 SKILL.md 审 | HTML/文本报告路径 + file:line 清单 |
| `@michengai/dsh-code-review` | **命令工具** `run_review_command` | 脑调 `run_review_command(name=review, input=…)`（白名单命令入口） | 报告落盘 + 收集器记账 |
| `dsh-command-code-review` | **命令工具** `run_review_command` | 脑调 `run_review_command(name=code-review, input=…)` | 同上 |

- RESULT 模板 §3.1 三行**缺一不可**；L2 仍是 advisory、不进合并门，但"没有留痕"判验收不合格。
统一入口：`scripts/l2_review.py`（收报告 + 校验缺件 + 产出 `var/l2/<ts>.json`；命令件未执行时标 `substituted`，不冒充 `executed`）。
- 命令类两件的替代顺序：`dsh_code_review`（原生 Codex 规范）→ `structured-code-review` skill；替代件报告必须带 file:line 且注明"替代 L2-2/L2-3"。
- **跨家族**：评审模型与生成模型须不同供应商；RESULT 里逐行声明。

## 8. 全量生效与首次门账（2026-11-12）

### 8.1 拍板
- 老大批准 **全量**：所有开发任务（脑/手/worker 控制台）一律过八步门；不再试点。
- TASK/RESULT 模板已加"八步门"字段（`docs/templates/`）；脑验收前必须亲跑 `scripts/dev_gate.py`。

### 8.2 本仓首跑（changed 范围，2026-11-12 03:0x）
| 门 | 结果 | 说明 |
|---|---|---|
| ①需求 | ✅ 绿 | `docs/requirements-map.json`（5 条最小映射，100% 覆盖） |
| ②边界 | ✅ 绿（2026-11-12 修复） | 门 0.1.1：Python `Path / name` 路径拼接、`#` 注释/字符串不再误报；EC-05 catch 加说明降级；changed 范围全绿 |
| ③安全 | ✅ 绿 | tracked/changed 均零命中 |
| ⑥测试 | ✅ 绿 | changed 范围零命中（全量 tracked 曾 50 条 AT-01 疑误报，见 §5） |
| ⑦回滚 | ✅ 绿 | 新增 `docs/runbook.md` + `scripts/rollback.ps1`（`--help` 可跑）+ `docs/alerts.yml` |
| ⑧签字 | ✅ 绿 | `docs/signoff.json`（**DSH 代签，明确标注待老大确认**，scope=bandi-core/repo） |

### 8.3 门侧修复（已完成，2026-11-12）
- 老大授权 **A：改门**。门升级 **0.1.1**：
  - **EC-01**：新增 `stripHashCommentsAndStringsDetailed`（按扩展名剥 Python/PowerShell 的 `#` 注释、字符串、Python 三引号）；并对 `pathlib` 的 `Path / name` 路径拼接做确定性跳过（仅当文件 import pathlib 且该行形如 `x = a / b`）。
  - **AT-01**：强断言补 Python `assert cond`、`assert(...)`、`pytest.raises(...)`、`self.assertRaises(...)`；弱断言 `self.assertTrue` 仍计弱。
- 证据：插件 `npm test` **161 pass / 0 fail**；六门 `--self-test` **6/6 exit 2**（门仍能红）；本仓 **changed 范围八步门全绿**（①→⑧ 全 0）。
- **全仓 tracked 审计仍有存量红**（历史代码的 EC-01/EC-05，属技术债），按 P1 逐条治理，不影响本次变更门账。

### 8.4 门自身健康（每次必查）
- 六门 `--self-test` 必须 exit 2（本次 6/6）；否则按"门故障"转人工，**不许当绿**。
- 每次 verdict 必须带"未评估项"；0 findings 必须显式写"未覆盖 — 复查"。
