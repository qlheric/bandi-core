"""AC Worker 四层业务上下文装配、防篡改哈希核心与结构化三态解析模块（v4.1.0 从 ac_worker.py 拆分）。

所有公开与既有私有符号均由 `v2.fde.ac_worker` 100% 向后兼容重导出。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import (
    context_ledger,
    edge_bridge,
    eval_evidence,
    plugin_mount,
    security_primitives,
    store,
)

SCHEMA_VERSION = "1.0"
AC_RUNS_DIR = "ac-runs"
AC_ARTIFACT_BLOB_NS = "ac_run_artifacts"
INDEX_FILENAME = "index.jsonl"
EXECUTION_MODES: tuple[str, ...] = (
    "deterministic_workspace_check",
    "local_readonly_loop",
    "local_patch_proposal",
    "external_cli_receipt",
)
REVIEW_DECISIONS: tuple[str, ...] = ("approved", "rejected")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_REL_ARTIFACT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,239}$")
_ABS_PATH_OR_PII_RE = security_primitives.ABS_PATH_ANYWHERE_RE

WORKING_CONVENTIONS: tuple[str, ...] = (
    "1. 严格以本上下文包中的原始资料索引、现有事实与已确认记录为依据，严禁编造业务口径；",
    "2. 回答必须显式区分三态信息：facts_cited（现有事实+依据）、assumptions（暂时推测）、open_questions（待确认问题）；",
    "3. 仅在授权只读范围内检查或生成候选产物，严禁自动向客户生产库执行 DDL/DML 或越权写回；",
    "4. 发现新口径冲突或影响已锁 AC 时，必须写入 open_questions 交由 FDE 人工确认。",
)


class AcWorkerError(ValueError):
    """AC 级 AI 员工派单、复核或晋升错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_run_id() -> str:
    return f"acrun_{uuid.uuid4().hex[:12]}"


def _canonical_sha256(obj: Any) -> str:
    encoded = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 2000) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise AcWorkerError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise AcWorkerError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise AcWorkerError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _sanitize_external_text(text: str) -> str:
    """统一剥离外部回执自由文本中的密钥、宿主机绝对路径、邮箱、手机号（含中文紧贴）与身份证号。"""
    return security_primitives.scrub_text_pii_and_secrets(text)


def _validate_safe_external_artifact_ref(raw: Any) -> str:
    ref = _clean_str(raw, "external_receipt.artifact_ref", required=True, max_len=240).replace("\\", "/")
    if (
        ref.startswith("/")
        or ":" in ref
        or ".." in ref.split("/")
        or not _SAFE_REL_ARTIFACT_RE.match(ref)
    ):
        raise AcWorkerError(
            "invalid",
            "external_receipt.artifact_ref 必须是安全相对路径标识（禁止盘符、绝对路径或 ..）",
        )
    return ref


def _clean_list(
    values: Any,
    label: str,
    *,
    max_items: int = 40,
    max_item_len: int = 400,
    sanitize: bool = False,
) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        items = [line.strip() for line in values.splitlines() if line.strip()]
    elif isinstance(values, Sequence) and not isinstance(values, (bytes, bytearray)):
        items = [str(x or "").strip() for x in values if str(x or "").strip()]
    else:
        raise AcWorkerError("invalid", f"{label} 必须是字符串列表")
    out: list[str] = []
    for item in items:
        if sanitize:
            item = _sanitize_external_text(item)
        if len(item) > max_item_len:
            item = item[:max_item_len]
        out.append(item)
        if len(out) >= max_items:
            break
    return out


