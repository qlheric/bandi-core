"""POC Contract（D-043/D-044）与 ShadowRun 灰度账本（D-006/D-046）。

设计边界：
1. **POC Contract**（`<engagement_dir>/poc-contract.json`）：
   - D-043 硬规矩：POC 默认 14 天（2 周）为目标；`duration_days > 14` 时**必须**显式提供
     `extension_approved_by` 与 `extension_reason`（4 周不是默认上限，绝不静默延期）；
   - D-044 硬规矩：必须预先写明至少 1 条 `falsification_criteria`（证伪条件）；
   - 联合决策 `decision` ∈ `("pending", "go", "conditional_go", "no_go")`：
     落定非 `pending` 决策时必须同时提供 `client_dri_signoff` 与 `fde_lead_signoff`；
2. **ShadowRun 账本**（`<engagement_dir>/shadow-runs.jsonl`，append-only）：
   - 支持 D-046 灰度阶段 `sandbox_replay` / `shadow` / `canary`；
   - 自动派生 `divergence_rate = divergence_count / sample_count`；
   - D-006 硬门摘要 `summarize_shadow_readiness`：仅当存在至少 1 条 `stage="shadow"`、
     `verdict="pass"`、`critical_errors == 0`、`stop_triggered is False` 且 `rollback_tested is True`
     的记录时返回 `shadow_gate_ready=True`；文件损坏时 fail-closed 返回 `status="corrupt"`。
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from . import state_io, store
from .fs_lock import atomic_write_json, process_file_lock

DEFAULT_POC_MAX_DAYS = 14
POC_DECISIONS: tuple[str, ...] = ("pending", "go", "conditional_go", "no_go")
SHADOW_STAGES: tuple[str, ...] = ("sandbox_replay", "shadow", "canary", "full_cutover")
SHADOW_VERDICTS: tuple[str, ...] = ("pass", "fail", "aborted")
MAX_CANARY_PCT = 25

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class PocShadowError(ValueError):
    """POC Contract 或 ShadowRun 校验/读写错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_eid(engagement_id: Any) -> str:
    text = str(engagement_id or "").strip() if isinstance(engagement_id, str) else ""
    if not text or not _SAFE_ID_RE.match(text) or ".." in text:
        raise PocShadowError("invalid", "engagement_id 非法")
    return text


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 1000) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise PocShadowError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise PocShadowError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise PocShadowError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


# ================================================================ POC Contract


def poc_contract_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), _check_eid(engagement_id)) / "poc-contract.json"


