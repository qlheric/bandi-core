"""D-004 10% 变更配额追踪与 D-019 真实度阶梯（L0→L6）派生模块（v0.4-b）。

设计边界：
1. **D-004 10% 变更配额**（`change-quota.json` + Portal CR 只读聚合）：
   - 默认基线点 = 当前 ARD 验收标准数（若自定义 `change-quota.json` 可显式配置 `baseline_points`
     与 `max_change_ratio`，缺省比例 `0.10`）；
   - 允许变更上限 `quota_limit = max(1, math.ceil(baseline_points * max_change_ratio))`；
   - 仅统计尚未被拒且属于范围变更的 CR（`status != "rejected"` 且 `risk_tier in ("normal", "high", "emergency")`
     或 `affected_ac_ids` 非空），并按 `renegotiated_at` 之后的 CR 计入当前周期；
   - 超出配额时 `exceeded=True`、`renegotiation_required=True`（D-004：用完必须重谈范围/工期/费用）；
   - 通过 `record_quota_renegotiation` 记录双方重谈签认并刷新基线后解除 `renegotiation_required`。
2. **D-019 真实度阶梯（L0→L6）只读派生**：
   - `L0`（单测/代码基线）：Engagement 存在且已有 ARD；
   - `L1`（脚本回放/证据）：存在有效（未作废）Evidence；
   - `L2`（合成真实项目/演练）：ARD 已锁定且至少存在 1 项有效门禁（Discovery/Capability/Handover/Data Opportunity）；
   - `L3`（历史脱敏回放 + 独立 DBA 复核）：**严守诚实口径**，仅当 `<engagement_dir>/l3-acceptance.json`
     显式验证 `l3_acceptance is True and dba_reviewed is True` 时才算达成（绝不拿合成或模拟数据冒充 L3）；
   - `L4`（只读影子）：须先过 L3 且 `shadow_gate_ready is True`（单独暴露 `shadow_ready_independent` 供参考）；
   - `L5`（受控真实交付）：须先过 L4 且 `canary_ready is True` 且客户 Go-Live 双签（`readiness.ready`）；
   - `L6`（常规生产）：须先过 L5 且 `operate_readiness is True` 且存在 `decision="continue"` 的 30/60/90d 复盘。
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from v2.portal import change_requests as portal_cr

from . import store
from .fs_lock import atomic_write_json, process_file_lock

DEFAULT_MAX_CHANGE_RATIO = 0.10
REALISM_LEVELS: tuple[tuple[str, str], ...] = (
    ("L0", "单测与需求基线"),
    ("L1", "脚本回放与证据登记"),
    ("L2", "合成真实项目与门禁演练"),
    ("L3", "历史脱敏回放与独立DBA复核"),
    ("L4", "只读影子运行"),
    ("L5", "受控真实交付与金丝雀放行"),
    ("L6", "常规生产运营与复盘"),
)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class QuotaRealismError(ValueError):
    """变更配额或真实度阶梯配置错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_utc_ts(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _check_eid(engagement_id: Any) -> str:
    text = str(engagement_id or "").strip() if isinstance(engagement_id, str) else ""
    if not text or not _SAFE_ID_RE.match(text) or ".." in text:
        raise QuotaRealismError("invalid", "engagement_id 非法")
    return text


def change_quota_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), _check_eid(engagement_id)) / "change-quota.json"


def _l3_acceptance_marker_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), _check_eid(engagement_id)) / "l3-acceptance.json"


def _load_quota_config(data_dir: Path, engagement_id: str) -> tuple[str, dict[str, Any] | None]:
    path = change_quota_path(Path(data_dir), engagement_id)
    if not path.is_file():
        return "default", None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("engagement_id") != engagement_id:
            raise ValueError("invalid change-quota.json")
        ratio = raw.get("max_change_ratio", DEFAULT_MAX_CHANGE_RATIO)
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not (0.01 <= float(ratio) <= 0.50):
            raise ValueError("invalid ratio")
        return "valid", raw
    except (OSError, ValueError):
        return "corrupt", None


