"""集成测试的夹具：**真起 M1 进程**（真 HTTP，不许 mock）。

## 为什么这么重

T3a 的判据要求「端到端幂等」必须有**真证据** ⇒ 必须有一个真的 M1 HTTP 服务在跑。
M1 仓在 `G:\\Agentwork_mvp\\m1-agent-run-control-plane`（**只读**），本夹具只做两件事：

1. 算出 M1 的运行时 classpath（`target/classes` + Maven 依赖 jar）；
2. 用 `subprocess` 起 `java ... RunApiServer --port=0`（**端口由 OS 分配** ⇒ 不与本机
   任何已占用端口冲突，18080/18085 都不碰），从 stdout 读出实际端口，然后轮询 `/healthz`。

**结束必杀进程**（`finally` 里 `kill()` + `wait()`）——不留后台 JVM。

## 环境变量（可覆盖，便于换机器）

| 变量 | 缺省 | 含义 |
|---|---|---|
| `M1_REPO` | `G:\\Agentwork_mvp\\m1-agent-run-control-plane` | M1 仓根（只读） |
| `MAVEN_CMD` | `G:\\develop\\apache-maven-3.9.16\\bin\\mvn.cmd` | Maven 可执行 |
| `M1_CP` | 空 | 直接给完整 classpath（跳过 Maven 探测，快路径） |
| `M1_JAVA` | 空 | 指定启动 M1 的 `java`/`java.exe` **绝对路径**（最高优先级；不可用/版本不够直接报错，不静默回落） |

## Java 版本自动选择（TASK-081）

M1 的 `RunApiServer.class` 编译目标是 Java 21（pom `release=21`）⇒ class file major 65。
本机默认 `java`/`JAVA_HOME` 若还是 JDK 17（major 61），JVM 会立即
`UnsupportedClassVersionError` 退出，旧夹具只看到「横幅没出现」。

现在 `start_m1()` 会：

* 从 `RunApiServer.class` 头部的 class major 推导所需版本（`major - 44`；读不到时按 pom 默认 21）；
* 依次读 `M1_JAVA`（最高优先级）、`JAVA_HOME/bin/java`、`shutil.which("java")`、
  `JAVA_HOME` 父目录下邻近 JDK（`jdk-*` / `temurin-*` 等）、常见默认安装位置；
* 去重后用 `java -version` 只读探测（结果缓存），跳过不存在/探测失败/版本不够的候选，
  在满足要求的候选里优先更高版本；
* 没有任何候选满足 ⇒ `RuntimeError`，列出尝试过的路径+版本+所需版本+`M1_JAVA` 提示；
* 启动失败（横幅超时 / 进程提前退出）时，错误信息带上选中的 java 路径/版本与
  **stderr 尾部**（最后 2000 字符），一眼可见 `UnsupportedClassVersionError` 这类根因。

## 为什么「起不来就报错」而不是 skip

本仓纪律「真跑才算数：mock 不算」。`skip` 会被读成「这条没查」⇒ 宁可**红**，
也不要一个看起来绿的跳过。M1 装不上时，报错信息会直接告诉人该装什么。
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

#: M1 仓根（只读；本夹具只在它下面读/编译，不改它的源码）。
M1_REPO = Path(os.environ.get("M1_REPO", r"G:\Agentwork_mvp\m1-agent-run-control-plane"))
#: Maven 可执行（本机实测：exec:java 起不了 RunApiServer，exec:exec 才起得了 —— 见 M1 回执 §5.3）。
MAVEN_CMD = os.environ.get("MAVEN_CMD", r"G:\develop\apache-maven-3.9.16\bin\mvn.cmd")

#: M1 控制面模块的 pom（Maven 坐标）。
M1_POM = M1_REPO / "java" / "control-plane" / "pom.xml"
#: 编译产物目录（`mvn compile` 产出）。
M1_CLASSES = M1_REPO / "java" / "control-plane" / "target" / "classes"
#: 服务主类。
M1_MAIN_CLASS = "agentrun.controlplane.http.RunApiServer"

#: 主类对应的 class 文件（用来读 class file major 推导所需 Java 版本）。
M1_MAIN_CLASS_FILE = M1_CLASSES / (M1_MAIN_CLASS.replace(".", "/") + ".class")

#: 读不到 class 时的默认所需 Java 版本（M1 的 pom `maven.compiler.release=21`）。
DEFAULT_REQUIRED_JAVA = 21

#: 启动失败诊断里贴出的 stderr 尾部字符数。
STDERR_TAIL_CHARS = 2000

#: 从服务启动横幅里抠出实际端口：`control-plane 已启动: http://127.0.0.1:54321  数据目录=…`
_PORT_RE = re.compile(r"http://127\.0\.0\.1:(\d+)")

#: `java -version` 输出版本号的正则：`openjdk version "21.0.13"` / `java version "1.8.0_401"`。
_JAVA_VERSION_RE = re.compile(r'version\s+"([^"]+)"')

#: `java -version` 探测结果缓存（key = java 路径字符串，value = 特性版本号或 None）。
_JAVA_VERSION_CACHE: dict[str, int | None] = {}

#: 起服务的最长等待（秒）—— JVM 冷启动 + 依赖加载。
START_TIMEOUT_S = 60.0
#: `/healthz` 轮询的最长等待（秒）。
HEALTH_TIMEOUT_S = 30.0


# ══════════════════════ Java 版本探测与选择（TASK-081） ══════════════════════


@dataclass(frozen=True)
class JavaSelection:
    """选中的 java：路径 + 特性版本（8/17/21/25…）+ 所需版本 + 来源。"""

    path: Path
    version: int
    required: int
    source: str


def class_file_major(class_path: Path) -> int | None:
    """读 class 文件头部（8 字节）的 major 版本；读不到/魔数不对返回 None。"""
    try:
        data = Path(class_path).read_bytes()[:8]
    except OSError:
        return None
    if len(data) < 8 or data[:4] != b"\xca\xfe\xba\xbe":
        return None
    return int.from_bytes(data[6:8], "big")


def required_java_version(class_path: Path | None = None) -> int:
    """从 M1 主类 class file major 推导所需 Java 特性版本（major - 44，如 65 → 21）。

    读不到 class 时回落到 pom `release=21`（**不写死 JDK17**）。
    """
    path = M1_MAIN_CLASS_FILE if class_path is None else Path(class_path)
    major = class_file_major(path)
    if major is None or major < 45:
        return DEFAULT_REQUIRED_JAVA
    return max(major - 44, 1)


def parse_java_version(text: str) -> int | None:
    """解析 `java -version` 输出里的特性版本号（`1.8.0_401` → 8；`21.0.13` → 21）。"""
    match = _JAVA_VERSION_RE.search(text or "")
    if not match:
        return None
    nums = re.match(r"(\d+)(?:\.(\d+))?", match.group(1))
    if not nums:
        return None
    first = int(nums.group(1))
    second = nums.group(2)
    # 1.8 / 1.7 这种老式版本号：特性版本是第二段
    if first == 1 and second is not None:
        return int(second)
    return first


def _probe_java_version(path: Path) -> int | None:
    """只读跑 `java -version` 探测特性版本；失败返回 None；结果缓存。"""
    key = str(path)
    if key in _JAVA_VERSION_CACHE:
        return _JAVA_VERSION_CACHE[key]
    version: int | None = None
    try:
        proc = subprocess.run(
            [str(path), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            version = parse_java_version((proc.stderr or "") + "\n" + (proc.stdout or ""))
    except (OSError, subprocess.SubprocessError):
        version = None
    _JAVA_VERSION_CACHE[key] = version
    return version


def _java_exe_name() -> str:
    """当前平台的 java 可执行文件名。"""
    return "java.exe" if os.name == "nt" else "java"


def _sibling_jdk_dirs(parent: Path) -> list[Path]:
    """父目录下邻近 JDK 目录（`jdk-*` / `temurin-*` 等），按名称排序保证确定性。"""
    try:
        entries = sorted(parent.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    prefixes = (
        "jdk",
        "temurin",
        "openjdk",
        "java",
        "zulu",
        "graalvm",
        "corretto",
        "msopenjdk",
        "microsoft-jdk",
    )
    result: list[Path] = []
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        if entry.name.lower().startswith(prefixes):
            result.append(entry)
    return result


def _default_java_paths() -> list[Path]:
    """常见默认安装位置（仅作候选补充，不存在会在选择时被跳过）。"""
    import glob

    exe = _java_exe_name()
    patterns: list[str] = []
    if os.name == "nt":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        patterns = [
            os.path.join(program_files, "Eclipse Adoptium", "*", "bin", exe),
            os.path.join(program_files, "Java", "*", "bin", exe),
            os.path.join(program_files, "Microsoft", "*", "bin", exe),
            os.path.join(program_files, "Zulu", "*", "bin", exe),
        ]
    elif sys.platform == "darwin":
        patterns = [f"/Library/Java/JavaVirtualMachines/*/Contents/Home/bin/{exe}"]
    else:
        patterns = [f"/usr/lib/jvm/*/bin/{exe}", f"/usr/java/*/bin/{exe}"]
    result: list[Path] = []
    for pattern in patterns:
        try:
            result.extend(Path(p) for p in sorted(glob.glob(pattern)))
        except OSError:
            continue
    return result


def _candidate_java_paths() -> list[Path]:
    """候选 java 路径（去重 + 确定性顺序）。

    顺序：`JAVA_HOME/bin/java` → `JAVA_HOME` 父目录邻近 JDK → `shutil.which("java")`
    → 常见默认位置。最终选择会再按版本从高到低挑满足要求的（同版本保持本顺序）。
    """
    candidates: list[Path] = []
    exe = _java_exe_name()
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        home = Path(java_home)
        candidates.append(home / "bin" / exe)
        for sibling in _sibling_jdk_dirs(home.parent):
            candidates.append(sibling / "bin" / exe)
    which_java = shutil.which("java")
    if which_java:
        candidates.append(Path(which_java))
    candidates.extend(_default_java_paths())

    deduped: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(str(candidate)))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
    return deduped


def select_java(
    required: int | None = None,
    *,
    candidates: list[Path] | None = None,
    probe=None,
) -> JavaSelection:
    """选出满足 M1 所需版本的 java。

    规则（TASK-081 契约）：

    * `M1_JAVA` 最高优先级；它指向不可用/版本不够 ⇒ 直接 `RuntimeError`，**不静默回落**；
    * 否则从候选中探测版本：不存在/探测失败跳过；满足要求的里**优先更高版本**（同版本保序）；
    * 没有满足要求的候选 ⇒ `RuntimeError`，列出尝试过的路径+版本+所需版本+`M1_JAVA` 提示。
    """
    req = required_java_version() if required is None else required
    probe_fn = probe or _probe_java_version

    override = os.environ.get("M1_JAVA", "").strip()
    if override:
        override_path = Path(override)
        if not override_path.is_absolute():
            raise RuntimeError(
                f"M1_JAVA 必须是 java/java.exe 的绝对路径，当前为：{override!r}。"
                f"（M1 需要 Java {req}+）"
            )
        version = probe_fn(override_path)
        if version is None:
            raise RuntimeError(
                f"M1_JAVA 指向的 Java 不可用或无法探测版本：{override_path}"
                f"（M1 需要 Java {req}+）。不会自动回落到其它候选；"
                "请修正 M1_JAVA 或删除它。"
            )
        if version < req:
            raise RuntimeError(
                f"M1_JAVA 指向的 Java 版本过低：{override_path} 是 Java {version}，"
                f"M1 需要 Java {req}+（由 RunApiServer.class major 推导）。"
                "不会自动回落到其它候选；请修正 M1_JAVA。"
            )
        return JavaSelection(override_path, version, req, "M1_JAVA")

    candidate_list = list(candidates) if candidates is not None else _candidate_java_paths()
    tried: list[str] = []
    eligible: list[JavaSelection] = []
    for candidate in candidate_list:
        if not candidate.is_file():
            tried.append(f"{candidate}（不存在）")
            continue
        version = probe_fn(candidate)
        if version is None:
            tried.append(f"{candidate}（探测版本失败）")
            continue
        tried.append(f"{candidate}（Java {version}）")
        if version >= req:
            eligible.append(JavaSelection(candidate, version, req, "candidate"))

    if not eligible:
        detail = "\n".join(f"  - {item}" for item in tried) if tried else "  （没有任何候选）"
        raise RuntimeError(
            f"找不到满足 M1 要求的 Java（需要 Java {req}+；"
            "由 RunApiServer.class major 推导，默认 pom release=21）。\n"
            f"已尝试的候选：\n{detail}\n"
            "请安装 Java {req}+，或设置环境变量 M1_JAVA 指向满足版本要求的 java/java.exe 绝对路径。"
        )

    # 满足要求的里优先更高版本；sorted 是稳定排序 ⇒ 同版本保持候选的确定性顺序。
    eligible = sorted(eligible, key=lambda item: item.version, reverse=True)
    return eligible[0]


def _java_home_of(java_path: Path) -> Path | None:
    """从 `<home>/bin/java(.exe)` 反推 JDK home；形状不符返回 None。"""
    if java_path.parent.name.lower() == "bin":
        return java_path.parent.parent
    return None


def _maven_env() -> dict[str, str] | None:
    """给 Maven 子进程准备环境：让它用选中的 JDK（JAVA_HOME + PATH 前插 bin）。

    选择失败时返回 None（沿用现有环境），让 start_m1 的显式报错来兜底。
    """
    try:
        selection = select_java()
    except RuntimeError:
        return None
    home = _java_home_of(selection.path)
    if home is None:
        return None
    env = dict(os.environ)
    env["JAVA_HOME"] = str(home)
    env["PATH"] = str(home / "bin") + os.pathsep + env.get("PATH", "")
    return env


def _run_maven(args: list[str], *, cwd: Path | None = None) -> None:
    """跑一条 Maven 命令（失败就把输出打出来，别让报错消失在日志里）。"""
    if not Path(MAVEN_CMD).exists():
        raise RuntimeError(
            f"找不到 Maven：{MAVEN_CMD}\n"
            "请设置环境变量 MAVEN_CMD 指向 mvn.cmd（M1 的 pom 需要它算 classpath）。"
        )
    proc = subprocess.run(
        [MAVEN_CMD, *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_maven_env(),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Maven 命令失败（exit {proc.returncode}）：mvn {' '.join(args)}\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
        )


def _dependency_classpath(cache_dir: Path) -> str:
    """M1 运行时的依赖 jar 列表（分号分隔，Windows 格式）。

    用 `mvn dependency:build-classpath` 算 —— classpath 由 Maven 自己解析，
    **不手抄 jar 路径**（手抄会随依赖升级悄悄失效）。
    """
    out_file = cache_dir / "m1-deps-classpath.txt"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    _run_maven(
        [
            "-q",
            "-f",
            str(M1_POM),
            "dependency:build-classpath",
            f"-Dmdep.outputFile={out_file}",
            "-Dmdep.includeScope=runtime",
        ]
    )
    text = out_file.read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError(f"Maven 算出来的 classpath 是空的：{out_file}")
    return text


def _ensure_compiled() -> None:
    """确保 M1 已编译（`target/classes` 里有主类）。"""
    if (M1_CLASSES / "agentrun" / "controlplane" / "http" / "RunApiServer.class").exists():
        return
    _run_maven(["-q", "-f", str(M1_POM), "-DskipTests", "compile"])


def _build_classpath(cache_dir: Path) -> str:
    """完整的运行时 classpath：`target/classes` + 依赖 jar。"""
    _ensure_compiled()
    override = os.environ.get("M1_CP", "").strip()
    deps = override if override else _dependency_classpath(cache_dir)
    return f"{M1_CLASSES};{deps}"


def _wait_healthz(base_url: str, *, timeout_s: float) -> bool:
    """轮询 `/healthz`，超时返回 False。"""
    import urllib.error
    import urllib.request

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/healthz", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.3)
    return False


class M1Process:
    """一个跑着的 M1 实例（真 HTTP）。"""

    def __init__(self, proc: subprocess.Popen, base_url: str, port: int) -> None:
        self.proc = proc
        self.base_url = base_url
        self.port = port

    def stop(self) -> None:
        """杀进程（**必须**调用；不留后台 JVM）。"""
        if self.proc.poll() is not None:
            return
        self.proc.kill()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover - 极端情况
            pass


def _free_port() -> int:
    """占一个空闲端口（借 OS 的分配，避免和本机已占用端口打架）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stderr_tail(stderr_path: Path, *, limit: int = STDERR_TAIL_CHARS) -> str:
    """读 stderr 文件尾部（最后 limit 个字符）；读不到时返回一句说明。"""
    try:
        text = Path(stderr_path).read_text(encoding="utf-8", errors="replace").rstrip()
    except OSError as exc:
        return f"（读取 stderr 失败：{exc}）"
    if len(text) <= limit:
        return text
    return text[-limit:]


