# RESULT-061（V2；T21b）· 驾驶舱补「简报下次时间」与「待审批数」

| 项 | 值 |
|---|---|
| 状态 | 已完成（待脑验收） |
| 八步门 verdict | `var/gates/t21b-final2.json`（overall=0；①→⑧ 全 exit 0） |
| L2 三件留痕 | 见 §3.1（**三行全部 executed**；账：`var/l2/2026-11-13-executed.json`） |
| 测试 | `tests/unit/test_console_server.py` **105 passed**（含 3 条新用例）；全量 `pytest tests -q` **1211 passed + 4 skipped**（L2 收尾轮前；收尾后只重跑 console 105） |
| 未覆盖/waiver | 无 waiver；两条 L2 命令件不可达，已用替代件留痕 |

## 1. 改了什么（文件 + 为什么）

| 文件 | 改动 | 为什么 |
|---|---|---|
| `v2/console/server.py` | `read_brief_next_run` / `count_pending_approvals` / `approvals_summary`（30s 缓存）；`/api/health` 增 `brief`、`approvals` | Phase 1 缺口：状态条看不到简报下次时间与待审批数 |
| `v2/console/index.html` | 状态条加「简报调度」（已排/已过期/未知）与「待审批」（条数，>0 进异常区） | 让老板一眼看到两件事 |
| `tests/unit/test_console_server.py` | 3 条新测试（解析/并集计数/health 字段）+ 失败分支断言 | 探不到不假 0、过期能红 |
| `docs/requirements-map.json` | 登记 R-DASH（3 个 file:line + testId） | 八步门①需求覆盖 |
| `docs/templates/*`、`docs/dev-capability-standard-v0.2.md` | L2 三件留痕列为 RESULT/TASK 必填 | 本次步骤 1 |

## 2. 判据证据（真实输出）

- 八步门（changed；7 文件）⇒ **GREEN（exit 0）**，①→⑧ 全 0。
- `pytest tests/unit/test_console_server.py -q` ⇒ **105 passed in 50.54s**。
- `pytest tests -q` ⇒ **1211 passed, 4 skipped**（L2 收尾轮前跑）。
- L2 发现并修复：`None→0`、并集口径、stale 过期、时区显式、测试弱断言、R-DASH refs。

## 3. 八步门逐门结果

| 门 | exit | 结论 | 处置 |
|---|---|---|---|
| ①需求 | 0 | 绿 | R-DASH 覆盖 6/6 |
| ②边界 | 0 | 绿 | 门 0.1.1 修掉 pathlib 路径拼接误报后无红 |
| ③安全 | 0 | 绿 | 零命中 |
| ⑥测试 | 0 | 绿 | 3 条新用例 + 失败分支 |
| ⑦回滚 | 0 | 绿 | runbook/rollback/alerts 在 |
| ⑧签字 | 0 | 绿 | `docs/signoff.json`（DSH 代签，标注待老大确认） |

## 3.1 L2 三件留痕（必填）

| # | 件 | 执行方式 | 结果 | 报告/记录（file:line 或路径） | 与生成手不同供应商 |
|---|---|---|---|---|---|
| L2-1 | `7d-code-reviewer`（skill） | `skill 7d-code-reviewer` 后人工按 SKILL 审 | **已执行** | `docs/reviews/2026-11-13-l2-7d.md` + `.html`；8/10；发现 health 轮询重、`+08` 硬编码、refs 行号 | **是**（Claude Opus 5.5） |
| L2-2 | `@michengai/dsh-code-review`（`/review`） | `run_review_command(name=review)` | **已执行**（commandId `cmd-a631e3ff-4`） | `docs/reviews/2026-11-13-l2-review-executed.md`（发现 P1 tzdata 500 + 3 条；P1 已修） | **是**（原生子 Agent） |
| L2-3 | `dsh-command-code-review`（`/code-review`） | `run_review_command(name=code-review)` | **已执行**（commandId `cmd-a631e3ff-5`；工作流由执行代理顺序跑完，delegation depth=0 已披露） | `docs/reviews/2026-11-13-l2-code-review-executed.md`（9 条：1 major + 4 minor + 4 nit；major/2 minors 已修） | **是**（Codex 规范） |

> 命令入口：`run_review_command`（插件 `@qlheric/dsh-review-command` v0.1.6）已装并由本单实测。
> L2 实测发现：`/review` 的 P1（无 tzdata 时 `/api/health` 500）已修（`134550b`）；`/code-review` 的 major（M1 探不到时计数静默降级）与 stale 假过期、缓存无锁、注释错位、data_dir 必填已修。
> 保留：#5 同一份 M1 列表每轮拉两次、#7 brief 未知原因文案——下一单处理。

## 4. 纪律声明

未改 DSH/Claude/Kimi 配置；未动 M1/契约；未 commit/push（由脑在验收后提交）；token 未落盘。
