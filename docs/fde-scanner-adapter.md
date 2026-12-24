# FDE Portal ClamAV CLI 扫描器适配器（TASK-107 / TASK-110）

> 状态：**TASK-107 独立适配器已验收；TASK-110 已把适配器接入 Portal 上传路由 `v2/portal/http_api.py` 的 `_scanner(handler)`**。
> **默认关闭**：未配置 `PORTAL_SCANNER_*`、`UPLOAD_SCANNER=None`、`app.portal_upload_scanner=None` 时 `_scanner` 返回 `None`，
> 上传保持既有 fail-closed（`status=failed`、`scanner_detail=scanner_unavailable`，不可下载）。
> 配置非法（缺 `executable`、坏 ARGS JSON、坏数值等）同样返回 `None`，不抛 500、不打印配置、绝不自动 clean。
> 本机已安装 ClamAV 1.5.5（`E:\ClamAV\clamscan.exe`，数据库 `E:\ClamAV\database`），已做真实安装 smoke
> （合成 clean 文件 + 临时自定义 `.ndb` 测试签名，**非 EICAR**；只读运行 `clamscan`，未改安装目录/病毒库）。
> 自动测试只用 `tmp_path` 内的纯合成 Python 假扫描器（真子进程），不强依赖 E 盘路径；真实 smoke 结果见
> `.handoff/outbox/RESULT-110.md`。

## 1. 现状与模块位置

| 文件 | 作用 |
|---|---|
| `v2/portal/scanner.py` | TASK-107：独立 ClamAV CLI 适配器（纯标准库：`subprocess` / `threading` / `json` / `re` 等）；TASK-110 未改 |
| `v2/portal/http_api.py` | TASK-107：`_scanner(handler)` 初版（仅 `app.portal_upload_scanner`/`UPLOAD_SCANNER`）；**TASK-110：接入环境派生 `clamav_scanner`，三级优先级，异常 fail-closed** |
| `v2/portal/uploads.py` | 未改：隔离区状态机（`clean` 唯一可读；`rejected`/`failed` 不可下载；`scanner=None` → `failed`/`scanner_unavailable`） |
| `tests/unit/test_portal_scanner.py` | TASK-107：配置校验、命令构造、本地 fake scanner 真子进程、错误路径、静态卫生 |
| `tests/unit/test_portal_scanner_integration.py` | **TASK-110 新增**：Portal 路由接线（无配置 fail-closed、env 假扫描器 clean/rejected/error/timeout、非法 env、优先级、静态卫生） |
| `tests/unit/test_portal_http.py` | **TASK-110 仅加夹具**：autouse 清 `PORTAL_SCANNER_*` env（保护旧 fail-closed 断言，未弱化旧断言） |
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
- `clamav_scanner(config) -> Callable[[Path], str]`：返回调用 `run_clamav_scan` 的闭包，可注入
  `http_api.UPLOAD_SCANNER` 或 `app.portal_upload_scanner`；返回的 `"clean"` / `"rejected"` 可被现有
  `uploads._normalize_scan` 直接消费，抛异常时由现有 uploads 的 `except` 映射为 `failed`。

## 2. 环境变量表（只列变量名/含义/默认值；不写真实秘密）

| 变量名 | 必填 | 默认 | 含义与校验 |
|---|---|---|---|
| `PORTAL_SCANNER_EXECUTABLE` | 是 | 无 | 扫描器可执行文件；strip 后非空，原始值含 CR/LF/NUL 直接拒；`from_env` **不检查存在性**，执行时缺失 → `executable_missing` |
| `PORTAL_SCANNER_ARGS_JSON` | 否 | 空 tuple | JSON **字符串数组**（`list[str]`，每项非空且不含 NUL）；作为可执行文件后的参数前缀（如 Python 假扫描器脚本路径或 `--database=...`）；非法 → `invalid_config` |
| `PORTAL_SCANNER_TIMEOUT_SECONDS` | 否 | `30` | 有限数值且 `0 < timeout <= 120`（拒绝 0/负/NaN/Inf/非数字/>120）；真实 `clamscan` 加载官方库约 13s，建议按需调大（上限 120） |
| `PORTAL_SCANNER_MAX_OUTPUT_BYTES` | 否 | `8192` | 十进制整数 `256..65536`；stdout + stderr **合计**输出上限 |
| `PORTAL_SMTP_READY` | **不读取** | — | 旧就绪开关；本适配器源码不含此字符串，空配置 + 旧开关不会变成可用 |

