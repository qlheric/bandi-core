"""Bandi CLI v4.4 Change 4 扩展命令处理器（语义视图/运行反馈/三区人审/用户级自启/摸底雷达/切服前门禁）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable


def _emit(payload: dict[str, Any], *, as_json: bool, plain_line: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(plain_line)


def _resolve_data_dir(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> Path:
    raw = str(getattr(args, "data_dir", "") or "").strip()
    return Path(raw).resolve() if raw else default_data_dir_fn("solo")


def cmd_feedback(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import semantics_feedback as sf

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    action = str(args.action or "").strip().lower()
    try:
        if action == "semantic-view":
            rep = sf.build_semantic_view(data_dir, args.engagement)
            _emit(
                {"ok": True, "semantic_view": rep},
                as_json=bool(args.json),
                plain_line=f"[bandi feedback] terms={rep['terms_count']} conflicts={len(rep['term_conflicts'])} interfaces={rep['interfaces_count']}",
            )
            return 0
        if action == "record":
            rep = sf.record_runtime_feedback(
                data_dir,
                args.engagement,
                feedback_layer=args.layer,
                outcome_status=args.outcome,
                summary=args.summary,
                source_ref=str(args.source_ref or ""),
                interface_id=str(args.interface_id or ""),
                ac_id=str(args.ac or ""),
                request_auto_retry=bool(args.request_auto_retry),
                actor=str(args.actor or "fde-cli@local"),
            )
            fb = rep["feedback"]
            _emit(
                rep,
                as_json=bool(args.json),
                plain_line=f"[bandi feedback] recorded={fb['feedback_id']} layer={fb['feedback_layer']} outcome={fb['outcome_status']} auto_retry={fb['auto_retry_allowed']}",
            )
            return 0
        if action == "list":
            rep = sf.list_runtime_feedback(data_dir, args.engagement, layer=str(args.layer or ""))
            _emit(
                {"ok": True, **rep},
                as_json=bool(args.json),
                plain_line=f"[bandi feedback] total={rep['total']} outcome_unknown={rep['outcome_unknown_count']}",
            )
            return 0
    except sf.SemanticsFeedbackError as exc:
        _emit({"ok": False, "code": exc.code, "message": str(exc)}, as_json=bool(args.json), plain_line=f"[bandi feedback] 失败({exc.code}): {exc}")
        return 2
    return 2


def cmd_review_zone(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import semantics_feedback as sf

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    action = str(args.action or "").strip().lower()
    try:
        if action == "show":
            rep = sf.load_human_review_zones(data_dir, args.engagement)
            _emit(
                {"ok": True, "zones": rep},
                as_json=bool(args.json),
                plain_line=f"[bandi review-zone] raw={len(rep['raw_zone'])} annotated={len(rep['annotation_zone'])} reviewed={len(rep['review_zone'])}",
            )
            return 0
        if action == "ingest":
            rep = sf.ingest_raw_feedback_sample(
                data_dir,
                args.engagement,
                feedback_layer=args.layer,
                raw_summary=args.summary,
                feedback_id=str(args.feedback_id or ""),
                source_ref=str(args.source_ref or ""),
                ac_id=str(args.ac or ""),
                captured_by=str(args.actor or "fde-cli@local"),
            )
            _emit(rep, as_json=bool(args.json), plain_line=f"[bandi review-zone] raw sample={rep['sample']['sample_id']}")
            return 0
        if action == "annotate":
            assertions_raw = json.loads(Path(args.assertions_file).read_text(encoding="utf-8"))
            rep = sf.annotate_feedback_sample(
                data_dir,
                args.engagement,
                args.sample_id,
                annotator=str(args.actor or "fde-cli@local"),
                root_cause=args.root_cause,
                expected_behavior=args.expected_behavior,
                target_path=args.target_path,
                assertions=assertions_raw,
                category=str(args.category or "golden_core"),
                ac_ids=[args.ac] if args.ac else (),
            )
            _emit(rep, as_json=bool(args.json), plain_line=f"[bandi review-zone] annotation={rep['annotation']['annotation_id']}")
            return 0
        if action == "review":
            rep = sf.review_feedback_sample(
                data_dir,
                args.engagement,
                args.annotation_id,
                reviewer=str(args.actor or ""),
                decision=args.decision,
                comment=str(args.comment or ""),
            )
            _emit(rep, as_json=bool(args.json), plain_line=f"[bandi review-zone] review={rep['review']['review_id']} decision={rep['review']['decision']}")
            return 0
        if action == "promote":
            rep = sf.promote_reviewed_sample_to_golden(
                data_dir,
                args.engagement,
                args.review_id,
                actor=str(args.actor or "fde-cli@local"),
            )
            _emit(rep, as_json=bool(args.json), plain_line=f"[bandi review-zone] promoted golden_case={rep['golden_case_id']}")
            return 0
    except (sf.SemanticsFeedbackError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "invalid")
        _emit({"ok": False, "code": code, "message": str(exc)}, as_json=bool(args.json), plain_line=f"[bandi review-zone] 失败({code}): {exc}")
        return 2
    return 2


def cmd_autostart(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2 import bandi_cli
    from v2.fde import user_autostart as ua

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    startup_dir = Path(args.startup_dir).resolve() if str(getattr(args, "startup_dir", "") or "").strip() else None
    repo_root = bandi_cli._detect_repo_root()
    action = str(args.action or "").strip().lower()
    try:
        if action in ("install", "dry-run"):
            rep = ua.install_autostart(
                role=str(args.role or "console"),
                data_dir=data_dir,
                host=str(args.host or "127.0.0.1"),
                port=args.port,
                startup_dir=startup_dir,
                repo_root=repo_root,
                platform_override=str(args.platform or ""),
                dry_run=(action == "dry-run"),
            )
        elif action == "uninstall":
            rep = ua.uninstall_autostart(
                role=str(args.role or "console"),
                data_dir=data_dir,
                startup_dir=startup_dir,
                platform_override=str(args.platform or ""),
            )
        elif action == "status":
            rep = ua.autostart_status(
                role=str(args.role or "console"),
                data_dir=data_dir,
                startup_dir=startup_dir,
                platform_override=str(args.platform or ""),
            )
        elif action == "cleanup-legacy":
            rep = ua.cleanup_legacy_windows_autostart(startup_dir=startup_dir)
        else:
            return 2
        _emit(
            rep,
            as_json=bool(args.json),
            plain_line=f"[bandi autostart] role={rep['role']} platform={rep['platform']} action={rep.get('action', 'status')} launcher={rep['launcher_path']}",
        )
        return 0
    except ua.AutostartError as exc:
        _emit({"ok": False, "code": exc.code, "message": str(exc)}, as_json=bool(args.json), plain_line=f"[bandi autostart] 失败({exc.code}): {exc}")
        return 2


def cmd_radar(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import intake_radar as ir

    _ = default_data_dir_fn
    action = str(args.action or "").strip().lower()
    out_dir = Path(args.out).resolve() if str(getattr(args, "out", "") or "").strip() else None
    try:
        if action == "data":
            raw_src = str(args.source or "").strip()
            if not raw_src:
                raise ir.IntakeRadarError("invalid", "radar data 必须显式指定 --source 数据源路径")
            zh_bin = Path(args.zhclean_exe).resolve() if str(getattr(args, "zhclean_exe", "") or "").strip() else None
            rep = ir.run_radar_data(Path(raw_src), out_dir, preset=str(args.preset or "general"), zhclean_exe=zh_bin)
            _emit(
                {"ok": True, "radar": rep},
                as_json=bool(args.json),
                plain_line=f"[bandi radar data] readiness={rep['overall_readiness']} sources={rep['sources_count']} engines={rep['engines_used']}",
            )
            return 0
        if action == "docs":
            raw_src = str(args.source or "").strip()
            if not raw_src:
                raise ir.IntakeRadarError("invalid", "radar docs 必须显式指定 --source 文档目录路径")
            rep = ir.run_radar_docs(Path(raw_src), out_dir)
            _emit(
                {"ok": True, "radar": rep},
                as_json=bool(args.json),
                plain_line=f"[bandi radar docs] readiness={rep['overall_readiness']} total={rep['total_docs']}",
            )
            return 0
        if action == "pack":
            if out_dir is None:
                raise ir.IntakeRadarError("invalid", "radar pack 必须指定 --out 输出目录")
            rep = ir.run_discover_pack(
                interview_path=Path(args.interview),
                out_dir=out_dir,
                customer=str(args.customer or "客户"),
                project_title=str(args.title or "交付项目"),
                engagement_id=str(args.engagement or "eng-draft"),
                industry=str(args.industry or "general"),
                data_level=str(args.data_level or "L2"),
                data_radar_path=Path(args.data_radar) if str(args.data_radar or "").strip() else None,
                docs_radar_path=Path(args.docs_radar) if str(args.docs_radar or "").strip() else None,
            )
            _emit(
                {"ok": True, "pack": rep},
                as_json=bool(args.json),
                plain_line=f"[bandi radar pack] industry={rep['industry']} files={len(rep['files'])}",
            )
            return 0
    except (ir.IntakeRadarError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "invalid")
        _emit({"ok": False, "code": code, "message": str(exc)}, as_json=bool(args.json), plain_line=f"[bandi radar] 失败({code}): {exc}")
        return 2
    return 2


def cmd_pre_cutover(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import pre_cutover as pc

    data_dir = _resolve_data_dir(args, default_data_dir_fn)
    action = str(args.action or "").strip().lower()
    try:
        if action == "show":
            rep = pc.load_pre_cutover_checklist(data_dir, args.engagement)
            _emit(
                {"ok": True, "pre_cutover": rep},
                as_json=bool(args.json),
                plain_line=f"[bandi pre-cutover] ready={rep['ready_for_cutover']} completed={rep['completed_count']}/{rep['required_count']}",
            )
            return 0 if rep.get("ready_for_cutover") else 2
        if action == "set":
            raw_items = json.loads(Path(args.items_file).read_text(encoding="utf-8"))
            rep = pc.save_pre_cutover_checklist(
                data_dir,
                args.engagement,
                raw_items,
                actor=str(args.actor or "fde-cli@local"),
                actor_role=str(args.role or ""),
            )
            _emit(
                {"ok": True, "pre_cutover": rep},
                as_json=bool(args.json),
                plain_line=f"[bandi pre-cutover] saved ready={rep['ready_for_cutover']} completed={rep['completed_count']}/{rep['required_count']}",
            )
            return 0
    except (pc.PreCutoverError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "invalid")
        _emit({"ok": False, "code": code, "message": str(exc)}, as_json=bool(args.json), plain_line=f"[bandi pre-cutover] 失败({code}): {exc}")
        return 2
    return 2


def cmd_init_verifier(args: argparse.Namespace, default_data_dir_fn: Callable[[str], Path]) -> int:
    from v2.fde import verifier_scaffold as vs

    _ = default_data_dir_fn
    tmp_env_map: dict[str, str] = {}
    for raw_pair in list(getattr(args, "tmp_env", None) or []):
        pair = str(raw_pair or "").strip()
        if "=" not in pair:
            _emit(
                {"ok": False, "code": "invalid", "message": f"--tmp-env 须为 KEY=/tmp/... 格式：{pair!r}"},
                as_json=bool(args.json),
                plain_line=f"[bandi init-verifier] 失败(invalid): --tmp-env 须为 KEY=/tmp/... 格式：{pair!r}",
            )
            return 2
        k, v = pair.split("=", 1)
        tmp_env_map[k.strip()] = v.strip()
    try:
        rep = vs.scaffold_verifier_config(
            Path(args.repo),
            image_tag=str(args.image or ""),
            runner=str(args.runner or ""),
            test_targets=list(getattr(args, "target", None) or []),
            container_tmp_env=tmp_env_map or None,
            write=bool(args.write),
            overwrite=bool(args.overwrite),
        )
        _emit(
            {"ok": True, "scaffold": rep},
            as_json=bool(args.json),
            plain_line=(
                f"[bandi init-verifier] repo={rep['repo_name']} runner={rep['runner']} "
                f"image={rep['docker_image']} written={rep['written']} files={rep['written_files']}"
            ),
        )
        return 0
    except (vs.VerifierScaffoldError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "invalid")
        _emit(
            {"ok": False, "code": code, "message": str(exc)},
            as_json=bool(args.json),
            plain_line=f"[bandi init-verifier] 失败({code}): {exc}",
        )
        return 2


__all__ = [
    "cmd_feedback",
    "cmd_review_zone",
    "cmd_autostart",
    "cmd_radar",
    "cmd_pre_cutover",
    "cmd_init_verifier",
]
