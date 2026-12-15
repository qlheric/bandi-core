# RESULT-072　对应 TASK-072（评审只读权限 + candidate 移出自动路由）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-15（任务卡日期 2026-12-16） |
| 结论 | 完成。§3 判据 1、2 全绿；判据 3 只出现 Boundary 文件、新测试和原有未跟踪文件。6 组新测试都做了定点变异：每回退一处改动，对应测试就变红；恢复后重新变绿 |

## 0. 探针 / 基线（开工第一件事）

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git status --porcelain -uall && git log --oneline -1
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-072.md
?? fde-portal/review-receipts/receipts.jsonl
1f04ea9 docs(handoff): 验收 TASK-071
```
> 这里用的是 Git Bash 的等价命令（cwd 已经是仓根），没用 PowerShell 的 `Set-Location`。`fde-portal/review-receipts/receipts.jsonl` **没读、没改**。

## 1. 改了哪些文件

| 文件 | 改了什么 | 行数（`git diff --numstat`） |
|---|---|---|
| `v2/console/router.py` | `KIND_REVIEW` 的 steps 只保留 `("agent:codex-cli", "Codex CLI")`；同步改了 note 和模块 docstring 表格 | +5 / −3 |
| `v2/console/jobs.py` | `_run_one` 把 `kind=job[FIELD_KIND]` 传给 `_make_worker`；`_make_worker(executor, workspace=None, kind="")`：agent 分支在 factory 接受 `readonly` 时显式传 `readonly=(kind=="review")` | +24 / −7 |
| `v2/console/server.py` | `_make_agent_job_worker(agent_id, workspace=None, *, readonly=False)` 把 `readonly=readonly` 传给 `run_agent`；orchestrator 遇到 `readonly=True` 时抛 `AgentAdapterError`，直接拒绝 | +14 / −2 |
| `v2/console/agent_adapters.py` | 新增 `workspace_source_identity` / `IDENTITY_EXCLUDED_DIRS` / `IDENTITY_MISSING` / `READONLY_VIOLATION`；`_run_cli` 在只读且 `cwd` 不为空时，跑前、跑后各算一次源码身份 | +76 / −0 |
| `tests/unit/test_console_router.py` | review 链断言改成只有 Codex；“链末项”用例改成 `agent:codex-cli`；新增 `test_candidate_agent_is_not_in_any_auto_route` | +24 / −7 |
| `tests/unit/test_reviewer_readonly.py`（新增） | 10 个用例，覆盖 §D 1–6 | 新文件 |
| `.handoff/outbox/RESULT-072.md` | 本回执 | 新文件 |

**豁免申报**
- 跑 pytest 时产生了 `__pycache__/` 和 `*.pyc`（已被 gitignore；所有命令都带了 `-p no:cacheprovider`）。
- 修改已有文件时，用 `.venv/Scripts/python.exe -`（stdin 内联脚本）做逐处唯一命中的精确替换，每处都 `assert count==1`。改动保留了原文件换行风格：jobs / agent_adapters / test_console_router 的工作副本原本就是 CRLF，router / server 是 LF。git 出现的 “CRLF will be replaced by LF” 警告是工作副本原有状态带来的，索引内容仍是 LF。
- 在**仓库外**系统临时目录写过一次性变异脚本 `C:/Users/38628/AppData/Local/Temp/t072_mut.py`。脚本每次变异后都恢复原字节，并核对 sha256 一致。跑完已删除，删除命令输出“已删除”。仓库内没有残留临时文件。

## 2. 关键 diff

### 2.1 router 新链（A）
```python
        "note": "跨家族只读审查（不与 code 同源；仅已验证的 Codex）",
        "steps": (
            ("agent:codex-cli", "Codex CLI"),
        ),
```
- 其它四类路由、`MAX_FALLBACKS` / `MAX_ATTEMPTS`、`list_routes` 副本语义都没动。
- Antigravity 仍然留在 `AGENTS` / `agenthub` 里，`verified=False`；adapter 也还在，可以显式只读评测。

### 2.2 readonly 怎么一路传到 run_agent（B）
`jobs._run_one` → `_make_worker(..., kind=job["kind"])` → `agent_factory(profile, [workspace=], readonly=bool)` → `ConsoleApp._make_agent_job_worker(..., readonly=)` → `run_agent(..., readonly=readonly)`
```python
# jobs.py
            agent_kwargs: dict[str, Any] = {}
            if workspace is not None and _takes_keyword(self._agent_factory, "workspace"):
                agent_kwargs["workspace"] = workspace
            if _takes_keyword(self._agent_factory, "readonly"):
                agent_kwargs["readonly"] = (
                    router_mod.normalize_kind(kind) == router_mod.KIND_REVIEW
                )
            return self._agent_factory(str(_profile), **agent_kwargs)
