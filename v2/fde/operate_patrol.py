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
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from v2.eval import runner as eval_runner
from v2.portal import notifier as portal_notifier
from v2.portal import readiness as portal_readiness

from . import eval_evidence, golden_eval, state_io, store, value_operate
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock

PATROL_SCHEMA_VERSION = "0.9.0"
PATROL_SCHEDULES: tuple[str, ...] = ("manual", "daily", "weekly")
_SAFE_SUBDIR_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_VERDICTS: frozenset[str] = frozenset({"PASS", "FAIL", "UNKNOWN"})
_VALID_PATROL_STATUSES: frozenset[str] = frozenset({"healthy", "alert"})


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
    # P2：先四舍五入再校验 (0, 1]，避免极小正数落盘为 0.0 导致重读即 corrupt
    rate = round(float(min_pass_rate), 4)
    if rate <= 0.0 or rate > 1.0:
        raise OperatePatrolError("invalid", "min_pass_rate 必须在 (0, 1] 范围内（保留 4 位小数后需 > 0）")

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
            "min_pass_rate": rate,
            "notify_on_alert": bool(notify_on_alert),
            "owner": clean_owner,
            "cases": clean_cases,
            "updated_by": clean_actor,
            "updated_at": _now_iso(),
        }
        state_io.write_json_doc(
            Path(data_dir),
            namespace="patrol_config",
            doc_key=eid,
            engagement_id=eid,
            file_path=cfg_file,
            payload=doc,
            ensure_ascii=False,
            indent=2,
        )
    return doc


