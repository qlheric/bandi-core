"""Windows 子进程默认值测试。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import spawn  # noqa: E402


def test_hidden_kwargs_are_platform_safe() -> None:
    kwargs = spawn.hidden_kwargs()
    if os.name == "nt":
        assert kwargs.get("creationflags") == subprocess.CREATE_NO_WINDOW
    else:
        assert kwargs == {}


def test_hidden_kwargs_do_not_change_process_result() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "print('ok')"],
        capture_output=True, text=True, check=False, **spawn.hidden_kwargs(),
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "ok"
