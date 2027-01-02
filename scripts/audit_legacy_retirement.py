#!/usr/bin/env python
"""v3.0.0 → v3.2.0 历史 M1/飞书遗留层只读退役清点与测试迁移台账脚本（绝不自动删除任何文件）。

用途：
- 默认输出：盘点 `v2/bridge/`、`v2/chain.py`、`v2/touch/`、`v2/console/server.py` 等前 FDE 遗留模块的体积、行数、
  引用关系及受影响的 conformance 契约测试；
- `--migration-ledger`：通过 Python AST 精确扫描 `tests/unit/` 与 `tests/conformance/` 的实际 `import` 依赖
  （零字符串假阳性），生成逐文件测试迁移台账，区分：
  1. 需迁移到 `v2.fde.http_app` / `v2.fde.asgi_app` 的 FDE/Portal 测试；
  2. 可随旧模块一并归档的纯遗留 M1/飞书/旧控制台测试。
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
from typing import Any

LEGACY_CANDIDATES: tuple[str, ...] = (
    "v2/bridge",
    "v2/chain.py",
    "v2/touch",
    "v2/console/server.py",
    "v2/console/console.js",
    "v2/console/console-theater.js",
)

LEGACY_UNIT_PREFIXES: tuple[str, ...] = (
    "test_touch_",
    "test_m1_",
    "test_orca_",
)

LEGACY_CONSOLE_EXACT: frozenset[str] = frozenset(
    {
        "test_console_adapters.py",
        "test_console_agenthub.py",
        "test_console_api_misc.py",
        "test_console_approvals.py",
        "test_console_artifacts.py",
        "test_console_audit.py",
        "test_console_backup.py",
        "test_console_board.py",
        "test_console_capabilities.py",
        "test_console_executors.py",
        "test_console_hygiene.py",
        "test_console_jobs.py",
        "test_console_lanes.py",
        "test_console_leases.py",
        "test_console_merge_queue.py",
        "test_console_metrics.py",
        "test_console_ops.py",
        "test_console_read_auth.py",
        "test_console_registry.py",
        "test_console_router.py",
        "test_console_run_sync.py",
        "test_console_schedules.py",
        "test_console_server.py",
        "test_console_spawn.py",
        "test_console_sse_client.py",
        "test_console_tasks.py",
        "test_console_worker.py",
        "test_console_worktrees.py",
    }
)

LEGACY_OTHER_EXACT: frozenset[str] = frozenset(
    {
        "test_ai_brief_fetch.py",
        "test_archive_superseded.py",
        "test_budget_mapping.py",
        "test_chain_state_calls.py",
        "test_contract_v05.py",
        "test_daily_report.py",
        "test_daily_watchdog.py",
        "test_data_level_authority.py",
        "test_execution_data_level.py",
        "test_fact_log_rotation.py",
        "test_gateway_log_rotate.py",
        "test_metrics_overdue.py",
        "test_product_intake.py",
        "test_retry_log.py",
        "test_retry_mapping.py",
        "test_reviewer_readonly.py",
        "test_snapshot_migration.py",
        "test_superbrain.py",
        "test_task_approval.py",
        "test_task_sync_fixes.py",
        "test_watchdog_restart.py",
        "test_zai_api.py",
        "test_zcode_adapter.py",
    }
)


def is_legacy_unit_file(filename: str) -> bool:
    """判断单测文件名是否属于历史 M1/飞书/旧控制台兼容分片（核心 FDE/Portal 保持 unmarked）。"""
    name = Path(filename).name
    if name.startswith(LEGACY_UNIT_PREFIXES):
        return True
    return name in LEGACY_CONSOLE_EXACT or name in LEGACY_OTHER_EXACT


def pytest_collection_modifyitems(items: list[Any]) -> None:
    """Pytest 插件钩子（通过 pyproject.toml addopts 加载）：自动给历史单测打 legacy 标记。"""
    import pytest

    legacy_mark = pytest.mark.legacy
    for item in items:
        item_path = Path(str(item.path))
        if item_path.parent.name == "unit" and is_legacy_unit_file(item_path.name):
            item.add_marker(legacy_mark)

LEGACY_IMPORT_PREFIXES: tuple[str, ...] = (
    "v2.bridge",
    "v2.chain",
    "v2.touch",
    "v2.console.server",
    "v2.console.tasks",
    "v2.console.jobs",
    "v2.console.lanes",
    "v2.console.leases",
    "v2.console.merge_queue",
    "v2.console.schedules",
    "v2.console.spawn",
    "v2.console.worktrees",
    "v2.console.agenthub",
    "v2.console.board",
    "v2.console.executors",
    "v2.console.hygiene",
    "v2.console.registry",
    "v2.console.run_sync",
    "v2.console.worker",
    "v2.console.approvals",
    "v2.console.artifacts",
    "v2.console.audit",
    "v2.console.backup",
    "v2.console.metrics",
    "v2.console.ops",
    "v2.console.sse_client",
    "v2.console.adapters",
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


def _match_legacy_module(mod_name: str) -> str | None:
    clean = str(mod_name or "").strip()
    for prefix in LEGACY_IMPORT_PREFIXES:
        if clean == prefix or clean.startswith(prefix + "."):
            return prefix
    return None


def _extract_legacy_imports(py_file: Path) -> list[str]:
    """Use AST import inspection so docstrings/static-assertion strings never cause false positives."""
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
    except SyntaxError:
        return []
    hits: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                matched = _match_legacy_module(alias.name)
                if matched:
                    hits.add(matched)
        elif isinstance(node, ast.ImportFrom) and node.module:
            matched_base = _match_legacy_module(node.module)
            if matched_base:
                hits.add(matched_base)
            else:
                for alias in node.names:
                    matched_full = _match_legacy_module(f"{node.module}.{alias.name}")
                    if matched_full:
                        hits.add(matched_full)
    return sorted(hits)


def _is_fde_or_portal_test(filename: str) -> bool:
    return filename.startswith(
        ("test_fde_", "test_portal_", "test_console_fde_", "test_cr_", "test_phase", "test_frontend_")
    )


def build_migration_ledger(repo_root: Path) -> dict[str, Any]:
    """Generate an AST-verified file-by-file migration ledger for legacy-anchored tests."""
    root = Path(repo_root).resolve()
    harness_migration: list[dict[str, Any]] = []
    retirable_legacy: list[dict[str, Any]] = []
    conformance_anchored: list[dict[str, Any]] = []

    unit_dir = root / "tests" / "unit"
    if unit_dir.is_dir():
        for py_file in sorted(unit_dir.glob("test_*.py")):
            imports = _extract_legacy_imports(py_file)
            if not imports:
                continue
            rel = py_file.relative_to(root).as_posix()
            entry = {
                "file": rel,
                "legacy_imports": imports,
                "recommended_target": (
                    "migrate_to_fde_http_or_asgi_app"
                    if _is_fde_or_portal_test(py_file.name)
                    else "retire_with_legacy_layer"
                ),
            }
            if _is_fde_or_portal_test(py_file.name):
                harness_migration.append(entry)
            else:
                retirable_legacy.append(entry)

    conf_dir = root / "tests" / "conformance"
    conformance_total = 0
    if conf_dir.is_dir():
        for py_file in sorted(conf_dir.glob("test_*.py")):
            conformance_total += 1
            imports = _extract_legacy_imports(py_file)
            if not imports:
                continue
            conformance_anchored.append(
                {
                    "file": py_file.relative_to(root).as_posix(),
                    "legacy_imports": imports,
                    "recommended_target": "review_with_agents_md_signoff",
                }
            )

    return {
        "schema_version": "bandi-legacy-migration-ledger/1.0",
        "destructive_action_taken": False,
        "summary": {
            "fde_portal_tests_needing_harness_migration": len(harness_migration),
            "pure_legacy_unit_tests_retirable_with_modules": len(retirable_legacy),
            "total_legacy_anchored_unit_tests": len(harness_migration) + len(retirable_legacy),
            "conformance_tests_count": len(conformance_anchored),
            "conformance_tests_total": conformance_total,
        },
        "fde_portal_tests_needing_harness_migration": harness_migration,
        "pure_legacy_unit_tests_retirable_with_modules": retirable_legacy,
        "conformance_tests": conformance_anchored,
    }


def build_retirement_inventory(repo_root: Path) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    items = [_measure_path(root, rel) for rel in LEGACY_CANDIDATES]
    conformance_files = (
        sorted(p.relative_to(root).as_posix() for p in (root / "tests" / "conformance").glob("test_*.py"))
        if (root / "tests" / "conformance").is_dir()
        else []
    )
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


RETIRED_LEGACY_PATHS: tuple[str, ...] = (
    "v2/touch",
    "v2/console/server.py",
    "v2/console/console.js",
    "v2/console/console-theater.js",
    "v2/console/index.html",
    "v2/console/jobs.py",
    "v2/console/orca.py",
    "v2/console/schedules.py",
    "scripts/console.py",
    "scripts/feishu_gateway.py",
    "scripts/daily_report.py",
    "scripts/install_autostart.ps1",
    "scripts/install_console_autostart.ps1",
)

RETIRED_PS1_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("retired_feishu_gateway", re.compile(r"feishu_gateway(?:\.py)?", re.IGNORECASE)),
    ("retired_daily_report", re.compile(r"daily_report\.py", re.IGNORECASE)),
    ("retired_console_watchdog", re.compile(r"console_watchdog\.cmd", re.IGNORECASE)),
    ("retired_install_autostart", re.compile(r"install(?:_console)?_autostart\.ps1", re.IGNORECASE)),
    ("retired_v2_touch", re.compile(r"v2[/\\.]touch\b", re.IGNORECASE)),
    ("retired_console_server", re.compile(r"v2[/\\.]console[/\\.]server\b", re.IGNORECASE)),
    ("retired_m1_autostart_ref", re.compile(r"m1_serve\.ps1", re.IGNORECASE)),
    ("hardcoded_dev_repo_path", re.compile(r"[A-Za-z]:[/\\](?:[^'\"\s]*[/\\])?Agentwork_v2\b", re.IGNORECASE)),
)


def _decode_ps1_bytes(raw: bytes) -> str:
    """识别 UTF-8 / UTF-16 LE / UTF-16 BE（含 Windows PowerShell 5.1 默认编码），防 UTF-16 NUL 字节绕过正则。"""
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16-le", errors="replace")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16-be", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    if b"\x00" in raw[:4096]:
        even_nuls = raw[0::2].count(0)
        odd_nuls = raw[1::2].count(0)
        enc = "utf-16-le" if odd_nuls >= even_nuls else "utf-16-be"
        return raw.decode(enc, errors="replace")
    return raw.decode("utf-8", errors="replace")


def _scan_ps1_violations(root: Path) -> list[dict[str, Any]]:
    """扫描活跃 PowerShell 脚本（scripts / deploy / var/ai-briefs 下全部大小写 .ps1），阻断已退役模块、编码绕过与硬编码路径回流。"""
    violations: list[dict[str, Any]] = []
    for scan_dir in ("scripts", "deploy", "var/ai-briefs"):
        base = root / scan_dir
        if not base.is_dir():
            continue
        for cand in sorted(base.rglob("*")):
            if not cand.is_file() or cand.suffix.lower() != ".ps1":
                continue
            rel = cand.relative_to(root).as_posix()
            try:
                raw = cand.read_bytes()
            except OSError:
                violations.append({"file": rel, "patterns": ["ps1_read_error"]})
                continue
            text = _decode_ps1_bytes(raw)
            hits: list[str] = []
            for tag, pat in RETIRED_PS1_PATTERNS:
                if tag == "retired_m1_autostart_ref" and rel == "scripts/m1_serve.ps1":
                    continue
                if pat.search(text):
                    hits.append(tag)
            if hits:
                violations.append({"file": rel, "patterns": sorted(set(hits))})
    return violations

RETIRED_IMPORT_PREFIXES: tuple[str, ...] = (
    "v2.touch",
    "v2.console.server",
    "v2.console.jobs",
    "v2.console.lanes",
    "v2.console.leases",
    "v2.console.merge_queue",
    "v2.console.schedules",
    "v2.console.spawn",
    "v2.console.worktrees",
    "v2.console.agenthub",
    "v2.console.board",
    "v2.console.executors",
    "v2.console.hygiene",
    "v2.console.registry",
    "v2.console.run_sync",
    "v2.console.worker",
    "v2.console.approvals",
    "v2.console.artifacts",
    "v2.console.backup",
    "v2.console.metrics",
    "v2.console.ops",
    "v2.console.orca",
    "v2.console.orca_watch",
    "v2.console.agent_adapters",
    "v2.console.agent_contract",
    "v2.console.api_misc",
    "v2.console.capabilities",
    "v2.console.dispatch_routes",
    "v2.console.executors_adapters",
    "v2.console.model_catalog",
    "v2.console.orchestrator",
    "v2.console.orchestrator_roles",
    "v2.console.router",
    "v2.console.run_labels",
    "v2.console.runtime_probes",
    "v2.console.trace",
    "v2.console.zai_api",
    "lark_oapi",
)


FROZEN_CONFORMANCE_PREFIXES: tuple[str, ...] = (
    "v2.approval",
    "v2.domain",
    "v2.gate",
    "v2.governance",
    "v2.memory",
    "v2.scheduler",
    "v2.worker",
)

FROZEN_BOUNDARY_DIRS: tuple[str, ...] = ("v2/fde", "v2/harness", "v2/portal")


def verify_retired_clean(repo_root: Path) -> dict[str, Any]:
    """v3.3.0 退役防回流守卫 + v4.5.1 冻结契约参考包边界守卫。"""
    root = Path(repo_root).resolve()
    lingering_paths = [rel for rel in RETIRED_LEGACY_PATHS if (root / rel).exists()]
    import_violations: list[dict[str, Any]] = []
    frozen_boundary_violations: list[dict[str, Any]] = []
    for scan_dir in ("v2", "scripts", "tests", "var/ai-briefs"):
        base = root / scan_dir
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            if "__pycache__" in py_file.parts:
                continue
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
            except SyntaxError:
                continue
            rel_posix = py_file.relative_to(root).as_posix()
            check_frozen = any(rel_posix == d or rel_posix.startswith(d + "/") for d in FROZEN_BOUNDARY_DIRS)
            hits: set[str] = set()
            frozen_hits: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for pref in RETIRED_IMPORT_PREFIXES:
                            if alias.name == pref or alias.name.startswith(pref + "."):
                                hits.add(pref)
                        if check_frozen:
                            for pref in FROZEN_CONFORMANCE_PREFIXES:
                                if alias.name == pref or alias.name.startswith(pref + "."):
                                    frozen_hits.add(pref)
                elif isinstance(node, ast.ImportFrom):
                    mod_name = str(node.module or "")
                    if node.level > 0:
                        rel_parts = list(py_file.relative_to(root).with_suffix("").parts)
                        pkg_parts = rel_parts[:-1]
                        base_parts = pkg_parts[: max(0, len(pkg_parts) - node.level + 1)]
                        mod_name = ".".join(base_parts + ([mod_name] if mod_name else []))
                    if mod_name:
                        for pref in RETIRED_IMPORT_PREFIXES:
                            if mod_name == pref or mod_name.startswith(pref + "."):
                                hits.add(pref)
                        if check_frozen:
                            for pref in FROZEN_CONFORMANCE_PREFIXES:
                                if mod_name == pref or mod_name.startswith(pref + "."):
                                    frozen_hits.add(pref)
                    for alias in node.names:
                        full = f"{mod_name}.{alias.name}" if mod_name else str(alias.name)
                        for pref in RETIRED_IMPORT_PREFIXES:
                            if full == pref or full.startswith(pref + "."):
                                hits.add(pref)
                        if check_frozen:
                            for pref in FROZEN_CONFORMANCE_PREFIXES:
                                if full == pref or full.startswith(pref + "."):
                                    frozen_hits.add(pref)
            if hits:
                import_violations.append({"file": rel_posix, "imports": sorted(hits)})
            if frozen_hits:
                frozen_boundary_violations.append({"file": rel_posix, "imports": sorted(frozen_hits)})
    ps1_violations = _scan_ps1_violations(root)
    has_feishu_extra = False
    pyproject_path = root / "pyproject.toml"
    if pyproject_path.is_file():
        import tomllib

        parsed_proj = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        opt_deps = (parsed_proj.get("project") or {}).get("optional-dependencies") or {}
        deps = list((parsed_proj.get("project") or {}).get("dependencies") or [])
        all_specs = deps + [s for items in opt_deps.values() for s in (items or [])]
        has_feishu_extra = ("legacy-feishu" in opt_deps) or any("lark-oapi" in str(s).lower() for s in all_specs)
    ok = (
        not lingering_paths
        and not import_violations
        and not frozen_boundary_violations
        and not ps1_violations
        and not has_feishu_extra
    )
    return {
        "schema_version": "bandi-legacy-retired-guard/1.0",
        "ok": ok,
        "lingering_paths": lingering_paths,
        "import_violations": import_violations,
        "frozen_boundary_violations": frozen_boundary_violations,
        "ps1_violations": ps1_violations,
        "has_legacy_feishu_extra": has_feishu_extra,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读盘点历史 M1/飞书遗留层、迁移台账与 v3.3 退役防回流守卫")
    parser.add_argument(
        "--migration-ledger",
        action="store_true",
        help="仅输出 AST 精确扫描的逐文件测试迁移台账 JSON",
    )
    parser.add_argument(
        "--include-ledger",
        action="store_true",
        help="在默认退役清单中附加 migration_ledger 字段",
    )
    parser.add_argument(
        "--check-retired-clean",
        action="store_true",
        help="校验 v3.3.0 已退役飞书/旧控制台模块无残留、无回流导入（不洁返回退出码 2）",
    )
    args = parser.parse_args(argv)
    repo_root = Path(__file__).resolve().parent.parent
    if args.check_retired_clean:
        guard = verify_retired_clean(repo_root)
        print(json.dumps(guard, ensure_ascii=False, indent=2))
        return 0 if guard["ok"] else 2
    if args.migration_ledger:
        payload: dict[str, Any] = build_migration_ledger(repo_root)
    else:
        payload = build_retirement_inventory(repo_root)
        if args.include_ledger:
            payload["migration_ledger"] = build_migration_ledger(repo_root)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
