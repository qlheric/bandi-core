"""从已完成 Engagement 一键脱敏提取 Template Catalog `pattern` 模板（v0.2-d / D-048 / D-049）。

安全与治理边界：
- 永远只产出 ``level="pattern"``（绝不自动认证或升格为 ``accelerator`` / ``certified_solution``）；
- 严格脱敏：
  - 绝不将客户名称、邮箱、NDA/SOW 引用或原始内部备注写入模板；
  - ``customer_ref`` 固定为 ``cust-<sha256(customer)[:10]>`` 匿名哈希引用；
  - 仅提取结构化抽象（ARD 非目标、AC 验证模式、SolutionManifest 定制层级与有效证据引用）；
- 产出严格通过 ``v2.fde.template_catalog.validate_template`` 校验，可选直接通过
  ``v2.fde.template_store.save_template`` 不可变入库。
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import api as fde_api
from . import template_catalog
from . import template_store

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


class TemplateExtractError(ValueError):
    """模板脱敏提取错误；``code`` 供 CLI 与 HTTP 路由稳定映射。"""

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
        raise TemplateExtractError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise TemplateExtractError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise TemplateExtractError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _anonymize_customer(customer: str) -> str:
    digest = hashlib.sha256(str(customer or "").strip().lower().encode("utf-8")).hexdigest()[:10]
    return f"cust-{digest}"


def build_pattern_template_from_engagement(
    data_dir: Path,
    engagement_id: str,
    *,
    template_id: str,
    name: str,
    owner: str,
    version: str = "0.1.0",
    verified_by: str = "fde@local",
    upgrade_policy: str = "SemVer 升级需走独立回归验证",
    deprecation_policy: str = "弃用前提前 30 天通知",
) -> dict[str, Any]:
    """从指定 Engagement 脱敏构造 `pattern` 级模板字典（只读，不落盘）。"""
    eid = _clean_str(engagement_id, "engagement_id", required=True, max_len=128)
    tid = _clean_str(template_id, "template_id", required=True, max_len=128)
    if not _SAFE_ID_RE.match(tid) or ".." in tid:
        raise TemplateExtractError("invalid", "template_id 必须是合法标识")
    clean_name = _clean_str(name, "name", required=True, max_len=200)
    clean_owner = _clean_str(owner, "owner", required=True, max_len=200)
    clean_ver = _clean_str(version or "0.1.0", "version", required=True, max_len=64)
    if not _SEMVER_RE.match(clean_ver):
        raise TemplateExtractError("invalid", "version 必须符合 SemVer（如 0.1.0）")
    clean_verifier = _clean_str(verified_by or "fde@local", "verified_by", required=True, max_len=200)

    try:
        detail = fde_api.engagement_detail(Path(data_dir), eid)
    except (KeyError, ValueError) as exc:
        raise TemplateExtractError("not_found", f"Engagement 不存在：{eid}") from exc

    eng = detail["engagement"]
    ard = detail.get("ard")
    manifest = detail.get("solution_manifest")
    valid_evidence = [e for e in (detail.get("evidence") or []) if not e.get("invalidated_by")]

    customer_ref = _anonymize_customer(str(eng.get("customer") or ""))
    # 收集脱敏局限性声明（绝不含客户名/邮箱）
    limitations: list[str] = [
        "仅从单次脱敏交付沉淀为 pattern，未经跨客户认证，不得直接对外承诺效果",
        f"源交付数据分级基线：{eng.get('data_level', 'L3')}，跨客户复用前需重新完成安全定级与脱敏核验",
    ]
    if isinstance(manifest, dict) and manifest.get("status") == "valid":
        tier = str(manifest.get("customization_tier") or "L0")
        if tier == "L3":
            limitations.append("源交付含 L3 Fork 定制，不承诺跟随班底核心升级")
    if isinstance(ard, dict):
        for ng in (ard.get("non_goals") or [])[:3]:
            text = str(ng or "").strip()
            # 过滤掉含客户原名的非目标，防止意外泄露
            cust_raw = str(eng.get("customer") or "").strip()
            if text and (not cust_raw or cust_raw.lower() not in text.lower()):
                entry = f"非目标边界：{text}"
                if entry not in limitations:
                    limitations.append(entry)

    # 收集产品回流引用（只放相对引用，不含客户敏感路径）
    knowledge_refs: list[str] = []
    component_refs: list[str] = []
    lesson_refs: list[str] = []
    if isinstance(ard, dict):
        knowledge_refs.append(f"ard:v{ard.get('version', 1)}:{len(ard.get('acceptance') or [])}-acs")
    if isinstance(manifest, dict) and manifest.get("status") == "valid":
        component_refs.append(
            f"manifest:{manifest.get('deliverable_kind', 'agent_app')}:{manifest.get('customization_tier', 'L0')}:v{manifest.get('version', '0.1.0')}"
        )
        for ext in manifest.get("extensions") or []:
            ext_name = str(ext.get("name") or "").strip()
            ext_ver = str(ext.get("version") or "").strip()
            if ext_name and ext_ver:
                ref = f"ext:{ext_name}@{ext_ver}"
                if ref not in component_refs:
                    component_refs.append(ref)
    if valid_evidence:
        lesson_refs.append(f"evidence-kinds:{','.join(sorted({str(e.get('kind') or '') for e in valid_evidence if e.get('kind')}))}")

    eval_ref = (
        f"engagement-evidence:{valid_evidence[0]['evidence_id']}"
        if valid_evidence
        else f"engagement-ard:v{(ard or {}).get('version', 0)}"
    )

    reuse_evidence: list[dict[str, Any]] = []
    if valid_evidence:
        reuse_evidence.append(
            {
                "engagement_id": f"anon-{hashlib.sha256(eid.encode('utf-8')).hexdigest()[:10]}",
                "customer_ref": customer_ref,
                "evidence_ref": eval_ref,
                "verified_by": clean_verifier,
                "success": bool(detail.get("readiness", {}).get("ready", False)),
                "notes": "extracted as desensitized pattern draft",
            }
        )

    template: dict[str, Any] = {
        "format_version": 1,
        "template_id": tid,
        "name": clean_name,
        "level": "pattern",  # D-049 硬约束：自动提取只能落 pattern，绝不自动升级
        "owner": clean_owner,
        "version": clean_ver,
        "measured_at": _now_iso(),
        "evaluation_ref": eval_ref,
        "upgrade_policy": _clean_str(upgrade_policy, "upgrade_policy", required=True),
        "deprecation_policy": _clean_str(deprecation_policy, "deprecation_policy", required=True),
        "limitations": limitations,
        "product_feedback": {
            "knowledge_refs": knowledge_refs,
            "component_refs": component_refs,
            "lesson_refs": lesson_refs,
        },
        "reuse_evidence": reuse_evidence,
    }
    try:
        template_catalog.validate_template(template)
    except template_catalog.TemplateCatalogError as exc:
        raise TemplateExtractError("invalid", f"提取模板校验失败：{exc}") from exc
    return template


def extract_and_save_pattern_template(
    data_dir: Path,
    engagement_id: str,
    *,
    template_id: str,
    name: str,
    owner: str,
    version: str = "0.1.0",
    verified_by: str = "fde@local",
) -> dict[str, Any]:
    """脱敏提取并不可变写入 Template Catalog（同版本冲突返回 version_conflict）。"""
    template = build_pattern_template_from_engagement(
        data_dir,
        engagement_id,
        template_id=template_id,
        name=name,
        owner=owner,
        version=version,
        verified_by=verified_by,
    )
    try:
        saved = template_store.save_template(Path(data_dir), template)
    except template_store.TemplateStoreError as exc:
        raise TemplateExtractError(exc.code, str(exc)) from exc
    return {"template": template, "saved": saved}


__all__ = [
    "TemplateExtractError",
    "build_pattern_template_from_engagement",
    "extract_and_save_pattern_template",
]
