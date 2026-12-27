"""FDE 治理、团队操作员、私有化安全态势、备份演练与 AI 员工路由处理器（v0.7 拆分）。"""

from __future__ import annotations

from datetime import datetime, timezone
import base64
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from typing import Any, Mapping
import uuid
import zipfile

_VERIFY_ARCHIVE_SEMAPHORE = threading.BoundedSemaphore(2)

from v2.console import auth as console_auth_mod
from v2.fde import agent_routing as fde_agent_routing_mod
from v2.fde import airgap_ops as fde_airgap_mod
from v2.fde import capability_packs as fde_cap_packs_mod
from v2.fde import data_lifecycle as fde_lifecycle_ops_mod
from v2.fde import dispatch_bridge as fde_dispatch_mod
from v2.fde import edge_bridge as fde_edge_mod
from v2.fde import ledger_review as fde_ledger_review_mod
from v2.fde import mcp_readonly_host as fde_mcp_host_mod
from v2.fde import mcp_streamable_http as fde_mcp_http_mod
from v2.fde import secret_provider as fde_secret_mod
from v2.fde import sso_oidc as fde_sso_mod
from v2.fde import team_auth as fde_team_auth_mod
from v2.fde import template_extract as fde_tpl_extract_mod

from .fde_routes_common import (
    FDE_WRITE_HTTP_STATUS,
    _WRITE_LOG_MODULE,
    _actor_context,
    _effective_email,
    _mask_email,
    run_logged_write,
)


