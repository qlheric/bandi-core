# RESULT-094　对应 TASK-094

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-17 |
| 结论 | 完成 |
| 基线 | `579b758`（与 TASK `_Depends:_` 一致） |

## 0. 探针与基线（先跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall
?? .handoff/inbox/TASK-094.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ git rev-parse HEAD
579b7581cbd2f891f1ff0bc3861debe8c1067fc6
```

- 改前基线测试（同一命令）：`119 passed in 3.46s`。
- 两份 `review-receipts` 未读、未改、未提交；TASK 状态未动；未 commit/push。

## 1. 改了哪些文件（全部在 Boundary 内）

| 文件 | 改动 |
|---|---|
| `v2/fde/lifecycle.py` | 新增 `lifecycle_for_phase(phase_key, *, source="event_log")`、`PHASE_TO_CUSTOMER`、`SOURCE_EVENT_LOG`，导出进 `__all__`；`lifecycle_for(stage)` 拆出共同 `_projection`，行为逐字节等价 |
| `v2/fde/api.py` | 新增 `_engagement_lifecycle(data_dir, engagement, engagement_id=None)`；`list_engagements` / `engagement_detail` 的 `lifecycle` 改为调用它；其余字段/排序/键集合不变 |
| `tests/unit/test_fde_lifecycle.py` | 增补 `lifecycle_for_phase` 4 组测试 + `__all__` 断言（旧断言未改） |
| `tests/unit/test_fde_api.py` | 增补 TASK-094 的 8 条测试（旧断言未改） |
| `.handoff/outbox/RESULT-094.md` | 本回执 |

未改：`events.py`、Portal、前端、`models.py`、`store.py`、`test_fde_events.py`（本单未动它）、settings、TASK 卡。
工具副产品申报：pytest 产生的 `__pycache__/`、`*.pyc`（已被 `.gitignore` 忽略）；一次 `_Capability_` 允许的 `.venv/Scripts/python.exe -c` 内联脚本，对 `tests/unit/test_fde_api.py` 做**一次唯一命中精确替换**（删掉我写的一条草率断言 `... or True`，`assert s.count(old)==1` 通过并打印 `replaced ok`），未新建仓内临时文件。

## 2. 关键 diff

### 2.1 lifecycle.py：`lifecycle_for_phase` 与共用组装

```python
#: 内部段 key → 客户步 key（D-043 口径，与 events.PHASE_TO_CUSTOMER 一致；TASK-094）
PHASE_TO_CUSTOMER: dict[str, str] = {
    "phase0": "requirements",
    "phase1": "requirements",
    "phase2": "poc",
    "phase3": "privatization",
    "phase4": "handover",
}
SOURCE_LEGACY_MAPPING = "legacy_stage_mapping"
SOURCE_EVENT_LOG = "event_log"
SOURCE_UNKNOWN = "unknown"

def lifecycle_for_phase(phase_key: str | None, *, source: str = SOURCE_EVENT_LOG) -> dict[str, Any]:
    if not isinstance(phase_key, str) or phase_key not in _PHASE_BY_KEY:
        return {  # 未知/None：不崩，source="unknown"
            "legacy_stage": "", "source": SOURCE_UNKNOWN,
            "internal_phase": None, "customer_step": None,
            "internal_phases": _copy_items(INTERNAL_PHASES),
            "customer_steps": _copy_items(CUSTOMER_STEPS),
            "internal_index": -1, "customer_index": -1,
        }
    step_key = PHASE_TO_CUSTOMER[phase_key]
    return _projection(phase_key, step_key, legacy_stage="", source=source)
```

- 已知 phase：`legacy_stage=""`、`source` 取传入值（默认 `"event_log"`）、`internal_phase`/`customer_step`/`internal_phases`/`customer_steps`/`internal_index`/`customer_index` 与 `lifecycle_for` 同形状；所有 dict/list 均为副本。
- `lifecycle_for(stage)` 7 个 stage 映射与 `source="legacy_stage_mapping"` 完全不变；常量仍为 tuple。

### 2.2 api.py：helper 选择「事件账 vs legacy」

```python
def _engagement_lifecycle(data_dir, engagement, engagement_id=None) -> dict[str, Any]:
    eid = engagement_id or engagement.get("engagement_id")
    if not isinstance(eid, str) or not eid.strip():
        return lifecycle_for(engagement.get("stage"))
    log_path = fde_events.event_log_path(Path(data_dir), eid)
    if not log_path.exists():
        return lifecycle_for(engagement.get("stage"))          # 无事件账 → 旧映射（不建 lock 文件）
    records = fde_events.load_events(Path(data_dir), eid)      # 存在即完整校验；空/损坏 → EventLogError 上抛
    if not records:
        return lifecycle_for(engagement.get("stage"))
    proj = fde_events.project_events(eid, records)
    return lifecycle_for_phase(proj["internal_phase"]["key"], source=SOURCE_EVENT_LOG)
