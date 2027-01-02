"""Client Portal HTTP 只读投影与 GET 路由子模块（v4.3.3 从 http_api.py 拆出）。

说明：
- 由 `v2/portal/http_api.py` 门面调用，动态经由 `api` 模块访问可注入配置（`smtp_ready` 等），
  确保测试 monkeypatch `http_api.*` 100% 生效；
- 严守 R2 命名红线（不含 `idempot`/`budget`/`audit` 标识符）。
"""

from __future__ import annotations

import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import approvals as portal_approvals
from . import auth as portal_auth
from . import change_requests as portal_cr
from . import http_support as portal_http_support
from . import snapshots as portal_snapshots
from . import store as portal_store
from . import uploads as portal_uploads
from .http_support import (
    HttpError,
    respond as _respond,
    send_json as _json,
)
from .models import Session
from v2.fde import external_receipts as fde_ext_receipts
from v2.fde import governance_tier as fde_gov_tier
from v2.fde import plugin_mount as fde_plugin_mount
from v2.fde import store as fde_store
from v2.fde import vendor_governance as fde_vendor_gov
from v2.fde.portal_events import select_lifecycle as _select_lifecycle

_ASCII_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]")

PREVIEW_MIME_BY_EXT: dict[str, tuple[str, str]] = {
    ".png": ("image/png", "image"),
    ".jpg": ("image/jpeg", "image"),
    ".jpeg": ("image/jpeg", "image"),
    ".webp": ("image/webp", "image"),
    ".txt": ("text/plain; charset=utf-8", "text"),
    ".md": ("text/markdown; charset=utf-8", "text"),
    ".markdown": ("text/markdown; charset=utf-8", "text"),
}
FORBIDDEN_PREVIEW_EXTS: frozenset[str] = frozenset({
    ".svg", ".html", ".htm", ".xhtml", ".xml", ".js", ".mjs", ".cjs",
    ".css", ".bat", ".cmd", ".ps1", ".exe", ".dll", ".sh",
})
MAX_IMAGE_PREVIEW_BYTES = 16 * 1024 * 1024
MAX_TEXT_PREVIEW_BYTES = 512 * 1024
_IMAGE_XSS_PREFIXES = (b"<svg", b"<?xml", b"<html", b"<!doctype", b"<script")


def _controlled_preview_roots(data_dir: Path, engagement_id: str) -> list[Path]:
    """返回允许客户成果预览的受控根目录白名单（绝不含其他项目的 engagement 目录）。"""
    base_data = Path(data_dir).resolve()
    eng_dir = fde_store.engagement_dir(base_data, engagement_id).resolve()
    roots: list[Path] = [eng_dir]
    for sub in ("assets", "deliverables"):
        cand = (base_data / sub).resolve()
        if cand.is_dir() and cand not in roots:
            roots.append(cand)
    for env_key in ("BANDI_EVIDENCE_ASSET_ROOTS", "BANDI_ALLOWED_WORKSPACES", "BANDI_ALLOWED_INTAKE_ROOTS"):
        raw = str(os.environ.get(env_key) or "").strip()
        if not raw:
            continue
        for piece in raw.split(os.pathsep):
            clean = piece.strip()
            if not clean:
                continue
            try:
                cand = Path(clean).resolve()
            except OSError:
                continue
            if cand.is_dir() and cand not in roots:
                roots.append(cand)
    return roots


def _is_within_dir(target: Path, parent: Path) -> bool:
    return target == parent or parent in target.parents


