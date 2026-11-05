# RESULT-017（V2；T10a-2）· 可装配包：verify 运行层 + copier + 备用机装配步骤

| 项 | 值 |
|---|---|
| 状态 | **待脑验收**（手已完工，未 commit / 未改 TASK 状态 / 未 push） |
| 单据 | `TASK-017`（V2；T10a-2） |
| 日期 | 2026-11-05 |
| 边界 | 只动了 `scripts\verify.py`（改）、`scripts\touchstone.py`（改）、`copier.yml`（新建）、`docs\备用机装配步骤.md`（新建）、`tests\conformance\test_packaging.py`（改）、本回执 |

---

## 一、改了哪些文件

| 文件 | 动作 | 说明 |
|---|---|---|
| `scripts/verify.py` | **改** | 填**运行层**四项（`contract` / `conformance` / `m1` / `event-e2e`），全是真跑；**exit 3 作废**（不再有「未实现」这个状态）；加 `--m1-base-url` / `--checks`；加嵌套哨兵 `V2_VERIFY_NESTED` |
| `scripts/touchstone.py` | **改** | 加 `--include-handoff`（连单据一起扫，供人工审计）；默认行为与输出/退出码语义**一字未变** |
| `copier.yml` | **新建** | copier 模板配置：`_subdirectory` / `_exclude` / 三个问题 / `_tasks: []` |
| `docs/备用机装配步骤.md` | **新建** | 一页八步装配指南（可勾选），含常见坑表 |
| `tests/conformance/test_packaging.py` | **改** | 13 条新用例；改掉 1 条作废的 exit-3 断言 |
| `.handoff/outbox/RESULT-017.md` | **新建** | 本回执 |

**未动**：`v2/**`、`vendor/**`（契约零改动，见 §六）、既有测试文件、任何 TASK 卡状态、`.gitignore`。

### 关键 diff 摘要

- `scripts/verify.py`（+519 / −68）：
  - 删掉「故意 exit 3」的占位逻辑与 `RUNTIME_CHECKS` 清单 ⇒ **exit 3 作废**；
  - 新增 `RUNTIME_CHECK_IDS = ("contract", "conformance", "m1", "event-e2e")`；
  - 新增 `check_contract` / `check_conformance` / `check_m1` / `check_event_e2e` / `run_runtime`；
  - 新增 `validate_m1_base_url`（非法 ⇒ `EnvError` ⇒ exit 1）；
  - `CheckResult` 加 `skipped` 字段（**SKIP 不算绿**，不计入通过数）；
  - 新增 `M1_HINT = "先起 M1（scripts/dev_up.ps1）"` —— M1 连不上时**必须**出现在提示里。
- `scripts/touchstone.py`（+46 / −9）：`scan()` / `iter_text_files()` 加 `include_handoff` 关键字参数；
  新增 `skip_dirs()` 与 `HANDOFF_DIRNAME`；CLI 加 `--include-handoff`。
- `tests/conformance/test_packaging.py`（+307 / −13）：见 §五。

---

## 二、口径（**每条检查的判据与实现口径**）

### 2.1 运行层四项

| id | 判据 | 实现口径 |
|---|---|---|
| `contract` | 契约指纹一致 | **子进程**跑 `scripts/check_contract_drift.py --root <root>`，取**真实 exit code**：0 ⇒ OK；2 ⇒ FAIL（漂移）；其它 ⇒ FAIL |
| `conformance` | conformance 全绿 | **子进程**跑 `<venv python> -m pytest tests/conformance -q`（cwd = root），exit 0 ⇒ OK，打印 pytest **摘要行** |
| `m1` | M1 真健康 | GET `<M1_BASE_URL>/healthz` ⇒ **200** 且 `ok=true` 且**未降级**（`degraded` 显式 `true` ⇒ FAIL；**该字段缺失按「未降级」处理** —— 早期 M1 没这字段，它随 T9c 才加）。**连不上 ⇒ FAIL**（不是 SKIP） |
| `event-e2e` | 一个事件端到端 | `v2.chain.run_dispatch_guarded`（**不传 worker** ⇒ 不联网跑 LLM）对**真 M1** 投一条，`time.monotonic()` **计时**；成功且 `elapsed < 30s` ⇒ OK（打印 `run_id` 与耗时） |

**M1 地址优先级**：`--m1-base-url` > 环境变量 `M1_BASE_URL` > 缺省 `http://127.0.0.1:18085`。
**地址非法**（非 http/https / 无主机名）⇒ `EnvError` ⇒ **exit 1**（不是判红）。

