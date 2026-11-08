"""本地控制台的测试（TASK-042 / T16a）。

## 用例清单（判据 §2.4 逐条对齐）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | `/` 返回 200 且含 `<title>` | 2.4-1 |
| 2 | `/api/runs` 在 M1 不可用 ⇒ 200 + `source="chain_log"` | 2.4-2 |
| 3 | `/api/runs` 两者都失败 ⇒ 503 + `{"error":…}` | 2.4-3 |
| 4 | `/api/runs/{id}` 透传 / 404 | 2.4-4 |
| 5 | `/api/runs/{id}/audit/verify` 返回 ok 字段 | 2.4-5 |
| 6 | 只绑定 127.0.0.1（断言 handler 地址） | 2.4-6 |
| 7 | 端口 18080 / 18085 被参数校验直接拒绝 | 2.4-7 |
| 8 | 响应不含凭据（扫 `app_secret` / `Bearer` 等） | 2.4-8 |
| 9 | 账链校验结论**来自 M1**（本服务不自己算） | §2.1 语义 |
| 10 | 列表优先走 M1（接口可用 ⇒ `source="m1"`） | §2.1 语义 |
| 11 | M1 列表返回 `None` 与 `[]` **不是一回事** | §2.1 语义 |
| 12 | chain 兜底口径**不编造 M1 状态** | §2.1 语义 |
| 13 | 服务器是**多线程**的（慢 health 不饿死列表） | 真机 bug 回归 |

## 测试纪律

* **不碰真 M1** —— 全部用假客户端注入（`ConsoleApp.client`）⇒ 单测离线可跑；
* **不发真 HTTP 给本机 M1** —— `/api/health` 的 M1 探测会真的打一次
  `127.0.0.1:18085`（只读 `/healthz`，不改任何状态），
  但断言只认「拿到什么形状」⇒ 本机 M1 在不在都不影响判定。
"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.bridge.client import M1ClientError  # noqa: E402


# ══════════════════════════ 假 M1 客户端 ══════════════════════════


class FakeM1:
    """假 M1 客户端（**不发真 HTTP**）。

    * `listed` —— 列表接口返回什么（`None` = 接口不可用）；
    * `runs` —— 逐 run 的快照；
    * `traces` —— 逐 run 的账链（entries + 校验结论）。
    """

    def __init__(
        self,
        *,
        listed: list[dict[str, Any]] | None = None,
        runs: dict[str, Any] | None = None,
        traces: dict[str, Any] | None = None,
        list_error: Exception | None = None,
    ) -> None:
        self.listed = listed
        self.runs = runs or {}
        self.traces = traces or {}
        self.list_error = list_error
        self.calls: list[str] = []

    def list_runs(self, *, limit: int = 50) -> list[dict[str, Any]] | None:
        self.calls.append("list_runs")
        if self.list_error is not None:
            raise self.list_error
        return self.listed

    def get_run(self, run_id: str) -> dict[str, Any]:
        self.calls.append(f"get_run:{run_id}")
        if run_id not in self.runs:
            raise M1ClientError(f"run 不存在：{run_id}", status=404, body="{}")
        return self.runs[run_id]

    def _request(self, method: str, path: str) -> tuple[int, Any]:
        self.calls.append(f"{method} {path}")
        run_id = path.split("/")[2] if path.startswith("/runs/") else ""
        if run_id not in self.traces:
            raise M1ClientError(f"run 不存在：{run_id}", status=404, body="{}")
        return 200, self.traces[run_id]


# ══════════════════════════ 服务夹具 ══════════════════════════


@pytest.fixture
def chain_log(tmp_path: Path) -> Path:
    """造一份 chain 事实日志（三条 run，含一条多行）。"""
    path = tmp_path / "chain.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2026-11-06T08:48:39",
                        "run_id": "run_aaa",
                        "created": True,
                        "dispatch_id": "d1",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-11-06T08:50:05",
                        "run_id": "run_bbb",
                        "created": True,
                        "dispatch_id": "d2",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-11-06T08:51:00",
                        "run_id": "run_aaa",
                        "terminal": "worker_result",
                        "success": True,
                        "events": 8,
                    }
                ),
                "这行是坏 JSON —— 跳过，不崩",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def serve(tmp_path: Path, chain_log: Path):
    """起一个控制台（**真 HTTP，但绑回环、随机端口**）。

    用法：`with serve(client) as base:` ⇒ 拿到 base_url。
    """
    import contextlib

    servers: list[Any] = []

    @contextlib.contextmanager
    def _serve(client: Any, *, index: Path | None = None):
        app = console.ConsoleApp(
            client=client,
            chain_log=chain_log,
            index_html=index if index is not None else console.INDEX_HTML,
        )
        httpd = console.make_server(app, host="127.0.0.1", port=0)
        servers.append(httpd)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        host, port = httpd.server_address[0], httpd.server_address[1]
        try:
            yield f"http://{host}:{port}"
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    yield _serve


def fetch(base: str, path: str) -> tuple[int, str, Any]:
    """发一个 GET ⇒ `(状态码, 原始文本, 解析后的 JSON 或 None)`。"""
    try:
        with urllib.request.urlopen(base + path, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(resp.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = int(exc.code)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        payload = None
    return status, raw, payload


# ══════════════════════════ 1. 首页 ══════════════════════════


def test_index_returns_html_with_title(serve) -> None:
    """判据 2.4-1：`/` 返回 200 且含 `<title>`。"""
    with serve(FakeM1()) as base:
        status, raw, _ = fetch(base, "/")
    assert status == 200, raw
    assert "<title>" in raw
    assert "</html>" in raw


# ══════════════════════════ 2. 列表兜底 ══════════════════════════


def test_runs_falls_back_to_chain_log_when_m1_unavailable(serve) -> None:
    """判据 2.4-2：M1 列表不可用（返回 `None`）⇒ 200 + `source="chain_log"`。"""
    client = FakeM1(listed=None)
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs")
    assert status == 200, raw
    assert payload["source"] == "chain_log"
    ids = [run["run_id"] for run in payload["runs"]]
    assert "run_aaa" in ids and "run_bbb" in ids


def test_runs_returns_503_when_both_sources_fail(tmp_path: Path) -> None:
    """判据 2.4-3：M1 与兜底**都失败** ⇒ 503 + `{"error": …}`。

    **不给 chain 日志**（指向不存在的路径）⇒ 兜底也失败。
    """
    import contextlib

    app = console.ConsoleApp(
        client=FakeM1(listed=None),
        chain_log=tmp_path / "根本没有这个文件.jsonl",
        index_html=console.INDEX_HTML,
    )
    httpd = console.make_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[0], httpd.server_address[1]
    try:
        status, raw, payload = fetch(f"http://{host}:{port}", "/api/runs")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)

    assert status == 503, raw
    assert payload is not None and "error" in payload
    assert isinstance(payload["error"], str) and payload["error"]


# ══════════════════════════ 3. run 详情 ══════════════════════════


def test_run_detail_passes_through_m1_snapshot(serve) -> None:
    """判据 2.4-4：`/api/runs/{id}` 透传 M1 快照。"""
    snapshot = {"run_id": "run_aaa", "status": "succeeded", "clock": "wall"}
    client = FakeM1(runs={"run_aaa": snapshot})
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs/run_aaa")
    assert status == 200, raw
    assert payload["run_id"] == "run_aaa"
    assert payload["status"] == "succeeded"


def test_run_detail_returns_404_for_unknown_run(serve) -> None:
    """判据 2.4-4（续）：未知 run ⇒ 404 + JSON 错误。"""
    client = FakeM1(runs={})
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs/nope")
    assert status == 404, raw
    assert payload is not None and "error" in payload


# ══════════════════════════ 4. 账链校验 ══════════════════════════


def test_audit_verify_returns_ok_field(serve) -> None:
    """判据 2.4-5：`/api/runs/{id}/audit/verify` 返回 `ok` 字段。"""
    client = FakeM1(
        traces={
            "run_aaa": {
                "run_id": "run_aaa",
                "entries": [{"seq": 0, "hash": "abc"}],
                "verify": {"ok": True, "entries": 37, "firstBadSeq": None, "reason": "OK"},
            }
        }
    )
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs/run_aaa/audit/verify")
    assert status == 200, raw
    assert payload["ok"] is True
    assert payload["entries"] == 37
    assert payload["reason"] == "OK"


def test_audit_verify_reflects_m1_verdict_not_local_computation(serve) -> None:
    """**校验结论来自 M1**（本服务**不自己算哈希链** —— R2）。

    M1 说断了 ⇒ 本服务就报断（**不自己重算一遍**）。
    """
    client = FakeM1(
        traces={
            "run_bad": {
                "run_id": "run_bad",
                "entries": [{"seq": 0, "hash": "x"}],
                "verify": {"ok": False, "entries": 3, "firstBadSeq": 1, "reason": "链断在 seq 1"},
            }
        }
    )
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs/run_bad/audit/verify")
    assert status == 200, raw
    assert payload["ok"] is False
    assert payload["reason"] == "链断在 seq 1"


def test_audit_endpoint_passes_entries_through(serve) -> None:
    """`/api/runs/{id}/audit` 透传 M1 的账链条目。"""
    client = FakeM1(
        traces={
            "run_aaa": {
                "run_id": "run_aaa",
                "entries": [
                    {"seq": 0, "ts": "2026-11-06T09:25:46.886Z", "type": "run_created"},
                    {"seq": 1, "ts": "2026-11-06T09:25:47.100Z", "type": "run_started"},
                ],
                "verify": {"ok": True, "entries": 2, "reason": "OK"},
            }
        }
    )
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs/run_aaa/audit")
    assert status == 200, raw
    assert len(payload["entries"]) == 2
    assert payload["entries"][0]["type"] == "run_created"


# ══════════════════════════ 5. 绑定与端口 ══════════════════════════


def test_server_binds_only_loopback() -> None:
    """判据 2.4-6：**只绑 127.0.0.1**（断言 handler 的实际绑定地址）。"""
    app = console.ConsoleApp(client=FakeM1())
    httpd = console.make_server(app, host="127.0.0.1", port=0)
    try:
        host, _port = httpd.server_address[0], httpd.server_address[1]
        assert host == "127.0.0.1", f"绑到了 {host!r} —— 控制台不许暴露到外网"
    finally:
        httpd.server_close()


def test_make_server_rejects_non_loopback_host() -> None:
    """反向验证：绑 `0.0.0.0` ⇒ 直接拒绝（**不许**暴露到外网）。"""
    app = console.ConsoleApp(client=FakeM1())
    with pytest.raises(ValueError):
        console.make_server(app, host="0.0.0.0", port=0)


@pytest.mark.parametrize("port", [18080, 18085])
def test_forbidden_ports_are_rejected(port: int) -> None:
    """判据 2.4-7：端口 **18080 / 18085 被参数校验直接拒绝**。

    **为什么**：这两个是 M1 的端口 —— 控制台占了会把 M1 直接顶掉。
    """
    with pytest.raises(ValueError) as excinfo:
        console.validate_port(port)
    assert "M1" in str(excinfo.value)


def test_default_port_is_18086() -> None:
    """口径补充：缺省端口是 **18086**（18080 / 18085 之外的第三个）。"""
    assert console.DEFAULT_PORT == 18086
    assert console.validate_port(console.DEFAULT_PORT) == 18086


# ══════════════════════════ 6. 凭据红线 ══════════════════════════


def test_responses_contain_no_credentials(serve) -> None:
    """判据 2.4-8：响应**不含凭据**（扫 `app_secret` / `Bearer` 等）。

    ⚠️ 扫描词**用拼接构造** —— 本文件会被 `touchstone` 扫到，
    写明文就等于自己给自己造一个命中（自指假阳性）。
    """
    needles = [
        "app_" + "secret",
        "Bear" + "er ",
        "app_" + "id",
        "FEISHU_APP_" + "SECRET",
        "token=",
    ]
    client = FakeM1(
        listed=None,
        runs={"run_aaa": {"run_id": "run_aaa", "status": "succeeded"}},
        traces={
            "run_aaa": {
                "run_id": "run_aaa",
                "entries": [],
                "verify": {"ok": True, "entries": 0, "reason": "OK"},
            }
        },
    )
    with serve(client) as base:
        for path in ("/", "/api/health", "/api/runs", "/api/runs/run_aaa", "/api/runs/run_aaa/audit"):
            _status, raw, _payload = fetch(base, path)
            for needle in needles:
                assert needle.lower() not in raw.lower(), f"{path} 里出现了 {needle!r}"


def test_index_html_has_no_remote_resource_links() -> None:
    """口径补充：页面**不引任何 CDN**（没有 `http://` / `https://` 外链资源）。

    **为什么**：控制台要**全离线可用** —— 引了 CDN ⇒ 断网就白屏。
    """
    text = console.INDEX_HTML.read_text(encoding="utf-8")
    for bad in ("http://", "https://", "//cdn.", "integrity="):
        assert bad not in text, f"页面里有外链 {bad!r} —— 控制台必须能离线打开"


# ══════════════════════════ 7. 数据源优先级语义 ══════════════════════════


def test_runs_prefers_m1_when_list_endpoint_works(serve) -> None:
    """口径补充：M1 列表接口**可用** ⇒ `source="m1"`（优先 M1 账本）。"""
    client = FakeM1(
        listed=[
            {
                "run_id": "run_m1_1",
                "status": "succeeded",
                "budget": {"used_tokens": 1234},
                "audit": [{"seq": 0, "ts": "2026-11-06T09:25:46.886Z"}],
            }
        ]
    )
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs")
    assert status == 200, raw
    assert payload["source"] == "m1"
    assert payload["runs"][0]["run_id"] == "run_m1_1"
    assert payload["runs"][0]["tokens"] == 1234
    assert payload["runs"][0]["status"] == "succeeded"


def test_empty_m1_list_is_not_treated_as_unavailable(serve) -> None:
    """**`[]` 与 `None` 不是一回事**（与日报同口径）。

    `[]` = 「接口可用，这个窗口一条都没有」⇒ `source="m1"`、`runs=[]`；
    **不许**退回兜底（那会把「查到了 0 条」说成「查不成」）。
    """
    client = FakeM1(listed=[])
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs")
    assert status == 200, raw
    assert payload["source"] == "m1"
    assert payload["runs"] == []


def test_chain_fallback_does_not_fabricate_m1_status(serve) -> None:
    """口径补充：chain 兜底**不编造 M1 状态** ⇒ `status = None`（页面显示「未知」）。

    **为什么**：chain 日志只记「派过这条 run」，**不记 M1 的状态** ⇒
    拿终态事实反推 M1 状态就是**造假**。
    """
    client = FakeM1(listed=None)
    with serve(client) as base:
        status, raw, payload = fetch(base, "/api/runs")
    assert status == 200, raw
    by_id = {run["run_id"]: run for run in payload["runs"]}
    assert by_id["run_aaa"]["status"] is None
    # 终态事实仍然带出来（那是 chain 日志**真有的**东西）。
    assert by_id["run_aaa"]["detail"].get("terminal") == "worker_result"


def test_chain_fallback_dedupes_and_orders_newest_first(serve) -> None:
    """口径补充：chain 兜底**按 run_id 去重**、**新的在前**。"""
    client = FakeM1(listed=None)
    with serve(client) as base:
        _status, _raw, payload = fetch(base, "/api/runs")
    ids = [run["run_id"] for run in payload["runs"]]
    assert len(ids) == len(set(ids)), "同一个 run 不该出现两次"
    assert ids[0] == "run_bbb", "chain 是追加式日志 ⇒ 末尾最新 ⇒ 新的在前"


# ══════════════════════════ 8. 健康条 ══════════════════════════


def test_health_reports_three_services_and_never_fakes_true(serve) -> None:
    """口径补充：`/api/health` 有**三条**健康，且**探不到就是 null**（不假装 true）。

    **怎么保证「不假装」**：本机探不到网关/日报时给 `null`；
    `True` 只能来自**真的探测输出里有那个脚本名**。
    """
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/health")
    assert status == 200, raw
    assert set(["m1", "gateway", "daily"]).issubset(payload.keys())
    for key in ("gateway", "daily"):
        assert payload[key]["running"] in (True, False, None)
    # M1 那边：本机 M1 在不在都行 ⇒ 只断言**形状**。
    assert "ok" in payload["m1"]


def test_probe_processes_never_claims_true_without_evidence(monkeypatch) -> None:
    """**阴性对照**：探测不出进程时 ⇒ `running` 必须是 `None`，**不许是 True**。

    把 `subprocess.run` 打成抛异常 ⇒ 模拟「探测工具不可用」。
    """
    import subprocess as subprocess_mod

    def boom(*args, **kwargs):
        raise OSError("没有这个工具")

    monkeypatch.setattr(subprocess_mod, "run", boom)
    out = console.probe_processes()
    assert out["gateway"]["running"] is None
    assert out["daily"]["running"] is None


# ══════════════════════════ 9. 多线程（真机 bug 回归）══════════════════════════


def test_server_is_threading_so_slow_health_does_not_starve_runs(serve, monkeypatch) -> None:
    """**回归测试**：慢的 `/api/health` **不许饿死** `/api/runs`。

    **这个 bug 是真机踩到的**（2026-11-07）：
    单线程 `HTTPServer` 会被 `/api/health` 的进程探测（PowerShell，约 10 秒）
    **整个占住** ⇒ 页面同时发的 `/api/runs` 排在后面；
    而页面又有 10 秒自动刷新（每次又发一次 health）⇒
    **列表请求被永远饿死，页面左边一直空着**（真浏览器实测 20 秒都没发出去）。

    ⇒ 服务器必须是**多线程**的。
    """
    # 把进程探测变慢（模拟 PowerShell 那 10 秒），但**不真睡 10 秒**。
    def slow_probe() -> dict[str, dict[str, Any]]:
        time.sleep(1.5)
        return {
            "gateway": {"running": True, "detail": "在跑"},
            "daily": {"running": True, "detail": "在跑"},
        }

    monkeypatch.setattr(console, "probe_processes", slow_probe)

    client = FakeM1(listed=None)
    with serve(client) as base:
        # 先占住服务器：health 请求发出去（它会睡 1.5 秒）。
        health_result: list[Any] = []

        def call_health() -> None:
            health_result.append(fetch(base, "/api/health"))

        worker = threading.Thread(target=call_health, daemon=True)
        worker.start()
        time.sleep(0.2)  # 让 health 真的占住一个线程

        # 关键：health 还在跑时，列表**必须**能立刻返回。
        started = time.monotonic()
        status, raw, payload = fetch(base, "/api/runs")
        elapsed = time.monotonic() - started

        worker.join(timeout=10)

    assert status == 200, raw
    assert payload["source"] == "chain_log"
    assert elapsed < 1.2, f"列表被 health 阻塞了 {elapsed:.2f}s —— 服务器不是多线程的"


# ══════════════════════════ 10. 路由兜底 ══════════════════════════


def test_unknown_route_returns_404_json(serve) -> None:
    """口径补充：不认识的路由 ⇒ 404 + JSON（不是 HTML 报错页）。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/nope/nope")
    assert status == 404, raw
    assert payload is not None and "error" in payload


