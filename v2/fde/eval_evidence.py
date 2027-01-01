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

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from v2.eval import runner as eval_runner

from . import agent_routing, state_io, store, writer
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock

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


def _recompute_pass_rate(results: Sequence[Any]) -> float:
    valid = [r for r in results if isinstance(r, Mapping)]
    if not valid:
        return 0.0
    passed = sum(1 for r in valid if r.get("verdict") == "PASS")
    return round(passed / float(len(valid)), 4)


def _compute_regression_diff(
    current_results: Sequence[dict[str, Any]],
    current_pass_rate: float,
    baseline_doc: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if baseline_doc is None:
        return None
    base_results = [r for r in (baseline_doc.get("results") or []) if isinstance(r, Mapping)]
    base_by_id = {
        str(r.get("case_id") or ""): str(r.get("verdict") or "")
        for r in base_results
        if str(r.get("case_id") or "")
    }
    curr_by_id = {
        str(r.get("case_id") or ""): str(r.get("verdict") or "")
        for r in current_results
    }
    newly_failed_present = [
        cid for cid, v in curr_by_id.items()
        if v != "PASS" and base_by_id.get(cid) == "PASS"
    ]
    # v4.4 Change 3：统一缺失基线锁——基线任意用例（无论原 PASS 还是原 FAIL）在本次缺失均判回归，
    # 彻底防删失败用例刷高通过率。
    missing_baseline_cases = sorted(
        cid for cid in base_by_id.keys()
        if cid not in curr_by_id
    )
    newly_failed = sorted(set(newly_failed_present) | set(missing_baseline_cases))
    newly_passed = sorted(
        cid for cid, v in curr_by_id.items()
        if v == "PASS" and cid in base_by_id and base_by_id[cid] != "PASS"
    )
    base_rate = _recompute_pass_rate(base_results) if base_results else float(baseline_doc.get("pass_rate") or 0.0)
    delta = round(current_pass_rate - base_rate, 4)
    return {
        "baseline_run_id": str(baseline_doc.get("run_id") or ""),
        "baseline_pass_rate": base_rate,
        "pass_rate_delta": delta,
        "newly_failed_cases": newly_failed,
        "missing_baseline_cases": missing_baseline_cases,
        "newly_passed_cases": newly_passed,
        "regression_detected": bool(newly_failed) or delta < 0.0,
    }


def _read_index_unlocked(data_dir: Path, engagement_id: str) -> tuple[str, list[dict[str, Any]]]:
    idx_path = eval_index_path(data_dir, engagement_id)
    rows: list[dict[str, Any]] = []
    seen_rids: set[str] = set()
    try:
        existed, raw_items = state_io.read_jsonl_records(
            Path(data_dir),
            namespace="eval_runs_index",
            file_path=idx_path,
            engagement_id=engagement_id,
        )
        if not existed:
            return "none", []
        for item in raw_items:
            if not isinstance(item, dict) or item.get("engagement_id") != engagement_id:
                raise ValueError("invalid eval index entry")
            rid = str(item.get("run_id") or "").strip()
            sha = str(item.get("artifact_sha256") or "").strip()
            if not rid or rid in seen_rids or len(sha) != 64:
                raise ValueError("duplicate or malformed eval index entry")
            seen_rids.add(rid)
            rows.append(item)
        return "valid", rows
    except (OSError, ValueError, state_io.StateIoError):
        return "corrupt", []


def _verify_eval_run_unlocked(
    data_dir: Path,
    eid: str,
    rid: str,
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """在已持有锁且已读索引的前提下，单次读取完成字节 SHA-256 校验与 JSON 解析（消除 TOCTOU）。"""
    entry = next((r for r in rows if r.get("run_id") == rid), None)
    if entry is None:
        raise EvalEvidenceError("not_found", f"EvalRun 未在索引中登记：{rid}")
    try:
        run_file = eval_run_path(data_dir, eid, rid)
    except ValueError as exc:
        raise EvalEvidenceError("invalid", str(exc)) from exc
    try:
        raw_bytes = state_io.read_raw_bytes_doc(
            Path(data_dir),
            namespace="eval_run_doc",
            doc_key=f"{eid}:{rid}",
            file_path=run_file,
        )
    except state_io.StateIoError as exc:
        raise EvalEvidenceError("corrupt", f"无法读取 EvalRun 产物：{rid}（{exc}）") from exc
    if raw_bytes is None:
        raise EvalEvidenceError("corrupt", f"EvalRun 产物文件缺失：{rid}")
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    expected_sha = str(entry.get("artifact_sha256") or "")
    if not expected_sha or actual_sha != expected_sha:
        raise EvalEvidenceError("integrity_error", f"EvalRun 产物哈希校验失败（可能已被篡改）：{rid}")
    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise EvalEvidenceError("corrupt", f"EvalRun JSON 损坏：{rid}") from exc
    if (
        not isinstance(doc, dict)
        or doc.get("run_id") != rid
        or doc.get("engagement_id") != eid
        or not isinstance(doc.get("results"), list)
        or not doc.get("results")
    ):
        raise EvalEvidenceError("corrupt", f"EvalRun 元数据或结果结构损坏：{rid}")
    return {
        "verified": True,
        "artifact_sha256": actual_sha,
        "artifact_relpath": f"eval-runs/{rid}.json",
        "eval_run": doc,
    }


def _write_index_atomic(idx_file: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    content = "".join(
        json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n"
        for item in entries
    )
    atomic_write_text(idx_file, content)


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
    """执行确定性评测套件，写入不可变 EvalRun JSON + 原子 SHA-256 索引，可选自动转内部 Evidence。"""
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
    if clean_baseline:
        try:
            clean_baseline = store.validate_safe_id(clean_baseline, "baseline_run_id")
        except ValueError as exc:
            raise EvalEvidenceError("invalid", str(exc)) from exc
    if isinstance(ac_ids, (str, bytes)):
        raise EvalEvidenceError("invalid", "ac_ids 必须是字符串列表")
    clean_ac_ids = [str(a).strip() for a in (ac_ids or ()) if str(a).strip()]
    # P1-5：静态前置参数校验在落盘前完成，避免非法请求消耗不可变 run_id
    if auto_record_evidence and not clean_ac_ids:
        raise EvalEvidenceError("invalid", "auto_record_evidence=True 时必须提供非空 ac_ids")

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

    sha_cache: dict[Path, str] = {}
    cache_lock = threading.Lock()
    eval_started = time.monotonic()
    if len(parsed_cases) >= 2:
        max_workers = min(8, len(parsed_cases))
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="bandi-eval") as pool:
            results = list(
                pool.map(
                    lambda c: eval_runner.run_case(
                        c,
                        ws,
                        resolved_workspace=ws,
                        sha_cache=sha_cache,
                        cache_lock=cache_lock,
                    ).as_dict(),
                    parsed_cases,
                )
            )
    else:
        results = [
            eval_runner.run_case(
                case,
                ws,
                resolved_workspace=ws,
                sha_cache=sha_cache,
                cache_lock=cache_lock,
            ).as_dict()
            for case in parsed_cases
        ]
    duration_ms = max(0, int((time.monotonic() - eval_started) * 1000))
    total_tokens = 0
    trajectory_summary: dict[str, dict[str, Any]] = {}
    case_fingerprints: dict[str, str] = {c_obj.case_id: c_obj.definition_fingerprint() for c_obj in parsed_cases}
    seen_traj_paths: set[tuple[str, str]] = set()
    for c_obj in parsed_cases:
        agg_tools: set[str] = set()
        agg_steps = 0
        agg_tna = False
        agg_tok = 0
        has_any_traj = False
        for a_obj in c_obj.assertions:
            if a_obj.type != "trajectory_assert":
                continue
            dedup_key = (c_obj.case_id, a_obj.path)
            if dedup_key in seen_traj_paths:
                continue
            seen_traj_paths.add(dedup_key)
            try:
                t_file = eval_runner._safe_path(ws, a_obj.path, resolved_base=ws)
                ok_tj, tj_doc = eval_runner._read_json_file(t_file)
                if ok_tj and isinstance(tj_doc, Mapping):
                    m_tj = eval_runner.extract_trajectory_metrics(tj_doc)
                    has_any_traj = True
                    agg_tools.update(m_tj["unique_tools"])
                    agg_steps += int(m_tj["steps"])
                    agg_tna = agg_tna or bool(m_tj["tool_not_allowed"])
                    if m_tj["tokens_present"] and m_tj["tokens_valid"]:
                        agg_tok += int(m_tj["total_tokens"])
            except (eval_runner.EvalError, OSError, ValueError, RecursionError):
                pass
        if has_any_traj:
            total_tokens += agg_tok
            trajectory_summary[c_obj.case_id] = {
                "tools": sorted(agg_tools),
                "steps": agg_steps,
                "tool_not_allowed": agg_tna,
                "total_tokens": agg_tok,
            }
    total = len(results)
    passed = sum(1 for r in results if r["verdict"] == "PASS")
    failed = sum(1 for r in results if r["verdict"] == "FAIL")
    unknown = total - passed - failed
    pass_rate = round(passed / float(total), 4)
    overall_verdict = "PASS" if passed == total else ("UNKNOWN" if unknown > 0 and failed == 0 else "FAIL")
    clusters = _cluster_failures(results)

    run_file = eval_run_path(data_dir, eid, rid)
    idx_file = eval_index_path(data_dir, eid)
    with process_file_lock(store._fde_lock_path(idx_file)):
        try:
            store.load_engagement(Path(data_dir), eid)
        except (ValueError, TypeError, OSError) as exc:
            raise EvalEvidenceError("not_found", f"Engagement 不存在：{eid}") from exc

        idx_status, existing_index = _read_index_unlocked(data_dir, eid)
        if idx_status == "corrupt":
            raise EvalEvidenceError("corrupt", "eval-runs/index.jsonl 已损坏（fail-closed）")
        existing_run_bytes = state_io.read_raw_bytes_doc(
            Path(data_dir),
            namespace="eval_run_doc",
            doc_key=f"{eid}:{rid}",
            file_path=run_file,
        )
        if existing_run_bytes is not None or any(r.get("run_id") == rid for r in existing_index):
            raise EvalEvidenceError("already_exists", f"EvalRun 已存在（不可覆盖）：{rid}")

        # P1-4：指定基线与自动同套件基线一律走统一字节 SHA-256 验真，损坏即 fail-closed 绝不降级为空
        baseline_doc: dict[str, Any] | None = None
        if clean_baseline:
            verified_base = _verify_eval_run_unlocked(data_dir, eid, clean_baseline, existing_index)
            baseline_doc = verified_base["eval_run"]
        else:
            prev_same_suite = [r for r in existing_index if r.get("suite_name") == clean_suite]
            if prev_same_suite:
                prev_rid = str(prev_same_suite[-1].get("run_id") or "")
                verified_base = _verify_eval_run_unlocked(data_dir, eid, prev_rid, existing_index)
                baseline_doc = verified_base["eval_run"]

        regression_diff = _compute_regression_diff(results, pass_rate, baseline_doc)
        recorded_at = _now_iso()
        run_doc: dict[str, Any] = {
            "schema_version": EVAL_RUN_SCHEMA_VERSION,
            "run_id": rid,
            "engagement_id": eid,
            "suite_name": clean_suite,
            "suite_version": clean_ver,
            "target_agent_id": clean_agent,
            "ac_ids": clean_ac_ids,
            "actor": clean_actor,
            "recorded_at": recorded_at,
            "verdict": overall_verdict,
            "total_cases": total,
            "passed_cases": passed,
            "failed_cases": failed,
            "unknown_cases": unknown,
            "pass_rate": pass_rate,
            "duration_ms": duration_ms,
            "total_tokens": total_tokens,
            "trajectory_summary": trajectory_summary,
            "case_fingerprints": case_fingerprints,
            "failure_clusters": clusters,
            "regression_diff": regression_diff,
            "results": results,
        }
        run_raw_bytes = (json.dumps(run_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        artifact_sha256 = state_io.write_raw_bytes_doc(
            Path(data_dir),
            namespace="eval_run_doc",
            doc_key=f"{eid}:{rid}",
            engagement_id=eid,
            file_path=run_file,
            raw_bytes=run_raw_bytes,
        )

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
        try:
            if state_io.is_ha_mode(Path(data_dir)):
                state_io.append_jsonl_record(
                    Path(data_dir),
                    namespace="eval_runs_index",
                    file_path=idx_file,
                    record=index_entry,
                    engagement_id=eid,
                )
            else:
                _write_index_atomic(idx_file, [*existing_index, index_entry])
        except (OSError, state_io.StateIoError) as exc:
            state_io.delete_json_doc(
                Path(data_dir),
                namespace="eval_run_doc",
                doc_key=f"{eid}:{rid}",
                file_path=run_file,
            )
            raise EvalEvidenceError("io_error", "原子写入 eval-runs/index.jsonl 失败，已回滚产物") from exc

    recorded_evidence: dict[str, Any] | None = None
    if auto_record_evidence:
        if overall_verdict != "PASS":
            raise EvalEvidenceError(
                "eval_not_passed",
                f"评测未全量通过（verdict={overall_verdict}, pass_rate={pass_rate}），拒绝自动登记 AC 证据（不可变失败批次已留痕）",
            )
        if regression_diff and regression_diff.get("regression_detected"):
            raise EvalEvidenceError(
                "eval_regression_detected",
                "检测到相对基线回归，拒绝自动登记 AC 证据（不可变回归批次已留痕）",
            )
        try:
            ev = writer.record_evidence(
                Path(data_dir),
                eid,
                evidence_id=f"ev-eval-{rid}",
                ac_ids=clean_ac_ids,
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


def record_evidence_from_eval_run(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
    *,
    ac_ids: Sequence[str],
    actor: str = "fde@local",
) -> dict[str, Any]:
    """凭已验真且全通无回归的 EvalRun 单独补登记内部 AC 证据。"""
    if isinstance(ac_ids, (str, bytes)):
        raise EvalEvidenceError("invalid", "ac_ids 必须是字符串列表")
    clean_ac_ids = [str(a).strip() for a in (ac_ids or ()) if str(a).strip()]
    if not clean_ac_ids:
        raise EvalEvidenceError("invalid", "ac_ids 不能为空")
    clean_actor = _clean_str(actor or "fde@local", "actor", required=True, max_len=200)
    verified = verify_eval_run_artifact(Path(data_dir), engagement_id, run_id)
    doc = verified["eval_run"]
    if doc.get("verdict") != "PASS" or int(doc.get("failed_cases", 0)) > 0 or int(doc.get("unknown_cases", 0)) > 0:
        raise EvalEvidenceError("eval_not_passed", "仅允许将全量 PASS 的 EvalRun 登记为 AC 证据")
    reg = doc.get("regression_diff")
    if isinstance(reg, Mapping) and reg.get("regression_detected"):
        raise EvalEvidenceError("eval_regression_detected", "存在相对基线回归的 EvalRun 禁止登记为 AC 证据")
    try:
        ev = writer.record_evidence(
            Path(data_dir),
            str(doc["engagement_id"]),
            evidence_id=f"ev-eval-{doc['run_id']}",
            ac_ids=clean_ac_ids,
            kind="eval",
            ref=verified["artifact_relpath"],
            sha256=verified["artifact_sha256"],
            visibility="internal",
            actor=clean_actor,
        )
    except writer.FdeWriteError as exc:
        raise EvalEvidenceError(exc.code, str(exc)) from exc
    return ev.as_dict()


def verify_eval_run_artifact(data_dir: Path, engagement_id: str, run_id: str) -> dict[str, Any]:
    """在统一锁保护下校验 EvalRun 产物文件存在、JSON 合法且磁盘字节 SHA-256 与索引完全匹配（fail-closed）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        rid = store.validate_safe_id(run_id, "run_id")
    except ValueError as exc:
        raise EvalEvidenceError("invalid", str(exc)) from exc

    idx_file = eval_index_path(data_dir, eid)
    with process_file_lock(store._fde_lock_path(idx_file)):
        idx_status, rows = _read_index_unlocked(data_dir, eid)
        if idx_status == "corrupt":
            raise EvalEvidenceError("corrupt", "eval-runs/index.jsonl 已损坏")
        return _verify_eval_run_unlocked(data_dir, eid, rid, rows)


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
    """凭已落盘并验真 SHA-256 的真实全通 EvalRun 晋级绑定候选 AgentCard 至 verified（强制独立复核）。"""
    clean_agent = _clean_str(agent_id, "agent_id", required=True, max_len=64)
    verified = verify_eval_run_artifact(Path(data_dir), engagement_id, run_id)
    doc = verified["eval_run"]
    # v1.0.0 GA P0：先判相对基线回归（保留更精确的 eval_regression_detected 错误码），再判全量 PASS
    reg = doc.get("regression_diff")
    if isinstance(reg, Mapping) and reg.get("regression_detected"):
        raise EvalEvidenceError("eval_regression_detected", "EvalRun 存在相对基线回归，禁止用于员工晋级")
    if (
        doc.get("verdict") != "PASS"
        or int(doc.get("failed_cases", 0)) > 0
        or int(doc.get("unknown_cases", 0)) > 0
    ):
        raise EvalEvidenceError(
            "eval_evidence_required",
            f"仅允许全量 PASS 且零失败/零未知用例的 EvalRun 晋级员工（当前 verdict={doc.get('verdict')}）",
        )

    # v1.0.0 GA P0：EvalRun 必须显式绑定 target_agent_id，禁止未绑定批次被任意员工冒领
    target_in_run = str(doc.get("target_agent_id") or "").strip()
    if not target_in_run:
        raise EvalEvidenceError(
            "agent_mismatch",
            "用于员工晋级的 EvalRun 必须显式绑定 target_agent_id，禁止使用未绑定员工的评测批次",
        )
    if target_in_run != clean_agent:
        raise EvalEvidenceError(
            "agent_mismatch",
            f"EvalRun 绑定的 target_agent_id={target_in_run} 与目标员工 {clean_agent} 不一致",
        )

    # 按 results 重算实际通过率并校验一致性
    actual_rate = _recompute_pass_rate(doc["results"])
    raw_stored_rate = doc.get("pass_rate")
    if isinstance(raw_stored_rate, bool) or not isinstance(raw_stored_rate, (int, float)):
        raise EvalEvidenceError("corrupt", "EvalRun pass_rate 字段非法")
    if abs(float(raw_stored_rate) - actual_rate) > 1e-4:
        raise EvalEvidenceError("corrupt", "EvalRun pass_rate 与 results 实际统计不一致")

    suite_name = _clean_str(doc.get("suite_name"), "suite_name", required=True, max_len=120)
    suite_ver = _clean_str(doc.get("suite_version"), "suite_version", required=True, max_len=40)
    suite_ref = f"{doc['engagement_id']}:{verified['artifact_relpath']}#{suite_name}@{suite_ver}"
    try:
        card = agent_routing.transition_agent_status(
            Path(data_dir),
            clean_agent,
            target_status="verified",
            actor=actor,
            reviewed_by=reviewed_by,
            eval_suite_ref=suite_ref,
            eval_artifact_sha256=verified["artifact_sha256"],
            pass_rate=actual_rate,
            reason=reason or f"凭已验真 EvalRun {run_id} 晋级",
        )
    except agent_routing.AgentRoutingError as exc:
        raise EvalEvidenceError(exc.code, str(exc)) from exc
    return {
        "agent": card,
        "eval_run_id": run_id,
        "artifact_sha256": verified["artifact_sha256"],
        "pass_rate": actual_rate,
    }


def summarize_eval_runs(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读投影：在统一锁下汇总某 Engagement 的版本化 EvalRun 记录，并验真最新产物 SHA-256。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError:
        return {"status": "none", "run_count": 0, "latest_run": None, "regression_detected": False, "runs": []}
    idx_file = eval_index_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(idx_file)):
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
        try:
            verified = _verify_eval_run_unlocked(Path(data_dir), eid, str(latest["run_id"]), rows)
            raw_doc = verified["eval_run"]
        except EvalEvidenceError as exc:
            return {
                "status": "corrupt",
                "run_count": len(rows),
                "latest_run": None,
                "regression_detected": True,
                "runs": [],
                "error": f"latest_eval_run_{exc.code}",
            }
    latest_clusters = list(raw_doc.get("failure_clusters") or [])
    reg = raw_doc.get("regression_diff")
    latest_reg = dict(reg) if isinstance(reg, dict) else None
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
    "record_evidence_from_eval_run",
    "verify_eval_run_artifact",
    "promote_agent_with_eval_run",
    "summarize_eval_runs",
]