### 2.2 退出码语义（**exit 3 作废**）

| 码 | 含义 |
|---|---|
| `0` | 被跑的那几层**全绿** |
| `2` | 有红（**有效结论**，不是脚本坏了） |
| `1` | 环境/用法错误（root 不存在、venv 不在、`M1_BASE_URL` 非法、仓根不像本仓） |

> **为什么 3 作废**：T10a-1 时期运行层是「故意未实现 ⇒ exit 3」（防假绿）。
> 现在运行层是真跑的 ⇒ 「未实现」这个状态**不存在了** ⇒ 留着 3 会让
> 「跑不动」（环境问题，该是 1）和「跑红了」（该是 2）分不清。

### 2.3 `--checks`（只跑运行层的某几项）

**为什么有它**：`conformance` 要跑一次全量测试（几十秒），其余三项各只要几秒。
**不许拿它骗人**：没被选中的项打印成 `[SKIP] <id> 未选中`，且**不计入通过数**。

### 2.4 嵌套哨兵 `V2_VERIFY_NESTED`（**防递归，不是功能开关**）

`conformance` 那项会起 pytest 子进程；pytest 里的 `test_packaging.py` 又会反过来调
本脚本的 CLI ⇒ 不设防就是**无限递归**。
⇒ 起 pytest 子进程时注入 `V2_VERIFY_NESTED=1`；本脚本看到它 ⇒ `conformance` 项
记成 `[SKIP]`（**不算红，也不算绿**）。

**为什么不用「不跑」**：不跑会让内层 verify 的结论看起来像「全绿」——
那正是本脚本要防的假绿。SKIP 明说「这一项没验」。

### 2.5 `touchstone --include-handoff`

* 默认**跳过** `.handoff/`（单据里有「规则示例」⇒ 扫它就是自我指涉假阳性）；
* `--include-handoff` ⇒ **这一次**扫描把 `.handoff/` 也扫进去；
* **输出与退出码语义不变**（0 无命中 / 2 有命中 / 1 环境错误）；
* **只放开 `.handoff/`**：`.git/` / `.venv/` / `vendor/` 等照跳（有用例钉住）。

### 2.6 `copier.yml`

| 项 | 值 | 为什么 |
|---|---|---|
| `_subdirectory` | `.` | 模板根 = 仓根 |
| `_exclude` | `.git/`、`.venv/`、`var/`、`__pycache__/`、`.pytest_cache/`、`*.py[cod]`、`*.pyo`、`*.log`、`review-receipts/` | 运行产物与历史不入包 |
| **`vendor/`** | **保留**（**不在** `_exclude` 里） | 它是**冻结契约**的只读真源（`FREEZE.sha256` 记着逐文件指纹）⇒ 契约不随包 ⇒ 装出来的机器跑不了 `check_contract_drift.py` ⇒ 验收第一步就红 |
| 三个问题 | `project_name` / `m1_repo` / `m1_base_url` | 任务卡 §2.3 逐条对齐，缺省值 = 本机现状 |
| `_tasks` | `[]`（**留空**） | copier 的 `_tasks` 是「拷完自动执行命令」⇒ 装配必须**人看着做**。让 copier 偷偷跑 ⇒「拷贝返回 0」被误读成「装好了」 |
| `_templated` | **没有** | 本仓代码里**没有** Jinja 占位符 ⇒ 一个都不该被模板化 |

---

## 三、我亲跑过的命令与**真实输出**

### 3.1 判据 1：全量测试 ⇒ **364 passed**

```
> .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 19%]
........................................................................ [ 39%]
........................................................................ [ 59%]
........................................................................ [ 79%]
........................................................................ [ 98%]
....                                                                     [100%]
364 passed in 201.75s (0:03:21)
```

**基线对照**（本单开工前，同一台机器、同一命令）：

```
> .venv/Scripts/python.exe -m pytest tests -q
351 passed in 198.36s (0:03:18)
```

⇒ **351 + 13 = 364**，增量正好 13 条（§五）。**修好的 healthz 那条也绿**
（`tests/integration/test_m1_client_http.py::test_healthz_reports_ok` 在 364 里）。

### 3.2 判据 2：真跑运行层（M1 起在 18085）⇒ **exit 0，四项全 OK**

```
> .venv/Scripts/python.exe scripts/verify.py --level runtime
[OK] contract OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）
[OK] conformance conformance 全绿（300 passed in 12.10s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_27d3a0cb-2653-47f4-b52e-a49230a5d53e，耗时 0.06s（< 30s）
运行层：4/4 项通过
```

