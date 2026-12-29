"""包内独立 ASGI 服务启动入口（v4.3.0 · 支持脱离 scripts/ 非可编辑安装运行 `bandi up`）。"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import webbrowser
from typing import Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m v2.fde.server_entry", description="Bandi FDE 独立 ASGI 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18086)
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--no-open", action="store_true", default=False)
    parser.add_argument("--portal-only", action="store_true", default=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    host = str(args.host or "127.0.0.1").strip()
    if host not in ("127.0.0.1", "localhost", "::1") and str(os.environ.get("BANDI_ALLOW_CONTAINER_BIND") or "").strip().lower() not in ("1", "true", "yes", "on"):
        print(f"[bandi] 安全拒绑非回环地址 {host}（如需容器绑定请显式设置 BANDI_ALLOW_CONTAINER_BIND=1）", file=sys.stderr)
        return 2
    port = int(args.port or 18086)
    if port in (18080, 18085):
        print(f"[bandi] 端口 {port} 为 M1 保留端口，拒绝监听。", file=sys.stderr)
        return 2
    data_dir = Path(args.data_dir or os.environ.get("BANDI_DATA_DIR") or (Path.home() / ".bandi" / "var")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    import uvicorn
    from v2.fde import asgi_app, http_app

    app_state = http_app.FdeApp(data_dir=data_dir)
    asgi = asgi_app.create_asgi_app(app_state, portal_only=bool(args.portal_only))
    if not args.no_open:
        url = f"http://{host}:{port}/portal/" if args.portal_only else f"http://{host}:{port}/"
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001 - 无桌面环境打开浏览器失败不阻断服务
            print(f"[bandi] 自动打开浏览器跳过：{exc}", file=sys.stderr)
    uvicorn.run(asgi, host=host, port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
