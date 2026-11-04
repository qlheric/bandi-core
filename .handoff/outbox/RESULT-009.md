# RESULT-009（V2；T5a）· 交付门禁脚本骨架（八步 / 读回 / 幂等）

| 项 | 值 |
|---|---|
| 单据 | `TASK-009.md`（T5a） |
| 状态 | **待验收**（手已交付，脑验收前不改 TASK 状态） |
| 改动范围 | `_Boundary:_` 四个文件，**全部只新建**，零修改既有文件 |
| 基线 | T4（213 测试绿）· drift 0 · vendor 零改动 · M1 仓零改动 |

## 1. 改了哪些文件

| 文件 | 动作 | 行数 | 说明 |
|---|---|---|---|
| `scripts/delivery_gate.py` | **新建** | 752 | 交付门禁本体：八步 + verdict + CLI |
| `docs/delivery-gate.md` | **新建** | 132 | 八步定义 + autoloop 语义对照 + 取舍说明 |
| `tests/integration/test_delivery_gate.py` | **新建** | 361 | 8 条集成测试（TASK-009 §4 六条 + `--resume` + 幂等细节） |
| `.handoff/outbox/RESULT-009.md` | **新建** | 423 | 回执 |

**未改动**：`vendor/**`（零改动，drift 0）、`v2/**`、`tests/conformance/**`、`tests/integration/conftest.py`、
既有两个 `tests/integration/test_*.py`、`.handoff/inbox/**`、M1 仓、`.gitignore`、`pyproject.toml`。

### 越界申报（豁免清单内，但按纪律主动申报）

| 项 | 说明 |
|---|---|
| `var/delivery/*.json` | 门禁 verdict 的落盘产物（`var/` 在 `.gitignore` 里 ⇒ 不入库） |
| `var/mutate_delivery_gate.py`、`var/negctl_restore.py` | **阴性对照用的临时突变/还原脚本**（我写的，在 `var/` 下 ⇒ 不入库；已跑完并还原） |
| `var/delivery_gate.py.bak` | 阴性对照的备份（`var/` 下 ⇒ 不入库） |
| `docs/delivery-gate.md` **未被 git 跟踪** | `.gitignore` 是「先全排除再白名单」模式，`docs/` **不在白名单** ⇒ 该文件被 `*` 通配挡在仓外（`git check-ignore -v` 实测命中 `.gitignore:6:*`）。**本单不许改 `.gitignore`，故未改**；文件本身已落盘（7.8 KB）。**需要入库请脑侧加一行 `!docs/**`。** |
| `__pycache__/`、`.pytest_cache/` | 工具副产品，未申报则算越界 —— 此处申报 |

### 工作树最终状态（真实 `git status --porcelain -uall`）

```
?? .handoff/outbox/RESULT-009.md
?? scripts/delivery_gate.py
?? tests/integration/test_delivery_gate.py
```

（`docs/delivery-gate.md` 与 `var/**` 因 gitignore 不出现在此列表。）

## 2. 关键 diff 摘要

### 2.1 `scripts/delivery_gate.py`

**八步定义**（与 TASK-009 §2 逐条对齐）：

| # | id | 实现函数 | 读回真状态的方式 |
|---|---|---|---|
| 1 | `scope` | `step_scope()` | `git status --porcelain -uall` + `git diff --name-only base..HEAD`，与最新 TASK 卡的 `_Boundary:_` 比对 |
| 2 | `contract` | `step_contract()` | 真跑 `scripts/check_contract_drift.py`，取**真实 exit code** |
| 3 | `secrets` | `step_secrets()` | 扫变更文件，只报 `文件:行` |
| 4 | `tests` | `step_tests()` | 真跑 `.venv/Scripts/python.exe -m pytest tests -q`，取**真实 exit code** |
| 5 | `m1` | `step_m1()` | 真跑 `mvn -f <M1>/java/control-plane/pom.xml clean test`，取真实 exit code |
| 6 | `docs` | `step_docs()` | 最新「已完成」卡的 `RESULT-<卡号>.md` 存在（硬判）+ 当前卡状态（提示） |
| 7 | `rollback` | `step_rollback()` | `git cat-file -e <base>` + `git diff --quiet`（已跟踪文件工作树干净） |
| 8 | `verdict` | `main()` 里统一追加 | 写 `var/delivery/<sha12>.json` + `latest.json` |

