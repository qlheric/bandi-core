"""Client Portal 封存快照（TASK-063，file-first）。

快照 = 某一时刻“客户可见内容”的规范化 JSON 的 sha256；审批都锚定在快照哈希上。

使用说明：
    snap = seal_snapshot(data_dir, "e1")          # 封存当前客户可见内容；同内容重复封存返回同一 sha
    sha = current_snapshot_sha(data_dir, "e1")    # 只算不写：用于判断客户手里的快照是否过期
    again = load_snapshot(data_dir, snap.snapshot_id)

payload 只含客户可见内容（engagement 基本信息 / 最新 ARD / AC / client 且未作废的证据 /
过滤后的 packet），并递归去掉 created_at 等易变字段，保证“内容不变 → 哈希不变”。

文件：<data_dir>/fde/engagements/<id>/portal/snapshots/<sha256>.json
      内容 {"payload": ..., "captured_at": ...}；已存在则不覆盖（不可变）。
      TASK-069：已存在但损坏 → SnapshotError("corrupt")，绝不覆盖（恢复走显式流程，本模块不提供）。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _now
from .models import PortalError

# 不参与哈希的易变字段（任何层级的同名键都剔除）
VOLATILE_KEYS: frozenset[str] = frozenset({
    "created_at", "captured_at", "used_at", "updated_at", "last_seen_at", "ts",
})

# engagement 只暴露这些字段给客户
ENGAGEMENT_FIELDS: tuple[str, ...] = (
    "tenant_id", "engagement_id", "customer", "title", "stage", "data_level",
)

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def is_sha256_hex(value: Any) -> bool:
    """是否为 64 位小写 hex 字符串（快照 SHA 的唯一合法形态）。"""
    return isinstance(value, str) and bool(_SHA_RE.match(value))


class SnapshotError(PortalError):
    """快照错误：not_found / corrupt / engagement_missing。"""


class SnapshotStale(SnapshotError):
    """提交的快照哈希不是当前快照（客户看到的内容已变化）。"""

    def __init__(self, message: str = "") -> None:
        super().__init__("snapshot_stale", message or "快照已过期，请刷新后重新审阅")


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str          # 完整 sha256 hex
    sha256: str               # 同 snapshot_id
    payload: dict             # 规范化后的客户可见内容
    captured_at: str          # UTC ISO；不参与哈希


# ---------------------------------------------------------------- 工具

def canonical_json(payload: dict) -> str:
    """规范化 JSON：键排序、无空白、保留中文。"""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha(payload: dict) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _strip_volatile(value: Any) -> Any:
    """递归去掉易变字段，list/tuple 统一成 list。"""
    if isinstance(value, dict):
        return {str(k): _strip_volatile(v) for k, v in value.items() if str(k) not in VOLATILE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_strip_volatile(v) for v in value]
    return value


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def snapshots_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "snapshots"


def _latest_ard(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """按文件名 ard-v<N>.json 取最大版本（与 v2.fde.api 同口径）。"""
    root = fde_store.engagement_dir(data_dir, engagement_id)
    best: tuple[int, Path] | None = None
    for path in root.glob("ard-v*.json"):
        try:
            version = int(path.stem.split("-v", 1)[1])
        except (IndexError, ValueError):
            continue
        if best is None or version > best[0]:
            best = (version, path)
    return _read_json(best[1]) if best else None


def latest_ac_ids(data_dir: Path, engagement_id: str) -> list[str]:
    """最新 ARD 的 AC id 列表；无 ARD 返回空。供 approvals 校验 ac_id。"""
    ard = _latest_ard(data_dir, engagement_id) or {}
    return [str(row.get("ac_id") or "") for row in ard.get("acceptance") or [] if isinstance(row, dict)]


def _client_evidence(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """只取 visibility == client 且未作废的证据；旧数据缺 visibility 视为 internal。"""
    root = fde_store.engagement_dir(data_dir, engagement_id) / "evidence"
    items: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        row = _read_json(path)
        if not row:
            continue
        if str(row.get("visibility") or "internal") != "client":
            continue
        if row.get("invalidated_by"):
            continue
        items.append(row)
    items.sort(key=lambda r: str(r.get("evidence_id") or ""))
    return items


# ---------------------------------------------------------------- 公开 API

def build_snapshot_payload(data_dir: Path, engagement_id: str) -> dict:
    """组装客户可见 payload（已去易变字段）；engagement 不存在抛 SnapshotError。"""
    root = fde_store.engagement_dir(data_dir, engagement_id)
    engagement = _read_json(root / "engagement.json")
    if engagement is None:
        raise SnapshotError("engagement_missing", f"engagement 不存在：{engagement_id}")

    ard = _latest_ard(data_dir, engagement_id)
    acceptance = list((ard or {}).get("acceptance") or [])
    evidence = _client_evidence(data_dir, engagement_id)
    visible_ids = {str(row.get("evidence_id") or "") for row in evidence}

    packet = _read_json(root / "go-live-packet.json")
    if packet is not None:
        packet = dict(packet)
        # packet 只保留客户可见证据的引用，内部证据 id 不外泄
        packet["evidence_ids"] = [
            str(eid) for eid in packet.get("evidence_ids") or [] if str(eid) in visible_ids
        ]

    payload = {
        "engagement": {k: engagement.get(k) for k in ENGAGEMENT_FIELDS},
        "ard": ard,
        "acceptance": acceptance,
        "evidence": evidence,
        "packet": packet,
    }
    return _strip_volatile(payload)


def current_snapshot_sha(data_dir: Path, engagement_id: str) -> str:
    """只计算当前客户可见内容的哈希，不写文件。"""
    return _sha(build_snapshot_payload(data_dir, engagement_id))


def seal_snapshot(data_dir: Path, engagement_id: str, *, now: datetime | None = None) -> Snapshot:
    """封存当前快照；同内容已封存过则原样返回旧文件（captured_at 不变，不覆盖）。

    TASK-069：同 SHA 文件已存在时——
    - 能解析为对象、有 payload 且 payload 哈希 == 目标 SHA → 原样返回旧记录；
    - 否则（读不出 / JSON 损坏 / 缺 payload / 哈希不符）→ 抛 SnapshotError("corrupt")，
      **绝不 _write_json 覆盖**，原文件字节逐字节保留。
    """
    payload = build_snapshot_payload(data_dir, engagement_id)
    sha = _sha(payload)
    path = snapshots_dir(data_dir, engagement_id) / f"{sha}.json"
    with store.LOCK:
        if path.exists():
            existing = _read_json(path)   # 读失败 / 坏 JSON / 非对象 → None
            if existing is None or not isinstance(existing.get("payload"), dict) \
                    or _sha(existing["payload"]) != sha:
                raise SnapshotError("corrupt", f"已封存快照文件损坏，拒绝覆盖：{sha}")
            return Snapshot(sha, sha, existing["payload"], str(existing.get("captured_at") or ""))
        captured_at = _iso(_now(now))
        store._write_json(path, {"payload": payload, "captured_at": captured_at})  # 原子写
    return Snapshot(sha, sha, payload, captured_at)


def load_snapshot(data_dir: Path, snapshot_id: str) -> Snapshot:
    """按 sha 读取已封存快照（跨 engagement 查找）；不存在 not_found，哈希不符 corrupt。"""
    sid = str(snapshot_id or "").strip().lower()
    if not _SHA_RE.match(sid):
        raise SnapshotError("not_found", "快照不存在")
    root = Path(data_dir) / "fde" / "engagements"
    for path in sorted(root.glob(f"*/portal/snapshots/{sid}.json")):
        data = _read_json(path)
        if data is None or not isinstance(data.get("payload"), dict):
            raise SnapshotError("corrupt", f"快照文件损坏：{sid}")
        if _sha(data["payload"]) != sid:
            raise SnapshotError("corrupt", f"快照内容与哈希不符：{sid}")
        return Snapshot(sid, sid, data["payload"], str(data.get("captured_at") or ""))
    raise SnapshotError("not_found", "快照不存在")


__all__ = [
    "VOLATILE_KEYS",
    "SnapshotError",
    "SnapshotStale",
    "Snapshot",
    "canonical_json",
    "is_sha256_hex",
    "build_snapshot_payload",
    "current_snapshot_sha",
    "seal_snapshot",
    "load_snapshot",
    "latest_ac_ids",
    "snapshots_dir",
]
