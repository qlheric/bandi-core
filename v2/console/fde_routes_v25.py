"""v2.5.0 HTTP 路由：Rust 边缘状态、双规模治理档位、策略收口只读 MCP 工具与办公文档摄取。

安全边界：
- 仅挂在 `/api/fde/*` 下，`portal_only=True` 时天然 404 隔离；
- 强制 `_check_engagement_scope` 与已鉴权操作员身份绑定（`_authenticated_actor`）；
- 所有工作区路径复用 `fde_routes_v20._resolve_http_jailed_dir` 路径囚禁；
- `GovernanceTierError` / `McpReadonlyError` / `DoclingBridgeError` 严格映射 400/403/404/413，绝不泄露内部栈或 PII。
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
import threading
import time
from typing import Any, Mapping
import urllib.parse

from v2.fde import context_ledger as fde_ctx_mod
from v2.fde import copilot_engine as fde_copilot_mod
from v2.fde import docling_bridge as fde_docling_mod
from v2.fde import edge_bridge as fde_edge_mod
from v2.fde import governance_tier as fde_tier_mod
from v2.fde import mcp_readonly_host as fde_mcp_mod
from v2.fde import repository as fde_repo_mod
from v2.fde import store as fde_store_mod
from v2.fde import wasm_sandbox as fde_wasm_mod

from . import fde_routes_v20 as fde_v20
from .fde_routes_common import (
    _actor_context,
    _check_engagement_scope,
    run_logged_write,
)


def _status_for_code(code: str) -> int:
    c = str(code or "").strip().lower()
    if c == "not_found":
        return 404
    if c == "payload_too_large":
        return 413
    if c in (
        "forbidden",
        "policy_clamped",
        "unsafe_workspace",
        "unsafe_path",
        "sensitive_path_blocked",
        "readonly_sql_violation",
        "tool_not_allowed",
        "data_level_blocked",
        "iron_guardrail_immutable",
        "unsafe_archive",
        "unsafe_xml",
        "forbidden_import",
        "fuel_exhausted",
        "memory_out_of_bounds",
        "memory_limit_exceeded",
        "sandbox_binary_missing",
    ):
        return 403
    if c in ("corrupt", "corrupt_mount", "corrupt_document"):
        return 409
    return 400


def _is_safe_segment(seg: str) -> bool:
    return fde_v20._is_safe_segment(seg)


def handle_v25_get(
    handler: Any,
    parts: list[str],
    query: Mapping[str, list[str]] | None = None,
) -> bool:
    """分派 v2.5.0 只读 GET 路由。"""
    _ = query
    if parts == ["fde", "system", "edge-status"]:
        serve_system_edge_status(handler)
        return True
    if parts == ["fde", "system", "ha-status"]:
        serve_system_ha_status(handler)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "governance-tier":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_governance_tier_get(handler, eid)
        return True
    if len(parts) == 5 and parts[:2] == ["fde", "engagements"] and parts[3:] == ["tools", "catalog"]:
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_tools_catalog_get(handler, eid)
        return True
    return False


def handle_v25_write(
    handler: Any,
    parts: list[str],
    body: Mapping[str, Any],
) -> bool:
    """分派 v2.5.0 POST 路由。"""
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "governance-tier":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_governance_tier_set(handler, eid, body)
        return True
    if len(parts) == 5 and parts[:2] == ["fde", "engagements"] and parts[3:] == ["tools", "run"]:
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_tools_run(handler, eid, body)
        return True
    if len(parts) == 5 and parts[:2] == ["fde", "engagements"] and parts[3:] == ["intake", "document"]:
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_intake_document(handler, eid, body)
        return True
    if len(parts) == 5 and parts[:2] == ["fde", "engagements"] and parts[3:] == ["copilot", "ask"]:
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_copilot_ask(handler, eid, body)
        return True
    return False


def serve_system_edge_status(handler: Any) -> None:
    """`GET /api/fde/system/edge-status` —— 返回 Rust 边缘二进制、WASM 沙箱与 Docling 桥接状态。"""
    handler._send_json(
        200,
        {
            "edge": fde_edge_mod.edge_status(),
            "wasm_sandbox": fde_wasm_mod.sandbox_status(),
            "docling": fde_docling_mod.docling_status(),
        },
    )


_EDGE_DOCTOR_CACHE_LOCK = threading.Lock()
_EDGE_DOCTOR_CACHE: tuple[float, bool, dict[str, Any]] | None = None
_EDGE_DOCTOR_CACHE_TTL_S = 15.0


def _cached_edge_doctor() -> dict[str, Any]:
    global _EDGE_DOCTOR_CACHE
    airgap = str(os.environ.get("BANDI_AIRGAP_MODE", "") or "").strip().lower() in ("1", "true", "yes", "on")
    now = time.monotonic()
    with _EDGE_DOCTOR_CACHE_LOCK:
        if (
            _EDGE_DOCTOR_CACHE is not None
            and _EDGE_DOCTOR_CACHE[1] == airgap
            and (now - _EDGE_DOCTOR_CACHE[0]) < _EDGE_DOCTOR_CACHE_TTL_S
        ):
            return dict(_EDGE_DOCTOR_CACHE[2])
    fresh = fde_edge_mod.run_edge_doctor(data_dir=None, ports=(), airgap=airgap)
    with _EDGE_DOCTOR_CACHE_LOCK:
        _EDGE_DOCTOR_CACHE = (time.monotonic(), airgap, fresh)
    return dict(fresh)


def serve_system_ha_status(handler: Any) -> None:
    """`GET /api/fde/system/ha-status` —— 返回存储后端、全域零共享盘覆盖账、事件总线、防注入遥测、WASM 沙箱与宿主机体检态势。"""
    from v2.fde import event_broker as _event_broker
    from v2.fde import otel_genai_metrics as _otel_metrics
    from v2.fde import patch_sandbox as _patch_sandbox
    from v2.fde import worker_dag as _worker_dag

    data_dir = Path(handler.app.data_dir)
    storage_info = fde_repo_mod.storage_backend_status(data_dir)
    handler._send_json(
        200,
        {
            "storage": storage_info,
            "ha_domain_coverage": storage_info.get("ha_domain_coverage"),
            "event_broker": _event_broker.get_event_broker(data_dir).status(),
            "distributed_worker": _worker_dag.build_distributed_worker_status(
                data_dir, getattr(handler.app, "_worker_runtime", None)
            ),
            "injection_guard": {
                **_otel_metrics.METRICS.injection_guard_summary(),
                "edge_engine": fde_edge_mod.edge_status().get("engine", "python_fallback"),
                "scan_injection_available": "scan-injection" in (fde_edge_mod.edge_status().get("capabilities") or []),
            },
            "wasm_sandbox": fde_wasm_mod.sandbox_status(),
            "patch_docker_verifier": _patch_sandbox.patch_docker_verifier_status(),
            "edge_doctor": _cached_edge_doctor(),
        },
    )


def serve_governance_tier_get(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/governance-tier` —— 读取双规模治理档位与四条不可豁免铁箍。"""
    try:
        tier = fde_tier_mod.get_governance_tier(Path(handler.app.data_dir), engagement_id)
    except fde_tier_mod.GovernanceTierError as exc:
        handler._send_coded_error(_status_for_code(exc.code), exc.code, str(exc))
        return
    handler._send_json(200, {"governance_tier": tier})


