"""班底顶层 CLI Layer 2 出口治理、工作区脱敏克隆、分支门禁与非代码试点命令实现（v4.4 Change 3）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable


def _emit(payload: dict[str, Any], *, as_json: bool, plain: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(plain)


def cmd_egress_policy(args: argparse.Namespace, default_data_dir: Callable[[str], Path]) -> int:
    from v2.fde import egress_guard

    data_dir = Path(args.data_dir).resolve() if args.data_dir else default_data_dir("solo")
    eid = str(args.engagement or "").strip()
    try:
        if args.action == "get":
            doc = egress_guard.load_egress_policy(data_dir, eid)
            _emit(
                {"ok": doc.get("status") != "corrupt", "egress_policy": doc},
                as_json=bool(args.json),
                plain=f"[bandi egress-policy] engagement={eid} policy={doc['code_egress_policy']} status={doc['status']}",
            )
            return 2 if doc.get("status") == "corrupt" else 0
        saved = egress_guard.save_egress_policy(
            data_dir,
            eid,
            code_egress_policy=str(args.policy or ""),
            actor=str(args.actor or "fde-cli@local"),
            actor_role=str(args.role or ""),
            note=str(args.note or ""),
        )
        _emit(
            {"ok": True, "egress_policy": saved},
            as_json=bool(args.json),
            plain=f"[bandi egress-policy] updated engagement={eid} policy={saved['code_egress_policy']}",
        )
        return 0
    except egress_guard.EgressGuardError as exc:
        _emit(
            {"ok": False, "code": exc.code, "message": str(exc)},
            as_json=bool(args.json),
            plain=f"[bandi egress-policy] 失败 ({exc.code}): {exc}",
        )
        return 2


def cmd_workspace_clone(args: argparse.Namespace, default_data_dir: Callable[[str], Path]) -> int:
    from v2.fde import workspace_clone

    eid = str(args.engagement or "").strip()
    data_dir = Path(args.data_dir).resolve() if args.data_dir else (default_data_dir("solo") if eid else None)
    try:
        res = workspace_clone.clone_clean_workspace(
            Path(args.source),
            Path(args.dest),
            pii_mode=str(args.pii_mode or "redact"),
            engagement_id=eid,
            data_dir=data_dir,
        )
        mf = res["manifest"]
        _emit(
            res,
            as_json=bool(args.json),
            plain=(
                f"[bandi workspace-clone] copied={mf['copied_files']} stripped={mf['stripped_total']} "
                f"redacted={mf['redacted_files_count']} sha={mf['manifest_sha256'][:12]}"
            ),
        )
        return 0
    except workspace_clone.WorkspaceCloneError as exc:
        _emit(
            {"ok": False, "code": exc.code, "message": str(exc)},
            as_json=bool(args.json),
            plain=f"[bandi workspace-clone] 失败 ({exc.code}): {exc}",
        )
        return 2


def cmd_gate_branch(args: argparse.Namespace, default_data_dir: Callable[[str], Path]) -> int:
    from v2.fde import gate_branch

    eid = str(args.engagement or "").strip()
    data_dir = Path(args.data_dir).resolve() if args.data_dir else (default_data_dir("solo") if eid else None)
    try:
        approved_upgrade = None
        if str(args.approved_test_upgrade or "").strip():
            approved_upgrade = json.loads(Path(args.approved_test_upgrade).read_text(encoding="utf-8"))
        verify_override = None
        if str(args.verify_config or "").strip():
            verify_override = json.loads(Path(args.verify_config).read_text(encoding="utf-8"))
        cw_override = None
        if str(args.cutover_windows or "").strip():
            cw_override = json.loads(Path(args.cutover_windows).read_text(encoding="utf-8"))
        receipts_dir = Path(args.receipts_dir).resolve() if str(args.receipts_dir or "").strip() else None

        report = gate_branch.run_gate_branch(
            Path(args.repo),
            base_ref=str(args.base_ref or ""),
            head_ref=str(args.head_ref or "HEAD"),
            require_sha=bool(args.require_sha),
            allow_dirty_worktree=bool(args.allow_dirty),
            action=str(args.action or "verify"),
            now=str(args.now or "").strip() or None,
            engagement_id=eid,
            data_dir=data_dir,
            cutover_windows_override=cw_override,
            approved_test_upgrade=approved_upgrade,
            verify_config_override=verify_override,
            receipts_dir=receipts_dir,
            run_docker=not bool(args.no_docker),
            docker_runner=str(args.docker_runner or ""),
            docker_test_targets=list(args.test_target or []),
        )
        ok = bool(report.get("passed"))
        _emit(
            {"ok": ok, "gate_report": report},
            as_json=bool(args.json),
            plain=(
                f"[bandi gate-branch] passed={ok} action={report.get('action')} "
                f"blocked={report.get('blocked_code') or 'none'}"
            ),
        )
        return 0 if ok else 2
    except (gate_branch.GateBranchError, ValueError, OSError) as exc:
        code = str(getattr(exc, "code", "gate_failed"))
        exit_code = int(getattr(exc, "exit_code", 2))
        _emit(
            {"ok": False, "code": code, "message": str(exc)},
            as_json=bool(args.json),
            plain=f"[bandi gate-branch] 失败 ({code}): {exc}",
        )
        return exit_code


def cmd_golden_pilot(args: argparse.Namespace, default_data_dir: Callable[[str], Path]) -> int:
    from v2.fde import noncode_eval

    try:
        if args.action == "init-pilot":
            suite = noncode_eval.build_noncode_pilot_template(
                domain=str(args.domain or "agent_report"),
                suite_id=str(args.suite_id or "pilot-noncode-v1"),
                case_count=int(args.count or 24),
            )
            out_path = str(args.out or "").strip()
            if out_path:
                Path(out_path).write_text(json.dumps(suite, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _emit(
                {"ok": True, "out": out_path, "pilot_suite": suite},
                as_json=bool(args.json),
                plain=f"[bandi golden init-pilot] suite_id={suite['suite_id']} cases={len(suite['cases'])} domain={suite['domain']}",
            )
            return 0

        # import-pilot
        eid = str(args.engagement or "").strip()
        if not eid:
            raise noncode_eval.NonCodeEvalError("invalid", "import-pilot 必须提供 --engagement")
        pilot_file = str(args.pilot_file or "").strip()
        if not pilot_file:
            raise noncode_eval.NonCodeEvalError("invalid", "import-pilot 必须提供 --pilot-file")
        data_dir = Path(args.data_dir).resolve() if args.data_dir else default_data_dir("solo")
        suite_doc = json.loads(Path(pilot_file).read_text(encoding="utf-8"))
        res = noncode_eval.import_noncode_pilot_suite(
            data_dir,
            eid,
            suite_doc,
            actor=str(args.actor or "fde-cli@local"),
        )
        _emit(
            res,
            as_json=bool(args.json),
            plain=(
                f"[bandi golden import-pilot] engagement={eid} suite={res['suite_id']} "
                f"total={res['total_cases']} created={res['created_count']} reused={res['reused_count']}"
            ),
        )
        return 0
    except (noncode_eval.NonCodeEvalError, ValueError, OSError) as exc:
        code = str(getattr(exc, "code", "pilot_failed"))
        _emit(
            {"ok": False, "code": code, "message": str(exc)},
            as_json=bool(args.json),
            plain=f"[bandi golden {args.action}] 失败 ({code}): {exc}",
        )
        return 2


__all__ = [
    "cmd_egress_policy",
    "cmd_workspace_clone",
    "cmd_gate_branch",
    "cmd_golden_pilot",
]
