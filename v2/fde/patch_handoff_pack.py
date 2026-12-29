"""SoD 门控离线防篡改可回滚补丁交接包（`bandi-patch-handoff-pack/1.0` · v4.2.0 Wave 1 红队加固版）。

核心安全与交付契约（严守 R3 与双人四眼）：
1. **事件账权威 + 四眼签收门禁**：必须同时满足 `patch_proposal.passed is True`、`review.decision == "approved"`、
   `review.cross_family_verified is True`、`reviewed_by != dispatched_by`（NFKC/别名归一化），且 `events.jsonl` /
   `bandi_event_chain` 最新 `signoff.recorded` 事件与签收记录严格一致；
2. **补丁路径与文件哈希强绑定**：解析 `patch.diff` 全部改动路径（拒绝 rename/copy/binary/越界路径），要求
   `diff_paths == set(changed_files) == set(file_hashes.keys())` 且非空，每文件至少包含有效 64 位 SHA-256；
3. **离线安全应用 + 自动回滚**：`apply-safe.sh` / `apply-safe.ps1` 自解析 `patch.diff` 并校验与 `file_hashes`
   完全一致、拒绝符号链接与新建文件误覆盖、使用 `git -c core.autocrlf=false apply --whitespace=nowarn` 保持精确字节、
   写后校验 `expected_after_sha256`（或删除确认），失败自动恢复备份零脏态；
4. **双引擎离线验签**：优先调用原生 Rust `bandi-edge v3.1.0 verify-patch-pack`（遇旧版 `unknown_op` 安全回退纯 Python）。
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import re
import zipfile
from typing import Any, Mapping

from . import ac_worker, change_quota_realism, edge_bridge, events as fde_events, security_primitives

PATCH_HANDOFF_SCHEMA_VERSION = "bandi-patch-handoff-pack/1.0"
_FIXED_ZIP_DT = (2026, 1, 1, 0, 0, 0)
_MAX_VERIFY_UNCOMPRESSED_BYTES = 16 * 1024 * 1024  # 16 MiB 防 Zip Bomb
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_PACK_MEMBERS: tuple[str, ...] = (
    "patch.diff",
    "tier0-tier1-proof.json",
    "sod-approval-anchor.json",
    "apply-safe.sh",
    "apply-safe.ps1",
    "patch-manifest.json",
)


def _canonical_json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_safe_rel_path(path_str: str) -> bool:
    if not path_str or len(path_str) > 240:
        return False
    if path_str.startswith(("/", "\\")) or "\\" in path_str or ":" in path_str:
        return False
    if any(ord(ch) < 32 for ch in path_str):
        return False
    parts = path_str.split("/")
    return all(seg and seg not in (".", "..") for seg in parts)


def extract_unified_diff_paths(diff_text: str) -> tuple[bool, list[str], str]:
    """严格解析 unified diff 改动的目标路径集合；拒绝二进制/重命名/拷贝/引号转义/路径穿越。"""
    text = str(diff_text or "")
    if not text.strip():
        return False, [], "patch.diff 内容为空"
    lines = text.splitlines()
    paths: set[str] = set()
    i = 0
    in_hunk = False
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("@@ "):
            in_hunk = True
            i += 1
            continue
        if in_hunk and (ln.startswith((" ", "+", "-", "\\")) or ln == ""):
            if not (ln.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")):
                i += 1
                continue
            in_hunk = False
        if ln.startswith(
            (
                "GIT binary patch",
                "Binary files ",
                "rename from ",
                "rename to ",
                "copy from ",
                "copy to ",
                "new file mode 120",
                "old mode 120",
                "new mode 120",
                "deleted file mode 120",
            )
        ):
            return False, [], f"补丁包含不受支持的高危头：{ln[:64]}"
        if ln.startswith("index "):
            idx_parts = ln.split()
            if len(idx_parts) >= 3 and idx_parts[-1].startswith("120"):
                return False, [], f"补丁包含符号链接目标改写（index mode {idx_parts[-1]}），已拒绝"
        if ln.startswith("diff --git "):
            in_hunk = False
            parts = ln[len("diff --git ") :].strip().split(" ")
            if len(parts) != 2 or not parts[0].startswith("a/") or not parts[1].startswith("b/"):
                return False, [], "diff --git 头格式非法"
            p_a, p_b = parts[0][2:], parts[1][2:]
            if not _is_safe_rel_path(p_a) or not _is_safe_rel_path(p_b):
                return False, [], "diff --git 包含非法路径"
            paths.add(p_a)
            paths.add(p_b)
            i += 1
            continue
        if ln.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            in_hunk = False
            raw_old = ln[4:].split("\t", 1)[0].strip()
            raw_new = lines[i + 1][4:].split("\t", 1)[0].strip()
            if raw_old.startswith('"') or raw_new.startswith('"'):
                return False, [], "补丁头包含引号转义路径，已拒绝"
            if raw_old != "/dev/null":
                old_rel = raw_old[2:] if raw_old.startswith("a/") else raw_old
                if not _is_safe_rel_path(old_rel):
                    return False, [], f"补丁旧文件路径非法：{raw_old}"
                paths.add(old_rel)
            if raw_new != "/dev/null":
                new_rel = raw_new[2:] if raw_new.startswith("b/") else raw_new
                if not _is_safe_rel_path(new_rel):
                    return False, [], f"补丁新文件路径非法：{raw_new}"
                paths.add(new_rel)
            if raw_old == "/dev/null" and raw_new == "/dev/null":
                return False, [], "补丁头双侧均为 /dev/null"
            i += 2
            continue
        i += 1
    if not paths:
        return False, [], "patch.diff 未解析出任何合法目标文件头"
    return True, sorted(paths), ""


def _render_apply_safe_sh() -> bytes:
    script = r"""#!/usr/bin/env sh