def save_poc_contract(
    data_dir: Path,
    engagement_id: str,
    *,
    goal: str,
    falsification_criteria: Sequence[str],
    client_dri: str,
    fde_lead: str,
    start_date: str,
    duration_days: int = DEFAULT_POC_MAX_DAYS,
    extension_approved_by: str = "",
    extension_reason: str = "",
) -> dict[str, Any]:
    """创建或更新 POC Contract（D-043/D-044：默认 14 天；超 14 天须显式延期审批）。"""
    eid = _check_eid(engagement_id)
    clean_goal = _clean_str(goal, "goal", required=True, max_len=2000)
    clean_dri = _clean_str(client_dri, "client_dri", required=True, max_len=200)
    clean_lead = _clean_str(fde_lead, "fde_lead", required=True, max_len=200)
    if not isinstance(falsification_criteria, (list, tuple)) or not falsification_criteria:
        raise PocShadowError("invalid", "falsification_criteria 至少需要 1 条预先证伪条件（D-044）")
    clean_criteria = [
        _clean_str(item, f"falsification_criteria[{i}]", required=True, max_len=500)
        for i, item in enumerate(falsification_criteria)
    ]
    if isinstance(duration_days, bool) or not isinstance(duration_days, int) or duration_days < 1 or duration_days > 90:
        raise PocShadowError("invalid", "duration_days 必须是 1..90 之间的整数")
    clean_ext_by = _clean_str(extension_approved_by, "extension_approved_by", max_len=200)
    clean_ext_reason = _clean_str(extension_reason, "extension_reason", max_len=500)
    if duration_days > DEFAULT_POC_MAX_DAYS and (not clean_ext_by or not clean_ext_reason):
        raise PocShadowError(
            "extension_approval_required",
            f"POC 默认上限为 {DEFAULT_POC_MAX_DAYS} 天（D-043）；延期必须同时提供 extension_approved_by 与 extension_reason",
        )
    try:
        parsed_start = date.fromisoformat(_clean_str(start_date, "start_date", required=True, max_len=20))
    except ValueError as exc:
        raise PocShadowError("invalid", "start_date 必须是 YYYY-MM-DD 格式") from exc
    target_end = (parsed_start + timedelta(days=duration_days)).isoformat()

    path = poc_contract_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise PocShadowError("not_found", f"Engagement 不存在：{eid}") from exc
        payload = {
            "engagement_id": eid,
            "goal": clean_goal,
            "falsification_criteria": clean_criteria,
            "client_dri": clean_dri,
            "fde_lead": clean_lead,
            "start_date": parsed_start.isoformat(),
            "duration_days": duration_days,
            "target_end_date": target_end,
            "extension_approved_by": clean_ext_by,
            "extension_reason": clean_ext_reason,
            "decision": "pending",
            "client_dri_signoff": "",
            "fde_lead_signoff": "",
            "decision_note": "",
            "decided_at": "",
            "updated_at": _now_iso(),
        }
        state_io.write_json_doc(
            Path(data_dir),
            namespace="poc_contract",
            doc_key=eid,
            engagement_id=eid,
            file_path=path,
            payload=payload,
            ensure_ascii=False,
            indent=2,
        )
    return payload


def decide_poc_contract(
    data_dir: Path,
    engagement_id: str,
    *,
    decision: str,
    client_dri_signoff: str,
    fde_lead_signoff: str,
    decision_note: str = "",
) -> dict[str, Any]:
    """由客户 DRI 与 FDE Lead 共同落定 POC 决策（go / conditional_go / no_go）。"""
    eid = _check_eid(engagement_id)
    clean_dec = _clean_str(decision, "decision", required=True, max_len=32)
    if clean_dec not in ("go", "conditional_go", "no_go"):
        raise PocShadowError("invalid", "decision 必须是 go / conditional_go / no_go")
    clean_dri = _clean_str(client_dri_signoff, "client_dri_signoff", required=True, max_len=200)
    clean_lead = _clean_str(fde_lead_signoff, "fde_lead_signoff", required=True, max_len=200)
    clean_note = _clean_str(decision_note, "decision_note", max_len=1000)

    path = poc_contract_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            raw = state_io.read_json_doc(
                Path(data_dir),
                namespace="poc_contract",
                doc_key=eid,
                file_path=path,
            )
        except state_io.StateIoError as exc:
            raise PocShadowError("corrupt", "poc-contract.json 已损坏") from exc
        if raw is None:
            raise PocShadowError("not_found", f"尚未创建 POC Contract：{eid}")
        raw["decision"] = clean_dec
        raw["client_dri_signoff"] = clean_dri
        raw["client_signoff_source"] = "fde_recorded_external_ref"
        raw["fde_lead_signoff"] = clean_lead
        raw["decision_note"] = clean_note
        raw["decided_at"] = _now_iso()
        raw["updated_at"] = _now_iso()
        state_io.write_json_doc(
            Path(data_dir),
            namespace="poc_contract",
            doc_key=eid,
            engagement_id=eid,
            file_path=path,
            payload=raw,
            ensure_ascii=False,
            indent=2,
        )
    return raw


