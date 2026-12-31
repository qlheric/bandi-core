"""补丁失败人机协同接管（HITL Takeover）与异构模型升级续跑内核（v4.3.0 Wave 2）。

核心不变量（严守 R1 / R3 / 0 新表 / 四眼 SoD）：
1. **零第二状态机、零新增 PostgreSQL 表**：不原地覆盖原失败 `ac_run`，而是派生一条全新不可变子 `ac_run`
   （携带 `parent_run_id`、`takeover_kind`、`patch_author_actor` 与 `inherited_diagnosis`），全部复用
   `ac_run_doc` 与 `ac_run_artifacts` BlobStore，维持 53/53 = 100% 零共享盘 HA；
2. **零信用继承（Fresh Verification）**：绝不复用父 run 的通过结论，每次人工接管或模型升级均强制在
   全新 `.git`-stripped 影子树重走 Tier-0 AST/反作弊 + 可选 Tier-1 Docker 单测；
3. **铁血四眼 SoD**：`human_patch_edit` 将接管编辑的操作员身份写入 `patch_author_actor`（并纳入
   `execution_sha256` 密码学锚定），后续 `review_ac_run` 与 `build_patch_handoff_pack` 均拒绝
   `reviewer == dispatched_by OR reviewer == patch_author_actor`（含 NFKC / 邮箱别名归一），杜绝自改自批；
4. **密级不降级（D-007）**：模型升级续跑（`model_escalation`）严格重走 `dispatch_bridge` 与
   L2/L3 仅 `worker:local-*` 硬门禁，绝不把 L2/L3 项目升级外泄到公有云。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import (
    ac_worker,
    ac_worker_context,
    agent_routing,
    dispatch_bridge,
    edge_bridge,
    patch_sandbox,
    security_primitives,
    state_io,
    store,
    worker_spi,
)

TAKEOVER_KIND_HUMAN = "human_patch_edit"
TAKEOVER_KIND_ESCALATE = "model_escalation"


def _load_parent_run_and_diagnosis(
    data_dir: Path,
    engagement_id: str,
    parent_run_id: str,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """加载并密码学验真父 ac_run，提炼脱敏后的可继承诊断摘要（绝不继承父 run 的通过态）。"""
    parent = ac_worker.get_ac_run(Path(data_dir), engagement_id, parent_run_id)
    pp = parent.get("patch_proposal") if isinstance(parent.get("patch_proposal"), Mapping) else {}
    hist = list(pp.get("attempt_history") or []) if isinstance(pp, Mapping) else []
    last_failures: list[str] = []
    for item in hist[-3:]:
        if isinstance(item, Mapping):
            fs = str(item.get("failure_summary") or "").strip()
            if fs:
                last_failures.append(
                    edge_bridge.neutralize_high_risk_text(
                        security_primitives.scrub_text_pii_and_secrets(fs, max_len=400)
                    )
                )
    parent_summary = edge_bridge.neutralize_high_risk_text(
        security_primitives.scrub_text_pii_and_secrets(str(parent.get("summary") or ""), max_len=400)
    )
    parent_diff_excerpt = ""
    if isinstance(pp, Mapping) and pp.get("patch_ref"):
        try:
            patch_view = ac_worker.get_ac_run_patch(Path(data_dir), engagement_id, parent_run_id)
            raw_diff = str(patch_view.get("unified_diff") or "")
            if raw_diff:
                parent_diff_excerpt = edge_bridge.neutralize_high_risk_text(
                    security_primitives.scrub_text_pii_and_secrets(raw_diff[:2400], max_len=2400)
                )
        except ac_worker.AcWorkerError:
            parent_diff_excerpt = ""

    t1 = pp.get("tier1_report") if isinstance(pp, Mapping) else None
    t1_map = t1 if isinstance(t1, Mapping) else {}
    t1_status = str(t1_map.get("status") or "")
    diagnosis = {
        "parent_run_id": str(parent.get("run_id") or parent_run_id),
        "parent_status": str(parent.get("status") or ""),
        "parent_executor": str(parent.get("executor") or ""),
        "parent_patch_sha256": str(pp.get("patch_sha256") or "")[:16],
        "parent_changed_files": [str(x) for x in (pp.get("changed_files") or [])[:12]],
        "parent_failure_summaries": last_failures,
        "parent_summary": parent_summary,
        "parent_docker_runner": str(t1_map.get("runner") or ""),
        "parent_docker_test_targets": [str(x) for x in (t1_map.get("test_targets") or []) if str(x).strip()],
        "parent_run_docker_tests": bool(t1_map.get("executed"))
        or t1_status in ("passed", "failed", "timeout", "no_tests"),
    }
    prompt_lines = [
        f"## 继承自父执行 `{diagnosis['parent_run_id']}` 的只读失败诊断（绝不继承通过结论，需重新验真）",
        f"- 父执行状态：{diagnosis['parent_status']} · 父执行器：{diagnosis['parent_executor']}",
    ]
    if diagnosis["parent_changed_files"]:
        prompt_lines.append(f"- 上一轮尝试触达的文件：{', '.join(diagnosis['parent_changed_files'])}")
    if diagnosis["parent_summary"]:
        prompt_lines.append(f"- 父执行摘要：{diagnosis['parent_summary']}")
    if last_failures:
        prompt_lines.append("- 父执行最近失败原因：")
        for idx, fl in enumerate(last_failures, 1):
            prompt_lines.append(f"  {idx}. {fl}")
    if parent_diff_excerpt:
        prompt_lines.append(f"\n<parent_attempt_diff_excerpt>\n{parent_diff_excerpt}\n</parent_attempt_diff_excerpt>")
    return parent, diagnosis, "\n".join(prompt_lines)


def _inherit_parent_docker_config(
    parent: Mapping[str, Any],
    *,
    docker_runner: str,
    docker_test_targets: Sequence[str],
) -> tuple[str, tuple[str, ...]]:
    """继承父 run 的 Tier-1 Docker 配置：调用方未指定（或默认 unittest）时回落到父 runner 与测试目标。"""
    pp = parent.get("patch_proposal") if isinstance(parent.get("patch_proposal"), Mapping) else {}
    t1 = pp.get("tier1_report") if isinstance(pp, Mapping) else None
    t1_map = t1 if isinstance(t1, Mapping) else {}
    parent_runner = str(t1_map.get("runner") or "").strip().lower()
    parent_targets = tuple(str(t) for t in (t1_map.get("test_targets") or []) if str(t).strip())

    caller_runner_raw = str(docker_runner or "").strip().lower()
    effective_runner = caller_runner_raw or "unittest"
    if (not caller_runner_raw or caller_runner_raw == "unittest") and (
        parent_runner in patch_sandbox.SUPPORTED_DOCKER_RUNNERS and parent_runner != "unittest"
    ):
        effective_runner = parent_runner

    caller_targets = tuple(str(t) for t in docker_test_targets if str(t).strip())
    effective_targets = caller_targets or parent_targets
    return effective_runner, effective_targets


def _persist_derived_patch_run(
    data_dir: Path,
    *,
    run_id: str,
    eid: str,
    parent: Mapping[str, Any],
    diagnosis: Mapping[str, Any],
    takeover_kind: str,
    patch_author_actor: str,
    dispatched_by: str,
    executor: str,
    builder_agent_id: str,
    builder_family: str,
    effective_level: str,
    instruction: str,
    ctx_pack: Mapping[str, Any],
    receipt: Mapping[str, Any],
    status: str,
    extra_lineage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """将派生子补丁 run 以完整防篡改哈希与 BlobStore 形式原子落盘。"""
    clean_run_id = str(run_id or "").strip() or ac_worker._new_run_id()
    run_id = clean_run_id
    runs_dir = ac_worker._ac_runs_dir(Path(data_dir), eid)
    if not state_io.is_ha_mode(Path(data_dir)):
        runs_dir.mkdir(parents=True, exist_ok=True)
    artifact_rel = f"{ac_worker.AC_RUNS_DIR}/{run_id}.md"
    artifact_abs = store.engagement_dir(Path(data_dir), eid) / artifact_rel

    md_content = str(receipt.get("artifact_content") or f"# Derived Patch Run ({run_id})\n")
    blob_meta = state_io.put_verified_blob(
        Path(data_dir),
        blob_namespace=ac_worker.AC_ARTIFACT_BLOB_NS,
        blob_key=ac_worker._artifact_blob_key(eid, artifact_rel),
        raw_bytes=md_content.encode("utf-8"),
        file_path=artifact_abs,
        content_type="text/markdown; charset=utf-8",
    )
    artifact_sha256 = str(blob_meta["sha256"])

    patch_meta_out: dict[str, Any] | None = None
    raw_patch_obj = receipt.get("patch_proposal")
    if isinstance(raw_patch_obj, Mapping):
        patch_rel = f"{ac_worker.AC_RUNS_DIR}/{run_id}.patch.diff"
        patch_abs = store.engagement_dir(Path(data_dir), eid) / patch_rel
        diff_text = str(receipt.get("patch_diff") or raw_patch_obj.get("unified_diff") or "")
        patch_blob = state_io.put_verified_blob(
            Path(data_dir),
            blob_namespace=ac_worker.AC_ARTIFACT_BLOB_NS,
            blob_key=ac_worker._artifact_blob_key(eid, patch_rel),
            raw_bytes=diff_text.encode("utf-8"),
            file_path=patch_abs,
            content_type="text/x-diff; charset=utf-8",
        )
        patch_meta_out = {
            "schema_version": str(raw_patch_obj.get("schema_version") or "bandi-patch-proposal/1.1"),
            "patch_ref": patch_rel,
            "patch_sha256": str(patch_blob["sha256"]),
            "readonly_original_workspace": True,
            "auto_applied": False,
            "passed": bool(raw_patch_obj.get("passed")),
            "changed_files": list(raw_patch_obj.get("changed_files") or []),
            "diff_stats": dict(raw_patch_obj.get("diff_stats") or {}),
            "file_hashes": dict(raw_patch_obj.get("file_hashes") or {}),
            "tier0_report": dict(raw_patch_obj.get("tier0_report") or {}),
            "tier1_report": dict(raw_patch_obj["tier1_report"]) if isinstance(raw_patch_obj.get("tier1_report"), Mapping) else None,
            "attempt_history": list(raw_patch_obj.get("attempt_history") or []),
            "tdrl_attempts": int(raw_patch_obj.get("tdrl_attempts") or len(raw_patch_obj.get("attempt_history") or [])),
            "tdrl_stopped_reason": str(raw_patch_obj.get("tdrl_stopped_reason") or ""),
            "allow_test_file_edits": bool(raw_patch_obj.get("allow_test_file_edits", False)),
            "repo_map_sha256": str(raw_patch_obj.get("repo_map_sha256") or ""),
            "apply_command_hint": str(raw_patch_obj.get("apply_command_hint") or ""),
        }
        if isinstance(raw_patch_obj.get("multifile_focus"), Mapping):
            patch_meta_out["multifile_focus"] = dict(raw_patch_obj["multifile_focus"])

    findings = receipt.get("findings") if isinstance(receipt.get("findings"), Mapping) else {}
    record: dict[str, Any] = {
        "schema_version": ac_worker.SCHEMA_VERSION,
        "run_id": run_id,
        "engagement_id": eid,
        "ac_id": str(parent.get("ac_id") or ""),
        "mode": "local_patch_proposal",
        "effective_data_level": effective_level,
        "fde_role": str(parent.get("fde_role") or "builder"),
        "builder_agent_id": builder_agent_id,
        "builder_model_family": builder_family,
        "executor": executor,
        "dispatched_by": dispatched_by,
        "dispatched_at": ac_worker._now_iso(),
        "instruction": instruction,
        "context_sha256": str(ctx_pack["context_sha256"]),
        "context_seeded": False,
        "status": status,
        "summary": str(receipt.get("summary") or "")[:300],
        "artifact_ref": artifact_rel,
        "artifact_sha256": artifact_sha256,
        "artifact_verification": "local_disk_hashed",
        "findings": {
            "facts_cited": list(findings.get("facts_cited") or [])[:20],
            "assumptions": list(findings.get("assumptions") or [])[:20],
            "open_questions": list(findings.get("open_questions") or [])[:20],
        },
        "tool_trace": list(receipt.get("tool_trace") or [])[:30],
        "review": None,
        "promoted_evidence_id": "",
        "parent_run_id": str(parent.get("run_id") or ""),
        "takeover_kind": takeover_kind,
        "patch_author_actor": patch_author_actor,
        "inherited_diagnosis": dict(diagnosis),
    }
    if extra_lineage:
        for k, v in extra_lineage.items():
            record[k] = v
    if patch_meta_out is not None:
        record["patch_proposal"] = patch_meta_out

    persisted = ac_worker.persist_ac_run_record(Path(data_dir), eid, record)
    return {
        "ac_run": persisted,
        "parent_run_id": str(parent.get("run_id") or ""),
        "takeover_kind": takeover_kind,
        "inherited_diagnosis": dict(diagnosis),
    }


def takeover_ac_run_patch(
    data_dir: Path,
    engagement_id: str,
    parent_run_id: str,
    *,
    workspace: Path | str,
    actor: str,
    patch_edits: Sequence[Mapping[str, Any]] | None = None,
    raw_patch_text: str = "",
    instruction: str = "",
    run_docker_tests: bool = False,
    docker_runner: str = "unittest",
    docker_test_targets: Sequence[str] = (),
    allow_test_file_edits: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """人工 FDE 接管失败/半成品补丁：派生不可变子 run + 强制重走洁净影子树与双层验真 + 绑定 patch_author_actor 防自批。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    clean_actor = ac_worker_context._clean_str(actor, "actor", required=True, max_len=160)
    clean_instr = ac_worker_context._clean_str(instruction, "instruction", max_len=2000) or f"人工 FDE 接管修复（继承 {parent_run_id}）"
    ws_path = Path(workspace).resolve() if workspace else None
    if ws_path is None or not ws_path.is_dir():
        raise ac_worker.AcWorkerError("invalid", "HITL 补丁接管必须提供合法只读 workspace 目录")

    parsed_edits: list[dict[str, Any]] = []
    if patch_edits is not None:
        if isinstance(patch_edits, (str, bytes)) or not isinstance(patch_edits, Sequence):
            raise ac_worker.AcWorkerError("invalid", "patch_edits 必须是编辑对象列表")
        for idx, item in enumerate(patch_edits):
            if not isinstance(item, Mapping):
                raise ac_worker.AcWorkerError("invalid", f"patch_edits[{idx}] 必须是 JSON 对象")
            parsed_edits.append(dict(item))
    elif str(raw_patch_text or "").strip():
        try:
            edits_norm, _sum = patch_sandbox.parse_patch_edits_from_text(str(raw_patch_text))
            parsed_edits = [dict(x) for x in edits_norm]
        except patch_sandbox.PatchSandboxError as exc:
            raise ac_worker.AcWorkerError(exc.code, str(exc)) from None
    else:
        raise ac_worker.AcWorkerError("invalid", "HITL 补丁接管必须提供非空 patch_edits 或 raw_patch_text")

    if not parsed_edits:
        raise ac_worker.AcWorkerError("invalid", "HITL 补丁接管至少需要 1 条非空补丁编辑")

    parent, diagnosis, _diag_prompt = _load_parent_run_and_diagnosis(Path(data_dir), eid, parent_run_id)
    effective_runner, effective_targets = _inherit_parent_docker_config(
        parent, docker_runner=docker_runner, docker_test_targets=docker_test_targets
    )
    ctx_pack = ac_worker.build_ac_context_bundle(Path(data_dir), eid, str(parent.get("ac_id") or ""), workspace=ws_path)
    effective_level = str(parent.get("effective_data_level") or "L2")

    derived_run_id = ac_worker._new_run_id()
    adapter = worker_spi.LocalPatchProposalAdapter()
    spec = worker_spi.WorkerTaskSpec(
        run_id=derived_run_id,
        engagement_id=eid,
        ac_id=str(parent.get("ac_id") or ""),
        data_level=effective_level,
        mode="local_patch_proposal",
        fde_role=str(parent.get("fde_role") or "builder"),
        builder_agent_id=f"human:{clean_actor[:48]}",
        builder_model_family="human-fde-takeover",
        executor="worker:local-human-takeover",
        instruction=clean_instr,
        context_sha256=str(ctx_pack["context_sha256"]),
        context_prompt=str(ctx_pack["prompt"]),
        context_bundle=ctx_pack["bundle"],
        workspace=ws_path,
        max_steps=1,
        env=env,
        data_dir=Path(data_dir),
        patch_edits=tuple(parsed_edits),
        run_docker_tests=bool(run_docker_tests),
        docker_runner=effective_runner,
        docker_test_targets=effective_targets,
        max_repair_rounds=0,
        allow_test_file_edits=bool(allow_test_file_edits),
        repo_map_sha256=str(ctx_pack.get("repo_map_sha256") or ""),
    )
    try:
        hdl = adapter.start(spec)
    except worker_spi.WorkerSpiError as exc:
        raise ac_worker.AcWorkerError(exc.code, str(exc)) from None
    receipt = adapter.collect_receipt(hdl)
    status = "completed" if hdl.status == "completed" else "failed"
    return _persist_derived_patch_run(
        Path(data_dir),
        run_id=derived_run_id,
        eid=eid,
        parent=parent,
        diagnosis=diagnosis,
        takeover_kind=TAKEOVER_KIND_HUMAN,
        patch_author_actor=clean_actor,
        dispatched_by=clean_actor,
        executor="worker:local-human-takeover",
        builder_agent_id=f"human:{clean_actor[:48]}",
        builder_family="human-fde-takeover",
        effective_level=effective_level,
        instruction=clean_instr,
        ctx_pack=ctx_pack,
        receipt=receipt,
        status=status,
    )