def _java_label(selection: JavaSelection) -> str:
    """选中的 java 路径/版本/所需版本的展示文本。"""
    return (
        f"{selection.path}（Java {selection.version}，"
        f"要求 {selection.required}+，来源 {selection.source}）"
    )


def _start_failure_message(
    reason: str,
    *,
    stderr_path: Path,
    stderr_tail: str,
    selection: JavaSelection,
    exit_code: int | None = None,
) -> str:
    """拼装 M1 启动失败诊断：原因 + 选中的 java + stderr 尾部。

    临时目录后来被 pytest 清理也不怕 —— stderr 尾部已直接贴进异常消息。
    """
    lines = [
        reason,
        f"选中的 java：{_java_label(selection)}",
    ]
    if exit_code is not None:
        lines.append(f"JVM 退出码：{exit_code}")
    lines.append(f"stderr 文件：{stderr_path}")
    lines.append("--- stderr 尾部 ---")
    lines.append(stderr_tail if stderr_tail else "（stderr 为空）")
    lines.append(
        "请确认：① M1 仓在 M1_REPO 指定处；② 选中的 JDK 能满足 M1 字节码版本"
        "（可用 M1_JAVA 覆盖）；③ M1 仓的 java/control-plane 能编译。"
    )
    return "\n".join(lines)


