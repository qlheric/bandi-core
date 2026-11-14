"""Super Brain 只读知识源（S1）——班底的能力/治理目录，不是运行时记忆。

边界：
- 只读扫描白名单目录，不写 vault；
- 只取 `status=live`、未过 `reviewDue`（默认）；
- 能力包/Context Pack 只拿**指针 + hash**，不复制正文；
- 不把 Super Brain 当 memory store，也不自动回灌。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

DEFAULT_ROOT = Path(os.environ.get("BANDI_SUPERBRAIN_ROOT") or r"G:\Obsidian\超级大脑")
CATEGORIES = ("10-岗位", "20-能力域", "30-工程", "40-治理", "90-来源与审查")
SKIP_DIRS = {"_模板", ".obsidian", ".aoci", ".git", "__pycache__"}


class SuperBrainError(RuntimeError):
    """知识源读取/路径不合法。"""


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    path: str
    category: str
    status: str
    type: str
    version: str
    role: str
    stage: str
    triggers: tuple[str, ...]
    updated: str
    review_due: str
    hash: str
    size: int
    sources: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "path": self.path,
            "category": self.category,
            "status": self.status,
            "type": self.type,
            "version": self.version,
            "role": self.role,
            "stage": self.stage,
            "triggers": list(self.triggers),
            "updated": self.updated,
            "review_due": self.review_due,
            "hash": self.hash,
            "size": self.size,
            "sources": list(self.sources),
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, Any] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if not sep:
            continue
        clean = value.strip()
        if clean.startswith("[") and clean.endswith("]"):
            meta[key.strip()] = [item.strip().strip("'\"") for item in clean[1:-1].split(",") if item.strip()]
        else:
            meta[key.strip()] = clean.strip("'\"")
    return meta


def _is_stale(review_due: str) -> bool:
    if not review_due:
        return False
    try:
        due = datetime.fromisoformat(review_due).date()
    except ValueError:
        return False
    return due < date.today()


def _safe_id(value: str) -> str:
    text = str(value or "").strip()
    if not text or not re.fullmatch(r"[A-Za-z0-9_.:-]+", text):
        raise SuperBrainError(f"知识 id 不合法：{value!r}")
    return text


def _scan(root: Path, include_non_live: bool, include_stale: bool) -> list[Entry]:
    root = Path(root).resolve()
    if not root.is_dir():
        raise SuperBrainError(f"Super Brain 根目录不存在：{root}")
    entries: list[Entry] = []
    for category in CATEGORIES:
        base = root / category
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md")):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            meta = _frontmatter(path)
            entry_id = str(meta.get("id") or "").strip()
            if not entry_id:
                continue
            status = str(meta.get("status") or "draft").strip()
            if not include_non_live and status != "live":
                continue
            review_due = str(meta.get("reviewDue") or meta.get("review_due") or "").strip()
            if not include_stale and _is_stale(review_due):
                continue
            triggers_raw = meta.get("triggers") or []
            triggers = tuple(triggers_raw if isinstance(triggers_raw, list) else [str(triggers_raw)])
            sources_raw = meta.get("sources") or []
            sources = tuple(sources_raw if isinstance(sources_raw, list) else [str(sources_raw)])
            entries.append(Entry(
                id=entry_id,
                title=str(meta.get("title") or path.stem),
                path=str(path.relative_to(root)),
                category=category,
                status=status,
                type=str(meta.get("type") or ""),
                version=str(meta.get("version") or ""),
                role=str(meta.get("role") or ""),
                stage=str(meta.get("stage") or ""),
                triggers=triggers,
                updated=str(meta.get("updated") or ""),
                review_due=review_due,
                hash=_sha256(path),
                size=path.stat().st_size,
                sources=sources,
            ))
    entries.sort(key=lambda item: (item.category, item.id))
    return entries


def catalog(root: Path | None = None, *, include_non_live: bool = False, include_stale: bool = False) -> list[dict[str, Any]]:
    return [item.as_dict() for item in _scan(Path(root or DEFAULT_ROOT), include_non_live, include_stale)]


def get(entry_id: str, root: Path | None = None, *, include_stale: bool = True) -> dict[str, Any]:
    wanted = _safe_id(entry_id)
    for item in _scan(Path(root or DEFAULT_ROOT), True, include_stale):
        if item.id == wanted:
            return item.as_dict()
    raise SuperBrainError(f"没有这个知识条目：{entry_id}")


def search(query: str, root: Path | None = None, *, limit: int = 20, include_stale: bool = False) -> list[dict[str, Any]]:
    text = str(query or "").strip().lower()
    if not text:
        return catalog(root, include_stale=include_stale)[:limit]
    tokens = [part for part in re.split(r"\s+", text) if part]
    scored: list[tuple[int, Entry]] = []
    for item in _scan(Path(root or DEFAULT_ROOT), False, include_stale):
        haystack = " ".join((item.id, item.title, " ".join(item.triggers), item.path)).lower()
        score = sum(2 if token in item.title.lower() else 1 for token in tokens if token in haystack)
        if score:
            scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], pair[1].id))
    return [item.as_dict() for _score, item in scored[:max(1, min(int(limit), 100))]]


def read(entry_id: str, root: Path | None = None, *, max_chars: int = 12000) -> dict[str, Any]:
    base = Path(root or DEFAULT_ROOT).resolve()
    data = get(entry_id, base, include_stale=True)
    path = (base / data["path"]).resolve()
    if not str(path).startswith(str(base)):
        raise SuperBrainError("知识路径越界")
    text = path.read_text(encoding="utf-8", errors="replace")
    return {
        **data,
        "body": text[:max(1000, int(max_chars))],
        "truncated": len(text) > max(1000, int(max_chars)),
    }


def mount_pointers(workspace: Path, entry_ids: Iterable[str], root: Path | None = None) -> dict[str, Any]:
    """把选中知识挂成指针（不复制正文）；Agent 读原文，manifest 可核。"""
    base = Path(root or DEFAULT_ROOT).resolve()
    target = Path(workspace).resolve() / ".bandi" / "knowledge"
    target.mkdir(parents=True, exist_ok=True)
    installed: list[dict[str, Any]] = []
    for entry_id in entry_ids:
        data = get(entry_id, base, include_stale=True)
        safe = _safe_id(data["id"])
        pointer = target / (safe + ".md")
        pointer.write_text(
            "\n".join([
                "# Super Brain pointer",
                "",
                f"- id: {data['id']}",
                f"- title: {data['title']}",
                f"- source: {base / data['path']}",
                f"- hash: {data['hash']}",
                f"- version: {data['version']}",
                f"- status: {data['status']}",
                "",
                "只读；正文以 source 为准，不在此复制。",
            ]) + "\n",
            encoding="utf-8",
        )
        installed.append({**data, "pointer": str(pointer)})
    manifest = {"root": str(base), "count": len(installed), "entries": installed}
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


__all__ = ["CATEGORIES", "DEFAULT_ROOT", "Entry", "SuperBrainError", "catalog", "get", "mount_pointers", "read", "search"]
