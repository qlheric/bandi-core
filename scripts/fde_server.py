#!/usr/bin/env python
r"""班底 FDE + Client Portal 独立运行入口（v1.11.0 · 零旧控制台/飞书/M1 依赖）。

```bash
python scripts\fde_server.py                                 # 启动内部 FDE 工作台（127.0.0.1:18086/fde/）
python scripts\fde_server.py --no-open                       # 后台/容器启动，不弹浏览器
python scripts\fde_server.py --portal-only --port 18087      # 客户门户专用监听（物理双监听隔离）
```
"""

from __future__ import annotations

import argparse
import atexit
import io
import os
from pathlib import Path
import sys
import webbrowser
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR_ENV = "BANDI_DATA_DIR"
ALLOW_CONTAINER_BIND_ENV = "BANDI_ALLOW_CONTAINER_BIND"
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


def _ensure_repo_on_path() -> None:
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_server.py",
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
        help=f"数据目录（缺省取环境变量 {DATA_DIR_ENV}，再缺省 <仓根>/var）",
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


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    portal_only = bool(args.portal_only)

    _ensure_repo_on_path()
    from v2.console.http_runtime import install_graceful_signal_handlers
    from v2.console.single_instance import InstanceLock, InstanceLocked
    from v2.fde import http_app as fde_http_app

    port = fde_http_app.DEFAULT_PORT if args.port is None else args.port
    try:
        port = fde_http_app.validate_port(port)
    except ValueError as exc:
        print(f"端口不对：{exc}", file=sys.stderr)
        return 1

    data_dir_raw = str(args.data_dir or "").strip() or os.environ.get(DATA_DIR_ENV, "").strip()
    data_dir = Path(data_dir_raw) if data_dir_raw else fde_http_app.DEFAULT_DATA_DIR
    allow_container_bind = os.environ.get(ALLOW_CONTAINER_BIND_ENV, "").strip() == "1"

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
        atexit.register(instance_lock.release)

    app = fde_http_app.FdeApp(
        data_dir=data_dir,
        require_read_auth=not portal_only,
    )
    is_loopback_host = args.host in ("127.0.0.1", "localhost", "::1")
    if not is_loopback_host and not allow_container_bind:
        print(f"起不来：FDE 服务仅允许绑定回环地址，收到：{args.host!r}", file=sys.stderr)
        return 1

    # 默认启用现代 Python ASGI 运行时（FastAPI + Uvicorn：支持流式上传/GZip/真 SSE/OpenAPI 3.1）
    if not args.legacy_http:
        try:
            import uvicorn
            from v2.fde import asgi_app as fde_asgi_app
            from v2.fde import browser_auth as fde_browser_auth
        except ImportError as exc:
            print(f"现代 ASGI 依赖未就绪（{exc}），自动回退标准库运行时。", file=sys.stderr)
        else:
            asgi = fde_asgi_app.create_asgi_app(app, portal_only=portal_only)
            base_url = f"http://{args.host}:{port}/"
            open_url = base_url + ("portal/" if portal_only else "fde/")
            if portal_only:
                print(f"班底客户门户（ASGI portal-only 运行时）已启动： {open_url}")
                print("  仅暴露 /portal/ 与 /api/portal/*（含流式 multipart 上传）；其余路径一律 404。")
            else:
                print(f"班底 FDE 工作台（v2.4 现代 ASGI 运行时）已启动： {open_url}")
                print("  已启用 HttpOnly 会话 Cookie + CSRF / OIDC PKCE / X-Console-Token / 实时 SSE / OpenAPI 3.1。")
                if is_loopback_host:
                    boot_tok = fde_browser_auth.issue_loopback_bootstrap_token(data_dir)
                    open_url = f"{base_url}fde/?bootstrap={boot_tok}"
                    print(f"  本机一键安全登录链接（15 分钟单次有效）： {open_url}")
            print("  Ctrl-C 停。")
            if not args.no_open:
                try:
                    webbrowser.open(open_url)
                except Exception as exc:  # noqa: BLE001
                    print(f"  （浏览器未打开：{type(exc).__name__} —— 请手工打开 {open_url}）")
            try:
                uvicorn.run(
                    asgi,
                    host=args.host,
                    port=port,
                    log_level="warning",
                    access_log=False,
                    timeout_graceful_shutdown=10,
                )
            except KeyboardInterrupt:
                pass
            finally:
                app.shutdown_worker_runtime()
            return 0

    try:
        server_kwargs: dict[str, Any] = {
            "host": args.host,
            "port": port,
            "portal_only": portal_only,
        }
        if allow_container_bind:
            server_kwargs["allow_non_loopback"] = True
        httpd = fde_http_app.make_fde_server(app, **server_kwargs)
    except ValueError as exc:
        print(f"起不来：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"端口 {port} 起不来（可能已被占用）：{exc}", file=sys.stderr)
        return 1

    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    base_url = f"http://{bound_host}:{bound_port}/"
    url = base_url + ("portal/" if portal_only else "fde/")
    if portal_only:
        print(f"班底客户门户（portal-only 独立运行时）已启动： {url}")
        print("  仅暴露 /portal/ 与 /api/portal/*；其余路径一律 404。")
    else:
        print(f"班底 FDE 独立工作台已启动： {url}")
        print("  内部读/写接口已启用 X-Console-Token / 命名操作员 RBAC / OIDC SSO 鉴权。")
    print("  Ctrl-C 停。")

    if not args.no_open:
        try:
            webbrowser.open(url)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