def _parse_three_state_from_text(raw_text: str) -> dict[str, list[str]]:
    """尝试从本地模型输出解析 JSON 或结构化三态段落；无法解析时诚实归入 assumptions，绝不伪造 facts_cited。"""
    text = str(raw_text or "").strip()
    if not text:
        return {"facts_cited": [], "assumptions": [], "open_questions": ["本地模型返回空输出，需人工核查"]}
    m_json = re.search(r"\{[\s\S]*\}", text)
    if m_json:
        try:
            obj = json.loads(m_json.group(0))
            if isinstance(obj, dict) and any(k in obj for k in ("facts_cited", "assumptions", "open_questions")):
                return {
                    "facts_cited": _clean_list(obj.get("facts_cited"), "facts_cited", max_items=20),
                    "assumptions": _clean_list(obj.get("assumptions"), "assumptions", max_items=20),
                    "open_questions": _clean_list(obj.get("open_questions"), "open_questions", max_items=20),
                }
        except ValueError:
            # 非严格 JSON 输出，回退到下方的分段解析逻辑
            m_json = None
    buckets: dict[str, list[str]] = {"facts_cited": [], "assumptions": [], "open_questions": []}
    current = ""
    for line in text.splitlines():
        s = line.strip()
        low = s.lower()
        if any(tok in low for tok in ("facts_cited", "现有事实")):
            current = "facts_cited"
            continue
        if any(tok in low for tok in ("assumptions", "暂时推测")):
            current = "assumptions"
            continue
        if any(tok in low for tok in ("open_questions", "待确认问题")):
            current = "open_questions"
            continue
        if current and s.startswith(("-", "*", "•")):
            item = s.lstrip("-*• ").strip()
            if item and len(buckets[current]) < 20:
                buckets[current].append(item[:300])
    if any(buckets.values()):
        return buckets
    return {
        "facts_cited": [],
        "assumptions": [f"未结构化本地模型输出（需人工核对依据）：{text[:240]}"],
        "open_questions": ["模型输出未按三态 JSON/分段返回，请复核人人工确认事实依据"],
    }