def load_poc_contract(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """只读加载 POC Contract；无文件返回 None，损坏返回 fail-closed 摘要。"""
    try:
        path = poc_contract_path(Path(data_dir), engagement_id)
    except PocShadowError:
        return None
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="poc_contract",
            doc_key=engagement_id,
            file_path=path,
        )
        if raw is None:
            return None
        if raw.get("engagement_id") != engagement_id:
            raise ValueError("invalid poc contract")
        if raw.get("decision") not in POC_DECISIONS:
            raise ValueError("invalid poc decision")
        return {"present": True, "status": "valid", **raw}
    except (OSError, ValueError, state_io.StateIoError):
        return {
            "present": True,
            "status": "corrupt",
            "engagement_id": engagement_id,
            "decision": "pending",
            "error": "poc_contract_corrupt",
        }


# ================================================================ ShadowRun 账本


def shadow_runs_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), _check_eid(engagement_id)) / "shadow-runs.jsonl"


def _is_stage_qualified(row: dict[str, Any], stage: str) -> bool:
    if not (
        row.get("stage") == stage
        and row.get("verdict") == "pass"
        and row.get("critical_errors") == 0
        and row.get("stop_triggered") is False
        and row.get("rollback_tested") is True
    ):
        return False
    if stage == "canary":
        pct = row.get("canary_pct")
        if isinstance(pct, bool) or not isinstance(pct, int) or pct < 1 or pct > MAX_CANARY_PCT:
            return False
    return True


def _latest_stage_qualified(runs: Sequence[dict[str, Any]], stage: str) -> bool:
    """v0.7 P1-8：每个灰度阶段以该阶段最新一条批次记录为准，历史通过不可掩盖后续失败/停机。"""
    stage_runs = [r for r in runs if r.get("stage") == stage]
    return bool(stage_runs) and _is_stage_qualified(stage_runs[-1], stage)


