"""跨平台子进程默认值：Windows 下不弹控制台窗口。

控制台本身是 wscript/后台进程，没有自己的控制台；子进程若不隐藏，
会短暂闪出 PowerShell/控制台窗口。这里只补平台默认值，不改超时/编码语义。
"""
from __future__ import annotations

import os
import subprocess
from typing import Any


def hidden_kwargs() -> dict[str, Any]:
    """Windows 下返回 CREATE_NO_WINDOW；其他平台返回空。"""
    if os.name != "nt":
        return {}
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return {"creationflags": flag} if flag else {}


__all__ = ["hidden_kwargs"]