def start_m1(data_dir: Path, cache_dir: Path) -> M1Process:
    """起一个真 M1（`subprocess` 拉 JVM），返回可用的实例。

    端口用 `--port=0`（OS 分配）⇒ **不碰** 18080/18085 这些可能被占的固定端口。
    JVM 用 `select_java()` 选出的 java 路径启动（不写死 `"java"`）。
    """
    selection = select_java()
    classpath = _build_classpath(cache_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    # 端口先占一个再释放：--port=0 也行，但 0 在 Windows 上有时被某些 JVM 特殊对待，
    # 这里直接用自己探到的空闲端口，行为更可控。
    port = _free_port()
    cache_dir.mkdir(parents=True, exist_ok=True)
    stderr_file = (cache_dir / "m1-stderr.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(selection.path),
            "-cp",
            classpath,
            M1_MAIN_CLASS,
            f"--port={port}",
            f"--data-dir={data_dir}",
        ],
        stdout=subprocess.PIPE,
        stderr=stderr_file,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    base_url = f"http://127.0.0.1:{port}"

    # 从 stdout 读启动横幅确认真的起来了（而不是「进程还在但服务没起」）
    deadline = time.monotonic() + START_TIMEOUT_S
    banner_ok = False
    assert proc.stdout is not None
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            continue
        match = _PORT_RE.search(line)
        if match:
            banner_ok = True
            port = int(match.group(1))
            base_url = f"http://127.0.0.1:{port}"
            break
    if not banner_ok:
        exited_early = proc.poll() is not None
        exit_code = proc.poll() if exited_early else None
        if not exited_early:
            proc.kill()
        proc.wait(timeout=15)
        if exit_code is None:
            exit_code = proc.returncode
        stderr_file.close()
        tail = _stderr_tail(Path(stderr_file.name))
        if exited_early:
            reason = f"M1 进程提前退出（exit {exit_code}），启动横幅没出现。"
        else:
            reason = f"M1 没能在 {START_TIMEOUT_S} 秒内起来（横幅没出现）。"
        raise RuntimeError(
            _start_failure_message(
                reason,
                stderr_path=Path(stderr_file.name),
                stderr_tail=tail,
                selection=selection,
                exit_code=exit_code,
            )
        )

    if not _wait_healthz(base_url, timeout_s=HEALTH_TIMEOUT_S):
        proc.kill()
        proc.wait(timeout=15)
        stderr_file.close()
        tail = _stderr_tail(Path(stderr_file.name))
        raise RuntimeError(
            _start_failure_message(
                f"M1 起了但 /healthz 不通（{base_url}）—— 见下方 stderr 尾部。",
                stderr_path=Path(stderr_file.name),
                stderr_tail=tail,
                selection=selection,
            )
        )
    return M1Process(proc, base_url, port)


@pytest.fixture(scope="module")
def m1(tmp_path_factory) -> M1Process:
    """模块级夹具：起一个真 M1，用完**必杀**。

    数据目录用 `tmp_path_factory`（每个模块一份）⇒ run 之间不串。
    """
    cache_dir = tmp_path_factory.mktemp("m1-build")
    data_dir = tmp_path_factory.mktemp("m1-data")
    instance = start_m1(data_dir, cache_dir)
    try:
        yield instance
    finally:
        instance.stop()


@pytest.fixture(scope="module")
def base_url(m1: M1Process) -> str:
    """真 M1 的 base url（`http://127.0.0.1:<随机端口>`）。"""
    return m1.base_url


@pytest.fixture(scope="module")
def java_client(base_url: str):
    """真 HTTP 模式的 `M1Client`（`stub=False`）。"""
    from v2.bridge.client import M1Client

    return M1Client(base_url, stub=False, timeout_s=30.0)


def pytest_report_header(config) -> str:  # pragma: no cover - 只为可读
    """在测试报告头部写明「这轮是真 M1」，避免有人误以为是 mock。"""
    return f"M1 仓: {M1_REPO} | Maven: {MAVEN_CMD} | python: {sys.executable}"
