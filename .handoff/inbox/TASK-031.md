# TASK-031（V2；T12a）· 每日 09:00 日报卡

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 18:40 脑验收：583+2skip；dry-run 6/2/0/1/19618 与账本对得上；真发 om_x100b61ee87c8…；R2 误伤已改名修复 5/5） |
| _Boundary:_ | 新建：`v2\touch\daily.py`（聚合纯函数）、`scripts\daily_report.py`（CLI：`--once`/`--dry-run`/`--loop`）、`tests\unit\test_daily_report.py`、`.handoff\outbox\RESULT-031.md`；改：`scripts\install_autostart.ps1`（加日报启动项） |
| _Depends:_ | T11 全链真机闭环（553+2skip；M1 198）；`cards.build_daily_card` 已存在（T11a） |
| 依据 | 老板 2026-11-06 拍「日报卡做」 |

## 1. 目标（一句话）

**每天 09:00** 在飞书推一张**老板视角**的日报：昨天跑了几件、成了几件、失败几件、花了多少、今天几件等你拍板——**数字全部来自 M1 账本/治理账，取不到就写"没有数据"，绝不造数**。

## 2. 口径（先写死，免得"数不对"）

| 指标 | 来源 | 口径 |
|---|---|---|
| 总件数 | M1 run 账（窗口内 `run_created`） | 昨天 00:00–24:00（本地时区 Asia/Shanghai） |
| 成功 | `run.status == succeeded` | 终态；进行中不算 |
| 失败 | `status == failed` 且 `termination.reason != approval_denied` | 「失败」是**执行失败** |
| 被否 | `termination.reason == approval_denied` | 单独一类（老板点的取消） |
| 进行中/待拍 | `running / waiting_approval / paused / degraded` | 只报数，不猜结果 |
| 花费 | M1 `budget.used_tokens` 求和 | **token 数**；`cost_micro_usd` 无价格源 ⇒ 传 `None`（卡片不显示金额） |
| 待审批数 | `status == waiting_approval` | 今天需要老板动手的 |
| 备注 | 治理 metrics（若有 `usage_totals`） | 只做参考行，缺则省略 |

**数据来源优先级**：M1 `GET /runs/{id}`（逐个，来源=chain 事实日志里的 run_id）→ 若 M1 不可达 ⇒ 整卡**不发**，日志记 `report_skipped_m1_unreachable`（**不许发一张"全是 0"的假日报**）。

## 3. 要交付什么

### 3.1 `v2/touch/daily.py`（纯函数，可单测）
```python
@dataclass(frozen=True)
class DailyStats:
    date: str; total: int; succeeded: int; failed: int; denied: int
    pending: int; tokens: int; cost_micro_usd: int | None; notes: tuple[str, ...]

def aggregate(runs: Sequence[Mapping], *, date: str) -> DailyStats
def render_card(stats: DailyStats) -> dict        # 复用 cards.build_daily_card
```
- `aggregate` **不读网、不读盘**；非法/缺字段的 run 跳过并计入 `notes`（如 `"3 条 run 缺 status，已跳过"`）；
- `render_card` 直接把 `DailyStats` 映射成已有卡片；`cost_micro_usd` 一律 `None`（无价格源）。

### 3.2 `scripts/daily_report.py`
```bash
python scripts/daily_report.py --dry-run          # 只打印 stats + 卡片 JSON，不发
python scripts/daily_report.py --once             # 聚合 + 真发一张到 owner chat
python scripts/daily_report.py --once --date 2026-11-05
python scripts/daily_report.py --loop             # 常驻：每天 09:00 发（睡到点，非轮询）
```
- 读 `var/feishu-chain.jsonl` 拿 run_id（窗口内 `created` 行）；逐个 `GET /runs/{id}`；
- 发送用 `v2/touch/feishu_api.FeishuApi.send_card`（复用 T11b）；chat 从 `var/feishu-allow.json` 的 `allowed_chat_ids[0]`；
- **失败不重试**（日报晚 1 分钟不如发错）；`--loop` 用 `datetime` 算下一个 09:00 精确 sleep，坏时间不让进程崩；
- 日志一行 JSON：`{"ts","date","sent","total","succeeded","failed","denied","pending","tokens"}`。

### 3.3 `scripts/install_autostart.ps1`（追加日报启动项）
- 渲染 `var\daily_report.cmd`（`python scripts\daily_report.py --loop >> var\daily-report.log 2>&1`）；
- 写 Startup `bandi-daily-report.vbs`（隐藏窗口，**与网关并存**）；
- `status/uninstall` 同时覆盖两项（网关 + 日报）。

### 3.4 测试（≥10 条）
1. `aggregate` 全成功统计正确；
2. 失败/被否分开计（`approval_denied` 不算 failed）；
3. pending（running/waiting_approval）= 计数不进终态；
4. tokens 求和；`cost_micro_usd` 为 None；
5. 缺 status 的 run ⇒ 跳过 + note（**不崩**）；
6. 空 run 列表 ⇒ total=0（合法的"昨天没干活"，卡片仍可发）；
7. `render_card` 返回 `build_daily_card` 同构卡片（有 header/elements）；
8. `--dry-run` 不发卡（注入 fake api 断言 `send_card` 0 次）；
9. M1 不可达（fake client 抛错）⇒ 不发卡、返回非 0、日志含 `report_skipped_m1_unreachable`；
10. `_next_9am(now)` 纯函数：跨日/当天已过 09:00 两种情形正确（不真等）。

## 4. 判据
1. `pytest tests -q` 全绿（553+2skip 基线不许红）。
2. `--dry-run` 输出真实 stats + 卡片（贴出来，**不发**）。
3. **脑侧真机**：`--once` 真发一张到飞书（老板能看到），贴 `message_id`。
4. 安装脚本跑一次 ⇒ Startup 出现 `bandi-daily-report.vbs`（脑侧验）。
5. 契约零改动。

## 5. 纪律
先写代码再跑测试；**`--dry-run` 默认安全**；真发送只在 `--once`/`--loop`；不 commit/push/改 TASK 状态。
