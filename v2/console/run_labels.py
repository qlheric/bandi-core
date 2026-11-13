"""Run 的人类可读标签（不改 M1；只把 idempotency_key 映射成人话）。

M1 快照没有业务标题；控制台能拿到 `idempotency_key`。这里只做**保守映射**，
认不出就留空（前端继续显示短 run id，不编业务标题）。
"""

from __future__ import annotations

from typing import Any, Mapping


def title_for(snapshot: Mapping[str, Any]) -> str:
    key = str(snapshot.get("idempotency_key") or "")
    if key.startswith("console-drill"):
        return "控制台审批演练"
    if key.startswith("t19a-demo"):
        return "审批演示"
    if key.startswith("feishu:"):
        return "飞书任务"
    if key.startswith("job:"):
        return "控制台任务"
    if key.startswith("djt:verify-runtime-selfcheck"):
        return "运行时自检"
    return ""


__all__ = ["title_for"]
