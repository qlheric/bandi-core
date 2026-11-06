# T13-3c 脑侧复核（结果卡耗时/用量 + 审批超时提醒）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-07 03:10 |
| 结论 | **通过；唯一红灯是既有契约漂移，T13-3 修** |

## 我亲跑的证据
- 新测试 `tests/unit/test_touch_result_metrics.py` ⇒ **24 passed**。
- 全量 `pytest tests -q` ⇒ **642 passed + 4 skipped + 1 failed**。
- 那条红 = `tests/integration/test_m1_client_http.py::test_get_run_returns_contract_shaped_snapshot`：**V2 `vendor/` 仍是旧契约，M1 已升 v0.3/0.4** ⇒ 契约漂移检测在报警——**这是正确行为**，等 T13-3 同步 vendor 后自然绿。手 `git stash` 回退验证同一红，判定正确。
- `.gitignore` L44 已有 `var/` ⇒ 新审批状态文件自动不入库，**无需改**。

## 两处拍板
1. **审批"过期"阈值 24 小时**：接受（自定参数，默认 24h，可调；不阻塞）。
2. **`--help` 在 GBK 终端崩溃**：既有问题，另记（V2 小修，非本单）。

## 设计确认
`tokens` 取 `budget.used_tokens`，**为 0/缺失一律传 None、不显示**——这条我特别认：显示"用量 0 tokens"会误导老板以为没花钱。