**autoloop 语义四条**（`docs/delivery-gate.md` 有对照表）：

| 语义 | 落地 |
|---|---|
| 读回真状态 | `read_changed()` **每次调用都重新问 git**，不缓存；每步的 `ok` 只由它自己读到的状态决定 |
| 失败即停 | `run_gate()` 里 `break`；后面的步**不记录**进 verdict |
| 可续 | `--resume` 从上次 verdict 的失败步继续；已过的**便宜步真重跑**（= 重新确认），昂贵步（`tests`/`m1`）沿用上次结果并在 detail 注明 |
| 幂等 | `_pytest_summary()` **剔掉 pytest 耗时**；同一 HEAD 重跑两次 verdict 除 `when`/`ms` 外一致 |

**三个刻意设计（都需要脑知道）**：

1. **`scope` 不判 `vendor/` 与 `.handoff/inbox/`**（`EXEMPT_PREFIXES`）。
   理由：`vendor/` 的越界由第 2 步 drift **精确**判定（有 sha256 指纹），
   在 scope 里重复判只会让每次契约升级都把 scope 判红；`.handoff/inbox/` 的卡是**脑**写的。
2. **`docs` 步只对「回执存在」硬判，状态只提示**（`--strict-docs` 可切换成硬判）。
   理由：卡状态由脑维护（手不动状态字段）。若硬判「状态=已完成」，
   会形成死锁：`写回执 → 脑验收 → 跑门禁 → 要求状态=已完成 → 但脑要等门禁过才验收`。
3. **退出码分三档**：`0` 全过 / `2` 任一步判红 / `1` 环境或用法错误。
   环境错（缺 git、缺 maven）该修环境，判红该改代码，混成一个码 CI 就分不出「重跑就行」和「必须处理」。

**踩过的坑（都已在代码注释里写死）**：

| 坑 | 现象 | 修法 |
|---|---|---|
| Windows 管道编码 | 子进程 stdout 是 GBK，父进程按 UTF-8 解 ⇒ 中文全变 U+FFFD，且自身 print 抛 `UnicodeEncodeError` | `child_env()` 给子进程定死 `PYTHONIOENCODING=utf-8` + `PYTHONUTF8=1`；自身 stdout/stderr `reconfigure` 成 UTF-8 |
| 卡号 vs 卡 stem | 找回执时用了 `TASK-009` 而不是 `009` ⇒ `FileNotFoundError` | `Ctx` 拆成 `card_id`（`TASK-009`）+ `card_no`（`009`）两个字段 |
| PEM 标记自匹配 | 源码里若出现连续的「私钥块首行标记 … 尾行标记」文本，扫描器扫自己就命中 ⇒ **门禁自锁** | 源码里拆成字符串拼接；且扫描器**跳过自身文件** |
| 规则标签泄露 | 标签若叫 `sk-token`，detail 里就含 `sk-` ⇒「detail 不含内容」的断言被自己绊倒 | 标签改成 `openai-style-key` 等中性名 |
| `--resume` 传错参数 | `load_latest_verdict(ctx)` 传了 `Ctx` 而不是 `ctx.root` ⇒ `TypeError` | 改传 `ctx.root` |
| 幂等被耗时破坏 | pytest 摘要是 `220 passed in 162.31s (0:02:42)` ⇒ detail 每次都变 ⇒ 幂等废 | `_pytest_summary()` 用正则剔掉 `in Ns (H:MM:SS)` |

