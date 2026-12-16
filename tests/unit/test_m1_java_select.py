"""TASK-081：M1 集成夹具的 Java 版本自动选择与启动诊断。

测 `tests/integration/conftest.py` 里的纯辅助函数（不真起 JVM、不依赖特定机器路径）：
class major → 所需 Java 版本、`java -version` 解析、候选选择（`M1_JAVA` 优先 /
跳过过低版本 / 优先更高版本 / 无满足版本报错 / `M1_JAVA` 无效不回落）、
启动失败诊断里带 stderr 尾部与选中的 java 路径/版本。
"""

from __future__ import annotations

import importlib.util
import io
import os
import struct
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFTEST = REPO_ROOT / "tests" / "integration" / "conftest.py"


def _load_conftest():
    """按文件路径加载 integration 的 conftest（集成目录不是包）。"""
    name = "_t081_integration_conftest"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, CONFTEST)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cf = _load_conftest()


def _write_class(path: Path, major: int) -> Path:
    """写一个只有 8 字节头部的假 class 文件（魔数 + minor + major）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xca\xfe\xba\xbe" + struct.pack(">HH", 0, major))
    return path


def _touch_java(path: Path) -> Path:
    """造一个占位的假 java 可执行文件路径（探针被 mock，不会真执行）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fake", encoding="utf-8")
    return path


# ══════════════════════ class major → 所需版本 ══════════════════════


@pytest.mark.parametrize(
    ("major", "expected"),
    [(52, 8), (61, 17), (65, 21), (69, 25)],
)
def test_class_major_to_required_version(tmp_path: Path, major: int, expected: int) -> None:
    """class major 65 → 21（major - 44）；61 → 17；52 → 8。"""
    class_file = _write_class(tmp_path / "Fake.class", major)
    assert cf.class_file_major(class_file) == major
    assert cf.required_java_version(class_file) == expected


def test_missing_class_falls_back_to_21(tmp_path: Path) -> None:
    """读不到 class（或魔数不对）⇒ 默认要求 21（pom release=21），不是 JDK17。"""
    assert cf.required_java_version(tmp_path / "nope.class") == 21
    bad = tmp_path / "Bad.class"
    bad.write_bytes(b"not-a-class-file")
    assert cf.required_java_version(bad) == 21


# ══════════════════════ java -version 解析 ══════════════════════


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('openjdk version "1.8.0_401"', 8),
        ('java version "1.8.0_202"', 8),
        ('openjdk version "17.0.20.1" 2026-08-18', 17),
        ('java version "21.0.11" 2026-04-21 LTS', 21),
        ('openjdk version "25.0.4.1" 2026-08-18 LTS', 25),
        ("garbage without version", None),
        ("", None),
    ],
)
def test_parse_java_version(text: str, expected) -> None:
    """解析 `java -version` 输出：`1.8` 兼容，17/21/25 取主版本。"""
    assert cf.parse_java_version(text) == expected


def test_probe_java_version_real_fake_script(tmp_path: Path, monkeypatch) -> None:
    """`_probe_java_version` 真跑一个假 java（脚本回显版本号），并验证缓存。"""
    fake = tmp_path / ("fake-java.cmd" if os.name == "nt" else "fake-java.sh")
    if os.name == "nt":
        fake.write_text('@echo off\r\necho openjdk version "21.0.13" 1>&2\r\n', encoding="utf-8")
    else:
        fake.write_text('#!/bin/sh\necho \'openjdk version "21.0.13"\' >&2\n', encoding="utf-8")
        fake.chmod(0o755)

    calls = {"n": 0}
    real_run = cf.subprocess.run

    def counting_run(*args, **kwargs):
        calls["n"] += 1
        return real_run(*args, **kwargs)

    # 清掉本路径的缓存，避免受前序用例影响
    cf._JAVA_VERSION_CACHE.pop(str(fake), None)
    monkeypatch.setattr(cf.subprocess, "run", counting_run)
    assert cf._probe_java_version(fake) == 21
    assert cf._probe_java_version(fake) == 21
    assert calls["n"] == 1, "第二次应命中缓存，不再起子进程"


def test_probe_java_version_missing_file_returns_none(tmp_path: Path) -> None:
    """不存在的路径 ⇒ 探测返回 None（不抛）。"""
    assert cf._probe_java_version(tmp_path / "no-such-java.exe") is None


# ══════════════════════ 候选选择 ══════════════════════


def _fake_probe(versions: dict[str, int]):
    def probe(path: Path):
        return versions.get(str(path))
    return probe


def test_select_prefers_higher_version_and_skips_low(tmp_path: Path, monkeypatch) -> None:
    """跳过过低的候选（17），从满足的里选更高的（25 > 21）。"""
    monkeypatch.delenv("M1_JAVA", raising=False)
    j17 = _touch_java(tmp_path / "jdk17" / "bin" / "java.exe")
    j21 = _touch_java(tmp_path / "jdk21" / "bin" / "java.exe")
    j25 = _touch_java(tmp_path / "jdk25" / "bin" / "java.exe")
    versions = {str(j17): 17, str(j21): 21, str(j25): 25}
    sel = cf.select_java(required=21, candidates=[j17, j21, j25], probe=_fake_probe(versions))
    assert sel.path == j25
    assert sel.version == 25
    assert sel.required == 21
    assert sel.source == "candidate"