def test_runs_rejects_bad_limit(serve) -> None:
    """口径补充：`limit` 不是数字 ⇒ 400（不假装成 0 条）。"""
    with serve(FakeM1(listed=[])) as base:
        status, raw, payload = fetch(base, "/api/runs?limit=abc")
    assert status == 400, raw
    assert payload is not None and "error" in payload


# ══════════════ T17a：进程探测 30 秒缓存 ══════════════


def test_probe_cache_second_call_does_not_probe_again() -> None:
    """**判据（缓存）**：TTL 内第二次调用 ⇒ **不探测**（不起 PowerShell）。"""
    calls = {"n": 0}

    def fake_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return {
            "gateway": {"running": True, "detail": "在跑"},
            "daily": {"running": False, "detail": "没在跑"},
        }

    clock = {"t": 1000.0}
    cache = console.ProcessProbeCache(
        ttl_s=30.0, now_fn=lambda: clock["t"], probe=fake_probe
    )

    first, cached1, _age = cache.get()
    second, cached2, age2 = cache.get()

    assert calls["n"] == 1, f"TTL 内不该重复探测（探了 {calls['n']} 次）"
    assert cached1 is False, "第一次是现探的 ⇒ 不是缓存"
    assert cached2 is True, "第二次必须命中缓存"
    assert age2 >= 0.0
    assert first == second, "缓存里的内容必须与第一次一致"