退出码 **0**（工具显示 `Exit code 0`）。**event-e2e 耗时 0.06s < 30s** ✓

> `contract` 那一行在真实控制台上是 GBK 乱码（`OK: 34 ���ļ���…`）——
> 那是**终端编码**问题不是脚本问题（`check_contract_drift.py` 自己的输出，
> 它没做 UTF-8 强转）。`verify.py` 自己的输出全是正常的 UTF-8。
> **本单没改 `check_contract_drift.py`**（不在边界内）⇒ 见 §七「建议下一步」。

### 3.3 判据 3：`--level all` ⇒ **exit 0，两层 9/9 全绿**

```
> .venv/Scripts/python.exe scripts/verify.py --level all
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 16 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）
[OK] conformance conformance 全绿（300 passed in 12.20s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_27d3a0cb-2653-47f4-b52e-a49230a5d53e，耗时 0.09s（< 30s）
运行层：4/4 项通过
```

### 3.4 判据 4：**M1 不在时** ⇒ **exit 2 且 `m1` 项 FAIL**（**不许 SKIP 假绿**）

杀掉 M1 进程（`taskkill /F /IM java.exe`）后重跑：

```
> .venv/Scripts/python.exe scripts/verify.py --level runtime
[OK] contract OK: 34 个文件与 FREEZE.sha256 一致（…）
[OK] conformance conformance 全绿（300 passed in 12.39s）
[FAIL] m1 M1 连不上（http://127.0.0.1:18085/healthz）：<urlopen error [WinError 10061] 由于目标计算机积极拒绝，无法连接。> —— 先起 M1（scripts/dev_up.ps1）
[FAIL] event-e2e 投事件失败（2.08s）：POST http://127.0.0.1:18085/runs 连不上 M1：[WinError 10061] 由于目标计算机积极拒绝，无法连接。> —— 先起 M1（scripts/dev_up.ps1）
运行层：2/4 项通过
未通过：m1、event-e2e
```

退出码 **2**（工具显示 `Exit code 2`）。**没有 `[SKIP] m1`** ✓
**提示语「先起 M1（scripts/dev_up.ps1）」在** ✓

### 3.5 判据 5：`copier.yml` 与 `docs/备用机装配步骤.md` 存在且内容齐全

```
> ls -la copier.yml docs/备用机装配步骤.md
copier.yml                       （2.4 KB）
docs/备用机装配步骤.md            （8.3 KB）
```

**`copier.yml` 的 YAML 合法性 —— 真跑过 pyyaml 解析**（**临时装的，验完已卸**）：

```
> .venv/Scripts/python.exe -m pip install pyyaml   # 临时，不进 pyproject
> .venv/Scripts/python.exe -c "import yaml; d=yaml.safe_load(open('copier.yml')); ..."
YAML PARSE OK, top keys: ['_subdirectory', '_exclude', 'project_name', 'm1_repo', 'm1_base_url', '_tasks']
_subdirectory = '.'
_exclude = ['.git/', '.venv/', 'var/', '__pycache__/', '.pytest_cache/', '*.py[cod]', '*.pyo', '*.log', 'review-receipts/']
_tasks = []
project_name -> type= str default= 'agentwork-v2'
m1_repo -> type= str default= 'G:\\Agentwork_mvp\\m1-agent-run-control-plane'
m1_base_url -> type= str default= 'http://127.0.0.1:18085'

> .venv/Scripts/python.exe -m pip uninstall -y pyyaml
Successfully uninstalled PyYAML-6.0.3
```

> **这里踩过一个真坑（已修）**：`_exclude` 里裸写 `*.pyc` ⇒ YAML 把 `*` 当**锚点引用**
> ⇒ 解析器报 `ScannerError: expected alphabetic or numeric character` ⇒
> **copier 根本用不了这份配置**。改成 `"*.py[cod]"`（带引号 / 用字符类）后正常。
> 仓里的测试用**文本断言**钉住了这条（不许裸 `*` 列表项），且**没为此新增依赖**。

### 3.6 凭据扫描（判据 6）

```
> .venv/Scripts/python.exe scripts/touchstone.py
命中 0 处
```
退出码 **0**。

```
> .venv/Scripts/python.exe scripts/touchstone.py --include-handoff
命中 2 处
.handoff/inbox/TASK-016.md:48 [auth-token-assignment]
.handoff/outbox/RESULT-016.md:71 [auth-token-assignment]
```
退出码 **2**。**这两处都是规则示例**（取证）：