# Bandi FDE Offline Safe Patch Applier (diff-path bound + pre/post hash check + atomic backup/rollback)
# Usage: sh apply-safe.sh <target-repo-dir>
set -eu

if [ "$#" -lt 1 ]; then
  echo "Usage: sh apply-safe.sh <target-repo-dir>" >&2
  exit 2
fi

PACK_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
TARGET_DIR="$(CDPATH= cd -- "$1" && pwd)"

python3 - "$PACK_DIR" "$TARGET_DIR" <<'PY'
import hashlib, json, re, shutil, subprocess, sys, tempfile
from pathlib import Path

pack_dir = Path(sys.argv[1]).resolve()
target_dir = Path(sys.argv[2]).resolve()
manifest = json.loads((pack_dir / "patch-manifest.json").read_text(encoding="utf-8"))
patch_bytes = (pack_dir / "patch.diff").read_bytes()
actual_patch_sha = hashlib.sha256(patch_bytes).hexdigest()
if actual_patch_sha != manifest.get("patch_sha256"):
    raise SystemExit(f"ERROR: patch.diff SHA-256 mismatch ({actual_patch_sha} != {manifest.get('patch_sha256')})")

def _safe_rel(s):
    if not s or len(s) > 240 or s.startswith(("/", "\\")) or "\\" in s or ":" in s:
        return False
    return all(seg and seg not in (".", "..") for seg in s.split("/"))

diff_lines = patch_bytes.decode("utf-8", errors="strict").splitlines()
diff_paths = set()
idx, in_hunk = 0, False
while idx < len(diff_lines):
    ln = diff_lines[idx]
    if ln.startswith("@@ "):
        in_hunk = True; idx += 1; continue
    if in_hunk and (ln.startswith((" ", "+", "-", "\\")) or ln == ""):
        if not (ln.startswith("--- ") and idx + 1 < len(diff_lines) and diff_lines[idx + 1].startswith("+++ ")):
            idx += 1; continue
        in_hunk = False
    if ln.startswith(("GIT binary patch", "Binary files ", "rename from ", "rename to ", "copy from ", "copy to ")):
        raise SystemExit(f"ERROR: unsupported patch header: {ln[:64]}")
    if ln.startswith("--- ") and idx + 1 < len(diff_lines) and diff_lines[idx + 1].startswith("+++ "):
        in_hunk = False
        ro = ln[4:].split("\t", 1)[0].strip()
        rn = diff_lines[idx + 1][4:].split("\t", 1)[0].strip()
        if ro.startswith('"') or rn.startswith('"'):
            raise SystemExit("ERROR: quoted diff path rejected")
        for side, pfx in ((ro, "a/"), (rn, "b/")):
            if side != "/dev/null":
                rel = side[2:] if side.startswith(pfx) else side
                if not _safe_rel(rel):
                    raise SystemExit(f"ERROR: unsafe diff path {side}")
                diff_paths.add(rel)
        idx += 2; continue
    idx += 1

file_hashes = manifest.get("file_hashes")
if not isinstance(file_hashes, dict) or not file_hashes or diff_paths != set(file_hashes.keys()):
    raise SystemExit("ERROR: patch.diff target paths do not match non-empty manifest.file_hashes; refusing to apply")

sha_re = re.compile(r"^[0-9a-f]{64}$")
for rel, meta in file_hashes.items():
    if not _safe_rel(rel) or not isinstance(meta, dict):
        raise SystemExit(f"ERROR: invalid manifest entry {rel}")
    exp_base = str(meta.get("base_sha256") or "")
    exp_after = str(meta.get("expected_after_sha256") or "")
    if (not exp_base and not exp_after) or (exp_base and not sha_re.match(exp_base)) or (exp_after and not sha_re.match(exp_after)):
        raise SystemExit(f"ERROR: invalid file_hashes entry for {rel}")
    raw_p = target_dir / rel
    if raw_p.is_symlink():
        raise SystemExit(f"ERROR: target path is a symlink: {rel}")
    p = raw_p.resolve()
    if not p.is_relative_to(target_dir):
        raise SystemExit(f"ERROR: unsafe target path {rel}")
    if exp_base:
        if not p.is_file():
            raise SystemExit(f"ERROR: missing target file {rel}")
        got = hashlib.sha256(p.read_bytes()).hexdigest()
        if got != exp_base:
            raise SystemExit(f"ERROR: base SHA-256 drift on {rel} ({got} != {exp_base}); refusing to apply")
    elif p.exists():
        raise SystemExit(f"ERROR: new file already exists on target: {rel}; refusing to overwrite")