def serve_legal_hold_update(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/legal-hold` —— 设置法务保全状态（D-047）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.lifecycle.legal_hold",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_lifecycle_ops_mod.LifecycleError,),
        fn=lambda ctx: fde_lifecycle_ops_mod.set_legal_hold(
            Path(handler.app.data_dir),
            engagement_id,
            enabled=data.get("enabled"),
            reason=data.get("reason", ""),
            actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
        ),
        after_fn=lambda hold: {"engagement_id": engagement_id[:120], "enabled": hold["enabled"]},
        response_fn=lambda hold: {"legal_hold": hold},
    )


def serve_template_extract(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/extract-template` —— 一键脱敏提取 pattern 模板（D-048/D-049）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.template.extract",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_tpl_extract_mod.TemplateExtractError,),
        fn=lambda ctx: fde_tpl_extract_mod.extract_and_save_pattern_template(
            Path(handler.app.data_dir),
            engagement_id,
            template_id=data.get("template_id", ""),
            name=data.get("name", ""),
            owner=data.get("owner", ""),
            version=data.get("version", "0.1.0"),
            verified_by=_effective_email(ctx, data.get("verified_by", ""), fallback="fde@local"),
        ),
        after_fn=lambda res: {
            "engagement_id": engagement_id[:120],
            "template_id": res["saved"]["template_id"],
            "version": res["saved"]["version"],
            "level": "pattern",
        },
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_operators_list(handler: Any) -> None:
    """`GET /api/fde/operators` —— 只读返回团队命名操作员脱敏元数据（限 lead/admin/auditor，auditor 掩码邮箱）。"""
    actor_ctx = _actor_context(handler)
    if not (actor_ctx.can_emergency_lead or actor_ctx.role == "auditor"):
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin / auditor 可查看团队操作员列表")
        return
    rows = fde_team_auth_mod.list_operators(Path(handler.app.data_dir))
    if actor_ctx.engagement_scopes:
        allowed = set(actor_ctx.engagement_scopes)
        rows = [
            r for r in rows
            if r.get("engagement_scopes") and set(r["engagement_scopes"]).issubset(allowed)
        ]
    if actor_ctx.role == "auditor" and not actor_ctx.can_emergency_lead:
        rows = [{**r, "email": _mask_email(str(r.get("email") or ""))} for r in rows]
    handler._send_json(200, {"operators": rows})


def serve_operator_create(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/operators` —— 新增团队命名操作员（v0.7 P0-1：强角色分级与 scope 子集校验）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.operator.create"
    write_log = handler.app.get_write_log()
    try:
        validated_scopes = fde_team_auth_mod.validate_operator_management(
            actor_ctx,
            target_role=data.get("role", ""),
            target_scopes=data.get("engagement_scopes"),
            action="创建",
        )
    except fde_team_auth_mod.TeamAuthError as exc:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"operator_id": str(data.get("operator_id") or "")[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error=exc.code,
        )
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 403), exc.code, str(exc))
        return
    run_logged_write(
        handler,
        action,
        {"operator_id": str(data.get("operator_id") or "")[:64]},
        domain_errors=(fde_team_auth_mod.TeamAuthError,),
        fn=lambda _ctx: fde_team_auth_mod.create_operator(
            Path(handler.app.data_dir),
            operator_id=data.get("operator_id", ""),
            email=data.get("email", ""),
            name=data.get("name", ""),
            role=data.get("role", ""),
            engagement_scopes=validated_scopes,
        ),
        # 流水绝不记录明文 token，仅记录 operator_id 与 role
        after_fn=lambda res: {"operator_id": res["operator"]["operator_id"], "role": res["operator"]["role"]},
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_operator_revoke(handler: Any, operator_id: str) -> None:
    """`POST /api/fde/operators/{operator_id}/revoke` —— 撤销团队操作员令牌（v0.7 P0-1：强角色与 scope 子集校验）。"""
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.operator.revoke"
    write_log = handler.app.get_write_log()
    existing_op = fde_team_auth_mod.get_operator(Path(handler.app.data_dir), operator_id)
    if existing_op is not None:
        try:
            fde_team_auth_mod.validate_operator_management(
                actor_ctx,
                target_role=str(existing_op.get("role") or ""),
                target_scopes=existing_op.get("engagement_scopes") or [],
                action="撤销",
            )
        except fde_team_auth_mod.TeamAuthError as exc:
            write_log.append(
                action,
                actor=actor_ctx.actor_label,
                target={"operator_id": operator_id[:64]},
                result=_WRITE_LOG_MODULE.RESULT_DENIED,
                error=exc.code,
            )
            handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 403), exc.code, str(exc))
            return
    elif not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"operator_id": operator_id[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可撤销团队操作员")
        return
    run_logged_write(
        handler,
        action,
        {"operator_id": operator_id[:64]},
        domain_errors=(fde_team_auth_mod.TeamAuthError,),
        fn=lambda _ctx: fde_team_auth_mod.revoke_operator(Path(handler.app.data_dir), operator_id),
        after_fn=lambda op: {"operator_id": op["operator_id"], "revoked": bool(op["revoked_at"])},
        response_fn=lambda op: {"operator": op},
    )


def serve_security_status(handler: Any) -> None:
    """`GET /api/fde/system/security-status` —— 脱敏私有化安全态势诊断（v0.7 P1-8：仅 lead/admin 可看拓扑）。"""
    actor_ctx = _actor_context(handler)
    if not actor_ctx.can_emergency_lead:
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可查看系统安全态势拓扑")
        return
    if os.environ.get(console_auth_mod.TOKEN_ENV, "").strip():
        token_source = "env"
    elif os.environ.get(console_auth_mod.TOKEN_FILE_ENV, "").strip():
        token_source = "secret_file"
    elif os.environ.get(console_auth_mod.TOKEN_VAULT_PATH_ENV, "").strip():
        token_source = "vault_kv2"
    else:
        token_source = "local_file"

    schema_path = Path(__file__).resolve().parents[2] / "openspec" / "contracts" / "fde-api-v1.0.schema.json"
    schema_present = schema_path.is_file()
    schema_sha12 = ""
    if schema_present:
        try:
            schema_sha12 = hashlib.sha256(schema_path.read_bytes()).hexdigest()[:12]
        except OSError:
            schema_present = False

    handler._send_json(
        200,
        {
            "sso": fde_sso_mod.sso_status_summary(),
            "secret_provider": fde_secret_mod.provider_health_summary(),
            "token_source": token_source,
            "contract_schema": {
                "version": "v1.0",
                "present": schema_present,
                "sha256_prefix": schema_sha12,
            },
            "actor": {
                "operator_id": actor_ctx.operator_id,
                "role": actor_ctx.role,
                "auth_kind": actor_ctx.auth_kind,
                "engagement_scopes": list(actor_ctx.engagement_scopes),
            },
        },
    )


def serve_system_backup_drill(handler: Any) -> None:
    """`POST /api/fde/system/backup` —— 一致性备份并执行独立沙箱恢复演练（仅 fde_lead/tenant_admin）。"""
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.system.backup_drill"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"scope": "system"},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可执行系统备份与恢复演练")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"scope": "system"},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data_dir = Path(handler.app.data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_zip = data_dir / "fde" / "backups" / f"bandi-backup-{stamp}.zip"
    sandbox = Path(tempfile.mkdtemp(prefix="bandi-drill-"))
    try:
        # 跳过已有的 backups 目录以免自递归嵌套；使用 uuid4 防止多线程并发撞名（v0.7 P2-6）
        tmp_zip = sandbox.parent / f"bandi-backup-{stamp}-{uuid.uuid4().hex[:12]}.zip"
        try:
            bk = fde_airgap_mod.create_data_backup(data_dir, tmp_zip)
            drill = fde_airgap_mod.verify_and_restore_drill(tmp_zip, sandbox / "restored")
            out_zip.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp_zip), str(out_zip))
        finally:
            if tmp_zip.exists():
                try:
                    tmp_zip.unlink()
                except OSError:
                    pass
    except fde_airgap_mod.AirgapOpsError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "备份或演练执行失败")
        return
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"filename": out_zip.name, "drill_passed": drill["drill_passed"], "files": bk["file_count"]},
    )
    handler._send_json(
        200,
        {
            "backup": {
                "filename": out_zip.name,
                "file_count": bk["file_count"],
                "bundle_sha256": bk["bundle_sha256"],
                "bytes": out_zip.stat().st_size,
                "format_version": int(bk.get("format_version") or 1),
                "storage_backend": str(bk.get("storage_backend") or "file"),
                "table_counts": dict(bk.get("table_counts") or {}),
            },
            "drill": {
                "drill_passed": drill["drill_passed"],
                "restored_engagements": drill["restored_engagements"],
                "corrupt_items": drill["corrupt_items"],
                "format_version": int(drill.get("format_version") or 1),
                "storage_backend": str(drill.get("storage_backend") or "file"),
                "table_counts": dict(drill.get("table_counts") or {}),
            },
        },
    )


def serve_system_support_bundle(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/system/support-bundle` —— 生成脱敏排障支持包并可附带 HMAC-SHA256 签名（仅 lead/admin）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.system.support_bundle"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"scope": "system"},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可导出脱敏诊断支持包")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"scope": "system"},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data_dir = Path(handler.app.data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    airgap_flag = bool(
        data.get("airgap")
        if "airgap" in data
        else str(os.environ.get("BANDI_AIRGAP_MODE", "") or "").strip().lower() in ("1", "true", "yes", "on")
    )
    # 严禁客户端传入任意环境变量名（防密钥枚举 oracle），仅允许固定专用签名键
    sign_requested = bool(data.get("sign", True))
    hmac_env = fde_edge_mod.SUPPORT_BUNDLE_HMAC_KEY_ENV if sign_requested else ""
    tmp_dir = Path(tempfile.mkdtemp(prefix="bandi-sb-api-"))
    try:
        out_zip = tmp_dir / f"bandi-support-{stamp}.zip"
        summary = fde_edge_mod.build_edge_support_bundle(
            data_dir,
            out_zip,
            airgap=airgap_flag,
            hmac_key_env=hmac_env,
        )
        zip_size = out_zip.stat().st_size
        if zip_size > 8 * 1024 * 1024:
            handler._finish_write_log(write_log, entry_id, action, started, "error", "bundle_too_large")
            handler._send_coded_error(413, "bundle_too_large", "支持包超出 8 MiB 下载上限")
            return
        raw_bytes = out_zip.read_bytes()
        b64 = base64.b64encode(raw_bytes).decode("ascii")
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "生成支持包失败")
        return
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"filename": f"bandi-support-{stamp}.zip", "engine": summary.get("engine"), "signed": bool(summary.get("signed"))},
    )
    handler._send_json(
        200,
        {
            "filename": f"bandi-support-{stamp}.zip",
            "support_bundle": summary,
            "content_base64": b64,
        },
    )


