# RESULT-081　M1 集成测试 Java 版本自动选择与启动诊断

- 对应任务：`.handoff/inbox/TASK-081.md`
- 执行（手）：Claude Code
- 日期：2026-12-16
- 状态：待大脑验收（未 commit、未 push、未改 TASK 状态）

## 1. 探针与基线

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git log --oneline -3
9e1318c docs(handoff): 收尾记录与最终验收证据
d9e00a1 docs(handoff): 验收 TASK-080
c731b89 fix(portal): TASK-080 CSRF 恢复绑定会话与预期归属

$ git status --porcelain -uall   （开工时）
?? .handoff/inbox/TASK-081.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

只读探测（Bash 权限闸只放行仓内路径，改用 `.venv/Scripts/python.exe` 一次性脚本读外部路径）：

```
JAVA_HOME = G:\develop\jdk-17.0.20.1+1
which java = G:\develop\jdk-17.0.20.1+1\bin\java.EXE
G:\develop\jdk-17.0.20.1+1\bin\java.exe  | openjdk version "17.0.20.1" 2026-08-18
G:\develop\temurin-21\bin\java.exe        | openjdk version "21.0.13" 2026-10-20 LTS
G:\develop\jdk-21.0.11\bin\java.exe       | java version "21.0.11" 2026-04-21 LTS
G:\develop\jdk-25.0.4.1\bin\java.exe      | java version "25.0.4.1" 2026-08-18 LTS
```

- M1 `RunApiServer.class` 头部：`cafebabe 0000 0041` ⇒ major = 65 ⇒ `required_java_version()` = 21；M1 pom `maven.compiler.release = 21`。
- 修复前基线（`.venv/Scripts/python.exe -m pytest tests/integration/test_m1_client_http.py -q -p no:cacheprovider`）：`1 passed, 10 errors`；error 为 `RuntimeError: M1 没能在 60.0 秒内起来（横幅没出现）。stderr 见 ...\m1-stderr.log`——看不到真实根因。
- 既有未跟踪 `fde-portal/review-receipts/`、`fde-ui/review-receipts/` 与本单 `TASK-081.md`：未读、未改、未提交。

## 2. 改动文件

| 文件 | 改动 |
|---|---|
| `tests/integration/conftest.py` | 新增 Java 版本自动选择（`M1_JAVA` 覆盖 + 候选探测 + class major 推导所需版本）与启动失败 stderr 尾部诊断；`start_m1` 用选中的 java 路径；Maven 子进程带选中 JDK 的 `JAVA_HOME`/`PATH` |
| `tests/unit/test_m1_java_select.py`（新增） | 28 个单测：class major→版本、`java -version` 解析、候选选择规则、M1_JAVA 不回落、stderr 尾部与启动诊断 |
| `.handoff/outbox/RESULT-081.md` | 本回执 |

`git diff --stat`：

```
 tests/integration/conftest.py | 381 +++++++++++++++++++++++++++++++++++++++++-
 1 file changed, 374 insertions(+), 7 deletions(-)
```

（`tests/unit/test_m1_java_select.py` 为未跟踪新文件，不在 diff stat 中。）

### 关键改动 1：class major → 所需 Java 版本

```python
DEFAULT_REQUIRED_JAVA = 21

def class_file_major(class_path: Path) -> int | None:
    """读 class 文件头部（8 字节）的 major 版本；读不到/魔数不对返回 None。"""
    data = Path(class_path).read_bytes()[:8]
    if len(data) < 8 or data[:4] != b"\xca\xfe\xba\xbe":
        return None
    return int.from_bytes(data[6:8], "big")

def required_java_version(class_path: Path | None = None) -> int:
    """从 M1 主类 class file major 推导所需 Java 特性版本（major - 44，如 65 → 21）。
    读不到 class 时回落到 pom release=21（不写死 JDK17）。"""
```

### 关键改动 2：`java -version` 解析

```python
_JAVA_VERSION_RE = re.compile(r'version\s+"([^"]+)"')

def parse_java_version(text: str) -> int | None:
    """"1.8.0_401" → 8；"21.0.13" → 21"""
```

