"""老板 2026-11-16 确认的班底策略口径。"""
from __future__ import annotations

from typing import Any, Mapping

DEFAULT_SLA_HOURS = 24
MAX_TASK_TOKENS = 500_000
MAX_TASK_COST_USD = 5.0
MAX_TASK_COST_MICRO_USD = 5_000_000
MAX_STEPS = 100
MAX_TOOL_CALLS = 100
PRICE_SNAPSHOT_ID = "default"
APPROVAL_RISKS = frozenset({"high"})
AUTO_ACCEPT_TYPES = frozenset({"test", "report"})
AUTO_ACCEPT_VERDICTS = frozenset({"PASS"})
DATA_LEVELS = frozenset({"L1", "L2", "L3"})
CLOUD_ALLOWED_LEVELS = frozenset({"L1"})
#: 数据分级严格度（TASK-074）：数值越大越严；L3 压 L2 压 L1。
DATA_LEVEL_RANK = {"L1": 1, "L2": 2, "L3": 3}
#: 兜底等级：未知/缺失/非法一律按最严处理（fail-closed）。
STRICTEST_DATA_LEVEL = "L3"


def run_budget() -> dict[str, Any]:
    """M1 run 的硬预算：500k tokens / 5 USD / 100 步 / 100 工具调用。"""
    return {
        "max_steps": MAX_STEPS,
        "max_tool_calls": MAX_TOOL_CALLS,
        "max_tokens": MAX_TASK_TOKENS,
        "max_cost_usd": MAX_TASK_COST_MICRO_USD,
        "currency": "USD",
        "price_snapshot_id": PRICE_SNAPSHOT_ID,
    }


def requires_approval(task: Mapping[str, Any]) -> bool:
    """高风险任务必须先审批；超预算由执行侧另判。"""
    return str(task.get("risk") or "low").lower() in APPROVAL_RISKS


#: Orca 派单不允许的任务状态（已结束/已有人接）。
ORCA_TERMINAL_STATUSES = frozenset(
    {"done", "verified", "rejected", "superseded", "dead_letter", "cancelled"}
)


def orca_dispatch_blocker(task: Mapping[str, Any]) -> str:
    """Orca 派单前的统一策略门 ⇒ 空串=放行，否则=拒绝原因。

    与普通 ``/api/dispatch`` 同口径：高风险且未批准 ⇒ 必须先人工批准；
    已终态/已有 run_id ⇒ 不重复派发。
    """

    status = str(task.get("status") or "")
    if status in ORCA_TERMINAL_STATUSES:
        return f"任务已是 {status}，不能派到 Orca"
    if str(task.get("run_id") or "").strip():
        return "任务已有 run_id，不能重复派到 Orca"
    if requires_approval(task) and not task.get("approved"):
        return "高风险任务必须先批准执行，才能派到 Orca"
    return ""


def _normalize_level(value: Any) -> str:
    """等级规整口径：去首尾空白 + 转大写（与 ``cloud_dispatch_blocker`` 一致）。"""
    return str(value or "").strip().upper()


def effective_data_level(engagement_level: Any, task_level: Any = "") -> str:
    """合成「生效数据等级」（TASK-074）：Engagement 等级是唯一权威，任务只能更严。

    * Engagement 等级缺失/非法 ⇒ ``"L3"``（fail-closed）；
    * 任务等级为空 ⇒ 用 Engagement 等级；
    * 任务等级有效 ⇒ 取两者中更严的（L3 > L2 > L1）；
    * 任务等级非空但未知 ⇒ ``"L3"``。

    用法：``effective_data_level(eng.data_level, task.get("data_level"))``，
    结果只用于闸门评估，不回写任务记录。
    """
    eng = _normalize_level(engagement_level)
    if eng not in DATA_LEVELS:
        return STRICTEST_DATA_LEVEL
    task = _normalize_level(task_level)
    if not task:
        return eng
    if task not in DATA_LEVELS:
        return STRICTEST_DATA_LEVEL
    return task if DATA_LEVEL_RANK[task] > DATA_LEVEL_RANK[eng] else eng


def cloud_dispatch_blocker(task: Mapping[str, Any]) -> str:
    """数据分级 → 云端模型派单闸。

    新 FDE 任务带 ``engagement_id`` 时必须有 ``data_level``；未定级 ⇒ 拒绝。
    L2/L3 禁止走云模型；L1 才允许。旧内部任务（无 engagement_id）保持兼容，
    这是显式技术债，不声称旧链路已经 fail-closed。

    TASK-074：带 ``engagement_id`` 的调用方应先用 ``effective_data_level`` 以
    Engagement 权威等级合成 ``data_level`` 再调用本函数。
    """
    engagement_id = str(task.get("engagement_id") or "").strip()
    level = _normalize_level(task.get("data_level"))
    if not level:
        if engagement_id:
            return "FDE 任务缺少 data_level：未定级按 L3，禁止派云模型"
        return ""
    if level not in DATA_LEVELS:
        return f"未知 data_level={level!r}；按 L3 拒绝"
    if level not in CLOUD_ALLOWED_LEVELS:
        return f"data_level={level} 禁止派云模型（只允许 L1）"
    return ""


def should_auto_accept(task: Mapping[str, Any], result: Mapping[str, Any] | None = None) -> bool:
    """是否允许策略自动验收。

    客户交付默认**永不**自动验收：必须显式 ``auto_accept=True``（仅限内部
    测试/报告任务）且 verdict=PASS。``test``/``report`` 只是必要条件，
    不是充分条件；缺省不设置 ⇒ 必须人工签字。
    """
    if task.get("auto_accept") is not True:
        return False
    payload = result if isinstance(result, Mapping) else (task.get("result") or {})
    if str(task.get("task_type") or "").lower() not in AUTO_ACCEPT_TYPES:
        return False
    verdict = str(payload.get("verdict") or "").upper()
    return verdict in AUTO_ACCEPT_VERDICTS