def serve_system_verify_archive(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/system/verify-archive` —— 离线验真上传的合规包、气隙包或 HA 逻辑备份 ZIP（仅 lead/admin，并发有界）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.system.verify_archive"
    write_log = handler.app.get_write_log()
    filename = str(data.get("filename") or "archive.zip").strip()[:120]
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"filename": filename},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可执行离线归档验真")
        return
    raw_b64 = str(data.get("content_base64") or "").strip()
    if not raw_b64:
        handler._send_coded_error(400, "invalid", "缺少 content_base64 归档内容")
        return
    try:
        raw_bytes = base64.b64decode(raw_b64.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError):
        handler._send_coded_error(400, "invalid_base64", "归档内容不是合法 Base64")
        return
    if not raw_bytes or len(raw_bytes) > 12 * 1024 * 1024:
        handler._send_coded_error(413, "payload_too_large", "待验真归档大小必须在 1 字节至 12 MiB 之间")
        return
    if not _VERIFY_ARCHIVE_SEMAPHORE.acquire(blocking=False):
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"filename": filename},
            result=_WRITE_LOG_MODULE.RESULT_ERROR,
            error="verify_busy",
        )
        handler._send_coded_error(429, "busy", "当前离线归档验真并发已达上限，请稍后重试")
        return

    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"filename": filename, "bytes": len(raw_bytes)},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    tmp_dir = Path(tempfile.mkdtemp(prefix="bandi-verify-api-"))
    try:
        tmp_zip = tmp_dir / "upload.zip"
        tmp_zip.write_bytes(raw_bytes)
        try:
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                names = set(zf.namelist())
        except (zipfile.BadZipFile, NotImplementedError, OSError):
            handler._finish_write_log(
                write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None, after={"kind": "invalid_zip", "valid": False}
            )
            handler._send_json(
                200,
                {
                    "filename": filename,
                    "kind": "invalid_zip",
                    "verification": {"ok": False, "valid": False, "code": "corrupt", "error": "文件不是合法 ZIP 归档"},
                },
            )
            return

        if fde_airgap_mod.BACKUP_MANIFEST in names:
            kind = "backup"
            verdict = fde_edge_mod.verify_backup_archive(tmp_zip)
        elif fde_airgap_mod.AIRGAP_MANIFEST in names:
            kind = "airgap"
            try:
                verdict = {"ok": True, "valid": True, "engine": "python_airgap", **fde_airgap_mod.verify_airgap_bundle(tmp_zip)}
            except fde_airgap_mod.AirgapOpsError as exc:
                verdict = {"ok": False, "valid": False, "engine": "python_airgap", "code": exc.code, "error": str(exc)}
        else:
            kind = "compliance_pack"
            verdict = fde_edge_mod.verify_compliance_bundle(tmp_zip)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        _VERIFY_ARCHIVE_SEMAPHORE.release()

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"filename": filename, "kind": kind, "valid": bool(verdict.get("valid", verdict.get("ok")))},
    )
    handler._send_json(
        200,
        {
            "filename": filename,
            "kind": kind,
            "verification": verdict,
        },
    )


def serve_agents_list(handler: Any) -> None:
    """`GET /api/fde/agents` —— 列出 D-022/D-024 五岗位 AI 员工卡与生命周期状态（只读）。"""
    payload = fde_agent_routing_mod.list_agent_cards(Path(handler.app.data_dir))
    handler._send_json(200, payload)


def serve_agent_register(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/agents` —— 注册新员工卡（仅 fde_lead/tenant_admin；初始强制 candidate）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.agent.register"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"agent_id": str(data.get("agent_id") or "")[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可注册 AI 员工卡")
        return
    run_logged_write(
        handler,
        action,
        {"agent_id": str(data.get("agent_id") or "")[:64]},
        domain_errors=(fde_agent_routing_mod.AgentRoutingError,),
        fn=lambda _ctx: fde_agent_routing_mod.register_agent_card(
            Path(handler.app.data_dir),
            agent_id=data.get("agent_id", ""),
            display_name=data.get("display_name", ""),
            model_family=data.get("model_family", ""),
            deployment=data.get("deployment", "cloud"),
            max_data_level=data.get("max_data_level", "L1"),
            capabilities=data.get("capabilities") or [],
            readonly_only=bool(data.get("readonly_only", False)),
            cost_tier=data.get("cost_tier", "medium"),
            executor_ref=data.get("executor_ref", ""),
        ),
        after_fn=lambda card: {"agent_id": card["agent_id"], "status": card["status"]},
        response_fn=lambda card: {"agent": card},
        ok_status=201,
    )


