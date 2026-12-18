# FDE Portal ClamAV CLI 扫描器适配器（TASK-107）

> 状态：**独立模块已交付、本地假扫描器真子进程测试通过；尚未接入 Portal 生产路由**。
> 当前 Portal（`v2/portal/http_api.py` 的 `UPLOAD_SCANNER`、`v2/portal/uploads.py`）**保持原行为不变**；
> 本单未改任何 Portal 路由、`UPLOAD_SCANNER`、uploads、旧测试或配置。
> **本机未安装 ClamAV**，未下载/安装任何软件，**未做真实病毒库扫描**；测试只用 `tmp_path` 内的纯合成 Python 假扫描器。

## 1. 现状与模块位置

| 文件 | 作用 |
|---|---|
| `v2/portal/scanner.py` | 新增：独立 ClamAV CLI 适配器（纯标准库：`subprocess` / `threading` / `json` / `re` 等） |
| `tests/unit/test_portal_scanner.py` | 新增：配置校验、命令构造、本地 fake scanner 真子进程、错误路径、静态卫生 |
| `docs/fde-scanner-adapter.md` | 本文档 |

模块导出（`__all__`）：

- `ScannerError(Exception)`：`code` 为稳定错误码（见 §4）；`str(exc)` 为固定安全短语，`repr(exc)` 只显示 code；
  未知 code 归一为 fail-closed 的 `scan_failed`。消息、repr、异常链不含扫描器 stdout/stderr 或文件内容。
- `ScannerConfig`（frozen dataclass）：字段 `executable: str`、`args_prefix: tuple[str, ...] = ()`、
  `timeout_seconds: float = 30.0`、`max_output_bytes: int = 8192`；
  - `is_configured() -> bool`：格式校验（不检查可执行文件是否存在）；
  - `from_env(env=None)`：默认读 `os.environ`；缺失必填或任何非法值 → `ScannerError("invalid_config")`。
- `configured_from_env(env=None) -> bool`：安全诊断，绝不抛异常；缺/坏配置返回 `False`。
- `safe_config_status(env=None) -> dict`：只返回
  `configured / executable_set / args_count / timeout_seconds / max_output_bytes / error`，
  **不含** executable 路径原文或 argv 原文。
- `build_clamav_command(config, file_path) -> list[str]`：纯函数，构造参数列表（见 §3）；
  config 未配置 → `invalid_config`，坏 path（空/空白/NUL/非文本路径）→ `invalid_path`。
- `run_clamav_scan(config, file_path) -> "clean" | "rejected"`：无 shell 执行并做超时/输出上限控制（见 §3–§5）。
- `clamav_scanner(config) -> Callable[[Path], str]`：返回调用 `run_clamav_scan` 的闭包，便于未来注入
  `http_api.UPLOAD_SCANNER`；返回的 `"clean"` / `"rejected"` 可被现有 `uploads._normalize_scan` 直接消费，
  抛异常时由现有 uploads 的 `except` 映射为 `failed`。

## 2. 环境变量表（只列变量名/含义/默认值；不写真实值）

| 变量名 | 必填 | 默认 | 含义与校验 |
|---|---|---|---|
| `PORTAL_SCANNER_EXECUTABLE` | 是 | 无 | 扫描器可执行文件；strip 后非空，原始值含 CR/LF/NUL 直接拒；`from_env` **不检查存在性**，执行时缺失 → `executable_missing` |
| `PORTAL_SCANNER_ARGS_JSON` | 否 | 空 tuple | JSON **字符串数组**（`list[str]`，每项非空且不含 NUL）；作为可执行文件后的参数前缀（如 Python 假扫描器脚本路径或 `--config-file`）；非法 → `invalid_config` |
| `PORTAL_SCANNER_TIMEOUT_SECONDS` | 否 | `30` | 有限数值且 `0 < timeout <= 120`（拒绝 0/负/NaN/Inf/非数字/>120） |
| `PORTAL_SCANNER_MAX_OUTPUT_BYTES` | 否 | `8192` | 十进制整数 `256..65536`；stdout + stderr **合计**输出上限 |
| `PORTAL_SMTP_READY` | **不读取** | — | 旧就绪开关；本适配器源码不含此字符串，空配置 + 旧开关不会变成可用 |

补充：

