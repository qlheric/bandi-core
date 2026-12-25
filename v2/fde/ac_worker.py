"""上下文约束下的 AC 级 AI 员工派单、跨家族独立复核与 Evidence 晋升内核（v2.0.0）。

安全与架构边界（零前 FDE 1.0 遗留依赖，直接运行在独立 fde_server 上）：
1. **文档与业务事实约束 AI**：每次派单通过 ``build_ac_context_bundle`` 自动装配四层上下文
   （工作约定 + 原始资料索引 + 有效业务事实 + 确认记录 + 系统读写接口边界 + 目标 AC + Eval 基线）
   并计算不可变 ``context_sha256``，拒绝裸自然语言盲派；
2. **数据密级 Fail-Closed（D-003 / D-007 / D-022）**：
   - 全程经 ``dispatch_bridge.resolve_fde_dispatch`` 路由，Draft 态硬拒；
   - ``L2 / L3`` 项目强制仅放行 ``worker:local-*`` 本地隔离执行器，**硬拒 ``external_cli_receipt``**；
3. **三态输出 + 执行冻结哈希**：
   - 每次执行产出结构化三态结论（``facts_cited`` / ``assumptions`` / ``open_questions``）与
     64 位 ``artifact_sha256``，并对执行核心字段计算 ``execution_sha256`` 防篡改；
4. **双层 SoD 独立复核 + 不可伪造晋升**：
   - 复核时强制同时满足：① 复核人 != 派单人（``self_review_forbidden``）；② 复核模型家族 != 执行模型家族
     （经 ``dispatch_bridge`` ``independent_reviewer`` 路由强制校验 ``same_family_review_forbidden``）；
   - 复核结果同步追加防篡改哈希链事件 ``events.jsonl``（``signoff.recorded`` / ``scope="deliverable"``）；
   - 仅当执行完整、复核通过、跨家族验证为真且 ``events.jsonl`` 存在对应签认事件时，才允许经
     ``writer.record_evidence(..., visibility="internal")`` 晋升为绑定该 AC 的内部 Evidence。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from v2.console import policy as policy_mod

from . import (
    context_ledger,
    dispatch_bridge,
    eval_evidence,
    events as fde_events,
    local_executor,
    local_readonly_tools,
    store,
    writer as fde_writer,
)
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock

SCHEMA_VERSION = "1.0"
AC_RUNS_DIR = "ac-runs"
INDEX_FILENAME = "index.jsonl"
EXECUTION_MODES: tuple[str, ...] = (
    "deterministic_workspace_check",
    "local_readonly_loop",
    "external_cli_receipt",
)
REVIEW_DECISIONS: tuple[str, ...] = ("approved", "rejected")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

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


def _clean_list(values: Any, label: str, *, max_items: int = 40, max_item_len: int = 400) -> list[str]:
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
        if len(item) > max_item_len:
            item = item[:max_item_len]
        out.append(item)
        if len(out) >= max_items:
            break
    return out


def _ac_runs_dir(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / AC_RUNS_DIR


def _run_path(data_dir: Path, engagement_id: str, run_id: str) -> Path:
    clean_rid = _clean_str(run_id, "run_id", required=True, max_len=64)
    if not _SAFE_RUN_ID_RE.match(clean_rid) or ".." in clean_rid:
        raise AcWorkerError("invalid", f"run_id 非法：{clean_rid}")
    return _ac_runs_dir(data_dir, engagement_id) / f"{clean_rid}.json"


def _execution_core(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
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
        "context_sha256": str(record.get("context_sha256") or ""),
        "status": str(record.get("status") or ""),
        "artifact_ref": str(record.get("artifact_ref") or ""),
        "artifact_sha256": str(record.get("artifact_sha256") or ""),
        "findings": record.get("findings") or {},
    }


def verify_ac_run_integrity(record: Mapping[str, Any]) -> None:
    expected = str(record.get("execution_sha256") or "").strip().lower()
    if not _SHA256_RE.match(expected):
        raise AcWorkerError("integrity_error", "AC 执行记录缺少合法 execution_sha256")
    actual = _canonical_sha256(_execution_core(record))
    if actual != expected:
        raise AcWorkerError("integrity_error", "AC 执行记录已被篡改（execution_sha256 校验不通过）")


def _load_ard_ac(data_dir: Path, engagement_id: str, ac_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    ard = context_ledger._latest_ard_dict(Path(data_dir), engagement_id)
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
) -> dict[str, Any]:
    """为指定 AC 装配结构化四层业务上下文包 + 确定性 context_sha256。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise AcWorkerError("invalid", str(exc)) from exc
    eng_file = store.engagement_dir(Path(data_dir), eid) / "engagement.json"
    if not eng_file.is_file():
        raise AcWorkerError("not_found", f"Engagement 不存在：{eid}")
    engagement = store.load_engagement(Path(data_dir), eid)
    ard, ac = _load_ard_ac(Path(data_dir), eid, ac_id)

    ledger_summary = context_ledger.summarize_context_ledger(Path(data_dir), eid)
    if ledger_summary.get("status") == "corrupt":
        raise AcWorkerError("corrupt", f"context-ledger.json 损坏，拒绝装配上下文：{ledger_summary.get('error')}")

    eval_summary = eval_evidence.summarize_eval_runs(Path(data_dir), eid)
    active_facts = [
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
    open_assumptions = [
        {"assumption_id": a.get("assumption_id"), "statement": a.get("statement"), "verification_plan": a.get("verification_plan")}
        for a in ledger_summary.get("assumptions") or []
        if a.get("status") == "open"
    ]
    open_questions = [
        {"question_id": q.get("question_id"), "question": q.get("question"), "severity": q.get("severity"), "owner": q.get("owner")}
        for q in ledger_summary.get("open_questions") or []
        if q.get("status") == "open"
    ]
    raw_sources_index = [
        {"source_id": s.get("source_id"), "kind": s.get("kind"), "title": s.get("title"), "ref": s.get("ref"), "sha256": s.get("sha256")}
        for s in ledger_summary.get("raw_sources") or []
    ]
    confirmed = [
        {"record_id": c.get("record_id"), "title": c.get("title"), "decision": c.get("decision"), "confirmed_by": c.get("confirmed_by")}
        for c in ledger_summary.get("confirmed_records") or []
    ]
    interfaces = [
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

    bundle_core = {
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
        "latest_eval_verdict": (eval_summary.get("latest_run") or {}).get("verdict") if isinstance(eval_summary, dict) else None,
    }
    ctx_sha = _canonical_sha256(bundle_core)
    prompt_lines = [
        f"# 班底 FDE 受控 AC 任务上下文包（{eid} / {ac.get('ac_id')}）",
        f"- context_sha256: {ctx_sha}",
        f"- data_level: {engagement.data_level} | ARD v{ard.get('version')} ({ard.get('status')})",
        f"- 目标 AC：{ac.get('ac_id')} — {ac.get('statement')}",
        f"- 验证方式：{ac.get('verification')}",
        "",
        "## 工作约定",
        *WORKING_CONVENTIONS,
        "",
        f"## 有效业务事实（{len(active_facts)} 条）",
        *(
            [f"- [{f['fact_id']}/{f['category']}] {f['statement']} (依据: {', '.join(f['source_refs']) or '未标'})" for f in active_facts[:20]]
            or ["- 暂无已登记业务事实，请优先核实原文并标注暂时推测/待确认问题。"]
        ),
        "",
        f"## 已确认记录（{len(confirmed)} 条）",
        *(
            [f"- [{c['record_id']}] {c['title']}: {c['decision']} ({c['confirmed_by']})" for c in confirmed[:12]]
            or ["- 暂无"]
        ),
        "",
        f"## 已有系统读写接口边界（{len(interfaces)} 条）",
        *(
            [f"- [{i['access_mode']}/{i['protocol']}] {i['system_name']} :: {i['interface_ref']}" for i in interfaces[:12]]
            or ["- 暂无"]
        ),
        "",
        f"## 待确认问题（{len(open_questions)} 条）",
        *(
            [f"- [{q['question_id']}/{q['severity']}] {q['question']}" for q in open_questions[:12]]
            or ["- 无"]
        ),
    ]
    return {
        "context_sha256": ctx_sha,
        "bundle": bundle_core,
        "prompt": "\n".join(prompt_lines),
    }


def _append_index_locked(index_path: Path, entry: Mapping[str, Any]) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    with index_path.open("a", encoding="utf-8") as fh:
        fh.write(line)


def dispatch_ac_run(
    data_dir: Path,
    engagement_id: str,
    *,
    ac_id: str,
    mode: str = "deterministic_workspace_check",
    fde_role: str = "builder",
    instruction: str = "",
    workspace: str | Path | None = None,
    search_query: str = "",
    pinned_agent_id: str = "",
    external_receipt: Mapping[str, Any] | None = None,
    actor: str = "fde@local",
    max_steps: int = 4,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """按 AC 装配四层上下文并派发受控 AI 员工执行（遵循 D-003/D-007/D-022 全部红线）。"""
    clean_mode = _clean_str(mode, "mode", required=True, max_len=48)
    if clean_mode not in EXECUTION_MODES:
        raise AcWorkerError("invalid", f"mode 必须是 {', '.join(EXECUTION_MODES)}")
    clean_role = _clean_str(fde_role, "fde_role", required=False, max_len=48) or "builder"
    if clean_role == "independent_reviewer":
        raise AcWorkerError("invalid", "派发 AC 构建/分析执行请使用 builder / discovery_ard / ops_handover，复核请走 review 接口")
    clean_instr = _clean_str(instruction, "instruction", required=False, max_len=2000)
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    ctx_pack = build_ac_context_bundle(Path(data_dir), engagement_id, ac_id)
    eid = ctx_pack["bundle"]["engagement_id"]
    clean_ac = str(ctx_pack["bundle"]["target_ac"]["ac_id"])

    try:
        plan = dispatch_bridge.resolve_fde_dispatch(
            Path(data_dir),
            engagement_id=eid,
            fde_role=clean_role,
            task_type="analyze" if clean_mode != "external_cli_receipt" else "verify",
            requested_write=False,
            pinned_agent_id=pinned_agent_id,
        )
    except dispatch_bridge.DispatchBridgeError as exc:
        raise AcWorkerError(exc.code, str(exc)) from exc

    effective_level = str(plan.get("effective_data_level") or "L3")
    selected = plan.get("selected_agent") or {}
    builder_agent_id = str(selected.get("agent_id") or "")
    builder_family = str(plan.get("model_family") or selected.get("model_family") or "")
    executor = str(plan.get("executor") or "")

    # 硬红线：L2/L3 严禁走外部跨家族 CLI 回执模式
    if clean_mode == "external_cli_receipt" and effective_level != "L1":
        raise AcWorkerError(
            "data_level_blocked",
            f"D-007 红线：数据密级 {effective_level} 禁止使用 external_cli_receipt（云端/外部 CLI），请改用 worker:local-* 模式",
        )
    if effective_level in ("L2", "L3") and not dispatch_bridge.is_local_executor(executor):
        raise AcWorkerError(
            "data_level_blocked",
            f"D-007 红线：数据密级 {effective_level} 仅允许 worker:local-* 执行器，拒绝 {executor}",
        )

    run_id = _new_run_id()
    runs_dir = _ac_runs_dir(Path(data_dir), eid)
    runs_dir.mkdir(parents=True, exist_ok=True)
    artifact_rel = f"{AC_RUNS_DIR}/{run_id}.artifact.md"
    artifact_abs = store.engagement_dir(Path(data_dir), eid) / artifact_rel

    prompt_full = ctx_pack["prompt"] + (f"\n\n## 补充任务指令\n{clean_instr}" if clean_instr else "")
    facts_cited: list[str] = [
        f"[{f['fact_id']}] {f['statement']}" for f in (ctx_pack["bundle"].get("active_business_facts") or [])[:10]
    ]
    assumptions: list[str] = [
        f"[{a['assumption_id']}] {a['statement']}" for a in (ctx_pack["bundle"].get("open_assumptions") or [])[:10]
    ]
    open_questions: list[str] = [
        f"[{q['question_id']}] {q['question']}" for q in (ctx_pack["bundle"].get("open_questions") or [])[:10]
    ]
    summary_text = ""
    tool_trace: list[dict[str, Any]] = []
    status = "completed"
    artifact_ref = artifact_rel
    artifact_sha256 = ""

    if clean_mode == "deterministic_workspace_check":
        md_lines = [
            f"# AC Worker Deterministic Check ({run_id})",
            f"- engagement_id: {eid}",
            f"- ac_id: {clean_ac}",
            f"- context_sha256: {ctx_pack['context_sha256']}",
            f"- builder_agent_id: {builder_agent_id} ({builder_family})",
            f"- executor: {executor}",
        ]
        if workspace:
            ws = Path(workspace)
            if not ws.is_dir():
                raise AcWorkerError("not_found", f"workspace 目录不存在：{workspace}")
            listed = local_readonly_tools.execute_readonly_tool(ws, "list_files", {"path": ".", "max_entries": 40})
            if not listed.get("ok"):
                raise AcWorkerError("unsafe_workspace", str(listed.get("error") or "工作区只读扫描被拒绝"))
            entries = listed.get("entries") or []
            tool_trace.append({"tool": "list_files", "count": len(entries)})
            md_lines.append(f"- workspace_files_sampled: {len(entries)}")
            facts_cited.append(f"[workspace] 囚禁只读扫描工作区文件 {len(entries)} 项（零敏感文件泄露）")

            query_text = _clean_str(search_query, "search_query", max_len=120) or clean_ac
            searched = local_readonly_tools.execute_readonly_tool(
                ws, "search_text", {"query": query_text, "max_matches": 10}
            )
            if searched.get("ok"):
                matches = searched.get("matches") or []
                tool_trace.append({"tool": "search_text", "query": query_text, "matches": len(matches)})
                md_lines.append(f"- search_matches({query_text}): {len(matches)}")
                for m in matches[:5]:
                    facts_cited.append(f"[workspace:{m.get('path')}:{m.get('line')}] {str(m.get('text') or '')[:120]}")
        else:
            md_lines.append("- workspace: 未挂载外部目录，仅基于四层上下文台账与 ARD 契约执行确定性核查")
        if clean_instr:
            md_lines.append(f"- instruction: {clean_instr}")
        md_lines.extend(["", "## 现有事实依据", *(f"- {x}" for x in facts_cited[:15])])
        if open_questions:
            md_lines.extend(["", "## 遗留待确认问题", *(f"- {x}" for x in open_questions[:10])])
        content = "\n".join(md_lines) + "\n"
        atomic_write_text(artifact_abs, content)
        artifact_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        summary_text = f"完成确定性只读上下文核查（命中 {len(facts_cited)} 条事实依据，{len(tool_trace)} 步只读工具）"

    elif clean_mode == "local_readonly_loop":
        if not dispatch_bridge.is_local_executor(executor):
            raise AcWorkerError("local_executor_required", f"local_readonly_loop 仅支持 worker:local-*，当前路由为 {executor}")
        if not workspace or not Path(workspace).is_dir():
            raise AcWorkerError("invalid", "local_readonly_loop 必须提供合法只读 workspace 目录")
        try:
            res = local_executor.run_local_readonly_tool_loop(
                prompt_full,
                workspace=Path(workspace),
                executor_or_profile=executor,
                max_steps=max_steps,
                env=env,
                opener=opener,
            )
        except local_executor.LocalExecutorError as exc:
            raise AcWorkerError(exc.code, str(exc)) from exc
        if not res.get("success"):
            status = "failed"
        raw_out = str(res.get("text") or res.get("error") or "").strip()
        tool_trace = list(res.get("tool_calls") or [])[:30]
        content = (
            f"# AC Worker Local Readonly Loop ({run_id})\n"
            f"- engagement_id: {eid}\n"
            f"- ac_id: {clean_ac}\n"
            f"- context_sha256: {ctx_pack['context_sha256']}\n"
            f"- executor: {executor}\n"
            f"- success: {bool(res.get('success'))}\n\n"
            f"{raw_out}\n"
        )
        atomic_write_text(artifact_abs, content)
        artifact_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        summary_text = raw_out[:300] or ("本地囚禁只读循环执行完成" if status == "completed" else "本地只读循环执行失败")

    else:  # external_cli_receipt (L1 only)
        if not isinstance(external_receipt, Mapping):
            raise AcWorkerError("invalid", "external_cli_receipt 模式必须提供 external_receipt 对象")
        summary_text = _clean_str(external_receipt.get("summary"), "external_receipt.summary", required=True, max_len=1000)
        artifact_ref = _clean_str(external_receipt.get("artifact_ref"), "external_receipt.artifact_ref", required=True, max_len=400)
        artifact_sha256 = _clean_str(external_receipt.get("artifact_sha256"), "external_receipt.artifact_sha256", required=True, max_len=64).lower()
        if not _SHA256_RE.match(artifact_sha256):
            raise AcWorkerError("invalid", "external_receipt.artifact_sha256 必须是 64 位小写十六进制 SHA-256")
        ext_facts = _clean_list(external_receipt.get("facts_cited"), "external_receipt.facts_cited")
        ext_asms = _clean_list(external_receipt.get("assumptions"), "external_receipt.assumptions")
        ext_qs = _clean_list(external_receipt.get("open_questions"), "external_receipt.open_questions")
        if ext_facts:
            facts_cited = ext_facts
        if ext_asms:
            assumptions = ext_asms
        if ext_qs:
            open_questions = ext_qs
        cli_src = _clean_str(external_receipt.get("cli_source"), "external_receipt.cli_source", max_len=80) or "external_cli"
        tool_trace = [{"tool": "external_cli_receipt", "cli_source": cli_src}]

    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "engagement_id": eid,
        "ac_id": clean_ac,
        "mode": clean_mode,
        "effective_data_level": effective_level,
        "fde_role": clean_role,
        "builder_agent_id": builder_agent_id,
        "builder_model_family": builder_family,
        "executor": executor,
        "dispatched_by": clean_actor,
        "dispatched_at": _now_iso(),
        "instruction": clean_instr,
        "context_sha256": ctx_pack["context_sha256"],
        "status": status,
        "summary": summary_text,
        "artifact_ref": artifact_ref,
        "artifact_sha256": artifact_sha256,
        "findings": {
            "facts_cited": facts_cited[:20],
            "assumptions": assumptions[:20],
            "open_questions": open_questions[:20],
        },
        "tool_trace": tool_trace,
        "review": None,
        "promoted_evidence_id": "",
    }
    record["execution_sha256"] = _canonical_sha256(_execution_core(record))

    run_file = _run_path(Path(data_dir), eid, run_id)
    idx_file = runs_dir / INDEX_FILENAME
    with process_file_lock(store._fde_lock_path(run_file)):
        atomic_write_json(run_file, record, ensure_ascii=False, indent=2)
        _append_index_locked(
            idx_file,
            {
                "run_id": run_id,
                "ac_id": clean_ac,
                "mode": clean_mode,
                "builder_agent_id": builder_agent_id,
                "builder_model_family": builder_family,
                "context_sha256": ctx_pack["context_sha256"],
                "artifact_sha256": artifact_sha256,
                "execution_sha256": record["execution_sha256"],
                "dispatched_at": record["dispatched_at"],
            },
        )
    return {
        "ac_run": record,
        "context_bundle": ctx_pack["bundle"],
        "dispatch_plan": {
            "effective_data_level": effective_level,
            "executor": executor,
            "builder_agent_id": builder_agent_id,
            "builder_model_family": builder_family,
        },
    }


def review_ac_run(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
    *,
    decision: str,
    review_note: str,
    reviewer_actor: str,
    reviewer_agent_id: str = "",
    new_open_questions: Sequence[str] | str = (),
    sync_questions: bool = True,
) -> dict[str, Any]:
    """跨模型家族 + 独立复核人 SoD 复核，并将签认写入防篡改 events.jsonl。"""
    clean_dec = _clean_str(decision, "decision", required=True, max_len=16).lower()
    if clean_dec not in REVIEW_DECISIONS:
        raise AcWorkerError("invalid", f"decision 必须是 {', '.join(REVIEW_DECISIONS)}")
    clean_note = _clean_str(review_note, "review_note", required=True, max_len=1000)
    clean_actor = _clean_str(reviewer_actor, "reviewer_actor", required=True, max_len=160)
    extra_qs = _clean_list(new_open_questions, "new_open_questions")

    eid = store.validate_safe_id(engagement_id, "engagement_id")
    run_file = _run_path(Path(data_dir), eid, run_id)
    if not run_file.is_file():
        raise AcWorkerError("not_found", f"AC 执行记录不存在：{run_id}")

    with process_file_lock(store._fde_lock_path(run_file)):
        try:
            record = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AcWorkerError("corrupt", f"AC 执行记录损坏：{exc}") from exc
        if not isinstance(record, dict):
            raise AcWorkerError("corrupt", "AC 执行记录格式非法")
        verify_ac_run_integrity(record)

        if record.get("status") != "completed":
            raise AcWorkerError("not_completed", f"AC 执行 {run_id} 状态为 {record.get('status')}，不可复核通过")
        if record.get("promoted_evidence_id"):
            raise AcWorkerError("already_promoted", f"AC 执行 {run_id} 已晋升为证据 {record['promoted_evidence_id']}，不可覆盖复核")

        dispatched_by = str(record.get("dispatched_by") or "").strip().lower()
        if dispatched_by and clean_actor.lower() == dispatched_by:
            raise AcWorkerError(
                "self_review_forbidden",
                f"SoD 红线：复核人 {clean_actor} 不可与派单人 {record.get('dispatched_by')} 相同",
            )

        builder_family = str(record.get("builder_model_family") or "").strip()
        try:
            rev_plan = dispatch_bridge.resolve_fde_dispatch(
                Path(data_dir),
                engagement_id=eid,
                fde_role="independent_reviewer",
                task_type="review",
                requested_write=False,
                builder_model_family=builder_family,
                pinned_agent_id=reviewer_agent_id,
            )
        except dispatch_bridge.DispatchBridgeError as exc:
            raise AcWorkerError(exc.code, str(exc)) from exc

        rev_selected = rev_plan.get("selected_agent") or {}
        reviewer_family = str(rev_plan.get("model_family") or rev_selected.get("model_family") or "").strip()
        if builder_family and reviewer_family.lower() == builder_family.lower():
            raise AcWorkerError("same_family_review_forbidden", "D-022 跨家族硬门：复核模型家族不可与构建模型家族相同")

        # 写入 hash-chained events.jsonl 签认记录
        try:
            ev_rec = fde_events.append_event(
                Path(data_dir),
                eid,
                "signoff.recorded",
                {
                    "scope": "deliverable",
                    "target": f"ac_run:{record['run_id']}",
                    "decision": clean_dec,
                    "actor_email": clean_actor,
                    "comment": f"[{rev_selected.get('agent_id')}/{reviewer_family}] {clean_note}"[:500],
                    "evidence_ref": f"{record['artifact_ref']}#sha256:{record['artifact_sha256']}",
                },
                actor=clean_actor,
            )
        except fde_events.EventLogError as exc:
            raise AcWorkerError("event_log_corrupt", f"事件账写入失败：{exc.code}") from exc

        review_obj = {
            "decision": clean_dec,
            "review_note": clean_note,
            "reviewer_actor": clean_actor,
            "reviewer_agent_id": str(rev_selected.get("agent_id") or ""),
            "reviewer_model_family": reviewer_family,
            "cross_family_verified": True,
            "event_id": str(ev_rec.get("event_id") or ""),
            "reviewed_at": _now_iso(),
            "new_open_questions": extra_qs,
        }
        record["review"] = review_obj
        atomic_write_json(run_file, record, ensure_ascii=False, indent=2)

    synced_questions = 0
    if sync_questions and extra_qs:
        for q in extra_qs:
            res = context_ledger.add_open_question(
                Path(data_dir),
                eid,
                question=q,
                owner="client_dri",
                severity="normal",
                linked_ac_ids=[str(record.get("ac_id") or "")],
                actor=clean_actor,
                dedupe=True,
            )
            if not res.get("idempotent"):
                synced_questions += 1

    return {
        "ac_run": record,
        "review": review_obj,
        "synced_questions": synced_questions,
    }


def promote_ac_run_to_evidence(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
    *,
    actor: str = "fde@local",
    evidence_id: str = "",
    kind: str = "report",
) -> dict[str, Any]:
    """fail-closed 晋升：仅已完工 + 跨家族独立复核通过 + 事件链可证 + 哈希完整的 AC Run 可晋升为内部 Evidence。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    run_file = _run_path(Path(data_dir), eid, run_id)
    if not run_file.is_file():
        raise AcWorkerError("not_found", f"AC 执行记录不存在：{run_id}")

    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"
    clean_kind = _clean_str(kind, "kind", required=False, max_len=32).lower() or "report"
    if clean_kind not in ("eval", "report", "shadow", "runbook", "doc"):
        raise AcWorkerError("invalid", "kind 必须是 eval / report / shadow / runbook / doc")

    with process_file_lock(store._fde_lock_path(run_file)):
        try:
            record = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AcWorkerError("corrupt", f"AC 执行记录损坏：{exc}") from exc
        if not isinstance(record, dict):
            raise AcWorkerError("corrupt", "AC 执行记录格式非法")
        verify_ac_run_integrity(record)

        if record.get("promoted_evidence_id"):
            raise AcWorkerError("already_promoted", f"AC 执行 {run_id} 已晋升为证据 {record['promoted_evidence_id']}")
        if record.get("status") != "completed":
            raise AcWorkerError("not_completed", f"AC 执行 {run_id} 未成功完成，禁止晋升证据")

        rev = record.get("review")
        if not isinstance(rev, dict) or rev.get("decision") != "approved" or not rev.get("cross_family_verified"):
            raise AcWorkerError("review_required", f"AC 执行 {run_id} 尚未通过跨家族独立复核，禁止晋升证据")

        art_sha = str(record.get("artifact_sha256") or "").strip().lower()
        if not _SHA256_RE.match(art_sha):
            raise AcWorkerError("integrity_error", "AC 执行缺少合法 64 位 artifact_sha256")

        # 核验事件账中存在对应的跨家族复核签认事件
        rev_event_id = str(rev.get("event_id") or "").strip()
        try:
            events_list = fde_events.load_events(Path(data_dir), eid)
        except (fde_events.EventLogError, OSError, ValueError) as exc:
            raise AcWorkerError("event_log_corrupt", f"事件账损坏无法核验复核签认：{exc}") from exc
        expected_target = f"ac_run:{record['run_id']}"
        matched_event = any(
            e.get("event_id") == rev_event_id
            and e.get("event_type") == "signoff.recorded"
            and isinstance(e.get("payload"), dict)
            and e["payload"].get("scope") == "deliverable"
            and e["payload"].get("target") == expected_target
            and e["payload"].get("decision") == "approved"
            for e in events_list
        )
        if not matched_event:
            raise AcWorkerError("integrity_error", f"事件账中未找到匹配的复核签认事件 {rev_event_id}，拒绝晋升")

        target_ev_id = _clean_str(evidence_id, "evidence_id", max_len=64) or f"ev-{record['run_id']}"
        ev_ref = (
            f"{record['artifact_ref']} "
            f"[ac_run={record['run_id']} ctx={str(record['context_sha256'])[:12]} "
            f"builder={record['builder_agent_id']} reviewer={rev.get('reviewer_agent_id')}]"
        )

    # 释放外层读锁后再调用 writer.record_evidence（避免与 writer 内部锁重入死锁）
    try:
        ev = fde_writer.record_evidence(
            Path(data_dir),
            eid,
            evidence_id=target_ev_id,
            ac_ids=[str(record["ac_id"])],
            kind=clean_kind,
            ref=ev_ref[:500],
            sha256=art_sha,
            visibility="internal",
            actor=clean_actor,
        )
    except fde_writer.FdeWriteError as exc:
        raise AcWorkerError(exc.code, str(exc)) from exc

    with process_file_lock(store._fde_lock_path(run_file)):
        record["promoted_evidence_id"] = ev.evidence_id
        record["promoted_at"] = _now_iso()
        record["promoted_by"] = clean_actor
        atomic_write_json(run_file, record, ensure_ascii=False, indent=2)

    return {"ac_run": record, "evidence": ev.as_dict()}


def summarize_ac_runs(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读投影摘要，供 engagement_detail 与 04 证据 / 02 作战台消费。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        return {
            "status": "corrupt",
            "total_count": 0,
            "completed_count": 0,
            "approved_count": 0,
            "promoted_count": 0,
            "pending_review_count": 0,
            "runs": [],
            "error": str(exc),
        }
    runs_dir = _ac_runs_dir(Path(data_dir), eid)
    if not runs_dir.is_dir():
        return {
            "status": "none",
            "total_count": 0,
            "completed_count": 0,
            "approved_count": 0,
            "promoted_count": 0,
            "pending_review_count": 0,
            "runs": [],
        }

    runs: list[dict[str, Any]] = []
    corrupt_err = ""
    for child in sorted(runs_dir.glob("*.json")):
        try:
            parsed = json.loads(child.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise AcWorkerError("corrupt", f"{child.name} 非 JSON 对象")
            verify_ac_run_integrity(parsed)
            runs.append(parsed)
        except (OSError, ValueError, AcWorkerError) as exc:
            corrupt_err = f"{child.name}: {exc}"
            break

    if corrupt_err:
        return {
            "status": "corrupt",
            "total_count": len(runs),
            "completed_count": 0,
            "approved_count": 0,
            "promoted_count": 0,
            "pending_review_count": 0,
            "runs": [],
            "error": corrupt_err,
        }

    runs.sort(key=lambda r: str(r.get("dispatched_at") or ""), reverse=True)
    completed = sum(1 for r in runs if r.get("status") == "completed")
    approved = sum(1 for r in runs if isinstance(r.get("review"), dict) and r["review"].get("decision") == "approved")
    promoted = sum(1 for r in runs if bool(r.get("promoted_evidence_id")))
    pending_review = sum(1 for r in runs if r.get("status") == "completed" and r.get("review") is None)
    return {
        "status": "valid" if runs else "none",
        "total_count": len(runs),
        "completed_count": completed,
        "approved_count": approved,
        "promoted_count": promoted,
        "pending_review_count": pending_review,
        "runs": runs,
    }


__all__ = [
    "SCHEMA_VERSION",
    "AC_RUNS_DIR",
    "EXECUTION_MODES",
    "REVIEW_DECISIONS",
    "WORKING_CONVENTIONS",
    "AcWorkerError",
    "verify_ac_run_integrity",
    "build_ac_context_bundle",
    "dispatch_ac_run",
    "review_ac_run",
    "promote_ac_run_to_evidence",
    "summarize_ac_runs",
]
