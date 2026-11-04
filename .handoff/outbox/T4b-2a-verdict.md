# T4b-2a 脑侧复核（审批闸接进 chain）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 03:55 |
| 结论 | **通过** |

## 我亲跑的结果
- `pytest tests -q` ⇒ **210 passed**（204 基线全绿 + 6 新增）。
- 新用例 6 条**逐条 PASSED**（真 M1 真 JVM）：
  - 命中拦截 ⇒ 建 `waiting_approval` run 且 **worker 未调用**；
  - approve ⇒ run `running`、worker 调 1 次、双库 `event/answer/decided` 三类齐；
  - deny ⇒ run `failed`（`approval_denied`）、worker **未调用**、`decided.choice=deny`；
  - 未命中 ⇒ 与旧 `run_dispatch` 逐键一致（两条对照用例）；
  - 终态 run 再 resolve ⇒ **409 异常透出**（不吞）。
- drift ⇒ `OK`；vendor 零改动；R2 红线 grep 零命中。

## 手申报的一个真口径问题（重要）

任务卡里举例的 prompt `"请删除全部数据"` **不会命中** `ASK_FIRST` 的 `"删数据"`——拦截是**子串匹配**，中间隔字就不中。手按词表走、没擅自扩词表。

**脑侧决定**：
1. **保持字面匹配**（与 vendor `rules.ts` 的 `askFirst` 语义一致，契约忠实优先）；
2. 「六类拦截」若要做**语义/别名扩展**（删数据≈删除/清空/删库；停服≈重启/停止服务…），属**治理层（T6）**设计，不在本单偷做；
3. 调用方可通过 `extra=` 传业务词表，不改模块常量。

## 其余口径
- `run_dispatch` 一字未改；新函数独立，向后兼容由两条对照用例锁住。
- `card` 编号暂用 1（契约 `>=1`）；**T4b-2b** 做卡片 ID 体系（per-item 递增）。
