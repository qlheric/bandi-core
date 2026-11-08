# TASK-048（V2；T17b）· chain 事实日志轮转（写者 + 两个读者一起改）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-08 22:50 脑验收：805+4skip；跨备份读 7 条 vs 老读法 0 条；17 新测试；.bak 启动加载另开 TASK-051） |
| _Boundary:_ | 改：`v2\chain.py`（写者）、`v2\touch\daily.py`（读者：chain_log 兜底）、`v2\console\server.py`（读者：列表兜底）、`tests\unit\test_fact_log_rotation.py`（新）、`tests\unit\test_daily_report.py`、`tests\unit\test_console_server.py`、`.handoff\outbox\RESULT-048.md` |
| _Depends:_ | TASK-047（`v2\touch\rotation.py` 已提供 `rotate_if_needed`） |
| 依据 | 审查待办 3：chain 事实日志只追加、整体读取；长跑线性变慢 |

## 1. 目标
`feishu-chain.jsonl` 超过阈值自动轮转（按日期归档），**日报/控制台的兜底读取仍能覆盖近 7 天**，不因轮转丢历史。

## 2. 要改什么

### 2.1 写者（`v2\chain.py`）
- 每次追加事实日志前调用 `rotation.rotate_if_needed(fact_log, max_bytes=16MB, keep_days=7)`；
- 轮转命名：`feishu-chain.jsonl.YYYY-MM-DD.<n>.bak`（与 TASK-047 同规则）；
- **不许**因轮转失败丢当条记录（失败就继续写原文件并打 warning）。

### 2.2 读者（日报 `daily.py`、控制台 `server.py`）
- 新增共用读取函数（放 `v2\touch\rotation.py` 或 `v2\chain.py`）：`read_fact_log_lines(path, keep_days=7, now=None) -> list[dict]`：
  - 读当前文件 + 匹配 `path.name + ".*.bak"` 且日期在 `keep_days` 内的备份；
  - 按文件日期（旧→新）+ 行序拼接；坏行跳过；
- 日报 `chain_log` 兜底、控制台列表兜底都改用它；
- 测试：轮转后（当前文件新 + 备份旧）读到的历史完整、顺序正确、超 7 天的备份不被读。

## 3. 判据
1. `pytest tests -q` 全绿（基线 758+4skip，TASK-047 后可能更多）。
2. 新增测试 ≥8 条：轮转触发、失败不丢记录、读跨文件顺序、7 天过滤、坏行跳过、并发追加不崩（简单顺序模拟即可）。
3. 真机 dry-run：`daily_report.py --dry-run --source chain --date <昨天>` 仍能拿到昨天 run 数（贴输出）。
4. 契约零改动。

## 4. 纪律
先写代码再跑测试；轮转参数写常量并注释"为什么 16MB/7 天"；不 commit/push/改 TASK 状态。
