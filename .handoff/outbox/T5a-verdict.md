# T5a 脑侧复核（交付门禁脚本骨架）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 05:15 |
| 结论 | **通过**（两处失败是**我自己的未提交改动**造成的，已定位，非手缺陷） |

## 1. 我亲跑发现并定位的一件事

第一次全量跑：**2 failed**（`test_all_pass_subset_exits_zero_and_writes_verdict`、`test_same_head_twice_is_idempotent`）。
排查：**是我把 `.gitignore` 改了还没提交** ⇒ `scope` 步把它判成「越界文件」⇒ 门禁自己红、这两条用例依赖干净树。
⇒ **不是手的缺陷，是"门禁在脏树上本来就该红"的正确表现**。提交后再跑即绿（见 §3）。

## 2. 我独立验的阴性对照

- **secrets 真能红**：我在 `scripts/` 放一个含 `sk-` + 36 位假 token 的探针 ⇒
  `[FAIL] secrets 命中 1 处疑似敏感信息（只报位置，不回显内容）：scripts/_tmp_secret_probe.py:2 [openai-style-key]`，**exit 2，且输出里没有 token 原文**；
- **删掉探针即回绿**：`[OK] secrets 9 个变更文件未命中敏感信息模式`，exit 0；
- 失败时 `verdict` 仍写盘（`status=failure`），符合"失败留证据"的要求。

## 3. 提交后复跑结果

（见本条下面：全量 `pytest` 与 `--only scope,contract,secrets,docs` 的真实输出）

## 4. 手申报的三件事与脑侧口径

1. **`docs/` 被 `.gitignore` 白名单挡住**：脑侧已加 `!docs/**`（白名单第 26 行后），`docs/delivery-gate.md` 随本次提交入库。
2. **`docs` 步状态口径**：接受手的处理——TASK 状态判「已完成」会与判据 2 死锁 ⇒ 降为提示；`--strict-docs` 供交付时用。
3. **`scope` 豁免 `vendor/` 与 `.handoff/inbox/`**：接受——`vendor/` 由 drift 精确管，`.handoff/inbox/` 是脑侧单据。

## 5. 两个坑（已入回执，值得记）

- **回执自己会被 secrets 步扫到**：在回执里原文抄私钥块标记 ⇒ 门禁红。改回执措辞、不改扫描器（扫描器没错）。
- **gitignore 挡住的越界文件，`git status` 看不到** ⇒ 门禁抓不到。这是白名单模式的固有盲区，**已知并记录**；后续若要补，用 `git status --ignored` 单独探。
