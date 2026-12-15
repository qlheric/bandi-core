# TASK-072　评审只读权限与 candidate 移出自动路由（P1）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：只读/路由 45 passed；Console+Portal 305 passed） |
| **_Boundary:**（只许动） | `v2/console/router.py`、`v2/console/jobs.py`、`v2/console/server.py`、`v2/console/agent_adapters.py`、`tests/unit/test_console_router.py`、`tests/unit/test_reviewer_readonly.py`（新增）、`.handoff/outbox/RESULT-072.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；**允许** `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本可写仓库外系统临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-071 已验收（`1f04ea9`） |
| **_Commit:_**（对应提交） | 8c99d21 |

## 1. 目标

把“评审角色”从路由名字变成真实权限：`review` 自动路由只保留已验证的 Codex 只读评审；`candidate`（Antigravity，`agenthub` 里 `verified=False`）不得再出现在任何自动路由/回退链；`kind=review` 的 agent job 显式传 `readonly=True`；只读模式 CLI 运行前后校验工作区源码身份，发现改动则判失败（不假装评审成功）。

## 1.5 基线（开工第一件事，贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

基线 HEAD `1f04ea9`；未跟踪 `fde-portal/review-receipts/receipts.jsonl` 既有，**不读、不改、不提交**。基线：`test_console_router.py`、portal-only 等全绿（TASK-071 已亲跑 Portal 325、FDE+Console 165）。

## 2. 契约

只改 Boundary；不要动 Portal / FDE / 前端 / 文档。

### A. `v2/console/router.py`

1. `ROUTES` 中 `KIND_REVIEW` 的 `steps` 改为**仅** `("agent:codex-cli", "Codex CLI")`；移除 `agent:antigravity`，不得把它放进任何其他自动链。
2. 不改其它四类路由、回退上限、`list_routes` 副本语义、不引入重依赖。
3. 更新 `tests/unit/test_console_router.py`：review 链断言改为仅 Codex；涉及“chain 末项”的用例改用新链末项；新增断言 Antigravity/candidate 不出现在任何 `list_routes()` 的 chain 中，且 `agenthub.get_agent("antigravity")["verified"] is False`（candidate 仍可显式评测，只是不自动路由）。

### B. `v2/console/jobs.py` + `v2/console/server.py`：review 显式 readonly

4. `JobRunner._run_one` 调 `_make_worker` 时把 job 的 `FIELD_KIND` 传入；`_make_worker(self, executor, workspace=None, kind="")` 保持向后兼容（所有旧调用 / 注入 factory 不因此报错）。
5. `kind == "review"` 的 agent job 调 agent factory 时显式传 `readonly=True`；非 review 传 `readonly=False`。仅当注入的 `agent_factory` 签名接受 `readonly`（用既有 `_takes_keyword` 方式）才传，旧的两参 factory 仍可工作（测试/兼容）。
6. `ConsoleApp._make_agent_job_worker(self, agent_id, workspace=None, *, readonly=False)`（或等价可被 jobs 以关键字传入的签名）：`_worker` 调 `agent_adapters_mod.run_agent(..., readonly=readonly, ...)`。保证现有调用/测试注入兼容。
7. 若只读 agent 不支持 readonly，`run_agent` 现有 `readonly_supported` 拒绝逻辑保持 fail-closed（不允许悄悄按可写运行）。

### C. `v2/console/agent_adapters.py`：只读源码身份前后核验

8. 新增可单测的 `workspace_source_identity(cwd: Path | str) -> str`（名称可等价）：对工作区源码做确定性摘要，必须覆盖所有普通源文件的相对路径 + 内容（文件新增/修改/删除都会改变摘要）。**不要用 `subprocess.run` 去调 git**（现有 adapter 测试 monkeypatch 了 subprocess，额外调用会破坏它们）；用纯文件系统遍历即可。建议排除只读评审不应触碰/非源码目录 `.git`、`node_modules`、`.venv`、`__pycache__`、`.pytest_cache`、`.ruff_cache`、`.mypy_cache`，但至少必须覆盖工作区里可见源文件与新建文件；对 `.bandi/context` 这类预先存在的元数据可包含（前后一致即可）。若目录不存在/不可读，返回稳定哨兵或抛 AdapterError，但不得因此把现有 `cwd=tmp_path` 的测试弄红。
9. `_run_cli(... readonly=True, cwd 非 None)`：
   - 启动子进程**之前**记录 `before = workspace_source_identity(cwd)`（冻结评审开始时的源码身份）；
   - 子进程返回后计算 `after`；若 `after != before`，无论退出码/自述结果如何，一律把结果改为 `ok=False`，`error` 至少含 `readonly_violation`，`artifacts=[]`（评审期间改了工作区 = 违规，绝不报成功）；
   - 未变化时保持原结果；`readonly=False` 不启用该守卫；`cwd is None` 不启用；
   - 只读 argv 已有行为保持：Codex 必须带 `--sandbox read-only`，Antigravity readonly 带 `--mode plan`（显式评测用）。
