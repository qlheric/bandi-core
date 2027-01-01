"""上下文约束下的 AC 级 AI 员工派单、独立复核与 Evidence 晋升内核（v4.1.0 模块化瘦身版）。

模块边界（100% 向后兼容重导出）：
- `v2.fde.ac_worker_context`：四层业务上下文装配、`prefix_sha256` 稳定前缀、三态解析与双哈希防篡改校验；
- `v2.fde.ac_worker_review`：跨家族只读 AI 实审、独立人类 SoD 签认与 fail-closed Evidence 晋升；
- 本模块：同步派单 `dispatch_ac_run`（含受控只读 MCP 工具与实时 `on_token` 回调透传）、记录落盘与只读摘要。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import (
    dispatch_bridge,
    edge_bridge,
    local_executor,
    local_readonly_tools,
    state_io,
    store,
)
from .ac_worker_context import (
    AC_ARTIFACT_BLOB_NS,
    AC_RUNS_DIR,
    EXECUTION_MODES,
    INDEX_FILENAME,
    REVIEW_DECISIONS,
    SCHEMA_VERSION,
    WORKING_CONVENTIONS,
    AcWorkerError,
    _ABS_PATH_OR_PII_RE,
    _SAFE_REL_ARTIFACT_RE,
    _SAFE_RUN_ID_RE,
    _SHA256_RE,
    _ac_runs_dir,
    _ai_review_core,
    _artifact_blob_key,
    _canonical_sha256,
    _clean_list,
    _clean_str,
    _execution_core,
    _latest_ard_dict,
    _load_ard_ac,
    _new_run_id,
    _now_iso,
    _parse_three_state_from_text,
    _review_core,
    _run_path,
    _sanitize_external_text,
    _validate_safe_external_artifact_ref,
    build_ac_context_bundle,
    verify_ac_run_integrity,
)
from .ac_worker_review import (
    _verify_local_artifact_hash,
    get_ac_run,
    get_ac_run_patch,
    promote_ac_run_to_evidence,
    review_ac_run,
    run_cross_family_ai_review,
)
from .fs_lock import process_file_lock

_LOGGER = logging.getLogger(__name__)


def _append_index_locked(
    index_path: Path,
    entry: Mapping[str, Any],
    *,
    data_dir: Path | None = None,
    engagement_id: str = "",
) -> None:
    if data_dir is not None and state_io.is_ha_mode(Path(data_dir)):
        state_io.append_jsonl_record(
            Path(data_dir),
            namespace="ac_runs_index",
            file_path=index_path,
            record=entry,
            engagement_id=engagement_id,
        )
        return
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
    enable_mcp_readonly_tools: bool = False,
    on_token: Callable[[str], None] | None = None,
    patch_edits: list[Mapping[str, Any]] | None = None,
    run_docker_tests: bool = False,
    docker_runner: str = "unittest",
    docker_test_targets: list[str] | tuple[str, ...] = (),
    max_repair_rounds: int = 2,
    allow_test_file_edits: bool = False,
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

    ws_for_ctx = Path(workspace) if (workspace and Path(workspace).is_dir()) else None
    ctx_pack = build_ac_context_bundle(Path(data_dir), engagement_id, ac_id, workspace=ws_for_ctx)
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
    pm_info = plan.get("plugin_mount") if isinstance(plan.get("plugin_mount"), Mapping) else {}
    req_local_only = bool(pm_info.get("requires_local_only", False) or plan.get("requires_local_only", False))
    exec_bundle_sha = str(pm_info.get("active_bundle_sha256") or "")
    allowed_local_tools = (
        tuple(str(t) for t in (pm_info.get("allowed_local_tools") or []))
        if pm_info.get("allowed_local_tools")
        else None
    )

    if clean_mode == "external_cli_receipt" and (effective_level != "L1" or req_local_only):
        raise AcWorkerError(
            "data_level_blocked",
            f"D-007 红线：数据密级 {effective_level} / requires_local_only={req_local_only} 禁止使用 external_cli_receipt，请改用 worker:local-* 模式",
        )
    if (effective_level in ("L2", "L3") or req_local_only) and not dispatch_bridge.is_local_executor(executor):
        raise AcWorkerError(
            "data_level_blocked",
            f"D-007 红线：数据密级 {effective_level} / requires_local_only={req_local_only} 仅允许 worker:local-* 执行器，拒绝 {executor}",
        )

    run_id = _new_run_id()
    runs_dir = _ac_runs_dir(Path(data_dir), eid)
    if not state_io.is_ha_mode(Path(data_dir)):
        runs_dir.mkdir(parents=True, exist_ok=True)
    artifact_rel = f"{AC_RUNS_DIR}/{run_id}.artifact.md"
    artifact_abs = store.engagement_dir(Path(data_dir), eid) / artifact_rel

    prompt_full = ctx_pack["prompt"] + (f"\n\n## 补充任务指令\n{clean_instr}" if clean_instr else "")
    context_seeded = {
        "facts_count": len(ctx_pack["bundle"].get("active_business_facts") or []),
        "assumptions_count": len(ctx_pack["bundle"].get("open_assumptions") or []),
        "open_questions_count": len(ctx_pack["bundle"].get("open_questions") or []),
    }
    facts_cited: list[str] = []
    assumptions: list[str] = []
    open_questions: list[str] = []
    summary_text = ""
    tool_trace: list[dict[str, Any]] = []
    status = "completed"
    artifact_ref = artifact_rel
    artifact_sha256 = ""
    artifact_verification = "local_disk_hashed"
    patch_proposal_meta: dict[str, Any] | None = None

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
            listed = local_readonly_tools.execute_readonly_tool(ws, "list_files", {"glob_pattern": "*", "max_results": 40})
            if not listed.get("ok"):
                raise AcWorkerError("unsafe_workspace", str(listed.get("error") or listed.get("error_code") or "工作区只读扫描被拒绝"))
            files = listed.get("files") or []
            tool_trace.append({"tool": "list_files", "count": len(files), "total_matched": int(listed.get("total_matched") or len(files))})
            md_lines.append(f"- workspace_files_sampled: {len(files)}")
            facts_cited.append(f"[workspace] 囚禁只读扫描工作区安全文件 {len(files)} 项（零敏感文件泄露）")

            query_text = _clean_str(search_query, "search_query", max_len=120) or clean_ac
            searched = local_readonly_tools.execute_readonly_tool(
                ws, "search_text", {"query": query_text, "max_matches": 10}
            )
            if searched.get("ok"):
                matches = searched.get("matches") or []
                tool_trace.append({"tool": "search_text", "query": query_text, "matches": len(matches)})
                md_lines.append(f"- search_matches({query_text}): {len(matches)}")
                for m in matches[:5]:
                    preview = str(m.get("preview") or "").strip()[:140]
                    facts_cited.append(f"[workspace:{m.get('path')}:{m.get('line')}] {preview}")
                if not matches:
                    open_questions.append(f"工作区中未检索到关键词 {query_text!r}，请确认验证目标路径或补充关键词")
        else:
            md_lines.append("- workspace: 未挂载工作区，仅完成上下文包装配核查")
            assumptions.append("本次未挂载代码工作区，仅基于四层上下文台账做静态契约核查")
        if clean_instr:
            md_lines.append(f"- instruction: {clean_instr}")
        md_lines.extend(["", "## 本次实测发现", *(f"- {x}" for x in facts_cited[:15])])
        if open_questions:
            md_lines.extend(["", "## 本次新发现待确认问题", *(f"- {x}" for x in open_questions[:10])])
        content = "\n".join(md_lines) + "\n"
        blob_meta = state_io.put_verified_blob(
            Path(data_dir),
            blob_namespace=AC_ARTIFACT_BLOB_NS,
            blob_key=_artifact_blob_key(eid, artifact_rel),
            raw_bytes=content.encode("utf-8"),
            file_path=artifact_abs,
            content_type="text/markdown; charset=utf-8",
        )
        artifact_sha256 = str(blob_meta["sha256"])
        summary_text = f"完成确定性囚禁只读核查（命中 {len(facts_cited)} 条实测依据，{len(tool_trace)} 步只读工具）"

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
                allowed_tool_names=allowed_local_tools,
                max_steps=max_steps,
                write_output_file=False,
                data_dir=Path(data_dir),
                engagement_id=eid,
                enable_mcp_readonly_tools=bool(enable_mcp_readonly_tools),
                stream=bool(on_token is not None),
                on_token=on_token,
                env=env,
                opener=opener,
            )
        except local_executor.LocalExecutorError as exc:
            raise AcWorkerError(exc.code, str(exc)) from exc
        if not res.get("success"):
            status = "failed"
        raw_out = str(res.get("text") or res.get("error") or "").strip()
        tool_trace = list(res.get("tool_trace") or res.get("tool_calls") or [])[:30]
        parsed_tri = _parse_three_state_from_text(raw_out)
        facts_cited = parsed_tri["facts_cited"]
        assumptions = parsed_tri["assumptions"]
        open_questions = parsed_tri["open_questions"]
        content = (
            f"# AC Worker Local Readonly Loop ({run_id})\n"
            f"- engagement_id: {eid}\n"
            f"- ac_id: {clean_ac}\n"
            f"- context_sha256: {ctx_pack['context_sha256']}\n"
            f"- executor: {executor}\n"
            f"- mcp_readonly_tools: {bool(enable_mcp_readonly_tools)}\n"
            f"- success: {bool(res.get('success'))}\n\n"
            f"{raw_out}\n"
        )
        blob_meta = state_io.put_verified_blob(
            Path(data_dir),
            blob_namespace=AC_ARTIFACT_BLOB_NS,
            blob_key=_artifact_blob_key(eid, artifact_rel),
            raw_bytes=content.encode("utf-8"),
            file_path=artifact_abs,
            content_type="text/markdown; charset=utf-8",
        )
        artifact_sha256 = str(blob_meta["sha256"])
        summary_text = raw_out[:300] or ("本地囚禁只读循环执行完成" if status == "completed" else "本地只读循环执行失败")

    elif clean_mode == "local_patch_proposal":
        from . import worker_spi as _wspi

        if not workspace or not Path(workspace).is_dir():
            raise AcWorkerError("invalid", "local_patch_proposal 必须提供合法只读 workspace 目录")
        validated_edits: tuple[Mapping[str, Any], ...] | None = None
        if patch_edits is not None:
            if isinstance(patch_edits, (str, bytes)) or not isinstance(patch_edits, Sequence):
                raise AcWorkerError("invalid", "patch_edits 必须是编辑对象列表")
            checked_edits: list[Mapping[str, Any]] = []
            for idx, item in enumerate(patch_edits):
                if not isinstance(item, Mapping):
                    raise AcWorkerError("invalid", f"patch_edits[{idx}] 必须是 JSON 对象")
                checked_edits.append(dict(item))
            validated_edits = tuple(checked_edits)
        adapter = _wspi.LocalPatchProposalAdapter()
        spec = _wspi.WorkerTaskSpec(
            run_id=run_id,
            engagement_id=eid,
            ac_id=clean_ac,
            data_level=effective_level,
            mode=clean_mode,
            fde_role=clean_role,
            builder_agent_id=builder_agent_id,
            builder_model_family=builder_family,
            executor=executor,
            instruction=clean_instr,
            context_sha256=ctx_pack["context_sha256"],
            context_prompt=ctx_pack["prompt"],
            context_bundle=ctx_pack["bundle"],
            workspace=Path(workspace),
            max_steps=max_steps,
            env=env,
            opener=opener,
            allowed_local_tools=allowed_local_tools,
            data_dir=Path(data_dir),
            enable_mcp_readonly_tools=bool(enable_mcp_readonly_tools),
            stream_tokens=bool(on_token is not None),
            on_token=on_token,
            patch_edits=validated_edits,
            run_docker_tests=bool(run_docker_tests),
            docker_runner=str(docker_runner or "unittest"),
            docker_test_targets=tuple(str(t) for t in docker_test_targets),
            max_repair_rounds=max(0, min(int(max_repair_rounds), 2)),
            allow_test_file_edits=bool(allow_test_file_edits),
            repo_map_sha256=str(ctx_pack.get("repo_map_sha256") or ""),
        )
        try:
            handle = adapter.start(spec)
        except _wspi.WorkerSpiError as exc:
            raise AcWorkerError(exc.code, str(exc)) from exc
        rec_out = adapter.collect_receipt(handle)
        status = "completed" if rec_out.get("status") == "completed" else "failed"
        content = str(rec_out.get("artifact_content") or "")
        art_guard = edge_bridge.scan_and_neutralize_text(content, source="ac_worker", record_metric=True)
        if art_guard["injection_guard"].get("verdict") == "blocked_sanitized":
            content = str(art_guard["text"])
        blob_meta = state_io.put_verified_blob(
            Path(data_dir),
            blob_namespace=AC_ARTIFACT_BLOB_NS,
            blob_key=_artifact_blob_key(eid, artifact_rel),
            raw_bytes=content.encode("utf-8"),
            file_path=artifact_abs,
            content_type="text/markdown; charset=utf-8",
        )
        artifact_sha256 = str(blob_meta["sha256"])
        patch_meta_in = rec_out.get("patch_proposal")
        patch_diff_txt = str(rec_out.get("patch_diff") or "")
        if isinstance(patch_meta_in, Mapping) and patch_diff_txt:
            p_rel = str(patch_meta_in.get("patch_ref") or f"{AC_RUNS_DIR}/{run_id}.patch.diff")
            p_abs = store.engagement_dir(Path(data_dir), eid) / p_rel
            p_blob = state_io.put_verified_blob(
                Path(data_dir),
                blob_namespace=AC_ARTIFACT_BLOB_NS,
                blob_key=_artifact_blob_key(eid, p_rel),
                raw_bytes=patch_diff_txt.encode("utf-8"),
                file_path=p_abs,
                content_type="text/x-diff; charset=utf-8",
            )
            patch_proposal_meta = dict(patch_meta_in)
            patch_proposal_meta["patch_ref"] = p_rel
            patch_proposal_meta["patch_sha256"] = str(p_blob["sha256"])
        rec_findings = rec_out.get("findings") if isinstance(rec_out.get("findings"), Mapping) else {}
        facts_cited = [edge_bridge.neutralize_high_risk_text(str(x)) for x in (rec_findings.get("facts_cited") or [])]
        assumptions = [edge_bridge.neutralize_high_risk_text(str(x)) for x in (rec_findings.get("assumptions") or [])]
        open_questions = [edge_bridge.neutralize_high_risk_text(str(x)) for x in (rec_findings.get("open_questions") or [])]
        tool_trace = list(rec_out.get("tool_trace") or [])[:30]
        summary_text = edge_bridge.neutralize_high_risk_text(str(rec_out.get("summary") or "沙箱补丁提案已处理"))[:300]

    else:  # external_cli_receipt (L1 only)
        if not isinstance(external_receipt, Mapping):
            raise AcWorkerError("invalid", "external_cli_receipt 模式必须提供 external_receipt 对象")
        summary_text = _sanitize_external_text(
            _clean_str(external_receipt.get("summary"), "external_receipt.summary", required=True, max_len=1000)
        )
        artifact_ref = _validate_safe_external_artifact_ref(external_receipt.get("artifact_ref"))
        artifact_sha256 = _clean_str(external_receipt.get("artifact_sha256"), "external_receipt.artifact_sha256", required=True, max_len=64).lower()
        if not _SHA256_RE.match(artifact_sha256):
            raise AcWorkerError("invalid", "external_receipt.artifact_sha256 必须是 64 位小写十六进制 SHA-256")
        facts_cited = _clean_list(external_receipt.get("facts_cited"), "external_receipt.facts_cited", sanitize=True)
        assumptions = _clean_list(external_receipt.get("assumptions"), "external_receipt.assumptions", sanitize=True)
        open_questions = _clean_list(external_receipt.get("open_questions"), "external_receipt.open_questions", sanitize=True)
        combined_ext = "\n".join([summary_text, *facts_cited, *assumptions, *open_questions])
        ext_guard = edge_bridge.scan_and_neutralize_text(combined_ext, source="ac_worker", record_metric=True)
        if ext_guard["injection_guard"].get("verdict") == "blocked_sanitized":
            summary_text = edge_bridge.neutralize_high_risk_text(summary_text)
            facts_cited = [edge_bridge.neutralize_high_risk_text(x) for x in facts_cited]
            assumptions = [edge_bridge.neutralize_high_risk_text(x) for x in assumptions]
            open_questions = [edge_bridge.neutralize_high_risk_text(x) for x in open_questions]
        cli_src = _clean_str(external_receipt.get("cli_source"), "external_receipt.cli_source", max_len=80) or "external_cli"
        tool_trace = [{"tool": "external_cli_receipt", "cli_source": cli_src}]
        artifact_verification = "declared_external_unverified"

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
        "context_seeded": context_seeded,
        "status": status,
        "summary": summary_text,
        "artifact_ref": artifact_ref,
        "artifact_sha256": artifact_sha256,
        "artifact_verification": artifact_verification,
        "findings": {
            "facts_cited": facts_cited[:20],
            "assumptions": assumptions[:20],
            "open_questions": open_questions[:20],
        },
        "tool_trace": tool_trace,
        "review": None,
        "promoted_evidence_id": "",
    }
    if exec_bundle_sha:
        record["binding_schema_version"] = "2.2"
        record["execution_bundle_sha256"] = exec_bundle_sha
    if patch_proposal_meta is not None:
        record["patch_proposal"] = patch_proposal_meta
    record["execution_sha256"] = _canonical_sha256(_execution_core(record))

    run_file = _run_path(Path(data_dir), eid, run_id)
    idx_file = runs_dir / INDEX_FILENAME
    with process_file_lock(store._fde_lock_path(run_file)):
        state_io.write_json_doc(
            Path(data_dir),
            namespace="ac_run_doc",
            doc_key=f"{eid}:{run_id}",
            engagement_id=eid,
            file_path=run_file,
            payload=record,
            ensure_ascii=False,
            indent=2,
        )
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
            data_dir=Path(data_dir),
            engagement_id=eid,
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


def persist_ac_run_record(
    data_dir: Path,
    engagement_id: str,
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """标准化落盘单个 AC 执行记录（计算 execution_sha256 并追加 index.jsonl）。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    out = dict(record)
    out["execution_sha256"] = _canonical_sha256(_execution_core(out))
    run_id = str(out.get("run_id") or "")
    run_file = _run_path(Path(data_dir), eid, run_id)
    idx_file = _ac_runs_dir(Path(data_dir), eid) / INDEX_FILENAME
    with process_file_lock(store._fde_lock_path(run_file)):
        state_io.write_json_doc(
            Path(data_dir),
            namespace="ac_run_doc",
            doc_key=f"{eid}:{run_id}",
            engagement_id=eid,
            file_path=run_file,
            payload=out,
            ensure_ascii=False,
            indent=2,
        )
        _append_index_locked(
            idx_file,
            {
                "run_id": run_id,
                "ac_id": str(out.get("ac_id") or ""),
                "mode": str(out.get("mode") or ""),
                "builder_agent_id": str(out.get("builder_agent_id") or ""),
                "builder_model_family": str(out.get("builder_model_family") or ""),
                "context_sha256": str(out.get("context_sha256") or ""),
                "artifact_sha256": str(out.get("artifact_sha256") or ""),
                "execution_sha256": out["execution_sha256"],
                "dispatched_at": str(out.get("dispatched_at") or ""),
            },
            data_dir=Path(data_dir),
            engagement_id=eid,
        )
    return out


