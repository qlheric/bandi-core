"""版本化 EvalRun 账本、基线回归对比、失败聚类与可验真证据闭环（v0.8 · D-022 / D-028 / D-038）。

设计边界：
1. **复用单一确定性评测内核**：逐条 case 全部调用 `v2.eval.runner.run_case`（只读冻结断言，
   绝不重复造评测引擎，绝不接入主观 LLM Judge 充当硬门）；
2. **不可变落盘 + 真实字节 SHA-256**：
   - 每次运行写入 `<data_dir>/fde/engagements/<eid>/eval-runs/<run_id>.json`（已存在拒写），
     计算精确磁盘字节的 64 位 `artifact_sha256` 并追加至 `eval-runs/index.jsonl`；
   - `verify_eval_run_artifact` 重算文件字节哈希，篡改即 fail-closed 判 `corrupt`；
3. **回归对比与失败聚类**：
   - `failure_clusters` 按 `(assertion_type, failed_path_or_error)` 归类全部非 PASS 用例；
   - `regression_diff` 自动比对指定 `baseline_run_id`（或同 `suite_name` 上一次运行），
     精确标出 `newly_failed_cases`、`newly_passed_cases`、`pass_rate_delta` 与 `regression_detected`；
4. **两条可验真下游闭环**：
   - **自动转内部 Evidence**：仅当 `verdict == "PASS"` 且 `not regression_detected` 时，
     通过 `writer.record_evidence` 落盘 `visibility="internal"` 证据（带 `ard_version`/`ac_digests` 与事件账）；
   - **凭实测 EvalRun 晋级 AgentCard**：`promote_agent_with_eval_run` 先验真磁盘 SHA-256、
     拒绝篡改/未知/回归批次，再用实测 `pass_rate` 与 `artifact_sha256` 调用
     `agent_routing.transition_agent_status(..., target_status="verified")`（仍强制独立复核人禁自审）。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from v2.eval import runner as eval_runner

from . import agent_routing, store, writer
from .fs_lock import atomic_write_json, process_file_lock

EVAL_RUN_SCHEMA_VERSION = "0.8.0"


class EvalEvidenceError(ValueError):
    """版本化 EvalRun 落盘、验真、回归门禁或晋级错误。"""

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
        raise EvalEvidenceError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise EvalEvidenceError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise EvalEvidenceError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def eval_runs_dir(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(Path(data_dir), engagement_id) / "eval-runs"


def eval_run_path(data_dir: Path, engagement_id: str, run_id: str) -> Path:
    clean_rid = store.validate_safe_id(run_id, "run_id")
    return eval_runs_dir(data_dir, engagement_id) / f"{clean_rid}.json"


def eval_index_path(data_dir: Path, engagement_id: str) -> Path:
    return eval_runs_dir(data_dir, engagement_id) / "index.jsonl"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cluster_failures(results: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 (assertion_type, failed_path_or_error) 确定性聚类全部非 PASS 用例。"""
    buckets: dict[tuple[str, str], list[str]] = {}
    for row in results:
        if row.get("verdict") == "PASS":
            continue
        cid = str(row.get("case_id") or "")
        err = str(row.get("error") or "").strip()
        failed_checks = [c for c in (row.get("checks") or []) if not c.get("ok")]
        if failed_checks:
            for chk in failed_checks:
                key = (str(chk.get("name") or "assertion"), str(chk.get("path") or "<unknown>"))
                buckets.setdefault(key, [])
                if cid not in buckets[key]:
                    buckets[key].append(cid)
        else:
            key = ("runner_error", err[:120] or str(row.get("verdict") or "UNKNOWN"))
            buckets.setdefault(key, [])
            if cid not in buckets[key]:
                buckets[key].append(cid)
    clusters = [
        {
            "reason_type": rtype,
            "target": target,
            "count": len(cids),
            "case_ids": sorted(cids),
        }
        for (rtype, target), cids in buckets.items()
    ]
    clusters.sort(key=lambda c: (-c["count"], c["reason_type"], c["target"]))
    return clusters


