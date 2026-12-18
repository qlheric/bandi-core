# RESULT-107　对应 TASK-107

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-19（按 TASK-107 卡片日期） |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 行数 |
|---|---|---|
| `v2/portal/scanner.py` | 新增：独立 ClamAV CLI 扫描器适配器（纯标准库；`ScannerError` / `ScannerConfig` / `configured_from_env` / `safe_config_status` / `build_clamav_command` / `run_clamav_scan` / `clamav_scanner`） | 529 行 |
| `tests/unit/test_portal_scanner.py` | 新增：配置/命令/本地假扫描器真子进程/错误路径/闭包/静态测试，共 95 条（参数化展开后） | 746 行 |
| `docs/fde-scanner-adapter.md` | 新增：适配器现状、环境变量表、CLI 参数与退出码映射、超时/输出上限、本地 fake scanner 测试说明、接线计划、明确未做项 | 156 行 |
| `.handoff/outbox/RESULT-107.md` | 新增：本回执 | — |

未改动 Portal 路由 / `UPLOAD_SCANNER` / uploads / 旧 tests / models / store / events / 前端 / 配置；未引入依赖；
未读、未改、未提交 review-receipts；未 commit / push；未联网；未改 settings；未调其它 agent；
未安装/下载 ClamAV 或任何软件；未使用内联替换脚本，未新建仓外临时文件。

## 2. 关键 diff 摘要（新文件要点）

### `v2/portal/scanner.py`

- 常量：
  - `SCANNER_ERROR_CODES = ("invalid_config", "invalid_path", "executable_missing", "timeout", "output_limit", "scan_failed")`
  - `DEFAULT_TIMEOUT_SECONDS=30.0`、`MAX_TIMEOUT_SECONDS=120.0`、`DEFAULT_MAX_OUTPUT_BYTES=8192`、`MIN_OUTPUT_BYTES=256`、`MAX_OUTPUT_BYTES=65536`
  - `CLAMAV_BASE_ARGS = ("--no-summary", "--infected", "--")`
- `ScannerError(Exception)`：`code` 为稳定错误码（未知 code 归一为 `scan_failed`）；`message` 缺省等于 code；
  所有内部消息为固定安全短语；`__repr__` 只返回 `ScannerError(code='...')`。
- `ScannerConfig`（`@dataclass(frozen=True)`）：字段 `executable: str`、`args_prefix: tuple[str, ...] = ()`、
  `timeout_seconds: float = 30.0`、`max_output_bytes: int = 8192`；
  - `is_configured() -> bool`：校验 executable 非空且无首尾空白/CR/LF/NUL、args_prefix 为 tuple 且每项非空无 NUL、
    timeout 为有限数值 `0 < t <= 120`（拒绝 bool）、max_output_bytes 为 int（拒绝 bool）且 `256..65536`；
  - `from_env(env=None)`（默认 `os.environ`）：
    - `PORTAL_SCANNER_EXECUTABLE` 必填；原始值含 CR/LF/NUL 直接拒，strip 后为空 → `invalid_config`；
      不检查文件存在性（执行时缺失 → `executable_missing`）；
    - `PORTAL_SCANNER_ARGS_JSON` 可选；空白/缺失 → `()`；否则必须 `json.loads` 为 `list`，每项为非空、无 NUL 的 str
      （项原样保留、不 strip）；非法 → `invalid_config`；
    - `PORTAL_SCANNER_TIMEOUT_SECONDS` 缺省 30；有限数值且 `0 < t <= 120`（拒 NaN/Inf/非数字）；非法 → `invalid_config`；
    - `PORTAL_SCANNER_MAX_OUTPUT_BYTES` 缺省 8192；`[0-9]+` 十进制整数且 `256..65536`；非法 → `invalid_config`；
    - 非 str 的 env 值按 `invalid_config` 处理；不读取旧 SMTP 就绪开关。
