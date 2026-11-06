# TASK-041（V2；T14a）· 日报数据源改造（M1 `GET /runs` 优先，chain 日志兜底）+ `--help` 编码修复

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-07 03:55 脑验收：新测试全绿；GBK --help exit 0；真机 dry-run 退回 chain 且标口径；删冗余 403 用例一条） |
| _Boundary:_ | 改：`v2\bridge\m1_client.py`、`v2\touch\daily.py`、`scripts\daily_report.py`、`scripts\feishu_gateway.py`（仅 help/编码）、`tests\unit\test_m1_client_list_runs.py`（新）、`tests\unit\test_daily_report.py`、`.handoff\outbox\RESULT-041.md` |
| _Depends:_ | T13-3c（642+4skip+1 已知漂移红）；M1 侧 `GET /runs` 列表接口**尚未实现**（本单先做客户端与兜底，接口落地后自动启用） |
| 依据 | 日报"3 条 run 在 M1 里查不到"根因：只靠 chain 日志 + 逐 run GET；M1 重启后老 run 404；`feishu_gateway.py --help` 在 GBK 终端崩溃（既有问题） |

## 1. 目标
日报**优先从 M1 账本取数**（一次列表调用），拿不到时**自动退回** chain 日志；`--help` 不再崩。

## 2. 要改什么

### 2.1 `m1_client.py`：新增 `list_runs(*, since_ms=None, limit=200)`
- `GET {base}/runs?limit=…&since=…`（`since_ms` epoch 毫秒；无参则不带）；
- 返回 `list[dict]`（run 快照）；
- **接口不存在（404）或响应形状不符 ⇒ 返回 `None`**（不是空列表！空列表会被误读成"昨天没干活"）；
- 非 404 错误 ⇒ 抛既有 `M1ClientError`；
- 测试（fake transport）：正常列表/带 since/limit 边界/404 返回 None/形状不符返回 None/5xx 抛错。

### 2.2 日报数据源抽象
- `daily.py` 新增 `load_runs(*, date, m1_client, fact_log) -> tuple[list[dict], str]`：返回 `(runs, source)`，`source ∈ {"m1_list","chain_log"}`；
- 优先 `m1_client.list_runs(since=<当天 00:00 毫秒>, limit=500)`；返回 `None`（接口没有）或抛错 ⇒ **退回 chain 日志**逐 run GET（现状逻辑）；
- 返回的 run 用 `_date_of_ts` 按 run 的 `created_at`（缺失则用 `ts_ms`/`created_ts`）落窗口过滤；
- **`source=="chain_log"` 时卡片 notes 追加一行**：`（本日数据取自任务日志，M1 账本不可用）`——让人知道口径。
- 测试：两条 source 路径、过滤、source 行、M1 不可用时不发假日报（沿用 T12a 规则）。

### 2.3 `scripts\daily_report.py`
- `--source auto|m1|chain`（默认 auto）；`auto` = 先 M1 后兜底；
- 日志 JSON 加 `source` 字段。

### 2.4 `--help` 编码修复
- `feishu_gateway.py`（以及同目录同类 CLI 若同样崩）：入口处确保 stdout/stderr 用 UTF-8 且 `errors="replace"`（Windows GBK 控制台不再抛 `UnicodeEncodeError`）；
- 测试：以 `PYTHONIOENCODING=gbk` 跑 `--help` ⇒ 退出码 0、不抛异常（可用 subprocess + 环境变量断言）。

## 3. 判据
1. `pytest tests -q` ⇒ 只允许既有那条漂移红（`test_get_run_returns_contract_shaped_snapshot`，T13-3 修）；其余全绿。
2. 新增测试 ≥10 条，逐条贴名与结果。
3. `--source m1` 在接口不存在时（当前 M1）⇒ 自动退回 chain 且日志 `source="chain_log"`，日报照发不假。
4. `PYTHONIOENCODING=gbk python scripts\feishu_gateway.py --help` ⇒ exit 0。
5. 契约零改动。

## 4. 纪律
先写代码再跑测试；**404 ≠ 空列表**（这条是核心语义，测试要钉住）；不 commit/push/改 TASK 状态。