补充：

- `from_env` 遇到缺失必填或任何非法值一律 `ScannerError("invalid_config", 固定安全短语)`（fail-closed）；
- 安全消息只说明变量名与规则，**不回显变量值**（路径/argv 哨兵测试锁定）；
- `configured_from_env(env)` 不抛异常；`env` 可传入 dict（测试用）或省略读 `os.environ`。

### 2.1 本机环境变量示例（不含秘密）

Windows PowerShell 示例（仅在需要启用真实扫描时设置；不设置 = 默认关闭）：

```powershell
$env:PORTAL_SCANNER_EXECUTABLE = 'E:\ClamAV\clamscan.exe'
$env:PORTAL_SCANNER_ARGS_JSON = '["--database=E:\\ClamAV\\database"]'
$env:PORTAL_SCANNER_TIMEOUT_SECONDS = '60'
```

说明：

- `PORTAL_SCANNER_ARGS_JSON` 的值本身是 JSON 字符串数组，所以 JSON 里每个反斜杠要写成 `\\`（见上例）；
  它会被放在 `clamscan.exe` 之后、`--no-summary --infected -- <path>` 之前；
- 本机 `E:\ClamAV\database` 为已更新的官方病毒库；只读使用，**不要**在运行期修改/删除；
- 以上示例只在本机/部署环境注入，不要把真实路径或任何密钥写进代码/文档/回执；Portal 不打印也不记录 env 或 argv 原文。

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

## 6. Portal 接线（TASK-110）

`v2/portal/http_api.py` 的 `_scanner(handler)` 是上传路由唯一的扫描器解析点（`_route_upload` 调用
`portal_uploads.receive_upload(..., scanner=_scanner(handler))`），解析优先级：

1. `handler.app.portal_upload_scanner` 若 `is not None` → 直接返回（显式注入优先，即使 env 也设了）；
2. 模块级 `http_api.UPLOAD_SCANNER` 若 `is not None` → 返回（保持旧测试 monkeypatch 行为）；
3. 否则 `try: cfg = portal_scanner.ScannerConfig.from_env(); return portal_scanner.clamav_scanner(cfg) if cfg.is_configured() else None`；
   捕获 `ScannerError` 及配置解析的任何异常 → 返回 `None`。

要点：

- **默认关闭 / fail-closed**：无 env、`UPLOAD_SCANNER=None`、`app.portal_upload_scanner=None` → `_scanner` 返回 `None`；
  `uploads` 内核标 `status=failed`、`scanner_detail=scanner_unavailable`，不可下载，HTTP 仍为 201（响应字段未改）。
- **配置非法不 500**：缺 `PORTAL_SCANNER_EXECUTABLE`、坏 ARGS JSON、坏 timeout / max_output → `_scanner` 返回 `None`，
  上传照常 `failed` / `scanner_unavailable`；不抛 500、不打印配置、不自动 clean。
- **结果映射不变**：`clamav_scanner` 返回 `"clean"` → 上传 `status=clean`（唯一可下载状态）；`"rejected"` → `status=rejected`
  （不可下载，下载 409 `not_clean`）；`ScannerError` 或其它异常被 uploads 捕获 → `status=failed`、
  `scanner_detail=scanner_error:<type>`；不把 `ScannerError` 原文回显客户端。
- **不泄露**：`http_api` 不 import `logging` / `subprocess`，`_scanner` 内无 print、不手读 `os.environ`；env/argv 原文、
  扫描器 stdout/stderr、上传文件内容均不进入响应、元数据、审计或终端。
- `UPLOAD_SCANNER` 为 `None` 时无法区分「未设置」和「显式关闭」：若同时设了合法 env，第 3 步会启用；
  要关闭就清掉 env。`tests/unit/test_portal_http.py` 与 `tests/unit/test_portal_scanner_integration.py` 都用 autouse 夹具
  清 `PORTAL_SCANNER_*` env，保证旧断言稳定。
- 注意：`from_env()` 不检查可执行文件是否存在；env 指向不存在的可执行文件时 `_scanner` 仍返回 callable，
  每次扫描抛 `ScannerError("executable_missing")` → 上传 `failed` / `scanner_error:ScannerError`（fail-closed）。

