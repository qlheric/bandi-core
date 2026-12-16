# RESULT-095　对应 TASK-095

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-17 |
| 结论 | 完成 |
| 基线 | `7641de8`（与 TASK `_Depends:_` 一致） |

## 0. 探针与基线（先跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall
?? .handoff/inbox/TASK-095.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ git log --oneline -3
7641de8 docs(handoff): 记录下一阶段首段交付
75af7cd docs(handoff): 验收 TASK-094
7591e20 feat(fde): TASK-094 事件账投影接入 FDE API lifecycle
```

- 改前基线测试（判据 2 同一命令）：`137 passed in 2.91s`。
- 两份 `review-receipts` 未读、未改、未提交；TASK 卡未改；未 commit/push；未调其它 agent。
- 工具副产品申报：pytest 产生的 `__pycache__/`、`*.pyc`（已被 `.gitignore` 忽略）；
  仓外临时目录 `C:/Users/38628/AppData/Local/Temp/fde_rec_095`（用于真跑 CLI，跑完已删，`exists: False`）；
  一次内联 `.venv/Scripts/python.exe -c` 脚本在仓外临时目录准备数据并调用 CLI 取退出码，未在仓内新建临时文件。

## 1. 改了哪些文件（全部在 Boundary 内）

| 文件 | 改动 |
|---|---|
| `v2/fde/event_reconcile.py` | **新增**（377 行）：`EventReconcileError(code, message)`、`scan_legacy_evidence`、`reconcile_engagement`、`REPORT_FIELDS`；`__all__` 导出前三者；仅 `json`/`pathlib`/`typing` + 相对导入 `events`/`models`/`store`/`lifecycle` |
| `scripts/fde_event_reconcile.py` | **新增**（135 行）：只读 CLI，`--data-dir`（默认 `<repo>/var`）/`--engagement`（必填）/`--json`/`--strict`/`--help`；exit 0/1/2，stderr 无 traceback |
| `tests/unit/test_fde_event_reconcile.py` | **新增**（684 行，36 条测试）：覆盖无事件账/一致/各类差异/坏旧文件/坏事件账/未知 engagement/路径穿越/只读确定性/形状阴性对照/CLI/静态导入 |
| `docs/fde-event-ledger-kernel.md` | **增补**第 9 节「只读对账 / 迁移预检（TASK-095）」（+79 行，纯追加，原文 0 改动；`git diff --stat` 仅 `79 insertions(+)`） |
| `.handoff/outbox/RESULT-095.md` | 本回执 |

未改：`events.py`、`store.py`、`models.py`、`api.py`、`lifecycle.py`、Portal、前端、旧测试、settings、TASK 卡、`review-receipts`。

## 2. 关键规则与 diff

### 2.1 `v2/fde/event_reconcile.py`

- **Engagement 校验**：`_resolve_engagement` 复用 `fde_store.engagement_dir` + `fde_store.load_engagement`；
  非法 id / 不存在 / `engagement.json` 损坏 → `EventReconcileError("not_found", ...)`，不建任何目录/文件。
- **无事件账**：`event_log_path(...).exists() == False` → 不调用 `events.load_events`（测试用 `monkeypatch`
  把它换成一调用就 `AssertionError` 的函数固定）；`event_log_present=False`、`event_count=0`、
  `event_phase=None`、`phase_comparable=False`、`phase_mismatch=None`、`event_evidence={}`；
  `status="no_event_log"`、`clean=False`、`migration_required=True`（无旧证据也固定如此）。
- **有事件账**：`records = events.load_events(...)`（0 字节/坏 JSON/非 UTF-8/篡改 → `EventLogError`
  原样上抛，不吞、不 fallback）；`projection = events.project_events(clean, records)`；
  `event_phase = projection["internal_phase"]["key"]`；`phase_comparable=True`；
  `phase_mismatch = legacy_phase != event_phase`；`event_evidence = projection.get("evidence") or {}`。
- **旧阶段**：`legacy_phase = lifecycle_for(engagement.stage)["internal_phase"]["key"]`。
- **旧 Evidence 扫描** `scan_legacy_evidence(data_dir, eid) -> (dict, errors)`：
  - 目录 `<data_dir>/fde/engagements/<eid>/evidence/*.json` 不存在 → `({}, [])`；只读 `*.json`；
  - 每个文件读原始字节 → UTF-8 解码 + `json.loads(..., object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)`；
  - 错误类别（收集进 `legacy_errors: [{"file": <文件名>, "error": <类别>}]`，不抛不崩）：
    `io_error` / `bad_json` / `not_object` / `invalid_evidence`（缺必填/未知字段/字段非法/空 ac_ids）/
    `engagement_mismatch`（`engagement_id` ≠ 目标）/ `filename_mismatch`（文件名 ≠ `<evidence_id>.json`）/
    `duplicate_id`（防御性：按文件名排序先到者保留，后者进 errors；正常目录扫描文件名=id 时不会触发，
    由内部 `_scan_evidence_paths([a/ev-dup.json, b/ev-dup.json], "e1")` 测试固定）；
  - 必填 `evidence_id/engagement_id/ac_ids/kind/ref`，可选 `sha256/invalidated_by/visibility/created_at`；
    缺 `visibility` 默认 `internal`；并额外走 `models.Evidence(...)` 构造做等价校验（不落盘）；
  - 归一化：`{"ac_ids": list, "kind", "ref", "sha256", "visibility", "valid": not bool(invalidated_by), "invalidated_by": str}`。
- **证据比较** `_compare_evidence`：
  - `only_in_legacy = sorted(legacy_ids - event_ids)`、`only_in_events = sorted(event_ids - legacy_ids)`；
  - 共有 id 逐字段比较 `_COMPARED_FIELDS = ("ac_ids","kind","ref","sha256","visibility","valid","invalidated_by")`：
    `ac_ids` 按 list 顺序比较；`invalidated_by` 两边 `None` 归一为 `""` 后比较原始字符串
    （两边都空一致；都失效且作废人相同一致；旧失效事件有效则 `valid`+`invalidated_by` 都列差异）；
    有差异 → `field_mismatches[evidence_id] = sorted(字段名)`，无差异不出现。
- **status/clean/migration_required**：有日志时 `has_diff = phase_mismatch or only_in_legacy or only_in_events
  or field_mismatches or legacy_errors` → 有差异 `mismatch/False/True`，否则 `consistent/True/False`。
- **报告字段**（顺序固定 `REPORT_FIELDS`）：`engagement_id, event_log_present, event_count, legacy_stage,
  legacy_phase, event_phase, phase_comparable, phase_mismatch, legacy_evidence_count, event_evidence_count,
  only_in_legacy, only_in_events, field_mismatches, legacy_errors, status, clean, migration_required,
  summary{only_in_legacy, only_in_events, field_mismatches, legacy_errors}`；每次返回全新 dict，JSON 可序列化。

### 2.2 `scripts/fde_event_reconcile.py`

- `build_parser()` + `main(argv=None) -> int`；`_ensure_utf8_console()`；仅 import `argparse/json/sys/pathlib/typing` + `v2.fde.*`。
- `--json` 打印 `json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)`；否则中文摘要
  （状态/阶段/only_*/field_mismatches/legacy_errors 计数，不打印证据正文）。