def record_quota_renegotiation(
    data_dir: Path,
    engagement_id: str,
    *,
    baseline_points: int,
    approved_by: str,
    note: str,
    max_change_ratio: float = DEFAULT_MAX_CHANGE_RATIO,
) -> dict[str, Any]:
    """记录 D-004 范围重谈签认并刷新变更基线。"""
    eid = _check_eid(engagement_id)
    if isinstance(baseline_points, bool) or not isinstance(baseline_points, int) or baseline_points < 1 or baseline_points > 10000:
        raise QuotaRealismError("invalid", "baseline_points 必须是 1..10000 的整数")
    if isinstance(max_change_ratio, bool) or not isinstance(max_change_ratio, (int, float)) or not (0.01 <= float(max_change_ratio) <= 0.50):
        raise QuotaRealismError("invalid", "max_change_ratio 必须在 0.01..0.50 之间")
    clean_by = str(approved_by or "").strip()
    clean_note = str(note or "").strip()
    if not clean_by or len(clean_by) > 200:
        raise QuotaRealismError("invalid", "approved_by 不能为空且不超过 200 字符")
    if not clean_note or len(clean_note) > 1000:
        raise QuotaRealismError("invalid", "note 不能为空且不超过 1000 字符")

    path = change_quota_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise QuotaRealismError("not_found", f"Engagement 不存在：{eid}") from exc
        now = _now_iso()
        payload = {
            "engagement_id": eid,
            "baseline_points": baseline_points,
            "max_change_ratio": round(float(max_change_ratio), 4),
            "renegotiated_at": now,
            "approved_by": clean_by,
            "note": clean_note,
            "updated_at": now,
        }
        atomic_write_json(path, payload, ensure_ascii=False, indent=2)
    return payload


def evaluate_change_quota(
    data_dir: Path,
    engagement_id: str,
    *,
    ac_total: int = 0,
) -> dict[str, Any]:
    """只读评估 D-004 10% 变更配额消耗情况（损坏时 fail-closed 要求重谈）。"""
    try:
        eid = _check_eid(engagement_id)
    except QuotaRealismError:
        return {
            "status": "invalid",
            "baseline_points": 0,
            "max_change_ratio": DEFAULT_MAX_CHANGE_RATIO,
            "quota_limit": 0,
            "used_count": 0,
            "usage_ratio": 0.0,
            "exhausted": True,
            "exceeded": True,
            "renegotiation_required": True,
            "counted_cr_ids": [],
        }

    cfg_status, cfg = _load_quota_config(Path(data_dir), eid)
    if cfg_status == "corrupt":
        return {
            "status": "corrupt",
            "baseline_points": 0,
            "max_change_ratio": DEFAULT_MAX_CHANGE_RATIO,
            "quota_limit": 0,
            "used_count": 0,
            "usage_ratio": 1.0,
            "exhausted": True,
            "exceeded": True,
            "renegotiation_required": True,
            "counted_cr_ids": [],
            "error": "change_quota_corrupt",
        }

    ratio = float(cfg["max_change_ratio"]) if cfg else DEFAULT_MAX_CHANGE_RATIO
    baseline = int(cfg["baseline_points"]) if (cfg and isinstance(cfg.get("baseline_points"), int)) else max(int(ac_total or 0), 1)
    reneg_at = str(cfg.get("renegotiated_at") or "") if cfg else ""
    quota_limit = max(1, math.ceil(baseline * ratio))

    try:
        crs = portal_cr.list_change_requests(Path(data_dir), eid)
    except (portal_cr.ChangeRequestError, OSError, ValueError):
        return {
            "status": "corrupt",
            "baseline_points": baseline,
            "max_change_ratio": ratio,
            "quota_limit": quota_limit,
            "used_count": 0,
            "usage_ratio": 1.0,
            "exhausted": True,
            "exceeded": True,
            "renegotiation_required": True,
            "counted_cr_ids": [],
            "error": "cr_store_corrupt",
        }

    reneg_dt = _parse_utc_ts(reneg_at)
    counted: list[str] = []
    affected_acs: set[str] = set()
    for cr in crs:
        if cr.status == "rejected":
            continue
        if reneg_dt is not None:
            cr_dt = _parse_utc_ts(cr.created_at)
            if cr_dt is not None and cr_dt <= reneg_dt:
                continue
        elif reneg_at and str(cr.created_at or "") <= reneg_at:
            continue
        is_scope_change = (
            cr.risk_tier in ("normal", "high", "emergency")
            or bool(cr.affected_ac_ids)
        )
        if not is_scope_change:
            continue
        counted.append(cr.cr_id)
        for ac in cr.affected_ac_ids:
            if str(ac).strip():
                affected_acs.add(str(ac).strip())

    # 消耗点取 max(有效变更单数, 受影响 AC 去重数)；v0.7 P1-9：区分用尽（>=）与超限（>），用尽即须重谈（D-004）
    used = max(len(counted), len(affected_acs))
    usage_ratio = round(used / float(baseline), 4) if baseline > 0 else 0.0
    exhausted = used >= quota_limit
    exceeded = used > quota_limit
    status = "exceeded" if exceeded else ("exhausted" if exhausted else "ok")
    return {
        "status": status,
        "baseline_points": baseline,
        "max_change_ratio": ratio,
        "quota_limit": quota_limit,
        "used_count": used,
        "usage_ratio": usage_ratio,
        "exhausted": exhausted,
        "exceeded": exceeded,
        "renegotiation_required": exhausted,
        "counted_cr_ids": counted,
        "renegotiated_at": reneg_at,
        "approved_by": str(cfg.get("approved_by") or "") if cfg else "",
    }


