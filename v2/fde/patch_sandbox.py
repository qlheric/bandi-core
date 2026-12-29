"""沙箱化可验证代码补丁提案引擎 Facade（v4.2.0 拆分减重版 · < 650 行）。

模块分层（100% 向后兼容重导出）：
- `patch_sandbox.py`（本文件）：`.git`-stripped 影子树克隆、唯一 SEARCH/REPLACE、`unified.diff` 与文件前后 SHA-256 锚点、`run_patch_proposal_pipeline` 编排；
- `patch_tier0_ast.py`：Tier-0 零宿主机 RCE 静态/AST/反作弊（`allow_test_file_edits=False`）/Rust/WASM 验真；
- `patch_docker_runner.py`：Tier-1 Opt-In 多语言离线隔离 Docker 单测（`unittest`/`pytest`/`node_test`/`npm_test`/`go_test`/`cargo_test`）；
- `patch_handoff_pack.py`：SoD 门控离线可回滚补丁交接包（`bandi-patch-handoff-pack/1.0`）。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Mapping, Sequence

from . import edge_bridge, local_executor, local_readonly_tools
from . import patch_docker_runner as _docker_mod
from . import patch_handoff_pack as _handoff_mod
from . import patch_tier0_ast as _tier0_mod
from .patch_docker_runner import (
    DEFAULT_DOCKER_IMAGE,
    DEFAULT_DOCKER_IMAGE_PREFIXES,
    DEFAULT_DOCKER_TIMEOUT_S,
    DOCKER_ALLOWED_IMAGES_ENV,
    DOCKER_IMAGE_ENV,
    DOCKER_VERIFIER_ENV,
    MAX_DOCKER_OUTPUT_CHARS,
    MAX_DOCKER_TIMEOUT_S,
    RUNNER_DEFAULT_IMAGES,
    SUPPORTED_DOCKER_RUNNERS,
    _minimal_host_env_for_docker,
    build_runner_command_and_env,
    parse_tests_executed_count,
    patch_docker_verifier_status,
)
from .patch_handoff_pack import (
    PATCH_HANDOFF_SCHEMA_VERSION,
    verify_patch_handoff_pack,
)
from .patch_tier0_ast import (
    _check_python_ast_redlines,
    _is_dynamic_sql_arg,
    _is_silent_except_handler,
    is_test_file_relpath,
)

MAX_SHADOW_FILES = 2_000
MAX_SHADOW_BYTES = 32 * 1024 * 1024  # 32 MiB
MAX_SINGLE_FILE_BYTES = 512 * 1024   # 512 KiB
MAX_PATCH_FILES = 8
MAX_DIFF_BYTES = 256 * 1024          # 256 KiB
MAX_DIFF_CHANGED_LINES = 800

_SAFE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,239}$")
_EXTRA_BLOCKED_SUFFIXES: tuple[str, ...] = (
    ".db", ".sqlite", ".sqlite3", ".dump", ".bak", ".sql.gz",
    ".exe", ".dll", ".so", ".dylib", ".p8", ".ppk", ".tfstate", ".tfvars",
)
_EXTRA_BLOCKED_DIRS: frozenset[str] = frozenset({".docker", ".kube"})
_EXTRA_BLOCKED_EXACT: frozenset[str] = frozenset({".git", "kubeconfig"})
_SEARCH_REPLACE_BLOCK_RE = re.compile(
    r"(?:^|\n)[#*\s`-]*(?:FILE|PATH)[*`]*\s*:\s*([^\r\n]+?)[*`]*\r?\n(?:[ \t]*```[^\r\n]*\r?\n|\r?\n)*"
    r"<{5,9}[ \t]*SEARCH[ \t]*\r?\n([\s\S]*?)\r?\n={5,9}[ \t]*\r?\n([\s\S]*?)\r?\n>{5,9}[ \t]*REPLACE",
    re.MULTILINE,
)


class PatchSandboxError(ValueError):
    """补丁沙箱路径边界、匹配冲突、静态阻断或容器隔离错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _is_reparse_or_symlink(path: Path) -> bool:
    """拦截 POSIX 符号链接与 Windows NTFS Junction（防止跨工作区目录逃逸）。"""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(path):
                return True
        except OSError:
            return True
    return False