def record_shadow_run(
    data_dir: Path,
    engagement_id: str,
    *,
    run_id: str,
    stage: str = "shadow",
    sample_count: int,
    divergence_count: int,
    critical_errors: int = 0,
    rollback_tested: bool = False,
    stop_triggered: bool = False,
    verdict: str,
    evidence_ref: str,
    operator: str = "fde@local",
    canary_pct: int | None = None,
    high_risk_irreversible: bool = False,
    stop_conditions: Sequence[str] | None = None,
) -> dict[str, Any]:
    """向 append-only `shadow-runs.jsonl` 追加一次影子/灰度运行批次记录（D-006/D-046）。"""
    eid = _check_eid(engagement_id)
    rid = _clean_str(run_id, "run_id", required=True, max_len=128)
    if not _SAFE_ID_RE.match(rid) or ".." in rid:
        raise PocShadowError("invalid", "run_id 必须是合法标识")
    clean_stage = _clean_str(stage or "shadow", "stage", required=True, max_len=32)
    if clean_stage not in SHADOW_STAGES:
        raise PocShadowError("invalid", f"stage 必须是 {SHADOW_STAGES}")
    clean_verdict = _clean_str(verdict, "verdict", required=True, max_len=16)
    if clean_verdict not in SHADOW_VERDICTS:
        raise PocShadowError("invalid", f"verdict 必须是 {SHADOW_VERDICTS}")
    if isinstance(sample_count, bool) or not isinstance(sample_count, int) or sample_count <= 0:
        raise PocShadowError("invalid", "sample_count 必须是正整数")
    if isinstance(divergence_count, bool) or not isinstance(divergence_count, int) or divergence_count < 0 or divergence_count > sample_count:
        raise PocShadowError("invalid", "divergence_count 必须在 0..sample_count 之间")
    if isinstance(critical_errors, bool) or not isinstance(critical_errors, int) or critical_errors < 0:
        raise PocShadowError("invalid", "critical_errors 必须是非负整数")
    if not isinstance(rollback_tested, bool) or not isinstance(stop_triggered, bool):
        raise PocShadowError("invalid", "rollback_tested 与 stop_triggered 必须是布尔值")
    if not isinstance(high_risk_irreversible, bool):
        raise PocShadowError("invalid", "high_risk_irreversible 必须是布尔值")
    if clean_stage == "canary":
        if canary_pct is None or isinstance(canary_pct, bool) or not isinstance(canary_pct, int) or canary_pct < 1 or canary_pct > MAX_CANARY_PCT:
            raise PocShadowError("invalid", f"stage=canary 时必须提供 1..{MAX_CANARY_PCT} 之间的整数 canary_pct（D-046）")
    elif canary_pct is not None:
        raise PocShadowError("invalid", "canary_pct 仅允许在 stage=canary 时设置")
    clean_stop_conditions: list[str] = []
    if stop_conditions is not None:
        if not isinstance(stop_conditions, (list, tuple)):
            raise PocShadowError("invalid", "stop_conditions 必须是字符串列表")
        clean_stop_conditions = [
            _clean_str(item, f"stop_conditions[{i}]", required=True, max_len=300)
            for i, item in enumerate(stop_conditions)
        ]
    if clean_verdict == "pass" and (critical_errors > 0 or stop_triggered):
        raise PocShadowError("invalid", "存在 critical_errors 或 stop_triggered 时 verdict 不能为 pass")
    clean_ref = _clean_str(evidence_ref, "evidence_ref", required=True, max_len=500)
    clean_op = _clean_str(operator or "fde@local", "operator", required=True, max_len=200)

    path = shadow_runs_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(path)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except ValueError as exc:
            raise PocShadowError("not_found", f"Engagement 不存在：{eid}") from exc
        existing_runs: list[dict[str, Any]] = []
        # 校验既有行不损坏且 run_id 不重复
        try:
            _, prev_runs = state_io.read_jsonl_records(
                Path(data_dir),
                namespace="poc_shadow_runs",
                file_path=path,
                engagement_id=eid,
            )
        except state_io.StateIoError as exc:
            raise PocShadowError("corrupt", f"shadow-runs.jsonl 损坏：{exc}") from exc
        for existing in prev_runs:
            if existing.get("run_id") == rid:
                raise PocShadowError("already_exists", f"run_id 已存在：{rid}")
            existing_runs.append(existing)

        # D-046 渐进晋级防跳段与高风险不可逆红线
        any_irreversible = high_risk_irreversible or any(
            bool(r.get("high_risk_irreversible")) for r in existing_runs
        )
        if clean_stage == "canary":
            if not _latest_stage_qualified(existing_runs, "shadow"):
                raise PocShadowError(
                    "stage_prerequisite_unmet",
                    "D-046 禁止跳段：进入 canary 前最新 shadow 批次必须合格通过",
                )
        elif clean_stage == "full_cutover":
            if any_irreversible:
                raise PocShadowError(
                    "irreversible_full_cutover_forbidden",
                    "D-046 红线：高风险/不可逆动作禁止自动 full_cutover",
                )
            if not (_latest_stage_qualified(existing_runs, "shadow") and _latest_stage_qualified(existing_runs, "canary")):
                raise PocShadowError(
                    "stage_prerequisite_unmet",
                    "D-046 禁止跳段：进入 full_cutover 前最新 shadow 与 canary 批次均必须合格通过",
                )

        record: dict[str, Any] = {
            "run_id": rid,
            "engagement_id": eid,
            "stage": clean_stage,
            "sample_count": sample_count,
            "divergence_count": divergence_count,
            "divergence_rate": round(divergence_count / float(sample_count), 6),
            "critical_errors": critical_errors,
            "rollback_tested": rollback_tested,
            "stop_triggered": stop_triggered,
            "verdict": clean_verdict,
            "evidence_ref": clean_ref,
            "operator": clean_op,
            "high_risk_irreversible": high_risk_irreversible,
            "recorded_at": _now_iso(),
        }
        if canary_pct is not None:
            record["canary_pct"] = canary_pct
        if clean_stop_conditions:
            record["stop_conditions"] = clean_stop_conditions
        state_io.append_jsonl_record(
            Path(data_dir),
            namespace="poc_shadow_runs",
            file_path=path,
            record=record,
            engagement_id=eid,
        )
    return record


