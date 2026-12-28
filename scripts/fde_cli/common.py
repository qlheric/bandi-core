"""FDE CLI 公共工具、惰性模块代理与异常辅助（v4.0 Wave 3 零热身秒启动）。"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class LazyModule:
    """按需首次属性访问才导入目标子模块，消除 CLI 帮助与单命令启动的 30+ 模块全量加载开销。"""

    __slots__ = ("_module_name", "_loaded")

    def __init__(self, module_name: str) -> None:
        self._module_name = module_name
        self._loaded: Any = None

    def _ensure(self) -> Any:
        if self._loaded is None:
            self._loaded = importlib.import_module(self._module_name)
        return self._loaded

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ensure(), attr)


def lazy_module(module_name: str) -> Any:
    return LazyModule(module_name)


def default_data_dir() -> Path:
    return REPO_ROOT / "var"


def emit(payload: dict[str, Any], as_json: bool, summary: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(summary)