- `configured_from_env(env=None) -> bool`：`try/except Exception`，绝不抛；缺/坏配置返回 `False`。
- `safe_config_status(env=None) -> dict`：只返回
  `configured / executable_set / args_count / timeout_seconds / max_output_bytes / error`；
  非法项对应值为 `None`（缺失 args 为 0、缺失 timeout 为 30.0、缺失 max_output 为 8192）；绝不返回 executable / argv 原文。
- `build_clamav_command(config, file_path) -> list[str]`（纯函数，不访问文件系统）：
  `[config.executable, *config.args_prefix, "--no-summary", "--infected", "--", str(file_path)]`；
  坏 config（非 `ScannerConfig` / `not is_configured()`）→ `invalid_config`；
  坏 path（非 str/PathLike、空/空白、含 NUL、bytes 等）→ `invalid_path`；不做字符串命令拆分。
- `run_clamav_scan(config, file_path) -> "clean" | "rejected"`：
  - 校验 config（→ `invalid_config`）；`Path(file_path)` 必须存在且 `is_file()`，否则 `invalid_path` 且不启动子进程；
  - `subprocess.Popen(command, shell=False, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, creationflags=...)`；
    Windows 传 `CREATE_NO_WINDOW`，其它平台 0；
  - 启动异常：`FileNotFoundError` → `executable_missing`；其它 `OSError`/`ValueError` → `scan_failed`（`raise ... from None`）；
  - 有界输出：stdout/stderr 各一个守护读线程，`os.read(fd, 4096)` 边读边丢弃、只累计字节数；合计超过
    `max_output_bytes` 立即置位，主循环发现后 `proc.kill()` + `proc.wait()` 回收 → `output_limit`（哪怕退出码会是 0）；
  - 超时：spawn 后 `monotonic()` deadline，主循环 `proc.wait(timeout=min(remaining, 0.05s))`；到点杀进程并等待回收 → `timeout`；
  - 进程退出后在总 deadline 内 join 读线程（防后代进程占住管道挂死；超时按 `timeout` fail-closed）；
  - `finally` 兜底：杀未退出进程、关闭管道、有界回收线程；
  - 退出码 `0` → `"clean"`；`1` → `"rejected"`；其它 → `scan_failed`；读输出意外 IO 错误 → `scan_failed`；
  - 不保存/不返回扫描器输出内容，不写日志、不打印。
- `clamav_scanner(config) -> Callable[[Path], str]`：返回每次调用执行一次 `run_clamav_scan(config, file_path)` 的闭包。
- `__all__` 导出上述常量与 API。

### `tests/unit/test_portal_scanner.py`

- `tmp_path` 内写纯合成 Python 假扫描器 `fake_scanner.py`，通过
  `ScannerConfig(executable=sys.executable, args_prefix=(str(script),), ...)` 真实 `subprocess.Popen` 执行；
  假脚本把收到的 `argv` / `pid` 追加写进同目录 `fake-scanner-calls.jsonl`（sidecar）并按最后参数文件名决定行为：
  clean / infected / error(exit 2 + 哨兵输出) / timeout(sleep 30) / endless flood(15s 循环写) /
  stderrflood(5000 字节) / exact256 / over257 / flood(5000 字节)。
- 覆盖：clean 与含空格/`&`/单引号路径的单参数 argv 校验；infected；exit 2 不漏输出/文件内容哨兵；
  timeout 耗时有限且用 Windows API / `os.kill` 验证 pid 已退出；输出超限（含退出码 0）与精确边界 256；
  endless flood 5 秒内被杀且子进程已死；`executable_missing`；坏 path 不执行；闭包调用次；静态卫生检查。

### `docs/fde-scanner-adapter.md`

- 独立适配器现状（未接 Portal `UPLOAD_SCANNER`、默认关闭）、环境变量表、命令形状与无 shell、退出码映射与错误码、
  超时/输出上限、本地 fake scanner 测试说明、接线计划、明确未做（未装 ClamAV / 未做真实病毒库扫描）。

