"""Template Catalog 复用证据与产品回流契约（TASK-105，纯内核）。

按课程最后一条产品化方法（「只有跨客户重复出现、长期收益大于维护成本、业务人员能用的能力
才值得产品化」）与 D-048/D-049 落一份**自包含纯契约**：

- 模板三级：``pattern``（模式）/ ``accelerator``（加速器）/ ``certified_solution``（认证方案）；
- ``validate_template(data)``：严格校验模板结构与治理字段，非法抛
  ``TemplateCatalogError(code="invalid")``，消息只带字段路径，不回显正文；
- ``evaluate_template(data)``：按复用证据与产品回流引用计算门禁（``eligible`` 与
  固定顺序的 ``blocked_reasons``），纯函数 / 确定性 / 不修改输入。

约束：纯标准库（``datetime`` 仅用于解析 ``measured_at``）；**不落盘、无 DB/网络/子进程**；
不自动认证、不改 level、不编造复用证据。本模块不接 API / CLI / 目录查询。

使用说明::

    from v2.fde import template_catalog

    template_catalog.validate_template(data)      # 非法抛 TemplateCatalogError(code="invalid")
    report = template_catalog.evaluate_template(data)
    report["eligible"]                            # bool
    report["blocked_reasons"]                     # 固定顺序 blocker 列表
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

__all__ = [
    "TemplateCatalogError",
    "TEMPLATE_LEVELS",
    "MIN_SUCCESSFUL_REUSES",
    "MIN_DISTINCT_CUSTOMERS",
    "validate_template",
    "evaluate_template",
]

#: 模板三级（从低到高，只有更高等级需要更严格的复用证据）
TEMPLATE_LEVELS = ("pattern", "accelerator", "certified_solution")

#: 各级别所需的最少「成功复用」条数（pattern 无要求）
MIN_SUCCESSFUL_REUSES = {"pattern": 0, "accelerator": 1, "certified_solution": 2}

#: 各级别所需的最少「不同客户」数（certified_solution 必须来自 2 个不同客户）
MIN_DISTINCT_CUSTOMERS = {"pattern": 0, "accelerator": 1, "certified_solution": 2}

#: 缺省错误码
_ERROR_CODE_INVALID = "invalid"

#: 顶层必须为非空字符串的治理字段（顺序固定，报错路径按此顺序）
_TOP_STR_FIELDS = (
    "template_id",
    "name",
    "owner",
    "version",
    "measured_at",
    "evaluation_ref",
    "upgrade_policy",
    "deprecation_policy",
)

#: product_feedback 必须包含的三个回流引用列表（顺序固定）
_FEEDBACK_KEYS = ("knowledge_refs", "component_refs", "lesson_refs")

#: 每条复用证据必须为非空字符串的字段（顺序固定）
_EVIDENCE_STR_FIELDS = (
    "engagement_id",
    "customer_ref",
    "evidence_ref",
    "verified_by",
)


# ---------------------------------------------------------------------------
# 异常与校验辅助
# ---------------------------------------------------------------------------


class TemplateCatalogError(Exception):
    """Template Catalog 契约校验错误。

    - ``code`` 属性缺省为 ``"invalid"``；
    - 错误消息只含**字段路径**与原因，不回显用户正文（避免泄露敏感内容）。
    """

    def __init__(self, message: str = "invalid", code: str = _ERROR_CODE_INVALID) -> None:
        super().__init__(message)
        self.code = code


def _fail(path: str, detail: str = "invalid") -> None:
    """统一抛出无效错误：消息仅含字段路径与原因，不拼正文。"""
    raise TemplateCatalogError(f"{path}: {detail}", _ERROR_CODE_INVALID)


def _is_nonempty_str(value: Any) -> bool:
    """非空白字符串（必须为 str 且 strip 后非空）。"""
    return isinstance(value, str) and bool(value.strip())


def _require_nonempty_str(value: Any, path: str) -> str:
    if not _is_nonempty_str(value):
        _fail(path, "必须是非空字符串")
    return value


def _require_list(value: Any, path: str) -> list:
    if not isinstance(value, list):
        _fail(path, "必须是列表")
    return value


def _validate_str_list(
    value: Any,
    path: str,
    *,
    allow_empty: bool,
    reject_duplicates: bool,
) -> None:
    """校验 ``list[str]``：元素非空、按需允许空列表、按需拒绝重复。

    - ``limitations``：``allow_empty=False``、``reject_duplicates=True``；
    - ``product_feedback.*_refs``：``allow_empty=True``、``reject_duplicates=True``。
    （两处都固定「拒重复」，不做自动去重，避免静默吞掉输入问题。）
    """
    items = _require_list(value, path)
    if not items and not allow_empty:
        _fail(path, "不能为空列表")
    seen: set[str] = set()
    for i, item in enumerate(items):
        item_path = f"{path}[{i}]"
        if not _is_nonempty_str(item):
            _fail(item_path, "必须是非空字符串")
        if reject_duplicates and item in seen:
            _fail(item_path, "元素重复")
        seen.add(item)


def _validate_measured_at(value: Any, path: str) -> None:
    """``measured_at``：非空 str 且可被 ``datetime.fromisoformat`` 解析（不猜时区）。"""
    _require_nonempty_str(value, path)
    try:
        datetime.fromisoformat(value)
    except (TypeError, ValueError):
        _fail(path, "必须是可解析的 ISO 日期或日期时间字符串")


def _validate_product_feedback(value: Any, path: str) -> None:
    """``product_feedback``：dict，含三个 key，每个是允许为空的 ``list[str]``（无重复）。"""
    if not isinstance(value, dict):
        _fail(path, "必须是对象")
    for key in _FEEDBACK_KEYS:
        if key not in value:
            _fail(f"{path}.{key}", "缺少必填字段")
        _validate_str_list(
            value[key], f"{path}.{key}", allow_empty=True, reject_duplicates=True
        )


def _validate_reuse_evidence_item(item: Any, path: str) -> None:
    """单条复用证据：必填非空 str、``success`` 必须 bool、可选 ``notes`` 必须 str。"""
    if not isinstance(item, dict):
        _fail(path, "必须是对象")
    for field in _EVIDENCE_STR_FIELDS:
        _require_nonempty_str(item.get(field), f"{path}.{field}")
    if not isinstance(item.get("success"), bool):
        _fail(f"{path}.success", "必须是布尔值")
    if "notes" in item and not isinstance(item["notes"], str):
        _fail(f"{path}.notes", "必须是字符串")


# ---------------------------------------------------------------------------
# 1. validate_template
# ---------------------------------------------------------------------------


def validate_template(data: Any) -> None:
    """严格校验模板目录条目；通过返回 None，非法抛 ``TemplateCatalogError(code="invalid")``。

    规则：
    - 顶层未知键忽略（向前兼容）；必需键缺失/类型错误均判非法；
    - ``format_version`` 必须等于 1（bool 不算）；
    - ``template_id`` / ``name`` / ``owner`` / ``version`` / ``measured_at`` /
      ``evaluation_ref`` / ``upgrade_policy`` / ``deprecation_policy`` 非空 str；
    - ``level`` ∈ ``TEMPLATE_LEVELS``；
    - ``measured_at`` 必须可被 ``datetime.fromisoformat`` 解析；
    - ``limitations`` 非空 ``list[str]``、元素非空、无重复；
    - ``product_feedback`` 为 dict，含 ``knowledge_refs`` / ``component_refs`` /
      ``lesson_refs``，每个是 ``list[str]``（可为空；元素非空、无重复）；
    - ``reuse_evidence`` 是 list（可为空）；每项 dict 含 ``engagement_id`` /
      ``customer_ref`` / ``evidence_ref`` / ``verified_by`` 非空 str，``success`` 为 bool，
      可选 ``notes`` 为 str；未知 extra 忽略。重复的 engagement/customer 不报错
      （只要求结构合法，统计见 ``evaluate_template``）。
    """
    if not isinstance(data, dict):
        _fail("template", "必须是对象")

    fmt = data.get("format_version")
    if isinstance(fmt, bool) or fmt != 1:
        _fail("format_version", "必须等于 1")

    for field in _TOP_STR_FIELDS:
        _require_nonempty_str(data.get(field), field)

    level = data.get("level")
    if not isinstance(level, str) or level not in TEMPLATE_LEVELS:
        _fail("level", "必须是 TEMPLATE_LEVELS 之一")

    _validate_measured_at(data.get("measured_at"), "measured_at")

    _validate_str_list(
        data.get("limitations"),
        "limitations",
        allow_empty=False,
        reject_duplicates=True,
    )

    _validate_product_feedback(data.get("product_feedback"), "product_feedback")

    evidence = _require_list(data.get("reuse_evidence"), "reuse_evidence")
    for i, item in enumerate(evidence):
        _validate_reuse_evidence_item(item, f"reuse_evidence[{i}]")


# ---------------------------------------------------------------------------
# 2. evaluate_template
# ---------------------------------------------------------------------------


def evaluate_template(data: Any) -> dict:
    """模板复用证据门禁（先 validate；纯函数，不修改输入，确定性）。

    返回::

        {"eligible": bool,
         "level": str,
         "blocked_reasons": [...],                 # 固定顺序，见下
         "successful_reuses": int,                 # success is True 的条数（不按客户去重）
         "distinct_customers": [...],              # 成功记录的 customer_ref 去重排序列表
         "required_successful_reuses": int,
         "required_distinct_customers": int,
         "feedback_ref_count": int}                # 三个回流列表元素总数

    只统计 ``success is True`` 的记录；``success is False`` 不计成功、不进入
    ``distinct_customers``。blockers 固定顺序：

    1. level 为 ``accelerator`` / ``certified_solution`` 且 ``feedback_ref_count == 0``
       → ``product_feedback_missing``；
    2. ``successful_reuses < MIN_SUCCESSFUL_REUSES[level]``
       → ``insufficient_successful_reuses:<actual>/<required>``；
    3. ``len(distinct_customers) < MIN_DISTINCT_CUSTOMERS[level]``
       → ``insufficient_distinct_customers:<actual>/<required>``。

    ``eligible = len(blocked_reasons) == 0``；``pattern`` 无复用/回流要求，validate
    通过即 eligible。
    """
    validate_template(data)

    level = data["level"]
    required_reuses = MIN_SUCCESSFUL_REUSES[level]
    required_customers = MIN_DISTINCT_CUSTOMERS[level]

    successful_reuses = 0
    distinct_customers: set[str] = set()
    for item in data["reuse_evidence"]:
        if item["success"] is True:
            successful_reuses += 1
            distinct_customers.add(item["customer_ref"])

    feedback = data["product_feedback"]
    feedback_ref_count = sum(len(feedback[key]) for key in _FEEDBACK_KEYS)

    blocked_reasons: list[str] = []
    if level != "pattern" and feedback_ref_count == 0:
        blocked_reasons.append("product_feedback_missing")
    if successful_reuses < required_reuses:
        blocked_reasons.append(
            f"insufficient_successful_reuses:{successful_reuses}/{required_reuses}"
        )
    if len(distinct_customers) < required_customers:
        blocked_reasons.append(
            f"insufficient_distinct_customers:{len(distinct_customers)}/{required_customers}"
        )

    return {
        "eligible": len(blocked_reasons) == 0,
        "level": level,
        "blocked_reasons": blocked_reasons,
        "successful_reuses": successful_reuses,
        "distinct_customers": sorted(distinct_customers),
        "required_successful_reuses": required_reuses,
        "required_distinct_customers": required_customers,
        "feedback_ref_count": feedback_ref_count,
    }