- exit：正常 0；`--strict` 且 `not report["clean"]` → 1；`EventReconcileError` / `EventLogError` / 其它异常 →
  stderr 一行含错误码（如 `错误：not_found: ...`、`错误：事件账不可用 corrupt_log: ...`）、exit 2、无 traceback；
  argparse 参数错误/`--help` 沿用 `SystemExit.code`（缺必填 → 2，`--help` → 0）。

### 2.3 `docs/fde-event-ledger-kernel.md`

只追加第 9 节（9.1 用途 / 9.2 行为与比较规则 / 9.3 CLI 用法 / 9.4 只读边界与后续关系），
保留原 §1–§8 逐字不动。

## 3. 验收判据真实输出

### 判据 1：新对账测试

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_event_reconcile.py -q -p no:cacheprovider
....................................                                     [100%]
36 passed in 7.03s
```

### 判据 1 前置：「修复前会红」证据

实现文件尚未创建时跑了同一条命令（测试先落盘、TDD 红）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_event_reconcile.py -q -p no:cacheprovider
ERROR collecting tests/unit/test_fde_event_reconcile.py
ImportError: cannot import name 'event_reconcile' from 'v2.fde' (G:\Agentwork_v2\v2\fde\__init__.py)
1 error in 0.16s
```

（红因：`v2/fde/event_reconcile.py`、`scripts/fde_event_reconcile.py` 尚未存在；实现落盘后再跑变绿，见判据 1。）

### 判据 2：事件账/FDE 回归

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_events.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider
........................................................................ [ 52%]
.................................................................        [100%]
137 passed in 4.41s
```

### 判据 3：边界与卫生

```
$ git status --porcelain -uall
 M docs/fde-event-ledger-kernel.md
