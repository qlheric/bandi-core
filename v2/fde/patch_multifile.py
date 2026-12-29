"""跨文件 1-Hop 聚焦切片与自适应分治修补上下文构建器（v4.3.0 Wave 2）。

设计原则（零开销 Fast-Path + 按需跨文件聚焦）：
1. 单文件低复杂度任务默认走 Fast-Path（`triggered=False`，0 额外 token、0 额外延迟）；
2. 仅当满足以下任一信号时触发 1-Hop 跨文件聚焦：
   - 调用方显式指定 `strategy="planned_multifile"`；
   - TDRL 失败复修强制聚焦（`force_focus=True`）；
   - Red-phase / Docker 失败堆栈命中 `>= 2` 个非测试源码文件，或失败测试文件在 Repo-Map 中直接导入了 `>= 2` 个非测试源码模块；
3. 严格安全边界：仅读取工作区内合法非符号链接、非敏感、非测试源码文件，按字符预算截取并执行 PII/密钥脱敏与防间接提示注入中和。
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from . import edge_bridge, patch_sandbox, security_primitives

SUPPORTED_PATCH_STRATEGIES: tuple[str, ...] = ("auto", "fast", "planned_multifile")
_MAX_FOCUS_FILES = 4
_MAX_EXCERPT_CHARS_PER_FILE = 2200
_MAX_TOTAL_EXCERPT_CHARS = 7600

# 匹配 Python/Node/Go/Rust 失败堆栈中的相对/容器路径（含 /workspace/... 与 file:///workspace/...）
_TRACE_PATH_RE = re.compile(
    r"""(?<![A-Za-z0-9_])(?:file://)?(?:/workspace/)?([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.(?:py|mjs|cjs|js|ts|tsx|go|rs))(?::(\d+))?"""
)
_PY_IMPORT_RE = re.compile(r"^\s*(?:from\s+([A-Za-z0-9_.]+)\s+import|import\s+([A-Za-z0-9_.]+))", re.MULTILINE)
_JS_IMPORT_RE = re.compile(r"""(?:from\s+['"](\.[^'"]+)['"]|import\s*\(\s*['"](\.[^'"]+)['"]\s*\))""")


def _safe_rel_source_file(ws_root: Path, rel_candidate: str) -> str | None:
    rel = str(rel_candidate or "").strip().replace("\\", "/").lstrip("./")
    if not rel or rel.startswith("/") or ":" in rel or ".." in rel.split("/"):
        return None
    blocked, _code = patch_sandbox._is_sensitive_or_blocked_relpath(rel)
    if blocked:
        return None
    cand = ws_root / rel
    if cand.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(cand)):
        return None
    try:
        resolved = cand.resolve()
        if not resolved.is_relative_to(ws_root) or not resolved.is_file():
            return None
        return resolved.relative_to(ws_root).as_posix()
    except OSError:
        return None


def extract_traceback_files(workspace: Path, traceback_text: str) -> tuple[list[str], list[str]]:
    """从测试失败堆栈中提取合法存在的 `(source_files, test_files)`（去重保序）。"""
    ws_root = Path(workspace).resolve()
    text = str(traceback_text or "")
    src_files: list[str] = []
    test_files: list[str] = []
    seen: set[str] = set()
    for m in _TRACE_PATH_RE.finditer(text):
        rel = _safe_rel_source_file(ws_root, m.group(1))
        if not rel or rel in seen:
            continue
        seen.add(rel)
        if patch_sandbox.is_test_file_relpath(rel):
            test_files.append(rel)
        else:
            src_files.append(rel)
    return src_files, test_files


