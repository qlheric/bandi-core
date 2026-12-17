# RESULT-102　对应 TASK-102

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code（`cc 10` / Opus 5.5 专线） |
| 日期 | 2026-12-17 |
| 结论 | 完成（判据 1/2/3 全绿；全量 unit 2700 passed / 4 skipped 零回归；反向验证成立） |

## 0. 基线与探针（开工时）

```text
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git log -1 --format='%H %s'
2dad02828ee44cf9904d540c9b30238f869e2436 docs(handoff): 验收 TASK-101
$ git status --porcelain -uall
?? .handoff/inbox/TASK-102.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

- 与 TASK 声明一致：仓库根 `G:/Agentwork_v2`、Python 3.14.7、HEAD `2dad028`。
- `fde-portal/review-receipts/`、`fde-ui/review-receipts/` **未读、未改、未提交**（全程未访问）。
- 本单未 commit / 未 push / 未联网 / 未改 settings / 未调其它 agent。

## 1. 改了哪些文件

| 文件 | 改了什么 | 行数 |
|---|---|---|
| `v2/fde/api.py`（改） | 新增 `_corrupt_gate` / `_discovery_gate` / `_capability_gate` / `_handover_gate` / `_derive_gates`；`_next_action` 加 `gates` 可选参数；list 每项 / detail 顶层加 `gates`；模块 docstring 加 TASK-102 段 | +157 / −2 |
| `tests/unit/test_fde_gate_api.py`（新增） | 22 条测试：无文件 / Discovery / Capability / Handover / 损坏 / next_action 顺序 / 卫生 | 706 行 |
| `docs/fde-gates-api.md`（新增） | 响应形状 / 三态语义 / corrupt 形状 / next_action 顺序 / 只读与影响面 / JSON 示例 / 测试覆盖 | 219 行 |
| `.handoff/outbox/RESULT-102.md` | 本回执 | — |

`git diff v2/fde/api.py` 的删除行**只有两处**，旧逻辑零删除：

```text
-    """下一步动作；进入运营只看 readiness（Portal 双签），绝不看 raw packet.status。"""
-                    ard=ard, packet=packet, covered=covered, total=len(acs), readiness=readiness,
```

（上面第一条是 docstring 扩写后的原句，第二条是调用点换行加入 `gates=gates`。）

### 1.1 豁免申报（工具副产品）

- 测试运行产生的 `__pycache__/`、`.pytest_cache/`：已被 `.gitignore` 忽略，`git status -uall` 不可见。
- 一次内联 `.venv/Scripts/python.exe -c` 精确替换（TASK 明确允许）：
  1. 修新测试夹具 `_blocked_matrix`（reviewer 补一条通过能力，让"某能力 failed"与"某 role 无通过"两件事分开）；
  2. 同步该夹具对应的 `capability_count` / `passed_count` 断言；
  3. 反向验证脚本（回退 `api.py` 到基线、跑测试、`finally` 恢复并比对 sha256）。
  脚本均命令行内联、未落盘；仓外临时目录未使用（原计划 `/tmp` 备份被权限闸拒绝，改为内存内 `subprocess` + `try/finally`）。
- 新测试文件写入时被 Windows 转成 CRLF，已统一改回 LF（`CRLF=0 / LF=706`），对照 `api.py`、文档均为 LF。
- `docs/fde-gates-api.md` 首次写入时 §6 示例与 §3.1 的 corrupt 形状自相矛盾（示例里带了 `null` 计数键），
  已整份重写修正，现示例与实现逐键一致。

## 2. 关键 diff 摘要

### 2.1 派生 helper 与 gates 形状

```python
def _corrupt_gate() -> dict[str, Any]:
    return {"present": True, "latest_version": None, "status": "corrupt",
            "ready": False, "blocked_reasons": ["gate_file_corrupt"]}

def _derive_gates(data_dir, engagement_id) -> dict[str, Any]:
    return {"discovery": _discovery_gate(...), "capability": _capability_gate(...),
            "handover": _handover_gate(...)}
```

三块 helper 的同一图案（以 Discovery 为例）：

```python
try:
    latest = discovery.latest_brief(data_dir, engagement_id)
    if latest is None:
        return None                      # 无文件 / 无版本 → 旧行为
    version, brief = latest
    report = discovery.evaluate_brief_gate(brief)
except discovery.DiscoveryError:          # 损坏 / 形状非法 → fail-closed
    return _corrupt_gate()
ready = bool(report["ready_for_ard"])
return {"present": True, "latest_version": int(version),
        "status": "ready" if ready else "blocked", "ready": ready,
        "blocked_reasons": list(report["blocked_reasons"]),
        "missing_required_roles": list(report["missing_required_roles"]),
        "outcome_metrics_count": int(report["outcome_metrics_count"])}