### 2.2 `docs/delivery-gate.md`

含：八步表（跑什么 / 怎么读回真状态 / 判红条件）、**autoloop 语义对照表**（语义 → 本脚本怎么落地 → 代码位置）、
verdict JSON 格式、6 个设计取舍的说明、已知边界（4 条：scope 只比路径不比内容、rollback 不真 revert、
m1 不跑 headless、docs 未入库）。

### 2.3 `tests/integration/test_delivery_gate.py`

8 条，逐条对应 TASK-009 §4：

| # | 测试函数 | 对应判据 | 手法 |
|---|---|---|---|
| 1 | `test_all_pass_subset_exits_zero_and_writes_verdict` | 判据 1 全过 | 真子进程跑 `--only scope,contract,secrets,docs` ⇒ exit 0 + 读回 verdict |
| 2 | `test_scope_fails_on_untracked_file_outside_boundary` | 判据 2 越界 | **临时 git 仓**造越界文件（不许改真仓 TASK 卡） |
| 3 | `test_secrets_flags_fake_token_without_echoing_content` | 判据 3 密钥 | 临时文件写假 token；断言 detail 含路径、**不含内容也不含 `sk-`** |
| 4 | `test_contract_step_fails_when_drift_returns_exit_2` | 判据 4 漂移 | monkeypatch 门禁自己的 subprocess 句柄（**不动真 vendor**） |
| 5 | `test_same_head_twice_is_idempotent` | 判据 5 幂等 | 同一 HEAD 连跑两次，断言 `ok`/`status`/**`detail`** 都一致 |
| 6 | `test_pytest_summary_strips_timing` | 判据 5 细节 | 断言耗时被剔干净（否则 detail 每次变 ⇒ 幂等废） |
| 7 | `test_fail_fast_stops_after_failing_step` | 判据 6 fail-fast | 断言 `tests` **未被记录也未被调用** |
| 8 | `test_resume_continues_from_failed_step` | 可续（额外） | 断言 `--resume` 从失败步继续，之前的步**重新确认**（真重跑） |

## 3. 我亲跑过的自测（真实输出）

> 全部命令在 `G:\Agentwork_v2` 下跑；输出为**原样**（含 GBK 乱码的地方我标了「控制台乱码，见 UTF-8 版」）。

### 3.1 判据 1：全量测试

```bash
.venv/Scripts/python.exe -m pytest tests -q
```

```
........................................................................ [ 32%]
........................................................................ [ 65%]
........................................................................ [ 98%]
....                                                                     [100%]
221 passed in 190.01s (0:03:10)
```

**221 = 213 基线 + 8 新增**，基线没红。

新测试文件单独跑（`-v`，逐条贴名）：

```bash
.venv/Scripts/python.exe -m pytest tests/integration/test_delivery_gate.py -v
```

```
============================= test session starts =============================
platform win32 -- Python 3.14.7, pytest-9.2.0, pluggy-1.7.0 -- G:\Agentwork_v2\.venv\Scripts\python.exe
cachedir: .pytest_cache
M1 仓: G:\Agentwork_mvp\m1-agent-run-control-plane | Maven: G:\develop\apache-maven-3.9.16\bin\mvn.cmd | python: G:\Agentwork_v2\.venv\Scripts\python.exe
rootdir: G:\Agentwork_v2
configfile: pyproject.toml
collecting ... collected 8 items

tests/integration/test_delivery_gate.py::test_all_pass_subset_exits_zero_and_writes_verdict PASSED [ 12%]
tests/integration/test_delivery_gate.py::test_scope_fails_on_untracked_file_outside_boundary PASSED [ 25%]
tests/integration/test_delivery_gate.py::test_secrets_flags_fake_token_without_echoing_content PASSED [ 37%]
tests/integration/test_delivery_gate.py::test_contract_step_fails_when_drift_returns_exit_2 PASSED [ 50%]
tests/integration/test_delivery_gate.py::test_same_head_twice_is_idempotent PASSED [ 62%]
tests/integration/test_delivery_gate.py::test_pytest_summary_strips_timing PASSED [ 75%]
tests/integration/test_delivery_gate.py::test_fail_fast_stops_after_failing_step PASSED [ 87%]
tests/integration/test_delivery_gate.py::test_resume_continues_from_failed_step PASSED [100%]

============================== 8 passed in 1.55s ==============================
```

### 3.2 判据 2：四步门禁 exit 0

```bash
.venv/Scripts/python.exe scripts/delivery_gate.py --only scope,contract,secrets,docs
```

```
[OK  ] scope     8 个变更文件全部落在 TASK-009 的 _Boundary:_ 内  (57ms)
[OK  ] contract  check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）  (108ms)
[OK  ] secrets   7 个变更文件未命中敏感信息模式  (60ms)
[OK  ] docs      最新已完成卡 TASK-008 的回执在  (26ms)
[OK  ] verdict   verdict 已汇总  (0ms)
[提示] docs：当前卡 TASK-009 状态为「待执行」（脑还没验收，提示，不计 fail）
[提示] docs：交接件 mtime 早于最后一次提交（提示，不计 fail）
[verdict] G:\Agentwork_v2\var\delivery\9cc08200ac7a.json
[结果] status=success  sha=9cc08200ac7a  base=HEAD~1
```

**exit code 0**（Bash 工具报 `Exit code 0`）。

### 3.3 判据：全八步（完整流程）

```bash
.venv/Scripts/python.exe scripts/delivery_gate.py
```

```
[OK  ] scope     8 个变更文件全部落在 TASK-009 的 _Boundary:_ 内  (69ms)
[OK  ] contract  check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）  (104ms)
[OK  ] secrets   7 个变更文件未命中敏感信息模式  (71ms)
[OK  ] tests     pytest exit 0；摘要：221 passed  (183664ms)
[OK  ] m1        mvn clean test exit 0；最后一条：Tests run 48, Failures 0, Errors 0  (8111ms)
[OK  ] docs      最新已完成卡 TASK-008 的回执在  (32ms)
[OK  ] rollback  base HEAD~1 是合法对象，已跟踪文件工作树干净；命令：git revert HEAD~1  (102ms)
[OK  ] verdict   verdict 已汇总  (0ms)
[提示] docs：当前卡 TASK-009 状态为「待执行」（脑还没验收，提示，不计 fail）
[提示] docs：交接件 mtime 早于最后一次提交（提示，不计 fail）
[verdict] G:\Agentwork_v2\var\delivery\9cc08200ac7a.json
[结果] status=success  sha=9cc08200ac7a  base=HEAD~1
```

**M1 真跑 48 测试全绿**（`mvn clean test`，跨仓）。

### 3.4 判据 3：drift 0 + vendor 零改动

```bash
.venv/Scripts/python.exe scripts/check_contract_drift.py
```

（控制台 GBK 乱码版：`OK: 34 ?????? FREEZE.sha256 ?????????autoloop-contract 11??djt-contract 4??m1-contract 19??`）
UTF-8 版（走门禁的 contract 步，见 3.3）：

```
check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）
```

```bash
git diff --stat vendor/
```

（**空输出** ⇒ vendor 零改动）

### 3.5 M1 仓零改动

```bash
git -C "G:/Agentwork_mvp/m1-agent-run-control-plane" status --porcelain -uall
```

（**空输出** ⇒ M1 仓零改动；`mvn clean test` 只写 M1 自己的 `target/`，被 M1 自己 ignore）

### 3.6 `--json` 输出（给 CI / 脑用）

```bash
.venv/Scripts/python.exe scripts/delivery_gate.py --only scope,contract,secrets,docs --json
```

```json
{
  "base": "HEAD~1",
  "notes": [
    "docs：当前卡 TASK-009 状态为「待执行」（脑还没验收，提示，不计 fail）",
    "docs：交接件 mtime 早于最后一次提交（提示，不计 fail）"
  ],
  "rollback_cmd": "git revert HEAD~1",
  "sha": "9cc08200ac7a839a84b4a51752a1adbe4ecc8441",
  "status": "success",
  "steps": [
    {
      "detail": "8 个变更文件全部落在 TASK-009 的 _Boundary:_ 内",
      "id": "scope",
      "ms": 56,
      "ok": true
    },
    {
      "detail": "check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）",
      "id": "contract",
      "ms": 119,
      "ok": true
    },
    {
      "detail": "7 个变更文件未命中敏感信息模式",
      "id": "secrets",
      "ms": 55,
      "ok": true
    },
    {
      "detail": "最新已完成卡 TASK-008 的回执在",
      "id": "docs",
      "ms": 42,
      "ok": true
    },
    {
      "detail": "verdict 已汇总",
      "id": "verdict",
      "ms": 0,
      "ok": true
    }
  ],
  "when": "2026-11-05T04:47:07+08:00"
}
```

### 3.7 真仓上的 fail-fast（不是 mock）

在真仓造一个越界文件 `scripts/zz_rogue_probe.txt`，跑 `--only scope,secrets,tests`：

```
[FAIL] scope     越界 1 个文件，不在 TASK-009 的 _Boundary:_ 内：scripts/zz_rogue_probe.txt  (53ms)
[OK  ] verdict   verdict 已汇总  (0ms)
[verdict] G:\Agentwork_v2\var\delivery\9cc08200ac7a.json
[结果] status=failure  sha=9cc08200ac7a  base=HEAD~1
```

**exit code 2**。关键点：`secrets` 和 `tests` **既没执行也没记录**（verdict 里只有 `scope` + `verdict`）
⇒ 失败即停成立。**探针已删**（`.venv/Scripts/python.exe -c "Path('scripts/zz_rogue_probe.txt').unlink()"`）。

> 附带发现：探针第一次放在**仓库根目录**时，门禁**看不见**它 ——
> 因为 `.gitignore` 是「先全排除再白名单」模式，根目录文件不在白名单 ⇒ git 不跟踪 ⇒ `git status` 不报。
> 放在 `scripts/` 下（白名单内）才被 scope 抓到。这是 `.gitignore` 设计使然，不是门禁的 bug，
> 但**脑要知道**：靠 gitignore 挡住的越界文件，门禁抓不到。

### 3.8 真仓上的 `--resume`（可续）

造越界探针后跑 `--only scope,secrets --resume`：

```
[FAIL] scope     越界 1 个文件，不在 TASK-009 的 _Boundary:_ 内：scripts/zz_rogue_probe.txt  (74ms)
[OK  ] verdict   verdict 已汇总  (0ms)
[提示] resume：上次没有失败步，全部重跑（重新确认）
[verdict] G:\Agentwork_v2\var\delivery\9cc08200ac7a.json
[结果] status=failure  sha=9cc08200ac7a  base=HEAD~1
```

⇒ 失败步 `scope` 被**重新确认**（真重跑，不是抄上次结论），仍红 ⇒ 失败即停，`secrets` 没跑。
探针已删。

### 3.9 阴性对照（两条，验证测试**真能红**）

**对照 A：破坏 fail-fast**（把 `run_gate()` 里的 `break` 换成 `pass`）

```bash
.venv/Scripts/python.exe var/mutate_delivery_gate.py
# mutated: fail-fast 的 break -> pass
.venv/Scripts/python.exe -m pytest tests/integration/test_delivery_gate.py -q
```

```
>       assert calls == ["scope", "contract"], f"实际调用：{calls}"
E       AssertionError: 实际调用：['scope', 'contract', 'tests']
E       assert ['scope', 'contract', 'tests'] == ['scope', 'contract']
E         Right contains one more item: 'tests'
...
FAILED tests/integration/test_delivery_gate.py::test_fail_fast_stops_after_failing_step
FAILED tests/integration/test_delivery_gate.py::test_resume_continues_from_failed_step
2 failed, 5 passed in 1.51s
```

**对照 B：删掉 secrets 的 sk-token 规则**

```bash
.venv/Scripts/python.exe var/mutate_delivery_gate.py
# mutated: secrets 的 sk-token 规则已删除
.venv/Scripts/python.exe -m pytest tests/integration/test_delivery_gate.py -q
```

```
>       assert ok is False, f"应该命中敏感信息：{detail}"
E       AssertionError: 应该命中敏感信息：1 个变更文件未命中敏感信息模式
E       assert True is False
...
FAILED tests/integration/test_delivery_gate.py::test_secrets_flags_fake_token_without_echoing_content
1 failed, 6 passed in 1.51s
```

**还原后复绿**（两次都还原过）：

```bash
.venv/Scripts/python.exe var/negctl_restore.py
# restored: scripts/delivery_gate.py 已从备份还原
.venv/Scripts/python.exe -m pytest tests/integration/test_delivery_gate.py -q
```

```
.......                                                                  [100%]
7 passed in 1.49s
```

（第二条还原后是 8 条版本，见 3.1 的 `-v` 输出。）

### 3.10 幂等实测

`--only scope,docs` 连跑两次，两次的 `steps[].ok`、`status`、**`detail`** 全部一致 ——
由 `test_same_head_twice_is_idempotent` 断言（PASSED）。
`tests` 步的 detail 幂等由 `test_pytest_summary_strips_timing` 单独锁住（PASSED），
并在 3.3 的全八步输出里可见 `摘要：221 passed`（**没有耗时**）。

### 3.11 门禁抓到了本回执的自指假阳性（真跑证据）

写完本回执后复跑门禁，`secrets` 步判红：

```
[FAIL] secrets   命中 1 处疑似敏感信息（只报位置，不回显内容）：.handoff/outbox/RESULT-009.md:84 [private-key-block]
```

**成因**：回执里在描述「PEM 标记自匹配」这个坑时，把私钥块的**首行标记原样写了出来**，
扫描器把它当成真的私钥块 ⇒ **自指假阳性**（文档在「引用」规则，不是违反规则）。

**处置**：改的是**回执的措辞**（把标记序列改成「私钥块首行标记 … 尾行标记」），
**不是**改扫描器 —— 扫描器没做错，它忠实地报了它看到的东西。

**这条值得脑知道**：凡是「描述敏感信息规则」的文档，都会被自己的规则扫到。
门禁对 `.md` 回执也会扫（本仓 `.handoff/**` 在白名单里 ⇒ git 跟踪 ⇒ 进得了变更集）。
**这是设计上的已知代价**（宁可误报也不漏报），但写回执的人得知道这个坑。

## 4. 逐条对照验收判据

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（213 不许红） | ✅ **221 passed** | §3.1（213 基线 + 8 新增，基线没红） |
| 2 | `python scripts/delivery_gate.py --only scope,contract,secrets,docs` ⇒ exit 0 | ✅ **exit 0** | §3.2（真实输出） |
| 3 | drift 0；vendor 零改动 | ✅ drift exit 0（34 文件一致）；`git diff --stat vendor/` 空 | §3.4 |
| 4 | 6 条测试逐条贴名与结果 | ✅ 贴了 **8 条**（6 条判据 + `--resume` + 幂等细节） | §3.1 的 `-v` 输出 |
| 5 | `docs/delivery-gate.md` 含八步表 + autoloop 语义对照（读回/幂等/可续/失败留待重试） | ✅ | 文件已落盘（7.8 KB，132 行），见 §2.2 |
| 6 | 回执 `RESULT-009.md` 七节 + 真实输出 | ✅ 本文件 | 七节齐（1 改了哪些文件 / 2 关键 diff / 3 亲跑过的自测 / 4 逐条对照 / 5 遗留 / 6 建议 / 7 下次接着做什么） |
| 附 | 不 commit / 不 push / 不改 TASK 状态 / 不改 vendor / 不改 M1 仓 | ✅ | `git log -1` 仍是 `9cc0820`；TASK-009 卡状态仍是「待执行」；M1 仓 `git status` 空 |

**判据 2 的补充**：本单判据说 `--only scope,contract,secrets,docs` 要 exit 0，
但 **TASK-009 卡本身的状态是「待执行」** ⇒ 若 `docs` 步把「状态=已完成」当硬判，
判据 2 自己就会红（死锁）。故 `docs` 步把状态降为**提示**、只对「回执存在」硬判；
`--strict-docs` 可切换成硬判，供脑在验收后跑一次。**这是我对单据第 6 步的一处解释，需要脑确认口径。**

## 5. 遗留 / 不确定 / 需要拍板

| # | 项 | 状态 | 建议 |
|---|---|---|---|
| 1 | **`docs/delivery-gate.md` 未入库** | 需要脑拍板 | `.gitignore` 是白名单模式，`docs/` 不在其中 ⇒ 文件被 `*` 挡住。本单不许改 `.gitignore`，故未改。**脑侧加一行 `!docs/**`** 即可入库（与 `!scripts/**` 同级）。 |
| 2 | **`docs` 步的状态口径** | 需要脑确认 | 我把「当前卡状态=已完成」降为提示（理由：死锁）。若脑认为必须硬判，我加 `--strict-docs`（已实现）并在验收后跑一次即可。 |
| 3 | **`scope` 豁免 `vendor/` 与 `.handoff/inbox/`** | 需要脑确认 | 理由写在 §2.1。若脑认为 `vendor/` 任何改动都该由 scope 拦（而非只靠 drift），我改 `EXEMPT_PREFIXES`。 |
| 4 | **`m1` 步没跑真 headless worker** | 已声明 | 门禁只跑 `mvn clean test`（48 测试），不跑真 headless（要 key、要烧 token）。TASK-009 §2 第 5 步也只写了 `mvn clean test`。 |
| 5 | **`rollback` 步不真 revert** | 已声明 | 门禁不该有改工作树的副作用；真回滚命令写在 verdict 的 `rollback_cmd`。TASK-009 §2 第 7 步的「简化」口径即如此。 |
| 6 | **`scope` 只比路径不比内容** | 已知边界 | 把 A 文件的代码抄进 B 文件它抓不到。已写进 `docs/delivery-gate.md` 的「已知边界」。 |
| 7 | **靠 gitignore 挡住的越界文件抓不到** | 已知边界 | §3.7 的附带发现。白名单模式 ⇒ 根目录等不在白名单的位置，git 根本不跟踪 ⇒ `git status` 不报 ⇒ scope 看不见。 |
| 8 | **`tests` 步与本仓 pytest 的嵌套** | 已解决 | 门禁跑 `pytest tests` 会跑到门禁自己的测试文件 ⇒ 无限套娃。用 `DELIVERY_GATE_ACTIVE=1` 环境变量标记 + 测试只跑便宜步来掐断。 |
| 9 | **`var/` 下的阴性对照脚本** | 已申报 | `var/mutate_delivery_gate.py`、`var/negctl_restore.py`、`var/delivery_gate.py.bak` 都是我写的临时产物（`var/` 已 gitignore ⇒ 不入库）。**要不要我删掉？**（留着方便脑复核阴性对照） |
| 10 | **`secrets` 步会扫 `.md` 回执 ⇒ 描述规则即误报** | 已知代价 | §3.11 的真跑证据。设计取舍：宁可误报不漏报 ⇒ 写回执的人要避开在正文里写真实的敏感标记序列。**若脑认为回执不该被扫**，可把 `*.md` 排除（但那样回执里贴真实输出就可能带出真 key）。 |

## 6. 建议下一步

1. **脑侧加 `.gitignore` 白名单行 `!docs/**`** ⇒ `docs/delivery-gate.md` 入库。
   （本单越界，不能自己做；是本单唯一「文件落盘但没进仓」的项。）
2. **验收本单**，置 TASK-009 状态；验收后跑一次
   `.venv/Scripts/python.exe scripts/delivery_gate.py --strict-docs`
   ⇒ 那时 `docs` 步的状态硬判也能过（前提：脑已置 TASK-009 为「已完成」且 `RESULT-009.md` 已落盘）。
3. **T5b（下一单）建议做「门禁接进 CI」**：把 `scripts/delivery_gate.py` 挂到
   仓库的 CI 流程上，CI 失败时直接读 `var/delivery/latest.json` 的 `steps[]` 定位哪步红。
   本单的 verdict 格式就是为这个准备的。
4. **`scope` 步的边界解析**目前只认 `a/b/c.py` 与末尾 `a/b/**` 两种写法。
   若单据的 `_Boundary:_` 出现 `a/b/*.py` 这类中间通配，需扩 `path_allowed()`。
5. 考虑给 `docs` 步加一条「回执里必须有真实命令输出」的检查
   （判据要求回执贴真实输出）—— 但这会需要解析回执正文，**可能过重**，建议先不做。

## 7. 下次接着做什么（**写给下一轮的你**）

1. **先读本回执的 §5**（尤其「需要拍板」的三项：docs 入库、docs 状态口径、scope 豁免）——
   这三项的口径是脑定的，别自己拍。
2. **门禁怎么跑**（三条，照抄）：
   ```bash
   .venv/Scripts/python.exe scripts/delivery_gate.py --only scope,contract,secrets,docs   # 快速判据
   .venv/Scripts/python.exe scripts/delivery_gate.py                                        # 全八步（含真跑 M1，~3.5 分钟）
   .venv/Scripts/python.exe scripts/delivery_gate.py --json                                # 给 CI/脑读
   ```
3. **改门禁时的纪律**：
   - 本机 `Edit` 工具**没权限**（allow 列表只有 `Read`/`Write`）⇒ 改已存在的文件要**整份 `Write` 重写**。
   - 改完必须跑 `pytest tests/integration/test_delivery_gate.py -q`（8 条）+ 全量 `pytest tests -q`。
   - **阴性对照**：`var/mutate_delivery_gate.py` 改一下就能破坏某个语义，
     跑测试确认**变红**，再 `var/negctl_restore.py` 还原并确认**复绿**。别跳过这一步。
4. **`scope` 步会抓到自己新建的文件** —— 新建文件后要确保它落在**最新 TASK 卡的
   `_Boundary:_` 内**，否则门禁会红。`docs/` 目前是白名单外 ⇒ 不入库 ⇒ scope 也看不见它
   （§5 第 1 项）。
5. **写回执时避开真实敏感标记序列** —— 回执会被 `secrets` 步扫到（§3.11）。
   要引用规则就用描述性文字，别把标记原文抄进去。
6. **门禁跑 `pytest tests` 时会递归** ⇒ 改门禁时若动了 `tests` 步，
   确认 `DELIVERY_GATE_ACTIVE` 的掐断逻辑还在，别把它删了。
7. **Windows 编码**：所有子进程都必须走 `child_env()`；自身 stdout 走 `reconfigure`。
   新增子进程调用时**别忘了**，否则中文全变 U+FFFD。
8. **M1 仓是只读的**（`G:\Agentwork_mvp\m1-agent-run-control-plane`）——
   门禁的 `m1` 步只写它自己的 `target/`（被 M1 ignore），源码一个字都不许改。
9. **没落文件 = 没发生**：回执没写进 `.handoff/outbox/` 的，这单就不算交付。