backup_dir = Path(tempfile.mkdtemp(prefix="bandi-patch-backup-"))
backed_up = []
keep_backup_for_recovery = False
try:
    for rel in file_hashes.keys():
        src = (target_dir / rel).resolve()
        if src.is_file():
            dst = backup_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            backed_up.append((rel, True))
        else:
            backed_up.append((rel, False))

    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "--check", str(pack_dir / "patch.diff")], cwd=str(target_dir), check=True, stdout=subprocess.PIPE, text=True)
    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", str(pack_dir / "patch.diff")], cwd=str(target_dir), check=True, stdout=subprocess.PIPE, text=True)

    for rel, meta in file_hashes.items():
        p = (target_dir / rel).resolve()
        exp_after = str(meta.get("expected_after_sha256") or "")
        if exp_after:
            if not p.is_file():
                raise RuntimeError(f"expected file missing post-apply: {rel}")
            got_after = hashlib.sha256(p.read_bytes()).hexdigest()
            if got_after != exp_after:
                raise RuntimeError(f"post-apply SHA-256 mismatch on {rel} ({got_after} != {exp_after})")
        elif p.exists():
            raise RuntimeError(f"deleted file still exists post-apply: {rel}")
    print(f"OK: applied verified patch {actual_patch_sha[:16]} to {len(file_hashes)} file(s).")
except Exception as exc:
    rb_errors = []
    for rel, existed in backed_up:
        try:
            dst = (target_dir / rel).resolve()
            if existed:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_dir / rel, dst)
            elif dst.exists():
                dst.unlink()
        except Exception as rb_exc:
            rb_errors.append(f"{rel}: {rb_exc}")
    if rb_errors:
        keep_backup_for_recovery = True
        raise SystemExit(f"PARTIAL ROLLBACK FAILURE (backup preserved at {backup_dir}): {'; '.join(rb_errors)} | original error: {exc}")
    raise SystemExit(f"ROLLED BACK after error: {exc}")
finally:
    if not keep_backup_for_recovery:
        shutil.rmtree(backup_dir, ignore_errors=True)
PY
"""
    return script.encode("utf-8")


def _render_apply_safe_ps1() -> bytes:
    script = r"""# Bandi FDE Offline Safe Patch Applier (PowerShell UTF-8 · diff-path bound + pre/post hash check + auto-rollback)
