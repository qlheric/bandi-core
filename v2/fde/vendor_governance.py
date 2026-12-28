"""双视角配置与轻量级候选/供应商准入治理（v1.8.0 · 纯标准库，零破坏旧契约）。

架构裁定（经双跨族架构评审定案）：
1. **独立侧挂 `operating-profile.json`**：绝不修改 `engagement.json` 或 `models.Engagement` 7 字段结构，
   零影响既有精确键测试与客户 Portal 快照 SHA-256；
2. **强主键防串台 + 不可改绑**：绑定 `(engagement_id, vendor_id, candidate_id, receipt_sha256)`，
   同一 `(receipt_sha256, candidate_id)` 一经绑定某 `vendor_id` 永久禁止改绑至其他供应商；
3. **SoD 职责分离**：准入裁决（`admitted`/`conditional`/`returned`）仅允许 `fde_lead`/`tenant_admin`，
   禁止提交者自批，`admitted` 强制要求独立复核人（`reviewed_by != adjudicator != submitted_by`）且关联回执
   经磁盘重算达到 `verification_status=="verified"`（盲测 + 零红线 + 零 infra 错误 + 非 reference/synthetic）；
4. **复用 `events.jsonl` 既有合法事件**：将裁决摘要通过 `signoff.recorded`（`scope="deliverable"`）写入同一条
   防篡改主哈希链，100% 兼容封闭 6 项 `EVENT_TYPES` 与旧版离线验真器；
5. **独立 `vendor_gate` + 零回归**：`vendor_gate_required` 默认 `False`，全部既有 `delivery` 项目
   `release_ready` 与 `release_blockers` 零变化；绝不改变 `l3_acceptance=False`。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata

from . import events as fde_events
from . import external_receipts
from . import pg_schema
from . import state_io
from . import store
from .fs_lock import atomic_write_json, process_file_lock

_LOGGER = logging.getLogger(__name__)

OPERATING_MODES = ("delivery", "buyer_governance", "hybrid")
COMPLIANCE_PROFILES = ("standard", "alcoa_plus", "finance_strict")
ADJUDICATION_DECISIONS = ("admitted", "conditional", "returned")
ADJUDICATOR_ROLES = frozenset({"fde_lead", "tenant_admin"})

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class VendorGovernanceError(ValueError):
    """双视角配置或供应商准入治理校验/权限/状态错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 300) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise VendorGovernanceError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise VendorGovernanceError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise VendorGovernanceError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _norm_identity(value: str) -> str:
    nfkc = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(ch for ch in nfkc if not ch.isspace()).lower()


def _same_identity(a: str, b: str) -> bool:
    na = _norm_identity(a)
    nb = _norm_identity(b)
    if not na or not nb:
        return True
    if na == nb:
        return True
    if ("@" in na) != ("@" in nb) and na.split("@", 1)[0] == nb.split("@", 1)[0]:
        return True
    return False


def _ensure_engagement_exists(data_dir: Path, engagement_id: str) -> str:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    if not store.engagement_exists(Path(data_dir), eid):
        raise VendorGovernanceError("not_found", f"Engagement 不存在：{eid}")
    return eid


def _profile_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / "operating-profile.json"


def _submissions_path(data_dir: Path, engagement_id: str) -> Path:
    return external_receipts.vendor_gov_dir(data_dir, engagement_id) / "submissions.json"