```

- **只捕获内核各 DomainError**（`DiscoveryError` / `CapabilityError` / `HandoverError`）；
  其它未预期异常继续上抛（`test_unexpected_errors_are_not_swallowed` 锁死）。
- 三块之间用独立 try，一处损坏不影响另外两块，也不影响列表/详情。
- 摘要只取门禁报告的计数/ID 列表，不取正文；corrupt 时**不带**任何计数键、不含文件名/路径/正文。

### 2.2 `_next_action` 顺序（gates 放最后，默认 None）

```python
def _next_action(*, ard, packet, covered, total, readiness, gates=None) -> str:
    gate_map = gates or {}
    if gate_map.get("discovery") and not gate_map["discovery"].get("ready"):
        return "补齐 Discovery 门禁"          # 1) 最前，压过旧 ARD 分支
    if ard is None: return "补 ARD 与 AC"      # 2) 旧顺序原样
    ... 锁定 AC/DoD → 补证据 → 生成 GoLivePacket → 发布客户版本 → 等待客户验收签字
    if readiness.get("emergency_overdue"):
        return "补紧急变更复盘（逾期）"          # 3) 仍优先于能力/交接
    if gate_map.get("capability") and not gate_map["capability"].get("ready"):
        return "补齐岗位能力验收"                # 4)
    if gate_map.get("handover") and not gate_map["handover"].get("ready"):
        return "补齐交接恢复演练"                # 5)
    if readiness.get("ready"): return "进入运营复查"   # 6) 旧收尾
    return "等待客户验收签字"
```

`gates=None` / `{}` / 三块 `None` 或 ready → 所有旧分支结果不变（旧测试 78 条全绿，零改动）。

### 2.3 只读性

- `latest_*` 系列本就只读（不建目录、不建锁）；`_derive_gates` 不写任何文件。
- 测试 `test_gates_derivation_does_not_create_lock_or_event_log` 与
  `test_without_gate_files_list_and_detail_keep_legacy_behavior`（文件快照 size/mtime/bytes 全程不变）锁死。

## 3. 我亲跑过的自测（真实完整输出）

### 3.1 判据 1（新 API gate 测试 + 旧 FDE API）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_gate_api.py tests/unit/test_fde_api.py -q -p no:cacheprovider
....................................                                     [100%]
36 passed in 2.52s
```

> 36 = 新增 22 + 旧 `test_fde_api.py` 14。旧文件**一字未改**（`git status` 里它不在改动列表）。

### 3.2 判据 2（FDE / Portal 回归）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_discovery.py tests/unit/test_fde_discovery_store.py tests/unit/test_fde_gate_store.py tests/unit/test_fde_events.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_models.py tests/unit/test_portal_http.py -q -p no:cacheprovider
........................................................................ [ 14%]
........................................................................ [ 28%]
........................................................................ [ 42%]
........................................................................ [ 57%]
........................................................................ [ 71%]
........................................................................ [ 85%]
.......................................................................  [100%]
503 passed in 43.06s
```

### 3.3 判据 3（边界与卫生）

```text
$ git status --porcelain -uall
 M v2/fde/api.py
?? .handoff/inbox/TASK-102.md
?? docs/fde-gates-api.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_gate_api.py
```

> 仅 Boundary 内 4 个文件（1 改 + 3 新增中的 2 个 + 本回执待写）+ 大脑放的 `TASK-102.md`（未动）
> + 2 个既有未跟踪 receipts（未读未改）。写完本回执后会多一行 `?? .handoff/outbox/RESULT-102.md`（Boundary 允许）。

### 3.4 额外兜底：全量 unit 回归

```text
$ .venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider
[...] 2700 passed, 4 skipped, 2 warnings in 397.44s (0:06:37)
```

> 2 个 warning 是 `test_portal_ooxml_hardening.py` 里 zipfile 的 `Duplicate name` UserWarning，
> **与本次改动无关**（TASK-101 回执已记录为既有行为）。

### 3.5 补跑 `_next_action` 旧调用点与 console / Portal 面

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_cr_policy.py tests/unit/test_console_read_auth.py tests/unit/test_portal_only.py -q -p no:cacheprovider
........................................................................ [ 64%]
.......................................                                  [100%]
111 passed in 38.32s
```

> 覆盖旧 `fde_api._next_action` 的 emergency overdue 分支、`GET /api/fde/engagements` 的
> console 只读鉴权与 payload `count`、以及 Portal 客户面端点不受影响。

