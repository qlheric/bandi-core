"""File-first store for FDE v0.1 objects."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .fs_lock import atomic_write_json, process_file_lock
from .models import ARD, Engagement, Evidence, GoLivePacket

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_WIN_RESERVED_NAMES: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
)


def validate_safe_id(value: Any, label: str = "engagement_id") -> str:
    """v0.7 P1-1 统一安全标识校验：防路径穿越、Windows 盘符相对路径（C:foo）与保留设备名。"""
    clean = str(value or "").strip() if isinstance(value, str) else ""
    if not clean or "/" in clean or "\\" in clean or ".." in clean or ":" in clean:
        raise ValueError(f"{label} 非法或包含危险字符")
    if not _SAFE_ID_RE.match(clean):
        raise ValueError(f"{label} 必须是字母数字开头的合法标识")
    base_stem = clean.split(".", 1)[0].lower()
    if base_stem in _WIN_RESERVED_NAMES:
        raise ValueError(f"{label} 不可使用系统保留设备名")
    return clean


def _fde_lock_path(target: Path) -> Path:
    """把跨进程锁放在 `fde/` 根下（不污染各 engagement / discovery / capability 子目录）。"""
    resolved = target.resolve()
    for parent in resolved.parents:
        if parent.name == "fde":
            return parent / ".fde.lock"
    return resolved.parent / ".fde.lock"


def engagement_lock_path(data_dir: Path, engagement_id: str) -> Path:
    """单项目级跨进程锁（存放在 `<data_dir>/fde/.locks/<eid>.lock`，不污染项目业务目录）。

    严格锁序约定：`portal.lock` → `.fde.lock` → `.locks/<eid>.lock`。
    """
    clean = validate_safe_id(engagement_id, "engagement_id")
    return Path(data_dir) / "fde" / ".locks" / f"{clean}.lock"


def engagements_root(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "engagements"


def engagement_dir(data_dir: Path, engagement_id: str) -> Path:
    clean = validate_safe_id(engagement_id, "engagement_id")
    root = engagements_root(data_dir)
    target = root / clean
    # validate_safe_id 已排除斜杠/.. /盘符；仅当存在符号链接时才调用昂贵的 OS resolve() 防越界
    if os.path.islink(target):
        root_res = root.resolve()
        target_res = target.resolve()
        if not target_res.is_relative_to(root_res) or target_res == root_res:
            raise ValueError("engagement_id 路径越界")
    return target


def _write(path: Path, payload: dict[str, Any]) -> None:
    with process_file_lock(_fde_lock_path(Path(path))):
        atomic_write_json(Path(path), payload, ensure_ascii=False, indent=2)


def _write_engagement_file(data_dir: Path, engagement_id: str, path: Path, payload: dict[str, Any]) -> None:
    """按单项目分片锁原子落盘（不同项目并行零竞争；落盘释放后再由调用方按需更新索引）。"""
    with process_file_lock(engagement_lock_path(Path(data_dir), engagement_id)):
        atomic_write_json(Path(path), payload, ensure_ascii=False, indent=2)


def _read(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"读取 {path} 失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{path} 必须是 JSON 对象")
    return payload


def _ha_repo(data_dir: Path) -> Any:
    """延迟解析活跃关系型 HA 仓储；默认 file 模式返回 None（零开销直走本地文件真源）。"""
    from . import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir))


def engagement_exists(data_dir: Path, engagement_id: str) -> bool:
    """HA 感知的项目存在性判定（PG/sqlite_ha 模式查关系型仓储，file 模式查 engagement.json）。"""
    try:
        eid = validate_safe_id(engagement_id, "engagement_id")
    except ValueError:
        return False
    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.get_document("engagement", eid) is not None
    return (engagement_dir(data_dir, eid) / "engagement.json").is_file()


def list_engagement_ids(data_dir: Path) -> list[str]:
    """HA 感知的全量项目 ID 升序列表（PG/sqlite_ha 查仓储，file 扫目录）。"""
    repo = _ha_repo(data_dir)
    if repo is not None:
        return sorted(doc_key for doc_key, _ in repo.list_documents("engagement", skip_corrupt=True))
    root = engagements_root(data_dir)
    if not root.is_dir():
        return []
    out: list[str] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if child.is_dir() and (child / "engagement.json").is_file():
            out.append(child.name)
    return out


def save_engagement(data_dir: Path, item: Engagement, *, expected_version: int | None = None) -> Path:
    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.save_engagement(item, expected_version=expected_version)
    path = engagement_dir(data_dir, item.engagement_id) / "engagement.json"
    _write(path, item.as_dict())
    from . import index_cache

    index_cache.maybe_refresh_index_after_write(Path(data_dir), engagement_id=item.engagement_id)
    return path


def load_engagement(data_dir: Path, engagement_id: str) -> Engagement:
    repo = _ha_repo(data_dir)
    if repo is not None:
        try:
            return repo.load_engagement(engagement_id)
        except KeyError as exc:
            raise ValueError(f"读取 Engagement 失败：{exc}") from exc
    data = _read(engagement_dir(data_dir, engagement_id) / "engagement.json")
    return Engagement(**data)


def save_ard(data_dir: Path, item: ARD, *, expected_version: int | None = None) -> Path:
    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.save_ard(item, expected_version=expected_version)
    path = engagement_dir(data_dir, item.engagement_id) / f"ard-v{item.version}.json"
    _write_engagement_file(Path(data_dir), item.engagement_id, path, item.as_dict())
    from . import index_cache

    index_cache.maybe_refresh_index_after_write(Path(data_dir), engagement_id=item.engagement_id)
    return path


def load_ard(data_dir: Path, engagement_id: str, version: int) -> ARD:
    repo = _ha_repo(data_dir)
    if repo is not None:
        try:
            return repo.load_ard(engagement_id, int(version))
        except KeyError as exc:
            raise ValueError(f"读取 ARD 失败：{exc}") from exc
    data = _read(engagement_dir(data_dir, engagement_id) / f"ard-v{int(version)}.json")
    data["non_goals"] = tuple(data.get("non_goals") or ())
    data["assumptions"] = tuple(data.get("assumptions") or ())
    from .models import AcceptanceCriterion
    ac_fields = set(AcceptanceCriterion.__dataclass_fields__)
    data["acceptance"] = tuple(
        AcceptanceCriterion(**{k: v for k, v in row.items() if k in ac_fields})
        for row in data.get("acceptance") or ()
    )
    return ARD(**data)


def save_evidence(data_dir: Path, item: Evidence, *, expected_version: int | None = None) -> Path:
    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.save_evidence(item, expected_version=expected_version)
    path = engagement_dir(data_dir, item.engagement_id) / "evidence" / f"{item.evidence_id}.json"
    _write_engagement_file(Path(data_dir), item.engagement_id, path, item.as_dict())
    from . import index_cache

    index_cache.maybe_refresh_index_after_write(Path(data_dir), engagement_id=item.engagement_id)
    return path


def load_evidence(data_dir: Path, engagement_id: str, evidence_id: str) -> Evidence:
    repo = _ha_repo(data_dir)
    if repo is not None:
        try:
            return repo.load_evidence(engagement_id, evidence_id)
        except KeyError as exc:
            raise ValueError(f"读取 Evidence 失败：{exc}") from exc
    data = _read(engagement_dir(data_dir, engagement_id) / "evidence" / f"{evidence_id}.json")
    data["ac_ids"] = tuple(data.get("ac_ids") or ())
    if "ard_version" in data:
        data["ard_version"] = int(data.get("ard_version") or 0)
    if "ac_digests" in data:
        raw_digests = data.get("ac_digests")
        data["ac_digests"] = dict(raw_digests) if isinstance(raw_digests, dict) else {}
    if "fidelity" in data:
        from .evidence_fidelity import load_fidelity_compat

        data["fidelity"] = load_fidelity_compat(data.get("fidelity"))
    return Evidence(**data)


def save_packet(data_dir: Path, item: GoLivePacket) -> Path:
    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.save_packet(item)
    path = engagement_dir(data_dir, item.engagement_id) / "go-live-packet.json"
    _write_engagement_file(Path(data_dir), item.engagement_id, path, item.as_dict())
    from . import index_cache

    index_cache.maybe_refresh_index_after_write(Path(data_dir), engagement_id=item.engagement_id)
    return path


def load_packet(data_dir: Path, engagement_id: str) -> GoLivePacket:
    repo = _ha_repo(data_dir)
    if repo is not None:
        try:
            return repo.load_packet(engagement_id)
        except KeyError as exc:
            raise ValueError(f"读取 GoLivePacket 失败：{exc}") from exc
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
