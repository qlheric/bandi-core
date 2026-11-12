# TASK-XXX（<仓>；<编号>）· <一句话目标>

| 项 | 值 |
|---|---|
| 状态 | 待执行 |
| _Boundary:_ | 只许改：<文件/目录清单>；不许改：vendor/、契约、DSH/Claude/Kimi 配置 |
| _Depends:_ | <前置单/提交> |
| 八步门 | **必过**（`python scripts/dev_gate.py --scope changed --base <ref> --map docs/requirements-map.json --signoff docs/signoff.json`） |

## 1. 需求（每条：id + 落点 + 测试 id）
| id | 需求 | file:line | testId |
|---|---|---|---|
| R-… | … | … | … |

## 2. 要改什么
…

## 3. 判据（贴真实输出）
1. 八步门 verdict：无红；红/转人工逐条写处置。
2. L2 三件留痕（**必填三行**）：`7d-code-reviewer` skill / `@michengai/dsh-code-review` 的 `/review` / `dsh-command-code-review` 的 `/code-review`；未执行写原因+替代件。
3. 全量测试绿（基线 <N>）。

## 4. 纪律
不改凭据/配置；不 commit/push/改 TASK 状态；回执写 RESULT-XXX.md。