def evaluate_rollout_progression(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """纯函数：按 D-046 四段渐进晋级规则派生当前灰度进度（每阶段取最新批次，最新失败即回落）。"""
    any_irreversible = any(bool(r.get("high_risk_irreversible")) for r in runs)
    sandbox_ready = _latest_stage_qualified(runs, "sandbox_replay")
    shadow_ready = _latest_stage_qualified(runs, "shadow")
    canary_ready = shadow_ready and _latest_stage_qualified(runs, "canary")
    full_cutover_passed = canary_ready and _latest_stage_qualified(runs, "full_cutover")
    stages_passed: list[str] = []
    if sandbox_ready:
        stages_passed.append("sandbox_replay")
    if shadow_ready:
        stages_passed.append("shadow")
    if canary_ready:
        stages_passed.append("canary")
    if full_cutover_passed:
        stages_passed.append("full_cutover")
    blocked_reason = "high_risk_irreversible" if any_irreversible else ""
    current_max = stages_passed[-1] if stages_passed else "none"
    next_stage = "sandbox_replay"
    if full_cutover_passed:
        next_stage = "completed"
    elif canary_ready:
        next_stage = "blocked_irreversible" if any_irreversible else "full_cutover"
    elif shadow_ready:
        next_stage = "canary"
    elif sandbox_ready:
        next_stage = "shadow"
    return {
        "stages_passed": stages_passed,
        "current_max_stage": current_max,
        "next_stage": next_stage,
        "shadow_ready": shadow_ready,
        "canary_ready": canary_ready,
        "full_cutover_passed": full_cutover_passed,
        "high_risk_irreversible": any_irreversible,
        "full_cutover_allowed": (canary_ready and not any_irreversible),
        "full_cutover_blocked_reason": blocked_reason,
    }


def summarize_shadow_readiness(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读派生 D-006/D-046 Shadow 与四段灰度摘要；无记录时 shadow_gate_ready=False，损坏时 fail-closed。"""
    empty_rollout = evaluate_rollout_progression([])
    try:
        path = shadow_runs_path(Path(data_dir), engagement_id)
    except PocShadowError:
        return {
            "present": False,
            "status": "none",
            "run_count": 0,
            "shadow_gate_ready": False,
            "latest_run": None,
            "rollout": empty_rollout,
        }
    try:
        existed, raw_runs = state_io.read_jsonl_records(
            Path(data_dir),
            namespace="poc_shadow_runs",
            file_path=path,
            engagement_id=engagement_id,
        )
        if not existed:
            return {
                "present": False,
                "status": "none",
                "run_count": 0,
                "shadow_gate_ready": False,
                "latest_run": None,
                "rollout": empty_rollout,
            }
        runs: list[dict[str, Any]] = []
        for row in raw_runs:
            if not isinstance(row, dict) or row.get("engagement_id") != engagement_id:
                raise ValueError("corrupt shadow run")
            runs.append(row)
    except (OSError, ValueError, state_io.StateIoError):
        return {
            "present": True,
            "status": "corrupt",
            "run_count": 0,
            "shadow_gate_ready": False,
            "latest_run": None,
            "rollout": empty_rollout,
            "error": "shadow_runs_corrupt",
        }
    rollout = evaluate_rollout_progression(runs)
    gate_ready = rollout["shadow_ready"]
    return {
        "present": bool(runs),
        "status": "ready" if gate_ready else ("blocked" if runs else "none"),
        "run_count": len(runs),
        "shadow_gate_ready": gate_ready,
        "latest_run": runs[-1] if runs else None,
        "rollout": rollout,
    }


__all__ = [
    "DEFAULT_POC_MAX_DAYS",
    "POC_DECISIONS",
    "SHADOW_STAGES",
    "SHADOW_VERDICTS",
    "MAX_CANARY_PCT",
    "PocShadowError",
    "poc_contract_path",
    "shadow_runs_path",
    "save_poc_contract",
    "decide_poc_contract",
    "load_poc_contract",
    "record_shadow_run",
    "evaluate_rollout_progression",
    "summarize_shadow_readiness",
]
