"""Data Opportunity Map 数据机会地图（v0.4 / D-029）。

设计边界：
- D-029：在起草 ARD 之前做 Data Opportunity Assessment（数据机会评估），输出结构化的
  Data Opportunity Map（`<engagement_dir>/data-opportunity-map.json`），不直接问客户
  “哪些数据有用”，而是从数据源类型、数据密级（缺省 L3 fail-closed）、可访问模式、
  数据质量分（1..5）、机会价值分（1..5）、痛点与硬阻塞项系统收敛需求边界；
- 跨进程并发：复用 `v2.fde.fs_lock` 跨进程锁与 UUID 原子写；
- 损坏时 fail-closed：返回 `status="corrupt", ready_for_ard=False`，不拖垮列表/详情接口。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import state_io, store
from .fs_lock import atomic_write_json, process_file_lock

SYSTEM_TYPES: tuple[str, ...] = (
    "database",
    "warehouse",
    "api",
    "logs",
    "documents",
    "spreadsheet",
    "other",
)
DATA_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")
_DATA_LEVEL_RANK: dict[str, int] = {"L1": 1, "L2": 2, "L3": 3}
ACCESS_MODES: tuple[str, ...] = (
    "readonly_replica",
    "desensitized_export",
    "api_readonly",
    "blocked",
)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class DataOpportunityError(ValueError):
    """Data Opportunity Map 校验或读写错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_eid(engagement_id: Any) -> str:
    text = str(engagement_id or "").strip() if isinstance(engagement_id, str) else ""
    if not text or not _SAFE_ID_RE.match(text) or ".." in text:
        raise DataOpportunityError("invalid", "engagement_id 非法")
    return text


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 1000) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise DataOpportunityError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise DataOpportunityError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise DataOpportunityError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _clean_score(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 5:
        raise DataOpportunityError("invalid", f"{label} 必须是 1..5 之间的整数")
    return value


def _normalize_source(raw: Any, idx: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise DataOpportunityError("invalid", f"sources[{idx}] 必须是对象")
    sid = _clean_str(raw.get("source_id"), f"sources[{idx}].source_id", required=True, max_len=128)
    if not _SAFE_ID_RE.match(sid) or ".." in sid:
        raise DataOpportunityError("invalid", f"sources[{idx}].source_id 必须是合法标识")
    name = _clean_str(raw.get("name"), f"sources[{idx}].name", required=True, max_len=200)
    sys_type = _clean_str(raw.get("system_type"), f"sources[{idx}].system_type", required=True, max_len=32)
    if sys_type not in SYSTEM_TYPES:
        raise DataOpportunityError("invalid", f"sources[{idx}].system_type 必须是 {SYSTEM_TYPES}")

    # D-007 / D-029 fail-closed：未指定数据密级一律按 L3
    raw_level = raw.get("data_level")
    if raw_level is None or (isinstance(raw_level, str) and not raw_level.strip()):
        data_level = "L3"
    else:
        data_level = _clean_str(raw_level, f"sources[{idx}].data_level", required=True, max_len=8).upper()
        if data_level not in DATA_LEVELS:
            raise DataOpportunityError("invalid", f"sources[{idx}].data_level 必须是 {DATA_LEVELS}")

    access_mode = _clean_str(raw.get("access_mode"), f"sources[{idx}].access_mode", required=True, max_len=32)
    if access_mode not in ACCESS_MODES:
        raise DataOpportunityError("invalid", f"sources[{idx}].access_mode 必须是 {ACCESS_MODES}")

    quality_score = _clean_score(raw.get("quality_score"), f"sources[{idx}].quality_score")
    opportunity_score = _clean_score(raw.get("opportunity_score"), f"sources[{idx}].opportunity_score")
    pain_point = _clean_str(raw.get("pain_point"), f"sources[{idx}].pain_point", required=True, max_len=500)
    proposed_use_case = _clean_str(
        raw.get("proposed_use_case"),
        f"sources[{idx}].proposed_use_case",
        required=True,
        max_len=500,
    )
    owner = _clean_str(raw.get("owner"), f"sources[{idx}].owner", max_len=200)

    raw_blockers = raw.get("blockers")
    if raw_blockers is None:
        blockers: list[str] = []
    elif isinstance(raw_blockers, list):
        blockers = [
            _clean_str(b, f"sources[{idx}].blockers[{bi}]", required=True, max_len=300)
            for bi, b in enumerate(raw_blockers)
        ]
    else:
        raise DataOpportunityError("invalid", f"sources[{idx}].blockers 必须是字符串列表")

    return {
        "source_id": sid,
        "name": name,
        "system_type": sys_type,
        "data_level": data_level,
        "access_mode": access_mode,
        "quality_score": quality_score,
        "opportunity_score": opportunity_score,
        "priority_score": quality_score * opportunity_score,
        "pain_point": pain_point,
        "proposed_use_case": proposed_use_case,
        "owner": owner,
        "blockers": blockers,
    }


def data_opportunity_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), _check_eid(engagement_id)) / "data-opportunity-map.json"


