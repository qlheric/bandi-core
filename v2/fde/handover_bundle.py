"""离线交接归档包导出与独立验真（v0.2-c / D-036 / D-038）。

设计边界：
- 纯标准库（``zipfile`` / ``hashlib`` / ``json``），零外部依赖；
- 隐私与隔离：
  - 绝不打包邀请链接、会话文件、OTP、凭据、密钥或原始内部日志；
  - 默认（``include_internal=False``）仅打包 ``visibility == "client"`` 的证据元数据与
    脱敏后的 ``intake``（不输出 ``client_dri`` 明文邮箱）；
  - 若 ``solution-manifest.json`` 或 ``events.jsonl`` 存在但已损坏，fail-closed 拒绝导出；
- 完整性与离线验真：
  - 每个归档文件记录 ``path / sha256 / bytes``，并计算整包 ``bundle_sha256`` 写入 ``bundle-manifest.json``；
  - ``verify_handover_bundle(zip_path)`` 可完全脱离班底运行环境离线运行，防 Zip Slip / Zip Bomb，
    检出任何文件篡改、缺失或未声明的夹带文件；如包含 ``events.jsonl`` 同步核验哈希链。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from v2.portal import snapshots as portal_snapshots

from . import api as fde_api
from . import events as fde_events
from . import solution_manifest as fde_manifest

BUNDLE_SCHEMA_VERSION = "fde-handover-bundle-v1"
MANIFEST_FILENAME = "bundle-manifest.json"
MAX_BUNDLE_FILES = 64
MAX_BUNDLE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB 防 Zip Bomb 上限

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_MEMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class BundleError(ValueError):
    """交接包导出或验真失败；``code`` 供 CLI 与 HTTP 路由稳定映射。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_bytes(payload: Any) -> bytes:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return text.encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compute_bundle_sha256(entries: list[dict[str, Any]]) -> str:
    ordered = sorted(entries, key=lambda item: str(item["path"]))
    canonical = json.dumps(ordered, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(canonical)


def _sanitize_intake(intake: dict[str, Any], *, include_internal: bool) -> dict[str, Any]:
    if include_internal:
        return dict(intake)
    return {
        "nda_ref": str(intake.get("nda_ref") or ""),
        "sow_ref": str(intake.get("sow_ref") or ""),
        "client_dri_set": bool(str(intake.get("client_dri") or "").strip()),
        "compliance_path": str(intake.get("compliance_path") or ""),
        "activated_at": str(intake.get("activated_at") or ""),
    }


def _sanitize_evidence_list(items: list[dict[str, Any]], *, include_internal: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items:
        vis = str(item.get("visibility") or "internal")
        if not include_internal and vis != "client":
            continue
        out.append(
            {
                "evidence_id": str(item.get("evidence_id") or ""),
                "ac_ids": list(item.get("ac_ids") or []),
                "kind": str(item.get("kind") or ""),
                "ref": str(item.get("ref") or ""),
                "sha256": str(item.get("sha256") or ""),
                "visibility": vis,
                "invalidated_by": str(item.get("invalidated_by") or ""),
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return out


def _collect_published_snapshot(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    try:
        loaded = portal_snapshots.published_snapshot(Path(data_dir), engagement_id)
    except (portal_snapshots.SnapshotError, OSError, ValueError):
        return None
    if loaded is None:
        return None
    return {
        "snapshot_sha256": str(loaded.sha256 or ""),
        "captured_at": str(loaded.captured_at or ""),
        "payload": loaded.payload if isinstance(loaded.payload, dict) else {},
    }


def _load_events_for_export(data_dir: Path, eid: str, *, err_msg: str) -> tuple[list[dict[str, Any]], bytes | None]:
    """HA 感知加载事件账（兼容 file 与 PostgreSQL Active-Active 模式，损坏时 fail-closed）。"""
    repo = fde_events._ha_repo(Path(data_dir))
    if repo is not None:
        try:
            records = fde_events.load_events(Path(data_dir), eid)
        except (fde_events.EventLogError, OSError, ValueError) as exc:
            raise BundleError("event_log_corrupt", err_msg) from exc
        if not records:
            return [], None
        lines = [fde_events._canonical_json(rec) for rec in records]
        return list(records), ("\n".join(lines) + "\n").encode("utf-8")

    log_path = fde_events.event_log_path(Path(data_dir), eid)
    if not log_path.is_file():
        return [], None
    try:
        records = fde_events.load_events(Path(data_dir), eid)
    except (fde_events.EventLogError, OSError, ValueError) as exc:
        raise BundleError("event_log_corrupt", err_msg) from exc
    if not records:
        return [], None
    return list(records), log_path.read_bytes()


def export_handover_bundle(
    data_dir: Path,
    engagement_id: str,
    out_zip: Path,
    *,
    include_internal: bool = False,
) -> dict[str, Any]:
    """导出可离线验真的交接 ZIP 包（原子写盘；坏 manifest/坏事件账 fail-closed 拒绝）。"""
    eid = str(engagement_id or "").strip()
    if not eid or not _SAFE_ID_RE.match(eid) or ".." in eid:
        raise BundleError("invalid", "engagement_id 非法")

    try:
        detail = fde_api.engagement_detail(Path(data_dir), eid)
    except (KeyError, ValueError) as exc:
        raise BundleError("not_found", f"Engagement 不存在：{eid}") from exc

    # 校验 SolutionManifest（若存在但损坏 → fail-closed）
    manifest = detail.get("solution_manifest")
    if isinstance(manifest, dict) and manifest.get("status") == "corrupt":
        raise BundleError("manifest_corrupt", "SolutionManifest 已损坏，拒绝导出交接包")

    # 校验事件账（支持 File-First 与 HA PostgreSQL；存在但损坏 → fail-closed）
    events_records, events_bytes = _load_events_for_export(
        Path(data_dir), eid, err_msg="事件账已损坏，拒绝导出交接包"
    )
    events_count = len(events_records)

    members: dict[str, bytes] = {}
    eng_payload = {
        **detail["engagement"],
        "intake": _sanitize_intake(detail.get("intake") or {}, include_internal=include_internal),
    }
    members["engagement.json"] = _canonical_bytes(eng_payload)
    if detail.get("ard") is not None:
        members["ard.json"] = _canonical_bytes(detail["ard"])
    members["evidence-index.json"] = _canonical_bytes(
        _sanitize_evidence_list(detail.get("evidence") or [], include_internal=include_internal)
    )
    if detail.get("packet") is not None:
        members["go-live-packet.json"] = _canonical_bytes(detail["packet"])
    if isinstance(manifest, dict) and manifest.get("status") == "valid":
        members["solution-manifest.json"] = _canonical_bytes(manifest)
    members["readiness.json"] = _canonical_bytes(detail["readiness"])
    members["gates.json"] = _canonical_bytes(detail["gates"])
    members["lifecycle.json"] = _canonical_bytes(detail["lifecycle"])

    published_snap = _collect_published_snapshot(Path(data_dir), eid)
    if published_snap is not None:
        members["published-snapshot.json"] = _canonical_bytes(published_snap)

    if events_bytes is not None:
        members["events.jsonl"] = events_bytes

    file_entries: list[dict[str, Any]] = []
    for name in sorted(members):
        raw = members[name]
        file_entries.append({"path": name, "sha256": _sha256_bytes(raw), "bytes": len(raw)})

    exported_at = _now_iso()
    bundle_sha = _compute_bundle_sha256(file_entries)
    bundle_manifest = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "engagement_id": eid,
        "exported_at": exported_at,
        "include_internal": bool(include_internal),
        "events_count": events_count,
        "file_count": len(file_entries),
        "files": file_entries,
        "bundle_sha256": bundle_sha,
    }
    manifest_bytes = _canonical_bytes(bundle_manifest)

    target = Path(out_zip)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(members):
                zf.writestr(name, members[name])
            zf.writestr(MANIFEST_FILENAME, manifest_bytes)
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise

    return {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "engagement_id": eid,
        "exported_at": exported_at,
        "include_internal": bool(include_internal),
        "file_count": len(file_entries),
        "events_count": events_count,
        "bundle_sha256": bundle_sha,
        "filename": target.name,
        "bytes": target.stat().st_size,
    }


def _check_safe_member_name(name: str) -> None:
    if (
        not name
        or name.startswith("/")
        or name.startswith("\\")
        or "\\" in name
        or ".." in name.split("/")
        or not _SAFE_MEMBER_RE.match(name)
    ):
        raise BundleError("unsafe_archive", f"归档成员路径非法：{name}")


def verify_handover_bundle(zip_path: Path) -> dict[str, Any]:
    """独立离线验真交接 ZIP 包（防 Zip Slip/Bomb、逐文件 SHA-256、整包哈希与事件链校验）。"""
    path = Path(zip_path)
    if not path.is_file():
        raise BundleError("not_found", "交接包文件不存在")
    try:
        zf_ctx = zipfile.ZipFile(path, mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise BundleError("corrupt", "交接包不是合法 ZIP 文件") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_BUNDLE_FILES:
            raise BundleError("unsafe_archive", "交接包成员数量越界")
        total_uncompressed = 0
        names: list[str] = []
        seen: set[str] = set()
        for info in infos:
            _check_safe_member_name(info.filename)
            if info.filename in seen:
                raise BundleError("corrupt", f"交接包存在重复成员：{info.filename}")
            seen.add(info.filename)
            total_uncompressed += int(info.file_size)
            if total_uncompressed > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                raise BundleError("unsafe_archive", "交接包解压体积超过安全上限")
            names.append(info.filename)

        if MANIFEST_FILENAME not in seen:
            raise BundleError("corrupt", f"缺少 {MANIFEST_FILENAME}")

        try:
            manifest = json.loads(zf.read(MANIFEST_FILENAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, OSError) as exc:
            raise BundleError("corrupt", f"{MANIFEST_FILENAME} 解析失败") from exc
        if not isinstance(manifest, dict):
            raise BundleError("corrupt", f"{MANIFEST_FILENAME} 必须是 JSON 对象")
        if manifest.get("schema_version") != BUNDLE_SCHEMA_VERSION:
            raise BundleError("corrupt", "schema_version 不受支持")

        eid = str(manifest.get("engagement_id") or "").strip()
        if not eid or not _SAFE_ID_RE.match(eid):
            raise BundleError("corrupt", "manifest engagement_id 非法")

        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise BundleError("corrupt", "manifest files 必须是非空列表")

        declared_names: set[str] = set()
        normalized_entries: list[dict[str, Any]] = []
        for idx, entry in enumerate(files):
            if not isinstance(entry, dict):
                raise BundleError("corrupt", f"files[{idx}] 必须是对象")
            rel = str(entry.get("path") or "")
            _check_safe_member_name(rel)
            if rel == MANIFEST_FILENAME or rel in declared_names:
                raise BundleError("corrupt", f"files[{idx}] 路径非法或重复：{rel}")
            declared_names.add(rel)
            expected_sha = str(entry.get("sha256") or "")
            expected_bytes = entry.get("bytes")
            if not _SHA256_RE.match(expected_sha) or not isinstance(expected_bytes, int) or expected_bytes < 0:
                raise BundleError("corrupt", f"files[{idx}] 摘要或字节数非法")
            normalized_entries.append({"path": rel, "sha256": expected_sha, "bytes": expected_bytes})

        actual_data_names = seen - {MANIFEST_FILENAME}
        if actual_data_names != declared_names:
            missing = sorted(declared_names - actual_data_names)
            extra = sorted(actual_data_names - declared_names)
            raise BundleError(
                "integrity_error",
                f"归档成员与清单不一致（missing={len(missing)}, extra={len(extra)}）",
            )

        expected_bundle_sha = str(manifest.get("bundle_sha256") or "")
        computed_bundle_sha = _compute_bundle_sha256(normalized_entries)
        if expected_bundle_sha != computed_bundle_sha:
            raise BundleError("integrity_error", "bundle_sha256 校验失败")

        events_verified = False
        for entry in normalized_entries:
            raw = zf.read(entry["path"])
            if len(raw) != entry["bytes"] or _sha256_bytes(raw) != entry["sha256"]:
                raise BundleError("integrity_error", f"成员 {entry['path']} 哈希或长度不匹配")
            if entry["path"] == "events.jsonl":
                lines = [ln for ln in raw.decode("utf-8").splitlines() if ln.strip()]
                try:
                    parsed = [json.loads(ln) for ln in lines]
                except ValueError as exc:
                    raise BundleError("integrity_error", "归档内 events.jsonl 非法 JSON") from exc
                if not fde_events.verify_events(parsed, eid):
                    raise BundleError("integrity_error", "归档内 events.jsonl 哈希链校验失败")
                events_verified = True
            if entry["path"] == "solution-manifest.json":
                try:
                    sm = json.loads(raw.decode("utf-8"))
                    fde_manifest.validate_solution_manifest(sm)
                except (ValueError, fde_manifest.ManifestError) as exc:
                    raise BundleError("integrity_error", "归档内 solution-manifest.json 非法") from exc

    return {
        "valid": True,
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "engagement_id": eid,
        "exported_at": str(manifest.get("exported_at") or ""),
        "file_count": len(normalized_entries),
        "bundle_sha256": computed_bundle_sha,
        "events_verified": events_verified,
    }


# ---------------------------------------------------------------------------
# v1.9.0：ALCOA+ 离线合规证据包导出与独立验真（100% 复用既有脱敏/防 XSS/Zip 安全/事件链核验原语）
# ---------------------------------------------------------------------------
COMPLIANCE_PACK_SCHEMA_VERSION = "fde-compliance-pack-v1"
COMPLIANCE_AUDIENCES = ("client", "internal_review")
COMPLIANCE_PROFILES = ("standard", "alcoa_plus", "finance_strict")


def _build_alcoa_matrix(
    *,
    detail: Mapping[str, Any],
    events_count: int,
    published_snap: Mapping[str, Any] | None,
    profile: str,
    audience: str,
) -> list[dict[str, Any]]:
    """构造 ALCOA+ 九维证据索引矩阵（诚实标注：维度映射证据索引，非监管机构合规认证）。"""
    readiness = detail.get("readiness") or {}
    gates = detail.get("delivery_gates") or {}
    ext = detail.get("external_receipts_summary") or {}
    vg = (detail.get("vendor_governance") or {}).get("vendor_gate") or {}
    eval_sum = detail.get("eval_summary") or {}
    manifest = detail.get("solution_manifest") or {}
    ard = detail.get("ard") or {}
    evidence_list = detail.get("evidence") or []

    return [
        {
            "principle": "Attributable（可归属）",
            "status": "evidenced" if (events_count > 0 or bool(readiness.get("go_live_approvals"))) else "partial",
            "evidence_summary": (
                f"事件链具名记录 {events_count} 条；Portal 双签审批 {len(readiness.get('go_live_approvals') or [])} 条；"
                f"供应商独立复核提交 {vg.get('submissions_count', 0)} 份"
            ),
        },
        {
            "principle": "Legible（清晰可读）",
            "status": "evidenced",
            "evidence_summary": "离线单文件零外链 UTF-8 HTML + 规范化 sort_keys JSON 清单（气隙双击可读）",
        },
        {
            "principle": "Contemporaneous（同步记录）",
            "status": "evidenced" if events_count > 0 else "partial",
            "evidence_summary": f"events.jsonl 单调递增 sequence 与 ISO-8601 UTC 时间戳共 {events_count} 条",
        },
        {
            "principle": "Original（原始可溯）",
            "status": "evidenced" if (events_count > 0 or published_snap or int(ext.get("total_count") or 0) > 0) else "partial",
            "evidence_summary": (
                f"Portal 不可变快照={(str((published_snap or {}).get('snapshot_sha256') or '')[:12] or '未发布')}；"
                f"原始字节 SHA-256 外部回执 {ext.get('total_count', 0)} 份（含回滚指令计数，绝不自动执行）"
            ),
        },
        {
            "principle": "Accurate（准确复算）",
            "status": "evidenced" if (int(eval_sum.get("total_runs") or 0) > 0 or int(ext.get("verified_vendor_eval_count") or 0) > 0) else "partial",
            "evidence_summary": (
                f"确定性 EvalRun {eval_sum.get('total_runs', 0)} 批；已核验外部盲测回执 {ext.get('verified_vendor_eval_count', 0)} 份；"
                f"l3_acceptance=false / dba_reviewed=false（诚实披露）"
            ),
        },
        {
            "principle": "Complete（完整覆盖）",
            "status": "evidenced" if bool(gates.get("release_ready")) else "incomplete",
            "evidence_summary": (
                f"release_ready={bool(gates.get('release_ready'))}；未清阻塞项 {len(gates.get('release_blockers') or [])} 项；"
                f"可见证据 {len(evidence_list)} 条（受众={audience}）"
            ),
        },
        {
            "principle": "Consistent（前后一致）",
            "status": "evidenced" if (ard.get("status") == "locked" and (not manifest or manifest.get("status") == "valid")) else "partial",
            "evidence_summary": (
                f"ARD v{ard.get('version', '—')} ({ard.get('status', 'missing')})；"
                f"SolutionManifest={manifest.get('version', '未配置') if isinstance(manifest, Mapping) else '未配置'}；"
                f"合规口径={profile}"
            ),
        },
        {
            "principle": "Enduring（持久防篡改）",
            "status": "evidenced",
            "evidence_summary": "整包 bundle_sha256 + 逐文件 SHA-256 清单 + 全量 HTML 校验 + events.jsonl 哈希链核验",
        },
        {
            "principle": "Available（气隙可用）",
            "status": "evidenced",
            "evidence_summary": "纯标准库离线 ZIP 与零外链零脚本 HTML，脱离班底环境可独立运行 compliance-pack-verify 验真",
        },
    ]


def _build_part11_summary(
    data_dir: Path,
    engagement_id: str,
    *,
    include_internal: bool,
    safe_label: Any,
) -> dict[str, Any]:
    """21 CFR Part 11 §11.50 电子签名技术控制摘要（诚实声明：仅技术控制就绪，不构成监管认证）。"""
    from v2.portal import approvals as portal_approvals

    records = portal_approvals.list_approvals(Path(data_dir), engagement_id)
    manifestations: list[dict[str, Any]] = []
    for rec in records:
        meaning = rec.effective_signature_meaning()
        raw_signer = str(rec.signer_display_name or "").strip()
        if not raw_signer:
            raw_signer = str(rec.email or "").split("@", 1)[0]
        signer = safe_label(raw_signer, max_len=80) if not include_internal else raw_signer[:120]
        manifestations.append(
            {
                "approval_id": str(rec.approval_id),
                "kind": str(rec.kind),
                "subject_id": str(rec.subject_id),
                "step": str(rec.step),
                "decision": str(rec.decision),
                "signer_display_name": signer,
                "signed_at": str(rec.created_at),
                "signature_meaning": meaning,
                "signature_meaning_label": portal_approvals.SIGNATURE_MEANING_LABELS.get(meaning, meaning),
                "otp_verified": bool(rec.otp_verified),
                "snapshot_sha256_prefix": str(rec.snapshot_sha256 or "")[:16],
            }
        )
    return {
        "ready": True,
        "regulatory_certification": False,
        "non_claim": "21 CFR Part 11 技术控制就绪（§11.50 签名含义与三要素显现、不可篡改哈希链与独立 OTP），不替代甲方 QMS SOP 或监管机构验证",
        "signature_manifestations_count": len(manifestations),
        "signature_manifestations": manifestations,
    }


def _build_csa_risk_summary(ard: Any) -> dict[str, Any]:
    """FDA CSA（Computer Software Assurance）风险分级汇总。"""
    counts: dict[str, int] = {
        "direct_gxp_high": 0,
        "indirect_medium": 0,
        "support_low": 0,
        "unclassified": 0,
    }
    acs = (ard.get("acceptance") or []) if isinstance(ard, Mapping) else []
    for ac in acs:
        if not isinstance(ac, Mapping):
            continue
        tier = str(ac.get("csa_risk_tier") or "").strip().lower()
        if tier in ("direct_gxp_high", "indirect_medium", "support_low"):
            counts[tier] += 1
        else:
            counts["unclassified"] += 1
    return {
        "total_ac": sum(counts.values()),
        "by_tier": counts,
        "guidance_note": "FDA CSA 风险分级仅作验证力度参考（Direct GxP High 推荐脚本化验证，Support Low 推荐非脚本测试），最终由 QA 审批确定",
    }


def _render_part11_csa_html(evidence_doc: Mapping[str, Any]) -> str:
    """渲染零脚本、零外链的 21 CFR Part 11 签名显现、周期留痕复核、FDA CSA 与 EU AI Act Annex IV 映射节。"""
    from . import handover_report

    esc = handover_report._esc
    p11 = evidence_doc.get("part11_technical_controls") or {}
    csa = evidence_doc.get("csa_risk_summary") or {}
    by_tier = csa.get("by_tier") or {}
    sigs = p11.get("signature_manifestations") or []
    sig_rows = "".join(
        f"<tr><td><code>{esc(s.get('kind'))}:{esc(s.get('subject_id'))}</code></td>"
        f"<td>{esc(s.get('signer_display_name'))}</td>"
        f"<td>{esc(s.get('signature_meaning_label') or s.get('signature_meaning'))}</td>"
        f"<td>{esc(s.get('decision'))}</td>"
        f"<td><code>{esc(s.get('signed_at'))}</code></td></tr>"
        for s in sigs
    ) or '<tr><td colspan="5">尚无 Portal 电子签认记录</td></tr>'

    trails = evidence_doc.get("part11_trail_reviews") or []
    trail_rows = "".join(
        f"<tr><td><code>{esc(r.get('review_id'))}</code></td>"
        f"<td><code>#{esc(r.get('event_seq_from'))}..#{esc(r.get('event_seq_to'))}</code></td>"
        f"<td><code>{esc(str(r.get('event_head_hash') or '')[:16])}</code></td>"
        f"<td>{esc(r.get('reviewer_display_name'))}</td>"
        f"<td>{esc(r.get('signature_meaning_label') or r.get('signature_meaning'))}</td>"
        f"<td><code>{esc(r.get('reviewed_at'))}</code></td></tr>"
        for r in trails
    ) or '<tr><td colspan="6">尚无周期性留痕复核签认</td></tr>'

    eu_doc = evidence_doc.get("eu_ai_act_annex_iv_crosswalk") or {}
    eu_secs = eu_doc.get("sections") or []
    eu_rows = "".join(
        f"<tr><td><strong>{esc(sec.get('annex_iv_section'))}</strong></td>"
        f"<td>{handover_report._badge(str(sec.get('status') or 'partial'), 'ok' if sec.get('status') == 'evidenced' else 'warn')}</td>"
        f"<td>{esc('；'.join(sec.get('mapped_artifacts') or []))}</td></tr>"
        for sec in eu_secs
    )

    return (
        "<div class=\"card\"><h2>4. 21 CFR Part 11 技术控制与 FDA CSA 风险分级</h2>"
        f"<p>{esc(p11.get('non_claim') or '')}</p>"
        "<div class=\"grid\">"
        f"<div class=\"kpi\"><div class=\"kpi__label\">Direct GxP High</div><div class=\"kpi__val\">{esc(by_tier.get('direct_gxp_high', 0))}</div></div>"
        f"<div class=\"kpi\"><div class=\"kpi__label\">Indirect Medium</div><div class=\"kpi__val\">{esc(by_tier.get('indirect_medium', 0))}</div></div>"
        f"<div class=\"kpi\"><div class=\"kpi__label\">Support Low</div><div class=\"kpi__val\">{esc(by_tier.get('support_low', 0))}</div></div>"
        f"<div class=\"kpi\"><div class=\"kpi__label\">电子签认显现数</div><div class=\"kpi__val\">{esc(p11.get('signature_manifestations_count', 0))}</div></div>"
        "</div>"
        "<table><thead><tr><th>签认对象</th><th>签署人</th><th>签名含义（§11.50）</th><th>决定</th><th>UTC 时间</th></tr></thead>"
        f"<tbody>{sig_rows}</tbody></table></div>\n"
        "<div class=\"card\"><h2>5. 21 CFR Part 11 周期性留痕复核签认与 EU AI Act Annex IV 交叉映射</h2>"
        f"<p>{esc(eu_doc.get('honest_note') or '')}</p>"
        "<table><thead><tr><th>复核编号</th><th>事件序号范围</th><th>链头哈希前缀</th><th>复核人</th><th>签认含义</th><th>UTC 时间</th></tr></thead>"
        f"<tbody>{trail_rows}</tbody></table>"
        "<table><thead><tr><th>EU AI Act Annex IV 条款</th><th>状态</th><th>映射技术控制与证据</th></tr></thead>"
        f"<tbody>{eu_rows}</tbody></table></div>\n"
    )


def _render_compliance_html(evidence_doc: Mapping[str, Any]) -> str:
    """复用 handover_report 的转义与内联 CSS，渲染零外链、零脚本、防 XSS 的离线合规证据 HTML。"""
    from . import handover_report

    esc = handover_report._esc
    eng = evidence_doc["engagement"]
    gates = evidence_doc["delivery_gates"]
    vg = (evidence_doc.get("vendor_governance") or {}).get("vendor_gate") or {}
    ext = evidence_doc.get("external_receipts") or {}
    matrix = evidence_doc.get("alcoa_matrix") or []
    ev_rows = evidence_doc.get("evidence_index") or []
    blockers = gates.get("release_blockers") or []

    matrix_html = "".join(
        f"<tr><td><strong>{esc(row['principle'])}</strong></td>"
        f"<td>{handover_report._badge(row['status'], 'ok' if row['status'] == 'evidenced' else 'warn')}</td>"
        f"<td>{esc(row['evidence_summary'])}</td></tr>"
        for row in matrix
    )
    ev_html = "".join(
        f"<tr><td><code>{esc(it.get('evidence_id'))}</code></td>"
        f"<td>{esc(it.get('kind'))}</td>"
        f"<td>{esc(it.get('visibility'))}</td>"
        f"<td><code>{esc(str(it.get('sha256') or '')[:16])}</code></td>"
        f"<td>{esc(handover_report._safe_ref_label(it.get('ref')))}</td></tr>"
        for it in ev_rows
    ) or '<tr><td colspan="5">当前受众视图无可见证据条目</td></tr>'

    blocker_html = (
        "<ul class=\"clean\">" + "".join(f"<li><code>{esc(b)}</code></li>" for b in blockers) + "</ul>"
        if blockers
        else "<p>无未清阻塞项。</p>"
    )

    l3_flag = "true" if evidence_doc.get("l3_acceptance") else "false"
    dba_flag = "true" if evidence_doc.get("dba_reviewed") else "false"
    l3_signoff = evidence_doc.get("l3_signoff") if isinstance(evidence_doc.get("l3_signoff"), Mapping) else None
    l3_extra = (
        f"（已验真轨道：<code>{esc(l3_signoff.get('review_track', ''))}</code>，"
        f"证据摘要 <code>{esc(str(l3_signoff.get('replay_evidence_sha256') or '')[:12])}</code>）"
        if l3_signoff
        else ""
    )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8" />\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        f"<title>班底 Bandi · ALCOA+ 离线合规证据包 · {esc(eng['engagement_id'])}</title>\n"
        f"<style>{handover_report._INLINE_CSS}</style>\n"
        "</head>\n<body>\n<div class=\"wrap\">\n"
        "<div class=\"hero\">\n"
        f"<div class=\"hero__kicker\">BANDI FDE · OFFLINE COMPLIANCE EVIDENCE PACK ({esc(evidence_doc['compliance_profile'].upper())})</div>\n"
        f"<h1>{esc(eng['title'])}</h1>\n"
        "<div class=\"hero__meta\">"
        f"<span>项目：<code>{esc(eng['engagement_id'])}</code></span>"
        f"<span>客户：{esc(eng.get('customer') or '—')}</span>"
        f"<span>受众：<code>{esc(evidence_doc['audience'])}</code></span>"
        f"<span>视角：<code>{esc(evidence_doc['operating_mode'])}</code></span>"
        f"<span>导出时间：{esc(evidence_doc['exported_at'])}</span>"
        "</div>\n</div>\n"
        "<div class=\"honesty\"><strong>诚实合规声明：</strong>"
        "本报告为 ALCOA+ 九维映射的离线证据索引，<strong>不构成监管机构合规认证</strong>；"
        "始终如实标注 <code>regulatory_certification=false</code>，"
        f"并实时反映独立复核状态：<code>l3_acceptance={l3_flag}</code>、"
        f"<code>dba_reviewed={dba_flag}</code>{l3_extra}。"
        "</div>\n"
        "<div class=\"card\"><h2>1. 核心门禁与外部回执态势</h2><div class=\"grid\">"
        f"<div class=\"kpi\"><div class=\"kpi__label\">客户双签 client_approved</div><div class=\"kpi__val\">{handover_report._bool_badge(bool(gates.get('client_approved')))}</div></div>"
        f"<div class=\"kpi\"><div class=\"kpi__label\">发布就绪 release_ready</div><div class=\"kpi__val\">{handover_report._bool_badge(bool(gates.get('release_ready')))}</div></div>"
        f"<div class=\"kpi\"><div class=\"kpi__label\">供应商门禁 vendor_gate</div><div class=\"kpi__val\">{esc(vg.get('status', 'not_required'))}</div></div>"
        f"<div class=\"kpi\"><div class=\"kpi__label\">外部只读回执（已核验/总计）</div><div class=\"kpi__val\">{esc(ext.get('verified_vendor_eval_count', 0))} / {esc(ext.get('total_count', 0))}</div></div>"
        f"</div><h3>当前阻塞项</h3>{blocker_html}</div>\n"
        "<div class=\"card\"><h2>2. ALCOA+ 九维证据映射矩阵</h2>"
        "<table><thead><tr><th>维度</th><th>状态</th><th>证据摘要</th></tr></thead>"
        f"<tbody>{matrix_html}</tbody></table></div>\n"
        "<div class=\"card\"><h2>3. 脱敏证据索引（受众白名单过滤）</h2>"
        "<table><thead><tr><th>Evidence ID</th><th>类型</th><th>可见性</th><th>SHA-256 前缀</th><th>逻辑引用</th></tr></thead>"
        f"<tbody>{ev_html}</tbody></table></div>\n"
        + _render_part11_csa_html(evidence_doc)
        + "<div class=\"footer\">班底 Bandi FDE · 纯离线零外链合规证据包 · 请使用 "
        "<code>fde.py compliance-pack-verify &lt;pack.zip&gt;</code> 独立核验全包 SHA-256 与事件哈希链</div>\n"
        "</div>\n</body>\n</html>\n"
    )


def export_compliance_pack(
    data_dir: Path,
    engagement_id: str,
    out_zip: Path,
    *,
    profile: str = "alcoa_plus",
    audience: str = "client",
    html_out: Path | None = None,
) -> dict[str, Any]:
    """复用交接包安全原语，一键导出离线 ALCOA+ 合规证据包（ZIP 含全量 HTML + JSON + 事件链 + SHA-256 清单）。"""
    eid = str(engagement_id or "").strip()
    if not eid or not _SAFE_ID_RE.match(eid) or ".." in eid:
        raise BundleError("invalid", "engagement_id 非法")
    clean_profile = str(profile or "alcoa_plus").strip().lower()
    if clean_profile not in COMPLIANCE_PROFILES:
        raise BundleError("invalid", f"profile 必须是 {COMPLIANCE_PROFILES}")
    clean_audience = str(audience or "client").strip().lower()
    if clean_audience not in COMPLIANCE_AUDIENCES:
        raise BundleError("invalid", f"audience 必须是 {COMPLIANCE_AUDIENCES}")
    include_internal = clean_audience == "internal_review"

    try:
        detail = fde_api.engagement_detail(Path(data_dir), eid)
    except (KeyError, ValueError) as exc:
        raise BundleError("not_found", f"Engagement 不存在：{eid}") from exc

    manifest = detail.get("solution_manifest")
    if isinstance(manifest, dict) and manifest.get("status") == "corrupt":
        raise BundleError("manifest_corrupt", "SolutionManifest 已损坏，拒绝导出合规证据包")

    ext_summary = detail.get("external_receipts_summary") or {}
    if ext_summary.get("status") == "corrupt":
        raise BundleError("corrupt", "外部只读回执存在磁盘篡改或损坏，拒绝导出合规证据包")

    pm_summary = detail.get("plugin_mount") or {}
    if pm_summary.get("status") == "corrupt":
        raise BundleError("corrupt", "已挂载 Agent Plugin 快照已损坏，拒绝导出合规证据包")

    vg_summary = detail.get("vendor_governance") or {}
    if (vg_summary.get("vendor_gate") or {}).get("status") == "corrupt":
        raise BundleError("corrupt", "供应商治理账本已损坏，拒绝导出合规证据包")

    events_records, events_bytes = _load_events_for_export(
        Path(data_dir), eid, err_msg="事件账已损坏，拒绝导出合规证据包"
    )
    events_count = len(events_records)

    from . import handover_report

    def _safe_client_label(val: Any, max_len: int = 120) -> str:
        text = str(val or "").strip()
        if not text:
            return ""
        text = handover_report._safe_ref_label(text)
        text = re.sub(r"https?://[^\s<>\"']+", "redacted-url", text, flags=re.IGNORECASE)
        text = re.sub(r"[^\s@]+@[^\s@]+\.[^\s@]+", "redacted", text)
        return text[:max_len]

    published_snap = _collect_published_snapshot(Path(data_dir), eid)
    raw_sanitized_evidence = _sanitize_evidence_list(
        detail.get("evidence") or [], include_internal=include_internal
    )
    if include_internal:
        sanitized_evidence = raw_sanitized_evidence
    else:
        # client 受众：剥离宿主机绝对路径与内部作废人邮箱，仅留安全文件名标签与布尔态
        sanitized_evidence = [
            {
                "evidence_id": str(it.get("evidence_id") or ""),
                "ac_ids": list(it.get("ac_ids") or []),
                "kind": str(it.get("kind") or ""),
                "ref": handover_report._safe_ref_label(it.get("ref")),
                "sha256": str(it.get("sha256") or ""),
                "visibility": "client",
                "invalidated": bool(str(it.get("invalidated_by") or "").strip()),
                "created_at": str(it.get("created_at") or ""),
            }
            for it in raw_sanitized_evidence
        ]
    # 剥离外部回执任何多余字段，只保留严格白名单脱敏摘要（绝不含 task_catalog、宿主机路径或原始 PII）
    sanitized_ext_items = []
    for it in (ext_summary.get("items") or []):
        if not isinstance(it, Mapping):
            continue
        row: dict[str, Any] = {
            "receipt_kind": str(it.get("receipt_kind") or ""),
            "receipt_sha256": str(it.get("receipt_sha256") or ""),
            "producer": _safe_client_label(it.get("producer"), max_len=80),
            "verdict": str(it.get("verdict") or ""),
            "verification_status": str(it.get("verification_status") or ""),
            "imported_at": str(it.get("imported_at") or ""),
            "rollback_commands_count": int(it.get("rollback_commands_count") or 0),
        }
        if it.get("receipt_kind") == "tool_run":
            row["tool_id"] = _safe_client_label(it.get("tool_id"), max_len=64)
            row["tool_version"] = _safe_client_label(it.get("tool_version"), max_len=32)
            row["plugin_id"] = _safe_client_label(it.get("plugin_id"), max_len=64)
            row["plugin_version"] = _safe_client_label(it.get("plugin_version"), max_len=32)
            row["integrity_status"] = str(it.get("integrity_status") or "intact")
            row["current_plugin_binding"] = str(it.get("current_plugin_binding") or "")
        sanitized_ext_items.append(row)

    sanitized_mounted_plugins: dict[str, Any] = {
        "status": str(pm_summary.get("status") or "none"),
        "active_bundle_sha256": str(pm_summary.get("active_bundle_sha256") or ""),
        "trust_tier": str(pm_summary.get("trust_tier") or ""),
        "requires_local_only": bool(pm_summary.get("requires_local_only", False)),
        "plugins": [
            {
                "plugin_id": _safe_client_label(p.get("plugin_id"), max_len=64),
                "version": _safe_client_label(p.get("version"), max_len=32),
                "plugin_kind": str(p.get("plugin_kind") or ""),
                "content_sha256": str(p.get("content_sha256") or ""),
            }
            for p in (pm_summary.get("plugins") or [])
            if isinstance(p, Mapping)
        ],
    }

    exported_at = _now_iso()
    op_profile = detail.get("operating_profile") or {}
    alcoa_matrix = _build_alcoa_matrix(
        detail=detail,
        events_count=events_count,
        published_snap=published_snap,
        profile=clean_profile,
        audience=clean_audience,
    )

    eng_raw = detail["engagement"]
    whitelisted_engagement: dict[str, Any] = {
        "engagement_id": str(eng_raw.get("engagement_id") or eid),
        "tenant_id": str(eng_raw.get("tenant_id") or ""),
        "customer": str(eng_raw.get("customer") or ""),
        "title": str(eng_raw.get("title") or ""),
        "data_level": str(eng_raw.get("data_level") or ""),
        "status": str(eng_raw.get("status") or ""),
        "created_at": str(eng_raw.get("created_at") or ""),
        "intake": _sanitize_intake(detail.get("intake") or {}, include_internal=include_internal),
    }

    from . import change_quota_realism as fde_realism

    l3_marker_exists = fde_realism._l3_acceptance_marker_path(Path(data_dir), eid).is_file()
    l3_ok, l3_dba_ok, l3_note, l3_summary = fde_realism.verify_l3_acceptance_file(
        Path(data_dir), eid, evidence=list(detail.get("evidence") or [])
    )
    if l3_marker_exists and not l3_ok and "fail-closed" in l3_note:
        raise BundleError("corrupt", f"l3-acceptance.json 验真失败，拒绝导出合规证据包：{l3_note}")
    l3_verified = bool(
        l3_ok
        and isinstance(l3_summary, Mapping)
        and _SHA256_RE.match(str(l3_summary.get("replay_evidence_sha256") or ""))
        and _SHA256_RE.match(str(l3_summary.get("replay_dataset_sha256") or ""))
        and str(l3_summary.get("event_id") or "").strip()
    )
    l3_dba_reviewed = bool(l3_dba_ok) if l3_verified else False
    l3_signoff_summary: dict[str, Any] | None = None
    if l3_verified and isinstance(l3_summary, Mapping):
        l3_signoff_summary = {
            "review_track": str(l3_summary.get("review_track") or ""),
            "reviewer_role": str(l3_summary.get("reviewer_role") or ""),
            "dba_reviewed": l3_dba_reviewed,
            "replay_evidence_id": str(l3_summary.get("replay_evidence_id") or ""),
            "replay_evidence_sha256": str(l3_summary.get("replay_evidence_sha256") or ""),
            "replay_dataset_sha256": str(l3_summary.get("replay_dataset_sha256") or ""),
            "sanitization_verified": True,
            "event_id": str(l3_summary.get("event_id") or ""),
            "signed_at": str(l3_summary.get("signed_at") or ""),
        }
        if include_internal:
            l3_signoff_summary["reviewer"] = str(l3_summary.get("reviewer") or "")
            l3_signoff_summary["approved_by"] = str(l3_summary.get("approved_by") or "")
            l3_signoff_summary["note"] = str(l3_note)[:300]

    from . import ledger_review as fde_ledger_review

    part11_summary = _build_part11_summary(
        Path(data_dir), eid, include_internal=include_internal, safe_label=_safe_client_label
    )
    csa_summary = _build_csa_risk_summary(detail.get("ard"))
    raw_trail_reviews = fde_ledger_review.list_trail_reviews(
        Path(data_dir), engagement_id=eid, limit=2000, strict=True
    )
    sanitized_trail_reviews = [
        {
            "review_id": str(r.get("review_id") or ""),
            "event_seq_from": int(r.get("event_seq_from") or 0),
            "event_seq_to": int(r.get("event_seq_to") or 0),
            "events_total_at_review": int(r.get("events_total_at_review") or r.get("event_seq_to") or 0),
            "event_head_hash": str(r.get("event_head_hash") or ""),
            "chain_verified": bool(r.get("chain_verified", False)),
            "mcp_invocations_count": int(r.get("mcp_invocations_count") or 0),
            "mcp_proposals_decided_count": int(r.get("mcp_proposals_decided_count") or 0),
            "signature_meaning": str(r.get("signature_meaning") or "review"),
            "signature_meaning_label": str(r.get("signature_meaning_label") or ""),
            "reviewer_role": str(r.get("reviewer_role") or ""),
            "reviewer_actor_ref": (
                str(r.get("reviewer_actor") or "")[:120]
                if include_internal
                else str(
                    r.get("reviewer_actor_ref")
                    or (
                        "actor:"
                        + hashlib.sha256(str(r.get("reviewer_actor") or "").lower().encode("utf-8")).hexdigest()[:12]
                    )
                )
            ),
            "reviewer_display_name": (
                str(r.get("reviewer_display_name") or "")[:96]
                if include_internal
                else _safe_client_label(r.get("reviewer_display_name"), max_len=72)
            ),
            "note": (
                str(r.get("note") or "")[:300]
                if include_internal
                else _safe_client_label(r.get("note"), max_len=160)
            ),
            "event_id": str(r.get("event_id") or ""),
            "reviewed_at": str(r.get("reviewed_at") or ""),
        }
        for r in raw_trail_reviews
    ]
    ard_summary_obj = (
        {
            "version": detail["ard"].get("version"),
            "status": detail["ard"].get("status"),
            "ac_count": len(detail["ard"].get("acceptance") or []),
        }
        if isinstance(detail.get("ard"), Mapping)
        else None
    )
    eu_crosswalk = fde_ledger_review.build_eu_ai_act_annex_iv_crosswalk(
        engagement=whitelisted_engagement,
        ard_summary=ard_summary_obj,
        delivery_gates=detail["delivery_gates"],
        mounted_plugins=sanitized_mounted_plugins,
        part11_summary=part11_summary,
        csa_summary=csa_summary,
        trail_reviews=sanitized_trail_reviews,
        events_count=events_count,
    )

    evidence_doc: dict[str, Any] = {
        "schema_version": COMPLIANCE_PACK_SCHEMA_VERSION,
        "compliance_profile": clean_profile,
        "audience": clean_audience,
        "include_internal": include_internal,
        "operating_mode": str(op_profile.get("operating_mode") or "delivery"),
        "exported_at": exported_at,
        "regulatory_certification": False,
        "l3_acceptance": l3_verified,
        "dba_reviewed": l3_dba_reviewed,
        "l3_signoff": l3_signoff_summary,
        "non_claims": [
            "本合规证据包为 ALCOA+ 维度映射证据索引，不替代监管机构或独立 QA/DBA 签认（regulatory_certification=false）",
            f"外部回执的 rollback_commands 仅作只读计数展示，绝不自动执行；当前实测态 l3_acceptance={str(l3_verified).lower()}, dba_reviewed={str(l3_dba_reviewed).lower()}",
        ],
        "engagement": whitelisted_engagement,
        "ard_summary": ard_summary_obj,
        "delivery_gates": detail["delivery_gates"],
        "readiness_summary": {
            "published": bool((detail.get("readiness") or {}).get("published")),
            "client_approved": bool((detail.get("readiness") or {}).get("client_approved")),
            "snapshot_sha256": str((published_snap or {}).get("snapshot_sha256") or ""),
        },
        "events_count": events_count,
        "evidence_index": sanitized_evidence,
        "external_receipts": {
            "total_count": int(ext_summary.get("total_count") or 0),
            "data_quality_count": int(ext_summary.get("data_quality_count") or 0),
            "vendor_eval_count": int(ext_summary.get("vendor_eval_count") or 0),
            "tool_run_count": int(ext_summary.get("tool_run_count") or 0),
            "verified_vendor_eval_count": int(ext_summary.get("verified_vendor_eval_count") or 0),
            "verified_tool_run_count": int(ext_summary.get("verified_tool_run_count") or 0),
            "tool_run_blocking_count": int(ext_summary.get("tool_run_blocking_count") or 0),
            "verification_note": "工具回执 verified 仅表示绑定与契约完整且阴性对照通过，不替代独立人工签认",
            "items": sanitized_ext_items,
        },
        "mounted_plugins": sanitized_mounted_plugins,
        "vendor_governance": {
            "vendor_gate": dict(vg_summary.get("vendor_gate") or {}),
            "trusted_benchmarks_count": len(vg_summary.get("trusted_benchmarks") or []),
            "submissions_count": len(vg_summary.get("submissions") or []),
        },
        "part11_technical_controls": part11_summary,
        "csa_risk_summary": csa_summary,
        "part11_trail_reviews": sanitized_trail_reviews,
        "eu_ai_act_annex_iv_crosswalk": eu_crosswalk,
        "alcoa_matrix": alcoa_matrix,
    }

    html_text = _render_compliance_html(evidence_doc)
    html_bytes = html_text.encode("utf-8")

    members: dict[str, bytes] = {
        "compliance-evidence.json": _canonical_bytes(evidence_doc),
        "compliance-report.html": html_bytes,
    }
    if isinstance(manifest, dict) and manifest.get("status") == "valid":
        if include_internal:
            members["solution-manifest.json"] = _canonical_bytes(manifest)
        else:
            redacted_manifest = dict(manifest)
            if "updated_by" in redacted_manifest:
                redacted_manifest["updated_by"] = "redacted"
            if "notes" in redacted_manifest:
                redacted_manifest["notes"] = _safe_client_label(redacted_manifest.get("notes"), max_len=500)
            members["solution-manifest.json"] = _canonical_bytes(redacted_manifest)
    if published_snap is not None:
        members["published-snapshot.json"] = _canonical_bytes(published_snap)
    if events_records:
        if include_internal and events_bytes is not None:
            members["events.jsonl"] = events_bytes
        else:
            # client 受众：绝不原样导出含内部邮箱/内部评论/内部证据的 events.jsonl，改为脱敏哈希链见证投影
            events_summary = {
                "schema_version": "1.0",
                "engagement_id": eid,
                "events_count": events_count,
                "chain_verified_at_export": True,
                "head_hash": str(events_records[0].get("hash") or ""),
                "tail_hash": str(events_records[-1].get("hash") or ""),
                "last_sequence": int(events_records[-1].get("sequence") or events_count),
                "timeline": [
                    {
                        "sequence": int(rec.get("sequence") or 0),
                        "event_id": str(rec.get("event_id") or ""),
                        "event_type": str(rec.get("event_type") or ""),
                        "occurred_at": str(rec.get("occurred_at") or ""),
                        "prev_hash": str(rec.get("prev_hash") or ""),
                        "hash": str(rec.get("hash") or ""),
                    }
                    for rec in events_records
                ],
            }
            members["events-summary.json"] = _canonical_bytes(events_summary)

    file_entries = [
        {"path": name, "sha256": _sha256_bytes(members[name]), "bytes": len(members[name])}
        for name in sorted(members)
    ]
    bundle_sha = _compute_bundle_sha256(file_entries)
    pack_manifest = {
        "schema_version": COMPLIANCE_PACK_SCHEMA_VERSION,
        "engagement_id": eid,
        "compliance_profile": clean_profile,
        "audience": clean_audience,
        "exported_at": exported_at,
        "include_internal": include_internal,
        "events_count": events_count,
        "file_count": len(file_entries),
        "files": file_entries,
        "html_sha256": _sha256_bytes(html_bytes),
        "bundle_sha256": bundle_sha,
        "regulatory_certification": False,
        "l3_acceptance": l3_verified,
        "dba_reviewed": l3_dba_reviewed,
    }
    manifest_bytes = _canonical_bytes(pack_manifest)

    target = Path(out_zip)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(members):
                zf.writestr(name, members[name])
            zf.writestr(MANIFEST_FILENAME, manifest_bytes)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    if html_out is not None:
        hp = Path(html_out)
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_bytes(html_bytes)

    return {
        "schema_version": COMPLIANCE_PACK_SCHEMA_VERSION,
        "engagement_id": eid,
        "compliance_profile": clean_profile,
        "audience": clean_audience,
        "exported_at": exported_at,
        "file_count": len(file_entries),
        "events_count": events_count,
        "html_sha256": _sha256_bytes(html_bytes),
        "bundle_sha256": bundle_sha,
        "filename": target.name,
        "bytes": target.stat().st_size,
        "regulatory_certification": False,
        "l3_acceptance": l3_verified,
        "dba_reviewed": l3_dba_reviewed,
    }


def verify_compliance_pack(zip_path: Path) -> dict[str, Any]:
    """独立离线验真 ALCOA+ 合规证据包（全量 ZIP/JSON/完整 HTML/零外链零脚本/事件链哈希校验）。"""
    path = Path(zip_path)
    if not path.is_file():
        raise BundleError("not_found", "合规证据包文件不存在")
    try:
        zf_ctx = zipfile.ZipFile(path, mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise BundleError("corrupt", "合规证据包不是合法 ZIP 文件") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_BUNDLE_FILES:
            raise BundleError("unsafe_archive", "合规证据包成员数量越界")
        total_uncompressed = 0
        seen: set[str] = set()
        for info in infos:
            _check_safe_member_name(info.filename)
            if info.filename in seen:
                raise BundleError("corrupt", f"合规证据包存在重复成员：{info.filename}")
            seen.add(info.filename)
            total_uncompressed += int(info.file_size)
            if total_uncompressed > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                raise BundleError("unsafe_archive", "合规证据包解压体积超过安全上限")

        if MANIFEST_FILENAME not in seen:
            raise BundleError("corrupt", f"缺少 {MANIFEST_FILENAME}")
        try:
            manifest = json.loads(zf.read(MANIFEST_FILENAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, OSError) as exc:
            raise BundleError("corrupt", f"{MANIFEST_FILENAME} 解析失败") from exc
        if not isinstance(manifest, dict) or manifest.get("schema_version") != COMPLIANCE_PACK_SCHEMA_VERSION:
            raise BundleError("corrupt", "合规证据包 schema_version 不受支持")

        eid = str(manifest.get("engagement_id") or "").strip()
        if not eid or not _SAFE_ID_RE.match(eid):
            raise BundleError("corrupt", "manifest engagement_id 非法")

        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise BundleError("corrupt", "manifest files 必须是非空列表")

        declared_names: set[str] = set()
        normalized_entries: list[dict[str, Any]] = []
        for idx, entry in enumerate(files):
            if not isinstance(entry, dict):
                raise BundleError("corrupt", f"files[{idx}] 必须是对象")
            rel = str(entry.get("path") or "")
            _check_safe_member_name(rel)
            if rel == MANIFEST_FILENAME or rel in declared_names:
                raise BundleError("corrupt", f"files[{idx}] 路径非法或重复：{rel}")
            declared_names.add(rel)
            expected_sha = str(entry.get("sha256") or "")
            expected_bytes = entry.get("bytes")
            if not _SHA256_RE.match(expected_sha) or not isinstance(expected_bytes, int) or expected_bytes < 0:
                raise BundleError("corrupt", f"files[{idx}] 摘要或字节数非法")
            normalized_entries.append({"path": rel, "sha256": expected_sha, "bytes": expected_bytes})

        if not {"compliance-evidence.json", "compliance-report.html"} <= declared_names:
            raise BundleError("corrupt", "合规证据包缺少必填成员 compliance-evidence.json 或 compliance-report.html")

        actual_data_names = seen - {MANIFEST_FILENAME}
        if actual_data_names != declared_names:
            raise BundleError("integrity_error", "合规证据包成员与清单不一致")

        computed_bundle_sha = _compute_bundle_sha256(normalized_entries)
        if str(manifest.get("bundle_sha256") or "") != computed_bundle_sha:
            raise BundleError("integrity_error", "bundle_sha256 校验失败")

        events_verified = False
        html_sha = ""
        verified_l3_acceptance = False
        verified_dba_reviewed = False
        claimed_l3_event_id = ""
        claimed_trail_reviews: list[dict[str, Any]] = []
        observed_event_ids: set[str] = set()
        observed_events_by_id: dict[str, dict[str, Any]] = {}
        observed_hash_by_seq: dict[int, str] = {}
        declared_audience = str(manifest.get("audience") or "").strip().lower()
        if declared_audience not in COMPLIANCE_AUDIENCES:
            raise BundleError("corrupt", f"manifest audience 非法：{declared_audience!r}")
        if declared_audience == "client" and "events.jsonl" in declared_names:
            raise BundleError("integrity_error", "client 受众合规证据包严禁包含原始内部 events.jsonl")

        for entry in normalized_entries:
            raw = zf.read(entry["path"])
            if len(raw) != entry["bytes"] or _sha256_bytes(raw) != entry["sha256"]:
                raise BundleError("integrity_error", f"成员 {entry['path']} 哈希或长度不匹配")
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise BundleError("integrity_error", f"成员 {entry['path']} 不是合法 UTF-8") from exc

            if entry["path"] == "compliance-report.html":
                if re.search(
                    r"(?i)<script\b|https?://|javascript:|(?:src|href|action)\s*=\s*[\"']?//|\bon[a-z]+\s*=",
                    text,
                ):
                    raise BundleError("integrity_error", "compliance-report.html 违反零外链/零脚本安全基线")
                html_sha = entry["sha256"]
                if str(manifest.get("html_sha256") or "") != html_sha:
                    raise BundleError("integrity_error", "manifest.html_sha256 不匹配")
            elif entry["path"] == "compliance-evidence.json":
                try:
                    ev_doc = json.loads(text)
                except ValueError as exc:
                    raise BundleError("integrity_error", "compliance-evidence.json JSON 解析失败") from exc
                if not isinstance(ev_doc, dict) or ev_doc.get("schema_version") != COMPLIANCE_PACK_SCHEMA_VERSION:
                    raise BundleError("integrity_error", "compliance-evidence.json 结构非法")
                if str(ev_doc.get("audience") or "") != declared_audience:
                    raise BundleError("integrity_error", "compliance-evidence.json 与 manifest 受众不一致")
                if ev_doc.get("regulatory_certification") is not False:
                    raise BundleError("integrity_error", "compliance-evidence.json 违反诚实合规声明边界")
                raw_l3 = ev_doc.get("l3_acceptance")
                raw_dba = ev_doc.get("dba_reviewed")
                if not isinstance(raw_l3, bool) or not isinstance(raw_dba, bool):
                    raise BundleError("integrity_error", "compliance-evidence.json 的 l3_acceptance/dba_reviewed 必须为布尔值")
                if raw_l3 is True:
                    l3_sig = ev_doc.get("l3_signoff")
                    if not isinstance(l3_sig, Mapping):
                        raise BundleError("integrity_error", "声称 l3_acceptance=true 但缺少合法 l3_signoff 验真块")
                    track = str(l3_sig.get("review_track") or "")
                    if track not in ("db_replay", "domain_replay"):
                        raise BundleError("integrity_error", "l3_signoff.review_track 非法")
                    if track == "domain_replay" and raw_dba is not False:
                        raise BundleError("integrity_error", "domain_replay 轨道不得声称 dba_reviewed=true")
                    if track == "db_replay" and (
                        raw_dba is not True or str(l3_sig.get("reviewer_role") or "") != "independent_dba"
                    ):
                        raise BundleError("integrity_error", "db_replay 轨道必须由 independent_dba 签认且 dba_reviewed=true")
                    if l3_sig.get("sanitization_verified") is not True:
                        raise BundleError("integrity_error", "l3_signoff.sanitization_verified 必须为 true")
                    if not _SHA256_RE.match(str(l3_sig.get("replay_evidence_sha256") or "")) or not _SHA256_RE.match(
                        str(l3_sig.get("replay_dataset_sha256") or "")
                    ):
                        raise BundleError("integrity_error", "l3_signoff 缺少合法 64 位证据或数据集 SHA-256")
                    claimed_l3_event_id = str(l3_sig.get("event_id") or "").strip()
                    if not claimed_l3_event_id:
                        raise BundleError("integrity_error", "l3_signoff 缺少绑定主哈希链 event_id")
                    if manifest.get("l3_acceptance") is not True or bool(manifest.get("dba_reviewed")) != raw_dba:
                        raise BundleError("integrity_error", "manifest 与 compliance-evidence.json 的 L3 声明不一致")
                else:
                    if raw_dba is not False:
                        raise BundleError("integrity_error", "l3_acceptance=false 时不得声称 dba_reviewed=true")
                    if manifest.get("l3_acceptance") is not False or manifest.get("dba_reviewed") is not False:
                        raise BundleError("integrity_error", "manifest 与 compliance-evidence.json 的 L3 声明不一致")
                verified_l3_acceptance = raw_l3
                verified_dba_reviewed = raw_dba
                # 校验嵌套诚实声明边界，防止仅篡改嵌套块内的 regulatory_certification
                for nested_key in ("eu_ai_act_annex_iv_crosswalk", "part11_technical_controls"):
                    nested_obj = ev_doc.get(nested_key)
                    if nested_obj is not None:
                        if not isinstance(nested_obj, Mapping) or nested_obj.get("regulatory_certification") is not False:
                            raise BundleError("integrity_error", f"{nested_key}.regulatory_certification 违反诚实声明边界")
                raw_trail_reviews = ev_doc.get("part11_trail_reviews")
                if raw_trail_reviews is not None:
                    if not isinstance(raw_trail_reviews, list):
                        raise BundleError("integrity_error", "part11_trail_reviews 必须为列表")
                    seen_tr_eids: set[str] = set()
                    for idx_tr, tr_item in enumerate(raw_trail_reviews):
                        if not isinstance(tr_item, Mapping):
                            raise BundleError("integrity_error", f"part11_trail_reviews[{idx_tr}] 必须为对象")
                        tr_rid = str(tr_item.get("review_id") or "").strip()
                        tr_eid = str(tr_item.get("event_id") or "").strip()
                        tr_head = str(tr_item.get("event_head_hash") or "").strip()
                        tr_meaning = str(tr_item.get("signature_meaning") or "").strip()
                        seq_from = tr_item.get("event_seq_from")
                        seq_to = tr_item.get("event_seq_to")
                        if not tr_rid:
                            raise BundleError("integrity_error", f"part11_trail_reviews[{idx_tr}] 缺少 review_id")
                        if not tr_eid or tr_eid in seen_tr_eids:
                            raise BundleError("integrity_error", f"part11_trail_reviews[{idx_tr}] 缺少或重复 event_id")
                        seen_tr_eids.add(tr_eid)
                        if not _SHA256_RE.match(tr_head):
                            raise BundleError("integrity_error", f"part11_trail_reviews[{idx_tr}] event_head_hash 非法")
                        if tr_meaning not in ("review", "qa_release"):
                            raise BundleError("integrity_error", f"part11_trail_reviews[{idx_tr}] signature_meaning 非法")
                        if (
                            type(seq_from) is not int
                            or type(seq_to) is not int
                            or seq_from < 1
                            or seq_to < seq_from
                        ):
                            raise BundleError("integrity_error", f"part11_trail_reviews[{idx_tr}] 事件序号范围非法")
                        claimed_trail_reviews.append(
                            {
                                "review_id": tr_rid,
                                "event_id": tr_eid,
                                "seq_from": seq_from,
                                "seq_to": seq_to,
                                "head_hash": tr_head,
                                "signature_meaning": tr_meaning,
                            }
                        )
                if declared_audience == "client":
                    if ev_doc.get("include_internal") is not False:
                        raise BundleError("integrity_error", "client 合规证据包不得设置 include_internal=true")
                    for ev_item in ev_doc.get("evidence_index") or []:
                        if not isinstance(ev_item, Mapping) or ev_item.get("visibility") != "client":
                            raise BundleError("integrity_error", "client 合规证据包夹带非 client 可见证据")
                    if re.search(r"[^\s@\"]+@[^\s@\"]+\.[^\s@\"]+", text):
                        raise BundleError("integrity_error", "client 合规证据包 compliance-evidence.json 检出明文邮箱")
                    if re.search(r"[A-Za-z]:[/\\]|/(?:Users|home|etc|var|opt|root)/", text):
                        raise BundleError("integrity_error", "client 合规证据包 compliance-evidence.json 检出宿主机绝对路径")
            elif entry["path"] == "events.jsonl":
                try:
                    lines = [ln for ln in text.splitlines() if ln.strip()]
                    parsed = [json.loads(ln) for ln in lines]
                except ValueError as exc:
                    raise BundleError("integrity_error", "归档内 events.jsonl JSON 解析失败") from exc
                if not fde_events.verify_events(parsed, eid):
                    raise BundleError("integrity_error", "归档内 events.jsonl 哈希链校验失败")
                for rec in parsed:
                    if isinstance(rec, Mapping):
                        seq_n = int(rec.get("sequence") or 0)
                        rec_h = str(rec.get("hash") or "")
                        if seq_n > 0 and rec_h:
                            observed_hash_by_seq[seq_n] = rec_h
                        if rec.get("event_id"):
                            ev_id_s = str(rec["event_id"])
                            observed_event_ids.add(ev_id_s)
                            pl = rec.get("payload") if isinstance(rec.get("payload"), Mapping) else None
                            observed_events_by_id[ev_id_s] = {
                                "event_type": str(rec.get("event_type") or ""),
                                "sequence": seq_n,
                                "hash": rec_h,
                                "payload_target": str(pl.get("target") or "") if pl is not None else None,
                                "payload_meaning": str(pl.get("signature_meaning") or "") if pl is not None else None,
                            }
                events_verified = True
            elif entry["path"] == "events-summary.json":
                try:
                    es = json.loads(text)
                except ValueError as exc:
                    raise BundleError("integrity_error", "events-summary.json JSON 解析失败") from exc
                if not isinstance(es, dict) or es.get("engagement_id") != eid or not isinstance(es.get("timeline"), list):
                    raise BundleError("integrity_error", "events-summary.json 结构非法")
                timeline = es["timeline"]
                prev_h = fde_events.ZERO_HASH
                for idx_t, node in enumerate(timeline, start=1):
                    if not isinstance(node, Mapping) or int(node.get("sequence") or 0) != idx_t:
                        raise BundleError("integrity_error", "events-summary.json 序号不连续")
                    if str(node.get("prev_hash") or "") != prev_h or not _SHA256_RE.match(str(node.get("hash") or "")):
                        raise BundleError("integrity_error", "events-summary.json 哈希链指针断裂")
                    prev_h = str(node.get("hash"))
                    observed_hash_by_seq[idx_t] = prev_h
                    if node.get("event_id"):
                        ev_id_s = str(node["event_id"])
                        observed_event_ids.add(ev_id_s)
                        observed_events_by_id[ev_id_s] = {
                            "event_type": str(node.get("event_type") or ""),
                            "sequence": idx_t,
                            "hash": prev_h,
                            "payload_target": None,
                            "payload_meaning": None,
                        }
                if timeline and (
                    str(es.get("head_hash") or "") != str(timeline[0].get("hash"))
                    or str(es.get("tail_hash") or "") != prev_h
                ):
                    raise BundleError("integrity_error", "events-summary.json 首尾哈希不匹配")
                events_verified = len(timeline) > 0
            elif entry["path"] == "solution-manifest.json":
                try:
                    sm = json.loads(text)
                    fde_manifest.validate_solution_manifest(sm)
                except (ValueError, fde_manifest.ManifestError) as exc:
                    raise BundleError("integrity_error", f"solution-manifest.json 校验失败：{exc}") from exc

        if verified_l3_acceptance and claimed_l3_event_id not in observed_event_ids:
            raise BundleError("integrity_error", "l3_signoff.event_id 未在归档事件哈希链中命中，疑似伪造 L3 签认")
        for tr_claim in claimed_trail_reviews:
            tr_eid = tr_claim["event_id"]
            ev_meta = observed_events_by_id.get(tr_eid)
            if ev_meta is None:
                raise BundleError("integrity_error", f"part11_trail_reviews.event_id 未在归档事件哈希链中命中：{tr_eid}")
            if ev_meta["event_type"] != "signoff.recorded":
                raise BundleError("integrity_error", f"part11_trail_reviews.event_id 非签认事件类型：{tr_eid}")
            if int(ev_meta["sequence"]) <= int(tr_claim["seq_to"]):
                raise BundleError("integrity_error", f"part11_trail_reviews 签认事件序号早于复核上限：{tr_eid}")
            anchored_hash = observed_hash_by_seq.get(int(tr_claim["seq_to"]))
            if anchored_hash != tr_claim["head_hash"]:
                raise BundleError(
                    "integrity_error",
                    f"part11_trail_reviews.event_head_hash 与事件链 seq={tr_claim['seq_to']} 哈希不匹配",
                )
            if ev_meta["payload_target"] is not None:
                expected_target = f"trail-review:{tr_claim['review_id']}"
                if ev_meta["payload_target"] != expected_target:
                    raise BundleError("integrity_error", f"part11_trail_reviews 签认事件 target 不匹配：{tr_claim['review_id']}")
                if ev_meta["payload_meaning"] != tr_claim["signature_meaning"]:
                    raise BundleError("integrity_error", f"part11_trail_reviews signature_meaning 与事件链不匹配")

    return {
        "valid": True,
        "schema_version": COMPLIANCE_PACK_SCHEMA_VERSION,
        "engagement_id": eid,
        "compliance_profile": str(manifest.get("compliance_profile") or ""),
        "audience": str(manifest.get("audience") or ""),
        "exported_at": str(manifest.get("exported_at") or ""),
        "file_count": len(normalized_entries),
        "html_sha256": html_sha,
        "bundle_sha256": computed_bundle_sha,
        "events_verified": events_verified,
        "regulatory_certification": False,
        "l3_acceptance": verified_l3_acceptance,
        "dba_reviewed": verified_dba_reviewed,
    }


__all__ = [
    "BUNDLE_SCHEMA_VERSION",
    "COMPLIANCE_AUDIENCES",
    "COMPLIANCE_PACK_SCHEMA_VERSION",
    "COMPLIANCE_PROFILES",
    "MANIFEST_FILENAME",
    "BundleError",
    "export_compliance_pack",
    "export_handover_bundle",
    "verify_compliance_pack",
    "verify_handover_bundle",
]
