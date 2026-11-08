# TASK-051（V2；T17c）· 去重表 `.bak` 启动加载（封掉"重启后重复派单"口子）+ 轮转阈值可配

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-09 00:15 脑验收：89 定向测试绿；`start --help` 三参数；`_seen_keys` 走 `read_jsonl_with_backups`；全量待跑） |
| _Boundary:_ | 改：`v2\touch\rotation.py`（读侧辅助）、`v2\touch\gateway.py`（启动加载 + 轮转参数）、`scripts\feishu_gateway.py`（CLI 开关）、`tests\unit\test_touch_rotation.py`、`tests\unit\test_touch_gateway.py`、`.handoff\outbox\RESULT-051.md` |
| _Depends:_ | TASK-047（内存化+轮转）、TASK-048（chain 轮转 + `read_fact_log_lines`） |
| 依据 | 脑侧复核 TASK-047 判定：轮转后重启只读当前文件 ⇒ `.bak` 旧键不参与判重 ⇒ 同一事件重投**可能多派一次单**；去重表存在的唯一理由就是防这个 |

## 1. 目标
**重启也不丢判重**：`Gateway` 首次加载去重集合时，把 `keep_days` 内所有 `.bak` 一并读入；审批账的"pending 扫描"同样覆盖备份；轮转阈值可用 CLI 调整。

## 2. 要改什么

### 2.1 `v2\touch\rotation.py` 读侧辅助
- `read_jsonl_with_backups(path, *, keep_days, now, key_fn=None) -> list[dict]`：
  - 读当前文件 + 匹配 `<name>.*.bak` 且文件名日期在 `keep_days` 内的备份（旧→新）；
  - 去重键按 `key_fn`（默认 `record.get("key")`）合并，后写覆盖前写（同 key 只留最新一条）；
  - 坏行跳过；**文件不存在 ⇒ 空列表**；
- 单测：跨备份合并、窗口过滤、坏行、同名 key 后者胜。

### 2.2 `gateway.py`
- `_seen_keys()` 改为启动时一次性 `read_jsonl_with_backups(dedupe_path, keep_days=self._keep_days)` 建 set；
- `_pending_approvals()`（提醒线程扫描）同样跨备份读；
- 新增构造参数 `keep_days`（默认 7）与 `dedupe_max_bytes`（默认 8MB）、`approval_max_bytes`（默认 2MB）；
- 断言：`.bak` 内的旧键在**新进程**里也能判重（测试直接构造两个 `Gateway` 实例模拟重启）。

### 2.3 `scripts\feishu_gateway.py`
- `start` 新增 `--keep-days`、`--dedupe-max-mb`、`--approval-max-mb`（默认 7 / 8 / 2），启动摘要打印三行。

## 3. 判据
1. `pytest tests -q` 全绿（基线 805+4skip）。
2. 新增测试 ≥8 条，逐条贴名；其中**必须**有：轮转 → 新 Gateway 实例 → 旧键判重命中（模拟重启）。
3. `feishu_gateway.py --help` 含三个新参数（贴输出）。
4. 契约零改动。

## 4. 纪律
先写代码再跑测试；不改去重/审批语义；不 commit/push/改 TASK 状态。