def test_select_same_version_keeps_candidate_order(tmp_path: Path, monkeypatch) -> None:
    """同版本时保持候选的确定性顺序（先出现的胜）。"""
    monkeypatch.delenv("M1_JAVA", raising=False)
    a = _touch_java(tmp_path / "a" / "bin" / "java.exe")
    b = _touch_java(tmp_path / "b" / "bin" / "java.exe")
    sel = cf.select_java(required=21, candidates=[a, b], probe=_fake_probe({str(a): 21, str(b): 21}))
    assert sel.path == a


def test_select_skips_missing_and_unprobeable(tmp_path: Path, monkeypatch) -> None:
    """不存在 / 探测失败的候选被跳过，不报错。"""
    monkeypatch.delenv("M1_JAVA", raising=False)
    missing = tmp_path / "missing" / "bin" / "java.exe"
    broken = _touch_java(tmp_path / "broken" / "bin" / "java.exe")
    good = _touch_java(tmp_path / "good" / "bin" / "java.exe")
    sel = cf.select_java(required=21, candidates=[missing, broken, good], probe=_fake_probe({str(good): 21}))
    assert sel.path == good


def test_select_none_eligible_raises_with_details(tmp_path: Path, monkeypatch) -> None:
    """没有满足版本 ⇒ RuntimeError，含尝试路径+版本、所需版本、M1_JAVA 提示。"""
    monkeypatch.delenv("M1_JAVA", raising=False)
    j17 = _touch_java(tmp_path / "jdk17" / "bin" / "java.exe")
    with pytest.raises(RuntimeError) as excinfo:
        cf.select_java(required=21, candidates=[j17], probe=_fake_probe({str(j17): 17}))
    msg = str(excinfo.value)
    assert str(j17) in msg
    assert "Java 17" in msg
    assert "21+" in msg
    assert "M1_JAVA" in msg


def test_m1_java_override_has_highest_priority(tmp_path: Path, monkeypatch) -> None:
    """M1_JAVA 指定后直接用（即使别处有更高版本也不看）。"""
    override = _touch_java(tmp_path / "override" / "bin" / "java.exe")
    monkeypatch.setenv("M1_JAVA", str(override))
    sel = cf.select_java(required=21, candidates=[], probe=_fake_probe({str(override): 21}))
    assert sel.path == override
    assert sel.version == 21
    assert sel.source == "M1_JAVA"


def test_m1_java_too_low_does_not_fall_back(tmp_path: Path, monkeypatch) -> None:
    """M1_JAVA 指向版本不够 ⇒ 直接报错，不静默换别的候选。"""
    override = _touch_java(tmp_path / "override" / "bin" / "java.exe")
    good = _touch_java(tmp_path / "good" / "bin" / "java.exe")
    monkeypatch.setenv("M1_JAVA", str(override))
    with pytest.raises(RuntimeError) as excinfo:
        cf.select_java(
            required=21,
            candidates=[good],
            probe=_fake_probe({str(override): 17, str(good): 21}),
        )
    msg = str(excinfo.value)
    assert "M1_JAVA" in msg
    assert str(override) in msg
    assert "Java 17" in msg


def test_m1_java_invalid_does_not_fall_back(tmp_path: Path, monkeypatch) -> None:
    """M1_JAVA 指向不可用路径 ⇒ 明确报错，不静默回落。"""
    override = tmp_path / "nope" / "bin" / "java.exe"
    good = _touch_java(tmp_path / "good" / "bin" / "java.exe")
    monkeypatch.setenv("M1_JAVA", str(override))
    with pytest.raises(RuntimeError) as excinfo:
        cf.select_java(required=21, candidates=[good], probe=_fake_probe({str(good): 21}))
    msg = str(excinfo.value)
    assert "M1_JAVA" in msg
    assert str(override) in msg


def test_m1_java_relative_path_rejected(tmp_path: Path, monkeypatch) -> None:
    """M1_JAVA 给相对路径 ⇒ 报错（契约要求绝对路径）。"""
    monkeypatch.setenv("M1_JAVA", "java.exe")
    with pytest.raises(RuntimeError) as excinfo:
        cf.select_java(required=21, candidates=[], probe=_fake_probe({}))
    assert "绝对路径" in str(excinfo.value)


