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
import logging
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
import unicodedata

from v2.portal import change_requests as portal_cr

from . import events as fde_events
from . import pg_schema
from . import state_io
from . import store
from .fs_lock import atomic_write_json, process_file_lock

_LOGGER = logging.getLogger(__name__)

DEFAULT_MAX_CHANGE_RATIO = 0.10
L3_SCHEMA_VERSION = "2.0"
L3_REVIEW_TRACKS: tuple[str, ...] = ("db_replay", "domain_replay")
L3_DB_REVIEWER_ROLES: frozenset[str] = frozenset({"independent_dba"})
L3_DOMAIN_REVIEWER_ROLES: frozenset[str] = frozenset(
    {"independent_qa", "independent_architect", "independent_domain_reviewer"}
)
L3_APPROVER_ROLES: frozenset[str] = frozenset({"fde_lead", "tenant_admin"})
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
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
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="change_quota",
            doc_key=engagement_id,
            file_path=path,
        )
        if raw is None:
            return "default", None
        if raw.get("engagement_id") != engagement_id:
            raise ValueError("invalid change-quota.json")
        ratio = raw.get("max_change_ratio", DEFAULT_MAX_CHANGE_RATIO)
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not (0.01 <= float(ratio) <= 0.50):
            raise ValueError("invalid ratio")
        return "valid", raw
    except (OSError, ValueError, state_io.StateIoError):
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
        state_io.write_json_doc(
            Path(data_dir),
            namespace="change_quota",
            doc_key=eid,
            engagement_id=eid,
            file_path=path,
            payload=payload,
            ensure_ascii=False,
            indent=2,
        )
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


def _clean_l3_str(value: Any, label: str, *, required: bool = True, max_len: int = 240) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise QuotaRealismError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise QuotaRealismError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise QuotaRealismError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _require_l3_sha256(value: Any, label: str) -> str:
    text = _clean_l3_str(value, label, required=True, max_len=64).lower()
    if not _SHA256_HEX_RE.match(text):
        raise QuotaRealismError("invalid", f"{label} 必须是 64 位小写十六进制 SHA-256")
    return text