def _lock_path(data_dir: Path, engagement_id: str) -> Path:
    """统一复用全仓 `<data_dir>/fde/.fde.lock`，与 backup / store / index_cache 严格串行。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store._fde_lock_path(store.engagement_dir(Path(data_dir), eid) / "engagement.json")


# ---------------------------------------------------------------------------
# 1. 独立侧挂双视角配置（operating-profile.json）
# ---------------------------------------------------------------------------
def load_operating_profile(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读加载双视角配置（无文件时零副作用返回默认 delivery/standard/vendor_gate_required=False）。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    path = _profile_path(data_dir, eid)
    try:
        doc = state_io.read_json_doc(
            Path(data_dir),
            namespace="vendor_operating_profile",
            doc_key=eid,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        return {
            "schema_version": "1.0",
            "status": "corrupt",
            "configured": True,
            "engagement_id": eid,
            "operating_mode": "delivery",
            "compliance_profile": "standard",
            "vendor_gate_required": True,  # 损坏时 fail-closed 阻断
            "error": f"operating-profile.json 已损坏：{exc}",
        }
    if doc is None:
        return {
            "schema_version": "1.0",
            "status": "default",
            "configured": False,
            "engagement_id": eid,
            "operating_mode": "delivery",
            "compliance_profile": "standard",
            "vendor_gate_required": False,
            "updated_at": "",
            "updated_by": "",
            "note": "",
        }
    if not isinstance(doc, Mapping):
        return {
            "schema_version": "1.0",
            "status": "corrupt",
            "configured": True,
            "engagement_id": eid,
            "operating_mode": "delivery",
            "compliance_profile": "standard",
            "vendor_gate_required": True,
            "error": "operating-profile.json 结构非法",
        }
    mode = str(doc.get("operating_mode") or "delivery")
    comp = str(doc.get("compliance_profile") or "standard")
    if mode not in OPERATING_MODES or comp not in COMPLIANCE_PROFILES:
        return {
            "schema_version": "1.0",
            "status": "corrupt",
            "configured": True,
            "engagement_id": eid,
            "operating_mode": "delivery",
            "compliance_profile": "standard",
            "vendor_gate_required": True,
            "error": "operating-profile.json 含非法枚举值",
        }
    return {
        "schema_version": str(doc.get("schema_version") or "1.0"),
        "status": "valid",
        "configured": True,
        "engagement_id": eid,
        "operating_mode": mode,
        "compliance_profile": comp,
        "vendor_gate_required": bool(doc.get("vendor_gate_required", False)),
        "updated_at": str(doc.get("updated_at") or ""),
        "updated_by": str(doc.get("updated_by") or ""),
        "note": str(doc.get("note") or ""),
    }


def save_operating_profile(
    data_dir: Path,
    engagement_id: str,
    *,
    operating_mode: str = "delivery",
    compliance_profile: str = "standard",
    vendor_gate_required: bool = False,
    actor: str,
    note: str = "",
) -> dict[str, Any]:
    """原子保存独立双视角配置文件（绝不修改 engagement.json）。"""
    eid = _ensure_engagement_exists(data_dir, engagement_id)
    mode = _clean_str(operating_mode, "operating_mode", required=True, max_len=32).lower()
    if mode not in OPERATING_MODES:
        raise VendorGovernanceError("invalid", f"operating_mode 必须是 {OPERATING_MODES}")
    comp = _clean_str(compliance_profile, "compliance_profile", required=True, max_len=32).lower()
    if comp not in COMPLIANCE_PROFILES:
        raise VendorGovernanceError("invalid", f"compliance_profile 必须是 {COMPLIANCE_PROFILES}")
    clean_actor = _clean_str(actor, "actor", required=True, max_len=120)
    clean_note = _clean_str(note, "note", required=False, max_len=300)

    payload = {
        "schema_version": "1.0",
        "engagement_id": eid,
        "operating_mode": mode,
        "compliance_profile": comp,
        "vendor_gate_required": bool(vendor_gate_required),
        "updated_at": _now_iso(),
        "updated_by": clean_actor,
        "note": clean_note,
    }
    with process_file_lock(_lock_path(data_dir, eid)):
        state_io.write_json_doc(
            Path(data_dir),
            namespace="vendor_operating_profile",
            doc_key=eid,
            engagement_id=eid,
            file_path=_profile_path(data_dir, eid),
            payload=payload,
        )
    return {**payload, "status": "valid", "configured": True}


# ---------------------------------------------------------------------------
# 2. 候选/供应商提交、回执不可改绑与 SoD 独立裁决
# ---------------------------------------------------------------------------
def _load_submissions_raw(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    path = _submissions_path(data_dir, eid)
    try:
        doc = state_io.read_json_doc(
            Path(data_dir),
            namespace="vendor_submissions",
            doc_key=eid,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        raise VendorGovernanceError("corrupt", f"submissions.json 已损坏：{exc}") from exc
    if doc is None:
        return []
    rows = doc.get("submissions") if isinstance(doc, Mapping) else None
    if not isinstance(rows, list):
        raise VendorGovernanceError("corrupt", "submissions.json 结构非法")
    return [dict(item) for item in rows if isinstance(item, Mapping)]


def list_vendor_submissions(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    return _load_submissions_raw(data_dir, engagement_id)


def create_vendor_submission(
    data_dir: Path,
    engagement_id: str,
    *,
    submission_id: str,
    vendor_id: str,
    vendor_name: str,
    candidate_id: str,
    artifact_sha256: str,
    benchmark_id: str,
    submitted_by: str,
    artifact_label: str = "",
) -> dict[str, Any]:
    """登记外部供应商/候选提交（强制绑定已登记买方冻结基准与 64 位制品 SHA-256）。"""
    eid = _ensure_engagement_exists(data_dir, engagement_id)
    sid = store.validate_safe_id(submission_id, "submission_id")
    vid = store.validate_safe_id(vendor_id, "vendor_id")
    vname = _clean_str(vendor_name, "vendor_name", required=True, max_len=120)
    cid = _clean_str(candidate_id, "candidate_id", required=True, max_len=120)
    art_sha = _clean_str(artifact_sha256, "artifact_sha256", required=True, max_len=64).lower()
    if not _SHA256_RE.match(art_sha):
        raise VendorGovernanceError("invalid", "artifact_sha256 必须是 64 位小写十六进制 SHA-256")
    bid = store.validate_safe_id(benchmark_id, "benchmark_id")
    actor = _clean_str(submitted_by, "submitted_by", required=True, max_len=120)
    label = _clean_str(artifact_label, "artifact_label", required=False, max_len=160)

    try:
        bench = external_receipts.get_trusted_benchmark(data_dir, eid, bid)
    except external_receipts.ExternalReceiptError as exc:
        raise VendorGovernanceError(exc.code, str(exc)) from exc
    if bench is None:
        raise VendorGovernanceError("benchmark_not_found", f"绑定失败：冻结基准 {bid} 尚未登记")

    record = {
        "submission_id": sid,
        "engagement_id": eid,
        "vendor_id": vid,
        "vendor_name": vname,
        "candidate_id": cid,
        "artifact_sha256": art_sha,
        "artifact_label": label,
        "benchmark_id": bid,
        "bound_dataset_sha256": bench["dataset_sha256"],
        "bound_manifest_sha256": bench["manifest_sha256"],
        "submitted_by": actor,
        "submitted_at": _now_iso(),
        "status": "submitted",
        "linked_receipt_sha256": "",
        "receipt_bound_at": "",
        "receipt_bound_by": "",
        "adjudications": [],
    }

    with process_file_lock(_lock_path(data_dir, eid)):
        ha_active = state_io.is_ha_mode(Path(data_dir))
        _, sub_doc_ver = state_io.read_json_doc_with_version(
            Path(data_dir),
            namespace="vendor_submissions",
            doc_key=eid,
            file_path=_submissions_path(data_dir, eid),
        )
        items = _load_submissions_raw(data_dir, eid)
        if any(item.get("submission_id") == sid for item in items):
            raise VendorGovernanceError("conflict", f"submission_id 已存在：{sid}（不可覆写，请使用新提交号）")
        items.append(record)
        state_io.write_json_doc(
            Path(data_dir),
            namespace="vendor_submissions",
            doc_key=eid,
            engagement_id=eid,
            file_path=_submissions_path(data_dir, eid),
            payload={"schema_version": "1.0", "submissions": items},
        )
    return record


def bind_submission_receipt(
    data_dir: Path,
    engagement_id: str,
    submission_id: str,
    *,
    receipt_sha256: str,
    actor: str,
) -> dict[str, Any]:
    """将已验真的 VendorEvalReceipt 不可改绑地绑定至目标提交（强主键防跨供应商串台）。"""
    eid = _ensure_engagement_exists(data_dir, engagement_id)
    sid = store.validate_safe_id(submission_id, "submission_id")
    sha = _clean_str(receipt_sha256, "receipt_sha256", required=True, max_len=64).lower()
    if not _SHA256_RE.match(sha):
        raise VendorGovernanceError("invalid", "receipt_sha256 必须是 64 位 SHA-256")
    clean_actor = _clean_str(actor, "actor", required=True, max_len=120)

    with process_file_lock(_lock_path(data_dir, eid)):
        ha_active = state_io.is_ha_mode(Path(data_dir))
        _, sub_doc_ver = state_io.read_json_doc_with_version(
            Path(data_dir),
            namespace="vendor_submissions",
            doc_key=eid,
            file_path=_submissions_path(data_dir, eid),
        )
        items = _load_submissions_raw(data_dir, eid)
        target_idx = next((i for i, it in enumerate(items) if it.get("submission_id") == sid), None)
        if target_idx is None:
            raise VendorGovernanceError("not_found", f"供应商提交不存在：{sid}")
        sub = dict(items[target_idx])

        try:
            summary = external_receipts.verify_external_receipt_integrity(
                data_dir,
                eid,
                sha,
                candidate_id=str(sub.get("candidate_id") or ""),
            )
        except external_receipts.ExternalReceiptError as exc:
            # 若目标候选摘要不存在但存在其他候选摘要，明确报 candidate_mismatch 便于诊断
            if exc.code == "not_found":
                try:
                    raw_probe = external_receipts._raw_receipt_path(data_dir, eid, sha)
                    has_raw = state_io.blob_exists(
                        Path(data_dir),
                        blob_namespace="external_receipts_raw",
                        blob_key=f"{eid}/{sha}.json",
                        file_path=raw_probe,
                    )
                    if has_raw:
                        raise VendorGovernanceError(
                            "candidate_mismatch",
                            f"回执 {sha[:12]} 未导入与提交声明匹配的候选 {sub.get('candidate_id')!r}",
                        ) from exc
                except external_receipts.ExternalReceiptError:
                    pass
            raise VendorGovernanceError(exc.code, str(exc)) from exc

        if summary.get("receipt_kind") != external_receipts.RECEIPT_KIND_VENDOR_EVAL:
            raise VendorGovernanceError("invalid", "仅允许绑定 vendor_eval 类型外部回执")

        if summary.get("candidate_id") != sub.get("candidate_id"):
            raise VendorGovernanceError(
                "candidate_mismatch",
                f"回执 candidate_id={summary.get('candidate_id')!r} 与提交声明的 {sub.get('candidate_id')!r} 不一致",
            )
        if sub.get("linked_receipt_sha256"):
            if sub["linked_receipt_sha256"] == sha:
                return sub
            raise VendorGovernanceError(
                "already_bound",
                f"提交 {sid} 已绑定回执 {sub['linked_receipt_sha256'][:12]}，禁止改绑（请新建版本提交）",
            )

        # P0-3 防串台：同一 (receipt_sha256, candidate_id) 禁止绑定到不同 vendor_id
        for other in items:
            if (
                other.get("linked_receipt_sha256") == sha
                and other.get("candidate_id") == sub.get("candidate_id")
                and other.get("vendor_id") != sub.get("vendor_id")
            ):
                raise VendorGovernanceError(
                    "receipt_vendor_conflict",
                    f"防串台拦截：回执 {sha[:12]} 的候选 {sub.get('candidate_id')} 已绑定至供应商 {other.get('vendor_id')}",
                )

        sub["linked_receipt_sha256"] = sha
        sub["receipt_bound_at"] = _now_iso()
        sub["receipt_bound_by"] = clean_actor
        items[target_idx] = sub
        state_io.write_json_doc(
            Path(data_dir),
            namespace="vendor_submissions",
            doc_key=eid,
            engagement_id=eid,
            file_path=_submissions_path(data_dir, eid),
            payload={"schema_version": "1.0", "submissions": items},
        )
    return sub


def adjudicate_submission(
    data_dir: Path,
    engagement_id: str,
    submission_id: str,
    *,
    decision: str,
    reason: str,
    adjudicator: str,
    adjudicator_role: str,
    reviewed_by: str = "",
    conditions: Sequence[str] | None = None,
    return_reasons: Sequence[str] | None = None,
) -> dict[str, Any]:
    """独立复核裁决（admitted / conditional / returned），强验 SoD 与磁盘回执并镜像写入 events.jsonl。"""
    eid = _ensure_engagement_exists(data_dir, engagement_id)
    sid = store.validate_safe_id(submission_id, "submission_id")
    clean_dec = _clean_str(decision, "decision", required=True, max_len=24).lower()
    if clean_dec not in ADJUDICATION_DECISIONS:
        raise VendorGovernanceError("invalid", f"decision 必须是 {ADJUDICATION_DECISIONS}")
    clean_reason = _clean_str(reason, "reason", required=True, max_len=500)
    clean_adj = _clean_str(adjudicator, "adjudicator", required=True, max_len=120)
    clean_role = _clean_str(adjudicator_role, "adjudicator_role", required=True, max_len=32).lower()
    clean_rev = _clean_str(reviewed_by, "reviewed_by", required=False, max_len=120)

    if clean_role not in ADJUDICATOR_ROLES:
        raise VendorGovernanceError(
            "forbidden",
            f"权限不足：仅 {sorted(ADJUDICATOR_ROLES)} 可执行供应商准入裁决（当前角色 {clean_role}）",
        )

    cond_list = [_clean_str(c, "conditions[]", required=True, max_len=200) for c in (conditions or [])]
    ret_list = [_clean_str(r, "return_reasons[]", required=True, max_len=200) for r in (return_reasons or [])]
    if clean_dec == "conditional" and not cond_list:
        raise VendorGovernanceError("invalid", "conditional（黄灯留观）裁决必须提供至少一条 conditions")
    if clean_dec == "returned" and not ret_list:
        ret_list = [clean_reason]

    with process_file_lock(_lock_path(data_dir, eid)):
        ha_active = state_io.is_ha_mode(Path(data_dir))
        _, sub_doc_ver = state_io.read_json_doc_with_version(
            Path(data_dir),
            namespace="vendor_submissions",
            doc_key=eid,
            file_path=_submissions_path(data_dir, eid),
        )
        items = _load_submissions_raw(data_dir, eid)
        target_idx = next((i for i, it in enumerate(items) if it.get("submission_id") == sid), None)
        if target_idx is None:
            raise VendorGovernanceError("not_found", f"供应商提交不存在：{sid}")
        sub = dict(items[target_idx])

        # P0-7 SoD：禁止提交人自己裁决自己（NFKC + 本地别名同人归一化）
        if _same_identity(clean_adj, str(sub.get("submitted_by") or "")):
            raise VendorGovernanceError("self_adjudication_forbidden", "SoD 红线：禁止提交人自行裁决自己的供应商提交")

        receipt_sha = str(sub.get("linked_receipt_sha256") or "")
        receipt_summary: dict[str, Any] | None = None
        if receipt_sha:
            try:
                receipt_summary = external_receipts.verify_external_receipt_integrity(
                    data_dir,
                    eid,
                    receipt_sha,
                    candidate_id=str(sub.get("candidate_id") or ""),
                )
            except external_receipts.ExternalReceiptError as exc:
                raise VendorGovernanceError(exc.code, str(exc)) from exc
            if receipt_summary.get("candidate_id") != sub.get("candidate_id"):
                raise VendorGovernanceError(
                    "candidate_mismatch",
                    f"回执 candidate_id={receipt_summary.get('candidate_id')!r} 与提交 {sub.get('candidate_id')!r} 不一致，禁止跨候选裁决",
                )

        if clean_dec == "admitted":
            if not clean_rev:
                raise VendorGovernanceError("reviewer_required", "admitted（绿灯准入）必须指定独立复核人 reviewed_by")
            if _same_identity(clean_rev, clean_adj) or _same_identity(clean_rev, str(sub.get("submitted_by") or "")):
                raise VendorGovernanceError(
                    "self_review_forbidden",
                    "SoD 红线：独立复核人 reviewed_by 必须与提交人和裁决人均不相同",
                )
            if receipt_summary is None:
                raise VendorGovernanceError("admission_gate_unmet", "未绑定外部评测回执，禁止绿灯准入")
            if receipt_summary.get("verification_status") != "verified":
                reasons_txt = ", ".join(
                    list(receipt_summary.get("reject_reasons") or [])
                    + list(receipt_summary.get("unverified_reasons") or [])
                )
                raise VendorGovernanceError(
                    "admission_gate_unmet",
                    f"外部评测回执未达到 verified 状态（当前 {receipt_summary.get('verification_status')}：{reasons_txt}），禁止绿灯准入",
                )
            if receipt_summary.get("matched_benchmark_id") != sub.get("benchmark_id"):
                raise VendorGovernanceError(
                    "admission_gate_unmet",
                    "回执命中的冻结基准与提交声明的 benchmark_id 不一致，禁止绿灯准入",
                )
            bench_info = receipt_summary.get("benchmark") or {}
            metrics = receipt_summary.get("metrics") or {}
            if sub.get("bound_dataset_sha256") and bench_info.get("dataset_sha256") != sub.get("bound_dataset_sha256"):
                raise VendorGovernanceError("admission_gate_unmet", "回执 dataset_sha256 与提交冻结绑定不一致，禁止绿灯准入")
            if sub.get("bound_manifest_sha256") and bench_info.get("manifest_sha256") != sub.get("bound_manifest_sha256"):
                raise VendorGovernanceError("admission_gate_unmet", "回执 manifest_sha256 与提交冻结绑定不一致，禁止绿灯准入")
            if bench_info.get("split") != "blind":
                raise VendorGovernanceError("admission_gate_unmet", "非 blind 盲测集回执，禁止绿灯准入")
            if int(metrics.get("infra_error_count") or 0) > 0:
                raise VendorGovernanceError("admission_gate_unmet", "存在非零 infra_error，禁止绿灯准入")
            if int(metrics.get("redline_total") or 0) > 0:
                raise VendorGovernanceError("admission_gate_unmet", "存在业务红线违规，禁止绿灯准入")

        entry = {
            "decision": clean_dec,
            "reason": clean_reason,
            "adjudicator": clean_adj,
            "adjudicator_role": clean_role,
            "reviewed_by": clean_rev,
            "conditions": cond_list,
            "return_reasons": ret_list,
            "receipt_sha256": receipt_sha,
            "receipt_verification_status": (receipt_summary or {}).get("verification_status", ""),
            "decided_at": _now_iso(),
        }

        event_decision = "approved" if clean_dec == "admitted" else "rejected"
        ev_payload: dict[str, Any] = {
            "scope": "deliverable",
            "target": f"vendor:{sub['vendor_id']}:{sid}",
            "decision": event_decision,
            "actor_email": clean_adj,
            "comment": f"vendor_adjudication={clean_dec}; reviewed_by={clean_rev or 'none'}; reason={clean_reason[:120]}",
        }
        if receipt_sha:
            ev_payload["evidence_ref"] = f"external-receipt:{receipt_sha[:16]}"

        ha_repo = state_io.active_repo(Path(data_dir))
        if ha_repo is not None:
            try:
                def _ha_vendor_builder(
                    existing_events: list[dict[str, Any]],
                    _existing_doc: dict[str, Any] | None,
                    _existing_ver: int,
                    _ns_docs: list[dict[str, Any]],
                ) -> tuple[dict[str, Any], dict[str, Any]]:
                    ev_built = fde_events.build_validated_event_record(
                        existing_events,
                        eid,
                        "signoff.recorded",
                        ev_payload,
                        actor=clean_adj,
                    )
                    entry_copy = {**entry, "event_id": ev_built["event_id"]}
                    sub_copy = dict(sub)
                    sub_copy["status"] = clean_dec
                    sub_copy["adjudications"] = [*list(sub.get("adjudications") or []), entry_copy]
                    items_copy = list(items)
                    items_copy[target_idx] = sub_copy
                    return ev_built, {"schema_version": "1.0", "submissions": items_copy}

                _ev_rec, saved_doc = ha_repo.append_validated_event_with_document(
                    eid,
                    "vendor_submissions",
                    eid,
                    _ha_vendor_builder,
                    expected_version=sub_doc_ver,
                )
                sub = dict(saved_doc["submissions"][target_idx])
            except fde_events.EventLogError as exc:
                raise VendorGovernanceError(exc.code, f"写入主事件哈希链失败：{exc}") from exc
            except pg_schema.HaStorageError as exc:
                code = "version_conflict" if exc.code == "version_conflict" else "io_error"
                raise VendorGovernanceError(code, f"供应商裁决单事务落库失败并已原子回滚：{exc}") from exc
        else:
            # File-First：先备份 events.jsonl 快照再追加事件；若后续写 submissions.json 失败则原子回滚，杜绝状态分裂
            ev_log_path = fde_events.event_log_path(Path(data_dir), eid)
            prev_ev_bytes = ev_log_path.read_bytes() if ev_log_path.is_file() else None
            try:
                ev_rec = fde_events.append_event(
                    data_dir,
                    eid,
                    "signoff.recorded",
                    actor=clean_adj,
                    payload=ev_payload,
                )
            except fde_events.EventError as exc:
                raise VendorGovernanceError(exc.code, f"写入主事件哈希链失败：{exc}") from exc

            entry["event_id"] = ev_rec["event_id"]
            sub["status"] = clean_dec
            sub["adjudications"] = [*list(sub.get("adjudications") or []), entry]
            items[target_idx] = sub
            try:
                state_io.write_json_doc(
                    Path(data_dir),
                    namespace="vendor_submissions",
                    doc_key=eid,
                    engagement_id=eid,
                    file_path=_submissions_path(data_dir, eid),
                    payload={"schema_version": "1.0", "submissions": items},
                    expected_version=None,
                    file_writer=atomic_write_json,
                )
            except Exception:
                try:
                    if prev_ev_bytes is None:
                        ev_log_path.unlink(missing_ok=True)
                    else:
                        tmp_restore = ev_log_path.parent / f".restore-{ev_log_path.name}.tmp"
                        tmp_restore.write_bytes(prev_ev_bytes)
                        tmp_restore.replace(ev_log_path)
                except OSError as restore_exc:
                    _LOGGER.warning("回滚 File-First 供应商裁决事件账失败 eid=%s err=%s", eid, type(restore_exc).__name__)
                raise
    return sub


# ---------------------------------------------------------------------------
# 3. 独立供应商门禁评估与只读汇总（默认不改变旧项目 release_ready）
# ---------------------------------------------------------------------------
def evaluate_vendor_gate(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """评估独立 vendor_gate；读盘重算关联回执 SHA-256，损坏立即 fail-closed 判 corrupt。"""
    profile = load_operating_profile(data_dir, engagement_id)
    gate_required = bool(profile.get("vendor_gate_required", False))
    if profile.get("status") == "corrupt":
        return {
            "status": "corrupt",
            "operating_mode": profile["operating_mode"],
            "compliance_profile": profile["compliance_profile"],
            "vendor_gate_required": True,
            "vendor_admitted": False,
            "blockers": ["operating_profile_corrupt"],
            "trusted_benchmarks_count": 0,
            "submissions_count": 0,
            "admitted_count": 0,
            "conditional_count": 0,
            "returned_count": 0,
            "l3_acceptance": False,
            "dba_reviewed": False,
        }

    try:
        benchmarks = external_receipts.list_trusted_benchmarks(data_dir, engagement_id)
        submissions = _load_submissions_raw(data_dir, engagement_id)
    except (external_receipts.ExternalReceiptError, VendorGovernanceError) as exc:
        return {
            "status": "corrupt",
            "operating_mode": profile["operating_mode"],
            "compliance_profile": profile["compliance_profile"],
            "vendor_gate_required": gate_required,
            "vendor_admitted": False,
            "blockers": ["vendor_governance_corrupt"],
            "error": str(exc),
            "trusted_benchmarks_count": 0,
            "submissions_count": 0,
            "admitted_count": 0,
            "conditional_count": 0,
            "returned_count": 0,
            "l3_acceptance": False,
            "dba_reviewed": False,
        }

    admitted_valid = 0
    conditional_count = 0
    returned_count = 0
    corrupt_receipts: list[str] = []
    tampered_submissions: list[str] = []
    rejected_receipts = 0

    # 仅当存在 admitted 提交时加载主事件链做防篡改反向对账（防单改 submissions.json 伪造准入）
    approved_events_by_id: dict[str, dict[str, Any]] | None = None
    has_admitted_sub = any(str(sub.get("status") or "") == "admitted" for sub in submissions)
    if has_admitted_sub:
        try:
            ev_records = fde_events.load_events(Path(data_dir), engagement_id)
            approved_events_by_id = {
                str(rec.get("event_id") or ""): rec
                for rec in ev_records
                if rec.get("event_type") == "signoff.recorded"
                and isinstance(rec.get("payload"), Mapping)
                and rec["payload"].get("scope") == "deliverable"
                and rec["payload"].get("decision") == "approved"
            }
        except (fde_events.EventLogError, OSError, ValueError):
            tampered_submissions.append("event_log_corrupt")
            approved_events_by_id = {}

    for sub in submissions:
        st = str(sub.get("status") or "submitted")
        sha = str(sub.get("linked_receipt_sha256") or "")
        sub_cid = str(sub.get("candidate_id") or "")
        sub_id = str(sub.get("submission_id") or sha[:12])
        rec_sum: dict[str, Any] | None = None
        if sha:
            try:
                rec_sum = external_receipts.verify_external_receipt_integrity(
                    data_dir,
                    engagement_id,
                    sha,
                    candidate_id=sub_cid,
                )
                if rec_sum.get("verification_status") == "rejected":
                    rejected_receipts += 1
            except external_receipts.ExternalReceiptError:
                corrupt_receipts.append(sub_id)
                continue

        if st == "admitted":
            adjs = sub.get("adjudications") if isinstance(sub.get("adjudications"), list) else []
            last_adj = adjs[-1] if adjs and isinstance(adjs[-1], Mapping) else None
            ev_id = str((last_adj or {}).get("event_id") or "")
            expected_target = f"vendor:{sub.get('vendor_id')}:{sub.get('submission_id')}"
            matched_ev = (approved_events_by_id or {}).get(ev_id)
            ev_ok = (
                matched_ev is not None
                and isinstance(matched_ev.get("payload"), Mapping)
                and matched_ev["payload"].get("target") == expected_target
                and not _same_identity(
                    str(matched_ev["payload"].get("actor_email") or ""),
                    str(sub.get("submitted_by") or ""),
                )
            )
            bench_info = (rec_sum or {}).get("benchmark") or {}
            receipt_ok = (
                rec_sum is not None
                and rec_sum.get("verification_status") == "verified"
                and rec_sum.get("candidate_id") == sub_cid
                and rec_sum.get("matched_benchmark_id") == sub.get("benchmark_id")
                and (not sub.get("bound_dataset_sha256") or bench_info.get("dataset_sha256") == sub.get("bound_dataset_sha256"))
                and (not sub.get("bound_manifest_sha256") or bench_info.get("manifest_sha256") == sub.get("bound_manifest_sha256"))
            )
            sod_ok = (
                last_adj is not None
                and last_adj.get("decision") == "admitted"
                and bool(str(last_adj.get("reviewed_by") or "").strip())
                and not _same_identity(str(last_adj.get("adjudicator") or ""), str(sub.get("submitted_by") or ""))
                and not _same_identity(str(last_adj.get("reviewed_by") or ""), str(last_adj.get("adjudicator") or ""))
                and not _same_identity(str(last_adj.get("reviewed_by") or ""), str(sub.get("submitted_by") or ""))
            )
            if ev_ok and receipt_ok and sod_ok:
                admitted_valid += 1
            else:
                tampered_submissions.append(sub_id)
        if st == "conditional":
            conditional_count += 1
        elif st == "returned":
            returned_count += 1

    blockers: list[str] = []
    if corrupt_receipts:
        blockers.append("vendor_receipt_corrupt")
    if tampered_submissions:
        blockers.append("vendor_submission_tampered")
    if gate_required:
        if not benchmarks:
            blockers.append("vendor_benchmark_missing")
        if not submissions:
            blockers.append("vendor_submission_missing")
        if rejected_receipts > 0 and admitted_valid == 0:
            blockers.append("vendor_verdict_rejected")
        if admitted_valid == 0:
            blockers.append("vendor_admission_pending")

    is_corrupt = bool(corrupt_receipts or tampered_submissions)
    vendor_admitted = admitted_valid > 0 and not is_corrupt
    if is_corrupt:
        status = "corrupt"
    elif not gate_required and not submissions and not benchmarks:
        status = "not_required"
    elif vendor_admitted:
        status = "admitted"
    elif blockers:
        status = "blocked"
    else:
        status = "pending"

    return {
        "status": status,
        "operating_mode": profile["operating_mode"],
        "compliance_profile": profile["compliance_profile"],
        "vendor_gate_required": gate_required,
        "vendor_admitted": vendor_admitted,
        "blockers": blockers,
        "trusted_benchmarks_count": len(benchmarks),
        "submissions_count": len(submissions),
        "admitted_count": admitted_valid,
        "conditional_count": conditional_count,
        "returned_count": returned_count,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }


def summarize_vendor_governance(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """供 detail/HTTP/UI 消费的只读供应商治理完整投影（绝不含 task_catalog 或 PII）。"""
    profile = load_operating_profile(data_dir, engagement_id)
    gate = evaluate_vendor_gate(data_dir, engagement_id)
    try:
        benchmarks = external_receipts.list_trusted_benchmarks(data_dir, engagement_id)
    except external_receipts.ExternalReceiptError:
        benchmarks = []
    try:
        submissions = _load_submissions_raw(data_dir, engagement_id)
    except VendorGovernanceError:
        submissions = []
    return {
        "operating_profile": profile,
        "vendor_gate": gate,
        "trusted_benchmarks": benchmarks,
        "submissions": submissions,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }


__all__ = [
    "ADJUDICATION_DECISIONS",
    "ADJUDICATOR_ROLES",
    "COMPLIANCE_PROFILES",
    "OPERATING_MODES",
    "VendorGovernanceError",
    "adjudicate_submission",
    "bind_submission_receipt",
    "create_vendor_submission",
    "evaluate_vendor_gate",
    "list_vendor_submissions",
    "load_operating_profile",
    "save_operating_profile",
    "summarize_vendor_governance",
]
