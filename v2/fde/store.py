"""File-first store for FDE v0.1 objects."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .fs_lock import atomic_write_json, process_file_lock
from .models import ARD, Engagement, Evidence, GoLivePacket


def _fde_lock_path(target: Path) -> Path:
    """把跨进程锁放在 `fde/` 根下（不污染各 engagement / discovery / capability 子目录）。"""
    resolved = target.resolve()
    for parent in resolved.parents:
        if parent.name == "fde":
            return parent / ".fde.lock"
    return resolved.parent / ".fde.lock"


def engagement_dir(data_dir: Path, engagement_id: str) -> Path:
    clean = str(engagement_id or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise ValueError("engagement_id 不能为空或包含路径分隔符")
    return Path(data_dir) / "fde" / "engagements" / clean


def _write(path: Path, payload: dict[str, Any]) -> None:
    with process_file_lock(_fde_lock_path(Path(path))):
        atomic_write_json(Path(path), payload, ensure_ascii=False, indent=2)


def _read(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"读取 {path} 失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{path} 必须是 JSON 对象")
    return payload


def save_engagement(data_dir: Path, item: Engagement) -> Path:
    path = engagement_dir(data_dir, item.engagement_id) / "engagement.json"
    _write(path, item.as_dict())
    return path


def load_engagement(data_dir: Path, engagement_id: str) -> Engagement:
    data = _read(engagement_dir(data_dir, engagement_id) / "engagement.json")
    return Engagement(**data)


def save_ard(data_dir: Path, item: ARD) -> Path:
    path = engagement_dir(data_dir, item.engagement_id) / f"ard-v{item.version}.json"
    _write(path, item.as_dict())
    return path


def load_ard(data_dir: Path, engagement_id: str, version: int) -> ARD:
    data = _read(engagement_dir(data_dir, engagement_id) / f"ard-v{int(version)}.json")
    data["non_goals"] = tuple(data.get("non_goals") or ())
    data["assumptions"] = tuple(data.get("assumptions") or ())
    from .models import AcceptanceCriterion
    data["acceptance"] = tuple(AcceptanceCriterion(**row) for row in data.get("acceptance") or ())
    return ARD(**data)


def save_evidence(data_dir: Path, item: Evidence) -> Path:
    path = engagement_dir(data_dir, item.engagement_id) / "evidence" / f"{item.evidence_id}.json"
    _write(path, item.as_dict())
    return path


def load_evidence(data_dir: Path, engagement_id: str, evidence_id: str) -> Evidence:
    data = _read(engagement_dir(data_dir, engagement_id) / "evidence" / f"{evidence_id}.json")
    data["ac_ids"] = tuple(data.get("ac_ids") or ())
    return Evidence(**data)


def save_packet(data_dir: Path, item: GoLivePacket) -> Path:
    path = engagement_dir(data_dir, item.engagement_id) / "go-live-packet.json"
    _write(path, item.as_dict())
    return path


def load_packet(data_dir: Path, engagement_id: str) -> GoLivePacket:
    data = _read(engagement_dir(data_dir, engagement_id) / "go-live-packet.json")
    data["evidence_ids"] = tuple(data.get("evidence_ids") or ())
    data["signoffs"] = tuple(data.get("signoffs") or ())
    return GoLivePacket(**data)


__all__ = [
    "engagement_dir",
    "save_engagement",
    "load_engagement",
    "save_ard",
    "load_ard",
    "save_evidence",
    "load_evidence",
    "save_packet",
    "load_packet",
]