# server.py
                readonly=readonly,      # run_agent 调用里新增
```
- **兼容性**：只有 factory 签名接受 `readonly`（或 `**kwargs`）时才传。旧的两参或一参 factory 照常可用，有测试覆盖。
- 回退出来的子 job 会沿用父 job 的 `kind`，所以 review 链以后即使变长，回退项也是只读。
- 如果显式写了 `executor` 再加 `kind=review`，也会按只读执行，这比原来更严。
- 不支持只读的 adapter 仍由 `run_agent` 现有逻辑 `readonly and not adapter.readonly_supported ⇒ AgentAdapterError` 拒绝，没有放宽。

### 2.3 `_run_cli` 跑前、跑后核对源码身份（C）
```python
    guard_readonly = bool(readonly) and cwd is not None
    identity_before = workspace_source_identity(cwd) if guard_readonly else ""
    ... subprocess.run(...) ...
    if guard_readonly:
        identity_after = workspace_source_identity(cwd)
        if identity_after != identity_before:
            return AdapterResult(ok=False, exit=result.returncode, text=text[:200],
                duration_ms=duration_ms,
                error=f"{READONLY_VIOLATION}: 只读运行期间工作区源码被改动（before=… after=…）",
                executor=adapter.id, artifacts=[])
```
- `workspace_source_identity`：用 `os.walk` 遍历文件系统，不调 git，也不调 subprocess。按相对路径排序后，把每个文件的“路径 + 全部内容”喂进 sha256，因此新增、修改、删除、改名都会改变摘要。单个文件读不了时写入 `<unreadable>` 标记。目录不存在时返回 `"missing"`。
- 排除目录：`.git` `node_modules` `.venv` `__pycache__` `.pytest_cache` `.ruff_cache` `.mypy_cache`，以及 **`var`**（见遗留项 1）。
- 只读 argv 没变：Codex 仍是 `--sandbox read-only`，Antigravity readonly 仍是 `--mode plan`。`run_agent` 默认仍是 `readonly=False`。

## 3. §3 判据命令真实输出

> 本机 Git Bash 环境下，用卡片注明的等价形式 `.venv/Scripts/python.exe -m pytest ...`（cwd 已是仓根），没用 PowerShell 的 `Set-Location`。

**判据 1**（全部变异恢复后复跑的最终结果）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_reviewer_readonly.py tests/unit/test_console_router.py tests/unit/test_agent_adapters.py tests/unit/test_agent_readonly_gate.py -q -p no:cacheprovider
.............................................                            [100%]
45 passed in 0.22s
```

**判据 2**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_jobs.py tests/unit/test_console_server.py tests/unit/test_console_adapters.py tests/unit/test_console_agenthub.py tests/unit/test_portal_only.py -q -p no:cacheprovider
........................................................................ [ 23%]
........................................................................ [ 47%]
........................................................................ [ 70%]
........................................................................ [ 94%]
.................                                                        [100%]
305 passed in 126.90s (0:02:06)
```

**判据 3**
```
$ git status --porcelain -uall
 M tests/unit/test_console_router.py
 M v2/console/agent_adapters.py
 M v2/console/jobs.py
 M v2/console/router.py
 M v2/console/server.py