```
.handoff/inbox/TASK-016.md:48  ->  3. touchstone：`AUTH_TOKEN = "abcdefghijklmnop1234"` ⇒ 命中。
.handoff/outbox/RESULT-016.md:71  ->  **现象**：`TASK-016.md` 第 48 行写着规则示例 `AUTH_TOKEN = "abcdefghijklmnop1234"` ⇒ 扫单据会命中**规则文档自己**。
```

⇒ **正是「自我指涉假阳性」**，也正是默认跳过 `.handoff/` 的理由。
（输出**不含**凭据原文 —— 报告本身不会变成第二份泄露源。）

### 3.7 嵌套哨兵真跑（`V2_VERIFY_NESTED=1`）

```
> V2_VERIFY_NESTED=1 .venv/Scripts/python.exe scripts/verify.py --level runtime
[OK] contract OK: 34 个文件与 FREEZE.sha256 一致（…）
[SKIP] conformance 嵌套调用（pytest 套娃），本项未验 —— 不计入通过数
[FAIL] m1 M1 连不上（…） —— 先起 M1（scripts/dev_up.ps1）
[FAIL] event-e2e 投事件失败（2.09s）：… —— 先起 M1（scripts/dev_up.ps1）
运行层：1/3 项通过（另有 1 项未选中，不计入通过数）
```

⇒ **无递归**，且 SKIP 项**不计入通过数**。

---

## 四、反向验证（**每条红灯用例都真能变红**）

### 4.1 `--include-handoff` 改成不放开 `.handoff/` ⇒ 用例变红

```
（改坏：skip_dirs() 里删掉 include_handoff 那两行）
> .venv/Scripts/python.exe -m pytest tests/conformance/test_packaging.py -q -k "include_handoff"
E       AssertionError: []
E       assert 0 == 1
FAILED tests/conformance/test_packaging.py::test_touchstone_include_handoff_scans_handoff_dir
1 failed, 1 passed, 38 deselected in 0.28s
```

**恢复后**：

```
> .venv/Scripts/python.exe -m pytest tests/conformance/test_packaging.py -q -k "include_handoff"
2 passed, 38 deselected in 0.46s
```

### 4.2 `m1` 项改成「连不上 ⇒ SKIP 假装绿」⇒ 两条用例变红

```
（改坏：except 分支改成 return CheckResult("m1", False, "SKIPPED", skipped=True)）
> .venv/Scripts/python.exe -m pytest tests/conformance/test_packaging.py -q -k "m1"
E         [SKIP] m1 SKIPPED
E         运行层：0/0 项通过（另有 4 项未选中，不计入通过数）
E         assert 0 == 2
FAILED tests/conformance/test_packaging.py::test_verify_runtime_m1_check_fails_when_unreachable
FAILED tests/conformance/test_packaging.py::test_verify_runtime_exits_2_when_m1_unreachable
2 failed, 4 passed, 34 deselected in 6.34s
```

**恢复后**：

```
> .venv/Scripts/python.exe -m pytest tests/conformance/test_packaging.py -q
41 passed in 10.34s
```

⇒ 两条用例确实在**守「不许假绿」**这条纪律，不是摆设。

### 4.3 阴性对照（契约零漂移）

```
> .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）

> git diff --stat -- vendor/
（空 —— 契约一个字没动）
```

---

