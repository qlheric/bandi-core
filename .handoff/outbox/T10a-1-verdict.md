# T10a-1 脑侧复核（touchstone + verify 制度层）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 20:50 |
| 结论 | **通过** |

## 我亲跑的结果
- `pytest tests -q` ⇒ **350 passed / 1 failed**——红的 `test_healthz_reports_ok` 是**跨仓过严耦合**（见下），不是本单缺陷。
- `python scripts/touchstone.py` ⇒ `命中 0 处`，**exit 0** ✓
- `python scripts/verify.py --level policy` ⇒ **5/5 项通过**，exit 0 ✓
  - R1/R2/R6 三项真实输出均 OK；RECEIPTS 15 张已完成卡交付证据在位（其中 015 用卡内点名的 `TASK-014b-verdict.md` 代替）；CREDENTIALS 零命中
- `python scripts/verify.py --level all` ⇒ **exit 3**（运行层未实现，防假绿成立）✓

## 跨仓红项（脑侧已修，记录）
M1 在 T7c 起 `/healthz` 多返回 `degraded/reconciled/side_effect_unknowns`；
V2 `test_healthz_reports_ok` 断言**精确相等** `{"ok": True}` ⇒ M1 一加字段 V2 就红。
**修正**：改成「`ok is True` + `degraded is False`」，不锁全量键集——这是跨仓契约测试的正确写法（healthz 没有冻结契约，只约束语义）。

## 两处口径（脑侧已定）
1. **`.handoff/` 默认跳过**：接受（与 `delivery_gate.py` 的 `EXEMPT_PREFIXES` 先例一致；卡片里的示例 token 会自我指涉误报）。**但我要补一个 `--include-handoff` 开关**供人工审计（并入 T10a-2）。
2. **RECEIPTS 允许"卡内点名的替代证据"**：接受——`TASK-014b-verdict.md` 明确写在 TASK-015 卡里，**点名且不静默**；否则真仓 policy 永远红。

## 手途中修掉的两个真 bug（值得表扬）
Windows 控制台 GBK 遇到 `⇒` 会**崩成 exit 1**；两个脚本都加了 `_force_utf8_stdio()`——这是真机也会犯的错，不是测试环境特有。