## 7. 本地 fake scanner 测试说明

### 7.1 TASK-107 适配器单测 `tests/unit/test_portal_scanner.py`

在 `tmp_path` 写一个**纯合成 Python 假脚本**（不是真实杀毒软件），通过真实 `subprocess.Popen` 执行：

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

### 7.2 TASK-110 接线测试 `tests/unit/test_portal_scanner_integration.py`

真起 ConsoleApp HTTP 服务 + 真上传路由/内核；假扫描器同样是 `tmp_path` 里的纯合成 Python 脚本
（`PORTAL_SCANNER_EXECUTABLE=sys.executable`、`PORTAL_SCANNER_ARGS_JSON=[script]`，真子进程），按上传内容里的
合成标记决定退出码（`FAKE-SCANNER-MARKER-REJECT` → 1、`...-ERROR` → 2 并输出哨兵、`...-TIMEOUT` → sleep 30、否则 0）。
覆盖：

- 无 env / 无注入 → `_scanner` 为 `None`；HTTP 上传 → 201 `failed` / `scanner_unavailable`；下载 409 `not_clean`；
  `uploads.read_upload_bytes` 抛 `UploadError("not_clean")`；元数据落盘为 `failed` 且不含上传内容；
- env 假扫描器 clean → `_scanner` 返回 callable；上传 201 `clean`，下载 200 字节一致；sidecar 校验 1 次调用、
  argv 为 `["--no-summary", "--infected", "--", str(blob)]`、pid ≠ 当前进程（真子进程）；
- env 假扫描器 rejected（exit 1）→ 201 `rejected`，下载 409 `not_clean`，内核读取被拒；
- env 假扫描器 error（exit 2）→ 201 `failed` / `scanner_error:ScannerError`；扫描器输出哨兵不出现在响应、元数据、审计、capsys；
- env 假扫描器 timeout（timeout=0.5）→ 201 `failed` / `scanner_error:ScannerError`，耗时 < 10s，下载 409；
- env 缺 executable（仅设带哨兵的 ARGS_JSON）→ `_scanner` 为 `None`、上传 `failed`、capsys 空、响应/审计不含哨兵；
- env 坏 ARGS JSON → 同上；坏 timeout / max_output（0 / nan / 121 / 10 / abc）→ `_scanner` 为 `None`；
- 优先级：`app.portal_upload_scanner=lambda...` 优先于 env（上传 rejected、假扫描器 sidecar 0 次）；
  `UPLOAD_SCANNER` 非 None 优先于 env（同上）；`app.portal_upload_scanner=None` 回落到 env 并 clean；
  旧 monkeypatch `UPLOAD_SCANNER=None` 且无 env 仍为 `None`；
- 静态卫生：`http_api.py` 有 `from . import scanner as portal_scanner`，不 import `subprocess`/`logging`，
  源码不含 `shell=True`（含空格变体）；`_scanner` 的 AST 含 `from_env`/`is_configured`/`clamav_scanner` 属性调用、
  无 print、无 `os.environ`；`scanner.py` 不反向 import `http_api`（注释里的旧注入示例不算依赖）。

运行：

```
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner.py -q -p no:cacheprovider
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner_integration.py -q -p no:cacheprovider
```

## 8. 真实安装 smoke（手工，不放进自动测试）

- 环境：本机 ClamAV 1.5.5（`E:\ClamAV\clamscan.exe`）与已更新官方库 `E:\ClamAV\database`（TASK-110 基线实测）。
- 方式：在系统临时目录（Tmp）新建子目录，放合成 clean 文件与临时自定义 `.ndb`（形如
  `Task110.TestSignature:0:*:<hex>`，纯合成字节串，**非 EICAR**），用适配器的 `ScannerConfig` +
  `run_clamav_scan`（参数前缀 `["--database=E:\\ClamAV\\database", "--database=<tmp>"]`，ClamAV 支持多个
  `--database`）分别扫描；结束 `shutil.rmtree` 清理临时目录，**不碰 `E:\ClamAV` 安装目录/病毒库**。
