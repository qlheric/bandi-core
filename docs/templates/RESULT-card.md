# RESULT-XXX（<仓>；<编号>）· <一句话结论>

| 项 | 值 |
|---|---|
| 状态 | 已完成（待脑验收） |
| 八步门 verdict | `var/gates/<ts>.json`（overall=<0/2/3>；逐门贴 exit） |
| L2 三件留痕 | 见下方 §3.1（**三件逐条必填**：7d / michengai `/review` / command `/code-review`；未执行必须写原因+替代件） |
| 测试 | <N> passed + <M> skipped（命令） |
| 未覆盖/waiver | <逐条：规则号 + 证据 + 处置> |

## 1. 改了什么（文件 + 为什么）
## 2. 判据证据（真实输出）
## 3. 八步门逐门结果
| 门 | exit | 结论 | 处置 |
|---|---|---|---|
| ①需求 | | | |
| ②边界 | | | |
| ③安全 | | | |
| ⑥测试 | | | |
| ⑦回滚 | | | |
| ⑧签字 | | | |

## 3.1 L2 三件留痕（**必填，三行都要有**）

| # | 件 | 执行方式 | 结果 | 报告/记录（file:line 或路径） | 与生成手不同供应商 |
|---|---|---|---|---|---|
| L2-1 | `7d-code-reviewer`（skill） | `skill 7d-code-reviewer` | 已执行/未执行+原因 | <报告路径或 findings> | 是/否 |
| L2-2 | `@michengai/dsh-code-review`（`/review`） | `run_review_command(name=review)` | 已执行/未执行+原因 | <报告路径> | 是/否 |
| L2-3 | `dsh-command-code-review`（`/code-review`） | `run_review_command(name=code-review)` | 已执行/未执行+原因 | <报告路径> | 是/否 |

> 规则：**三行缺一不可**；未执行的必须写清"为什么（工具面不可达/会话命令需人工）+ 用了哪件替代（附替代件报告）"。
> L2 只作 advisory，**不进合并门**；但"没有留痕"本身就是门不合格。

## 4. 纪律声明
未改 DSH/Claude/Kimi 配置；未 commit/push；token 未落盘。
