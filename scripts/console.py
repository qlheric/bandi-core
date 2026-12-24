r"""起本地控制台（浏览器版）—— **一条命令**。

```bash
python scripts\console.py                 # 起服务 + 自动打开浏览器
python scripts\console.py --no-open       # 只起服务，不开浏览器
python scripts\console.py --port 18087    # 换端口（18080 / 18085 是 M1 的，不许用）
python scripts\console.py --portal-only --port 18087   # TASK-070：客户门户专用监听
```

**为什么是浏览器版而不是 Tauri**（TASK-042 / T16a）：
本机**没有 Rust / cargo**（Tauri 要另装工具链）⇒ 先做零安装的浏览器版 MVP，
Tauri 作为后续可选壳（**数据层不变，只是换壳**）。

**安全口径**：

* **只绑 `127.0.0.1`** —— 别的机器访问不到（控制台里有全局视图，不该暴露到网上）；
* **缺省端口 18086** —— **严禁** 18080 / 18085（那是 M1 的端口，占了会直接把 M1 顶掉）；
* **不显示任何凭据** —— 页面只显示 M1 地址与数据来源。

**portal-only（TASK-070）**：`--portal-only` 起一个**只暴露 `/portal/` 与 `/api/portal/*`** 的监听，
其余路径（含内部 GET / 写接口，即使带内部 token）一律 404 —— 这是客户反向代理**唯一**应指向的监听。
* 用独立实例锁 `console/portal.lock` ⇒ 与内部控制台（`console/console.lock`）同 data_dir 可共存；
* 不启动内部审批 worker、不启动 Orca watcher；
* TASK-083：默认模式内部只读 GET `/api/*` 也要求写 token（`require_read_auth=True`）；
  portal-only 监听不启用内部读闸（且非门户路径一律 404）。

**M1 地址**：环境变量 `M1_BASE_URL` 优先，缺省 `http://127.0.0.1:18085`。
"""

from __future__ import annotations

import argparse
import atexit
import io
import logging
import os
import sys
import webbrowser
from pathlib import Path

#: 仓根（本文件在 `<仓根>/scripts/` 下 ⇒ 上一级）。
REPO_ROOT = Path(__file__).resolve().parents[1]

#: M1 地址的环境变量名（与 `v2.touch.config` 同一口径）。
M1_BASE_URL_ENV = "M1_BASE_URL"
#: 数据目录环境变量（容器部署可覆盖默认 `<仓根>/var`）。
DATA_DIR_ENV = "BANDI_DATA_DIR"
#: 容器内显式允许绑定 0.0.0.0 的开关（仅在受控宿主机端口映射下开启）。
ALLOW_CONTAINER_BIND_ENV = "BANDI_ALLOW_CONTAINER_BIND"

#: 实例锁文件名（相对 `<data_dir>/console/`）：内部控制台与 portal-only 各用一把，互不互斥。
CONSOLE_LOCK_NAME = "console.lock"
PORTAL_LOCK_NAME = "portal.lock"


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
        "--data-dir",
        default="",
        help=f"数据目录（缺省取环境变量 {DATA_DIR_ENV}，再缺省 <仓根>/var）",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="**不自动打开浏览器**",
    )
    parser.add_argument(
        "--portal-only",
        action="store_true",
        help=(
            "客户门户专用监听：只暴露 /portal/ 与 /api/portal/*，其余路径一律 404"
            "（客户反向代理只许指向它）；缺省仍是内部控制台"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """入口 ⇒ 返回退出码（0 = 正常停）。"""
    _force_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    portal_only = bool(args.portal_only)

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

    # 审批放行后的“跑活”与飞书同一个 worker（headless）；控制台不再只推进状态。
    # portal-only 不暴露内部审批接口 ⇒ 不建审批 worker。
    approval_worker = None
    if not portal_only:
        try:
            from v2.console.worker import make_approval_worker

            approval_worker = make_approval_worker()
        except Exception as exc:  # noqa: BLE001 - 建不出 worker 也不许起不来
            logging.getLogger("v2.console").warning("建审批 worker 失败（审批只推进状态）：%s", exc)
            approval_worker = None
    from v2.console.single_instance import InstanceLock, InstanceLocked

    # 锁文件：portal-only 用独立的 portal.lock ⇒ 与内部控制台同 data_dir 共存不互斥。
    data_dir_raw = str(args.data_dir or "").strip() or os.environ.get(DATA_DIR_ENV, "").strip()
    data_dir = Path(data_dir_raw) if data_dir_raw else console_server.DEFAULT_DATA_DIR
    allow_container_bind = os.environ.get(ALLOW_CONTAINER_BIND_ENV, "").strip() == "1"

    lock_name = PORTAL_LOCK_NAME if portal_only else CONSOLE_LOCK_NAME
    instance_lock = InstanceLock(data_dir / "console" / lock_name)
    try:
        instance_lock.acquire()
    except InstanceLocked as exc:
        label = "门户监听（portal-only）" if portal_only else "控制台"
        print(f"{label}已在跑：{exc}", file=sys.stderr)
        return 1
    atexit.register(instance_lock.release)

    app = console_server.ConsoleApp(
        m1_base_url=m1_base_url,
        data_dir=data_dir,
        approval_worker=approval_worker,
        # TASK-083：默认内部模式要求内部读 token；portal-only 客户面不启用内部读闸。
        require_read_auth=not portal_only,
    )

    try:
        server_kwargs: dict[str, Any] = {
            "host": args.host,
            "port": port,
            "portal_only": portal_only,
        }
        if allow_container_bind:
            server_kwargs["allow_non_loopback"] = True
        httpd = console_server.make_server(app, **server_kwargs)
    except ValueError as exc:
        print(f"起不来：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"端口 {port} 起不来（可能已被占用）：{exc}", file=sys.stderr)
        return 1

    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    base_url = f"http://{bound_host}:{bound_port}/"
    if portal_only:
        url = base_url + "portal/"
        print(f"客户门户（portal-only）已启动： {url}")
        print("  仅暴露 /portal/ 与 /api/portal/*；其余路径（含内部 API）一律 404。")
        print("  内部控制台请另起默认模式；客户反向代理只许指向本监听。")
    else:
        url = base_url
        print(f"本地控制台已启动： {url}")
        print(f"  M1 地址：{m1_base_url}（页面只显示地址，**不显示任何凭据**）")
        print("  内部读接口已要求写 token（浏览器首次会提示输入）。")
        print(f"  兜底数据源：{app.chain_log}")
    print("  Ctrl-C 停。")

    # Orca watcher 跟着控制台常驻：控制台 watchdog 自愈时它一起重建。
    # 置 BANDI_ORCA_WATCH=0 可显式关闭。portal-only 不起（它打内部 API，在这里只会 404 添噪）。
    if not portal_only and os.environ.get("BANDI_ORCA_WATCH", "1") != "0":
        try:
            from v2.console.orca_watch import start_watcher

            interval = os.environ.get("BANDI_ORCA_WATCH_INTERVAL")
            start_watcher(
                console_base=base_url.rstrip("/"),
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

    from v2.console.http_runtime import install_graceful_signal_handlers

    install_graceful_signal_handlers(httpd)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        if hasattr(httpd, "begin_drain"):
            httpd.begin_drain()
        if hasattr(httpd, "wait_for_drain"):
            httpd.wait_for_drain()
        print("\n门户监听停了。" if portal_only else "\n控制台停了。")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