def resolve_client_evidence_file(
    data_dir: Path,
    engagement_id: str,
    raw_ref: str,
) -> tuple[Path, str, str]:
    """安全解析客户可见证据的本地成品文件：
    1. 拒绝空路径、空字节、URL 与含 `..` 穿越段；
    2. 真实解析路径（穿透符号链接）必须严格落在受控根目录内，且严禁落入 portal 私有目录或其它项目目录；
    3. 严格白名单 MIME（仅 png/jpg/webp/txt/md，明确拒绝 svg/html/脚本防 XSS）与大小上限。
    """
    ref = str(raw_ref or "").strip()
    if not ref or "\x00" in ref:
        raise HttpError(404, "preview_unavailable", "该成果未绑定可预览文件")
    low = ref.lower()
    if low.startswith(("http://", "https://", "file://", "javascript:", "data:")):
        raise HttpError(415, "unsupported_preview_type", "外部链接不支持服务端代理预览")
    raw_parts = [p for p in re.split(r"[/\\]+", ref) if p]
    if any(part == ".." for part in raw_parts):
        raise HttpError(403, "preview_path_forbidden", "成果路径包含非法穿越片段")

    base_data = Path(data_dir).resolve()
    eng_dir = fde_store.engagement_dir(base_data, engagement_id).resolve()
    portal_private = (eng_dir / "portal").resolve()
    engagements_root = (base_data / "fde" / "engagements").resolve()
    roots = _controlled_preview_roots(base_data, engagement_id)

    ref_path = Path(ref)
    candidate: Path | None = None
    if ref_path.is_absolute():
        candidate = ref_path
    else:
        for root in roots:
            probe = root / ref
            if probe.exists() or probe.is_symlink():
                candidate = probe
                break
        if candidate is None:
            ext_guess = ref_path.suffix.lower()
            if ext_guess in FORBIDDEN_PREVIEW_EXTS:
                raise HttpError(415, "unsupported_preview_type", "该文件类型禁止门户内联预览")
            raise HttpError(404, "preview_unavailable", "该成果文件在当前环境不可预览")

    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        ext_guess = candidate.suffix.lower()
        if ext_guess in FORBIDDEN_PREVIEW_EXTS:
            raise HttpError(415, "unsupported_preview_type", "该文件类型禁止门户内联预览")
        raise HttpError(404, "preview_unavailable", "该成果文件不存在或无法读取") from None

    if _is_within_dir(resolved, portal_private):
        raise HttpError(403, "preview_path_forbidden", "禁止预览门户私有目录文件")
    if _is_within_dir(resolved, engagements_root) and not _is_within_dir(resolved, eng_dir):
        raise HttpError(403, "preview_path_forbidden", "禁止跨项目预览其他交付成果")
    if not any(_is_within_dir(resolved, root) for root in roots):
        raise HttpError(403, "preview_path_forbidden", "交付成果路径超出受控目录范围")
    if not resolved.is_file():
        raise HttpError(404, "preview_unavailable", "目标路径不是可预览文件")

    ext = resolved.suffix.lower()
    if ext in FORBIDDEN_PREVIEW_EXTS or ext not in PREVIEW_MIME_BY_EXT:
        raise HttpError(415, "unsupported_preview_type", "仅支持图片（PNG/JPG/WebP）与纯文本/Markdown 预览")
    mime_type, preview_kind = PREVIEW_MIME_BY_EXT[ext]
    max_bytes = MAX_IMAGE_PREVIEW_BYTES if preview_kind == "image" else MAX_TEXT_PREVIEW_BYTES
    try:
        size = resolved.stat().st_size
    except OSError:
        raise HttpError(404, "preview_unavailable", "无法读取成果文件大小") from None
    if size <= 0 or size > max_bytes:
        raise HttpError(413, "preview_too_large", "成果文件为空或超出在线预览大小上限")
    return resolved, mime_type, preview_kind


def read_safe_evidence_preview(
    data_dir: Path,
    engagement_id: str,
    raw_ref: str,
) -> tuple[bytes, str, str, Path]:
    """读取并做防伪装内容核验后返回 (bytes, mime_type, preview_kind, resolved_path)。"""
    resolved, mime_type, preview_kind = resolve_client_evidence_file(data_dir, engagement_id, raw_ref)
    try:
        raw_bytes = resolved.read_bytes()
    except OSError:
        raise HttpError(404, "preview_unavailable", "读取成果文件失败") from None
    if preview_kind == "image":
        head = raw_bytes[:128].lstrip().lower()
        if any(head.startswith(prefix) for prefix in _IMAGE_XSS_PREFIXES):
            raise HttpError(415, "unsupported_preview_type", "检测到伪装脚本/SVG 内容，已拦截内联预览")
    return raw_bytes, mime_type, preview_kind, resolved


