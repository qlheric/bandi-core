#!/usr/bin/env python
"""Bandi FDE 统一零运维启动与现场运维入口（v3.4.0 · 小微 3 分钟开箱 / 企业 HA 一体化）。

用法示例：
  python scripts/bandi.py up --profile solo              # 小微团队零配置本地一键启动（SQLite/File-First）
  python scripts/bandi.py up --profile enterprise        # 大企业模式（自动执行私有化/HA 预检再启服务）
  python scripts/bandi.py doctor --airgap --json         # 零写入边缘宿主机体检（优先 Rust bandi-edge）
  python scripts/bandi.py backup --drill --json          # 自适应 File/PG-HA 流式逻辑备份 + 沙箱恢复演练
  python scripts/bandi.py verify <archive.zip> --json    # 离线验真合规包或逻辑备份包（优先 Rust 引擎）
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Sequence
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _default_data_dir(profile: str) -> Path:
    env_dir = str(os.environ.get("BANDI_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    if profile == "solo":
        return (REPO_ROOT / "var" / "bandi-solo").resolve()
    return (REPO_ROOT / "var" / "fde-prod").resolve()


def _cmd_up(args: argparse.Namespace) -> int:
    profile = str(args.profile or "solo").strip().lower()
    data_dir = Path(args.data_dir).resolve() if args.data_dir else _default_data_dir(profile)
    data_dir.mkdir(parents=True, exist_ok=True)
    host = str(args.host or "127.0.0.1")
    port = int(args.port or 18086)

    child_env = os.environ.copy()
    child_env["BANDI_DATA_DIR"] = str(data_dir)
    child_env["BANDI_DEPLOYMENT_PROFILE"] = profile

    preflight_summary: dict[str, Any] | None = None
    if profile == "solo":
        child_env.setdefault("BANDI_STORAGE_BACKEND", "file")
        child_env.setdefault("BANDI_STRICT_CLOUD_DATA_LEVEL", "1")
    else:
        from v2.fde import preflight as fde_preflight

        preflight_summary = fde_preflight.run_preflight(
            REPO_ROOT,
            data_dir,
            strict_privatization=True,
        )
        pf_ready = bool(preflight_summary.get("ready", False))
        pf_fail_count = int((preflight_summary.get("summary") or {}).get("fail", 0))
        if not pf_ready and not args.allow_degraded:
            payload = {
                "ok": False,
                "profile": profile,
                "error": "enterprise_preflight_failed",
                "preflight": preflight_summary,
                "hint": "请先按 preflight 清单补齐配置（或传 --allow-degraded 仅用于离线预演）。",
            }
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"[bandi] 企业模式预检未通过（fail={pf_fail_count}），已中止启动。")
            return 2

    launch_cmd = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "fde_server.py"),
        "--host",
        host,
        "--port",
        str(port),
        "--data-dir",
        str(data_dir),
    ]
    if args.no_open:
        launch_cmd.append("--no-open")
    if args.portal_only:
        launch_cmd.append("--portal-only")

    plan = {
        "ok": True,
        "profile": profile,
        "storage_backend": child_env.get("BANDI_STORAGE_BACKEND", "file"),
        "data_dir": str(data_dir),
        "console_url": f"http://{host}:{port}/",
        "portal_url": f"http://{host}:{port}/portal/",
        "preflight_passed": True if preflight_summary is None else bool(preflight_summary.get("ready", False)),
        "command": launch_cmd,
    }
    if args.dry_run:
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            print(f"[bandi:{profile}] 预检就绪，将启动：{plan['console_url']}（门户：{plan['portal_url']}）")
        return 0

    if not args.json:
        if profile == "solo":
            print("============================================================")
            print("  班底 FDE · 小微零运维工作台（3 分钟开箱模式）")
            print(f"  内部工作台: {plan['console_url']}")
            print(f"  客户验收门户: {plan['portal_url']}")
            print(f"  数据目录:   {plan['data_dir']}")
            print("  提示: 已默认开启业务白话引导模式，如需企业严控切至右上角「专家全量」。")
            print("============================================================")
        else:
            print(f"[bandi:enterprise] 预检通过，正在启动高可用服务 {plan['console_url']} ...")
    return subprocess.call(launch_cmd, env=child_env)


def _cmd_doctor(args: argparse.Namespace) -> int:
    from v2.fde import edge_bridge

    data_dir = Path(args.data_dir).resolve() if args.data_dir else _default_data_dir("solo")
    report = edge_bridge.run_edge_doctor(data_dir=data_dir, airgap=bool(args.airgap))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi doctor] engine={report.get('engine')} status={report.get('status')} "
            f"checks={len(report.get('checks') or [])}"
        )
    return 0 if report.get("ok") else 2


def _cmd_backup(args: argparse.Namespace) -> int:
    from v2.fde import airgap_ops

    data_dir = Path(args.data_dir).resolve() if args.data_dir else _default_data_dir("enterprise")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_zip = Path(args.out).resolve() if args.out else (data_dir / "fde" / "backups" / f"bandi-backup-{stamp}.zip")
    try:
        bk = airgap_ops.create_data_backup(data_dir, out_zip)
    except airgap_ops.AirgapOpsError as exc:
        err = {"ok": False, "code": exc.code, "message": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi backup] 失败: {exc}")
        return 2

    drill_res: dict[str, Any] | None = None
    if args.drill:
        sandbox = Path(tempfile.mkdtemp(prefix="bandi-cli-drill-"))
        try:
            drill_res = airgap_ops.verify_and_restore_drill(out_zip, sandbox / "restored")
        except airgap_ops.AirgapOpsError as exc:
            err = {"ok": False, "code": exc.code, "message": str(exc), "backup": bk}
            print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi backup] 演练失败: {exc}")
            return 2
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)

    result = {
        "ok": True if drill_res is None else bool(drill_res.get("drill_passed")),
        "backup": bk,
        "drill": drill_res,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi backup] out={out_zip.name} format=v{bk.get('format_version', 1)} "
            f"backend={bk.get('storage_backend', 'file')} files={bk.get('file_count')} "
            f"drill={'PASS' if result['ok'] else 'FAIL'}"
        )
    return 0 if result["ok"] else 2


def _cmd_verify(args: argparse.Namespace) -> int:
    from v2.fde import airgap_ops, edge_bridge

    archive = Path(args.archive).resolve()
    if not archive.is_file():
        print(json.dumps({"ok": False, "code": "not_found", "path": str(archive)}, ensure_ascii=False))
        return 2

    kind = "unknown"
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            names = set(zf.namelist())
            if airgap_ops.BACKUP_MANIFEST in names:
                kind = "backup"
            elif airgap_ops.AIRGAP_MANIFEST in names:
                kind = "airgap"
            else:
                kind = "compliance_pack"
    except zipfile.BadZipFile:
        print(json.dumps({"ok": False, "code": "corrupt", "message": "非有效 ZIP 归档"}, ensure_ascii=False))
        return 2

    if kind == "backup":
        res = edge_bridge.verify_backup_archive(archive)
    elif kind == "airgap":
        try:
            res = {"ok": True, "engine": "python_airgap", **airgap_ops.verify_airgap_bundle(archive)}
        except airgap_ops.AirgapOpsError as exc:
            res = {"ok": False, "engine": "python_airgap", "code": exc.code, "message": str(exc)}
    else:
        res = edge_bridge.verify_compliance_bundle(archive)

    out = {"archive": str(archive), "kind": kind, **res}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 2


def _open_target_ha_repo(dsn_env: str, sqlite_path: str, *, ensure_schema: bool = True) -> Any:
    """按环境变量名或 SQLite-HA 路径打开目标仓储（绝不接受命令行明文 DSN 防 ps 泄露）。"""
    from v2.fde import pg_repository as pg_repo_mod

    clean_sqlite = str(sqlite_path or "").strip()
    if clean_sqlite:
        repo = pg_repo_mod.PostgresStateRepository(dialect="sqlite", sqlite_path=Path(clean_sqlite).resolve())
        if ensure_schema:
            repo.ensure_schema()
        return repo
    env_name = str(dsn_env or pg_repo_mod.POSTGRES_DSN_ENV).strip() or pg_repo_mod.POSTGRES_DSN_ENV
    dsn = str(os.environ.get(env_name) or "").strip()
    if not dsn:
        raise ValueError(f"目标 PostgreSQL DSN 环境变量 {env_name} 未设置")
    repo = pg_repo_mod.PostgresStateRepository(dialect="postgres", dsn=dsn)
    if ensure_schema:
        repo.ensure_schema()
    return repo


def _cmd_migrate(args: argparse.Namespace) -> int:
    from v2.fde import pg_repository as pg_repo_mod, pg_snapshot

    src_dir = Path(args.source_data_dir).resolve()
    target_dir = Path(args.target_data_dir).resolve() if str(getattr(args, "target_data_dir", "") or "").strip() else None
    target_repo = None
    try:
        target_repo = _open_target_ha_repo(
            args.target_dsn_env,
            args.target_sqlite,
            ensure_schema=not bool(args.dry_run),
        )
        res = pg_snapshot.migrate_file_to_ha_repository(
            src_dir,
            target_repo,
            target_data_dir=target_dir,
            dry_run=bool(args.dry_run),
            verify=True,
        )
    except (pg_repo_mod.HaStorageError, ValueError, OSError) as exc:
        err = {"ok": False, "code": str(getattr(exc, "code", "migrate_failed")), "message": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi migrate] 失败: {exc}")
        return 2
    finally:
        if target_repo is not None:
            target_repo.close()
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi migrate] dry_run={res['dry_run']} dialect={res['target_dialect']} "
            f"engagements={len(res['migrated_engagements'])} kv={res['kv_rows']} "
            f"events={res['events_migrated']} cold_copied={res.get('cold_files_copied', 0)} "
            f"post_verify={res['post_verify_passed']}"
        )
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    from v2.fde import airgap_ops, pg_repository as pg_repo_mod, pg_snapshot

    archive = Path(args.archive).resolve()
    target_repo = None
    target_dir = Path(args.target_data_dir).resolve() if str(args.target_data_dir or "").strip() else None
    try:
        use_ha = bool(str(args.target_sqlite or "").strip() or str(args.target_dsn_env or "").strip())
        if use_ha:
            target_repo = _open_target_ha_repo(
                args.target_dsn_env,
                args.target_sqlite,
                ensure_schema=not bool(args.dry_run),
            )
        res = pg_snapshot.restore_backup_to_target(
            archive,
            target_repo=target_repo,
            target_data_dir=target_dir,
            dry_run=bool(args.dry_run),
        )
    except (airgap_ops.AirgapOpsError, pg_repo_mod.HaStorageError, ValueError, OSError) as exc:
        err = {"ok": False, "code": str(getattr(exc, "code", "restore_failed")), "message": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi restore] 失败: {exc}")
        return 2
    finally:
        if target_repo is not None:
            target_repo.close()
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"[bandi restore] dry_run={res['dry_run']} format=v{res['format_version']} "
            f"dialect={res['target_dialect']} engagements={len(res['restored_engagements'])} "
            f"post_verify={res['post_verify_passed']}"
        )
    return 0


def _cmd_discover(args: argparse.Namespace) -> int:
    from v2.fde import field_discovery

    ws = Path(args.workspace).resolve()
    eid = str(args.engagement or "").strip()
    data_dir = Path(args.data_dir).resolve() if args.data_dir else (_default_data_dir("solo") if eid else None)
    try:
        report = field_discovery.run_field_discovery(
            ws,
            data_dir=data_dir,
            engagement_id=eid,
            apply=bool(args.apply),
            include_sqlite_schema=not bool(args.no_sqlite_schema),
            max_files=int(args.max_files or field_discovery.MAX_DISCOVERY_FILES),
            actor=str(args.actor or "fde-cli@local"),
        )
    except field_discovery.FieldDiscoveryError as exc:
        err = {"ok": False, "code": exc.code, "message": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi discover] 失败 ({exc.code}): {exc}")
        return 2
    if args.json:
        print(json.dumps({"ok": True, "discovery": report}, ensure_ascii=False, indent=2))
    else:
        hm = report["risk_heatmap"]
        cats = hm["categories"]
        print(
            f"[bandi discover] repo={report['repo_name']} files={report['scanned_files_count']} "
            f"symbols={report['code_symbols_summary'].get('symbol_count', 0)} "
            f"risk={hm['overall_level']} sop_conflicts={cats['sop_conflicts']} "
            f"pii_datasets={cats['pii_exposures']} injection_alerts={cats['injection_alerts']} "
            f"sha={report['discovery_sha256'][:12]}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi", description="Bandi FDE 统一启动与现场运维 CLI（v4.1.0）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("up", help="按小微 solo 或企业 enterprise 预设一键启动 Bandi FDE")
    p_up.add_argument("--profile", choices=("solo", "enterprise"), default="solo")
    p_up.add_argument("--data-dir", default="")
    p_up.add_argument("--host", default="127.0.0.1")
    p_up.add_argument("--port", type=int, default=18086)
    p_up.add_argument("--no-open", action="store_true", default=False)
    p_up.add_argument("--portal-only", action="store_true", default=False)
    p_up.add_argument("--allow-degraded", action="store_true", default=False)
    p_up.add_argument("--dry-run", action="store_true", default=False)
    p_up.add_argument("--json", action="store_true", default=False)

    p_doc = sub.add_parser("doctor", help="零写入边缘宿主机与气隙环境体检")
    p_doc.add_argument("--data-dir", default="")
    p_doc.add_argument("--airgap", action="store_true", default=False)
    p_doc.add_argument("--json", action="store_true", default=False)

    p_bk = sub.add_parser("backup", help="自适应 File/PG-HA 流式逻辑备份与可选沙箱恢复演练")
    p_bk.add_argument("--data-dir", default="")
    p_bk.add_argument("--out", default="")
    p_bk.add_argument("--drill", action="store_true", default=False)
    p_bk.add_argument("--json", action="store_true", default=False)

    p_vf = sub.add_parser("verify", help="离线验真合规证据包、气隙安装包或逻辑备份包")
    p_vf.add_argument("archive")
    p_vf.add_argument("--json", action="store_true", default=False)

    p_mig = sub.add_parser("migrate", help="将 File-First 数据目录无损迁移至全新空 PostgreSQL / SQLite-HA 库")
    p_mig.add_argument("--source-data-dir", required=True, help="源 File-First 数据目录")
    p_mig.add_argument("--target-dsn-env", default="BANDI_POSTGRES_DSN", help="目标 PG DSN 环境变量名（不接明文）")
    p_mig.add_argument("--target-sqlite", default="", help="可选目标 SQLite-HA 文件路径（本地离线验证）")
    p_mig.add_argument("--target-data-dir", default="", help="可选目标空冷目录（同步上传字节、冷产物与模板资产）")
    p_mig.add_argument("--dry-run", action="store_true", default=False)
    p_mig.add_argument("--json", action="store_true", default=False)

    p_res = sub.add_parser("restore", help="将已验真备份包恢复至全新空 PostgreSQL / SQLite-HA 或空数据目录")
    p_res.add_argument("archive", help="备份包 ZIP 路径")
    p_res.add_argument("--target-dsn-env", default="", help="目标 PG DSN 环境变量名（恢复至 PG 时指定）")
    p_res.add_argument("--target-sqlite", default="", help="目标 SQLite-HA 路径（本地离线验证）")
    p_res.add_argument("--target-data-dir", default="", help="目标空本地数据目录（恢复冷产物或 File-First）")
    p_res.add_argument("--dry-run", action="store_true", default=False)
    p_res.add_argument("--json", action="store_true", default=False)

    p_disc = sub.add_parser("discover", help="Day-1 多源混合现场只读摸底（代码+SOP冲突+脏表/PII+只读SQLite+防投毒）")
    p_disc.add_argument("--workspace", required=True, help="目标只读工作区目录路径")
    p_disc.add_argument("--engagement", default="", help="可选绑定 Engagement ID（apply 时必填）")
    p_disc.add_argument("--data-dir", default="", help="可选数据目录（绑定 Engagement 时使用）")
    p_disc.add_argument("--apply", action="store_true", default=False, help="增量入账 Context Ledger 与数据机会地图（绝不自动锁 ARD）")
    p_disc.add_argument("--no-sqlite-schema", action="store_true", default=False, help="跳过只读 SQLite 表结构提取")
    p_disc.add_argument("--max-files", type=int, default=5000, help="最大扫描文件数（默认 5000）")
    p_disc.add_argument("--actor", default="fde-cli@local")
    p_disc.add_argument("--json", action="store_true", default=False)

    p_fde = sub.add_parser("fde", help="转发至班底 FDE 交付主干子命令（懒加载，零全仓导入开销）")
    p_fde.add_argument("fde_args", nargs=argparse.REMAINDER, help="传给 scripts/fde.py 的子命令与参数")

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # 快速直通 `bandi fde ...`（保留内部 --help / --json 等参数不被外层 argparse 拦截）
    if raw_argv and raw_argv[0] == "fde":
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import fde as fde_cli_mod

        return int(fde_cli_mod.main(raw_argv[1:]))

    args = parser.parse_args(raw_argv)
    if args.command == "up":
        return _cmd_up(args)
    if args.command == "doctor":
        return _cmd_doctor(args)
    if args.command == "backup":
        return _cmd_backup(args)
    if args.command == "verify":
        return _cmd_verify(args)
    if args.command == "migrate":
        return _cmd_migrate(args)
    if args.command == "restore":
        return _cmd_restore(args)
    if args.command == "discover":
        return _cmd_discover(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
