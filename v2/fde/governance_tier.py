"""双规模自适应治理档位（v2.5.0 · solo_fast 四铁箍极速版 ↔ enterprise_strict 企业严控版）。

设计原则（落实方案 A「磐石 × 利刃」）：
1. **默认企业严控态（enterprise_strict）**：存量与新建项目无配置文件时默认返回 `enterprise_strict`，零回归；
2. **四条不可豁免铁箍（IRON_GUARDRAILS）**：无论切换至 `solo_fast` 还是 `enterprise_strict`，以下四条底线
   在内核硬编码锁死、任何请求企图关闭或豁免均直接 fail-closed 报错 `iron_guardrail_immutable`：
   - `data_level_fail_closed`（L2/L3 严禁公网外泄）
   - `zero_prod_ddl_dml`（生产/客户数据源只读，严禁写 SQL/DDL）
   - `evidence_sha_immutable`（所有证据/事件链带 SHA-256 与不可变哈希链）
   - `pii_secret_prewrite_scrub`（落盘前强制 PII/密钥/宿主机路径脱敏）
3. **小团队可精简的仪式层（relaxable_ceremonies）**：在 `solo_fast` 下允许隐藏复杂面板、简化三步向导流程
   与单人快速原型验证（同时在导出时诚实标注 `governance_tier="solo_fast"`，不冒充企业双人 L3 签认）。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping

from . import store
from .fs_lock import atomic_write_json, process_file_lock

SCHEMA_VERSION = "1.0"
TIER_FILENAME = "governance-tier.json"

VALID_MODES: tuple[str, ...] = ("solo_fast", "enterprise_strict")
DEFAULT_MODE = "enterprise_strict"

IRON_GUARDRAILS: tuple[str, ...] = (
    "data_level_fail_closed",
    "zero_prod_ddl_dml",
    "evidence_sha_immutable",
    "pii_secret_prewrite_scrub",
)

IRON_GUARDRAIL_LABELS: dict[str, str] = {
    "data_level_fail_closed": "L2/L3 数据密级断路（严禁明文出公网）",
    "zero_prod_ddl_dml": "只读工具沙箱（严禁写 SQL / DDL / 写命令）",
    "evidence_sha_immutable": "证据 SHA-256 与追加式哈希链防篡改",
    "pii_secret_prewrite_scrub": "落盘前强制 PII / 密钥 / 绝对路径脱敏",
}

MODE_PROFILES: dict[str, dict[str, Any]] = {
    "solo_fast": {
        "mode": "solo_fast",
        "label": "小团队极速交付（四铁箍精简版）",
        "tagline": "3 步闭环：选项目 → 拖文档/CSV 体检出证据 → 客户门户一键签收",
        "recommended_workflow_steps": [
            "1. 确认业务目标与只读边界（四铁箍自动兜底）",
            "2. 拖入文档或 CSV 跑 Docling / bandi-edge 生成脱敏 SHA-256 证据",
            "3. 发布客户门户预览并完成线上签收与离线归档",
        ],
        "relaxable_ceremonies": {
            "collapsed_enterprise_panels": True,
            "streamlined_wizard_default": True,
            "require_separate_release_board_meeting": False,
        },
    },
    "enterprise_strict": {
        "mode": "enterprise_strict",
        "label": "企业严控交付（全门禁双人四眼版）",
        "tagline": "完整 5 段推进、双人四眼 SoD 复核、供应商门禁与 ALCOA+ 离线合规包",
        "recommended_workflow_steps": [
            "1. 建项定级（L1/L2/L3）并登记 NDA/SOW 与客户 DRI",
            "2. 冻结 ARD 验收标准、挂载能力包与只读工具沙箱",
            "3. 运行评测/影子验证、双人四眼复核并归档 SHA-256 证据",
            "4. 发布客户门户双签、导出 ALCOA+ 离线合规包与交接包",
        ],
        "relaxable_ceremonies": {
            "collapsed_enterprise_panels": False,
            "streamlined_wizard_default": False,
            "require_separate_release_board_meeting": True,
        },
    },
}


class GovernanceTierError(ValueError):
    """治理档位校验或写入错误（含企图豁免四条铁箍的 fail-closed 拦截）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ha_repo(data_dir: Path) -> Any:
    from . import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir))


def _ensure_engagement(data_dir: Path, engagement_id: str) -> tuple[str, Path]:
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GovernanceTierError("invalid", str(exc)) from exc
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    repo = _ha_repo(data_dir)
    if repo is not None:
        try:
            store.load_engagement(Path(data_dir), eid)
        except (ValueError, KeyError):
            raise GovernanceTierError("not_found", f"Engagement 不存在：{eid}") from None
        return eid, eng_dir
    if not (eng_dir / "engagement.json").is_file():
        raise GovernanceTierError("not_found", f"Engagement 不存在：{eid}")
    return eid, eng_dir


