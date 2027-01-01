"""包内统一 FDE + Client Portal 独立运行入口（v4.3.0 · 源码仓与非可编辑 wheel 单一真相源）。

同时供 `scripts/fde_server.py` 与 `python -m v2.fde.server_entry` / `bandi up` 复用，消除双入口漂移：
- 单实例文件锁（`InstanceLock`，file 后端防同目录双开，PG/SQLite HA 与 `--portal-only` 自动放行）；
- 统一端口安全校验（`http_app.validate_port`，拒绝 18080/18085 M1 保留端口）；
- 默认回环绑定 + 一次性 15 分钟 `?bootstrap=` 安全登录链接；
- 显式解析静态前端目录（`BANDI_UI_DIST` / `BANDI_PORTAL_DIST` / `BANDI_REPO_ROOT` → 源码仓默认），
  非可编辑安装缺失前端产物时给出明确可操作提示而不静默误导；
- 退出时严格执行 `app.shutdown_worker_runtime()` 优雅回收后台线程。
"""

from __future__ import annotations

import argparse
import atexit
import io
import os
from pathlib import Path
import sys
import webbrowser
from typing import Any, Sequence

DATA_DIR_ENV = "BANDI_DATA_DIR"
ALLOW_CONTAINER_BIND_ENV = "BANDI_ALLOW_CONTAINER_BIND"
UI_DIST_ENV = "BANDI_UI_DIST"
PORTAL_DIST_ENV = "BANDI_PORTAL_DIST"
REPO_ROOT_ENV = "BANDI_REPO_ROOT"
CONSOLE_LOCK_NAME = "console.lock"
PORTAL_LOCK_NAME = "portal.lock"


def _force_utf8_stdout() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            continue
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding in ("utf8", "utf_8"):
            continue
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            continue
        try:
            wrapper = io.TextIOWrapper(
                buffer, encoding="utf-8", errors="replace", line_buffering=True
            )
        except (ValueError, OSError):  # pragma: no cover - 极端环境兜底
            continue
        setattr(sys, stream_name, wrapper)


def resolve_static_asset_dirs(
    *,
    env: dict[str, str] | os._Environ[str] | None = None,
    default_repo_root: Path | None = None,
) -> dict[str, Path]:
    """解析 `repo_root`、`fde_ui_dist` 与 `portal_dist`（兼容源码仓与非可编辑 wheel 安装）。"""
    environ = os.environ if env is None else env
    env_repo = str(environ.get(REPO_ROOT_ENV) or "").strip()
    if env_repo:
        repo_root = Path(env_repo).resolve()
    elif default_repo_root is not None:
        repo_root = Path(default_repo_root).resolve()
    else:
        repo_root = Path(__file__).resolve().parents[2]

    env_ui = str(environ.get(UI_DIST_ENV) or "").strip()
    ui_dist = Path(env_ui).resolve() if env_ui else (repo_root / "fde-ui" / "dist")
    env_portal = str(environ.get(PORTAL_DIST_ENV) or "").strip()
    portal_dist = Path(env_portal).resolve() if env_portal else (repo_root / "fde-portal" / "dist")
    return {
        "repo_root": repo_root,
        "fde_ui_dist": ui_dist,
        "portal_dist": portal_dist,
    }


