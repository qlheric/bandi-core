"""Bandi FDE 包内统一零运维 CLI（v4.3.0 · 支持非可编辑 pip/uv 安装跨平台独立运行）。

设计约束：
- 模块顶层仅导入 Python 标准库，严禁在 `--help` / 模块导入期急切导入任何 `v2.fde.*` 重模块；
- 无论源码仓内运行（`python scripts/bandi.py ...`）还是 `pip install .` / `uv tool install .` 后
  脱离源码仓运行（`bandi ...`），均能无缝运行 `up` / `doctor` / `backup` / `verify` / `migrate` /
  `restore` / `discover` / `golden` / `shadow-diff` / `fde`。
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
from typing import Any, Mapping, Sequence
import urllib.parse
import zipfile


def _detect_repo_root() -> Path | None:
    """探测是否存在可信源码仓根目录（绝不信任任意当前工作目录 cwd，防外部仓 scripts/fde_server.py 劫持）。"""
    env_root = str(os.environ.get("BANDI_REPO_ROOT") or "").strip()
    if env_root:
        cand = Path(env_root).resolve()
        if (cand / "v2").is_dir():
            return cand
    pkg_parent = Path(__file__).resolve().parent.parent
    if (pkg_parent / "scripts").is_dir() and (pkg_parent / "pyproject.toml").is_file():
        return pkg_parent
    return None


def _default_data_dir(profile: str) -> Path:
    env_dir = str(os.environ.get("BANDI_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    repo_root = _detect_repo_root()
    base = (repo_root / "var") if repo_root is not None else (Path.home() / ".bandi" / "var")
    if profile == "solo":
        return (base / "bandi-solo").resolve()
    return (base / "fde-prod").resolve()


def _append_pathsep_env(env: dict[str, str], key: str, value: str) -> str:
    """将工作区绝对路径去重追加至 os.pathsep 分隔的环境变量（兼容既有白名单条目）。"""
    existing = [p.strip() for p in str(env.get(key) or "").split(os.pathsep) if p.strip()]
    norm_val = os.path.normcase(os.path.abspath(value))
    if not any(os.path.normcase(os.path.abspath(p)) == norm_val for p in existing):
        existing.append(value)
    joined = os.pathsep.join(existing)
    env[key] = joined
    return joined


def _format_url_host(host: str) -> str:
    clean = str(host or "127.0.0.1").strip()
    if ":" in clean and not (clean.startswith("[") and clean.endswith("]")):
        return f"[{clean}]"
    return clean


def _validate_llm_url(raw: str, *, env: Mapping[str, str]) -> tuple[bool, str, str]:
    """复用 local_executor.validate_local_base_url 严格校验 --llm-url（拒收 userinfo/query/fragment/公有云及元数据 SSRF）。"""
    text = str(raw or "").strip()
    if not text:
        return True, "", ""
    from v2.fde import local_executor

    try:
        clean = local_executor.validate_local_base_url(text, env=env)
    except local_executor.LocalExecutorError as exc:
        return False, "", str(exc)
    return True, clean, ""


def _build_portal_exposure_guide(
    port: int,
    env: Mapping[str, str],
    exp_check: Mapping[str, Any],
) -> dict[str, Any]:
    """生成 --portal-only --lan 四项非回环安全前提自检清单与可复制 HTTPS 最小配置片段。"""
    from v2.portal import exposure_guard

    tls_mode = str(exp_check.get("tls_mode") or "none")
    tls_ok = tls_mode in ("native_tls", "trusted_proxy_https")
    cookie_ok = exposure_guard.env_truthy(env, exposure_guard.PORTAL_COOKIE_SECURE_ENV)
    allowed_hosts, bad_hosts = exposure_guard.parse_allowed_hosts(
        str(env.get(exposure_guard.PORTAL_ALLOWED_HOSTS_ENV) or "")
    )
    hosts_ok = bool(allowed_hosts) and not bad_hosts
    allowed_origins, bad_origins = exposure_guard.parse_allowed_origins(
        str(env.get(exposure_guard.PORTAL_ALLOWED_ORIGINS_ENV) or ""),
        require_https=True,
    )
    origins_ok = bool(allowed_origins) and not bad_origins

    sample_host = allowed_hosts[0] if allowed_hosts else "review.example.com"
    sample_origin = allowed_origins[0] if allowed_origins else f"https://{sample_host}"

    checklist = [
        {
            "id": "tls_termination",
            "title": "HTTPS 终结（原生 TLS 或受信反代）",
            "passed": tls_ok,
            "detail": f"当前模式：{tls_mode}" if tls_ok else "缺少原生 TLS 证书/私钥或受信反代 HTTPS 配置（PORTAL_TRUST_PROXY=1 + PORTAL_TRUSTED_PROXIES + https:// PORTAL_PUBLIC_BASE_URL）",
        },
        {
            "id": "cookie_secure",
            "title": "安全 Cookie（PORTAL_COOKIE_SECURE=1）",
            "passed": cookie_ok,
            "detail": "已开启 Secure Cookie" if cookie_ok else "请设置 PORTAL_COOKIE_SECURE=1",
        },
        {
            "id": "allowed_hosts",
            "title": "Host 白名单（PORTAL_ALLOWED_HOSTS）",
            "passed": hosts_ok,
            "detail": f"已放行：{', '.join(allowed_hosts)}" if hosts_ok else "请设置非空且无通配符的 PORTAL_ALLOWED_HOSTS（如 review.example.com）",
        },
        {
            "id": "allowed_origins",
            "title": "Origin 白名单（PORTAL_ALLOWED_ORIGINS）",
            "passed": origins_ok,
            "detail": f"已放行：{', '.join(allowed_origins)}" if origins_ok else "请设置仅限 https:// 且无通配符的 PORTAL_ALLOWED_ORIGINS",
        },
    ]

    cloudflared_snippet = (
        f"# 1. 先配置 4 项安全环境变量（零云服务器外发）\n"
        f"$env:PORTAL_TRUST_PROXY='1'\n"
        f"$env:PORTAL_TRUSTED_PROXIES='127.0.0.1/32'\n"
        f"$env:PORTAL_COOKIE_SECURE='1'\n"
        f"$env:PORTAL_PUBLIC_BASE_URL='{sample_origin}'\n"
        f"$env:PORTAL_ALLOWED_HOSTS='{sample_host}'\n"
        f"$env:PORTAL_ALLOWED_ORIGINS='{sample_origin}'\n"
        f"# 2. 启动纯客户验收门户（物理关闭 /fde/ 返回 404）\n"
        f"bandi up --portal-only --lan --port {port} --no-open\n"
        f"# 3. 启动 Cloudflare Tunnel HTTPS 入口\n"
        f"cloudflared tunnel --url http://127.0.0.1:{port}"
    )
    nginx_snippet = (
        f"server {{\n"
        f"    listen 443 ssl http2;\n"
        f"    server_name {sample_host};\n"
        f"    # 物理封锁内部工作台路由\n"
        f"    location /fde/ {{ return 404; }}\n"
        f"    location /api/fde/ {{ return 404; }}\n"
        f"    location /portal/ {{\n"
        f"        proxy_pass http://127.0.0.1:{port};\n"
        f"        proxy_set_header Host $host;\n"
        f"        proxy_set_header X-Forwarded-Proto https;\n"
        f"        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        f"    }}\n"
        f"    location /api/portal/ {{\n"
        f"        proxy_pass http://127.0.0.1:{port};\n"
        f"        proxy_set_header Host $host;\n"
        f"        proxy_set_header X-Forwarded-Proto https;\n"
        f"        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        f"    }}\n"
        f"}}"
    )
    return {
        "exposure_checklist": checklist,
        "isolation_guarantee": "已启用 --portal-only 物理隔离：所有 /fde/* 与 /api/fde/* 路径一律返回 404，外部老板绝不可能越权访问内部工作台。",
        "snippets": {
            "cloudflared": cloudflared_snippet,
            "nginx_https": nginx_snippet,
        },
    }


def _cmd_up(args: argparse.Namespace) -> int:
    profile = str(args.profile or "solo").strip().lower()
    repo_root = _detect_repo_root()
    data_dir = Path(args.data_dir).resolve() if args.data_dir else _default_data_dir(profile)
    host = str(args.host or "127.0.0.1").strip() or "127.0.0.1"
    port = int(args.port or 18086)

    def _emit_up_err(code: str, message: str, extra: dict[str, Any] | None = None) -> int:
        payload = {"ok": False, "profile": profile, "code": code, "message": message, **(extra or {})}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"[bandi up] 拒绝启动（{code}）：{message}", file=sys.stderr)
        return 2

    child_env = os.environ.copy()
    applied_env: dict[str, str] = {}
    workspace_resolved = ""
    raw_ws = str(getattr(args, "workspace", "") or "").strip()
    if raw_ws:
        ws_path = Path(raw_ws).resolve()
        if not ws_path.is_dir():
            return _emit_up_err("invalid_workspace", f"--workspace 目标目录不存在或不是目录：{raw_ws}")
        workspace_resolved = str(ws_path)
        applied_env["BANDI_ALLOWED_WORKSPACES"] = _append_pathsep_env(
            child_env, "BANDI_ALLOWED_WORKSPACES", workspace_resolved
        )
        applied_env["BANDI_ALLOWED_INTAKE_ROOTS"] = _append_pathsep_env(
            child_env, "BANDI_ALLOWED_INTAKE_ROOTS", workspace_resolved
        )
        child_env["BANDI_DEFAULT_WORKSPACE"] = workspace_resolved
        applied_env["BANDI_DEFAULT_WORKSPACE"] = workspace_resolved

    ok_llm, llm_url_clean, llm_err = _validate_llm_url(str(getattr(args, "llm_url", "") or ""), env=child_env)
    if not ok_llm:
        return _emit_up_err("invalid_llm_url", llm_err)
    if llm_url_clean:
        child_env["BANDI_LOCAL_LLM_BASE_URL"] = llm_url_clean
        applied_env["BANDI_LOCAL_LLM_BASE_URL"] = llm_url_clean

    docker_enabled = bool(getattr(args, "enable_docker", False))
    if docker_enabled:
        child_env["BANDI_PATCH_DOCKER_VERIFIER"] = "1"
        applied_env["BANDI_PATCH_DOCKER_VERIFIER"] = "1"

    lan_mode = bool(getattr(args, "lan", False))
    lan_tls_mode = "none"
    exposure_guide: dict[str, Any] | None = None
    if lan_mode:
        if not args.portal_only:
            return _emit_up_err(
                "lan_requires_portal_only",
                "--lan 仅允许与 --portal-only 客户门户联用，内部 FDE 工作台严禁借 --lan 暴露至非回环地址",
            )
        from v2.portal import exposure_guard

        if exposure_guard.is_loopback_host(host):
            host = "0.0.0.0"
        exp_check = exposure_guard.validate_portal_exposure_config(
            host,
            portal_only=True,
            allow_portal_non_loopback_flag=True,
            env=child_env,
        )
        exposure_guide = _build_portal_exposure_guide(port, child_env, exp_check)
        if not exp_check.get("ok"):
            if not args.json:
                print(f"[bandi up] 拒绝启动（portal_lan_exposure_blocked）：--portal-only --lan 非回环暴露安全门禁未通过", file=sys.stderr)
                for item in exposure_guide["exposure_checklist"]:
                    mark = "PASS" if item["passed"] else "FAIL"
                    print(f"  [{mark}] {item['title']}: {item['detail']}", file=sys.stderr)
                print(f"  [隔离保障] {exposure_guide['isolation_guarantee']}", file=sys.stderr)
                print("\n--- 可复制 cloudflared 最小配置 ---\n" + exposure_guide["snippets"]["cloudflared"], file=sys.stderr)
                return 2
            return _emit_up_err(
                "portal_lan_exposure_blocked",
                "--portal-only --lan 非回环暴露安全门禁未通过",
                {"errors": list(exp_check.get("errors") or []), **exposure_guide},
            )
        lan_tls_mode = str(exp_check.get("tls_mode") or "none")

    data_dir.mkdir(parents=True, exist_ok=True)
    child_env["BANDI_DATA_DIR"] = str(data_dir)
    child_env["BANDI_DEPLOYMENT_PROFILE"] = profile
    child_env.setdefault("PYTHONUNBUFFERED", "1")

    preflight_summary: dict[str, Any] | None = None
    if profile == "solo":
        child_env.setdefault("BANDI_STORAGE_BACKEND", "file")
        child_env.setdefault("BANDI_STRICT_CLOUD_DATA_LEVEL", "1")
        # v4.4 D-067/D-072：小微/私有化开箱默认 72h 邀请激活窗口 + 4h 工作日空闲超时 + 12h 绝对会话上限
        child_env.setdefault("PORTAL_INVITE_DEFAULT_TTL_HOURS", "72")
        child_env.setdefault("PORTAL_SESSION_IDLE_MINUTES", "240")
        child_env.setdefault("PORTAL_SESSION_ABSOLUTE_HOURS", "12")
        if not args.portal_only:
            # D-037 / v4.3.3：solo 同端口模式下默认门户基址对齐当前监听端口，且不覆盖外部显式 PORTAL_PUBLIC_BASE_URL
            if not str(child_env.get("PORTAL_PUBLIC_BASE_URL") or "").strip():
                child_env.setdefault("BANDI_PORTAL_BASE_URL", f"http://{host}:{port}")
    else:
        from v2.fde import preflight as fde_preflight

        preflight_summary = fde_preflight.run_preflight(
            repo_root if repo_root is not None else Path.cwd().resolve(),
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

    script_server = (repo_root / "scripts" / "fde_server.py") if repo_root is not None else None
    if script_server is not None and script_server.is_file():
        launch_cmd = [
            sys.executable,
            str(script_server),
            "--host",
            host,
            "--port",
            str(port),
            "--data-dir",
            str(data_dir),
        ]
    else:
        launch_cmd = [
            sys.executable,
            "-m",
            "v2.fde.server_entry",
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
    if lan_mode:
        launch_cmd.append("--allow-portal-non-loopback")

    url_host = _format_url_host(host)
    listen_scheme = "https" if (lan_mode and lan_tls_mode == "native_tls") else "http"
    listen_url = f"{listen_scheme}://{url_host}:{port}/"
    public_portal_base = (
        str(child_env.get("PORTAL_PUBLIC_BASE_URL") or "").strip().rstrip("/")
        or str(child_env.get("BANDI_PORTAL_BASE_URL") or "").strip().rstrip("/")
    )
    if lan_mode and public_portal_base.startswith("https://"):
        portal_url = f"{public_portal_base}/portal/"
    elif lan_mode and lan_tls_mode == "native_tls":
        first_allowed = str(child_env.get("PORTAL_ALLOWED_HOSTS") or "").split(",")[0].strip()
        portal_url = f"https://{first_allowed}/portal/" if first_allowed else f"https://{url_host}:{port}/portal/"
    else:
        portal_url = f"{listen_scheme}://{url_host}:{port}/portal/"

    plan: dict[str, Any] = {
        "ok": True,
        "profile": profile,
        "storage_backend": child_env.get("BANDI_STORAGE_BACKEND", "file"),
        "data_dir": str(data_dir),
        "workspace": workspace_resolved,
        "llm_url": llm_url_clean,
        "docker_enabled": docker_enabled,
        "lan_exposure": lan_mode,
        "tls_mode": lan_tls_mode,
        "applied_env": applied_env,
        "listen_url": listen_url,
        "console_url": f"http://{url_host}:{port}/",
        "portal_url": portal_url,
        "preflight_passed": True if preflight_summary is None else bool(preflight_summary.get("ready", False)),
        "command": launch_cmd,
    }
    if exposure_guide is not None:
        plan.update(exposure_guide)
    if args.dry_run:
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            print(f"[bandi:{profile}] 预检就绪，将启动：{plan['console_url']}（门户：{plan['portal_url']}）")
            if exposure_guide is not None:
                print(f"[隔离保障] {exposure_guide['isolation_guarantee']}")
                for item in exposure_guide["exposure_checklist"]:
                    print(f"  [PASS] {item['title']}：{item['detail']}")
                print("\n--- cloudflared 最小配置 ---\n" + exposure_guide["snippets"]["cloudflared"])
                print("\n--- Nginx HTTPS 最小配置 ---\n" + exposure_guide["snippets"]["nginx_https"])
        return 0

    if not args.json:
        if repo_root is not None and not (repo_root / "fde-ui" / "dist" / "index.html").is_file():
            install_hint = "pwsh -NoProfile -File scripts/install.ps1" if os.name == "nt" else "bash scripts/install.sh"
            print(f"[bandi] 提示：未检测到 fde-ui/dist 构建产物，首次运行请先执行 `{install_hint}`。")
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
    from v2.fde import edge_bridge, runtime_probe

    repo_root = _detect_repo_root()
    data_dir = Path(args.data_dir).resolve() if args.data_dir else _default_data_dir("solo")
    report = dict(
        edge_bridge.run_edge_doctor(
            data_dir=data_dir,
            airgap=bool(args.airgap),
            probe_write=bool(getattr(args, "probe_write", False)),
        )
    )
    report["runtime_environment"] = runtime_probe.build_cross_platform_runtime_report(
        repo_root,
        data_dir,
        airgap=bool(args.airgap),
        probe_network=not bool(getattr(args, "no_probe_llm", False)),
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        rt = report["runtime_environment"]
        os_info = rt["os"]
        docker_info = rt["container_runtime"]
        status = "PASS" if report.get("ok") else "FAIL"
        print(
            f"[bandi doctor] engine={report.get('engine')} status={status} "
            f"os={os_info['platform']}/{os_info['machine']} docker={docker_info['runtime_kind']} "
            f"checks={len(report.get('checks') or [])}"
        )
        for check in report.get("checks") or []:
            if not isinstance(check, Mapping):
                continue
            check_status = str(check.get("status") or "").strip().lower()
            if check_status == "pass":
                continue
            label = "FAIL" if check_status == "fail" else "WARN"
            print(
                f"  [{label}] {check.get('name') or 'check'}: {check.get('detail') or ''}"
                f" -> {check.get('remediation') or ''}"
            )
        for hint in rt.get("hints") or []:
            print(f"  - {hint}")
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
            elif "patch-manifest.json" in names:
                kind = "patch_handoff_pack"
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
    elif kind == "patch_handoff_pack":
        from v2.fde import patch_handoff_pack as php_mod

        res = php_mod.verify_patch_handoff_pack(archive, prefer_rust=True)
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


def _cmd_golden(args: argparse.Namespace) -> int:
    if args.action in ("init-pilot", "import-pilot"):
        from v2 import bandi_cli_layer2

        return bandi_cli_layer2.cmd_golden_pilot(args, _default_data_dir)
    from v2.fde import golden_eval

    data_dir = Path(args.data_dir).resolve() if args.data_dir else _default_data_dir("solo")
    eid = str(args.engagement or "").strip()
    if not eid:
        err = {"ok": False, "code": "invalid", "message": f"golden {args.action} 必须提供 --engagement"}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi golden] 失败: {err['message']}")
        return 2
    try:
        if args.action == "list":
            cases = golden_eval.list_golden_cases(data_dir, eid)
            payload: dict[str, Any] = {"ok": True, "engagement_id": eid, "count": len(cases), "golden_cases": cases}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"[bandi golden] engagement={eid} count={len(cases)}")
            return 0
        res = golden_eval.compile_golden_case_from_failure(
            data_dir,
            eid,
            source_type=str(args.source_type or ""),
            source_id=str(args.source_id or ""),
            target_path=str(args.target_path or ""),
            forbidden_text=str(args.forbidden_text or ""),
            forbidden_pattern=str(args.forbidden_pattern or ""),
            metric_path=str(args.metric_path or ""),
            max_threshold=args.max_threshold,
            min_threshold=args.min_threshold,
            title=str(args.title or ""),
            actor=str(args.actor or "fde-cli@local"),
        )
        out = {"ok": True, **res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            gc = res["golden_case"]
            print(f"[bandi golden] compiled case_id={gc['case_id']} idempotent={res['idempotent']} sha={gc['compiled_sha256'][:12]}")
        return 0
    except golden_eval.GoldenEvalError as exc:
        err = {"ok": False, "code": exc.code, "message": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi golden] 失败 ({exc.code}): {exc}")
        return 2


def _cmd_shadow_diff(args: argparse.Namespace) -> int:
    from v2.fde import golden_eval

    data_dir = Path(args.data_dir).resolve() if args.data_dir else _default_data_dir("solo")
    eid = str(args.engagement or "").strip()
    try:
        if args.action == "list":
            diffs = golden_eval.list_shadow_diffs(data_dir, eid)
            payload: dict[str, Any] = {"ok": True, "engagement_id": eid, "count": len(diffs), "shadow_diffs": diffs}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"[bandi shadow-diff] engagement={eid} count={len(diffs)}")
            return 0
        ws = Path(args.workspace).resolve() if str(args.workspace or "").strip() else None
        res = golden_eval.run_shadow_diff(
            data_dir,
            eid,
            baseline_run_id=str(args.baseline or ""),
            candidate_run_id=str(args.candidate or ""),
            candidate_workspace=ws,
            actor=str(args.actor or "fde-cli@local"),
        )
        sd = res["shadow_diff"]
        gate_passed = golden_eval.is_shadow_diff_release_passed(sd)
        out = {"ok": gate_passed, **res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(
                f"[bandi shadow-diff] diff_id={sd['diff_id']} verdict={sd['verdict']} "
                f"release_gate={gate_passed} pass_rate={sd['pass_rate_before']}->{sd['pass_rate_after']} "
                f"newly_failed={len(sd['newly_failed_cases'])}"
            )
        return 0 if gate_passed else 2
    except golden_eval.GoldenEvalError as exc:
        err = {"ok": False, "code": exc.code, "message": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi shadow-diff] 失败 ({exc.code}): {exc}")
        return 2


def _cmd_apply_pack(args: argparse.Namespace) -> int:
    from v2.fde import patch_git_apply

    try:
        if bool(getattr(args, "dry_run", False)):
            res = patch_git_apply.dry_run_apply_patch_handoff_pack(
                Path(args.pack_zip),
                Path(args.target_repo),
                git_branch=str(args.git_branch or ""),
                worktree_dir=Path(args.worktree) if str(args.worktree or "").strip() else None,
                prefer_rust=True,
            )
        else:
            res = patch_git_apply.apply_patch_handoff_pack_to_git(
                Path(args.pack_zip),
                Path(args.target_repo),
                git_branch=str(args.git_branch or ""),
                worktree_dir=Path(args.worktree) if str(args.worktree or "").strip() else None,
                prefer_rust=True,
            )
    except patch_git_apply.PatchGitApplyError as exc:
        err = {"ok": False, "code": exc.code, "message": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[bandi apply-pack] 失败 ({exc.code}): {exc}")
        return 2
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("dry_run"):
        print(
            f"[bandi apply-pack --dry-run] OK branch={res['git_branch']} "
            f"planned_files={len(res['planned_files'])} engine={res['verification_engine']} mutated=False"
        )
    else:
        print(
            f"[bandi apply-pack] OK branch={res['git_branch']} "
            f"files={len(res['applied_files'])} engine={res['verification_engine']} "
            f"worktree={res['worktree_dir'] or 'in-place'}"
        )
    return 0


BANDI_DISPLAY_VERSION = "4.10.0"

_PORTAL_ADMIN_SUBCOMMANDS: frozenset[str] = frozenset(
    {"portal", "release", "invite", "evidence", "cr", "go-live-code", "account", "portal-status"}
)


def main(argv: Sequence[str] | None = None) -> int:
    grouped_epilog = (
        "常用命令分组：\n"
        "  [启动与体检]  up, doctor, autostart\n"
        "  [交付与验证]  harness, next, discover, radar, deliver, takeover, rework, gate-branch, pack-export, apply-pack, golden, shadow-diff, init-verifier\n"
        "  [门户与签收]  portal, release, invite, evidence, cr, go-live-code, account, portal-status\n"
        "  [安全与运维]  egress-policy, workspace-clone, pre-cutover, feedback, review-zone, backup, verify, migrate, restore, fde\n"
    )
    parser = argparse.ArgumentParser(
        prog="bandi",
        description=f"Bandi FDE 统一启动与现场运维 CLI（v{BANDI_DISPLAY_VERSION}）",
        epilog=grouped_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version", version=f"bandi {BANDI_DISPLAY_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("up", help="按小微 solo 或企业 enterprise 预设一键启动 Bandi FDE")
    p_up.add_argument("--profile", choices=("solo", "enterprise"), default="solo")
    p_up.add_argument("--data-dir", default="")
    p_up.add_argument("--host", default="127.0.0.1")
    p_up.add_argument("--port", type=int, default=18086)
    p_up.add_argument("--workspace", default="", help="可选默认工作区目录（注入 BANDI_ALLOWED_WORKSPACES 与 BANDI_ALLOWED_INTAKE_ROOTS）")
    p_up.add_argument("--llm-url", default="", help="可选本地/内网 LLM 基址（通过私有地址安全校验并注入 BANDI_LOCAL_LLM_BASE_URL）")
    p_up.add_argument("--enable-docker", action="store_true", default=False, help="启用容器隔离验真（注入 BANDI_PATCH_DOCKER_VERIFIER=1）")
    p_up.add_argument("--lan", action="store_true", default=False, help="仅限 --portal-only 客户门户非回环安全暴露（强制校验 TLS/Cookie/Host/Origin）")
    p_up.add_argument("--no-open", action="store_true", default=False)
    p_up.add_argument("--portal-only", action="store_true", default=False)
    p_up.add_argument("--allow-degraded", action="store_true", default=False)
    p_up.add_argument("--dry-run", action="store_true", default=False)
    p_up.add_argument("--json", action="store_true", default=False)

    p_doc = sub.add_parser("doctor", help="跨平台边缘宿主机与气隙环境体检（默认严格零写入只读，--probe-write 执行写探针）")
    p_doc.add_argument("--data-dir", default="")
    p_doc.add_argument("--airgap", action="store_true", default=False)
    p_doc.add_argument("--probe-write", action="store_true", default=False, help="显式开启 --data-dir 临时写删探针（默认严格只读零写入）")
    p_doc.add_argument("--no-probe-llm", action="store_true", default=False)
    p_doc.add_argument("--json", action="store_true", default=False)

    p_bk = sub.add_parser("backup", help="自适应 File/PG-HA 流式逻辑备份与可选沙箱恢复演练")
    p_bk.add_argument("--data-dir", default="")
    p_bk.add_argument("--out", default="")
    p_bk.add_argument("--drill", action="store_true", default=False)
    p_bk.add_argument("--json", action="store_true", default=False)

    p_vf = sub.add_parser("verify", help="离线验真合规证据包、气隙安装包、补丁交接包或逻辑备份包")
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

    p_gold = sub.add_parser("golden", help="黄金回归用例集管理、失败自动沉淀与非代码试点评测")
    p_gold.add_argument("action", choices=("list", "compile", "init-pilot", "import-pilot"))
    p_gold.add_argument("--engagement", default="")
    p_gold.add_argument("--data-dir", default="")
    p_gold.add_argument("--source-type", default="")
    p_gold.add_argument("--source-id", default="")
    p_gold.add_argument("--target-path", default="")
    p_gold.add_argument("--forbidden-text", default="")
    p_gold.add_argument("--forbidden-pattern", default="")
    p_gold.add_argument("--metric-path", default="")
    p_gold.add_argument("--min-threshold", type=float, default=None)
    p_gold.add_argument("--max-threshold", type=float, default=None)
    p_gold.add_argument("--title", default="")
    p_gold.add_argument("--domain", default="agent_report")
    p_gold.add_argument("--suite-id", default="pilot-noncode-v1")
    p_gold.add_argument("--count", type=int, default=24)
    p_gold.add_argument("--out", default="")
    p_gold.add_argument("--pilot-file", default="")
    p_gold.add_argument("--actor", default="fde-cli@local")
    p_gold.add_argument("--json", action="store_true", default=False)

    p_sd = sub.add_parser("shadow-diff", help="盲态影子回归对比（5 维账本，新增失败退出码 2 阻断）")
    p_sd.add_argument("action", choices=("list", "run"))
    p_sd.add_argument("--engagement", required=True)
    p_sd.add_argument("--data-dir", default="")
    p_sd.add_argument("--baseline", default="")
    p_sd.add_argument("--candidate", default="")
    p_sd.add_argument("--workspace", default="")
    p_sd.add_argument("--actor", default="fde-cli@local")
    p_sd.add_argument("--json", action="store_true", default=False)

    p_ap = sub.add_parser("apply-pack", help="离线验签补丁交接包并安全落地至全新 Git 分支或隔离 Worktree（防钩子 RCE + 自动回滚）")
    p_ap.add_argument("pack_zip", help="已签收的 patch-handoff-pack ZIP 路径")
    p_ap.add_argument("--target-repo", required=True, help="目标 Git 仓库目录")
    p_ap.add_argument("--git-branch", required=True, help="新建目标分支名（绝不覆盖已有分支）")
    p_ap.add_argument("--worktree", default="", help="可选隔离 Git Worktree 路径（主工作区 0 字节改动）")
    p_ap.add_argument("--dry-run", action="store_true", default=False, help="只读预检（离线验签 + 安全配置 + 分支/基线核验，零字节修改）")
    p_ap.add_argument("--json", action="store_true", default=False)

    p_har = sub.add_parser("harness", help="Layer 2 双轨受控执行核（sense / engines / run [stream_cli|acp_stdio] / followup / status / decide / review / promote / export-pack）")
    p_har.add_argument("action", choices=("sense", "engines", "run", "followup", "status", "decide", "review", "promote", "export-pack"))
    p_har.add_argument("--engagement", default="")
    p_har.add_argument("--session", default="")
    p_har.add_argument("--engine", default="builtin", choices=("builtin", "agy", "claude", "codex", "dsh"))
    p_har.add_argument("--transport", default="stream_cli", choices=("stream_cli", "acp_stdio"))
    p_har.add_argument("--reviewer-engine", default="", choices=("", "agy", "claude", "codex", "dsh"))
    p_har.add_argument("--permission-id", default="")
    p_har.add_argument("--decision", default="", choices=("", "approved", "denied"))
    p_har.add_argument("--note", default="")
    p_har.add_argument("--comment", default="")
    p_har.add_argument("--evidence-id", default="")
    p_har.add_argument("--visibility", default="internal", choices=("internal", "client"))
    p_har.add_argument("--out", default="")
    p_har.add_argument("--verify", action="store_true", default=False)
    p_har.add_argument("--docker", action="store_true", default=False, help="开启 Tier-1 断网 Docker 隔离验证（fail-closed）")
    p_har.add_argument("--docker-runner", default="unittest")
    p_har.add_argument("--ac", default="")
    p_har.add_argument("--goal", default="")
    p_har.add_argument("--workspace", default="")
    p_har.add_argument("--base-url", default="")
    p_har.add_argument("--model", default="")
    p_har.add_argument("--provider", default="openai_compat", choices=("openai_compat", "anthropic"))
    p_har.add_argument("--track", default="code_patch", choices=("code_patch", "noncode_eval"))
    p_har.add_argument("--api-key-env", default="")
    p_har.add_argument("--noncode-suite", default="")
    p_har.add_argument("--max-steps", type=int, default=24)
    p_har.add_argument("--max-tokens", type=int, default=120000)
    p_har.add_argument("--max-wall", type=float, default=600.0)
    p_har.add_argument("--data-dir", default="")
    p_har.add_argument("--actor", default="fde-cli@local")
    p_har.add_argument("--json", action="store_true", default=False)

    p_inc = sub.add_parser("init-noncode-suite", help="为非代码多行业工作区生成 24 条确定性试点与红线对抗套件（.bandi/noncode-suite.json）")
    p_inc.add_argument("--workspace", required=True, help="目标工作区目录")
    p_inc.add_argument("--domain", default="agent_report", choices=("agent_report", "document_review", "sop_qa", "data_ops", "custom"))
    p_inc.add_argument("--suite-id", default="")
    p_inc.add_argument("--count", type=int, default=24)
    p_inc.add_argument("--out", default=".bandi/noncode-suite.json", help="相对工作区的输出路径")
    p_inc.add_argument("--overwrite", action="store_true", default=False)
    p_inc.add_argument("--json", action="store_true", default=False)

    p_next = sub.add_parser("next", help="主动式交付状态机只读查询：输出当前阶段、下一步命令、产物契约与环境真伪缺口")
    p_next.add_argument("--engagement", required=True, help="目标 Engagement ID")
    p_next.add_argument("--data-dir", default="")
    p_next.add_argument("--workspace", default="", help="可选目标工作区路径（用于填充推荐命令）")
    p_next.add_argument("--json", action="store_true", default=False)

    p_del = sub.add_parser("deliver", help="原生 AC 交付投递：将补丁文件或确定性检查送入隔离沙箱验真")
    p_del.add_argument("--engagement", required=True)
    p_del.add_argument("--ac", required=True, help="目标 AC ID")
    p_del.add_argument("--data-dir", default="")
    p_del.add_argument("--mode", default="", choices=("", "deterministic_workspace_check", "local_readonly_loop", "local_patch_proposal", "external_cli_receipt"))
    p_del.add_argument("--role", default="builder")
    p_del.add_argument("--instruction", default="")
    p_del.add_argument("--workspace", default="")
    p_del.add_argument("--patch-file", default="", help="JSON 数组/对象或 SEARCH/REPLACE 补丁文件路径")
    p_del.add_argument("--receipt-file", default="", help="external_cli_receipt 模式回执 JSON 文件")
    p_del.add_argument("--pin-agent", default="")
    p_del.add_argument("--docker", action="store_true", default=False, help="开启 Tier-1 断网 Docker 隔离测试")
    p_del.add_argument("--docker-runner", default="unittest")
    p_del.add_argument("--test-target", action="append", default=[])
    p_del.add_argument("--max-repair-rounds", type=int, default=2)
    p_del.add_argument("--allow-test-file-edits", action="store_true", default=False)
    p_del.add_argument("--actor", default="fde-cli@local")
    p_del.add_argument("--json", action="store_true", default=False)

    p_tk = sub.add_parser("takeover", help="原生 HITL 接管失败补丁或异构模型升级续跑（零信用继承 + 四眼 SoD）")
    p_tk.add_argument("--engagement", required=True)
    p_tk.add_argument("--run-id", required=True, help="父执行 run_id")
    p_tk.add_argument("--workspace", required=True, help="目标只读工作区目录")
    p_tk.add_argument("--data-dir", default="")
    p_tk.add_argument("--patch-file", default="", help="接管补丁文件（JSON 或 SEARCH/REPLACE 文本）")
    p_tk.add_argument("--escalate", action="store_true", default=False, help="执行异构模型升级续跑而非人工补丁接管")
    p_tk.add_argument("--target-executor", default="")
    p_tk.add_argument("--pin-agent", default="")
    p_tk.add_argument("--instruction", default="")
    p_tk.add_argument("--docker", action="store_true", default=False)
    p_tk.add_argument("--docker-runner", default="unittest")
    p_tk.add_argument("--test-target", action="append", default=[])
    p_tk.add_argument("--allow-test-file-edits", action="store_true", default=False)
    p_tk.add_argument("--actor", default="fde-cli@local")
    p_tk.add_argument("--json", action="store_true", default=False)

    p_pe = sub.add_parser("pack-export", help="原生导出 SoD 门控离线补丁交接包 ZIP 并支持离线双引擎验签")
    p_pe.add_argument("--engagement", required=True)
    p_pe.add_argument("--run-id", required=True)
    p_pe.add_argument("--data-dir", default="")
    p_pe.add_argument("--out", default="", help="输出 ZIP 路径（默认当前目录）")
    p_pe.add_argument("--verify", action="store_true", default=False, help="导出后立即执行离线双引擎验签")
    p_pe.add_argument("--json", action="store_true", default=False)

    p_rw = sub.add_parser("rework", help="原生客户驳回重修准备：作废指定 AC 旧证据并输出驳回原文整改指令")
    p_rw.add_argument("--engagement", required=True)
    p_rw.add_argument("--ac", required=True)
    p_rw.add_argument("--data-dir", default="")
    p_rw.add_argument("--reason", default="")
    p_rw.add_argument("--actor", default="fde-cli@local")
    p_rw.add_argument("--json", action="store_true", default=False)

    p_ep = sub.add_parser("egress-policy", help="查看或设置项目级持久化代码出口策略（默认 strict_local_only）")
    p_ep.add_argument("action", choices=("get", "set"))
    p_ep.add_argument("--engagement", required=True)
    p_ep.add_argument("--data-dir", default="")
    p_ep.add_argument("--policy", default="")
    p_ep.add_argument("--role", default="")
    p_ep.add_argument("--note", default="")
    p_ep.add_argument("--actor", default="fde-cli@local")
    p_ep.add_argument("--json", action="store_true", default=False)

    p_wc = sub.add_parser("workspace-clone", help="生成剥离 .git/凭据/数据库转储/缓存且脱敏 fixtures PII 的洁净工作区副本")
    p_wc.add_argument("--source", required=True, help="源工作区目录")
    p_wc.add_argument("--dest", required=True, help="目标全新/空白目录")
    p_wc.add_argument("--pii-mode", default="redact", choices=("redact", "strip"))
    p_wc.add_argument("--engagement", default="", help="可选绑定 Engagement ID（强制走统一出口守卫）")
    p_wc.add_argument("--data-dir", default="")
    p_wc.add_argument("--json", action="store_true", default=False)

    p_gb = sub.add_parser("gate-branch", help="不可变 Commit SHA 容器化断网非 root 分支门禁（测试冻结+声明式钩子+切服黑窗）")
    p_gb.add_argument("--repo", required=True, help="目标 Git 仓库目录")
    p_gb.add_argument("--base-ref", required=True, help="基准 Commit SHA 或引用")
    p_gb.add_argument("--head-ref", default="HEAD", help="候选 Commit SHA 或引用")
    p_gb.add_argument("--require-sha", action="store_true", default=False, help="严格拒绝非 40 位十六进制 Commit SHA")
    p_gb.add_argument("--allow-dirty", action="store_true", default=False, help="允许工作树存在未提交改动（仍仅从不可变 SHA archive 导出）")
    p_gb.add_argument("--action", default="verify", choices=("verify", "merge", "cutover", "deploy"))
    p_gb.add_argument("--now", default="", help="可选 ISO-8601 评估时刻（用于黑窗验证）")
    p_gb.add_argument("--engagement", default="")
    p_gb.add_argument("--data-dir", default="")
    p_gb.add_argument("--cutover-windows", default="", help="可选切服黑窗 JSON 文件路径")
    p_gb.add_argument("--approved-test-upgrade", default="", help="可选四眼测试升级许可 JSON 文件路径")
    p_gb.add_argument("--verify-config", default="", help="可选 .bandi/verify.json 覆盖文件路径")
    p_gb.add_argument("--receipts-dir", default="", help="可选外部探针回执目录")
    p_gb.add_argument("--no-docker", action="store_true", default=False, help="仅跑 Git/冻结/钩子/黑窗检查（跳过容器测试）")
    p_gb.add_argument("--docker-runner", default="")
    p_gb.add_argument("--test-target", action="append", default=[])
    p_gb.add_argument("--record-evidence", action="store_true", default=False, help="门禁通过后由服务端客观派生 verified_by_runner=true 落盘 Evidence")
    p_gb.add_argument("--ac", action="append", default=[], help="搭配 --record-evidence 关联的 AC ID（可重复）")
    p_gb.add_argument("--evidence-id", default="", help="可选显式 Evidence ID（默认自动派生）")
    p_gb.add_argument("--visibility", default="internal", choices=("internal", "client"), help="落盘 Evidence 可见性（默认 internal）")
    p_gb.add_argument("--actor", default="fde-cli@local")
    p_gb.add_argument("--json", action="store_true", default=False)

    p_fb = sub.add_parser("feedback", help="查看轻量语义层视图或记录/查询运行期三态反馈（严守 R4 禁自动重试）")
    p_fb.add_argument("action", choices=("semantic-view", "record", "list"))
    p_fb.add_argument("--engagement", required=True)
    p_fb.add_argument("--data-dir", default="")
    p_fb.add_argument("--layer", default="")
    p_fb.add_argument("--outcome", default="known_failure")
    p_fb.add_argument("--summary", default="")
    p_fb.add_argument("--source-ref", default="")
    p_fb.add_argument("--interface-id", default="")
    p_fb.add_argument("--ac", default="")
    p_fb.add_argument("--request-auto-retry", action="store_true", default=False)
    p_fb.add_argument("--actor", default="fde-cli@local")
    p_fb.add_argument("--json", action="store_true", default=False)

    p_rz = sub.add_parser("review-zone", help="人审三区隔离（raw_zone/annotation_zone/review_zone）与黄金集回流飞轮")
    p_rz.add_argument("action", choices=("show", "ingest", "annotate", "review", "promote"))
    p_rz.add_argument("--engagement", required=True)
    p_rz.add_argument("--data-dir", default="")
    p_rz.add_argument("--layer", default="model_error")
    p_rz.add_argument("--summary", default="")
    p_rz.add_argument("--feedback-id", default="")
    p_rz.add_argument("--source-ref", default="")
    p_rz.add_argument("--ac", default="")
    p_rz.add_argument("--sample-id", default="")
    p_rz.add_argument("--annotation-id", default="")
    p_rz.add_argument("--review-id", default="")
    p_rz.add_argument("--root-cause", default="")
    p_rz.add_argument("--expected-behavior", default="")
    p_rz.add_argument("--target-path", default=".bandi/candidate-output.json")
    p_rz.add_argument("--assertions-file", default="")
    p_rz.add_argument("--category", default="golden_core")
    p_rz.add_argument("--decision", default="approved")
    p_rz.add_argument("--comment", default="")
    p_rz.add_argument("--actor", default="fde-cli@local")
    p_rz.add_argument("--json", action="store_true", default=False)

    p_as = sub.add_parser("autostart", help="无管理员权限跨平台用户级开机自启与脱离终端看门狗")
    p_as.add_argument("action", choices=("install", "uninstall", "status", "dry-run", "cleanup-legacy"))
    p_as.add_argument("--role", default="console", choices=("console", "portal"))
    p_as.add_argument("--data-dir", default="")
    p_as.add_argument("--host", default="127.0.0.1")
    p_as.add_argument("--port", type=int, default=None)
    p_as.add_argument("--startup-dir", default="")
    p_as.add_argument("--platform", default="")
    p_as.add_argument("--json", action="store_true", default=False)

    p_rd = sub.add_parser("radar", help="拔雷净化版多源只读摸底雷达（零 SQLite 抽样 / zhclean 可选 / 多行业立项 5 件套）")
    p_rd.add_argument("action", choices=("data", "docs", "pack"))
    p_rd.add_argument("--source", default="")
    p_rd.add_argument("--interview", default="")
    p_rd.add_argument("--out", default="")
    p_rd.add_argument("--preset", default="general")
    p_rd.add_argument("--zhclean-exe", default="")
    p_rd.add_argument("--customer", default="客户")
    p_rd.add_argument("--title", default="交付项目")
    p_rd.add_argument("--engagement", default="eng-draft")
    p_rd.add_argument("--industry", default="general")
    p_rd.add_argument("--data-level", default="L2")
    p_rd.add_argument("--data-radar", default="")
    p_rd.add_argument("--docs-radar", default="")
    p_rd.add_argument("--json", action="store_true", default=False)

    p_pc = sub.add_parser("pre-cutover", help="查看或签认项目切服前必答门禁卡")
    p_pc.add_argument("action", choices=("show", "set"))
    p_pc.add_argument("--engagement", required=True)
    p_pc.add_argument("--data-dir", default="")
    p_pc.add_argument("--items-file", default="")
    p_pc.add_argument("--role", default="")
    p_pc.add_argument("--actor", default="fde-cli@local")
    p_pc.add_argument("--json", action="store_true", default=False)

    p_iv = sub.add_parser("init-verifier", help="为目标仓库生成离线非 root 验证镜像 Dockerfile 与 .bandi/verify.json 脚手架")
    p_iv.add_argument("--repo", required=True, help="目标仓库根目录")
    p_iv.add_argument("--image", default="", help="目标 Docker 镜像标签（默认 bandi-verifier:<repo>）")
    p_iv.add_argument("--runner", default="", help="可选显式 runner（pytest/unittest/node_test/npm_test/go_test/cargo_test）")
    p_iv.add_argument("--target", action="append", default=[], help="可选默认测试路径（可重复）")
    p_iv.add_argument("--tmp-env", action="append", default=[], help="安全容器 /tmp 临时目录环境变量 KEY=/tmp/dir（可重复）")
    p_iv.add_argument("--write", action="store_true", default=False, help="实际写入 Dockerfile.bandi-verifier 与 .bandi/verify.json（默认只读预览）")
    p_iv.add_argument("--overwrite", action="store_true", default=False, help="允许覆盖已有脚手架文件")
    p_iv.add_argument("--json", action="store_true", default=False)

    p_portal = sub.add_parser("portal", help="客户门户管理与离线验收包工具（export-review-pack / import-receipt / release / invite 等）")
    p_portal.add_argument("portal_args", nargs=argparse.REMAINDER)
    p_rel = sub.add_parser("release", help="客户门户快照预览与显式发布（preview / publish）")
    p_rel.add_argument("portal_args", nargs=argparse.REMAINDER)
    p_inv = sub.add_parser("invite", help="客户门户邀请签发、列表与撤销（issue / list / revoke）")
    p_inv.add_argument("portal_args", nargs=argparse.REMAINDER)
    p_ev = sub.add_parser("evidence", help="客户门户证据可见性切换（set-visibility）")
    p_ev.add_argument("portal_args", nargs=argparse.REMAINDER)
    p_cr = sub.add_parser("cr", help="变更单管理（list / assess / emergency-lead / post-review / draft-for-client）")
    p_cr.add_argument("portal_args", nargs=argparse.REMAINDER)
    p_glc = sub.add_parser("go-live-code", help="签发离线上线双签一次性核验码（issue）")
    p_glc.add_argument("portal_args", nargs=argparse.REMAINDER)
    p_acc = sub.add_parser("account", help="客户自助续登账号治理（revoke）")
    p_acc.add_argument("portal_args", nargs=argparse.REMAINDER)
    p_pst = sub.add_parser("portal-status", help="查看客户门户已发布快照与签收就绪度")
    p_pst.add_argument("portal_args", nargs=argparse.REMAINDER)

    p_fde = sub.add_parser("fde", help="转发至班底 FDE 交付主干子命令（支持纯安装包运行）")
    p_fde.add_argument("fde_args", nargs=argparse.REMAINDER, help="传给 FDE 主干 CLI 的子命令与参数")

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] in _PORTAL_ADMIN_SUBCOMMANDS:
        from v2.portal import admin_cli as portal_admin_cli

        if raw_argv[0] == "portal":
            return int(portal_admin_cli.main(raw_argv[1:], prog="bandi portal"))
        mapped = ["status", *raw_argv[1:]] if raw_argv[0] == "portal-status" else raw_argv
        return int(portal_admin_cli.main(mapped, prog="bandi"))

    if raw_argv and raw_argv[0] == "fde":
        repo_root = _detect_repo_root()
        if repo_root is not None and (repo_root / "scripts" / "fde.py").is_file():
            scripts_dir = str(repo_root / "scripts")
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            import fde as fde_cli_mod

            return int(fde_cli_mod.main(raw_argv[1:]))
        from v2.fde import cli_main as fde_pkg_cli_mod

        return int(fde_pkg_cli_mod.main(raw_argv[1:]))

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
    if args.command == "golden":
        return _cmd_golden(args)
    if args.command == "shadow-diff":
        return _cmd_shadow_diff(args)
    if args.command == "apply-pack":
        return _cmd_apply_pack(args)
    if args.command in ("harness", "init-noncode-suite", "next", "deliver", "takeover", "pack-export", "rework"):
        from v2 import bandi_cli_harness

        handlers = {
            "harness": bandi_cli_harness.cmd_harness,
            "init-noncode-suite": bandi_cli_harness.cmd_init_noncode_suite,
            "next": bandi_cli_harness.cmd_next,
            "deliver": bandi_cli_harness.cmd_deliver,
            "takeover": bandi_cli_harness.cmd_takeover,
            "pack-export": bandi_cli_harness.cmd_pack_export,
            "rework": bandi_cli_harness.cmd_rework,
        }
        return handlers[args.command](args, _default_data_dir)
    if args.command in ("egress-policy", "workspace-clone", "gate-branch"):
        from v2 import bandi_cli_layer2

        l2_handlers = {
            "egress-policy": bandi_cli_layer2.cmd_egress_policy,
            "workspace-clone": bandi_cli_layer2.cmd_workspace_clone,
            "gate-branch": bandi_cli_layer2.cmd_gate_branch,
        }
        return l2_handlers[args.command](args, _default_data_dir)
    if args.command in ("feedback", "review-zone", "autostart", "radar", "pre-cutover", "init-verifier"):
        from v2 import bandi_cli_layer3

        l3_handlers = {
            "feedback": bandi_cli_layer3.cmd_feedback,
            "review-zone": bandi_cli_layer3.cmd_review_zone,
            "autostart": bandi_cli_layer3.cmd_autostart,
            "radar": bandi_cli_layer3.cmd_radar,
            "pre-cutover": bandi_cli_layer3.cmd_pre_cutover,
            "init-verifier": bandi_cli_layer3.cmd_init_verifier,
        }
        return l3_handlers[args.command](args, _default_data_dir)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
