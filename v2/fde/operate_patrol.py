"""Operate 自动回归巡检与漂移告警闭环（v0.9 · D-028 / D-037 / D-041）。

设计边界：
1. **工作区严格囚禁**：`patrol-config.json` 中的 `workspace_subdir` 只允许指向当前
   `engagement_dir` 内的安全相对路径（拒绝 `..`、`:`、绝对路径与越界符号链接）；
2. **复用唯一确定性评测内核**：每次巡检调用 `v2.fde.eval_evidence.execute_eval_run`
   落盘不可变 `EvalRun` 与真实磁盘字节 64 位 `artifact_sha256`（绝不另造评测器）；
3. **漂移与健康综合判定**：同时检测：
   - 评测通过率低于 `min_pass_rate` 或 `verdict != "PASS"`；
   - 相对基线出现 `regression_detected=True`；
   - `value_operate` 最新 30/60/90d 复盘检出 `drift_detected=True` 或 `regression_passed=False`；
   - 存在紧急变更复盘逾期（`emergency_overdue=True`）；
4. **脱敏告警 fail-open**：触发告警且 `notify_on_alert=True` 时，仅通过
   `v2.portal.notifier.notify_portal_action` 推送脱敏元数据（`engagement_id`/`patrol_id`/结果），
   绝不外发任何客户名、源码、日志正文或凭据，且通知失败绝不阻断巡检落账。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from v2.eval import runner as eval_runner
from v2.portal import notifier as portal_notifier
from v2.portal import readiness as portal_readiness

from . import eval_evidence, store, value_operate
from .fs_lock import atomic_write_json, process_file_lock

PATROL_SCHEMA_VERSION = "0.9.0"
PATROL_SCHEDULES: tuple[str, ...] = ("manual", "daily", "weekly")
_SAFE_SUBDIR_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")


class OperatePatrolError(ValueError):
    """自动回归巡检配置或执行错误。"""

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
        raise OperatePatrolError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise OperatePatrolError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise OperatePatrolError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def patrol_config_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), engagement_id) / "patrol-config.json"


def patrol_runs_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), engagement_id) / "patrol-runs.jsonl"


def resolve_jailed_workspace(data_dir: Path, engagement_id: str, workspace_subdir: str) -> Path:
    """将巡检工作区严格囚禁在 engagement_dir 内（拒绝盘符、绝对路径与 `..` 逃逸）。"""
    eng_dir = store.engagement_dir(Path(data_dir), engagement_id).resolve()
    raw = str(workspace_subdir or "").strip()
    if not raw or raw == ".":
        return eng_dir
    if ":" in raw or raw.startswith(("/", "\\")) or ".." in raw.replace("\\", "/").split("/"):
        raise OperatePatrolError("invalid_workspace", "workspace_subdir 必须是项目目录内的安全相对路径")
    if not _SAFE_SUBDIR_RE.match(raw):
        raise OperatePatrolError("invalid_workspace", "workspace_subdir 含非法字符")
    target = (eng_dir / raw).resolve()
    if not target.is_relative_to(eng_dir):
        raise OperatePatrolError("invalid_workspace", "workspace_subdir 路径越界")
    return target


def _normalize_cases(raw_cases: Any, engagement_id: str) -> list[dict[str, Any]]:
    if not isinstance(raw_cases, (list, tuple)) or not raw_cases:
        raise OperatePatrolError("invalid", "cases 至少需要 1 条确定性评测用例")
    if len(raw_cases) > 100:
        raise OperatePatrolError("invalid", "单次巡检用例数量上限为 100")
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_cases):
        if not isinstance(item, Mapping):
            raise OperatePatrolError("invalid", f"cases[{idx}] 必须是对象")
        norm = dict(item)
        if not str(norm.get("task_id") or "").strip():
            norm["task_id"] = f"patrol:{engagement_id}"
        try:
            parsed = eval_runner.EvalCase.from_dict(norm)
            parsed.validate()
        except (eval_runner.EvalError, TypeError, ValueError) as exc:
            raise OperatePatrolError("invalid", f"cases[{idx}] 非法：{exc}") from exc
        if parsed.case_id in seen_ids:
            raise OperatePatrolError("invalid", f"重复 case_id：{parsed.case_id}")
        seen_ids.add(parsed.case_id)
        out.append(
            {
                "case_id": parsed.case_id,
                "task_id": parsed.task_id,
                "assertions": [a.as_dict() for a in parsed.assertions],
                "artifacts": dict(parsed.artifacts),
                "seed": parsed.seed,
            }
        )
    return out


def save_patrol_config(
    data_dir: Path,
    engagement_id: str,
    *,
    suite_name: str,
    cases: Sequence[Mapping[str, Any]],
    workspace_subdir: str = "",
    schedule: str = "daily",
    min_pass_rate: float = 1.0,
    enabled: bool = True,
    notify_on_alert: bool = True,
    owner: str = "fde@local",
    updated_by: str = "fde@local",
) -> dict[str, Any]:
    """保存某 Engagement 的自动回归巡检配置（原子写 + 跨进程锁）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise OperatePatrolError("invalid", str(exc)) from exc

    clean_suite = _clean_str(suite_name, "suite_name", required=True, max_len=120)
    clean_schedule = _clean_str(schedule or "daily", "schedule", required=True, max_len=32).lower()
    if clean_schedule not in PATROL_SCHEDULES:
        raise OperatePatrolError("invalid", f"schedule 必须是 {PATROL_SCHEDULES} 之一")
    if isinstance(min_pass_rate, bool) or not isinstance(min_pass_rate, (int, float)):
        raise OperatePatrolError("invalid", "min_pass_rate 必须是数值")
    rate = float(min_pass_rate)
    if rate <= 0.0 or rate > 1.0:
        raise OperatePatrolError("invalid", "min_pass_rate 必须在 (0, 1] 范围内")

    clean_subdir = _clean_str(workspace_subdir, "workspace_subdir", max_len=200)
    resolve_jailed_workspace(data_dir, eid, clean_subdir)
    clean_cases = _normalize_cases(cases, eid)
    clean_owner = _clean_str(owner or "fde@local", "owner", required=True, max_len=200)
    clean_actor = _clean_str(updated_by or "fde@local", "updated_by", required=True, max_len=200)

    cfg_file = patrol_config_path(data_dir, eid)
    with process_file_lock(store._fde_lock_path(cfg_file)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except (ValueError, TypeError, OSError) as exc:
            raise OperatePatrolError("not_found", f"Engagement 不存在：{eid}") from exc

        doc: dict[str, Any] = {
            "schema_version": PATROL_SCHEMA_VERSION,
            "engagement_id": eid,
            "enabled": bool(enabled),
            "schedule": clean_schedule,
            "suite_name": clean_suite,
            "workspace_subdir": clean_subdir,
            "min_pass_rate": round(rate, 4),
            "notify_on_alert": bool(notify_on_alert),
            "owner": clean_owner,
            "cases": clean_cases,
            "updated_by": clean_actor,
            "updated_at": _now_iso(),
        }
        atomic_write_json(cfg_file, doc, ensure_ascii=False, indent=2)
    return doc


def load_patrol_config(data_dir: Path, engagement_id: str) -> tuple[str, dict[str, Any] | None]:
    """只读读取巡检配置：返回 `(status, doc)`，status ∈ none / valid / corrupt。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError:
        return "corrupt", None
    cfg_file = patrol_config_path(data_dir, eid)
    if not cfg_file.is_file():
        return "none", None
    try:
        raw = json.loads(cfg_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("engagement_id") != eid:
            return "corrupt", None
        if str(raw.get("schedule") or "") not in PATROL_SCHEDULES:
            return "corrupt", None
        rate = raw.get("min_pass_rate")
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not (0.0 < float(rate) <= 1.0):
            return "corrupt", None
        resolve_jailed_workspace(data_dir, eid, str(raw.get("workspace_subdir") or ""))
        _normalize_cases(raw.get("cases"), eid)
        return "valid", raw
    except (OSError, ValueError, OperatePatrolError):
        return "corrupt", None


def _read_patrol_runs_unlocked(data_dir: Path, engagement_id: str) -> tuple[str, list[dict[str, Any]]]:
    runs_file = patrol_runs_path(data_dir, engagement_id)
    if not runs_file.is_file():
        return "none", []
    rows: list[dict[str, Any]] = []
    try:
        for line in runs_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict) or item.get("engagement_id") != engagement_id:
                raise ValueError("invalid patrol run line")
            rows.append(item)
        return "valid", rows
    except (OSError, ValueError):
        return "corrupt", []


def run_engagement_patrol(
    data_dir: Path,
    engagement_id: str,
    *,
    patrol_id: str = "",
    actor: str = "patrol@local",
    notify: bool | None = None,
) -> dict[str, Any]:
    """对单个 Engagement 执行一次真实确定性回归巡检，落账并按需发送脱敏告警。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise OperatePatrolError("invalid", str(exc)) from exc

    cfg_status, cfg = load_patrol_config(data_dir, eid)
    if cfg_status == "none":
        raise OperatePatrolError("patrol_not_configured", f"Engagement {eid} 尚未配置自动回归巡检")
    if cfg_status == "corrupt" or cfg is None:
        raise OperatePatrolError("corrupt", f"Engagement {eid} 的巡检配置损坏（fail-closed）")

    workspace = resolve_jailed_workspace(data_dir, eid, str(cfg.get("workspace_subdir") or ""))
    if not workspace.is_dir():
        raise OperatePatrolError("invalid_workspace", f"巡检工作区目录不存在：{cfg.get('workspace_subdir') or '.'}")

    clean_actor = _clean_str(actor or "patrol@local", "actor", required=True, max_len=200)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    raw_pid = _clean_str(patrol_id, "patrol_id", max_len=80) or f"patrol-{stamp}"
    try:
        pid = store.validate_safe_id(raw_pid, "patrol_id")
    except ValueError as exc:
        raise OperatePatrolError("invalid", str(exc)) from exc

    runs_status, existing_runs = _read_patrol_runs_unlocked(data_dir, eid)
    if runs_status == "corrupt":
        raise OperatePatrolError("corrupt", "patrol-runs.jsonl 已损坏（fail-closed）")
    if any(r.get("patrol_id") == pid for r in existing_runs):
        raise OperatePatrolError("already_exists", f"巡检批次已存在：{pid}")

    eval_rid = f"pr-{pid}"
    try:
        eval_res = eval_evidence.execute_eval_run(
            Path(data_dir),
            eid,
            run_id=eval_rid,
            suite_name=str(cfg["suite_name"]),
            suite_version="patrol",
            workspace=workspace,
            cases=cfg["cases"],
            actor=clean_actor,
            auto_record_evidence=False,
        )
    except eval_evidence.EvalEvidenceError as exc:
        raise OperatePatrolError(exc.code, str(exc)) from exc

    er = eval_res["eval_run"]
    drift_reasons: list[str] = []
    min_rate = float(cfg["min_pass_rate"])
    if float(er["pass_rate"]) < min_rate or er["verdict"] != "PASS":
        drift_reasons.append(f"eval_below_threshold:{er['pass_rate']}<{min_rate}")
    reg_diff = er.get("regression_diff")
    regression_detected = bool((reg_diff or {}).get("regression_detected", False))
    if regression_detected:
        drift_reasons.append("eval_regression_detected")

    # 结合 Operate 复盘与紧急变更复盘逾期做综合运行态监测
    val_summary = value_operate.summarize_value_operate(Path(data_dir), eid)
    if val_summary is not None:
        if val_summary.get("status") == "corrupt":
            drift_reasons.append("value_operate_corrupt")
        else:
            latest_rev = val_summary.get("latest_review")
            if isinstance(latest_rev, Mapping):
                if latest_rev.get("drift_detected"):
                    drift_reasons.append(f"operate_drift:{latest_rev.get('window', '')}")
                if latest_rev.get("regression_passed") is False:
                    drift_reasons.append(f"operate_regression_failed:{latest_rev.get('window', '')}")
    try:
        rd = portal_readiness.client_readiness(Path(data_dir), eid)
        if rd.get("emergency_overdue"):
            drift_reasons.append("emergency_post_review_overdue")
    except Exception:  # noqa: BLE001 - readiness 不可用时不掩盖主评测结果
        pass

    status = "alert" if drift_reasons else "healthy"
    should_notify = bool(cfg.get("notify_on_alert", True)) if notify is None else bool(notify)
    alert_sent = False
    if status == "alert" and should_notify:
        alert_sent = portal_notifier.notify_portal_action(
            engagement_id=eid,
            action="operate_patrol_alert",
            object_id=pid,
            result=f"alert:{len(drift_reasons)}",
            actor_role="operate_patrol",
        )

    record: dict[str, Any] = {
        "schema_version": PATROL_SCHEMA_VERSION,
        "patrol_id": pid,
        "engagement_id": eid,
        "suite_name": str(cfg["suite_name"]),
        "eval_run_id": str(er["run_id"]),
        "artifact_sha256": str(er["artifact_sha256"]),
        "verdict": str(er["verdict"]),
        "pass_rate": float(er["pass_rate"]),
        "min_pass_rate": min_rate,
        "regression_detected": regression_detected,
        "drift_reasons": drift_reasons,
        "status": status,
        "alert_sent": alert_sent,
        "actor": clean_actor,
        "recorded_at": _now_iso(),
    }

    runs_file = patrol_runs_path(data_dir, eid)
    with process_file_lock(store._fde_lock_path(runs_file)):
        runs_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(runs_file, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise OperatePatrolError("io_error", "写入 patrol-runs.jsonl 失败") from exc

    return {
        "patrol_run": record,
        "eval_run": er,
    }


def run_portfolio_patrol(
    data_dir: Path,
    *,
    allowed_engagements: Sequence[str] | None = None,
    actor: str = "patrol@local",
    notify: bool | None = None,
) -> dict[str, Any]:
    """批量对授权范围内所有已启用巡检的项目运行回归巡检（单个失败不影响其他项目）。"""
    allowed_set = {str(x).strip() for x in (allowed_engagements or ()) if str(x).strip()}
    root = store.engagements_root(Path(data_dir))
    eids = (
        [
            child.name
            for child in sorted(root.iterdir(), key=lambda p: p.name)
            if child.is_dir() and (child / "engagement.json").is_file()
        ]
        if root.is_dir()
        else []
    )
    executed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    for idx, eid in enumerate(eids, start=1):
        if allowed_set and eid not in allowed_set:
            continue
        cfg_status, cfg = load_patrol_config(data_dir, eid)
        if cfg_status == "none":
            skipped.append({"engagement_id": eid, "reason": "not_configured"})
            continue
        if cfg_status == "corrupt" or cfg is None:
            errors.append({"engagement_id": eid, "code": "corrupt", "message": "巡检配置损坏"})
            continue
        if not cfg.get("enabled", True):
            skipped.append({"engagement_id": eid, "reason": "disabled"})
            continue
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        pid = f"batch-{stamp}-{idx}"
        try:
            res = run_engagement_patrol(
                data_dir,
                eid,
                patrol_id=pid,
                actor=actor,
                notify=notify,
            )
            executed.append(res["patrol_run"])
        except OperatePatrolError as exc:
            errors.append({"engagement_id": eid, "code": exc.code, "message": str(exc)})

    alerts = [r for r in executed if r["status"] == "alert"]
    return {
        "executed_count": len(executed),
        "healthy_count": len(executed) - len(alerts),
        "alert_count": len(alerts),
        "skipped_count": len(skipped),
        "error_count": len(errors),
        "runs": executed,
        "skipped": skipped,
        "errors": errors,
    }


def summarize_patrol(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读投影：汇总单个 Engagement 的巡检配置与最近巡检记录。"""
    cfg_status, cfg = load_patrol_config(data_dir, engagement_id)
    runs_status, rows = _read_patrol_runs_unlocked(data_dir, engagement_id)
    if cfg_status == "corrupt" or runs_status == "corrupt":
        return {
            "configured": cfg_status != "none",
            "enabled": False,
            "status": "corrupt",
            "schedule": "",
            "suite_name": "",
            "run_count": 0,
            "alert_active": True,
            "latest_run": None,
            "runs": [],
            "error": "patrol_files_corrupt",
        }
    if cfg_status == "none" or cfg is None:
        return {
            "configured": False,
            "enabled": False,
            "status": "none",
            "schedule": "",
            "suite_name": "",
            "run_count": len(rows),
            "alert_active": bool(rows and rows[-1].get("status") == "alert"),
            "latest_run": rows[-1] if rows else None,
            "runs": rows[-10:],
        }
    latest = rows[-1] if rows else None
    alert_active = bool(latest and latest.get("status") == "alert")
    status = "alert" if alert_active else ("healthy" if latest else "ready")
    return {
        "configured": True,
        "enabled": bool(cfg.get("enabled", True)),
        "status": status,
        "schedule": str(cfg.get("schedule") or ""),
        "suite_name": str(cfg.get("suite_name") or ""),
        "min_pass_rate": float(cfg.get("min_pass_rate") or 1.0),
        "run_count": len(rows),
        "alert_active": alert_active,
        "latest_run": latest,
        "runs": rows[-10:],
    }


__all__ = [
    "PATROL_SCHEMA_VERSION",
    "PATROL_SCHEDULES",
    "OperatePatrolError",
    "patrol_config_path",
    "patrol_runs_path",
    "resolve_jailed_workspace",
    "save_patrol_config",
    "load_patrol_config",
    "run_engagement_patrol",
    "run_portfolio_patrol",
    "summarize_patrol",
]