### 3.6 反向验证（新测试在没有 gates 实现时必红）

```text
$ .venv/Scripts/python.exe -c "..."   # 把 v2/fde/api.py 临时写回基线 2dad028，跑新测试，finally 恢复
baseline_has_gates_word: False baseline_lines: 209
FAILED tests/unit/test_fde_gate_api.py::test_next_action_none_gates_keeps_legacy_results
FAILED tests/unit/test_fde_gate_api.py::test_corrupt_capability_or_handover_blocks_via_next_action
FAILED tests/unit/test_fde_gate_api.py::test_corrupt_discovery_file_is_fail_closed_without_crashing_list
FAILED tests/unit/test_fde_gate_api.py::test_corrupt_capability_shape_raw_write_is_isolated
FAILED tests/unit/test_fde_gate_api.py::test_corrupt_handover_shape_is_fail_closed
FAILED tests/unit/test_fde_gate_api.py::test_corrupt_gate_does_not_leak_path_or_body
FAILED tests/unit/test_fde_gate_api.py::test_gate_ignores_unrelated_files_and_picks_max_version
FAILED tests/unit/test_fde_gate_api.py::test_corrupt_max_version_does_not_fall_back_to_older_ready
FAILED tests/unit/test_fde_gate_api.py::test_unexpected_errors_are_not_swallowed
FAILED tests/unit/test_fde_gate_api.py::test_gates_are_json_serializable_and_body_free
FAILED tests/unit/test_fde_gate_api.py::test_list_gates_matches_detail_gates
20 failed, 2 passed in 0.54s
inner_exit_code: 1
restored_bytes_equal: True
```

> **修复前必红理由**：基线 `api.py` 产出的 list/detail 里没有 `gates` 键，也没有 `_derive_gates` /
> 带 `gates` 参数的 `_next_action`；所有断言 gates 形状、corrupt fail-closed、门禁顺序的用例
> 都会以 `KeyError: 'gates'` / `TypeError: unexpected keyword argument 'gates'` 变红。
> 恢复后（本回执 §3.1）36 passed，且 `restored_bytes_equal: True` 证明改动文件字节级复原。
> 另 2 条在基线下也通过，因为它们测的是「不传 gates 的旧行为」——那正是本单要保证不破的部分。

### 3.7 阴性对照细节（跑红时的真实异常，摘录）

```text
E       KeyError: 'gates'                                   # 摘要形状类用例
E       TypeError: _next_action() got an unexpected keyword argument 'gates'
```

## 4. 逐条对照契约

| 契约项 | 落点 | 证据 |
|---|---|---|
| A1 `gates` 三块形状 / null / 计数列表固定顺序 | `_derive_gates` + 三个 helper | `test_discovery_blocked_summary_and_next_action_priority`、`test_capability_blocked_and_ready_summaries`、`test_handover_blocked_and_ready_summaries` |
| A1 无文件/无版本 → None，旧 API 不变 | `_*_gate` 的 `if latest is None: return None` | `test_without_gate_files_list_and_detail_keep_legacy_behavior` |
| A1 最新版本 / ready 映射 / status | 三个 helper | `test_discovery_ready_latest_version_restores_legacy_next_action`、`test_capability_blocked_and_ready_summaries`、`test_handover_blocked_and_ready_summaries` |
| A1 损坏 fail-closed 统一 corrupt、不抛穿、不含路径正文、不当 ready | `_corrupt_gate` + 各 helper 的 `except DomainError` | `test_corrupt_discovery_file_is_fail_closed_without_crashing_list`、`test_corrupt_capability_shape_raw_write_is_isolated`、`test_corrupt_handover_shape_is_fail_closed`、`test_corrupt_gate_does_not_leak_path_or_body`、`test_corrupt_max_version_does_not_fall_back_to_older_ready` |
| A1 未预期异常不吞 | helper 仅捕获 DomainError | `test_unexpected_errors_are_not_swallowed` |
| A1 只读、不写文件 | `latest_*` + 无写调用 | `test_gates_derivation_does_not_create_lock_or_event_log`、`test_without_gate_files_list_and_detail_keep_legacy_behavior` |
| A1 list 每项 / detail 顶层加 gates、raw engagement 不变 | `list_engagements` / `engagement_detail` | `test_list_gates_matches_detail_gates`、`test_detail_raw_engagement_keys_unchanged_with_gates` |
| B2 `_next_action` 可选 gates、Discovery 最前 | `_next_action` | `test_discovery_blocked_summary_and_next_action_priority` |
| B2 旧顺序 / emergency 优先 | 分支位置原样 | `test_next_action_legacy_preconditions_win_over_capability_handover`、`test_next_action_emergency_overdue_still_first_among_new_gates`、`test_discovery_gate_does_not_override_emergency_overdue` |
| B2 capability 先于 handover、两者都不 ready 先能力 | 分支顺序 | `test_next_action_capability_then_handover_order` |
| B2 `gates=None` 旧结果不变 | 默认参数 | `test_next_action_none_gates_keeps_legacy_results` |
| B3 list/detail 传 gates、其余调用默认 | `list_engagements` / `engagement_detail` | 上述 + 旧测试全绿 |
| C4 新测试覆盖项 | `tests/unit/test_fde_gate_api.py` | 22 条 |
| C5 旧测试未弱化 | `test_fde_api.py` 未改 | §3.1 |
| D6 文档 | `docs/fde-gates-api.md` | §1–§7 |
| 禁区：不改内核/存储/Portal/前端/旧断言 | 只改 `api.py` | `git status` 仅 1 改 3 增 |