## 3. 探针 / 基线（§1.5，开工时真实输出）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall
?? .handoff/inbox/TASK-107.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
$ git rev-parse HEAD
4ce4b54747d445a03280c6a32c0f18e5d2c682e4
$ git log --oneline -3
4ce4b54 docs(handoff): 验收 TASK-106
32681d6 feat(portal): TASK-106 SMTP 适配器与本地假 SMTP 收发测试
9a96ef3 docs(handoff): 记录门禁浏览器验收与模板回流契约交付
```

- 说明：任务卡 `_Depends:_` 写 `32681d6`（TASK-106 功能提交）；实际开工 HEAD 是其上的验收提交 `4ce4b54`
  （`docs(handoff): 验收 TASK-106`），基线无冲突。
- 未跟踪 review-receipts 只在 `git status` 中看到文件名，未读未改；本机未安装 `clamscan`，未尝试安装/下载。

## 4. 我亲跑过的自测（真实输出）

### 4.1 红：模块未实现时（先落测试、后写模块）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner.py -q -p no:cacheprovider
=================================== ERRORS ====================================
_____________ ERROR collecting tests/unit/test_portal_scanner.py ______________
ImportError while importing test module 'G:\Agentwork_v2\tests\unit\test_portal_scanner.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
G:\develop\Python\Lib\importlib\__init__.py:88: in import_module
    return _bootstrap._gcd_import(name[level:], package, level)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
tests\unit\test_portal_scanner.py:34: in <module>
    from v2.portal import scanner  # noqa: E402
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E   ImportError: cannot import name 'scanner' from 'v2.portal' (G:\Agentwork_v2\v2\portal\__init__.py)
=========================== short test summary info ============================
ERROR tests/unit/test_portal_scanner.py
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 0.40s
```

### 4.2 中间一轮（首次实现后）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner.py -q -p no:cacheprovider
......................................................................F. [ 75%]
...F...................                                                  [100%]
...
FAILED tests/unit/test_portal_scanner.py::test_build_clamav_command_order_and_args_prefix
FAILED tests/unit/test_portal_scanner.py::test_run_clamav_scan_error_exit_code_without_output_leak
2 failed, 93 passed in 2.48s
```

> 失败详情已截断，只保留摘要与原因。两处均为**测试断言问题，已改测试后重跑全绿**（实现按契约保留）：
> ① `test_build_clamav_command_order_and_args_prefix`：Windows 下 `str(Path("uploads/a b&c.txt"))` 是反斜杠
> `uploads\a b&c.txt`，原断言按正斜杠比较；改为直接传 str 校验原样保留，并用 `str(Path(...))` 校验 Path 入参；
> ② `test_run_clamav_scan_error_exit_code_without_output_leak`：退出码 2 的 `ScannerError` 在 `except` 之外普通抛出，
> 本就没有异常上下文，`__suppress_context__` 不为 True；改为断言 `__cause__ is None` 且 `str`/`repr`/格式化 traceback
> 均不含扫描器输出与文件内容哨兵。

### 4.3 判据 1：扫描器适配器 + 本地假扫描器测试（最终）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner.py -q -p no:cacheprovider
........................................................................ [ 75%]
.......................                                                  [100%]
95 passed in 2.63s
```

真实假子进程用例要点（全部来自上述 95 条实跑）：

- clean：`run_clamav_scan` 返回 `"clean"`；sidecar 收到 `argv == ["--no-summary", "--infected", "--", "<含空格/&/单引号的路径>"]`（单参数完整）；
- infected：退出 1 + `FOUND` → `"rejected"`；
- error：退出 2 + 哨兵输出 → `ScannerError("scan_failed")`，`str`/`repr`/traceback 不含输出/文件内容哨兵；
- timeout：0.5s 超时 → `ScannerError("timeout")`，耗时在 `[0.4s, 5s)`，sidecar 记录的 pid 经 `_wait_pid_dead` 验证已退出；
- output-limit：257 字节（上限 256）、5000 字节 stdout、5000 字节 stderr（上限 1024）、endless flood（上限 512，5 秒内终止且 pid 已退出）
  → `ScannerError("output_limit")`；5000 字节用例退出码为 0，仍 fail-closed；