def _safe_display_title(raw_ref: str, fallback: str) -> str:
    cleaned = str(raw_ref or "").replace("\\", "/").strip().rstrip("/")
    name = cleaned.rsplit("/", 1)[-1] if cleaned else ""
    return name[:160] if name else fallback


def build_evidence_previews(
    data_dir: Path,
    engagement_id: str,
    evidence_items: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """为当前已发布快照内的客户可见证据构造顶层预览投影（不进快照哈希体、不泄露宿主机绝对路径）。"""
    out: dict[str, dict[str, Any]] = {}
    kind_labels = {
        "eval": "评测验证成果",
        "gate": "质量门禁检查",
        "shadow": "真实场景试跑结果",
        "runbook": "使用与交接手册",
        "training": "培训与演示记录",
        "report": "阶段交付成品",
    }
    for item in evidence_items:
        if not isinstance(item, Mapping):
            continue
        eid = str(item.get("evidence_id") or "").strip()
        if not eid:
            continue
        raw_ref = str(item.get("ref") or "")
        kind = str(item.get("kind") or "report")
        ac_ids = [str(x) for x in (item.get("ac_ids") or []) if x]
        title = _safe_display_title(raw_ref, eid)
        ac_prefix = f"对应 {'、'.join(ac_ids)} · " if ac_ids else ""
        base_summary = f"{ac_prefix}{kind_labels.get(kind, '客户交付成果')}"
        entry: dict[str, Any] = {
            "evidence_id": eid,
            "display_title": title,
            "summary_zh": base_summary,
            "preview_kind": "file",
            "preview_url": "",
            "mime_type": "",
            "byte_size": 0,
            "text_excerpt": "",
        }
        try:
            raw_bytes, mime_type, preview_kind, _resolved = read_safe_evidence_preview(data_dir, engagement_id, raw_ref)
            entry["preview_kind"] = preview_kind
            entry["mime_type"] = mime_type
            entry["byte_size"] = len(raw_bytes)
            entry["preview_url"] = f"/api/portal/evidence/{urllib.parse.quote(eid, safe='')}/preview"
            if preview_kind == "image":
                entry["summary_zh"] = f"{base_summary}（成品效果图，点击可放大查看）"
            elif preview_kind == "text":
                text_str = raw_bytes.decode("utf-8", errors="replace").strip()
                entry["text_excerpt"] = text_str[:1200]
                entry["summary_zh"] = f"{base_summary}（图文/文档说明，点击可展开阅读）"
        except HttpError:
            pass
        out[eid] = entry
    return out


def display_names(data_dir: Path, engagement_id: str) -> dict[str, str]:
    """email → 显示名（取该 Engagement 邀请里的 name）。"""
    names: dict[str, str] = {}
    for invite in portal_store.iter_invites(data_dir):
        if invite.engagement_id == engagement_id and invite.email and invite.name:
            names[invite.email] = invite.name
    return names


def approval_view(rec: Any, names: Mapping[str, str]) -> dict[str, Any] | None:
    """审批记录客户投影（不含内部字段，含 Part 11 签名含义与显示名）。"""
    if rec is None:
        return None
    data = rec if isinstance(rec, Mapping) else rec.as_dict()
    email = str(data.get("email") or "")
    display_name = str(data.get("signer_display_name") or "").strip() or names.get(email) or email.split("@", 1)[0]
    meaning = str(data.get("signature_meaning") or "").strip() or (
        "rejection" if str(data.get("decision") or "") == "rejected" else ""
    )
    view: dict[str, Any] = {
        "approval_id": str(data.get("approval_id") or ""),
        "kind": str(data.get("kind") or ""),
        "subject_id": str(data.get("subject_id") or ""),
        "step": str(data.get("step") or ""),
        "decision": str(data.get("decision") or ""),
        "approver": display_name,
        "at": str(data.get("created_at") or ""),
    }
    comment = str(data.get("comment") or "").strip()
    if comment:
        view["comment"] = comment
    if meaning:
        view["signature_meaning"] = meaning
    if str(data.get("signer_display_name") or "").strip():
        view["signer_display_name"] = str(data.get("signer_display_name") or "").strip()
    return view


def ac_status(
    records: list[Any],
    current_sha: str,
    names: Mapping[str, str],
    *,
    data_dir: Path | None = None,
    engagement_id: str = "",
    ac_id: str = "",
    current_snap: portal_snapshots.Snapshot | None = None,
    snap_cache: dict[str, portal_snapshots.Snapshot | None] | None = None,
) -> dict[str, Any]:
    """单个 AC 的状态：复用 readiness.resolve_ac_decision（D-043 细粒度指纹沿用，与 FDE 侧口径一致）。"""
    if data_dir is not None and engagement_id and ac_id and current_snap is not None:
        from . import readiness as portal_readiness

        res = portal_readiness.resolve_ac_decision(
            data_dir,
            engagement_id,
            ac_id,
            records,
            current_snap,
            snap_cache=snap_cache,
        )
        out: dict[str, Any] = {
            "state": res["state"],
            "current": bool(res["current"]),
            "latest": approval_view(res["latest"], names),
        }
        if res.get("inherited"):
            out["inherited"] = True
            out["inherited_from_snapshot"] = str(res.get("inherited_from_snapshot") or "")
        return out
    current = [r for r in records if r.snapshot_sha256 == current_sha]
    if current:
        last = current[-1]
        return {"state": last.decision, "current": True, "latest": approval_view(last, names)}
    if records:
        return {"state": "outdated", "current": False, "latest": approval_view(records[-1], names)}
    return {"state": "pending", "current": True, "latest": None}


def ac_statuses(
    data_dir: Path,
    engagement_id: str,
    current_sha: str,
    names: Mapping[str, str],
    *,
    current_snap: portal_snapshots.Snapshot | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    records = portal_approvals.list_approvals(data_dir, engagement_id, kind="ac")
    snap = current_snap if current_snap is not None else portal_snapshots.published_snapshot(data_dir, engagement_id)
    snap_cache: dict[str, portal_snapshots.Snapshot | None] = {}
    ac_ids = portal_snapshots.ac_ids_of(snap.payload) if snap is not None else []
    for ac_id in ac_ids:
        if not ac_id:
            continue
        out[ac_id] = ac_status(
            [r for r in records if r.subject_id == ac_id],
            current_sha,
            names,
            data_dir=data_dir,
            engagement_id=engagement_id,
            ac_id=ac_id,
            current_snap=snap,
            snap_cache=snap_cache,
        )
    return out


def go_live_view(
    data_dir: Path,
    engagement_id: str,
    current_sha: str,
    names: Mapping[str, str],
) -> dict[str, Any]:
    """Go-Live 视图（按当前已发布快照与历史双签记录推导状态）。"""
    history = portal_approvals.list_approvals(data_dir, engagement_id, kind="go_live", subject_id="go_live")
    if not current_sha and not history:
        return {
            "snapshot_sha256": "",
            "current": False,
            "state": "unpublished",
            "business": None,
            "risk": None,
            "approved_by": [],
        }
    shown_sha = current_sha
    if history and not any(r.snapshot_sha256 == current_sha for r in history):
        shown_sha = history[-1].snapshot_sha256
    raw = portal_approvals.go_live_status(
        data_dir,
        engagement_id=engagement_id,
        snapshot_sha256=shown_sha,
        current_sha256=current_sha,
    )
    return {
        "snapshot_sha256": raw["snapshot_sha256"],
        "current": raw["current"],
        "state": raw["state"],
        "governance_tier_mode": str(raw.get("governance_tier_mode") or "enterprise_strict"),
        "business": approval_view(raw["business"], names),
        "risk": approval_view(raw["risk"], names),
        "solo_owner": approval_view(raw.get("solo_owner"), names),
        "approved_by": [names.get(e) or e.split("@", 1)[0] for e in raw["approved_emails"]],
    }


def upload_view(up: Any) -> dict[str, Any]:
    """上传只给元数据；去掉内部存储名。"""
    data = up.as_dict()
    data.pop("stored_name", None)
    return data


def cr_client_view(cr: Any) -> dict[str, Any]:
    """变更单客户投影：剥离内部代草操作员/被代表人邮箱，严禁内部审计邮箱进入 /api/portal/*。"""
    data = cr.as_dict()
    was_drafted = bool(str(data.get("drafted_by_fde") or "").strip())
    data.pop("drafted_by_fde", None)
    data.pop("on_behalf_of_email", None)
    data.pop("drafted_by_actor", None)
    if was_drafted:
        data["submitted_by_email"] = "fde_drafted"
        data["assessed_by"] = "fde_team"
        data["drafted_by_fde"] = True
    return data


def build_engagement_view(api: Any, data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """组装当前 Engagement 的客户可见视图（仅来自已发布快照，绝不回退 live 数据）。"""
    try:
        shell = portal_snapshots.unpublished_payload(data_dir, engagement_id)
    except portal_snapshots.SnapshotError as exc:
        raise HttpError(404, "not_found", "Engagement 不存在") from exc
    snap = portal_snapshots.published_snapshot(data_dir, engagement_id)
    payload = snap.payload if snap is not None else shell
    current_sha = snap.sha256 if snap is not None else ""
    names = display_names(data_dir, engagement_id)
    eng_view = payload.get("engagement")
    eng_stage = eng_view.get("stage") if isinstance(eng_view, dict) else None
    try:
        tier_mode = str(fde_gov_tier.get_governance_tier(data_dir, engagement_id).get("mode") or "enterprise_strict")
    except Exception:  # noqa: BLE001
        tier_mode = "enterprise_strict"
    ev_list = payload.get("evidence") or []
    return {
        "snapshot_sha256": current_sha,
        "engagement": payload.get("engagement"),
        "ard": payload.get("ard"),
        "acceptance": payload.get("acceptance") or [],
        "evidence": ev_list,
        "packet": payload.get("packet"),
        "approvals": {
            "ac_statuses": ac_statuses(data_dir, engagement_id, current_sha, names, current_snap=snap),
            "go_live": go_live_view(data_dir, engagement_id, current_sha, names),
        },
        "change_requests": [cr_client_view(cr) for cr in portal_cr.list_change_requests(data_dir, engagement_id)],
        "uploads": [upload_view(up) for up in portal_uploads.list_uploads(data_dir, engagement_id)],
        "lifecycle": _select_lifecycle(
            data_dir, engagement_id, eng_stage if isinstance(eng_stage, str) else None
        )["selected"],
        "smtp_ready": api.smtp_ready(),
        "governance_tier_mode": tier_mode,
        "solo_signoff_allowed": tier_mode == "solo_fast",
        "evidence_previews": build_evidence_previews(data_dir, engagement_id, ev_list),
    }


def build_attestation_view(
    data_dir: Path,
    engagement_id: str,
    *,
    session_email: str = "",
    smtp_ready: bool = False,
) -> dict[str, Any]:
    """客户侧只读脱敏治理、能力包、环境真伪诚实披露与交付验真证明（独立于 /engagement 快照）。"""
    return portal_http_support.build_attestation_view(
        data_dir,
        engagement_id,
        portal_snapshots_mod=portal_snapshots,
        fde_plugin_mount_mod=fde_plugin_mount,
        fde_vendor_gov_mod=fde_vendor_gov,
        fde_ext_receipts_mod=fde_ext_receipts,
        session_email=session_email,
        smtp_ready=smtp_ready,
    )


def safe_download_name(name: str) -> tuple[str, str]:
    """返回 (ASCII 回退名, RFC5987 编码名)；去掉引号/控制字符/CRLF，杜绝响应头注入。"""
    cleaned = "".join(ch for ch in str(name or "") if ch.isprintable() and ch not in '"\\\r\n;')
    cleaned = cleaned.strip() or "download"
    ascii_name = _ASCII_SAFE_RE.sub("_", cleaned)[:150] or "download"
    if ascii_name.strip("._") == "":
        ascii_name = "download"
    encoded = urllib.parse.quote(cleaned, safe="")
    return ascii_name, encoded


def _route_session(api: Any, handler: Any, query: Mapping[str, list[str]]) -> None:
    data_dir = api._data_dir(handler)
    with portal_store.portal_process_lock(data_dir):
        session = api._authenticate(handler)
        api._check_engagement(session, api._query_engagement(query))
        new_csrf = portal_auth._new_token()
        session.csrf_token_hash = portal_auth.hash_token(new_csrf)
        portal_store.save_session(data_dir, session)
    _json(handler, 200, {"authenticated": True, "session": api.session_view(session), "csrf_token": new_csrf})


def _serve_download(api: Any, handler: Any, data_dir: Path, session: Session, upload_id: str) -> None:
    up = portal_uploads.load_upload(data_dir, session.engagement_id, upload_id)
    content = portal_uploads.read_upload_bytes(data_dir, session.engagement_id, up.upload_id)
    api._record(
        handler,
        "upload_downloaded",
        session=session,
        object_type="upload",
        object_id=up.upload_id,
        detail={
            "sha256": up.sha256,
            "original_filename": up.original_filename,
            "byte_size": up.byte_size,
            "content_type": up.content_type,
        },
        strict=True,
    )
    ascii_name, encoded = safe_download_name(up.original_filename)
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
    _respond(handler, 200, content, "application/octet-stream", [("Content-Disposition", disposition)])


def dispatch_get(api: Any, handler: Any, parts: list[str], query: Mapping[str, list[str]]) -> None:
    known = (
        parts == ["session"]
        or parts == ["engagement"]
        or parts == ["attestation"]
        or parts == ["exec-brief"]
        or (len(parts) == 2 and parts[0] == "prototypes")
        or (len(parts) == 3 and parts[0] == "evidence" and parts[2] == "preview")
        or (len(parts) in (2, 3) and parts[0] == "uploads")
    )
    if not known:
        if (
            parts
            in (
                ["auth", "redeem"],
                ["auth", "login"],
                ["auth", "activate-account"],
                ["auth", "logout"],
                ["change-requests"],
                ["approvals", "ac"],
                ["ac-approvals", "batch"],
                ["approvals", "go-live"],
                ["otp", "go-live"],
                ["uploads"],
            )
            or (len(parts) == 3 and parts[0] == "change-requests" and parts[2] == "decide")
            or (len(parts) == 3 and parts[0] == "milestones" and parts[2] == "decide")
        ):
            raise HttpError(405, "method_not_allowed", "该路由不支持 GET")
        raise HttpError(404, "not_found", "没有这个 Portal 路由")

    if parts == ["session"]:
        _route_session(api, handler, query)
        return

    session = api._authenticate(handler)
    api._check_engagement(session, api._query_engagement(query))
    data_dir = api._data_dir(handler)

    if parts == ["engagement"]:
        view = api.engagement_view(data_dir, session.engagement_id)
        api._record(
            handler,
            "engagement_viewed",
            session=session,
            object_type="engagement",
            object_id=session.engagement_id,
            detail={"snapshot_sha256": view["snapshot_sha256"]},
            strict=True,
        )
        _json(handler, 200, view)
        return
    if parts == ["attestation"]:
        att = build_attestation_view(
            data_dir,
            session.engagement_id,
            session_email=session.email,
            smtp_ready=bool(api.smtp_ready()),
        )
        api._record(
            handler,
            "attestation_viewed",
            session=session,
            object_type="engagement",
            object_id=session.engagement_id,
            detail={
                "plugin_status": att["plugin_mount"]["status"],
                "bundle_sha256": att["plugin_mount"]["active_bundle_sha256"][:16],
            },
            strict=True,
        )
        _json(handler, 200, att)
        return
    if parts == ["exec-brief"]:
        from v2.fde import exec_brief as fde_exec_brief

        res = fde_exec_brief.render_exec_brief_html(data_dir, session.engagement_id)
        api._record(
            handler,
            "exec_brief_viewed",
            session=session,
            object_type="engagement",
            object_id=session.engagement_id,
            detail={"body_sha256": res["body_sha256"][:16]},
        )
        ascii_name, encoded = safe_download_name(f"exec-brief-{session.engagement_id}.html")
        extra_hdrs = [
            ("Content-Security-Policy", fde_exec_brief.EXEC_BRIEF_CSP),
            ("Referrer-Policy", "no-referrer"),
        ]
        if str((query.get("download") or ["1"])[0] or "1").strip() != "0":
            extra_hdrs.append(
                ("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}")
            )
        _respond(handler, 200, res["html"].encode("utf-8"), "text/html; charset=utf-8", extra_hdrs)
        return
    if len(parts) == 2 and parts[0] == "prototypes":
        from . import prototypes as portal_prototypes

        pid = urllib.parse.unquote(parts[1])
        meta, raw_bytes = portal_prototypes.read_prototype_html(data_dir, session.engagement_id, pid)
        api._record(
            handler,
            "prototype_viewed",
            session=session,
            object_type="prototype",
            object_id=pid,
            detail={"sha256": str(meta.get("sha256") or "")[:16]},
        )
        _respond(
            handler,
            200,
            raw_bytes,
            "text/html; charset=utf-8",
            [
                ("Content-Security-Policy", portal_prototypes.SANDBOX_CSP_HEADER),
                ("Referrer-Policy", "no-referrer"),
            ],
        )
        return
    if len(parts) == 3 and parts[0] == "evidence" and parts[2] == "preview":
        ev_id = urllib.parse.unquote(parts[1])
        snap = portal_snapshots.published_snapshot(data_dir, session.engagement_id)
        if snap is None:
            raise HttpError(404, "evidence_not_found", "当前项目尚未发布客户可见快照")
        matched_ev = None
        for row in snap.payload.get("evidence") or []:
            if isinstance(row, Mapping) and str(row.get("evidence_id") or "") == ev_id:
                matched_ev = row
                break
        if matched_ev is None:
            raise HttpError(404, "evidence_not_found", "该交付成果不存在或未对客户公开")
        raw_bytes, mime_type, _kind, _resolved = read_safe_evidence_preview(
            data_dir,
            session.engagement_id,
            str(matched_ev.get("ref") or ""),
        )
        api._record(
            handler,
            "evidence_previewed",
            session=session,
            object_type="evidence",
            object_id=ev_id,
            detail={"mime_type": mime_type, "byte_size": len(raw_bytes)},
        )
        _respond(
            handler,
            200,
            raw_bytes,
            mime_type,
            [
                ("Content-Security-Policy", "default-src 'none'"),
                ("Referrer-Policy", "no-referrer"),
            ],
            cache=False,
        )
        return
    if len(parts) == 2:  # uploads/{id}
        up = portal_uploads.load_upload(data_dir, session.engagement_id, parts[1])
        api._record(
            handler,
            "upload_viewed",
            session=session,
            object_type="upload",
            object_id=up.upload_id,
            detail={"status": up.status},
            strict=True,
        )
        _json(handler, 200, {"upload": upload_view(up)})
        return
    if len(parts) == 3 and parts[2] == "download":
        _serve_download(api, handler, data_dir, session, parts[1])
        return
    raise HttpError(404, "not_found", "没有这个 Portal 路由")