def load_patrol_config(data_dir: Path, engagement_id: str) -> tuple[str, dict[str, Any] | None]:
    """只读读取巡检配置：返回 `(status, doc)`，status ∈ none / valid / corrupt。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError:
        return "corrupt", None
    cfg_file = patrol_config_path(data_dir, eid)
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="patrol_config",
            doc_key=eid,
            file_path=cfg_file,
        )
        if raw is None:
            return "none", None
        if raw.get("engagement_id") != eid:
            return "corrupt", None
        if not isinstance(raw.get("schema_version"), str) or not raw["schema_version"].strip():
            return "corrupt", None
        if not isinstance(raw.get("suite_name"), str) or not raw["suite_name"].strip():
            return "corrupt", None
        if not isinstance(raw.get("enabled"), bool) or not isinstance(raw.get("notify_on_alert"), bool):
            return "corrupt", None
        if str(raw.get("schedule") or "") not in PATROL_SCHEDULES:
            return "corrupt", None
        rate = raw.get("min_pass_rate")
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not (0.0 < float(rate) <= 1.0):
            return "corrupt", None
        resolve_jailed_workspace(data_dir, eid, str(raw.get("workspace_subdir") or ""))
        _normalize_cases(raw.get("cases"), eid)
        return "valid", raw
    except (OSError, ValueError, OperatePatrolError, state_io.StateIoError):
        return "corrupt", None


def _validate_patrol_run_item(item: Any, engagement_id: str) -> dict[str, Any]:
    """v1.0.0 GA P0-2：逐条校验巡检账本必填字段、类型、枚举及状态逻辑自洽（防损坏被判健康）。"""
    if not isinstance(item, dict) or item.get("engagement_id") != engagement_id:
        raise ValueError("invalid patrol run engagement_id")
    pid = item.get("patrol_id")
    suite = item.get("suite_name")
    eval_rid = item.get("eval_run_id")
    sha = item.get("artifact_sha256")
    verdict = item.get("verdict")
    pass_rate = item.get("pass_rate")
    min_rate = item.get("min_pass_rate")
    reg = item.get("regression_detected")
    reasons = item.get("drift_reasons")
    status = item.get("status")
    recorded_at = item.get("recorded_at")

    if not isinstance(pid, str) or not pid.strip():
        raise ValueError("missing patrol_id")
    if not isinstance(suite, str) or not suite.strip():
        raise ValueError("missing suite_name")
    if not isinstance(eval_rid, str) or not eval_rid.strip():
        raise ValueError("missing eval_run_id")
    if not isinstance(sha, str) or not _SHA256_RE.match(sha):
        raise ValueError("invalid artifact_sha256")
    if verdict not in _VALID_VERDICTS:
        raise ValueError("invalid verdict")
    if isinstance(pass_rate, bool) or not isinstance(pass_rate, (int, float)) or not (0.0 <= float(pass_rate) <= 1.0):
        raise ValueError("invalid pass_rate")
    if isinstance(min_rate, bool) or not isinstance(min_rate, (int, float)) or not (0.0 < float(min_rate) <= 1.0):
        raise ValueError("invalid min_pass_rate")
    if not isinstance(reg, bool):
        raise ValueError("invalid regression_detected")
    if not isinstance(reasons, list) or not all(isinstance(x, str) for x in reasons):
        raise ValueError("invalid drift_reasons")
    if status not in _VALID_PATROL_STATUSES:
        raise ValueError("invalid status")
    if not isinstance(recorded_at, str) or not recorded_at.strip():
        raise ValueError("missing recorded_at")
    if status == "healthy" and (reasons or verdict != "PASS" or float(pass_rate) < float(min_rate) or reg):
        raise ValueError("inconsistent healthy patrol record")
    return item


def _read_patrol_runs_unlocked(data_dir: Path, engagement_id: str) -> tuple[str, list[dict[str, Any]]]:
    runs_file = patrol_runs_path(data_dir, engagement_id)
    rows: list[dict[str, Any]] = []
    seen_pids: set[str] = set()
    by_pid: dict[str, dict[str, Any]] = {}
    try:
        existed, raw_items = state_io.read_jsonl_records(
            Path(data_dir),
            namespace="patrol_runs",
            file_path=runs_file,
            engagement_id=engagement_id,
        )
        if not existed:
            return "none", []
        for raw_obj in raw_items:
            if isinstance(raw_obj, dict) and "_patch_patrol_id" in raw_obj:
                target_pid = str(raw_obj.get("_patch_patrol_id") or "")
                if target_pid in by_pid and isinstance(raw_obj.get("alert_sent"), bool):
                    by_pid[target_pid]["alert_sent"] = raw_obj["alert_sent"]
                continue
            item = _validate_patrol_run_item(raw_obj, engagement_id)
            pid = str(item["patrol_id"])
            if pid in seen_pids:
                raise ValueError("duplicate patrol_id")
            seen_pids.add(pid)
            rows.append(item)
            by_pid[pid] = item
        return "valid", rows
    except (OSError, ValueError, state_io.StateIoError):
        return "corrupt", []


def _write_patrol_runs_atomic(runs_file: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    content = "".join(
        json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n"
        for item in rows
    )
    atomic_write_text(runs_file, content)


def run_engagement_patrol(
    data_dir: Path,
    engagement_id: str,
    *,
    patrol_id: str = "",
    actor: str = "patrol@local",
    notify: bool | None = None,
) -> dict[str, Any]:
    """对单个 Engagement 执行一次真实确定性回归巡检，锁内去重+先原子落账再脱敏告警。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise OperatePatrolError("invalid", str(exc)) from exc

    clean_actor = _clean_str(actor or "patrol@local", "actor", required=True, max_len=200)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    raw_pid = _clean_str(patrol_id, "patrol_id", max_len=80) or f"patrol-{stamp}-{uuid.uuid4().hex[:6]}"
    try:
        pid = store.validate_safe_id(raw_pid, "patrol_id")
    except ValueError as exc:
        raise OperatePatrolError("invalid", str(exc)) from exc

    runs_file = patrol_runs_path(data_dir, eid)
    with process_file_lock(store._fde_lock_path(runs_file)):
        cfg_status, cfg = load_patrol_config(data_dir, eid)
        if cfg_status == "none":
            raise OperatePatrolError("patrol_not_configured", f"Engagement {eid} 尚未配置自动回归巡检")
        if cfg_status == "corrupt" or cfg is None:
            raise OperatePatrolError("corrupt", f"Engagement {eid} 的巡检配置损坏（fail-closed）")

        workspace = resolve_jailed_workspace(data_dir, eid, str(cfg.get("workspace_subdir") or ""))
        if not workspace.is_dir():
            raise OperatePatrolError("invalid_workspace", f"巡检工作区目录不存在：{cfg.get('workspace_subdir') or '.'}")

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
        actual_rate = float(er["pass_rate"])
        if actual_rate < min_rate:
            drift_reasons.append(f"eval_below_threshold:{actual_rate}<{min_rate}")
        if er["verdict"] != "PASS":
            drift_reasons.append(f"eval_verdict_not_pass:{er['verdict']}")
        reg_diff = er.get("regression_diff")
        regression_detected = bool((reg_diff or {}).get("regression_detected", False))
        if regression_detected:
            drift_reasons.append("eval_regression_detected")

        # 结合 Operate 复盘与紧急变更复盘逾期做综合运行态监测（异常不静默吞没）
        try:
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
        except Exception:  # noqa: BLE001 - 复盘子系统异常记入 drift_reasons，不遮蔽主评测落账
            drift_reasons.append("value_operate_unavailable")

        try:
            rd = portal_readiness.client_readiness(Path(data_dir), eid)
            if rd.get("emergency_overdue"):
                drift_reasons.append("emergency_post_review_overdue")
        except Exception:  # noqa: BLE001 - readiness 异常不可视作无逾期，显式记入告警原因
            drift_reasons.append("readiness_unavailable")

        try:
            gs_summary = golden_eval.summarize_golden_and_shadow_diff(Path(data_dir), eid)
            if gs_summary.get("status") == "corrupt":
                drift_reasons.append("golden_eval_corrupt")
            elif gs_summary.get("regression_blocked"):
                drift_reasons.append("shadow_diff_regression_blocked")
        except Exception:  # noqa: BLE001 - 黄金影子回归子系统异常显式记入告警，不静默放行
            drift_reasons.append("golden_eval_unavailable")

        status = "alert" if drift_reasons else "healthy"
        should_notify = bool(cfg.get("notify_on_alert", True)) if notify is None else bool(notify)

        record: dict[str, Any] = {
            "schema_version": PATROL_SCHEMA_VERSION,
            "patrol_id": pid,
            "engagement_id": eid,
            "suite_name": str(cfg["suite_name"]),
            "eval_run_id": str(er["run_id"]),
            "artifact_sha256": str(er["artifact_sha256"]),
            "verdict": str(er["verdict"]),
            "pass_rate": actual_rate,
            "min_pass_rate": min_rate,
            "regression_detected": regression_detected,
            "drift_reasons": drift_reasons,
            "status": status,
            "alert_sent": False,
            "actor": clean_actor,
            "recorded_at": _now_iso(),
        }

        # v1.0.0 GA P0/P1-4：先原子持久化巡检记录，再在锁外执行 fail-open 脱敏通知（通知异常绝不丢账）
        try:
            if state_io.is_ha_mode(Path(data_dir)):
                state_io.append_jsonl_record(
                    Path(data_dir),
                    namespace="patrol_runs",
                    file_path=runs_file,
                    record=record,
                    engagement_id=eid,
                )
            else:
                _write_patrol_runs_atomic(runs_file, [*existing_runs, record])
        except (OSError, state_io.StateIoError) as exc:
            raise OperatePatrolError("io_error", "原子写入 patrol-runs.jsonl 失败") from exc

    if status == "alert" and should_notify:
        alert_sent = False
        try:
            alert_sent = bool(
                portal_notifier.notify_portal_action(
                    engagement_id=eid,
                    action="operate_patrol_alert",
                    object_id=pid,
                    result=f"alert:{len(drift_reasons)}",
                    actor_role="operate_patrol",
                )
            )
        except Exception:  # noqa: BLE001 - 通知渠道失败绝不阻断或丢弃已落账巡检
            alert_sent = False
        if alert_sent:
            record["alert_sent"] = True
            with process_file_lock(store._fde_lock_path(runs_file)):
                if state_io.is_ha_mode(Path(data_dir)):
                    try:
                        state_io.append_jsonl_record(
                            Path(data_dir),
                            namespace="patrol_runs",
                            file_path=runs_file,
                            record={"_patch_patrol_id": pid, "alert_sent": True},
                            engagement_id=eid,
                        )
                    except state_io.StateIoError:
                        pass
                else:
                    cur_status, cur_rows = _read_patrol_runs_unlocked(data_dir, eid)
                    if cur_status == "valid":
                        for row in cur_rows:
                            if row.get("patrol_id") == pid:
                                row["alert_sent"] = True
                                break
                        try:
                            _write_patrol_runs_atomic(runs_file, cur_rows)
                        except OSError:
                            pass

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
    """批量对授权范围内所有已启用巡检的项目运行回归巡检（None=全范围，[]=零范围 fail-closed）。"""
    allowed_set = (
        {str(x).strip() for x in allowed_engagements if str(x).strip()}
        if allowed_engagements is not None
        else None
    )
    root = store.engagements_root(Path(data_dir))
    _ = root
    eids = store.list_engagement_ids(Path(data_dir))
    executed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    eligible: list[tuple[int, str, str]] = []

    for idx, eid in enumerate(eids, start=1):
        if allowed_set is not None and eid not in allowed_set:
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
        pid = f"batch-{stamp}-{idx}-{uuid.uuid4().hex[:6]}"
        eligible.append((idx, eid, pid))

    def _run_one(item: tuple[int, str, str]) -> tuple[str, dict[str, Any]]:
        _i, target_eid, target_pid = item
        try:
            res = run_engagement_patrol(
                data_dir,
                target_eid,
                patrol_id=target_pid,
                actor=actor,
                notify=notify,
            )
            return "ok", res["patrol_run"]
        except OperatePatrolError as exc:
            return "error", {"engagement_id": target_eid, "code": exc.code, "message": str(exc)}

    if len(eligible) >= 2:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(4, len(eligible)), thread_name_prefix="bandi-patrol") as pool:
            outcomes = list(pool.map(_run_one, eligible))
    else:
        outcomes = [_run_one(item) for item in eligible]

    for status_tag, payload in outcomes:
        if status_tag == "ok":
            executed.append(payload)
        else:
            errors.append(payload)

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
    """只读投影：在统一锁下汇总单个 Engagement 的巡检配置与最近巡检记录。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError:
        return {
            "configured": False,
            "enabled": False,
            "status": "corrupt",
            "schedule": "",
            "suite_name": "",
            "run_count": 0,
            "alert_active": True,
            "latest_run": None,
            "runs": [],
            "error": "invalid_engagement_id",
        }
    runs_file = patrol_runs_path(data_dir, eid)
    with process_file_lock(store._fde_lock_path(runs_file)):
        cfg_status, cfg = load_patrol_config(data_dir, eid)
        runs_status, rows = _read_patrol_runs_unlocked(data_dir, eid)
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
    latest = rows[-1] if rows else None
    alert_active = bool(latest and latest.get("status") == "alert")
    golden_shadow = golden_eval.summarize_golden_and_shadow_diff(Path(data_dir), eid)
    if cfg_status == "none" or cfg is None:
        return {
            "configured": False,
            "enabled": False,
            "status": "alert" if (alert_active or golden_shadow.get("regression_blocked")) else "none",
            "schedule": "",
            "suite_name": "",
            "run_count": len(rows),
            "alert_active": alert_active or bool(golden_shadow.get("regression_blocked")),
            "latest_run": latest,
            "runs": rows[-10:],
            "golden_shadow_diff": golden_shadow,
        }
    status = "alert" if (alert_active or golden_shadow.get("regression_blocked")) else ("healthy" if latest else "ready")
    return {
        "configured": True,
        "enabled": bool(cfg.get("enabled", True)),
        "status": status,
        "schedule": str(cfg.get("schedule") or ""),
        "suite_name": str(cfg.get("suite_name") or ""),
        "min_pass_rate": float(cfg.get("min_pass_rate") or 1.0),
        "run_count": len(rows),
        "alert_active": alert_active or bool(golden_shadow.get("regression_blocked")),
        "latest_run": latest,
        "runs": rows[-10:],
        "golden_shadow_diff": golden_shadow,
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
