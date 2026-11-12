# L2-3 替代件 · 独立上下文复审（同家族，非跨家族）

> 用途：`dsh-command-code-review` 的 `/code-review` 是**交互会话命令**，agent 工具面无命令入口 ⇒ 本文件是替代件。
> 审查者：DSH 子代理（DeepSeek，独立上下文）—— **同家族**，独立性低于跨家族件，仅作 advisory。
> 时间：2026-11-13 00:50 左右；审查范围：`v2/console/server.py`、`v2/console/index.html`、`tests/unit/test_console_server.py`、`docs/requirements-map.json`。

## 结论

评分 6/10。无严重级；4 条中等、2 条轻微。**其中 4 条已在收尾轮修复**（见下）。

## 发现与处置

| # | 级别 | 位置 | 问题 | 处置 |
|---|---|---|---|---|
| 1 | 中等 | `server.py:551`、测试 `2311/2346` | 时区依赖进程 TZ；测试写死 `+08:00`，UTC 下 2 条红 | **已修**：显式 `ZoneInfo("Asia/Shanghai")`，测试在任何 TZ 通过 |
| 2 | 中等 | `server.py:564`、`approvals.py:102/306` | 待审批数只数 M1、limit 100；与"待审批区"（本地∪M1、limit 200）不一致；`0` 会假绿 | **已修**：复用 `approvals.list_pending` 并集；`items=[] 且 errors` ⇒ `count=None`（不假 0） |
| 3 | 中等 | `server.py:546-554`、`index.html:1669` | "已排"不看过没过期；循环死了仍绿 | **已修**：`next_run_at < now` ⇒ `stale=true`，页面显示「已过期」 |
| 4 | 中等 | 测试 `2300-2347` | 健康用例只断言 `"count" in`，对 None/0 都通过；缺 `list_runs=None`、空列表、无 next run 行用例 | **已修**：补 4 类失败分支断言（None/空/坏/过期） |
| 5 | 轻微 | `server.py:543`、`1183` | brief 每次全量读；`/healthz` 每次仍打；魔法数 30 | **部分修**：缓存 TTL 复用 `PROBE_CACHE_TTL_S`；`/healthz` 探测为既有行为，记技术债 |
| 6 | 轻微 | `requirements-map.json:75` | R-DASH 只锚 brief，未锚 count/approvals | **已修**：refs 扩到 brief 函数、health 字段、页面卡片 |

## 未修（明确记录）

- `/api/health` 每次仍打一次 M1 `/healthz`（既有设计，30 秒进程探测缓存管的是 PowerShell 探测，不管 M1 HTTP）；如要省，把 M1 探测也并入缓存。
- `loop.log` 取"文本最后一条"而非"时间最新一条"；日志轮转/乱序时可能取旧行。当前 loop.log 为追加式，风险低。