- 精确边界：256 字节（上限 256）→ `"clean"`；
- `executable_missing`：不存在的 `.exe` → `ScannerError("executable_missing")`，错误文本不回显路径；
- `invalid_path`：缺失文件 / 目录 / 空串 / 空白 / NUL / None / int / bytes → `ScannerError("invalid_path")`，sidecar 为空（未执行）；
- 配置：缺失/坏 EXECUTABLE、坏 ARGS JSON（11 组）、坏 timeout（13 组）、坏 max_output（11 组）与边界值、
  `configured_from_env` 10 组、`safe_config_status` 哨兵隐藏、`build_clamav_command` 顺序/args_prefix/引号与元字符单元素、
  `clamav_scanner` 闭包两次调用计数 1→2、静态 AST 卫生（纯标准库、无 print、无 logging/网络/DB、`shell=False`、无 `PORTAL_SMTP_READY`）。

### 4.4 判据 2：Portal 现有回归

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_uploads.py tests/unit/test_portal_ooxml_hardening.py tests/unit/test_portal_mailer.py -q -p no:cacheprovider
........................................................................ [ 21%]
........................................................................ [ 43%]
........................................................................ [ 64%]
........................................................................ [ 86%]
.............................................                            [100%]
============================== warnings summary ===============================
tests/unit/test_portal_ooxml_hardening.py::test_duplicate_entry_name_rejected
  G:\develop\Python\Lib\zipfile\__init__.py:1730: UserWarning: Duplicate name: 'word/document.xml'
    return self._open_to_write(zinfo, force_zip64=force_zip64)

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
333 passed, 1 warning in 52.16s
```

> 该 warning 来自旧测试 `test_portal_ooxml_hardening.py` 自己构造重复条目名 zip 时的 `zipfile` 既有提示，与本单无关。

### 4.5 判据 3：边界与卫生

写本回执前：

```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-107.md
?? docs/fde-scanner-adapter.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_scanner.py
?? v2/portal/scanner.py
$ git diff --name-only
（空输出）
```

写完本回执后的最终状态（实跑）：

```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-107.md
?? .handoff/outbox/RESULT-107.md
?? docs/fde-scanner-adapter.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_scanner.py
?? v2/portal/scanner.py
```

- 仅 4 个 Boundary 新增文件 + 既有未跟踪项（`TASK-107.md`、两份 review-receipts）；`git diff --name-only` 为空（无已跟踪文件改动）。
- 说明：本会话 shell 为 Git Bash；判据的 PowerShell 命令等价改写为 `.venv/Scripts/python.exe -m pytest ...`
  （正斜杠、无 `./` 前缀、单条命令、无多层 shell 嵌套）；输出为完整输出，无截断（4.2 已标注摘要）。
- 副产品申报：pytest / Python 运行时生成的 `__pycache__/`、`*.pyc`（已被仓库忽略，未出现在 `git status`）；
  本单使用 `-p no:cacheprovider`，未生成 `.pytest_cache/`；未新建仓外临时脚本或文件。

## 5. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 扫描器适配器+fake scanner 测试 全绿，含真实 fake 子进程 clean/rejected/error/timeout/output | 通过 | §4.3：`95 passed in 2.63s` |
| 2 | Portal 回归 全绿（未接线，无行为变化） | 通过 | §4.4：`333 passed, 1 warning in 52.16s` |
| 3 | 仅 Boundary 文件 + 既有未跟踪 receipts | 通过 | §4.5：仅 4 个 Boundary 新增 + 既有 3 个未跟踪；`git diff --name-only` 为空 |

### 对照 TASK §2 契约覆盖

- A.1 `ScannerError`：错误码集合/str/repr/未知 code 归一（`test_scanner_error_codes_str_and_repr`）；导出（`test_scanner_exports_required_api`）。
- A.2 `ScannerConfig`：字段/默认/frozen/手动构造校验（`test_config_defaults_frozen_and_manual_validation`）；
  `from_env` 默认与最小配置（`test_from_env_defaults_and_minimal`）、完整字段与 ARGS_JSON（`test_from_env_full_fields_and_args_json`）、
  读取 `os.environ`（`test_from_env_reads_os_environ_when_env_is_none`）、缺/坏 EXECUTABLE、坏 ARGS JSON、坏 timeout/边界、
  坏 max_output/边界、错误不回显原值（各 `test_from_env_*`）；`configured_from_env` 不抛（`test_configured_from_env_never_raises`）；
  `safe_config_status` 不泄露路径/argv（`test_safe_config_status_valid_env_hides_raw_values`、`test_safe_config_status_invalid_env_is_safe`）。
- A.3 `build_clamav_command`：顺序/args_prefix/单元素/纯函数（`test_build_clamav_command_order_and_args_prefix`、
  `test_build_clamav_command_preserves_path_as_single_element`）；坏 config/坏 path（`test_build_clamav_command_rejects_bad_config_and_path`）。
- A.4 `run_clamav_scan`：clean/argv/无 shell（`test_run_clamav_scan_clean_and_argv_single_argument_no_shell`）、infected、
  error 不泄露、timeout 杀并回收、output-limit（含 exit 0 与 stderr）、精确边界、endless flood、executable_missing、
  invalid_path 不执行、invalid_config 不执行（各 `test_run_clamav_scan_*`）。
- A.5 `clamav_scanner` 闭包（`test_clamav_scanner_closure_delegates_each_call`）与 `__all__` 导出。
- B.6 本地 fake scanner 全部用例见 §4.3、§5；静态卫生（`test_scanner_source_static_hygiene`）；旧 Portal 测试全绿见 §4.4。
- C.7 文档：`docs/fde-scanner-adapter.md`（现状未接 Portal、环境变量表、CLI 参数/退出码映射、超时/输出上限、无 shell 路径传参、
  本地 fake scanner 测试、接线计划、明确未安装 ClamAV / 未做真实病毒库扫描）。

### 新测试「修复前会红」理由

- 已实测红：测试先于模块落盘运行，采集阶段 `ImportError: cannot import name 'scanner' from 'v2.portal'`（§4.1）。
- 模块存在但契约缺失时对应断言会红（构造性说明，非逐条实测）：退出码 0/1 映射反 → clean/infected 用例红；
  输出超限仍当 clean（或只看退出码不看输出）→ `test_run_clamav_scan_output_limit_*` 红；超时不杀进程/不回收 →
  timeout 用例耗时/pid 断言红；路径经 shell 拼接 → 含空格/`&`/引号路径的 argv 断言红；错误路径带出扫描器输出或文件内容 →
  哨兵断言红；缺 `PORTAL_SCANNER_EXECUTABLE` 不报错 → `test_from_env_rejects_missing_or_bad_executable` 红；
  `safe_config_status` 带出路径/argv → 哨兵隐藏断言红；源码出现 `shell=True`/print/非标准库导入 → 静态用例红。
- 阴性对照（契约必填项校验）：`PORTAL_SCANNER_EXECUTABLE` 缺失/空白/含换行 → `from_env` 抛 `invalid_config`、
  `configured_from_env({})` 为 `False`、`safe_config_status({})["configured"]` 为 `False`
  （`test_from_env_rejects_missing_or_bad_executable` / `test_configured_from_env_never_raises` /
  `test_safe_config_status_invalid_env_is_safe` 实跑通过）。
- 反向验证（回退改动 → 变红 → 恢复 → 变绿）未执行：本单为纯新增模块 + 新测试，无旧行为可回退；Capability 也未用于回退实验。

## 6. 遗留 / 不确定 / 需要拍板

- 未接 Portal（按 TASK）：`v2/portal/http_api.py` 的 `UPLOAD_SCANNER`、`v2/portal/uploads.py` 未改；Portal 当前默认无扫描器，
  `receive_upload(scanner=None)` 仍走 `failed` / `scanner_unavailable`（fail-closed）。
- 本机未安装 ClamAV、未下载/安装任何软件，**未做真实病毒库扫描**；等真实 ClamAV 安装/选型后另行接线与 smoke。
- 口径（已按 TASK 固定实现并在文档/测试写明，如需调整请拍板）：
  - `from_env` 对 EXECUTABLE 做 strip，原始值含 CR/LF/NUL 直接拒；直接构造 `ScannerConfig` 时带首尾空白的 executable 视为未配置；
  - ARGS_JSON 缺失/空白视为空 tuple；数组项原样保留（不 strip），但空白项/含 NUL 项拒绝；
  - timeout 接受有限数字字符串（含科学计数法如 `1e2`），拒绝 0/负/NaN/Inf/>120；
  - max_output 只接受十进制整数字符串（不接受 `+`/小数/科学计数法），范围 256..65536；
  - 启动阶段 `FileNotFoundError` → `executable_missing`，其它 `OSError`/`ValueError` → `scan_failed`；
  - `ScannerError` 未知 code 归一为 `scan_failed`；
  - `safe_config_status` 额外含 `error` 字段（`""` 或错误码）；缺失时 `args_count=0`、`timeout_seconds=30.0`、
    `max_output_bytes=8192`，非法项为 `None`；
  - `build_clamav_command` 是纯函数，不检查路径存在性；存在性/普通文件校验只在 `run_clamav_scan`；
  - 输出上限按 stdout + stderr 合计，`total == max_output_bytes` 允许，`total > max_output_bytes` 才 `output_limit`；
  - `ScannerError` 的固定消息为中文安全短语（不含任何配置值/路径/argv/输出）。
- 基线 HEAD 偏差已记录：卡片 `_Depends:_` 为 `32681d6`，实际开工 HEAD 为 `4ce4b54`（验收 TASK-106），未影响本单。

## 7. 建议下一步 / 下次接着做什么

- 做到哪了：TASK-107 独立 ClamAV CLI 适配器完成，已新增 `v2/portal/scanner.py`、`tests/unit/test_portal_scanner.py`、
  `docs/fde-scanner-adapter.md` 与本回执；新测试 95 绿、Portal 回归 333 绿、`git diff --name-only` 为空、
  `git status` 仅 Boundary 新增 + 既有未跟踪。
- 下一步第一件事：等大脑验收 TASK-107；若接下一单（Portal 接线），先读 `.handoff/inbox/` 最新 TASK 再按 Boundary 执行：
  把 `http_api.UPLOAD_SCANNER`（或 `app.portal_upload_scanner`）与就绪判定改为由 `configured_from_env()` 派生并注入
  `clamav_scanner(...)`，未配置时保持 fail-closed（不要在导入期因缺环境变量抛错）。
- 真实 ClamAV 安装/选型后补：`clamscan` 路径与病毒库更新、用标准 EICAR 测试样本做真实 clean/rejected smoke；
  本地 fake scanner 测试继续保留作回归。
- 要绕开的坑：① 判据命令单独跑 `.venv/Scripts/python.exe -m pytest ...`，别和 `;`/`tail`/`echo` 串联；
  ② 永远保持参数列表 + `shell=False`，不要把路径拼进字符串命令；③ timeout/输出超限/未知退出码/读取失败必须 fail-closed，
  不得当 clean；④ 错误消息/repr/traceback 不得带出扫描器输出、文件内容、argv 或配置原值；⑤ 测试只用 `tmp_path` 假脚本，
  不联网、不调用真实杀毒软件。

## 8. 下次交接提醒

- 回执已落盘 `.handoff/outbox/RESULT-107.md`；本单未 commit / 未 push，状态字段未改（归大脑）。
- 未读取/修改任何 `fde-portal/review-receipts/`、`fde-ui/review-receipts/` 内容。
