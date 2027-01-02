"""轨道 1 精确 6 个最小工具原语（全部囚禁于隔离沙箱目录内）。"""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Any, Mapping

from .abi import HARNESS_TOOL_PRIMITIVES, HarnessError
from .sandbox_pep import run_sandbox_command

MAX_READ_BYTES = 128 * 1024
MAX_WRITE_BYTES = 256 * 1024
_FORBIDDEN_WRITE_PARTS: frozenset[str] = frozenset({".git", ".ssh", ".aws", ".env"})
_FORBIDDEN_WRITE_SUFFIXES: frozenset[str] = frozenset({".pem", ".key", ".p12", ".pfx"})


def _jail_path(sandbox_dir: Path, rel_path: str) -> tuple[Path, str]:
    raw = str(rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ":" in raw or ".." in raw.split("/"):
        raise HarnessError("path_outside_sandbox", f"禁止越界或绝对路径：{rel_path!r}")
    root = Path(sandbox_dir).resolve()
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise HarnessError("path_outside_sandbox", f"路径逃逸沙箱：{rel_path!r}")
    return target, target.relative_to(root).as_posix()


def _guard_write_target(rel_posix: str) -> None:
    parts = [p.lower() for p in Path(rel_posix).parts]
    if any(p in _FORBIDDEN_WRITE_PARTS or p.startswith(".env.") for p in parts):
        raise HarnessError("forbidden_write_target", f"禁止写入受保护或凭据路径：{rel_posix}")
    if Path(rel_posix).suffix.lower() in _FORBIDDEN_WRITE_SUFFIXES:
        raise HarnessError("forbidden_write_target", f"禁止写入私钥/证书路径：{rel_posix}")


def bandi_sense(workspace_dir: Path | str | None) -> dict[str, Any]:
    """原语 6：只读探测工作区语言栈、非代码交付物与测试范围置信度（多语言混仓缺统一测脚本 fail-closed）。"""
    empty = {
        "exists": False, "languages": [], "noncode_kinds": [], "detected_noncode_suites": [],
        "suggested_track": "code_patch", "detected_runners": [], "has_unified_verifier": False,
        "confidence": "low", "needs_scope_confirmation": True, "scope_chip": "请确认验证范围",
    }
    if not workspace_dir:
        return empty
    root = Path(workspace_dir).resolve()
    if not root.is_dir():
        return {**empty, "scope_chip": "目标目录不存在，请确认验证范围"}

    langs: set[str] = set()
    noncode: set[str] = set()
    noncode_suites: set[str] = set()
    runners: set[str] = set()
    has_unified = (root / "bandi-verifiers.json").is_file() or (root / "Makefile").is_file()
    for cand in (".bandi/noncode-suite.json", "noncode-suite.json"):
        if (root / cand).is_file():
            noncode.add("noncode_suite"); noncode_suites.add(cand)

    if (root / "pyproject.toml").is_file() or (root / "requirements.txt").is_file() or any(root.glob("*.py")):
        langs.add("python"); runners.add("pytest")
    if (root / "package.json").is_file():
        langs.add("node"); runners.add("npm_test")
    if (root / "go.mod").is_file():
        langs.add("go"); runners.add("go_test")
    if (root / "Cargo.toml").is_file():
        langs.add("rust"); runners.add("cargo_test")

    scanned = 0
    for item in root.rglob("*"):
        if scanned >= 200:
            break
        if any(p in ("node_modules", ".venv", ".git", "dist", "__pycache__") for p in item.relative_to(root).parts):
            continue
        scanned += 1
        if not item.is_file():
            continue
        name, suf = item.name.lower(), item.suffix.lower()
        if name == "pyproject.toml" or suf == ".py":
            langs.add("python"); runners.add("pytest")
        elif name == "package.json" or suf in (".ts", ".tsx", ".js"):
            langs.add("node"); runners.add("npm_test")
        elif name == "go.mod" or suf == ".go":
            langs.add("go"); runners.add("go_test")
        elif name == "cargo.toml" or suf == ".rs":
            langs.add("rust"); runners.add("cargo_test")
        elif suf in (".docx", ".xlsx", ".pptx", ".pdf"):
            noncode.add(suf.lstrip("."))
        elif name.endswith(".noncode-suite.json") or name == "noncode-suite.json":
            noncode.add("noncode_suite"); noncode_suites.add(item.relative_to(root).as_posix())

    lang_list, noncode_list = sorted(langs), sorted(noncode)
    suggested_track = "noncode_eval" if (noncode_list and not lang_list) else "code_patch"
    multi_ambig = len(lang_list) > 1 and not has_unified
    empty_ambig = not lang_list and not noncode_list
    needs_confirm = multi_ambig or empty_ambig
    if multi_ambig:
        chip, conf = f"多语言混仓（{'/'.join(lang_list)}）无统一测脚本 · 请确认验证范围", "ambiguous_multi_language"
    elif empty_ambig:
        chip, conf = "未检出语言或非代码套件 · 请确认验证范围", "low"
    else:
        chip = f"已识别非代码交付（{'/'.join(noncode_list)}）" if suggested_track == "noncode_eval" else f"已识别 {'/'.join(lang_list)}（建议运行器：{'/'.join(sorted(runners) or ['unittest'])}）"
        conf = "high"

    return {
        "exists": True, "languages": lang_list, "noncode_kinds": noncode_list,
        "detected_noncode_suites": sorted(noncode_suites),
        "suggested_track": suggested_track, "detected_runners": sorted(runners),
        "has_unified_verifier": has_unified, "confidence": conf,
        "needs_scope_confirmation": needs_confirm, "scope_chip": chip,
    }


def execute_tool_primitive(name: str, arguments: Mapping[str, Any], *, sandbox_dir: Path, approved_command: bool = False) -> dict[str, Any]:
    clean = str(name or "").strip()
    if clean not in HARNESS_TOOL_PRIMITIVES:
        raise HarnessError("unknown_tool", f"禁止调用未注册原语：{clean!r}")
    args = arguments if isinstance(arguments, Mapping) else {}

    if clean == "read_file":
        target, rel = _jail_path(sandbox_dir, str(args.get("path") or ""))
        if not target.is_file():
            return {"ok": False, "error": f"文件不存在：{rel}"}
        lines = target.read_bytes()[:MAX_READ_BYTES].decode("utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line") or 1))
        end = min(len(lines), max(start, int(args.get("end_line") or (start + 199))))
        return {"ok": True, "path": rel, "total_lines": len(lines), "content": "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))}

    if clean == "edit_file":
        target, rel = _jail_path(sandbox_dir, str(args.get("path") or ""))
        _guard_write_target(rel)
        if not target.is_file():
            return {"ok": False, "error": f"待编辑文件不存在：{rel}"}
        old_t, new_t = str(args.get("old_text") or ""), str(args.get("new_text") or "")
        if not old_t:
            return {"ok": False, "error": "old_text 不能为空"}
        cur = target.read_text(encoding="utf-8")
        if cur.count(old_t) != 1:
            return {"ok": False, "error": f"old_text 在 {rel} 中匹配 {cur.count(old_t)} 次（要求精确唯一 1 次）"}
        upd = cur.replace(old_t, new_t, 1)
        if len(upd.encode("utf-8")) > MAX_WRITE_BYTES:
            return {"ok": False, "error": "编辑后文件超过 256 KiB 上限"}
        target.write_text(upd, encoding="utf-8")
        return {"ok": True, "path": rel, "changed": True}

    if clean == "write_file":
        target, rel = _jail_path(sandbox_dir, str(args.get("path") or ""))
        _guard_write_target(rel)
        content = str(args.get("content") or "")
        if len(content.encode("utf-8")) > MAX_WRITE_BYTES:
            return {"ok": False, "error": "写入内容超过 256 KiB 上限"}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "path": rel, "changed": True, "bytes": len(content.encode("utf-8"))}

    if clean == "search_workspace":
        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query 不能为空"}
        glob_pat = str(args.get("glob") or "*").strip() or "*"
        max_hits = max(1, min(60, int(args.get("max_hits") or 30)))
        root, hits = Path(sandbox_dir).resolve(), []
        for fpath in sorted(root.rglob("*")):
            if len(hits) >= max_hits or not fpath.is_file():
                continue
            rel = fpath.relative_to(root).as_posix()
            if any(p in ("node_modules", ".venv", ".git", "__pycache__") for p in Path(rel).parts):
                continue
            if not fnmatch.fnmatch(fpath.name, glob_pat) and not fnmatch.fnmatch(rel, glob_pat):
                continue
            try:
                raw = fpath.read_bytes()[:MAX_READ_BYTES]
            except OSError:
                continue
            if b"\x00" in raw[:1024]:
                continue
            for idx, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
                if query in line:
                    hits.append({"path": rel, "line": idx, "snippet": line.strip()[:180]})
                    if len(hits) >= max_hits:
                        break
        return {"ok": True, "hits": hits, "count": len(hits)}

    if clean == "sandbox_shell":
        return run_sandbox_command(str(args.get("command") or ""), sandbox_dir, timeout_s=float(args.get("timeout_s") or 30.0), approved=approved_command)

    sub = str(args.get("subdir") or "").strip()
    return {"ok": True, "sense": bandi_sense(_jail_path(sandbox_dir, sub)[0] if sub else Path(sandbox_dir).resolve())}


