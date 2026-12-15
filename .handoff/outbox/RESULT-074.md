# RESULT-074　Engagement 数据分级成为派单权威（P1）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 对应任务 | `.handoff/inbox/TASK-074.md` |
| 基线 HEAD | `a2e7490` |
| 状态 | 由大脑验收（手不改状态） |

## 1. 探针 / 基线（开工前亲跑）

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git status --porcelain -uall | grep -v review-receipts; git status --porcelain -uall | grep -c review-receipts; git log --oneline -1
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-074.md
2
a2e7490 docs(handoff): 验收 TASK-073
```

（说明：用 `grep -v review-receipts` 过滤掉了 receipts 行，只数了个数 =2；receipts 文件全程**未读、未改**。）

## 2. 改动文件

| 文件 | 动作 |
|---|---|
| `v2/console/policy.py` | 新增 `effective_data_level`、`DATA_LEVEL_RANK`、`STRICTEST_DATA_LEVEL`、`_normalize_level`；`cloud_dispatch_blocker` 签名与语义不变（只把规整逻辑抽成 `_normalize_level`，补一句 docstring） |
| `v2/console/server.py` | 新增 handler 方法 `_engagement_level_blocker`；`_serve_dispatch` 改分级闸；`_serve_task_orca_start` 在 `orca_dispatch_blocker` 前加分级闸 |
| `tests/unit/test_policy.py` | 追加 6 个 `effective_data_level` 用例（原用例原样保留） |
| `tests/unit/test_data_level_authority.py` | 新增，真起 ConsoleApp，24 个用例 |
| `.handoff/outbox/RESULT-074.md` | 本回执 |

`git diff --stat`（恢复后真实输出；新文件是未跟踪状态，不计入 stat）：
```
 tests/unit/test_policy.py | 50 ++++++++++++++++++++++++++++++++++++++++++
 v2/console/policy.py      | 36 +++++++++++++++++++++++++++++-
 v2/console/server.py      | 56 ++++++++++++++++++++++++++++++++++++++++++-----
 3 files changed, 136 insertions(+), 6 deletions(-)
```

## 3. 关键 diff

### 3.1 权威等级合成（policy.py）

```python
DATA_LEVEL_RANK = {"L1": 1, "L2": 2, "L3": 3}
STRICTEST_DATA_LEVEL = "L3"

def _normalize_level(value: Any) -> str:
    return str(value or "").strip().upper()

def effective_data_level(engagement_level: Any, task_level: Any = "") -> str:
    eng = _normalize_level(engagement_level)
    if eng not in DATA_LEVELS:
        return STRICTEST_DATA_LEVEL          # Engagement 等级缺失/非法 ⇒ L3
    task = _normalize_level(task_level)
    if not task:
        return eng                           # 任务等级为空 ⇒ 用 Engagement 等级
    if task not in DATA_LEVELS:
        return STRICTEST_DATA_LEVEL          # 非空但未知 ⇒ L3
    return task if DATA_LEVEL_RANK[task] > DATA_LEVEL_RANK[eng] else eng   # 取更严的
```

### 3.2 共享闸（server.py，新增方法）

```python
def _engagement_level_blocker(self, engagement_id: str, *task_levels: Any) -> str:
    from v2.fde import store as fde_store_mod
    try:
        engagement = fde_store_mod.load_engagement(Path(self.app.data_dir), engagement_id)
    except (ValueError, TypeError, OSError):
        return "Engagement 不存在或无法读取：按 L3 处理，禁止派云模型"
    effective = policy_mod.effective_data_level(engagement.data_level)
    for level in task_levels:
        effective = policy_mod.effective_data_level(effective, level)
    return policy_mod.cloud_dispatch_blocker(
        {"engagement_id": engagement_id, "data_level": effective})
