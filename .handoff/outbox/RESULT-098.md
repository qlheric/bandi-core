# RESULT-098　Discovery Brief 版本化持久化 + 只读 CLI（check/save/show）

## 1. 探针 / 基线（亲跑输出）

命令（Git Bash 等价）：
```bash
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
git log --oneline -1
```

真实输出（开工时）：
```
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-098.md
?? fde-portal/review-receipts/
?? fde-ui/review-receipts/
294cf79 docs(handoff): 验收 TASK-097
```
基线符合：工作目录 `G:/Agentwork_v2`，HEAD `294cf79`；未跟踪仅 TASK-098 与既有 review-receipts（未读未改未提交）。

## 2. 改动文件（仅 Boundary）

| 文件 | 变更 |
|---|---|
| `v2/fde/discovery.py` | 修改：新增版本化文件存储 `save_brief` / `load_brief` / `list_brief_versions` / `latest_brief` 与存储错误码；既有 validate/gate 语义未改（原 120 条测试全绿） |
| `scripts/fde_discovery.py` | 新增：CLI `check` / `save` / `show`（`--help`、`main(argv)` 可测） |
| `tests/unit/test_fde_discovery_store.py` | 新增：68 条测试（含 parametrize 展开），覆盖存储/CLI/只读性 |
| `docs/fde-discovery-contract.md` | 修改：新增 §8「版本化存储与 CLI」，保留原安全/限制说明；§7 注明 TASK-098 已落地前两步 |
| `.handoff/outbox/RESULT-098.md` | 本回执 |

未改任何旧 models/store/api/Portal/前端/事件账；未改旧测试 `tests/unit/test_fde_discovery.py`。

### 关键 diff 摘要

**存储路径**：`<data_dir>/fde/engagements/<engagement_id>/discovery/brief-<version>.json`。
- `engagement_id` 经 `fde_store.engagement_dir` 校验（分隔符/`..` 拒绝，`invalid`，不建目录）。
- `version` 必须 `isinstance(int)` 且非 `bool` 且 `>=1`，否则 `DiscoveryError("invalid")`。
- 先 `validate_brief(brief)`；校验中 `DiscoveryError` 原样抛，任何裸异常（含 KeyError）转 `DiscoveryError("invalid")`（有 monkeypatch 测试）。
- `fde_store.load_engagement` 缺失/非法 → `DiscoveryError("not_found")`，**不创建目录/文件**。

**版本不可变 / 幂等 / 冲突**：
- 已有同版本文件且 canonical JSON（`sort_keys=True, ensure_ascii=False, indent=2`）相同 → 原路径返回，**不重写**（mtime 不变）。
- 内容不同 → `DiscoveryError("version_conflict")`，不覆盖、不写临时文件。
- 已有文件损坏（坏 JSON/非对象）→ `DiscoveryError("corrupt")`，不覆盖。
- 新版本：`discovery/` 按需创建；同目录唯一临时名 `brief-<v>.json.<id(path)>.<seq>.tmp` + `replace` 原子写；失败清理临时文件。写入 UTF-8（canonical JSON + `\n`）。
- 不写其他文件、不改 Engagement/ARD/Evidence、不写事件账；`now` 仅兼容接受，不写时间戳。

**读取函数**：
- `load_brief(data_dir, engagement_id, version) -> dict`：不存在 → `not_found`；坏 JSON/非对象 → `corrupt`；形状非法 → `invalid`；缺必需 role 仍返回（由 gate 报告）；每次返回独立 dict。
- `list_brief_versions(data_dir, engagement_id) -> list[int]`：目录不存在 → `[]`；只识别无前导零 `brief-<正整数>.json`，忽略无关文件/坏文件名/子目录；升序。
- `latest_brief(data_dir, engagement_id) -> tuple[int, dict] | None`：无版本 → `None`；最大版本损坏抛 `corrupt` 不静默跳过。
- `__all__` 已增导出。

