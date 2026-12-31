"""离线补丁交接包安全 Git 分支 / Worktree 落地内核（v4.3.0 Wave 2 · 三方红队加固版）。

为真实大仓实战（Phase A Dogfooding）提供可审计、可自动回滚的一键分支落地能力：
1. **前置离线验签与补丁头核验**：调用 `patch_handoff_pack.verify_patch_handoff_pack`（优先 Rust
   `bandi-edge`）并独立核验 `patch.diff` 不含二进制/重命名/符号链接（`mode 120000`）头；
2. **宿主机防 RCE 隔离执行**：
   - 分支名严守安全白名单（拒绝 `..`、前导 `-`、`.lock`、`@{` 与控制字符），且**绝不覆盖已有分支**；
   - 原地模式要求 `git status --porcelain` 100% 干净（绝不偷偷 stash 或覆盖用户未提交改动）；
   - `--worktree <dir>` 模式在全新隔离工作树中建分支落盘，**主工作区 0 字节改动**；
   - 所有 `git` 子命令强制隔离环境（剥离全部 `GIT_*` 环境变量、`GIT_CONFIG_NOSYSTEM=1`、空全局配置、
     `GIT_TERMINAL_PROMPT=0`）并显式 `-c core.hooksPath=/dev/null -c core.fsmonitor=false
     -c core.autocrlf=false -c core.symlinks=false -c diff.external= -c core.pager=cat`，
     并在任何写/checkout 操作前前置扫描目标仓 `.git/config`，发现 `filter.*.smudge|clean|process`、
     `core.fsmonitor`、`core.sshcommand`、`diff.*.textconv|command`、`credential.helper` 一律 fail-closed 拒执行；
3. **前后 SHA-256 校验与不误伤回滚**：应用前后均做符号链接/越界/SHA-256 复验；失败时自动清理半成品
   worktree 与新建分支；原地回滚仅恢复本次备份文件并在确认工作树干净后无 `--force` 切回原分支或
   detached HEAD（遇用户并发改动绝不执行 `--force` 覆写），且**绝不自动 `git push`**。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Mapping
import zipfile

from . import patch_handoff_pack

_LOGGER = logging.getLogger(__name__)
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_GIT_ARGS: tuple[str, ...] = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.untrackedCache=false",
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.symlinks=false",
    "-c",
    "core.quotepath=false",
    "-c",
    "core.attributesfile=/dev/null",
    "-c",
    "diff.external=",
    "-c",
    "core.pager=cat",
)
_SAFE_HOST_ENV_KEYS: tuple[str, ...] = (
    "PATH",
    "SystemRoot",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TMP",
    "TEMP",
    "TMPDIR",
    "LANG",
    "LC_ALL",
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


def _build_isolated_git_env(empty_global_cfg: Path, *, optional_locks: bool = True) -> dict[str, str]:
    """构建剥离全部外部 `GIT_*` 注入变量的最小安全 Git 子进程环境。"""
    safe_env: dict[str, str] = {}
    for k in _SAFE_HOST_ENV_KEYS:
        val = os.environ.get(k)
        if val:
            safe_env[k] = val
    safe_env["HOME"] = str(empty_global_cfg.parent)
    safe_env["XDG_CONFIG_HOME"] = str(empty_global_cfg.parent)
    safe_env["GIT_CONFIG_NOSYSTEM"] = "1"
    safe_env["GIT_CONFIG_GLOBAL"] = str(empty_global_cfg)
    safe_env["GIT_TERMINAL_PROMPT"] = "0"
    if not optional_locks:
        safe_env["GIT_OPTIONAL_LOCKS"] = "0"
    return safe_env


def _git_read_head_blob(
    repo_dir: Path,
    rel: str,
    *,
    env: Mapping[str, str],
    timeout_s: float = 30.0,
) -> bytes | None:
    """只读读取 `HEAD:<rel>` 原始字节（不做文本换行归一化，不存在返回 None）。"""
    git_bin = shutil.which("git")
    if not git_bin:
        raise PatchGitApplyError("git_unavailable", "宿主机未找到 git 可执行文件")
    cmd = [git_bin, *_SAFE_GIT_ARGS, "cat-file", "-p", f"HEAD:{rel}"]
    try:
        return subprocess.check_output(
            cmd,
            cwd=str(repo_dir),
            env=dict(env),
            stderr=subprocess.DEVNULL,
            timeout=timeout_s,
        )
    except subprocess.CalledProcessError:
        return None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PatchGitApplyError("git_error", f"读取 HEAD 基准对象失败：{type(exc).__name__}") from None


def _git_run(
    repo_dir: Path,
    args: list[str],
    *,
    env: Mapping[str, str],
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
            env=dict(env),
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


def _assert_safe_repo_git_config(repo_root: Path, git_env: Mapping[str, str]) -> None:
    """只读检查目标仓全部本地/含 include/worktree 配置（fail-closed），拒绝一切外部命令执行或外部配置引入。"""
    # 使用 --show-scope 跳过我们自己通过 -c 注入的 command 作用域，严检 local / worktree / unknown 作用域
    for cfg_args in (["config", "--local", "--list"], ["config", "--includes", "--show-scope", "--list"]):
        ok, cfg_out = _git_run(repo_root, cfg_args, env=git_env, check=False)
        if not ok:
            raise PatchGitApplyError(
                "unsafe_repo_config",
                f"无法安全读取目标仓 Git 配置（git {' '.join(cfg_args)} 失败），已 fail-closed 拒绝应用",
            )
        has_scope = "--show-scope" in cfg_args
        for raw_line in cfg_out.splitlines():
            line = raw_line
            if has_scope:
                if "\t" not in line:
                    continue
                scope, line = line.split("\t", 1)
                if scope.strip().lower() == "command":
                    continue
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            k = key.strip().lower()
            v = val.strip()
            if not v:
                continue
            if k == "include.path" or k.startswith("includeif."):
                raise PatchGitApplyError("unsafe_repo_config", f"目标仓 .git/config 包含外部配置引入 {k}，已 fail-closed 拒绝应用")
            if k == "extensions.worktreeconfig" and v.lower() not in ("false", "0", "no", "off"):
                raise PatchGitApplyError("unsafe_repo_config", "目标仓启用了 extensions.worktreeConfig，已 fail-closed 拒绝应用")
            if k == "core.fsmonitor" and v.lower() not in ("false", "0", "no", "off"):
                raise PatchGitApplyError("unsafe_repo_config", "目标仓 .git/config 启用了 core.fsmonitor 外部命令，已 fail-closed 拒绝应用")
            if k.startswith("filter.") and (k.endswith(".smudge") or k.endswith(".clean") or k.endswith(".process")):
                raise PatchGitApplyError("unsafe_repo_config", f"目标仓 .git/config 包含高危过滤器配置 {k}，已 fail-closed 拒绝应用")
            if k in ("core.sshcommand", "core.askpass", "core.editor", "core.pager", "diff.external", "credential.helper"):
                raise PatchGitApplyError("unsafe_repo_config", f"目标仓 .git/config 包含高危外部命令配置 {k}，已 fail-closed 拒绝应用")
            if k.startswith("diff.") and (k.endswith(".textconv") or k.endswith(".command")):
                raise PatchGitApplyError("unsafe_repo_config", f"目标仓 .git/config 包含高危 diff 外部命令配置 {k}，已 fail-closed 拒绝应用")
            if k.startswith("alias.") and v.startswith("!"):
                raise PatchGitApplyError("unsafe_repo_config", f"目标仓 .git/config 包含 shell alias {k}，已 fail-closed 拒绝应用")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _flip_eol_bytes(raw: bytes) -> bytes:
    """仅在 CRLF↔LF 之间做纯行尾切换（不改变任何非行尾字节）。"""
    if b"\r\n" in raw:
        return raw.replace(b"\r\n", b"\n")
    return raw.replace(b"\n", b"\r\n")


def _align_patch_eol_for_files(patch_text: str, eol_by_rel: Mapping[str, str]) -> str:
    """只把适配文件的 hunk 正文行尾对齐到 worktree 实际行尾，其余文件段逐字节保留。"""
    out: list[str] = []
    lines = patch_text.splitlines(keepends=True)
    cur_rel = ""
    old_rem = 0
    new_rem = 0
    in_hunk = False
    for line in lines:
        if in_hunk:
            if old_rem <= 0 and new_rem <= 0:
                in_hunk = False
            else:
                prefix = line[:1]
                if prefix == "\\":
                    out.append(line if line.endswith("\n") else line + "\n")
                    continue
                if prefix in (" ", "-", "+"):
                    target_eol = eol_by_rel.get(cur_rel)
                    if target_eol is None:
                        out.append(line)
                    else:
                        if line.endswith("\r\n"):
                            core = line[:-2]
                        elif line.endswith("\n"):
                            core = line[:-1]
                        else:
                            core = line
                        out.append(core + ("\r\n" if target_eol == "crlf" else "\n"))
                    if prefix == " ":
                        old_rem -= 1
                        new_rem -= 1
                    elif prefix == "-":
                        old_rem -= 1
                    else:
                        new_rem -= 1
                    continue
                in_hunk = False
        if line.startswith("diff --git "):
            cur_rel = ""
            parts = line.rstrip("\r\n").split(" ")
            b_path = parts[-1] if parts else ""
            if b_path.startswith("b/"):
                cur_rel = b_path[2:]
        elif line.startswith("--- "):
            cand = line[4:].rstrip("\r\n").strip()
            if cand.startswith("a/"):
                cur_rel = cand[2:]
            elif cand and cand != "/dev/null":
                cur_rel = cand
            else:
                cur_rel = ""
        elif line.startswith("+++ "):
            cand = line[4:].rstrip("\r\n").strip()
            if cand.startswith("b/"):
                cur_rel = cand[2:]
            elif cand and cand != "/dev/null":
                cur_rel = cand
        elif line.startswith("@@"):
            m_hunk = re.match(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)
            old_rem = int(m_hunk.group(1)) if (m_hunk and m_hunk.group(1) is not None) else 1
            new_rem = int(m_hunk.group(2)) if (m_hunk and m_hunk.group(2) is not None) else 1
            in_hunk = old_rem > 0 or new_rem > 0
        out.append(line)
    return "".join(out)


def _assert_safe_target_file(apply_root: Path, rel: str) -> Path:
    raw_p = apply_root / rel
    if raw_p.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(raw_p)):
        raise PatchGitApplyError("unsafe_path", f"目标路径是符号链接，拒绝应用：{rel}")
    # 同时检查沿途每个父目录都不是符号链接/Junction
    cur = apply_root
    for part in Path(rel).parts[:-1]:
        cur = cur / part
        if cur.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(cur)):
            raise PatchGitApplyError("unsafe_path", f"目标父目录包含符号链接，拒绝应用：{rel}")
    resolved = raw_p.resolve()
    if not resolved.is_relative_to(apply_root):
        raise PatchGitApplyError("unsafe_path", f"目标路径越界：{rel}")
    return resolved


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

    # 2) 读取已验签包内 patch.diff 与 patch-manifest.json，并二次校验不含符号链接/二进制补丁头
    with zipfile.ZipFile(pack_path, "r") as zf:
        patch_bytes = zf.read("patch.diff")
        manifest = json.loads(zf.read("patch-manifest.json").decode("utf-8"))
    actual_patch_sha = hashlib.sha256(patch_bytes).hexdigest()
    if actual_patch_sha != str(manifest.get("patch_sha256") or ""):
        raise PatchGitApplyError("integrity_error", "patch.diff SHA-256 与 manifest 不一致")
    diff_ok, diff_paths, diff_err = patch_handoff_pack.extract_unified_diff_paths(
        patch_bytes.decode("utf-8", errors="replace")
    )
    if not diff_ok:
        raise PatchGitApplyError("integrity_error", f"patch.diff 含不安全或非法头：{diff_err}")
    file_hashes = manifest.get("file_hashes")
    if not isinstance(file_hashes, dict) or not file_hashes or set(diff_paths) != set(file_hashes.keys()):
        raise PatchGitApplyError("integrity_error", "manifest file_hashes 与 patch.diff 路径不一致")

    tmp_stage = Path(tempfile.mkdtemp(prefix="bandi-git-apply-")).resolve()
    empty_global_cfg = tmp_stage / "empty.gitconfig"
    empty_global_cfg.write_text("", encoding="utf-8")
    git_env = _build_isolated_git_env(empty_global_cfg)

    branch_created = False
    worktree_created = False
    backed_up: list[tuple[str, bool]] = []
    backup_dir = tmp_stage / "backup"
    apply_root = repo_root
    use_worktree = worktree_dir is not None and str(worktree_dir).strip() != ""
    wt_path: Path | None = None
    orig_ref = ""

    try:
        # 3) 验证目标是有效 Git 仓、无高危本地外部命令配置且有合法 HEAD
        in_wt_ok, in_wt_out = _git_run(repo_root, ["rev-parse", "--is-inside-work-tree"], env=git_env, check=False)
        if not in_wt_ok or in_wt_out.strip().lower() != "true":
            raise PatchGitApplyError("not_git_repo", f"目标目录不是有效 Git 仓库：{repo_root}")
        _assert_safe_repo_git_config(repo_root, git_env)

        _, head_out = _git_run(repo_root, ["rev-parse", "HEAD"], env=git_env)
        head_sha = head_out.strip()
        sym_ok, sym_out = _git_run(repo_root, ["symbolic-ref", "--short", "HEAD"], env=git_env, check=False)
        orig_ref = sym_out.strip() if (sym_ok and sym_out.strip()) else head_sha

        # 目标分支绝不允许覆盖已有分支
        branch_exists, _ = _git_run(
            repo_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{clean_branch}"], env=git_env, check=False
        )
        if branch_exists:
            raise PatchGitApplyError("branch_exists", f"目标分支 {clean_branch} 已存在，拒绝覆盖")

        if use_worktree:
            wt_path = Path(worktree_dir).resolve()  # type: ignore[arg-type]
            if wt_path.exists():
                raise PatchGitApplyError("worktree_exists", f"隔离 worktree 目标路径已存在，拒绝覆盖：{wt_path}")
            if wt_path == repo_root or wt_path.is_relative_to(repo_root):
                raise PatchGitApplyError("unsafe_worktree", "隔离 worktree 目录不可嵌套在目标仓库内部")
        else:
            _, dirty_out = _git_run(repo_root, ["status", "--porcelain"], env=git_env)
            if dirty_out.strip():
                raise PatchGitApplyError(
                    "dirty_worktree",
                    "目标 Git 仓库存在未提交改动，拒绝原地建分支应用（请先清理或改用 --worktree <隔离目录>）",
                )

        patch_file = tmp_stage / "patch.diff"
        patch_file.write_bytes(patch_bytes)

        if use_worktree and wt_path is not None:
            wt_path.parent.mkdir(parents=True, exist_ok=True)
            _git_run(repo_root, ["worktree", "add", "-b", clean_branch, str(wt_path), head_sha], env=git_env)
            worktree_created = True
            branch_created = True
            apply_root = wt_path
        else:
            _git_run(repo_root, ["checkout", "-b", clean_branch, head_sha], env=git_env)
            branch_created = True
            apply_root = repo_root

        # 4) 应用前逐文件符号链接/边界/base_sha256 核验 + 备份
        # 仅当整文件除 CRLF↔LF 外无任何字节差异时才放行，防篡改强度不降级
        eol_adapted_files: dict[str, str] = {}
        for rel, meta in sorted(file_hashes.items()):
            if not patch_handoff_pack._is_safe_rel_path(rel) or not isinstance(meta, dict):
                raise PatchGitApplyError("integrity_error", f"manifest 条目非法：{rel}")
            exp_base = str(meta.get("base_sha256") or "").strip().lower()
            exp_after = str(meta.get("expected_after_sha256") or "").strip().lower()
            if (not exp_base and not exp_after) or (exp_base and not _SHA256_RE.match(exp_base)) or (exp_after and not _SHA256_RE.match(exp_after)):
                raise PatchGitApplyError("integrity_error", f"file_hashes 指纹非法：{rel}")
            resolved = _assert_safe_target_file(apply_root, rel)
            if exp_base:
                if not resolved.is_file():
                    raise PatchGitApplyError("base_drift", f"目标文件缺失：{rel}")
                got_base = _sha256_file(resolved)
                if got_base != exp_base:
                    raw_base = resolved.read_bytes()
                    adapted_eol = ""
                    if b"\x00" not in raw_base:
                        alt_sha = hashlib.sha256(_flip_eol_bytes(raw_base)).hexdigest()
                        if alt_sha == exp_base:
                            adapted_eol = "crlf" if b"\r\n" in raw_base else "lf"
                        elif use_worktree:
                            # 兼容 Windows 混合行尾（如工作树仅末行 CRLF、Git blob 全 LF）：
                            # 必须同时满足主仓工作树原字节精确匹配 exp_base 且归一化 LF 后逐字节全等
                            repo_src = _assert_safe_target_file(repo_root, rel)
                            if repo_src.is_file():
                                repo_raw = repo_src.read_bytes()
                                if (
                                    b"\x00" not in repo_raw
                                    and hashlib.sha256(repo_raw).hexdigest() == exp_base
                                    and repo_raw.replace(b"\r\n", b"\n") == raw_base.replace(b"\r\n", b"\n")
                                ):
                                    adapted_eol = "crlf" if b"\r\n" in raw_base else "lf"
                    if not adapted_eol:
                        raise PatchGitApplyError("base_drift", f"文件 {rel} 基线哈希漂移（{got_base[:12]} != {exp_base[:12]}），已中止并回滚")
                    eol_adapted_files[rel] = adapted_eol
                b_dst = backup_dir / rel
                b_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(resolved, b_dst)
                backed_up.append((rel, True))
            else:
                if resolved.exists():
                    raise PatchGitApplyError("base_drift", f"新增目标文件已存在：{rel}")
                backed_up.append((rel, False))

        # 5) git apply --check + git apply（适配文件仅对齐 hunk 行尾，原始 patch.diff 与验签指纹不变）
        if eol_adapted_files:
            aligned_text = _align_patch_eol_for_files(
                patch_bytes.decode("utf-8"), eol_adapted_files
            )
            patch_file = tmp_stage / "patch.apply.diff"
            patch_file.write_bytes(aligned_text.encode("utf-8"))
        _git_run(apply_root, ["apply", "--whitespace=nowarn", "--check", str(patch_file)], env=git_env)
        _git_run(apply_root, ["apply", "--whitespace=nowarn", str(patch_file)], env=git_env)

        # 6) 应用后逐文件符号链接/边界 + expected_after_sha256 复验
        for rel, meta in sorted(file_hashes.items()):
            resolved = _assert_safe_target_file(apply_root, rel)
            exp_after = str(meta.get("expected_after_sha256") or "").strip().lower()
            if exp_after:
                if not resolved.is_file():
                    raise PatchGitApplyError("post_verify_failed", f"应用后文件缺失：{rel}")
                got_after = _sha256_file(resolved)
                if got_after != exp_after:
                    alt_ok = False
                    if rel in eol_adapted_files:
                        raw_after = resolved.read_bytes()
                        if b"\x00" not in raw_after:
                            alt_after_sha = hashlib.sha256(_flip_eol_bytes(raw_after)).hexdigest()
                            alt_ok = alt_after_sha == exp_after
                    if not alt_ok:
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
            "eol_adapted_files": dict(sorted(eol_adapted_files.items())),
            "verification_engine": str(verify_res.get("engine") or "python_fallback"),
            "auto_pushed": False,
            "next_steps_hint": (
                f"请在 {'worktree ' + str(wt_path) if use_worktree else '分支 ' + clean_branch} "
                "核对 `git diff` 并按团队流程提交（班底绝不自动 git push）。"
            ),
        }
    except Exception:
        # 原子且不误伤并发编辑的回滚：清理隔离 worktree（含半成品）或仅恢复本次备份文件
        if use_worktree and wt_path is not None:
            if worktree_created or wt_path.exists():
                _git_run(repo_root, ["worktree", "remove", "--force", str(wt_path)], env=git_env, check=False)
                if wt_path.exists():
                    shutil.rmtree(wt_path, ignore_errors=True)
                _git_run(repo_root, ["worktree", "prune"], env=git_env, check=False)
        else:
            for rel, existed in backed_up:
                raw_dst = apply_root / rel
                if raw_dst.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(raw_dst)):
                    try:
                        raw_dst.unlink()
                    except OSError:
                        pass
                    continue
                dst = raw_dst.resolve()
                if not dst.is_relative_to(apply_root):
                    continue
                if existed and (backup_dir / rel).is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup_dir / rel, dst)
                elif not existed and dst.exists():
                    try:
                        dst.unlink()
                    except OSError:
                        pass
            if branch_created and orig_ref:
                st_ok, st_out = _git_run(repo_root, ["status", "--porcelain"], env=git_env, check=False)
                if st_ok and not st_out.strip():
                    # 仅在工作树完全干净时无 --force 切回原分支/detached HEAD，绝不覆写并发用户编辑
                    co_ok, _ = _git_run(repo_root, ["checkout", orig_ref], env=git_env, check=False)
                    if not co_ok:
                        _LOGGER.warning("回滚切回原引用 %s 未成功，保留现场供人工核对", orig_ref)
                else:
                    _LOGGER.warning("回滚阶段检测到并发未提交改动，已跳过 checkout --force 避免误伤用户文件")
        # 兜底删除已建或半成品目标分支（仅当 HEAD 不再指向该分支）
        still_exists, _ = _git_run(
            repo_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{clean_branch}"], env=git_env, check=False
        )
        if still_exists and (branch_created or use_worktree):
            cur_ok, cur_sym = _git_run(repo_root, ["symbolic-ref", "--short", "HEAD"], env=git_env, check=False)
            if not (cur_ok and cur_sym.strip() == clean_branch):
                _git_run(repo_root, ["branch", "-D", clean_branch], env=git_env, check=False)
        raise
    finally:
        shutil.rmtree(tmp_stage, ignore_errors=True)


def dry_run_apply_patch_handoff_pack(
    pack_zip: Path | str,
    target_repo: Path | str,
    *,
    git_branch: str,
    worktree_dir: Path | str | None = None,
    prefer_rust: bool = True,
) -> dict[str, Any]:
    """只读预检离线补丁交接包落地条件（验签 + 补丁头 + .git/config 扫描 + 分支/干净度 + 基准 SHA + git apply --check），
    对目标仓库保持零字节修改与零分支创建。"""
    pack_path = Path(pack_zip).resolve()
    if not pack_path.is_file():
        raise PatchGitApplyError("not_found", f"补丁交接包不存在：{pack_path}")
    repo_root = Path(target_repo).resolve()
    if not repo_root.is_dir():
        raise PatchGitApplyError("not_found", f"目标 Git 仓库目录不存在：{repo_root}")
    clean_branch = validate_safe_git_branch_name(git_branch)

    verify_res = patch_handoff_pack.verify_patch_handoff_pack(pack_path, prefer_rust=prefer_rust)
    if not verify_res.get("ok"):
        raise PatchGitApplyError(
            "verification_failed",
            f"补丁交接包离线验签未通过，已阻断预检：{verify_res.get('error') or verify_res.get('errors')}",
        )

    with zipfile.ZipFile(pack_path, "r") as zf:
        patch_bytes = zf.read("patch.diff")
        manifest = json.loads(zf.read("patch-manifest.json").decode("utf-8"))
    actual_patch_sha = hashlib.sha256(patch_bytes).hexdigest()
    if actual_patch_sha != str(manifest.get("patch_sha256") or ""):
        raise PatchGitApplyError("integrity_error", "patch.diff SHA-256 与 manifest 不一致")
    diff_ok, diff_paths, diff_err = patch_handoff_pack.extract_unified_diff_paths(
        patch_bytes.decode("utf-8", errors="replace")
    )
    if not diff_ok:
        raise PatchGitApplyError("integrity_error", f"patch.diff 含不安全或非法头：{diff_err}")
    file_hashes = manifest.get("file_hashes")
    if not isinstance(file_hashes, dict) or not file_hashes or set(diff_paths) != set(file_hashes.keys()):
        raise PatchGitApplyError("integrity_error", "manifest file_hashes 与 patch.diff 路径不一致")

    tmp_stage = Path(tempfile.mkdtemp(prefix="bandi-git-dryrun-")).resolve()
    empty_global_cfg = tmp_stage / "empty.gitconfig"
    empty_global_cfg.write_text("", encoding="utf-8")
    # 强制 GIT_OPTIONAL_LOCKS=0，确保 git status / rev-parse / apply --check 绝不刷新 .git/index
    git_env = _build_isolated_git_env(empty_global_cfg, optional_locks=False)
    use_worktree = worktree_dir is not None and str(worktree_dir).strip() != ""
    wt_path: Path | None = None
    try:
        in_wt_ok, in_wt_out = _git_run(repo_root, ["rev-parse", "--is-inside-work-tree"], env=git_env, check=False)
        if not in_wt_ok or in_wt_out.strip().lower() != "true":
            raise PatchGitApplyError("not_git_repo", f"目标目录不是有效 Git 仓库：{repo_root}")
        _assert_safe_repo_git_config(repo_root, git_env)

        _, head_out = _git_run(repo_root, ["rev-parse", "HEAD"], env=git_env)
        head_sha = head_out.strip()
        branch_exists, _ = _git_run(
            repo_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{clean_branch}"], env=git_env, check=False
        )
        if branch_exists:
            raise PatchGitApplyError("branch_exists", f"目标分支 {clean_branch} 已存在，拒绝覆盖")

        if use_worktree:
            wt_path = Path(worktree_dir).resolve()  # type: ignore[arg-type]
            if wt_path.exists():
                raise PatchGitApplyError("worktree_exists", f"隔离 worktree 目标路径已存在，拒绝覆盖：{wt_path}")
            if wt_path == repo_root or wt_path.is_relative_to(repo_root):
                raise PatchGitApplyError("unsafe_worktree", "隔离 worktree 目录不可嵌套在目标仓库内部")
        else:
            _, dirty_out = _git_run(repo_root, ["status", "--porcelain"], env=git_env)
            if dirty_out.strip():
                raise PatchGitApplyError(
                    "dirty_worktree",
                    "目标 Git 仓库存在未提交改动，拒绝原地建分支应用（请先清理或改用 --worktree <隔离目录>）",
                )

        # --worktree 模式在临时隔离目录提取 HEAD 原始对象做校验，与真实 worktree add <HEAD> 行为 100% 同构且零改动主仓
        check_root = repo_root
        if use_worktree:
            check_root = tmp_stage / "head_stage"
            check_root.mkdir(parents=True, exist_ok=True)
            _git_run(check_root, ["init", "-q"], env=git_env)

        eol_adapted_files: dict[str, str] = {}
        for rel, meta in sorted(file_hashes.items()):
            if not patch_handoff_pack._is_safe_rel_path(rel) or not isinstance(meta, dict):
                raise PatchGitApplyError("integrity_error", f"manifest 条目非法：{rel}")
            exp_base = str(meta.get("base_sha256") or "").strip().lower()
            exp_after = str(meta.get("expected_after_sha256") or "").strip().lower()
            if (not exp_base and not exp_after) or (exp_base and not _SHA256_RE.match(exp_base)) or (exp_after and not _SHA256_RE.match(exp_after)):
                raise PatchGitApplyError("integrity_error", f"file_hashes 指纹非法：{rel}")
            if use_worktree:
                head_blob = _git_read_head_blob(repo_root, rel, env=git_env)
                staged_file = _assert_safe_target_file(check_root, rel)
                if exp_base:
                    if head_blob is None:
                        raise PatchGitApplyError("base_drift", f"目标文件在 HEAD 中缺失：{rel}")
                    staged_file.parent.mkdir(parents=True, exist_ok=True)
                    staged_file.write_bytes(head_blob)
                    got_base = hashlib.sha256(head_blob).hexdigest()
                    if got_base != exp_base:
                        adapted_eol = ""
                        if b"\x00" not in head_blob:
                            if hashlib.sha256(_flip_eol_bytes(head_blob)).hexdigest() == exp_base:
                                adapted_eol = "crlf" if b"\r\n" in head_blob else "lf"
                            else:
                                # 同步对齐真实 worktree 应用的 Windows 混合行尾兜底逻辑
                                repo_src = _assert_safe_target_file(repo_root, rel)
                                if repo_src.is_file():
                                    repo_raw = repo_src.read_bytes()
                                    if (
                                        b"\x00" not in repo_raw
                                        and hashlib.sha256(repo_raw).hexdigest() == exp_base
                                        and repo_raw.replace(b"\r\n", b"\n") == head_blob.replace(b"\r\n", b"\n")
                                    ):
                                        adapted_eol = "crlf" if b"\r\n" in head_blob else "lf"
                        if not adapted_eol:
                            raise PatchGitApplyError("base_drift", f"文件 {rel} 基线哈希漂移（{got_base[:12]} != {exp_base[:12]}）")
                        eol_adapted_files[rel] = adapted_eol
                elif head_blob is not None:
                    raise PatchGitApplyError("base_drift", f"新增目标文件在 HEAD 中已存在：{rel}")
            else:
                resolved = _assert_safe_target_file(repo_root, rel)
                if exp_base:
                    if not resolved.is_file():
                        raise PatchGitApplyError("base_drift", f"目标文件缺失：{rel}")
                    got_base = _sha256_file(resolved)
                    if got_base != exp_base:
                        raw_base = resolved.read_bytes()
                        adapted_eol = ""
                        if b"\x00" not in raw_base and hashlib.sha256(_flip_eol_bytes(raw_base)).hexdigest() == exp_base:
                            adapted_eol = "crlf" if b"\r\n" in raw_base else "lf"
                        if not adapted_eol:
                            raise PatchGitApplyError("base_drift", f"文件 {rel} 基线哈希漂移（{got_base[:12]} != {exp_base[:12]}）")
                        eol_adapted_files[rel] = adapted_eol
                elif resolved.exists():
                    raise PatchGitApplyError("base_drift", f"新增目标文件已存在：{rel}")

        patch_file = tmp_stage / "patch.diff"
        if eol_adapted_files:
            patch_file.write_bytes(_align_patch_eol_for_files(patch_bytes.decode("utf-8"), eol_adapted_files).encode("utf-8"))
        else:
            patch_file.write_bytes(patch_bytes)
        _git_run(check_root, ["apply", "--whitespace=nowarn", "--check", str(patch_file)], env=git_env)

        return {
            "ok": True,
            "dry_run": True,
            "mutated_target_repo": False,
            "schema_version": "bandi-git-apply-dry-run/1.0",
            "git_branch": clean_branch,
            "worktree_dir": str(wt_path) if use_worktree and wt_path is not None else "",
            "isolated_worktree": bool(use_worktree),
            "base_commit": head_sha,
            "patch_sha256": actual_patch_sha,
            "planned_files": sorted(file_hashes.keys()),
            "eol_adapted_files": dict(sorted(eol_adapted_files.items())),
            "verification_engine": str(verify_res.get("engine") or "python_fallback"),
        }
    finally:
        shutil.rmtree(tmp_stage, ignore_errors=True)


__all__ = [
    "PatchGitApplyError",
    "validate_safe_git_branch_name",
    "dry_run_apply_patch_handoff_pack",
    "apply_patch_handoff_pack_to_git",
]