def test_probe_cache_reprobes_after_ttl() -> None:
    """**判据（过期）**：超过 TTL ⇒ **重新探测**（缓存不万能）。"""
    calls = {"n": 0}

    def fake_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return {
            "gateway": {"running": True, "detail": "在跑"},
            "daily": {"running": False, "detail": "没在跑"},
        }

    clock = {"t": 1000.0}
    cache = console.ProcessProbeCache(
        ttl_s=30.0, now_fn=lambda: clock["t"], probe=fake_probe
    )

    cache.get()
    clock["t"] += 29.0
    _payload, cached, _age = cache.get()
    assert cached is True, "29 秒时还该命中"
    assert calls["n"] == 1

    clock["t"] += 2.0  # 共 31 秒 ⇒ 过期
    _payload, cached, _age = cache.get()
    assert cached is False, "31 秒时必须重新探测"
    assert calls["n"] == 2


def test_probe_cache_caches_failures_too() -> None:
    """**判据（失败也缓存）**：探测失败 ⇒ **照样缓存**（别每 10 秒重试打爆本机）。"""
    calls = {"n": 0}

    def failing_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        raise RuntimeError("PowerShell 抽风")

    clock = {"t": 1000.0}
    cache = console.ProcessProbeCache(
        ttl_s=30.0, now_fn=lambda: clock["t"], probe=failing_probe
    )

    first, cached1, _ = cache.get()
    second, cached2, _ = cache.get()

    assert calls["n"] == 1, "探测失败也只探一次（失败结果被缓存）"
    assert cached1 is False and cached2 is True
    assert first["gateway"]["running"] is None, "探测失败 ⇒ 说「不知道」"
    assert second == first