def _ac_runs_dir(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / AC_RUNS_DIR


def _run_path(data_dir: Path, engagement_id: str, run_id: str) -> Path:
    clean_rid = _clean_str(run_id, "run_id", required=True, max_len=64)
    if not _SAFE_RUN_ID_RE.match(clean_rid) or ".." in clean_rid:
        raise AcWorkerError("invalid", f"run_id 非法：{clean_rid}")
    return _ac_runs_dir(data_dir, engagement_id) / f"{clean_rid}.json"


def _artifact_blob_key(eid: str, artifact_ref: str) -> str:
    clean_rel = str(artifact_ref or "").strip().replace("\\", "/").lstrip("/")
    prefix = f"{AC_RUNS_DIR}/"
    tail = clean_rel[len(prefix) :] if clean_rel.startswith(prefix) else clean_rel
    return f"{eid}/{tail}"


def _execution_core(record: Mapping[str, Any]) -> dict[str, Any]:
    core: dict[str, Any] = {
        "schema_version": str(record.get("schema_version") or SCHEMA_VERSION),
        "run_id": str(record.get("run_id") or ""),
        "engagement_id": str(record.get("engagement_id") or ""),
        "ac_id": str(record.get("ac_id") or ""),
        "mode": str(record.get("mode") or ""),
        "effective_data_level": str(record.get("effective_data_level") or ""),
        "fde_role": str(record.get("fde_role") or ""),
        "builder_agent_id": str(record.get("builder_agent_id") or ""),
        "builder_model_family": str(record.get("builder_model_family") or ""),
        "executor": str(record.get("executor") or ""),
        "dispatched_by": str(record.get("dispatched_by") or ""),
        "dispatched_at": str(record.get("dispatched_at") or ""),
        "instruction": str(record.get("instruction") or ""),
        "context_sha256": str(record.get("context_sha256") or ""),
        "status": str(record.get("status") or ""),
        "summary": str(record.get("summary") or ""),
        "artifact_ref": str(record.get("artifact_ref") or ""),
        "artifact_sha256": str(record.get("artifact_sha256") or ""),
        "artifact_verification": str(record.get("artifact_verification") or ""),
        "findings": record.get("findings") or {},
        "tool_trace": record.get("tool_trace") or [],
    }
    if record.get("binding_schema_version"):
        core["binding_schema_version"] = str(record.get("binding_schema_version") or "")
        core["execution_bundle_sha256"] = str(record.get("execution_bundle_sha256") or "")
    if record.get("patch_proposal"):
        core["patch_proposal"] = record.get("patch_proposal")
    if record.get("parent_run_id"):
        core["parent_run_id"] = str(record.get("parent_run_id") or "")
        core["takeover_kind"] = str(record.get("takeover_kind") or "")
        core["patch_author_actor"] = str(record.get("patch_author_actor") or "")
    return core


def _review_core(review: Mapping[str, Any]) -> dict[str, Any]:
    core = {
        "decision": str(review.get("decision") or ""),
        "review_note": str(review.get("review_note") or ""),
        "reviewer_actor": str(review.get("reviewer_actor") or ""),
        "reviewer_agent_id": str(review.get("reviewer_agent_id") or ""),
        "reviewer_model_family": str(review.get("reviewer_model_family") or ""),
        "review_mode": str(review.get("review_mode") or ""),
        "cross_family_verified": bool(review.get("cross_family_verified")),
        "event_id": str(review.get("event_id") or ""),
        "reviewed_at": str(review.get("reviewed_at") or ""),
        "new_open_questions": list(review.get("new_open_questions") or []),
    }
    if review.get("review_artifact_ref") or review.get("review_artifact_sha256"):
        core["review_artifact_ref"] = str(review.get("review_artifact_ref") or "")
        core["review_artifact_sha256"] = str(review.get("review_artifact_sha256") or "")
    return core


def _ai_review_core(ai_review: Mapping[str, Any]) -> dict[str, Any]:
    core: dict[str, Any] = {
        "verdict": str(ai_review.get("verdict") or ""),
        "summary": str(ai_review.get("summary") or ""),
        "verifier_agent_id": str(ai_review.get("verifier_agent_id") or ""),
        "verifier_model_family": str(ai_review.get("verifier_model_family") or ""),
        "verifier_mode": str(ai_review.get("verifier_mode") or ""),
        "builder_model_family": str(ai_review.get("builder_model_family") or ""),
        "cross_family_verified": bool(ai_review.get("cross_family_verified")),
        "review_artifact_ref": str(ai_review.get("review_artifact_ref") or ""),
        "review_artifact_sha256": str(ai_review.get("review_artifact_sha256") or ""),
        "event_id": str(ai_review.get("event_id") or ""),
        "reviewed_at": str(ai_review.get("reviewed_at") or ""),
        "findings": list(ai_review.get("findings") or []),
        "risks": list(ai_review.get("risks") or []),
    }
    if ai_review.get("review_verification_tier"):
        core["review_verification_tier"] = str(ai_review.get("review_verification_tier") or "")
    if ai_review.get("binding_schema_version") or ai_review.get("rubric_binding") is not None:
        core["binding_schema_version"] = str(ai_review.get("binding_schema_version") or "")
        core["rubric_binding"] = ai_review.get("rubric_binding")
    return core


def verify_ac_run_integrity(record: Mapping[str, Any]) -> None:
    expected = str(record.get("execution_sha256") or "").strip().lower()
    if not _SHA256_RE.match(expected):
        raise AcWorkerError("integrity_error", "AC 执行记录缺少合法 execution_sha256")
    actual = _canonical_sha256(_execution_core(record))
    if actual != expected:
        raise AcWorkerError("integrity_error", "AC 执行记录已被篡改（execution_sha256 校验不通过）")
    ai_rev = record.get("ai_review")
    if ai_rev is not None:
        if not isinstance(ai_rev, dict):
            raise AcWorkerError("integrity_error", "AC 跨家族 AI 复核记录格式损坏")
        exp_ai = str(ai_rev.get("ai_review_sha256") or "").strip().lower()
        if not _SHA256_RE.match(exp_ai):
            raise AcWorkerError("integrity_error", "AC 跨家族 AI 复核记录缺少合法 ai_review_sha256")
        if _canonical_sha256(_ai_review_core(ai_rev)) != exp_ai:
            raise AcWorkerError("integrity_error", "AC 跨家族 AI 复核记录已被篡改（ai_review_sha256 校验不通过）")
    rev = record.get("review")
    if rev is not None:
        if not isinstance(rev, dict):
            raise AcWorkerError("integrity_error", "AC 复核记录格式损坏")
        exp_rev = str(rev.get("review_sha256") or "").strip().lower()
        if not _SHA256_RE.match(exp_rev):
            raise AcWorkerError("integrity_error", "AC 复核记录缺少合法 review_sha256")
        if _canonical_sha256(_review_core(rev)) != exp_rev:
            raise AcWorkerError("integrity_error", "AC 复核记录已被篡改（review_sha256 校验不通过）")


def _latest_ard_dict(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """读取项目最新 ARD 字典（供批量 AC 发现与上下文装配复用）。"""
    ard = context_ledger._latest_ard_dict(Path(data_dir), engagement_id)
    return ard if isinstance(ard, dict) else None


def _load_ard_ac(data_dir: Path, engagement_id: str, ac_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    ard = _latest_ard_dict(Path(data_dir), engagement_id)
    if not isinstance(ard, dict):
        raise AcWorkerError("ard_missing", f"Engagement {engagement_id} 尚未创建 ARD，无法按 AC 派单")
    clean_ac = _clean_str(ac_id, "ac_id", required=True, max_len=64)
    for row in ard.get("acceptance") or []:
        if isinstance(row, dict) and str(row.get("ac_id") or "").strip() == clean_ac:
            return ard, row
    raise AcWorkerError("ac_not_found", f"最新 ARD v{ard.get('version')} 中不存在 AC：{clean_ac}")


def build_ac_context_bundle(
    data_dir: Path,
    engagement_id: str,
    ac_id: str,
    *,
    workspace: Path | str | None = None,
    repo_map_max_chars: int = 4_500,
) -> dict[str, Any]:
    """为指定 AC 装配结构化四层业务上下文包：返回结构化 bundle_core 的 context_sha256 与中和后最终 prompt 的 prompt_sha256。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise AcWorkerError("invalid", str(exc)) from exc
    if not store.engagement_exists(Path(data_dir), eid):
        raise AcWorkerError("not_found", f"Engagement 不存在：{eid}")
    engagement = store.load_engagement(Path(data_dir), eid)
    ard, ac = _load_ard_ac(Path(data_dir), eid, ac_id)

    ledger_summary = context_ledger.summarize_context_ledger(Path(data_dir), eid)
    if ledger_summary.get("status") == "corrupt":
        raise AcWorkerError("corrupt", f"context-ledger.json 损坏，拒绝装配上下文：{ledger_summary.get('error')}")

    eval_summary = eval_evidence.summarize_eval_runs(Path(data_dir), eid)
    all_active_facts = [
        {
            "fact_id": f.get("fact_id"),
            "category": f.get("category"),
            "statement": f.get("statement"),
            "source_refs": f.get("source_refs") or [],
            "linked_ac_ids": f.get("linked_ac_ids") or [],
        }
        for f in ledger_summary.get("business_facts") or []
        if f.get("status") == "active"
    ]
    all_open_assumptions = [
        {"assumption_id": a.get("assumption_id"), "statement": a.get("statement"), "verification_plan": a.get("verification_plan")}
        for a in ledger_summary.get("assumptions") or []
        if a.get("status") == "open"
    ]
    all_open_questions = [
        {"question_id": q.get("question_id"), "question": q.get("question"), "severity": q.get("severity"), "owner": q.get("owner")}
        for q in ledger_summary.get("open_questions") or []
        if q.get("status") == "open"
    ]
    all_raw_sources = [
        {"source_id": s.get("source_id"), "kind": s.get("kind"), "title": s.get("title"), "ref": s.get("ref"), "sha256": s.get("sha256")}
        for s in ledger_summary.get("raw_sources") or []
    ]
    all_confirmed = [
        {"record_id": c.get("record_id"), "title": c.get("title"), "decision": c.get("decision"), "confirmed_by": c.get("confirmed_by")}
        for c in ledger_summary.get("confirmed_records") or []
    ]
    all_interfaces = [
        {
            "interface_id": i.get("interface_id"),
            "system_name": i.get("system_name"),
            "interface_ref": i.get("interface_ref"),
            "protocol": i.get("protocol"),
            "access_mode": i.get("access_mode"),
            "approval_policy": i.get("approval_policy"),
        }
        for i in ledger_summary.get("system_interfaces") or []
    ]

    active_facts = all_active_facts[:20]
    confirmed = all_confirmed[:12]
    interfaces = all_interfaces[:12]
    open_assumptions = all_open_assumptions[:12]
    open_questions = all_open_questions[:12]
    raw_sources_index = all_raw_sources[:25]

    bundle_core: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "data_level": engagement.data_level,
        "ard_version": ard.get("version"),
        "ard_status": ard.get("status"),
        "target_ac": {
            "ac_id": ac.get("ac_id"),
            "statement": ac.get("statement"),
            "verification": ac.get("verification"),
            "owner": ac.get("owner"),
        },
        "working_conventions": list(WORKING_CONVENTIONS),
        "raw_sources_index": raw_sources_index,
        "active_business_facts": active_facts,
        "confirmed_records": confirmed,
        "open_assumptions": open_assumptions,
        "open_questions": open_questions,
        "system_interfaces": interfaces,
        "truncated": {
            "facts": max(0, len(all_active_facts) - len(active_facts)),
            "confirmed_records": max(0, len(all_confirmed) - len(confirmed)),
            "system_interfaces": max(0, len(all_interfaces) - len(interfaces)),
            "open_assumptions": max(0, len(all_open_assumptions) - len(open_assumptions)),
            "open_questions": max(0, len(all_open_questions) - len(open_questions)),
            "raw_sources": max(0, len(all_raw_sources) - len(raw_sources_index)),
        },
        "latest_eval_verdict": (eval_summary.get("latest_run") or {}).get("verdict") if isinstance(eval_summary, dict) else None,
    }
    try:
        mount_loaded = plugin_mount.load_active_mount(Path(data_dir), eid)
    except plugin_mount.PluginMountError as exc:
        raise AcWorkerError("plugin_mount_corrupt" if exc.code == "corrupt" else exc.code, str(exc)) from exc
    if mount_loaded is not None:
        msnap = mount_loaded["snapshot"]
        bundle_core["mounted_plugins_sha256"] = mount_loaded["active_bundle_sha256"]
        bundle_core["mounted_plugins"] = [
            {
                "plugin_id": p["plugin_id"],
                "version": p["version"],
                "plugin_kind": p["plugin_kind"],
                "content_sha256": p["content_sha256"],
            }
            for p in (msnap.get("plugins") or [])
        ]
        bundle_core["effective_redlines_count"] = len(msnap.get("effective_redlines") or [])
    ctx_sha = _canonical_sha256(bundle_core)

    # 可选项目级确定性 Repo-Map（置于项目级稳定前缀区，保证同项目跨 AC 100% 共享 KV-Cache 前缀）
    repo_map_text = ""
    repo_map_sha256 = ""
    repo_map_engine = ""
    if workspace is not None and str(workspace).strip():
        ws_dir = Path(workspace)
        if ws_dir.is_dir():
            rm = edge_bridge.build_repo_map_fast(
                ws_dir,
                max_files=10_000,
                max_chars=max(512, min(int(repo_map_max_chars), 12_000)),
                max_symbols_per_file=12,
            )
            if isinstance(rm, dict) and rm.get("ok") and rm.get("repo_map_text"):
                repo_map_text = str(rm["repo_map_text"])
                repo_map_sha256 = str(rm.get("repo_map_sha256") or "")
                repo_map_engine = str(rm.get("engine") or "")

    # KV-Cache 前缀稳定性重排：项目级稳定上下文置顶，本 AC 专属目标与优先事实置于尾部后缀
    prefix_lines = [
        f"# 班底 FDE 受控项目上下文稳定前缀（{eid}）",
        f"- data_level: {engagement.data_level} | ARD v{ard.get('version')} ({ard.get('status')})",
        *(
            [f"- mounted_plugins_sha256: {bundle_core['mounted_plugins_sha256']}"]
            if "mounted_plugins_sha256" in bundle_core
            else []
        ),
        *(
            [f"- repo_map_sha256: {repo_map_sha256}"]
            if repo_map_sha256
            else []
        ),
        "",
        "## 工作约定",
        *WORKING_CONVENTIONS,
        *(
            ["", "## 工作区符号依赖图骨架（Repo-Map · 按引用入度排序）", repo_map_text]
            if repo_map_text
            else []
        ),
        "",
        f"## 有效业务事实（{len(active_facts)}/{len(all_active_facts)} 条）",
        *(
            [f"- [{f['fact_id']}/{f['category']}] {f['statement']} (依据: {', '.join(f['source_refs']) or '未标'})" for f in active_facts]
            or ["- 暂无已登记业务事实，请优先核实原文并标注暂时推测/待确认问题。"]
        ),
        "",
        f"## 已确认记录（{len(confirmed)}/{len(all_confirmed)} 条）",
        *(
            [f"- [{c['record_id']}] {c['title']}: {c['decision']} ({c['confirmed_by']})" for c in confirmed]
            or ["- 暂无"]
        ),
        "",
        f"## 已有系统读写接口边界（{len(interfaces)}/{len(all_interfaces)} 条）",
        *(
            [f"- [{i['access_mode']}/{i['protocol']}] {i['system_name']} :: {i['interface_ref']}" for i in interfaces]
            or ["- 暂无"]
        ),
        "",
        f"## 待确认问题（{len(open_questions)}/{len(all_open_questions)} 条）",
        *(
            [f"- [{q['question_id']}/{q['severity']}] {q['question']}" for q in open_questions]
            or ["- 无"]
        ),
    ]
    target_ac_id = str(ac.get("ac_id") or "")
    linked_facts = [
        f for f in all_active_facts
        if target_ac_id and target_ac_id in (f.get("linked_ac_ids") or [])
    ][:10]
    suffix_lines = [
        "",
        "---",
        f"## 目标 AC 任务上下文（{eid} / {target_ac_id}）",
        f"- context_sha256: {ctx_sha}",
        f"- 目标 AC：{target_ac_id} — {ac.get('statement')}",
        f"- 验证方式：{ac.get('verification')}",
    ]
    if linked_facts:
        suffix_lines.append("")
        suffix_lines.append(f"### 本 AC 优先关联事实（{len(linked_facts)} 条）")
        suffix_lines.extend(
            f"- [{f['fact_id']}/{f['category']}] {f['statement']}" for f in linked_facts
        )

    raw_prefix = "\n".join(prefix_lines)
    raw_suffix = "\n".join(suffix_lines)
    prefix_inj = edge_bridge.scan_and_neutralize_text(raw_prefix, source="ac_worker")
    suffix_inj = edge_bridge.scan_and_neutralize_text(raw_suffix, source="ac_worker")
    final_prefix = str(prefix_inj["text"])
    final_suffix = str(suffix_inj["text"])
    final_prompt = final_prefix + final_suffix

    verdict_rank = {"clean": 0, "warn": 1, "blocked_sanitized": 2}
    pg_g = dict(prefix_inj["injection_guard"])
    sg_g = dict(suffix_inj["injection_guard"])
    combined_verdict = (
        str(pg_g.get("verdict") or "clean")
        if verdict_rank.get(str(pg_g.get("verdict") or "clean"), 0)
        >= verdict_rank.get(str(sg_g.get("verdict") or "clean"), 0)
        else str(sg_g.get("verdict") or "clean")
    )
    combined_guard = {
        **pg_g,
        "verdict": combined_verdict,
        "neutralized": bool(pg_g.get("neutralized") or sg_g.get("neutralized")),
        "findings_count": int(pg_g.get("findings_count") or 0) + int(sg_g.get("findings_count") or 0),
    }
    prefix_sha = hashlib.sha256(final_prefix.encode("utf-8")).hexdigest()
    return {
        "context_sha256": ctx_sha,
        "prefix_sha256": prefix_sha,
        "prefix_chars": len(final_prefix),
        "repo_map_sha256": repo_map_sha256,
        "repo_map_engine": repo_map_engine,
        "prompt_sha256": hashlib.sha256(final_prompt.encode("utf-8")).hexdigest(),
        "bundle": bundle_core,
        "prompt": final_prompt,
        "injection_guard": combined_guard,
    }


__all__ = [
    "SCHEMA_VERSION",
    "AC_RUNS_DIR",
    "AC_ARTIFACT_BLOB_NS",
    "INDEX_FILENAME",
    "EXECUTION_MODES",
    "REVIEW_DECISIONS",
    "WORKING_CONVENTIONS",
    "AcWorkerError",
    "_SHA256_RE",
    "_SAFE_RUN_ID_RE",
    "_SAFE_REL_ARTIFACT_RE",
    "_ABS_PATH_OR_PII_RE",
    "_now_iso",
    "_new_run_id",
    "_canonical_sha256",
    "_clean_str",
    "_sanitize_external_text",
    "_validate_safe_external_artifact_ref",
    "_clean_list",
    "_parse_three_state_from_text",
    "_ac_runs_dir",
    "_run_path",
    "_artifact_blob_key",
    "_execution_core",
    "_review_core",
    "_ai_review_core",
    "verify_ac_run_integrity",
    "_latest_ard_dict",
    "_load_ard_ac",
    "build_ac_context_bundle",
]