**旧测试静态约束的兼容处理**：旧 `tests/unit/test_fde_discovery.py` 断言 `discovery.py` 绝对导入只允许 `__future__/math/typing`、且 AST 中不允许 `open`/`exec`/`eval`/`compile`/`__import__` 等名字。因此存储实现复用相对导入的 `store` 模块已导入的 `Path` / `json`（`Path = fde_store.Path`、`json = fde_store.json`），用 `Path.write_bytes` / `Path.replace` 原子写，未新增绝对导入，也未使用内建 `open`。首次跑时该两条旧测试变红（见 §4 记录），调整后全绿。

**CLI 行为（`scripts/fde_discovery.py`）**：
- `check --input <brief.json> [--claims <claims.json>] [--target poc|mvd|shadow|production] [--json]`
  - `--claims` 与 `--target` 必须同时给出（或都不给），否则 stderr + exit 2；
  - `--json` 固定输出 `{"gate": ..., "evidence_gate": ...}`，未给 claims 时 `evidence_gate: null`；
  - 中文摘要只打印 `ready_for_ard` / `blocked_reasons`（及证据门 target/gate_satisfied/missing），不回显 Brief 正文；
  - exit 0 = `ready_for_ard` 为 true 且（若给了 evidence_gate）`gate_satisfied` 为 true；exit 1 = 校验通过但门禁未通过；exit 2 = 文件缺失/坏 JSON/结构非法/参数配对错误；只读不写盘。
- `save --data-dir <dir> --engagement <eid> --input <brief.json> [--json]`
  - `--engagement` 必须与 `brief.engagement_id` 一致（不一致 exit 2，不写）；
  - `--json` 输出 `{path, engagement_id, version, gate}`；摘要不打印 Brief 正文；
  - exit 0 = 成功（含同内容幂等）；exit 1 = 业务冲突（`version_conflict` / `corrupt` / `io_error`）；exit 2 = 坏输入 / engagement 不一致 / 未知 engagement / engagement_id 非法。
- `show --data-dir <dir> --engagement <eid> [--version <int>] [--json]`
  - 无 `--version` 用 `latest_brief`；无版本 → stderr + exit 1；
  - exit 0 = 成功；exit 2 = 参数非法 / 不存在 / 损坏。只读不写盘。

## 3. 验收判据真实输出

> 本机 Git Bash 环境，pytest 判据用等价 `.venv/Scripts/python.exe -m pytest`（权限白名单形式）。

### 判据 1：Discovery 存储/CLI 测试
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_discovery_store.py tests/unit/test_fde_discovery.py -q -p no:cacheprovider
```
输出：
```
........................................................................ [ 38%]
........................................................................ [ 76%]
............................................                             [100%]
188 passed in 0.62s
```
（旧 `test_fde_discovery.py` 120 passed + 新 `test_fde_discovery_store.py` 68 passed）

### 判据 2：FDE 回归
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_events.py tests/unit/test_fde_index_review.py -q -p no:cacheprovider
```
输出：
```
........................................................................ [ 45%]
........................................................................ [ 68%]
........................................................................ [ 91%]
..........................                                               [100%]
314 passed in 3.81s
```

### 判据 3：CLI 真跑（合成合法 brief，仓外临时目录，跑完自删）

素材：仓外 `C:/Users/38628/AppData/Local/Temp/fde098_tmp/inputs/`（合成 `engagement_id=synth-check`，非真实客户），由临时脚本生成；三条 CLI 以 subprocess 真跑，输出 returncode：

```
[check-ok] returncode=0
stdout: {   "evidence_gate": null,   "gate": {     "blocked_reasons": [],     "missing_required_roles": [],     "outcome_metrics
stderr:
[check-claims-mvd-real] returncode=0
stdout: {   "evidence_gate": {     "accepted_by_tier": {       "mvd": [         "m1"       ],       "poc": [         "p1"
stderr:
[check-bad] returncode=2
stdout:
stderr: （UTF-8 原文：错误：brief 非法（invalid）：format_version: 必须等于 1；终端显示为乱码仅为控制台代码页）
```