## 五、测试清单（13 条新增 + 1 条改写）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | `test_verify_runtime_no_longer_exits_3`（**改写**了旧的 `test_verify_all_exits_3_while_runtime_unimplemented`） | T10a-2：运行层已实现 ⇒ **不再有 exit 3**；M1 不可达 ⇒ exit 2 |
| 2 | `test_verify_runtime_reports_exit_1_on_bad_root` | root 不存在 ⇒ exit 1 |
| 3 | `test_verify_runtime_exits_1_when_venv_missing` | venv 不在 ⇒ exit 1（**与判红 2 分开**） |
| 4 | `test_touchstone_include_handoff_scans_handoff_dir` | 带 flag ⇒ 命中 `.handoff/`；**不带 ⇒ 不命中**；**仍不回显原文**；JSON 模式照旧 |
| 5 | `test_touchstone_include_handoff_still_ignores_other_skip_dirs` | 只放开 `.handoff/`，`.git/`/`.venv/` 照跳 |
| 6 | `test_verify_runtime_m1_check_passes_with_healthy_stub` | `http.server` 桩回 `{"ok":true,"degraded":false}` ⇒ **OK** |
| 7 | `test_verify_runtime_m1_check_fails_on_http_500` | 桩回 500 ⇒ **FAIL** |
| 8 | `test_verify_runtime_m1_check_fails_on_degraded` | `degraded=true` ⇒ FAIL |
| 9 | `test_verify_runtime_m1_check_fails_when_unreachable` | 不可达 ⇒ FAIL + 「先起 M1」+ **不许 SKIP** |
| 10 | `test_verify_runtime_rejects_invalid_m1_base_url` | 非法地址 ⇒ `EnvError`（exit 1） |
| 11 | `test_verify_runtime_exits_2_when_m1_unreachable` | M1 不可达 ⇒ `m1` 项 FAIL 且整体 **exit 2** |
| 12 | `test_copier_yml_exists_and_has_required_keys` | `copier.yml` 存在 + 五个键 + 三个问题键 + **`vendor/` 不许被排除** |
| 13 | `test_copier_yml_has_no_bare_star_glob` | **不许裸 `*` 列表项**（YAML 锚点坑） |
| 14 | `test_docs_assembly_guide_exists_and_covers_steps` | 装配文档存在且覆盖关键动作 |

**任务卡 §2.5 要求 ≥4 条** ⇒ 实交付 **13 条新增**（另 1 条旧用例因 exit 3 作废而改写）。
**全部用 `tmp_path` 造小仓 / HTTP 桩，不依赖真仓现状**（沿用 T10a-1 的封闭性纪律）。

---

## 六、边界与豁免申报

### 6.1 越界检查

```
> git status --short
 M scripts/touchstone.py
 M scripts/verify.py
 M tests/conformance/test_packaging.py
?? "docs/备用机装配步骤.md"
```

**四个文件全部在 TASK-017 的 `_Boundary:_` 里**（`copier.yml` 因 `.gitignore` 未显示，见 §7.1）。

### 6.2 工具副产品申报（豁免清单：运行产物 / 缓存，不算越界）

| 产物 | 说明 |
|---|---|
| `var/verify-runtime-chain.jsonl` | **运行层 `event-e2e` 写的事实日志**（追加式，只记事实）。**已清理。** |
| `var/dev_up.log`、`var/dev_up.pid` | 我起 M1 时的临时日志。**已清理。** |
| `var/touchstone.bak.py`、`var/verify.bak.py`、`var/_break_m1.py` | **反向验证**用的备份与改坏脚本。**已清理。** |
| `__pycache__/`、`.pytest_cache/` | pytest / import 产物（`.gitignore` 已排除） |

### 6.3 进程清理（纪律要求「结束杀进程」）

```
> taskkill /F /IM java.exe
成功: 已终止进程 "java.exe"，PID 为 3380。

> tasklist /FI "IMAGENAME eq java.exe"
信息: 没有运行的任务匹配指定标准。

> tasklist /FI "PID eq 8888" /V
pwsh.exe  8888  Console  1  102,432 K  Running  QLHAI\38628  0:00:02  claude
```

⇒ **M1 JVM 已杀**（`taskkill` 后 `tasklist` 确认「没有运行的任务匹配」）。
剩下的 `pwsh.exe 8888` 是 **Claude Code 自己的宿主 shell**（窗口标题 `claude`），
**不是我起的**（我起的 `dev_up.ps1` 进程 pid=9668，在 java 被杀时自己退出了）。

### 6.4 契约零改动

`git diff --stat -- vendor/` 为空；`check_contract_drift.py` ⇒ `OK: 34 个文件与 FREEZE.sha256 一致`。

### 6.5 没做的事（纪律）

**未 commit / 未 push / 未改 TASK-017 卡的状态 / 未派活给别的 agent。**

---

## 七、遗留项 & 建议下一步（**需要脑拍板**）

### 7.1 【阻塞交付】`copier.yml` 被 `.gitignore` 挡住 ⇒ **进不了仓 = 没发生**

```
> git check-ignore -v copier.yml
.gitignore:6:*	copier.yml
```

本仓 `.gitignore` 是「**先全排除，再白名单**」：第 6 行 `*` 排除一切，
之后只白名单点名了 `.gitignore` / `.gitattributes` / `AGENTS.md` / `CLAUDE.md` /
`README.md` / `pyproject.toml` / `vendor/**` / `scripts/**` / `v2/**` /
`tests/**` / `docs/**` / `.handoff/**`
（`git log -- .gitignore` 显示白名单上一次加的是 `docs/`，见 T5a 那次提交）。

