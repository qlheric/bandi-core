"""零公网离线验收包（.bandi-review.zip）导出与防篡改签收回执（.bandi-receipt.json）回导入账引擎（v4.10.0）。

设计边界：
- 仅导出当前已发布不可变快照白名单内的客户可见内容与通过路径囚禁/MIME 白名单校验的成品文件；
- 绝不修改 `snapshots.py` 5 键快照结构与哈希算法；
- 验收包与回执均采用规范 JSON（UTF-8、键排序、无空白）计算 64 位 SHA-256 防篡改摘要；
- 导入回执时强校验 `receipt_sha256`、`engagement_id`、`snapshot_sha256`（漂移即 409 `snapshot_stale`）
  与受邀 `client_approver` 身份（防冒名/越权），校验通过后在同一进程锁下原子落盘 AC 审批与（`solo_fast` 下）单人终验记录；
- 严守 R2 命名红线（不含 `idempot`/`budget`/`audit` 标识符）。
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from v2.fde import governance_tier as fde_gov_tier
from v2.fde import store as fde_store

from . import approvals as portal_approvals
from . import http_read as portal_http_read
from . import notifier as portal_notifier
from . import readiness as portal_readiness
from . import snapshots as portal_snapshots
from . import store as portal_store
from .models import PortalError

OFFLINE_PACK_SCHEMA = "bandi-review-pack/1.0"
OFFLINE_RECEIPT_SCHEMA = "bandi-review-receipt/1.0"
MAX_PACK_ASSET_BYTES = 16 * 1024 * 1024
MAX_PACK_TOTAL_BYTES = 80 * 1024 * 1024

_SAFE_ASSET_RE = re.compile(r"[^A-Za-z0-9._-]")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class OfflineReviewPackError(PortalError):
    """离线验收包或回执校验/导入失败（unpublished / pack_tampered / receipt_tampered /
    engagement_mismatch / signer_forbidden / invalid）。"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json_bytes(obj: Mapping[str, Any]) -> bytes:
    return portal_snapshots.canonical_json(dict(obj)).encode("utf-8")


def _safe_asset_filename(evidence_id: str, ext: str) -> str:
    stem = _SAFE_ASSET_RE.sub("_", str(evidence_id or "asset"))[:80].strip("._") or "asset"
    clean_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
    return f"{stem}{clean_ext}"


