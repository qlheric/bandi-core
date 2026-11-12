# L2-2 · /review 执行报告（run_review_command）

> 命令 ID：cd1a63a5-5977-4b4a-8c50-00bd35dc0ba0

已完成初审：我阅读了提交变更（git show 8877d9c，13 个文件、server.py 67 行、index.html 18 行、测试 66 行），并用 `.venv` 跑了新增的 3 条用例（`-k` 选中 3 passed，未跑全量）；另外按接口实际启动服务复现了一次失败路径。

## [P1] `/api/health` 在没装 tzdata 的解释器上整个 500

[v2/console/server.py:551–559](v2/console/server.py#L551-L559)

`read_brief_next_run` 直接 `ZoneInfo("Asia/Shanghai")`，而 `_serve_health`（server.py:1180–1196）没有任何兜底；`zoneinfo.ZoneInfoNotFoundError` 继承 `KeyError` 而非 `ValueError`，第 555 行的 `except ValueError` 抓不住它，异常会穿出 `_serve_health`。我用本机系统 python（无 tzdata，`python scripts\console.py` 正是 README/Tauri README 里写的第一种起法）起服务实测：`GET /api/health` ⇒ `500 {"error": "…ZoneInfoNotFoundError: 'No time zone found with key Asia/Shanghai'"}`，整份健康载荷（M1/网关/日报 + 新增 brief/approvals）全丢，状态条只剩「探不到」，新加的两张卡永远不出现。仓库对这件事已有明确口径和现成兜底——`v2/domain/tz.py` 的 `zone()` + `ZoneUnavailable`（`v2/touch/daily.py:611` 就这么用），本提交绕开了；另外第 550 行注释写「用本机时区」，实际是写死 +08，机器不在该区时 `stale` 判断与显示时间都会错。建议改用 `zone(...)`（或 `datetime.now().astimezone()`）并把整段包进 `try/except Exception` 走 `available=False`。

## [P3] `count_pending_approvals` 的 `data_dir` 默认值按 CWD 解析，会静默假 0

[v2/console/server.py:564–569](v2/console/server.py#L564-L569)

`data_dir` 缺省时退到 `Path("var")`（相对进程 CWD）。从仓根以外目录调用、或以后有人漏传参数，会读到空账本 ⇒ 返回 `count: 0` 而非 None，恰好违反本函数「探不到不假 0」的约定。目前只有 `approvals_summary` 一处调用且总是传参，但这是个公开 helper（测试也直接调），建议改成必填参数或无参时用 app 的 `data_dir`。

## [P3] 「待审批」卡副标题口径写错，且完全忽略 `errors`

[v2/console/index.html:1673–1682](v2/console/index.html#L1673-L1682)

`sub: "M1 口径；区里可能更多"` 与实际口径不符：这个数来自 `count_pending_approvals` → `approvals.list_pending`，与下方待审批区（server.py:1457）是**同一个函数、同一 data_dir/client**（本地账 ∪ M1、按 run_id 去重），正常情况两处必然相等，不存在「区里更多」。更要紧的是前端只用 `ap.count`、对 `ap.errors` 一字不显示：M1 探不到但本地有卡时，server.py:572–577 返回的是一个确定数字（本地下界），页面上却显示成完整的「N 条」，与「探不到不伪装」的口径不符。建议副标题改成真实口径（如「本地+M1；30 秒缓存」），并在 `ap.errors` 非空时把卡片降级成「未知/部分」。

## [P3] health 用例的断言太弱，锁不住值

[tests/unit/test_console_server.py:2364](tests/unit/test_console_server.py#L2364)

这里用 `FakeM1()`（`list_runs` 返回 `None`），approvals 必然是 `{"count": None, "errors": [...]}`，`assert "count" in payload["approvals"]` 对任何实现都成立——即便 `approvals_summary` 恒返回 `{"count": None}` 也不会红，新增字段里最关键的并集计数只由另一条 helper 用例保。建议换成 `FakeM1(listed=[{"run_id": "run_a", "status": "waiting_approval"}])` 并断言 `payload["approvals"]["count"] == 1`，顺带断言 `brief` 里 `stale` 字段存在。

---

**总体结论**：不建议按现状收单——`/api/health` 在无 tzdata 解释器（含本机默认 `python`）下会整条挂掉，属于本提交新引入、可复现的失败路径；其余三处是口径/文案与测试强度问题，改动量都很小。功能主逻辑（取最后一条 next run、按 run_id 去重的并集计数、探不到回 None、驾驶舱两张卡）本身是对的，3 条新用例也确实通过。评分 **7/10**。