?? .handoff/inbox/TASK-072.md
?? fde-portal/review-receipts/receipts.jsonl
?? tests/unit/test_reviewer_readonly.py
```
> 上面是写回执**之前**的状态。写完本回执后会多一行 `?? .handoff/outbox/RESULT-072.md`，它也在 Boundary 内。

## 4. 6 组新测试，以及修复前为什么会红（定点变异实测）

变异脚本每次只改一处，跑 `tests/unit/test_reviewer_readonly.py tests/unit/test_console_router.py -q --tb=no -rf`，然后恢复原字节并核对 sha256。下面是原始输出（控制台 GBK 编码把中文标题显示成乱码，这里把标题还原成中文，FAILED 行和计数照原样贴出）：

| 变异（回退哪一处） | 结果 | 变红的用例 |
|---|---|---|
| M1 router 把 `agent:antigravity` 加回 review | exit=1，`4 failed, 29 passed` | `test_reviewer_readonly::test_auto_review_route_is_codex_only_and_candidate_excluded`；`test_console_router::test_review_chain_is_cross_family` / `test_candidate_agent_is_not_in_any_auto_route` / `test_next_in_chain_is_empty_at_the_end_of_the_chain` |
| M2 jobs 不传 readonly（`if False:`） | exit=1，`2 failed, 31 passed` | `test_jobs_pass_readonly_true_for_review_and_false_for_code`、`test_jobs_make_worker_readonly_via_kwargs_factory` |
| M3 server 不把 `readonly=` 转给 run_agent | exit=1，`1 failed, 32 passed` | `test_console_app_agent_worker_forwards_readonly` |
| M4 `_run_cli` 关闭只读守卫 | exit=1，`1 failed, 32 passed` | `test_run_cli_readonly_violation_when_workspace_written` |
| M5 codex 只读 argv 改成 workspace-write | exit=1，`1 failed, 32 passed` | `test_codex_readonly_argv_uses_read_only_sandbox` |
| M6 身份摘要不包含文件内容 | exit=1，`2 failed, 31 passed` | `test_run_cli_readonly_violation_when_workspace_written`、`test_workspace_source_identity_changes_on_add_modify_delete` |

每次变异后脚本都打印“已恢复，sha256 一致”。恢复后判据 1 复跑结果是 45 passed（见 §3）。

各组覆盖内容：
1. **路由**：review 链 == `("agent:codex-cli",)`；所有路由的 chain 都不含 antigravity；antigravity 的 `verified is False`，codex 的 `verified is True`。
2. **jobs**：真走 `submit` → 后台 `_run_one` 链路，`kind=review` 时 factory 收到 `True`，`kind=code` 时收到 `False`；旧的两参 / 一参 factory 照常被调用；`**kwargs` factory 也能收到 readonly。
3. **server**：monkeypatch `run_agent` 后，`readonly=True` 和默认调用分别捕获到 `[True, False]`；orchestrator 加 readonly 会抛 `AgentAdapterError`。
4. **守卫三件套**：阴性对照（不写文件 ⇒ ok=True）；阳性负例（写了 `src/app.py` ⇒ ok=False，error 含 `readonly_violation`，`artifacts==[]`，`summarize_result` 也判失败）；非只读对照（写了文件但 readonly=False ⇒ ok=True）。
5. **argv**：readonly 时 `--sandbox` 后面是 `read-only`，且不含 `workspace-write`；非只读时是 `workspace-write`，且不含 `read-only`。
6. **身份摘要**：同一状态两次结果一致；新增、修改（同长度不同内容）、删除后回到基线、改名都会让摘要变化；排除目录里的变化不影响摘要；目录不存在时返回哨兵。

测试里的假 `subprocess.run` 返回 `subprocess.CompletedProcess(argv, returncode=0, stdout="ok", stderr="")`，`_command_for` 也被 monkeypatch 了。没有真调外部 CLI，没有联网，也没有打印任何 key / token。

## 5. 遗留项 / 需要大脑拍板

1. **身份摘要排除了 `var/`**，这一项不在卡片建议的排除列表里。原因：Console 默认 `cwd=repo_root`（没有 worktree 时），服务进程会在评审期间往 `var/console/*.jsonl` 写流水，不排除就会误报 `readonly_violation`。代价是：评审者如果只往 `var/` 里写，不会被发现。**需要拍板**：保留排除，还是改成只排除 `var/console`。
2. **cwd=repo_root 时的并发误报风险**：评审期间，大脑或 Portal 改了仓里其它文件（例如 `.handoff/`、`fde-portal/review-receipts/`）也会被判成违规。这样会多判失败、不会漏判，方向上偏安全，但可能误伤。建议后续让 review job 固定在独立 worktree 里跑。
3. **性能**：每次只读运行会把工作区所有源文件完整读两遍（分 1MB 块流式读取）。大仓会增加 IO 时间，但不影响正确性。
4. **只读守卫只覆盖 `_run_cli`**（Codex / agy / minimax / hermes / opencode 走这条路径）。claude / kimi / zcode / zai / cursor-pty 分支没加，按契约 §C.10 没动无关分支。它们目前也不在自动 review 链上。
5. 这次额外加了一处 fail-closed：`_make_agent_job_worker("orchestrator", readonly=True)` 会直接抛错，因为编排器没有只读模式，不能悄悄按可写运行。这只影响新出现的 readonly=True 路径，旧调用默认 False，行为不变。如果大脑认为越界，可以单独回退这 5 行。

## 6. 下次接着做什么

- 大脑验收后，按卡片说的下一单处理数据分级 / Portal 发布审批（本单没碰）。
- 遗留项 1 和 2 拍板后，如果要改成 worktree 隔离或收窄 `var` 排除，再开单处理。

---
本单**没有 commit / push**，没改 TASK 状态，没调用其它 agent，没联网，没读也没改 receipts。
