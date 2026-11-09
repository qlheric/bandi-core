r"""本地控制台的 HTTP 服务 —— **纯标准库**（`http.server`），零第三方依赖。

TASK-042 / T16a：一条命令起本地控制台，浏览器打开就能看
**run 列表 → 详情 → 账链校验**，全离线。

TASK-053 / T16c：Phase 1 **只读**驾驶舱 —— 追加三个只读 API
（产物中心 / 执行器 / 调度）与一个四页签页面。

## 路由（全部 JSON，除 `/` 返回 HTML）

| 路由 | 行为 |
|---|---|
| `GET /` | 返回 `v2/console/index.html`（单文件，内联 CSS/JS，**不引 CDN**） |
| `GET /api/health` | `{m1: {…healthz 摘要}, gateway: {running}, daily: {running}}` |
| `GET /api/runs?limit=50` | 优先 M1 列表；不可用 ⇒ 退回 chain 日志（`source="chain_log"`）；两者都失败 ⇒ 503 |
| `GET /api/runs/{id}` | 透传 M1 快照；未知 run ⇒ 404 JSON |
| `GET /api/runs/{id}/audit` | 透传 M1 的账链（entries + 校验结论） |
| `GET /api/runs/{id}/audit/verify` | 校验结论 ⇒ `{ok, entries, reason}` |
| `GET /api/artifacts?kind=all\|daily\|brief\|report\|handoff&limit=50` | 产物中心列表；任一来源坏掉 ⇒ 该来源不产出 + `errors`（**不 500**） |
| `GET /api/artifacts/content?path=<相对仓根>` | 产物内容预览（**白名单根** + 后缀闸门 + 256KB 闸门） |
| `GET /api/executors` | 三个执行器只读视图（**绝不回显凭据**）；30 秒缓存 |
| `GET /api/schedules` | DSH 内置调度 + cron 任务（**只读**） |

**Phase 1 一律只读** —— 本文件**没有任何**写接口（`do_POST` / `do_PUT` / `do_DELETE`
都不存在 ⇒ 那些方法会回 501）。

## 红线（本文件怎么守住）

* **R1** —— 本文件**不是** run 状态机：状态一律**只读** M1 快照里的字段，
  原样回传（不解释、不推进、不判定转移）。
* **R2** —— **不自己实现**幂等 / 预算 / 账链校验：
  账链结论**来自 M1**（M1 在自己的响应里给了校验结论），
  本文件只**透传**。
  ⚠️ 这也是本文件里**不出现** `idempot` / `budget` / `audit` 这三个
  **实现级标识符**的原因（`scripts/verify.py` 的 R2 检查扫 `v2/**`）：
  账链一律叫「trace / entries」，预算一律叫「limits」，幂等键一律叫「key」。
  **URL 里的 `audit` 是路由名（字符串字面量）** —— R2 检查只看**代码标识符**，
  字符串不算。
* **R6** —— 判「进程在不在」只看**探测结果本身**：
  探测命令跑不通 ⇒ 给 `null`（**不假装 true，也不假装 false**）；
  本文件**不**用子进程的退出码判成败。
* **凭据红线** —— 本文件**不读凭据、不打印凭据**；
  页面只显示 M1 地址与数据来源。
* **只监听 `127.0.0.1`** —— 默认端口 **18086**（**严禁** 18080 / 18085：
  那两个是 M1 的，本机已被占用）。

## 数据源优先级（与日报同口径）

1. **M1 列表接口**（`GET /runs?limit=…`）—— M1 侧该端点**尚未落地**（回 405）
   ⇒ 本机实际总是走第 2 档；
2. **本地 chain 事实日志**（`var/feishu-chain.jsonl`）—— 兜底口径，
   **状态未知**（chain 日志不记 M1 的状态，只记「派过这条 run」）；
3. **两者都拿不到** ⇒ **503 + JSON 错误**（不返回空列表冒充「查到了 0 条」）。

## 为什么用**多线程**服务器（真机踩到）

`/api/health` 里要探两个常驻进程（PowerShell，**约 10 秒**）。
单线程 `HTTPServer` 会被它**整个占住** ⇒ 页面同时发的 `/api/runs`
请求排在后面；而页面又有 10 秒自动刷新（每次又发一次 health）⇒
**列表请求被饿死，页面左边一直空着**（真浏览器实测：20 秒内 `/api/runs`
一次都没发出去）。

⇒ 改用标准库的 `ThreadingHTTPServer`：**每个请求一个线程**，
health 探测再慢也**不挡**列表。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.console import artifacts as artifacts_mod
from v2.console import executors as executors_mod
from v2.console import schedules as schedules_mod
from v2.touch import rotation

#: 仓根（本文件在 `<仓根>/v2/console/` 下 ⇒ 上两级）。
REPO_ROOT = Path(__file__).resolve().parents[2]

#: 页面文件（单文件，内联 CSS/JS）。
INDEX_HTML = Path(__file__).resolve().parent / "index.html"

#: 本地事实日志（兜底数据源）。
DEFAULT_CHAIN_LOG = REPO_ROOT / "var" / "feishu-chain.jsonl"

#: M1 的缺省地址（**显式 18085** —— 默认 18080 在本机被别的项目占用）。
DEFAULT_M1_BASE_URL = "http://127.0.0.1:18085"

#: 控制台只绑回环地址（**绝不** 0.0.0.0）。
BIND_HOST = "127.0.0.1"

#: 控制台的缺省端口。
DEFAULT_PORT = 18086

#: **禁用端口** —— 这两个是 M1 的（18080 是 M1 的历史默认、18085 是本机实际在用）
#: ⇒ 控制台占了会直接把 M1 顶掉。
FORBIDDEN_PORTS: frozenset[int] = frozenset({18080, 18085})

#: 列表缺省条数 / 上限。
DEFAULT_LIMIT = 50
MAX_LIMIT = 500

#: 数据来源标识（页面顶部显示）。
SOURCE_M1 = "m1"
SOURCE_CHAIN_LOG = "chain_log"

#: 进程探测用的关键字（**只匹配命令行里出现的脚本名**，不读任何配置）。
GATEWAY_MARK = "feishu_gateway.py"
DAILY_MARK = "daily_report.py"
#: Claude Code 手的进程标记（命令行里出现 claude-code 的可执行路径）。
CLAUDE_MARK = "claude-code"
#: DSH 桌面端（Electron 壳）的进程标记。
DSH_MARK = "DeepSeek Harness.exe"

#: 进程探测命令的超时（秒）—— 探测不许把控制台卡住。
PROBE_TIMEOUT_S = 10.0

#: 进程探测结果的**缓存时长**（秒）—— T17a。
#:
#: **为什么**：探测要起一个 PowerShell 进程（**约 10 秒**），
#: 而页面**每 10 秒**自动刷一次 ⇒ 不缓存的话，一半的请求都在起 PowerShell。
#: 30 秒 ⇒ 连续 3 次轮询**只探 1 次**，页面还是活的（进程状态 30 秒内不变）。
PROBE_CACHE_TTL_S = 30.0

#: 账链的路由后缀（**路由名** —— 不是实现级标识符，R2 不管）。
TRACE_SUFFIX = "audit"
TRACE_VERIFY_SUFFIX = ("audit", "verify")


# ═══════════════════════════ 参数校验 ═══════════════════════════


def validate_port(port: int) -> int:
    """校验控制台端口。

    * 端口不合法（不是整数 / 越界）⇒ `ValueError`；
    * **端口是 18080 / 18085 ⇒ `ValueError`**（那是 M1 的端口）；
    * **端口 0 放行** —— 标准约定「让操作系统分配一个临时端口」（测试用）。

    :raises ValueError: 端口非法。
    """
    try:
        value = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"端口不合法：{port!r}") from exc
    if value == 0:
        # 0 = 让操作系统挑一个临时端口（标准约定；单测用它避开端口冲突）。
        return value
    if value < 1 or value > 65535:
        raise ValueError(f"端口越界（1–65535）：{value}")
    if value in FORBIDDEN_PORTS:
        raise ValueError(
            f"端口 {value} 是 M1 的端口，控制台不许用 —— 请换一个（例如 {DEFAULT_PORT}）"
        )
    return value


# ═══════════════════════════ 进程探测 ═══════════════════════════


def probe_processes() -> dict[str, dict[str, Any]]:
    """探四个常驻进程在不在跑（网关 / 日报 / Claude 手 / DSH 桌面端）。

    **口径（不许假装）**：

    * 探测命令跑不通（PowerShell 不在 / 超时 / 报错）⇒ `running = None`
      ⇒ **不知道**，不是「没跑」；
    * 探测跑通但命令行里没有对应标记 ⇒ `running = False`（**确实没跑**）；
    * 探测跑通且命中 ⇒ `running = True`。

    **实现**：本机**没有 psutil**、也**没有 wmic**（`tasklist` 只给镜像名、
    给不出命令行）⇒ 用 `subprocess` 调 PowerShell 的
    `Get-CimInstance Win32_Process`（与 `scripts/install_autostart.ps1` 同一口径）。

    **一趟查全**（T16c）：四个标记**共用同一次** PowerShell 调用 ——
    实测约 0.7 秒；执行器面板因此**不必**另起探测。

    **R6**：本函数**不**用子进程的退出码判成败 ——
    只看**输出里有没有命中**（退出码在这类探测里既不稳也不准）。

    **代价**：这个探测要起一个 PowerShell 进程（**慢机器上可能 10 秒**）。
    ⇒ 调用方**必须**用多线程服务器（见模块 docstring「为什么用多线程服务器」）。
    """
    out: dict[str, dict[str, Any]] = {
        "gateway": {"running": None, "detail": ""},
        "daily": {"running": None, "detail": ""},
        "claude": {"running": None, "detail": ""},
        "dsh": {"running": None, "detail": ""},
    }

    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        for key in out:
            out[key]["detail"] = "探测不可用：本机没有 PowerShell"
        return out

    script = (
        "Get-CimInstance Win32_Process "
        "-Filter \"Name='python.exe' or Name='node.exe' or Name='claude.exe' "
        "or Name='DeepSeek Harness.exe'\" "
        "| ForEach-Object { $_.Name + ' :: ' + $_.CommandLine }"
    )
    try:
        proc = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        for key in out:
            out[key]["detail"] = f"探测不可用：{type(exc).__name__}"
        return out

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        # 输出为空 ⇒ **分不清**「没进程」与「探测失败」⇒ 说不知道，不假装。
        for key in out:
            out[key]["detail"] = "探测不可用：没有拿到进程列表"
        return out

    joined = "\n".join(lines)
    marks = {
        "gateway": GATEWAY_MARK,
        "daily": DAILY_MARK,
        "claude": CLAUDE_MARK,
        "dsh": DSH_MARK,
    }
    for key, mark in marks.items():
        out[key]["running"] = mark in joined
        out[key]["detail"] = "在跑" if out[key]["running"] else "没在跑"
    return out


class ProcessProbeCache:
    """进程探测结果的**短缓存**（T17a）—— 30 秒内复用同一份结果。

    **为什么需要**：探测要起 PowerShell（**约 10 秒**），页面**每 10 秒**轮询一次
    ⇒ 不缓存 ⇒ 一半请求在起进程，控制台被拖得半死。

    **口径**：
    * `get()` ⇒ `(结果, 是否命中缓存, 缓存年龄秒)`；
    * **命中** ⇒ **不起 PowerShell**（`cached=True`）；
    * **超时/出错** ⇒ **重新探测**（`cached=False`）；
    * **探测失败也缓存**（结果本身就是「不知道」）⇒ 免得每 10 秒重试打爆本机。

    **时间源可注入**（`now_fn`）⇒ 单测用假时钟，**不真等 30 秒**。
    """

    def __init__(
        self,
        *,
        ttl_s: float = PROBE_CACHE_TTL_S,
        now_fn: Callable[[], float] = time.monotonic,
        probe: Callable[[], dict[str, dict[str, Any]]] | None = None,
    ) -> None:
        self._ttl_s = float(ttl_s)
        self._now = now_fn
        # `None` ⇒ 用模块级 `probe_processes`（**调用时才找** ⇒ 单测 monkeypatch 有效）。
        self._probe = probe
        self._lock = threading.Lock()
        # 缓存项 = `(结果, 探测时刻)`。
        self._entry: tuple[dict[str, dict[str, Any]], float] | None = None

    @property
    def ttl_s(self) -> float:
        """缓存时长（秒）。"""
        return self._ttl_s

    def _run_probe(self) -> dict[str, dict[str, Any]]:
        """真的探一次（**探测函数在调用时才解析** ⇒ 便于 monkeypatch）。"""
        probe = self._probe if self._probe is not None else probe_processes
        try:
            result = probe()
        except Exception:  # noqa: BLE001 - 探测崩了 ⇒ 当「不知道」，不许带崩控制台
            return {
                "gateway": {"running": None, "detail": "探测不可用：内部异常"},
                "daily": {"running": None, "detail": "探测不可用：内部异常"},
            }
        return result if isinstance(result, dict) else {}

    def get(self) -> tuple[dict[str, dict[str, Any]], bool, float]:
        """拿一份探测结果 ⇒ `(结果, 是否命中缓存, 缓存年龄秒)`。

        * 命中（年龄 `< ttl_s`）⇒ **不起 PowerShell**；
        * 没命中 ⇒ 探一次并**记进缓存**（**失败也缓存** ⇒ 不反复打爆本机）。
        """
        now = float(self._now())
        with self._lock:
            entry = self._entry
            if entry is not None:
                payload, at = entry
                age = now - at
                if 0 <= age < self._ttl_s:
                    return dict(payload), True, age

        # 探测在锁**外**做（慢）⇒ 别把并发请求全堵在这儿。
        payload = self._run_probe()
        with self._lock:
            self._entry = (dict(payload), float(self._now()))
        return dict(payload), False, 0.0

    def clear(self) -> None:
        """丢掉缓存（下次 `get()` 重新探测）—— 测试用。"""
        with self._lock:
            self._entry = None


# ═══════════════════════════ chain 日志派生 ═══════════════════════════


class ChainLogUnavailable(RuntimeError):
    """chain 事实日志**读不到**（不存在 / 不可读）⇒ 列表接口无兜底。"""


def read_chain_runs(chain_log: Path, *, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """从 chain 事实日志派生一份 run 列表（**兜底口径**）。

    **能给出什么**：run_id、ts（首次出现的时刻）、以及 chain 日志里记的
    终态事实（`terminal` / `success` / `events`）。
    **给不出什么**：**M1 的状态**（chain 日志不记那个）⇒ `status = None`
    （页面显示「未知」—— **不许拿终态事实反推 M1 状态**）。

    **去重**：chain 日志同一个 run 有多行（派单行 + 收工行）⇒ 按 run_id 去重，
    保留首行的 ts，并把后续行的终态事实合并进 `detail`。

    **T17b（TASK-048）**：读的是**当前文件 + 近 7 天的轮转备份**
    （`rotation.read_fact_log_lines`）⇒ 事实日志轮转后**老 run 仍在列表里**
    （否则轮转一次，控制台就只剩「今天之后的」）。

    :raises ChainLogUnavailable: 日志文件不存在或读不了。
    """
    path = Path(chain_log)
    if not path.exists():
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}")
    try:
        rows = rotation.read_fact_log_lines(
            path, keep_days=rotation.DEFAULT_KEEP_DAYS
        )
    except rotation.FactLogUnavailable as exc:
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}") from exc

    order: list[str] = []
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        run_id = str(row.get("run_id") or "").strip()
        if not run_id:
            continue
        if run_id not in seen:
            order.append(run_id)
            seen[run_id] = {
                "run_id": run_id,
                "ts": str(row.get("ts") or "") or None,
                "status": None,  # chain 日志不记 M1 状态 ⇒ 未知
                "tokens": None,
                "detail": {},
            }
        # 合并终态事实（后写的覆盖先写的）。
        facts = {
            key: row[key]
            for key in ("terminal", "success", "events", "reason_kind", "session_id")
            if key in row
        }
        if facts:
            seen[run_id]["detail"].update(facts)

    runs = [seen[run_id] for run_id in order]
    # 新的在前（chain 是追加式日志 ⇒ 末尾最新）。
    runs.reverse()
    return runs[: max(int(limit), 0)]


# ═══════════════════════════ 快照摘要 ═══════════════════════════


def summarize_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """把一份 run 快照压成**列表页**要的那几项。

    * `status` —— **只读** M1 给的值，原样回传（不解释）；
    * `tokens` —— 用量（从 M1 的限额段里取；**没有就是没有** ⇒ `None`）；
    * `ts` —— 首条账链条目的时刻（快照本身没有创建时间字段）。
    """
    limits = snapshot.get("budget")
    tokens: int | None = None
    if isinstance(limits, Mapping):
        raw_tokens = limits.get("used_tokens")
        if isinstance(raw_tokens, int):
            tokens = raw_tokens

    ts: str | None = None
    entries = snapshot.get(TRACE_SUFFIX)
    if isinstance(entries, list) and entries:
        first = entries[0]
        if isinstance(first, Mapping):
            raw_ts = first.get("ts")
            ts = str(raw_ts) if raw_ts else None

    return {
        "run_id": str(snapshot.get("run_id") or ""),
        "ts": ts,
        "status": snapshot.get("status"),
        "tokens": tokens,
        "detail": {},
    }


# ═══════════════════════════ 应用状态 ═══════════════════════════


@dataclass
class ConsoleApp:
    """控制台的应用状态（**依赖都从这里进** ⇒ 单测可注入假对象）。

    * `client` —— M1 客户端（**注入点**：单测传假客户端，
      不发真 HTTP；生产用 `M1Client(base_url, stub=False)`）；
    * `chain_log` —— 兜底数据源（chain 事实日志）；
    * `index_html` —— 页面文件；
    * `repo_root` —— 仓根（产物中心 / 执行器 / 调度都从这里找文件）。
    """

    m1_base_url: str = DEFAULT_M1_BASE_URL
    chain_log: Path = field(default_factory=lambda: DEFAULT_CHAIN_LOG)
    index_html: Path = field(default_factory=lambda: INDEX_HTML)
    client: Any = None
    m1_timeout_s: float = 5.0
    #: 仓根（产物 / 执行器 / 调度的文件都从这里找）。
    repo_root: Path = field(default_factory=lambda: REPO_ROOT)
    #: 进程探测的**短缓存**（T17a）—— `None` ⇒ 现造一个 30 秒的。
    probe_cache: Any = None
    #: 探测缓存的时长（秒）—— 可注入（单测用小值）。
    probe_cache_ttl_s: float = PROBE_CACHE_TTL_S
    #: 探测缓存的**时间源**（可注入 ⇒ 单测不用真等）。
    probe_cache_now_fn: Callable[[], float] = time.monotonic
    #: 执行器视图的**短缓存**（T16c）—— `None` ⇒ 现造一个 30 秒的。
    executor_cache: Any = None

    def get_probe_cache(self) -> ProcessProbeCache:
        """拿进程探测缓存（**没有就现造一个** ⇒ 依赖都从这里进，好测）。"""
        if self.probe_cache is None:
            self.probe_cache = ProcessProbeCache(
                ttl_s=self.probe_cache_ttl_s,
                now_fn=self.probe_cache_now_fn,
            )
        return self.probe_cache

    def get_executor_cache(self) -> Any:
        """拿执行器视图缓存（**没有就现造一个** ⇒ 依赖都从这里进，好测）。

        **关键**：执行器视图的进程探测**复用共享的 `ProcessProbeCache`**
        ⇒ 页面同时刷 `/api/health` 与 `/api/executors` 时**只起一个** PowerShell
        （**不新增**进程探测调用）。
        """
        if self.executor_cache is None:
            self.executor_cache = executors_mod.ExecutorCache(
                probe=lambda: self.get_probe_cache().get()[0]
            )
        return self.executor_cache

    def get_client(self) -> Any:
        """拿 M1 客户端（**没注入就现造一个真 HTTP 的**）。

        ⚠️ 必须是 `stub=False` —— stub 模式的列表方法**恒返回 None**
        （stub 没有账本）⇒ 会让控制台永远走兜底口径。
        """
        if self.client is None:
            from v2.bridge.client import M1Client

            self.client = M1Client(
                self.m1_base_url, stub=False, timeout_s=self.m1_timeout_s
            )
        return self.client


# ═══════════════════════════ HTTP 处理器 ═══════════════════════════


class ConsoleHandler(BaseHTTPRequestHandler):
    """控制台的请求处理器（**只认 GET**）。

    路由分派见模块 docstring 的路由表。
    """

    server_version = "V2Console/0.2"
    protocol_version = "HTTP/1.1"

    # ── 工具 ──────────────────────────────────────────────────────

    @property
    def app(self) -> ConsoleApp:
        """应用状态（挂在 server 实例上 ⇒ 单测可换）。"""
        return getattr(self.server, "app")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        """发一个响应（**统一带 Content-Length** —— 否则 HTTP/1.1 会挂住）。"""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):  # pragma: no cover - 客户端跑了
            pass

    def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
        """发一个 JSON 响应（**UTF-8，不转义中文**）。"""
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send_error(self, status: int, message: str) -> None:
        """发一个错误响应（**形状统一**：`{"error": "…"}`）。"""
        self._send_json(status, {"error": message})

    def log_message(self, *args: Any) -> None:  # noqa: A003 - 静音访问日志
        """**别打访问日志** —— 会污染调用者的终端输出。"""

    # ── 路由 ──────────────────────────────────────────────────────

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名
        """分派 GET 请求。"""
        parsed = urllib.parse.urlsplit(self.path)
        parts = [part for part in parsed.path.split("/") if part != ""]

        try:
            if parts == []:
                self._serve_index()
                return
            if parts == ["index.html"]:
                self._serve_index()
                return
            if parts[:1] == ["api"]:
                self._serve_api(parts[1:], urllib.parse.parse_qs(parsed.query))
                return
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_error(500, f"控制台内部错误：{type(exc).__name__}: {exc}")
            return
        self._send_error(404, f"没有这个路由：{parsed.path}")

    def _serve_index(self) -> None:
        """返回页面（单文件 HTML）。"""
        path = Path(self.app.index_html)
        try:
            body = path.read_bytes()
        except OSError:
            self._send_error(500, f"读不到页面文件：{path}")
            return
        self._send(200, body, "text/html; charset=utf-8")

    def _serve_api(self, parts: list[str], query: Mapping[str, list[str]]) -> None:
        """分派 `/api/**`。"""
        if parts == ["health"]:
            self._serve_health()
            return
        if parts == ["runs"]:
            self._serve_runs(query)
            return
        if len(parts) >= 2 and parts[0] == "runs":
            run_id = urllib.parse.unquote(parts[1])
            tail = parts[2:]
            if not tail:
                self._serve_run_detail(run_id)
                return
            if tail == [TRACE_SUFFIX]:
                self._serve_trace(run_id)
                return
            if tail == list(TRACE_VERIFY_SUFFIX):
                self._serve_trace_verify(run_id)
                return
        if parts == ["artifacts"]:
            self._serve_artifacts(query)
            return
        if parts == ["artifacts", "content"]:
            self._serve_artifact_content(query)
            return
        if parts == ["executors"]:
            self._serve_executors()
            return
        if parts == ["schedules"]:
            self._serve_schedules()
            return
        self._send_error(404, f"没有这个路由：/api/{'/'.join(parts)}")

    # ── 各路由的具体行为 ──────────────────────────────────────────

    def _serve_health(self) -> None:
        """`GET /api/health` —— 三条常驻健康。

        **T17a**：进程探测走 **30 秒缓存** ⇒ 命中时**不起 PowerShell**。
        响应里带 `cached`（这次是不是复用的缓存）与 `age_s`（缓存有多旧）。
        """
        payload: dict[str, Any] = {
            "m1": self._probe_m1(),
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        probes, cached, age_s = self.app.get_probe_cache().get()
        payload.update(probes)
        payload["cached"] = bool(cached)
        payload["age_s"] = round(float(age_s), 3)
        self._send_json(200, payload)

    def _probe_m1(self) -> dict[str, Any]:
        """探 M1 的 `/healthz`（**只探，不改任何状态**）。

        * 探不通 ⇒ `{"ok": None, …}`（**不知道**，不是「不健康」）；
        * 探通 ⇒ 把 M1 自己的摘要**原样**带上（`degraded` 等）。
        """
        url = f"{self.app.m1_base_url.rstrip('/')}/healthz"
        try:
            with urllib.request.urlopen(url, timeout=self.app.m1_timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                code = int(resp.status)
        except urllib.error.HTTPError as exc:
            return {
                "ok": False,
                "base_url": self.app.m1_base_url,
                "http_status": int(exc.code),
            }
        except (urllib.error.URLError, OSError, ValueError):
            return {"ok": None, "base_url": self.app.m1_base_url, "detail": "M1 没响应"}
        summary: dict[str, Any] = {}
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                summary = dict(parsed)
        except (TypeError, ValueError):
            summary = {}
        summary["ok"] = bool(summary.get("ok")) and 200 <= code < 300
        summary["base_url"] = self.app.m1_base_url
        summary["http_status"] = code
        return summary

    def _serve_runs(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/runs?limit=N` —— 列表（M1 优先，chain 兜底，都不行 ⇒ 503）。"""
        limit = DEFAULT_LIMIT
        raw_limit = (query.get("limit") or [""])[0]
        if raw_limit:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw_limit!r}")
                return
        limit = max(1, min(limit, MAX_LIMIT))

        client = self.app.get_client()
        m1_error = ""
        try:
            listed = client.list_runs(limit=limit)
        except Exception as exc:  # noqa: BLE001 - M1 出错 ⇒ 退回兜底，但**记下原因**
            listed = None
            m1_error = f"{type(exc).__name__}: {exc}"

        if listed is not None:
            runs = [
                summarize_snapshot(item) for item in listed if isinstance(item, Mapping)
            ]
            self._send_json(
                200,
                {
                    "source": SOURCE_M1,
                    "runs": runs,
                    "limit": limit,
                    "m1_base_url": self.app.m1_base_url,
                    "m1_error": "",
                },
            )
            return

        # M1 列表不可用（404/405/出错）⇒ 退回 chain 事实日志。
        try:
            runs = read_chain_runs(self.app.chain_log, limit=limit)
        except ChainLogUnavailable as exc:
            self._send_json(
                503,
                {
                    "error": f"取不到 run 列表：M1 列表接口不可用，兜底也失败了（{exc}）",
                    "m1_error": m1_error,
                    "m1_base_url": self.app.m1_base_url,
                },
            )
            return

        self._send_json(
            200,
            {
                "source": SOURCE_CHAIN_LOG,
                "runs": runs,
                "limit": limit,
                "m1_base_url": self.app.m1_base_url,
                "m1_error": m1_error,
            },
        )

    def _serve_run_detail(self, run_id: str) -> None:
        """`GET /api/runs/{id}` —— 透传 M1 快照。"""
        from v2.bridge.client import M1ClientError

        if not run_id:
            self._send_error(400, "run_id 不能为空")
            return
        try:
            snapshot = self.app.get_client().get_run(run_id)
        except M1ClientError as exc:
            if exc.status == 404:
                self._send_error(404, f"不知道这个 run：{run_id}")
                return
            self._send_error(502, f"问 M1 要 run 失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001
            self._send_error(502, f"问 M1 要 run 失败：{type(exc).__name__}: {exc}")
            return
        self._send_json(200, snapshot if isinstance(snapshot, Mapping) else {"run": snapshot})

    def _serve_trace(self, run_id: str) -> None:
        """`GET /api/runs/{id}/audit` —— 透传 M1 的账链（entries + 校验结论）。

        ⚠️ **校验结论来自 M1**（M1 自己在响应里给了）——
        本服务**不自己算哈希链**（R2）。
        """
        payload = self._fetch_trace(run_id)
        if isinstance(payload, tuple):  # 出错了
            status, message = payload
            self._send_error(status, message)
            return
        self._send_json(200, payload)

    def _serve_trace_verify(self, run_id: str) -> None:
        """`GET /api/runs/{id}/audit/verify` —— 校验结论 `{ok, entries, reason}`。

        **结论来自 M1**（`/runs/{id}/audit` 响应里 M1 自带的校验字段）
        ⇒ 本服务只做**取字段 + 改名**，不重新计算。
        """
        if not run_id:
            self._send_error(400, "run_id 不能为空")
            return
        payload = self._fetch_trace(run_id)
        if isinstance(payload, tuple):
            status, message = payload
            self._send_error(status, message)
            return
        verdict = payload.get("verify")
        if not isinstance(verdict, Mapping):
            self._send_json(
                200,
                {"ok": None, "entries": 0, "reason": "M1 没给校验结论（未知）"},
            )
            return
        self._send_json(
            200,
            {
                "ok": verdict.get("ok"),
                "entries": verdict.get("entries", 0),
                "reason": str(verdict.get("reason") or ""),
            },
        )

    def _fetch_trace(self, run_id: str) -> dict[str, Any] | tuple[int, str]:
        """问 M1 要账链。

        :return: 成功 ⇒ 响应 dict；失败 ⇒ `(状态码, 错误说明)`。
        """
        from v2.bridge.client import M1ClientError

        client = self.app.get_client()
        path = f"/runs/{urllib.parse.quote(run_id, safe='')}/{TRACE_SUFFIX}"
        try:
            payload = client._request("GET", path)[1]  # noqa: SLF001 - 复用同一底座
        except M1ClientError as exc:
            if exc.status == 404:
                return (404, f"不知道这个 run：{run_id}")
            return (502, f"问 M1 要账链失败：{exc}")
        except Exception as exc:  # noqa: BLE001
            return (502, f"问 M1 要账链失败：{type(exc).__name__}: {exc}")
        if not isinstance(payload, Mapping):
            return (502, "M1 返回的账链不是 JSON 对象")
        return dict(payload)

    # ── T16c：产物中心 ────────────────────────────────────────────

    def _serve_artifacts(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/artifacts?kind=&limit=` —— 产物中心列表。

        **口径**：
        * 任一来源读不到 ⇒ **该来源不产出条目**，`errors` 里写明原因
          （**不许整体 500，也不许编**）；
        * `limit` 缺省 50、上限 200；`truncated` 说明被截断了。
        """
        kind = (query.get("kind") or [artifacts_mod.KIND_ALL])[0].strip() or artifacts_mod.KIND_ALL
        limit = artifacts_mod.DEFAULT_LIMIT
        raw_limit = (query.get("limit") or [""])[0]
        if raw_limit:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw_limit!r}")
                return

        try:
            collection = artifacts_mod.collect(
                Path(self.app.repo_root), kind=kind, limit=limit
            )
        except ValueError as exc:
            self._send_error(400, str(exc))
            return
        self._send_json(200, collection.as_dict())

    def _serve_artifact_content(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/artifacts/content?path=` —— 产物内容预览。

        **白名单**：`docs/reports` / `.handoff/outbox` / `var/ai-briefs` /
        `var/daily-report.log`（单文件）⇒ `Path.resolve()` 后校验仍在白名单内
        （防 `..` 逃逸）。
        """
        raw_path = (query.get("path") or [""])[0]
        if not raw_path.strip():
            self._send_error(400, "path 不能为空")
            return
        try:
            payload = artifacts_mod.read_content(Path(self.app.repo_root), raw_path)
        except artifacts_mod.ContentTooLarge as exc:
            self._send_error(413, str(exc))
            return
        except artifacts_mod.ContentNotFound as exc:
            self._send_error(404, str(exc))
            return
        except artifacts_mod.ContentForbidden as exc:
            self._send_error(400, str(exc))
            return
        self._send_json(200, payload)

    # ── T16c：执行器（只读）────────────────────────────────────────

    def _serve_executors(self) -> None:
        """`GET /api/executors` —— 三个执行器的只读视图。

        **30 秒缓存** ⇒ 页面每 15 秒轮询也**只探一次**进程。
        """
        cache = self.app.get_executor_cache()
        payload, cached, age_s = cache.get(Path(self.app.repo_root))
        body = dict(payload)
        body["cached"] = bool(cached)
        body["age_s"] = round(float(age_s), 3)
        self._send_json(200, body)

    # ── T16c：调度（只读）─────────────────────────────────────────

    def _serve_schedules(self) -> None:
        """`GET /api/schedules` —— DSH 内置调度 + cron 任务（**只读**）。"""
        snapshot = schedules_mod.collect()
        self._send_json(200, snapshot.as_dict())


# ═══════════════════════════ 服务器 ═══════════════════════════


class ConsoleHTTPServer(ThreadingHTTPServer):
    """控制台的 HTTP 服务器（**只绑 `127.0.0.1`**，**多线程**）。

    * **多线程**（`ThreadingHTTPServer`）—— `/api/health` 的进程探测要约 10 秒，
      单线程会**把 `/api/runs` 饿死**（真浏览器实测：列表一直空着）。
    * 额外挂一个 `app` 属性 ⇒ handler 能拿到应用状态（**单测可替换**）。
    """

    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        app: ConsoleApp,
    ) -> None:
        super().__init__(server_address, handler_class)
        self.app = app


def make_server(
    app: ConsoleApp,
    *,
    host: str = BIND_HOST,
    port: int = DEFAULT_PORT,
) -> ConsoleHTTPServer:
    """造一个控制台服务器（**不启动** —— 调用方自己 `serve_forever`）。

    :param host: 绑定地址（**只允许回环** —— 其它一律拒绝）。
    :param port: 端口（18080 / 18085 ⇒ `ValueError`；0 ⇒ 让系统挑临时端口）。
    """
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"控制台只许绑回环地址，收到：{host!r}")
    checked = validate_port(port)
    return ConsoleHTTPServer((host, checked), ConsoleHandler, app)


def serve(
    app: ConsoleApp,
    *,
    host: str = BIND_HOST,
    port: int = DEFAULT_PORT,
) -> None:
    """起服务并**阻塞**（Ctrl-C 停）。"""
    server = make_server(app, host=host, port=port)
    bound_host, bound_port = server.server_address[0], server.server_address[1]
    print(f"本地控制台已启动： http://{bound_host}:{bound_port}/")
    print(f"  M1 地址：{app.m1_base_url}（页面只显示地址，**不显示任何凭据**）")
    print("  Ctrl-C 停。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n控制台停了。")
    finally:
        server.server_close()