- `from_env` 遇到缺失必填或任何非法值一律 `ScannerError("invalid_config", 固定安全短语)`（fail-closed）；
- 安全消息只说明变量名与规则，**不回显变量值**（路径/argv 哨兵测试锁定）；
- `configured_from_env(env)` 不抛异常；`env` 可传入 dict（测试用）或省略读 `os.environ`。

## 3. 命令行形状与无 shell

`build_clamav_command(config, file_path)` 返回的参数列表固定为：

```
[config.executable, *config.args_prefix, "--no-summary", "--infected", "--", str(file_path)]
```

- 纯函数：不访问文件系统、不做字符串命令拆分（`shlex` 之类），`args_prefix` 在 `--no-summary` 之前；
- 执行使用 `subprocess.Popen(command, shell=False, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, creationflags=...)`；
  Windows 传 `CREATE_NO_WINDOW`（不弹控制台窗口），其它平台为 0；
- 文件路径永远是 `--` 之后的**单个参数**：含空格、`&`、单引号等仍完整传入（测试用假扫描器实际收到的 argv 验证）；
- `run_clamav_scan` 先校验 config 与路径：`Path(file_path)` 必须存在且是普通文件，否则 `invalid_path` 且**不启动子进程**。

## 4. ClamAV 退出码映射与错误码

| 情况 | 结果 |
|---|---|
| 退出码 `0` | 返回 `"clean"` |
| 退出码 `1` | 返回 `"rejected"`（ClamAV 发现病毒） |
| 退出码其它（如 `2` 扫描错误、负数/信号） | `ScannerError("scan_failed")` |
| stdout+stderr 总量超过 `max_output_bytes` | `ScannerError("output_limit")`（**即使退出码为 0**，fail-closed） |
| 超过 `timeout_seconds` | 杀进程并等待回收 → `ScannerError("timeout")` |
| 可执行文件不存在（`FileNotFoundError`） | `ScannerError("executable_missing")` |
| 其它启动失败（`OSError`/`ValueError`） | `ScannerError("scan_failed")` |
| 读输出出现意外 IO 错误 | `ScannerError("scan_failed")` |
| 配置缺失/非法、非 `ScannerConfig` | `ScannerError("invalid_config")` |
| 路径不存在/不是文件/非法 | `ScannerError("invalid_path")` |

稳定错误码集合（`SCANNER_ERROR_CODES`）：
`invalid_config` / `invalid_path` / `executable_missing` / `timeout` / `output_limit` / `scan_failed`。

安全语义：

- 子进程输出**只计数、不保存内容**；因此错误消息、repr、traceback 里不可能带出扫描器输出或文件内容；
- 内部 `except` 统一 `raise ... from None`，不链出原始 `OSError` 细节；
- 模块内不写日志、不向标准输出打印、不落盘、不联网、不调用数据库。

## 5. 超时与输出上限

- 超时：spawn 后用 `time.monotonic()` 设定 deadline；主循环用 `Popen.wait(timeout=min(remaining, 0.05s))` 轮询；
  到点后 `proc.kill()`（Windows 走 `TerminateProcess`）并 `proc.wait()` 回收；清理阶段有界等待，不挂死。
- 输出上限：stdout / stderr 各一个守护读线程，用 `os.read(fd, 4096)` 边读边丢弃、只累计字节数；
  合计超过 `max_output_bytes` 立即置位，主循环发现后立即杀进程并回收，再抛 `output_limit`。
  - 恰好等于上限（`total == max_output_bytes`）允许；`total > max_output_bytes` 才失败；
  - 无限输出（endless flood）也会在超限后被及时终止，不会无限读取或占满内存。
- 读线程有界 join：正常退出后等待读到 EOF 受总 deadline 约束；若超时（例如后代进程占住管道）按 `timeout` fail-closed；
  `finally` 中兜底杀进程、关闭管道、回收线程。

## 6. 本地 fake scanner 测试说明

`tests/unit/test_portal_scanner.py` 在 `tmp_path` 写一个**纯合成 Python 假脚本**（不是真实杀毒软件），
通过真实 `subprocess.Popen` 执行：

```
[sys.executable, str(script), "--no-summary", "--infected", "--", str(target)]
```

即 `ScannerConfig(executable=sys.executable, args_prefix=(str(script),), ...)`，不 mock 核心。
假脚本按「最后参数的文件名」决定行为，并把收到的 argv、pid 追加写到同目录 `fake-scanner-calls.jsonl`。