def build_parser(*, prog: str = "python -m v2.fde.server_entry") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="班底 FDE 独立服务（零前 FDE 1.0 遗留依赖；支持内部工作台与客户 portal-only 双监听）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="监听端口（缺省 18086；18080/18085 为 M1 保留端口严禁使用）",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="监听地址（默认仅回环 127.0.0.1；容器内设 BANDI_ALLOW_CONTAINER_BIND=1 可绑 0.0.0.0）",
    )
    parser.add_argument(
        "--data-dir",
        default="",
        help=f"数据目录（缺省取环境变量 {DATA_DIR_ENV}，再缺省 <仓根>/var 或 ~/.bandi/var）",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="不自动打开浏览器",
    )
    parser.add_argument(
        "--portal-only",
        action="store_true",
        help="客户门户专用监听：仅暴露 /portal/ 与 /api/portal/*，其余路径一律 404",
    )
    parser.add_argument(
        "--allow-portal-non-loopback",
        action="store_true",
        help="独立非回环门户暴露开关（仅对 --portal-only 生效；须配齐 TLS/Secure Cookie/Host/Origin 安全前提）",
    )
    parser.add_argument(
        "--legacy-http",
        action="store_true",
        help="回退使用纯标准库 http.server 线程服务器（默认使用现代 ASGI Uvicorn 运行时）",
    )
    parser.add_argument(
        "--allow-multi-replica",
        action="store_true",
        help="允许同数据目录多副本并行运行（BANDI_STORAGE_BACKEND=postgres 或 --portal-only 默认自动放行）",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "python -m v2.fde.server_entry",
    default_repo_root: Path | None = None,
    webbrowser_mod: Any = None,
    atexit_mod: Any = None,
) -> int:
    _force_utf8_stdout()
    wb = webbrowser if webbrowser_mod is None else webbrowser_mod
    ae = atexit if atexit_mod is None else atexit_mod
    parser = build_parser(prog=prog)
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    portal_only = bool(args.portal_only)

    from v2.console.http_runtime import install_graceful_signal_handlers
    from v2.console.single_instance import InstanceLock, InstanceLocked
    from v2.fde import http_app as fde_http_app

    port = fde_http_app.DEFAULT_PORT if args.port is None else args.port
    try:
        port = fde_http_app.validate_port(port)
    except ValueError as exc:
        print(f"端口不对：{exc}", file=sys.stderr)
        return 1

    assets = resolve_static_asset_dirs(default_repo_root=default_repo_root)
    data_dir_raw = str(args.data_dir or "").strip() or os.environ.get(DATA_DIR_ENV, "").strip()
    if data_dir_raw:
        data_dir = Path(data_dir_raw).resolve()
    elif default_repo_root is not None:
        data_dir = Path(fde_http_app.DEFAULT_DATA_DIR).resolve()
    elif (assets["repo_root"] / "pyproject.toml").is_file():
        data_dir = (assets["repo_root"] / "var").resolve()
    else:
        data_dir = (Path.home() / ".bandi" / "var").resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    from v2.portal import exposure_guard as portal_exposure_guard

    allow_container_bind = str(os.environ.get(ALLOW_CONTAINER_BIND_ENV, "")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    allow_portal_non_loopback_flag = bool(getattr(args, "allow_portal_non_loopback", False))
    allow_portal_non_loopback_env = str(
        os.environ.get(portal_exposure_guard.PORTAL_ALLOW_NON_LOOPBACK_ENV, "")
    ).strip().lower() in ("1", "true", "yes", "on")
    is_loopback_host = portal_exposure_guard.is_loopback_host(args.host)
    exposure_check: dict[str, Any] | None = None

    if not portal_only:
        if allow_portal_non_loopback_flag:
            print("起不来：--allow-portal-non-loopback 仅允许与 --portal-only 配合使用，禁止放宽内部工作台。", file=sys.stderr)
            return 1
        if not is_loopback_host and not allow_container_bind:
            print(f"起不来：FDE 内部工作台仅允许绑定回环地址，收到：{args.host!r}", file=sys.stderr)
            return 1
    else:
        # C4-F1：任何非回环 --portal-only 绑定均无条件经独立暴露守卫校验，BANDI_ALLOW_CONTAINER_BIND 不可短路绕过
        if (not is_loopback_host) or allow_portal_non_loopback_flag or allow_portal_non_loopback_env:
            exposure_check = portal_exposure_guard.validate_portal_exposure_config(
                args.host,
                portal_only=True,
                allow_portal_non_loopback_flag=allow_portal_non_loopback_flag,
            )
            if not exposure_check["ok"]:
                print("起不来：--portal-only 非回环安全暴露门禁未通过：", file=sys.stderr)
                for err_line in exposure_check["errors"]:
                    print(f"  - {err_line}", file=sys.stderr)
                return 1

    native_tls_cert = str((exposure_check or {}).get("certfile") or "")
    native_tls_key = str((exposure_check or {}).get("keyfile") or "")
    portal_non_loopback_active = bool(
        portal_only and ((not is_loopback_host) or allow_portal_non_loopback_flag or allow_portal_non_loopback_env)
    )
    allow_non_loopback_bind = bool(
        (not portal_only and allow_container_bind)
        or (portal_only and exposure_check is not None and exposure_check.get("ok"))
    )

    storage_backend = os.environ.get("BANDI_STORAGE_BACKEND", "file").strip().lower()
    allow_multi_replica = (
        bool(args.allow_multi_replica)
        or portal_only
        or storage_backend in ("postgres", "sqlite_ha")
    )
    if not allow_multi_replica:
        lock_name = PORTAL_LOCK_NAME if portal_only else CONSOLE_LOCK_NAME
        instance_lock = InstanceLock(data_dir / "console" / lock_name)
        try:
            instance_lock.acquire()
        except InstanceLocked as exc:
            label = "门户监听（portal-only）" if portal_only else "FDE 工作台"
            print(f"{label}已在跑：{exc}", file=sys.stderr)
            return 1
        ae.register(instance_lock.release)

    if portal_only and not (assets["portal_dist"] / "index.html").is_file():
        print(
            f"[bandi] 提示：未在 {assets['portal_dist']} 检测到客户门户构建产物（纯 API 仍可用；如需门户界面请设置 {PORTAL_DIST_ENV} 或 {REPO_ROOT_ENV}）。",
            file=sys.stderr,
        )
    elif not portal_only and not (assets["fde_ui_dist"] / "index.html").is_file():
        print(
            f"[bandi] 提示：未在 {assets['fde_ui_dist']} 检测到工作台构建产物（纯 API 仍可用；如需工作台界面请先运行安装脚本或设置 {UI_DIST_ENV} / {REPO_ROOT_ENV}）。",
            file=sys.stderr,
        )

    app = fde_http_app.FdeApp(
        data_dir=data_dir,
        require_read_auth=not portal_only,
        fde_ui_dist=assets["fde_ui_dist"],
        repo_root=assets["repo_root"],
    )

    # 默认启用现代 Python ASGI 运行时（FastAPI + Uvicorn：支持流式上传/GZip/真 SSE/OpenAPI 3.1）
    if not args.legacy_http:
        try:
            import uvicorn
            from v2.fde import asgi_app as fde_asgi_app
            from v2.fde import browser_auth as fde_browser_auth
        except ImportError as exc:
            print(f"现代 ASGI 依赖未就绪（{exc}），自动回退标准库运行时。", file=sys.stderr)
        else:
            asgi = fde_asgi_app.create_asgi_app(
                app,
                portal_only=portal_only,
                portal_non_loopback=portal_non_loopback_active,
            )
            scheme = "https" if (native_tls_cert and native_tls_key) else "http"
            base_url = f"{scheme}://{args.host}:{port}/"
            open_url = base_url + ("portal/" if portal_only else "fde/")
            if portal_only:
                print(f"班底客户门户（ASGI portal-only 运行时）已启动： {open_url}", flush=True)
                print("  仅暴露 /portal/ 与 /api/portal/*（含流式 multipart 上传）；其余路径一律 404。", flush=True)
            else:
                from v2.bandi_cli import BANDI_DISPLAY_VERSION

                print(f"班底 FDE 工作台（v{BANDI_DISPLAY_VERSION} 现代 ASGI 运行时）已启动： {open_url}", flush=True)
                print("  已启用 HttpOnly 会话 Cookie + CSRF / OIDC PKCE / X-Console-Token / 实时 SSE / OpenAPI 3.1。", flush=True)
                if is_loopback_host:
                    boot_tok = fde_browser_auth.issue_loopback_bootstrap_token(data_dir)
                    open_url = f"{base_url}fde/?bootstrap={boot_tok}"
                    print(f"  本机一键安全登录链接（15 分钟单次有效）： {open_url}", flush=True)
            print("  Ctrl-C 停。", flush=True)
            if not args.no_open:
                try:
                    wb.open(open_url)
                except Exception as exc:  # noqa: BLE001
                    print(f"  （浏览器未打开：{type(exc).__name__} —— 请手工打开 {open_url}）")
            try:
                uv_kwargs: dict[str, Any] = {
                    "host": args.host,
                    "port": port,
                    "log_level": "warning",
                    "access_log": False,
                    "proxy_headers": False,
                    "timeout_graceful_shutdown": 10,
                }
                if native_tls_cert and native_tls_key:
                    uv_kwargs["ssl_certfile"] = native_tls_cert
                    uv_kwargs["ssl_keyfile"] = native_tls_key
                uvicorn.run(asgi, **uv_kwargs)
            except KeyboardInterrupt:
                pass
            finally:
                if hasattr(app, "shutdown_worker_runtime"):
                    app.shutdown_worker_runtime()
            return 0

    try:
        server_kwargs: dict[str, Any] = {
            "host": args.host,
            "port": port,
            "portal_only": portal_only,
        }
        if allow_non_loopback_bind:
            server_kwargs["allow_non_loopback"] = True
        if portal_non_loopback_active:
            server_kwargs["portal_non_loopback"] = True
        httpd = fde_http_app.make_fde_server(app, **server_kwargs)
        if native_tls_cert and native_tls_key:
            import ssl as _ssl

            tls_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
            tls_ctx.minimum_version = _ssl.TLSVersion.TLSv1_2
            tls_ctx.load_cert_chain(certfile=native_tls_cert, keyfile=native_tls_key)
            # do_handshake_on_connect=False：避免主接收线程被慢速 TLS 握手阻塞，由工作线程带超时完成握手
            httpd.socket = tls_ctx.wrap_socket(
                httpd.socket,
                server_side=True,
                do_handshake_on_connect=False,
            )
    except ValueError as exc:
        print(f"起不来：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"端口 {port} 起不来（可能已被占用）：{exc}", file=sys.stderr)
        return 1

    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    legacy_scheme = "https" if (native_tls_cert and native_tls_key) else "http"
    base_url = f"{legacy_scheme}://{bound_host}:{bound_port}/"
    url = base_url + ("portal/" if portal_only else "fde/")
    if portal_only:
        print(f"班底客户门户（portal-only 独立运行时）已启动： {url}", flush=True)
        print("  仅暴露 /portal/ 与 /api/portal/*；其余路径一律 404。", flush=True)
    else:
        print(f"班底 FDE 独立工作台已启动： {url}", flush=True)
        print("  内部读/写接口已启用 X-Console-Token / 命名操作员 RBAC / OIDC SSO 鉴权。", flush=True)
    print("  Ctrl-C 停。", flush=True)

    if not args.no_open:
        try:
            wb.open(url)
        except Exception as exc:  # noqa: BLE001 - 无头环境打不开浏览器不阻断服务
            print(f"  （浏览器未打开：{type(exc).__name__} —— 请手工打开 {url}）")

    install_graceful_signal_handlers(httpd)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        if hasattr(httpd, "begin_drain"):
            httpd.begin_drain()
        if hasattr(httpd, "wait_for_drain"):
            httpd.wait_for_drain()
        print("\n门户监听已停止。" if portal_only else "\nFDE 独立工作台已停止。")
    finally:
        httpd.server_close()
        if hasattr(app, "shutdown_worker_runtime"):
            app.shutdown_worker_runtime()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
