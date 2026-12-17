"""交接备份/恢复演练契约内核（TASK-100）。

把课程中「客户操作者亲手演练 use/troubleshoot/restore/train 四动作 + 备份/恢复/交付
清单 + 证据」的方法落成**纯 Domain 契约 + 可测试门禁**：
- ``validate_handover_drill``：严格校验演练记录结构，坏结构抛
  ``HandoverError(code="invalid")``，消息只带字段路径；
- ``evaluate_handover_drill``：给出固定结构的门禁报告（``ready_for_handover``），
  四动作齐全、三份引用与证据非空、恢复已验证、凭据已轮换，全部满足才 ready。

**只校验结构化契约**：不读取/不检查引用是否真实存在、不执行真实备份或恢复、
不接触/不保存任何密钥，纯函数、确定性、不修改输入；纯标准库（仅 ``typing``）；
无 DB / 网络 / 子进程 / I/O；无 CLI、不落盘。

使用说明::

    from v2.fde import handover_drill

    handover_drill.validate_handover_drill(data)   # 非法抛 HandoverError(code="invalid")
    report = handover_drill.evaluate_handover_drill(data)
    report["ready_for_handover"]                   # bool
    report["blocked_reasons"]                      # 固定顺序的 blocker 列表
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "HandoverError",
    "HANDOVER_ACTIONS",
    "validate_handover_drill",
    "evaluate_handover_drill",
]

#: 交接演练四动作全集（同时决定 missing_actions / blocker 的固定顺序）
HANDOVER_ACTIONS = ("use", "troubleshoot", "restore", "train")

#: 缺省错误码
_ERROR_CODE_INVALID = "invalid"

#: 必须为「str 且 key 存在」的引用字段（允许空字符串，由 gate 报 missing）
_HANDOVER_REF_FIELDS = ("backup_ref", "restore_ref", "solution_manifest_ref")

#: 必须为非空字符串的身份/时间字段
_HANDOVER_STR_FIELDS = ("engagement_id", "operator", "verified_by", "verified_at")


# ---------------------------------------------------------------------------
# 异常与校验辅助
# ---------------------------------------------------------------------------


class HandoverError(Exception):
    """交接演练契约校验错误（``code`` 缺省 ``"invalid"``）。

    错误消息只含**字段路径**与原因，不回显用户正文（避免泄露敏感内容）。
    """

    def __init__(self, message: str = "invalid", code: str = _ERROR_CODE_INVALID) -> None:
        super().__init__(message)
        self.code = code


def _fail(path: str, detail: str = "invalid") -> None:
    """统一抛出无效错误：消息仅含字段路径与原因，不拼正文。"""
    raise HandoverError(f"{path}: {detail}", _ERROR_CODE_INVALID)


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


def _validate_performed(performed: Any) -> None:
    """performed：非空 list[str]、元素属于 HANDOVER_ACTIONS、不得重复（可为子集）。"""
    if not isinstance(performed, list):
        _fail("performed", "必须是列表")
    if not performed:
        _fail("performed", "不能为空列表")
    seen: set[str] = set()
    for i, item in enumerate(performed):
        item_path = f"performed[{i}]"
        if not isinstance(item, str) or not item.strip():
            _fail(item_path, "必须是非空字符串")
        if item not in HANDOVER_ACTIONS:
            _fail(item_path, "未知交接动作")
        if item in seen:
            _fail(item_path, "交接动作重复")
        seen.add(item)


def _validate_evidence_refs(evidence_refs: Any) -> None:
    """evidence_refs：list[str]，元素非空（允许空 list，由 gate 报 missing）。"""
    if not isinstance(evidence_refs, list):
        _fail("evidence_refs", "必须是列表")
    for i, item in enumerate(evidence_refs):
        if not isinstance(item, str) or not item.strip():
            _fail(f"evidence_refs[{i}]", "必须是非空字符串")


# ---------------------------------------------------------------------------
# 1. validate_handover_drill
# ---------------------------------------------------------------------------


def validate_handover_drill(data: Any) -> None:
    """严格校验交接演练记录；通过返回 None，非法抛 ``HandoverError(code="invalid")``。

    规则：
    - 顶层未知键忽略（向前兼容）；必需键缺失/类型错误均判非法；
    - ``format_version`` 必须等于 1（bool 不算）；``version`` 必须是 >=1 的 int（bool 不算）；
    - ``engagement_id`` / ``operator`` / ``verified_by`` / ``verified_at`` 非空 str；
    - ``performed`` 非空 list[str]、元素属于 ``HANDOVER_ACTIONS``、不得重复（可为子集）；
    - ``backup_ref`` / ``restore_ref`` / ``solution_manifest_ref`` 必须 key 存在且为 str
      （允许空字符串，由 gate 报 missing）；
    - ``evidence_refs`` 为 list[str]、元素非空（允许空 list，由 gate 报 missing）；
    - ``restore_verified`` / ``secrets_rotated`` 必须是 bool。
    """
    if not isinstance(data, dict):
        _fail("handover_drill", "必须是对象")

    fmt = data.get("format_version")
    if isinstance(fmt, bool) or fmt != 1:
        _fail("format_version", "必须等于 1")
    for field in _HANDOVER_STR_FIELDS:
        _require_nonempty_str(data.get(field), field)
    _require_positive_int(data.get("version"), "version")

    _validate_performed(data.get("performed"))

    for field in _HANDOVER_REF_FIELDS:
        if field not in data or not isinstance(data[field], str):
            _fail(field, "必须是字符串")
    _validate_evidence_refs(data.get("evidence_refs"))

    _require_bool(data.get("restore_verified"), "restore_verified")
    _require_bool(data.get("secrets_rotated"), "secrets_rotated")


# ---------------------------------------------------------------------------
# 2. evaluate_handover_drill
# ---------------------------------------------------------------------------


def _is_blank(value: str) -> bool:
    """空串或全空白。"""
    return not value.strip()


def evaluate_handover_drill(data: Any) -> dict:
    """交接演练门禁（先 validate；纯函数，不修改输入，确定性）。

    返回::

        {"ready_for_handover": bool,
         "blocked_reasons": [...],        # 固定顺序，见下
         "missing_actions": [...],
         "performed": [...],
         "operator": str,
         "evidence_count": int}

    blockers 固定顺序：
    1. 缺每个动作，按 ``HANDOVER_ACTIONS`` 顺序 → ``missing_action:<action>``；
    2. ``backup_ref_missing`` / ``restore_ref_missing`` /
       ``solution_manifest_ref_missing``（空或全空白）→ ``evidence_refs_missing``（空列表）；
    3. ``restore_verified is False`` → ``restore_not_verified``；
       ``secrets_rotated is False`` → ``secrets_not_rotated``。
    """
    validate_handover_drill(data)

    performed: list[str] = data["performed"]
    performed_set = set(performed)
    missing_actions = [a for a in HANDOVER_ACTIONS if a not in performed_set]

    blocked_reasons: list[str] = [f"missing_action:{a}" for a in missing_actions]
    if _is_blank(data["backup_ref"]):
        blocked_reasons.append("backup_ref_missing")
    if _is_blank(data["restore_ref"]):
        blocked_reasons.append("restore_ref_missing")
    if _is_blank(data["solution_manifest_ref"]):
        blocked_reasons.append("solution_manifest_ref_missing")
    if len(data["evidence_refs"]) == 0:
        blocked_reasons.append("evidence_refs_missing")
    if data["restore_verified"] is False:
        blocked_reasons.append("restore_not_verified")
    if data["secrets_rotated"] is False:
        blocked_reasons.append("secrets_not_rotated")

    return {
        "ready_for_handover": len(blocked_reasons) == 0,
        "blocked_reasons": blocked_reasons,
        "missing_actions": missing_actions,
        "performed": list(performed),
        "operator": data["operator"],
        "evidence_count": len(data["evidence_refs"]),
    }
