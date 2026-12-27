"""离线气隙安装包（D-045）与全量数据备份 / 沙箱恢复演练内核（D-047）。

安全边界：
1. **离线气隙安装包（Air-Gapped Bundle）**：
   - `build_airgap_bundle(repo_root, out_zip)` 仅收录部署配置（`deploy/`，严格排除 `.env` 与密钥）、
     前端已构建产物（`fde-ui/dist`、`fde-portal/dist`）、OpenSpec 活规格（`openspec/specs/`）、
     契约指纹（`vendor/FREEZE.sha256`）与核心运维文档（`docs/self-hosted-deploy.md`、`docs/runbook.md`）；
   - 严禁夹带 `.env`、`*.key`、`*.pem`、`var/` 客户数据或 `node_modules`；
   - 生成 `airgap-manifest.json`（逐文件 SHA-256 + 整包 `bundle_sha256`）；
   - `verify_airgap_bundle(bundle_zip)` 防 Zip Slip / Zip Bomb、校验逐文件 SHA-256、整包哈希与禁带文件黑名单。
2. **全量数据备份与独立沙箱恢复演练（D-047）**：
   - `create_data_backup(data_dir, out_zip)` 在跨进程文件锁保护下打包 `<data_dir>/fde/` 与 `<data_dir>/portal/`
     （排除 `.lock`、`.tmp` 与本地控制台主 `token`），生成 `backup-manifest.json`；
   - `verify_and_restore_drill(backup_zip, sandbox_dir)` 拒绝覆盖非空目录或源目录，先全量校验 ZIP 安全与逐文件 SHA-256，
     解压到沙箱目录后逐个 Engagement 验证 `events.jsonl` 哈希链、`solution-manifest.json` 与 Portal 发布快照完整性，
     返回结构化恢复演练回执（`drill_passed: True/False`、`restored_engagements`、`corrupt_items`）。
"""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from v2.portal import snapshots as portal_snapshots
from v2.portal import store as portal_store

from . import events as fde_events
from . import solution_manifest as fde_manifest
from .fs_lock import process_file_lock

AIRGAP_MANIFEST = "airgap-manifest.json"
BACKUP_MANIFEST = "backup-manifest.json"
HA_LOGICAL_BACKUP_FORMAT_VERSION = 2
HA_LOGICAL_BACKUP_SCHEMA = "bandi_ha_logical_backup/2.0"
MAX_ARCHIVE_ENTRIES = 5000
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_JSONL_LINE_BYTES = 2 * 1024 * 1024

_FORBIDDEN_BASENAMES = frozenset({".env", "token", "id_rsa", "id_ed25519"})
_FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".tmp", ".lock")
_HA_LOCAL_SKIP_SUFFIXES = (".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm", ".db", ".db-wal", ".db-shm")

_AIRGAP_DIRS: tuple[str, ...] = (
    "deploy",
    "openspec/specs",
    "fde-ui/dist",
    "fde-portal/dist",
)
_AIRGAP_FILES: tuple[str, ...] = (
    "vendor/FREEZE.sha256",
    "docs/self-hosted-deploy.md",
    "docs/runbook.md",
)


