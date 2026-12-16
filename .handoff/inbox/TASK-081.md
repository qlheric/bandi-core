# TASK-081　M1 集成测试 Java 版本自动选择与启动诊断（可验证前置）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：Java 选择 28 passed；M1 集成子集 11 passed；全 integration 68 passed） |
| **_Boundary:**（只许动） | `tests/integration/conftest.py`、`tests/unit/test_m1_java_select.py`（新增）、`.handoff/outbox/RESULT-081.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、只读检查 M1 仓/本机 JDK；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 文件做唯一命中精确替换并核对 diff；不得 commit/push、不得联网装包、不得改 settings、不得改 M1 仓、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `9e1318c`（已推送 origin）；M1 仓只读 |
| **_Commit:_**（对应提交） | 6394ac7 |

## 1. 目标

修全仓 integration 45 个 error 的真根因：M1 的 `RunApiServer.class` 是 Java 21 字节码（class major 65），默认 `java`/`JAVA_HOME` 是 JDK 17（major 61），JVM 立即 `UnsupportedClassVersionError` 退出，测试只看到“横幅没出现”。让 `tests/integration/conftest.py` 自动选择满足要求的 Java（支持 `M1_JAVA` 覆盖），并在失败时显示真正的 stderr 原因。之后默认环境下 integration 与全仓可验证。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
git status --porcelain -uall
.venv/Scripts/python.exe -V
Get-Command java | Select-Object -ExpandProperty Source
```

已知：默认 `java` = `G:\develop\jdk-17.0.20.1+1\bin\java.exe`；`JAVA_HOME` 也指 JDK17；机器另有 `G:\develop\temurin-21\bin\java.exe`、`G:\develop\jdk-21.0.11`、`G:\develop\jdk-25.0.4.1`。手动用 Java 21/25 启动应成功；用 Java 17 时 stderr 为 `UnsupportedClassVersionError ... class file version 65.0 ... up to 61.0`。既有未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改 M1 仓，不改业务代码；不改测试断言语义/不跳集成测试（M1 真的起不来仍必须红，并有可读原因）。

### A. `tests/integration/conftest.py`

1. 新增 Java 选择（纯标准库、可单测）：
   - 支持环境变量 `M1_JAVA` 指定 `java`/`java.exe` 绝对路径（优先级最高；若指向不可用/版本不够则明确报错，不静默换别的）。
   - 否则从候选中选择满足 M1 要求的 Java：候选至少包括 `JAVA_HOME/bin/java(.exe)`、`shutil.which("java")`，以及 `JAVA_HOME` 父目录下邻近 JDK（如 `jdk-*` / `temurin-*` 等，含本机 `G:\develop\temurin-21`、`jdk-25.0.4.1`）中的 `bin/java(.exe)`。可加入常见默认位置；所有候选去重、保留确定性顺序，并优先更高/满足版本。
   - 要求版本从 M1 `RunApiServer.class` 的 class file major 推导（major-44，例如 65→21）；读不到 class 时默认要求 21（M1 pom release=21），不要用固定 JDK17。
   - 用 `java -version` 等只读探测版本（解析 `"21.0.13"` / `"25..."`; 兼容 `1.8`），缓存结果；候选不存在/探测失败跳过；最终没有满足版本 → `RuntimeError`，信息列出尝试过的路径+版本+所需版本+设置 `M1_JAVA` 的提示。
   - `start_m1()` 真正启动 JVM 时使用选中的 java 路径（不写死 `"java"`）；`_run_maven`/`_ensure_compiled` 若需要 javac/JAVA_HOME 也保持可工作（可给 Maven 子进程传选中 JDK 的 `JAVA_HOME` 或至少不改坏现状；dummy：现有 class 已存在）。
2. 启动诊断：`start_m1` 横幅超时 / 进程提前退出时，错误信息除 stderr 路径外带上 **stderr 尾部（如最后 2000 字符）** 及选中的 java 路径/版本；`pytest -q` 时即便临时目录后来被清理，也能一眼看到 `UnsupportedClassVersionError` 这类根因。不得掩盖原始失败或把集成测试改成 skip。
3. `M1Process` 及现有 fixture 接口不变；测试行为不变。

### B. 新测试 `tests/unit/test_m1_java_select.py`

4. 用 monkeypatch/临时可执行假 java 或直接测纯辅助函数（避免依赖特定机器路径，但可加一条本机存在 Java21 时的条件断言或仅在候选选择函数中验证）：
   - 解析 class major → required 版本（如临时写 8 字节 class 头 major 65 → 21）；
   - 解析 `java -version` 输出 1.8/17/21/25；
   - 候选选择：M1_JAVA 优先；默认会跳过版本过低的候选、选中 >= 要求的候选；没有满足版本时抛清晰 RuntimeError；`M1_JAVA` 无效时不静默回落；
   - 启动失败诊断文本包含 stderr 尾部（可 mock subprocess 立即退出并写 stderr 内容到临时 fake stderr? 简化：直接单测 helper `_stderr_tail` 或 monkeypatch Popen）。
5. 不要求硬编码某个盘符路径在断言里；测试可 monkeypatch 候选列表/版本探测函数，保证跨机可跑。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新选择/诊断单测 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_m1_java_select.py -q -p no:cacheprovider` | 全绿 |
| 2 | 不手动改 JAVA_HOME 的 M1 真 HTTP 集成子集 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/integration/test_m1_client_http.py -q -p no:cacheprovider` | 全绿（M1 真启动，不 skip） |
| 3 | 全 integration | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/integration -q -p no:cacheprovider` | 全绿，无 error |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不调其它 agent；不改 settings/M1 仓/业务代码；不读改提交 review-receipts。
- 不得用 `pytest.skip`/放宽集成测试逃避；M1 起不来仍要失败。
- 不写 raw token/OTP/key 到代码/日志/回执；错误诊断仅含 JVM 启动 stderr 与版本路径信息。

## 5. 回滚

回退 `tests/integration/conftest.py` 到 `9e1318c` 并删除新测试/回执；不影响生产数据。

## 6. 回执要求

写 `.handoff/outbox/RESULT-081.md`：探针/基线、改动文件+关键 diff（候选选择顺序/Required major/启动 java/stderr 尾）、§3 三条命令真实完整输出（含真实 M1 启动）、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
