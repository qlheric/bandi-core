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
MAX_ARCHIVE_ENTRIES = 5000
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024

_FORBIDDEN_BASENAMES = frozenset({".env", "token", "id_rsa", "id_ed25519"})
_FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".tmp", ".lock")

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


def _inspect_and_verify_zip(zip_path: Path, manifest_name: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    if not zip_path.is_file():
        raise AirgapOpsError("not_found", f"归档文件不存在：{zip_path}")
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile as exc:
        raise AirgapOpsError("corrupt", "ZIP 文件损坏") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise AirgapOpsError("unsafe_archive", "归档条目数超出安全上限")
        total_uncompressed = 0
        seen: dict[str, bytes] = {}
        for info in infos:
            rel = _validate_zip_member_name(info.filename)
            if info.is_dir():
                continue
            if rel in seen:
                raise AirgapOpsError("unsafe_archive", f"存在重复归档条目：{rel}")
            total_uncompressed += int(info.file_size)
            if total_uncompressed > MAX_ARCHIVE_BYTES:
                raise AirgapOpsError("unsafe_archive", "归档解压体积超出安全上限（防 Zip Bomb）")
            seen[rel] = zf.read(info)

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


def create_data_backup(data_dir: Path, out_zip: Path) -> dict[str, Any]:
    """在跨进程双锁保护下创建 `<data_dir>/fde`（含 `<data_dir>/fde/portal`）的一致性校验备份包。

    v0.7 P1-6：与 Portal 写路径严格统一锁序 `portal.lock` → `.fde.lock`（杜绝 ABBA 死锁），
    并移除无效顶层 `portal/` 分支。
    """
    root = Path(data_dir).resolve()
    lock_path = root / "fde" / ".fde.lock"
    members: dict[str, bytes] = {}
    with portal_store.portal_process_lock(root), process_file_lock(lock_path):
        sub = root / "fde"
        if sub.is_dir():
            for file_path in sorted(sub.rglob("*")):
                if not file_path.is_file():
                    continue
                rel_posix = file_path.relative_to(root).as_posix()
                if rel_posix.startswith("fde/backups/") or rel_posix.startswith("fde/.index/"):
                    continue
                name = file_path.name.lower()
                if name in _FORBIDDEN_BASENAMES or any(name.endswith(suf) for suf in _FORBIDDEN_SUFFIXES):
                    continue
                members[rel_posix] = file_path.read_bytes()

    if not members:
        raise AirgapOpsError("empty_backup", "数据目录下尚无可备份的 fde/portal 文件")

    return _write_verified_zip(
        Path(out_zip),
        members,
        BACKUP_MANIFEST,
        {
            "format_version": 1,
            "kind": "bandi_fde_data_backup",
        },
    )


def verify_and_restore_drill(backup_zip: Path, sandbox_dir: Path) -> dict[str, Any]:
    """D-047 备份可恢复演练：验签解压到空沙箱目录，逐项验证事件链与核心对象完整性。"""
    sandbox = Path(sandbox_dir).resolve()
    if sandbox.exists() and any(sandbox.iterdir()):
        raise AirgapOpsError("sandbox_not_empty", "恢复演练目标目录必须为空，禁止覆盖已有数据目录")

    manifest, members = _inspect_and_verify_zip(Path(backup_zip), BACKUP_MANIFEST)
    if manifest.get("kind") != "bandi_fde_data_backup":
        raise AirgapOpsError("corrupt", "清单类型非 bandi_fde_data_backup")

    sandbox.mkdir(parents=True, exist_ok=True)
    sandbox_resolved = sandbox.resolve()
    for rel, raw in members.items():
        dest = (sandbox_resolved / rel).resolve()
        if not dest.is_relative_to(sandbox_resolved) or dest == sandbox_resolved:
            raise AirgapOpsError("unsafe_archive", f"解压路径越界：{rel}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)

    # 逐项校验恢复后的 Engagement 数据完整性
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

            # 验证事件账哈希链
            ev_path = eng_dir / "events.jsonl"
            if ev_path.is_file():
                try:
                    records = fde_events.load_events(sandbox, eid)
                    fde_events.verify_events(records, eid)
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

    return {
        "drill_passed": len(corrupt_items) == 0,
        "sandbox_dir": str(sandbox),
        "file_count": len(members),
        "bundle_sha256": str(manifest.get("bundle_sha256") or ""),
        "restored_engagements": restored_engagements,
        "corrupt_items": corrupt_items,
    }


__all__ = [
    "AIRGAP_MANIFEST",
    "BACKUP_MANIFEST",
    "AirgapOpsError",
    "build_airgap_bundle",
    "verify_airgap_bundle",
    "create_data_backup",
    "verify_and_restore_drill",
]