def test_probe_cache_cleared_forces_new_probe() -> None:
    """**判据（清缓存）**：`clear()` ⇒ 下次重新探（运维/测试用）。"""
    calls = {"n": 0}

    def fake_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return {
            "gateway": {"running": True, "detail": "在跑"},
            "daily": {"running": False, "detail": "没在跑"},
        }

    cache = console.ProcessProbeCache(ttl_s=30.0, probe=fake_probe)
    cache.get()
    cache.get()
    assert calls["n"] == 1
    cache.clear()
    cache.get()
    assert calls["n"] == 2


def test_health_endpoint_reports_cached_flag_and_age(serve, monkeypatch) -> None:
    """**判据（响应形状）**：`/api/health` 带 `cached` 与 `age_s`。"""
    calls = {"n": 0}

    def fake_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return {
            "gateway": {"running": True, "detail": "在跑"},
            "daily": {"running": False, "detail": "没在跑"},
        }

    monkeypatch.setattr(console, "probe_processes", fake_probe)

    with serve(FakeM1()) as base:
        status, raw, first = fetch(base, "/api/health")
        assert status == 200, raw
        assert first["cached"] is False, "第一次是现探的"
        assert first["age_s"] == 0.0

        _status, _raw, second = fetch(base, "/api/health")
        assert second["cached"] is True, "第二次必须命中缓存"
        assert second["age_s"] >= 0.0

    assert calls["n"] == 1, f"两次 health 只该探 1 次（探了 {calls['n']} 次）"


