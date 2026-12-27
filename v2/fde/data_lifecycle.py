"""Engagement 数据生命周期管理与 Legal Hold（v0.2-d / D-047）。

设计边界：
- Legal Hold（法务保全锁）：`<data_dir>/fde/engagements/<eid>/legal-hold.json`，
  跨进程锁原子写；一旦 `enabled=True`，硬阻塞任何清理/彻底删除动作（fail-closed）；
- 受控彻底删除（`purge_engagement`）：
  1. 要求显式二次确认 `confirm_engagement_id == engagement_id` 与非空 `reason` / `actor`；
  2. 检查 Legal Hold（启用则拒绝 `legal_hold_active`）；
  3. 仅删除 `<data_dir>/fde/engagements/<eid>` 与关联导出目录 `<data_dir>/fde/exports/<eid>`；
  4. 向独立追加式存证账本 `<data_dir>/fde/deletion-ledger.jsonl` 写入脱敏删除记录
     （仅记 `engagement_id`、客户名 SHA-256 哈希、操作人、原因、时间、清理目录数，不写客户业务正文）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import state_io, store
from .fs_lock import atomic_write_json, process_file_lock

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class LifecycleError(ValueError):
    """数据生命周期与 Legal Hold 操作错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_eid(engagement_id: Any) -> str:
    text = str(engagement_id or "").strip() if isinstance(engagement_id, str) else ""
    if not text or not _SAFE_ID_RE.match(text) or ".." in text:
        raise LifecycleError("invalid", "engagement_id 非法")
    return text


def _clean_required(value: Any, label: str, max_len: int = 500) -> str:
    text = str(value or "").strip() if isinstance(value, str) else ""
    if not text:
        raise LifecycleError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise LifecycleError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def legal_hold_path(data_dir: Path, engagement_id: str) -> Path:
    eid = _check_eid(engagement_id)
    return store.engagement_dir(Path(data_dir), eid) / "legal-hold.json"


def deletion_ledger_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "deletion-ledger.jsonl"


