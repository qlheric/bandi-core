"""原生 FastAPI 系统运维、健康探针与流式二进制归档路由（v4.0 Wave 2）。

特性：
1. `/healthz`、`/readyz`、`/api/fde/system/ha-status`、`/api/fde/system/edge-status`、
   `/api/fde/system/preflight`、`/api/fde/system/index` 原生 FastAPI 零桥接直出；
2. `POST /api/fde/system/support-bundle` 支持 `?format=binary` 或 `Accept: application/zip`
   直出 64 KiB 分块二进制 ZIP 流（消除 Base64 33% 膨胀），默认保持 JSON Base64 100% 向后兼容；
3. `POST /api/fde/system/verify-archive` 支持原始二进制 `application/octet-stream`/`application/zip`
   与 `multipart/form-data` 64 KiB 分块流式落盘验真（峰值内存 < 2 MiB），同时 100% 兼容旧 JSON Base64。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, AsyncIterator
import zipfile

import anyio
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from v2.console import fde_routes_governance as fde_gov_routes
from v2.console import fde_routes_v25 as fde_v25_routes
from v2.fde import airgap_ops as fde_airgap_mod
from v2.fde import docling_bridge as fde_docling_mod
from v2.fde import edge_bridge as fde_edge_mod
from v2.fde import event_broker as fde_event_broker_mod
from v2.fde import http_app as fde_http_app
from v2.fde import index_cache as fde_index_cache_mod
from v2.fde import observability_lite as observability_mod
from v2.fde import otel_genai_metrics
from v2.fde import patch_sandbox as fde_patch_sandbox_mod
from v2.fde import preflight as fde_preflight_mod
from v2.fde import repository as fde_repo_mod
from v2.fde import team_auth as team_auth_mod
from v2.fde import wasm_sandbox as fde_wasm_mod
from v2.fde import worker_dag as fde_worker_dag_mod

from . import deps

STREAM_CHUNK_BYTES = 64 * 1024  # 64 KiB
MAX_SUPPORT_BUNDLE_BYTES = 8 * 1024 * 1024
MAX_VERIFY_ARCHIVE_BYTES = 12 * 1024 * 1024
MAX_VERIFY_ARCHIVE_JSON_BYTES = 17 * 1024 * 1024

router = APIRouter(tags=["fde-ops"])


def _safe_archive_filename(raw: str, default: str = "archive.zip") -> str:
    base = str(raw or "").replace("\\", "/").split("/")[-1].strip()
    cleaned = "".join(ch for ch in base if ch.isalnum() or ch in "._- ")
    cleaned = cleaned.strip().strip(".")
    return (cleaned[:120] or default)


@router.get("/healthz", summary="K8s Liveness 探针（零 DB 阻塞）")
async def healthz_route(request: Request) -> Response:
    payload = observability_mod.build_healthz_payload(
        service="bandi-fde-server",
        build=fde_http_app.FDE_SERVER_BUILD,
    )
    return deps.fde_json_response(request, 200, payload)


@router.get("/readyz", summary="K8s Readiness 探针（检测排空态与存储可用性）")
async def readyz_route(request: Request) -> Response:
    app = deps.get_fde_app(request)
    rt = deps.get_runtime_state(request)
    code, payload = await anyio.to_thread.run_sync(
        lambda: observability_mod.build_readyz_payload(
            Path(app.data_dir),
            portal_only=False,
            service="bandi-fde-server",
            draining=bool(getattr(rt, "draining", False)),
        )
    )
    return deps.fde_json_response(request, code, payload)


@router.get(
    "/api/fde/system/edge-status",
    summary="查询 Rust 边缘引擎、WASM 沙箱与 Docling 状态",
)
async def edge_status_route(
    request: Request,
    _actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    payload = await anyio.to_thread.run_sync(
        lambda: {
            "edge": fde_edge_mod.edge_status(),
            "wasm_sandbox": fde_wasm_mod.sandbox_status(),
            "docling": fde_docling_mod.docling_status(),
        }
    )
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/api/fde/system/ha-status",
    summary="查询 Active-Active HA 存储、事件总线、防注入遥测、WASM 与宿主机体检状态",
)
async def ha_status_route(
    request: Request,
    _actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    app = deps.get_fde_app(request)
    data_dir = Path(app.data_dir)

    def _collect() -> dict[str, Any]:
        storage_info = fde_repo_mod.storage_backend_status(data_dir)
        edge_info = fde_edge_mod.edge_status()
        broker = fde_event_broker_mod.get_event_broker(data_dir)
        return {
            "storage": storage_info,
            "ha_domain_coverage": storage_info.get("ha_domain_coverage"),
            "event_broker": broker.status(),
            "distributed_worker": fde_worker_dag_mod.build_distributed_worker_status(
                data_dir, getattr(app, "_worker_runtime", None)
            ),
            "injection_guard": {
                **otel_genai_metrics.METRICS.injection_guard_summary(),
                "edge_engine": edge_info.get("engine", "python_fallback"),
                "scan_injection_available": "scan-injection" in (edge_info.get("capabilities") or []),
            },
            "wasm_sandbox": fde_wasm_mod.sandbox_status(),
            "patch_docker_verifier": fde_patch_sandbox_mod.patch_docker_verifier_status(),
            "edge_doctor": fde_v25_routes._cached_edge_doctor(),
        }

    payload = await anyio.to_thread.run_sync(_collect)
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/api/fde/system/index",
    summary="查询 D-031 可丢弃只读索引状态与文件真源一致性",
)
async def index_status_route(
    request: Request,
    _actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    app = deps.get_fde_app(request)
    data_dir = Path(app.data_dir)
    payload = await anyio.to_thread.run_sync(
        lambda: {
            "index_status": fde_index_cache_mod.index_status(data_dir),
            "parity": fde_index_cache_mod.verify_index_parity(data_dir),
        }
    )
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/api/fde/system/preflight",
    summary="一键交付与私有化安全预检（仅 fde_lead / tenant_admin）",
)
async def preflight_route(
    request: Request,
    engagement_id: str = Query(default=""),
    strict: str = Query(default=""),
    probe_local: str = Query(default=""),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not actor.can_emergency_lead:
        return deps.fde_error_response(request, 403, "forbidden", "仅 fde_lead / tenant_admin 可运行系统交付预检")
    eid = engagement_id.strip()
    if eid and not actor.allows_engagement(eid):
        return deps.fde_error_response(
            request,
            403,
            "engagement_scope_forbidden",
            f"当前操作员无权预检该 Engagement：{eid}",
        )
    strict_mode = strict.strip().lower() in ("1", "true", "yes", "on")
    probe_flag = probe_local.strip().lower() in ("1", "true", "yes", "on")
    scopes = list(actor.engagement_scopes) if actor.engagement_scopes else None
    app = deps.get_fde_app(request)
    repo_root = Path(getattr(app, "repo_root", Path(__file__).resolve().parents[3]))
    report = await anyio.to_thread.run_sync(
        lambda: fde_preflight_mod.run_preflight(
            repo_root,
            Path(app.data_dir),
            engagement_id=eid,
            strict_privatization=strict_mode,
            allowed_engagements=scopes,
            probe_local_llm=probe_flag,
        )
    )
    return deps.fde_json_response(request, 200, {"preflight": report})


@router.post(
    "/api/fde/system/support-bundle",
    summary="生成脱敏排障支持包（支持 ?format=binary 或 Accept: application/zip 流式二进制直出，兼容 JSON Base64）",
)
async def support_bundle_route(
    request: Request,
    format: str = Query(default=""),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    app = deps.get_fde_app(request)
    action = "fde.system.support_bundle"
    if not actor.can_emergency_lead:
        await anyio.to_thread.run_sync(
            lambda: app.get_write_log().append(
                action,
                actor=actor.actor_label,
                target={"scope": "system"},
                result=deps._WRITE_LOG_MODULE.RESULT_DENIED,
                error="lead_role_required",
            )
        )
        return deps.fde_error_response(request, 403, "forbidden", "仅 fde_lead / tenant_admin 可导出脱敏诊断支持包")

    data = await deps.read_json_body_bounded(request, max_bytes=256 * 1024)
    fmt = format.strip().lower()
    accept_hdr = str(request.headers.get("accept") or "").lower()
    want_binary = fmt == "binary" or (
        "application/zip" in accept_hdr and "application/json" not in accept_hdr and fmt != "json"
    )

    started = time.monotonic()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    filename = f"bandi-support-{stamp}.zip"
    airgap_flag = bool(
        data.get("airgap")
        if "airgap" in data
        else str(os.environ.get("BANDI_AIRGAP_MODE", "") or "").strip().lower() in ("1", "true", "yes", "on")
    )
    sign_requested = bool(data.get("sign", True))
    hmac_env = fde_edge_mod.SUPPORT_BUNDLE_HMAC_KEY_ENV if sign_requested else ""
    tmp_dir = Path(tempfile.mkdtemp(prefix="bandi-sb-api-"))
    out_zip = tmp_dir / filename

    def _build() -> tuple[str, dict[str, Any], int]:
        entry_id = app.get_write_log().append(
            action,
            actor=actor.actor_label,
            target={"scope": "system", "format": "binary" if want_binary else "json"},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            summary = fde_edge_mod.build_edge_support_bundle(
                Path(app.data_dir),
                out_zip,
                airgap=airgap_flag,
                hmac_key_env=hmac_env,
            )
            zip_size = out_zip.stat().st_size
            return entry_id, summary, zip_size
        except OSError:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", "io_error")
            raise

    try:
        entry_id, summary, zip_size = await anyio.to_thread.run_sync(_build)
    except OSError:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return deps.fde_error_response(request, 500, "io_error", "生成支持包失败")

    if zip_size > MAX_SUPPORT_BUNDLE_BYTES:
        await anyio.to_thread.run_sync(
            lambda: deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", "bundle_too_large")
        )
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return deps.fde_error_response(request, 413, "bundle_too_large", "支持包超出 8 MiB 下载上限")

    await anyio.to_thread.run_sync(
        lambda: deps.finish_write_log_sync(
            app,
            entry_id,
            action,
            actor,
            started,
            deps._WRITE_LOG_MODULE.RESULT_OK,
            None,
            after={
                "filename": filename,
                "engine": summary.get("engine"),
                "signed": bool(summary.get("signed")),
                "format": "binary" if want_binary else "json",
            },
        )
    )

    if want_binary:
        meta_hdr = json.dumps(
            {
                "filename": filename,
                "engine": summary.get("engine"),
                "signed": bool(summary.get("signed")),
                "sha256": summary.get("bundle_sha256") or summary.get("sha256") or "",
                "bytes": zip_size,
            },
            ensure_ascii=True,
            separators=(",", ":"),
        )
        deps.record_http_metric(request, 200)
        hdrs = deps.security_headers(
            request,
            extra_headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Length": str(zip_size),
                "X-Support-Bundle-Meta": meta_hdr,
            },
        )

        async def _stream_zip() -> AsyncIterator[bytes]:
            try:
                with out_zip.open("rb") as fh:
                    while True:
                        chunk = fh.read(STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        yield chunk
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        return StreamingResponse(_stream_zip(), status_code=200, media_type="application/zip", headers=hdrs)

    try:
        raw_bytes = await anyio.to_thread.run_sync(out_zip.read_bytes)
        b64 = base64.b64encode(raw_bytes).decode("ascii")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return deps.fde_json_response(
        request,
        200,
        {
            "filename": filename,
            "support_bundle": summary,
            "content_base64": b64,
        },
    )


@router.post(
    "/api/fde/system/verify-archive",
    summary="离线验真合规包/气隙包/HA备份 ZIP（支持原始二进制流、Multipart 与旧 JSON Base64）",
)
async def verify_archive_route(
    request: Request,
    filename_q: str = Query(default="", alias="filename"),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    app = deps.get_fde_app(request)
    action = "fde.system.verify_archive"
    if not actor.can_emergency_lead:
        await anyio.to_thread.run_sync(
            lambda: app.get_write_log().append(
                action,
                actor=actor.actor_label,
                target={"filename": _safe_archive_filename(filename_q)},
                result=deps._WRITE_LOG_MODULE.RESULT_DENIED,
                error="lead_role_required",
            )
        )
        return deps.fde_error_response(request, 403, "forbidden", "仅 fde_lead / tenant_admin 可执行离线归档验真")

    ctype = str(request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    is_raw_binary = ctype in ("application/octet-stream", "application/zip", "application/x-zip-compressed")
    is_multipart = ctype == "multipart/form-data"

    tmp_dir = Path(tempfile.mkdtemp(prefix="bandi-verify-api-"))
    tmp_zip = tmp_dir / "upload.zip"
    filename = _safe_archive_filename(
        filename_q or str(request.headers.get("x-archive-filename") or ""),
        default="archive.zip",
    )
    total_bytes = 0
    semaphore_acquired = False

    try:
        if is_raw_binary:
            raw_cl = str(request.headers.get("content-length") or "").strip()
            if raw_cl:
                try:
                    if int(raw_cl) > MAX_VERIFY_ARCHIVE_BYTES:
                        return deps.fde_error_response(
                            request, 413, "payload_too_large", "待验真归档大小必须在 1 字节至 12 MiB 之间"
                        )
                except ValueError:
                    pass
            with tmp_zip.open("wb") as fh:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > MAX_VERIFY_ARCHIVE_BYTES:
                        return deps.fde_error_response(
                            request, 413, "payload_too_large", "待验真归档大小必须在 1 字节至 12 MiB 之间"
                        )
                    fh.write(chunk)
            if total_bytes <= 0:
                return deps.fde_error_response(request, 400, "invalid", "归档内容不能为空")
        elif is_multipart:
            form = await request.form()
            up_file = form.get("file")
            if up_file is None or not hasattr(up_file, "read"):
                return deps.fde_error_response(request, 400, "invalid", "缺少 multipart 文件字段 file")
            form_fname = str(form.get("filename") or getattr(up_file, "filename", "") or "").strip()
            if form_fname:
                filename = _safe_archive_filename(form_fname, default=filename)
            with tmp_zip.open("wb") as fh:
                while True:
                    chunk = await up_file.read(STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_VERIFY_ARCHIVE_BYTES:
                        return deps.fde_error_response(
                            request, 413, "payload_too_large", "待验真归档大小必须在 1 字节至 12 MiB 之间"
                        )
                    fh.write(chunk)
            if total_bytes <= 0:
                return deps.fde_error_response(request, 400, "invalid", "归档内容不能为空")
        else:
            data = await deps.read_json_body_bounded(request, max_bytes=MAX_VERIFY_ARCHIVE_JSON_BYTES)
            if data.get("filename"):
                filename = _safe_archive_filename(str(data.get("filename")), default=filename)
            raw_b64 = str(data.get("content_base64") or "").strip()
            if not raw_b64:
                return deps.fde_error_response(request, 400, "invalid", "缺少 content_base64 归档内容")
            try:
                raw_bytes = base64.b64decode(raw_b64.encode("ascii"), validate=True)
            except (ValueError, UnicodeEncodeError):
                return deps.fde_error_response(request, 400, "invalid_base64", "归档内容不是合法 Base64")
            total_bytes = len(raw_bytes)
            if not raw_bytes or total_bytes > MAX_VERIFY_ARCHIVE_BYTES:
                return deps.fde_error_response(
                    request, 413, "payload_too_large", "待验真归档大小必须在 1 字节至 12 MiB 之间"
                )
            await anyio.to_thread.run_sync(lambda: tmp_zip.write_bytes(raw_bytes))

        semaphore_acquired = fde_gov_routes._VERIFY_ARCHIVE_SEMAPHORE.acquire(blocking=False)
        if not semaphore_acquired:
            await anyio.to_thread.run_sync(
                lambda: app.get_write_log().append(
                    action,
                    actor=actor.actor_label,
                    target={"filename": filename},
                    result=deps._WRITE_LOG_MODULE.RESULT_ERROR,
                    error="verify_busy",
                )
            )
            return deps.fde_error_response(request, 429, "busy", "当前离线归档验真并发已达上限，请稍后重试")

        started = time.monotonic()

        def _verify_sync() -> dict[str, Any]:
            entry_id = app.get_write_log().append(
                action,
                actor=actor.actor_label,
                target={"filename": filename, "bytes": total_bytes},
                result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
            )
            try:
                with zipfile.ZipFile(tmp_zip, "r") as zf:
                    names = set(zf.namelist())
            except (zipfile.BadZipFile, NotImplementedError, OSError):
                deps.finish_write_log_sync(
                    app,
                    entry_id,
                    action,
                    actor,
                    started,
                    deps._WRITE_LOG_MODULE.RESULT_OK,
                    None,
                    after={"kind": "invalid_zip", "valid": False},
                )
                return {
                    "filename": filename,
                    "kind": "invalid_zip",
                    "verification": {"ok": False, "valid": False, "code": "corrupt", "error": "文件不是合法 ZIP 归档"},
                }

            if fde_airgap_mod.BACKUP_MANIFEST in names:
                kind = "backup"
                verdict = fde_edge_mod.verify_backup_archive(tmp_zip)
            elif fde_airgap_mod.AIRGAP_MANIFEST in names:
                kind = "airgap"
                try:
                    verdict = {
                        "ok": True,
                        "valid": True,
                        "engine": "python_airgap",
                        **fde_airgap_mod.verify_airgap_bundle(tmp_zip),
                    }
                except fde_airgap_mod.AirgapOpsError as exc:
                    verdict = {
                        "ok": False,
                        "valid": False,
                        "engine": "python_airgap",
                        "code": exc.code,
                        "error": str(exc),
                    }
            else:
                kind = "compliance_pack"
                verdict = fde_edge_mod.verify_compliance_bundle(tmp_zip)

            deps.finish_write_log_sync(
                app,
                entry_id,
                action,
                actor,
                started,
                deps._WRITE_LOG_MODULE.RESULT_OK,
                None,
                after={"filename": filename, "kind": kind, "valid": bool(verdict.get("valid", verdict.get("ok")))},
            )
            return {
                "filename": filename,
                "kind": kind,
                "verification": verdict,
            }

        res_payload = await anyio.to_thread.run_sync(_verify_sync)
        return deps.fde_json_response(request, 200, res_payload)
    finally:
        if semaphore_acquired:
            fde_gov_routes._VERIFY_ARCHIVE_SEMAPHORE.release()
        shutil.rmtree(tmp_dir, ignore_errors=True)


__all__ = ["router"]