def _compute_regression_diff(
    current_results: Sequence[dict[str, Any]],
    current_pass_rate: float,
    baseline_doc: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if baseline_doc is None:
        return None
    base_by_id = {
        str(r.get("case_id") or ""): str(r.get("verdict") or "")
        for r in (baseline_doc.get("results") or [])
        if isinstance(r, Mapping)
    }
    curr_by_id = {
        str(r.get("case_id") or ""): str(r.get("verdict") or "")
        for r in current_results
    }
    newly_failed = sorted(
        cid for cid, v in curr_by_id.items()
        if v != "PASS" and base_by_id.get(cid) == "PASS"
    )
    newly_passed = sorted(
        cid for cid, v in curr_by_id.items()
        if v == "PASS" and cid in base_by_id and base_by_id[cid] != "PASS"
    )
    base_rate = float(baseline_doc.get("pass_rate") or 0.0)
    delta = round(current_pass_rate - base_rate, 4)
    return {
        "baseline_run_id": str(baseline_doc.get("run_id") or ""),
        "baseline_pass_rate": base_rate,
        "pass_rate_delta": delta,
        "newly_failed_cases": newly_failed,
        "newly_passed_cases": newly_passed,
        "regression_detected": bool(newly_failed) or delta < 0.0,
    }


def _read_index_unlocked(data_dir: Path, engagement_id: str) -> tuple[str, list[dict[str, Any]]]:
    idx_path = eval_index_path(data_dir, engagement_id)
    if not idx_path.is_file():
        return "none", []
    rows: list[dict[str, Any]] = []
    try:
        for line in idx_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict) or item.get("engagement_id") != engagement_id:
                raise ValueError("invalid eval index entry")
            rows.append(item)
        return "valid", rows
    except (OSError, ValueError):
        return "corrupt", []


