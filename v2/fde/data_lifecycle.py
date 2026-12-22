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

from . import store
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
    if not path.is_file():
        return {
            "engagement_id": eid,
            "enabled": False,
            "reason": "",
            "actor": "",
            "updated_at": "",
            "corrupt": False,
        }
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("enabled"), bool):
            raise ValueError("invalid legal hold")
        return {
            "engagement_id": eid,
            "enabled": raw["enabled"],
            "reason": str(raw.get("reason") or ""),
            "actor": str(raw.get("actor") or ""),
            "updated_at": str(raw.get("updated_at") or ""),
            "corrupt": False,
        }
    except (OSError, ValueError):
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
    """开启或解除 Engagement 的 Legal Hold（跨进程锁原子写）。"""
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
        atomic_write_json(path, payload, ensure_ascii=False, indent=2)
    return {**payload, "corrupt": False}


def purge_engagement(
    data_dir: Path,
    engagement_id: str,
    *,
    confirm_engagement_id: str,
    reason: str,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """D-047 受控彻底删除：校验二次确认与 Legal Hold，清理目录并写脱敏删除存证。"""
    eid = _check_eid(engagement_id)
    if str(confirm_engagement_id or "").strip() != eid:
        raise LifecycleError("confirm_mismatch", "二次确认 confirm_engagement_id 与目标不匹配，拒绝删除")
    clean_reason = _clean_required(reason, "reason")
    clean_actor = _clean_required(actor, "actor", max_len=200)

    eng_dir = store.engagement_dir(Path(data_dir), eid)
    export_dir = Path(data_dir) / "fde" / "exports" / eid
    lock_path = store._fde_lock_path(eng_dir / "engagement.json")

    with process_file_lock(lock_path):
        if not eng_dir.is_dir():
            raise LifecycleError("not_found", f"Engagement 不存在：{eid}")
        hold = get_legal_hold(Path(data_dir), eid)
        if hold["enabled"]:
            code = "legal_hold_corrupt" if hold["corrupt"] else "legal_hold_active"
            raise LifecycleError(code, f"Engagement 处于 Legal Hold 状态，禁止删除：{eid}")

        customer_hash = ""
        try:
            eng = store.load_engagement(Path(data_dir), eid)
            customer_hash = hashlib.sha256(eng.customer.encode("utf-8")).hexdigest()[:16]
        except ValueError:
            customer_hash = ""

        removed_dirs = 0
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
            "purged_at": _now_iso(),
        }
        ledger = deletion_ledger_path(Path(data_dir))
        ledger.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    return record


__all__ = [
    "LifecycleError",
    "legal_hold_path",
    "deletion_ledger_path",
    "get_legal_hold",
    "set_legal_hold",
    "purge_engagement",
]
