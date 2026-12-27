"""SolutionManifest 领域对象与文件优先存储（D-014 / D-015 / D-038）。

设计边界：
- 文件位置：``<data_dir>/fde/engagements/<eid>/solution-manifest.json``；
- 核心原则（D-014 / D-015）：
  - 核心代码不按客户 fork；客户差异显式声明为 ``L0``（配置）/ ``L1``（组合）/
    ``L2``（扩展）/ ``L3``（Fork）；
  - ``core_version`` 与 ``version`` 必须满足 SemVer（``MAJOR.MINOR.PATCH``，可选预发布后缀）；
  - ``upgrade_supported`` 由 ``customization_tier != "L3"`` 严格派生（D-015：L3 Fork 不承诺跟随核心升级）；
  - 扩展项（``extensions``）各自声明独立名称与版本；
- 并发与容错：复用 ``v2.fde.fs_lock`` 跨进程锁与原子写；只读加载遇损坏文件返回
  ``{"present": True, "status": "corrupt", "error": "manifest_corrupt"}``（fail-closed，不拖垮详情页）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import state_io, store
from .fs_lock import atomic_write_json, process_file_lock

CUSTOMIZATION_TIERS: tuple[str, ...] = ("L0", "L1", "L2", "L3")
DELIVERABLE_KINDS: tuple[str, ...] = ("agent_app", "workflow", "integration", "mini_system")

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ManifestError(ValueError):
    """SolutionManifest 校验或读写错误；``code`` 供 CLI 与 HTTP 路由稳定映射。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 500) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ManifestError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise ManifestError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise ManifestError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _check_semver(value: Any, label: str) -> str:
    text = _clean_str(value, label, required=True, max_len=64)
    if not _SEMVER_RE.match(text):
        raise ManifestError("invalid", f"{label} 必须符合 SemVer（如 0.2.0）")
    return text


def _check_safe_id(value: Any, label: str) -> str:
    text = _clean_str(value, label, required=True, max_len=128)
    if not _SAFE_ID_RE.match(text) or ".." in text:
        raise ManifestError("invalid", f"{label} 必须是合法标识")
    return text


def manifest_path(data_dir: Path, engagement_id: str) -> Path:
    eid = _check_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / "solution-manifest.json"


