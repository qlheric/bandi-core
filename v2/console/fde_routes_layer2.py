"""内部 FDE Layer 2 HTTP 路由子模块（v4.4 Change 3 · 出口策略 / 切服黑窗 / 非代码试点导入）。

设计边界：
- 独立于 `v2/console/fde_routes.py` 保持主路由器轻量化；
- 严格遵循 `portal_only` 404（由 `http_app.py` 网关统一拦截）、`engagement_scopes` 403（由 `fde_routes.py` 前置核验）
  与高危写操作角色检查（`egress-policy` / `cutover-windows` 仅允许 `fde_lead`/`tenant_admin`）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
import urllib.parse

from v2.fde import egress_guard
from v2.fde import gate_branch
from v2.fde import noncode_eval
from v2.fde import store as fde_store
from v2.fde import team_auth as fde_team_auth

_EGRESS_STATUS: dict[str, int] = {
    "not_found": 404,
    "invalid": 400,
    "forbidden": 403,
    "data_level_blocked": 409,
    "egress_policy_blocked": 403,
    "egress_policy_corrupt": 409,
    "version_conflict": 409,
    "corrupt": 500,
}

_CUTOVER_STATUS: dict[str, int] = {
    "not_found": 404,
    "invalid": 400,
    "invalid_timezone": 400,
    "forbidden": 403,
    "version_conflict": 409,
    "corrupt": 500,
}

_PILOT_STATUS: dict[str, int] = {
    "not_found": 404,
    "invalid": 400,
    "invalid_assertion": 400,
    "pilot_size_out_of_range": 400,
    "redline_quota_insufficient": 400,
    "abstention_quota_insufficient": 400,
    "core_quota_insufficient": 400,
    "duplicate_case_id": 409,
    "pii_in_text": 400,
    "corrupt": 500,
}


def _actor_email_and_role(handler: Any) -> tuple[str, str]:
    ctx = getattr(handler, "_console_actor", None)
    if isinstance(ctx, fde_team_auth.ActorContext):
        return (str(ctx.email or "fde@local"), str(ctx.role or "").strip().lower())
    return ("fde@local", "")


def handle_layer2_get(
    handler: Any,
    parts: list[str],
    _query: Mapping[str, list[str]],
) -> bool:
    """分派 GET `/api/fde/engagements/{eid}/(egress-policy|cutover-windows)`。"""
    if len(parts) != 4 or parts[:2] != ["fde", "engagements"]:
        return False
    eid = urllib.parse.unquote(parts[2])
    leaf = parts[3]
    if leaf not in ("egress-policy", "cutover-windows"):
        return False

    data_dir = Path(handler.app.data_dir)
    try:
        clean_eid = fde_store.validate_safe_id(eid, "engagement_id")
    except ValueError as exc:
        handler._send_coded_error(400, "invalid", str(exc))
        return True
    if not fde_store.engagement_exists(data_dir, clean_eid):
        handler._send_coded_error(404, "not_found", f"Engagement 不存在：{clean_eid}")
        return True

    if leaf == "egress-policy":
        try:
            doc = egress_guard.load_egress_policy(data_dir, clean_eid)
        except egress_guard.EgressGuardError as exc:
            handler._send_coded_error(_EGRESS_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        if doc.get("status") == "corrupt":
            handler._send_coded_error(409, "egress_policy_corrupt", str(doc.get("error") or "出口策略损坏"))
            return True
        handler._send_json(200, {"engagement_id": clean_eid, "egress_policy": doc})
        return True

    try:
        cw = gate_branch.load_cutover_windows(data_dir, clean_eid)
    except gate_branch.GateBranchError as exc:
        handler._send_coded_error(_CUTOVER_STATUS.get(exc.code, 400), exc.code, str(exc))
        return True
    if cw.get("status") == "corrupt":
        handler._send_coded_error(409, "cutover_windows_corrupt", str(cw.get("error") or "切服黑窗损坏"))
        return True
    handler._send_json(200, {"engagement_id": clean_eid, "cutover_windows": cw})
    return True


def handle_layer2_write(
    handler: Any,
    method: str,
    parts: list[str],
    body: Mapping[str, Any],
) -> bool:
    """分派 PUT/POST `/api/fde/engagements/{eid}/(egress-policy|cutover-windows|golden-cases/pilot-import)`。"""
    if len(parts) < 4 or parts[:2] != ["fde", "engagements"]:
        return False
    eid = urllib.parse.unquote(parts[2])
    data_dir = Path(handler.app.data_dir)
    actor_email, actor_role = _actor_email_and_role(handler)

    if len(parts) == 4 and parts[3] == "egress-policy" and method in ("PUT", "POST"):
        if not isinstance(body, Mapping):
            handler._send_coded_error(400, "invalid", "请求体必须是 JSON 对象")
            return True
        try:
            saved = egress_guard.save_egress_policy(
                data_dir,
                eid,
                code_egress_policy=str(body.get("code_egress_policy") or ""),
                actor=actor_email,
                actor_role=actor_role or "fde",
                note=str(body.get("note") or ""),
                expected_version=body.get("expected_version"),
            )
        except egress_guard.EgressGuardError as exc:
            handler._send_coded_error(_EGRESS_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"engagement_id": saved["engagement_id"], "egress_policy": saved})
        return True

    if len(parts) == 4 and parts[3] == "cutover-windows" and method in ("PUT", "POST"):
        if not isinstance(body, Mapping):
            handler._send_coded_error(400, "invalid", "请求体必须是 JSON 对象")
            return True
        try:
            saved = gate_branch.save_cutover_windows(
                data_dir,
                eid,
                body.get("windows"),  # type: ignore[arg-type]
                actor=actor_email,
                actor_role=actor_role or "fde",
                expected_version=body.get("expected_version"),
            )
        except gate_branch.GateBranchError as exc:
            handler._send_coded_error(_CUTOVER_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"engagement_id": saved["engagement_id"], "cutover_windows": saved})
        return True

    if len(parts) == 5 and parts[3:] == ["golden-cases", "pilot-import"] and method == "POST":
        if not isinstance(body, Mapping):
            handler._send_coded_error(400, "invalid", "请求体必须是 JSON 对象")
            return True
        suite_doc = body.get("pilot_suite") if isinstance(body.get("pilot_suite"), Mapping) else body
        try:
            res = noncode_eval.import_noncode_pilot_suite(
                data_dir,
                eid,
                suite_doc,
                actor=actor_email,
            )
        except noncode_eval.NonCodeEvalError as exc:
            handler._send_coded_error(_PILOT_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(201, res)
        return True

    return False


__all__ = ["handle_layer2_get", "handle_layer2_write"]
