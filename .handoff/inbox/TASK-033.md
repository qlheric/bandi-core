# TASK-033（V2；T12c）· 日报卡改成人话（备注区封杀技术错误/JSON）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 19:40 脑验收：604+3skip；卡面改人话；真机 om_x100b61efd9bc…；待老板目视确认） |
| _Boundary:_ | 改：`v2\touch\daily.py`、`v2\touch\cards.py`（仅 `build_daily_card`）、`tests\unit\test_daily_report.py`、`tests\unit\test_touch_cards.py`、`.handoff\outbox\RESULT-033.md` |
| _Depends:_ | T12a（日报已真发；老板真机截图确认问题） |
| 依据 | 老板 2026-11-06 18:55 截图：卡片渲染正常，但备注区是 `M1ClientError: GET http://127.0.0.1:18085/... ⇒ HTTP 404: {"error":...}` 一串技术 JSON ⇒ **"这不是汇报，是日志"** |

## 1. 目标（一句话）

日报卡上**只允许出现老板能读懂的人话**；技术细节（URL、异常类名、JSON、run_id 列表）**一律进日志文件**，不许上卡。

## 2. 要改什么

### 2.1 `daily.py`：备注改为「分类计数 + 人话」
- 原 notes（每条带异常文本）⇒ 改为**聚合后的短句**，最多 3 行、每行 ≤ 80 字：
  - 查不到的 run **按原因归类**，只报数与性质：
    - `HTTP 404` ⇒ `一条历史记录已不在账本里（M1 重启过），未计入分类：3 条`
    - 其他连接错误 ⇒ `M1 暂时连不上，有 N 条没查到（不计入分类）`
  - **禁止**出现：`http://`、`M1ClientError`、`{"`、`run_` 前缀长 id、`Traceback`；
- 完整明细（run_id / 错误原文）只写 `var/daily-report.log`（一行 JSON 已有，可再加 `details` 字段）。

### 2.2 `cards.build_daily_card`：可读性
- 新增可选参数 `tokens: int | None = None`；给了就加一行 `用量：19,618 tokens`（千分位；`cost_micro_usd` 仍为 None ⇒ 不出现金额）；
- 正文改成三行短句（老板视角）：
  ```
  昨天共派：6 件
  成功 2 · 失败 0 · 你否掉 1
  待你拍板：0
  ```
- 标题：`班底日报 · 2026-11-06`（不再只是「日报 2026-11-06」）；
- `notes` 走 note 灰字，最多 3 行。

### 2.3 测试（≥8 条）
1. 有 3 条 404 ⇒ notes 恰好 1 条、含「3 条」、**不含** `http`/`M1ClientError`/`{"`/`run_`；
2. 1 条连接错误 ⇒ notes 含「连不上」且不含异常原文；
3. notes 总数 ≤3、每行 ≤80 字；
4. `tokens=19618` ⇒ 卡片文本含「19,618 tokens」；
5. `tokens=None` ⇒ 不出现「tokens」字样；
6. 卡片标题含「班底日报」；
7. `cost_micro_usd=None` ⇒ 不出现金额/`cost`；
8. 空 notes ⇒ 不渲染 note element。

## 3. 判据
1. `pytest tests -q` 全绿（583+2skip 基线不许红）。
2. ≥8 条逐条贴名与结果。
3. **真机**：`daily_report.py --once --date 2026-11-06` 重发一张 ⇒ 老板截图确认「一眼是人话」；贴 `message_id`。
4. 细节明细确实在 `var/daily-report.log`（贴一行）。
5. 契约零改动。

## 4. 纪律
先写代码再跑测试；**卡片文本红线：URL/异常/JSON/长 id 一律不许上卡**（测试要钉住）；不 commit/push/改 TASK 状态。