def serve_agent_transition(handler: Any, agent_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/agents/{agent_id}/transition` —— 员工卡状态评测晋级/降级/退役（仅 lead/admin）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.agent.transition"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"agent_id": agent_id[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可变更 AI 员工生命周期状态")
        return
    run_logged_write(
        handler,
        action,
        {"agent_id": agent_id[:64]},
        domain_errors=(fde_agent_routing_mod.AgentRoutingError,),
        fn=lambda ctx: fde_agent_routing_mod.transition_agent_status(
            Path(handler.app.data_dir),
            agent_id,
            target_status=data.get("target_status", ""),
            actor=ctx.email,
            reason=data.get("reason", ""),
            eval_suite_ref=data.get("eval_suite_ref", ""),
            pass_rate=data.get("pass_rate"),
            reviewed_by=data.get("reviewed_by", ""),
            eval_artifact_sha256=data.get("eval_artifact_sha256", ""),
            # HTTP 入口禁止传入任意宿主本地文件路径（防路径探测 oracle），仅接受 64 位 SHA-256
            eval_artifact_path="",
        ),
        after_fn=lambda card: {"agent_id": card["agent_id"], "status": card["status"]},
        response_fn=lambda card: {"agent": card},
    )


def serve_agent_route(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/agents/route` —— 按岗位、数据分级与跨家族硬门只读试算路由。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    try:
        res = fde_agent_routing_mod.select_agent_for_role(
            Path(handler.app.data_dir),
            role=data.get("role", ""),
            data_level=data.get("data_level", "L3"),
            builder_model_family=data.get("builder_model_family", ""),
            exclude_families=data.get("exclude_families"),
            pinned_agent_id=data.get("pinned_agent_id", ""),
            prefer_low_cost=bool(data.get("prefer_low_cost", False)),
        )
    except fde_agent_routing_mod.AgentRoutingError as exc:
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
        return
    handler._send_json(200, {"routing": res})


def serve_capability_packs_list(handler: Any, query: Mapping[str, list[str]]) -> None:
    """`GET /api/fde/capability-packs` —— 列出 D-023 五岗位能力包（只读，可选挂载 SuperBrain 指针）。"""
    raw_inc = (query.get("include_knowledge") or [""])[0].strip().lower()
    include_kb = raw_inc in ("1", "true", "yes", "on")
    payload = fde_cap_packs_mod.list_capability_packs(include_knowledge=include_kb)
    handler._send_json(200, payload)


def serve_engagement_dispatch_plan(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/dispatch-plan` —— 结合权威密级、Draft 门与能力包生成真派单计划。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    try:
        plan = fde_dispatch_mod.resolve_fde_dispatch(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            fde_role=data.get("fde_role") or data.get("role") or "",
            task_type=data.get("task_type", ""),
            requested_write=bool(data.get("requested_write", False)),
            task_data_level=data.get("task_data_level", ""),
            builder_model_family=data.get("builder_model_family", ""),
            exclude_families=data.get("exclude_families"),
            pinned_agent_id=data.get("pinned_agent_id", ""),
            prefer_low_cost=bool(data.get("prefer_low_cost", False)),
        )
    except fde_dispatch_mod.DispatchBridgeError as exc:
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
        return
    handler._send_json(200, {"dispatch_plan": plan})


def serve_mcp_proposal_decide(handler: Any, proposal_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/system/mcp-proposals/{proposal_id}/decide` —— 四眼审批/驳回 MCP Elicitation 待审提案。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.mcp.proposal.decide"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"proposal_id": proposal_id[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可审批 MCP 提案")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"proposal_id": proposal_id[:64], "decision": str(data.get("decision") or "")[:32]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        decided = fde_mcp_http_mod.decide_mcp_proposal(
            Path(handler.app.data_dir),
            proposal_id,
            actor=actor_ctx,
            decision=str(data.get("decision") or ""),
            note=str(data.get("note") or ""),
            engagement_id=str(data.get("engagement_id") or ""),
        )
    except fde_mcp_host_mod.McpReadonlyError as exc:
        status_map = {
            "invalid": 400,
            "forbidden": 403,
            "engagement_scope_forbidden": 403,
            "not_found": 404,
            "already_decided": 409,
            "sod_violation": 409,
            "corrupt": 409,
        }
        st = status_map.get(exc.code, 400)
        handler._finish_write_log(
            write_log,
            entry_id,
            action,
            started,
            _WRITE_LOG_MODULE.RESULT_DENIED if st in (403, 409) else "error",
            exc.code,
        )
        handler._send_coded_error(st, exc.code, str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", "internal_error")
        handler._send_coded_error(500, "internal_error", f"MCP 提案审批发生未预期异常：{str(exc)[:160]}")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "proposal_id": decided["proposal_id"],
            "engagement_id": decided["engagement_id"],
            "status": decided["status"],
            "event_id": decided.get("decision_event_id"),
        },
    )
    handler._send_json(200, {"proposal": decided})