def tier_path(data_dir: Path, engagement_id: str) -> Path:
    _, eng_dir = _ensure_engagement(data_dir, engagement_id)
    return eng_dir / TIER_FILENAME


def _build_view(
    *,
    engagement_id: str,
    mode: str,
    updated_at: str = "",
    updated_by: str = "",
    note: str = "",
    persisted: bool = False,
) -> dict[str, Any]:
    prof = MODE_PROFILES[mode]
    return {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": engagement_id,
        "mode": mode,
        "label": prof["label"],
        "tagline": prof["tagline"],
        "persisted": persisted,
        "updated_at": updated_at,
        "updated_by": updated_by,
        "note": note,
        "iron_guardrails": [
            {"id": gid, "label": IRON_GUARDRAIL_LABELS[gid], "enforced": True, "immutable": True}
            for gid in IRON_GUARDRAILS
        ],
        "recommended_workflow_steps": list(prof["recommended_workflow_steps"]),
        "relaxable_ceremonies": dict(prof["relaxable_ceremonies"]),
    }


def get_governance_tier(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """读取项目治理档位；无配置文件时默认返回 enterprise_strict。"""
    eid, eng_dir = _ensure_engagement(data_dir, engagement_id)
    repo = _ha_repo(data_dir)
    if repo is not None:
        raw = repo.get_document("governance_tier", eid)
        if raw is None:
            return _build_view(engagement_id=eid, mode=DEFAULT_MODE, persisted=False)
    else:
        fp = eng_dir / TIER_FILENAME
        if not fp.is_file():
            return _build_view(engagement_id=eid, mode=DEFAULT_MODE, persisted=False)
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise GovernanceTierError("corrupt", "governance-tier.json 解析失败") from exc
    if not isinstance(raw, dict):
        raise GovernanceTierError("corrupt", "governance-tier.json 必须是对象")
    mode = str(raw.get("mode") or "").strip()
    if mode not in VALID_MODES:
        raise GovernanceTierError("corrupt", f"governance-tier.json mode 非法：{mode!r}")
    return _build_view(
        engagement_id=eid,
        mode=mode,
        updated_at=str(raw.get("updated_at") or ""),
        updated_by=str(raw.get("updated_by") or ""),
        note=str(raw.get("note") or ""),
        persisted=True,
    )


def set_governance_tier(
    data_dir: Path,
    engagement_id: str,
    mode: str,
    *,
    updated_by: str,
    note: str = "",
    guardrail_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """原子切换项目治理档位；任何关闭四条铁箍的请求立即 fail-closed 拦截。"""
    eid, eng_dir = _ensure_engagement(data_dir, engagement_id)
    clean_mode = str(mode or "").strip()
    if clean_mode not in VALID_MODES:
        raise GovernanceTierError("invalid", f"mode 必须是 {VALID_MODES}")

    if guardrail_overrides is not None:
        if not isinstance(guardrail_overrides, Mapping):
            raise GovernanceTierError("invalid", "guardrail_overrides 必须是对象")
        for key, val in guardrail_overrides.items():
            if str(key).strip() in IRON_GUARDRAILS and val is not True:
                raise GovernanceTierError(
                    "iron_guardrail_immutable",
                    f"禁止关闭或豁免核心铁箍：{key}（solo_fast 与 enterprise_strict 均强制启用）",
                )

    actor = str(updated_by or "").strip()
    if not actor:
        raise GovernanceTierError("invalid", "updated_by 不能为空")
    clean_note = str(note or "").strip()[:300]
    now = _now_iso()
    record = {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "mode": clean_mode,
        "iron_guardrails": list(IRON_GUARDRAILS),
        "updated_at": now,
        "updated_by": actor,
        "note": clean_note,
    }
    repo = _ha_repo(data_dir)
    if repo is not None:
        repo.put_document("governance_tier", eid, eid, record)
    else:
        fp = eng_dir / TIER_FILENAME
        lock_fp = eng_dir / "governance-tier.lock"
        with process_file_lock(lock_fp):
            atomic_write_json(fp, record)
    return _build_view(
        engagement_id=eid,
        mode=clean_mode,
        updated_at=now,
        updated_by=actor,
        note=clean_note,
        persisted=True,
    )


__all__ = [
    "DEFAULT_MODE",
    "IRON_GUARDRAILS",
    "IRON_GUARDRAIL_LABELS",
    "MODE_PROFILES",
    "SCHEMA_VERSION",
    "TIER_FILENAME",
    "VALID_MODES",
    "GovernanceTierError",
    "get_governance_tier",
    "set_governance_tier",
    "tier_path",
]
