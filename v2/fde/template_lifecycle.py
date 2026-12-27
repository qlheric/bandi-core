"""模板复用记账、产品回流挂接与显式人审升格闭环（v0.9 · D-048 / D-049）。

设计纪律：
1. **不可变版本存储**：严格经由 `v2/fde/template_store.py` 读写，**绝不覆写既有版本**；
   所有复用记账、回流挂接与等级升格一律派生递增的新 SemVer 不可变版本；
2. **脱敏防泄露**：复用记录的 `customer_ref` 必须是匿名客户代号（严禁含邮箱 `@`、
   疑似手机号或原始敏感标示），防止跨客户模板库泄露真实客户身份；
3. **绝不自动认证/自动升格（D-049）**：
   - `record_reuse_evidence` 与 `record_product_feedback` 永远保持原 `level` 不变；
   - `promote_template_level` 只允许单步升格（`pattern → accelerator` 或
     `accelerator → certified_solution`），必须满足：
     ① 目标级别通过 `template_catalog.evaluate_template` 硬门（`eligible == True`）；
     ② 显式独立复核人（`reviewed_by != actor`，禁自审）；
     ③ 写明人工升格审批记录（`promotion_record`）并落盘为新不可变版本。
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from . import state_io, template_catalog, template_store
from .fs_lock import atomic_write_json

# v1.0.0 GA：严格 SemVer（禁止前导零与超大整数）
_SEMVER_RE = re.compile(r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$")
# 匿名客户代号严格白名单（NFKC + 小写后匹配，禁止邮箱、空白、长数字串）
_CUSTOMER_REF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,40}$")
_EMAIL_LIKE_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_PHONE_LIKE_RE = re.compile(r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_CN_ID_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_NEXT_LEVEL: dict[str, str] = {
    "pattern": "accelerator",
    "accelerator": "certified_solution",
}
_KNOWN_LEVELS: frozenset[str] = frozenset({"pattern", "accelerator", "certified_solution"})


class TemplateLifecycleError(ValueError):
    """模板复用记账、回流或人审升格错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 240) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise TemplateLifecycleError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise TemplateLifecycleError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise TemplateLifecycleError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _parse_semver(ver: str, label: str) -> tuple[int, int, int]:
    clean = str(ver or "").strip()
    m = _SEMVER_RE.match(clean)
    if not m:
        raise TemplateLifecycleError("invalid", f"{label} 必须是严格 SemVer（无前导零，如 0.2.0）")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _normalize_identity(raw: str) -> str:
    """NFKC 规范化 + 去全部空白 + 小写折叠，防全角/空格绕过自审比对。"""
    nfkc = unicodedata.normalize("NFKC", str(raw or ""))
    return "".join(ch for ch in nfkc if not ch.isspace()).lower()


def _same_actor_identity(actor: str, reviewer: str) -> bool:
    norm_a = _normalize_identity(actor)
    norm_r = _normalize_identity(reviewer)
    if not norm_a or not norm_r:
        return True
    if norm_a == norm_r:
        return True
    # 若一方带域名邮箱、另一方仅写本地别名，且本地别名相同则视作疑似同人
    a_local = norm_a.split("@", 1)[0]
    r_local = norm_r.split("@", 1)[0]
    if ("@" in norm_a) != ("@" in norm_r) and a_local == r_local:
        return True
    return False


def _reject_obvious_pii(text: str, label: str) -> str:
    if not text:
        return text
    norm = unicodedata.normalize("NFKC", text)
    if _EMAIL_LIKE_RE.search(norm) or _PHONE_LIKE_RE.search(norm) or _CN_ID_RE.search(norm):
        raise TemplateLifecycleError(
            "pii_in_text",
            f"{label} 疑似包含真实邮箱、手机号或身份证号，禁止写入跨客户不可变模板",
        )
    return text


def _validate_anonymized_customer_ref(customer_ref: str) -> str:
    clean = _clean_str(customer_ref, "customer_ref", required=True, max_len=80)
    norm = unicodedata.normalize("NFKC", clean).lower()
    if not _CUSTOMER_REF_RE.match(norm):
        raise TemplateLifecycleError(
            "pii_in_customer_ref",
            "customer_ref 必须符合匿名代号白名单 ^[a-z0-9][a-z0-9_-]{2,40}$（如 cust-fin-01），严禁含邮箱/空格/敏感标识",
        )
    digits_only = "".join(ch for ch in norm if ch.isdigit())
    if len(digits_only) >= 8:
        raise TemplateLifecycleError(
            "pii_in_customer_ref",
            "customer_ref 含过长连续/累计数字（疑似手机号或证件号），禁止写入跨客户模板",
        )
    return norm


