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

## 为什么「起不来就报错」而不是 skip

本仓纪律「真跑才算数：mock 不算」。`skip` 会被读成「这条没查」⇒ 宁可**红**，
也不要一个看起来绿的跳过。M1 装不上时，报错信息会直接告诉人该装什么。
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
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

#: 从服务启动横幅里抠出实际端口：`control-plane 已启动: http://127.0.0.1:54321  数据目录=…`
_PORT_RE = re.compile(r"http://127\.0\.0\.1:(\d+)")

#: 起服务的最长等待（秒）—— JVM 冷启动 + 依赖加载。
START_TIMEOUT_S = 60.0
#: `/healthz` 轮询的最长等待（秒）。
HEALTH_TIMEOUT_S = 30.0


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


def start_m1(data_dir: Path, cache_dir: Path) -> M1Process:
    """起一个真 M1（`subprocess` 拉 JVM），返回可用的实例。

    端口用 `--port=0`（OS 分配）⇒ **不碰** 18080/18085 这些可能被占的固定端口。
    """
    classpath = _build_classpath(cache_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    # 端口先占一个再释放：--port=0 也行，但 0 在 Windows 上有时被某些 JVM 特殊对待，
    # 这里直接用自己探到的空闲端口，行为更可控。
    port = _free_port()
    stderr_file = (cache_dir / "m1-stderr.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            "java",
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
        proc.kill()
        proc.wait(timeout=15)
        stderr_file.close()
        raise RuntimeError(
            f"M1 没能在 {START_TIMEOUT_S} 秒内起来（横幅没出现）。"
            f"stderr 见 {stderr_file.name}。\n"
            "请确认：① M1 仓在 M1_REPO 指定处；② JDK 已装（java -version）；"
            "③ M1 仓的 java/control-plane 能编译。"
        )

    if not _wait_healthz(base_url, timeout_s=HEALTH_TIMEOUT_S):
        proc.kill()
        proc.wait(timeout=15)
        stderr_file.close()
        raise RuntimeError(f"M1 起了但 /healthz 不通（{base_url}）—— 见 stderr 日志。")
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