覆盖用例：

- clean：退出 0 → 返回 `"clean"`；sidecar 校验实际收到的 argv 为 `--no-summary --infected -- <path>`，
  目标文件名含空格 / `&` / 单引号仍为完整单参数（证明无 shell 拼接）；`build_clamav_command` 另用含双引号与 shell 元字符的字符串验证仍为单个元素；
- infected：退出 1 + 输出 `FOUND` → 返回 `"rejected"`；
- error：退出 2（输出含合成哨兵）→ `ScannerError("scan_failed")`，`str`/`repr`/traceback 均不含扫描器输出与文件内容哨兵；
- timeout：假脚本记录 pid 后 `sleep(30)`，小 timeout（0.5s）→ `ScannerError("timeout")`；耗时有限，且用 Windows API / `os.kill` 验证进程已退出（已回收）；
- output-limit：257 字节（上限 256）、5000 字节 stdout、5000 字节 stderr、无限 flood（上限 512/1024）→ `ScannerError("output_limit")`；
  5000 字节且退出码 0 的用例证明「哪怕退出码 0 也 fail-closed」；endless flood 在 5 秒内被终止且子进程已死；
- 精确边界：恰好 256 字节（上限 256）→ `"clean"`；
- executable_missing：不存在的可执行文件 → `ScannerError("executable_missing")`，错误文本不回显该路径；
- invalid_path：缺失文件 / 目录 / 空串 / 空白 / NUL / None / int / bytes → `ScannerError("invalid_path")`，且 sidecar 证明假扫描器**未执行**；
- 配置：缺 `PORTAL_SCANNER_EXECUTABLE`、坏 ARGS JSON（非 JSON / 非数组 / 非字符串项 / 空串 / 空白 / NUL）、
  坏 timeout（0/负/非数字/NaN/Inf/>120）、坏 max_output（<256/>65536/小数/非整数/超长数字）、
  边界值；`configured_from_env` 不抛并返回 False/True；`safe_config_status` 不含 executable/argv 原文/路径哨兵；
- `build_clamav_command`：顺序与 `args_prefix` 位置、坏 config/坏 path；
- `clamav_scanner`：闭包每次调用执行一次（sidecar 计数 1 → 2），clean/infected 透传；
- 静态：AST 检查纯标准库导入、无 print 调用、无 logging/网络/DB 模块、源码不含 `shell=True`（含空格变体）、
  `Popen` 显式 `shell=False`、源码不含 `PORTAL_SMTP_READY`。

运行：

```
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner.py -q -p no:cacheprovider
```

## 7. 接线计划（需下一步单；本单不做）

1. **真实 ClamAV 安装/选型**（另行安排）：确认 `clamscan` 可执行文件路径、病毒库更新（`freshclam`）与运行账号权限；
   部署环境注入 `PORTAL_SCANNER_EXECUTABLE`（必要时用 `PORTAL_SCANNER_ARGS_JSON` 传 `--config-file` 等前缀）。
2. **就绪判定**：Portal 上传扫描可用性由 `configured_from_env()` / `safe_config_status()` 派生；未配置时保持现有 fail-closed
   （`uploads.receive_upload(scanner=None)` → `failed` / `scanner_unavailable`）。
3. **接入 Portal**：在下一单按 Boundary 修改 `v2/portal/http_api.py` 的 `UPLOAD_SCANNER`（或 `app.portal_upload_scanner`）注入
   `clamav_scanner(ScannerConfig.from_env())`；注意避免未配置时在模块导入阶段抛错，建议懒构造并保持 fail-closed。
4. **真实 smoke**：有真实 ClamAV 后用标准 EICAR 测试样本验证 `clean` / `rejected` 与真实病毒库；
   本地 fake scanner 测试继续保留作回归。
5. **观测**：审计/日志只记状态与安全错误码（`ScannerError.code`），绝不记录扫描器原始输出、argv 细节或上传文件内容。

## 8. 明确未做

- 未接 Portal `UPLOAD_SCANNER` / `uploads` / `http_api`；Portal 现有行为与测试未改；
- 未安装、未调用真实 ClamAV，未做真实病毒库扫描（本机无 `clamscan`，本单不联网、不安装软件）；
- 未新增第三方依赖（纯标准库）；未写日志/print；未落盘扫描器输出；
- 未改 `settings.json`；未 commit / push；未读改 review-receipts。