def _normalize_extensions(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ManifestError("invalid", "extensions 必须是列表")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ManifestError("invalid", f"extensions[{i}] 必须是对象")
        name = _clean_str(item.get("name"), f"extensions[{i}].name", required=True, max_len=128)
        if not _SAFE_NAME_RE.match(name):
            raise ManifestError("invalid", f"extensions[{i}].name 必须是合法标识")
        if name in seen:
            raise ManifestError("invalid", f"重复扩展名：{name}")
        seen.add(name)
        ver = _check_semver(item.get("version"), f"extensions[{i}].version")
        repo_ref = _clean_str(item.get("repo_ref", ""), f"extensions[{i}].repo_ref", max_len=300)
        test_ref = _clean_str(item.get("test_ref", ""), f"extensions[{i}].test_ref", max_len=300)
        out.append({"name": name, "version": ver, "repo_ref": repo_ref, "test_ref": test_ref})
    return out


def validate_solution_manifest(payload: Mapping[str, Any]) -> dict[str, Any]:
    """校验并规范化 SolutionManifest；严格派生 ``upgrade_supported``（L3 恒为 False）。"""
    if not isinstance(payload, Mapping):
        raise ManifestError("invalid", "solution manifest 必须是 JSON 对象")
    eid = _check_safe_id(payload.get("engagement_id"), "engagement_id")
    version = _check_semver(payload.get("version"), "version")
    core_version = _check_semver(payload.get("core_version"), "core_version")
    tier = _clean_str(payload.get("customization_tier"), "customization_tier", required=True, max_len=16).upper()
    if tier not in CUSTOMIZATION_TIERS:
        raise ManifestError("invalid", f"customization_tier 必须是 {CUSTOMIZATION_TIERS}")
    kind = _clean_str(payload.get("deliverable_kind", "agent_app"), "deliverable_kind", required=True, max_len=40)
    if kind not in DELIVERABLE_KINDS:
        raise ManifestError("invalid", f"deliverable_kind 必须是 {DELIVERABLE_KINDS}")
    extensions = _normalize_extensions(payload.get("extensions"))
    if tier == "L2" and not extensions:
        raise ManifestError("invalid", "customization_tier=L2 时至少需要声明 1 个扩展（extensions）")
    rollback_ref = _clean_str(payload.get("rollback_ref"), "rollback_ref", required=True, max_len=300)
    runbook_ref = _clean_str(payload.get("runbook_ref", ""), "runbook_ref", max_len=300)
    notes = _clean_str(payload.get("notes", ""), "notes", max_len=1000)
    updated_by = _clean_str(payload.get("updated_by", "fde@local"), "updated_by", required=True, max_len=200)
    updated_at = _clean_str(payload.get("updated_at", ""), "updated_at", max_len=64) or _now_iso()
    # D-015 硬口径：L3 Fork 不承诺跟随核心升级；即使输入带 upgrade_supported=True 也不采信
    upgrade_supported = tier != "L3"
    return {
        "engagement_id": eid,
        "version": version,
        "core_version": core_version,
        "customization_tier": tier,
        "deliverable_kind": kind,
        "extensions": extensions,
        "rollback_ref": rollback_ref,
        "runbook_ref": runbook_ref,
        "upgrade_supported": upgrade_supported,
        "notes": notes,
        "updated_at": updated_at,
        "updated_by": updated_by,
    }


def save_solution_manifest(
    data_dir: Path,
    engagement_id: str,
    *,
    version: str,
    core_version: str,
    customization_tier: str,
    deliverable_kind: str = "agent_app",
    extensions: Sequence[Mapping[str, Any]] = (),
    rollback_ref: str,
    runbook_ref: str = "",
    notes: str = "",
    updated_by: str = "fde@local",
) -> dict[str, Any]:
    """校验并原子写入 SolutionManifest（跨进程互斥，要求所属 Engagement 已存在）。"""
    eid = _check_safe_id(engagement_id, "engagement_id")
    normalized = validate_solution_manifest(
        {
            "engagement_id": eid,
            "version": version,
            "core_version": core_version,
            "customization_tier": customization_tier,
            "deliverable_kind": deliverable_kind,
            "extensions": list(extensions),
            "rollback_ref": rollback_ref,
            "runbook_ref": runbook_ref,
            "notes": notes,
            "updated_at": _now_iso(),
            "updated_by": updated_by,
        }
    )
    path = manifest_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise ManifestError("not_found", f"Engagement 不存在：{eid}") from exc
        state_io.write_json_doc(
            Path(data_dir),
            namespace="solution_manifest",
            doc_key=eid,
            engagement_id=eid,
            file_path=path,
            payload=normalized,
            ensure_ascii=False,
            indent=2,
        )
    return normalized


def load_solution_manifest(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """只读加载并校验 SolutionManifest；无文件返回 None，损坏返回 fail-closed 摘要。"""
    try:
        path = manifest_path(Path(data_dir), engagement_id)
    except ManifestError:
        return None
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="solution_manifest",
            doc_key=engagement_id,
            file_path=path,
        )
        if raw is None:
            return None
        validated = validate_solution_manifest(raw)
        if validated["engagement_id"] != engagement_id:
            raise ManifestError("corrupt", "manifest engagement_id 不匹配")
        return {"present": True, "status": "valid", **validated}
    except (OSError, ValueError, ManifestError, state_io.StateIoError):
        return {
            "present": True,
            "status": "corrupt",
            "engagement_id": engagement_id,
            "upgrade_supported": False,
            "error": "manifest_corrupt",
        }


__all__ = [
    "CUSTOMIZATION_TIERS",
    "DELIVERABLE_KINDS",
    "ManifestError",
    "manifest_path",
    "validate_solution_manifest",
    "save_solution_manifest",
    "load_solution_manifest",
]