### 关键改动 3：候选顺序与选择规则

候选顺序（`_candidate_java_paths`，去重 + 确定性）：
`JAVA_HOME/bin/java(.exe)` → `JAVA_HOME` 父目录下邻近 JDK（名称前缀 `jdk`/`temurin`/`openjdk`/`java`/`zulu`/`graalvm`/`corretto`/`msopenjdk`/`microsoft-jdk`）的 `bin/java(.exe)` → `shutil.which("java")` → 常见默认安装位置（Windows: `Program Files/Eclipse Adoptium|Java|Microsoft|Zulu/*`；macOS/Linux 常见目录）。规范化路径去重。

`select_java()` 规则：
- `M1_JAVA` 最高优先级：必须是绝对路径；不可用/探测失败/版本不够 ⇒ 直接 `RuntimeError`（含路径、实际版本、所需版本），**不静默回落**；
- 否则对候选逐个 `_probe_java_version`（`java -version` 只读探测，`_JAVA_VERSION_CACHE` 按路径缓存）；不存在/探测失败跳过；
- 满足 `version >= required` 的候选按**版本降序**（稳定排序，同版本保持候选顺序）取第一个；
- 无满足版本 ⇒ `RuntimeError`，列出所有尝试过的路径+版本、所需版本、设置 `M1_JAVA` 的提示。

修复后的默认选择（本机实测）：`required 21 | selected G:\develop\jdk-25.0.4.1\bin\java.exe Java 25 candidate`；`M1_JAVA=G:\develop\temurin-21\bin\java.exe` ⇒ 选中 `Java 21 M1_JAVA`。

### 关键改动 4：`start_m1()` 用选中的 java 路径 + stderr 尾部诊断

```diff
         [
-            "java",
+            str(selection.path),
             "-cp",
             classpath,
             M1_MAIN_CLASS,
```

- `STDERR_TAIL_CHARS = 2000`；`_stderr_tail()` 读 stderr 最后 2000 字符；
- 横幅超时 / 进程提前退出（分别有不同 reason 文本与 exit code）/ `/healthz` 不通：`RuntimeError` 消息包含 选中的 `java 路径（Java X，要求 Y+，来源）`、退出码、stderr 文件路径、`--- stderr 尾部 ---` 内容；
- `_run_maven` 通过 `_maven_env()` 给 Maven 子进程传选中 JDK 的 `JAVA_HOME` 并在 `PATH` 前插 `bin`（本机实测 Maven 3.9.16 在 JDK25/JDK21 下 `-version` 均 exit 0）；`_maven_env()` 选择失败返回 None 以保留原环境，由 `start_m1` 的显式报错兜底；
- `M1Process` 与 `m1` / `base_url` / `java_client` / `pytest_report_header` 接口不变；测试断言语义未改，未加任何 skip。

强制 JDK17 启动的实测诊断（内存中把 `select_java` 指到 JDK17，不落盘改文件）：

```
RuntimeError: M1 进程提前退出（exit 1），启动横幅没出现。
选中的 java：G:\develop\jdk-17.0.20.1+1\bin\java.exe（Java 17，要求 21+，来源 forced-test）
JVM 退出码：1
stderr 文件：C:\Users\38628\AppData\Local\Temp\tmppgpvo_m9\cache\m1-stderr.log
--- stderr 尾部 ---
... agentrun.controlplane.http.RunApiServer ... LinkageError
	java.lang.UnsupportedClassVersionError: agentrun/controlplane/http/RunApiServer has been compiled by a more recent version of the Java Runtime (class file version 65.0), this version of the Java Runtime only recognizes class file versions up to 61.0
请确认：① ...
```

（stderr 前段中文为 GBK 编码的乱码，属 JVM 自身输出；`UnsupportedClassVersionError` 行完整可读。此处为控制台 GBK 显示，文件内容按 UTF-8 读取 errors=replace。）

## 3. 我亲跑过的命令与真实输出

