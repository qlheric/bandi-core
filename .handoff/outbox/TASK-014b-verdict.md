# TASK-014b 脑侧复核（`resolve_approval` 接治理）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 15:20 |
| 结论 | **通过** |

## 过程如实记录（重要）
- 手在**代码与测试写完、回执未写**时被中断（我误杀了一个残留 claude 进程，导致其会话提前结束）。
- 现场核查：`py_compile` 通过、`v2/chain.py` 已含 `governor/governance_dir` 参数、6 条测试已写。
- **收尾由脑侧代跑**：全量 pytest、drift、逐条用例；**回执 `RESULT-015.md` 未由手产出**（本 verdict 代替，如实标注）。

## 我亲跑的结果
- `pytest tests -q` ⇒ **323 passed**（317 基线 + 6 新增）。
- drift ⇒ `OK`（FREEZE 34 文件一致）。
- 6 条逐条 PASSED：
  1. 无心跳 ⇒ `GovernanceBlocked` 且 **run 仍 `waiting_approval`**（resume 未发出）✓
  2. switch=off ⇒ 同上 ✓
  3. 心跳+on ⇒ approve 放行、run `running`、worker 调 1 次、usage 落账 ✓
  4. 空 usage 不记 ✓
  5. 不传 governor ⇒ 旧行为一致 ✓
  6. **deny 不被治理拦**（deny 不会启动新工作，只是结束审批 ⇒ 允许）✓

## 口径（脑侧确认）
- 治理闸门只拦「approve + 有 worker」这条会**启动新工作**的路径；**deny 放行**是刻意的：治理关停时，人工否决/收尾仍应生效（fail-safe 方向）。
- worker 真跑仍计墙钟、记 usage（空不记、cost null），与 T6b-2 同口径。

## 待办
- 手被打断的教训：**杀进程前先确认它属于哪个 job**（我这次误杀导致一单半途）。已记入交接件。
