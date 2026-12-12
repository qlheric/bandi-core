"""Read-only FDE API projections for the v0.1 workspace."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import store


def _engagement_root(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "engagements"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _latest_ard(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    root = store.engagement_dir(data_dir, engagement_id)
    candidates: list[tuple[int, Path]] = []
    for path in root.glob("ard-v*.json"):
        try:
            version = int(path.stem.split("-v", 1)[1])
        except (IndexError, ValueError):
            continue
        candidates.append((version, path))
    if not candidates:
        return None
    _version, path = max(candidates, key=lambda item: item[0])
    return _read_json(path)


def _evidence(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    root = store.engagement_dir(data_dir, engagement_id) / "evidence"
    items: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        payload = _read_json(path)
        if payload:
            items.append(payload)
    return items


def _packet(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    return _read_json(store.engagement_dir(data_dir, engagement_id) / "go-live-packet.json")


def _next_action(
    *, ard: dict[str, Any] | None, packet: dict[str, Any] | None, covered: int, total: int
) -> str:
    if ard is None:
        return "补 ARD 与 AC"
    if str(ard.get("status") or "") != "locked":
        return "锁定 AC/DoD"
    if total and covered < total:
        return f"补证据（{covered}/{total} AC）"
    if packet is None:
        return "生成 GoLivePacket"
    if str(packet.get("status") or "") != "signed":
        return "等待上线签字"
    return "进入运营复查"


def list_engagements(data_dir: Path) -> list[dict[str, Any]]:
    root = _engagement_root(data_dir)
    items: list[dict[str, Any]] = []
    if not root.is_dir():
        return items
    for folder in sorted(root.iterdir(), key=lambda p: p.name):
        if not folder.is_dir():
            continue
        engagement = _read_json(folder / "engagement.json")
        if not engagement:
            continue
        engagement_id = str(engagement.get("engagement_id") or folder.name)
        ard = _latest_ard(data_dir, engagement_id)
        evidence = _evidence(data_dir, engagement_id)
        packet = _packet(data_dir, engagement_id)
        acs = list((ard or {}).get("acceptance") or [])
        valid_ac: set[str] = set()
        for item in evidence:
            if item.get("invalidated_by"):
                continue
            valid_ac.update(str(ac) for ac in (item.get("ac_ids") or []))
        covered = sum(1 for ac in acs if str(ac.get("ac_id") or "") in valid_ac)
        items.append(
            {
                **engagement,
                "latest_ard_version": int(ard.get("version") or 0) if ard else 0,
                "ac_total": len(acs),
                "ac_covered": covered,
                "packet_status": str((packet or {}).get("status") or "missing"),
                "next_action": _next_action(
                    ard=ard, packet=packet, covered=covered, total=len(acs)
                ),
            }
        )
    return items


def engagement_detail(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    root = store.engagement_dir(data_dir, engagement_id)
    engagement = _read_json(root / "engagement.json")
    if not engagement:
        raise KeyError(engagement_id)
    ard = _latest_ard(data_dir, engagement_id)
    evidence = _evidence(data_dir, engagement_id)
    packet = _packet(data_dir, engagement_id)
    valid_ac: dict[str, list[str]] = {}
    for item in evidence:
        if item.get("invalidated_by"):
            continue
        for ac in item.get("ac_ids") or []:
            valid_ac.setdefault(str(ac), []).append(str(item.get("evidence_id") or ""))
    ac_status = []
    for ac in (ard or {}).get("acceptance") or []:
        ac_id = str(ac.get("ac_id") or "")
        ac_status.append({**ac, "evidence_ids": valid_ac.get(ac_id, []), "covered": bool(valid_ac.get(ac_id))})
    return {
        "engagement": engagement,
        "ard": ard,
        "acceptance": ac_status,
        "evidence": evidence,
        "packet": packet,
    }