- 期望：官方库扫合成 clean 文件 → `"clean"`；双库扫含签名文件 → `"rejected"`；全程无 shell，不打印扫描输出。
- 不放进自动测试的原因：依赖 `E:\ClamAV` 安装路径，且每次 `clamscan` 加载官方库约 13s；自动测试保留 `tmp_path`
  假扫描器（真子进程）作回归。实际 smoke 结果（耗时/结论）写 `.handoff/outbox/RESULT-110.md`。

## 9. 明确未做 / 后续

- 未改 `scanner.py`、`uploads.py`、mailer、前端、旧数据；未改任何现有错误响应/安全规则；
- 未做真实 EICAR 样本测试（改用合成 clean + 自定义 `.ndb` 测试签名；EICAR 由后续部署环境另行决定）；
- 未在 Portal 内新增日志/审计字段；审计仍只记上传状态与 `scanner_detail` 固定短语，不记扫描器输出/argv/env；
- 未新增第三方依赖（纯标准库）；未联网；未下载/安装软件；
- 未改 `settings.json`；未 commit / push；未读改 review-receipts；
- 后续可选：真实 `clamscan` 加载官方库约 13s，生产若启用需评估上传时延并把 `PORTAL_SCANNER_TIMEOUT_SECONDS`
  设到足够大（<=120）或改用常驻扫描服务（已于 **v1.3.0** 落地，见下节 §10）。

## 10. v1.3.0 守护进程扫描加速（`clamdscan --fdpass` & TCP `clamd` `zINSTREAM`）

为消除 `clamscan` 每次上传约 13s 的病毒库冷启动时延，v1.3.0 新增两条零第三方依赖、完全 fail-closed 的守护进程加速通道：

### 10.1 `clamdscan --fdpass` 模式（`v2/portal/scanner.py`）

- 环境变量 `PORTAL_SCANNER_MODE`：可选 `clamscan`（默认）或 `clamdscan`；当未显式指定 `PORTAL_SCANNER_MODE` 且 `PORTAL_SCANNER_EXECUTABLE` 文件名以 `clamdscan` / `clamdscan.exe` 结尾时自动切入 `clamdscan` 模式；非法模式值抛出 `ScannerError("invalid_config")`。
- 命令构造：`build_clamav_command` 在 `clamdscan` 模式下固定附加 `--fdpass --no-summary --infected -- <path>`，透传文件描述符给常驻 `clamd`，兼容非 root / 只读容器挂载，且保持 `shell=False` 与原有输出/超时上限。
- `safe_config_status()` 维持既有 6 字段固定契约与零网络静态卫生边界。

### 10.2 纯标准库 TCP `clamd` `zINSTREAM` 直连（`v2/portal/clamd_scanner.py`）

- 单独置于 `v2/portal/clamd_scanner.py`（隔离 `socket`/`struct`/`ipaddress` 网络导入，确保 `v2/portal/scanner.py` 维持纯子进程零网络静态约束）。
- 环境变量：
  - `PORTAL_SCANNER_CLAMD_ADDR`：`host:port` 或 `[ipv6]:port`（如 `127.0.0.1:3310` 或内网 `clamd:3310`）；
  - `PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET`：默认 `0`（仅允许 `127.0.0.1` / `::1` / `localhost`）；置 `1` 时仅额外放行 RFC1918 私网 IP 及受控内网服务名（`clamd`、`bandi-clamd`、`*.svc`、`*.svc.cluster.local`、`*.internal`）；
  - `PORTAL_SCANNER_CLAMD_TIMEOUT_SECONDS`：默认 `15`（范围 `(0, 120]`）。
- **硬安全边界**：永久拦截公网 IP、任意未授权公网域名、`169.254.0.0/16` 云元数据段、IPv4-mapped IPv6 元数据地址与 `0.0.0.0`；响应超 4KB、连接断开、超时、`ERROR` 响应或非法协议一律 `ScannerError`（fail-closed，不回显服务端错误原文与文件内容）。
- **Portal 接线优先级（`v2/portal/http_api.py:_scanner`）**：
  1. `handler.app.portal_upload_scanner`；
  2. `http_api.UPLOAD_SCANNER`；
  3. `ScannerConfig.from_env()`（`clamscan` / `clamdscan --fdpass`）；
  4. `clamd_scanner.resolve_clamd_scanner_from_env()`（`PORTAL_SCANNER_CLAMD_ADDR` TCP `zINSTREAM`）；
  5. 全部未配或非法 → `None`（fail-closed `scanner_unavailable`）。