def serve_trail_reviews_list(handler: Any, engagement_id: str, query: Mapping[str, list[str]]) -> None:
    """`GET /api/fde/engagements/{eid}/trail-reviews` —— 只读查询 21 CFR Part 11 周期性留痕复核签认记录。"""
    actor_ctx = _actor_context(handler)
    allowed = set(actor_ctx.engagement_scopes) if actor_ctx.engagement_scopes else None
    try:
        limit = int((query.get("limit") or ["50"])[0])
    except ValueError:
        limit = 50
    try:
        rows = fde_ledger_review_mod.list_trail_reviews(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            allowed_engagements=allowed,
            limit=limit,
        )
    except fde_ledger_review_mod.LedgerReviewError as exc:
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
        return
    handler._send_json(
        200,
        {
            "engagement_id": engagement_id,
            "reviews": rows,
            "count": len(rows),
            "regulatory_certification": False,
        },
    )


def serve_trail_review_create(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/trail-reviews` —— 签认 21 CFR Part 11 周期性留痕复核（仅 lead/admin/reviewer）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=False)
    action = "fde.trail_review.record"
    write_log = handler.app.get_write_log()
    if not (actor_ctx.can_emergency_lead or actor_ctx.role == "reviewer"):
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": engagement_id[:120]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="reviewer_or_lead_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin / reviewer 可签署周期性留痕复核")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        rec = fde_ledger_review_mod.record_trail_review(
            Path(handler.app.data_dir),
            engagement_id,
            reviewer_actor=_effective_email(actor_ctx, "", fallback="fde@local"),
            reviewer_role=actor_ctx.role,
            reviewer_operator_id=actor_ctx.operator_id,
            reviewer_auth_kind=actor_ctx.auth_kind,
            reviewer_display_name=str(data.get("reviewer_display_name") or ""),
            signature_meaning=str(data.get("signature_meaning") or "review"),
            note=str(data.get("note") or ""),
        )
    except fde_ledger_review_mod.LedgerReviewError as exc:
        st = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(st, exc.code, str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", "internal_error")
        handler._send_coded_error(500, "internal_error", f"周期性留痕复核发生未预期异常：{str(exc)[:160]}")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "review_id": rec["review_id"],
            "event_seq_to": rec["event_seq_to"],
            "event_id": rec["event_id"],
        },
    )
    handler._send_json(201, {"review": rec})


def handle_governance_write(handler: Any, parts: list[str], body: Mapping[str, Any]) -> bool:
    """分派治理/操作员/员工卡/法务保全 POST 写路由（v1.2.0 从 fde_routes.py 下沉瘦身）。"""
    import urllib.parse

    if parts == ["fde", "operators"]:
        serve_operator_create(handler, body)
        return True
    if parts == ["fde", "system", "backup"]:
        serve_system_backup_drill(handler)
        return True
    if parts == ["fde", "system", "support-bundle"]:
        serve_system_support_bundle(handler, body)
        return True
    if parts == ["fde", "system", "verify-archive"]:
        serve_system_verify_archive(handler, body)
        return True
    if len(parts) == 5 and parts[:3] == ["fde", "system", "mcp-proposals"] and parts[4] == "decide":
        serve_mcp_proposal_decide(handler, urllib.parse.unquote(parts[3]), body)
        return True
    if parts == ["fde", "agents"]:
        serve_agent_register(handler, body)
        return True
    if parts == ["fde", "agents", "route"]:
        serve_agent_route(handler, body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "agents"] and parts[3] == "transition":
        serve_agent_transition(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "operators"] and parts[3] == "revoke":
        serve_operator_revoke(handler, urllib.parse.unquote(parts[2]))
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"]:
        eid = urllib.parse.unquote(parts[2])
        if parts[3] == "legal-hold":
            serve_legal_hold_update(handler, eid, body)
            return True
        if parts[3] == "extract-template":
            serve_template_extract(handler, eid, body)
            return True
        if parts[3] == "dispatch-plan":
            serve_engagement_dispatch_plan(handler, eid, body)
            return True
        if parts[3] == "trail-reviews":
            serve_trail_review_create(handler, eid, body)
            return True
    return False
