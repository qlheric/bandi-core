"""顶层 `bandi` CLI 主动式 Harness 动作处理器（v4.4 · 由 `v2/bandi_cli.py` 懒导入）。

收编一期 5 类高频脚本操作到原生 CLI：
- `bandi next`：查询权威 10 阶段下一步动作、产物契约与环境真伪缺口；
- `bandi deliver`：原生 AC 投递（支持 `local_patch_proposal` + JSON/SEARCH-REPLACE 补丁文件 + Docker Tier-1）；
- `bandi takeover`：原生 HITL 补丁接管与异构模型升级续跑（零信用继承 + 四眼 SoD）；
- `bandi pack-export`：原生 SoD 门控补丁交接包导出与可选双引擎离线验签；
- `bandi rework`：原生客户驳回重修准备（作废旧证据 + 输出驳回原文整改指令）。

严守 R2 / R6 命名纪律，绝不绕过任何沙箱、数据密级或四眼复核红线。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable


def parse_patch_edits_input(raw_text: str) -> list[dict[str, Any]]:
    """解析严格 JSON（数组或含 edits/patch_edits 的对象）或 SEARCH/REPLACE 锚定块补丁文本。"""
    from v2.fde import patch_sandbox

    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("补丁内容不能为空")
    if text[0] in ("[", "{"):
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            raw_list = parsed.get("edits") if "edits" in parsed else parsed.get("patch_edits")
            if not isinstance(raw_list, list) or not raw_list:
                raise ValueError("补丁 JSON 对象必须包含非空 edits 或 patch_edits 数组")
            parsed = raw_list
        if not isinstance(parsed, list) or not parsed:
            raise ValueError("补丁 JSON 数组必须包含至少 1 条编辑项")
        out: list[dict[str, Any]] = []
        for idx, item in enumerate(parsed):
            if not isinstance(item, dict):
                raise ValueError(f"补丁第 {idx} 项必须是 JSON 对象")
            out.append(dict(item))
        return out
    edits, _summary = patch_sandbox.parse_patch_edits_from_text(text)
    return [dict(item) for item in edits]


def _docker_cli_env(enable_docker: bool) -> dict[str, str] | None:
    """B-007：CLI 显式传入 --docker 时强制注入 BANDI_PATCH_DOCKER_VERIFIER=1，防止静默跳过容器测试仍报 completed。"""
    if not enable_docker:
        return None
    cli_env = dict(os.environ)
    cli_env["BANDI_PATCH_DOCKER_VERIFIER"] = "1"
    return cli_env


def _resolve_data_dir(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> Path:
    raw = str(getattr(args, "data_dir", "") or "").strip()
    return Path(raw).resolve() if raw else default_data_dir_fn("solo")


def _emit_error(args: argparse.Namespace, prefix: str, code: str, message: str) -> int:
    payload = {"ok": False, "code": str(code), "message": str(message)}
    if bool(getattr(args, "json", False)):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"[bandi {prefix}] 失败 ({code}): {message}")
    return 2


def cmd_next(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import harness_driver

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    eid = str(args.engagement or "").strip()
    ws = str(getattr(args, "workspace", "") or "").strip()
    try:
        plan = harness_driver.derive_next_action(data_dir, eid, workspace=ws)
    except harness_driver.HarnessDriverError as exc:
        return _emit_error(args, "next", exc.code, str(exc))
    out = {"ok": True, "next": plan}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"[bandi next] eid={plan['engagement_id']} phase={plan['phase']} priority={plan['priority']}")
        print(f"  下一步: {plan['headline']}")
        print(f"  原因:   {plan['why']}")
        if plan.get("honesty_banner_required"):
            dims = ", ".join((plan.get("fidelity_gaps") or {}).get("missing_dimensions") or [])
            print(f"  [未验证提醒] 缺失环境维度: {dims or 'explicit_unverified_gaps'}")
        for cmd in plan.get("recommended_commands") or []:
            print(f"  命令:   {cmd}")
    return 0


def cmd_deliver(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import ac_worker

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    eid = str(args.engagement or "").strip()
    patch_edits: list[dict[str, Any]] | None = None
    if str(args.patch_file or "").strip():
        patch_path = Path(args.patch_file).resolve()
        if not patch_path.is_file():
            return _emit_error(args, "deliver", "not_found", f"补丁文件不存在：{patch_path}")
        try:
            patch_edits = parse_patch_edits_input(patch_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return _emit_error(args, "deliver", "invalid_patch", f"解析补丁文件失败：{exc}")

    ext_receipt = None
    if str(args.receipt_file or "").strip():
        rec_path = Path(args.receipt_file).resolve()
        try:
            parsed_rec = json.loads(rec_path.read_text(encoding="utf-8"))
            if not isinstance(parsed_rec, dict):
                raise ValueError("回执 JSON 顶层必须是对象")
            ext_receipt = parsed_rec
        except (OSError, ValueError) as exc:
            return _emit_error(args, "deliver", "invalid_receipt", f"解析回执文件失败：{exc}")

    effective_mode = str(args.mode or "").strip()
    if not effective_mode:
        effective_mode = "local_patch_proposal" if patch_edits is not None else "deterministic_workspace_check"

    try:
        res = ac_worker.dispatch_ac_run(
            data_dir,
            eid,
            ac_id=str(args.ac or "").strip(),
            mode=effective_mode,
            fde_role=str(args.role or "builder").strip(),
            instruction=str(args.instruction or ""),
            workspace=str(args.workspace or "").strip() or None,
            pinned_agent_id=str(args.pin_agent or "").strip(),
            external_receipt=ext_receipt,
            actor=str(args.actor or "fde-cli@local").strip(),
            patch_edits=patch_edits,
            run_docker_tests=bool(args.docker),
            docker_runner=str(args.docker_runner or "unittest").strip(),
            docker_test_targets=list(args.test_target or ()),
            max_repair_rounds=int(args.max_repair_rounds),
            allow_test_file_edits=bool(args.allow_test_file_edits),
            env=_docker_cli_env(bool(args.docker)),
        )
    except (ac_worker.AcWorkerError, ValueError, OSError) as exc:
        code = str(getattr(exc, "code", "deliver_failed") or "deliver_failed")
        return _emit_error(args, "deliver", code, str(exc))

    run = res["ac_run"]
    passed = str(run.get("status") or "") == "completed"
    out = {"ok": passed, **res}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi deliver] run_id={run['run_id']} ac={run['ac_id']} status={run['status']} "
            f"mode={run['mode']} sha={str(run.get('artifact_sha256') or '')[:12]}"
        )
    return 0 if passed else 2


def cmd_takeover(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import ac_worker, patch_takeover

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    eid = str(args.engagement or "").strip()
    rid = str(args.run_id or "").strip()
    ws = str(args.workspace or "").strip()
    actor = str(args.actor or "fde-cli@local").strip()

    try:
        if bool(args.escalate):
            res = patch_takeover.escalate_ac_run_patch(
                data_dir,
                eid,
                rid,
                workspace=ws,
                actor=actor,
                target_executor=str(args.target_executor or "").strip(),
                pinned_agent_id=str(args.pin_agent or "").strip(),
                instruction=str(args.instruction or ""),
                run_docker_tests=bool(args.docker),
                docker_runner=str(args.docker_runner or "unittest").strip(),
                docker_test_targets=list(args.test_target or ()),
                allow_test_file_edits=bool(args.allow_test_file_edits),
                env=_docker_cli_env(bool(args.docker)),
            )
        else:
            patch_edits = None
            raw_patch_text = ""
            if str(args.patch_file or "").strip():
                p_file = Path(args.patch_file).resolve()
                if not p_file.is_file():
                    return _emit_error(args, "takeover", "not_found", f"补丁文件不存在：{p_file}")
                raw_text = p_file.read_text(encoding="utf-8")
                if raw_text.lstrip()[:1] in ("[", "{"):
                    patch_edits = parse_patch_edits_input(raw_text)
                else:
                    raw_patch_text = raw_text
            res = patch_takeover.takeover_ac_run_patch(
                data_dir,
                eid,
                rid,
                workspace=ws,
                actor=actor,
                patch_edits=patch_edits,
                raw_patch_text=raw_patch_text,
                instruction=str(args.instruction or ""),
                run_docker_tests=bool(args.docker),
                docker_runner=str(args.docker_runner or "unittest").strip(),
                docker_test_targets=list(args.test_target or ()),
                allow_test_file_edits=bool(args.allow_test_file_edits),
                env=_docker_cli_env(bool(args.docker)),
            )
    except (ac_worker.AcWorkerError, ValueError, OSError) as exc:
        code = str(getattr(exc, "code", "takeover_failed") or "takeover_failed")
        return _emit_error(args, "takeover", code, str(exc))

    run = res["ac_run"]
    passed = str(run.get("status") or "") == "completed"
    out = {"ok": passed, **res}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi takeover] run_id={run['run_id']} parent={rid} status={run['status']} "
            f"author={run.get('patch_author_actor') or actor}"
        )
    return 0 if passed else 2


def cmd_pack_export(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import ac_worker, patch_handoff_pack, patch_sandbox

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    eid = str(args.engagement or "").strip()
    rid = str(args.run_id or "").strip()
    tmp_zip: Path | None = None
    try:
        res = patch_handoff_pack.build_patch_handoff_pack(data_dir, eid, rid)
        out_path = Path(args.out).resolve() if str(args.out or "").strip() else (Path.cwd() / str(res["filename"])).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # 先写入同目录临时文件并完成离线验签，通过后再原子替换目标路径，绝不残留未验签 ZIP
        fd, tmp_name = tempfile.mkstemp(prefix=".bandi-pack-", suffix=".tmp", dir=str(out_path.parent))
        os.close(fd)
        tmp_zip = Path(tmp_name)
        tmp_zip.write_bytes(res["zip_bytes"])
        verify_res: dict[str, Any] | None = None
        if bool(args.verify):
            verify_res = patch_handoff_pack.verify_patch_handoff_pack(tmp_zip, prefer_rust=True)
            if not verify_res.get("ok"):
                tmp_zip.unlink(missing_ok=True)
                tmp_zip = None
                return _emit_error(
                    args,
                    "pack-export",
                    "verification_failed",
                    f"导出后离线验签未通过：{verify_res.get('error') or verify_res.get('errors')}",
                )
        os.replace(tmp_zip, out_path)
        tmp_zip = None
    except (patch_sandbox.PatchSandboxError, ac_worker.AcWorkerError, ValueError, OSError) as exc:
        if tmp_zip is not None:
            tmp_zip.unlink(missing_ok=True)
        code = str(getattr(exc, "code", "pack_export_failed") or "pack_export_failed")
        return _emit_error(args, "pack-export", code, str(exc))

    payload: dict[str, Any] = {
        "ok": True,
        "schema_version": res["schema_version"],
        "engagement_id": eid,
        "run_id": rid,
        "output_path": str(out_path),
        "filename": res["filename"],
        "zip_sha256": res["zip_sha256"],
        "zip_bytes_len": res["zip_bytes_len"],
        "patch_sha256": res["patch_sha256"],
        "changed_files": res["changed_files"],
    }
    if verify_res is not None:
        payload["verification"] = verify_res
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi pack-export] out={out_path} zip_sha={res['zip_sha256'][:12]} "
            f"files={len(res['changed_files'])} verified={bool(verify_res and verify_res.get('ok'))}"
        )
    return 0


def cmd_rework(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import harness_driver, writer

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    eid = str(args.engagement or "").strip()
    ac_id = str(args.ac or "").strip()
    try:
        res = harness_driver.prepare_ac_rework(
            data_dir,
            eid,
            ac_id,
            actor=str(args.actor or "fde-cli@local").strip(),
            reason=str(args.reason or ""),
        )
    except (writer.FdeWriteError, ValueError, OSError) as exc:
        code = str(getattr(exc, "code", "rework_failed") or "rework_failed")
        return _emit_error(args, "rework", code, str(exc))

    out = {"ok": True, "rework": res}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi rework] eid={eid} ac={ac_id} invalidated={len(res['invalidated_evidence_ids'])}"
        )
        print(res["suggested_instruction"])
    return 0


def cmd_harness(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    """Layer 2 轨道 1 受控执行核 CLI（sense / run / status / decide · 纯轮子零 scripts/ 依赖）。"""
    from v2.harness import (
        DEFAULT_LIMITS,
        HARNESS_TOOL_PRIMITIVES,
        HarnessError,
        bandi_sense,
        list_session_headers,
        load_session_header,
        load_session_transcript,
        resume_after_permission,
        start_harness_session,
    )

    action = str(getattr(args, "action", "") or "").strip().lower()
    if action == "sense":
        ws_raw = str(getattr(args, "workspace", "") or "").strip() or "."
        sense = bandi_sense(Path(ws_raw).resolve())
        out = {
            "ok": True,
            "workspace": str(Path(ws_raw).resolve()),
            "sense": sense,
            "default_limits": DEFAULT_LIMITS.as_dict(),
            "tool_primitives": list(HARNESS_TOOL_PRIMITIVES),
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"[bandi harness sense] {sense['scope_chip']} (track={sense['suggested_track']}, confirm={sense['needs_scope_confirmation']})")
        return 0

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    eid = str(getattr(args, "engagement", "") or "").strip()
    if not eid:
        return _emit_error(args, "harness", "invalid", f"bandi harness {action} 必须提供 --engagement")

    if action == "engines":
        from v2.harness_track2 import probe_track2_engines

        try:
            engines = probe_track2_engines(data_dir, eid)
        except (HarnessError, ValueError) as exc:
            return _emit_error(args, "harness", str(getattr(exc, "code", "invalid")), str(exc))
        out = {"ok": True, "engagement_id": eid, "engines": engines}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            for e in engines:
                st = "可用" if e["available"] else f"不可用（{e['blocked_reason']}）"
                print(f"  - {e['engine_id']:8s} [{e['model_family']}] {e['display_name']} -> {st}")
        return 0

    if action == "status":
        sid = str(getattr(args, "session", "") or "").strip()
        try:
            if sid:
                hdr = load_session_header(data_dir, eid, sid)
                if hdr is None:
                    return _emit_error(args, "harness", "not_found", f"Harness 会话不存在：{sid}")
                evs = load_session_transcript(data_dir, eid, sid)
                out = {"ok": True, "session": hdr, "event_count": len(evs)}
            else:
                items = list_session_headers(data_dir, eid)
                out = {"ok": True, "engagement_id": eid, "sessions": items, "count": len(items)}
        except (HarnessError, ValueError) as exc:
            return _emit_error(args, "harness", str(getattr(exc, "code", "invalid")), str(exc))
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            if sid:
                s = out["session"]
                print(f"[bandi harness status] sid={s['session_id']} phase={s['phase']} steps={s['step_count']} tokens={s['total_tokens']}")
            else:
                print(f"[bandi harness status] eid={eid} sessions={out['count']}")
        return 0

    if action == "run":
        ac_id = str(getattr(args, "ac", "") or "").strip()
        goal = str(getattr(args, "goal", "") or "").strip()
        engine = str(getattr(args, "engine", "builtin") or "builtin").strip().lower()
        base_url = str(getattr(args, "base_url", "") or "").strip()
        model = str(getattr(args, "model", "") or "").strip()
        ws_raw = str(getattr(args, "workspace", "") or "").strip()
        ws = Path(ws_raw).resolve() if ws_raw else None
        run_docker = bool(getattr(args, "docker", False))
        docker_runner = str(getattr(args, "docker_runner", "unittest") or "unittest").strip()
        run_env = _docker_cli_env(run_docker)

        if engine != "builtin":
            from v2.harness_track2 import run_track2_session

            if not ac_id or not goal:
                return _emit_error(args, "harness", "invalid", "轨道 2 运行需提供 --ac 与 --goal")
            transport = str(getattr(args, "transport", "stream_cli") or "stream_cli").strip().lower()
            try:
                res = run_track2_session(
                    data_dir,
                    eid,
                    engine_id=engine,
                    ac_id=ac_id,
                    goal=goal,
                    actor=str(getattr(args, "actor", "fde-cli@local") or "fde-cli@local"),
                    artifact_track=str(getattr(args, "track", "code_patch") or "code_patch"),
                    model=model,
                    workspace=ws,
                    timeout_s=float(getattr(args, "max_wall", 240.0) or 240.0),
                    allow_key_env=str(getattr(args, "api_key_env", "") or ""),
                    run_docker_tests=run_docker,
                    docker_runner=docker_runner,
                    noncode_suite_rel=str(getattr(args, "noncode_suite", "") or ""),
                    transport=transport,
                    keep_alive=False,
                    env=run_env,
                )
            except (HarnessError, ValueError) as exc:
                return _emit_error(args, "harness", str(getattr(exc, "code", "harness_failed")), str(exc))
            out = {"ok": True, **res}
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                s = res["session"]
                reason = (s.get("turn_end_reason") or {}).get("kind", "")
                print(f"[bandi harness run:{engine}] sid={s['session_id']} phase={s['phase']} reason={reason}")
            return 0 if res["session"]["phase"] == "awaiting_review" else 2

        if not ac_id or not goal or not base_url or not model:
            return _emit_error(args, "harness", "invalid", "bandi harness run（内置轨道 1）需提供 --ac、--goal、--base-url 与 --model")
        limits = {
            "max_steps": int(getattr(args, "max_steps", 24) or 24),
            "max_session_tokens": int(getattr(args, "max_tokens", 120000) or 120000),
            "max_wall_seconds": float(getattr(args, "max_wall", 600.0) or 600.0),
        }
        try:
            res = start_harness_session(
                data_dir,
                eid,
                ac_id=ac_id,
                goal=goal,
                actor=str(getattr(args, "actor", "fde-cli@local") or "fde-cli@local"),
                artifact_track=str(getattr(args, "track", "code_patch") or "code_patch"),
                provider_kind=str(getattr(args, "provider", "openai_compat") or "openai_compat"),
                base_url=base_url,
                model=model,
                api_key_env=str(getattr(args, "api_key_env", "") or ""),
                workspace=ws,
                limits=limits,
                run_docker_tests=run_docker,
                docker_runner=docker_runner,
                noncode_suite_rel=str(getattr(args, "noncode_suite", "") or ""),
                env=run_env,
            )
        except (HarnessError, ValueError) as exc:
            return _emit_error(args, "harness", str(getattr(exc, "code", "harness_failed")), str(exc))
        out = {"ok": True, **res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            s = res["session"]
            reason = (s.get("turn_end_reason") or {}).get("kind", "")
            print(f"[bandi harness run] sid={s['session_id']} phase={s['phase']} reason={reason} steps={s['step_count']} tokens={s['total_tokens']}")
        return 0 if res["session"]["phase"] in ("awaiting_review", "awaiting_permission") else 2

    if action == "decide":
        sid = str(getattr(args, "session", "") or "").strip()
        dec = str(getattr(args, "decision", "") or "").strip().lower()
        if not sid or dec not in ("approved", "denied"):
            return _emit_error(args, "harness", "invalid", "bandi harness decide 需提供 --session 与 --decision approved|denied")
        hdr = load_session_header(data_dir, eid, sid)
        if hdr is None:
            return _emit_error(args, "harness", "not_found", f"Harness 会话不存在：{sid}")
        pid = str(getattr(args, "permission_id", "") or ((hdr.get("pending_permission") or {}).get("permission_id") or "")).strip()
        if not pid:
            return _emit_error(args, "harness", "invalid_state", "当前会话无待审批 PEP 请求")
        try:
            from v2.harness_track2 import has_pending_acp_permission, resolve_acp_permission

            if has_pending_acp_permission(pid):
                res = resolve_acp_permission(
                    data_dir, eid, sid, permission_id=pid, decision=dec,
                    actor=str(getattr(args, "actor", "fde-cli@local") or "fde-cli@local"),
                    note=str(getattr(args, "note", "") or ""),
                )
            else:
                res = resume_after_permission(
                    data_dir,
                    eid,
                    sid,
                    permission_id=pid,
                    decision=dec,
                    actor=str(getattr(args, "actor", "fde-cli@local") or "fde-cli@local"),
                    note=str(getattr(args, "note", "") or ""),
                    base_url=str(getattr(args, "base_url", "") or ""),
                    api_key_env=str(getattr(args, "api_key_env", "") or ""),
                )
        except (HarnessError, ValueError) as exc:
            return _emit_error(args, "harness", str(getattr(exc, "code", "harness_failed")), str(exc))
        out = {"ok": True, **res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            s = res["session"]
            print(f"[bandi harness decide] sid={s['session_id']} decision={dec} phase={s['phase']}")
        return 0

    if action == "followup":
        from v2.harness_track2 import run_acp_followup

        sid = str(getattr(args, "session", "") or "").strip()
        goal = str(getattr(args, "goal", "") or "").strip()
        if not sid or not goal:
            return _emit_error(args, "harness", "invalid", "bandi harness followup 需提供 --session 与 --goal")
        run_docker = bool(getattr(args, "docker", False))
        try:
            res = run_acp_followup(
                data_dir,
                eid,
                sid,
                goal=goal,
                actor=str(getattr(args, "actor", "fde-cli@local") or "fde-cli@local"),
                timeout_s=float(getattr(args, "max_wall", 240.0) or 240.0),
                run_docker_tests=run_docker,
                docker_runner=str(getattr(args, "docker_runner", "unittest") or "unittest").strip(),
                noncode_suite_rel=str(getattr(args, "noncode_suite", "") or ""),
                env=_docker_cli_env(run_docker),
            )
        except (HarnessError, ValueError) as exc:
            return _emit_error(args, "harness", str(getattr(exc, "code", "followup_failed")), str(exc))
        out = {"ok": True, **res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            s = res["session"]
            print(f"[bandi harness followup] sid={s['session_id']} phase={s['phase']}")
        return 0 if res["session"]["phase"] == "awaiting_review" else 2

    if action == "review":
        from v2.harness_track2 import run_track2_blind_review

        sid = str(getattr(args, "session", "") or "").strip()
        rev_eng = str(getattr(args, "reviewer_engine", "") or "").strip()
        if not sid or not rev_eng:
            return _emit_error(args, "harness", "invalid", "bandi harness review 需提供 --session 与 --reviewer-engine")
        try:
            res = run_track2_blind_review(
                data_dir,
                eid,
                sid,
                reviewer_engine=rev_eng,
                actor=str(getattr(args, "actor", "reviewer-cli@local") or "reviewer-cli@local"),
                model=str(getattr(args, "model", "") or ""),
                timeout_s=float(getattr(args, "max_wall", 180.0) or 180.0),
                allow_key_env=str(getattr(args, "api_key_env", "") or ""),
            )
        except (HarnessError, ValueError) as exc:
            return _emit_error(args, "harness", str(getattr(exc, "code", "review_failed")), str(exc))
        out = {"ok": True, **res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            br = res["blind_review"]
            print(f"[bandi harness review] sid={sid} reviewer={br['reviewer_engine']}({br['reviewer_family']}) verdict={br['verdict']} tier={br['review_verification_tier']}")
        return 0

    if action == "promote":
        from v2.fde import harness_bridge

        sid = str(getattr(args, "session", "") or "").strip()
        if not sid:
            return _emit_error(args, "harness", "invalid", "bandi harness promote 需提供 --session")
        try:
            res = harness_bridge.promote_harness_session_to_evidence(
                data_dir,
                eid,
                sid,
                reviewer_actor=str(getattr(args, "actor", "") or "").strip(),
                comment=str(getattr(args, "comment", "") or getattr(args, "note", "") or ""),
                evidence_id=str(getattr(args, "evidence_id", "") or ""),
                visibility=str(getattr(args, "visibility", "internal") or "internal"),
            )
        except (HarnessError, ValueError) as exc:
            return _emit_error(args, "harness", str(getattr(exc, "code", "promote_failed")), str(exc))
        out = {"ok": True, **res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            ev = res["evidence"]
            print(f"[bandi harness promote] sid={sid} evidence={ev['evidence_id']} signoff={res['signoff_event_id']} verified_by_runner={res['promotion']['verified_by_runner']}")
        return 0

    if action == "export-pack":
        from v2.fde import harness_bridge, patch_handoff_pack

        sid = str(getattr(args, "session", "") or "").strip()
        if not sid:
            return _emit_error(args, "harness", "invalid", "bandi harness export-pack 需提供 --session")
        tmp_zip: Path | None = None
        try:
            res = harness_bridge.export_harness_session_patch_pack(data_dir, eid, sid)
            out_path = Path(args.out).resolve() if str(getattr(args, "out", "") or "").strip() else (Path.cwd() / str(res["filename"])).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".bandi-hpack-", suffix=".tmp", dir=str(out_path.parent))
            os.close(fd)
            tmp_zip = Path(tmp_name)
            tmp_zip.write_bytes(res["zip_bytes"])
            verify_res: dict[str, Any] | None = None
            if bool(getattr(args, "verify", False)):
                verify_res = patch_handoff_pack.verify_patch_handoff_pack(tmp_zip, prefer_rust=True)
                if not verify_res.get("ok"):
                    tmp_zip.unlink(missing_ok=True)
                    tmp_zip = None
                    return _emit_error(args, "harness", "verification_failed", f"导出后离线验签未通过：{verify_res.get('error')}")
            os.replace(str(tmp_zip), str(out_path))
            tmp_zip = None
        except (HarnessError, ValueError, OSError) as exc:
            if tmp_zip is not None:
                tmp_zip.unlink(missing_ok=True)
            return _emit_error(args, "harness", str(getattr(exc, "code", "export_failed")), str(exc))
        out = {
            "ok": True,
            "engagement_id": eid,
            "session_id": sid,
            "out_path": str(out_path),
            "filename": res["filename"],
            "zip_sha256": res["zip_sha256"],
            "patch_sha256": res["patch_sha256"],
            "changed_files": res["changed_files"],
            "verification": verify_res,
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"[bandi harness export-pack] out={out_path} sha={res['zip_sha256'][:12]} files={len(res['changed_files'])}")
        return 0

    return _emit_error(args, "harness", "invalid", f"未知动作：{action}")


def cmd_init_noncode_suite(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import harness_bridge
    from v2.harness import HarnessError

    del default_data_dir_fn
    try:
        res = harness_bridge.scaffold_noncode_pilot_suite(
            Path(str(args.workspace)).resolve(),
            domain=str(getattr(args, "domain", "agent_report") or "agent_report"),
            suite_id=str(getattr(args, "suite_id", "") or ""),
            case_count=int(getattr(args, "count", 24) or 24),
            rel_out=str(getattr(args, "out", ".bandi/noncode-suite.json") or ".bandi/noncode-suite.json"),
            overwrite=bool(getattr(args, "overwrite", False)),
        )
    except (HarnessError, ValueError, OSError) as exc:
        return _emit_error(args, "init-noncode-suite", str(getattr(exc, "code", "init_failed")), str(exc))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[bandi init-noncode-suite] wrote {res['suite_rel_path']} domain={res['domain']} cases={res['total_cases']} sha={res['sha256'][:12]}")
    return 0


__all__ = [
    "parse_patch_edits_input",
    "cmd_next",
    "cmd_deliver",
    "cmd_takeover",
    "cmd_pack_export",
    "cmd_rework",
    "cmd_harness",
    "cmd_init_noncode_suite",
]
