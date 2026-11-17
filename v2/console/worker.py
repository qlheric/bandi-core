"""控制台审批放行后的「跑活」工厂。

设计：
* 与飞书网关**同一个 worker 形态** —— `v2.worker.headless.run_headless`
  （`dsh --profile headless`），不是另造一套执行器；
* 凭据只进子进程环境，**不打印、不落盘、不进任何响应**；
* 读不到 key ⇒ 照常构造（dsh 可能用自己的配置），只打 warning。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Callable

LOGGER = logging.getLogger("v2.console.worker")

#: 默认凭据文件（与网关一致）
DEFAULT_CREDENTIALS = Path(r"G:\DSH-Home\.credentials.yaml")

#: 默认 worker profile / 控制台超时（网关是独立的 900s，不共用这个常量）
DEFAULT_PROFILE = "headless"
DEFAULT_TIMEOUT_S = 300.0

_KEY_RE = re.compile(r"^\s*DEEPSEEK_API_KEY\s*[:=]\s*[\"']?([^\s\"'#]+)", re.M)


def read_deepseek_key(credentials: Path | None = None) -> str:
    """读 DEEPSEEK key：环境变量优先，其次凭据文件；都取不到 ⇒ 空串。"""
    env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env_key:
        return env_key
    path = Path(credentials) if credentials is not None else DEFAULT_CREDENTIALS
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = _KEY_RE.search(text)
    return match.group(1).strip() if match else ""


def make_approval_worker(
    *,
    credentials: Path | None = None,
    profile: str = DEFAULT_PROFILE,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    cwd: Path | str | None = None,
) -> Callable[[str], Any]:
    """造一个「跑一条 prompt」的函数（与飞书审批放行同一个 worker）。"""
    from v2.worker.headless import run_headless

    key = read_deepseek_key(credentials)
    env_extra: dict[str, str] = {"DEEPSEEK_API_KEY": key} if key else {}
    if not key:
        LOGGER.warning(
            "取不到 DEEPSEEK_API_KEY（环境变量与 %s 都没有）⇒ 照常继续：dsh 可能用自己的配置",
            credentials or DEFAULT_CREDENTIALS,
        )

    def _worker(prompt: str) -> Any:
        return run_headless(
            prompt, profile=profile, timeout_s=timeout_s, env_extra=env_extra, cwd=cwd
        )

    return _worker