## 5. 遗留 / 不确定 / 需要拍板

1. **无拍板项**。本单所有取舍都在 TASK 契约字面范围内：
   - corrupt 摘要三类统一为 `gate_file_corrupt`（TASK 原文即如此规定）；
   - 门禁 helper 只捕获三个 DomainError，其它异常上抛（TASK 明令"不得吞未预期异常"）；
   - `gates` 放 `_next_action` 最后一个关键字参数，旧调用零变化。
2. **UI 未接**（TASK 明确由下一单做）：内部工作台尚未渲染 `gates`，本单只交付后端 + 测试 + 文档。
3. **未接真实 L3**：gates 只依据本地版本化文件派生，不代表已在 L3 环境实际演练（文档 §5 已写）。
4. **每个 Engagement 各读 3 次文件**：列表 N 条时读 3N 次；TASK 明确"可接受"，
   本单未加缓存（避免引入 shared state）。若日后工作台列表变长，可考虑按 engagement_id 的内存缓存，
   但那会引入失效语义，需另开单。
5. **corrupt 时 `latest_version` 恒为 None**：即使坏的是 v2、v1 完好，也不回退显示 v1
   （避免"看着有版本号其实是旧 ready"的误读）。TASK 原文要求 `latest_version: None`，与此一致。

## 6. 建议下一步

- 大脑验收后置 `_Status:_` / `_Commit:_`；我未 commit / 未 push。
- 下一单（TASK 已预告）：内部工作台 UI 接入 `gates` —— 列表页显示三枚门禁徽标（ready/blocked/corrupt），
  详情页展开 `blocked_reasons`；建议复用本文档 §6 的 JSON 示例做快照测试。
- 再下一单：若要把 gates 变更写成事件（event_log），需先在 events 层定事件 schema，
  本单未做，也未写任何事件。

## 7. 下次接着做什么（写给下一轮的我）

- **做到哪了**：TASK-102 全部落地并通过三条判据。核心文件：
  `v2/fde/api.py`（+`_derive_gates` 与三 helper、`_next_action` 加 `gates`）、
  `tests/unit/test_fde_gate_api.py`（22 条）、`docs/fde-gates-api.md`。
- **下一步第一件事**：等大脑验收；若打回，先看打回理由是否落在 §5 的第 4 条（每 Engagement 读 3 次文件）
  或 corrupt 语义（§5 第 5 条），改这两处**只需动 `api.py` 的 helper 内部**，不要改 `_next_action` 的分支顺序。
- **要绕开的坑**：
  1. 本机 `Edit` 不在 allow 列表 → 改已存在文件用 `Write` 整份重写，或按 `_Capability:_` 用
     `.venv/Scripts/python.exe -c` 做唯一命中精确替换（先 `assert src.count(old) == 1`）。
  2. Bash 工具会拦「多操作组合」（`&&` 串 3 段以上、`;` 后接命令、重定向到仓外 `/tmp`）→ **单条命令单独跑**。
  3. `python -c` 里出现反引号会被 shell 抢先解析 → 内联脚本里不要写 Markdown 反引号，文档改动改用 `Write` 整份重写。
  4. 新写文件在 Windows 上会被写成 CRLF → 落盘后跑一次 `read_bytes().replace(b"\r\n", b"\n")` 并核对 `CRLF=0`。
  5. 夹具里 `evaluate_matrix` 的 `roles_without_passing` 是"该角色一条都没通过"，
     不是"该角色有失败能力"——造 blocked 矩阵时要同时安排"某能力 failed"与"某角色全失败"两件事，
     否则断言会互相干扰（我这次就踩了一次，见 §1.1）。

---

*V2 · TASK-102 · 2026-12-17 · 手 Claude Code*