def _discover_local_imports_for_file(ws_root: Path, rel_path: str) -> list[str]:
    """轻量静态提取单个文件直接导入的仓内 1-hop 本地源码模块（Python/JS/TS）。"""
    cand = ws_root / rel_path
    try:
        raw = cand.read_text(encoding="utf-8", errors="replace")[:32_768]
    except OSError:
        return []
    found: list[str] = []
    seen: set[str] = set()
    suffix = cand.suffix.lower()

    def _add(rel_cand: str) -> None:
        resolved = _safe_rel_source_file(ws_root, rel_cand)
        if resolved and resolved != rel_path and not patch_sandbox.is_test_file_relpath(resolved) and resolved not in seen:
            seen.add(resolved)
            found.append(resolved)

    if suffix == ".py":
        pkg_parts = Path(rel_path).parent.parts

        def _add_module_candidates(mod_dotted: str, *, level: int = 0) -> None:
            sub = mod_dotted.replace(".", "/") if mod_dotted else ""
            if level > 0:
                base_parts = pkg_parts[: max(0, len(pkg_parts) - (level - 1))]
                prefix = "/".join(base_parts)
                joined = f"{prefix}/{sub}".strip("/")
                if joined:
                    _add(f"{joined}.py")
                    _add(f"{joined}/__init__.py")
            elif sub:
                _add(f"{sub}.py")
                _add(f"{sub}/__init__.py")
                parts = mod_dotted.split(".")
                if len(parts) > 1:
                    _add("/".join(parts[:-1]) + ".py")

        parsed_ast: ast.AST | None = None
        try:
            parsed_ast = ast.parse(raw)
        except SyntaxError:
            parsed_ast = None

        if parsed_ast is not None:
            for node in ast.walk(parsed_ast):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        mod_name = str(alias.name or "").strip()
                        if mod_name:
                            _add_module_candidates(mod_name, level=0)
                elif isinstance(node, ast.ImportFrom):
                    lvl = int(node.level or 0)
                    base_mod = str(node.module or "").strip()
                    if base_mod:
                        _add_module_candidates(base_mod, level=lvl)
                    for alias in node.names:
                        aname = str(alias.name or "").strip()
                        if not aname or aname == "*":
                            continue
                        combined = f"{base_mod}.{aname}" if base_mod else aname
                        _add_module_candidates(combined, level=lvl)
        else:
            for m in _PY_IMPORT_RE.finditer(raw):
                mod_name = str(m.group(1) or m.group(2) or "").strip()
                if not mod_name:
                    continue
                if mod_name.startswith("."):
                    dots = len(mod_name) - len(mod_name.lstrip("."))
                    _add_module_candidates(mod_name.lstrip("."), level=dots)
                else:
                    _add_module_candidates(mod_name, level=0)
    elif suffix in (".js", ".mjs", ".cjs", ".ts", ".tsx"):
        parent_dir = Path(rel_path).parent
        for m in _JS_IMPORT_RE.finditer(raw):
            spec = str(m.group(1) or m.group(2) or "").strip()
            if not spec:
                continue
            rel_base = os.path.normpath(str(parent_dir / spec)).replace("\\", "/")
            if rel_base.startswith(".."):
                continue
            _add(rel_base)
            for ext in (".mjs", ".js", ".ts", ".tsx", "/index.mjs", "/index.js", "/index.ts"):
                _add(f"{rel_base}{ext}")
    return found


