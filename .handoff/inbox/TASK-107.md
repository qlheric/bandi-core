# TASK-107　ClamAV 扫描器适配器（独立模块 + 本地假扫描器测试）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-19 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-19 脑验收：扫描器适配器 95 passed；Portal 回归 333 passed） |
| **_Boundary:**（只许动） | `v2/portal/scanner.py`（新增）、`tests/unit/test_portal_scanner.py`（新增）、`docs/fde-scanner-adapter.md`（新增）、`.handoff/outbox/RESULT-107.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行本地 fake scanner 子进程（仅临时目录/loopback 无关）；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得安装 ClamAV/软件 |
| **_Depends:_**（依赖） | 当前 HEAD `32681d6`（TASK-106 已验收）；用户同意先做本地适配器+假服务测试 |
| **_Commit:_**（对应提交） | 50cac32 |
+
## 1. 目标
+
+先交付一个**独立、可用本地假扫描器测试**的 ClamAV CLI 适配器（不先接 Portal 生产路由）：从环境变量读取扫描器可执行文件/参数前缀/超时/输出上限，使用 `subprocess.Popen` 无 shell 执行，映射 ClamAV 退出码 0→`clean`、1→`rejected`，其余/超时/超输出/启动失败→安全 `ScannerError`（fail-closed，上传 API 已有 catch 会把异常映射 `failed`）。用本机 Python 假扫描器脚本真跑 clean/infected/error/timeout/output-flood；本机没有安装 ClamAV，真实病毒库扫描等安装/选型后做。
+
+## 1.5 基线（先跑并贴入回执）
+
+```powershell
+Set-Location 'G:\Agentwork_v2'
+git rev-parse --show-toplevel
+.venv/Scripts/python.exe -V
+git status --porcelain -uall
+```
+
+HEAD `32681d6`；未跟踪 review-receipts 不读不改不提交。**本机 `clamscan` 未安装**，不要尝试安装/下载。
+
+## 2. 契约
+
+只新增 Boundary；纯标准库；不改 Portal 路由/`UPLOAD_SCANNER`/uploads/旧测试/配置；默认未配置不可用；不调用外网；不执行真实杀毒软件（仅测试临时假脚本）。
+
+### A. 新模块 `v2/portal/scanner.py`
+
+1. `ScannerError(Exception)`（code ∈ `invalid_config|invalid_path|executable_missing|timeout|output_limit|scan_failed`；`str`/`repr` 不含敏感文件内容/完整扫描器输出；只给安全 code/短语）。
+2. `ScannerConfig`（frozen dataclass 或等价）：
+   - 字段：`executable: str`、`args_prefix: tuple[str,...] = ()`、`timeout_seconds: float = 30.0`、`max_output_bytes: int = 8192`；`is_configured() -> bool`。
+   - `from_env(env=None)`：
+     * `PORTAL_SCANNER_EXECUTABLE`（必填非空；缺失→`ScannerError("invalid_config")`；不检查存在性于此，执行时缺失→executable_missing）；
+     * `PORTAL_SCANNER_ARGS_JSON`（可选 JSON 数组字符串；缺省空 tuple；必须 list[str] 每项非空；非法→invalid_config；用于 Python 假扫描器/包装脚本前缀）；
+     * `PORTAL_SCANNER_TIMEOUT_SECONDS`（缺省 30；0<timeout<=120；非法→invalid_config）；
+     * `PORTAL_SCANNER_MAX_OUTPUT_BYTES`（缺省 8192；256..65536 整数；非法→invalid_config）；
+     * 不读取 `PORTAL_SMTP_READY`/不连接网络；`configured_from_env(env)` 不抛、缺/坏配置返回 False；`safe_config_status(env)` 仅返回 configured/executable_set/args_count/timeout_seconds/max_output_bytes 等无 argv 原文。
+3. `build_clamav_command(config, file_path) -> list[str]`（纯函数）：
+   - `[config.executable, *config.args_prefix, "--no-summary", "--infected", "--", str(file_path)]`；**绝不拼接字符串/不使用 shell**；
+   - 若 config 未 configured/坏 path → ScannerError；不做字符串命令拆分。
+4. `run_clamav_scan(config, file_path) -> "clean" | "rejected"`：
+   - 校验 config；`Path(file_path)` 必须存在且是文件（否则 `ScannerError("invalid_path")`，不执行）；
+   - 使用 `subprocess.Popen(command, shell=False, stdout=..., stderr=..., stdin=DEVNULL, creationflags=...)`，**有界输出**：不要无限 `capture_output` 占内存；可用临时文件/读取线程/等价，读取最多 `max_output_bytes`；超时（`config.timeout_seconds`）必须终止并等待回收（Windows 可 `proc.kill()`；避免遗留子进程/挂死）；退出码/异常清理；
+   - 输出总量超过 `max_output_bytes` → `ScannerError("output_limit")`（哪怕退出码 0，fail-closed）；
+   - 退出码 `0` → `"clean"`；`1` → `"rejected"`；其他 → `ScannerError("scan_failed")`；找不到可执行文件/OSError 启动 → `ScannerError("executable_missing")` 或 `scan_failed`（固定清楚；测试）；
+   - 超时 → 杀进程并 `ScannerError("timeout")`；所有异常不得泄漏完整扫描器 stdout/stderr/文件内容；不写日志/print；
+   - 返回简单字符串 `clean/rejected` 供 TASK-066 现有 `uploads._normalize_scan` 消费；异常路径由现有 uploads catch 映射 failed（本单不接线）。
+5. `clamav_scanner(config) -> Callable[[Path], str]`（可选便利）：返回调用 `run_clamav_scan` 的函数，便于未来 `http_api.UPLOAD_SCANNER` 注入；`__all__` 导出。
+
+### B. 新测试 `tests/unit/test_portal_scanner.py`
+
+6. 本地 fake scanner：用 `tmp_path` 写一个**Python 假脚本**（纯合成，按最后参数文件名或内容决定行为），通过 `ScannerConfig(executable=sys.executable, args_prefix=(str(script),), timeout_seconds=..., max_output_bytes=...)` 真实 `subprocess.Popen` 执行（不 mock 核心）：
+   - clean：exit0、输出正常 → `run_clamav_scan` 返回 `"clean"`；命令实际带 `--no-summary --infected -- <path>`（脚本把收到 argv 写 sidecar 或测试解析，验证无 shell 拼接；路径可含空格/&/引号也完整单参数）；
+   - infected：exit1 + 输出 "FOUND" → `"rejected"`；
+   - error：exit2 → `ScannerError("scan_failed")`；
+   - timeout：脚本 sleep 超过小 timeout（如 0.5s/0.1s）→ `ScannerError("timeout")`，且耗时有限、进程已退出（检查 sidecar 或 pid 不存在）；不要把超时当 clean；
+   - output-limit：脚本输出超过 `max_output_bytes`（比如几千/小上限）→ `ScannerError("output_limit")`，不无限读；
+   - executable_missing：不存在的 executable → `ScannerError("executable_missing")`（或约定 code，测试锁死）；坏 path/不存在路径 → `invalid_path` 且不执行；
+   - config：缺 EXECUTABLE、坏 ARGS JSON/非 list/空元素、坏 timeout(0/负/非数字/>120)/max_output(<256/>65536/非整数)、configured_from_env 不抛返回 False/True、safe summary 不含 argv 原文/路径秘密；`build_clamav_command` 顺序/args_prefix 处理；`clamav_scanner` 闭包执行一次。
+   - 静态：无 `shell=True`、无 print/logging 敏感输出、无网络/DB/真实杀毒命令；旧 `uploads`/portal 测试全绿。
+### C. 文档 `docs/fde-scanner-adapter.md`
+
+7. 说明独立适配器现状（尚未接 Portal `UPLOAD_SCANNER`，默认关闭）、环境变量表、ClamAV CLI 参数/退出码映射（0 clean/1 rejected/其他失败）、超时/输出上限、路径传 argv 无 shell、本地 fake scanner 测试、等真实 ClamAV 安装/选型后再接线的计划；明确未安装/未做真实病毒库扫描。
+## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）
+
+| # | 判据 | 命令 | 期望 |
+|---|---|---|---|
+| 1 | 扫描器适配器+fake scanner 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_scanner.py -q -p no:cacheprovider` | 全绿，含真实 fake 子进程 clean/rejected/error/timeout/output |
+| 2 | Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_uploads.py tests/unit/test_portal_ooxml_hardening.py tests/unit/test_portal_mailer.py -q -p no:cacheprovider` | 全绿（未接线，无行为变化） |
+| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |
+
+## 4. 禁区
+
+- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
+- 不改 Portal 路由/`UPLOAD_SCANNER`/uploads/旧 tests/models/store/events/前端；不安装/调用真实 ClamAV/杀毒；不 `shell=True`/不拼接命令；不无限读子进程输出；不把 timeout/错误/超输出当 clean；不写 raw token/OTP/key/文件内容到日志/回执。
+## 5. 回滚
+
+删除新增 scanner/测试/文档/回执；Portal 行为未变。
+## 6. 回执要求
+
+写 `.handoff/outbox/RESULT-107.md`：探针/基线、模块 API/错误码/命令形状/超时与输出上限、§3 真实完整输出、新测试与修复前会红理由、未接 Portal/未装 ClamAV/真实 smoke 遗留、下次第一件事。禁止写 raw token/OTP/key。