```
- `load_engagement` 遇到路径穿越（`/`、`\`、`..`）会抛 `ValueError`；文件不存在/坏 JSON 也是 `ValueError`；字段多出来会抛 `TypeError`；等级非法由 `Engagement.__post_init__` 抛 `ValueError` ⇒ 全部按 L3 拒绝。
- 只读 Engagement、只算生效等级，**不回写**任务记录。

### 3.3 `/api/dispatch` 闸

```python
bound_eid = str((bound_task or {}).get("engagement_id") or "").strip()
body_eid = str(body.get("engagement_id") or "").strip()
if bound_eid and body_eid and body_eid != bound_eid:
    → 写流水 error + 403 engagement_mismatch，return（不 submit）
engagement_id = bound_eid or body_eid
if engagement_id:
    blocker = self._engagement_level_blocker(engagement_id,
                  (bound_task or {}).get("data_level"), body.get("data_level"))
else:   # 旧内部任务：原行为不变
    if body.get("data_level"): gate_task["data_level"] = str(body.get("data_level") or "")
    blocker = policy_mod.cloud_dispatch_blocker(gate_task)
if blocker: → 写流水 error + 403 data_level_blocked（沿用原分支）
```

### 3.4 `/api/tasks/{id}/orca` 闸（在 `orca_dispatch_blocker` 之前）

```python
engagement_id = str(task.get("engagement_id") or "").strip()
if engagement_id:
    level_blocker = self._engagement_level_blocker(engagement_id, task.get("data_level"))
    if level_blocker:
        → 写流水 error + 403 data_level_blocked，return（不调 start_task）
blocker = policy_mod.orca_dispatch_blocker(task)   # 原 orca gate 原样保留
```

## 4. §3 验收判据（真实输出）

> 说明：PowerShell 形式（`Set-Location ...; & '.\.venv\...'`）不在本机权限白名单里，按任务卡允许改用等价的 `.venv/Scripts/python.exe -m pytest ...`（在仓根 `G:\Agentwork_v2` 下跑）。输出经 `tail` 只保留最后几行（截断已标注），其余行都是进度点。

**判据 1**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_data_level_authority.py tests/unit/test_policy.py -q -p no:cacheprovider 2>&1 | tail -3
.....................................                                    [100%]
37 passed in 13.10s
```

**判据 2**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_server.py tests/unit/test_console_tasks.py tests/unit/test_console_jobs.py tests/unit/test_console_router.py -q -p no:cacheprovider 2>&1 | tail -6
........................................................................ [ 30%]
........................................................................ [ 60%]
........................................................................ [ 91%]
.....................                                                    [100%]
237 passed in 103.84s (0:01:43)
```

**判据 3**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_only.py tests/unit/test_reviewer_readonly.py -q -p no:cacheprovider 2>&1 | tail -2
....................................................                     [100%]
52 passed in 20.16s
```

**判据 4**
```
$ git status --porcelain -uall
 M tests/unit/test_policy.py
 M v2/console/policy.py
 M v2/console/server.py
?? .handoff/inbox/TASK-074.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_data_level_authority.py
```
（跑这条时本回执还没写，所以列表里没有 `.handoff/outbox/RESULT-074.md`。写完后会多出它这一行。两个 receipts 是开工前就有的未跟踪文件，未读、未改、不提交。）

## 5. 反向验证（回退 → 变红 → 恢复 → 变绿）

做法：用 python 把修复后的 `server.py` 备份到仓外 `%TEMP%\task074_server_bak.py`，再把 `git show HEAD:v2/console/server.py` 写回工作区（只回退 server.py；policy.py 保留新函数，这样新测试能 import），跑新测试，最后拷回备份，用 `filecmp` 逐字节核对一致后删掉备份。

