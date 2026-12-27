## 交接契约（大脑侧）<!-- handoff-contract v1 · 大脑侧 -->

本项目采用「**大脑 / 手**」分工：**本 Agent 是大脑**（方案·决策·审查·规划·验收·提交），
代码执行交给 **Claude Code**（独立会话）。以下四条对本 Agent 强制生效：

1. **本 Agent 不写业务代码。** 需要动代码时，产出任务简报 `.handoff/inbox/TASK-<编号>.md`，
   交给「手」执行；自己只写简报、方案、交接文件与验收结论。
   模板与 M1 同一套：`G:\Agentwork_mvp\m1-agent-run-control-plane\.handoff\TASK模板.md`（本仓 T0 不复制副本，避免两处漂移）。
2. **简报必须含五要素**：目标 / 范围（只许动哪些文件）/ 验收判据（**可执行命令**）/ 禁区 / 回滚方式。
   范围宁小勿大 —— 一单必须能一次验收完；切不小就说明还得再拆。
3. **验收必须亲跑。** 读 `.handoff/outbox/RESULT-<编号>.md` 后，逐条对照判据**自己跑一遍**；
   通过才收，不通过就写下一号 TASK 打回。**不信回执里的「我测过了」。**
4. **一次只开一单。** 手在跑的时候，本 Agent 不写其 `_Boundary:_` 内的文件；大脑可更新 TASK 状态、验收记录与 `.handoff`（单写入者，避免两边同时改）。

> **T0 例外（已发生，留痕）**：建仓与契约 vendor 单由**大脑直接执行** —— 那时 `.handoff` 契约本身还不存在，
> 无法先派单。T1 起按上述四条走。

## 豁免清单（工具副产品不算越界）<!-- handoff-exempt v1 -->

TASK 简报里的「范围（只许动这些）」指的是**你要写的业务文件**。下列由工具/解释器**自动产生**的东西**不算越界**：

| 类 | 例 |
|---|---|
| 解释器缓存 | `__pycache__/`、`*.pyc`、`.pytest_cache/` |
| 工具自身配置 | `.git/`、`.venv/`、`.claude/`、`node_modules/` |
| 交接机制本身 | `.handoff/`、`AGENTS.md`、`CLAUDE.md` |
| 运行产物（若简报明说会产生） | 日志、构建输出、临时文件、`var/` |

**两条硬约束**：① 必须在回执里申报（没申报的算越界）；② 豁免不等于可以乱来，不许借「副产品」名义改范围外业务文件。

## 收尾与状态规则（v1.1 / v1.2 / v1.3）

- **判据命令必须能直接复制单独跑**：禁止把命令嵌进多层 shell；有截断/过滤必须标注「已截断到 N 字符」。
- **状态流转归大脑**：派单写 `待执行`，手不动状态字段；验收通过置 `已完成`，不通过置 `已打回` 并写下一号 TASK。
  **状态字段没人改 = 收尾没做完。**
- **规则改进必须与提交同批入库**：说「规则已改进」要能给出该规则文件的 `git ls-files` 行。
- **任务卡带 `_Boundary:_` 与 `_Depends:_`**：`_Boundary:_` 写具体路径（不写「相关模块」），`_Depends:_` 写依赖的单号或提交 sha。
- **验收必查边界违规**：`git diff --name-only <基线sha>..HEAD` 的集合 ⊆ `_Boundary:_`，越界即打回（哪怕代码对）。
- **续做不靠记忆**：每单记 `_Status:_` 与 `_Commit:_`；接手者先查未完成 TASK ＋ 活跃会话。

## 执行侧通道

- 手 = 当前 profile 中配置的 Claude Code 子代理；一次性执行、不能续跑，因此 TASK 简报必须自包含（目标/范围/判据/禁区/回滚 + 必要上下文）。
- 具体线路/模型/版本以 profile 与工具实测为准，不在规则里写死。
- 脑（DSH）出 TASK / 判据 / 验收 / 提交；手只写代码、跑命令、交回执。
- 验收仍由脑亲跑：完成通知不等于证据。

## V2 项目专属纪律

- **五份契约只读**（`vendor/**`）。要升级：跑 `scripts/pull_contract.ps1` 显式升级 + 重生成 `FREEZE.sha256`，
  然后在回执里贴 `check_contract_drift.py` 的 exit 0。**V2 不定义第六份契约。**
- **契约字节即身份**：`vendor/**` 在 `.gitattributes` 里标了 `-text`，禁止换行归一化 —— 否则新克隆和指纹对不上。
- **依赖只进本仓 `.venv`**：绝不 `pip install` 进 `G:\workagent1\stock-tool\backend\.venv`（生产环境）。
- **凭据零入库**：`.gitignore` 先全排除再白名单；交接件/代码/日志/git 里一律不写 key。
- **T2 是硬门**：`M1Client` 的 stub 不换成真 HTTP，不许进 T3。
- **六条红线**见 `README.md`（R1 无第二状态机 / R2 不自己实现幂等·预算·审计 / R3 危险动作走 PEP /
  R4 outcome_unknown 禁自动重试 / R5 skills 不自写重试 / **R6 判成败只看 `turn_end.reason.kind`，禁用 stderr 判失败**）。
- **真跑才算数**：回执里的「我测过了」必须配可复制命令 + 真实输出；阴性对照要能红。
- **`v3.3.0` 遗留退役留痕（2026-12-27 · 老大明确拍板 Q2=B + 方案 A）**：
  - 经老大正式授权，已完成 31 个 FDE/Portal 单测与 7 个浏览器 E2E 测试向独立零旧依赖运行时 `v2/fde/http_app.py` 迁移，并正式退役飞书旧触达包（`v2/touch/`）、旧控制台服务器与 3D 剧院前端（`v2/console/server.py`、`v2/console/console*.js`、`v2/console/index.html`）、34 个零引用老旧 `v2/console/*` 模块、56 个纯旧兼容单测、旧飞书/旧控制台脚本及 `[legacy-feishu]`（`lark-oapi`）依赖；
  - 审慎保留极简 `v2/bridge/` 与 `v2/chain.py` 契约翻译核，保障 `vendor/**` 五份只读契约、`tests/conformance/` 12/12 与 R4 `outcome_unknown` 回归校验 100% 原生完整。
  - `scripts/audit_legacy_retirement.py --check-retired-clean` 纳入防回流守卫，严禁新代码重新引入已退役模块。

---
*V2 · T0 · 2026-11-04 · 修订于 v3.3.0 (2026-12-27)*