def get_legal_hold(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读读取 Legal Hold 状态；文件损坏时按 fail-closed 视作启用保全（防止误删）。"""
    eid = _check_eid(engagement_id)
    path = legal_hold_path(Path(data_dir), eid)
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="legal_hold",
            doc_key=eid,
            file_path=path,
        )
        if raw is None:
            return {
                "engagement_id": eid,
                "enabled": False,
                "reason": "",
                "actor": "",
                "updated_at": "",
                "corrupt": False,
            }
        if not isinstance(raw.get("enabled"), bool):
            raise ValueError("invalid legal hold")
        return {
            "engagement_id": eid,
            "enabled": raw["enabled"],
            "reason": str(raw.get("reason") or ""),
            "actor": str(raw.get("actor") or ""),
            "updated_at": str(raw.get("updated_at") or ""),
            "corrupt": False,
        }
    except (OSError, ValueError, state_io.StateIoError):
        # fail-closed：法务保全文件损坏时宁可阻塞删除，绝不放行
        return {
            "engagement_id": eid,
            "enabled": True,
            "reason": "legal_hold_file_corrupt",
            "actor": "",
            "updated_at": "",
            "corrupt": True,
        }


def set_legal_hold(
    data_dir: Path,
    engagement_id: str,
    *,
    enabled: bool,
    reason: str,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """开启或解除 Engagement 的 Legal Hold（跨进程锁原子写 / HA 双模同步）。"""
    eid = _check_eid(engagement_id)
    if not isinstance(enabled, bool):
        raise LifecycleError("invalid", "enabled 必须是布尔值")
    clean_reason = _clean_required(reason, "reason")
    clean_actor = _clean_required(actor, "actor", max_len=200)

    path = legal_hold_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise LifecycleError("not_found", f"Engagement 不存在：{eid}") from exc
        payload = {
            "engagement_id": eid,
            "enabled": enabled,
            "reason": clean_reason,
            "actor": clean_actor,
            "updated_at": _now_iso(),
        }
        state_io.write_json_doc(
            Path(data_dir),
            namespace="legal_hold",
            doc_key=eid,
            engagement_id=eid,
            file_path=path,
            payload=payload,
            ensure_ascii=False,
            indent=2,
        )
    return {**payload, "corrupt": False}


def list_deletion_ledger(data_dir: Path) -> list[dict[str, Any]]:
    """只读读取全局删除存证账本（双模兼容 File-First 与 HA bandi_run_events）。"""
    _, rows = state_io.read_jsonl_records(
        Path(data_dir),
        namespace="deletion_ledger",
        file_path=deletion_ledger_path(Path(data_dir)),
        engagement_id=state_io.GLOBAL_SCOPE_EID,
    )
    return rows


def purge_engagement(
    data_dir: Path,
    engagement_id: str,
    *,
    confirm_engagement_id: str,
    reason: str,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """D-047 受控彻底删除：校验二次确认与 Legal Hold，清理目录/HA 库并写脱敏删除存证。"""
    eid = _check_eid(engagement_id)
    if str(confirm_engagement_id or "").strip() != eid:
        raise LifecycleError("confirm_mismatch", "二次确认 confirm_engagement_id 与目标不匹配，拒绝删除")
    clean_reason = _clean_required(reason, "reason")
    clean_actor = _clean_required(actor, "actor", max_len=200)

    eng_dir = store.engagement_dir(Path(data_dir), eid)
    export_dir = Path(data_dir) / "fde" / "exports" / eid
    lock_path = store._fde_lock_path(eng_dir / "engagement.json")
    repo = state_io.active_repo(Path(data_dir))

    with process_file_lock(lock_path):
        customer_hash = ""
        if repo is not None:
            try:
                eng = store.load_engagement(Path(data_dir), eid)
                customer_hash = hashlib.sha256(eng.customer.encode("utf-8")).hexdigest()[:16]
            except (ValueError, KeyError) as exc:
                raise LifecycleError("not_found", f"Engagement 不存在：{eid}") from exc
        else:
            if not eng_dir.is_dir():
                raise LifecycleError("not_found", f"Engagement 不存在：{eid}")
            try:
                eng = store.load_engagement(Path(data_dir), eid)
                customer_hash = hashlib.sha256(eng.customer.encode("utf-8")).hexdigest()[:16]
            except ValueError:
                customer_hash = ""

        hold = get_legal_hold(Path(data_dir), eid)
        if hold["enabled"]:
            code = "legal_hold_corrupt" if hold["corrupt"] else "legal_hold_active"
            raise LifecycleError(code, f"Engagement 处于 Legal Hold 状态，禁止删除：{eid}")

        # D-047 彻底清理前先收集该 engagement 名下全部重型 BlobStore 对象键（本地与 S3 双路径零残留）
        blob_targets: list[tuple[str, str]] = []
        if repo is not None:
            for _dk, doc in repo.list_documents("external_receipt_summary", engagement_id=eid, skip_corrupt=True):
                sha = str(doc.get("receipt_sha256") or "").strip().lower()
                if sha:
                    blob_targets.append(("external_receipts_raw", f"{eid}/{sha}.json"))
            for _dk, doc in repo.list_documents("ac_run_doc", engagement_id=eid, skip_corrupt=True):
                for ref_key in (
                    str(doc.get("artifact_ref") or ""),
                    str((doc.get("ai_review") or {}).get("review_artifact_ref") or "")
                    if isinstance(doc.get("ai_review"), dict)
                    else "",
                ):
                    clean_rel = ref_key.strip().replace("\\", "/").lstrip("/")
                    if clean_rel and not clean_rel.startswith("/") and ".." not in clean_rel.split("/"):
                        tail = clean_rel[len("ac-runs/") :] if clean_rel.startswith("ac-runs/") else clean_rel
                        if tail and "/" not in tail:
                            blob_targets.append(("ac_run_artifacts", f"{eid}/{tail}"))
            for dk, doc in repo.list_documents("portal_upload", engagement_id=eid, skip_corrupt=True):
                up_id = str(doc.get("upload_id") or dk.split(":")[-1]).strip()
                if up_id:
                    blob_targets.append(("portal_uploads", f"{up_id}.bin"))

        removed_dirs = 0
        purged_blobs = 0
        blob_cleanup_warnings: list[str] = []
        if repo is not None:
            repo.delete_all_engagement_records(eid)
        if blob_targets:
            from . import blob_store as fde_blob_store

            try:
                bstore = fde_blob_store.resolve_blob_store(Path(data_dir))
                for b_ns, b_key in sorted(set(blob_targets)):
                    try:
                        if bstore.delete(b_ns, b_key):
                            purged_blobs += 1
                    except fde_blob_store.BlobStoreError as exc:
                        blob_cleanup_warnings.append(f"{b_ns}/{b_key}: {exc.code}")
            except fde_blob_store.BlobStoreError as exc:
                blob_cleanup_warnings.append(f"blob_store_init: {exc.code}")
        for local_blob_dir in (
            Path(data_dir) / "fde" / "blobs" / "external_receipts_raw" / eid,
            Path(data_dir) / "fde" / "blobs" / "ac_run_artifacts" / eid,
        ):
            if local_blob_dir.is_dir():
                shutil.rmtree(local_blob_dir)
                removed_dirs += 1
        if eng_dir.is_dir():
            shutil.rmtree(eng_dir)
            removed_dirs += 1
        if export_dir.is_dir():
            shutil.rmtree(export_dir)
            removed_dirs += 1

        record = {
            "engagement_id": eid,
            "customer_sha256_prefix": customer_hash,
            "actor": clean_actor,
            "reason": clean_reason,
            "removed_dirs": removed_dirs,
            "purged_blobs_count": purged_blobs,
            "blob_cleanup_warnings": blob_cleanup_warnings,
            "purged_at": _now_iso(),
        }
        state_io.append_jsonl_record(
            Path(data_dir),
            namespace="deletion_ledger",
            file_path=deletion_ledger_path(Path(data_dir)),
            record=record,
            engagement_id=state_io.GLOBAL_SCOPE_EID,
        )
    return record


__all__ = [
    "LifecycleError",
    "legal_hold_path",
    "deletion_ledger_path",
    "get_legal_hold",
    "set_legal_hold",
    "list_deletion_ledger",
    "purge_engagement",
]
