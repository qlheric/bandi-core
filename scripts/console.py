r"""起本地控制台（浏览器版）—— **一条命令**。

```bash
python scripts\console.py                 # 起服务 + 自动打开浏览器
python scripts\console.py --no-open       # 只起服务，不开浏览器
python scripts\console.py --port 18087    # 换端口（18080 / 18085 是 M1 的，不许用）
```

**为什么是浏览器版而不是 Tauri**（TASK-042 / T16a）：
本机**没有 Rust / cargo**（Tauri 要另装工具链）⇒ 先做零安装的浏览器版 MVP，
Tauri 作为后续可选壳（**数据层不变，只是换壳**）。

**安全口径**：

* **只绑 `127.0.0.1`** —— 别的机器访问不到（控制台里有全局视图，不该暴露到网上）；
* **缺省端口 18086** —— **严禁** 18080 / 18085（那是 M1 的端口，占了会直接把 M1 顶掉）；
* **不显示任何凭据** —— 页面只显示 M1 地址与数据来源。

**M1 地址**：环境变量 `M1_BASE_URL` 优先，缺省 `http://127.0.0.1:18085`。
"""

from __future__ import annotations

import argparse
import atexit
import io
import os
import sys
import webbrowser
from pathlib import Path

#: 仓根（本文件在 `<仓根>/scripts/` 下 ⇒ 上一级）。
REPO_ROOT = Path(__file__).resolve().parents[1]

#: M1 地址的环境变量名（与 `v2.touch.config` 同一口径）。
M1_BASE_URL_ENV = "M1_BASE_URL"


def _force_utf8_stdout() -> None:
    """把 stdout/stderr 换成 **UTF-8**（Windows 终端默认 GBK ⇒ 汉字会崩）。

    **已经是 UTF-8 的流一律不动** —— pytest 的捕获流就是 UTF-8，
    换掉它反而会把 pytest 的临时文件关掉。
    """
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
    """把仓根塞进 `sys.path`（直接 `python scripts/console.py` 时用）。"""
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def build_parser() -> argparse.ArgumentParser:
    """造参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="console.py",
        description="本地控制台（浏览器版，零安装）：run 列表 → 详情 → 账链校验",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="监听端口（缺省 18086；**18080 / 18085 是 M1 的，不许用**）",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="监听地址（**只允许回环**；缺省 127.0.0.1）",
    )
    parser.add_argument(
        "--m1-base-url",
        default="",
        help=f"M1 地址（缺省取环境变量 {M1_BASE_URL_ENV}，再缺省 http://127.0.0.1:18085）",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="**不自动打开浏览器**",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """入口 ⇒ 返回退出码（0 = 正常停）。"""
    _force_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)

    _ensure_repo_on_path()
    from v2.console import server as console_server

    port = console_server.DEFAULT_PORT if args.port is None else args.port
    m1_base_url = (
        args.m1_base_url
        or os.environ.get(M1_BASE_URL_ENV, "").strip()
        or console_server.DEFAULT_M1_BASE_URL
    )

    try:
        port = console_server.validate_port(port)
    except ValueError as exc:
        print(f"端口不对：{exc}", file=sys.stderr)
        return 1

    # 审批放行后的“跑活”与飞书同一个 worker（headless）；控制台不再只推进状态
    try:
        from v2.console.worker import make_approval_worker

        approval_worker = make_approval_worker()
    except Exception as exc:  # noqa: BLE001 - 建不出 worker 也不许起不来
        logging.getLogger("v2.console").warning("建审批 worker 失败（审批只推进状态）：%s", exc)
        approval_worker = None
    from v2.console.single_instance import InstanceLock, InstanceLocked

    instance_lock = InstanceLock(
        console_server.DEFAULT_DATA_DIR / "console" / "console.lock"
    )
    try:
        instance_lock.acquire()
    except InstanceLocked as exc:
        print(f"控制台已在跑：{exc}", file=sys.stderr)
        return 1
    atexit.register(instance_lock.release)

    app = console_server.ConsoleApp(
        m1_base_url=m1_base_url, approval_worker=approval_worker
    )

    try:
        httpd = console_server.make_server(app, host=args.host, port=port)
    except ValueError as exc:
        print(f"起不来：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"端口 {port} 起不来（可能已被占用）：{exc}", file=sys.stderr)
        return 1

    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"本地控制台已启动： {url}")
    print(f"  M1 地址：{m1_base_url}（页面只显示地址，**不显示任何凭据**）")
    print(f"  兜底数据源：{app.chain_log}")
    print("  Ctrl-C 停。")

    # Orca watcher 跟着控制台常驻：控制台 watchdog 自愈时它一起重建。
    # 置 BANDI_ORCA_WATCH=0 可显式关闭。
    if os.environ.get("BANDI_ORCA_WATCH", "1") != "0":
        try:
            from v2.console.orca_watch import start_watcher

            interval = os.environ.get("BANDI_ORCA_WATCH_INTERVAL")
            start_watcher(
                console_base=url.rstrip("/"),
                data_dir=app.data_dir,
                interval_s=float(interval) if interval else None,
            )
            print("  Orca watcher：已挂到控制台进程")
        except Exception as exc:  # noqa: BLE001 - watcher 起不来不许拖垮控制台
            print(f"  Orca watcher 未启动（不挡控制台）：{type(exc).__name__}: {exc}")

    if not args.no_open:
        # 浏览器打不开**不许**让控制台挂掉（无头环境很常见）⇒ 只警告。
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001 - 打不开浏览器不是致命错
            print(f"  （浏览器没打开：{type(exc).__name__} —— 自己把上面的地址粘进浏览器）")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n控制台停了。")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

