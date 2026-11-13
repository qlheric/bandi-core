"""能力包（Capability Packs）——把技能按任务装配到隔离工作区。

## 为什么

多 Agent 不应该共享一份全局技能目录：任务需要什么能力，就装什么；
装完写清单/哈希，可核、可回收，不污染 `~/.claude` / `~/.dsh` / `~/.kimi`。

## 本版范围

- 从白名单技能根发现 `SKILL.md`（DSH/Super Brain/本机技能）；
- 生成能力包清单（id/name/version/hash/permissions/verify）；
- `mount(workspace, packs, agent)` 复制到
  `<workspace>/.capabilities/<agent>/skills/<pack>/` 并写 `manifest.json`；
- **不自动执行安装脚本、不碰全局配置**。

真正让 harness 加载这些技能，由 T6 后续的 adapter 注入（`--skills-dir` / 配置目录）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

#: 允许作为能力来源的根（**白名单**；不在里面的目录不读）。
DEFAULT_ROOTS: tuple[Path, ...] = (
    Path(r"G:\DSH-Home\skills"),
    Path(r"C:\Users\38628\.dsh\skills"),
)

MAX_PACKS = 300

#: 各 harness 的项目级技能目录（工作区内；不是全局配置）。
HARNESS_SKILL_PATHS = {
    "claude-code": ".claude/skills",
    "kimi-code": ".kimi/skills",
    "dsh": ".dsh/skills",
}
_SAFE_ID = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.")


class CapabilityError(RuntimeError):
    """能力包发现/装配失败。"""


def _safe_id(value: str) -> str:
    text = str(value or "").strip()
    if not text or any(ch not in _SAFE_ID for ch in text):
        raise CapabilityError(f"能力 id 不安全：{value!r}")
    return text


def _read_frontmatter(skill_file: Path) -> dict[str, str]:
    try:
        text = skill_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


@dataclass(frozen=True)
class CapabilityPack:
    id: str
    name: str
    description: str
    version: str
    source: Path
    skill_file: Path
    hash: str
    permissions: tuple[str, ...] = ("read",)
    verify: str = ""
    compatible: tuple[str, ...] = ("*",)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "source": str(self.source),
            "hash": self.hash,
            "permissions": list(self.permissions),
            "verify": self.verify,
            "compatible": list(self.compatible),
        }


def discover(roots: Iterable[Path] | None = None) -> list[CapabilityPack]:
    """扫描白名单根下的技能目录；同 id 先到先得。"""
    packs: list[CapabilityPack] = []
    seen: set[str] = set()
    for root in roots or DEFAULT_ROOTS:
        root = Path(root)
        if not root.is_dir():
            continue
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            if len(packs) >= MAX_PACKS:
                return packs
            if not child.is_dir() or child.name in seen:
                continue
            skill = child / "SKILL.md"
            if not skill.is_file():
                continue
            pack_id = _safe_id(child.name)
            meta = _read_frontmatter(skill)
            packs.append(CapabilityPack(
                id=pack_id,
                name=str(meta.get("name") or pack_id),
                description=str(meta.get("description") or "")[:300],
                version=str(meta.get("version") or "0.1.0"),
                source=child,
                skill_file=skill,
                hash=_sha256(skill),
                permissions=("read",),
                verify=str(meta.get("verify") or ""),
                compatible=("*",),
            ))
            seen.add(pack_id)
    return packs


def get_pack(pack_id: str, roots: Iterable[Path] | None = None) -> CapabilityPack:
    wanted = _safe_id(pack_id)
    for pack in discover(roots):
        if pack.id == wanted:
            return pack
    raise CapabilityError(f"没有这个能力包：{pack_id}")


def mount(
    workspace: Path,
    pack_ids: Iterable[str],
    *,
    agent: str = "generic",
    roots: Iterable[Path] | None = None,
) -> dict[str, Any]:
    """把能力包复制到任务工作区（**不碰全局**），返回 manifest。"""
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise CapabilityError(f"工作区不存在：{workspace}")
    agent_id = _safe_id(agent)
    base = workspace / ".capabilities" / agent_id / "skills"
    base.mkdir(parents=True, exist_ok=True)
    installed: list[dict[str, Any]] = []
    for pack_id in pack_ids:
        pack = get_pack(pack_id, roots)
        targets = [base / pack.id]
        harness_rel = HARNESS_SKILL_PATHS.get(agent_id)
        if harness_rel:
            targets.append(workspace / harness_rel / pack.id)
        for target in targets:
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(
                pack.source, target,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"),
            )
        installed.append({
            **pack.as_dict(),
            "installed_at": time.time(),
            "target": str(targets[0]),
            "harness_target": str(targets[1]) if len(targets) > 1 else "",
        })
    manifest = {
        "workspace": str(workspace),
        "agent": agent_id,
        "installed": installed,
        "count": len(installed),
    }
    manifest_path = workspace / ".capabilities" / agent_id / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def list_packs(roots: Iterable[Path] | None = None) -> list[dict[str, Any]]:
    return [pack.as_dict() for pack in discover(roots)]


__all__ = [
    "CapabilityError",
    "CapabilityPack",
    "DEFAULT_ROOTS",
    "discover",
    "get_pack",
    "list_packs",
    "mount",
]