?? .handoff/inbox/TASK-095.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_event_reconcile.py
?? tests/unit/test_fde_event_reconcile.py
?? v2/fde/event_reconcile.py
```

（仅 Boundary 新增/修改文件 + 既有未跟踪 `review-receipts` 与 TASK 卡；回执写入后多出 `.handoff/outbox/RESULT-095.md`，属豁免清单。）

### 真跑 CLI（仓外临时目录，跑完已删）

准备：`.venv/Scripts/python.exe -c "... store.save_engagement / save_evidence ..." "C:/Users/38628/AppData/Local/Temp/fde_rec_095"`
（e1 stage=discovery，ev-1，无事件账）→ `seeded C:\Users\38628\AppData\Local\Temp\fde_rec_095`。

```
$ .venv/Scripts/python.exe scripts/fde_event_reconcile.py --data-dir "C:/Users/38628/AppData/Local/Temp/fde_rec_095" --engagement e1
事件账对账（只读）engagement: e1
状态: no_event_log
事件账存在: false，事件数: 0
旧阶段: discovery → phase1；事件阶段: （无事件账）；阶段可比较: false；阶段不一致: False
旧证据数: 1，事件证据数: 0
only_in_legacy: 1
only_in_events: 0
field_mismatches: 0
legacy_errors: 0
clean: false；migration_required: true
```

```
$ .venv/Scripts/python.exe scripts/fde_event_reconcile.py --data-dir "C:/Users/38628/AppData/Local/Temp/fde_rec_095" --engagement e1 --json
{
  "clean": false,
  "engagement_id": "e1",
  "event_count": 0,
  "event_evidence_count": 0,
  "event_log_present": false,
  "event_phase": null,
  "field_mismatches": {},
  "legacy_errors": [],
  "legacy_evidence_count": 1,
  "legacy_phase": "phase1",
  "legacy_stage": "discovery",
  "migration_required": true,
  "only_in_events": [],
  "only_in_legacy": [
    "ev-1"
  ],
  "phase_comparable": false,
  "phase_mismatch": null,
  "status": "no_event_log",
  "summary": {
    "field_mismatches": 0,
    "legacy_errors": 0,
    "only_in_events": 0,
    "only_in_legacy": 1
  }
}
```

退出码实测（同一内联脚本 subprocess 调 CLI，UTF-8 解码；输出经 `strip()` 截断至 300 字符）：

```
== strict exit= 1
STDOUT: 事件账对账（只读）engagement: e1 | 状态: no_event_log | ... | clean: false；migration_required: true
STDERR:
== bad exit= 2
STDOUT:
STDERR: 错误：not_found: engagement 不存在或数据非法
```

临时目录文件清单（证明无事件账时不创建 `events.jsonl` / `events.lock`）：

```
FILES: ['fde', 'fde/engagements', 'fde/engagements/e1', 'fde/engagements/e1/engagement.json',
        'fde/engagements/e1/evidence', 'fde/engagements/e1/evidence/ev-1.json']
```

清理：`shutil.rmtree(...)` → `exists: False`。

（注：Git Bash 下直接运行中文输出时控制台代码页非 UTF-8 会乱码；CLI 已带 `_ensure_utf8_console()`，
pytest 内 `redirect_stdout` 与 `-X utf8` 子进程均为正常 UTF-8 中文。）

## 4. 只读 / 遗留边界

- 只读：无事件账时不调用 `load_events`、不建 `events.jsonl`/`events.lock`；有事件账时文件集合与字节
  前后不变（测试 `_snapshot` 断言）；不调用 save/write、不迁移/修复任何数据；报告只返回/打印到 stdout。
- 事件账损坏（0 字节/坏 JSON/非 UTF-8/篡改）→ `EventLogError` 原样上抛，CLI exit 2 无 traceback；
  `EventReconcileError` 与 `EventLogError` 互相独立（测试断言 `not isinstance(..., EventReconcileError)`）。
- 未改 `events.py`/`store.py`/`models.py`/`api.py`/Portal/前端/旧测试；旧断言未改。
- 遗留：`legacy_errors` 的 `file` 只给文件名（不含相对路径）；`duplicate_id` 在正常目录扫描下不可达
  （文件名必须等于 id），保留为防御性分支并由内部 helper 测试固定；未做迁移本身、未写检查点锚定。
- 需要拍板：无。

## 5. 下次接着做什么（第一件事）

先由大脑验收本单并决定是否按 `report["status"]` 进入迁移设计（§8）：
对 `no_event_log` 的 Engagement 生成迁移基线事件（首个 `signoff.recorded` / `evidence.recorded`），
对 `mismatch` 的逐项人工确认 `field_mismatches` / `legacy_errors`；之后再谈 Portal 写入事件账。
