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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi", description="Bandi FDE 统一启动与现场运维 CLI（v3.4.0）")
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

    args = parser.parse_args(argv)
    if args.command == "up":
        return _cmd_up(args)
    if args.command == "doctor":
        return _cmd_doctor(args)
    if args.command == "backup":
        return _cmd_backup(args)
    if args.command == "verify":
        return _cmd_verify(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
