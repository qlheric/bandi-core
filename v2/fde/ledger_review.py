"""21 CFR Part 11 周期性留痕复核签认与 EU AI Act Annex IV 技术文档映射内核（v3.5.0）。

安全与合规边界（严守 R1/R2/R3 与诚实口径）：
1. **防形式主义勾选项**：每次签认周期性留痕复核前，强制实时执行 `events.verify_events()` 验证事件哈希链；
   若账本存在任意篡改/断裂，立即 fail-closed 报错 `corrupt` 拒绝签认；
2. **密码学范围锚定**：每条复核记录绑定 `event_seq_from`、`event_seq_to`、`event_head_hash`、
   `mcp_invocations_count`、`mcp_proposals_decided_count`、`signature_meaning`（`review|qa_release`）与
   已鉴权复核人标识，并向既有 `events.jsonl` 追加标准 `signoff.recorded`（`scope="deliverable"`,
   `target="trail-review:<review_id>"`），零新事件类型、零第二状态机（R1）；
3. **双后端一致**：同时兼容 File-First（`<eng>/trail-reviews/rev_*.json`）与 Active-Active HA
   （`bandi_kv_documents` namespace=`trail_review`）；
4. **诚实边界声明**：所有 EU AI Act Annex IV 交叉映射与 Part 11 控制项硬编码
   `regulatory_certification=False`，仅呈现客观可验真技术事实，不冒充法规认证。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
from typing import Any, Mapping

from . import events as fde_events
from . import security_primitives as fde_sec
from . import siem_sink as fde_siem
from . import store as fde_store
from .fs_lock import atomic_write_json, process_file_lock

ALLOWED_REVIEW_MEANINGS: tuple[str, ...] = ("review", "qa_release")
REVIEW_MEANING_LABELS: dict[str, str] = {
    "review": "周期性留痕复核（Periodic Review）",
    "qa_release": "质量放行前留痕复核（QA Release Review）",
}


class LedgerReviewError(ValueError):
    """周期性留痕复核签认错误；`code` 供 HTTP 与 CLI 稳定映射。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _reviews_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(Path(data_dir), engagement_id) / "trail-reviews"


