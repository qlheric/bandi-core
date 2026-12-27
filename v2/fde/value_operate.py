"""七维验收记分卡、Adoption 成熟度与 30/60/90 天 Operate 复盘（v0.4 / D-035 / D-033 / D-037）。

设计边界：
1. **七维验收记分卡**（`<engagement_dir>/scorecard.json`）：
   - D-035 七个固定维度：`ac`、`dod`、`adoption`、`value`、`risk_compliance`、`operability`、`economics`；
   - 三类门：`hard_gate`、`scorecard`、`post_launch_review`；
   - 五档证据等级：`E0`（仅口头/假设）→ `E4`（生产实测/独立复核）；
   - Goodhart 防刷分护栏：必须至少定义 1 条 `goodhart_guardrails`（防止单指标博弈）；
   - D-033 Adoption 成熟度：`assisted` → `supervised` → `autonomous` + 嵌入工作流与目标采用率；
   - D-037 Operate 生产底线：`operate_readiness` 仅当 `monitoring_enabled=True`、
     `regression_suite_ref` 非空、`drift_check_enabled=True`、`sla_target` 非空、
     `rollback_runbook_ref` 非空时才为 `True`（没有监控/回归的 Agent 不算生产级）。
2. **上线后 30/60/90 天复盘账本**（`<engagement_dir>/post-launch-reviews.jsonl`，append-only）：
   - 解决决策台账 §I 未决项 #2：Go-Live 前看 readiness，Value 与真实 Adoption 看 30d/60d/90d 复盘；
   - 每条记录含窗口（`30d`/`60d`/`90d`）、实测 adoption_rate（0..1）、value_summary、
     regression_passed、drift_detected、incident_counts（p0/p1/p2/p3）、decision（`continue`/`tune`/`rollback`）。
3. **损坏处理**：任一文件损坏均 fail-closed 返回 `status="corrupt"`，绝不静默掩盖。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import state_io, store
from .fs_lock import atomic_write_json, process_file_lock

SCORECARD_DIMENSIONS: tuple[str, ...] = (
    "ac",
    "dod",
    "adoption",
    "value",
    "risk_compliance",
    "operability",
    "economics",
)
GATE_TYPES: tuple[str, ...] = ("hard_gate", "scorecard", "post_launch_review")
EVIDENCE_LEVELS: tuple[str, ...] = ("E0", "E1", "E2", "E3", "E4")
ADOPTION_STAGES: tuple[str, ...] = ("assisted", "supervised", "autonomous")
REVIEW_WINDOWS: tuple[str, ...] = ("30d", "60d", "90d")
REVIEW_DECISIONS: tuple[str, ...] = ("continue", "tune", "rollback")

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ValueOperateError(ValueError):
    """七维记分卡或 Operate 复盘校验错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_eid(engagement_id: Any) -> str:
    text = str(engagement_id or "").strip() if isinstance(engagement_id, str) else ""
    if not text or not _SAFE_ID_RE.match(text) or ".." in text:
        raise ValueError("invalid engagement_id")
    return text


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 1000) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ValueOperateError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise ValueOperateError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise ValueOperateError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _clean_rate(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueOperateError("invalid", f"{label} 必须是 0..1 之间的数值")
    val = float(value)
    if val < 0.0 or val > 1.0:
        raise ValueOperateError("invalid", f"{label} 必须在 0..1 之间")
    return round(val, 4)


def scorecard_path(data_dir: Path, engagement_id: str) -> Path:
    try:
        eid = _check_eid(engagement_id)
    except ValueError as exc:
        raise ValueOperateError("invalid", "engagement_id 非法") from exc
    return store.engagement_dir(Path(data_dir), eid) / "scorecard.json"


def post_launch_reviews_path(data_dir: Path, engagement_id: str) -> Path:
    try:
        eid = _check_eid(engagement_id)
    except ValueError as exc:
        raise ValueOperateError("invalid", "engagement_id 非法") from exc
    return store.engagement_dir(Path(data_dir), eid) / "post-launch-reviews.jsonl"


def _normalize_dimensions(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, Mapping):
        raise ValueOperateError("invalid", "dimensions 必须是包含七个维度的对象")
    missing = [dim for dim in SCORECARD_DIMENSIONS if dim not in raw]
    if missing:
        raise ValueOperateError("invalid", f"dimensions 缺少必填维度：{', '.join(missing)}")
    extra = [str(k) for k in raw.keys() if k not in SCORECARD_DIMENSIONS]
    if extra:
        raise ValueOperateError("invalid", f"dimensions 含未定义维度：{', '.join(extra)}")

    normalized: dict[str, dict[str, Any]] = {}
    for dim in SCORECARD_DIMENSIONS:
        entry = raw[dim]
        if not isinstance(entry, Mapping):
            raise ValueOperateError("invalid", f"dimensions.{dim} 必须是对象")
        score = entry.get("score")
        if isinstance(score, bool) or not isinstance(score, int) or score < 0 or score > 100:
            raise ValueOperateError("invalid", f"dimensions.{dim}.score 必须是 0..100 的整数")
        ev_level = _clean_str(entry.get("evidence_level"), f"dimensions.{dim}.evidence_level", required=True, max_len=8).upper()
        if ev_level not in EVIDENCE_LEVELS:
            raise ValueOperateError("invalid", f"dimensions.{dim}.evidence_level 必须是 {EVIDENCE_LEVELS}")
        gate_type = _clean_str(entry.get("gate_type"), f"dimensions.{dim}.gate_type", required=True, max_len=32)
        if gate_type not in GATE_TYPES:
            raise ValueOperateError("invalid", f"dimensions.{dim}.gate_type 必须是 {GATE_TYPES}")
        note = _clean_str(entry.get("note"), f"dimensions.{dim}.note", max_len=500)
        normalized[dim] = {
            "score": score,
            "evidence_level": ev_level,
            "gate_type": gate_type,
            "note": note,
        }
    return normalized


def _normalize_adoption(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueOperateError("invalid", "adoption_plan 必须是对象（D-033）")
    stage = _clean_str(raw.get("stage"), "adoption_plan.stage", required=True, max_len=32)
    if stage not in ADOPTION_STAGES:
        raise ValueOperateError("invalid", f"adoption_plan.stage 必须是 {ADOPTION_STAGES}")
    workflow = _clean_str(raw.get("embedded_workflow"), "adoption_plan.embedded_workflow", required=True, max_len=300)
    target_rate = _clean_rate(raw.get("target_rate"), "adoption_plan.target_rate")
    current_rate = _clean_rate(raw.get("current_rate", 0.0), "adoption_plan.current_rate")
    return {
        "stage": stage,
        "embedded_workflow": workflow,
        "target_rate": target_rate,
        "current_rate": current_rate,
    }


def _normalize_operate(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueOperateError("invalid", "operate_config 必须是对象（D-037）")
    monitoring = raw.get("monitoring_enabled")
    drift_check = raw.get("drift_check_enabled")
    if not isinstance(monitoring, bool) or not isinstance(drift_check, bool):
        raise ValueOperateError("invalid", "monitoring_enabled 与 drift_check_enabled 必须是布尔值")
    regression_ref = _clean_str(raw.get("regression_suite_ref"), "operate_config.regression_suite_ref", max_len=300)
    sla_target = _clean_str(raw.get("sla_target"), "operate_config.sla_target", max_len=200)
    rollback_ref = _clean_str(raw.get("rollback_runbook_ref"), "operate_config.rollback_runbook_ref", max_len=300)
    incident_policy = _clean_str(raw.get("incident_policy"), "operate_config.incident_policy", max_len=300)
    return {
        "monitoring_enabled": monitoring,
        "regression_suite_ref": regression_ref,
        "drift_check_enabled": drift_check,
        "sla_target": sla_target,
        "rollback_runbook_ref": rollback_ref,
        "incident_policy": incident_policy,
    }


def evaluate_operate_readiness(operate_config: Mapping[str, Any]) -> tuple[bool, list[str]]:
    """D-037 硬底线：没有监控/回归/漂移检测/SLA/回滚手册的 Agent 不算生产级。"""
    missing: list[str] = []
    if operate_config.get("monitoring_enabled") is not True:
        missing.append("monitoring_disabled")
    if not str(operate_config.get("regression_suite_ref") or "").strip():
        missing.append("regression_suite_missing")
    if operate_config.get("drift_check_enabled") is not True:
        missing.append("drift_check_disabled")
    if not str(operate_config.get("sla_target") or "").strip():
        missing.append("sla_target_missing")
    if not str(operate_config.get("rollback_runbook_ref") or "").strip():
        missing.append("rollback_runbook_missing")
    return (len(missing) == 0, missing)


def save_scorecard(
    data_dir: Path,
    engagement_id: str,
    *,
    dimensions: Mapping[str, Mapping[str, Any]],
    goodhart_guardrails: Sequence[str],
    adoption_plan: Mapping[str, Any],
    operate_config: Mapping[str, Any],
    updated_by: str = "fde@local",
) -> dict[str, Any]:
    """保存或更新 Engagement 的七维验收记分卡（D-035/D-033/D-037）。"""
    path = scorecard_path(Path(data_dir), engagement_id)
    eid = path.parent.name
    clean_dims = _normalize_dimensions(dimensions)
    if not isinstance(goodhart_guardrails, (list, tuple)) or not goodhart_guardrails:
        raise ValueOperateError("invalid", "goodhart_guardrails 至少需要 1 条防刷分护栏（D-035）")
    clean_guardrails = [
        _clean_str(item, f"goodhart_guardrails[{i}]", required=True, max_len=300)
        for i, item in enumerate(goodhart_guardrails)
    ]
    clean_adoption = _normalize_adoption(adoption_plan)
    clean_operate = _normalize_operate(operate_config)
    clean_by = _clean_str(updated_by or "fde@local", "updated_by", required=True, max_len=200)

    operate_ready, operate_missing = evaluate_operate_readiness(clean_operate)
    avg_score = round(sum(d["score"] for d in clean_dims.values()) / len(SCORECARD_DIMENSIONS), 1)

    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise ValueOperateError("not_found", f"Engagement 不存在：{eid}") from exc
        payload = {
            "engagement_id": eid,
            "dimensions": clean_dims,
            "average_score": avg_score,
            "goodhart_guardrails": clean_guardrails,
            "adoption_plan": clean_adoption,
            "operate_config": clean_operate,
            "operate_readiness": operate_ready,
            "operate_missing": operate_missing,
            "updated_by": clean_by,
            "updated_at": _now_iso(),
        }
        state_io.write_json_doc(
            Path(data_dir),
            namespace="value_scorecard",
            doc_key=eid,
            engagement_id=eid,
            file_path=path,
            payload=payload,
            ensure_ascii=False,
            indent=2,
        )
    return {"present": True, "status": "valid", **payload}


def record_post_launch_review(
    data_dir: Path,
    engagement_id: str,
    *,
    review_id: str,
    window: str,
    actual_adoption_rate: float,
    value_summary: str,
    regression_passed: bool,
    drift_detected: bool,
    incidents: Mapping[str, int] | None = None,
    decision: str,
    reviewer: str = "fde@local",
) -> dict[str, Any]:
    """向 append-only `post-launch-reviews.jsonl` 追加 30/60/90 天运营与价值复盘记录。"""
    path = post_launch_reviews_path(Path(data_dir), engagement_id)
    eid = path.parent.name
    rid = _clean_str(review_id, "review_id", required=True, max_len=128)
    if not _SAFE_ID_RE.match(rid) or ".." in rid:
        raise ValueOperateError("invalid", "review_id 必须是合法标识")
    clean_window = _clean_str(window, "window", required=True, max_len=16)
    if clean_window not in REVIEW_WINDOWS:
        raise ValueOperateError("invalid", f"window 必须是 {REVIEW_WINDOWS}")
    rate = _clean_rate(actual_adoption_rate, "actual_adoption_rate")
    clean_val = _clean_str(value_summary, "value_summary", required=True, max_len=1000)
    if not isinstance(regression_passed, bool) or not isinstance(drift_detected, bool):
        raise ValueOperateError("invalid", "regression_passed 与 drift_detected 必须是布尔值")
    clean_decision = _clean_str(decision, "decision", required=True, max_len=16)
    if clean_decision not in REVIEW_DECISIONS:
        raise ValueOperateError("invalid", f"decision 必须是 {REVIEW_DECISIONS}")
    clean_reviewer = _clean_str(reviewer or "fde@local", "reviewer", required=True, max_len=200)

    clean_incidents: dict[str, int] = {"p0": 0, "p1": 0, "p2": 0, "p3": 0}
    if incidents is not None:
        if not isinstance(incidents, Mapping):
            raise ValueOperateError("invalid", "incidents 必须是 p0/p1/p2/p3 整数字典")
        for sev in ("p0", "p1", "p2", "p3"):
            val = incidents.get(sev, 0)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueOperateError("invalid", f"incidents.{sev} 必须是非负整数")
            clean_incidents[sev] = val

    # 出现 P0 事故或回归失败时，禁止直接 continue（必须 tune 或 rollback）
    if clean_decision == "continue" and (clean_incidents["p0"] > 0 or not regression_passed):
        raise ValueOperateError("invalid", "存在 P0 事故或回归未通过时 decision 不能为 continue")

    record = {
        "review_id": rid,
        "engagement_id": eid,
        "window": clean_window,
        "actual_adoption_rate": rate,
        "value_summary": clean_val,
        "regression_passed": regression_passed,
        "drift_detected": drift_detected,
        "incidents": clean_incidents,
        "decision": clean_decision,
        "reviewer": clean_reviewer,
        "recorded_at": _now_iso(),
    }

    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise ValueOperateError("not_found", f"Engagement 不存在：{eid}") from exc
        try:
            _, prev_reviews = state_io.read_jsonl_records(
                Path(data_dir),
                namespace="post_launch_reviews",
                file_path=path,
                engagement_id=eid,
            )
        except state_io.StateIoError as exc:
            raise ValueOperateError("corrupt", "post-launch-reviews.jsonl 已损坏") from exc
        for existing in prev_reviews:
            if existing.get("review_id") == rid:
                raise ValueOperateError("already_exists", f"review_id 已存在：{rid}")
        state_io.append_jsonl_record(
            Path(data_dir),
            namespace="post_launch_reviews",
            file_path=path,
            record=record,
            engagement_id=eid,
        )
    return record


def load_scorecard(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """只读加载记分卡；无文件返回 None，损坏返回 fail-closed 摘要。"""
    try:
        path = scorecard_path(Path(data_dir), engagement_id)
    except ValueOperateError:
        return None
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="value_scorecard",
            doc_key=engagement_id,
            file_path=path,
        )
        if raw is None:
            return None
        if raw.get("engagement_id") != engagement_id:
            raise ValueError("invalid scorecard")
        dims = _normalize_dimensions(raw.get("dimensions"))
        guardrails = raw.get("goodhart_guardrails")
        if not isinstance(guardrails, list) or not guardrails:
            raise ValueError("missing guardrails")
        adoption = _normalize_adoption(raw.get("adoption_plan"))
        operate = _normalize_operate(raw.get("operate_config"))
        op_ready, op_missing = evaluate_operate_readiness(operate)
        avg = round(sum(d["score"] for d in dims.values()) / len(SCORECARD_DIMENSIONS), 1)
        return {
            "present": True,
            "status": "valid",
            "engagement_id": engagement_id,
            "dimensions": dims,
            "average_score": avg,
            "goodhart_guardrails": guardrails,
            "adoption_plan": adoption,
            "operate_config": operate,
            "operate_readiness": op_ready,
            "operate_missing": op_missing,
            "updated_by": str(raw.get("updated_by") or ""),
            "updated_at": str(raw.get("updated_at") or ""),
        }
    except (OSError, ValueError, ValueOperateError, state_io.StateIoError):
        return {
            "present": True,
            "status": "corrupt",
            "engagement_id": engagement_id,
            "operate_readiness": False,
            "operate_missing": ["scorecard_corrupt"],
            "error": "scorecard_corrupt",
        }


def load_post_launch_reviews(data_dir: Path, engagement_id: str) -> tuple[str, list[dict[str, Any]]]:
    """只读加载 30/60/90 天复盘账本；返回 (status, reviews)。"""
    try:
        path = post_launch_reviews_path(Path(data_dir), engagement_id)
    except ValueOperateError:
        return "invalid", []
    rows: list[dict[str, Any]] = []
    try:
        existed, raw_rows = state_io.read_jsonl_records(
            Path(data_dir),
            namespace="post_launch_reviews",
            file_path=path,
            engagement_id=engagement_id,
        )
        if not existed:
            return "empty", []
        for item in raw_rows:
            if (
                not isinstance(item, dict)
                or item.get("engagement_id") != engagement_id
                or item.get("window") not in REVIEW_WINDOWS
                or item.get("decision") not in REVIEW_DECISIONS
            ):
                raise ValueError("invalid post launch review line")
            rows.append(item)
    except (OSError, ValueError, state_io.StateIoError):
        return "corrupt", []
    return ("valid" if rows else "empty"), rows


def summarize_value_operate(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """汇总七维记分卡与 30/60/90 天复盘；两者均不存在返回 None。"""
    sc = load_scorecard(Path(data_dir), engagement_id)
    rev_status, reviews = load_post_launch_reviews(Path(data_dir), engagement_id)
    if sc is None and rev_status == "empty":
        return None
    windows_completed = sorted({str(r.get("window") or "") for r in reviews if r.get("window") in REVIEW_WINDOWS})
    overall_status = "valid"
    if (sc is not None and sc.get("status") == "corrupt") or rev_status == "corrupt":
        overall_status = "corrupt"
    return {
        "status": overall_status,
        "scorecard": sc,
        "operate_readiness": bool(sc and sc.get("status") == "valid" and sc.get("operate_readiness")),
        "post_launch_status": rev_status,
        "post_launch_count": len(reviews),
        "windows_completed": windows_completed,
        "latest_review": reviews[-1] if reviews else None,
        "reviews": reviews,
    }


__all__ = [
    "SCORECARD_DIMENSIONS",
    "GATE_TYPES",
    "EVIDENCE_LEVELS",
    "ADOPTION_STAGES",
    "REVIEW_WINDOWS",
    "REVIEW_DECISIONS",
    "ValueOperateError",
    "scorecard_path",
    "post_launch_reviews_path",
    "evaluate_operate_readiness",
    "save_scorecard",
    "record_post_launch_review",
    "load_scorecard",
    "load_post_launch_reviews",
    "summarize_value_operate",
]