def compute_manifest_body_sha256(manifest: Mapping[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k != "manifest_body_sha256"}
    return _sha256_bytes(_canonical_json_bytes(body))


def compute_receipt_sha256(receipt: Mapping[str, Any]) -> str:
    """计算离线签收回执防篡改摘要（覆盖除 receipt_sha256 外全部字段的规范 JSON SHA-256）。"""
    body = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    return _sha256_bytes(_canonical_json_bytes(body))


def build_signed_receipt_payload(
    *,
    engagement_id: str,
    snapshot_sha256: str,
    signer_email: str,
    signer_name: str,
    governance_tier_mode: str,
    ac_decisions: list[dict[str, Any]],
    final_signoff: dict[str, Any] | None = None,
    honesty_gaps_acknowledged: bool = False,
    signed_at: str = "",
) -> dict[str, Any]:
    """构造带 64 位防篡改摘要的离线签收回执对象（便于测试与离线导出工具复用）。"""
    payload: dict[str, Any] = {
        "schema_version": OFFLINE_RECEIPT_SCHEMA,
        "engagement_id": str(engagement_id or "").strip(),
        "snapshot_sha256": str(snapshot_sha256 or "").strip().lower(),
        "signer_email": str(signer_email or "").strip().lower(),
        "signer_name": str(signer_name or "").strip(),
        "governance_tier_mode": str(governance_tier_mode or "enterprise_strict").strip(),
        "ac_decisions": list(ac_decisions),
        "final_signoff": final_signoff,
        "honesty_gaps_acknowledged": bool(honesty_gaps_acknowledged),
        "signed_at": str(signed_at or _now_iso()),
    }
    payload["receipt_sha256"] = compute_receipt_sha256(payload)
    return payload


class _OfflineApiStub:
    @staticmethod
    def smtp_ready() -> bool:
        return False


def export_offline_review_pack(
    data_dir: Path,
    engagement_id: str,
    *,
    out_path: Path | None = None,
    exported_by: str = "fde@local",
) -> dict[str, Any]:
    """导出零公网离线验收包（.bandi-review.zip）。

    包含：
    - `manifest.json`：项目编号、快照哈希、治理档位、全文件 SHA-256 清单与清单体摘要；
    - `portal-view.json`：与在线门户同构的白名单视图（成品预览 URL 改写为包内相对路径）；
    - `attestation.json`：脱敏环境诚实披露与条款/里程碑只读视图；
    - `assets/*`：当前已发布快照内通过路径囚禁与安全 MIME 白名单校验的客户可见成品文件。
    """
    data_dir = Path(data_dir)
    snap = portal_snapshots.published_snapshot(data_dir, engagement_id)
    if snap is None:
        raise OfflineReviewPackError("unpublished", "请先发布客户门户快照后再导出离线验收包")

    view = portal_http_read.build_engagement_view(_OfflineApiStub(), data_dir, engagement_id)
    attestation = portal_http_read.build_attestation_view(
        data_dir,
        engagement_id,
        session_email="",
        smtp_ready=False,
    )

    try:
        tier_mode = str(fde_gov_tier.get_governance_tier(data_dir, engagement_id).get("mode") or "enterprise_strict")
    except Exception:  # noqa: BLE001
        tier_mode = "enterprise_strict"

    # 仅打包当前已发布快照中通过安全校验的客户可见成品文件
    asset_entries: list[tuple[str, bytes, str]] = []
    total_asset_bytes = 0
    used_asset_names: set[str] = set()
    previews = dict(view.get("evidence_previews") or {})
    for ev in snap.payload.get("evidence") or []:
        if not isinstance(ev, Mapping):
            continue
        ev_id = str(ev.get("evidence_id") or "").strip()
        raw_ref = str(ev.get("ref") or "").strip()
        if not ev_id or not raw_ref:
            continue
        try:
            raw_bytes, mime_type, _kind, resolved = portal_http_read.read_safe_evidence_preview(
                data_dir, engagement_id, raw_ref
            )
        except portal_http_read.HttpError:
            continue
        if len(raw_bytes) > MAX_PACK_ASSET_BYTES or total_asset_bytes + len(raw_bytes) > MAX_PACK_TOTAL_BYTES:
            continue
        base_name = _safe_asset_filename(ev_id, resolved.suffix)
        candidate_name = base_name
        idx = 2
        while candidate_name in used_asset_names:
            stem, ext = Path(base_name).stem, Path(base_name).suffix
            candidate_name = f"{stem}_{idx}{ext}"
            idx += 1
        used_asset_names.add(candidate_name)
        rel_path = f"assets/{candidate_name}"
        asset_entries.append((rel_path, raw_bytes, mime_type))
        total_asset_bytes += len(raw_bytes)
        if ev_id in previews and isinstance(previews[ev_id], dict):
            updated = dict(previews[ev_id])
            updated["preview_url"] = rel_path
            updated["offline_asset_path"] = rel_path
            previews[ev_id] = updated

    view["evidence_previews"] = previews

    # 离线包携带本项目有效的可拍板审批人白名单摘要（仅显示名与邮箱，不含任何令牌或哈希）
    eligible_approvers: list[dict[str, str]] = []
    seen_emails: set[str] = set()
    for inv in portal_store.iter_invites(data_dir):
        if inv.engagement_id != engagement_id or inv.revoked_at:
            continue
        if inv.role != portal_approvals.APPROVER_ROLE:
            continue
        em = str(inv.email or "").strip().lower()
        if em and em not in seen_emails:
            seen_emails.add(em)
            eligible_approvers.append(
                {
                    "email": em,
                    "name": str(inv.name or em.split("@", 1)[0]),
                    "approval_role": str(inv.approval_role or ""),
                }
            )
    view["offline_approvers"] = eligible_approvers

    portal_view_bytes = json.dumps(view, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    attestation_bytes = json.dumps(attestation, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")

    files_meta: list[dict[str, Any]] = [
        {
            "path": "portal-view.json",
            "sha256": _sha256_bytes(portal_view_bytes),
            "bytes": len(portal_view_bytes),
            "mime_type": "application/json",
        },
        {
            "path": "attestation.json",
            "sha256": _sha256_bytes(attestation_bytes),
            "bytes": len(attestation_bytes),
            "mime_type": "application/json",
        },
    ]
    for rel_path, raw_bytes, mime_type in asset_entries:
        files_meta.append(
            {
                "path": rel_path,
                "sha256": _sha256_bytes(raw_bytes),
                "bytes": len(raw_bytes),
                "mime_type": mime_type,
            }
        )

    manifest: dict[str, Any] = {
        "schema_version": OFFLINE_PACK_SCHEMA,
        "engagement_id": engagement_id,
        "snapshot_sha256": snap.sha256,
        "governance_tier_mode": tier_mode,
        "exported_at": _now_iso(),
        "exported_by": str(exported_by or "fde@local")[:120],
        "files": files_meta,
    }
    manifest["manifest_body_sha256"] = compute_manifest_body_sha256(manifest)
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")

    buf = io.BytesIO()
    fixed_dt = (2027, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        def _put(arcname: str, data: bytes) -> None:
            zi = zipfile.ZipInfo(filename=arcname, date_time=fixed_dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, data)

        _put("manifest.json", manifest_bytes)
        _put("portal-view.json", portal_view_bytes)
        _put("attestation.json", attestation_bytes)
        for rel_path, raw_bytes, _mime in asset_entries:
            _put(rel_path, raw_bytes)

    zip_bytes = buf.getvalue()
    zip_sha = _sha256_bytes(zip_bytes)
    safe_eid = _SAFE_ASSET_RE.sub("_", engagement_id)[:80] or "engagement"
    filename = f"{safe_eid}-{snap.sha256[:8]}.bandi-review.zip"

    saved_path = ""
    if out_path is not None:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zip_bytes)
        saved_path = str(target.resolve())

    return {
        "ok": True,
        "schema_version": OFFLINE_PACK_SCHEMA,
        "engagement_id": engagement_id,
        "snapshot_sha256": snap.sha256,
        "governance_tier_mode": tier_mode,
        "filename": filename,
        "saved_path": saved_path,
        "zip_sha256": zip_sha,
        "byte_size": len(zip_bytes),
        "file_count": len(files_meta) + 1,
        "asset_count": len(asset_entries),
        "manifest": manifest,
        "zip_bytes": zip_bytes,
    }


def _safe_zip_member(name: str) -> bool:
    if not name or name.startswith(("/", "\\")) or "\x00" in name:
        return False
    parts = [p for p in re.split(r"[/\\]+", name) if p]
    return not any(p in ("..", ".") for p in parts)


def verify_offline_review_pack(zip_source: Path | bytes) -> dict[str, Any]:
    """严格离线验真 `.bandi-review.zip`（防路径穿越、清单哈希校验与全文件 SHA-256 校验）。"""
    try:
        raw_zip = Path(zip_source).read_bytes() if isinstance(zip_source, (str, Path)) else bytes(zip_source)
    except OSError as exc:
        raise OfflineReviewPackError("invalid", f"无法读取验收包：{exc}") from exc

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip), "r")
    except zipfile.BadZipFile as exc:
        raise OfflineReviewPackError("pack_tampered", "验收包不是有效的 ZIP 文件") from exc

    with zf:
        names = zf.namelist()
        for nm in names:
            if not _safe_zip_member(nm):
                raise OfflineReviewPackError("pack_tampered", f"验收包包含非法路径条目：{nm}")
        if "manifest.json" not in names:
            raise OfflineReviewPackError("pack_tampered", "验收包缺少 manifest.json")
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise OfflineReviewPackError("pack_tampered", "manifest.json 解析失败") from exc
        if not isinstance(manifest, dict) or manifest.get("schema_version") != OFFLINE_PACK_SCHEMA:
            raise OfflineReviewPackError("pack_tampered", "manifest.json 协议版本不合法")
        claimed_body_sha = str(manifest.get("manifest_body_sha256") or "").strip().lower()
        if not _SHA256_RE.match(claimed_body_sha) or claimed_body_sha != compute_manifest_body_sha256(manifest):
            raise OfflineReviewPackError("pack_tampered", "manifest.json 防篡改摘要校验失败")

        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise OfflineReviewPackError("pack_tampered", "manifest.json 缺少文件清单")
        listed_paths: set[str] = set()
        for entry in files:
            if not isinstance(entry, dict):
                raise OfflineReviewPackError("pack_tampered", "清单条目格式非法")
            rel = str(entry.get("path") or "")
            expected_sha = str(entry.get("sha256") or "").strip().lower()
            expected_bytes = entry.get("bytes")
            if not _safe_zip_member(rel) or rel not in names or not _SHA256_RE.match(expected_sha):
                raise OfflineReviewPackError("pack_tampered", f"验收包缺少或损坏文件：{rel}")
            data = zf.read(rel)
            if len(data) != expected_bytes or _sha256_bytes(data) != expected_sha:
                raise OfflineReviewPackError("pack_tampered", f"验收包文件校验失败（疑似被篡改）：{rel}")
            listed_paths.add(rel)

        # 拒绝 manifest 清单之外的夹带文件
        extra_members = set(names) - listed_paths - {"manifest.json"}
        if extra_members:
            raise OfflineReviewPackError("pack_tampered", f"验收包包含未登记条目：{sorted(extra_members)[0]}")

        try:
            portal_view = json.loads(zf.read("portal-view.json").decode("utf-8"))
        except (KeyError, ValueError, UnicodeDecodeError) as exc:
            raise OfflineReviewPackError("pack_tampered", "portal-view.json 缺失或损坏") from exc
        if str(portal_view.get("snapshot_sha256") or "") != str(manifest.get("snapshot_sha256") or ""):
            raise OfflineReviewPackError("pack_tampered", "portal-view.json 快照指纹与清单不一致")
        eng_obj = portal_view.get("engagement") or {}
        if str(eng_obj.get("engagement_id") or "") != str(manifest.get("engagement_id") or ""):
            raise OfflineReviewPackError("pack_tampered", "portal-view.json 项目编号与清单不一致")

    return {
        "ok": True,
        "engagement_id": str(manifest["engagement_id"]),
        "snapshot_sha256": str(manifest["snapshot_sha256"]),
        "governance_tier_mode": str(manifest.get("governance_tier_mode") or "enterprise_strict"),
        "file_count": len(listed_paths) + 1,
        "manifest": manifest,
    }


def _find_eligible_approver_invite(data_dir: Path, engagement_id: str, email: str) -> Any | None:
    clean_email = str(email or "").strip().lower()
    if not clean_email:
        return None
    matched = None
    for inv in portal_store.iter_invites(data_dir):
        if inv.engagement_id != engagement_id or inv.revoked_at:
            continue
        if str(inv.email or "").strip().lower() == clean_email and inv.role == portal_approvals.APPROVER_ROLE:
            matched = inv
    return matched


def _store_receipt_copy(data_dir: Path, engagement_id: str, receipt_sha: str, receipt_obj: Mapping[str, Any]) -> str:
    eng_dir = fde_store.engagement_dir(data_dir, engagement_id)
    folder = eng_dir / "portal" / "offline-receipts"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"rcpt_{receipt_sha[:16]}.json"
    if not target.exists():
        portal_store._write_json(target, dict(receipt_obj))
    return target.name


def import_offline_review_receipt(
    data_dir: Path,
    engagement_id: str,
    receipt_source: Mapping[str, Any] | Path | bytes | str,
    *,
    imported_by: str = "fde@local",
) -> dict[str, Any]:
    """校验并原子入账客户离线签收回执（.bandi-receipt.json）。

    防篡改与一致性门禁：
    1. 重算 `receipt_sha256` 校验整包完整性（篡改 1 字节即 fail-closed 409 `receipt_tampered`）；
    2. 校验 `engagement_id` 与当前项目一致，且 `snapshot_sha256` 与当前已发布快照逐字节一致（漂移即 409 `snapshot_stale`）；
    3. 校验 `signer_email` 为本项目有效且未撤销的 `client_approver` 邀请（非审批人或冒名即 403 `signer_forbidden`）；
    4. 单锁内原子调用 `approve_ac_batch`（及 `solo_fast` 下可选 `approve_go_live_solo`）落盘不可篡改审批记录与事件链。
    """
    data_dir = Path(data_dir)
    if isinstance(receipt_source, Mapping):
        receipt: dict[str, Any] = dict(receipt_source)
    elif isinstance(receipt_source, Path):
        try:
            receipt = json.loads(receipt_source.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise OfflineReviewPackError("invalid", f"无法读取回执文件：{exc}") from exc
    elif isinstance(receipt_source, (bytes, bytearray)):
        try:
            receipt = json.loads(bytes(receipt_source).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise OfflineReviewPackError("invalid", f"回执 JSON 解析失败：{exc}") from exc
    elif isinstance(receipt_source, str):
        try:
            receipt = json.loads(receipt_source)
        except ValueError as exc:
            raise OfflineReviewPackError("invalid", f"回执 JSON 解析失败：{exc}") from exc
    else:
        raise OfflineReviewPackError("invalid", "回执数据格式非法")

    if not isinstance(receipt, dict):
        raise OfflineReviewPackError("invalid", "回执顶层必须是 JSON 对象")
    if receipt.get("schema_version") != OFFLINE_RECEIPT_SCHEMA:
        raise OfflineReviewPackError("invalid", f"不支持的回执协议版本：{receipt.get('schema_version')!r}")

    claimed_sha = str(receipt.get("receipt_sha256") or "").strip().lower()
    computed_sha = compute_receipt_sha256(receipt)
    if not _SHA256_RE.match(claimed_sha) or claimed_sha != computed_sha:
        raise OfflineReviewPackError("receipt_tampered", "回执防篡改摘要校验失败，文件内容已被篡改")

    receipt_eid = str(receipt.get("engagement_id") or "").strip()
    if receipt_eid != engagement_id:
        raise OfflineReviewPackError("engagement_mismatch", f"回执归属项目（{receipt_eid}）与当前项目（{engagement_id}）不一致")

    receipt_snap_sha = str(receipt.get("snapshot_sha256") or "").strip().lower()
    snap = portal_snapshots.published_snapshot(data_dir, engagement_id)
    if snap is None or not portal_snapshots.is_sha256_hex(receipt_snap_sha) or receipt_snap_sha != snap.sha256:
        raise portal_snapshots.SnapshotStale("回执对应的快照版本与当前已发布快照不一致，已拒绝入账")

    signer_email = str(receipt.get("signer_email") or "").strip().lower()
    invite = _find_eligible_approver_invite(data_dir, engagement_id, signer_email)
    if invite is None:
        raise OfflineReviewPackError("signer_forbidden", "回执签署人不是本项目有效的可拍板审批人（或邀请已撤销）")

    signer_name = str(receipt.get("signer_name") or invite.name or signer_email.split("@", 1)[0]).strip()[:120]
    raw_ac_decisions = receipt.get("ac_decisions")
    if raw_ac_decisions is None:
        raw_ac_decisions = []
    if not isinstance(raw_ac_decisions, list):
        raise OfflineReviewPackError("invalid", "ac_decisions 必须是数组")
    raw_final = receipt.get("final_signoff")
    if raw_final is not None and not isinstance(raw_final, dict):
        raise OfflineReviewPackError("invalid", "final_signoff 必须是对象或 null")
    if not raw_ac_decisions and raw_final is None:
        raise OfflineReviewPackError("invalid", "回执中至少需包含 1 条验收标准决定或终验确认")

    honesty_ack = bool(receipt.get("honesty_gaps_acknowledged", False))
    try:
        tier_mode = str(fde_gov_tier.get_governance_tier(data_dir, engagement_id).get("mode") or "enterprise_strict")
    except Exception:  # noqa: BLE001
        tier_mode = "enterprise_strict"

    # 若包含离线终验确认，提前校验治理档位防半提交
    if raw_final is not None and tier_mode != "solo_fast":
        raise portal_approvals.ApprovalError(
            "solo_signoff_forbidden",
            "当前项目为企业严控档位，离线回执不可替代业务+风控双人双签",
        )

    ac_records: list[portal_approvals.ApprovalRecord] = []
    final_record: portal_approvals.ApprovalRecord | None = None
    with portal_store.portal_process_lock(data_dir):
        if raw_ac_decisions:
            ac_records = portal_approvals.approve_ac_batch(
                data_dir,
                engagement_id=engagement_id,
                decisions=raw_ac_decisions,
                actor_email=signer_email,
                actor_role=portal_approvals.APPROVER_ROLE,
                expected_snapshot_sha256=snap.sha256,
                honesty_gaps_acknowledged=honesty_ack,
                signer_display_name=signer_name,
            )
        if raw_final is not None:
            final_dec = str(raw_final.get("decision") or "approved").strip().lower()
            final_comment = str(raw_final.get("comment") or "").strip()
            final_meaning = str(raw_final.get("signature_meaning") or "").strip()
            final_record = portal_approvals.approve_go_live_solo(
                data_dir,
                engagement_id=engagement_id,
                actor_email=signer_email,
                actor_role=portal_approvals.APPROVER_ROLE,
                snapshot_sha256=snap.sha256,
                decision=final_dec,
                comment=final_comment,
                signature_meaning=final_meaning,
                signer_display_name=signer_name,
            )
        stored_name = _store_receipt_copy(data_dir, engagement_id, computed_sha, receipt)

    portal_notifier.notify_portal_action(
        engagement_id=engagement_id,
        action="offline_receipt_imported",
        object_id=computed_sha[:12],
        result="imported",
        actor_role="fde",
    )
    readiness = portal_readiness.client_readiness(data_dir, engagement_id)
    return {
        "ok": True,
        "schema_version": OFFLINE_RECEIPT_SCHEMA,
        "engagement_id": engagement_id,
        "snapshot_sha256": snap.sha256,
        "receipt_sha256": computed_sha,
        "stored_receipt_file": stored_name,
        "signer_email": signer_email,
        "signer_name": signer_name,
        "imported_by": str(imported_by or "fde@local")[:120],
        "ac_imported_count": len(ac_records),
        "final_signoff_recorded": final_record is not None,
        "final_signoff_decision": final_record.decision if final_record is not None else "",
        "readiness": readiness,
    }


__all__ = [
    "OFFLINE_PACK_SCHEMA",
    "OFFLINE_RECEIPT_SCHEMA",
    "OfflineReviewPackError",
    "compute_manifest_body_sha256",
    "compute_receipt_sha256",
    "build_signed_receipt_payload",
    "export_offline_review_pack",
    "verify_offline_review_pack",
    "import_offline_review_receipt",
]