def execute_eval_run(
    data_dir: Path,
    engagement_id: str,
    *,
    run_id: str,
    suite_name: str,
    suite_version: str = "1.0.0",
    workspace: Path,
    cases: Sequence[eval_runner.EvalCase | Mapping[str, Any]],
    baseline_run_id: str = "",
    target_agent_id: str = "",
    ac_ids: Sequence[str] = (),
    actor: str = "fde@local",
    auto_record_evidence: bool = False,
) -> dict[str, Any]:
    """执行确定性评测套件，写入不可变 EvalRun JSON + 真实 SHA-256 索引，可选自动转内部 Evidence。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        rid = store.validate_safe_id(run_id, "run_id")
    except ValueError as exc:
        raise EvalEvidenceError("invalid", str(exc)) from exc

    clean_suite = _clean_str(suite_name, "suite_name", required=True, max_len=120)
    clean_ver = _clean_str(suite_version or "1.0.0", "suite_version", required=True, max_len=40)
    clean_actor = _clean_str(actor or "fde@local", "actor", required=True, max_len=200)
    clean_agent = _clean_str(target_agent_id, "target_agent_id", max_len=64)
    clean_baseline = _clean_str(baseline_run_id, "baseline_run_id", max_len=128)
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise EvalEvidenceError("invalid_workspace", f"评测工作区目录不存在：{ws}")
    if not isinstance(cases, (list, tuple)) or not cases:
        raise EvalEvidenceError("invalid", "cases 至少需要 1 条评测用例")

    parsed_cases: list[eval_runner.EvalCase] = []
    seen_case_ids: set[str] = set()
    for idx, raw_case in enumerate(cases):
        try:
            if isinstance(raw_case, eval_runner.EvalCase):
                case = raw_case
            elif isinstance(raw_case, Mapping):
                normalized_raw = dict(raw_case)
                if not str(normalized_raw.get("task_id") or "").strip():
                    normalized_raw["task_id"] = f"{eid}:{rid}"
                case = eval_runner.EvalCase.from_dict(normalized_raw)
            else:
                raise TypeError("case 必须是对象或 EvalCase")
            case.validate()
        except (eval_runner.EvalError, TypeError, ValueError) as exc:
            raise EvalEvidenceError("invalid", f"cases[{idx}] 非法：{exc}") from exc
        if case.case_id in seen_case_ids:
            raise EvalEvidenceError("invalid", f"重复 case_id：{case.case_id}")
        seen_case_ids.add(case.case_id)
        parsed_cases.append(case)

    results = [eval_runner.run_case(case, ws).as_dict() for case in parsed_cases]
    total = len(results)
    passed = sum(1 for r in results if r["verdict"] == "PASS")
    failed = sum(1 for r in results if r["verdict"] == "FAIL")
    unknown = total - passed - failed
    pass_rate = round(passed / float(total), 4)
    overall_verdict = "PASS" if passed == total else ("UNKNOWN" if unknown > 0 and failed == 0 else "FAIL")
    clusters = _cluster_failures(results)

    run_file = eval_run_path(data_dir, eid, rid)
    idx_file = eval_index_path(data_dir, eid)
    with process_file_lock(store._fde_lock_path(run_file)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except (ValueError, TypeError, OSError) as exc:
            raise EvalEvidenceError("not_found", f"Engagement 不存在：{eid}") from exc
        if run_file.exists():
            raise EvalEvidenceError("already_exists", f"EvalRun 已存在（不可覆盖）：{rid}")

        idx_status, existing_index = _read_index_unlocked(data_dir, eid)
        if idx_status == "corrupt":
            raise EvalEvidenceError("corrupt", "eval-runs/index.jsonl 已损坏（fail-closed）")

        baseline_doc: dict[str, Any] | None = None
        if clean_baseline:
            bpath = eval_run_path(data_dir, eid, clean_baseline)
            if not bpath.is_file():
                raise EvalEvidenceError("not_found", f"基线 EvalRun 不存在：{clean_baseline}")
            try:
                baseline_doc = json.loads(bpath.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise EvalEvidenceError("corrupt", f"基线 EvalRun 损坏：{clean_baseline}") from exc
        else:
            prev_same_suite = [r for r in existing_index if r.get("suite_name") == clean_suite]
            if prev_same_suite:
                prev_rid = str(prev_same_suite[-1].get("run_id") or "")
                bpath = eval_run_path(data_dir, eid, prev_rid)
                if bpath.is_file():
                    try:
                        baseline_doc = json.loads(bpath.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        baseline_doc = None

        regression_diff = _compute_regression_diff(results, pass_rate, baseline_doc)
        recorded_at = _now_iso()
        run_doc: dict[str, Any] = {
            "schema_version": EVAL_RUN_SCHEMA_VERSION,
            "run_id": rid,
            "engagement_id": eid,
            "suite_name": clean_suite,
            "suite_version": clean_ver,
            "target_agent_id": clean_agent,
            "ac_ids": [str(a).strip() for a in (ac_ids or ()) if str(a).strip()],
            "actor": clean_actor,
            "recorded_at": recorded_at,
            "verdict": overall_verdict,
            "total_cases": total,
            "passed_cases": passed,
            "failed_cases": failed,
            "unknown_cases": unknown,
            "pass_rate": pass_rate,
            "failure_clusters": clusters,
            "regression_diff": regression_diff,
            "results": results,
        }
        atomic_write_json(run_file, run_doc, ensure_ascii=False, indent=2)
        artifact_sha256 = _sha256_file(run_file)

        index_entry: dict[str, Any] = {
            "run_id": rid,
            "engagement_id": eid,
            "suite_name": clean_suite,
            "suite_version": clean_ver,
            "target_agent_id": clean_agent,
            "verdict": overall_verdict,
            "total_cases": total,
            "passed_cases": passed,
            "failed_cases": failed,
            "unknown_cases": unknown,
            "pass_rate": pass_rate,
            "regression_detected": bool((regression_diff or {}).get("regression_detected", False)),
            "artifact_relpath": f"eval-runs/{rid}.json",
            "artifact_sha256": artifact_sha256,
            "actor": clean_actor,
            "recorded_at": recorded_at,
        }
        idx_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(idx_file, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(index_entry, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            run_file.unlink(missing_ok=True)
            raise EvalEvidenceError("io_error", "写入 eval-runs/index.jsonl 失败，已回滚产物") from exc

    recorded_evidence: dict[str, Any] | None = None
    if auto_record_evidence:
        if not run_doc["ac_ids"]:
            raise EvalEvidenceError("invalid", "auto_record_evidence=True 时必须提供非空 ac_ids")
        if overall_verdict != "PASS":
            raise EvalEvidenceError(
                "eval_not_passed",
                f"评测未全量通过（verdict={overall_verdict}, pass_rate={pass_rate}），拒绝自动登记 AC 证据",
            )
        if regression_diff and regression_diff.get("regression_detected"):
            raise EvalEvidenceError(
                "eval_regression_detected",
                "检测到相对基线回归，拒绝自动登记 AC 证据",
            )
        try:
            ev = writer.record_evidence(
                Path(data_dir),
                eid,
                evidence_id=f"ev-eval-{rid}",
                ac_ids=run_doc["ac_ids"],
                kind="eval",
                ref=f"eval-runs/{rid}.json",
                sha256=artifact_sha256,
                visibility="internal",
                actor=clean_actor,
            )
        except writer.FdeWriteError as exc:
            raise EvalEvidenceError(exc.code, str(exc)) from exc
        recorded_evidence = ev.as_dict()

    return {
        "eval_run": {**run_doc, "artifact_relpath": f"eval-runs/{rid}.json", "artifact_sha256": artifact_sha256},
        "evidence": recorded_evidence,
    }


def verify_eval_run_artifact(data_dir: Path, engagement_id: str, run_id: str) -> dict[str, Any]:
    """校验 EvalRun 产物文件存在、JSON 合法且磁盘字节 SHA-256 与索引完全匹配（防篡改 fail-closed）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        rid = store.validate_safe_id(run_id, "run_id")
    except ValueError as exc:
        raise EvalEvidenceError("invalid", str(exc)) from exc

    idx_status, rows = _read_index_unlocked(data_dir, eid)
    if idx_status == "corrupt":
        raise EvalEvidenceError("corrupt", "eval-runs/index.jsonl 已损坏")
    entry = next((r for r in rows if r.get("run_id") == rid), None)
    if entry is None:
        raise EvalEvidenceError("not_found", f"EvalRun 未在索引中登记：{rid}")
    run_file = eval_run_path(data_dir, eid, rid)
    if not run_file.is_file():
        raise EvalEvidenceError("corrupt", f"EvalRun 产物文件缺失：{rid}")
    actual_sha = _sha256_file(run_file)
    expected_sha = str(entry.get("artifact_sha256") or "")
    if not expected_sha or actual_sha != expected_sha:
        raise EvalEvidenceError("integrity_error", f"EvalRun 产物哈希校验失败（可能已被篡改）：{rid}")
    try:
        doc = json.loads(run_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalEvidenceError("corrupt", f"EvalRun JSON 损坏：{rid}") from exc
    if not isinstance(doc, dict) or doc.get("run_id") != rid or doc.get("engagement_id") != eid:
        raise EvalEvidenceError("corrupt", f"EvalRun 元数据不匹配：{rid}")
    return {
        "verified": True,
        "artifact_sha256": actual_sha,
        "artifact_relpath": f"eval-runs/{rid}.json",
        "eval_run": doc,
    }


def promote_agent_with_eval_run(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
    *,
    agent_id: str,
    actor: str,
    reviewed_by: str,
    reason: str = "",
) -> dict[str, Any]:
    """凭已落盘并验真 SHA-256 的真实 EvalRun 晋级候选 AgentCard 至 verified（仍强制独立复核人）。"""
    verified = verify_eval_run_artifact(Path(data_dir), engagement_id, run_id)
    doc = verified["eval_run"]
    if doc.get("unknown_cases", 0) > 0:
        raise EvalEvidenceError("eval_evidence_required", "EvalRun 含 UNKNOWN 未决用例，禁止用于员工晋级")
    reg = doc.get("regression_diff")
    if isinstance(reg, Mapping) and reg.get("regression_detected"):
        raise EvalEvidenceError("eval_regression_detected", "EvalRun 存在相对基线回归，禁止用于员工晋级")
    target_in_run = str(doc.get("target_agent_id") or "").strip()
    if target_in_run and target_in_run != str(agent_id or "").strip():
        raise EvalEvidenceError(
            "agent_mismatch",
            f"EvalRun 绑定的 target_agent_id={target_in_run} 与目标员工 {agent_id} 不一致",
        )
    suite_ref = f"{doc['engagement_id']}:{verified['artifact_relpath']}#{doc['suite_name']}@{doc['suite_version']}"
    try:
        card = agent_routing.transition_agent_status(
            Path(data_dir),
            agent_id,
            target_status="verified",
            actor=actor,
            reviewed_by=reviewed_by,
            eval_suite_ref=suite_ref,
            eval_artifact_sha256=verified["artifact_sha256"],
            pass_rate=float(doc["pass_rate"]),
            reason=reason or f"凭已验真 EvalRun {run_id} 晋级",
        )
    except agent_routing.AgentRoutingError as exc:
        raise EvalEvidenceError(exc.code, str(exc)) from exc
    return {
        "agent": card,
        "eval_run_id": run_id,
        "artifact_sha256": verified["artifact_sha256"],
        "pass_rate": float(doc["pass_rate"]),
    }


def summarize_eval_runs(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读投影：汇总某 Engagement 的版本化 EvalRun 记录与最新回归态势。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError:
        return {"status": "none", "run_count": 0, "latest_run": None, "regression_detected": False, "runs": []}
    idx_status, rows = _read_index_unlocked(Path(data_dir), eid)
    if idx_status == "corrupt":
        return {
            "status": "corrupt",
            "run_count": 0,
            "latest_run": None,
            "regression_detected": True,
            "runs": [],
            "error": "eval_runs_index_corrupt",
        }
    if not rows:
        return {"status": "none", "run_count": 0, "latest_run": None, "regression_detected": False, "runs": []}
    latest = rows[-1]
    latest_clusters: list[dict[str, Any]] = []
    latest_reg: dict[str, Any] | None = None
    try:
        raw_doc = json.loads(eval_run_path(Path(data_dir), eid, str(latest["run_id"])).read_text(encoding="utf-8"))
        if isinstance(raw_doc, dict):
            latest_clusters = list(raw_doc.get("failure_clusters") or [])
            reg = raw_doc.get("regression_diff")
            latest_reg = dict(reg) if isinstance(reg, dict) else None
    except (OSError, ValueError):
        pass
    latest_enriched = {
        **latest,
        "failure_clusters": latest_clusters,
        "regression_diff": latest_reg,
    }
    return {
        "status": "valid",
        "run_count": len(rows),
        "latest_run": latest_enriched,
        "regression_detected": bool(latest.get("regression_detected", False)),
        "runs": rows[-20:],
    }


__all__ = [
    "EVAL_RUN_SCHEMA_VERSION",
    "EvalEvidenceError",
    "eval_runs_dir",
    "eval_run_path",
    "eval_index_path",
    "execute_eval_run",
    "verify_eval_run_artifact",
    "promote_agent_with_eval_run",
    "summarize_eval_runs",
]