def serve_governance_tier_set(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/governance-tier` —— 切换治理档位（四铁箍强制锁定）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    mode = str(data.get("mode") or "").strip()
    note = str(data.get("note") or "")
    overrides = data.get("guardrail_overrides")

    def _run(ctx: Any) -> dict[str, Any]:
        actor = fde_v20._authenticated_actor(ctx)
        return fde_tier_mod.set_governance_tier(
            Path(handler.app.data_dir),
            engagement_id,
            mode,
            updated_by=actor,
            note=note,
            guardrail_overrides=overrides if overrides is not None else None,
        )

    run_logged_write(
        handler,
        "fde.governance_tier.set",
        {"engagement_id": engagement_id, "mode": mode[:32]},
        domain_errors=(fde_tier_mod.GovernanceTierError,),
        fn=_run,
        after_fn=lambda res: {"mode": res["mode"]},
        response_fn=lambda res: {"governance_tier": res},
        ok_status=200,
    )


def serve_tools_catalog_get(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/tools/catalog` —— 获取策略钳制后的只读工具清单。"""
    try:
        catalog = fde_mcp_mod.list_readonly_tools(Path(handler.app.data_dir), engagement_id)
    except fde_mcp_mod.McpReadonlyError as exc:
        handler._send_coded_error(_status_for_code(exc.code), exc.code, str(exc))
        return
    handler._send_json(200, catalog)


def serve_tools_run(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/tools/run` —— 执行只读 MCP 工具并返回脱敏结果与回执预览。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    ctx = _actor_context(handler, require_write=False)
    actor = fde_v20._authenticated_actor(ctx)
    tool_id = str(data.get("tool_id") or "").strip()
    raw_ws = data.get("workspace_dir") or "."
    args_obj = data.get("args") if isinstance(data.get("args"), Mapping) else {}

    try:
        ws_root = fde_v20._resolve_http_jailed_dir(
            Path(handler.app.data_dir),
            engagement_id,
            raw_ws,
            allow_empty=False,
            err_cls=fde_mcp_mod.McpReadonlyError,
        )
        assert ws_root is not None
        out = fde_mcp_mod.run_readonly_tool(
            Path(handler.app.data_dir),
            engagement_id,
            tool_id,
            args_obj,
            workspace_root=ws_root,
            actor=actor,
        )
    except fde_mcp_mod.McpReadonlyError as exc:
        handler._send_coded_error(_status_for_code(exc.code), exc.code, str(exc))
        return
    handler._send_json(200, out)


def serve_copilot_ask(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/copilot/ask` —— 离线确定性只读 FDE 副驾诊断（铁守 R3 绝不直写）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    ctx = _actor_context(handler, require_write=False)
    actor = fde_v20._authenticated_actor(ctx)
    question = str(data.get("question") or "").strip()
    try:
        res = fde_copilot_mod.ask_copilot(
            Path(handler.app.data_dir),
            engagement_id,
            question,
            actor=actor,
        )
    except fde_copilot_mod.CopilotError as exc:
        handler._send_coded_error(_status_for_code(exc.code), exc.code, str(exc))
        return
    handler._send_json(200, {"copilot": res})


def serve_intake_document(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/intake/document` —— 办公/文本/PDF 文档只读解析并可选写入上下文台账。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    apply_to_ledger = fde_v20._parse_bool(data.get("apply_to_ledger"), default=False)
    prefer_sidecar = fde_v20._parse_bool(data.get("prefer_sidecar"), default=True)
    data_dir = Path(handler.app.data_dir)

    def _run(ctx: Any) -> dict[str, Any]:
        actor = fde_v20._authenticated_actor(ctx)
        eng = fde_store_mod.load_engagement(data_dir, engagement_id)
        if eng is None:
            raise fde_docling_mod.DoclingBridgeError("not_found", f"Engagement 不存在：{engagement_id}")

        content_b64 = str(data.get("content_base64") or "").strip()
        filename = str(data.get("filename") or "").strip()
        if content_b64:
            if not filename:
                raise fde_docling_mod.DoclingBridgeError("invalid", "上传 base64 文档时必须提供 filename")
            try:
                raw_bytes = base64.b64decode(content_b64, validate=True)
            except (ValueError, TypeError) as exc:
                raise fde_docling_mod.DoclingBridgeError("invalid", "content_base64 不是合法 Base64 编码") from exc
            parsed = fde_docling_mod.parse_document_bytes(
                raw_bytes,
                filename,
                data_level=eng.data_level,
                prefer_sidecar=prefer_sidecar,
                data_dir=data_dir,
                engagement_id=engagement_id,
            )
            logical_ref = f"doc-intake/{parsed['filename']}"
        else:
            raw_ws = data.get("workspace_dir") or "."
            rel_path = str(data.get("rel_path") or "").strip()
            ws_root = fde_v20._resolve_http_jailed_dir(
                data_dir,
                engagement_id,
                raw_ws,
                allow_empty=False,
                err_cls=fde_docling_mod.DoclingBridgeError,
            )
            assert ws_root is not None
            try:
                target_file, safe_rel = fde_mcp_mod._resolve_jailed_target(
                    ws_root, rel_path, allow_root_dir=False
                )
            except fde_mcp_mod.McpReadonlyError as exc:
                raise fde_docling_mod.DoclingBridgeError(exc.code, str(exc)) from exc
            parsed = fde_docling_mod.parse_document_readonly(
                target_file,
                data_level=eng.data_level,
                prefer_sidecar=prefer_sidecar,
                data_dir=data_dir,
                engagement_id=engagement_id,
            )
            logical_ref = f"workspace/{safe_rel}"

        ledger_source: dict[str, Any] | None = None
        if apply_to_ledger:
            title = str(data.get("title") or "").strip() or f"文档摄取：{parsed['filename']}"
            res = fde_ctx_mod.add_raw_source(
                data_dir,
                engagement_id,
                kind="spec",
                title=title[:200],
                ref=logical_ref[:400],
                sha256=str(parsed["source_sha256"]),
                bytes_size=int(parsed["bytes"]),
                excerpt=str(parsed["markdown_preview"])[:1000],
                actor=actor,
            )
            ledger_source = res.get("raw_source")

        return {
            "document": parsed,
            "applied_to_ledger": bool(apply_to_ledger),
            "raw_source": ledger_source,
        }

    run_logged_write(
        handler,
        "fde.intake.document",
        {"engagement_id": engagement_id, "apply_to_ledger": apply_to_ledger},
        domain_errors=(fde_docling_mod.DoclingBridgeError, fde_ctx_mod.ContextLedgerError),
        fn=_run,
        after_fn=lambda res: {
            "parser_backend": res["document"]["parser_backend"],
            "source_sha256": res["document"]["source_sha256"][:16],
            "applied_to_ledger": res["applied_to_ledger"],
        },
        response_fn=lambda res: res,
        ok_status=200,
    )
