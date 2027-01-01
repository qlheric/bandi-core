"""Tier-0 零宿主机 RCE 静态/AST/反作弊/Rust/WASM 补丁验真模块（v4.2.0 从 patch_sandbox.py 拆分）。

安全红线：
1. 绝不执行目标工作区任何代码或测试脚本；
2. AST 检查严格基于语法树节点（遵守 keyword-scan-detector，注释/字符串零误报）；
3. 默认 `allow_test_file_edits=False` 物理拦截修改测试文件（防 Reward Hacking 删断言骗过 Tier-1）。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import tempfile
import tomllib
from typing import Any, Callable, Mapping, Sequence

from . import edge_bridge, security_primitives, wasm_sandbox

_DANGEROUS_CALL_NAMES: frozenset[str] = frozenset({"eval", "exec", "compile", "__import__"})
_OS_DANGEROUS_ATTRS: frozenset[str] = frozenset(
    {
        "system",
        "popen",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
    }
)
_SUBPROCESS_CALL_ATTRS: frozenset[str] = frozenset(
    {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
)
_SUBPROCESS_ALWAYS_SHELL_ATTRS: frozenset[str] = frozenset({"getoutput", "getstatusoutput"})
_SQL_KW_NAMES: frozenset[str] = frozenset({"sql", "query", "statement", "stmt", "command"})

_TEST_DIR_NAMES: frozenset[str] = frozenset(
    {"tests", "test", "__tests__", "spec", "specs", "testdata", "fixtures"}
)
_TEST_FILE_RE = re.compile(
    r"^(?:"
    r"test_.*\.py|"
    r".*_test\.py|"
    r"conftest\.py|"
    r".*\.(?:test|spec)\.(?:[cm]?[jt]sx?)|"
    r".*_test\.go|"
    r".*_test\.rs|"
    r".*_spec\.rb|"
    r".*Tests?\.cs|"
    r".*Tests?\.java"
    r")$",
    re.IGNORECASE,
)
_TEST_RUNNER_CONFIG_NAMES: frozenset[str] = frozenset(
    {
        "pytest.ini",
        "pyproject.toml",
        "setup.cfg",
        "tox.ini",
        "package.json",
        "package-lock.json",
        "cargo.toml",
        "cargo.lock",
        "go.mod",
        "go.sum",
        "makefile",
        "jest.config.js",
        "jest.config.ts",
        "jest.config.mjs",
        "jest.config.cjs",
        "vitest.config.js",
        "vitest.config.ts",
        "vitest.config.mjs",
    }
)
# 绝对禁止补丁创建/修改的测试运行器劫持入口（即便 allow_test_file_edits=True 也物理阻断）
_HARNESS_HIJACK_FILENAMES: frozenset[str] = frozenset(
    {"sitecustomize.py", "usercustomize.py", "pytest.py", "unittest.py", "_pytest.py", "nose.py", "build.rs"}
)
_HARNESS_HIJACK_DIRS: frozenset[str] = frozenset({"sitecustomize", "usercustomize", "pytest", "unittest", "_pytest"})


def is_harness_hijack_relpath(rel_posix: str) -> bool:
    """判定路径是否试图通过 Python/Rust 启动钩子或同名遮蔽包劫持 Tier-1 测试框架（无条件阻断）。"""
    clean = str(rel_posix or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        return False
    parts = [p.lower() for p in clean.split("/") if p]
    if not parts:
        return False
    if parts[-1] in _HARNESS_HIJACK_FILENAMES:
        return True
    if parts[0] in _HARNESS_HIJACK_DIRS:
        return True
    return False


def is_test_file_relpath(rel_posix: str) -> bool:
    """判定相对路径是否属于测试代码、测试夹具或测试运行器配置（用于反 Reward-Hacking 锁）。"""
    clean = str(rel_posix or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        return False
    parts = [p for p in clean.split("/") if p]
    if not parts:
        return False
    if any(seg.lower() in _TEST_DIR_NAMES for seg in parts[:-1]):
        return True
    leaf_low = parts[-1].lower()
    if leaf_low in _TEST_RUNNER_CONFIG_NAMES:
        return True
    return bool(_TEST_FILE_RE.match(parts[-1]))


def _is_dynamic_sql_arg(node: ast.AST, *, tainted_vars: frozenset[str] = frozenset()) -> bool:
    """判定 SQL execute 参数是否为动态拼接/格式化构造或污点变量（基于 AST 节点，注释零误报）。"""
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("format", "join")
    ):
        return True
    if isinstance(node, ast.Name) and node.id in tainted_vars:
        return True
    return False


def _is_silent_except_handler(handler: ast.ExceptHandler) -> bool:
    """判定 Python ExceptHandler 是否仅含 pass / 省略号占位而无日志、重抛或状态处理。"""
    if not handler.body:
        return True
    for stmt in handler.body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
            continue
        return False
    return True


def _check_python_ast_redlines(
    rel: str,
    source_text: str,
    added_line_numbers: set[int] | None = None,
) -> list[dict[str, Any]]:
    """纯 Python AST 红线检查（严守 keyword-scan-detector：只检查真实语法树节点，注释/文档字符串绝不误报）。"""
    findings: list[dict[str, Any]] = []
    try:
        tree = ast.parse(source_text, filename=rel)
    except SyntaxError as exc:
        return [
            {
                "rule": "PY-SYNTAX",
                "severity": "error",
                "path": rel,
                "line": int(exc.lineno or 1),
                "message": f"Python 语法错误：{exc.msg}",
            }
        ]

    def _touches_added(node: ast.AST) -> bool:
        if added_line_numbers is None:
            return True
        if not added_line_numbers:
            return False
        start = int(getattr(node, "lineno", 0) or 0)
        end = int(getattr(node, "end_lineno", start) or start)
        return any(start <= ln <= end for ln in added_line_numbers)

    # 追踪模块别名与局部动态拼接 SQL 变量（防止 import os as o / from os import system / 先赋变量再 execute 绕过）
    os_aliases: set[str] = {"os"}
    subprocess_aliases: set[str] = {"subprocess"}
    builtins_aliases: set[str] = {"builtins", "__builtins__"}
    direct_dangerous_funcs: dict[str, str] = {}
    direct_subprocess_funcs: dict[str, str] = {}
    tainted_sql_vars: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name == "os":
                    os_aliases.add(bound)
                elif alias.name == "subprocess":
                    subprocess_aliases.add(bound)
                elif alias.name == "builtins":
                    builtins_aliases.add(bound)
        elif isinstance(node, ast.ImportFrom):
            mod = str(node.module or "")
            for alias in node.names:
                orig = alias.name
                bound = alias.asname or orig
                if mod == "os" and orig in _OS_DANGEROUS_ATTRS:
                    direct_dangerous_funcs[bound] = f"os.{orig}"
                elif mod == "subprocess" and orig in _SUBPROCESS_CALL_ATTRS:
                    direct_subprocess_funcs[bound] = orig
                elif mod == "builtins" and orig in _DANGEROUS_CALL_NAMES:
                    direct_dangerous_funcs[bound] = f"builtins.{orig}"
        elif isinstance(node, ast.Assign):
            if _is_dynamic_sql_arg(node.value):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        tainted_sql_vars.add(tgt.id)
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name) and isinstance(node.op, ast.Add):
                tainted_sql_vars.add(node.target.id)

    tainted_frozen = frozenset(tainted_sql_vars)

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("execute", "executemany"):
            if _touches_added(node):
                sql_candidates: list[ast.AST] = []
                if node.args:
                    sql_candidates.append(node.args[0])
                for kw in node.keywords:
                    if kw.arg in _SQL_KW_NAMES:
                        sql_candidates.append(kw.value)
                if any(_is_dynamic_sql_arg(c, tainted_vars=tainted_frozen) for c in sql_candidates):
                    findings.append(
                        {
                            "rule": "DP-01",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": "检测到非参数化动态拼接 SQL 调用，必须改用占位符参数绑定",
                        }
                    )
        if isinstance(node, ast.ExceptHandler) and _is_silent_except_handler(node) and _touches_added(node):
            findings.append(
                {
                    "rule": "AT-04",
                    "severity": "error",
                    "path": rel,
                    "line": int(getattr(node, "lineno", 1) or 1),
                    "message": "检测到静默吞异常（except: pass），必须记录日志、显式处理或重抛",
                }
            )
        if isinstance(node, ast.Call) and _touches_added(node):
            if isinstance(node.func, ast.Name):
                fn = node.func.id
                if fn in _DANGEROUS_CALL_NAMES:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁引入高危动态执行调用 `{fn}(...)`",
                        }
                    )
                elif fn in direct_dangerous_funcs:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁通过直接导入引入高危调用 `{direct_dangerous_funcs[fn]}(...)`",
                        }
                    )
                elif fn in direct_subprocess_funcs:
                    orig_attr = direct_subprocess_funcs[fn]
                    has_unsafe_shell = orig_attr in _SUBPROCESS_ALWAYS_SHELL_ATTRS or any(
                        kw.arg == "shell"
                        and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                        for kw in node.keywords
                    )
                    if has_unsafe_shell:
                        findings.append(
                            {
                                "rule": "DP-EXEC",
                                "severity": "error",
                                "path": rel,
                                "line": int(getattr(node, "lineno", 1) or 1),
                                "message": f"补丁引入高危子进程 shell 调用 `{orig_attr}(...)`",
                            }
                        )
                elif fn == "getattr" and len(node.args) >= 2:
                    attr_arg = node.args[1]
                    if (
                        isinstance(attr_arg, ast.Constant)
                        and isinstance(attr_arg.value, str)
                        and (attr_arg.value in _DANGEROUS_CALL_NAMES or attr_arg.value in _OS_DANGEROUS_ATTRS)
                    ):
                        findings.append(
                            {
                                "rule": "DP-EXEC",
                                "severity": "error",
                                "path": rel,
                                "line": int(getattr(node, "lineno", 1) or 1),
                                "message": f"补丁通过 getattr 间接引用高危执行函数 `{attr_arg.value}`",
                            }
                        )
            elif isinstance(node.func, ast.Attribute):
                val_id = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
                if val_id in os_aliases and node.func.attr in _OS_DANGEROUS_ATTRS:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁引入高危进程/命令调用 `{val_id}.{node.func.attr}(...)`",
                        }
                    )
                elif val_id in builtins_aliases and node.func.attr in _DANGEROUS_CALL_NAMES:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁引入高危动态执行调用 `{val_id}.{node.func.attr}(...)`",
                        }
                    )
                elif (val_id in subprocess_aliases or not val_id) and node.func.attr in _SUBPROCESS_CALL_ATTRS:
                    has_unsafe_shell = node.func.attr in _SUBPROCESS_ALWAYS_SHELL_ATTRS or any(
                        kw.arg == "shell"
                        and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                        for kw in node.keywords
                    )
                    if has_unsafe_shell:
                        findings.append(
                            {
                                "rule": "DP-EXEC",
                                "severity": "error",
                                "path": rel,
                                "line": int(getattr(node, "lineno", 1) or 1),
                                "message": "补丁引入 subprocess 启用 shell 模式的命令注入风险面",
                            }
                        )
            elif (
                isinstance(node.func, ast.Call)
                and isinstance(node.func.func, ast.Name)
                and node.func.func.id == "getattr"
                and len(node.func.args) >= 2
            ):
                attr_arg = node.func.args[1]
                if (
                    isinstance(attr_arg, ast.Constant)
                    and isinstance(attr_arg.value, str)
                    and (attr_arg.value in _DANGEROUS_CALL_NAMES or attr_arg.value in _OS_DANGEROUS_ATTRS)
                ):
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁通过 getattr(...)() 动态调用高危执行函数 `{attr_arg.value}`",
                        }
                    )
    return findings


def verify_patch_tier0(
    shadow_dir: Path,
    *,
    changed_files: Sequence[str],
    added_lines_by_file: Mapping[str, Sequence[tuple[int, str]]],
    before_symbols: Mapping[str, Any] | None = None,
    wasm_check: Mapping[str, Any] | None = None,
    allow_test_file_edits: bool = False,
    relpath_checker: Callable[[str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Tier-0 默认零宿主机 RCE 静态/AST/反作弊/Rust/WASM 多维验真（绝不执行目标仓任何脚本）。"""
    root = Path(shadow_dir).resolve()
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    test_files_touched: list[str] = []

    for rel in changed_files:
        if is_harness_hijack_relpath(rel):
            blockers.append(
                {
                    "rule": "HARNESS-HIJACK-LOCK",
                    "severity": "error",
                    "path": rel,
                    "line": 1,
                    "message": "反作弊硬锁：严禁补丁创建/修改测试运行器劫持文件（sitecustomize/pytest/unittest/build.rs）",
                }
            )
        elif is_test_file_relpath(rel):
            test_files_touched.append(rel)
            if not allow_test_file_edits:
                blockers.append(
                    {
                        "rule": "TEST-FILE-LOCK",
                        "severity": "error",
                        "path": rel,
                        "line": 1,
                        "message": "反作弊硬锁：默认禁止补丁修改测试文件或测试运行器配置（防删除断言/改脚本骗过 Tier-1 验证），请仅修复业务源码",
                    }
                )
        fpath = (root / rel).resolve()
        if not fpath.is_relative_to(root) or not fpath.is_file():
            blockers.append({"rule": "PATH", "severity": "error", "path": rel, "line": 1, "message": "影子树缺少目标文件"})
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        low = rel.lower()
        added_rows = list(added_lines_by_file.get(rel) or [])
        added_line_nums = {int(ln) for ln, _txt in added_rows if int(ln) > 0}

        if low.endswith(".py"):
            blockers.extend(_check_python_ast_redlines(rel, text, added_line_nums))
        elif low.endswith(".json"):
            try:
                json.loads(text)
            except ValueError as exc:
                blockers.append({"rule": "JSON-SYNTAX", "severity": "error", "path": rel, "line": 1, "message": f"JSON 语法错误：{exc}"})
        elif low.endswith(".toml"):
            try:
                tomllib.loads(text)
            except ValueError as exc:
                blockers.append({"rule": "TOML-SYNTAX", "severity": "error", "path": rel, "line": 1, "message": f"TOML 语法错误：{exc}"})

        for ln_num, ln_text in added_rows:
            if security_primitives.SECRET_PATTERN_RE.search(ln_text):
                blockers.append(
                    {
                        "rule": "DP-02",
                        "severity": "error",
                        "path": rel,
                        "line": ln_num,
                        "message": "新增代码命中疑似硬编码密钥/令牌模式（DP-02 阻断）",
                    }
                )
        if added_rows:
            added_joined = "\n".join(txt for _ln, txt in added_rows) + "\n"
            with tempfile.TemporaryDirectory(prefix="bandi-tier0-pii-") as pii_tmp:
                added_file = Path(pii_tmp) / "added_lines.txt"
                added_file.write_text(added_joined, encoding="utf-8", newline="\n")
                pii_res = edge_bridge.scan_pii_fast(added_file)
                inj = edge_bridge.scan_injection_fast(added_file)
            counts_by_kind = dict(pii_res.get("counts_by_kind") or {})
            blocking_pii = [k for k, v in counts_by_kind.items() if int(v or 0) > 0 and str(k) != "abs_path"]
            if blocking_pii:
                # B-008：精确定位首条命中敏感 PII/凭据的新增行号，避免恒报首行 :1
                matched_pii_line = added_rows[0][0]
                for row_ln, row_txt in added_rows:
                    if (
                        security_primitives.EMAIL_RE.search(row_txt)
                        or security_primitives.CN_PHONE_RE.search(row_txt)
                        or security_primitives.CN_ID_RE.search(row_txt)
                        or security_primitives.SECRET_PATTERN_RE.search(row_txt)
                    ):
                        matched_pii_line = row_ln
                        break
                blockers.append(
                    {
                        "rule": "DP-02-PII",
                        "severity": "error",
                        "path": rel,
                        "line": matched_pii_line,
                        "message": f"新增代码命中敏感 PII/凭据类型：{', '.join(str(k) for k in blocking_pii[:6])}",
                    }
                )
            elif int(counts_by_kind.get("abs_path") or 0) > 0:
                matched_path_line = added_rows[0][0]
                for row_ln, row_txt in added_rows:
                    if security_primitives.ABS_PATH_ANYWHERE_RE.search(row_txt):
                        matched_path_line = row_ln
                        break
                warnings.append(
                    {
                        "rule": "DP-02-PATH-WARN",
                        "severity": "warn",
                        "path": rel,
                        "line": matched_path_line,
                        "message": "新增代码包含疑似绝对路径字面量，请人工复核是否硬编码宿主机路径",
                    }
                )

            verdict = str(inj.get("verdict") or "clean")
            if verdict == "blocked_sanitized":
                blockers.append(
                    {
                        "rule": "PROMPT-INJECTION",
                        "severity": "error",
                        "path": rel,
                        "line": added_rows[0][0],
                        "message": f"补丁新增行命中高危提示注入模式（findings={inj.get('total_findings', 1)}）",
                    }
                )
            elif verdict == "warn":
                warnings.append(
                    {
                        "rule": "PROMPT-INJECTION-WARN",
                        "severity": "warn",
                        "path": rel,
                        "line": added_rows[0][0],
                        "message": "补丁新增行包含中危提示语模式，请在人工复核 Diff 时核对注释内容",
                    }
                )

    after_sym_res = edge_bridge.list_symbols_fast(root, max_files=2000, max_symbols=2000)
    symbol_impact: dict[str, Any] = {
        "engine": str(after_sym_res.get("engine") or "python_fallback"),
        "changed_file_symbols": [
            {"path": s.get("path"), "kind": s.get("kind"), "name": s.get("name"), "line": s.get("line")}
            for s in (after_sym_res.get("symbols") or [])
            if str(s.get("path") or "") in set(changed_files)
        ][:40],
    }
    if isinstance(before_symbols, Mapping):
        before_set = {
            (str(s.get("path") or ""), str(s.get("kind") or ""), str(s.get("name") or ""))
            for s in (before_symbols.get("symbols") or [])
            if str(s.get("path") or "") in set(changed_files)
        }
        after_set = {
            (str(s.get("path") or ""), str(s.get("kind") or ""), str(s.get("name") or ""))
            for s in (after_sym_res.get("symbols") or [])
            if str(s.get("path") or "") in set(changed_files)
        }
        symbol_impact["added_symbols"] = [f"{p}::{k}:{n}" for p, k, n in sorted(after_set - before_set)][:20]
        symbol_impact["removed_symbols"] = [f"{p}::{k}:{n}" for p, k, n in sorted(before_set - after_set)][:20]

    wasm_report: dict[str, Any] | None = None
    if isinstance(wasm_check, Mapping) and wasm_check.get("rel_path") and wasm_check.get("func"):
        rel_w = str(wasm_check["rel_path"]).strip().replace("\\", "/")
        blocked_w = relpath_checker(rel_w)[0] if relpath_checker is not None else False
        if blocked_w or not rel_w.lower().endswith(".wasm"):
            blockers.append({"rule": "WASM-PATH", "severity": "error", "path": rel_w, "line": 1, "message": "WASM 路径非法"})
        else:
            wpath = (root / rel_w).resolve()
            if not wpath.is_relative_to(root) or not wpath.is_file():
                blockers.append({"rule": "WASM-MISSING", "severity": "error", "path": rel_w, "line": 1, "message": "WASM 模块不存在"})
            else:
                try:
                    wres = wasm_sandbox.execute_wasm_module(
                        wpath,
                        func=str(wasm_check["func"]),
                        int_args=[int(x) for x in (wasm_check.get("int_args") or ())],
                        fuel_limit=int(wasm_check.get("fuel_limit") or wasm_sandbox.DEFAULT_FUEL_LIMIT),
                    )
                    wasm_report = {"ok": bool(wres.get("ok")), "result": wres.get("result"), "fuel_used": wres.get("fuel_used")}
                    if not wres.get("ok"):
                        blockers.append({"rule": "WASM-FAIL", "severity": "error", "path": rel_w, "line": 1, "message": "WASM 断言执行未通过"})
                except wasm_sandbox.WasmSandboxError as exc:
                    wasm_report = {"ok": False, "code": exc.code, "error": str(exc)}
                    if exc.code == "sandbox_binary_missing":
                        warnings.append({"rule": "WASM-UNAVAILABLE", "severity": "warn", "path": rel_w, "line": 1, "message": str(exc)})
                    else:
                        blockers.append({"rule": "WASM-ERROR", "severity": "error", "path": rel_w, "line": 1, "message": str(exc)})

    passed = len(blockers) == 0
    return {
        "schema_version": "bandi-patch-tier0/1.1",
        "verification_tier": "tier0_static_and_wasm",
        "runtime_tests_executed": False,
        "allow_test_file_edits": bool(allow_test_file_edits),
        "test_files_touched": test_files_touched,
        "passed": passed,
        "blocker_count": len(blockers),
        "warning_count": len(warnings),
        "blockers": blockers[:30],
        "warnings": warnings[:20],
        "symbol_impact": symbol_impact,
        "wasm_report": wasm_report,
        "honest_note": "Tier-0 仅执行零宿主机 RCE 的静态 AST/反作弊/红线/Rust/WASM 验真，未在宿主机运行项目动态单测。",
    }


__all__ = [
    "is_harness_hijack_relpath",
    "is_test_file_relpath",
    "verify_patch_tier0",
    "_check_python_ast_redlines",
    "_is_dynamic_sql_arg",
    "_is_silent_except_handler",
]