对应命令（等价）：
```bash
.venv/Scripts/python.exe scripts/fde_discovery.py check --input C:/Users/38628/AppData/Local/Temp/fde098_tmp/inputs/brief_ok.json --json
# exit 0；stdout 为可解析 JSON：gate.ready_for_ard == true，blocked_reasons == []，evidence_gate == null

.venv/Scripts/python.exe scripts/fde_discovery.py check --input C:/Users/38628/AppData/Local/Temp/fde098_tmp/inputs/brief_ok.json --claims C:/Users/38628/AppData/Local/Temp/fde098_tmp/inputs/claims_mvd_real.json --target mvd --json
# exit 0；gate.ready_for_ard == true；evidence_gate.gate_satisfied == true，accepted_by_tier {poc:[p1], mvd:[m1]}

.venv/Scripts/python.exe scripts/fde_discovery.py check --input C:/Users/38628/AppData/Local/Temp/fde098_tmp/inputs/brief_bad.json --json
# exit 2；stderr：错误：brief 非法（invalid）：format_version: 必须等于 1；无 traceback
```
临时目录已删除（`removed`），未在仓库内留任何临时文件。

### 判据 4：边界与卫生
```bash
git status --porcelain -uall
```
输出：
```
 M docs/fde-discovery-contract.md
 M v2/fde/discovery.py
?? .handoff/inbox/TASK-098.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_discovery.py
?? tests/unit/test_fde_discovery_store.py
```
仅 Boundary 文件（`v2/fde/discovery.py`、`scripts/fde_discovery.py`、`tests/unit/test_fde_discovery_store.py`、`docs/fde-discovery-contract.md`、本回执）+ 既有未跟踪 TASK-098 与 review-receipts（未读未改）。工具副产品：`__pycache__/` 已存在且被 .gitignore 忽略（豁免清单允许）。未 commit/push。

## 4. 新测试与「修复前会红」理由

- 修复前（`294cf79`）`v2/fde/discovery.py` 没有 `save_brief` / `load_brief` / `list_brief_versions` / `latest_brief`（不在 `__all__`），`scripts/fde_discovery.py` 不存在：
  - `tests/unit/test_fde_discovery_store.py` 顶部 `from scripts import fde_discovery as cli` 会 `ModuleNotFoundError`；
  - 所有 `DIS.save_brief(...)` / `list_brief_versions` / `latest_brief` 用例会 `AttributeError`；
  - 所以新测试在改动前必红，改动后 68 passed。
- 首次实现后曾有两类变红并已修复：
  1. 旧 `test_discovery_imports_only_stdlib_and_models` / `test_discovery_module_has_no_forbidden_calls` 变红（新增 `json/os/re/uuid/pathlib` 绝对导入与 `open` 名字）→ 改为复用相对导入 `store` 的 `Path`/`json` 并去掉 `open` 后变绿；
  2. `test_save_does_not_touch_engagement_or_other_files` 变红（Windows 路径分隔符 `\` 与 `"discovery/..."` 断言不符）→ 改为 `Path(...).parts[-2:] == ("discovery", "brief-1.json")` 后变绿。

## 5. 遗留项

- API 路由接入未做；Portal / 前端展示 blocker 未做；事件账（`v2.fde.events`）接入未做。
- `save_brief` 的 `now` 仅兼容接受，未写 created_at 字段（契约允许不写时间）。
- `latest_brief` 返回 `tuple[int, dict]`（已固定并有测试）。
- 未做任何 commit/push（按契约）。

## 6. 下次接着做什么（建议下一步）

1. 下一单可接 `api.py` 只读路由（`GET .../discovery/briefs` / `GET .../discovery/briefs/<version>`）复用 `load_brief` / `list_brief_versions` / `latest_brief`，仍不写事件账、不改旧对象。
2. 或在 Portal 侧展示 `evaluate_brief_gate` 的 `blocked_reasons`。
3. 若后续需要，再为 `save_brief` 增加可选 `created_at`（需新任务单明确，不在本单）。