def _require_next_version_locked(
    data_dir: Path,
    template_id: str,
    base_version: str,
    new_version: str,
) -> str:
    """在存储锁内校验严格 SemVer、基线为最新版本（防分叉丢更新）且新版本单调递增。"""
    clean_base = _clean_str(base_version, "base_version", required=True, max_len=40)
    clean_new = _clean_str(new_version, "new_version", required=True, max_len=40)
    base_tuple = _parse_semver(clean_base, "base_version")
    new_tuple = _parse_semver(clean_new, "new_version")
    if new_tuple <= base_tuple:
        raise TemplateLifecycleError(
            "version_not_incremented",
            f"新版本 {clean_new} 必须严格大于基线版本 {clean_base}（不可变版本禁止回退或覆写）",
        )
    try:
        all_items = template_store.list_templates(Path(data_dir))
    except template_store.TemplateStoreError as exc:
        raise TemplateLifecycleError(exc.code, str(exc)) from exc
    same_id_versions: list[tuple[tuple[int, int, int], str]] = []
    for item in all_items:
        if item.get("template_id") == template_id:
            v_str = str(item.get("version") or "")
            same_id_versions.append((_parse_semver(v_str, "stored_version"), v_str))
    if same_id_versions:
        max_tuple, max_ver = max(same_id_versions, key=lambda pair: pair[0])
        if base_tuple != max_tuple:
            raise TemplateLifecycleError(
                "version_fork_forbidden",
                f"基线版本 {clean_base} 不是模板 {template_id} 的最新版本 {max_ver}，禁止从旧版分叉写盘",
            )
        if new_tuple <= max_tuple:
            raise TemplateLifecycleError(
                "version_not_incremented",
                f"新版本 {clean_new} 必须严格大于当前最高版本 {max_ver}",
            )
    return clean_new


def _load_base(data_dir: Path, template_id: str, base_version: str) -> dict[str, Any]:
    tid = _clean_str(template_id, "template_id", required=True, max_len=120)
    bver = _clean_str(base_version, "base_version", required=True, max_len=40)
    try:
        return copy.deepcopy(template_store.get_template(Path(data_dir), tid, bver))
    except template_store.TemplateStoreError as exc:
        raise TemplateLifecycleError(exc.code, str(exc)) from exc


