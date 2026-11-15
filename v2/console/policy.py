"""老板 2026-11-16 确认的班底策略口径。"""
from __future__ import annotations

from typing import Any, Mapping

DEFAULT_SLA_HOURS = 24
MAX_TASK_TOKENS = 500_000
MAX_TASK_COST_USD = 5.0
APPROVAL_RISKS = frozenset({"high"})
AUTO_ACCEPT_TYPES = frozenset({"test", "report"})
AUTO_ACCEPT_VERDICTS = frozenset({"PASS"})


def requires_approval(task: Mapping[str, Any]) -> bool:
    """高风险任务必须先审批；超预算由执行侧另判。"""
    return str(task.get("risk") or "low").lower() in APPROVAL_RISKS


def should_auto_accept(task: Mapping[str, Any], result: Mapping[str, Any] | None = None) -> bool:
    payload = result if isinstance(result, Mapping) else (task.get("result") or {})
    if str(task.get("task_type") or "").lower() not in AUTO_ACCEPT_TYPES:
        return False
    verdict = str(payload.get("verdict") or "").upper()
    return verdict in AUTO_ACCEPT_VERDICTS