# Usage: pwsh -File apply-safe.ps1 -TargetRepo <path>
param(
    [Parameter(Mandatory = $true)]
    [string]$TargetRepo
)
$ErrorActionPreference = "Stop"
$PackDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetDir = (Resolve-Path -LiteralPath $TargetRepo).Path
$Manifest = Get-Content -LiteralPath (Join-Path $PackDir "patch-manifest.json") -Encoding UTF8 -Raw | ConvertFrom-Json
$PatchPath = Join-Path $PackDir "patch.diff"
$ActualPatchSha = (Get-FileHash -LiteralPath $PatchPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($ActualPatchSha -ne $Manifest.patch_sha256) {
    throw "patch.diff SHA-256 mismatch ($ActualPatchSha != $($Manifest.patch_sha256))"
}

function Test-SafeRelPath([string]$p) {
    if ([string]::IsNullOrEmpty($p) -or $p.Length -gt 240 -or $p.StartsWith("/") -or $p.StartsWith("\") -or $p.Contains("\") -or $p.Contains(":")) { return $false }
    foreach ($seg in $p.Split("/")) {
        if ([string]::IsNullOrEmpty($seg) -or $seg -eq "." -or $seg -eq "..") { return $false }
    }
    return $true
}

$DiffLines = Get-Content -LiteralPath $PatchPath -Encoding UTF8
$DiffPaths = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
$inHunk = $false
for ($i = 0; $i -lt $DiffLines.Count; $i++) {
    $ln = $DiffLines[$i]
    if ($ln.StartsWith("@@ ")) { $inHunk = $true; continue }
    if ($inHunk -and ($ln -eq "" -or $ln.StartsWith(" ") -or $ln.StartsWith("+") -or $ln.StartsWith("-") -or $ln.StartsWith("\"))) {
        if (-not ($ln.StartsWith("--- ") -and ($i + 1) -lt $DiffLines.Count -and $DiffLines[$i + 1].StartsWith("+++ "))) { continue }
        $inHunk = $false
    }
    if ($ln.StartsWith("GIT binary patch") -or $ln.StartsWith("Binary files ") -or $ln.StartsWith("rename from ") -or $ln.StartsWith("rename to ") -or $ln.StartsWith("copy from ") -or $ln.StartsWith("copy to ")) {
        throw "Unsupported patch header: $ln"
    }
    if ($ln.StartsWith("--- ") -and ($i + 1) -lt $DiffLines.Count -and $DiffLines[$i + 1].StartsWith("+++ ")) {
        $inHunk = $false
        $ro = ($ln.Substring(4).Split("`t")[0]).Trim()
        $rn = ($DiffLines[$i + 1].Substring(4).Split("`t")[0]).Trim()
        if ($ro.StartsWith('"') -or $rn.StartsWith('"')) { throw "Quoted diff path rejected" }
        if ($ro -ne "/dev/null") {
            $relO = if ($ro.StartsWith("a/")) { $ro.Substring(2) } else { $ro }
            if (-not (Test-SafeRelPath $relO)) { throw "Unsafe diff path: $ro" }
            [void]$DiffPaths.Add($relO)
        }
        if ($rn -ne "/dev/null") {
            $relN = if ($rn.StartsWith("b/")) { $rn.Substring(2) } else { $rn }
            if (-not (Test-SafeRelPath $relN)) { throw "Unsafe diff path: $rn" }
            [void]$DiffPaths.Add($relN)
        }
        $i++
    }
}

$FileProps = @($Manifest.file_hashes.PSObject.Properties)
if ($FileProps.Count -eq 0 -or $DiffPaths.Count -ne $FileProps.Count) {
    throw "patch.diff target paths do not match non-empty manifest.file_hashes; refusing to apply"
}
foreach ($prop in $FileProps) {
    if (-not $DiffPaths.Contains($prop.Name)) {
        throw "Manifest file_hashes path not found in patch.diff: $($prop.Name)"
    }
}

$TargetPrefix = $TargetDir.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
$ShaRe = '^[0-9a-f]{64}$'
foreach ($prop in $FileProps) {
    $rel = $prop.Name
    $meta = $prop.Value
    if (-not (Test-SafeRelPath $rel)) { throw "Unsafe target path: $rel" }
    $expBase = [string]$meta.base_sha256
    $expAfter = [string]$meta.expected_after_sha256
    if (([string]::IsNullOrEmpty($expBase) -and [string]::IsNullOrEmpty($expAfter)) -or ($expBase -and $expBase -notmatch $ShaRe) -or ($expAfter -and $expAfter -notmatch $ShaRe)) {
        throw "Invalid file_hashes entry for $rel"
    }
    $targetFile = [System.IO.Path]::GetFullPath((Join-Path $TargetDir $rel))
    if (-not $targetFile.StartsWith($TargetPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Unsafe target path: $rel"
    }
    if (Test-Path -LiteralPath $targetFile) {
        $itemInfo = Get-Item -LiteralPath $targetFile -Force
        if ($itemInfo.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            throw "Target path is a symlink/reparse point: $rel"
        }
    }
    if ($expBase) {
        if (-not (Test-Path -LiteralPath $targetFile -PathType Leaf)) {
            throw "Missing target file: $rel"
        }
        $got = (Get-FileHash -LiteralPath $targetFile -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($got -ne $expBase) {
            throw "Base SHA-256 drift on $rel ($got != $expBase); refusing to apply"
        }
    } elseif (Test-Path -LiteralPath $targetFile) {
        throw "New file already exists on target: $rel; refusing to overwrite"
    }
}

$BackupDir = Join-Path ([System.IO.Path]::GetTempPath()) ("bandi-patch-bak-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
$BackedUp = @()
$KeepBackupForRecovery = $false
try {
    foreach ($prop in $FileProps) {
        $rel = $prop.Name
        $src = [System.IO.Path]::GetFullPath((Join-Path $TargetDir $rel))
        if (Test-Path -LiteralPath $src -PathType Leaf) {
            $dst = Join-Path $BackupDir $rel
            $dstParent = Split-Path -Parent $dst
            New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
            Copy-Item -LiteralPath $src -Destination $dst -Force
            $BackedUp += @{ rel = $rel; existed = $true }
        } else {
            $BackedUp += @{ rel = $rel; existed = $false }
        }
    }
    Push-Location -LiteralPath $TargetDir
    try {
        & git -c core.autocrlf=false apply --whitespace=nowarn --check $PatchPath
        if ($LASTEXITCODE -ne 0) { throw "git apply --check failed (exit $LASTEXITCODE)" }
        & git -c core.autocrlf=false apply --whitespace=nowarn $PatchPath
        if ($LASTEXITCODE -ne 0) { throw "git apply failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
    foreach ($prop in $FileProps) {
        $rel = $prop.Name
        $meta = $prop.Value
        $targetFile = [System.IO.Path]::GetFullPath((Join-Path $TargetDir $rel))
        $expAfter = [string]$meta.expected_after_sha256
        if ($expAfter) {
            if (-not (Test-Path -LiteralPath $targetFile -PathType Leaf)) {
                throw "Expected file missing post-apply: $rel"
            }
            $gotAfter = (Get-FileHash -LiteralPath $targetFile -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($gotAfter -ne $expAfter) {
                throw "Post-apply SHA-256 mismatch on $rel ($gotAfter != $expAfter)"
            }
        } elseif (Test-Path -LiteralPath $targetFile) {
            throw "Deleted file still exists post-apply: $rel"
        }
    }
    Write-Output "OK: applied verified patch $($ActualPatchSha.Substring(0, 16)) to $($FileProps.Count) file(s)."
} catch {
    $origErr = $_
    $rbErrors = @()
    foreach ($item in $BackedUp) {
        try {
            $dst = [System.IO.Path]::GetFullPath((Join-Path $TargetDir $item.rel))
            if ($item.existed) {
                $dstParent = Split-Path -Parent $dst
                New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
                Copy-Item -LiteralPath (Join-Path $BackupDir $item.rel) -Destination $dst -Force
            } elseif (Test-Path -LiteralPath $dst) {
                Remove-Item -LiteralPath $dst -Force
            }
        } catch {
            $rbErrors += "$($item.rel): $_"
        }
    }
    if ($rbErrors.Count -gt 0) {
        $KeepBackupForRecovery = $true
        throw "PARTIAL ROLLBACK FAILURE (backup preserved at $BackupDir): $($rbErrors -join '; ') | original error: $origErr"
    }
    throw "ROLLED BACK after error: $origErr"
} finally {
    if (-not $KeepBackupForRecovery) {
        Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
"""
    return script.encode("utf-8")


def build_patch_handoff_pack(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
    *,
    out_zip: Path | None = None,
    error_cls: type[Exception] = ValueError,
) -> dict[str, Any]:
    """为已通过独立人工四眼审批与事件账核验的 AC 补丁提案生成防篡改离线可回滚交接 ZIP 包（严守 R3）。"""
    try:
        patch_view = ac_worker.get_ac_run_patch(Path(data_dir), engagement_id, run_id)
        record = ac_worker.get_ac_run(Path(data_dir), engagement_id, run_id)
    except ac_worker.AcWorkerError as exc:
        raise error_cls(exc.code, str(exc)) from None  # type: ignore[call-arg]

    eid = str(record.get("engagement_id") or engagement_id)
    clean_rid = str(record.get("run_id") or run_id)

    if not patch_view.get("passed"):
        raise error_cls(  # type: ignore[call-arg]
            "patch_not_verified",
            "该补丁提案未通过 Tier-0 / Tier-1 沙箱验证，禁止导出离线补丁交接包",
        )

    review = record.get("review")
    if not isinstance(review, Mapping) or str(review.get("decision") or "") != "approved":
        raise error_cls(  # type: ignore[call-arg]
            "sod_approval_required",
            "R3 门禁拦截：必须先通过独立人工四眼审批（review.decision == approved）才允许导出离线补丁交接包",
        )
    if not bool(review.get("cross_family_verified", False)):
        raise error_cls(  # type: ignore[call-arg]
            "sod_violation",
            "跨家族签收门禁拦截：复核记录未标记 cross_family_verified=True，禁止导出离线交接包",
        )
    dispatched_by = str(record.get("dispatched_by") or "").strip()
    patch_author = str(record.get("patch_author_actor") or "").strip()
    reviewed_by = str(review.get("reviewer_actor") or review.get("reviewed_by") or "").strip()
    if (
        not reviewed_by
        or (dispatched_by and change_quota_realism._same_identity(reviewed_by, dispatched_by))
        or (patch_author and change_quota_realism._same_identity(reviewed_by, patch_author))
    ):
        raise error_cls(  # type: ignore[call-arg]
            "sod_violation",
            "双人四眼（SoD）拦截：补丁签收人与派单构建人或 HITL 补丁编写人相同（含别名归一化）或缺失，禁止导出离线交接包",
        )

    # 权威事件账交叉核验（对齐 promote_ac_run_to_evidence，防单改 ac_run JSON 自证通过）
    rev_event_id = str(review.get("event_id") or "").strip()
    if not rev_event_id:
        raise error_cls("integrity_error", "复核记录缺少权威事件账 event_id，拒绝导出补丁交接包")  # type: ignore[call-arg]
    try:
        ev_list = fde_events.load_events(Path(data_dir), eid)
    except (fde_events.EventLogError, OSError, ValueError) as exc:
        raise error_cls("integrity_error", f"事件账校验失败，拒绝导出补丁交接包：{exc}") from None  # type: ignore[call-arg]
    expected_target = f"ac_run:{clean_rid}"
    target_signoffs = [
        ev
        for ev in ev_list
        if ev.get("event_type") == "signoff.recorded"
        and isinstance(ev.get("payload"), Mapping)
        and ev["payload"].get("scope") == "deliverable"
        and ev["payload"].get("target") == expected_target
    ]
    if not target_signoffs:
        raise error_cls("integrity_error", f"事件账中未找到 {expected_target} 的权威复核签认事件，拒绝导出")  # type: ignore[call-arg]
    latest_signoff = target_signoffs[-1]
    if (
        str(latest_signoff.get("event_id") or "") != rev_event_id
        or str(latest_signoff["payload"].get("decision") or "") != "approved"
        or not change_quota_realism._same_identity(
            str(latest_signoff["payload"].get("actor_email") or ""),
            reviewed_by,
        )
    ):
        raise error_cls(  # type: ignore[call-arg]
            "integrity_error",
            "事件账最新复核事件与当前签收记录不一致或已被驳回，拒绝导出补丁交接包",
        )

    diff_text = str(patch_view.get("unified_diff") or "")
    patch_bytes = diff_text.encode("utf-8")
    actual_patch_sha = _sha256_bytes(patch_bytes)
    declared_patch_sha = str(patch_view.get("patch_sha256") or "").strip().lower()
    if not declared_patch_sha or actual_patch_sha != declared_patch_sha:
        raise error_cls("integrity_error", "补丁正文 SHA-256 与元信息不匹配，已阻断导出")  # type: ignore[call-arg]

    diff_ok, diff_paths, diff_err = extract_unified_diff_paths(diff_text)
    if not diff_ok:
        raise error_cls("integrity_error", f"补丁 diff 路径解析校验失败：{diff_err}")  # type: ignore[call-arg]

    changed_files = [str(p) for p in (patch_view.get("changed_files") or []) if str(p).strip()]
    if not changed_files or set(changed_files) != set(diff_paths):
        raise error_cls("integrity_error", "patch.diff 改动路径集合与 changed_files 不一致，已阻断导出")  # type: ignore[call-arg]

    raw_file_hashes = patch_view.get("file_hashes") if isinstance(patch_view.get("file_hashes"), Mapping) else {}
    clean_file_hashes: dict[str, dict[str, str]] = {}
    for rel in sorted(changed_files):
        entry = raw_file_hashes.get(rel)
        if not isinstance(entry, Mapping):
            raise error_cls("missing_file_hashes", f"补丁记录缺少 {rel} 的应用前后 SHA-256 指纹，请重新在沙箱生成补丁后导出")  # type: ignore[call-arg]
        bsha = str(entry.get("base_sha256") or "").strip().lower()
        asha = str(entry.get("expected_after_sha256") or "").strip().lower()
        if (not bsha and not asha) or (bsha and not _SHA256_RE.match(bsha)) or (asha and not _SHA256_RE.match(asha)):
            raise error_cls("missing_file_hashes", f"补丁文件 {rel} 缺少合法 SHA-256 指纹，禁止导出盲应用交接包")  # type: ignore[call-arg]
        clean_file_hashes[rel] = {"base_sha256": bsha, "expected_after_sha256": asha}

    tier0 = dict(patch_view.get("tier0_report") or {})
    tier1 = dict(patch_view.get("tier1_report") or {}) if isinstance(patch_view.get("tier1_report"), Mapping) else None
    if isinstance(tier1, dict) and tier1.get("output_excerpt"):
        tier1["output_excerpt"] = security_primitives.scrub_text_pii_and_secrets(str(tier1["output_excerpt"]))

    proof_doc: dict[str, Any] = {
        "schema_version": "bandi-patch-proof/1.0",
        "engagement_id": eid,
        "run_id": clean_rid,
        "ac_id": str(record.get("ac_id") or ""),
        "patch_sha256": actual_patch_sha,
        "readonly_original_workspace": True,
        "auto_applied": False,
        "allow_test_file_edits": bool(patch_view.get("allow_test_file_edits", False)),
        "changed_files": sorted(changed_files),
        "diff_stats": dict(patch_view.get("diff_stats") or {}),
        "tier0_report": tier0,
        "tier1_report": tier1,
        "attempt_history": list(patch_view.get("attempt_history") or []),
        "repo_map_sha256": str(patch_view.get("repo_map_sha256") or ""),
        "parent_run_id": str(record.get("parent_run_id") or ""),
        "takeover_kind": str(record.get("takeover_kind") or ""),
    }

    ai_rev = record.get("ai_review") if isinstance(record.get("ai_review"), Mapping) else {}
    sod_doc: dict[str, Any] = {
        "schema_version": "bandi-patch-sod-anchor/1.0",
        "engagement_id": eid,
        "run_id": clean_rid,
        "ac_id": str(record.get("ac_id") or ""),
        "patch_sha256": actual_patch_sha,
        "decision": "approved",
        "reviewed_by": reviewed_by,
        "reviewed_at": str(review.get("reviewed_at") or ""),
        "review_mode": str(review.get("review_mode") or ""),
        "review_event_id": rev_event_id,
        "review_sha256": str(review.get("review_sha256") or ""),
        "dispatched_by": dispatched_by,
        "patch_author_actor": str(record.get("patch_author_actor") or ""),
        "builder_agent_id": str(record.get("builder_agent_id") or ""),
        "builder_model_family": str(record.get("builder_model_family") or ""),
        "ai_review_verdict": str(ai_rev.get("verdict") or ""),
        "cross_family_verified": True,
    }

    members: dict[str, bytes] = {
        "patch.diff": patch_bytes,
        "tier0-tier1-proof.json": _canonical_json_bytes(proof_doc),
        "sod-approval-anchor.json": _canonical_json_bytes(sod_doc),
        "apply-safe.sh": _render_apply_safe_sh(),
        "apply-safe.ps1": _render_apply_safe_ps1(),
    }
    manifest_doc: dict[str, Any] = {
        "schema_version": PATCH_HANDOFF_SCHEMA_VERSION,
        "engagement_id": eid,
        "run_id": clean_rid,
        "ac_id": str(record.get("ac_id") or ""),
        "patch_sha256": actual_patch_sha,
        "changed_files": sorted(changed_files),
        "file_hashes": clean_file_hashes,
        "tier0_passed": bool(tier0.get("passed")),
        "tier1_status": str(tier1.get("status") or "not_requested") if isinstance(tier1, dict) else "not_requested",
        "sod_approval_verified": True,
        "files": {
            name: {"sha256": _sha256_bytes(data), "bytes": len(data)}
            for name, data in sorted(members.items())
        },
    }
    members["patch-manifest.json"] = _canonical_json_bytes(manifest_doc)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(members.keys()):
            zi = zipfile.ZipInfo(filename=name, date_time=_FIXED_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, members[name])
    zip_bytes = buf.getvalue()
    zip_sha256 = _sha256_bytes(zip_bytes)

    if out_zip is not None:
        out_p = Path(out_zip)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(zip_bytes)

    return {
        "schema_version": PATCH_HANDOFF_SCHEMA_VERSION,
        "filename": f"bandi-patch-handoff-{eid}-{clean_rid}.zip",
        "zip_sha256": zip_sha256,
        "zip_bytes_len": len(zip_bytes),
        "zip_bytes": zip_bytes,
        "patch_sha256": actual_patch_sha,
        "changed_files": sorted(changed_files),
        "manifest": manifest_doc,
    }


def _fail_py(code: str, error: str) -> dict[str, Any]:
    return {"ok": False, "valid": False, "engine": "python_fallback", "code": code, "error": error}


def verify_patch_handoff_pack(
    zip_path: Path,
    *,
    prefer_rust: bool = True,
) -> dict[str, Any]:
    """离线验真 `bandi-patch-handoff-pack/1.0` ZIP（优先 Rust `bandi-edge v3.1.0`，旧版/缺失安全回退纯 Python）。"""
    zp = Path(zip_path)
    if prefer_rust and hasattr(edge_bridge, "verify_patch_pack_fast"):
        rust_res = edge_bridge.verify_patch_pack_fast(zp)
        if (
            isinstance(rust_res, dict)
            and rust_res.get("engine") == "rust_bandi_edge"
            and str(rust_res.get("code") or "") not in ("unknown_op", "unknown_command", "invalid_args")
        ):
            return rust_res

    if not zp.is_file():
        return _fail_py("not_found", "补丁交接包不存在")

    try:
        with zipfile.ZipFile(zp, "r") as zf:
            names = zf.namelist()
            if len(names) > 32:
                return _fail_py("unsafe_archive", "补丁交接包成员数超过上限")
            if len(names) != len(set(names)):
                return _fail_py("duplicate_entry", "ZIP 包含重复条目")
            total_uncompressed = 0
            entries: dict[str, bytes] = {}
            for info in zf.infolist():
                nm = info.filename
                if nm.startswith(("/", "\\")) or ".." in nm.replace("\\", "/").split("/") or ":" in nm:
                    return _fail_py("zip_slip", f"检测到非法路径条目：{nm}")
                data = zf.read(info)
                total_uncompressed += len(data)
                if total_uncompressed > _MAX_VERIFY_UNCOMPRESSED_BYTES:
                    return _fail_py("zip_bomb", "解压总字节超过 16 MiB 上限")
                entries[nm] = data
    except (OSError, zipfile.BadZipFile) as exc:
        return _fail_py("bad_zip", f"无效 ZIP 归档：{type(exc).__name__}")

    for req in _REQUIRED_PACK_MEMBERS:
        if req not in entries:
            return _fail_py("missing_member", f"缺少必需成员：{req}")

    try:
        manifest = json.loads(entries["patch-manifest.json"].decode("utf-8"))
        proof = json.loads(entries["tier0-tier1-proof.json"].decode("utf-8"))
        sod = json.loads(entries["sod-approval-anchor.json"].decode("utf-8"))
        diff_text = entries["patch.diff"].decode("utf-8")
    except (UnicodeDecodeError, ValueError):
        return _fail_py("invalid_json", "交接包 JSON 或 diff 元数据损坏")

    if not isinstance(manifest, dict) or not isinstance(proof, dict) or not isinstance(sod, dict):
        return _fail_py("invalid_json", "交接包 JSON 顶层结构必须是对象")
    if manifest.get("schema_version") != PATCH_HANDOFF_SCHEMA_VERSION:
        return _fail_py("invalid_schema", "未知的补丁交接包 schema_version")

    files_map = manifest.get("files")
    if not isinstance(files_map, dict) or not files_map:
        return _fail_py("invalid_manifest", "patch-manifest.json 缺少 files 清单")

    expected_members = set(files_map.keys()) | {"patch-manifest.json"}
    if set(entries.keys()) != expected_members:
        return _fail_py("unexpected_member", "ZIP 成员列表与清单不一致")

    for name, meta in files_map.items():
        if not isinstance(meta, dict):
            return _fail_py("invalid_manifest", f"清单项损坏：{name}")
        exp_bytes = meta.get("bytes")
        exp_sha = meta.get("sha256")
        if isinstance(exp_bytes, bool) or not isinstance(exp_bytes, int) or not isinstance(exp_sha, str) or not _SHA256_RE.match(exp_sha):
            return _fail_py("invalid_manifest", f"清单项哈希或字节数格式非法：{name}")
        raw = entries.get(name, b"")
        if _sha256_bytes(raw) != exp_sha or len(raw) != exp_bytes:
            return _fail_py("hash_mismatch", f"成员哈希校验失败：{name}")

    patch_sha = _sha256_bytes(entries["patch.diff"])
    if not entries["patch.diff"].strip() or patch_sha != str(manifest.get("patch_sha256") or ""):
        return _fail_py("patch_hash_mismatch", "patch.diff 哈希与 manifest 不一致")
    if str(proof.get("patch_sha256") or "") != patch_sha or str(sod.get("patch_sha256") or "") != patch_sha:
        return _fail_py("anchor_mismatch", "proof / SoD 锚点 patch_sha256 不一致")

    # 解析 patch.diff 目标文件并与 manifest.changed_files / file_hashes 强绑定（防空清单或偷渡额外 hunk）
    diff_ok, diff_paths, diff_err = extract_unified_diff_paths(diff_text)
    if not diff_ok:
        return _fail_py("diff_path_mismatch", f"patch.diff 路径解析失败：{diff_err}")
    changed_files = manifest.get("changed_files")
    file_hashes = manifest.get("file_hashes")
    if (
        not isinstance(changed_files, list)
        or not changed_files
        or not all(isinstance(p, str) and _is_safe_rel_path(p) for p in changed_files)
    ):
        return _fail_py("diff_path_mismatch", "manifest.changed_files 必须是非空合法相对路径列表")
    if not isinstance(file_hashes, dict) or not file_hashes:
        return _fail_py("diff_path_mismatch", "manifest.file_hashes 不能为空")
    if set(diff_paths) != set(changed_files) or set(diff_paths) != set(file_hashes.keys()):
        return _fail_py("diff_path_mismatch", "patch.diff 改动路径集合与 manifest.changed_files/file_hashes 不一致")
    for rel, fh in file_hashes.items():
        if not isinstance(fh, dict):
            return _fail_py("invalid_manifest", f"file_hashes[{rel}] 必须是对象")
        bsha = str(fh.get("base_sha256") or "")
        asha = str(fh.get("expected_after_sha256") or "")
        if (not bsha and not asha) or (bsha and not _SHA256_RE.match(bsha)) or (asha and not _SHA256_RE.match(asha)):
            return _fail_py("invalid_manifest", f"file_hashes[{rel}] 缺少合法 64 位 SHA-256 指纹")

    tier0_rep = proof.get("tier0_report")
    if not isinstance(tier0_rep, dict) or not bool(tier0_rep.get("passed")):
        return _fail_py("tier0_failed", "Tier-0 校验未通过")
    tier1_rep = proof.get("tier1_report")
    if (
        isinstance(tier1_rep, dict)
        and tier1_rep.get("passed") is False
        and str(tier1_rep.get("status") or "").strip().lower() != "disabled"
    ):
        return _fail_py("tier1_failed", "Tier-1 沙箱测试未通过")
    if str(sod.get("decision") or "") != "approved":
        return _fail_py("sod_not_approved", "缺少 approved 签收锚点")
    rev_by = str(sod.get("reviewed_by") or "").strip()
    disp_by = str(sod.get("dispatched_by") or "").strip()
    patch_author = str(sod.get("patch_author_actor") or "").strip()
    if (
        not rev_by
        or (disp_by and change_quota_realism._same_identity(rev_by, disp_by))
        or (patch_author and change_quota_realism._same_identity(rev_by, patch_author))
    ):
        return _fail_py("sod_violation", "SoD 校验失败：签收人与构建人或补丁作者相同（含别名归一化）或缺失")

    return {
        "ok": True,
        "valid": True,
        "engine": "python_fallback",
        "schema_version": PATCH_HANDOFF_SCHEMA_VERSION,
        "patch_sha256": patch_sha,
        "files_verified": len(files_map),
        "changed_files_count": len(changed_files),
        "sod_approved": True,
        "tier0_passed": True,
        "tier1_status": str(manifest.get("tier1_status") or "not_requested"),
    }


__all__ = [
    "PATCH_HANDOFF_SCHEMA_VERSION",
    "extract_unified_diff_paths",
    "build_patch_handoff_pack",
    "verify_patch_handoff_pack",
]