def test_health_page_polling_three_times_probes_once(serve, monkeypatch) -> None:
    """**判据（页面轮询）**：页面 10 秒轮询 3 次 ⇒ **只探测 1 次**。

    页面（`index.html`）每 10 秒自动刷一次 ⇒ 3 次轮询落在 30 秒缓存内
    ⇒ 只起 **1** 个 PowerShell（原来每 10 秒起一个）。
    """
    calls = {"n": 0}

    def fake_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return {
            "gateway": {"running": True, "detail": "在跑"},
            "daily": {"running": False, "detail": "没在跑"},
        }

    monkeypatch.setattr(console, "probe_processes", fake_probe)

    with serve(FakeM1()) as base:
        for _ in range(3):
            status, raw, _payload = fetch(base, "/api/health")
            assert status == 200, raw

    assert calls["n"] == 1, f"轮询 3 次只该探 1 次（探了 {calls['n']} 次）"


def test_health_probe_cache_is_shared_between_requests(serve, monkeypatch) -> None:
    """**判据（缓存挂在 app 上）**：缓存**跨请求共享**（不是每个请求一份）。"""
    calls = {"n": 0}

    def fake_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return {
            "gateway": {"running": True, "detail": "在跑"},
            "daily": {"running": False, "detail": "没在跑"},
        }

    monkeypatch.setattr(console, "probe_processes", fake_probe)

    with serve(FakeM1()) as base:
        for _ in range(5):
            fetch(base, "/api/health")

    assert calls["n"] == 1, f"5 次请求只该探 1 次（探了 {calls['n']} 次）"