def evaluate_data_opportunity(payload: Mapping[str, Any]) -> dict[str, Any]:
    """纯函数：基于已规范化的数据机会地图派生 ARD 前置就绪度与机会排序。"""
    sources = payload.get("sources")
    if not isinstance(sources, list) or not sources:
        return {
            "status": "blocked",
            "ready_for_ard": False,
            "source_count": 0,
            "accessible_count": 0,
            "blocked_sources": [],
            "highest_data_level": "L3",
            "top_opportunities": [],
            "blocked_reasons": ["no_sources"],
        }

    highest = "L1"
    accessible: list[dict[str, Any]] = []
    blocked_ids: list[str] = []
    for item in sources:
        if not isinstance(item, Mapping):
            continue
        lvl = str(item.get("data_level") or "L3").upper()
        if _DATA_LEVEL_RANK.get(lvl, 3) > _DATA_LEVEL_RANK.get(highest, 1):
            highest = lvl if lvl in DATA_LEVELS else "L3"
        mode = str(item.get("access_mode") or "blocked")
        blockers = item.get("blockers") if isinstance(item.get("blockers"), list) else []
        if mode == "blocked" or len(blockers) > 0:
            blocked_ids.append(str(item.get("source_id") or ""))
        else:
            accessible.append(dict(item))

    ranked = sorted(
        accessible,
        key=lambda row: (
            -int(row.get("priority_score") or 0),
            -int(row.get("opportunity_score") or 0),
            str(row.get("source_id") or ""),
        ),
    )
    top_opps = [
        {
            "source_id": row["source_id"],
            "name": row["name"],
            "data_level": row["data_level"],
            "priority_score": row["priority_score"],
            "proposed_use_case": row["proposed_use_case"],
        }
        for row in ranked[:5]
    ]
    ready = len(accessible) > 0
    reasons: list[str] = []
    if not ready:
        reasons.append("all_sources_blocked")
    return {
        "status": "ready" if ready else "blocked",
        "ready_for_ard": ready,
        "source_count": len(sources),
        "accessible_count": len(accessible),
        "blocked_sources": blocked_ids,
        "highest_data_level": highest,
        "top_opportunities": top_opps,
        "blocked_reasons": reasons,
    }


def save_data_opportunity_map(
    data_dir: Path,
    engagement_id: str,
    *,
    sources: Sequence[Mapping[str, Any]],
    summary: str = "",
    assessed_by: str = "fde@local",
) -> dict[str, Any]:
    """保存或迭代更新 Engagement 的 Data Opportunity Map（自动递增 version）。"""
    eid = _check_eid(engagement_id)
    if not isinstance(sources, (list, tuple)) or not sources:
        raise DataOpportunityError("invalid", "sources 至少需要 1 个数据源条目（D-029）")
    clean_summary = _clean_str(summary, "summary", max_len=2000)
    clean_by = _clean_str(assessed_by or "fde@local", "assessed_by", required=True, max_len=200)

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(sources):
        row = _normalize_source(item, idx)
        if row["source_id"] in seen_ids:
            raise DataOpportunityError("invalid", f"source_id 重复：{row['source_id']}")
        seen_ids.add(row["source_id"])
        normalized.append(row)

    path = data_opportunity_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise DataOpportunityError("not_found", f"Engagement 不存在：{eid}") from exc

        next_version = 1
        try:
            prev = state_io.read_json_doc(
                Path(data_dir),
                namespace="data_opportunity_map",
                doc_key=eid,
                file_path=path,
            )
        except state_io.StateIoError as exc:
            raise DataOpportunityError("corrupt", "既有 data-opportunity-map.json 已损坏") from exc
        if isinstance(prev, dict) and isinstance(prev.get("version"), int) and prev["version"] >= 1:
            next_version = prev["version"] + 1

        payload = {
            "engagement_id": eid,
            "version": next_version,
            "summary": clean_summary,
            "assessed_by": clean_by,
            "assessed_at": _now_iso(),
            "sources": normalized,
        }
        state_io.write_json_doc(
            Path(data_dir),
            namespace="data_opportunity_map",
            doc_key=eid,
            engagement_id=eid,
            file_path=path,
            payload=payload,
            ensure_ascii=False,
            indent=2,
        )

    evaluation = evaluate_data_opportunity(payload)
    return {"present": True, **payload, **evaluation}


def load_data_opportunity_map(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """只读加载并评估 Data Opportunity Map；无文件返回 None，损坏返回 fail-closed 摘要。"""
    try:
        path = data_opportunity_path(Path(data_dir), engagement_id)
    except DataOpportunityError:
        return None
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="data_opportunity_map",
            doc_key=engagement_id,
            file_path=path,
        )
        if raw is None:
            return None
        if raw.get("engagement_id") != engagement_id:
            raise ValueError("invalid engagement_id")
        if not isinstance(raw.get("version"), int) or raw["version"] < 1:
            raise ValueError("invalid version")
        raw_sources = raw.get("sources")
        if not isinstance(raw_sources, list) or not raw_sources:
            raise ValueError("empty sources")
        normalized = [_normalize_source(item, idx) for idx, item in enumerate(raw_sources)]
        clean = {**raw, "sources": normalized}
        evaluation = evaluate_data_opportunity(clean)
        return {"present": True, **clean, **evaluation}
    except (OSError, ValueError, DataOpportunityError, state_io.StateIoError):
        return {
            "present": True,
            "status": "corrupt",
            "ready_for_ard": False,
            "engagement_id": engagement_id,
            "highest_data_level": "L3",
            "source_count": 0,
            "accessible_count": 0,
            "blocked_sources": [],
            "top_opportunities": [],
            "blocked_reasons": ["data_opportunity_corrupt"],
            "error": "data_opportunity_corrupt",
        }


__all__ = [
    "SYSTEM_TYPES",
    "DATA_LEVELS",
    "ACCESS_MODES",
    "DataOpportunityError",
    "data_opportunity_path",
    "evaluate_data_opportunity",
    "save_data_opportunity_map",
    "load_data_opportunity_map",
]
