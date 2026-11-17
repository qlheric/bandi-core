"""控制台内常驻的 Orca watcher。

它不另起入口：控制台已经在 ``console_watchdog.cmd`` 下常驻，watcher 作为同进程
后台线程运行，控制台重启时自动重建。每轮写心跳，``/api/health`` 可读。

边界：
* 只做 ``watch_once`` 的只读/状态同步；完成写 ``submitted`` 进 review，不自动验收。
* 单实例由控制台自己的 ``InstanceLock`` 保证；模块内另有全局线程防重复启动。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from v2.console import orca as orca_bridge

#: 缺省轮询间隔（秒）。
DEFAULT_INTERVAL_S = 30.0

#: 进程内单例。
_THREAD: threading.Thread | None = None
_STOP = threading.Event()


def _heartbeat_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "orca-watch-heartbeat.json"


def _write_heartbeat(path: Path, payload: Mapping[str, Any]) -> None:
    """原子写心跳；写盘失败不拖垮 watcher。"""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_text(
            json.dumps(dict(payload), ensure_ascii=False) + "\n", encoding="utf-8"
        )
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def read_health(data_dir: Path | str) -> dict[str, Any]:
    """读 watcher 心跳（供 /api/health；坏文件不抛）。"""

    path = _heartbeat_path(data_dir)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "present": False, "path": str(path)}
    if not isinstance(value, dict):
        return {"ok": False, "present": False, "path": str(path)}
    age = None
    try:
        age = max(0.0, time.time() - float(value.get("ts") or 0))
    except (TypeError, ValueError):
        pass
    return {
        "ok": bool(value.get("ok")),
        "present": True,
        "age_s": None if age is None else round(age, 1),
        "stale": None if age is None else age > DEFAULT_INTERVAL_S * 3,
        "last_error": str(value.get("error") or ""),
        "changed": int(value.get("changed") or 0),
        "path": str(path),
    }


def watch_tick(
    *,
    console_base: str,
    orca: str,
    data_dir: Path | str,
) -> dict[str, Any]:
    """跑一轮并落心跳；异常也落心跳，下一轮继续。"""

    started = time.time()
    payload: dict[str, Any] = {
        "ttl_s": DEFAULT_INTERVAL_S,
        "started_at": started,
        "pid": os.getpid(),
    }
    try:
        result = orca_bridge.watch_once(console_base=console_base, orca=orca)
        changed = result.get("changed") or []
        payload.update(
            ok=True,
            changed=len(changed),
            error="",
            finished_at=time.time(),
            ts=time.time(),
        )
    except Exception as exc:  # noqa: BLE001 - watcher 不许因单轮失败退出
        payload.update(
            ok=False,
            changed=0,
            error=f"{type(exc).__name__}: {exc}"[:300],
            finished_at=time.time(),
            ts=time.time(),
        )
    _write_heartbeat(_heartbeat_path(data_dir), payload)
    return payload


def watch_forever(
    *,
    console_base: str,
    orca: str,
    data_dir: Path | str,
    interval_s: float = DEFAULT_INTERVAL_S,
    stop_event: threading.Event | None = None,
) -> None:
    stop = stop_event or _STOP
    delay = max(5.0, float(interval_s))
    while not stop.is_set():
        watch_tick(console_base=console_base, orca=orca, data_dir=data_dir)
        stop.wait(delay)


def start_watcher(
    *,
    console_base: str,
    data_dir: Path | str,
    interval_s: float | None = None,
) -> threading.Thread | None:
    """启动进程内 watcher；已启动则返回现有线程。"""

    global _THREAD
    if _THREAD is not None and _THREAD.is_alive():
        return _THREAD
    try:
        orca = orca_bridge.resolve_orca_cli()
    except orca_bridge.BridgeError as exc:
        _write_heartbeat(
            _heartbeat_path(data_dir),
            {"ok": False, "error": str(exc), "changed": 0, "ts": time.time()},
        )
        return None
    delay = DEFAULT_INTERVAL_S if interval_s is None else float(interval_s)
    _STOP.clear()
    thread = threading.Thread(
        target=watch_forever,
        kwargs={
            "console_base": console_base,
            "orca": orca,
            "data_dir": data_dir,
            "interval_s": delay,
            "stop_event": _STOP,
        },
        name="bandi-orca-watcher",
        daemon=True,
    )
    thread.start()
    _THREAD = thread
    return thread


def stop_watcher() -> None:
    _STOP.set()

