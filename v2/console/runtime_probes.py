"""控制台只读探针与日志/快照摘要辅助模块（v1.2.0 从 server.py 抽离瘦身）。

全部函数保持与 `v2.console.server` 原签名与口径 100% 兼容。
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Mapping

from v2.console import spawn as spawn_mod
from v2.domain.tz import ZoneUnavailable, zone
from v2.touch import rotation

DEFAULT_PORT = 18086
FORBIDDEN_PORTS: frozenset[int] = frozenset({18080, 18085})
DEFAULT_LIMIT = 50
GATEWAY_MARK = "feishu_gateway.py"
DAILY_MARK = "daily_report.py"
CLAUDE_MARK = "claude-code"
DSH_MARK = "DeepSeek Harness.exe"
PROBE_TIMEOUT_S = 10.0
PROBE_CACHE_TTL_S = 30.0
TRACE_SUFFIX = "audit"
BRIEF_LOG_REL = Path("var") / "ai-briefs" / "loop.log"
NEXT_RUN_RE = re.compile(r"next run at (\d{4}-\d{2}-\d{2} \d{2}:\d{2})")


def validate_port(port: int) -> int:
    """校验控制台端口（18080/18085 为 M1 保留端口禁止占用；0 表示系统分配临时端口）。"""
    try:
        value = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"端口不合法：{port!r}") from exc
    if value == 0:
        return value
    if value < 1 or value > 65535:
        raise ValueError(f"端口越界（1–65535）：{value}")
    if value in FORBIDDEN_PORTS:
        raise ValueError(
            f"端口 {value} 是 M1 的端口，控制台不许用 —— 请换一个（例如 {DEFAULT_PORT}）"
        )
    return value


def probe_processes() -> dict[str, dict[str, Any]]:
    """探四个常驻进程在不在跑（网关 / 日报 / Claude 手 / DSH 桌面端）；只看 stdout 命中。"""
    out: dict[str, dict[str, Any]] = {
        "gateway": {"running": None, "detail": ""},
        "daily": {"running": None, "detail": ""},
        "claude": {"running": None, "detail": ""},
        "dsh": {"running": None, "detail": ""},
    }

    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        for key in out:
            out[key]["detail"] = "探测不可用：本机没有 PowerShell"
        return out

    script = (
        "Get-CimInstance Win32_Process "
        "-Filter \"Name='python.exe' or Name='node.exe' or Name='claude.exe' "
        "or Name='DeepSeek Harness.exe'\" "
        "| ForEach-Object { $_.Name + ' :: ' + $_.CommandLine }"
    )
    try:
        proc = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT_S,
            **spawn_mod.hidden_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        for key in out:
            out[key]["detail"] = f"探测不可用：{type(exc).__name__}"
        return out

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        for key in out:
            out[key]["detail"] = "探测不可用：没有拿到进程列表"
        return out

    joined = "\n".join(lines)
    marks = {
        "gateway": GATEWAY_MARK,
        "daily": DAILY_MARK,
        "claude": CLAUDE_MARK,
        "dsh": DSH_MARK,
    }
    for key, mark in marks.items():
        out[key]["running"] = mark in joined
        out[key]["detail"] = "在跑" if out[key]["running"] else "没在跑"
    return out


class ProcessProbeCache:
    """进程探测结果的短缓存（30 秒内复用同一份结果，避免高频起 PowerShell）。"""

    def __init__(
        self,
        *,
        ttl_s: float = PROBE_CACHE_TTL_S,
        now_fn: Callable[[], float] = time.monotonic,
        probe: Callable[[], dict[str, dict[str, Any]]] | None = None,
    ) -> None:
        self._ttl_s = float(ttl_s)
        self._now = now_fn
        self._probe = probe
        self._lock = threading.Lock()
        self._entry: tuple[dict[str, dict[str, Any]], float] | None = None

    @property
    def ttl_s(self) -> float:
        return self._ttl_s

    def _run_probe(self) -> dict[str, dict[str, Any]]:
        if self._probe is not None:
            probe = self._probe
        else:
            from v2.console import server as server_mod

            probe = getattr(server_mod, "probe_processes", probe_processes)
        try:
            result = probe()
        except Exception:  # noqa: BLE001 - 探测崩了当「不知道」，不带崩控制台
            return {
                "gateway": {"running": None, "detail": "探测不可用：内部异常"},
                "daily": {"running": None, "detail": "探测不可用：内部异常"},
            }
        return result if isinstance(result, dict) else {}

    def get(self) -> tuple[dict[str, dict[str, Any]], bool, float]:
        now = float(self._now())
        with self._lock:
            entry = self._entry
            if entry is not None:
                payload, at = entry
                age = now - at
                if 0 <= age < self._ttl_s:
                    return dict(payload), True, age

        payload = self._run_probe()
        with self._lock:
            self._entry = (dict(payload), float(self._now()))
        return dict(payload), False, 0.0

    def clear(self) -> None:
        with self._lock:
            self._entry = None


class ChainLogUnavailable(RuntimeError):
    """chain 事实日志读不到（不存在 / 不可读）⇒ 列表接口无兜底。"""


def read_chain_runs(chain_log: Path, *, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """从 chain 事实日志（含轮转备份）派生兜底 run 列表。"""
    path = Path(chain_log)
    if not path.exists():
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}")
    try:
        rows = rotation.read_fact_log_lines(path, keep_days=rotation.DEFAULT_KEEP_DAYS)
    except rotation.FactLogUnavailable as exc:
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}") from exc

    order: list[str] = []
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        run_id = str(row.get("run_id") or "").strip()
        if not run_id:
            continue
        if run_id not in seen:
            order.append(run_id)
            seen[run_id] = {
                "run_id": run_id,
                "ts": str(row.get("ts") or "") or None,
                "status": None,
                "tokens": None,
                "detail": {},
            }
        facts = {
            key: row[key]
            for key in ("terminal", "success", "events", "reason_kind", "session_id")
            if key in row
        }
        if facts:
            seen[run_id]["detail"].update(facts)

    runs = [seen[run_id] for run_id in order]
    runs.reverse()
    return runs[: max(int(limit), 0)]


def summarize_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """把一份 M1 run 快照压成列表页摘要（只读透传 status）。"""
    limits = snapshot.get("budget")
    tokens: int | None = None
    if isinstance(limits, Mapping):
        raw_tokens = limits.get("used_tokens")
        if isinstance(raw_tokens, int):
            tokens = raw_tokens

    ts: str | None = None
    entries = snapshot.get(TRACE_SUFFIX)
    if isinstance(entries, list) and entries:
        first = entries[0]
        if isinstance(first, Mapping):
            raw_ts = first.get("ts")
            ts = str(raw_ts) if raw_ts else None

    return {
        "run_id": str(snapshot.get("run_id") or ""),
        "ts": ts,
        "status": snapshot.get("status"),
        "tokens": tokens,
        "detail": {},
    }


def read_brief_next_run(repo_root: Path) -> dict[str, Any]:
    """从 AI 简报 loop.log 只读解析下一次运行时间。"""
    path = Path(repo_root) / BRIEF_LOG_REL
    rel = BRIEF_LOG_REL.as_posix()
    if not path.is_file():
        return {"available": False, "next_run_at": None, "source": rel, "reason": "missing"}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"available": False, "next_run_at": None, "source": rel, "reason": "read_error"}
    matches = NEXT_RUN_RE.findall(text)
    if not matches:
        return {"available": False, "next_run_at": None, "source": rel, "reason": "no_line"}
    try:
        local = datetime.strptime(matches[-1], "%Y-%m-%d %H:%M").replace(tzinfo=zone("Asia/Shanghai"))
        now = datetime.now(zone("Asia/Shanghai"))
    except ZoneUnavailable:
        return {"available": False, "next_run_at": None, "source": rel, "reason": "tz_unavailable"}
    except ValueError:
        return {"available": False, "next_run_at": None, "source": rel, "reason": "bad_line"}
    out = {"available": True, "next_run_at": local.isoformat(timespec="minutes"), "source": rel}
    out["stale"] = (now - local).total_seconds() > 900
    return out


def count_pending_approvals(client: Any, data_dir: Path) -> dict[str, Any]:
    """统计待审批数量（本地账 ∪ M1；探不到 ⇒ None）。"""
    from v2.console import approvals as approvals_mod

    try:
        items, errors = approvals_mod.list_pending(Path(data_dir), client)
    except Exception as exc:  # noqa: BLE001
        return {"count": None, "errors": [f"{type(exc).__name__}: {exc}"]}
    if not items and errors:
        return {"count": None, "errors": list(errors)}
    out: dict[str, Any] = {"count": len(items)}
    if errors:
        out["errors"] = list(errors)
        out["partial"] = True
    return out


def gateway_heartbeat_status(
    gateway: Mapping[str, Any],
    data_dir: Path,
    *,
    max_age_s: float = 30.0,
) -> dict[str, Any]:
    """合并 WS 心跳状态到 gateway 健康摘要：断连/过期即标 degraded。"""
    out = dict(gateway or {})
    path = Path(data_dir) / "feishu-heartbeat.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        out["ws_connected"] = None
        out["heartbeat_age_s"] = None
        out["running"] = False
        out["degraded"] = True
        out["detail"] = "进程在，但心跳文件缺失/损坏"
        return out
    if not isinstance(payload, Mapping):
        out["ws_connected"] = None
        out["heartbeat_age_s"] = None
        out["running"] = False
        out["degraded"] = True
        out["detail"] = "进程在，但心跳文件缺失/损坏"
        return out
    try:
        age = max(0.0, time.time() - float(payload.get("ts") or 0))
    except (TypeError, ValueError):
        age = 10**9
    connected = bool(payload.get("ws_connected"))
    out["ws_connected"] = connected
    out["heartbeat_age_s"] = round(age, 3)
    out["conn_id"] = str(payload.get("conn_id") or "")
    if not connected or age > max_age_s:
        out["running"] = False
        out["degraded"] = True
        out["detail"] = "进程在，但 WS 长连接断开/心跳过期"
    return out


__all__ = [
    "BRIEF_LOG_REL",
    "CLAUDE_MARK",
    "ChainLogUnavailable",
    "DAILY_MARK",
    "DEFAULT_LIMIT",
    "DEFAULT_PORT",
    "DSH_MARK",
    "FORBIDDEN_PORTS",
    "GATEWAY_MARK",
    "NEXT_RUN_RE",
    "PROBE_CACHE_TTL_S",
    "PROBE_TIMEOUT_S",
    "ProcessProbeCache",
    "TRACE_SUFFIX",
    "count_pending_approvals",
    "gateway_heartbeat_status",
    "probe_processes",
    "read_brief_next_run",
    "read_chain_runs",
    "summarize_snapshot",
    "validate_port",
]