def _save_new(data_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        saved = template_store.save_template(Path(data_dir), payload)
        persisted = template_store.get_template(
            Path(data_dir),
            str(saved["template_id"]),
            str(saved["version"]),
        )
    except template_store.TemplateStoreError as exc:
        raise TemplateLifecycleError(exc.code, str(exc)) from exc
    return {
        "template": persisted,
        "saved": saved,
        "report": template_catalog.evaluate_template(persisted),
    }


def _review_attestation_path(data_dir: Path, template_id: str, base_version: str, target_level: str) -> Path:
    key = hashlib.sha256(f"{template_id}@{base_version}->{target_level}".encode("utf-8")).hexdigest()
    return template_store.store_root(Path(data_dir)) / "reviews" / f"{key}.json"


def record_promotion_review(
    data_dir: Path,
    *,
    template_id: str,
    base_version: str,
    target_level: str,
    reviewer: str,
    decision: str = "approved",
    note: str = "",
) -> dict[str, Any]:
    """D-049 两阶段独立复核签认：由独立复核人凭自身认证身份提前写下审批凭证，供升格核验。"""
    tid = _clean_str(template_id, "template_id", required=True, max_len=120)
    bver = _clean_str(base_version, "base_version", required=True, max_len=40)
    _parse_semver(bver, "base_version")
    clean_target = _clean_str(target_level, "target_level", required=True, max_len=40)
    clean_reviewer = _clean_str(reviewer, "reviewer", required=True, max_len=200)
    clean_decision = _clean_str(decision, "decision", required=True, max_len=32).lower()
    if clean_decision not in ("approved", "rejected"):
        raise TemplateLifecycleError("invalid", "decision 必须是 approved 或 rejected")
    clean_note = _reject_obvious_pii(_clean_str(note, "note", max_len=400), "note")

    with template_store._store_lock(template_store.store_root(Path(data_dir))):
        base = _load_base(data_dir, tid, bver)
        current_level = str(base.get("level") or "")
        expected_next = _NEXT_LEVEL.get(current_level)
        if expected_next is None or clean_target != expected_next:
            raise TemplateLifecycleError(
                "invalid_promotion_step",
                f"仅允许为合法单步升格（{current_level} → {expected_next or '已达最高级'}）记录独立复核",
            )
        review_doc = {
            "template_id": tid,
            "base_version": bver,
            "from_level": current_level,
            "target_level": clean_target,
            "reviewer": clean_reviewer,
            "decision": clean_decision,
            "note": clean_note,
            "reviewed_at": _now_iso(),
        }
        path = _review_attestation_path(data_dir, tid, bver, clean_target)
        review_key = path.stem
        raw_bytes = (
            json.dumps(review_doc, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        digest = state_io.write_raw_bytes_doc(
            Path(data_dir),
            namespace="template_promotion_review",
            doc_key=review_key,
            engagement_id=state_io.GLOBAL_SCOPE_EID,
            file_path=path,
            raw_bytes=raw_bytes,
        )
    return {**review_doc, "attestation_sha256": digest}


def record_reuse_evidence(
    data_dir: Path,
    *,
    template_id: str,
    base_version: str,
    new_version: str,
    engagement_id: str,
    customer_ref: str,
    success: bool,
    evidence_ref: str,
    verified_by: str,
    notes: str = "",
) -> dict[str, Any]:
    """在不可变新版本上追加一条脱敏复用证据（绝不修改旧版、绝不自动更改 level、禁重复证据刷数）。"""
    tid = _clean_str(template_id, "template_id", required=True, max_len=120)
    clean_eid = _clean_str(engagement_id, "engagement_id", required=True, max_len=120)
    clean_cust = _validate_anonymized_customer_ref(customer_ref)
    clean_ev = _clean_str(evidence_ref, "evidence_ref", required=True, max_len=240)
    clean_ver_by = _clean_str(verified_by, "verified_by", required=True, max_len=200)
    clean_notes = _reject_obvious_pii(_clean_str(notes, "notes", max_len=400), "notes")
    if not isinstance(success, bool):
        raise TemplateLifecycleError("invalid", "success 必须是布尔值")

    with template_store._store_lock(template_store.store_root(Path(data_dir))):
        base = _load_base(data_dir, tid, base_version)
        next_ver = _require_next_version_locked(data_dir, tid, str(base["version"]), new_version)
        reuses = list(base.get("reuse_evidence") or [])
        for existing in reuses:
            if (
                isinstance(existing, dict)
                and str(existing.get("engagement_id") or "").strip() == clean_eid
                and str(existing.get("evidence_ref") or "").strip() == clean_ev
            ):
                raise TemplateLifecycleError(
                    "duplicate_reuse_evidence",
                    f"同一项目 {clean_eid} 的证据 {clean_ev} 已登记，禁止重复刷取不同客户复用计数",
                )
        new_doc = copy.deepcopy(base)
        new_doc["version"] = next_ver
        new_doc["measured_at"] = _now_iso()
        reuses.append(
            {
                "engagement_id": clean_eid,
                "customer_ref": clean_cust,
                "success": success,
                "evidence_ref": clean_ev,
                "verified_by": clean_ver_by,
                "notes": clean_notes,
            }
        )
        new_doc["reuse_evidence"] = reuses
        return _save_new(data_dir, new_doc)


def _clean_ref_list(raw: Any, label: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
        raise TemplateLifecycleError("invalid", f"{label} 必须是字符串数组")
    return [_clean_str(x, f"{label}[]", required=True, max_len=200) for x in raw]


def record_product_feedback(
    data_dir: Path,
    *,
    template_id: str,
    base_version: str,
    new_version: str,
    knowledge_refs: Sequence[str] = (),
    component_refs: Sequence[str] = (),
    lesson_refs: Sequence[str] = (),
) -> dict[str, Any]:
    """在不可变新版本上追加产品回流引用（knowledge/component/lesson），不自动改 level。"""
    tid = _clean_str(template_id, "template_id", required=True, max_len=120)
    additions = {
        "knowledge_refs": _clean_ref_list(knowledge_refs, "knowledge_refs"),
        "component_refs": _clean_ref_list(component_refs, "component_refs"),
        "lesson_refs": _clean_ref_list(lesson_refs, "lesson_refs"),
    }
    if sum(len(v) for v in additions.values()) == 0:
        raise TemplateLifecycleError("invalid", "至少需要提供一条产品回流引用（knowledge/component/lesson）")

    with template_store._store_lock(template_store.store_root(Path(data_dir))):
        base = _load_base(data_dir, tid, base_version)
        next_ver = _require_next_version_locked(data_dir, tid, str(base["version"]), new_version)
        new_doc = copy.deepcopy(base)
        new_doc["version"] = next_ver
        new_doc["measured_at"] = _now_iso()
        fb = copy.deepcopy(new_doc.get("product_feedback") or {"knowledge_refs": [], "component_refs": [], "lesson_refs": []})
        for key, vals in additions.items():
            existing = list(fb.get(key) or [])
            for v in vals:
                if v in existing:
                    raise TemplateLifecycleError("duplicate_feedback_ref", f"{key} 已存在重复引用：{v}")
                existing.append(v)
            fb[key] = existing
        new_doc["product_feedback"] = fb
        return _save_new(data_dir, new_doc)


def promote_template_level(
    data_dir: Path,
    *,
    template_id: str,
    base_version: str,
    new_version: str,
    target_level: str,
    actor: str,
    reviewed_by: str,
    reason: str = "",
    require_verified_review: bool = False,
) -> dict[str, Any]:
    """D-049 显式人工审批单步升格模板等级（契约硬门 + 独立复核禁自审 + 不可变新版本）。"""
    tid = _clean_str(template_id, "template_id", required=True, max_len=120)
    clean_target = _clean_str(target_level, "target_level", required=True, max_len=40)
    clean_actor = _clean_str(actor, "actor", required=True, max_len=200)
    clean_reviewer = _clean_str(reviewed_by, "reviewed_by", required=True, max_len=200)
    if _same_actor_identity(clean_actor, clean_reviewer):
        raise TemplateLifecycleError(
            "self_review_forbidden",
            "D-049 独立复核硬门：模板升格的 reviewed_by 不可等于发起人 actor（禁止自审及空白/全角别名绕过）",
        )
    clean_reason = _reject_obvious_pii(_clean_str(reason, "reason", max_len=400), "reason")

    with template_store._store_lock(template_store.store_root(Path(data_dir))):
        base = _load_base(data_dir, tid, base_version)
        next_ver = _require_next_version_locked(data_dir, tid, str(base["version"]), new_version)
        current_level = str(base.get("level") or "")
        if current_level not in _KNOWN_LEVELS:
            raise TemplateLifecycleError(
                "invalid_promotion_step",
                f"基线模板等级非法（{current_level!r}），拒绝升格",
            )
        expected_next = _NEXT_LEVEL.get(current_level)
        if expected_next is None:
            raise TemplateLifecycleError(
                "invalid_promotion_step",
                f"模板已处于最高等级 {current_level}，不可继续升格至 {clean_target}",
            )
        if clean_target != expected_next:
            raise TemplateLifecycleError(
                "invalid_promotion_step",
                f"仅允许单步升格（{current_level} → {expected_next}），拒绝跳级或降级至 {clean_target}",
            )

        # 检查是否存在已落盘的独立复核签认凭证（两阶段强绑定模式 vs 发起人登记模式）
        att_path = _review_attestation_path(data_dir, tid, str(base["version"]), clean_target)
        attestation_mode = "lead_recorded_independent_ref"
        attestation_sha = ""
        try:
            raw_att = state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="template_promotion_review",
                doc_key=att_path.stem,
                file_path=att_path,
            )
        except state_io.StateIoError as exc:
            raise TemplateLifecycleError("corrupt", "独立复核审批凭证损坏") from exc
        if raw_att is not None:
            try:
                att = json.loads(raw_att.decode("utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise TemplateLifecycleError("corrupt", "独立复核审批凭证损坏") from exc
            if (
                att.get("decision") == "approved"
                and att.get("template_id") == tid
                and att.get("base_version") == str(base["version"])
                and att.get("target_level") == clean_target
                and _normalize_identity(str(att.get("reviewer") or "")) == _normalize_identity(clean_reviewer)
                and not _same_actor_identity(clean_actor, str(att.get("reviewer") or ""))
            ):
                attestation_mode = "verified_two_party"
                attestation_sha = hashlib.sha256(raw_att).hexdigest()
            elif require_verified_review:
                raise TemplateLifecycleError(
                    "review_attestation_required",
                    "独立复核签认凭证与当前升格请求不匹配或未批准",
                )
        elif require_verified_review:
            raise TemplateLifecycleError(
                "review_attestation_required",
                "当前启用严格两阶段复核，需由独立复核人先提交审批签认（record_promotion_review）",
            )

        now = _now_iso()
        candidate = copy.deepcopy(base)
        candidate["version"] = next_ver
        candidate["level"] = clean_target
        candidate["measured_at"] = now
        report = template_catalog.evaluate_template(candidate)
        if not report["eligible"]:
            raise TemplateLifecycleError(
                "promotion_blocked",
                f"模板未满足 {clean_target} 契约升格门禁：{'; '.join(report['blocked_reasons'])}",
            )

        candidate["promotion_record"] = {
            "from_level": current_level,
            "to_level": clean_target,
            "base_version": str(base["version"]),
            "promoted_by": clean_actor,
            "reviewed_by": clean_reviewer,
            "review_attestation_mode": attestation_mode,
            **({"review_attestation_sha256": attestation_sha} if attestation_sha else {}),
            "reason": clean_reason or f"人审通过升格 {current_level} → {clean_target}",
            "promoted_at": now,
            "report_snapshot": {
                "successful_reuses": report["successful_reuses"],
                "distinct_customers": list(report["distinct_customers"]),
                "feedback_ref_count": report["feedback_ref_count"],
            },
        }
        return _save_new(data_dir, candidate)


__all__ = [
    "TemplateLifecycleError",
    "record_promotion_review",
    "record_reuse_evidence",
    "record_product_feedback",
    "promote_template_level",
]
