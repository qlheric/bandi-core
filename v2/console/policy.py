"""老板 2026-11-16 确认的班底策略口径。"""
from __future__ import annotations

import os
from typing import Any, Mapping
import warnings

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
#: v4.5.1：无歧义单义开关——开启后关闭历史无归属任务未定级豁免，私有化生产强制按 L3 fail-closed。
REQUIRE_LOCAL_ONLY_STRICT_ENV = "BANDI_REQUIRE_LOCAL_ONLY_STRICT"
#: 已弃用双义环境变量（保留 1 版兼容解析；请改用 REQUIRE_LOCAL_ONLY_STRICT_ENV）。
STRICT_CLOUD_DATA_LEVEL_ENV = "BANDI_STRICT_CLOUD_DATA_LEVEL"
_TRUTHY_FLAGS = frozenset({"1", "true", "yes", "on"})


def is_strict_cloud_policy_enabled(env: Mapping[str, str] | None = None) -> bool:
    """是否已开启严格云端派发数据分级策略（关闭历史无 engagement_id 豁免）。"""
    environ = os.environ if env is None else env
    raw_new = environ.get(REQUIRE_LOCAL_ONLY_STRICT_ENV)
    if raw_new is not None and str(raw_new).strip():
        return str(raw_new).strip().lower() in _TRUTHY_FLAGS
    raw_legacy = environ.get(STRICT_CLOUD_DATA_LEVEL_ENV)
    if raw_legacy is not None and str(raw_legacy).strip():
        warnings.warn(
            f"{STRICT_CLOUD_DATA_LEVEL_ENV} 已弃用，请改用 {REQUIRE_LOCAL_ONLY_STRICT_ENV}",
            DeprecationWarning,
            stacklevel=2,
        )
        return str(raw_legacy).strip().lower() in _TRUTHY_FLAGS
    return False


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


def cloud_dispatch_blocker(
    task: Mapping[str, Any],
    *,
    strict_unclassified: bool | None = None,
) -> str:
    """数据分级 → 云端模型派单闸（v1.2.0 收口历史豁免债）。

    1. 带 ``engagement_id``、``tenant_id`` 或 ``customer`` 的任务未定级 ⇒ 一律按 L3 拒绝；
    2. 开启 ``BANDI_STRICT_CLOUD_DATA_LEVEL=1``（或显式 ``strict_unclassified=True``）时，
       哪怕无归属标识的遗留任务未定级也按 L3 fail-closed 拒绝派发云模型；
    3. L2/L3 禁止走云模型；L1 才允许。仅非严格模式下的纯无归属空任务保持旧单测兼容。

    TASK-074：带 ``engagement_id`` 的调用方应先用 ``effective_data_level`` 以
    Engagement 权威等级合成 ``data_level`` 再调用本函数。
    """
    engagement_id = str(task.get("engagement_id") or "").strip()
    tenant_id = str(task.get("tenant_id") or "").strip()
    customer = str(task.get("customer") or "").strip()
    level = _normalize_level(task.get("data_level"))
    if not level:
        if engagement_id:
            return "FDE 任务缺少 data_level：未定级按 L3，禁止派云模型"
        if tenant_id or customer:
            return "带客户归属标识（tenant_id/customer）的任务缺少 data_level：未定级按 L3，禁止派云模型"
        strict = is_strict_cloud_policy_enabled() if strict_unclassified is None else bool(strict_unclassified)
        if strict:
            return "严格数据分级策略已启用（BANDI_STRICT_CLOUD_DATA_LEVEL=1）：未定级任务按 L3 拒绝派云模型"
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