def escalate_ac_run_patch(
    data_dir: Path,
    engagement_id: str,
    parent_run_id: str,
    *,
    workspace: Path | str,
    actor: str,
    target_executor: str = "",
    pinned_agent_id: str = "",
    instruction: str = "",
    patch_strategy: str = "planned_multifile",
    run_docker_tests: bool = False,
    docker_runner: str = "unittest",
    docker_test_targets: Sequence[str] = (),
    max_repair_rounds: int = 2,
    max_steps: int = 6,
    allow_test_file_edits: bool = False,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """异构模型升级续跑：继承父 run 脱敏诊断与跨文件 1-hop 策略，严守密级隔离（L2/L3 仅 worker:local-*），派生不可变子 run。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    clean_actor = ac_worker_context._clean_str(actor, "actor", required=True, max_len=160)
    ws_path = Path(workspace).resolve() if workspace else None
    if ws_path is None or not ws_path.is_dir():
        raise ac_worker.AcWorkerError("invalid", "模型升级续跑必须提供合法只读 workspace 目录")

    parent, diagnosis, diag_prompt = _load_parent_run_and_diagnosis(Path(data_dir), eid, parent_run_id)
    effective_runner, effective_targets = _inherit_parent_docker_config(
        parent, docker_runner=docker_runner, docker_test_targets=docker_test_targets
    )
    ac_id = str(parent.get("ac_id") or "")
    fde_role = str(parent.get("fde_role") or "builder")
    try:
        plan = dispatch_bridge.resolve_fde_dispatch(
            Path(data_dir),
            engagement_id=eid,
            fde_role=fde_role,
            task_type="build",
            requested_write=False,
            pinned_agent_id=str(pinned_agent_id or ""),
        )
    except dispatch_bridge.DispatchBridgeError as exc:
        raise ac_worker.AcWorkerError(exc.code, str(exc)) from None

    effective_level = str(plan.get("effective_data_level") or parent.get("effective_data_level") or "L2")
    selected = plan.get("selected_agent") or {}
    builder_agent_id = str(selected.get("agent_id") or parent.get("builder_agent_id") or "")
    builder_family = str(plan.get("model_family") or selected.get("model_family") or parent.get("builder_model_family") or "")

    clean_target_exec = str(target_executor or "").strip()
    planned_executor = str(plan.get("executor") or parent.get("executor") or "")
    executor = clean_target_exec or planned_executor
    if not dispatch_bridge.is_local_executor(executor):
        raise ac_worker.AcWorkerError(
            "local_executor_required",
            f"D-007 密级与沙箱红线：模型升级续跑仅允许严格本地隔离执行器 worker:local-*（如 worker:local-mlx-32b / worker:local-vllm），拒绝 {executor!r}",
        )
    if clean_target_exec and clean_target_exec != planned_executor:
        # 覆写 target_executor 时同步更新归属员工卡与模型家族，防止跨家族复核错把升级模型当成原模型家族
        matched_card: Mapping[str, Any] | None = None
        listing = agent_routing.list_agent_cards(Path(data_dir))
        if listing.get("status") == "valid":
            for card in listing.get("agents") or []:
                if (
                    isinstance(card, Mapping)
                    and card.get("status") == "active"
                    and card.get("deployment") == "local"
                    and str(card.get("executor_ref") or "").strip() == clean_target_exec
                ):
                    matched_card = card
                    break
        if matched_card is not None:
            builder_agent_id = str(matched_card.get("agent_id") or builder_agent_id)
            builder_family = str(matched_card.get("model_family") or builder_family)
        else:
            prof_slug = clean_target_exec.split(":", 1)[1].strip() if ":" in clean_target_exec else clean_target_exec
            builder_agent_id = f"escalated:{prof_slug[:48]}"
            builder_family = f"escalated-{prof_slug[:48]}"

    clean_instr = (
        ac_worker_context._clean_str(instruction, "instruction", max_len=2000)
        or str(parent.get("instruction") or "")
        or f"升级执行器 {executor} 续跑解决 {ac_id}"
    )
    ctx_pack = ac_worker.build_ac_context_bundle(Path(data_dir), eid, ac_id, workspace=ws_path)
    derived_run_id = ac_worker._new_run_id()
    adapter = worker_spi.LocalPatchProposalAdapter()
    spec = worker_spi.WorkerTaskSpec(
        run_id=derived_run_id,
        engagement_id=eid,
        ac_id=ac_id,
        data_level=effective_level,
        mode="local_patch_proposal",
        fde_role=fde_role,
        builder_agent_id=builder_agent_id,
        builder_model_family=builder_family,
        executor=executor,
        instruction=clean_instr,
        context_sha256=str(ctx_pack["context_sha256"]),
        context_prompt=str(ctx_pack["prompt"]),
        context_bundle=ctx_pack["bundle"],
        workspace=ws_path,
        max_steps=max(2, min(int(max_steps), 12)),
        env=env,
        opener=opener,
        data_dir=Path(data_dir),
        run_docker_tests=bool(run_docker_tests),
        docker_runner=effective_runner,
        docker_test_targets=effective_targets,
        max_repair_rounds=max(0, min(int(max_repair_rounds), 2)),
        allow_test_file_edits=bool(allow_test_file_edits),
        repo_map_sha256=str(ctx_pack.get("repo_map_sha256") or ""),
        patch_strategy=str(patch_strategy or "planned_multifile"),
        parent_run_context=diag_prompt,
    )
    try:
        hdl = adapter.start(spec)
    except worker_spi.WorkerSpiError as exc:
        raise ac_worker.AcWorkerError(exc.code, str(exc)) from None
    receipt = adapter.collect_receipt(hdl)
    status = "completed" if hdl.status == "completed" else "failed"
    return _persist_derived_patch_run(
        Path(data_dir),
        run_id=derived_run_id,
        eid=eid,
        parent=parent,
        diagnosis=diagnosis,
        takeover_kind=TAKEOVER_KIND_ESCALATE,
        patch_author_actor="",
        dispatched_by=clean_actor,
        executor=executor,
        builder_agent_id=builder_agent_id,
        builder_family=builder_family,
        effective_level=effective_level,
        instruction=clean_instr,
        ctx_pack=ctx_pack,
        receipt=receipt,
        status=status,
        extra_lineage={"escalated_from_executor": str(parent.get("executor") or "")},
    )


__all__ = [
    "TAKEOVER_KIND_HUMAN",
    "TAKEOVER_KIND_ESCALATE",
    "takeover_ac_run_patch",
    "escalate_ac_run_patch",
]
