"""目标仓断网非 root 验证镜像与 `.bandi/verify.json` 脚手架生成器（v4.4.1 · D-008 / D-009 / D-051）。

设计边界：
- 严格只读探查目标仓依赖清单（`uv.lock` / `pyproject.toml` / `requirements*.txt` / `package-lock.json` / `package.json` / `go.mod` / `Cargo.toml`），零读取 `.env` 或密钥文件，零跟随符号链接/Junction；
- 生成非 root（`65534:65534`）兼容且把 Python 依赖装入系统 site-packages（兼容 `python -I`）的 `Dockerfile.bandi-verifier` 与可被 `gate_branch.py` 直接校验的 `.bandi/verify.json`；
- 默认 `write=False` 仅预览输出，显式 `write=True` 时防路径逃逸、防符号链接覆盖且默认拒绝覆写已有文件（需显式 `overwrite=True`）。
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import patch_docker_runner, patch_filter

SCHEMA_VERSION = "bandi-verifier-scaffold/1.0"
VERIFY_SCHEMA_VERSION = "bandi-verify/1.0"
DOCKERFILE_RELPATH = "Dockerfile.bandi-verifier"
VERIFY_JSON_RELPATH = ".bandi/verify.json"

_SLUG_RE = re.compile(r"[^a-z0-9._-]+")


class VerifierScaffoldError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _safe_slug(name: str) -> str:
    slug = _SLUG_RE.sub("-", str(name or "project").strip().lower()).strip("._-")
    return (slug[:48] or "project")


def _safe_rel_file(root: Path, rel: str) -> Path | None:
    cand = root / rel
    if patch_filter.is_reparse_or_symlink(cand) or not cand.is_file():
        return None
    try:
        resolved = cand.resolve()
        if not resolved.is_relative_to(root):
            return None
    except OSError:
        return None
    return resolved


def _is_dist_git_tracked(repo_root: Path, dist_dir: str) -> bool:
    """B-009：探测 dist_dir 是否实际由 Git 跟踪（若被 .gitignore 忽略则不应生成必挂的 git archive 快照内检查）。"""
    clean_dist = str(dist_dir or "").strip().replace("\\", "/").rstrip("/")
    if not clean_dist:
        return False
    git_dir = repo_root / ".git"
    if not git_dir.exists():
        # 非 Git 目录：若 dist/index.html 已存在则沿用快照检查，否则走外部构建回执
        return bool(_safe_rel_file(repo_root, f"{clean_dist}/index.html"))
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "--error-unmatch", f"{clean_dist}/index.html"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _select_runner_lockfile(chosen_runner: str, stack: Mapping[str, Any], repo_root: Path) -> str:
    """B-003：dep_lock_check 锁文件与检测出的 runner 严格绑定，杜绝 Python 仓错绑 frontend/package-lock.json。"""
    py_hit = stack.get("python") if isinstance(stack.get("python"), Mapping) else None
    node_hit = stack.get("node") if isinstance(stack.get("node"), Mapping) else None
    if chosen_runner in ("pytest", "unittest"):
        if py_hit:
            return str(py_hit.get("uv_lock") or py_hit.get("req_lock") or "")
        return ""
    if chosen_runner in ("node_test", "npm_test"):
        if node_hit:
            return str(node_hit.get("pkg_lock") or "")
        return ""
    if chosen_runner == "go_test":
        return "go.sum" if _safe_rel_file(repo_root, "go.sum") else ""
    if chosen_runner == "cargo_test":
        return "Cargo.lock" if _safe_rel_file(repo_root, "Cargo.lock") else ""
    return ""


def _safe_rel_dir(root: Path, rel: str) -> Path | None:
    cand = root / rel
    if patch_filter.is_reparse_or_symlink(cand) or not cand.is_dir():
        return None
    try:
        resolved = cand.resolve()
        if not resolved.is_relative_to(root):
            return None
    except OSError:
        return None
    return resolved


def _detect_stack(repo_root: Path, runner_override: str = "") -> dict[str, Any]:
    """只读探测目标仓主语言栈、单仓/monorepo 子目录、锁文件与默认测试目录。"""
    py_candidates = (
        ("backend", "backend/uv.lock", "backend/pyproject.toml", "backend/requirements-lock.txt", "backend/requirements.txt", "backend/tests"),
        ("", "uv.lock", "pyproject.toml", "requirements-lock.txt", "requirements.txt", "tests"),
    )
    node_candidates = (
        ("frontend", "frontend/package-lock.json", "frontend/package.json", "frontend/dist", "frontend/src"),
        ("", "package-lock.json", "package.json", "dist", "src"),
    )

    py_hit: dict[str, str] | None = None
    for subdir, uv_l, pyproj, req_lock, req_txt, test_dir in py_candidates:
        found_uv = uv_l if _safe_rel_file(repo_root, uv_l) else ""
        found_pyproj = pyproj if _safe_rel_file(repo_root, pyproj) else ""
        found_req_lock = req_lock if _safe_rel_file(repo_root, req_lock) else ""
        found_req = req_txt if _safe_rel_file(repo_root, req_txt) else ""
        if found_uv or found_pyproj or found_req_lock or found_req:
            py_hit = {
                "subdir": subdir,
                "uv_lock": found_uv,
                "pyproject": found_pyproj,
                "req_lock": found_req_lock,
                "req_txt": found_req,
                "test_dir": test_dir if _safe_rel_dir(repo_root, test_dir) else "",
            }
            break

    node_hit: dict[str, str] | None = None
    for subdir, pkg_lock, pkg_json, dist_dir, src_dir in node_candidates:
        found_lock = pkg_lock if _safe_rel_file(repo_root, pkg_lock) else ""
        found_pkg = pkg_json if _safe_rel_file(repo_root, pkg_json) else ""
        if found_lock or found_pkg:
            node_hit = {
                "subdir": subdir,
                "pkg_lock": found_lock,
                "pkg_json": found_pkg,
                "dist_dir": dist_dir,
                "src_dir": src_dir if _safe_rel_dir(repo_root, src_dir) else "",
            }
            break

    has_go = bool(_safe_rel_file(repo_root, "go.mod"))
    has_rust = bool(_safe_rel_file(repo_root, "Cargo.toml"))

    chosen_runner = str(runner_override or "").strip().lower()
    if chosen_runner:
        if chosen_runner not in patch_docker_runner.SUPPORTED_DOCKER_RUNNERS:
            raise VerifierScaffoldError(
                "invalid",
                f"runner 仅允许 {', '.join(patch_docker_runner.SUPPORTED_DOCKER_RUNNERS)}",
            )
    elif py_hit is not None:
        chosen_runner = "pytest"
    elif node_hit is not None:
        chosen_runner = "node_test" if not node_hit["pkg_lock"] else "npm_test"
    elif has_go:
        chosen_runner = "go_test"
    elif has_rust:
        chosen_runner = "cargo_test"
    else:
        chosen_runner = "pytest"

    return {
        "runner": chosen_runner,
        "python": py_hit,
        "node": node_hit,
        "go": has_go,
        "rust": has_rust,
    }


def _render_dockerfile(stack: Mapping[str, Any]) -> str:
    runner = str(stack["runner"])
    py_hit = stack.get("python") if isinstance(stack.get("python"), Mapping) else None
    node_hit = stack.get("node") if isinstance(stack.get("node"), Mapping) else None

    if runner in ("pytest", "unittest"):
        lines = [
            "# Generated by `bandi init-verifier` (D-008 / D-051)",
            "# Purpose: Offline non-root (65534:65534) verifier image compatible with `python -I`.",
            "# NOTE: Do NOT copy .env, credentials, or production databases into this image.",
            "FROM python:3.14-slim",
            "",
            "ENV PYTHONDONTWRITEBYTECODE=1 \\",
            "    PYTHONNOUSERSITE=1 \\",
            "    PIP_NO_CACHE_DIR=1 \\",
            "    PIP_DISABLE_PIP_VERSION_CHECK=1",
            "",
            "WORKDIR /tmp/verifier-deps",
        ]
        if py_hit and py_hit.get("req_lock"):
            lines.extend(
                [
                    f"COPY {py_hit['req_lock']} ./requirements-lock.txt",
                    "RUN pip install --no-cache-dir -r requirements-lock.txt && pip install --no-cache-dir pytest",
                ]
            )
        elif py_hit and py_hit.get("req_txt"):
            lines.extend(
                [
                    f"COPY {py_hit['req_txt']} ./requirements.txt",
                    "RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir pytest",
                ]
            )
        elif py_hit and py_hit.get("pyproject"):
            if py_hit.get("uv_lock"):
                lines.append(f"COPY {py_hit['pyproject']} {py_hit['uv_lock']} ./")
            else:
                lines.append(f"COPY {py_hit['pyproject']} ./")
            lines.extend(
                [
                    "# Export pinned versions from lockfile/pyproject into system site-packages so `python -I` resolves them cleanly:",
                    "RUN pip install --no-cache-dir pytest && pip install --no-cache-dir --no-build-isolation --no-deps . || true",
                    "# If dependencies live in pyproject/uv.lock, prefer generating a pinned requirements-lock.txt from prod venv:",
                    "#   uv export --frozen --no-hashes -o requirements-lock.txt",
                ]
            )
        else:
            lines.append("RUN pip install --no-cache-dir pytest")

        lines.extend(
            [
                "",
                "RUN rm -rf /tmp/verifier-deps",
                "USER 65534:65534",
                "WORKDIR /tmp",
                "",
            ]
        )
        return "\n".join(lines)

    if runner in ("node_test", "npm_test"):
        lines = [
            "# Generated by `bandi init-verifier` (D-008 / D-051)",
            "FROM node:22-alpine",
            "ENV NODE_ENV=test",
            "WORKDIR /tmp/verifier-deps",
        ]
        if node_hit and node_hit.get("pkg_json"):
            if node_hit.get("pkg_lock"):
                lines.append(f"COPY {node_hit['pkg_json']} {node_hit['pkg_lock']} ./")
                lines.append("RUN npm ci --ignore-scripts")
            else:
                lines.append(f"COPY {node_hit['pkg_json']} ./")
                lines.append("RUN npm install --ignore-scripts")
        lines.extend(["USER 65534:65534", "WORKDIR /workspace", ""])
        return "\n".join(lines)

    if runner == "go_test":
        return "\n".join(
            [
                "# Generated by `bandi init-verifier`",
                "FROM golang:1.23-alpine",
                "WORKDIR /tmp/verifier-deps",
                "COPY go.mod go.sum* ./",
                "RUN go mod download",
                "USER 65534:65534",
                "WORKDIR /workspace",
                "",
            ]
        )

    return "\n".join(
        [
            "# Generated by `bandi init-verifier`",
            "FROM rust:1.85-slim",
            "WORKDIR /tmp/verifier-deps",
            "COPY Cargo.toml Cargo.lock* ./",
            "USER 65534:65534",
            "WORKDIR /workspace",
            "",
        ]
    )


def scaffold_verifier_config(
    repo_dir: Path,
    *,
    image_tag: str = "",
    runner: str = "",
    test_targets: Sequence[str] = (),
    container_tmp_env: Mapping[str, str] | None = None,
    write: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """探测目标仓并生成断网隔离验证镜像 Dockerfile 与 `.bandi/verify.json`（默认只读 dry-run）。"""
    repo_root = Path(repo_dir).resolve()
    if not repo_root.is_dir():
        raise VerifierScaffoldError("not_found", f"目标仓库目录不存在：{repo_dir}")

    stack = _detect_stack(repo_root, runner_override=runner)
    chosen_runner = str(stack["runner"])
    clean_tag = str(image_tag or "").strip() or f"bandi-verifier:{_safe_slug(repo_root.name)}"
    if not re.match(r"^[a-z0-9][a-z0-9._:/-]{1,127}$", clean_tag):
        raise VerifierScaffoldError("invalid", f"非法 Docker 镜像标签：{clean_tag!r}")

    safe_tmp_env = dict(
        patch_docker_runner.validate_container_tmp_env(
            container_tmp_env,
            error_cls=VerifierScaffoldError,
        )
    )
    safe_targets = patch_docker_runner._validate_safe_test_targets(
        test_targets,
        error_cls=VerifierScaffoldError,
    )
    if not safe_targets:
        py_hit = stack.get("python") if isinstance(stack.get("python"), Mapping) else None
        if chosen_runner in ("pytest", "unittest") and py_hit and py_hit.get("test_dir"):
            safe_targets = [str(py_hit["test_dir"])]

    hooks: dict[str, Any] = {}
    node_hit = stack.get("node") if isinstance(stack.get("node"), Mapping) else None

    detected_lock = _select_runner_lockfile(chosen_runner, stack, repo_root)
    if detected_lock:
        hooks["dep_lock_check"] = {
            "lock_file": detected_lock,
            "observed_packages_file": "observed-packages.json",
        }
    if node_hit and node_hit.get("src_dir"):
        dist_dir = str(node_hit["dist_dir"])
        if _is_dist_git_tracked(repo_root, dist_dir):
            hooks["build_dist"] = {
                "source_dirs": [node_hit["src_dir"]],
                "dist_dir": dist_dir,
                "required_files": [f"{dist_dir}/index.html"],
            }
        else:
            hooks["build_dist"] = {
                "source_dirs": [node_hit["src_dir"]],
                "receipt_path": "build_dist.json",
            }

    verify_doc: dict[str, Any] = {
        "schema_version": VERIFY_SCHEMA_VERSION,
        "runner": chosen_runner,
        "docker_image": clean_tag,
        "test_targets": safe_targets,
        "hooks": hooks,
    }
    if safe_tmp_env:
        verify_doc["container_tmp_env"] = safe_tmp_env

    dockerfile_text = _render_dockerfile(stack)
    verify_json_text = json.dumps(verify_doc, ensure_ascii=False, indent=2) + "\n"

    written_files: list[str] = []
    if write:
        targets_to_write = [
            (DOCKERFILE_RELPATH, dockerfile_text),
            (VERIFY_JSON_RELPATH, verify_json_text),
        ]
        for rel, _content in targets_to_write:
            fp = repo_root / rel
            if patch_filter.is_reparse_or_symlink(fp) or patch_filter.is_reparse_or_symlink(fp.parent):
                raise VerifierScaffoldError("unsafe_path", f"拒绝写入符号链接路径：{rel}")
            resolved = fp.resolve()
            if not resolved.is_relative_to(repo_root):
                raise VerifierScaffoldError("unsafe_path", f"路径越界：{rel}")
            if resolved.exists() and not overwrite:
                raise VerifierScaffoldError(
                    "already_exists",
                    f"目标文件已存在（如需覆盖请显式传 --overwrite）：{rel}",
                )
        for rel, content in targets_to_write:
            fp = (repo_root / rel).resolve()
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8", newline="\n")
            written_files.append(rel)

    return {
        "schema_version": SCHEMA_VERSION,
        "repo_name": repo_root.name,
        "runner": chosen_runner,
        "docker_image": clean_tag,
        "detected_lock_file": detected_lock,
        "test_targets": safe_targets,
        "container_tmp_env": safe_tmp_env,
        "written": bool(write),
        "written_files": written_files,
        "dockerfile_relpath": DOCKERFILE_RELPATH,
        "verify_json_relpath": VERIFY_JSON_RELPATH,
        "dockerfile_content": dockerfile_text,
        "verify_json": verify_doc,
        "next_commands": [
            f"docker build -f {DOCKERFILE_RELPATH} -t {clean_tag} .",
            f"BANDI_PATCH_DOCKER_VERIFIER=1 BANDI_PATCH_DOCKER_IMAGE={clean_tag} bandi gate-branch --repo . --base main --head HEAD --json",
        ],
    }


__all__ = [
    "SCHEMA_VERSION",
    "DOCKERFILE_RELPATH",
    "VERIFY_JSON_RELPATH",
    "VerifierScaffoldError",
    "scaffold_verifier_config",
]
