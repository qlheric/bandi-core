#!/usr/bin/env python
"""v3.0.0 历史 M1/飞书遗留层只读退役清点脚本（绝不自动删除任何文件）。

用途：
- 盘点 `v2/bridge/`、`v2/chain.py`、`v2/touch/`、`v2/console/server.py` 等前 FDE 遗留模块的体积、行数、
  引用关系及受影响的 conformance / verify.py 契约测试；
- 产出结构化 JSON 退役清单，待老大正式签署修订 `AGENTS.md` 与 `verify.py` 后，再在独立清理 PR 中执行安全归档。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LEGACY_CANDIDATES: tuple[str, ...] = (
    "v2/bridge",
    "v2/chain.py",
    "v2/touch",
    "v2/console/server.py",
    "v2/console/console.js",
    "v2/console/console-theater.js",
)


def _measure_path(root: Path, rel: str) -> dict[str, Any]:
    target = root / rel
    if not target.exists():
        return {"path": rel, "exists": False, "files": 0, "bytes": 0, "lines": 0}
    if target.is_file():
        raw = target.read_bytes()
        return {
            "path": rel,
            "exists": True,
            "files": 1,
            "bytes": len(raw),
            "lines": raw.count(b"\n"),
        }
    files = [p for p in target.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    total_bytes = sum(p.stat().st_size for p in files)
    total_lines = sum(p.read_bytes().count(b"\n") for p in files)
    return {
        "path": rel,
        "exists": True,
        "files": len(files),
        "bytes": total_bytes,
        "lines": total_lines,
    }


def build_retirement_inventory(repo_root: Path) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    items = [_measure_path(root, rel) for rel in LEGACY_CANDIDATES]
    conformance_files = sorted(
        p.relative_to(root).as_posix()
        for p in (root / "tests" / "conformance").glob("test_*.py")
    ) if (root / "tests" / "conformance").is_dir() else []
    return {
        "schema_version": "bandi-legacy-retirement-audit/1.0",
        "destructive_action_taken": False,
        "requires_explicit_owner_signoff": True,
        "total_files": sum(i["files"] for i in items),
        "total_bytes": sum(i["bytes"] for i in items),
        "total_lines": sum(i["lines"] for i in items),
        "candidates": items,
        "anchored_conformance_tests": conformance_files,
        "prerequisites": [
            "1. 老大正式签署废弃 M1/飞书遗留层决策并修订 AGENTS.md 与 scripts/verify.py；",
            "2. 确认所有测试已迁移至零遗留的 v2.fde.http_app / v2.fde.asgi_app；",
            "3. 在独立清理 PR 中归档上述候选目录并移除 [legacy-feishu] 扩展。",
        ],
    }


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    print(json.dumps(build_retirement_inventory(repo_root), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