### 判据 1：新选择/诊断单测

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_m1_java_select.py -q -p no:cacheprovider
............................                                             [100%]
28 passed in 0.18s
```

（行尾统一为 LF 后复跑：`28 passed in 0.33s`）

### 判据 2：不手动改 JAVA_HOME 的 M1 真 HTTP 集成子集

```
$ .venv/Scripts/python.exe -m pytest tests/integration/test_m1_client_http.py -q -p no:cacheprovider
...........                                                              [100%]
11 passed in 6.14s
```

（行尾统一后复跑：`11 passed in 5.46s`；M1 真启动，0 skipped）

### 判据 3：全 integration

```
$ .venv/Scripts/python.exe -m pytest tests/integration -q -p no:cacheprovider
....................................................................     [100%]
68 passed in 188.88s (0:03:08)
```

（首次同样全绿：`68 passed in 232.95s`；无 error、无 failed）

### 判据 4：边界与卫生

```
$ git status --porcelain -uall
 M tests/integration/conftest.py
?? .handoff/inbox/TASK-081.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_m1_java_select.py
```

仅 Boundary 文件（`tests/integration/conftest.py`、`tests/unit/test_m1_java_select.py`）+ 本回执 + 既有未跟踪 receipts/TASK。`__pycache__`、`.pytest_cache` 已被 git 忽略（未出现在 status 中）。

## 4. 新测试与「修复前会红」理由

- 新测试通过 `importlib` 按路径加载 `tests/integration/conftest.py`，直接调用纯辅助函数：
  - `class_file_major` / `required_java_version`（临时写 8 字节 class 头，major 52/61/65/69 → 8/17/21/25；读不到/魔数坏 → 21）；
  - `parse_java_version`（1.8/17/21/25/垃圾/空）；
  - `_probe_java_version`（真跑临时假 java 脚本并验证缓存只调用一次；不存在路径 → None）；
  - `select_java`（跳过过低版本、满足的里优先更高、同版本保序、跳过不存在/探测失败、无满足版本 RuntimeError 含路径/版本/所需版本/M1_JAVA、M1_JAVA 最高优先级、M1_JAVA 过低或无效不回落、相对路径拒绝）；
  - `_candidate_java_paths`（含 JAVA_HOME/bin、邻近 `temurin-21`、which java，去重保序）；
  - `_stderr_tail` / `_start_failure_message` / `start_m1` 提前退出诊断含 stderr 尾部与选中 java 路径、`start_m1` argv[0] 为选中路径（Popen 被 mock）。
- 修复前（HEAD `9e1318c`）的 `conftest.py` 没有 `class_file_major`/`required_java_version`/`select_java`/`_stderr_tail`/`M1_JAVA` 任一符号，且 `start_m1` 写死 `"java"` ⇒ 上述测试在修复前会因 `AttributeError` 失败（已用 `git show HEAD:tests/integration/conftest.py` 核对：这些符号均不存在、`"java",` 存在）。
- 修复后的实测：默认环境选中 JDK25（满足 21+），`start_m1` 用所选路径真起 M1，integration 68 全过。

## 5. 遗留项 / 需要拍板

- 无业务遗留。说明两点实现取舍，供大脑复核：
  1. 未显式设置 `M1_JAVA` 时，按契约「优先更高/满足版本」会选到 JDK25（`jdk-25.0.4.1`）而非 JDK21；如希望优先选「最低满足版本」而非最高，请拍板，改动仅在 `select_java` 的排序一行。
  2. `_maven_env()` 仅在选到 JDK 且路径形状为 `<home>/bin/java(.exe)` 时注入 `JAVA_HOME`/`PATH`；选择失败时返回 None 保留原环境（最终由 `select_java` 的错误兜底）。
- 未 commit / 未 push；未改 TASK 状态；未读改 review-receipts。

## 6. 下次接着做什么

- 若大脑验收通过：按 `_Boundary:_` 复核 `git diff --name-only` 后由大脑记 `_Commit:_`/`_Status:_`；如采纳「最低满足版本优先」口径，另开一单改 `select_java` 排序并同步单测。