```

- 接入点：`list_engagements` 每项 `"lifecycle": _engagement_lifecycle(data_dir, engagement, engagement_id)`；`engagement_detail` 顶层 `"lifecycle": _engagement_lifecycle(data_dir, engagement, engagement_id)`。
- **设计决定（待大脑知悉）**：`events.jsonl` 不存在时直接走 legacy，**不调用** `load_events`。原因：`load_events` 的 `_ledger_lock` 会在 Engagement 目录下 `os.open(..., O_CREAT)` 一个 `events.lock`——只读 API 不应产生写盘副作用；「文件不存在 ⇒ 空账」与内核语义（缺失 → `[]`）一致。文件**存在**时一律 `load_events` 完整校验：0 字节空文件、坏 JSON、篡改哈希链全部抛 `EventLogError`，fail-closed 不回退 legacy（有测试固定）。
- 损坏时 `list_engagements` 行为：**整个请求抛 `EventLogError`**（遍历到该 Engagement 时上抛，不返回部分结果），`engagement_detail` 同样抛 `EventLogError`；均已测试固定。
- `data_dir`：helper 内 `Path(data_dir)` 兜底；`event_log_path` → `store.engagement_dir` 仍做安全 id 校验。
- 无循环 import：`events.py` 不 import `api`（其 `test_module_exports_and_stdlib_only` 仍绿）；api 顶层 `from . import events as fde_events`。
- Portal `v2/portal/http_api.py` 未改（客户仍看发布快照的 legacy 映射）；已用 `test_event_log_projection_does_not_affect_portal_client_view` 验证事件推进不影响客户视图。

### 2.3 新增测试（14 条）

- `test_fde_lifecycle.py`（6）：`test_lifecycle_for_phase_mapping_per_phase`（5 参数化）、`test_lifecycle_for_phase_source_override_and_unknown`、`test_lifecycle_for_phase_returns_copies`，以及 `test_constants_order_label_short` 增补 `lifecycle_for_phase` 导出断言。
- `test_fde_api.py`（8）：`test_lifecycle_no_event_log_falls_back_to_legacy_without_side_effect`、`test_lifecycle_uses_event_log_after_phase_signoff`、`test_lifecycle_event_log_progresses_and_overrides_legacy_stage`、`test_lifecycle_empty_event_log_file_is_corrupt_not_legacy`、`test_lifecycle_tampered_event_log_fails_closed`、`test_event_log_projection_does_not_affect_portal_client_view`、`test_lifecycle_helper_is_directly_testable_on_raw_engagement`。

**修复前会红的理由**：

- `lifecycle_for_phase` 相关 4 条：修复前 `lifecycle` 模块无此属性（`AttributeError`）、`PHASE_TO_CUSTOMER`/`SOURCE_EVENT_LOG` 不存在、`__all__` 无它 → 红。
- `test_lifecycle_uses_event_log_after_phase_signoff` / `..._progresses_and_overrides_legacy_stage` / `test_lifecycle_helper_is_directly_testable_on_raw_engagement`：修复前 `api.py` 的 `lifecycle` 恒为 `lifecycle_for(stage)`，签认后 `source` 仍是 `"legacy_stage_mapping"`、`internal_phase.key` 仍是 `phase1`（stage=design）→ 断言红；`_engagement_lifecycle` 属性不存在 → 红。
- `test_lifecycle_empty_event_log_file_is_corrupt_not_legacy` / `test_lifecycle_tampered_event_log_fails_closed`：修复前 API 根本不读事件账，0 字节/篡改文件都不抛 `EventLogError` → `pytest.raises` 红。
- `test_lifecycle_no_event_log_falls_back_to_legacy_without_side_effect` / `test_event_log_projection_does_not_affect_portal_client_view` 是防退化守护（旧行为本来就该绿），不是红→绿型；前者额外固定「只读不建 `events.lock`」。
- 反向验证说明：`test_lifecycle_tampered_event_log_fails_closed` 末段自带「恢复原日志后重新变绿」断言（篡改 → `EventLogError`，恢复 → `phase2`）。

## 3. §3 验收判据真实完整输出

判据 1（bash 等价写法，被权限闸拦时的等价 `.venv/Scripts/python.exe -m pytest`）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_events.py -q -p no:cacheprovider
........................................................................ [ 54%]
.............................................................            [100%]
133 passed in 3.31s
```

判据 2：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py -q -p no:cacheprovider
........................................................................ [ 64%]
........................................                                 [100%]
112 passed in 44.97s
```

判据 3：

```
$ git status --porcelain -uall
 M tests/unit/test_fde_api.py
 M tests/unit/test_fde_lifecycle.py
 M v2/fde/api.py
 M v2/fde/lifecycle.py
?? .handoff/inbox/TASK-094.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

（`git status` 已包含本回执 `.handoff/outbox/RESULT-094.md` 的写前状态；回执落盘后新增一行未跟踪 `RESULT-094.md`，属于 Boundary。无越界。）

`git diff --stat`：

```
 tests/unit/test_fde_api.py       | 157 ++++++++++++++++++++++++++++++++++++++-
 tests/unit/test_fde_lifecycle.py |  76 +++++++++++++++++++
 v2/fde/api.py                    |  45 +++++++++--
 v2/fde/lifecycle.py              |  67 +++++++++++++----
 4 files changed, 325 insertions(+), 20 deletions(-)
```

## 4. 遗留 / 未做（按 TASK 禁区）

- 旧数据迁移、事件账进 Portal 客户快照/哈希、事件账接 Portal 审批（go_live 双签等）—— 未做，按禁区保留。
- `events.py` 未改（未发现内核 bug）。
- 回执落盘后的 `git status` 会多出 `?? .handoff/outbox/RESULT-094.md`（Boundary 内）。

## 5. 建议下一步

1. 大脑验收：只需复核 §3 两命令 + 回执 §2.2 的「`events.jsonl` 不存在不调用 `load_events`、不建 `events.lock`」决定是否认可。
2. 后续单可考虑：事件账投影输出接入 FDE UI 详情（当前 UI 已消费 `lifecycle` 自动显示）；以及是否把 `EventLogError` 映射为 API 层 500/明确错误码（当前直接上抛，由调用方 HTTP 层处理）。

## 6. 下次第一件事

跑判据 1（`133 passed`）确认验收基线，再看本回执 §2.2。
