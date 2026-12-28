"""班底 FDE 测试加速与隔离公共夹具（Wave 0 · v3.6.1）。

严格约束：
1. 仅在测试进程内将 ``socketserver.BaseServer.serve_forever`` 缺省 ``poll_interval``
   由 stdlib 0.5s 调整为 0.01s，消除 70+ 处本地测试 HTTP 服务器的 shutdown 空等，零修改生产代码；
2. 仅对一次性 ``tmp_path`` 非持久性单测设置 ``BANDI_TEST_NO_FSYNC=1``，显式豁免持久性/恢复/锁/事件链
   核心契约测试（始终执行真实 ``os.fsync``），且生产代码端强制校验 ``PYTEST_CURRENT_TEST`` 存在。
"""

from __future__ import annotations

import os
import socketserver
from typing import Any, Iterator

import pytest

_DURABILITY_EXEMPT_TEST_FILES: frozenset[str] = frozenset(
    {
        "test_portal_audit_recovery.py",
        "test_fde_events.py",
        "test_fde_v34_ha_dr_mcp2026_edge.py",
        "test_fde_v35_migrate_restore_mcp_a2a_trail.py",
        "test_v361_wave0_hotfix_51ha_and_redos.py",
    }
)


@pytest.fixture(scope="session", autouse=True)
def _fast_test_server_poll_interval() -> Iterator[None]:
    """将测试进程内所有 socketserver 的默认 poll_interval 由 0.5s 收紧至 0.01s。"""
    orig_serve_forever = socketserver.BaseServer.serve_forever

    def _fast_serve_forever(self: Any, poll_interval: float = 0.01) -> None:
        orig_serve_forever(self, poll_interval=poll_interval)

    socketserver.BaseServer.serve_forever = _fast_serve_forever  # type: ignore[method-assign]
    try:
        yield
    finally:
        socketserver.BaseServer.serve_forever = orig_serve_forever  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def _ephemeral_tmp_path_fsync_guard(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非持久性单测在一次性 tmp_path 内跳过重复 fsync；持久性专项测试或显式强制时保留真 fsync。"""
    if os.environ.get("BANDI_FORCE_TEST_FSYNC") == "1":
        monkeypatch.delenv("BANDI_TEST_NO_FSYNC", raising=False)
        return
    test_file = request.path.name if getattr(request, "path", None) is not None else ""
    if test_file in _DURABILITY_EXEMPT_TEST_FILES:
        monkeypatch.delenv("BANDI_TEST_NO_FSYNC", raising=False)
    else:
        monkeypatch.setenv("BANDI_TEST_NO_FSYNC", "1")
