# L2 三件留痕 · 入口与用法（TASK-062）

## 是什么

`scripts/l2_review.py` 是 **L2 三件留痕的唯一入口**：收报告、校验缺件、产出机器可读账，
供 RESULT §3.1 和八步门验收引用。它**只读、不执行命令、不改被审项目**。

## 三条路

**2026-11-13 起：脑可直接执行 `/review`、`/code-review`** —— DSH 插件 `@qlheric/dsh-review-command`
注册了工具 `run_review_command`（白名单两条命令，走 `ctx.commands.execute`）。
命令返回结算结果；审查报告会由命令异步 followup 回会话，脑把报告落盘后仍用本收集器记账。

| 件 | 怎么跑 | 入口 |
|---|---|---|
| L2-1 `7d-code-reviewer` | 脑加载 skill 后按 SKILL.md 审，产出 md/html | `--seven-d <报告>` |
| L2-2 `@michengai/dsh-code-review` | 脑调 `run_review_command(name=review, input=...)`；报告 followup 回会话后落盘 | `--review <文件>` |
| L2-3 `dsh-command-code-review` | 脑调 `run_review_command(name=code-review, input=...)`；报告 followup 回会话后落盘 | `--code-review <文件>` |

> 命令执行已打通（`run_review_command` → `commands.execute`）；本收集器仍只负责“收 + 校验 + 记账”，不冒充执行。
> 若插件未装/被禁用，回退：老大在 DSH 会话发命令，输出存文件后指进来。

## 命令

```powershell
# 三件齐全
python scripts/l2_review.py --base HEAD `
  --seven-d docs/reviews/2026-11-13-l2-7d.md `
  --review docs/reviews/2026-11-13-l2-kimi.md `
  --code-review docs/reviews/2026-11-13-l2-independent.md

# 命令件没跑：用替代件（会标 status=substituted，不再冒充 executed）
python scripts/l2_review.py --base HEAD `
  --seven-d docs/reviews/2026-11-13-l2-7d.md `
  --review-substitute docs/reviews/2026-11-13-l2-kimi.md `
  --code-review-substitute docs/reviews/2026-11-13-l2-independent.md

# 连替代件都没有：默认允许“写原因 ⇒ not_run”（在账）；不写原因 ⇒ exit 2
python scripts/l2_review.py --base HEAD --seven-d ... `
  --review-reason "命令入口不可用，本轮未发" `
  --code-review-reason "命令入口不可用，本轮未发"

# --strict：每件都必须有报告或替代件（只写原因不够）⇒ 缺件 exit 2
python scripts/l2_review.py --strict --base HEAD --seven-d ... `
  --review-substitute ... --code-review-substitute ...
```

退出码：`0` 账齐（executed/substituted，或已写原因的 not_run）；`2` 缺件且无原因 / `--strict` 下缺报告或替代件 / `--out` 指向输入报告（不许当通过）。

## 与 RESULT 的关系

RESULT §3.1 三行**必须**来自这份账（或逐行等价）；账路径写进 RESULT 的 `L2 三件留痕` 字段。
L2 仍是 advisory、不进合并门；但“没有留痕”本身判验收不合格。
