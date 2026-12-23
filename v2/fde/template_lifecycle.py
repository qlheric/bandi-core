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
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from . import template_catalog, template_store

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_PHONE_LIKE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_NEXT_LEVEL: dict[str, str] = {
    "pattern": "accelerator",
    "accelerator": "certified_solution",
}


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
    m = _SEMVER_RE.match(ver)
    if not m:
        raise TemplateLifecycleError("invalid", f"{label} 必须是标准 SemVer（如 0.2.0）")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _require_next_version(base_version: str, new_version: str) -> str:
    clean_new = _clean_str(new_version, "new_version", required=True, max_len=40)
    new_tuple = _parse_semver(clean_new, "new_version")
    base_match = _SEMVER_RE.match(base_version.strip())
    if base_match:
        base_tuple = (int(base_match.group(1)), int(base_match.group(2)), int(base_match.group(3)))
        if new_tuple <= base_tuple:
            raise TemplateLifecycleError(
                "version_not_incremented",
                f"新版本 {clean_new} 必须严格大于基线版本 {base_version}（不可变版本禁止回退或覆写）",
            )
    elif clean_new == base_version.strip():
        raise TemplateLifecycleError("version_not_incremented", "new_version 必须不同于 base_version")
    return clean_new


def _validate_anonymized_customer_ref(customer_ref: str) -> str:
    clean = _clean_str(customer_ref, "customer_ref", required=True, max_len=80)
    if "@" in clean or _PHONE_LIKE_RE.search(clean) or any(ch.isspace() for ch in clean):
        raise TemplateLifecycleError(
            "pii_in_customer_ref",
            "customer_ref 必须是脱敏匿名代号（如 cust-fin-01），严禁包含邮箱、手机号或空白字符",
        )
    return clean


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
    except template_store.TemplateStoreError as exc:
        raise TemplateLifecycleError(exc.code, str(exc)) from exc
    return {
        "template": payload,
        "saved": saved,
        "report": template_catalog.evaluate_template(payload),
    }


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
    """在不可变新版本上追加一条脱敏复用证据（绝不修改旧版、绝不自动更改 level）。"""
    base = _load_base(data_dir, template_id, base_version)
    next_ver = _require_next_version(str(base["version"]), new_version)
    clean_eid = _clean_str(engagement_id, "engagement_id", required=True, max_len=120)
    clean_cust = _validate_anonymized_customer_ref(customer_ref)
    clean_ev = _clean_str(evidence_ref, "evidence_ref", required=True, max_len=240)
    clean_ver_by = _clean_str(verified_by, "verified_by", required=True, max_len=200)
    clean_notes = _clean_str(notes, "notes", max_len=400)
    if not isinstance(success, bool):
        raise TemplateLifecycleError("invalid", "success 必须是布尔值")

    new_doc = copy.deepcopy(base)
    new_doc["version"] = next_ver
    new_doc["measured_at"] = _now_iso()
    reuses = list(new_doc.get("reuse_evidence") or [])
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
    base = _load_base(data_dir, template_id, base_version)
    next_ver = _require_next_version(str(base["version"]), new_version)

    additions = {
        "knowledge_refs": [_clean_str(x, "knowledge_refs[]", required=True, max_len=200) for x in (knowledge_refs or ())],
        "component_refs": [_clean_str(x, "component_refs[]", required=True, max_len=200) for x in (component_refs or ())],
        "lesson_refs": [_clean_str(x, "lesson_refs[]", required=True, max_len=200) for x in (lesson_refs or ())],
    }
    if sum(len(v) for v in additions.values()) == 0:
        raise TemplateLifecycleError("invalid", "至少需要提供一条产品回流引用（knowledge/component/lesson）")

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
) -> dict[str, Any]:
    """D-049 显式人工审批单步升格模板等级（契约硬门 + 独立复核禁自审 + 不可变新版本）。"""
    base = _load_base(data_dir, template_id, base_version)
    next_ver = _require_next_version(str(base["version"]), new_version)
    current_level = str(base["level"])
    clean_target = _clean_str(target_level, "target_level", required=True, max_len=40)
    expected_next = _NEXT_LEVEL.get(current_level)
    if expected_next is None or clean_target != expected_next:
        raise TemplateLifecycleError(
            "invalid_promotion_step",
            f"仅允许单步升格（{current_level} → {expected_next or '已达最高级'}），拒绝跳级或降级至 {clean_target}",
        )

    clean_actor = _clean_str(actor, "actor", required=True, max_len=200)
    clean_reviewer = _clean_str(reviewed_by, "reviewed_by", required=True, max_len=200)
    if clean_actor.lower() == clean_reviewer.lower():
        raise TemplateLifecycleError(
            "self_review_forbidden",
            "D-049 独立复核硬门：模板升格的 reviewed_by 不可等于发起人 actor（禁止自审）",
        )
    clean_reason = _clean_str(reason, "reason", max_len=400) or f"人审通过升格 {current_level} → {clean_target}"

    candidate = copy.deepcopy(base)
    candidate["version"] = next_ver
    candidate["level"] = clean_target
    candidate["measured_at"] = _now_iso()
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
        "reason": clean_reason,
        "promoted_at": _now_iso(),
    }
    return _save_new(data_dir, candidate)


__all__ = [
    "TemplateLifecycleError",
    "record_reuse_evidence",
    "record_product_feedback",
    "promote_template_level",
]