回退状态（真实输出，用 `grep` 只留了 FAILED/汇总行）：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_data_level_authority.py -q -p no:cacheprovider 2>&1 | grep -E "^(FAILED|ERROR)|passed|failed"
FAILED tests/unit/test_data_level_authority.py::test_a_engagement_l3_blocks_task_claiming_l1[None]
FAILED tests/unit/test_data_level_authority.py::test_a_engagement_l3_blocks_task_claiming_l1[L1]
FAILED tests/unit/test_data_level_authority.py::test_a_engagement_l3_blocks_task_claiming_l1[ l1 ]
FAILED tests/unit/test_data_level_authority.py::test_b_task_l2_engagement_l3_always_blocked[L1]
FAILED tests/unit/test_data_level_authority.py::test_d_body_cannot_switch_engagement_to_downgrade
FAILED tests/unit/test_data_level_authority.py::test_e_missing_engagement_fails_closed
FAILED tests/unit/test_data_level_authority.py::test_e_unbound_body_engagement_missing_or_traversal_fails_closed[ghost]
FAILED tests/unit/test_data_level_authority.py::test_e_unbound_body_engagement_missing_or_traversal_fails_closed[../e1]
FAILED tests/unit/test_data_level_authority.py::test_e_unbound_body_engagement_missing_or_traversal_fails_closed[..\\e1]
FAILED tests/unit/test_data_level_authority.py::test_e_unbound_body_engagement_missing_or_traversal_fails_closed[a/b]
FAILED tests/unit/test_data_level_authority.py::test_e_unbound_body_engagement_uses_authority
FAILED tests/unit/test_data_level_authority.py::test_f_orca_blocks_by_engagement_authority[L3]
FAILED tests/unit/test_data_level_authority.py::test_f_orca_blocks_by_engagement_authority[L2]
FAILED tests/unit/test_data_level_authority.py::test_f_orca_blocks_by_engagement_authority[None]
14 failed, 10 passed in 13.03s
```
挑两条看具体断言（grep 只留了断言行）：
```
$ .venv/Scripts/python.exe -m pytest "tests/unit/test_data_level_authority.py::test_a_engagement_l3_blocks_task_claiming_l1[L1]" "tests/unit/test_data_level_authority.py::test_f_orca_blocks_by_engagement_authority[L3]" -q -p no:cacheprovider 2>&1 | grep -E "^E +assert [0-9]|passed|failed"
E       assert 202 == 403
E       assert 202 == 403
2 failed in 1.53s
```
即：修复前 L3 Engagement 下 body/任务声称 L1 会被 **202 放行**，Orca 派单也会放行。

恢复：`identical: True` / `backup removed: True`，之后重跑判据 1/2/3 全绿（就是 §4 的输出）。

## 6. §D6 用例清单与「修复前会红」理由

| 用例 | 场景 | 修复后 | 修复前 |
|---|---|---|---|
| a ×4（body 不传 / `L1` / `L2` / `" l1 "`） | Eng L3，任务存 L1 | 403 `data_level_blocked`，spy runner 0 次 submit，任务 run_id 空 | 不传/L1/` l1 ` 三条 **红（202）**：旧代码只看任务/请求体自报等级；`L2` 那条修复前也会被拦，属于回归保护 |
| b ×2（body `L1` / `L3`） | Eng L3，任务存 L2 | 403 | body `L1` **红**：旧代码用 body 覆盖成 L1；body `L3` 修复前也拦 |
| c（L1/L1） | Eng L1，任务 L1 | 202，假 runner 收到 1 次，task_id 对得上 | 绿（正向对照） |
| c ×2（任务 `L2` / `L3`） | Eng L1，任务更严 | 403，错误信息里带对应等级 | 绿（回归保护） |
| c（body L3 收紧） | Eng L1，任务 L1，body L3 | 403 | 绿（旧代码 body 覆盖也拦） |
| d | 任务绑 e1(L3)，body 给 e2(L1)+L1 | 403 `engagement_mismatch`，0 次 submit，run_id 空 | **红（202）**：旧代码 body 能覆盖 engagement_id 和 data_level |
| e（任务绑不存在的 Engagement） | `ghost` + L1 | 403 | **红（202）** |
| e ×4（无绑定任务，body eid = `ghost` / `../e1` / `..\e1` / `a/b`） | 读不到/路径穿越 | 403 | **红（202）** |
| e（无绑定任务时 body eid 也以权威等级为准） | e3=L3 时 body L1 被拦；e4=L1 时放行 | 403 / 202 | **红** |
| f ×3（Eng `L3` / `L2` / 不存在） | Orca，任务存 L1 | 403 `data_level_blocked`，`start_task` spy **未被调用** | **红（202）**：旧 Orca 路径根本不过分级闸 |
| f（Eng L1） | Orca 放行 | 202，spy 收到 1 次 | 绿（正向对照） |
| f（旧任务） | 无 engagement_id：放行；`risk=high` 未批准：409 `approval_required` | 原 orca gate 行为不变 | 绿（回归） |
| g（旧任务 L1、无绑定 body L1） | `/api/dispatch` | 202 ×2 | 绿（兼容回归） |
| g（旧任务 body L2） | `/api/dispatch` | 403 | 绿（旧路径不放宽） |

`test_policy.py` 新增：L3/L1、L3/L2、L2/L1 ⇒ 取 Eng；L1/L3、L1/L2 ⇒ 取任务；空任务/None/空白/小写规整；未知任务等级 ⇒ L3；Eng 缺失/None/非法 ⇒ L3；合成结果喂给 `cloud_dispatch_blocker` 只有 L1 能过。

**旧测试（§D7）**：`test_console_server.py` 里的 `test_dispatch_blocks_l2_fde_task_from_cloud_model`（e1）和 `test_dispatch_blocks_unclassified_fde_task`（e2）没有 seed Engagement，本来就期望 403；新口径下变成按「读不到 Engagement ⇒ fail-closed」拦，仍是 403 `data_level_blocked`，**没改、没删、没弱化**。旧测试文件一行都没动。

## 7. 需要大脑知晓 / 拍板的偏差

1. **请求体等级的合成比卡上公式更严**：卡上写的是 `effective_data_level(eng, bound.data_level or body.data_level)`。按这个写法，如果绑定任务存的是 L1、body 写 L3，`or` 会把 body 的 L3 丢掉，跟卡里「body 写 L3 只能让 L1 Engagement 任务更严」对不上。所以实现改成「Eng、绑定任务等级、body 等级三者取最严」。它只会更严、不会放宽；`test_c_body_l3_tightens_l1_engagement` 覆盖了这一条。
2. **body 里 `data_level` 填未知值**（比如 `"L9"`），在有 engagement_id 时会按 L3 拒绝；旧路径（无 engagement_id）本来也会拒绝，行为一致。
3. engagement 不一致时返回码用的是 `engagement_mismatch`（卡上允许二选一）。

## 8. 豁免 / 工具副产品申报

- 改 `server.py` 时 `Edit` 工具被权限拦了，按 Capability 改用**仓外**临时脚本 `C:\Users\38628\AppData\Local\Temp\task074_patch_server.py` 做三处精确替换，每处都先断言「命中数 == 1」。跑完已用 python `os.remove` 删掉（输出 `removed True`）。
- 反向验证用的仓外备份 `%TEMP%\task074_server_bak.py`：已删（`backup removed: True`）。
- `tests/unit/test_data_level_authority.py` 里一处断言收紧，是用 `.venv/Scripts/python.exe -c` 内联做的唯一命中替换（输出 `ok`）。
- pytest 统一带了 `-p no:cacheprovider`，不会生成 `.pytest_cache`；`__pycache__/*.pyc` 可能被更新（gitignore 掉了，`git status` 里看不到），在此申报。
- `fde-portal/review-receipts/receipts.jsonl`、`fde-ui/review-receipts/receipts.jsonl`：开工前就有，全程未读、未改。

## 9. 遗留项

- 旧内部任务（无 engagement_id）依然**不是** fail-closed（兼容分支保留，属于显式技术债，没有宣称已全量关闭）。
- 别的会派云模型的入口（比如 orchestrator 子任务拆分、schedules 定时派单、审批放行后跑 worker）本单没排查是否也该走 `_engagement_level_blocker`，不在 Boundary 内。
- 未 commit / 未 push / 未改 TASK 状态。

## 10. 下次第一件事 / 建议下一步

- 大脑验收：按 `git diff --name-only` 核对越界，然后复跑 §4 的三条判据。
- 建议后续单子：全仓 grep `runner.submit` 和 `start_task` 的所有调用方，确认每个云派单入口都经过 `_engagement_level_blocker`（或者把这个闸下沉到 `JobRunner.submit` 一层统一拦）。
