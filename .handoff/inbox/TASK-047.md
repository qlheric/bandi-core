# TASK-047（V2；T17a）· 运行账治理：去重表内存化 + 按日轮转 + 控制台健康缓存

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-08 22:20 脑验收：788+4skip；10k 键 26ms/0 次读盘；缓存 3 次只探 1 次；.bak 重启加载并入 TASK-048） |
| _Boundary:_ | 改：`v2\touch\gateway.py`（去重/审批账读写）、`v2\console\server.py`（健康探测缓存）、新增 `v2\touch\rotation.py`（轮转工具）、`scripts\feishu_gateway.py`（可加 `--keep-days` 配置）、测试 `tests\unit\test_touch_gateway.py`、`tests\unit\test_touch_rotation.py`（新）、`tests\unit\test_console_server.py`、`.handoff\outbox\RESULT-047.md` |
| _Depends:_ | T13-3c（审批账）、T16a（控制台）、代码审查 2026-11-08 待办 2/3 |
| 依据 | 审查待办：`_seen_keys()` 每条消息读全文件（O(n)）；去重表/审批账只追加无轮转；控制台每 10s 起一次 PowerShell 探进程（~10s） |

## 1. 目标
长期跑不越来越慢：去重判定 O(1) 内存命中；运行账按日轮转且有上限；控制台健康探测 30 秒缓存。

## 2. 要改什么

### 2.1 `v2\touch\rotation.py`（新，纯函数 + 少量 IO）
- `rotate_if_needed(path, *, max_bytes, keep_days, now)`：
  - 超过 `max_bytes` ⇒ 把当前文件改名 `<name>.YYYY-MM-DD.<n>.bak`（同秒冲突加序号）并新建空文件；
  - 清理 `keep_days` 之前的 `.bak`；
  - 返回 `RotateResult(rotated: bool, backup: Path|None, pruned: list[Path])`；
- **原子**：先复制截断/改名，失败不破坏原文件；
- 测试：超限轮转、未超限不动、清理旧备份、坏路径不崩。

### 2.2 `gateway.py` 去重表内存化
- `Gateway` 增加进程内 `self._seen: set[str] | None`；首次判重时**一次性**加载 JSONL 到集合，之后 O(1) 查询；
- `_append_keys` 追加写后同步更新内存集合（含 fsync 不变）；
- 每次追加前调用 `rotation.rotate_if_needed(dedupe_path, max_bytes=8MB, keep_days=7)`；
- 测试：内存命中不重复读盘（monkeypatch `read_text` 计数）、新键立即生效、轮转后仍能判重（读新文件+旧 .bak？——**要求**：轮转后旧键不丢，加载时读当前文件即可，旧键已在内存集合里；进程重启后旧 .bak 不再加载，需在 README 注明"轮转后重启只判新文件"）；坏行跳过不崩。

### 2.3 审批账轮转
- `_record_approval_pending` / `_record_approval_decided` 追加前同样轮转（`max_bytes=2MB, keep_days=7`）。

### 2.4 控制台健康缓存
- `probe_processes()` 结果缓存 30 秒（时间源可注入）；`/api/health` 命中缓存时不起 PowerShell；
- 响应里带 `cached: true/false` 与 `age_s`；
- 测试：连续两次调用只探测一次（计数）、超 30 秒重新探测、探测失败也缓存（避免每 10 秒重试打爆）。

## 3. 判据
1. `pytest tests -q` 全绿（基线 758+4skip，不许红）。
2. 新增测试 ≥12 条，逐条贴名。
3. 10,000 条去重键模拟：加载后单次判重不读盘（计数 0），总耗时 <100ms（贴数字）。
4. 控制台：页面 10 秒轮询 3 次 ⇒ 只探测 1 次（贴计数）。
5. 契约零改动。

## 4. 纪律
先写代码再跑测试；不改业务语义（去重/审批判定不变）；不 commit/push/改 TASK 状态；回执写清：内存化前后对比、轮转策略参数、缓存证据。
