# TASK-061（V2；T21b）· 驾驶舱补「简报下次时间」与「待审批数」

| 项 | 值 |
|---|---|
| 状态 | 已完成（2026-11-17 全量 1372 passed / 4 skipped） |
| _Boundary:_ | 只许改：`v2/console/server.py`、`v2/console/index.html`、`tests/unit/test_console_server.py`、`docs/requirements-map.json`、模板/标准文档；不许改 M1 / 契约 / DSH/Claude/Kimi 配置 |
| _Depends:_ | 控制台 Phase 1/2（TASK-053~060）；八步门 0.1.1 |
| 八步门 | `python scripts/dev_gate.py --scope changed --base HEAD --map docs/requirements-map.json --signoff docs/signoff.json` ⇒ **全绿** |
| 依据 | Phase 1 验收缺口：状态条只有 M1/网关/日报，缺"简报调度下次时间"与"待审批数" |

## 1. 需求（R-DASH）

| id | 需求 | 落点 | 测试 |
|---|---|---|---|
| R-DASH | `/api/health` 返回简报下次运行时间（探不到 ⇒ available=false）与待审批数（探不到 ⇒ count=null，不假 0）；驾驶舱状态条显示两者 | `v2/console/server.py`（`read_brief_next_run` / `count_pending_approvals` / `_serve_health`）、`v2/console/index.html`（`loadCockpit` 状态条） | `test_read_brief_next_run_parses_last_next_line`、`test_count_pending_approvals_counts_only_waiting_approval`、`test_health_includes_brief_and_pending_approvals` |

## 2. 要改什么

1. `server.py`：新增两个只读 helper；`/api/health` 增加 `brief`、`approvals` 字段（失败返回 None/false，不伪装）。
2. `index.html`：驾驶舱状态条追加「简报调度」「待审批」两张卡；待审批 >0 进异常区。
3. `requirements-map.json`：登记 R-DASH（含 file:line + testId）。
4. `tests/unit/test_console_server.py`：3 条新测试。

## 3. 判据（贴真实输出）

1. 八步门 changed 全绿（①→⑧ exit 0）。
2. 新增 3 测试通过；`tests/unit/test_console_server.py` 全量 105 passed。
3. 全量 `pytest tests -q` 绿。
4. RESULT-061 的 L2 三件留痕表三行齐全（未执行的写清原因+替代件）。