⇒ **根目录的 `copier.yml` 没有任何白名单条目罩着** ⇒ 提交时被忽略 ⇒
**交付物进不了仓**。

**`.gitignore` 不在本单的 `_Boundary:_` 里** ⇒ **我没动它**（擅自改就是越界）。
**请脑拍板**：是在 `.gitignore` 白名单里加一行 `!copier.yml`（**一行，最小改动**），
还是把 `copier.yml` 挪进某个已被白名单罩住的目录（如 `docs/copier.yml`）？
**两者我都没自作主张做** —— 等拍板。

> 附：`docs/备用机装配步骤.md` **没被挡**（`docs/**` 在白名单里）⇒ 它能进仓。
> `git check-ignore -v "docs/备用机装配步骤.md"` ⇒ 命中的是 `!docs/**` 那条（= 不忽略）。

### 7.2 【环境事实，不在本单边界】`powershell` 5.1 跑不了 `dev_up.ps1`

`scripts/dev_up.ps1` 是 **UTF-8 无 BOM**；Windows PowerShell 5.1 按 GBK 解析 ⇒
**语法错崩掉**（报「表达式或语句中包含意外的标记」）。**PS 7（`pwsh`）正常**。

装配步骤第 4 步已写明「**必须用 `pwsh`，不能用 `powershell`**」，并在常见坑表里记了。
**但根因没修**（给 `dev_up.ps1` 加 BOM 或改编码是 `scripts/**` 内的文件 ——
`scripts/dev_up.ps1` **不在**本单 `_Boundary:_` 里，只列了 `scripts/verify.py`
与 `scripts/touchstone.py`）⇒ **建议另开一单**修根因（加 UTF-8 BOM，
PowerShell 5.1 就能直接跑）。

### 7.3 【小改善，建议另开一单】`check_contract_drift.py` 的输出在 GBK 控制台是乱码

`verify.py` 自己做了 `_force_utf8_stdio()`（UTF-8 强转），
但 `check_contract_drift.py` **没做** ⇒ 它的输出（`OK: 34 个文件…`）
在 GBK 控制台上是乱码（§3.2 可见）。**不影响判据**（退出码与内容都对），
但人读着难受。`scripts/check_contract_drift.py` **不在**本单边界 ⇒ 没动。

### 7.4 【设计取舍，请脑确认】`conformance` 项跑的是 `tests/conformance`（**不是**全仓 `tests`）

任务卡 §2.1-2 明写「子进程跑 `<venv python> -m pytest tests/conformance -q`」⇒ 照办。
**理由**：集成测试要真起 M1 JVM（每次几十秒 + 抢端口）⇒ 那是 `dev_up.ps1`
与集成套件的活，不该混进「这个仓装好了没有」的门禁。
**副作用**：全量 `pytest tests -q`（364 条）**不在** `verify.py --level all` 的覆盖里 ——
判据 1 的全量测试**由 CI / 脑侧单独跑**。

### 7.5 【口径提醒】`event-e2e` 的幂等键是**固定**的

`dispatch_id = "verify-runtime-selfcheck"` ⇒ 反复跑验的是**同一个** run
（M1 按幂等键返回同一个 `run_id`，`created=false`）⇒ **不会在 M1 里堆一堆 run**。
代价：真机上 M1 里那个 run 会一直是 `created` 态（V2 不推进状态 —— 那是 M1 的活，R1）。

### 7.6 【下一步建议】

1. 脑拍板 §7.1（`copier.yml` 怎么进仓）—— **这单卡在这一点上**；
2. 另开一单：给 `scripts/dev_up.ps1` 加 UTF-8 BOM（修 PS 5.1 兼容，§7.2）；
3. 另开一单：给 `scripts/check_contract_drift.py` 加 `_force_utf8_stdio()`（§7.3）；
4. 脑验收本单（§三 的输出就是判据证据）。

---

## 八、下次接着做什么

**脑验收通过后**（且 §7.1 已处理）：

1. 脑把 §7.1 的决定落到 `.gitignore`（或挪文件），然后 `git add -A` ⇒ 确认 `copier.yml` 进仓；
2. 脑跑一遍「备用机装配」全流程（照 `docs/备用机装配步骤.md` 八步），
   确认**在另一台机器上**也能跑通 —— **本单是在本机真跑通的**，
   跨机器的差异（路径、Maven 位置、端口）**只有真在备用机上跑一遍才算验过**；
3. 按 §七 开 §7.2 / §7.3 两个小单。