def build_focused_multifile_context(
    workspace: Path,
    *,
    traceback_text: str = "",
    strategy: str = "auto",
    force_focus: bool = False,
    seed_files: Sequence[str] = (),
    max_files: int = _MAX_FOCUS_FILES,
) -> dict[str, Any]:
    """按需构建跨文件 1-Hop 聚焦源码切片与分治修补指引。"""
    clean_strategy = str(strategy or "auto").strip().lower()
    if clean_strategy not in SUPPORTED_PATCH_STRATEGIES:
        clean_strategy = "auto"
    if clean_strategy == "fast" and not force_focus:
        return {
            "triggered": False,
            "strategy": clean_strategy,
            "reason": "fast_path",
            "focus_files": [],
            "import_edges": [],
            "prompt_section": "",
        }

    ws_root = Path(workspace).resolve()
    trace_src, trace_tests = extract_traceback_files(ws_root, traceback_text)

    # 结合 1-hop 导入边（测试导入的业务模块 + 业务模块之间互相调用）
    ranked_src: list[str] = []
    seen_src: set[str] = set()
    edges: list[tuple[str, str]] = []

    def _push_src(rel: str) -> None:
        if rel not in seen_src and not patch_sandbox.is_test_file_relpath(rel):
            seen_src.add(rel)
            ranked_src.append(rel)

    for s in seed_files:
        safe = _safe_rel_source_file(ws_root, s)
        if safe:
            _push_src(safe)
    for s in trace_src:
        _push_src(s)

    # 从失败测试文件和失败源码展开 1-hop 依赖边
    for tf in trace_tests[:3]:
        for dep in _discover_local_imports_for_file(ws_root, tf):
            edges.append((tf, dep))
            _push_src(dep)
    for sf in list(ranked_src)[:4]:
        for dep in _discover_local_imports_for_file(ws_root, sf):
            edges.append((sf, dep))
            _push_src(dep)

    # 借助 Repo-Map 全局入度排序补齐缺失上下文（仅当 planned_multifile 或已有跨文件信号时）
    repo_map_files: list[str] = []
    if clean_strategy == "planned_multifile" or force_focus or len(ranked_src) >= 2:
        try:
            rmap = edge_bridge.build_repo_map_fast(ws_root, max_files=64, max_chars=2400)
            for item in (rmap.get("ranked_files") or rmap.get("files") or []):
                if isinstance(item, Mapping):
                    rel = _safe_rel_source_file(ws_root, str(item.get("path") or ""))
                    if rel and not patch_sandbox.is_test_file_relpath(rel):
                        repo_map_files.append(rel)
        except Exception:  # noqa: BLE001 - Repo-Map 不可用时降级为纯本地 1-hop 扫描
            repo_map_files = []

    for rel in repo_map_files:
        if len(ranked_src) >= max(1, min(int(max_files), _MAX_FOCUS_FILES)):
            break
        _push_src(rel)

    is_multifile = len(ranked_src) >= 2
    should_trigger = bool(force_focus or clean_strategy == "planned_multifile" or is_multifile)
    if not should_trigger or not ranked_src:
        return {
            "triggered": False,
            "strategy": clean_strategy,
            "reason": "single_file_fast_path",
            "focus_files": ranked_src[:1],
            "import_edges": edges[:8],
            "prompt_section": "",
        }

    bounded_limit = max(1, min(int(max_files), _MAX_FOCUS_FILES))
    selected = ranked_src[:bounded_limit]
    blocks: list[str] = []
    total_chars = 0
    for rel in selected:
        if total_chars >= _MAX_TOTAL_EXCERPT_CHARS:
            break
        try:
            raw_content = (ws_root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        char_cap = min(_MAX_EXCERPT_CHARS_PER_FILE, _MAX_TOTAL_EXCERPT_CHARS - total_chars)
        sliced = raw_content[:char_cap]
        truncated = len(raw_content) > char_cap
        clean_code = edge_bridge.neutralize_high_risk_text(
            security_primitives.scrub_text_pii_and_secrets(sliced, max_len=char_cap)
        )
        total_chars += len(clean_code)
        note = "（已按预算截断）" if truncated else "（完整原文）"
        blocks.append(f"### FILE: {rel} {note}\n```\n{clean_code}\n```")

    if not blocks:
        return {
            "triggered": False,
            "strategy": clean_strategy,
            "reason": "no_readable_focus_files",
            "focus_files": [],
            "import_edges": [],
            "prompt_section": "",
        }

    edge_lines = [f"- `{a}` -> `{b}`" for a, b in edges[:8]]
    edge_block = ("\n涉及的 1-Hop 调用/依赖边：\n" + "\n".join(edge_lines) + "\n") if edge_lines else ""
    section = (
        "\n\n## 跨文件 1-Hop 聚焦诊断与分治修补计划（自动提取可编辑源码原文）\n"
        f"本次失败涉及 {len(selected)} 个关联源码文件：{', '.join(f'`{p}`' for p in selected)}。"
        f"{edge_block}\n"
        "请按以下两步一次性输出原子跨文件补丁（禁止修改测试文件）：\n"
        "1. 逐文件对照下方精确原文，确认每个文件内的独立根因与上下游契约一致性（例如精度/舍入/边界周期是否在上下游协同生效）；\n"
        "2. 直接在同一回复中连续输出所有需要修改文件的 `FILE: <路径>` + `<<<<<<< SEARCH` / `=======` / `>>>>>>> REPLACE` 块（未改动的文件不要输出空块）。\n\n"
        + "\n\n".join(blocks)
        + "\n"
    )
    return {
        "triggered": True,
        "strategy": clean_strategy,
        "reason": "planned_multifile" if clean_strategy == "planned_multifile" else ("tdrl_focus" if force_focus else "multifile_traceback"),
        "focus_files": selected,
        "import_edges": [{"from": a, "to": b} for a, b in edges[:8]],
        "prompt_section": section,
    }


__all__ = [
    "SUPPORTED_PATCH_STRATEGIES",
    "extract_traceback_files",
    "build_focused_multifile_context",
]
