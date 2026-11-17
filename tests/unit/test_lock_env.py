"""锁文件与本地实装必须一致（P1-5）。

只检查飞书 SDK：它是最近的漂移点，也是锁文件里唯一与运行环境强相关的包。
CI/本机验收先跑 `uv sync --locked`；这里没有装包就 skip，不伪造通过。
"""

from __future__ import annotations

import importlib.metadata
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _lock_version(name: str) -> str | None:
    payload = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    for package in payload.get("package", []):
        if package.get("name") == name:
            return str(package.get("version") or "")
    return None


def test_lark_oapi_matches_uv_lock() -> None:
    locked = _lock_version("lark-oapi")
    if locked is None:
        pytest.skip("uv.lock 里没有 lark-oapi")
    try:
        installed = importlib.metadata.version("lark-oapi")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("当前环境没装 lark-oapi")
    assert installed == locked, (
        f"lark-oapi 实装 {installed} != uv.lock {locked}；先跑 uv sync --locked"
    )
