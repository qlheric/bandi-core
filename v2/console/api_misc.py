"""控制台路由的纯函数汇总层（不碰 HTTP）。

`server.py` 负责鉴权/序列化；这里负责把 job 历史压成可读归因。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping


def wakeups_payload(jobs: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """按 trigger_reason 汇总 job；只读、无副作用。"""
    groups: dict[str, dict[str, Any]] = {}
    total = 0
    for job in jobs:
        total += 1
        reason = str(job.get("trigger_reason") or "unknown")
        group = groups.setdefault(
            reason, {"reason": reason, "count": 0, "ok": 0, "failed": 0}
        )
        group["count"] += 1
        status = str(job.get("status") or "")
        if status in ("ok", "done", "success"):
            group["ok"] += 1
        elif status in ("failed", "timeout", "error"):
            group["failed"] += 1
    items = sorted(groups.values(), key=lambda item: (-item["count"], item["reason"]))
    return {"items": items, "count": total}


__all__ = ["wakeups_payload"]