def list_trail_reviews(
    data_dir: Path,
    *,
    engagement_id: str = "",
    allowed_engagements: set[str] | None = None,
    limit: int = 50,
    strict: bool = False,
) -> list[dict[str, Any]]:
    """只读查询周期性留痕复核签认列表（最新在前，兼容 File-First 与 PG/SQLite-HA；strict=True 时遇损坏立即报错）。"""
    cap = max(1, min(2000, int(limit)))
    clean_eid = str(engagement_id or "").strip()
    if clean_eid:
        try:
            clean_eid = fde_store.validate_safe_id(clean_eid, "engagement_id")
        except ValueError as exc:
            raise LedgerReviewError("invalid", str(exc)) from exc

    from . import pg_repository as fde_pg_repo
    from . import repository as fde_repo

    rows: list[dict[str, Any]] = []
    repo = fde_repo.active_ha_repository(Path(data_dir))
    if repo is not None:
        try:
            docs = repo.list_documents("trail_review", engagement_id=clean_eid, skip_corrupt=not strict)
        except fde_pg_repo.HaStorageError as exc:
            raise LedgerReviewError("corrupt", f"周期性留痕复核仓储校验失败：{exc}") from exc
        rows = [dict(doc) for _dk, doc in docs if isinstance(doc, dict)]
    else:
        eng_root = Path(data_dir) / "fde" / "engagements"
        target_files: list[Path] = []
        if clean_eid:
            rdir = _reviews_dir(Path(data_dir), clean_eid)
            if rdir.is_dir():
                target_files = sorted(rdir.glob("rev_*.json"))
        elif eng_root.is_dir():
            target_files = sorted(eng_root.glob("*/trail-reviews/rev_*.json"))
        for rf in target_files:
            try:
                parsed = json.loads(rf.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                if strict:
                    raise LedgerReviewError("corrupt", f"留痕复核文件损坏：{rf.name}") from exc
                continue
            if not isinstance(parsed, dict):
                if strict:
                    raise LedgerReviewError("corrupt", f"留痕复核格式非法：{rf.name}")
                continue
            rows.append(parsed)

    rows.sort(key=lambda r: (str(r.get("reviewed_at") or ""), str(r.get("review_id") or "")), reverse=True)
    out: list[dict[str, Any]] = []
    for item in rows:
        item_eid = str(item.get("engagement_id") or "")
        if clean_eid and item_eid != clean_eid:
            continue
        if allowed_engagements is not None and item_eid not in allowed_engagements:
            continue
        out.append(item)
        if len(out) >= cap:
            break
    return out


def record_trail_review(
    data_dir: Path,
    engagement_id: str,
    *,
    reviewer_actor: str,
    reviewer_role: str = "",
    reviewer_operator_id: str = "",
    reviewer_auth_kind: str = "",
    reviewer_display_name: str = "",
    signature_meaning: str = "review",
    note: str = "",
) -> dict[str, Any]:
    """实时验签事件哈希链并原子签认当前范围的 21 CFR Part 11 周期性留痕复核。"""
    try:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise LedgerReviewError("invalid", str(exc)) from exc

    root = Path(data_dir)
    if not fde_store.engagement_exists(root, eid):
        raise LedgerReviewError("not_found", f"Engagement 不存在：{eid}")

    clean_meaning = str(signature_meaning or "review").strip().lower()
    if clean_meaning not in ALLOWED_REVIEW_MEANINGS:
        raise LedgerReviewError(
            "invalid",
            f"signature_meaning 必须是 {', '.join(ALLOWED_REVIEW_MEANINGS)}",
        )
    clean_actor = str(reviewer_actor or "").strip()
    if not clean_actor:
        raise LedgerReviewError("invalid", "reviewer_actor 不能为空")
    clean_op_id = str(reviewer_operator_id or "").strip()
    actor_hash = hashlib.sha256(clean_actor.lower().encode("utf-8")).hexdigest()[:12]
    actor_ref = f"op:{clean_op_id}" if clean_op_id and clean_op_id != "console-token" else f"actor:{actor_hash}"

    raw_display = fde_sec.scrub_text_pii_and_secrets(
        str(reviewer_display_name or clean_actor.split("@", 1)[0]).strip(),
        max_len=80,
    )
    # 防冒名：非主控台令牌场景绑定已鉴权操作员/身份指纹后缀，避免请求体伪造他人署名
    if reviewer_auth_kind and reviewer_auth_kind != "master_token" and actor_ref not in raw_display:
        clean_display = f"{raw_display} [{actor_ref}]"[:96]
    else:
        clean_display = raw_display

    clean_note = fde_sec.scrub_text_pii_and_secrets(str(note or "").strip(), max_len=300)
    if not clean_note:
        raise LedgerReviewError("invalid", "请填写复核结论摘要（note）")

    # 汇总当前项目 MCP 调用与提案裁决统计（零内容暴露）
    from . import mcp_streamable_http as fde_mcp_http
    from . import pg_repository as fde_pg_repo
    from . import repository as fde_repo

    inv_rows = fde_mcp_http.list_mcp_invocations(root, engagement_id=eid, limit=2000)
    prop_rows = fde_mcp_http.list_mcp_proposals(root, engagement_id=eid, limit=2000)
    decided_props = sum(1 for p in prop_rows if str(p.get("status") or "") in ("approved", "rejected"))
    pending_props = sum(1 for p in prop_rows if str(p.get("status") or "") == "pending_human_approval")

    review_id = f"rev_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(4)}"
    reviewed_at = _now_iso()

    def _assemble_event_and_record(
        records: list[dict[str, Any]],
        existing_reviews: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if not records:
            raise LedgerReviewError("invalid", "当前项目尚无事件记录，无法签署周期性留痕复核")
        if not fde_events.verify_events(records, eid):
            raise LedgerReviewError("corrupt", "事件哈希链完整性校验失败，禁止签署周期性留痕复核")
        prev_max_seq = max((int(r.get("event_seq_to") or 0) for r in existing_reviews), default=0)
        latest_seq = int(records[-1]["sequence"])
        head_hash = str(records[-1]["hash"])
        seq_from = (prev_max_seq + 1) if latest_seq > prev_max_seq else latest_seq
        seq_to = latest_seq
        if seq_from <= 0 or seq_to < seq_from:
            raise LedgerReviewError("invalid", "待复核事件序号范围非法")

        ev_payload = {
            "scope": "deliverable",
            "target": f"trail-review:{review_id}",
            "decision": "approved",
            "actor_email": clean_actor,
            "signature_meaning": clean_meaning,
            "signer_display_name": clean_display,
            "comment": (
                f"[{clean_meaning}] seq={seq_from}..{seq_to} head={head_hash[:16]} "
                f"mcp_inv={len(inv_rows)} props_decided={decided_props} | {clean_note}"
            )[:480],
        }
        ev_rec = fde_events.build_validated_event_record(
            records,
            eid,
            "signoff.recorded",
            ev_payload,
            actor=clean_actor,
        )
        doc: dict[str, Any] = {
            "schema_version": "bandi-trail-review/1.0",
            "review_id": review_id,
            "engagement_id": eid,
            "event_seq_from": seq_from,
            "event_seq_to": seq_to,
            "events_total_at_review": len(records),
            "event_head_hash": head_hash,
            "chain_verified": True,
            "mcp_invocations_count": len(inv_rows),
            "mcp_proposals_decided_count": decided_props,
            "mcp_proposals_pending_count": pending_props,
            "signature_meaning": clean_meaning,
            "signature_meaning_label": REVIEW_MEANING_LABELS.get(clean_meaning, clean_meaning),
            "reviewer_actor": clean_actor,
            "reviewer_actor_ref": actor_ref,
            "reviewer_role": str(reviewer_role or ""),
            "reviewer_display_name": clean_display,
            "note": clean_note,
            "event_id": str(ev_rec.get("event_id") or ""),
            "reviewed_at": reviewed_at,
            "regulatory_certification": False,
        }
        return ev_rec, doc

    repo = fde_repo.active_ha_repository(root)
    if repo is not None:
        try:
            def _ha_builder(
                existing_events: list[dict[str, Any]],
                _existing_doc: dict[str, Any] | None,
                _existing_ver: int,
                ns_docs: list[dict[str, Any]],
            ) -> tuple[dict[str, Any], dict[str, Any]]:
                return _assemble_event_and_record(existing_events, ns_docs)

            _ev, record = repo.append_validated_event_with_document(
                eid,
                "trail_review",
                f"{eid}:{review_id}",
                _ha_builder,
                load_namespace_docs=True,
                expected_version=0,
            )
        except LedgerReviewError:
            raise
        except (fde_pg_repo.HaStorageError, fde_events.EventError, fde_events.EventLogError, ValueError) as exc:
            raise LedgerReviewError("corrupt", f"周期性留痕复核原子落库失败：{exc}") from exc
    else:
        lock_path = root / "fde" / ".fde.lock"
        with process_file_lock(lock_path):
            try:
                records = fde_events.load_events(root, eid)
                existing_reviews = list_trail_reviews(root, engagement_id=eid, limit=2000, strict=True)
                _ev_preview, record = _assemble_event_and_record(records, existing_reviews)
                ev = fde_events.append_event(
                    root,
                    eid,
                    "signoff.recorded",
                    {
                        "scope": "deliverable",
                        "target": f"trail-review:{review_id}",
                        "decision": "approved",
                        "actor_email": clean_actor,
                        "signature_meaning": clean_meaning,
                        "signer_display_name": clean_display,
                        "comment": (
                            f"[{clean_meaning}] seq={record['event_seq_from']}..{record['event_seq_to']} "
                            f"head={record['event_head_hash'][:16]} "
                            f"mcp_inv={len(inv_rows)} props_decided={decided_props} | {clean_note}"
                        )[:480],
                    },
                    actor=clean_actor,
                )
                record["event_id"] = str(ev.get("event_id") or "")
                rdir = _reviews_dir(root, eid)
                rdir.mkdir(parents=True, exist_ok=True)
                atomic_write_json(rdir / f"{review_id}.json", record, ensure_ascii=False, indent=2)
            except LedgerReviewError:
                raise
            except (fde_events.EventError, fde_events.EventLogError, ValueError, OSError) as exc:
                raise LedgerReviewError("corrupt", f"周期性留痕复核落盘失败：{exc}") from exc

    try:
        fde_siem.emit_siem_event(
            {
                "action": "ledger.trail_review.recorded",
                "engagement_id": eid,
                "review_id": review_id,
                "event_seq_from": record["event_seq_from"],
                "event_seq_to": record["event_seq_to"],
                "event_head_hash_prefix": str(record["event_head_hash"])[:16],
                "signature_meaning": clean_meaning,
            }
        )
    except Exception:  # noqa: BLE001
        pass

    return record


def build_eu_ai_act_annex_iv_crosswalk(
    *,
    engagement: Mapping[str, Any],
    ard_summary: Mapping[str, Any] | None,
    delivery_gates: Mapping[str, Any],
    mounted_plugins: Mapping[str, Any],
    part11_summary: Mapping[str, Any],
    csa_summary: Mapping[str, Any],
    trail_reviews: list[dict[str, Any]],
    events_count: int,
) -> dict[str, Any]:
    """客观映射班底现有技术控制至 EU AI Act Annex IV 技术文档条款（严守诚实边界）。"""
    ard_locked = isinstance(ard_summary, Mapping) and str(ard_summary.get("status") or "") == "locked"
    has_trail_review = len(trail_reviews) > 0
    has_part11_sigs = int(part11_summary.get("signature_manifestations_count") or 0) > 0
    csa_tiers = (csa_summary.get("by_tier") or {}) if isinstance(csa_summary, Mapping) else {}
    high_risk_ac = int(csa_tiers.get("direct_gxp_high") or 0)
    plugin_cnt = len(mounted_plugins.get("plugins") or []) if isinstance(mounted_plugins, Mapping) else 0

    sections = [
        {
            "annex_iv_section": "Annex IV §1 — 系统概述与预期用途",
            "status": "evidenced" if ard_locked else "partial",
            "mapped_artifacts": [
                f"Engagement {engagement.get('engagement_id', '')}（密级 {engagement.get('data_level', 'L3')}）",
                f"ARD v{(ard_summary or {}).get('version', '—')}（状态 {(ard_summary or {}).get('status', 'missing')}，AC {(ard_summary or {}).get('ac_count', 0)} 条）",
            ],
        },
        {
            "annex_iv_section": "Annex IV §2 — 系统架构、组件与策略护栏",
            "status": "evidenced",
            "mapped_artifacts": [
                f"四条内核不可豁免铁箍（L2/L3 断路 / 只读沙箱 / SHA-256 哈希链 / 落盘前脱敏）",
                f"已挂载不可变能力包快照 {plugin_cnt} 项（bundle={str(mounted_plugins.get('active_bundle_sha256') or 'none')[:12]}）",
            ],
        },
        {
            "annex_iv_section": "Annex IV §3 & Art. 9 — 风险分级与验证控制（协同 FDA CSA）",
            "status": "evidenced" if (high_risk_ac > 0 or bool(delivery_gates.get("release_ready"))) else "partial",
            "mapped_artifacts": [
                f"CSA Direct GxP High={high_risk_ac}，release_ready={bool(delivery_gates.get('release_ready'))}",
                f"未清阻塞项 {len(delivery_gates.get('release_blockers') or [])} 条",
            ],
        },
        {
            "annex_iv_section": "Annex IV §4–5 & Art. 12/14 — 不可篡改留痕与人工监督（协同 21 CFR Part 11）",
            "status": "evidenced" if (events_count > 0 and (has_trail_review or has_part11_sigs)) else "partial",
            "mapped_artifacts": [
                f"追加式事件哈希链 {events_count} 条；Portal §11.50 电子签认 {part11_summary.get('signature_manifestations_count', 0)} 条",
                f"周期性留痕复核签认 {len(trail_reviews)} 次（最新链头锚定）",
            ],
        },
    ]
    return {
        "schema_version": "bandi-eu-ai-act-annex-iv-crosswalk/1.0",
        "regulatory_certification": False,
        "honest_note": "本映射表仅按 EU AI Act Annex IV 结构汇总既有可验真技术控制与证据指针，不构成欧盟合规声明（EU DoC）或公告机构认证。",
        "sections": sections,
    }


__all__ = [
    "ALLOWED_REVIEW_MEANINGS",
    "REVIEW_MEANING_LABELS",
    "LedgerReviewError",
    "build_eu_ai_act_annex_iv_crosswalk",
    "list_trail_reviews",
    "record_trail_review",
]