def _is_blocked_dir_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return low in local_readonly_tools._BLOCKED_DIR_NAMES or low in _EXTRA_BLOCKED_DIRS


def _is_sensitive_or_blocked_relpath(rel_posix: str) -> tuple[bool, str]:
    clean = str(rel_posix or "").strip().replace("\\", "/")
    if not clean or clean.startswith("/") or ":" in clean or not _SAFE_REL_PATH_RE.match(clean):
        return True, "unsafe_path"
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return True, "unsafe_path"
    for seg in parts[:-1]:
        if _is_blocked_dir_name(seg):
            return True, "sensitive_path_blocked"
    leaf = parts[-1]
    low = leaf.lower()
    if low in local_readonly_tools._SENSITIVE_EXACT_NAMES or low in _EXTRA_BLOCKED_EXACT:
        return True, "sensitive_path_blocked"
    if low == ".env" or low.startswith(".env."):
        if not any(low.endswith(sfx) for sfx in (".example", ".sample", ".template")):
            return True, "sensitive_path_blocked"
    if any(low.endswith(sfx) for sfx in local_readonly_tools._SENSITIVE_SUFFIXES):
        return True, "sensitive_path_blocked"
    if any(low.endswith(sfx) for sfx in _EXTRA_BLOCKED_SUFFIXES):
        return True, "sensitive_path_blocked"
    if local_readonly_tools._SENSITIVE_NAME_RE.search(leaf):
        return True, "sensitive_path_blocked"
    return False, ""


def _resolve_allowed_docker_image(environ: Mapping[str, str], *, runner: str = "unittest") -> str:
    return _docker_mod._resolve_allowed_docker_image(environ, runner=runner, error_cls=PatchSandboxError)


def _validate_safe_test_targets(targets: Sequence[str]) -> list[str]:
    return _docker_mod._validate_safe_test_targets(targets, error_cls=PatchSandboxError)


def verify_patch_tier0(
    shadow_dir: Path,
    *,
    changed_files: Sequence[str],
    added_lines_by_file: Mapping[str, Sequence[tuple[int, str]]],
    before_symbols: Mapping[str, Any] | None = None,
    wasm_check: Mapping[str, Any] | None = None,
    allow_test_file_edits: bool = False,
) -> dict[str, Any]:
    return _tier0_mod.verify_patch_tier0(
        shadow_dir,
        changed_files=changed_files,
        added_lines_by_file=added_lines_by_file,
        before_symbols=before_symbols,
        wasm_check=wasm_check,
        allow_test_file_edits=allow_test_file_edits,
        relpath_checker=_is_sensitive_or_blocked_relpath,
    )