def persist_failed_patch_run(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
    spec: Any,
    exc: BaseException,
    *,
    actor: str = "fde@local",
) -> dict[str, Any] | None:
    """终结失败补丁作业落盘不可变 failed ac_run（供 HITL 接管/升级在 Diff 视图可达）。"""
    if str(getattr(spec, "mode", "")) != "local_patch_proposal":
        return None
    data_path = Path(data_dir)
    try:
        get_ac_run(data_path, engagement_id, run_id)
        return None
    except AcWorkerError as existing:
        if existing.code != "not_found":
            return None
    except ValueError:
        return None
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        code = str(getattr(exc, "code", "") or "patch_failed")
        msg = edge_bridge.neutralize_high_risk_text(str(exc))[:300] or "补丁提案生成失败"
        history = list(getattr(exc, "attempt_history", []) or [])
        t1_raw = getattr(exc, "tier1_report", None)
        t1_rep = dict(t1_raw) if isinstance(t1_raw, Mapping) else None
        artifact_rel, patch_rel = f"{AC_RUNS_DIR}/{run_id}.md", f"{AC_RUNS_DIR}/{run_id}.patch.diff"
        eng_dir = store.engagement_dir(data_path, eid)
        content = f"# Patch Proposal Failed ({run_id})\n\n- error_code: {code}\n- summary: {msg}\n"
        art_meta = state_io.put_verified_blob(data_path, blob_namespace=AC_ARTIFACT_BLOB_NS, blob_key=_artifact_blob_key(eid, artifact_rel), raw_bytes=content.encode("utf-8"), file_path=eng_dir / artifact_rel, content_type="text/markdown; charset=utf-8")
        patch_blob = state_io.put_verified_blob(data_path, blob_namespace=AC_ARTIFACT_BLOB_NS, blob_key=_artifact_blob_key(eid, patch_rel), raw_bytes=b"", file_path=eng_dir / patch_rel, content_type="text/x-diff; charset=utf-8")
        blocker = {"rule": code, "path": "", "line": 0, "message": msg}
        patch_meta = {"schema_version": "bandi-patch-proposal/1.1", "patch_ref": patch_rel, "patch_sha256": str(patch_blob["sha256"]), "passed": False, "error_code": code, "changed_files": [], "file_hashes": {}, "diff_stats": {"files_changed": 0, "lines_added": 0, "lines_removed": 0}, "tier0_report": {"passed": False, "blocker_count": 1, "warning_count": 0, "blockers": [blocker], "warnings": []}, "tier1_report": t1_rep, "attempt_history": history, "tdrl_attempts": len(history), "tdrl_stopped_reason": str(getattr(exc, "tdrl_stopped_reason", "") or ""), "allow_test_file_edits": bool(getattr(spec, "allow_test_file_edits", False)), "repo_map_sha256": str(getattr(spec, "repo_map_sha256", "") or ""), "readonly_original_workspace": True, "auto_applied": False, "apply_command_hint": ""}
        record = {"schema_version": SCHEMA_VERSION, "run_id": run_id, "engagement_id": eid, "ac_id": str(getattr(spec, "ac_id", "") or ""), "mode": "local_patch_proposal", "effective_data_level": str(getattr(spec, "data_level", "") or "L2"), "fde_role": str(getattr(spec, "fde_role", "") or "builder"), "builder_agent_id": str(getattr(spec, "builder_agent_id", "") or ""), "builder_model_family": str(getattr(spec, "builder_model_family", "") or ""), "executor": str(getattr(spec, "executor", "") or ""), "dispatched_by": str(actor or "fde@local"), "dispatched_at": _now_iso(), "instruction": str(getattr(spec, "instruction", "") or "")[:2000], "context_sha256": str(getattr(spec, "context_sha256", "") or ""), "context_seeded": False, "status": "failed", "summary": f"补丁提案生成失败（{code}）：{msg}"[:300], "artifact_ref": artifact_rel, "artifact_sha256": str(art_meta["sha256"]), "artifact_verification": "local_disk_hashed", "findings": {"facts_cited": [], "assumptions": [], "open_questions": []}, "tool_trace": [], "review": None, "promoted_evidence_id": "", "patch_proposal": patch_meta}
        return persist_ac_run_record(data_path, eid, record)
    except (OSError, ValueError, AcWorkerError, state_io.StateIoError) as err:
        _LOGGER.warning("落盘失败补丁 ac_run 异常 run_id=%s err=%s", run_id, type(err).__name__)
        return None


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
    runs: list[dict[str, Any]] = []
    corrupt_err = ""
    if state_io.is_ha_mode(Path(data_dir)):
        try:
            ha_docs = state_io.list_json_docs(
                Path(data_dir),
                namespace="ac_run_doc",
                dir_path=_ac_runs_dir(Path(data_dir), eid),
                engagement_id=eid,
                skip_corrupt=False,
            )
            for _dkey, parsed in ha_docs:
                verify_ac_run_integrity(parsed)
                runs.append(parsed)
        except (state_io.StateIoError, AcWorkerError, ValueError) as exc:
            corrupt_err = str(exc)
    else:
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
        for child in sorted(runs_dir.glob("*.json")):
            if child.name.endswith(".job.json"):
                continue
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
    "_latest_ard_dict",
    "_load_ard_ac",
    "_verify_local_artifact_hash",
    "verify_ac_run_integrity",
    "build_ac_context_bundle",
    "persist_ac_run_record",
    "dispatch_ac_run",
    "get_ac_run",
    "get_ac_run_patch",
    "run_cross_family_ai_review",
    "review_ac_run",
    "promote_ac_run_to_evidence",
    "summarize_ac_runs",
]