def record_l3_acceptance(
    data_dir: Path,
    engagement_id: str,
    *,
    review_track: str,
    replay_evidence_id: str,
    replay_evidence_sha256: str,
    replay_dataset_sha256: str,
    submitted_by: str,
    reviewer: str,
    reviewer_role: str,
    approved_by: str,
    approved_by_role: str = "fde_lead",
    note: str = "",
    sanitization_verified: bool = False,
) -> dict[str, Any]:
    """登记带 SoD 职责分离、证据 SHA-256 绑定与主事件链镜像的 L3 独立复核签认（绝不自动改绿）。"""
    eid = _check_eid(engagement_id)
    track = _clean_l3_str(review_track, "review_track", max_len=32).lower()
    if track not in L3_REVIEW_TRACKS:
        raise QuotaRealismError("invalid", f"review_track 必须是 {L3_REVIEW_TRACKS}")

    clean_rev_role = _clean_l3_str(reviewer_role, "reviewer_role", max_len=40).lower()
    if track == "db_replay":
        if clean_rev_role not in L3_DB_REVIEWER_ROLES:
            raise QuotaRealismError("invalid", f"db_replay 轨道的 reviewer_role 必须是 {sorted(L3_DB_REVIEWER_ROLES)}")
    else:
        if clean_rev_role not in L3_DOMAIN_REVIEWER_ROLES:
            raise QuotaRealismError(
                "invalid",
                f"domain_replay 轨道的 reviewer_role 必须是 {sorted(L3_DOMAIN_REVIEWER_ROLES)}",
            )

    clean_app_role = _clean_l3_str(approved_by_role, "approved_by_role", max_len=32).lower()
    if clean_app_role not in L3_APPROVER_ROLES:
        raise QuotaRealismError(
            "forbidden",
            f"权限不足：仅 {sorted(L3_APPROVER_ROLES)} 可登记 L3 独立复核签认（当前 {clean_app_role}）",
        )

    if sanitization_verified is not True:
        raise QuotaRealismError(
            "sanitization_required",
            "登记 L3 必须显式确认 sanitization_verified=true（已完成历史数据脱敏且零原始 PII）",
        )

    try:
        ev_id = store.validate_safe_id(replay_evidence_id, "replay_evidence_id")
    except ValueError as exc:
        raise QuotaRealismError("invalid", str(exc)) from exc
    ev_sha = _require_l3_sha256(replay_evidence_sha256, "replay_evidence_sha256")
    ds_sha = _require_l3_sha256(replay_dataset_sha256, "replay_dataset_sha256")
    clean_sub = _clean_l3_str(submitted_by, "submitted_by", max_len=120)
    clean_rev = _clean_l3_str(reviewer, "reviewer", max_len=120)
    clean_app = _clean_l3_str(approved_by, "approved_by", max_len=120)
    clean_note = _clean_l3_str(note, "note", required=True, max_len=500)

    # SoD 硬红线：独立复核人不得与提交人或签认负责人为同一人（NFKC + 邮箱本地别名归一化）
    if _same_identity(clean_rev, clean_sub):
        raise QuotaRealismError("self_review_forbidden", "SoD 红线：独立复核人 reviewer 不得与回放提交人 submitted_by 相同")
    if _same_identity(clean_rev, clean_app):
        raise QuotaRealismError("self_review_forbidden", "SoD 红线：独立复核人 reviewer 不得与签认人 approved_by 相同")

    root = Path(data_dir)
    path = _l3_acceptance_marker_path(root, eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            eng = store.load_engagement(root, eid)
        except ValueError as exc:
            raise QuotaRealismError("not_found", f"Engagement 不存在：{eid}") from exc
        if str(eng.stage or "").strip().lower() == "draft":
            raise QuotaRealismError("l3_prerequisite_unmet", "draft 未激活项目禁止登记 L3 签认")

        ard_versions: list[int] = []
        ha_repo = state_io.active_repo(root)
        if ha_repo is not None:
            for _dk, doc in ha_repo.list_documents("ard", engagement_id=eid, skip_corrupt=False):
                ver_v = doc.get("version")
                if isinstance(ver_v, int) and not isinstance(ver_v, bool) and ver_v > 0:
                    ard_versions.append(ver_v)
        else:
            eng_dir = store.engagement_dir(root, eid)
            for p in eng_dir.glob("ard-v*.json"):
                m = re.fullmatch(r"ard-v(\d+)\.json", p.name)
                if m:
                    ard_versions.append(int(m.group(1)))
        if not ard_versions:
            raise QuotaRealismError("ard_not_locked", "ARD 必须处于 locked 状态方可登记 L3 签认")
        try:
            ard = store.load_ard(root, eid, max(ard_versions))
        except ValueError as exc:
            raise QuotaRealismError("corrupt", f"最新 ARD 损坏：{exc}") from exc
        if str(ard.status or "").strip().lower() != "locked":
            raise QuotaRealismError("ard_not_locked", "ARD 必须处于 locked 状态方可登记 L3 签认")

        try:
            matched_ev = store.load_evidence(root, eid, ev_id)
        except ValueError as exc:
            raise QuotaRealismError("not_found", f"绑定的回放证据不存在：{ev_id}") from exc
        if str(matched_ev.invalidated_by or "").strip():
            raise QuotaRealismError("l3_prerequisite_unmet", f"绑定的回放证据 {ev_id} 已作废，禁止用于 L3 签认")
        actual_ev_sha = str(matched_ev.sha256 or "").strip().lower()
        if not actual_ev_sha or actual_ev_sha != ev_sha:
            raise QuotaRealismError(
                "evidence_hash_mismatch",
                f"证据 {ev_id} 的登记 SHA-256（{actual_ev_sha[:12] or 'missing'}）与入参（{ev_sha[:12]}）不一致",
            )

        history: list[dict[str, Any]] = []
        try:
            prev_doc, prev_ver = state_io.read_json_doc_with_version(
                root,
                namespace="l3_acceptance",
                doc_key=eid,
                file_path=path,
            )
        except state_io.StateIoError as exc:
            raise QuotaRealismError("corrupt", f"既有 l3-acceptance.json 已损坏，拒绝覆盖：{exc}") from exc
        if prev_doc is not None:
            if prev_doc.get("engagement_id") != eid:
                raise QuotaRealismError("corrupt", "既有 l3-acceptance.json 结构非法，拒绝覆盖")
            prev_hist = prev_doc.get("history") if isinstance(prev_doc.get("history"), list) else []
            history = [dict(h) for h in prev_hist if isinstance(h, Mapping)]
            prev_snap = {k: v for k, v in prev_doc.items() if k != "history"}
            if prev_snap:
                history.append(prev_snap)

        dba_reviewed = track == "db_replay"
        ev_payload: dict[str, Any] = {
            "scope": "deliverable",
            "target": f"l3-acceptance:{eid}",
            "decision": "approved",
            "actor_email": clean_app,
            "evidence_ref": f"l3:{ev_id}:{ev_sha[:16]}",
            "comment": (
                f"l3_track={track}; reviewer={clean_rev}({clean_rev_role}); "
                f"dba_reviewed={str(dba_reviewed).lower()}; dataset={ds_sha[:16]}; note={clean_note[:100]}"
            ),
        }

        def _make_l3_record(event_id: str) -> dict[str, Any]:
            return {
                "schema_version": L3_SCHEMA_VERSION,
                "engagement_id": eid,
                "review_track": track,
                "l3_acceptance": True,
                "dba_reviewed": dba_reviewed,
                "dba_reviewer": clean_rev if dba_reviewed else "",
                "reviewer": clean_rev,
                "reviewer_role": clean_rev_role,
                "submitted_by": clean_sub,
                "approved_by": clean_app,
                "approved_by_role": clean_app_role,
                "replay_evidence_id": ev_id,
                "replay_evidence_sha256": ev_sha,
                "replay_dataset_sha256": ds_sha,
                "sanitization_verified": True,
                "note": clean_note,
                "event_id": event_id,
                "signed_at": _now_iso(),
                "history": history,
            }

        if ha_repo is not None:
            try:
                def _ha_l3_builder(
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
                        actor=clean_app,
                    )
                    return ev_built, _make_l3_record(str(ev_built["event_id"]))

                _ev_rec, record = ha_repo.append_validated_event_with_document(
                    eid,
                    "l3_acceptance",
                    eid,
                    _ha_l3_builder,
                    expected_version=prev_ver,
                )
            except fde_events.EventLogError as exc:
                raise QuotaRealismError(exc.code, f"写入 L3 主事件哈希链失败：{exc}") from exc
            except pg_schema.HaStorageError as exc:
                code = "version_conflict" if exc.code == "version_conflict" else "io_error"
                raise QuotaRealismError(code, f"L3 验收签认单事务落库失败并已原子回滚：{exc}") from exc
        else:
            ev_log_path = fde_events.event_log_path(root, eid)
            prev_ev_bytes = ev_log_path.read_bytes() if ev_log_path.is_file() else None
            try:
                ev_rec = fde_events.append_event(
                    root,
                    eid,
                    "signoff.recorded",
                    actor=clean_app,
                    payload=ev_payload,
                )
            except fde_events.EventError as exc:
                raise QuotaRealismError(exc.code, f"写入 L3 主事件哈希链失败：{exc}") from exc

            record = _make_l3_record(str(ev_rec["event_id"]))
            try:
                state_io.write_json_doc(
                    root,
                    namespace="l3_acceptance",
                    doc_key=eid,
                    engagement_id=eid,
                    file_path=path,
                    payload=record,
                    expected_version=None,
                    ensure_ascii=False,
                    indent=2,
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
                    _LOGGER.warning("回滚 File-First L3 验收事件账失败 eid=%s err=%s", eid, type(restore_exc).__name__)
                raise
    return record


def verify_l3_acceptance_file(
    data_dir: Path,
    engagement_id: str,
    *,
    evidence: list[dict[str, Any]] | None = None,
) -> tuple[bool, bool, str, dict[str, Any] | None]:
    """严守 L3 诚实口径与反篡改校验，返回 (l3_ok, dba_reviewed, note, summary)。"""
    root = Path(data_dir)
    path = _l3_acceptance_marker_path(root, engagement_id)
    try:
        raw = state_io.read_json_doc(
            root,
            namespace="l3_acceptance",
            doc_key=engagement_id,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError):
        return False, False, "l3-acceptance.json 损坏（fail-closed）", None
    if raw is None:
        return False, False, "待外部脱敏真实回放与独立复核（l3_acceptance=false）", None
    if raw.get("engagement_id") != engagement_id:
        return False, False, "l3-acceptance.json 结构非法（fail-closed）", None

    # 兼容既有 v1 简洁格式（须显式 l3_acceptance=True & dba_reviewed=True & 非空 dba_reviewer）
    if str(raw.get("schema_version") or "") != L3_SCHEMA_VERSION:
        if (
            raw.get("l3_acceptance") is True
            and raw.get("dba_reviewed") is True
            and bool(str(raw.get("dba_reviewer") or "").strip())
        ):
            dba_name = str(raw["dba_reviewer"]).strip()
            return (
                True,
                True,
                f"独立 DBA({dba_name})已签认脱敏历史回放",
                {
                    "schema_version": "1.0",
                    "review_track": "db_replay",
                    "reviewer": dba_name,
                    "reviewer_role": "independent_dba",
                    "dba_reviewed": True,
                },
            )
        return False, False, "l3_acceptance 或 dba_reviewed 尚未签认为 true", None

    # v2 结构化签认：强验轨道、SoD、绑定证据未作废与 SHA-256、以及 events.jsonl 哈希链反向对账
    track = str(raw.get("review_track") or "").strip().lower()
    rev = str(raw.get("reviewer") or "").strip()
    rev_role = str(raw.get("reviewer_role") or "").strip().lower()
    sub_by = str(raw.get("submitted_by") or "").strip()
    app_by = str(raw.get("approved_by") or "").strip()
    ev_id = str(raw.get("replay_evidence_id") or "").strip()
    ev_sha = str(raw.get("replay_evidence_sha256") or "").strip().lower()
    ds_sha = str(raw.get("replay_dataset_sha256") or "").strip().lower()
    ev_log_id = str(raw.get("event_id") or "").strip()
    dba_flag = raw.get("dba_reviewed")

    if raw.get("l3_acceptance") is not True or raw.get("sanitization_verified") is not True:
        return False, False, "l3-acceptance.json 未完成有效脱敏与签认确认（fail-closed）", None
    if track not in L3_REVIEW_TRACKS:
        return False, False, "l3-acceptance.json review_track 非法（fail-closed）", None
    if track == "db_replay" and (dba_flag is not True or rev_role not in L3_DB_REVIEWER_ROLES):
        return False, False, "db_replay 轨道缺少合法 independent_dba 复核标记（fail-closed）", None
    if track == "domain_replay" and (dba_flag is not False or rev_role not in L3_DOMAIN_REVIEWER_ROLES):
        return False, False, "domain_replay 轨道复核人角色或 dba_reviewed 口径不一致（fail-closed）", None
    if not (_SHA256_HEX_RE.match(ev_sha) and _SHA256_HEX_RE.match(ds_sha) and ev_id and ev_log_id):
        return False, False, "l3-acceptance.json 缺少合法 64 位证据/数据集哈希或事件 ID（fail-closed）", None
    if _same_identity(rev, sub_by) or _same_identity(rev, app_by):
        return False, False, "l3-acceptance.json 违反 SoD 独立复核红线（fail-closed）", None

    # 校验绑定 Evidence 仍在位、未作废且 SHA-256 未变
    bound_ev: Mapping[str, Any] | None = None
    if evidence is not None:
        bound_ev = next((item for item in evidence if str(item.get("evidence_id") or "") == ev_id), None)
    else:
        try:
            bound_ev = store.load_evidence(root, engagement_id, ev_id).as_dict()
        except ValueError:
            bound_ev = None
    if bound_ev is None or str(bound_ev.get("invalidated_by") or "").strip():
        return False, False, f"L3 绑定的回放证据 {ev_id} 已缺失或被作废（fail-closed 撤销 L3）", None
    if str(bound_ev.get("sha256") or "").strip().lower() != ev_sha:
        return False, False, f"L3 绑定的回放证据 {ev_id} 哈希不匹配（fail-closed）", None

    # 反向核验主事件哈希链 events.jsonl（防手工改盘伪造 l3-acceptance.json）
    try:
        ev_records = fde_events.load_events(root, engagement_id)
    except (fde_events.EventLogError, OSError, ValueError):
        return False, False, "events.jsonl 损坏，无法验证 L3 签认哈希链（fail-closed）", None
    matched_chain = next(
        (
            rec
            for rec in ev_records
            if str(rec.get("event_id") or "") == ev_log_id
            and rec.get("event_type") == "signoff.recorded"
            and isinstance(rec.get("payload"), Mapping)
            and rec["payload"].get("scope") == "deliverable"
            and rec["payload"].get("target") == f"l3-acceptance:{engagement_id}"
            and rec["payload"].get("decision") == "approved"
            and _same_identity(str(rec["payload"].get("actor_email") or ""), app_by)
            and not _same_identity(str(rec["payload"].get("actor_email") or ""), rev)
        ),
        None,
    )
    if matched_chain is None:
        return False, False, "l3-acceptance.json 缺少主事件链 events.jsonl 对应的签认记录（疑似篡改，fail-closed）", None

    note = (
        f"独立 DBA({rev})已签认脱敏历史回放（证据 {ev_id} / sha={ev_sha[:12]}）"
        if track == "db_replay"
        else f"独立复核人({rev}, {rev_role})已签认脱敏历史回放（非 DB 路径，dba_reviewed=false，证据 {ev_id} / sha={ev_sha[:12]}）"
    )
    return (
        True,
        bool(dba_flag),
        note,
        {
            "schema_version": L3_SCHEMA_VERSION,
            "review_track": track,
            "reviewer": rev,
            "reviewer_role": rev_role,
            "submitted_by": sub_by,
            "approved_by": app_by,
            "dba_reviewed": bool(dba_flag),
            "replay_evidence_id": ev_id,
            "replay_evidence_sha256": ev_sha,
            "replay_dataset_sha256": ds_sha,
            "event_id": ev_log_id,
            "signed_at": str(raw.get("signed_at") or ""),
        },
    )


def _check_real_l3_acceptance(
    data_dir: Path,
    engagement_id: str,
    *,
    evidence: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """向后兼容封装：返回 (l3_ok, l3_note)。"""
    ok, _dba, note, _meta = verify_l3_acceptance_file(data_dir, engagement_id, evidence=evidence)
    return ok, note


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

    l3_ok, dba_ok, l3_note, l3_meta = verify_l3_acceptance_file(Path(data_dir), engagement_id, evidence=evidence)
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
        "dba_reviewed": dba_ok,
        "l3_signoff": l3_meta,
        "shadow_ready_independent": shadow_ready,
        "steps": steps,
    }


__all__ = [
    "DEFAULT_MAX_CHANGE_RATIO",
    "L3_APPROVER_ROLES",
    "L3_DB_REVIEWER_ROLES",
    "L3_DOMAIN_REVIEWER_ROLES",
    "L3_REVIEW_TRACKS",
    "L3_SCHEMA_VERSION",
    "REALISM_LEVELS",
    "QuotaRealismError",
    "change_quota_path",
    "record_quota_renegotiation",
    "record_l3_acceptance",
    "verify_l3_acceptance_file",
    "evaluate_change_quota",
    "derive_realism_ladder",
]