def _check_real_l3_acceptance(data_dir: Path, engagement_id: str) -> tuple[bool, str]:
    """严守 L3 诚实口径：仅显式且完好的 l3-acceptance.json 确认 l3_acceptance=True & dba_reviewed=True。"""
    path = _l3_acceptance_marker_path(Path(data_dir), engagement_id)
    if not path.is_file():
        return False, "待外部脱敏真实回放与独立 DBA 复核（l3_acceptance=false）"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "l3-acceptance.json 损坏（fail-closed）"
    if (
        isinstance(raw, dict)
        and raw.get("engagement_id") == engagement_id
        and raw.get("l3_acceptance") is True
        and raw.get("dba_reviewed") is True
        and bool(str(raw.get("dba_reviewer") or "").strip())
    ):
        return True, f"独立 DBA({raw['dba_reviewer']})已签认脱敏历史回放"
    return False, "l3_acceptance 或 dba_reviewed 尚未签认为 true"


def derive_realism_ladder(
    data_dir: Path,
    engagement_id: str,
    *,
    ard: Mapping[str, Any] | None,
    evidence: list[dict[str, Any]],
    gates: Mapping[str, Any],
    readiness: Mapping[str, Any],
    shadow_summary: Mapping[str, Any] | None,
    data_opportunity: Mapping[str, Any] | None,
    value_operate: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """纯只读派生 D-019 真实度阶梯（L0→L6）；严禁跨越未达成的 L3 假绿。"""
    valid_ev = [
        e for e in evidence
        if not e.get("invalidated_by") and not e.get("stale_after_ard_revision")
    ]
    ard_present = ard is not None
    ard_locked = bool(ard and ard.get("status") == "locked")
    has_ready_gate = any(
        isinstance(gates.get(k), Mapping) and gates[k].get("status") == "ready"
        for k in ("discovery", "capability", "handover")
    ) or bool(data_opportunity and data_opportunity.get("ready_for_ard") is True)

    l3_ok, l3_note = _check_real_l3_acceptance(Path(data_dir), engagement_id)
    rollout = (shadow_summary or {}).get("rollout") if isinstance(shadow_summary, Mapping) else None
    shadow_ready = bool((shadow_summary or {}).get("shadow_gate_ready"))
    canary_ready = bool(isinstance(rollout, Mapping) and rollout.get("canary_ready"))
    go_live_ready = bool(readiness.get("ready"))
    operate_ready = bool(value_operate and value_operate.get("operate_readiness"))
    # v0.7 P1-9：L6 必须看最新一次运营复盘结论（后续出现 rollback/tune/回归失败即撤销 L6）
    latest_review = None
    if isinstance(value_operate, Mapping):
        if isinstance(value_operate.get("latest_review"), Mapping):
            latest_review = value_operate["latest_review"]
        elif isinstance(value_operate.get("reviews"), list) and value_operate["reviews"]:
            cand = value_operate["reviews"][-1]
            if isinstance(cand, Mapping):
                latest_review = cand
    has_continue_review = bool(
        latest_review
        and latest_review.get("decision") == "continue"
        and latest_review.get("regression_passed", True) is True
        and not latest_review.get("drift_detected", False)
    )

    checks: list[tuple[str, str, bool, str]] = [
        ("L0", REALISM_LEVELS[0][1], ard_present, "已建立 ARD 基线" if ard_present else "尚未创建 ARD"),
        ("L1", REALISM_LEVELS[1][1], ard_present and len(valid_ev) > 0, f"有效证据 {len(valid_ev)} 条" if valid_ev else "尚无有效 Evidence"),
        ("L2", REALISM_LEVELS[2][1], ard_locked and has_ready_gate, "ARD 已锁且具备有效演练/机会门禁" if (ard_locked and has_ready_gate) else "需锁定 ARD 并完成至少 1 项门禁或数据机会地图"),
        ("L3", REALISM_LEVELS[3][1], l3_ok, l3_note),
        ("L4", REALISM_LEVELS[4][1], shadow_ready, "ShadowRun 硬门已通过" if shadow_ready else "尚无合格 ShadowRun 批次"),
        ("L5", REALISM_LEVELS[5][1], canary_ready and go_live_ready, "金丝雀达标且客户 Go-Live 已双签" if (canary_ready and go_live_ready) else "需金丝雀达标且完成客户 Go-Live 双签"),
        ("L6", REALISM_LEVELS[6][1], operate_ready and has_continue_review, "Operate 就绪且完成 30/60/90d 复盘" if (operate_ready and has_continue_review) else "需 Operate 监控/回归就位并有 continue 复盘"),
    ]

    # 严格逐级累积：前面任一级未达成，后续级别不可跳级宣称 achieved
    steps: list[dict[str, Any]] = []
    chain_ok = True
    current_level = "NONE"
    next_level = "L0"
    next_blocker = ""
    for code, title, raw_ok, detail_note in checks:
        achieved = chain_ok and raw_ok
        if achieved:
            current_level = code
        elif chain_ok:
            next_level = code
            next_blocker = detail_note
            chain_ok = False
        steps.append(
            {
                "level": code,
                "title": title,
                "achieved": achieved,
                "condition_met": raw_ok,
                "note": detail_note,
            }
        )
    if chain_ok:
        next_level = "COMPLETED"
        next_blocker = ""

    return {
        "current_level": current_level,
        "next_level": next_level,
        "next_blocker": next_blocker,
        "l3_acceptance": l3_ok,
        "shadow_ready_independent": shadow_ready,
        "steps": steps,
    }


__all__ = [
    "DEFAULT_MAX_CHANGE_RATIO",
    "REALISM_LEVELS",
    "QuotaRealismError",
    "change_quota_path",
    "record_quota_renegotiation",
    "evaluate_change_quota",
    "derive_realism_ladder",
]
