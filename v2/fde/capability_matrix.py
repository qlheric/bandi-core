"""岗位能力验收矩阵契约内核（TASK-100）。

把课程中「岗位能力逐项测试 + 阴性对照」的方法落成**纯 Domain 契约 + 可测试门禁**：
- ``validate_matrix``：严格校验能力矩阵结构（JSON 可序列化 dict），坏结构抛
  ``CapabilityError(code="invalid")``，消息只带字段路径；
- ``evaluate_matrix``：按角色/能力输入顺序给出固定结构的门禁报告（``ready``），
  全部能力 ``passed=True`` 且每个角色至少一个通过能力才 ``ready``。

纯函数、确定性、不修改输入；纯标准库（仅 ``typing``）；无 DB / 网络 / 子进程 / I/O；
不绑定短视频角色，通用供 FDE AgentCard / Capability Pack 使用。

使用说明::

    from v2.fde import capability_matrix

    capability_matrix.validate_matrix(data)        # 非法抛 CapabilityError(code="invalid")
    report = capability_matrix.evaluate_matrix(data)
    report["ready"]                                # bool
    report["blocked_reasons"]                      # 固定顺序的 blocker 列表
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "CapabilityError",
    "CAPABILITY_CHECKS",
    "validate_matrix",
    "evaluate_matrix",
]

#: 能力验收可声明的检查项全集（checks 只能取这些取值，不得重复）
CAPABILITY_CHECKS = (
    "single_task",
    "batch_task",
    "negative_control",
    "artifact_trace",
    "human_review",
)

#: 缺省错误码
_ERROR_CODE_INVALID = "invalid"

#: capability 对象里必须为非空字符串的字段（顺序固定，报错路径按此顺序）
_CAPABILITY_STR_FIELDS = (
    "capability",
    "test_id",
    "input_ref",
    "expected_ref",
    "observed_ref",
    "negative_control_ref",
    "reviewer",
)


# ---------------------------------------------------------------------------
# 异常与校验辅助
# ---------------------------------------------------------------------------


class CapabilityError(Exception):
    """岗位能力验收矩阵契约校验错误（``code`` 缺省 ``"invalid"``）。

    错误消息只含**字段路径**与原因，不回显用户正文（避免泄露敏感内容）。
    """

    def __init__(self, message: str = "invalid", code: str = _ERROR_CODE_INVALID) -> None:
        super().__init__(message)
        self.code = code


def _fail(path: str, detail: str = "invalid") -> None:
    """统一抛出无效错误：消息仅含字段路径与原因，不拼正文。"""
    raise CapabilityError(f"{path}: {detail}", _ERROR_CODE_INVALID)


def _is_nonempty_str(value: Any) -> bool:
    """非空白字符串（必须为 str 且 strip 后非空）。"""
    return isinstance(value, str) and bool(value.strip())


def _require_nonempty_str(value: Any, path: str) -> str:
    if not _is_nonempty_str(value):
        _fail(path, "必须是非空字符串")
    return value


def _require_positive_int(value: Any, path: str) -> int:
    """>=1 的 int（bool 不算 int）。"""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _fail(path, "必须是 >=1 的整数")
    return value


def _require_bool(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail(path, "必须是布尔值")
    return value


def _require_list(value: Any, path: str) -> list:
    if not isinstance(value, list):
        _fail(path, "必须是列表")
    return value


# ---------------------------------------------------------------------------
# 校验分段
# ---------------------------------------------------------------------------


def _validate_checks(checks: Any, path: str) -> None:
    """checks：非空 list[str]，元素非空、属于 CAPABILITY_CHECKS、不得重复。"""
    _require_list(checks, path)
    if not checks:
        _fail(path, "不能为空列表")
    seen: set[str] = set()
    for i, item in enumerate(checks):
        item_path = f"{path}[{i}]"
        if not isinstance(item, str) or not item.strip():
            _fail(item_path, "必须是非空字符串")
        if item not in CAPABILITY_CHECKS:
            _fail(item_path, "未知检查项")
        if item in seen:
            _fail(item_path, "检查项重复")
        seen.add(item)


def _validate_capability(cap: Any, path: str, test_ids: set[str]) -> None:
    """校验单条能力：必填非空字符串字段、全局唯一 test_id、checks、passed。"""
    if not isinstance(cap, dict):
        _fail(path, "必须是对象")
    for field in _CAPABILITY_STR_FIELDS:
        _require_nonempty_str(cap.get(field), f"{path}.{field}")
    test_id = cap["test_id"]
    if test_id in test_ids:
        _fail(f"{path}.test_id", "test_id 重复")
    test_ids.add(test_id)
    _validate_checks(cap.get("checks"), f"{path}.checks")
    _require_bool(cap.get("passed"), f"{path}.passed")


def _validate_role(role_obj: Any, path: str, roles_seen: set[str], test_ids: set[str]) -> None:
    """校验单个角色：role 非空字符串且不重复、capabilities 非空列表。"""
    if not isinstance(role_obj, dict):
        _fail(path, "必须是对象")
    role = _require_nonempty_str(role_obj.get("role"), f"{path}.role")
    if role in roles_seen:
        _fail(f"{path}.role", "角色重复")
    roles_seen.add(role)
    caps = _require_list(role_obj.get("capabilities"), f"{path}.capabilities")
    if not caps:
        _fail(f"{path}.capabilities", "不能为空列表")
    for i, cap in enumerate(caps):
        _validate_capability(cap, f"{path}.capabilities[{i}]", test_ids)


# ---------------------------------------------------------------------------
# 1. validate_matrix
# ---------------------------------------------------------------------------


def validate_matrix(data: Any) -> None:
    """严格校验岗位能力验收矩阵；通过返回 None，非法抛 ``CapabilityError(code="invalid")``。

    规则：
    - 顶层未知键忽略（向前兼容）；必需键缺失/类型错误均判非法；
    - ``format_version`` 必须等于 1（bool 不算）；``version`` 必须是 >=1 的 int（bool 不算）；
    - ``engagement_id`` 非空 str；``roles`` 非空 list；
    - 每个 role：``role`` 非空 str 且不重复、``capabilities`` 非空 list；
    - 每条 capability：``capability``/``test_id``/``input_ref``/``expected_ref``/
      ``observed_ref``/``negative_control_ref``/``reviewer`` 全非空 str；
      ``test_id`` 全局唯一（跨角色）；``checks`` 非空 list[str]、元素非空、
      属于 ``CAPABILITY_CHECKS``、无重复；``passed`` 是 bool。
    """
    if not isinstance(data, dict):
        _fail("matrix", "必须是对象")

    fmt = data.get("format_version")
    if isinstance(fmt, bool) or fmt != 1:
        _fail("format_version", "必须等于 1")
    _require_nonempty_str(data.get("engagement_id"), "engagement_id")
    _require_positive_int(data.get("version"), "version")

    roles = _require_list(data.get("roles"), "roles")
    if not roles:
        _fail("roles", "不能为空列表")
    roles_seen: set[str] = set()
    test_ids: set[str] = set()
    for i, role_obj in enumerate(roles):
        _validate_role(role_obj, f"roles[{i}]", roles_seen, test_ids)


# ---------------------------------------------------------------------------
# 2. evaluate_matrix
# ---------------------------------------------------------------------------


def evaluate_matrix(data: Any) -> dict:
    """能力矩阵门禁（先 validate；纯函数，不修改输入，确定性）。

    返回::

        {"ready": bool,
         "blocked_reasons": [...],        # 固定顺序，见下
         "role_count": int, "capability_count": int, "passed_count": int,
         "failed_capabilities": [{"role","capability","test_id"}...],
         "roles_without_passing": [role,...]}

    blockers 固定顺序：按输入 ``roles`` 顺序逐角色处理——先按该角色 ``capabilities``
    输入顺序，对每个 ``passed is False`` 的能力追加
    ``capability_failed:<role>:<capability>:<test_id>``；若该角色没有任何
    ``passed is True`` 的能力，再追加 ``role_without_passing:<role>``。
    """
    validate_matrix(data)

    blocked_reasons: list[str] = []
    failed_capabilities: list[dict] = []
    roles_without_passing: list[str] = []
    capability_count = 0
    passed_count = 0

    for role_obj in data["roles"]:
        role = role_obj["role"]
        any_passed = False
        for cap in role_obj["capabilities"]:
            capability_count += 1
            if cap["passed"] is True:
                passed_count += 1
                any_passed = True
            else:
                blocked_reasons.append(
                    f"capability_failed:{role}:{cap['capability']}:{cap['test_id']}"
                )
                failed_capabilities.append(
                    {
                        "role": role,
                        "capability": cap["capability"],
                        "test_id": cap["test_id"],
                    }
                )
        if not any_passed:
            blocked_reasons.append(f"role_without_passing:{role}")
            roles_without_passing.append(role)

    return {
        "ready": len(blocked_reasons) == 0,
        "blocked_reasons": blocked_reasons,
        "role_count": len(data["roles"]),
        "capability_count": capability_count,
        "passed_count": passed_count,
        "failed_capabilities": failed_capabilities,
        "roles_without_passing": roles_without_passing,
    }