10. 不改 `run_agent` 默认值（仍默认 `readonly=False`）；不改无关分支。Codex 自动 review 走 `_run_cli` 即受保护。

### D. 新测试 `tests/unit/test_reviewer_readonly.py`

至少 5 组实质断言：
1. 自动 `review` 链只有 `agent:codex-cli`，不含 `agent:antigravity`；`agenthub` candidate 仍 verified=False。
2. jobs 对 `kind="review"` 把 `readonly=True` 传给接受该关键字的 agent factory；对 `kind="code"` 传 False；对不接受 `readonly` 的旧 factory 仍能调用（兼容）。
3. `ConsoleApp._make_agent_job_worker(..., readonly=True)` 调 `run_agent` 时捕获到 `readonly=True`；默认构造捕获 `readonly=False`（monkeypatch `run_agent`，不真跑 CLI）。
4. `_run_cli(get_adapter("codex-cli"), ..., cwd=tmp_workspace, readonly=True)`：
   - 阴性对照：monkeypatch `subprocess.run` 只返回 `CompletedProcess(returncode=0, stdout="ok", stderr="")` 不写文件 → `result.ok is True`；
   - 阳性负例：同样的假 `subprocess.run` 在返回前向 `cwd` 写入/修改一个文件（模拟评审者写了工作区）→ `result.ok is False` 且 error 含 `readonly_violation`；
   - 非只读对照：同样写文件但 `readonly=False` → `ok is True`（证明守卫只在只读生效）。
5. 只读 argv 显式性：捕获 `subprocess.run` 的 argv，codex readonly=True 含 `--sandbox` 后跟 `read-only`；readonly=False 含 `workspace-write`（已有测试可复用，但新文件里至少一个断言/一个负例）。
6. `workspace_source_identity` 对新增/修改/删除文件分别改变摘要（直接单测）。

测试里的假 subprocess 返回对象按现有适配器测试惯用写法；不得真调外部 CLI、不得联网、不得打印任何 key/token。

## 3. 验收判据（直接可复制；本机 PowerShell `Set-Location` 判据若被权限闸拦，回执用等价 `.venv/Scripts/python.exe -m pytest ...` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新只读/路由测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_reviewer_readonly.py tests/unit/test_console_router.py tests/unit/test_agent_adapters.py tests/unit/test_agent_readonly_gate.py -q -p no:cacheprovider` | 全绿 |
| 2 | Console + Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_jobs.py tests/unit/test_console_server.py tests/unit/test_console_adapters.py tests/unit/test_console_agenthub.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有 receipts |

## 4. 禁区

- 不改 Boundary 外文件；不 commit/push；不联网；不调其它 agent；不读/改/提交 receipts。
- 不把 candidate（Antigravity）删出 AGENTS/agenthub——它仍是 candidate，可显式只读评测；只移出自动路由。
- 不提高 `run_agent` 默认权限，不把 readonly 做成可选跳过；`readonly_violation` 时不得保留 `ok=True`。
- 不修改既有测试来放松安全断言；router 测试按新政策更新，其余旧测试若因签名兼容问题应通过兼容实现解决。
- 不顺手改 portal 发布/审批/readiness、不做数据分级（下一单）。

## 5. 回滚

回退 Boundary 源码到 `1f04ea9` 并删除新测试/回执；无数据格式变化。

## 6. 回执要求

写 `.handoff/outbox/RESULT-072.md`：探针/基线、改动文件+关键 diff（jobs→server→run_agent 的 readonly 传递链、`_run_cli` 前后身份核验、router 新链）、§3 命令真实完整输出、6 组新测试与修复前会红理由（可做临时回退/单点变异输出，不留临时改动）、遗留项、下次第一件事。禁止写 raw token/OTP/key。