def _schema_specs() -> list[tuple[str, str, dict[str, Any], list[str]]]:
    return [
        ("read_file", "在沙箱内按行号只读查看文件内容", {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"]),
        ("edit_file", "在沙箱内对指定文件执行精确唯一 SEARCH/REPLACE 修改", {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, ["path", "old_text", "new_text"]),
        ("write_file", "在沙箱内创建或覆盖受控文本文件", {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
        ("search_workspace", "在沙箱工作区内按关键词搜索代码或文档行", {"query": {"type": "string"}, "glob": {"type": "string"}, "max_hits": {"type": "integer"}}, ["query"]),
        ("sandbox_shell", "在零凭据隔离沙箱内执行受 PEP 管控的只读或测试命令", {"command": {"type": "string"}, "timeout_s": {"type": "number"}}, ["command"]),
        ("bandi_sense", "探测沙箱工作区的语言栈、非代码套件与推荐验证范围", {"subdir": {"type": "string"}}, []),
    ]


def tool_schemas_openai() -> list[dict[str, Any]]:
    return [{"type": "function", "function": {"name": n, "description": d, "parameters": {"type": "object", "properties": p, "required": r}}} for n, d, p, r in _schema_specs()]


def tool_schemas_anthropic() -> list[dict[str, Any]]:
    return [{"name": n, "description": d, "input_schema": {"type": "object", "properties": p, "required": r}} for n, d, p, r in _schema_specs()]


def canonical_tool_signature(name: str, arguments: Mapping[str, Any]) -> str:
    return f"{name}:{json.dumps(dict(arguments or {}), sort_keys=True, ensure_ascii=False)}"