class AirgapOpsError(ValueError):
    """气隙打包、验真或备份恢复演练错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _is_forbidden_path(rel_posix: str) -> bool:
    parts = [p for p in rel_posix.split("/") if p]
    if not parts:
        return True
    name = parts[-1].lower()
    if name in _FORBIDDEN_BASENAMES:
        return True
    if any(name.endswith(suf) for suf in _FORBIDDEN_SUFFIXES):
        return True
    if "node_modules" in parts or ".git" in parts or "var" in parts[:1]:
        return True
    return False


def _validate_zip_member_name(name: str) -> str:
    norm = str(name or "").replace("\\", "/")
    if not norm or norm.startswith("/") or ".." in norm.split("/") or ":" in norm:
        raise AirgapOpsError("unsafe_archive", f"检测到非法归档路径：{name}")
    return norm


def _compute_bundle_sha(files_meta: dict[str, dict[str, Any]]) -> str:
    canonical = json.dumps(files_meta, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(canonical)


def _write_verified_zip(out_zip: Path, members: dict[str, bytes], manifest_name: str, manifest_extra: dict[str, Any]) -> dict[str, Any]:
    files_meta: dict[str, dict[str, Any]] = {}
    for rel in sorted(members.keys()):
        raw = members[rel]
        files_meta[rel] = {"sha256": _sha256_bytes(raw), "bytes": len(raw)}
    bundle_sha = _compute_bundle_sha(files_meta)
    manifest = {
        **manifest_extra,
        "generated_at": _now_iso(),
        "file_count": len(files_meta),
        "bundle_sha256": bundle_sha,
        "files": files_meta,
    }
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_zip.with_name(f"{out_zip.name}.{os.getpid()}.tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(manifest_name, json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True))
            for rel in sorted(members.keys()):
                zf.writestr(rel, members[rel])
        os.replace(tmp_path, out_zip)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return {
        "path": str(out_zip),
        "file_count": len(files_meta),
        "bundle_sha256": bundle_sha,
        "bytes": out_zip.stat().st_size,
    }


def _read_zip_member_bounded(zf: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int) -> bytes:
    """按实际解压字节数有界读取 ZIP 成员，不信任可伪造的中央目录 file_size（防 Zip Bomb）。"""
    chunks: list[bytes] = []
    total = 0
    try:
        with zf.open(info, "r") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise AirgapOpsError("unsafe_archive", "归档解压体积超出安全上限（防 Zip Bomb）")
                chunks.append(chunk)
    except AirgapOpsError:
        raise
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as exc:
        raise AirgapOpsError("corrupt", f"ZIP 成员读取失败：{exc}") from exc
    return b"".join(chunks)


def _iter_bounded_lines(fh: Any, max_line_bytes: int = MAX_JSONL_LINE_BYTES) -> Any:
    """逐行有界读取字节流，拦截无换行的超大畸形行造成 OOM。"""
    while True:
        raw = fh.readline(max_line_bytes + 1)
        if not raw:
            break
        if len(raw) > max_line_bytes and not raw.endswith(b"\n"):
            raise AirgapOpsError("unsafe_archive", "JSONL 单行长度超出安全上限")
        yield raw


def _inspect_and_verify_zip(zip_path: Path, manifest_name: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    if not zip_path.is_file():
        raise AirgapOpsError("not_found", f"归档文件不存在：{zip_path}")
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise AirgapOpsError("corrupt", "ZIP 文件损坏") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise AirgapOpsError("unsafe_archive", "归档条目数超出安全上限")
        remaining = MAX_ARCHIVE_BYTES
        seen: dict[str, bytes] = {}
        for info in infos:
            rel = _validate_zip_member_name(info.filename)
            if info.is_dir():
                continue
            if rel in seen:
                raise AirgapOpsError("unsafe_archive", f"存在重复归档条目：{rel}")
            if int(info.file_size) > remaining:
                raise AirgapOpsError("unsafe_archive", "归档解压体积超出安全上限（防 Zip Bomb）")
            member_cap = min(remaining, MAX_MANIFEST_BYTES) if rel == manifest_name else remaining
            raw = _read_zip_member_bounded(zf, info, member_cap)
            remaining -= len(raw)
            seen[rel] = raw

    if manifest_name not in seen:
        raise AirgapOpsError("corrupt", f"缺少清单文件：{manifest_name}")
    try:
        manifest = json.loads(seen[manifest_name].decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise AirgapOpsError("corrupt", f"{manifest_name} JSON 损坏") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise AirgapOpsError("corrupt", f"{manifest_name} 结构非法")

    declared = manifest["files"]
    actual_members = {k: v for k, v in seen.items() if k != manifest_name}
    if set(actual_members.keys()) != set(declared.keys()):
        raise AirgapOpsError("integrity_error", "归档成员集合与清单不一致（可能存在夹带或缺失文件）")

    for rel, raw in actual_members.items():
        meta = declared.get(rel)
        if not isinstance(meta, dict) or _sha256_bytes(raw) != meta.get("sha256") or len(raw) != meta.get("bytes"):
            raise AirgapOpsError("integrity_error", f"成员哈希校验失败：{rel}")

    if _compute_bundle_sha(declared) != manifest.get("bundle_sha256"):
        raise AirgapOpsError("integrity_error", "整包 bundle_sha256 校验失败")
    return manifest, actual_members


# ================================================================ 1. Air-Gapped Bundle (D-045)


def build_airgap_bundle(
    repo_root: Path,
    out_zip: Path,
    *,
    release_version: str = "0.5.0",
) -> dict[str, Any]:
    """构建可离线验真的企业私有化气隙安装包（绝不夹带 .env/密钥/var 客户数据）。"""
    root = Path(repo_root).resolve()
    members: dict[str, bytes] = {}

    for rel_dir in _AIRGAP_DIRS:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for file_path in sorted(base.rglob("*")):
            if not file_path.is_file():
                continue
            rel_posix = file_path.relative_to(root).as_posix()
            if _is_forbidden_path(rel_posix):
                continue
            members[rel_posix] = file_path.read_bytes()

    for rel_file in _AIRGAP_FILES:
        file_path = root / rel_file
        if file_path.is_file() and not _is_forbidden_path(rel_file):
            members[rel_file] = file_path.read_bytes()

    if not members:
        raise AirgapOpsError("empty_bundle", "未找到可打包的部署/规格产物")

    meta = _write_verified_zip(
        Path(out_zip),
        members,
        AIRGAP_MANIFEST,
        {
            "format_version": 1,
            "kind": "bandi_fde_airgap_bundle",
            "release_version": str(release_version or "0.5.0"),
        },
    )
    return {**meta, "release_version": str(release_version or "0.5.0")}


def verify_airgap_bundle(bundle_zip: Path) -> dict[str, Any]:
    """独立离线验真气隙安装包：校验路径安全、禁带敏感文件、逐文件与整包 SHA-256。"""
    manifest, members = _inspect_and_verify_zip(Path(bundle_zip), AIRGAP_MANIFEST)
    if manifest.get("kind") != "bandi_fde_airgap_bundle":
        raise AirgapOpsError("corrupt", "清单类型非 bandi_fde_airgap_bundle")
    for rel in members:
        if _is_forbidden_path(rel):
            raise AirgapOpsError("forbidden_content", f"离线包中检测到禁止携带的敏感路径：{rel}")
    return {
        "verified": True,
        "release_version": str(manifest.get("release_version") or ""),
        "file_count": len(members),
        "bundle_sha256": str(manifest.get("bundle_sha256") or ""),
    }


# ================================================================ 2. Backup & Restore Drill (D-047)


def _create_ha_logical_backup(root: Path, out_zip: Path, ha_repo: Any) -> dict[str, Any]:
    """v3.4.0：HA 模式（PostgreSQL / SQLite-HA）分页流式逻辑快照备份（恒定低内存，防 1Gi Pod OOM）。"""
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_zip.with_name(f"{out_zip.name}.{os.getpid()}.tmp")
    files_meta: dict[str, dict[str, Any]] = {}
    table_counts: dict[str, int] = {}
    excluded_ns: list[str] = []

    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # ZipFile 同一时刻仅允许打开 1 个写句柄；export_logical_snapshot_stream 按表严格顺序分页，
            # 因此单活跃句柄顺序切换即可保持恒定低内存，绝不整库进 RAM。
            active: dict[str, Any] = {"tbl": "", "fh": None, "hasher": None, "bytes": 0}
            written_tables: set[str] = set()
            total_written_bytes = 0

            def _close_active() -> None:
                if active["fh"] is not None:
                    active["fh"].close()
                    rel = f"ha_logical/{active['tbl']}.jsonl"
                    files_meta[rel] = {
                        "sha256": active["hasher"].hexdigest(),
                        "bytes": active["bytes"],
                    }
                    written_tables.add(active["tbl"])
                    active["tbl"] = ""
                    active["fh"] = None
                    active["hasher"] = None
                    active["bytes"] = 0

            def _on_page(tbl: str, page_rows: list[dict[str, Any]]) -> None:
                nonlocal total_written_bytes
                if active["tbl"] != tbl:
                    _close_active()
                    active["tbl"] = tbl
                    active["fh"] = zf.open(f"ha_logical/{tbl}.jsonl", "w")
                    active["hasher"] = hashlib.sha256()
                    active["bytes"] = 0
                fh = active["fh"]
                hasher = active["hasher"]
                for row in page_rows:
                    line_bytes = (
                        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
                    ).encode("utf-8")
                    total_written_bytes += len(line_bytes)
                    if total_written_bytes > MAX_ARCHIVE_BYTES:
                        raise AirgapOpsError("unsafe_archive", "逻辑快照体积超出单包 200 MiB 安全上限")
                    fh.write(line_bytes)
                    hasher.update(line_bytes)
                    active["bytes"] += len(line_bytes)

            try:
                from . import pg_repository as pg_repo_mod

                snap_meta = ha_repo.export_logical_snapshot_stream(_on_page, page_size=500)
                table_counts = dict(snap_meta.get("table_counts") or {})
                excluded_ns = list(snap_meta.get("excluded_namespaces") or [])
            finally:
                _close_active()

            # 为空表补齐确定性 0 字节 JSONL 成员，确保离线验真四表齐备
            for tbl in pg_repo_mod.LOGICAL_BACKUP_TABLES:
                if tbl not in written_tables:
                    rel = f"ha_logical/{tbl}.jsonl"
                    zf.writestr(rel, b"")
                    files_meta[rel] = {"sha256": _sha256_bytes(b""), "bytes": 0}

            # 同步补录本地非敏感冷产物与全 3 类 BlobStore 目录（portal_uploads / external_receipts_raw / ac_run_artifacts）
            _ALLOWED_BLOB_PREFIXES = (
                "fde/blobs/portal_uploads/",
                "fde/blobs/external_receipts_raw/",
                "fde/blobs/ac_run_artifacts/",
            )
            sub = root / "fde"
            if sub.is_dir():
                for file_path in sorted(sub.rglob("*")):
                    if not file_path.is_file():
                        continue
                    rel_posix = file_path.relative_to(root).as_posix()
                    if rel_posix.startswith(("fde/backups/", "fde/.index/", "fde/.sessions/")):
                        continue
                    if rel_posix.startswith("fde/blobs/") and not rel_posix.startswith(_ALLOWED_BLOB_PREFIXES):
                        continue
                    name = file_path.name.lower()
                    if (
                        name in _FORBIDDEN_BASENAMES
                        or any(name.endswith(suf) for suf in _FORBIDDEN_SUFFIXES)
                        or any(name.endswith(suf) for suf in _HA_LOCAL_SKIP_SUFFIXES)
                    ):
                        continue
                    if len(files_meta) + 1 >= MAX_ARCHIVE_ENTRIES:
                        raise AirgapOpsError("unsafe_archive", "逻辑备份条目数超出安全上限")
                    hasher = hashlib.sha256()
                    total_bytes = 0
                    with zf.open(rel_posix, "w") as out_fh, file_path.open("rb") as in_fh:
                        while True:
                            chunk = in_fh.read(65536)
                            if not chunk:
                                break
                            total_written_bytes += len(chunk)
                            if total_written_bytes > MAX_ARCHIVE_BYTES:
                                raise AirgapOpsError("unsafe_archive", "逻辑快照体积超出单包 200 MiB 安全上限")
                            out_fh.write(chunk)
                            hasher.update(chunk)
                            total_bytes += len(chunk)
                    files_meta[rel_posix] = {"sha256": hasher.hexdigest(), "bytes": total_bytes}

            # 零共享盘 S3/MinIO 后端补录：从活动 BlobStore 拉取 KV 引用的全部重型载荷写入归档 fde/blobs/<ns>/<key>
            from . import blob_store as fde_blob_store

            blob_refs: list[tuple[str, str]] = []
            for _dk, doc in ha_repo.list_documents("external_receipt_summary", skip_corrupt=True):
                eid_b = str(doc.get("engagement_id") or "").strip()
                sha_b = str(doc.get("receipt_sha256") or "").strip().lower()
                if eid_b and sha_b:
                    blob_refs.append(("external_receipts_raw", f"{eid_b}/{sha_b}.json"))
            for _dk, doc in ha_repo.list_documents("ac_run_doc", skip_corrupt=True):
                eid_b = str(doc.get("engagement_id") or "").strip()
                if not eid_b:
                    continue
                for ref_str in (
                    str(doc.get("artifact_ref") or ""),
                    str((doc.get("ai_review") or {}).get("review_artifact_ref") or "")
                    if isinstance(doc.get("ai_review"), dict)
                    else "",
                ):
                    clean_rel = ref_str.strip().replace("\\", "/").lstrip("/")
                    if clean_rel and not clean_rel.startswith("/") and ".." not in clean_rel.split("/"):
                        tail = clean_rel[len("ac-runs/") :] if clean_rel.startswith("ac-runs/") else clean_rel
                        if tail and "/" not in tail:
                            blob_refs.append(("ac_run_artifacts", f"{eid_b}/{tail}"))
            for dk, doc in ha_repo.list_documents("portal_upload", skip_corrupt=True):
                up_id = str(doc.get("upload_id") or dk.split(":")[-1]).strip()
                if up_id:
                    blob_refs.append(("portal_uploads", f"{up_id}.bin"))

            if blob_refs:
                try:
                    bstore = fde_blob_store.resolve_blob_store(root)
                except fde_blob_store.BlobStoreError:
                    bstore = None
                if bstore is not None:
                    for b_ns, b_key in sorted(set(blob_refs)):
                        rel_posix = f"fde/blobs/{b_ns}/{b_key}"
                        if rel_posix in files_meta:
                            continue
                        try:
                            raw_blob = bstore.get_bytes(b_ns, b_key)
                        except fde_blob_store.BlobStoreError:
                            continue
                        if len(files_meta) + 1 >= MAX_ARCHIVE_ENTRIES:
                            raise AirgapOpsError("unsafe_archive", "逻辑备份条目数超出安全上限")
                        total_written_bytes += len(raw_blob)
                        if total_written_bytes > MAX_ARCHIVE_BYTES:
                            raise AirgapOpsError("unsafe_archive", "逻辑快照体积超出单包 200 MiB 安全上限")
                        zf.writestr(rel_posix, raw_blob)
                        files_meta[rel_posix] = {"sha256": _sha256_bytes(raw_blob), "bytes": len(raw_blob)}

            bundle_sha = _compute_bundle_sha(files_meta)
            manifest = {
                "format_version": HA_LOGICAL_BACKUP_FORMAT_VERSION,
                "schema_version": HA_LOGICAL_BACKUP_SCHEMA,
                "kind": "bandi_fde_data_backup",
                "storage_backend": str(ha_repo.dialect),
                "table_counts": table_counts,
                "excluded_namespaces": excluded_ns,
                "generated_at": _now_iso(),
                "file_count": len(files_meta),
                "bundle_sha256": bundle_sha,
                "files": files_meta,
            }
            zf.writestr(BACKUP_MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True))
        os.replace(tmp_path, out_zip)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return {
        "path": str(out_zip),
        "format_version": HA_LOGICAL_BACKUP_FORMAT_VERSION,
        "schema_version": HA_LOGICAL_BACKUP_SCHEMA,
        "storage_backend": str(ha_repo.dialect),
        "table_counts": table_counts,
        "file_count": len(files_meta),
        "bundle_sha256": bundle_sha,
        "bytes": out_zip.stat().st_size,
    }


def _verify_and_drill_ha_logical_backup(zip_path: Path, sandbox: Path) -> dict[str, Any]:
    """v3.4.0：流式验真 HA 逻辑备份包并实际恢复至隔离 SQLite-HA 沙箱库校验对象与哈希链。"""
    from . import pg_repository as pg_repo_mod

    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise AirgapOpsError("corrupt", "ZIP 文件损坏") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise AirgapOpsError("unsafe_archive", "归档条目数超出安全上限")
        seen_names: set[str] = set()
        total_declared = 0
        info_map: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            rel = _validate_zip_member_name(info.filename)
            if info.is_dir():
                continue
            if rel in seen_names:
                raise AirgapOpsError("unsafe_archive", f"存在重复归档条目：{rel}")
            seen_names.add(rel)
            total_declared += int(info.file_size)
            if total_declared > MAX_ARCHIVE_BYTES:
                raise AirgapOpsError("unsafe_archive", "归档解压体积超出安全上限（防 Zip Bomb）")
            info_map[rel] = info

        if BACKUP_MANIFEST not in info_map:
            raise AirgapOpsError("corrupt", f"缺少清单文件：{BACKUP_MANIFEST}")
        raw_manifest = _read_zip_member_bounded(zf, info_map[BACKUP_MANIFEST], MAX_MANIFEST_BYTES)
        try:
            manifest = json.loads(raw_manifest.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise AirgapOpsError("corrupt", f"{BACKUP_MANIFEST} JSON 损坏") from exc
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
            raise AirgapOpsError("corrupt", f"{BACKUP_MANIFEST} 结构非法")
        if manifest.get("kind") != "bandi_fde_data_backup":
            raise AirgapOpsError("corrupt", "清单类型非 bandi_fde_data_backup")
        fmt_ver = manifest.get("format_version")
        if type(fmt_ver) is not int or fmt_ver != HA_LOGICAL_BACKUP_FORMAT_VERSION:
            raise AirgapOpsError("corrupt", f"HA 逻辑备份清单 format_version 非法：{fmt_ver!r}")
        if manifest.get("schema_version") != HA_LOGICAL_BACKUP_SCHEMA:
            raise AirgapOpsError("corrupt", "HA 逻辑备份清单 schema_version 非法")

        declared = manifest["files"]
        actual_names = {k for k in info_map.keys() if k != BACKUP_MANIFEST}
        if actual_names != set(declared.keys()):
            raise AirgapOpsError("integrity_error", "归档成员集合与清单不一致（可能存在夹带或缺失文件）")

        # 流式校验每个成员的 SHA-256 与实际解压字节数（绝不信任伪造 file_size，不整包入内存）
        total_actual_bytes = len(raw_manifest)
        for rel in sorted(actual_names):
            meta = declared.get(rel)
            if not isinstance(meta, dict):
                raise AirgapOpsError("integrity_error", f"成员清单元信息缺失：{rel}")
            hasher = hashlib.sha256()
            nbytes = 0
            try:
                with zf.open(info_map[rel], "r") as fh:
                    while True:
                        chunk = fh.read(65536)
                        if not chunk:
                            break
                        total_actual_bytes += len(chunk)
                        if total_actual_bytes > MAX_ARCHIVE_BYTES:
                            raise AirgapOpsError("unsafe_archive", "归档实际解压体积超出安全上限（防 Zip Bomb）")
                        hasher.update(chunk)
                        nbytes += len(chunk)
            except AirgapOpsError:
                raise
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as exc:
                raise AirgapOpsError("corrupt", f"备份成员解压失败：{rel}（{exc}）") from exc
            if hasher.hexdigest() != meta.get("sha256") or nbytes != meta.get("bytes"):
                raise AirgapOpsError("integrity_error", f"成员哈希校验失败：{rel}")

        if _compute_bundle_sha(declared) != manifest.get("bundle_sha256"):
            raise AirgapOpsError("integrity_error", "整包 bundle_sha256 校验失败")

        sandbox.mkdir(parents=True, exist_ok=True)
        drill_db = sandbox / "ha-restore-drill.sqlite3"
        drill_repo = pg_repo_mod.PostgresStateRepository(dialect="sqlite", sqlite_path=drill_db)
        drill_repo.ensure_schema()

        corrupt_items: list[dict[str, str]] = []
        parsed_counts: dict[str, int] = {t: 0 for t in pg_repo_mod.LOGICAL_BACKUP_TABLES}
        restored_counts: dict[str, int] = {t: 0 for t in pg_repo_mod.LOGICAL_BACKUP_TABLES}
        engagement_ids: set[str] = set()
        seen_chain_eids: set[str] = set()
        active_chain_eid: str = ""
        active_chain_records: list[dict[str, Any]] = []

        def _flush_active_chain() -> None:
            nonlocal active_chain_eid, active_chain_records
            if not active_chain_eid:
                return
            try:
                if not fde_events.verify_events(active_chain_records, active_chain_eid):
                    corrupt_items.append(
                        {"engagement_id": active_chain_eid, "item": "bandi_event_chain", "error": "event_chain_hash_invalid"}
                    )
            except Exception as exc:  # noqa: BLE001
                corrupt_items.append(
                    {"engagement_id": active_chain_eid, "item": "bandi_event_chain", "error": str(exc)[:120]}
                )
            seen_chain_eids.add(active_chain_eid)
            active_chain_eid = ""
            active_chain_records = []

        try:
            for tbl in pg_repo_mod.LOGICAL_BACKUP_TABLES:
                member_rel = f"ha_logical/{tbl}.jsonl"
                if member_rel not in info_map:
                    corrupt_items.append({"engagement_id": "*", "item": member_rel, "error": "missing_table_export"})
                    continue
                batch: list[dict[str, Any]] = []
                line_no = 0
                with zf.open(info_map[member_rel], "r") as fh:
                    for raw_line in _iter_bounded_lines(fh):
                        line_no += 1
                        text = raw_line.decode("utf-8", errors="replace").strip()
                        if not text:
                            continue
                        parsed_counts[tbl] += 1
                        try:
                            row = json.loads(text)
                        except ValueError:
                            corrupt_items.append(
                                {"engagement_id": "*", "item": f"{member_rel}:{line_no}", "error": "invalid_json"}
                            )
                            continue
                        if not isinstance(row, dict):
                            corrupt_items.append(
                                {"engagement_id": "*", "item": f"{member_rel}:{line_no}", "error": "row_not_object"}
                            )
                            continue
                        if tbl == "bandi_kv_documents" and row.get("namespace") == "engagement":
                            eid = str(row.get("engagement_id") or row.get("doc_key") or "")
                            if eid:
                                engagement_ids.add(eid)
                        if tbl == "bandi_event_chain":
                            eid = str(row.get("engagement_id") or "")
                            try:
                                payload_obj = json.loads(str(row.get("payload_json") or "{}"))
                                ev_payload_obj = json.loads(str(row.get("event_payload_json") or "{}"))
                            except ValueError:
                                corrupt_items.append(
                                    {"engagement_id": eid or "*", "item": f"{member_rel}:{line_no}", "error": "event_json_corrupt"}
                                )
                                continue
                            if not isinstance(payload_obj, dict) or not isinstance(ev_payload_obj, dict):
                                corrupt_items.append(
                                    {"engagement_id": eid or "*", "item": f"{member_rel}:{line_no}", "error": "event_not_object"}
                                )
                                continue
                            # 强校验外层列与规范 payload_json 及 event_payload_json 完全一致（防替换外层列绕过验签）
                            raw_seq = row.get("seq")
                            outer_mismatch = (
                                type(raw_seq) is not int
                                or payload_obj.get("sequence") != raw_seq
                                or payload_obj.get("engagement_id") != eid
                                or payload_obj.get("event_id") != str(row.get("event_id") or "")
                                or payload_obj.get("event_type") != str(row.get("event_type") or "")
                                or payload_obj.get("actor") != str(row.get("actor") or "")
                                or payload_obj.get("occurred_at") != str(row.get("occurred_at") or "")
                                or payload_obj.get("prev_hash") != str(row.get("prev_hash") or "")
                                or payload_obj.get("hash") != str(row.get("event_hash") or "")
                                or payload_obj.get("payload") != ev_payload_obj
                            )
                            if outer_mismatch:
                                corrupt_items.append(
                                    {"engagement_id": eid or "*", "item": f"{member_rel}:{line_no}", "error": "event_outer_column_mismatch"}
                                )
                                continue
                            if eid != active_chain_eid:
                                _flush_active_chain()
                                if eid in seen_chain_eids:
                                    corrupt_items.append(
                                        {"engagement_id": eid or "*", "item": f"{member_rel}:{line_no}", "error": "event_chain_out_of_order"}
                                    )
                                    continue
                                active_chain_eid = eid
                                active_chain_records = []
                            active_chain_records.append(payload_obj)
                        batch.append(row)
                        if len(batch) >= 200:
                            try:
                                restored_counts[tbl] += drill_repo.restore_logical_snapshot_rows(tbl, batch)
                            except pg_repo_mod.HaStorageError as exc:
                                corrupt_items.append(
                                    {"engagement_id": "*", "item": member_rel, "error": str(exc)[:120]}
                                )
                            batch.clear()
                if tbl == "bandi_event_chain":
                    _flush_active_chain()
                if batch:
                    try:
                        restored_counts[tbl] += drill_repo.restore_logical_snapshot_rows(tbl, batch)
                    except pg_repo_mod.HaStorageError as exc:
                        corrupt_items.append({"engagement_id": "*", "item": member_rel, "error": str(exc)[:120]})

            # 校验清单声明的 table_counts 与实际解析行数一致（防漏行/伪造统计）
            decl_counts = manifest.get("table_counts")
            if isinstance(decl_counts, dict):
                for tbl in pg_repo_mod.LOGICAL_BACKUP_TABLES:
                    exp_n = decl_counts.get(tbl)
                    if type(exp_n) is not int or exp_n != parsed_counts[tbl]:
                        corrupt_items.append(
                            {
                                "engagement_id": "*",
                                "item": f"table_counts.{tbl}",
                                "error": f"expected={exp_n!r} actual={parsed_counts[tbl]}",
                            }
                        )

            restored_engagements: list[str] = []
            for eid in sorted(engagement_ids):
                try:
                    eng = drill_repo.load_engagement(eid)
                    if eng.engagement_id != eid:
                        raise ValueError("engagement_id_mismatch")
                    restored_chain = drill_repo.load_event_chain(eid)
                    if restored_chain and not fde_events.verify_events(restored_chain, eid):
                        corrupt_items.append(
                            {"engagement_id": eid, "item": "restored_event_chain", "error": "restored_hash_invalid"}
                        )
                        continue
                    restored_engagements.append(eid)
                except Exception as exc:  # noqa: BLE001
                    corrupt_items.append({"engagement_id": eid, "item": "engagement", "error": str(exc)[:120]})
        finally:
            drill_repo.close()

    return {
        "drill_passed": len(corrupt_items) == 0,
        "format_version": HA_LOGICAL_BACKUP_FORMAT_VERSION,
        "schema_version": HA_LOGICAL_BACKUP_SCHEMA,
        "storage_backend": str(manifest.get("storage_backend") or "unknown"),
        "table_counts": restored_counts,
        "sandbox_dir": str(sandbox),
        "file_count": len(declared),
        "bundle_sha256": str(manifest.get("bundle_sha256") or ""),
        "restored_engagements": restored_engagements,
        "corrupt_items": corrupt_items,
    }


def create_data_backup(data_dir: Path, out_zip: Path) -> dict[str, Any]:
    """创建一致性校验备份包：自动适配 File-First v1 与 PostgreSQL/SQLite-HA 流式逻辑快照 v2。

    v0.7 P1-6：File-First 模式统一锁序 `portal.lock` → `.fde.lock`（杜绝 ABBA 死锁）；
    v3.4.0：HA 模式在单事务 REPEATABLE READ 只读快照内流式导出四表，避免 1Gi Pod OOM。
    """
    root = Path(data_dir).resolve()
    from . import repository as fde_repository

    ha_repo = fde_repository.active_ha_repository(root)
    if ha_repo is not None:
        return _create_ha_logical_backup(root, Path(out_zip), ha_repo)

    lock_path = root / "fde" / ".fde.lock"
    members: dict[str, bytes] = {}
    with portal_store.portal_process_lock(root), process_file_lock(lock_path):
        sub = root / "fde"
        if sub.is_dir():
            for file_path in sorted(sub.rglob("*")):
                if not file_path.is_file():
                    continue
                rel_posix = file_path.relative_to(root).as_posix()
                if rel_posix.startswith(("fde/backups/", "fde/.index/", "fde/.sessions/")):
                    continue
                name = file_path.name.lower()
                if name in _FORBIDDEN_BASENAMES or any(name.endswith(suf) for suf in _FORBIDDEN_SUFFIXES):
                    continue
                members[rel_posix] = file_path.read_bytes()

    if not members:
        raise AirgapOpsError("empty_backup", "数据目录下尚无可备份的 fde/portal 文件")

    res = _write_verified_zip(
        Path(out_zip),
        members,
        BACKUP_MANIFEST,
        {
            "format_version": 1,
            "kind": "bandi_fde_data_backup",
        },
    )
    res["format_version"] = 1
    res["storage_backend"] = "file"
    return res


def verify_and_restore_drill(backup_zip: Path, sandbox_dir: Path) -> dict[str, Any]:
    """D-047 备份可恢复演练：支持 File-First v1 与 HA 逻辑快照 v2，验签恢复至隔离空沙箱。"""
    sandbox = Path(sandbox_dir).resolve()
    if sandbox.exists() and any(sandbox.iterdir()):
        raise AirgapOpsError("sandbox_not_empty", "恢复演练目标目录必须为空，禁止覆盖已有数据目录")

    zip_path = Path(backup_zip)
    if not zip_path.is_file():
        raise AirgapOpsError("not_found", f"归档文件不存在：{zip_path}")
    # 探测清单版本（严格有界读取 + 拦截 HA 逻辑快照伪装降级为 v1）
    try:
        with zipfile.ZipFile(zip_path, "r") as probe_zf:
            probe_infos = probe_zf.infolist()
            if len(probe_infos) > MAX_ARCHIVE_ENTRIES:
                raise AirgapOpsError("unsafe_archive", "归档条目数超出安全上限")
            probe_manifest_info: zipfile.ZipInfo | None = None
            has_ha_logical = False
            for p_info in probe_infos:
                if p_info.is_dir():
                    continue
                norm_name = str(p_info.filename or "").replace("\\", "/")
                if norm_name == BACKUP_MANIFEST and probe_manifest_info is None:
                    probe_manifest_info = p_info
                if norm_name.startswith("ha_logical/"):
                    has_ha_logical = True
            if probe_manifest_info is not None:
                raw_probe = _read_zip_member_bounded(probe_zf, probe_manifest_info, MAX_MANIFEST_BYTES)
                probe_manifest = json.loads(raw_probe.decode("utf-8"))
                if not isinstance(probe_manifest, dict):
                    raise AirgapOpsError("corrupt", f"{BACKUP_MANIFEST} 结构非法")
                fmt_ver = probe_manifest.get("format_version")
                is_v2 = type(fmt_ver) is int and fmt_ver == HA_LOGICAL_BACKUP_FORMAT_VERSION
                is_v1 = type(fmt_ver) is int and fmt_ver == 1
                if has_ha_logical:
                    if not (is_v2 and probe_manifest.get("schema_version") == HA_LOGICAL_BACKUP_SCHEMA):
                        raise AirgapOpsError("corrupt", "检测到 HA 逻辑快照成员但清单版本/契约非法（拦截降级绕过）")
                    return _verify_and_drill_ha_logical_backup(zip_path, sandbox)
                if is_v2:
                    if probe_manifest.get("schema_version") != HA_LOGICAL_BACKUP_SCHEMA:
                        raise AirgapOpsError("corrupt", "format_version=2 缺少合法 HA 逻辑快照 schema_version")
                    return _verify_and_drill_ha_logical_backup(zip_path, sandbox)
                if not is_v1:
                    raise AirgapOpsError("corrupt", f"不支持的备份清单 format_version：{fmt_ver!r}")
    except AirgapOpsError:
        raise
    except (zipfile.BadZipFile, UnicodeDecodeError, ValueError, OSError) as exc:
        raise AirgapOpsError("corrupt", f"备份归档探测失败：{exc}") from exc

    manifest, members = _inspect_and_verify_zip(zip_path, BACKUP_MANIFEST)
    if manifest.get("kind") != "bandi_fde_data_backup":
        raise AirgapOpsError("corrupt", "清单类型非 bandi_fde_data_backup")
    if any(rel.startswith("ha_logical/") for rel in members):
        raise AirgapOpsError("corrupt", "File-First v1 备份禁止携带 ha_logical/ 成员")

    sandbox.mkdir(parents=True, exist_ok=True)
    sandbox_resolved = sandbox.resolve()
    for rel, raw in members.items():
        dest = (sandbox_resolved / rel).resolve()
        if not dest.is_relative_to(sandbox_resolved) or dest == sandbox_resolved:
            raise AirgapOpsError("unsafe_archive", f"解压路径越界：{rel}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)

    # 逐项校验恢复后的 Engagement 数据完整性（强制隔离为 File-First 读取，避免 HA 宿主环境变量串读生产库）
    from . import pg_repository as _pg_repo_mod
    from . import repository as _fde_repo_mod

    prev_backend_env = os.environ.get(_pg_repo_mod.STORAGE_BACKEND_ENV)
    os.environ[_pg_repo_mod.STORAGE_BACKEND_ENV] = "file"
    _fde_repo_mod.reset_active_repository_cache()
    try:
        restored_engagements, corrupt_items = _verify_v1_sandbox_engagements(sandbox)
    finally:
        if prev_backend_env is None:
            os.environ.pop(_pg_repo_mod.STORAGE_BACKEND_ENV, None)
        else:
            os.environ[_pg_repo_mod.STORAGE_BACKEND_ENV] = prev_backend_env
        _fde_repo_mod.reset_active_repository_cache()

    return {
        "drill_passed": len(corrupt_items) == 0,
        "sandbox_dir": str(sandbox),
        "file_count": len(members),
        "bundle_sha256": str(manifest.get("bundle_sha256") or ""),
        "restored_engagements": restored_engagements,
        "corrupt_items": corrupt_items,
    }


def _verify_v1_sandbox_engagements(sandbox: Path) -> tuple[list[str], list[dict[str, str]]]:
    """在 File-First 隔离模式下逐项校验 v1 沙箱中的 Engagement 数据完整性。"""
    restored_engagements: list[str] = []
    corrupt_items: list[dict[str, str]] = []
    eng_root = sandbox / "fde" / "engagements"
    if eng_root.is_dir():
        for eng_dir in sorted(eng_root.iterdir()):
            if not eng_dir.is_dir():
                continue
            eid = eng_dir.name
            eng_file = eng_dir / "engagement.json"
            if not eng_file.is_file():
                corrupt_items.append({"engagement_id": eid, "item": "engagement.json", "error": "missing"})
                continue
            try:
                raw_eng = json.loads(eng_file.read_text(encoding="utf-8"))
                if not isinstance(raw_eng, dict) or raw_eng.get("engagement_id") != eid:
                    raise ValueError("mismatch")
            except (OSError, ValueError):
                corrupt_items.append({"engagement_id": eid, "item": "engagement.json", "error": "corrupt"})
                continue

            # 验证事件账哈希链（verify_events 返回 bool，必须显式判 False）
            ev_path = eng_dir / "events.jsonl"
            if ev_path.is_file():
                try:
                    records = fde_events.load_events(sandbox, eid)
                    if not fde_events.verify_events(records, eid):
                        corrupt_items.append(
                            {"engagement_id": eid, "item": "events.jsonl", "error": "event_chain_hash_invalid"}
                        )
                except Exception as exc:  # noqa: BLE001
                    corrupt_items.append({"engagement_id": eid, "item": "events.jsonl", "error": str(exc)[:120]})

            # 验证 SolutionManifest（若存在）
            man_loaded = fde_manifest.load_solution_manifest(sandbox, eid)
            if man_loaded is not None and man_loaded.get("status") == "corrupt":
                corrupt_items.append({"engagement_id": eid, "item": "solution-manifest.json", "error": "corrupt"})

            # v0.7 P1-6：实际校验 Portal 发布指针与全部已封存快照 SHA-256 完整性
            portal_dir = eng_dir / "portal"
            pointer_file = portal_dir / portal_snapshots.RELEASE_POINTER
            snaps_dir = portal_dir / "snapshots"
            if pointer_file.is_file():
                try:
                    portal_snapshots.published_snapshot(sandbox, eid)
                except (portal_snapshots.SnapshotError, OSError, ValueError) as exc:
                    corrupt_items.append(
                        {"engagement_id": eid, "item": "portal/current-release.json", "error": str(exc)[:120]}
                    )
            if snaps_dir.is_dir():
                for snap_file in sorted(snaps_dir.glob("*.json")):
                    expected_sha = snap_file.stem.lower()
                    if not portal_snapshots.is_sha256_hex(expected_sha):
                        corrupt_items.append(
                            {"engagement_id": eid, "item": f"portal/snapshots/{snap_file.name}", "error": "invalid_sha_filename"}
                        )
                        continue
                    try:
                        raw_snap = json.loads(snap_file.read_text(encoding="utf-8"))
                        if not isinstance(raw_snap, dict) or not isinstance(raw_snap.get("payload"), dict):
                            raise ValueError("snapshot_payload_missing")
                        actual_sha = hashlib.sha256(
                            portal_snapshots.canonical_json(raw_snap["payload"]).encode("utf-8")
                        ).hexdigest()
                        if actual_sha != expected_sha:
                            raise ValueError("snapshot_sha_mismatch")
                    except (OSError, ValueError) as exc:
                        corrupt_items.append(
                            {"engagement_id": eid, "item": f"portal/snapshots/{snap_file.name}", "error": str(exc)[:120]}
                        )

            # v1.9.0：闭环校验双视角配置、供应商治理与外部回执 index↔summary↔raw 三方一致性
            from . import external_receipts as fde_ext_receipts
            from . import vendor_governance as fde_vendor_gov

            op_file = eng_dir / "operating-profile.json"
            if op_file.is_file():
                prof = fde_vendor_gov.load_operating_profile(sandbox, eid)
                if prof.get("status") == "corrupt":
                    corrupt_items.append(
                        {"engagement_id": eid, "item": "operating-profile.json", "error": str(prof.get("error") or "corrupt")[:120]}
                    )

            ext_dir = eng_dir / "external-receipts"
            if ext_dir.is_dir():
                idx_file = ext_dir / "index.jsonl"
                ext_raw_dir = ext_dir / "raw"
                ext_sum_dir = ext_dir / "summaries"
                indexed_shas: set[str] = set()
                if idx_file.is_file():
                    try:
                        for ln in idx_file.read_text(encoding="utf-8").splitlines():
                            if not ln.strip():
                                continue
                            row = json.loads(ln)
                            if not isinstance(row, dict) or not portal_snapshots.is_sha256_hex(str(row.get("receipt_sha256") or "")):
                                raise ValueError("invalid_index_row")
                            indexed_shas.add(str(row["receipt_sha256"]).lower())
                    except (OSError, ValueError) as exc:
                        corrupt_items.append(
                            {"engagement_id": eid, "item": "external-receipts/index.jsonl", "error": str(exc)[:120]}
                        )
                elif (ext_raw_dir.is_dir() and any(ext_raw_dir.glob("*.json"))) or (
                    ext_sum_dir.is_dir() and any(ext_sum_dir.glob("*.json"))
                ):
                    corrupt_items.append(
                        {"engagement_id": eid, "item": "external-receipts/index.jsonl", "error": "missing_index_with_receipt_files"}
                    )

                if ext_raw_dir.is_dir():
                    for raw_file in sorted(ext_raw_dir.glob("*.json")):
                        expected_sha = raw_file.stem.lower()
                        if not portal_snapshots.is_sha256_hex(expected_sha):
                            corrupt_items.append(
                                {"engagement_id": eid, "item": f"external-receipts/raw/{raw_file.name}", "error": "invalid_sha_filename"}
                            )
                            continue
                        if expected_sha not in indexed_shas:
                            corrupt_items.append(
                                {"engagement_id": eid, "item": f"external-receipts/raw/{raw_file.name}", "error": "orphan_raw_receipt"}
                            )
                        try:
                            actual_sha = hashlib.sha256(raw_file.read_bytes()).hexdigest()
                            if actual_sha != expected_sha:
                                raise ValueError("external_receipt_sha_mismatch")
                        except (OSError, ValueError) as exc:
                            corrupt_items.append(
                                {"engagement_id": eid, "item": f"external-receipts/raw/{raw_file.name}", "error": str(exc)[:120]}
                            )

                # 运行时全量重算核对 index↔summary↔raw（拦截摘要篡改、缺失 summary 或缺失 raw）
                ext_sum = fde_ext_receipts.summarize_external_receipts(sandbox, eid)
                if ext_sum.get("status") == "corrupt":
                    corrupt_items.append(
                        {"engagement_id": eid, "item": "external-receipts", "error": str(ext_sum.get("error") or "corrupt")[:120]}
                    )

            vg_dir = eng_dir / "vendor-governance"
            if vg_dir.is_dir():
                try:
                    fde_ext_receipts.list_trusted_benchmarks(sandbox, eid)
                except fde_ext_receipts.ExternalReceiptError as exc:
                    corrupt_items.append(
                        {"engagement_id": eid, "item": "vendor-governance/trusted-benchmarks.json", "error": str(exc)[:120]}
                    )
                vg_gate = fde_vendor_gov.evaluate_vendor_gate(sandbox, eid)
                if vg_gate.get("status") == "corrupt":
                    corrupt_items.append(
                        {
                            "engagement_id": eid,
                            "item": "vendor-governance",
                            "error": str(vg_gate.get("error") or ",".join(vg_gate.get("blockers") or ["corrupt"]))[:120],
                        }
                    )

            l3_file = eng_dir / "l3-acceptance.json"
            if l3_file.is_file():
                from . import change_quota_realism as fde_quota_realism

                l3_ok, _dba_ok, l3_note, _l3_meta = fde_quota_realism.verify_l3_acceptance_file(sandbox, eid)
                if not l3_ok:
                    corrupt_items.append(
                        {"engagement_id": eid, "item": "l3-acceptance.json", "error": l3_note[:120]}
                    )

            # v2.2：闭环校验已挂载 Agent Plugin 生效指针与不可变快照 SHA-256 完整性
            plugins_sub = eng_dir / "plugins"
            if plugins_sub.is_dir():
                from . import plugin_mount as fde_plugin_mount

                pm_sum = fde_plugin_mount.summarize_plugin_mount(sandbox, eid)
                if pm_sum.get("status") == "corrupt":
                    corrupt_items.append(
                        {
                            "engagement_id": eid,
                            "item": "plugins/active-mount.json",
                            "error": str(pm_sum.get("error") or "corrupt")[:120],
                        }
                    )
                snaps_sub = plugins_sub / "snapshots"
                if snaps_sub.is_dir():
                    for p_snap in sorted(snaps_sub.glob("*.json")):
                        exp_sha = p_snap.stem.lower()
                        if not portal_snapshots.is_sha256_hex(exp_sha):
                            corrupt_items.append(
                                {
                                    "engagement_id": eid,
                                    "item": f"plugins/snapshots/{p_snap.name}",
                                    "error": "invalid_sha_filename",
                                }
                            )
                            continue
                        try:
                            if hashlib.sha256(p_snap.read_bytes()).hexdigest() != exp_sha:
                                raise ValueError("plugin_snapshot_sha_mismatch")
                        except (OSError, ValueError) as exc:
                            corrupt_items.append(
                                {
                                    "engagement_id": eid,
                                    "item": f"plugins/snapshots/{p_snap.name}",
                                    "error": str(exc)[:120],
                                }
                            )

            restored_engagements.append(eid)

    return restored_engagements, corrupt_items


__all__ = [
    "AIRGAP_MANIFEST",
    "BACKUP_MANIFEST",
    "HA_LOGICAL_BACKUP_FORMAT_VERSION",
    "HA_LOGICAL_BACKUP_SCHEMA",
    "AirgapOpsError",
    "build_airgap_bundle",
    "verify_airgap_bundle",
    "create_data_backup",
    "verify_and_restore_drill",
]
