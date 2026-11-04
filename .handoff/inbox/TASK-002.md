# TASK-002 · T1 遗留修补（tz 兜底路径 + cron_never_comes 用例）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-04 脑验收：pwsh 入口 118 passed / drift exit 0 / 突变验证 3 红→恢复绿；脑侧删两处越界探针） |
| _Boundary:_ | `G:\Agentwork_v2\v2\domain\tz.py`、`G:\Agentwork_v2\tests\conformance\test_rules.py`、`G:\Agentwork_v2\.handoff\outbox\RESULT-002b.md` |
| _Depends:_ | T1 验收通过（提交 `6439792`；基线 112 tests 全绿） |
| 手 | Claude Code（cc14 · `claude-opus-5-5` @ LLMAPI Pro） |

## 1. 目标（一句话）

把 T1 验收时登记的两条遗留补掉：`tz.py` 的 Git 时区库兜底路径算错（换台没装 tzdata 的机器会误判时区）、`cron_never_comes` 在 tzdata 装好后没有用例覆盖。

## 2. 范围（只许动这些）

- **改** `v2/domain/tz.py`（只改候选路径探测，不改 fail-closed 口径）
- **加** `tests/conformance/test_rules.py` 里的用例（**不得改**既有断言）
- **写** `.handoff/outbox/RESULT-002b.md`
- 只读：`vendor/**`、`scripts/check_contract_drift.py`、其余文件一律不动

## 3. 具体改动

### 3.1 `tz.py` 候选路径（现状 bug）

`_candidate_tzpaths()` 用 `Path(shutil.which("git")).resolve().parent.parent` 当 `<root>\mingw64`。
本机 `git` 在 `...\Git\cmd\git.exe` ⇒ 推出的 root 是 `...\Git`，候选变成
`Git\share\zoneinfo`、`Git\usr\share\zoneinfo`（都不存在）；真实库在
`...\Git\mingw64\share\zoneinfo`。

要求：**两种 git 位置都要覆盖**（`mingw64\bin\git.exe` 与 `cmd\git.exe`），
`GIT_EXEC_PATH` 分支同样补 `mingw64\share\zoneinfo`。补后给候选函数加一个测试：
直接断言候选集合里存在以 `mingw64\share\zoneinfo` 结尾的项（不要只测 `available_timezones()`——
本机 tzdata 已装，主路径会先命中，测不出兜底）。

### 3.2 `cron_never_comes` 用例（tzdata 2026.6 已装、可真算）

在 `tests/conformance/test_rules.py` 追加三条：
- `"0 9 * * *"`（每天 9 点）⇒ `cron_never_comes` 为 **False**
- `"0 0 30 2 *"`（2 月 30 日，永远不会到来）⇒ **True**
- 时区非法 `"Not/AZone"` ⇒ **False**（宁可少报、不误杀）

## 4. 判据（必须可执行，写进回执）

1. `.venv/Scripts/python.exe -m pytest tests -q` ⇒ 全绿（基线 112，新增后计数变大；既有 112 不许变红）。
2. `.venv/Scripts/python.exe scripts/check_contract_drift.py` ⇒ exit 0。
3. 回执贴：探针（`git rev-parse --show-toplevel`、`.venv/Scripts/python.exe -V`）、pytest 通过数、
   新增用例名与结果、候选路径断言的实际值。

## 5. 命令行形式（**本机权限白名单**，照抄）

只允许这几种形式，否则会被拦成 "This command requires approval"：

```
git ...
.venv/Scripts/python.exe ...          # 正斜杠，不要 .\ 或 ./ 前缀
pytest ...
```

## 6. 禁区

不改 `vendor/**`；不装依赖；不动 `pyproject.toml`；不 commit/push；不碰其它仓。

## 7. 回滚

只改一个文件、加一段用例 + 一个新回执：`git checkout -- v2/domain/tz.py tests/conformance/test_rules.py` 即可回滚。
