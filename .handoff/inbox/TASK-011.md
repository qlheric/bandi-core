# TASK-011（V2；= **T5b**）· 门禁收口批次 + 完整八步真跑

| 项 | 值 |
|---|---|
| 状态 | 已完成 |
| _Boundary:_ | `scripts\delivery_gate.py`、`tests\integration\test_delivery_gate.py`、`docs\delivery-gate.md`、`.handoff\**` |
| _Depends:_ | TASK-009（T5a 门禁骨架）· TASK-010（T5a-1 封闭化，223 测试绿） |
| 执行者 | **脑侧自执行**（本卡 = 批次交付单，非手派单） |
| 依据 | 交接件 §五 T5「CI 八步门禁」；`docs/delivery-gate.md` |

## 1. 本批次交付内容

1. `delivery_gate.py`：`scope` 步加**制度文件豁免**（`.gitignore`/`.gitattributes` 按名、`vendor/`、`.handoff/`），且在 detail **列出被豁免文件**；
2. `test_delivery_gate.py`：两条依赖真仓的用例改为**临时 git 仓自证**（封闭化）；新增豁免覆盖用例；
3. `docs/delivery-gate.md`：修正过时的豁免描述与 `docs/` 入库说明（`!docs/**` 已加）；
4. 本卡 + `RESULT-011.md` = 本次交付的**单据与真实门禁输出**。

## 2. 验收方式（就是 T5 的交付证据）

用门禁**自己跑自己**：以 `--base 12a8f1d`（本批次开始前的提交）跑完整八步：

```bash
python scripts/delivery_gate.py --base 12a8f1d
```

期望：八步全 `[OK]`、`status=success`、verdict 写入 `var/delivery/<HEAD前12>.json`。

## 3. 判据

| # | 期望 |
|---|---|
| 1 | `pytest tests -q` 全绿（223） |
| 2 | 完整八步门禁 exit 0（**提交前**在脏树上跑一次 + **提交后**在干净树上再跑一次，两次都贴真实输出） |
| 3 | 契约漂移 exit 0（FREEZE 34 文件一致） |
| 4 | 批次提交后 `git status` 干净、`V2` 已推送 |
| 5 | 交接件刷新：T5 ✅、进度 6/10、下一单 T6 |

## 4. 已知边界（写进门禁文档，不阻断）
- `scope` 只看得见 git 跟踪面；被 `.gitignore` 挡住的仓根文件抓不到（白名单制度固有盲区，已记）。
- `m1` 步真跑 maven 但不跑真 headless（避免烧 token）。
