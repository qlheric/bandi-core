# RESULT-011　对应：TASK-011（T5b · 门禁收口批次 + 完整八步真跑）

## 1. 交付物
- `scripts/delivery_gate.py`：`scope` 步制度文件豁免 + 豁免列表输出
- `tests/integration/test_delivery_gate.py`：封闭化 + 豁免覆盖用例
- `docs/delivery-gate.md`：豁免与 `docs/` 入库说明修正
- 本卡 + 本回执

## 2. 自动化测试
（真实输出见 §3 门禁的 `tests` 步；全量 223 passed）

## 3. 完整八步门禁真实输出

**第一趟（提交前，脏树，`--base 12a8f1d`）**：

```text
[OK  ] scope     6 个变更文件：3 个落在 TASK-011 的 _Boundary:_ 内；已豁免（制度/单据） 3 个：.handoff/inbox/TASK-011.md、.handoff/outbox/RESULT-010.md、.handoff/outbox/RESULT-011.md
[OK  ] contract  check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致
[OK  ] secrets   5 个变更文件未命中敏感信息模式
[OK  ] tests     pytest exit 0；摘要：223 passed（175.7s）
[OK  ] m1        mvn clean test exit 0；Tests run 48, Failures 0, Errors 0（9.4s）
[OK  ] docs      最新已完成卡 TASK-011 的回执在
[FAIL] rollback  工作树里已跟踪文件有未提交改动 ⇒ git revert 覆盖不到它们
[OK  ] verdict   verdict 已汇总
[结果] status=failure  sha=12a8f1d07c6b  base=12a8f1d
退出码 2
```

**判读**：`rollback` 步红是**正确行为**——工作树有未提交改动时不能承诺"可整体回滚"。这正是门禁要求的"读回真状态"：先提交，再对干净树跑第二趟。

**第二趟（提交后，干净树，`--base 12a8f1d`）**：

```text
[OK  ] scope     6 个变更文件：3 个落在 TASK-011 的 _Boundary:_ 内；已豁免 3 个（.handoff/…）
[OK  ] contract  check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致
[OK  ] secrets   5 个变更文件未命中敏感信息模式
[OK  ] tests     pytest exit 0；摘要：223 passed（198.1s）
[OK  ] m1        mvn clean test exit 0；Tests run 48, Failures 0, Errors 0（9.5s）
[OK  ] docs      最新已完成卡 TASK-011 的回执在
[OK  ] rollback  base 12a8f1d 是合法对象，已跟踪文件工作树干净；命令：git revert 12a8f1d
[OK  ] verdict   verdict 已汇总
[提示] docs：交接件 mtime 早于最后一次提交（提示，不计 fail）
[结果] status=success  sha=7011a618ee6e  base=12a8f1d
退出码 0
```

**结论**：八步全过，`status=success`，verdict 落 `var/delivery/7011a618ee6e.json`。

## 4. 契约
`check_contract_drift.py` ⇒ exit 0（FREEZE 34 文件一致），vendor 零改动。

## 5. 边界与遗留
- `scope` 只看得见 git 跟踪面；gitignore 挡住的仓根文件抓不到（已写进 `docs/delivery-gate.md`「已知边界」）。
- `var/` 下留了 3 个阴性对照脚本（未入库，ignored）；需要时删。

## 6. 下次接着做什么
T6（治理：总开关/墙钟/死人开关/成本 usage 5 字段/打回率），建议拆 T6a 治理状态文件 + T6b 真实墙钟/成本采集。