def test_candidate_paths_include_java_home_which_and_siblings(tmp_path: Path, monkeypatch) -> None:
    """候选包含 JAVA_HOME/bin/java、邻近 jdk-*/temurin-* JDK、which("java")，且去重保序。"""
    home = tmp_path / "jdk-17"
    (home / "bin").mkdir(parents=True)
    _touch_java(home / "bin" / "java.exe")
    sibling21 = tmp_path / "temurin-21"
    (sibling21 / "bin").mkdir(parents=True)
    _touch_java(sibling21 / "bin" / "java.exe")
    which_java = tmp_path / "which" / "java.exe"
    _touch_java(which_java)

    monkeypatch.setenv("JAVA_HOME", str(home))
    monkeypatch.setattr(cf.shutil, "which", lambda name: str(which_java))
    candidates = [str(p) for p in cf._candidate_java_paths()]

    exe = "java.exe" if os.name == "nt" else "java"
    assert str(home / "bin" / exe) in candidates
    assert str(sibling21 / "bin" / exe) in candidates
    assert str(which_java) in candidates
    # 去重（大小写不敏感，Windows）
    lowered = [os.path.normcase(c) for c in candidates]
    assert len(lowered) == len(set(lowered))
    # JAVA_HOME 在最前
    assert candidates[0] == str(home / "bin" / exe)


# ══════════════════════ 启动诊断（stderr 尾部） ══════════════════════


def test_stderr_tail_reads_last_2000_chars(tmp_path: Path) -> None:
    """`_stderr_tail` 读尾部指定字符数；短文件原样返回。"""
    short = tmp_path / "short.log"
    short.write_text("UnsupportedClassVersionError: class file version 65.0", encoding="utf-8")
    assert "UnsupportedClassVersionError" in cf._stderr_tail(short)

    long = tmp_path / "long.log"
    long.write_text("A" * 5000 + "TAIL_MARKER", encoding="utf-8")
    tail = cf._stderr_tail(long, limit=2000)
    assert len(tail) == 2000
    assert tail.endswith("TAIL_MARKER")


def test_stderr_tail_missing_file_is_readable_message(tmp_path: Path) -> None:
    """stderr 文件读不到时返回可读说明，不抛异常。"""
    text = cf._stderr_tail(tmp_path / "missing.log")
    assert "读取 stderr 失败" in text


def test_start_failure_message_contains_java_path_and_stderr_tail() -> None:
    """启动失败诊断文本含选中的 java 路径/版本、所需版本、stderr 尾部。"""
    selection = cf.JavaSelection(Path(r"X:\jdk21\bin\java.exe"), 21, 21, "candidate")
    msg = cf._start_failure_message(
        "M1 进程提前退出（exit 1），启动横幅没出现。",
        stderr_path=Path(r"X:\tmp\m1-stderr.log"),
        stderr_tail="java.lang.UnsupportedClassVersionError: class file version 65.0",
        selection=selection,
        exit_code=1,
    )
    assert str(selection.path) in msg
    assert "Java 21" in msg
    assert "UnsupportedClassVersionError" in msg
    assert "exit 1" in msg


def test_start_m1_early_exit_includes_stderr_tail(tmp_path: Path, monkeypatch) -> None:
    """Popen 立即退出并写 stderr ⇒ start_m1 抛 RuntimeError，消息带 stderr 尾部与 java 路径。"""
    selection = cf.JavaSelection(tmp_path / "jdk21" / "bin" / "java.exe", 21, 21, "candidate")
    monkeypatch.setattr(cf, "select_java", lambda *a, **k: selection)
    monkeypatch.setattr(cf, "_build_classpath", lambda cache_dir: "fake-classpath")

    class FakeStdout(io.StringIO):
        pass

    class FakeProc:
        def __init__(self, args, **kwargs):
            self.args = args
            self.returncode = 1
            self.stdout = FakeStdout("")
            # 把真正的 JVM 退出原因写进传给 Popen 的 stderr 文件
            stderr_handle = kwargs.get("stderr")
            if stderr_handle is not None:
                stderr_handle.write(
                    "Error: LinkageError occurred\n"
                    "java.lang.UnsupportedClassVersionError: RunApiServer has been compiled "
                    "by a more recent version of the Java Runtime (class file version 65.0), "
                    "this version of the Java Runtime only recognizes class file versions up to 61.0\n"
                )
                stderr_handle.flush()

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            pass

    monkeypatch.setattr(cf.subprocess, "Popen", FakeProc)
    cache_dir = tmp_path / "cache"
    data_dir = tmp_path / "data"
    with pytest.raises(RuntimeError) as excinfo:
        cf.start_m1(data_dir, cache_dir)
    msg = str(excinfo.value)
    assert "UnsupportedClassVersionError" in msg
    assert "class file version 65.0" in msg
    assert str(selection.path) in msg
    assert "Java 21" in msg


def test_start_m1_uses_selected_java_path(tmp_path: Path, monkeypatch) -> None:
    """start_m1 启动 JVM 用选中的 java 路径（argv[0] 不再是写死的 "java"）。"""
    selection = cf.JavaSelection(tmp_path / "jdk25" / "bin" / "java.exe", 25, 21, "candidate")
    monkeypatch.setattr(cf, "select_java", lambda *a, **k: selection)
    monkeypatch.setattr(cf, "_build_classpath", lambda cache_dir: "fake-classpath")
    captured = {}

    class FakeProc:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            raise RuntimeError("stop-here")  # 只为拿到 argv，不真起进程

    monkeypatch.setattr(cf.subprocess, "Popen", FakeProc)
    with pytest.raises(RuntimeError):
        cf.start_m1(tmp_path / "data", tmp_path / "cache")
    assert captured["args"][0] == str(selection.path)
