"""离线交接归档包导出与独立验真（v0.2-c / D-036 / D-038）。

设计边界：
- 纯标准库（``zipfile`` / ``hashlib`` / ``json``），零外部依赖；
- 隐私与隔离：
  - 绝不打包邀请链接、会话文件、OTP、凭据、密钥或原始内部日志；
  - 默认（``include_internal=False``）仅打包 ``visibility == "client"`` 的证据元数据与
    脱敏后的 ``intake``（不输出 ``client_dri`` 明文邮箱）；
  - 若 ``solution-manifest.json`` 或 ``events.jsonl`` 存在但已损坏，fail-closed 拒绝导出；
- 完整性与离线验真：
  - 每个归档文件记录 ``path / sha256 / bytes``，并计算整包 ``bundle_sha256`` 写入 ``bundle-manifest.json``；
  - ``verify_handover_bundle(zip_path)`` 可完全脱离班底运行环境离线运行，防 Zip Slip / Zip Bomb，
    检出任何文件篡改、缺失或未声明的夹带文件；如包含 ``events.jsonl`` 同步核验哈希链。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from v2.portal import snapshots as portal_snapshots

from . import api as fde_api
from . import events as fde_events
from . import solution_manifest as fde_manifest

BUNDLE_SCHEMA_VERSION = "fde-handover-bundle-v1"
MANIFEST_FILENAME = "bundle-manifest.json"
MAX_BUNDLE_FILES = 64
MAX_BUNDLE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB 防 Zip Bomb 上限

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_MEMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class BundleError(ValueError):
    """交接包导出或验真失败；``code`` 供 CLI 与 HTTP 路由稳定映射。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_bytes(payload: Any) -> bytes:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return text.encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compute_bundle_sha256(entries: list[dict[str, Any]]) -> str:
    ordered = sorted(entries, key=lambda item: str(item["path"]))
    canonical = json.dumps(ordered, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(canonical)


def _sanitize_intake(intake: dict[str, Any], *, include_internal: bool) -> dict[str, Any]:
    if include_internal:
        return dict(intake)
    return {
        "nda_ref": str(intake.get("nda_ref") or ""),
        "sow_ref": str(intake.get("sow_ref") or ""),
        "client_dri_set": bool(str(intake.get("client_dri") or "").strip()),
        "compliance_path": str(intake.get("compliance_path") or ""),
        "activated_at": str(intake.get("activated_at") or ""),
    }


def _sanitize_evidence_list(items: list[dict[str, Any]], *, include_internal: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items:
        vis = str(item.get("visibility") or "internal")
        if not include_internal and vis != "client":
            continue
        out.append(
            {
                "evidence_id": str(item.get("evidence_id") or ""),
                "ac_ids": list(item.get("ac_ids") or []),
                "kind": str(item.get("kind") or ""),
                "ref": str(item.get("ref") or ""),
                "sha256": str(item.get("sha256") or ""),
                "visibility": vis,
                "invalidated_by": str(item.get("invalidated_by") or ""),
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return out


def _collect_published_snapshot(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    try:
        loaded = portal_snapshots.published_snapshot(Path(data_dir), engagement_id)
    except (portal_snapshots.SnapshotError, OSError, ValueError):
        return None
    if loaded is None:
        return None
    return {
        "snapshot_sha256": str(loaded.sha256 or ""),
        "captured_at": str(loaded.captured_at or ""),
        "payload": loaded.payload if isinstance(loaded.payload, dict) else {},
    }


def export_handover_bundle(
    data_dir: Path,
    engagement_id: str,
    out_zip: Path,
    *,
    include_internal: bool = False,
) -> dict[str, Any]:
    """导出可离线验真的交接 ZIP 包（原子写盘；坏 manifest/坏事件账 fail-closed 拒绝）。"""
    eid = str(engagement_id or "").strip()
    if not eid or not _SAFE_ID_RE.match(eid) or ".." in eid:
        raise BundleError("invalid", "engagement_id 非法")

    try:
        detail = fde_api.engagement_detail(Path(data_dir), eid)
    except (KeyError, ValueError) as exc:
        raise BundleError("not_found", f"Engagement 不存在：{eid}") from exc

    # 校验 SolutionManifest（若存在但损坏 → fail-closed）
    manifest = detail.get("solution_manifest")
    if isinstance(manifest, dict) and manifest.get("status") == "corrupt":
        raise BundleError("manifest_corrupt", "SolutionManifest 已损坏，拒绝导出交接包")

    # 校验 events.jsonl（若存在但损坏 → fail-closed）
    log_path = fde_events.event_log_path(Path(data_dir), eid)
    events_bytes: bytes | None = None
    events_count = 0
    if log_path.is_file():
        try:
            records = fde_events.load_events(Path(data_dir), eid)
        except (fde_events.EventLogError, OSError, ValueError) as exc:
            raise BundleError("event_log_corrupt", "事件账已损坏，拒绝导出交接包") from exc
        if records:
            events_bytes = log_path.read_bytes()
            events_count = len(records)

    members: dict[str, bytes] = {}
    eng_payload = {
        **detail["engagement"],
        "intake": _sanitize_intake(detail.get("intake") or {}, include_internal=include_internal),
    }
    members["engagement.json"] = _canonical_bytes(eng_payload)
    if detail.get("ard") is not None:
        members["ard.json"] = _canonical_bytes(detail["ard"])
    members["evidence-index.json"] = _canonical_bytes(
        _sanitize_evidence_list(detail.get("evidence") or [], include_internal=include_internal)
    )
    if detail.get("packet") is not None:
        members["go-live-packet.json"] = _canonical_bytes(detail["packet"])
    if isinstance(manifest, dict) and manifest.get("status") == "valid":
        members["solution-manifest.json"] = _canonical_bytes(manifest)
    members["readiness.json"] = _canonical_bytes(detail["readiness"])
    members["gates.json"] = _canonical_bytes(detail["gates"])
    members["lifecycle.json"] = _canonical_bytes(detail["lifecycle"])

    published_snap = _collect_published_snapshot(Path(data_dir), eid)
    if published_snap is not None:
        members["published-snapshot.json"] = _canonical_bytes(published_snap)

    if events_bytes is not None:
        members["events.jsonl"] = events_bytes

    file_entries: list[dict[str, Any]] = []
    for name in sorted(members):
        raw = members[name]
        file_entries.append({"path": name, "sha256": _sha256_bytes(raw), "bytes": len(raw)})

    exported_at = _now_iso()
    bundle_sha = _compute_bundle_sha256(file_entries)
    bundle_manifest = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "engagement_id": eid,
        "exported_at": exported_at,
        "include_internal": bool(include_internal),
        "events_count": events_count,
        "file_count": len(file_entries),
        "files": file_entries,
        "bundle_sha256": bundle_sha,
    }
    manifest_bytes = _canonical_bytes(bundle_manifest)

    target = Path(out_zip)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(members):
                zf.writestr(name, members[name])
            zf.writestr(MANIFEST_FILENAME, manifest_bytes)
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise

    return {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "engagement_id": eid,
        "exported_at": exported_at,
        "include_internal": bool(include_internal),
        "file_count": len(file_entries),
        "events_count": events_count,
        "bundle_sha256": bundle_sha,
        "filename": target.name,
        "bytes": target.stat().st_size,
    }


def _check_safe_member_name(name: str) -> None:
    if (
        not name
        or name.startswith("/")
        or name.startswith("\\")
        or "\\" in name
        or ".." in name.split("/")
        or not _SAFE_MEMBER_RE.match(name)
    ):
        raise BundleError("unsafe_archive", f"归档成员路径非法：{name}")


def verify_handover_bundle(zip_path: Path) -> dict[str, Any]:
    """独立离线验真交接 ZIP 包（防 Zip Slip/Bomb、逐文件 SHA-256、整包哈希与事件链校验）。"""
    path = Path(zip_path)
    if not path.is_file():
        raise BundleError("not_found", "交接包文件不存在")
    try:
        zf_ctx = zipfile.ZipFile(path, mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise BundleError("corrupt", "交接包不是合法 ZIP 文件") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_BUNDLE_FILES:
            raise BundleError("unsafe_archive", "交接包成员数量越界")
        total_uncompressed = 0
        names: list[str] = []
        seen: set[str] = set()
        for info in infos:
            _check_safe_member_name(info.filename)
            if info.filename in seen:
                raise BundleError("corrupt", f"交接包存在重复成员：{info.filename}")
            seen.add(info.filename)
            total_uncompressed += int(info.file_size)
            if total_uncompressed > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                raise BundleError("unsafe_archive", "交接包解压体积超过安全上限")
            names.append(info.filename)

        if MANIFEST_FILENAME not in seen:
            raise BundleError("corrupt", f"缺少 {MANIFEST_FILENAME}")

        try:
            manifest = json.loads(zf.read(MANIFEST_FILENAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, OSError) as exc:
            raise BundleError("corrupt", f"{MANIFEST_FILENAME} 解析失败") from exc
        if not isinstance(manifest, dict):
            raise BundleError("corrupt", f"{MANIFEST_FILENAME} 必须是 JSON 对象")
        if manifest.get("schema_version") != BUNDLE_SCHEMA_VERSION:
            raise BundleError("corrupt", "schema_version 不受支持")

        eid = str(manifest.get("engagement_id") or "").strip()
        if not eid or not _SAFE_ID_RE.match(eid):
            raise BundleError("corrupt", "manifest engagement_id 非法")

        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise BundleError("corrupt", "manifest files 必须是非空列表")

        declared_names: set[str] = set()
        normalized_entries: list[dict[str, Any]] = []
        for idx, entry in enumerate(files):
            if not isinstance(entry, dict):
                raise BundleError("corrupt", f"files[{idx}] 必须是对象")
            rel = str(entry.get("path") or "")
            _check_safe_member_name(rel)
            if rel == MANIFEST_FILENAME or rel in declared_names:
                raise BundleError("corrupt", f"files[{idx}] 路径非法或重复：{rel}")
            declared_names.add(rel)
            expected_sha = str(entry.get("sha256") or "")
            expected_bytes = entry.get("bytes")
            if not _SHA256_RE.match(expected_sha) or not isinstance(expected_bytes, int) or expected_bytes < 0:
                raise BundleError("corrupt", f"files[{idx}] 摘要或字节数非法")
            normalized_entries.append({"path": rel, "sha256": expected_sha, "bytes": expected_bytes})

        actual_data_names = seen - {MANIFEST_FILENAME}
        if actual_data_names != declared_names:
            missing = sorted(declared_names - actual_data_names)
            extra = sorted(actual_data_names - declared_names)
            raise BundleError(
                "integrity_error",
                f"归档成员与清单不一致（missing={len(missing)}, extra={len(extra)}）",
            )

        expected_bundle_sha = str(manifest.get("bundle_sha256") or "")
        computed_bundle_sha = _compute_bundle_sha256(normalized_entries)
        if expected_bundle_sha != computed_bundle_sha:
            raise BundleError("integrity_error", "bundle_sha256 校验失败")

        events_verified = False
        for entry in normalized_entries:
            raw = zf.read(entry["path"])
            if len(raw) != entry["bytes"] or _sha256_bytes(raw) != entry["sha256"]:
                raise BundleError("integrity_error", f"成员 {entry['path']} 哈希或长度不匹配")
            if entry["path"] == "events.jsonl":
                lines = [ln for ln in raw.decode("utf-8").splitlines() if ln.strip()]
                try:
                    parsed = [json.loads(ln) for ln in lines]
                except ValueError as exc:
                    raise BundleError("integrity_error", "归档内 events.jsonl 非法 JSON") from exc
                if not fde_events.verify_events(parsed, eid):
                    raise BundleError("integrity_error", "归档内 events.jsonl 哈希链校验失败")
                events_verified = True
            if entry["path"] == "solution-manifest.json":
                try:
                    sm = json.loads(raw.decode("utf-8"))
                    fde_manifest.validate_solution_manifest(sm)
                except (ValueError, fde_manifest.ManifestError) as exc:
                    raise BundleError("integrity_error", "归档内 solution-manifest.json 非法") from exc

    return {
        "valid": True,
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "engagement_id": eid,
        "exported_at": str(manifest.get("exported_at") or ""),
        "file_count": len(normalized_entries),
        "bundle_sha256": computed_bundle_sha,
        "events_verified": events_verified,
    }


__all__ = [
    "BUNDLE_SCHEMA_VERSION",
    "MANIFEST_FILENAME",
    "BundleError",
    "export_handover_bundle",
    "verify_handover_bundle",
]
