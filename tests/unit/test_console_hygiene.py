"""TASK-086：Console 收尾卫生（logging / 断连噪音）。

覆盖：
A. `scripts/console.py`：
   1. 模块级真的 import 了标准库 `logging`（AST 断言，不是查文本）；
   2. `main()` 默认模式下「审批 worker 创建失败」分支执行时不 NameError，
      记录 warning，且不阻止控制台启动（返回码 0）。
       （若删掉 `import logging`，该分支会抛 NameError ⇒ 本测试变红。）
B. `v2/console/server.py` 的 `ConsoleHTTPServer.handle_error`：
   3. 客户端断连类异常（ConnectionResetError / BrokenPipeError / ConnectionAbortedError）
      静默：stderr 为空；
   4. 其它异常（RuntimeError）仍委托 `super().handle_error` 原样输出（不吞业务异常）。

不真起服务器（只绑回环 port 0 造对象后立刻关）/ 不联网 / 不改旧测试断言。
"""
from __future__ import annotations

import ast
import importlib.util
import logging
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402


# ---------------------------------------------------------------- A. scripts/console.py

def _load_cli():
    """按文件路径加载 `scripts/console.py`（它不在包内，不能直接 import scripts.console）。"""
    spec = importlib.util.spec_from_file_location("console_cli_task086", REPO_ROOT / "scripts" / "console.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_console_cli_imports_logging_ast() -> None:
    """AST 层面：模块顶层存在 `import logging`（删掉这行 ⇒ 红）。"""
    src = (REPO_ROOT / "scripts" / "console.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
    assert "logging" in imported, "scripts/console.py 顶层缺少 import logging"
    cli = _load_cli()
    assert getattr(cli, "logging", None) is logging


class _FakeHttpd:
    """假 httpd：serve_forever 立刻 KeyboardInterrupt ⇒ main() 正常退出返回 0。"""

    def __init__(self) -> None:
        self.server_address = ("127.0.0.1", 18999)
        self.closed = False

    def serve_forever(self) -> None:
        raise KeyboardInterrupt

    def server_close(self) -> None:
        self.closed = True


def test_cli_main_worker_failure_logs_warning_and_starts(tmp_path, monkeypatch, capsys, caplog) -> None:
    """默认模式下审批 worker 创建失败：不 NameError、记录 warning、控制台照常启动返回 0。"""
    cli = _load_cli()
    assert getattr(cli, "logging", None) is logging, "scripts/console.py 缺少 import logging ⇒ worker 失败分支会 NameError"

    rec: dict[str, Any] = {"make_server": [], "app": [], "atexit": [], "watcher": 0}
    data = tmp_path / "var"
    monkeypatch.setattr(console, "DEFAULT_DATA_DIR", data)

    class _FakeApp:
        def __init__(self, **kwargs: Any) -> None:
            rec["app"].append(kwargs)
            self.data_dir = data
            self.chain_log = data / "chain.jsonl"

    def _fake_make_server(app, **kwargs):
        rec["make_server"].append(kwargs)
        return _FakeHttpd()

    def _boom(*_a, **_k):
        raise RuntimeError("worker boom (test)")

    from v2.console import orca_watch, worker

    monkeypatch.setattr(console, "ConsoleApp", _FakeApp)
    monkeypatch.setattr(console, "make_server", _fake_make_server)
    monkeypatch.setattr(worker, "make_approval_worker", _boom)
    monkeypatch.setattr(orca_watch, "start_watcher", lambda **k: rec.__setitem__("watcher", rec["watcher"] + 1))
    monkeypatch.setattr(cli.atexit, "register", lambda fn, *a, **k: rec["atexit"].append(fn))
    monkeypatch.delenv("BANDI_ORCA_WATCH", raising=False)

    caplog.set_level(logging.WARNING, logger="v2.console")
    try:
        rc = cli.main(["--port", "18999", "--no-open"])
    finally:
        for release in rec["atexit"]:
            release()

    out = capsys.readouterr().out
    assert rc == 0, out
    # worker 创建失败 ⇒ 记录一条 warning（logger "v2.console"），且消息里带上了异常原因
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("建审批 worker 失败" in w and "worker boom" in w for w in warnings), warnings
    # 不因 worker 失败阻止控制台启动：app 以 approval_worker=None 构造，服务照常 make
    assert rec["make_server"] == [{"host": "127.0.0.1", "port": 18999, "portal_only": False}]
    assert rec["app"][0].get("approval_worker") is None
    assert "本地控制台已启动" in out


# ---------------------------------------------------------------- B. ConsoleHTTPServer.handle_error

@pytest.fixture()
def server():
    """只绑回环随机端口造一个 ConsoleHTTPServer（不 serve_forever），用完 close。"""
    httpd = console.ConsoleHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler, object())
    try:
        yield httpd
    finally:
        httpd.server_close()


def _call_handle_error_under(server: console.ConsoleHTTPServer, exc: BaseException) -> None:
    """模拟 socketserver 在异常上下文里调用 handle_error（此时 sys.exc_info() 为 exc）。"""
    try:
        raise exc
    except BaseException:  # noqa: BLE001 - 模拟 socketserver.process_request_thread 的 except
        server.handle_error(None, ("127.0.0.1", 0))


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionResetError(10054, "远程主机强迫关闭了一个现有的连接。"),
        BrokenPipeError(10053, "软件导致连接中止。"),
        ConnectionAbortedError(10053, "软件导致连接中止。"),
    ],
    ids=["ConnectionResetError", "BrokenPipeError", "ConnectionAbortedError"],
)
def test_handle_error_silences_client_disconnect(server, exc, capsys) -> None:
    _call_handle_error_under(server, exc)
    captured = capsys.readouterr()
    assert captured.err == "", f"客户端断连不应打印堆栈：{captured.err!r}"


def test_handle_error_delegates_other_exceptions_to_super(server, monkeypatch) -> None:
    """非连接类异常仍委托 super().handle_error（记录调用参数）。"""
    calls: list[tuple[Any, Any]] = []
    monkeypatch.setattr(
        ThreadingHTTPServer, "handle_error",
        lambda self, request, client_address: calls.append((request, client_address)),
    )
    _call_handle_error_under(server, RuntimeError("business error"))
    assert calls == [(None, ("127.0.0.1", 0))]


def test_handle_error_other_exception_still_prints_traceback(server, capsys) -> None:
    """不 monkeypatch：RuntimeError 仍走基类默认输出 ⇒ stderr 有 traceback 与异常类型。"""
    _call_handle_error_under(server, RuntimeError("business error"))
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert "RuntimeError: business error" in err