def verify_patch_tier1_docker(
    shadow_dir: Path,
    *,
    runner: str = "unittest",
    test_targets: Sequence[str] = (),
    timeout_s: float = DEFAULT_DOCKER_TIMEOUT_S,
    original_workspace: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    return _docker_mod.verify_patch_tier1_docker(
        shadow_dir,
        runner=runner,
        test_targets=test_targets,
        timeout_s=timeout_s,
        original_workspace=original_workspace,
        env=env,
        error_cls=PatchSandboxError,
    )


def build_patch_handoff_pack(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
    *,
    out_zip: Path | None = None,
) -> dict[str, Any]:
    return _handoff_mod.build_patch_handoff_pack(
        data_dir,
        engagement_id,
        run_id,
        out_zip=out_zip,
        error_cls=PatchSandboxError,
    )


def _iter_safe_shadow_source_files(
    ws: Path,
    *,
    stats: dict[str, int] | None = None,
) -> Any:
    """流式遍历工作区内所有合法非符号链接/非敏感/未越界普通文件，供快照与影子树共享。"""
    for dirpath, dirnames, filenames in os.walk(ws, followlinks=False):
        cur = Path(dirpath)
        if _is_reparse_or_symlink(cur):
            if stats is not None:
                stats["skipped_symlinks"] += 1
            dirnames[:] = []
            continue
        try:
            if not cur.resolve().is_relative_to(ws):
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                dirnames[:] = []
                continue
        except OSError:
            if stats is not None:
                stats["skipped_symlinks"] += 1
            dirnames[:] = []
            continue
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            cand = cur / d
            if _is_reparse_or_symlink(cand):
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                continue
            if _is_blocked_dir_name(d):
                if stats is not None:
                    stats["skipped_sensitive"] += 1
                continue
            try:
                if not cand.resolve().is_relative_to(ws):
                    if stats is not None:
                        stats["skipped_symlinks"] += 1
                    continue
            except OSError:
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            src = cur / fname
            if _is_reparse_or_symlink(src):
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                continue
            try:
                if not src.resolve().is_relative_to(ws):
                    if stats is not None:
                        stats["skipped_symlinks"] += 1
                    continue
                rel = src.relative_to(ws).as_posix()
            except (OSError, ValueError):
                continue
            blocked, _code = _is_sensitive_or_blocked_relpath(rel)
            if blocked:
                if stats is not None:
                    stats["skipped_sensitive"] += 1
                continue
            try:
                st = src.stat()
            except OSError:
                continue
            if st.st_size > MAX_SINGLE_FILE_BYTES:
                if stats is not None:
                    stats["skipped_large"] += 1
                continue
            yield src, rel, int(st.st_size)


def snapshot_safe_workspace_tree(workspace: Path, *, max_files: int = MAX_SHADOW_FILES) -> dict[str, str]:
    """计算目标工作区所有非敏感普通文件的相对路径 -> SHA-256 映射（用于验证原仓零污染）。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise PatchSandboxError("not_found", f"workspace 目录不存在：{workspace}")
    hashes: dict[str, str] = {}
    for src, rel, _size in _iter_safe_shadow_source_files(ws):
        try:
            hashes[rel] = hashlib.sha256(src.read_bytes()).hexdigest()
        except OSError:
            continue
        if len(hashes) >= max_files:
            return hashes
    return hashes


def create_clean_shadow_copy(
    workspace: Path,
    shadow_dir: Path,
    *,
    max_files: int = MAX_SHADOW_FILES,
    max_bytes: int = MAX_SHADOW_BYTES,
) -> dict[str, Any]:
    """创建 `.git`-stripped 洁净影子树：严禁拷贝 .git、符号链接与任何敏感凭据文件。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise PatchSandboxError("not_found", f"workspace 目录不存在：{workspace}")
    dst_root = Path(shadow_dir).resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    stats = {"copied_files": 0, "copied_bytes": 0, "skipped_symlinks": 0, "skipped_sensitive": 0, "skipped_large": 0}
    for src, rel, fsize in _iter_safe_shadow_source_files(ws, stats=stats):
        if stats["copied_files"] + 1 > max_files or stats["copied_bytes"] + fsize > max_bytes:
            raise PatchSandboxError(
                "shadow_limit_exceeded",
                f"工作区安全文件超出沙箱影子树上限（files<={max_files}, bytes<={max_bytes}）",
            )
        dst = (dst_root / rel).resolve()
        if not dst.is_relative_to(dst_root):
            raise PatchSandboxError("unsafe_path", f"影子树目标路径越界：{rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        stats["copied_files"] += 1
        stats["copied_bytes"] += fsize
    return {"shadow_dir": str(dst_root), **stats}


def _normalize_edits_list(raw_edits: Sequence[Any]) -> list[dict[str, str]]:
    if not raw_edits:
        raise PatchSandboxError("invalid", "edits 列表不能为空")
    out: list[dict[str, str]] = []
    noop_first: tuple[int, str] | None = None
    for idx, item in enumerate(raw_edits):
        if not isinstance(item, Mapping):
            raise PatchSandboxError("invalid", f"edits[{idx}] 必须是对象")
        rel = str(item.get("path") or "").strip().replace("\\", "/")
        blocked, code = _is_sensitive_or_blocked_relpath(rel)
        if blocked:
            raise PatchSandboxError(code, f"禁止修改非法或敏感路径：{rel}")
        if "search" not in item or "replace" not in item:
            raise PatchSandboxError("invalid", f"edits[{idx}] 必须包含 search 与 replace 字段")
        search_val = str(item.get("search") if item.get("search") is not None else "")
        replace_val = str(item.get("replace") if item.get("replace") is not None else "")
        rationale = str(item.get("rationale") or "").strip()[:300]
        if search_val == replace_val:
            if noop_first is None:
                noop_first = (idx, rel)
            continue
        out.append({"path": rel, "search": search_val, "replace": replace_val, "rationale": rationale})
    if not out:
        n_idx, n_rel = noop_first or (0, "")
        raise PatchSandboxError("invalid", f"edits[{n_idx}] ({n_rel}) 的 search 与 replace 完全一致，无有效修改")
    unique_files = {e["path"] for e in out}
    if len(unique_files) > MAX_PATCH_FILES:
        raise PatchSandboxError("patch_too_large", f"单次补丁最多修改 {MAX_PATCH_FILES} 个文件（当前 {len(unique_files)} 个）")
    return out


def parse_patch_edits_from_text(raw_text: str) -> tuple[list[dict[str, str]], str]:
    """从本地模型回复解析规范 SEARCH/REPLACE 编辑清单（支持 JSON 与锚定块双格式，自动剥离 <think>）。"""
    cleaned, _had_think = local_executor.strip_reasoning_blocks(str(raw_text or ""))
    text = cleaned.strip()
    if not text:
        raise PatchSandboxError("invalid", "模型未返回任何补丁编辑指令")

    json_candidates: list[str] = []
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE):
        json_candidates.append(m.group(1).strip())
    m_obj = re.search(r"\{[\s\S]*\}", text)
    if m_obj:
        json_candidates.append(m_obj.group(0).strip())

    for cand in json_candidates:
        try:
            parsed = json.loads(cand)
        except ValueError:
            continue
        summary = ""
        raw_edits: Any = None
        if isinstance(parsed, dict) and isinstance(parsed.get("edits"), list):
            raw_edits = parsed.get("edits")
            summary = str(parsed.get("summary") or "").strip()[:400]
        elif isinstance(parsed, list):
            raw_edits = parsed
        if isinstance(raw_edits, list) and raw_edits:
            return _normalize_edits_list(raw_edits), summary

    blocks = list(_SEARCH_REPLACE_BLOCK_RE.finditer(text))
    if blocks:
        raw_list = [
            {"path": m.group(1).strip("*`'\" \t"), "search": m.group(2), "replace": m.group(3), "rationale": ""}
            for m in blocks
        ]
        return _normalize_edits_list(raw_list), ""

    raise PatchSandboxError(
        "invalid_patch_format",
        "无法解析补丁提案：请输出 JSON `{\"edits\":[{\"path\":\"...\",\"search\":\"...\",\"replace\":\"...\"}]}` 或 `FILE: ... <<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` 块",
    )


def apply_edits_to_shadow(
    shadow_dir: Path,
    edits: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """在洁净影子树内执行严格唯一匹配 SEARCH/REPLACE，确定性生成 unified.diff、patch_sha256 与文件前后哈希。"""
    root = Path(shadow_dir).resolve()
    if not root.is_dir():
        raise PatchSandboxError("not_found", "影子树目录不存在")
    norm_edits = _normalize_edits_list(edits)

    originals: dict[str, str | None] = {}
    base_hashes: dict[str, str] = {}
    working: dict[str, str] = {}
    file_eols: dict[str, str] = {}
    ordered_files: list[str] = []

    for edit in norm_edits:
        rel = edit["path"]
        raw_target = root / rel
        probe = root
        for part in Path(rel).parts:
            probe = probe / part
            if probe.exists() and _is_reparse_or_symlink(probe):
                raise PatchSandboxError("unsafe_path", f"禁止通过符号链接或目录联接写入：{rel}")
        target = raw_target.resolve()
        if not target.is_relative_to(root):
            raise PatchSandboxError("unsafe_path", f"目标文件路径越界：{rel}")
        if _is_reparse_or_symlink(target):
            raise PatchSandboxError("unsafe_path", f"禁止通过符号链接写入：{rel}")

        if rel not in originals:
            ordered_files.append(rel)
            if target.exists() and not target.is_file():
                raise PatchSandboxError("invalid", f"目标路径已存在且不是普通文件（例如目录）：{rel}")
            if target.is_file():
                try:
                    raw_bytes = target.read_bytes()
                except OSError as exc:
                    raise PatchSandboxError("io_error", f"读取影子树文件 {rel} 失败：{type(exc).__name__}") from exc
                if len(raw_bytes) > MAX_SINGLE_FILE_BYTES:
                    raise PatchSandboxError("patch_too_large", f"目标文件 {rel} 超过 {MAX_SINGLE_FILE_BYTES} 字节上限")
                if b"\x00" in raw_bytes[:4096]:
                    raise PatchSandboxError("invalid", f"禁止对二进制文件生成文本补丁：{rel}")
                base_hashes[rel] = hashlib.sha256(raw_bytes).hexdigest()
                file_eols[rel] = "\r\n" if b"\r\n" in raw_bytes else "\n"
                content = raw_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                originals[rel] = content
                working[rel] = content
            else:
                base_hashes[rel] = ""
                file_eols[rel] = "\n"
                originals[rel] = None
                working[rel] = ""

        search_s = edit["search"].replace("\r\n", "\n").replace("\r", "\n")
        replace_s = edit["replace"].replace("\r\n", "\n").replace("\r", "\n")
        cur_text = working[rel]
        if originals[rel] is None and cur_text == "" and search_s == "":
            working[rel] = replace_s
            continue
        if not search_s:
            raise PatchSandboxError("invalid", f"修改已有文件 {rel} 时 search 锚定文本不能为空")
        count = cur_text.count(search_s)
        if count == 0:
            raise PatchSandboxError("search_not_found", f"文件 {rel} 中未找到精确匹配的 search 锚定块，请核对原文缩进与上下文后重试")
        if count > 1:
            raise PatchSandboxError("search_ambiguous", f"文件 {rel} 中 search 锚定块命中 {count} 处（必须严格唯一匹配），请补充更多上下文行")
        working[rel] = cur_text.replace(search_s, replace_s, 1)

    diff_sections: list[str] = []
    added_lines_by_file: dict[str, list[tuple[int, str]]] = {}
    total_added = 0
    total_removed = 0

    for rel in ordered_files:
        old_text = originals[rel]
        new_text = working[rel]
        eol = file_eols.get(rel, "\n")
        if len(new_text.encode("utf-8")) > MAX_SINGLE_FILE_BYTES:
            raise PatchSandboxError("patch_too_large", f"修改后的文件 {rel} 超过 {MAX_SINGLE_FILE_BYTES} 字节上限")
        old_lines = [] if old_text is None else old_text.replace("\r\n", "\n").replace("\n", eol).splitlines(keepends=True)
        new_lines = new_text.replace("\r\n", "\n").replace("\n", eol).splitlines(keepends=True)
        raw_udiff = list(difflib.unified_diff(old_lines, new_lines, fromfile="/dev/null" if old_text is None else f"a/{rel}", tofile=f"b/{rel}", n=3))
        if not raw_udiff:
            continue
        udiff: list[str] = []
        for idx_l, dline in enumerate(raw_udiff):
            if idx_l >= 2 and not dline.startswith("@@") and not dline.endswith("\n"):
                udiff.append(dline + "\n")
                udiff.append("\\ No newline at end of file\n")
            else:
                udiff.append(dline)
        diff_sections.append("".join(udiff))
        added_rows: list[tuple[int, str]] = []
        new_lineno = 0
        in_hunk = False
        for line in udiff:
            if not in_hunk:
                if line.startswith("@@"):
                    in_hunk = True
                    m_hunk = re.search(r"\+(\d+)", line)
                    new_lineno = int(m_hunk.group(1)) if m_hunk else 0
                continue
            if line.startswith("@@"):
                m_hunk = re.search(r"\+(\d+)", line)
                new_lineno = int(m_hunk.group(1)) if m_hunk else 0
                continue
            if line.startswith("\\"):
                continue
            if line.startswith("+"):
                total_added += 1
                added_rows.append((new_lineno, line[1:].rstrip("\r\n")))
                new_lineno += 1
            elif line.startswith("-"):
                total_removed += 1
            else:
                new_lineno += 1
        added_lines_by_file[rel] = added_rows

    if not diff_sections:
        raise PatchSandboxError("invalid", "补丁未产生任何有效文本变更")

    unified_diff = "".join(s if s.endswith("\n") else (s + "\n") for s in diff_sections)
    diff_bytes = unified_diff.encode("utf-8")
    if len(diff_bytes) > MAX_DIFF_BYTES:
        raise PatchSandboxError("patch_too_large", f"unified.diff 超过 {MAX_DIFF_BYTES} 字节上限")
    if (total_added + total_removed) > MAX_DIFF_CHANGED_LINES:
        raise PatchSandboxError("patch_too_large", f"补丁总变更行数 {total_added + total_removed} 超过上限 {MAX_DIFF_CHANGED_LINES}")

    file_hashes: dict[str, dict[str, str]] = {}
    for rel in ordered_files:
        target = (root / rel).resolve()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(working[rel], encoding="utf-8", newline=file_eols.get(rel, "\n"))
            after_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError as exc:
            raise PatchSandboxError("io_error", f"写入影子树文件 {rel} 失败：{type(exc).__name__}") from exc
        file_hashes[rel] = {
            "base_sha256": base_hashes.get(rel, ""),
            "expected_after_sha256": after_sha,
        }

    return {
        "unified_diff": unified_diff,
        "patch_sha256": hashlib.sha256(diff_bytes).hexdigest(),
        "changed_files": ordered_files,
        "file_hashes": file_hashes,
        "added_lines_by_file": added_lines_by_file,
        "has_crlf_files": any(v == "\r\n" for v in file_eols.values()),
        "diff_stats": {
            "files_changed": len(ordered_files),
            "lines_added": total_added,
            "lines_removed": total_removed,
            "diff_bytes": len(diff_bytes),
        },
        "edits_applied": len(norm_edits),
    }


def run_patch_proposal_pipeline(
    workspace: Path,
    edits_or_raw: Sequence[Mapping[str, Any]] | str,
    *,
    run_docker_tests: bool = False,
    docker_runner: str = "unittest",
    docker_test_targets: Sequence[str] = (),
    docker_timeout_s: float = DEFAULT_DOCKER_TIMEOUT_S,
    wasm_check: Mapping[str, Any] | None = None,
    allow_test_file_edits: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """端到端无痕补丁提案流水线：影子树克隆 -> 唯一匹配 Diff -> Tier-0（含反作弊）-> 可选多语言 Tier-1 -> 销毁影子树。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise PatchSandboxError("not_found", f"workspace 目录不存在：{workspace}")

    summary_note = ""
    if isinstance(edits_or_raw, str):
        edits, summary_note = parse_patch_edits_from_text(edits_or_raw)
    else:
        edits = _normalize_edits_list(edits_or_raw)

    tmp_root = Path(tempfile.mkdtemp(prefix="bandi-patch-shadow-"))
    shadow_dir = tmp_root / "workspace"
    try:
        shadow_meta = create_clean_shadow_copy(ws, shadow_dir)
        before_symbols = edge_bridge.list_symbols_fast(shadow_dir, max_files=2000, max_symbols=2000)
        applied = apply_edits_to_shadow(shadow_dir, edits)
        tier0 = verify_patch_tier0(
            shadow_dir,
            changed_files=applied["changed_files"],
            added_lines_by_file=applied["added_lines_by_file"],
            before_symbols=before_symbols,
            wasm_check=wasm_check,
            allow_test_file_edits=allow_test_file_edits,
        )
        tier1: dict[str, Any] | None = None
        if run_docker_tests:
            if tier0["passed"]:
                tier1 = verify_patch_tier1_docker(
                    shadow_dir,
                    runner=docker_runner,
                    test_targets=docker_test_targets,
                    timeout_s=docker_timeout_s,
                    original_workspace=ws,
                    env=env,
                )
            else:
                tier1 = {
                    "schema_version": "bandi-patch-tier1/1.1",
                    "verification_tier": "tier1_docker_isolated",
                    "status": "skipped_tier0_failed",
                    "executed": False,
                    "passed": False,
                    "reason": "Tier-0 静态/反作弊/红线校验未通过，已阻断进入 Tier-1 容器执行",
                }

        overall_passed = bool(tier0["passed"]) and (
            True if tier1 is None else (tier1.get("status") == "disabled" or bool(tier1.get("passed")))
        )
        return {
            "schema_version": "bandi-patch-proposal/1.1",
            "readonly_original_workspace": True,
            "auto_applied": False,
            "passed": overall_passed,
            "summary_note": summary_note,
            "unified_diff": applied["unified_diff"],
            "patch_sha256": applied["patch_sha256"],
            "changed_files": applied["changed_files"],
            "file_hashes": applied["file_hashes"],
            "diff_stats": applied["diff_stats"],
            "edits_applied": applied["edits_applied"],
            "shadow_meta": {
                "copied_files": shadow_meta["copied_files"],
                "copied_bytes": shadow_meta["copied_bytes"],
                "skipped_symlinks": shadow_meta["skipped_symlinks"],
                "skipped_sensitive": shadow_meta["skipped_sensitive"],
            },
            "tier0_report": tier0,
            "tier1_report": tier1,
            "apply_command_hint": "经独立人工四眼审批后可导出离线 patch-handoff-pack ZIP，执行 apply-safe.ps1 / apply-safe.sh 带哈希预检与自动回滚应用",
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


__all__ = [
    "DOCKER_VERIFIER_ENV", "DOCKER_IMAGE_ENV", "DOCKER_ALLOWED_IMAGES_ENV", "DEFAULT_DOCKER_IMAGE",
    "DEFAULT_DOCKER_IMAGE_PREFIXES", "SUPPORTED_DOCKER_RUNNERS", "RUNNER_DEFAULT_IMAGES",
    "PATCH_HANDOFF_SCHEMA_VERSION", "MAX_SHADOW_FILES", "MAX_SHADOW_BYTES", "MAX_PATCH_FILES",
    "MAX_DIFF_BYTES", "MAX_DIFF_CHANGED_LINES", "PatchSandboxError", "is_test_file_relpath",
    "build_runner_command_and_env", "parse_tests_executed_count", "patch_docker_verifier_status",
    "snapshot_safe_workspace_tree", "create_clean_shadow_copy", "parse_patch_edits_from_text",
    "apply_edits_to_shadow", "verify_patch_tier0", "verify_patch_tier1_docker", "build_patch_handoff_pack",
    "verify_patch_handoff_pack", "run_patch_proposal_pipeline", "_check_python_ast_redlines",
    "_is_dynamic_sql_arg", "_is_silent_except_handler", "_minimal_host_env_for_docker",
    "_resolve_allowed_docker_image", "_validate_safe_test_targets",
]
