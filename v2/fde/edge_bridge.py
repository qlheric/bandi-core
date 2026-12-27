"""班底 FDE Rust 边缘单二进制桥接与透明纯 Python 回退层（v2.5.0）。

设计原则（零 PyO3 / 零 FFI / 零外部依赖）：
- 主引擎：`rust/bandi-edge`（零外部 crate 编译的 `< 1 MB` 原生单二进制，`#![forbid(unsafe_code)]`）；
- 回退引擎：当 `bandi-edge` 二进制未编译或气隙环境仅有 Python 运行时，100% 透明回退到纯 Python 标准库实现，
  输出同构 JSON 契约，并如实标注 `engine="rust_bandi_edge"` 或 `"python_fallback"`；
- 协议边界：仅通过子进程 `stdout` JSON 契约通信（不读取进程错误流判成败），绝不回显原始 PII、密钥或宿主机绝对路径。
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Any

from . import airgap_ops
from . import handover_bundle
from . import security_primitives

BANDI_EDGE_BIN_ENV = "BANDI_EDGE_BIN"
SUPPORT_BUNDLE_HMAC_KEY_ENV = "BANDI_SUPPORT_BUNDLE_HMAC_KEY"
_DEFAULT_SUBPROCESS_TIMEOUT_S = 30.0
_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "target",
        ".pytest_cache",
        "dist",
        "build",
    }
)
_MAX_FINDINGS = 200
_MAX_FILE_SCAN_BYTES = 32 * 1024 * 1024


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def locate_bandi_edge_binary(repo_root: Path | None = None) -> Path | None:
    """定位 `bandi-edge` 原生单二进制（优先环境变量，其次仓库 release/debug、容器 /app/bin 与 PATH）。"""
    env_val = str(os.environ.get(BANDI_EDGE_BIN_ENV, "") or "").strip()
    if env_val:
        candidate = Path(env_val)
        if candidate.is_file():
            return candidate
        return None
    root = Path(repo_root) if repo_root is not None else _repo_root()
    exe_name = "bandi-edge.exe" if os.name == "nt" else "bandi-edge"
    for profile in ("release", "debug"):
        cand = root / "rust" / "bandi-edge" / "target" / profile / exe_name
        if cand.is_file():
            return cand
    container_bin = Path("/app/bin") / exe_name
    if container_bin.is_file():
        return container_bin
    in_path = shutil.which(exe_name)
    if in_path:
        p = Path(in_path)
        if p.is_file():
            return p
    return None


def _run_edge_json(
    args: list[str],
    *,
    binary: Path,
    timeout_s: float = _DEFAULT_SUBPROCESS_TIMEOUT_S,
) -> dict[str, Any] | None:
    """执行 `bandi-edge` 并仅解析 stdout 规范 JSON（超时/非法输出返回 None 触发 fail-safe）。"""
    try:
        completed = subprocess.run(
            [str(binary), *args],
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    raw = (completed.stdout or b"").decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def edge_status(repo_root: Path | None = None) -> dict[str, Any]:
    """返回当前运行时边缘引擎就绪状态（绝不泄露宿主机绝对路径）。"""
    binary = locate_bandi_edge_binary(repo_root=repo_root)
    if binary is None:
        return {
            "available": False,
            "engine": "python_fallback",
            "version": "python-stdlib",
            "binary_present": False,
            "zero_external_crates": False,
            "capabilities": [
                "sha256",
                "scan-pii",
                "scan-csv",
                "scan-log",
                "verify-bundle",
                "verify-backup",
                "wasm-inspect",
                "wasm-exec",
                "doctor",
                "support-bundle",
            ],
        }
    info = _run_edge_json(["version"], binary=binary, timeout_s=5.0)
    if isinstance(info, dict) and info.get("ok") is True:
        return {
            "available": True,
            "engine": "rust_bandi_edge",
            "version": str(info.get("version") or "1.0.0"),
            "binary_present": True,
            "binary_name": binary.name,
            "zero_external_crates": bool(info.get("zero_external_crates", True)),
            "capabilities": [
                "sha256",
                "scan-pii",
                "scan-csv",
                "scan-log",
                "verify-bundle",
                "verify-backup",
                "wasm-inspect",
                "wasm-exec",
                "doctor",
                "support-bundle",
            ],
        }
    return {
        "available": False,
        "engine": "python_fallback",
        "version": "python-stdlib",
        "binary_present": True,
        "zero_external_crates": False,
        "capabilities": ["sha256", "scan-pii", "scan-csv", "verify-bundle"],
    }


def _hash_file_py(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def _collect_files_py(root: Path, max_files: int) -> list[Path]:
    if root.is_file():
        return [root]
    if not root.is_dir():
        raise FileNotFoundError("目标路径不存在")
    out: list[Path] = []
    for cur_dir, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fname in sorted(filenames):
            if len(out) >= max_files:
                return sorted(out)
            cand = Path(cur_dir) / fname
            if cand.is_symlink() or not cand.is_file():
                continue
            out.append(cand)
    return sorted(out)


def sha256_fast(
    target: Path,
    *,
    prefer_rust: bool = True,
    max_files: int = 5000,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """流式计算单文件或目录的确定性 SHA-256（优先 Rust 原生引擎，自动回退纯 Python）。"""
    path = Path(target)
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            res = _run_edge_json(
                ["sha256", str(path), "--max-files", str(int(max_files))],
                binary=binary,
            )
            if isinstance(res, dict) and res.get("ok") is True:
                return res

    if path.is_file():
        digest, size = _hash_file_py(path)
        return {
            "ok": True,
            "engine": "python_fallback",
            "kind": "file",
            "bytes": size,
            "sha256": digest,
        }
    files = _collect_files_py(path, max_files)
    entries: list[dict[str, Any]] = []
    total_bytes = 0
    for f in files:
        rel = f.relative_to(path).as_posix()
        digest, size = _hash_file_py(f)
        total_bytes += size
        entries.append({"bytes": size, "path": rel, "sha256": digest})
    canonical = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "ok": True,
        "engine": "python_fallback",
        "kind": "directory",
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "bundle_sha256": hashlib.sha256(canonical).hexdigest(),
        "files": entries,
    }


def scan_pii_fast(
    target: Path,
    *,
    prefer_rust: bool = True,
    max_files: int = 2000,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """流式 CJK 安全 PII/密钥/宿主机路径扫描（绝不回显原始敏感原文）。"""
    path = Path(target)
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            res = _run_edge_json(
                ["scan-pii", str(path), "--max-files", str(int(max_files))],
                binary=binary,
            )
            if isinstance(res, dict) and res.get("ok") is True:
                return res

    files = _collect_files_py(path, max_files)
    base_dir = path if path.is_dir() else path.parent
    counts: dict[str, int] = {}
    findings: list[dict[str, Any]] = []
    total_findings = 0
    files_scanned = 0
    skipped = 0
    truncated = False

    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_size > _MAX_FILE_SCAN_BYTES:
            skipped += 1
            continue
        try:
            with f.open("rb") as probe:
                head = probe.read(4096)
        except OSError:
            continue
        if b"\x00" in head:
            skipped += 1
            continue
        rel = f.relative_to(base_dir).as_posix()
        files_scanned += 1
        try:
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                for line_no, line in enumerate(fh, start=1):
                    for kind in security_primitives.scan_string_for_pii_or_secret(line):
                        total_findings += 1
                        counts[kind] = counts.get(kind, 0) + 1
                        if len(findings) < _MAX_FINDINGS:
                            findings.append({"kind": kind, "line": line_no, "rel_path": rel})
                        else:
                            truncated = True
        except OSError:
            continue

    return {
        "ok": True,
        "engine": "python_fallback",
        "files_scanned": files_scanned,
        "skipped_binary_or_large": skipped,
        "total_findings": total_findings,
        "counts_by_kind": dict(sorted(counts.items())),
        "findings": findings,
        "truncated": truncated,
    }


def scan_csv_fast(
    csv_path: Path,
    *,
    prefer_rust: bool = True,
    max_rows: int = 50_000,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """流式 CSV 预检（列统计/空值/首列去重/PII 计数 + 诚实 `sampled_only` 标记）。"""
    path = Path(csv_path)
    limit = max(1, min(int(max_rows), 500_000))
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            res = _run_edge_json(
                ["scan-csv", str(path), "--max-rows", str(limit)],
                binary=binary,
            )
            if isinstance(res, dict) and res.get("ok") is True:
                return res

    if not path.is_file():
        raise FileNotFoundError("CSV 文件不存在")
    digest, file_bytes = _hash_file_py(path)
    pii_counts: dict[str, int] = {}
    rows_scanned = 0
    malformed_rows = 0
    duplicate_first_col = 0
    sampled_only = False
    seen_keys: set[str] = set()

    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            raw_headers = next(reader)
        except StopIteration as exc:
            raise ValueError("CSV 文件为空") from exc
        headers = [h.strip() for h in raw_headers]
        col_count = len(headers)
        if col_count == 0:
            raise ValueError("CSV 缺少表头列")
        null_counts = [0] * col_count
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            if rows_scanned >= limit:
                sampled_only = True
                break
            rows_scanned += 1
            joined = ",".join(row)
            for kind in security_primitives.scan_string_for_pii_or_secret(joined):
                pii_counts[kind] = pii_counts.get(kind, 0) + 1
            if len(row) != col_count:
                malformed_rows += 1
            for idx in range(col_count):
                val = row[idx].strip() if idx < len(row) else ""
                if not val or val.lower() in {"null", "na", "n/a"}:
                    null_counts[idx] += 1
            first_val = row[0].strip() if row else ""
            if first_val and len(seen_keys) < 100_000:
                if first_val in seen_keys:
                    duplicate_first_col += 1
                else:
                    seen_keys.add(first_val)

    null_map = {
        (headers[idx] or f"col_{idx}"): null_counts[idx] for idx in range(col_count)
    }
    return {
        "ok": True,
        "engine": "python_fallback",
        "bytes": file_bytes,
        "sha256": digest,
        "column_count": col_count,
        "columns": headers,
        "rows_scanned": rows_scanned,
        "max_rows": limit,
        "sampled_only": sampled_only,
        "malformed_rows": malformed_rows,
        "duplicate_first_col_count": duplicate_first_col,
        "null_counts": null_map,
        "pii_counts_by_kind": dict(sorted(pii_counts.items())),
    }


def verify_bundle_fast(
    zip_path: Path,
    *,
    prefer_rust: bool = True,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """独立离线验真交接包或 ALCOA+ 合规证据包（优先 Rust 单二进制，缺失时自动回退 Python 验真）。"""
    path = Path(zip_path)
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            res = _run_edge_json(["verify-bundle", str(path)], binary=binary)
            if isinstance(res, dict) and "valid" in res:
                return res

    # Python fallback: detect schema_version from bundle-manifest.json and route cleanly
    try:
        schema_version = ""
        if path.is_file():
            with zipfile.ZipFile(path, mode="r") as zf:
                if handover_bundle.MANIFEST_FILENAME in zf.namelist():
                    m_doc = json.loads(
                        zf.read(handover_bundle.MANIFEST_FILENAME).decode("utf-8")
                    )
                    if isinstance(m_doc, dict):
                        schema_version = str(m_doc.get("schema_version") or "")
        if schema_version == handover_bundle.COMPLIANCE_PACK_SCHEMA_VERSION:
            verified = handover_bundle.verify_compliance_pack(path)
        else:
            verified = handover_bundle.verify_handover_bundle(path)
        return {"ok": True, "engine": "python_fallback", **verified}
    except (handover_bundle.BundleError, zipfile.BadZipFile, zlib.error, OSError, ValueError) as exc:
        code = getattr(exc, "code", "corrupt")
        return {
            "ok": False,
            "valid": False,
            "engine": "python_fallback",
            "code": str(code),
            "error": str(exc),
        }


def _with_doctor_summary(report: dict[str, Any]) -> dict[str, Any]:
    passed = int(report.get("passed") or 0)
    warned = int(report.get("warned") or 0)
    failed = int(report.get("failed") or 0)
    checks = report.get("checks") or []
    return {
        **report,
        "summary": {
            "passed": passed,
            "warned": warned,
            "failed": failed,
            "total": len(checks) if isinstance(checks, list) else (passed + warned + failed),
        },
    }


def run_edge_doctor(
    *,
    data_dir: Path | None = None,
    ports: list[int] | tuple[int, ...] = (),
    airgap: bool = False,
    prefer_rust: bool = True,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """执行宿主机/气隙前置体检（优先零外部 crate Rust `bandi-edge doctor`，缺失时透明回退纯 Python）。"""
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            args = ["doctor", "--format", "json"]
            if data_dir is not None:
                args.extend(["--data-dir", str(Path(data_dir))])
            if ports:
                args.extend(["--ports", ",".join(str(int(p)) for p in ports if int(p) > 0)])
            if airgap:
                args.append("--airgap")
            res = _run_edge_json(args, binary=binary, timeout_s=10.0)
            if isinstance(res, dict) and "checks" in res:
                return _with_doctor_summary(res)

    # Pure Python transparent fallback (strictly zero external deps, zero secret echo)
    checks: list[dict[str, str]] = [
        {
            "name": "binary_self_check",
            "status": "warn",
            "detail": "未检测到原生 Rust bandi-edge，使用纯 Python 标准库回退模式",
            "remediation": "在生产容器或离线发布包中编译 rust/bandi-edge 获取原生单二进制",
        }
    ]
    proxy_vars = [
        k for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
        if str(os.environ.get(k, "") or "").strip()
    ]
    if not proxy_vars:
        checks.append({
            "name": "airgap_proxy_egress",
            "status": "pass",
            "detail": "未检测到 HTTP(S)_PROXY / ALL_PROXY 隐式代理环境变量",
            "remediation": "",
        })
    else:
        checks.append({
            "name": "airgap_proxy_egress",
            "status": "fail" if airgap else "warn",
            "detail": f"检测到代理环境变量（仅列变量名）：{', '.join(proxy_vars)}",
            "remediation": "气隙内网启动前请清空代理环境变量",
        })
    if data_dir is not None:
        dd = Path(data_dir)
        if not dd.is_dir():
            checks.append({
                "name": "data_dir_rw",
                "status": "fail",
                "detail": "目标数据目录不存在",
                "remediation": "创建并授权目标数据目录",
            })
        else:
            checks.append({
                "name": "data_dir_rw",
                "status": "pass",
                "detail": "目标数据目录存在",
                "remediation": "",
            })
    backend = str(os.environ.get("BANDI_STORAGE_BACKEND", "file") or "file").strip().lower()
    if backend == "postgres" and not str(os.environ.get("BANDI_POSTGRES_DSN", "") or "").strip():
        checks.append({
            "name": "storage_env_hygiene",
            "status": "fail",
            "detail": "BANDI_STORAGE_BACKEND=postgres 但未设置 BANDI_POSTGRES_DSN",
            "remediation": "注入 BANDI_POSTGRES_DSN 或切回 file",
        })
    else:
        checks.append({
            "name": "storage_env_hygiene",
            "status": "pass",
            "detail": f"存储后端配置为 {backend or 'file'}",
            "remediation": "",
        })
    passed = sum(1 for c in checks if c["status"] == "pass")
    warned = sum(1 for c in checks if c["status"] == "warn")
    failed = sum(1 for c in checks if c["status"] == "fail")
    return _with_doctor_summary({
        "ok": failed == 0,
        "schema_version": "bandi-edge-doctor/1.0",
        "engine": "python_fallback",
        "version": "python-stdlib",
        "zero_external_crates": False,
        "airgap_mode": bool(airgap),
        "passed": passed,
        "warned": warned,
        "failed": failed,
        "checks": checks,
    })


def build_edge_support_bundle(
    data_dir: Path,
    out_zip: Path,
    *,
    ports: list[int] | tuple[int, ...] = (),
    airgap: bool = False,
    hmac_key_env: str = "",
    prefer_rust: bool = True,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """生成脱敏现场排障支持包 ZIP（优先原生 Rust `bandi-edge support-bundle`，支持可选 RFC 2104 HMAC-SHA256 签名）。"""
    dd = Path(data_dir)
    out_p = Path(out_zip)
    clean_hmac_env = str(hmac_key_env or "").strip()
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            args = ["support-bundle", "--data-dir", str(dd), "--out", str(out_p)]
            if ports:
                args.extend(["--ports", ",".join(str(int(p)) for p in ports if int(p) > 0)])
            if airgap:
                args.append("--airgap")
            if clean_hmac_env:
                args.extend(["--hmac-key-env", clean_hmac_env])
            res = _run_edge_json(args, binary=binary, timeout_s=20.0)
            if isinstance(res, dict) and res.get("ok") is True:
                return res

    # Pure Python fallback: 100% parity with Rust support_bundle.rs (doctor-report.json + redacted logs + support-manifest.json)
    report = run_edge_doctor(data_dir=dd, ports=ports, airgap=airgap, prefer_rust=False, repo_root=repo_root)
    doc_bytes = json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    members: dict[str, bytes] = {"doctor-report.json": doc_bytes}
    skip_dirs = {
        ".git", "node_modules", ".venv", "__pycache__", "raw",
        "uploads", "sessions", "invites", "otp", ".sessions", ".locks",
        "engagements", "portal", "external-receipts", "eval-runs", "eval_runs",
        "context-ledger", "ac-runs", "snapshots", "approvals", "change-requests",
    }
    forbidden_names = {
        ".env", "token", "id_rsa", "id_ed25519",
        "events.jsonl", "audit.jsonl", "deletion-ledger.jsonl", "index.jsonl",
    }
    forbidden_exts = (".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db", ".zip")
    sensitive_kws = ("password", "secret", "token=", "authorization:", "postgresql://", "postgres://", "-----end")
    logs_collected = 0
    redacted_lines = 0
    if dd.is_dir():
        collected: list[tuple[str, Path]] = []
        for root_str, dirnames, filenames in os.walk(dd):
            dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs and not (Path(root_str) / d).is_symlink())
            for fname in sorted(filenames):
                if len(collected) >= 24:
                    break
                low = fname.lower()
                if low in forbidden_names or low.endswith(forbidden_exts):
                    continue
                if not (low.endswith(".log") or low.endswith(".jsonl")):
                    continue
                fp = Path(root_str) / fname
                if fp.is_symlink() or not fp.is_file():
                    continue
                rel = fp.relative_to(dd).as_posix()
                collected.append((f"logs/{rel}", fp))
            if len(collected) >= 24:
                break
        def _looks_like_pem_base64_body(line_str: str) -> bool:
            s = line_str.strip()
            if len(s) < 48 or len(s) > 256:
                return False
            if any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=" for ch in s):
                return False
            has_upper = any("A" <= ch <= "Z" for ch in s)
            has_lower = any("a" <= ch <= "z" for ch in s)
            has_digit_or_sym = any(ch.isdigit() or ch in "+/=" for ch in s)
            return has_upper and has_lower and has_digit_or_sym

        for arc_name, fp in collected:
            try:
                with fp.open("rb") as fh:
                    fh.seek(0, os.SEEK_END)
                    file_size = fh.tell()
                    if file_size > 32 * 1024:
                        fh.seek(file_size - 32 * 1024, os.SEEK_SET)
                        tail = fh.read(32 * 1024)
                        nl_idx = tail.find(b"\n")
                        raw_bytes = tail[nl_idx + 1 :] if nl_idx >= 0 else b""
                    else:
                        fh.seek(0, os.SEEK_SET)
                        raw_bytes = fh.read(32 * 1024)
            except OSError:
                continue
            text = raw_bytes.decode("utf-8", errors="replace")
            out_lines: list[str] = []
            in_pem_block = False
            for ln in text.splitlines():
                low_ln = ln.lower()
                if "-----begin" in low_ln:
                    in_pem_block = True
                    out_lines.append("[REDACTED_SENSITIVE_LINE]")
                    redacted_lines += 1
                    if "-----end" in low_ln:
                        in_pem_block = False
                    continue
                if in_pem_block:
                    out_lines.append("[REDACTED_SENSITIVE_LINE]")
                    redacted_lines += 1
                    if "-----end" in low_ln:
                        in_pem_block = False
                    continue
                if "-----end" in low_ln:
                    # 孤立 -----END：说明 -----BEGIN 落在 32 KiB 截断窗之前，回溯清洗此前全部行
                    for idx_prev in range(len(out_lines)):
                        if out_lines[idx_prev] != "[REDACTED_SENSITIVE_LINE]":
                            out_lines[idx_prev] = "[REDACTED_SENSITIVE_LINE]"
                            redacted_lines += 1
                    out_lines.append("[REDACTED_SENSITIVE_LINE]")
                    redacted_lines += 1
                    continue
                if (
                    any(kw in low_ln for kw in sensitive_kws)
                    or _looks_like_pem_base64_body(ln)
                    or security_primitives.scan_string_for_pii_or_secret(ln)
                ):
                    out_lines.append("[REDACTED_SENSITIVE_LINE]")
                    redacted_lines += 1
                else:
                    out_lines.append(ln)
            members[arc_name] = "\n".join(out_lines).encode("utf-8")
            logs_collected += 1

    files_meta = {
        name: {"bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
        for name, blob in sorted(members.items())
    }
    bundle_sha = hashlib.sha256(
        json.dumps(files_meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    hmac_raw = str(os.environ.get(clean_hmac_env, "") or "") if clean_hmac_env else ""
    hmac_sig = (
        hmac.new(hmac_raw.encode("utf-8"), bundle_sha.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac_raw
        else ""
    )
    manifest: dict[str, Any] = {
        "schema_version": "bandi-support-bundle/1.0",
        "engine": "python_fallback",
        "doctor_ok": bool(report.get("ok")),
        "redacted_lines": redacted_lines,
        "file_count": len(members),
        "bundle_sha256": bundle_sha,
        "signed": bool(hmac_sig),
        "files": files_meta,
    }
    if hmac_sig:
        manifest["hmac_alg"] = "HMAC-SHA256"
        manifest["bundle_hmac_sha256"] = hmac_sig
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_p, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, blob in sorted(members.items()):
            zf.writestr(name, blob)
        zf.writestr("support-manifest.json", json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    summary: dict[str, Any] = {
        "ok": True,
        "schema_version": "bandi-support-bundle/1.0",
        "engine": "python_fallback",
        "doctor_ok": bool(report.get("ok")),
        "file_count": len(members) + 1,
        "logs_collected": logs_collected,
        "redacted_lines": redacted_lines,
        "bundle_sha256": bundle_sha,
        "signed": bool(hmac_sig),
        "zip_bytes": out_p.stat().st_size,
    }
    if hmac_sig:
        summary["hmac_alg"] = "HMAC-SHA256"
        summary["bundle_hmac_sha256"] = hmac_sig
    return summary


def verify_backup_archive(
    backup_zip: Path,
    *,
    prefer_rust: bool = True,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """离线验真 File-First v1 或 HA 逻辑快照 v2 备份 ZIP（优先 Rust `bandi-edge verify-backup`）。"""
    zp = Path(backup_zip)
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            res = _run_edge_json(["verify-backup", str(zp)], binary=binary, timeout_s=30.0)
            if isinstance(res, dict) and "ok" in res:
                return res

    sandbox = Path(tempfile.mkdtemp(prefix="bandi-bk-verify-"))
    try:
        drill = airgap_ops.verify_and_restore_drill(zp, sandbox / "restored")
        ok = bool(drill.get("drill_passed"))
        table_counts = drill.get("table_counts") or {}
        return {
            "ok": ok,
            "valid": ok,
            "engine": "python_fallback",
            "format_version": int(drill.get("format_version") or 1),
            "schema_version": str(drill.get("schema_version") or "bandi_fde_file_backup/1.0"),
            "storage_backend": str(drill.get("storage_backend") or "file"),
            "file_count": int(drill.get("file_count") or 0),
            "bundle_sha256": str(drill.get("bundle_sha256") or ""),
            "kv_rows_verified": int(table_counts.get("bandi_kv_documents") or 0),
            "events_verified": int(table_counts.get("bandi_event_chain") or 0),
            "engagements_verified": len(drill.get("restored_engagements") or []),
            "corrupt_items": list(drill.get("corrupt_items") or []),
        }
    except (airgap_ops.AirgapOpsError, zipfile.BadZipFile, NotImplementedError, zlib.error, OSError, ValueError) as exc:
        return {
            "ok": False,
            "valid": False,
            "engine": "python_fallback",
            "code": str(getattr(exc, "code", "corrupt")),
            "error": str(exc),
        }
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def scan_log_stream(
    log_path: Path,
    *,
    max_lines: int = 50000,
    prefer_rust: bool = True,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """恒定内存流式扫描日志文件 PII/密钥/PEM/路径（绝不回显原文；优先 Rust `scan-log`）。"""
    lp = Path(log_path)
    cap = max(1, min(500_000, int(max_lines)))
    if prefer_rust:
        binary = locate_bandi_edge_binary(repo_root=repo_root)
        if binary is not None:
            res = _run_edge_json(["scan-log", str(lp), "--max-lines", str(cap)], binary=binary, timeout_s=30.0)
            if isinstance(res, dict) and res.get("ok") is True:
                return res

    if not lp.is_file():
        return {"ok": False, "engine": "python_fallback", "code": "not_found", "error": "目标日志文件不存在"}
    lines_scanned = 0
    sensitive_lines = 0
    truncated = False
    in_pem = False
    counts: dict[str, int] = {}
    sample_lines: list[int] = []
    kws = ("password=", "secret=", "token=", "authorization:", "postgresql://", "postgres://")
    max_line_bytes = 64 * 1024
    kind_map = {
        "email": "email",
        "cn_phone": "cn_mobile",
        "cn_id": "cn_id",
        "secret_token": "secret_or_dsn",
        "abs_path": "abs_path",
    }
    with lp.open("rb") as fh:
        while True:
            raw_ln = fh.readline(max_line_bytes + 1)
            if not raw_ln:
                break
            if len(raw_ln) > max_line_bytes and not raw_ln.endswith(b"\n"):
                # 丢弃超长单行剩余字节直至换行，保证恒定低内存
                while True:
                    discard = fh.readline(max_line_bytes)
                    if not discard or discard.endswith(b"\n"):
                        break
                raw_ln = raw_ln[:max_line_bytes]
            if lines_scanned >= cap:
                truncated = True
                break
            lines_scanned += 1
            ln = raw_ln.decode("utf-8", errors="replace").rstrip("\r\n")
            low = ln.lower()
            hit = False
            if "-----begin" in low:
                in_pem = True
                counts["pem_block"] = counts.get("pem_block", 0) + 1
                hit = True
                if "-----end" in low:
                    in_pem = False
            elif in_pem:
                counts["pem_block"] = counts.get("pem_block", 0) + 1
                hit = True
                if "-----end" in low:
                    in_pem = False
            line_kinds: set[str] = set()
            for raw_kind in security_primitives.scan_string_for_pii_or_secret(ln):
                mapped = kind_map.get(raw_kind, raw_kind)
                line_kinds.add(mapped)
            if any(kw in low for kw in kws):
                line_kinds.add("secret_or_dsn")
            for k in line_kinds:
                counts[k] = counts.get(k, 0) + 1
                hit = True
            if hit:
                sensitive_lines += 1
                if len(sample_lines) < 50:
                    sample_lines.append(lines_scanned)
    return {
        "ok": True,
        "engine": "python_fallback",
        "clean": sensitive_lines == 0,
        "lines_scanned": lines_scanned,
        "sensitive_lines": sensitive_lines,
        "truncated": truncated,
        "counts": dict(sorted(counts.items())),
        "sample_line_numbers": sample_lines,
    }


verify_compliance_bundle = verify_bundle_fast


__all__ = [
    "BANDI_EDGE_BIN_ENV",
    "SUPPORT_BUNDLE_HMAC_KEY_ENV",
    "build_edge_support_bundle",
    "edge_status",
    "locate_bandi_edge_binary",
    "run_edge_doctor",
    "scan_csv_fast",
    "scan_log_stream",
    "scan_pii_fast",
    "sha256_fast",
    "verify_backup_archive",
    "verify_bundle_fast",
    "verify_compliance_bundle",
]
