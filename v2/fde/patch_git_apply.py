"""离线补丁交接包安全 Git 分支 / Worktree 落地内核（v4.3.0 Wave 2）。

为真实大仓实战（Phase A Dogfooding）提供可审计、可自动回滚的一键分支落地能力：
1. **前置离线验签**：调用 `patch_handoff_pack.verify_patch_handoff_pack`（优先 Rust `bandi-edge`），
   验签或四眼 SoD 未过绝不触碰目标仓库；
2. **安全硬护栏**：
   - 分支名严守安全白名单（拒绝 `..`、前导 `-`、`.lock`、`@{` 与控制字符），且**绝不覆盖已有分支**；
   - 原地模式要求 `git status --porcelain` 100% 干净（绝不偷偷 stash 或覆盖用户未提交改动）；
   - `--worktree <dir>` 模式在全新隔离工作树中建分支落盘，**主工作区 0 字节改动**；
   - 所有 `git` 子命令强制 `-c core.hooksPath=/dev/null -c core.autocrlf=false -c core.symlinks=false`，
     彻底免疫目标仓 `.git/hooks` 宿主机 RCE 与换行漂移；
3. **前后 SHA-256 校验与原子回滚**：任一文件哈希校验或 `git apply` 失败时，自动回滚文件、切回原分支、
   删除新建分支并清理隔离 worktree，绝不留半截脏状态；且**绝不自动 `git push`**。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any
import zipfile

from . import patch_handoff_pack

_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_GIT_ARGS: tuple[str, ...] = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.symlinks=false",
)


class PatchGitApplyError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def validate_safe_git_branch_name(branch: str) -> str:
    clean = str(branch or "").strip()
    if (
        not clean
        or not _SAFE_BRANCH_RE.match(clean)
        or ".." in clean
        or "//" in clean
        or "@{" in clean
        or clean.startswith(("-", "/", "."))
        or clean.endswith(("/", ".", ".lock"))
        or any(seg.startswith(".") or seg.endswith(".lock") for seg in clean.split("/"))
    ):
        raise PatchGitApplyError("invalid_branch", f"Git 分支名非法或不安全：{branch!r}")
    return clean


def _git_run(
    repo_dir: Path,
    args: list[str],
    *,
    check: bool = True,
    timeout_s: float = 30.0,
) -> tuple[bool, str]:
    git_bin = shutil.which("git")
    if not git_bin:
        raise PatchGitApplyError("git_unavailable", "宿主机未找到 git 可执行文件")
    cmd = [git_bin, *_SAFE_GIT_ARGS, *args]
    try:
        out = subprocess.check_output(
            cmd,
            cwd=str(repo_dir),
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        return True, out
    except subprocess.CalledProcessError as exc:
        if check:
            detail = str(exc.output or "").strip()[:300]
            raise PatchGitApplyError("git_error", f"git {' '.join(args[:3])} 失败：{detail}") from None
        return False, str(exc.output or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PatchGitApplyError("git_error", f"执行 git 命令失败：{type(exc).__name__}") from None


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply_patch_handoff_pack_to_git(
    pack_zip: Path | str,
    target_repo: Path | str,
    *,
    git_branch: str,
    worktree_dir: Path | str | None = None,
    prefer_rust: bool = True,
) -> dict[str, Any]:
    """验签离线补丁交接包后，安全落地到全新 Git 分支或隔离 Git Worktree（失败自动全回滚，绝不自动 push）。"""
    pack_path = Path(pack_zip).resolve()
    if not pack_path.is_file():
        raise PatchGitApplyError("not_found", f"补丁交接包不存在：{pack_path}")
    repo_root = Path(target_repo).resolve()
    if not repo_root.is_dir():
        raise PatchGitApplyError("not_found", f"目标 Git 仓库目录不存在：{repo_root}")
    clean_branch = validate_safe_git_branch_name(git_branch)

    # 1) 强制前置离线验签（Rust bandi-edge 优先 + SoD + ZIP Slip + diff 路径绑定）
    verify_res = patch_handoff_pack.verify_patch_handoff_pack(pack_path, prefer_rust=prefer_rust)
    if not verify_res.get("ok"):
        raise PatchGitApplyError(
            "verification_failed",
            f"补丁交接包离线验签未通过，已阻断 Git 应用：{verify_res.get('error') or verify_res.get('errors')}",
        )

    # 2) 验证目标是有效 Git 仓且有合法 HEAD
    in_wt_ok, in_wt_out = _git_run(repo_root, ["rev-parse", "--is-inside-work-tree"], check=False)
    if not in_wt_ok or in_wt_out.strip().lower() != "true":
        raise PatchGitApplyError("not_git_repo", f"目标目录不是有效 Git 仓库：{repo_root}")
    _, head_out = _git_run(repo_root, ["rev-parse", "HEAD"])
    head_sha = head_out.strip()
    _, sym_out = _git_run(repo_root, ["symbolic-ref", "--short", "HEAD"], check=False)
    orig_ref = sym_out.strip() or head_sha

    # 目标分支绝不允许覆盖已有分支
    branch_exists, _ = _git_run(repo_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{clean_branch}"], check=False)
    if branch_exists:
        raise PatchGitApplyError("branch_exists", f"目标分支 {clean_branch} 已存在，拒绝覆盖")

    use_worktree = worktree_dir is not None and str(worktree_dir).strip() != ""
    wt_path: Path | None = None
    if use_worktree:
        wt_path = Path(worktree_dir).resolve()  # type: ignore[arg-type]
        if wt_path.exists():
            raise PatchGitApplyError("worktree_exists", f"隔离 worktree 目标路径已存在，拒绝覆盖：{wt_path}")
        if wt_path == repo_root or wt_path.is_relative_to(repo_root):
            raise PatchGitApplyError("unsafe_worktree", "隔离 worktree 目录不可嵌套在目标仓库内部")
    else:
        _, dirty_out = _git_run(repo_root, ["status", "--porcelain"])
        if dirty_out.strip():
            raise PatchGitApplyError(
                "dirty_worktree",
                "目标 Git 仓库存在未提交改动，拒绝原地建分支应用（请先清理或改用 --worktree <隔离目录>）",
            )

    # 3) 读取已验签包内 patch.diff 与 patch-manifest.json
    with zipfile.ZipFile(pack_path, "r") as zf:
        patch_bytes = zf.read("patch.diff")
        manifest = json.loads(zf.read("patch-manifest.json").decode("utf-8"))
    actual_patch_sha = hashlib.sha256(patch_bytes).hexdigest()
    if actual_patch_sha != str(manifest.get("patch_sha256") or ""):
        raise PatchGitApplyError("integrity_error", "patch.diff SHA-256 与 manifest 不一致")
    file_hashes = manifest.get("file_hashes")
    if not isinstance(file_hashes, dict) or not file_hashes:
        raise PatchGitApplyError("integrity_error", "manifest 缺少非空 file_hashes")

    tmp_stage = Path(tempfile.mkdtemp(prefix="bandi-git-apply-")).resolve()
    branch_created = False
    worktree_created = False
    backed_up: list[tuple[str, bool]] = []
    backup_dir = tmp_stage / "backup"
    apply_root = repo_root
    try:
        patch_file = tmp_stage / "patch.diff"
        patch_file.write_bytes(patch_bytes)

        if use_worktree and wt_path is not None:
            wt_path.parent.mkdir(parents=True, exist_ok=True)
            _git_run(repo_root, ["worktree", "add", "-b", clean_branch, str(wt_path), head_sha])
            worktree_created = True
            branch_created = True
            apply_root = wt_path
        else:
            _git_run(repo_root, ["checkout", "-b", clean_branch, head_sha])
            branch_created = True
            apply_root = repo_root

        # 4) 应用前逐文件 base_sha256 核验 + 备份
        for rel, meta in sorted(file_hashes.items()):
            if not patch_handoff_pack._is_safe_rel_path(rel) or not isinstance(meta, dict):
                raise PatchGitApplyError("integrity_error", f"manifest 条目非法：{rel}")
            exp_base = str(meta.get("base_sha256") or "").strip().lower()
            exp_after = str(meta.get("expected_after_sha256") or "").strip().lower()
            if (not exp_base and not exp_after) or (exp_base and not _SHA256_RE.match(exp_base)) or (exp_after and not _SHA256_RE.match(exp_after)):
                raise PatchGitApplyError("integrity_error", f"file_hashes 指纹非法：{rel}")
            raw_p = apply_root / rel
            if raw_p.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(raw_p)):
                raise PatchGitApplyError("unsafe_path", f"目标路径是符号链接，拒绝应用：{rel}")
            resolved = raw_p.resolve()
            if not resolved.is_relative_to(apply_root):
                raise PatchGitApplyError("unsafe_path", f"目标路径越界：{rel}")
            if exp_base:
                if not resolved.is_file():
                    raise PatchGitApplyError("base_drift", f"目标文件缺失：{rel}")
                got_base = _sha256_file(resolved)
                if got_base != exp_base:
                    raise PatchGitApplyError("base_drift", f"文件 {rel} 基线哈希漂移（{got_base[:12]} != {exp_base[:12]}），已中止并回滚")
                b_dst = backup_dir / rel
                b_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(resolved, b_dst)
                backed_up.append((rel, True))
            else:
                if resolved.exists():
                    raise PatchGitApplyError("base_drift", f"新增目标文件已存在：{rel}")
                backed_up.append((rel, False))

        # 5) git apply --check + git apply
        _git_run(apply_root, ["apply", "--whitespace=nowarn", "--check", str(patch_file)])
        _git_run(apply_root, ["apply", "--whitespace=nowarn", str(patch_file)])

        # 6) 应用后逐文件 expected_after_sha256 复验
        for rel, meta in sorted(file_hashes.items()):
            resolved = (apply_root / rel).resolve()
            exp_after = str(meta.get("expected_after_sha256") or "").strip().lower()
            if exp_after:
                if not resolved.is_file():
                    raise PatchGitApplyError("post_verify_failed", f"应用后文件缺失：{rel}")
                got_after = _sha256_file(resolved)
                if got_after != exp_after:
                    raise PatchGitApplyError("post_verify_failed", f"应用后 {rel} 哈希不匹配（{got_after[:12]} != {exp_after[:12]}），已自动回滚")
            elif resolved.exists():
                raise PatchGitApplyError("post_verify_failed", f"待删除文件应用后仍存在：{rel}")

        return {
            "ok": True,
            "schema_version": "bandi-git-apply-receipt/1.0",
            "git_branch": clean_branch,
            "worktree_dir": str(wt_path) if use_worktree and wt_path is not None else "",
            "isolated_worktree": bool(use_worktree),
            "base_commit": head_sha,
            "patch_sha256": actual_patch_sha,
            "applied_files": sorted(file_hashes.keys()),
            "verification_engine": str(verify_res.get("engine") or "python_fallback"),
            "auto_pushed": False,
            "next_steps_hint": (
                f"请在 {'worktree ' + str(wt_path) if use_worktree else '分支 ' + clean_branch} "
                "核对 `git diff` 并按团队流程提交（班底绝不自动 git push）。"
            ),
        }
    except Exception:
        # 原子回滚：恢复原文件 / 切回原分支 / 删除新建分支 / 清理隔离 worktree
        if worktree_created and wt_path is not None:
            _git_run(repo_root, ["worktree", "remove", "--force", str(wt_path)], check=False)
            if wt_path.exists():
                shutil.rmtree(wt_path, ignore_errors=True)
            _git_run(repo_root, ["worktree", "prune"], check=False)
        else:
            for rel, existed in backed_up:
                dst = (apply_root / rel).resolve()
                if existed and (backup_dir / rel).is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup_dir / rel, dst)
                elif not existed and dst.exists():
                    try:
                        dst.unlink()
                    except OSError:
                        pass
            if branch_created:
                _git_run(repo_root, ["checkout", "--force", orig_ref], check=False)
        if branch_created:
            _git_run(repo_root, ["branch", "-D", clean_branch], check=False)
        raise
    finally:
        shutil.rmtree(tmp_stage, ignore_errors=True)


__all__ = [
    "PatchGitApplyError",
    "validate_safe_git_branch_name",
    "apply_patch_handoff_pack_to_git",
]
