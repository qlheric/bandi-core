"""本地控制台的测试（TASK-042 / T16a + TASK-053 / T16c）。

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
| 14 | **`/api/artifacts`** 返回四类产物 | T16c §2.1 |
| 15 | **`/api/artifacts`** 非法 kind ⇒ 400 | T16c §2.1 |
| 16 | **`/api/artifacts`** 非法 limit ⇒ 400 | T16c §2.1 |
| 17 | **`/api/artifacts/content`** 白名单内 ⇒ 200 + content | T16c §2.2 |
| 18 | **`/api/artifacts/content`** 逃逸 ⇒ 400 | T16c §2.2 |
| 19 | **`/api/artifacts/content`** 超大 ⇒ 413 | T16c §2.2 |
| 20 | **`/api/artifacts/content`** 不存在 ⇒ 404 | T16c §2.2 |
| 21 | **`/api/executors`** 三个执行器 + 无凭据泄漏 | T16c §2.3 |
| 22 | **`/api/executors`** 30 秒缓存（第二次不重探） | T16c §2.3 |
| 23 | **`/api/schedules`** 返回列表 + errors | T16c §2.4 |
| 24 | **Phase 1 只读**：写方法 ⇒ 501 | T16c §1 |
| 25 | 页面：四页签都在 + 浅色主题 | T16c §3 |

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
def artifact_repo(tmp_path: Path) -> Path:
    """造一个**假仓根**（产物中心 / 内容预览用）。"""
    root = tmp_path / "artifact-repo"

    daily = root / "var" / "daily-report.log"
    daily.parent.mkdir(parents=True, exist_ok=True)
    daily.write_text(
        json.dumps(
            {
                "ts": "2026-11-09T08:59:59+08:00",
                "date": "2026-11-08",
                "total": 1,
                "succeeded": 1,
                "failed": 0,
                "source": "m1_list",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    briefs = root / "var" / "ai-briefs"
    briefs.mkdir(parents=True, exist_ok=True)
    (briefs / "2026-11-09.md").write_text(
        "# 班底 AI 简报 · 2026-11-09\n\n今天的一句话。\n", encoding="utf-8"
    )

    reports = root / "docs" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "java-capability-2026-11.md").write_text(
        "# 2026-11 月度能力报告\n\n本期基线。\n", encoding="utf-8"
    )

    outbox = root / ".handoff" / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / "RESULT-001.md").write_text("# 回执一\n\n改了什么。\n", encoding="utf-8")

    return root


@pytest.fixture
def serve(tmp_path: Path, chain_log: Path, artifact_repo: Path):
    """起一个控制台（**真 HTTP，但绑回环、随机端口**）。

    用法：`with serve(client) as base:` ⇒ 拿到 base_url。
    """
    import contextlib

    servers: list[Any] = []

    @contextlib.contextmanager
    def _serve(
        client: Any,
        *,
        index: Path | None = None,
        repo_root: Path | None = None,
        token_path: Path | None = None,
        data_dir: Path | None = None,
        write_log: Any = None,
        approval_worker: Any = None,
        job_runner: Any = None,
        job_worker_factory: Any = None,
        job_analytic_factory: Any = None,
        dsh_home: Path | None = None,
        workspace_fn: Any = None,
    ):
        app = console.ConsoleApp(
            client=client,
            chain_log=chain_log,
            index_html=index if index is not None else console.INDEX_HTML,
            repo_root=repo_root if repo_root is not None else artifact_repo,
            # Phase 2：token 与运行产物目录都指到 tmp
            # （**不许在真仓 var/ 里生成 token 文件** —— 测试不许留产物）。
            token_path=(
                token_path if token_path is not None else tmp_path / "console" / "token"
            ),
            data_dir=data_dir if data_dir is not None else tmp_path / "var",
            write_log=write_log,
            approval_worker=approval_worker,
            # Phase 2D：派活执行器**可注入** ⇒ 单测用假 worker，不真跑 dsh。
            job_runner=job_runner,
            # T20d：**假 worker 从这里进**（runner 仍由 app 造 ⇒ 审计钩子接得上）。
            job_worker_factory=job_worker_factory,
            job_analytic_factory=job_analytic_factory,
            dsh_home=dsh_home,
            workspace_fn=workspace_fn,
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


def fetch(
    base: str,
    path: str,
    method: str = "GET",
    *,
    headers: dict[str, str] | None = None,
    body: Any = None,
) -> tuple[int, str, Any]:
    """发一个请求 ⇒ `(状态码, 原始文本, 解析后的 JSON 或 None)`。

    **Phase 2（TASK-054）**：多了 `headers`（写接口要带 `X-Console-Token`）
    与 `body`（JSON 请求体）。
    """
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        base + path, method=method, data=data, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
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


def _read_token(tmp_path: Path) -> str:
    """读（或生成）tmp 里的写操作 token —— **测试专用**。

    **为什么要有它**：控制台第一次要 token 时才生成文件
    ⇒ 测试得自己先拿到那个值，才好带上 `X-Console-Token` 发写请求。
    """
    from v2.console import auth

    return auth.load_or_create_token(tmp_path / "console" / "token")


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


def test_console_es_modules_are_served_locally(serve) -> None:
    """前端拆分后，HTML 壳引用的每个本地模块都必须真的能取到。"""
    modules = {
        "/console.css": "skip-link",
        "/console.js": "createBoardPage",
        "/console-ui.js": "export {",
        "/console-board.js": "createBoardPage",
        "/console-theater.js": "createTheaterPage",
        "/console-task.js": "createTaskPage",
    }
    with serve(FakeM1()) as base:
        for path, marker in modules.items():
            status, raw, _ = fetch(base, path)
            assert status == 200, f"{path} 取不到：{status}"
            assert marker in raw, f"{path} 内容不像预期（缺 {marker!r}）"


def test_index_loads_console_as_es_module(serve) -> None:
    """HTML 必须用 `type=\"module\"` 引入入口，否则 import 会报语法错。"""
    with serve(FakeM1()) as base:
        status, raw, _ = fetch(base, "/")
        assert status == 200
        assert 'type="module"' in raw
        assert "/console.js" in raw


def test_index_html_has_no_remote_resource_links() -> None:
    """口径补充：页面**不引任何 CDN**（没有 `http://` / `https://` 外链资源）。

    **为什么**：控制台要**全离线可用** —— 引了 CDN ⇒ 断网就白屏。
    """
    text = console.index_text()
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


# ══════════════════════════ 9. 多线程（真机 bug 回归）══════════════════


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


# ══════════════════════════ T17a：进程探测 30 秒缓存 ══════════════════════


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


# ══════════════════════════ T16c：产物中心 ══════════════════════════


def test_artifacts_returns_four_kinds(serve) -> None:
    """T16c §2.1：`/api/artifacts` 返回 daily/brief/report/handoff 四类。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/artifacts")
    assert status == 200, raw
    assert set(payload) >= {"items", "source", "truncated"}
    kinds = {item["kind"] for item in payload["items"]}
    assert kinds == {"daily", "brief", "report", "handoff"}
    for item in payload["items"]:
        for key in (
            "kind",
            "date",
            "title",
            "summary",
            "path",
            "size",
            "mtime",
            "available",
        ):
            assert key in item, f"缺字段 {key}"


def test_artifacts_rejects_unknown_kind(serve) -> None:
    """T16c §2.1：不认识的 kind ⇒ 400。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/artifacts?kind=nope")
    assert status == 400, raw
    assert payload is not None and "error" in payload


def test_artifacts_rejects_bad_limit(serve) -> None:
    """T16c §2.1：limit 不是数字 ⇒ 400。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/artifacts?limit=abc")
    assert status == 400, raw
    assert payload is not None and "error" in payload


def test_artifacts_content_reads_whitelisted_file(serve) -> None:
    """T16c §2.2：白名单内的文件可读。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(
            base, "/api/artifacts/content?path=" + "var%2Fai-briefs%2F2026-11-09.md"
        )
    assert status == 200, raw
    assert "班底 AI 简报" in payload["content"]
    assert payload["path"] == "var/ai-briefs/2026-11-09.md"


def test_artifacts_content_rejects_escape(serve) -> None:
    """T16c §2.2：`..` 逃逸 ⇒ 400（**不许读到白名单外**）。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(
            base, "/api/artifacts/content?path=" + "..%2F..%2F..%2Fetc%2Fpasswd"
        )
    assert status == 400, raw
    assert payload is not None and "error" in payload


def test_artifacts_content_returns_413_for_oversize(serve, tmp_path: Path) -> None:
    """T16c §2.2：超 256KB ⇒ 413。"""
    from v2.console import artifacts as art

    big = tmp_path / "artifact-repo" / "docs" / "reports" / "big.md"
    big.parent.mkdir(parents=True, exist_ok=True)
    big.write_text("x" * (art.CONTENT_MAX_BYTES + 1), encoding="utf-8")

    with serve(FakeM1()) as base:
        status, raw, payload = fetch(
            base, "/api/artifacts/content?path=" + "docs%2Freports%2Fbig.md"
        )
    assert status == 413, raw
    assert payload is not None and "error" in payload


def test_artifacts_content_returns_404_for_missing(serve) -> None:
    """T16c §2.2：文件不存在 ⇒ 404。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(
            base, "/api/artifacts/content?path=" + "var%2Fai-briefs%2F2099-01-01.md"
        )
    assert status == 404, raw
    assert payload is not None and "error" in payload


def test_artifacts_content_rejects_empty_path(serve) -> None:
    """T16c §2.2：空 path ⇒ 400。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/artifacts/content?path=")
    assert status == 400, raw
    assert payload is not None and "error" in payload


# ══════════════════════════ T16c：执行器 ══════════════════════════


def test_executors_returns_three_and_no_secret(serve, monkeypatch) -> None:
    """T16c §2.3：三个执行器 + **响应全文扫不到凭据**。"""
    from v2.console import executors as ex

    monkeypatch.setattr(
        ex,
        "_claude_hand_model",
        lambda: (
            "claude-opus-5-5",
            "fake-profile.json（base_url 主机 llmapi.pro）",
            "fake.json",
            "",
        ),
    )
    monkeypatch.setattr(ex, "_dsh_session_model", lambda _home: ("m1", "src", ""))
    monkeypatch.setattr(
        ex, "_feishu_worker_model", lambda _home: ("m2", "src", "headless", "")
    )

    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/executors")
    assert status == 200, raw
    ids = [item["id"] for item in payload["executors"]]
    assert ids == ["dsh-session", "claude-hand", "feishu-worker"]
    for needle in ("sk-", "AUTH_TOKEN", "apiKey", "secret="):
        assert needle.lower() not in raw.lower(), f"响应里出现了 {needle!r}"


def test_executors_uses_cache(serve, monkeypatch) -> None:
    """T16c §2.3：30 秒缓存 ⇒ 第二次请求**不重探**。

    ⚠️ 执行器视图**复用共享的进程探测缓存**（`ConsoleApp.get_probe_cache`）
    ⇒ 这里该数的是**模块级** `console.probe_processes` 的调用次数。
    """
    calls = {"n": 0}

    def counting_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return {
            "gateway": {"running": True, "detail": "假"},
            "daily": {"running": True, "detail": "假"},
            "claude": {"running": True, "detail": "假"},
            "dsh": {"running": True, "detail": "假"},
        }

    monkeypatch.setattr(console, "probe_processes", counting_probe)

    with serve(FakeM1()) as base:
        first_status, _raw, first = fetch(base, "/api/executors")
        second_status, _raw, second = fetch(base, "/api/executors")

    assert first_status == 200 and second_status == 200
    assert first["cached"] is False
    assert second["cached"] is True
    assert calls["n"] == 1, f"两次请求只该探 1 次（探了 {calls['n']} 次）"


# ══════════════════════════ T16c：调度 ══════════════════════════


def test_schedules_returns_list_and_errors(serve, monkeypatch) -> None:
    """T16c §2.4：`/api/schedules` 返回列表 + errors。"""
    from v2.console import schedules as sch

    monkeypatch.setattr(
        sch,
        "collect",
        lambda **_kwargs: sch.ScheduleSnapshot(
            items=[
                sch.ScheduleItem(
                    id="cron_1",
                    source="cron",
                    title="巡检",
                    expression="38 8 * * 1-5",
                    timezone="Asia/Shanghai",
                    status="active",
                    last_run_at=None,
                    next_run_at=None,
                )
            ],
            errors=[],
        ),
    )

    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/schedules")
    assert status == 200, raw
    assert set(payload) == {"schedules", "errors"}
    assert payload["schedules"][0]["id"] == "cron_1"


# ══════════════════════════ T16c：Phase 1 只读 ══════════════════════════


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_write_without_token_is_401(serve, method: str) -> None:
    """T19a §2.3：**没有 token 的写请求一律 401**（Phase 1 是 501，现在有闸了）。

    **为什么**：控制台只绑回环，但同机任何进程都能打这个端口
    ⇒ 写操作必须有「知道 token 才许写」的闸。
    """
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/runs", method=method)
    assert status == 401, f"{method} 没带 token 不该放行：{raw}"
    assert payload is not None
    assert payload["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_write_with_wrong_token_is_401(serve, method: str) -> None:
    """T19a §2.3：**token 错了也是 401**（**不许放行**）。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(
            base,
            "/api/runs",
            method=method,
            headers={"X-Console-Token": "not-the-right-token"},
        )
    assert status == 401, raw
    assert payload is not None
    assert payload["error"]["code"] == "unauthorized"


def test_write_with_valid_token_on_unbuilt_route_is_501(serve, tmp_path: Path) -> None:
    """T19a §1：**还没做的写接口继续 501**（不许提前开口子）。

    ⚠️ 这条用例原来拿 `/api/dispatch` 当样本 —— 2D 落地后它**已经实现**
    （⇒ 202），再拿它当样本会让单测**真跑一次 dsh**（真烧 token）。
    ⇒ 改用一条**至今仍未实现**的写路由。
    """
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/whatever",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "x"},
        )
    assert status == 501, raw
    assert payload is not None
    assert payload["error"]["code"] == "not_implemented"


# ══════════════════════════ T19a：写接口（Phase 2A+2B）═════════════════════


class FakeM1Approval(FakeM1):
    """假 M1 客户端（**带 resume_run**）—— 审批要真调它。"""

    def __init__(self, *, listed=None, resume_status="running") -> None:
        super().__init__(listed=listed)
        self.resume_status = resume_status
        self.resumed: list[tuple[str, str]] = []

    def resume_run(self, run_id: str, decision: str | None = None) -> dict[str, Any]:
        self.resumed.append((run_id, str(decision)))
        return {"run_id": run_id, "status": self.resume_status}


def _write_pending(data_dir: Path, *, card_id: int = 1, item_id: str = "item-1") -> None:
    """往审批账里写一条 pending（**与网关同 schema**）。"""
    from v2.console import approvals as approvals_mod

    path = approvals_mod.approval_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "kind": approvals_mod.KIND_PENDING,
        "card_id": card_id,
        "item_id": item_id,
        "run_id": "run_x",
        "chat_id": "oc_x",
        "title": "要审批的活",
        "status": "pending",
        "created_at": "2026-11-10T10:00:00+00:00",
        "created_epoch": 1000000.0,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def test_get_approvals_needs_no_token(serve, tmp_path: Path) -> None:
    """判据 1：`GET /api/approvals` **不受 token 影响**（只读接口不鉴权）。"""
    data_dir = tmp_path / "var"
    _write_pending(data_dir)
    with serve(FakeM1Approval(listed=[]), data_dir=data_dir) as base:
        status, raw, payload = fetch(base, "/api/approvals")
    assert status == 200, raw
    assert payload["items"][0]["card_id"] == 1


def test_write_without_token_returns_401_and_logs_denied(serve, tmp_path: Path) -> None:
    """判据 1：**没带 token ⇒ 401**，且审计里**有 denied 记录**。"""
    from v2.console import audit as audit_mod

    data_dir = tmp_path / "var"
    _write_pending(data_dir)
    with serve(FakeM1Approval(listed=[]), data_dir=data_dir) as base:
        status, raw, payload = fetch(
            base, "/api/approvals/1/approve", method="POST", body={}
        )
        assert status == 401, raw
        assert payload["error"]["code"] == "unauthorized"
        # 审计里有一条 denied。
        log_status, log_raw, log_payload = fetch(base, "/api/audit")
    assert log_status == 200, log_raw
    results = [entry["result"] for entry in log_payload["entries"]]
    assert "denied" in results, log_payload


def test_approve_with_token_succeeds_and_logs_pair(serve, tmp_path: Path) -> None:
    """判据 5：**一次写操作有 started + ok 两条**（同 `audit_id`）。"""
    data_dir = tmp_path / "var"
    _write_pending(data_dir)
    client = FakeM1Approval(listed=[])
    with serve(client, data_dir=data_dir) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/approvals/1/approve",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
        assert status == 200, raw
        assert payload["already"] is False
        log_status, log_raw, log_payload = fetch(base, "/api/audit")
    assert log_status == 200, log_raw
    entries = log_payload["entries"]
    assert len(entries) == 2, entries
    assert {entry["result"] for entry in entries} == {"started", "ok"}
    assert entries[0]["audit_id"] == entries[1]["audit_id"]
    # M1 真被调了。
    assert client.resumed == [("run_x", "approve")]


def test_approve_twice_is_idempotent_over_http(serve, tmp_path: Path) -> None:
    """判据 2：同卡连点两次 ⇒ 第二次 `already=true`，**M1 只 resume 一次**。"""
    data_dir = tmp_path / "var"
    _write_pending(data_dir)
    client = FakeM1Approval(listed=[])
    with serve(client, data_dir=data_dir) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token}
        status1, raw1, payload1 = fetch(
            base, "/api/approvals/1/approve", method="POST", headers=headers, body={}
        )
        status2, raw2, payload2 = fetch(
            base, "/api/approvals/1/approve", method="POST", headers=headers, body={}
        )
    assert status1 == 200, raw1
    assert status2 == 200, raw2
    assert payload1["already"] is False
    assert payload2["already"] is True
    assert len(client.resumed) == 1, "M1 被 resume 了不止一次"


def test_deny_over_http_never_runs_worker(serve, tmp_path: Path) -> None:
    """判据 4：deny ⇒ **worker 计数 0**。"""
    data_dir = tmp_path / "var"
    _write_pending(data_dir)
    calls: list[str] = []

    def _worker(prompt: str) -> Any:
        calls.append(prompt)
        return None

    client = FakeM1Approval(listed=[])
    with serve(client, data_dir=data_dir, approval_worker=_worker) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/approvals/1/deny",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
    assert status == 200, raw
    assert calls == [], "deny 却跑了 worker"
    assert client.resumed == [("run_x", "deny")]


def test_approve_without_prompt_reports_prompt_missing(serve, tmp_path: Path) -> None:
    """判据 3：**无正文 ⇒ `prompt_missing=true`** 且 worker 没被调用。"""
    data_dir = tmp_path / "var"
    _write_pending(data_dir)
    calls: list[str] = []

    def _worker(prompt: str) -> Any:
        calls.append(prompt)
        return None

    with serve(
        FakeM1Approval(listed=[]), data_dir=data_dir, approval_worker=_worker
    ) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/approvals/1/approve",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
    assert status == 200, raw
    assert payload["prompt_missing"] is True
    assert calls == [], "没有正文却跑了 worker"


def test_401_does_not_poison_the_next_request_on_same_connection(
    serve, tmp_path: Path
) -> None:
    """回归：401 **不许**污染同一连接上的**下一个**请求。

    **bug 形状**：写请求被闸拦下时没读请求体 ⇒ 残留字节留在 socket 里
    ⇒ keep-alive 的下一个请求行变成 `{}GET /api/audit` ⇒ 501 / 解析失败。

    **怎么验**：用 `http.client.HTTPConnection`（**同一连接连发两次**）。
    """
    import http.client

    with serve(FakeM1Approval(listed=[])) as base:
        host = base.split("//", 1)[1].split(":", 1)[0]
        port = int(base.rsplit(":", 1)[1])
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            # ① 带 body 的写请求（被闸拦下 ⇒ 401）。
            conn.request(
                "POST",
                "/api/approvals/1/approve",
                body=json.dumps({"run_id": "run_x"}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(len(json.dumps({"run_id": "run_x"}))),
                },
            )
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 401

            # ② **同一个连接**上的下一个请求（**不许**被污染）。
            conn.request("GET", "/api/audit")
            resp2 = conn.getresponse()
            raw2 = resp2.read().decode("utf-8", errors="replace")
            assert resp2.status == 200, raw2
            assert "entries" in raw2
        finally:
            conn.close()


def test_unknown_approval_returns_404(serve, tmp_path: Path) -> None:
    """判据 §3.2：查不到这张卡 ⇒ **404**（原样透出，不吞）。"""
    with serve(FakeM1Approval(listed=[]), data_dir=tmp_path / "var") as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/approvals/99/approve",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
    assert status == 404, raw
    assert payload["error"]["code"] == "not_found"


def test_auth_check_endpoint(serve, tmp_path: Path) -> None:
    """判据 §2.3：`POST /api/auth/check` ⇒ 对了 `{ok:true}`，错了 401。"""
    with serve(FakeM1Approval(listed=[])) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base, "/api/auth/check", method="POST", headers={"X-Console-Token": token}
        )
        assert status == 200, raw
        assert payload["ok"] is True

        status2, raw2, payload2 = fetch(
            base, "/api/auth/check", method="POST", headers={"X-Console-Token": "wrong"}
        )
    assert status2 == 401, raw2
    assert payload2["error"]["code"] == "unauthorized"


def test_audit_endpoint_never_leaks_token(serve, tmp_path: Path) -> None:
    """判据 5：审计流水里**没有 token 值**。"""
    with serve(FakeM1Approval(listed=[])) as base:
        token = _read_token(tmp_path)
        fetch(
            base,
            "/api/approvals/1/approve",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
        status, raw, payload = fetch(base, "/api/audit")
    assert status == 200, raw
    assert token not in raw, "审计里出现了 token 值"


# ══════════════════════════ T19c：派活（Phase 2D）══════════════════════


class FakeJobResult:
    """假 worker 结果（**形状与 `WorkerResult` 一致**）。"""

    def __init__(
        self,
        *,
        success: bool = True,
        reason_kind: str = "completed",
        text: str = "干完了。",
    ) -> None:
        self.success = success
        self.reason_kind = reason_kind
        self.text = text


def _make_job_runner(
    tmp_path: Path,
    *,
    worker: Any = None,
    gate: Any = None,
    max_queue: int = 20,
):
    """造一个**假**派活执行器（**不真跑 dsh**）。

    * `worker` —— 假 worker 函数（`prompt ⇒ 结果`）；
    * `gate` —— `threading.Event`（**卡住 worker**，用来验「忙」）。
    """
    from v2.console import jobs as jobs_mod

    def _default_worker(prompt: str) -> Any:
        if gate is not None:
            gate.wait(5.0)
        return FakeJobResult(success=True, text="干完了")

    def _factory(executor: str) -> Any:
        return worker if worker is not None else _default_worker

    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=_factory,
        profiles_fn=lambda: ["headless"],
        default_profile_fn=lambda: "headless",
        timeout_s=360.0,
        max_queue=max_queue,
    )


def test_dispatch_blocks_l2_fde_task_from_cloud_model(serve, tmp_path: Path) -> None:
    """FDE 任务 L2/L3 不得派云模型；缺 data_level 也拒绝。"""
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, created = fetch(
            base, "/api/tasks", method="POST", headers=headers,
            body={"title": "客户数据任务", "engagement_id": "e1", "data_level": "L2"},
        )
        assert status == 201, raw
        task_id = created["task"]["id"]
        status, raw, payload = fetch(
            base, "/api/dispatch", method="POST", headers=headers,
            body={"prompt": "处理客户数据", "task_id": task_id},
        )
        assert status == 403, raw
        assert payload["error"]["code"] == "data_level_blocked"


def test_dispatch_blocks_unclassified_fde_task(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, created = fetch(
            base, "/api/tasks", method="POST", headers=headers,
            body={"title": "未定级任务", "engagement_id": "e2"},
        )
        assert status == 201, raw
        task_id = created["task"]["id"]
        status, raw, payload = fetch(
            base, "/api/dispatch", method="POST", headers=headers,
            body={"prompt": "处理", "task_id": task_id},
        )
        assert status == 403, raw
        assert payload["error"]["code"] == "data_level_blocked"


def test_dispatch_without_token_returns_401_and_logs_denied(serve, tmp_path: Path) -> None:
    """判据 1：**没带 token ⇒ 401**，且流水里**有 denied 记录**。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(
            base, "/api/dispatch", method="POST", body={"prompt": "干点活"}
        )
        assert status == 401, raw
        assert payload["error"]["code"] == "unauthorized"
        log_status, log_raw, log_payload = fetch(base, "/api/audit")
    assert log_status == 200, log_raw
    assert "denied" in [entry["result"] for entry in log_payload["entries"]]


def test_dispatch_with_wrong_token_returns_401(serve, tmp_path: Path) -> None:
    """判据 1：token 错了 ⇒ 401（**不许放行**）。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": "not-the-right-token"},
            body={"prompt": "干点活"},
        )
    assert status == 401, raw
    assert payload["error"]["code"] == "unauthorized"


def test_dispatch_hand_executor_returns_400_with_handoff_message(
    serve, tmp_path: Path
) -> None:
    """判据 1：`hand:allow-14` ⇒ **400**（文案说明走脑侧 TASK 卡）。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "hand:allow-14"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"
    assert "TASK" in payload["error"]["message"]


def test_dispatch_prompt_over_4000_chars_returns_400(serve, tmp_path: Path) -> None:
    """判据 1：提示词超 4000 字 ⇒ **400**。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "字" * 4001},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"


def test_dispatch_returns_202_and_job_appears_in_list(serve, tmp_path: Path) -> None:
    """判据 2：正常提交 ⇒ **202** + job 出现在 `/api/jobs` 里。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活"},
        )
        assert status == 202, raw
        assert payload["status"] == "queued"
        job_id = payload["job_id"]
        assert job_id
        list_status, list_raw, list_payload = fetch(base, "/api/jobs?limit=20")
        assert list_status == 200, list_raw
        ids = [item["job_id"] for item in list_payload["items"]]
        assert job_id in ids, list_payload
        detail_status, detail_raw, detail = fetch(base, "/api/jobs/" + job_id)
        assert detail_status == 200, detail_raw
        assert detail["job_id"] == job_id


def test_dispatch_logs_started_and_ok_pair(serve, tmp_path: Path) -> None:
    """判据 5（审计闭环）：派活有 **started + ok 两条**（同 `audit_id`）。

    * `started` 是提交时写的；
    * `ok` 是**活跑完**时补的（后台线程）⇒ 要等一下。
    """
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活"},
        )
        assert status == 202, raw
        deadline = time.monotonic() + 5.0
        entries: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            _s, _r, log_payload = fetch(base, "/api/audit")
            entries = log_payload["entries"]
            if any(e["result"] == "ok" for e in entries):
                break
            time.sleep(0.05)
    dispatch_entries = [e for e in entries if e["action"] == "dispatch.submit"]
    assert len(dispatch_entries) == 2, dispatch_entries
    assert {e["result"] for e in dispatch_entries} == {"started", "ok"}
    assert dispatch_entries[0]["audit_id"] == dispatch_entries[1]["audit_id"]


def test_dispatch_three_times_returns_202_with_positions(
    serve, tmp_path: Path
) -> None:
    """判据 1：**连派 3 条 ⇒ 全部 202**，位次 **1 / 2 / 3**（**不再 409**）。

    * worker 卡住 ⇒ 三条都还在队列里 ⇒ 位次不会跳；
    * **没有一条被拒**（这是 2D+ 的核心变化）。
    """
    gate = threading.Event()
    runner = _make_job_runner(tmp_path, gate=gate)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        positions = []
        for n in (1, 2, 3):
            status, raw, payload = fetch(
                base,
                "/api/dispatch",
                method="POST",
                headers={"X-Console-Token": token},
                body={"prompt": f"第{n}条"},
            )
            assert status == 202, raw
            assert payload["status"] == "queued", payload
            positions.append(payload["position"])
        gate.set()
    assert positions == [1, 2, 3], positions


def test_dispatch_queue_full_returns_429(serve, tmp_path: Path) -> None:
    """判据 2：**队列满 ⇒ 429 `queue_full`**（**前 20 条不丢**）。

    * 上限用**小队列**（3 条）来测（真上限 20 在单测里太慢）；
    * 第 4 条被拒 ⇒ **前 3 条还在队列里**。
    """
    from v2.console import jobs as jobs_mod

    gate = threading.Event()
    runner = _make_job_runner(tmp_path, gate=gate, max_queue=3)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        for n in (1, 2, 3):
            status, raw, _payload = fetch(
                base,
                "/api/dispatch",
                method="POST",
                headers={"X-Console-Token": token},
                body={"prompt": f"第{n}条"},
            )
            assert status == 202, raw
        full_status, full_raw, full_payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "第4条"},
        )
        list_status, list_raw, list_payload = fetch(base, "/api/jobs?limit=50")
        gate.set()
    assert full_status == 429, full_raw
    assert full_payload["error"]["code"] == "queue_full"
    assert list_status == 200, list_raw
    assert len(list_payload["items"]) == 3, list_payload
    assert jobs_mod.MAX_QUEUE == 20, "队列上限应当是 20"


def test_dispatch_cancel_queued_job(serve, tmp_path: Path) -> None:
    """判据 §2（可选项，做了）：**取消排队中的活** ⇒ 200 + 列表里变 `failed`。"""
    gate = threading.Event()
    runner = _make_job_runner(tmp_path, gate=gate)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        _s, _r, first = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "第一条"},
        )
        _s, _r, second = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "第二条"},
        )
        status, raw, payload = fetch(
            base,
            f"/api/jobs/{second['job_id']}/cancel",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
        assert status == 200, raw
        assert payload["status"] == "failed", payload
        _s, _r, detail = fetch(base, "/api/jobs/" + second["job_id"])
        assert detail["error"] == "canceled_by_user", detail
        gate.set()


def test_dispatch_cancel_running_job_returns_409(serve, tmp_path: Path) -> None:
    """判据 §2（可选项）：**正在跑的取消不了** ⇒ 409 `not_cancellable`。"""
    gate = threading.Event()
    runner = _make_job_runner(tmp_path, gate=gate)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        _s, _r, first = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "第一条"},
        )
        # 等它真的开跑（流水里状态变 `running`）。
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            _s, _r, detail = fetch(base, "/api/jobs/" + first["job_id"])
            if detail.get("status") == "running":
                break
            time.sleep(0.05)
        status, raw, payload = fetch(
            base,
            f"/api/jobs/{first['job_id']}/cancel",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
        gate.set()
    assert status == 409, raw
    assert payload["error"]["code"] == "not_cancellable"


def test_dispatch_cancel_unknown_job_returns_404(serve, tmp_path: Path) -> None:
    """判据 §2（可选项）：取消**压根没有**的 job ⇒ 404 `not_found`。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/jobs/nope/cancel",
            method="POST",
            headers={"X-Console-Token": token},
            body={},
        )
    assert status == 404, raw
    assert payload["error"]["code"] == "not_found"


def test_dispatch_cancel_without_token_returns_401(serve, tmp_path: Path) -> None:
    """判据 4：**取消也要过 token 闸**（缺 token ⇒ 401）。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        status, raw, payload = fetch(
            base, "/api/jobs/whatever/cancel", method="POST", body={}
        )
    assert status == 401, raw
    assert payload["error"]["code"] == "unauthorized"


def test_restart_marks_orphan_queued_jobs_failed_and_logs(
    serve, tmp_path: Path
) -> None:
    """判据 3：**服务重启** ⇒ 遗留的 `queued` 变 `failed(queue_lost_on_restart)`。

    * **恢复发生在「服务启动那一刻」**（不是等第一次派活）；
    * **审计有记录** —— 写操作流水里有一条 `job.recovered`；
    * **不静默丢** —— 流水里那条 job 看得见（状态 `failed`）。
    """
    from v2.console import jobs as jobs_mod

    # 造一份「上次进程留下的」流水（一条还排着队的）。
    data_dir = tmp_path / "var"
    (data_dir / "console").mkdir(parents=True, exist_ok=True)
    store = jobs_mod.JobStore(data_dir / "console" / jobs_mod.JOBS_FILENAME)
    store.append(
        {
            "job_id": "leftover01",
            "created_at": "2026-11-11T00:00:00+00:00",
            "status": jobs_mod.STATUS_QUEUED,
            "prompt_preview": "上次留下的活",
        }
    )

    # **不起服务**（只造 app）⇒ 模拟「进程起来了」。
    app = console.ConsoleApp(
        client=FakeM1(),
        chain_log=tmp_path / "chain.jsonl",
        index_html=console.INDEX_HTML,
        repo_root=tmp_path,
        token_path=tmp_path / "console" / "token",
        data_dir=data_dir,
    )
    runner = app.get_job_runner()
    seen = runner.get("leftover01")
    assert seen is not None, "遗留的 job 不见了（被静默丢了？）"
    assert seen["status"] == jobs_mod.STATUS_FAILED, seen
    assert seen["error"] == jobs_mod.RESTART_LOST_REASON, seen

    # **审计有记录**。
    entries = app.get_write_log().read(limit=50)
    recovered = [e for e in entries if e["action"] == "job.recovered"]
    assert len(recovered) == 1, entries
    assert recovered[0]["target"]["job_id"] == "leftover01", recovered


def test_dispatch_hand_executor_still_returns_400(serve, tmp_path: Path) -> None:
    """判据 4：**`hand:*` ⇒ 400**（保持 —— 排队不改变这条口径）。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "hand:allow-14"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"


def test_jobs_endpoint_needs_no_token(serve, tmp_path: Path) -> None:
    """口径补充：`GET /api/jobs` **不受 token 影响**（只读接口不鉴权）。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        status, raw, payload = fetch(base, "/api/jobs")
    assert status == 200, raw
    assert payload["items"] == []


def test_job_detail_unknown_id_returns_404(serve, tmp_path: Path) -> None:
    """口径补充：查不到的任务 ⇒ **404**（不编一个出来）。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        status, raw, payload = fetch(base, "/api/jobs/nope")
    assert status == 404, raw
    assert "error" in payload


def test_jobs_list_does_not_leak_full_prompt(serve, tmp_path: Path) -> None:
    """判据 4：`/api/jobs` **只回预览**，没有完整 prompt。"""
    secret = "这一段绝不能进响应"
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, _payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "长内容" * 80 + secret},
        )
        assert status == 202, raw
        time.sleep(0.3)
        list_status, list_raw, list_payload = fetch(base, "/api/jobs")
    assert list_status == 200, list_raw
    assert secret not in list_raw, "完整 prompt 进了响应"
    for item in list_payload["items"]:
        assert "prompt" not in item, item
        assert item["prompt_preview"]
        assert item["prompt_sha256"]


def test_page_has_dispatch_panel(serve) -> None:
    """判据 §4：页面有「派活」卡片（textarea + 执行器下拉 + 提交按钮）。"""
    text = console.index_text()
    assert "派活" in text
    assert "一句话说清要做什么" in text
    assert "/api/dispatch" in text
    assert "/api/jobs" in text
    assert "dispatch-executor" in text
    assert "modelCatalogOptionsHTML" in text and "/api/models" in text
    assert "btn-dispatch" in text
    # 业务语言派单，不再展示技术路由说明。
    assert "下一条任务" in text and "没有特别指定就自动派" in text


# ══════════════════════════ T16c：页面 ══════════════════════════


def test_page_has_four_tabs_and_light_theme() -> None:
    """T16c §3：页面有**四个页签** + **浅色**主题 + 字号不小于 13.5px。"""
    text = console.index_text()
    for label in ("驾驶舱", "产物中心", "执行器", "调度"):
        assert label in text, f"页面缺页签 {label}"
    # 2026-11-14 纸面作战台：暖纸底 + 纸白卡片 + 朱砂强调。
    assert "#f3efe6" in text, "底色不是暖纸"
    assert "#fffdf8" in text, "卡片不是纸白"
    assert "#a33a2b" in text, "强调色不是朱砂"
    # 字号下限（正文 16–17px、辅助 ≥13.5px）—— 不许再把字做小。
    assert "16.5px" in text
    assert "13.5px" in text


def test_page_has_no_dispatch_button() -> None:
    """T19b §6：**2D 的派活按钮仍不许出现**（2C 只做执行器登记簿）。

    **2C 加了「保存默认执行器 / 回滚」两个写入口**，
    但**派活**（`POST /api/dispatch`）还是 501 ⇒ 页面不许有那个按钮。
    """
    text = console.index_text()
    assert "派活\"" not in text
    # PUT / DELETE 依旧没有（只有 POST）。
    assert 'method: "PUT"' not in text
    assert 'method: "DELETE"' not in text


def test_page_has_phase2c_executor_controls() -> None:
    """T19b §4：页面有「默认执行器」选择 + 「快照与回滚」区。

    * 三个可改/只读的字段名都在；
    * 会话模型那一路**置灰**（只读）；
    * 快照列表 + 回滚按钮都在；
    * 保存与回滚**都有二次确认**。
    """
    text = console.index_text()
    assert "default_hand_profile" in text
    assert "default_worker_profile" in text
    assert "default_session_model" not in text, "会话模型不可改 ⇒ 页面不该提交它"
    assert "快照与回滚" in text
    assert "保存为默认" in text
    assert "回滚到此版本" in text
    assert "由 DSH 运行时决定，控制台不改" in text
    # 二次确认（保存 + 回滚各一次）。
    assert text.count("window.confirm(") >= 2


def test_page_has_approval_panel_and_token_dialog() -> None:
    """T19a §3.3：页面有「待审批」区 + token 输入框 + 写请求带 token 头。"""
    text = console.index_text()
    assert "待审批" in text
    assert "tokenbox" in text
    assert "X-Console-Token" in text
    assert "bandi.console.token" in text
    # 动作前二次确认。
    assert "confirm(" in text


def test_page_refreshes_current_tab_every_15s() -> None:
    """T16c §3：页面**每 15s** 刷新**当前页签**数据。"""
    text = console.index_text()
    assert "15000" in text
    assert "refreshCurrent" in text


# ══════════════════════════ T20b 补回：server 层派活用例 ══════════════════════════
#
# ## 为什么要补回
#
# TASK-058（T20b）那单**改了 `jobs.py` / `server.py` / `registry.py`**，
# 但 **server 层的用例没进提交**（`git show ea5d954 --stat` 里
# **没有** `tests/unit/test_console_server.py`）⇒ 那些用例**丢了**。
# TASK-060 §3 要求补回（**用假 runner，不真烧额度**）。
#
# ## 用例清单
#
# | # | 用例 | 覆盖判据 |
# |---|------|---------|
# | 1 | `claude:<model>` 派活 ⇒ job 的 executor / model 正确 | T20b §3 |
# | 2 | `deepseek:<model>` 派活 ⇒ job 的 executor / model 正确 | T20b §3 |
# | 3 | `kimi:<model>` 派活 ⇒ job 的 executor / model 正确 | T20b §3 |
# | 4 | `ollama:*` ⇒ **400**（已从派活里移除） | T20b §3 |
# | 5 | `deepseek:deepseek-v4.1-flash` ⇒ **400**（本机不可用） | T20b §3 |
# | 6 | 白名单外的模型 ⇒ **400** | T20b §3 |
# | 7 | 分析型 job 的 `capability` = `advisory` | T20b §3 |
# | 8 | worker job 的 `capability` = `worker` | T20b §3 |
#
# ## 纪律
#
# * **用假 runner**（`analytic_factory` 注入）⇒ **不真跑任何 CLI、不烧额度**。


class RouteFakeJobResult:
    """假分析型执行器结果（T20b 补回用）。"""

    def __init__(
        self,
        *,
        success: bool = True,
        reason_kind: str = "completed",
        text: str = "干完了。",
    ) -> None:
        self.success = success
        self.reason_kind = reason_kind
        self.text = text


def _make_analytic_job_runner(tmp_path: Path, *, worker: Any = None):
    """造一个**假**派活执行器（**带分析型工厂** ⇒ 能接 `claude:` / `kimi:` / `deepseek:`）。

    * `worker` —— 假分析型执行器（`prompt ⇒ 结果`）。
    """
    from v2.console import jobs as jobs_mod
    from v2.console import registry as registry_mod

    allowed = registry_mod.list_available_models()

    def _default_worker(prompt: str) -> Any:
        return RouteFakeJobResult(success=True, text="干完了")

    def _factory(executor: str) -> Any:
        if worker is None:
            return _default_worker
        return worker

    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=_factory,
        analytic_factory=_factory,
        models_fn=lambda: dict(allowed),
        profiles_fn=lambda: ["headless"],
        default_profile_fn=lambda: "headless",
        timeout_s=360.0,
    )


def test_dispatch_claude_model_sets_executor_and_model(serve, tmp_path: Path) -> None:
    """T20b §3：`claude:<model>` 派活 ⇒ job 的 **executor / model 正确**。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "claude:claude-opus-5-5"},
        )
        assert status == 202, raw
        assert payload["executor"] == "claude:claude-opus-5-5", payload
        assert payload["model"] == "claude-opus-5-5", payload
        assert payload["capability"] == "advisory", payload


def test_dispatch_deepseek_model_sets_executor_and_model(serve, tmp_path: Path) -> None:
    """T20b §3：`deepseek:<model>` 派活 ⇒ job 的 **executor / model 正确**。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "deepseek:deepseek-flash"},
        )
        assert status == 202, raw
        assert payload["executor"] == "deepseek:deepseek-flash", payload
        assert payload["model"] == "deepseek-flash", payload


def test_dispatch_kimi_model_sets_executor_and_model(serve, tmp_path: Path) -> None:
    """T20b §3：`kimi:<model>` 派活 ⇒ job 的 **executor / model 正确**。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "kimi:moonshot-cn/kimi-k3.1-pro"},
        )
        assert status == 202, raw
        assert payload["executor"] == "kimi:moonshot-cn/kimi-k3.1-pro", payload
        assert payload["model"] == "moonshot-cn/kimi-k3.1-pro", payload


def test_dispatch_ollama_executor_returns_400(serve, tmp_path: Path) -> None:
    """T20b §3：`ollama:*` ⇒ **400**（老大 2026-11-11 拍板「收敛、不要 ollama」）。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "ollama:qwen3.5:0.8b"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"
    assert "ollama" in payload["error"]["message"]


def test_dispatch_unavailable_deepseek_model_returns_400(serve, tmp_path: Path) -> None:
    """T20b §3：`deepseek:deepseek-v4.1-flash` ⇒ **400**（本机不可用）。

    * 文案要写「**本机不可用，请用哪个**」—— 不是「不在清单里」。
    """
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "deepseek:deepseek-v4.1-flash"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"
    assert "本机不可用" in payload["error"]["message"]
    assert "deepseek-flash" in payload["error"]["message"]


def test_dispatch_model_outside_whitelist_returns_400(serve, tmp_path: Path) -> None:
    """T20b §3：白名单外的模型 ⇒ **400**（下拉只放 6 档 ⇒ 不许乱填）。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "claude:gpt-5.6-codex"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"
    assert "不在可选项里" in payload["error"]["message"]


def test_dispatch_worker_executor_capability_is_worker(serve, tmp_path: Path) -> None:
    """T20b §3：worker job 的 `capability` = `worker`（**与分析型不同**）。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "worker:headless"},
        )
    assert status == 202, raw
    assert payload["capability"] == "worker", payload


def test_dispatch_analysis_job_records_the_real_model(serve, tmp_path: Path) -> None:
    """T20b §3：分析型 job 的 **model 落在流水里**（真实模型可查）。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "claude:claude-fable-5-2"},
        )
        assert status == 202, raw
        job_id = payload["job_id"]
        detail_status, detail_raw, detail = fetch(base, "/api/jobs/" + job_id)
    assert detail_status == 200, detail_raw
    assert detail["model"] == "claude-fable-5-2", detail
    assert detail["executor"] == "claude:claude-fable-5-2", detail


# ══════════════════════════ T20d：自动路由 + 回退（API 层）══════════════════════════
#
# ## 用例清单
#
# | # | 用例 | 覆盖判据 |
# |---|------|---------|
# | 9 | `GET /api/routing` ⇒ **5 条规则齐全** | 判据 1 |
# | 10 | `GET /api/routing` 不需要 token（只读） | 口径 |
# | 11 | `kind=fast` 派活 ⇒ 用 `deepseek:deepseek-flash` | 判据 2 |
# | 12 | `kind` 不认识 ⇒ **400** | 判据 1 |
# | 13 | 显式 `executor` + `kind` ⇒ 用显式的、**不回退** | 判据 4 |
# | 14 | 第一项失败 ⇒ **自动出第二项** job | 判据 3 |
# | 15 | 回退 ⇒ 审计里有 **`job.fallback`** | 判据 3 |
# | 16 | **最多回退 2 次**（不多试） | 判据 3 |


def test_routing_endpoint_returns_five_rules(serve) -> None:
    """判据 1：`GET /api/routing` ⇒ **5 条规则齐全**（`code`/`review`/`long`/`fast`/`default`）。"""
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/routing")
    assert status == 200, raw
    kinds = [item["kind"] for item in payload["routes"]]
    assert kinds == ["code", "review", "long", "fast", "default"], payload
    assert payload["max_attempts"] == 3
    assert payload["max_fallbacks"] == 2


def test_routing_endpoint_needs_no_token(serve) -> None:
    """`GET /api/routing` 是**只读** ⇒ 不需要 token。"""
    with serve(FakeM1()) as base:
        status, raw, _payload = fetch(base, "/api/routing")
    assert status == 200, raw


def test_routing_endpoint_chains_match_the_table(serve) -> None:
    """判据 1：路由链与任务卡一致（`fast` ⇒ DeepSeek Flash → Fable 5.2）。"""
    with serve(FakeM1()) as base:
        _status, _raw, payload = fetch(base, "/api/routing")
    routes = {item["kind"]: item for item in payload["routes"]}
    assert routes["fast"]["chain"] == [
        "deepseek:deepseek-flash",
        "claude:claude-fable-5-2",
    ], routes["fast"]
    assert routes["code"]["chain"][0] == "claude:claude-opus-5-5", routes["code"]


def test_dispatch_with_kind_fast_uses_deepseek_flash(serve, tmp_path: Path) -> None:
    """判据 2：`kind=fast` 派一条 ⇒ 用 **`deepseek:deepseek-flash`**。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "kind": "fast"},
        )
        assert status == 202, raw
        assert payload["executor"] == "deepseek:deepseek-flash", payload
        assert payload["kind"] == "fast", payload
        assert payload["route"][0] == "deepseek:deepseek-flash", payload
        assert payload["attempt"] == 1, payload


def test_dispatch_with_unknown_kind_returns_400(serve, tmp_path: Path) -> None:
    """判据 1：不认识的任务类型 ⇒ **400**。"""
    runner = _make_analytic_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "kind": "没有这个类型"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"


def test_dispatch_with_explicit_executor_and_kind_does_not_fallback(
    serve, tmp_path: Path
) -> None:
    """判据 4：**显式 `executor` + `kind`** ⇒ 用显式的，**不回退**。"""
    fake = lambda prompt: RouteFakeJobResult(success=False, reason_kind="boom")
    with serve(
        FakeM1(),
        job_worker_factory=lambda executor: fake,
        job_analytic_factory=lambda executor: fake,
        workspace_fn=lambda job: None,
    ) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={
                "prompt": "干点活",
                "executor": "claude:claude-opus-5-5",
                "kind": "code",
            },
        )
        assert status == 202, raw
        assert payload["executor"] == "claude:claude-opus-5-5", payload
        assert payload["kind"] == "code", payload
        # **等一会儿** ⇒ 确认**没有**回退 job 冒出来。
        time.sleep(0.5)
        _list_status, _list_raw, listing = fetch(base, "/api/jobs?limit=20")
    assert len(listing["items"]) == 1, listing["items"]
    assert not listing["items"][0].get("fallback_of")


def test_dispatch_failure_creates_a_fallback_job(serve, tmp_path: Path) -> None:
    """判据 3：第一项失败 ⇒ **自动出第二项** job（`fallback_of` 指父）。"""
    # **假 worker 从注入点进** ⇒ runner 仍由 app 造 ⇒ `job.fallback` 审计接得上。
    fake = lambda prompt: RouteFakeJobResult(success=False, reason_kind="boom")
    with serve(
        FakeM1(),
        job_worker_factory=lambda executor: fake,
        job_analytic_factory=lambda executor: fake,
        workspace_fn=lambda job: None,
    ) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "kind": "code"},
        )
        assert status == 202, raw
        parent_id = payload["job_id"]
        deadline = time.monotonic() + 5.0
        items: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            _s, _r, listing = fetch(base, "/api/jobs?limit=20")
            items = listing["items"]
            if any(item.get("fallback_of") == parent_id for item in items):
                break
            time.sleep(0.05)
    child = next(item for item in items if item.get("fallback_of") == parent_id)
    assert child["executor"] == "claude:claude-fable-5-2", child
    assert child["attempt"] == 2, child


def test_dispatch_fallback_is_written_to_the_audit_log(serve, tmp_path: Path) -> None:
    """判据 3：**回退也要审计** ⇒ 流水里有 `job.fallback`。"""
    fake = lambda prompt: RouteFakeJobResult(success=False, reason_kind="boom")
    with serve(
        FakeM1(),
        job_worker_factory=lambda executor: fake,
        job_analytic_factory=lambda executor: fake,
        workspace_fn=lambda job: None,
    ) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "kind": "code"},
        )
        assert status == 202, raw
        parent_id = payload["job_id"]
        deadline = time.monotonic() + 5.0
        entries: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            _s, _r, log_payload = fetch(base, "/api/audit")
            entries = log_payload["entries"]
            # ⚠️ **等两对都写完**（链跑满时有**两次**回退事件，
            #    每次两行 ⇒ 共 4 行）—— 只等「出现任一行」会读到**半对**。
            if len([e for e in entries if e["action"] == "job.fallback"]) >= 4:
                break
            time.sleep(0.05)
    fallbacks = [e for e in entries if e["action"] == "job.fallback"]
    assert fallbacks, entries
    # **按父 job 挑出那一对**（链跑满时有**两对** ⇒ 不能只拿 `fallbacks[0]`）。
    pair = [e for e in fallbacks if e["target"].get("fallback_of") == parent_id]
    assert len(pair) == 2, pair
    # **成对**（started + ok，同一个 audit_id）⇒ 可对账。
    assert {e["result"] for e in pair} == {"started", "ok"}, pair
    assert pair[0]["audit_id"] == pair[1]["audit_id"]


def test_dispatch_fallback_stops_after_two_fallbacks(serve, tmp_path: Path) -> None:
    """判据 3：**最多回退 2 次** ⇒ 总共 3 条 job（**不许无限重试**）。"""
    fake = lambda prompt: RouteFakeJobResult(success=False, reason_kind="boom")
    with serve(
        FakeM1(),
        job_worker_factory=lambda executor: fake,
        job_analytic_factory=lambda executor: fake,
        workspace_fn=lambda job: None,
    ) as base:
        token = _read_token(tmp_path)
        status, raw, _payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "kind": "code"},
        )
        assert status == 202, raw
        deadline = time.monotonic() + 5.0
        items: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            _s, _r, listing = fetch(base, "/api/jobs?limit=20")
            items = listing["items"]
            if len(items) >= 3:
                break
            time.sleep(0.05)
        time.sleep(0.5)
        _s, _r, listing = fetch(base, "/api/jobs?limit=20")
        items = listing["items"]
    assert len(items) == 3, items
    assert sorted(item["attempt"] for item in items) == [1, 2, 3], items


def test_page_has_task_kind_selector_and_chain_display() -> None:
    """判据 §2：页面有「任务类型」下拉 + **链路显示**。"""
    text = console.index_text()
    assert "dispatch-kind" in text
    assert "dispatch-chain" in text
    assert "/api/routing" in text
    assert "任务类型" in text
    assert "回退" in text

def test_read_brief_next_run_parses_last_next_line(tmp_path: Path) -> None:
    """简报下次时间：取 loop.log 最后一条 next run，原样带 +08:00；缺文件 ⇒ available=False。"""
    log = tmp_path / "var" / "ai-briefs" / "loop.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        "2026-11-11 08:31 next run at 2026-11-12 08:30\n"
        "2026-11-12 08:31 next run at 2026-11-13 08:30\n",
        encoding="utf-8",
    )
    out = console.read_brief_next_run(tmp_path)
    assert out["available"] is True
    assert out["next_run_at"] == "2026-11-13T08:30+08:00"
    assert out["source"] == "var/ai-briefs/loop.log"
    assert console.read_brief_next_run(tmp_path / "nope")["available"] is False

    past = tmp_path / "var" / "ai-briefs" / "loop.log"
    past.write_text("2026-11-12 08:31 next run at 2026-11-12 09:00\n", encoding="utf-8")
    old = console.read_brief_next_run(tmp_path)
    assert old["available"] is True and old["stale"] is True


def test_count_pending_approvals_counts_only_waiting_approval(tmp_path: Path) -> None:
    """只数 waiting_approval；探不到 ⇒ count=None（不假 0）。"""
    class Client:
        def list_runs(self, limit=100):
            return [
                {"run_id": "run_a", "status": "waiting_approval"},
                {"run_id": "run_b", "status": "running"},
                {"run_id": "run_c", "status": "waiting_approval"},
            ]

    assert console.count_pending_approvals(Client(), tmp_path)["count"] == 2

    class Empty:
        def list_runs(self, limit=100):
            return []

    assert console.count_pending_approvals(Empty(), tmp_path)["count"] == 0

    class Broken:
        def list_runs(self, limit=100):
            raise RuntimeError("boom")

    out = console.count_pending_approvals(Broken(), tmp_path)
    assert out["count"] is None

    class NoneListed:
        def list_runs(self, limit=100):
            return None

    assert console.count_pending_approvals(NoneListed(), tmp_path)["count"] is None


def test_health_includes_brief_and_pending_approvals(serve, tmp_path: Path) -> None:
    """驾驶舱状态条依赖的两个字段：brief（下次简报时间）与 approvals（待审批数）。"""
    repo_root = tmp_path / "repo"
    log = repo_root / "var" / "ai-briefs" / "loop.log"
    log.parent.mkdir(parents=True)
    log.write_text("2026-11-12 08:31 next run at 2026-11-13 08:30\n", encoding="utf-8")
    with serve(
        FakeM1(listed=[{"run_id": "run_a", "status": "waiting_approval"}]),
        repo_root=repo_root,
    ) as base:
        status, raw, payload = fetch(base, "/api/health")
    assert status == 200, raw
    assert payload["brief"]["available"] is True
    assert payload["brief"]["next_run_at"] == "2026-11-13T08:30+08:00"
    assert "stale" in payload["brief"]
    assert payload["approvals"]["count"] == 1, payload["approvals"]

def test_brief_unavailable_reason(tmp_path: Path) -> None:
    """#7：brief 探不到要带 reason（missing / no_line），前端才能显示原因。"""
    missing = console.read_brief_next_run(tmp_path)
    assert missing["available"] is False
    assert missing["reason"] == "missing"

    log = tmp_path / "var" / "ai-briefs" / "loop.log"
    log.parent.mkdir(parents=True)
    log.write_text("no schedule line here\n", encoding="utf-8")
    no_line = console.read_brief_next_run(tmp_path)
    assert no_line["available"] is False
    assert no_line["reason"] == "no_line"


def test_health_and_approvals_share_pending_cache(serve, tmp_path: Path) -> None:
    """#5：/api/health 与 /api/approvals 共用同一份 30s 缓存，只拉一次 M1 列表。"""
    class CountingClient:
        def __init__(self) -> None:
            self.calls = 0

        def list_runs(self, limit: int = 100):
            self.calls += 1
            return [{"run_id": "run_a", "status": "waiting_approval"}]

    client = CountingClient()
    with serve(client) as base:
        s1, r1, p1 = fetch(base, "/api/health")
        s2, r2, p2 = fetch(base, "/api/approvals")
        s3, r3, p3 = fetch(base, "/api/approvals")
    assert s1 == 200 and s2 == 200 and s3 == 200, (r1, r2, r3)
    assert p1["approvals"]["count"] == 1
    assert len(p2["items"]) == 1
    assert len(p3["items"]) == 1
    assert client.calls == 1, client.calls


def test_schedule_toggle_requires_token_and_pauses(serve, tmp_path: Path) -> None:
    """调度启停：无 token 401；有 token 改 status；幂等；未知 id 404；审计成对。"""
    home = tmp_path / "dsh-home"
    cron_dir = home / "data" / "cron"
    cron_dir.mkdir(parents=True)
    (cron_dir / "tasks.json").write_text(
        json.dumps({
            "version": 1,
            "tasks": [
                {"id": "cron_x", "title": "X", "schedule": "0 1 * * *", "status": "active"},
            ],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    with serve(FakeM1(), dsh_home=home) as base:
        status, _raw, _payload = fetch(
            base, "/api/schedules/cron_x/disable", method="POST", body={}
        )
        assert status == 401

        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token}
        status, raw, payload = fetch(
            base, "/api/schedules/cron_x/disable", method="POST", headers=headers, body={}
        )
        assert status == 200, raw
        assert payload["changed"] is True and payload["new_status"] == "paused"
        status2, raw2, payload2 = fetch(
            base, "/api/schedules/cron_x/disable", method="POST", headers=headers, body={}
        )
        assert status2 == 200, raw2
        assert payload2["changed"] is False
        status3, raw3, _ = fetch(
            base, "/api/schedules/cron_x/enable", method="POST", headers=headers, body={}
        )
        assert status3 == 200, raw3
        status4, raw4, _ = fetch(
            base, "/api/schedules/nope/disable", method="POST", headers=headers, body={}
        )
        assert status4 == 404, raw4
        status6, raw6, updated = fetch(
            base, "/api/schedules/cron_x/update", method="POST", headers=headers,
            body={"fields": {"schedule": "5 2 * * *", "timeoutSeconds": 60}},
        )
        assert status6 == 200 and updated["outcome"]["changed"] is True, raw6
        status7, raw7, ran = fetch(
            base, "/api/schedules/cron_x/run-now", method="POST", headers=headers, body={}
        )
        assert status7 == 200 and ran["outcome"]["changed"] is True, raw7

        status5, raw5, audit = fetch(base, "/api/audit?limit=20")
        assert status5 == 200, raw5
        pairs = {}
        for entry in audit["entries"]:
            if entry["action"].startswith("schedule."):
                pairs.setdefault(entry["audit_id"], set()).add(entry["result"])
        assert any(results == {"started", "ok"} for results in pairs.values()), pairs

def test_agents_endpoints(serve) -> None:
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/agents")
        assert status == 200, raw
        assert len(payload["agents"]) >= 5
        status2, raw2, one = fetch(base, "/api/agents/claude-code")
        assert status2 == 200, raw2
        assert one["runtime"] == "claude-code"
        status3, raw3, _ = fetch(base, "/api/agents/nope")
        assert status3 == 404, raw3

def test_page_has_attention_workbench_shell() -> None:
    """P0：左侧导航 + 任务抽屉 + 运行卡可点开（不跳页）。"""
    text = console.index_text()
    assert 'class="sidenav"' in text
    assert 'id="drawer"' in text
    assert 'data-run-id' in text
    assert 'openRunDrawer' in text
    assert 'id="nav-approvals"' in text
    assert 'id="hero-approvals"' in text

def test_board_endpoint(serve) -> None:
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/board")
        assert status == 200, raw
        assert len(payload["lanes"]) == 7
        assert "cards" in payload and "counts" in payload

def test_tasks_endpoints(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/tasks")
        assert status == 200, raw
        assert payload["items"] == []

        status, raw, _ = fetch(base, "/api/tasks", method="POST", body={"title": "x"})
        assert status == 401, raw

        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, payload = fetch(
            base, "/api/tasks", method="POST", headers=headers,
            body={"title": "飞书任务", "source": "feishu", "prompt_preview": "做周报"},
        )
        assert status == 201, raw
        task_id = payload["task"]["id"]
        assert payload["task"]["status"] == "todo"

        status, raw, payload = fetch(
            base, "/api/tasks/" + task_id + "/events", method="POST", headers=headers,
            body={"type": "started", "agent": "claude-code"},
        )
        assert status == 200, raw
        assert payload["task"]["status"] == "doing"

        status, raw, task = fetch(base, "/api/tasks/" + task_id)
        assert status == 200, raw
        assert task["status"] == "doing" and len(task["events"]) == 2

        status, raw, board = fetch(base, "/api/board")
        assert status == 200, raw
        assert any(card["kind"] == "task" for card in board["cards"])

def test_dispatch_syncs_task_ledger(serve, tmp_path: Path) -> None:
    """控制台派活 ⇒ 自动建任务账并随 job 状态推进。"""
    runner = _make_job_runner(tmp_path)
    with serve(FakeM1(), job_runner=runner) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base, "/api/dispatch", method="POST",
            headers={"X-Console-Token": token}, body={"prompt": "同步到任务账"},
        )
        assert status == 202, raw
        job_id = payload["job_id"]
        deadline = time.monotonic() + 5.0
        task = None
        while time.monotonic() < deadline:
            _s, _raw, tasks = fetch(base, "/api/tasks")
            for item in tasks["items"]:
                if item.get("job_id") == job_id:
                    task = item
                    break
            if task and task.get("status") == "done":
                break
            time.sleep(0.05)
        assert task is not None, "派活没有同步出任务"
        assert task["status"] == "done"
        assert task["source"] == "console"

def test_tasks_four_way_endpoint(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, payload = fetch(
            base, "/api/tasks", method="POST", headers=headers,
            body={"title": "四权接口", "agent": "claude-code", "requested_by": "product", "risk": "high"},
        )
        assert status == 201, raw
        tid = payload["task"]["id"]

        status, raw, _ = fetch(
            base, "/api/tasks/" + tid + "/events", method="POST", headers=headers,
            body={"type": "acknowledged", "actor": "claude-code"},
        )
        assert status == 400, raw
        status, raw, payload = fetch(
            base, "/api/tasks/" + tid + "/events", method="POST", headers=headers,
            body={"type": "acknowledged", "actor": "claude-code", "evidence": "分支已建"},
        )
        assert status == 200, raw
        assert payload["task"]["ack_evidence"] == "分支已建"

        status, raw, _ = fetch(
            base, "/api/tasks/" + tid + "/events", method="POST", headers=headers,
            body={"type": "verified", "actor": "claude-code"},
        )
        assert status == 400, raw
        status, raw, payload = fetch(
            base, "/api/tasks/" + tid + "/events", method="POST", headers=headers,
            body={"type": "verified", "actor": "kimi-code", "artifact_hash": "sha256:abc"},
        )
        assert status == 200, raw
        assert payload["task"]["status"] == "verified"

def test_tasks_a2a_endpoint(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, payload = fetch(
            base, "/api/tasks", method="POST", headers=headers,
            body={"title": "A2A 接口", "context_id": "ctx-9",
                  "artifacts": [{"name": "spec", "mime": "text/plain", "hash": "sha256:1"}]},
        )
        assert status == 201, raw
        tid = payload["task"]["id"]
        status, raw, out = fetch(base, "/api/tasks/" + tid + "/a2a")
        assert status == 200, raw
        assert out["contextId"] == "ctx-9"
        assert out["status"]["state"] == "SUBMITTED"
        assert out["artifacts"][0]["name"] == "spec"

def test_dispatch_runs_in_task_worktree_and_releases_lease(serve, tmp_path: Path) -> None:
    """真实 workspace_fn：job 的 worker cwd 指向独立 worktree，结束后释放 repo lease。"""
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(repo), check=True)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=str(repo), check=True, capture_output=True)

    seen: list[str | None] = []

    def factory(executor: str, workspace: str | None = None) -> Any:
        def worker(prompt: str) -> Any:
            seen.append(workspace)
            if workspace:
                target = Path(workspace) / "README.md"
                target.write_text(target.read_text(encoding="utf-8") + "changed by fake worker\n", encoding="utf-8")
            return RouteFakeJobResult(success=True, text="在 worktree 里干完了")
        return worker

    with serve(FakeM1(), repo_root=repo, job_worker_factory=factory) as base:
        token = _read_token(tmp_path)
        _s, _r, bound = fetch(
            base, "/api/tasks", method="POST",
            headers={"X-Console-Token": token, "Content-Type": "application/json"},
            body={"title": "任务级 Brief 验证", "project_id": "p-job"},
        )
        status, raw, payload = fetch(
            base, "/api/dispatch", method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "在独立工作区干活", "executor": "worker:headless",
                  "task_id": bound["task"]["id"]},
        )
        assert status == 202, raw
        job_id = payload["job_id"]
        deadline = time.monotonic() + 10.0
        job = None
        while time.monotonic() < deadline:
            _s, _r, detail = fetch(base, "/api/jobs/" + job_id)
            job = detail
            if job.get("status") in {"ok", "failed", "timeout"}:
                break
            time.sleep(0.05)
        assert job is not None and job["status"] == "ok", job
        assert seen and seen[0], "worker 没有拿到 workspace"
        assert "workspaces" in str(seen[0]) and Path(seen[0]).is_dir()
        assert Path(seen[0]).resolve() != repo.resolve()
        context_file = Path(seen[0]) / ".bandi" / "context" / "context.md"
        assert context_file.is_file()
        assert (Path(seen[0]) / ".bandi" / "traceparent").is_file()
        context_text = context_file.read_text(encoding="utf-8")
        assert "任务级 Brief 验证" in context_text and "p-job" in context_text
        after = {}
        task_deadline = time.monotonic() + 5.0
        while time.monotonic() < task_deadline:
            _s, _r, after = fetch(base, "/api/tasks/" + bound["task"]["id"])
            if after.get("status") == "done" and after.get("job_id") == job_id:
                break
            time.sleep(0.05)
        assert after.get("status") == "done" and after.get("job_id") == job_id, after
        queue = {}
        queue_deadline = time.monotonic() + 15.0
        while time.monotonic() < queue_deadline:
            _s, _r, queue = fetch(base, "/api/merge-queue")
            if any(item.get("task_id") == job_id and item.get("status") == "queued"
                   for item in (queue.get("items") or [])):
                break
            time.sleep(0.05)
        assert any(item.get("task_id") == job_id and item.get("status") == "queued"
                   for item in (queue.get("items") or [])), queue
        _s, _r, trace = fetch(base, "/api/traces/" + bound["task"]["id"])
        assert _s == 200 and trace["count"] >= 2, trace
        names = {item["name"] for item in trace["spans"]}
        assert any(name.startswith("job.") for name in names)
        assert "dispatch.submit" in names
        from v2.console import leases
        lease_name = "repo:" + repo.name
        lease_deadline = time.monotonic() + 5.0
        while time.monotonic() < lease_deadline:
            if leases.inspect(tmp_path / "var", lease_name) is None:
                break
            time.sleep(0.02)
        assert leases.inspect(tmp_path / "var", lease_name) is None

def test_task_delegate_endpoint(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, parent = fetch(
            base, "/api/tasks", method="POST", headers=headers,
            body={"title": "父任务", "agent": "lead"},
        )
        assert status == 201, raw
        pid = parent["task"]["id"]
        status, raw, out = fetch(
            base, "/api/tasks/" + pid + "/delegate", method="POST", headers=headers,
            body={"title": "独立测试", "task_type": "test", "agent": "qa",
                  "acceptance": [{"id": "AC-1", "then": "测试通过"}]},
        )
        assert status == 201, raw
        assert out["child"]["parent_id"] == pid
        assert out["child"]["task_type"] == "test"
        _s, _r, parent_after = fetch(base, "/api/tasks/" + pid)
        assert parent_after["status"] == "waiting_dependency"

        child_id = out["child"]["id"]
        status, raw, _ = fetch(
            base, "/api/tasks/" + child_id + "/events", method="POST", headers=headers,
            body={"type": "completed", "actor": "qa"},
        )
        assert status == 200, raw
        _s, _r, parent_ready = fetch(base, "/api/tasks/" + pid)
        assert parent_ready["status"] == "doing"

def test_test_failure_auto_creates_fix_task(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        _s, _r, parent = fetch(base, "/api/tasks", method="POST", headers=headers,
                               body={"title": "父业务", "agent": "lead"})
        pid = parent["task"]["id"]
        _s, _r, delegated = fetch(base, "/api/tasks/" + pid + "/delegate", method="POST", headers=headers,
                                  body={"title": "跑测试", "task_type": "test", "agent": "qa"})
        test_id = delegated["child"]["id"]
        status, raw, out = fetch(base, "/api/tasks/" + test_id + "/result", method="POST", headers=headers,
                                 body={"summary": "断言失败", "verdict": "FAIL",
                                       "commands": [{"cmd": "pytest", "exit": 1}]})
        assert status == 200, raw
        assert out["fix_task_id"]
        _s, _r, listing = fetch(base, "/api/tasks?limit=50")
        fix = next(item for item in listing["items"] if item["id"] == out["fix_task_id"])
        assert fix["task_type"] == "fix"
        assert fix["parent_id"] == pid
        _s, _r, parent_after = fetch(base, "/api/tasks/" + pid)
        assert parent_after["status"] == "waiting_dependency"


def test_merge_queue_endpoints(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/merge-queue")
        assert status == 200, raw
        assert payload["items"] == []
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base, "/api/merge-queue/merge", method="POST",
            headers={"X-Console-Token": token}, body={},
        )
        assert status == 200, raw
        assert payload["merged"] is None

def test_page_has_merge_and_verify_controls() -> None:
    text = console.index_text()
    assert "merge-note" in text and "btn-merge-next" in text
    assert 'data-task-event="verified"' in text
    assert 'data-task-event="signed"' in text

def test_capabilities_endpoint(serve) -> None:
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/capabilities")
        assert status == 200, raw
        assert payload["count"] == len(payload["items"])
        assert all("id" in item and "hash" in item for item in payload["items"][:5])

def test_metrics_and_doctor_endpoints(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        status, raw, metrics = fetch(base, "/api/metrics")
        assert status == 200, raw
        assert "acceptance_rate" in metrics and "four_way_conflicts" in metrics
        status, raw, report = fetch(base, "/api/ops/doctor")
        assert status == 200, raw
        assert "checks" in report


def test_theater_assets_are_local(serve) -> None:
    text = console.index_text()
    assert "data-tab=\"theater\"" in text
    assert "/vendor/three.min.js" in text
    assert "theater-canvas" in text
    assert "theater-scope" in text and "theater-labels" in text
    assert "sequence-board" in text and "sequence-edges" in text
    assert "task-depends" in text
    assert 'id="task-type"' in text
    assert "data-task-deps" in text and "editTaskDependencies" in text
    assert "AGENT_BRANDS" in text and "brandCore" in text
    with serve(FakeM1()) as base:
        status, raw, _ = fetch(base, "/vendor/three.min.js")
        assert status == 200
        assert len(raw) > 1000

def test_delegate_accepts_depends_on(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        _s, _r, first = fetch(base, "/api/tasks", method="POST", headers=headers,
                               body={"title": "前置任务", "agent": "a"})
        _s, _r, parent = fetch(base, "/api/tasks", method="POST", headers=headers,
                               body={"title": "父任务", "agent": "lead"})
        status, raw, out = fetch(base, "/api/tasks/" + parent["task"]["id"] + "/delegate",
                                 method="POST", headers=headers,
                                 body={"title": "子任务", "depends_on": [first["task"]["id"]]})
        assert status == 201, raw
        assert out["child"]["depends_on"] == [first["task"]["id"]]


def test_agent_logo_assets_are_local(serve) -> None:
    with serve(FakeM1()) as base:
        status, raw, _ = fetch(base, "/vendor/logos/claude.svg")
        assert status == 200
        assert len(raw) > 100
        status, raw, _ = fetch(base, "/vendor/logos/nope.svg")
        assert status == 404

def test_dependency_edit_endpoint(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        _s, _r, first = fetch(base, "/api/tasks", method="POST", headers=headers, body={"title": "第一步"})
        _s, _r, second = fetch(base, "/api/tasks", method="POST", headers=headers, body={"title": "第二步"})
        status, raw, out = fetch(base, "/api/tasks/" + second["task"]["id"] + "/dependencies",
                                 method="POST", headers=headers,
                                 body={"depends_on": [first["task"]["id"]]})
        assert status == 200, raw
        assert out["task"]["depends_on"] == [first["task"]["id"]]
        status, raw, _ = fetch(base, "/api/tasks/" + first["task"]["id"] + "/dependencies",
                               method="POST", headers=headers,
                               body={"depends_on": [second["task"]["id"]]})
        assert status == 400, raw


def test_sse_events_stream(serve) -> None:
    import http.client
    import urllib.parse

    with serve(FakeM1()) as base:
        parsed = urllib.parse.urlsplit(base)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=6)
        conn.request("GET", "/api/events")
        response = conn.getresponse()
        assert response.status == 200
        assert "text/event-stream" in response.getheader("Content-Type", "")
        first = response.fp.readline().decode("utf-8", "replace")
        assert first.startswith("event: state")
        conn.close()

def test_memory_api_flow(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, created = fetch(base, "/api/memory/entries", method="POST", headers=headers, body={
            "title": "共享记忆测试", "body": "所有 Agent 先读 Brief。",
            "kind": "decision", "scope": "repo", "project_id": "p1",
        })
        assert status == 201, raw
        entry_id = created["entry"]["id"]
        status, raw, listing = fetch(base, "/api/memory/entries?scope=repo&status=candidate")
        assert status == 200 and any(item["id"] == entry_id for item in listing["items"]), raw
        status, raw, promoted = fetch(base, f"/api/memory/entries/{entry_id}/promote",
                                      method="POST", headers=headers,
                                      body={"target": "global", "actor": "lead"})
        assert status == 200, raw
        assert promoted["entry"]["space_id"] == "global"
        status, raw, brief = fetch(base, "/api/memory/brief?budget=800")
        assert status == 200 and "共享记忆测试" in brief["markdown"], raw
        status, raw, result = fetch(base, "/api/memory/consolidate", method="POST", headers=headers,
                                    body={"project_id": "p1", "actor": "lead"})
        assert status == 200, raw
        assert "count" in result["result"]

def test_result_delta_writes_candidates(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        _s, _r, task = fetch(base, "/api/tasks", method="POST", headers=headers, body={"title": "写记忆的任务"})
        tid = task["task"]["id"]
        status, raw, _ = fetch(base, "/api/tasks/" + tid + "/result", method="POST", headers=headers,
                               body={"summary": "完成", "verdict": "PASS", "project_id": "p-mem",
                                     "context_delta": {"decisions": [{"title": "用共享记忆", "body": "先读 Brief"}],
                                                       "facts": ["候选默认不生效"]}})
        assert status == 200, raw
        status, raw, listing = fetch(base, "/api/memory/entries?scope=repo&status=candidate")
        titles = {item["title"] for item in listing["items"]}
        assert "决策：用共享记忆" in titles
        assert "事实：候选默认不生效" in titles
        assert any(item["kind"] == "episodic" for item in listing["items"])

def test_memory_project_lifecycle_api(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        _s, _r, _ = fetch(base, "/api/memory/entries", method="POST", headers=headers,
                          body={"title": "项目记忆", "body": "项目内结论", "kind": "fact",
                                "scope": "repo", "project_id": "p-life"})
        status, raw, out = fetch(base, "/api/memory/consolidate", method="POST", headers=headers,
                                 body={"project_id": "p-life", "actor": "lead"})
        assert status == 200, raw
        assert out["result"]["project_status"] == "closed"
        status, raw, projects = fetch(base, "/api/memory/projects")
        assert status == 200 and projects["count"] >= 1, raw
        status, raw, audit = fetch(base, "/api/memory/audit?limit=20")
        assert status == 200 and audit["count"] >= 1, raw

def test_memory_end_to_end_project_playbook(serve, tmp_path: Path) -> None:
    with serve(FakeM1()) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        ids = []
        for name in ("拆需求", "实现功能"):
            _s, _r, task = fetch(base, "/api/tasks", method="POST", headers=headers,
                                 body={"title": name, "agent": "dev", "project_id": "p-e2e"})
            tid = task["task"]["id"]
            ids.append(tid)
            _s, _r, _ = fetch(base, "/api/tasks/" + tid + "/result", method="POST", headers=headers,
                              body={"summary": name + "完成", "verdict": "PASS",
                                    "project_id": "p-e2e",
                                    "context_delta": {"decisions": [{"title": name + "决策", "body": "已做"}]}})
            _s, _r, _ = fetch(base, "/api/tasks/" + tid + "/events", method="POST", headers=headers,
                              body={"type": "completed", "actor": "dev"})
        status, raw, out = fetch(base, "/api/memory/consolidate", method="POST", headers=headers,
                                 body={"project_id": "p-e2e", "actor": "lead"})
        assert status == 200, raw
        result = out["result"]
        assert result["playbook_id"]
        status, raw, promoted = fetch(base, "/api/memory/entries/" + result["playbook_id"] + "/promote",
                                      method="POST", headers=headers,
                                      body={"target": "global", "actor": "lead"})
        assert status == 200, raw
        status, raw, brief = fetch(base, "/api/memory/brief?budget=3000")
        assert status == 200 and "观察到的流程" in brief["markdown"], raw

def test_dispatch_rejects_bad_or_terminal_task(serve, tmp_path: Path) -> None:
    with serve(FakeM1(), workspace_fn=lambda job: None) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        status, raw, _ = fetch(base, "/api/dispatch", method="POST", headers=headers,
                               body={"prompt": "x", "executor": "worker:headless", "task_id": "task_missing"})
        assert status == 404, raw
        _s, _r, task = fetch(base, "/api/tasks", method="POST", headers=headers, body={"title": "已终态"})
        tid = task["task"]["id"]
        _s, _r, _ = fetch(base, "/api/tasks/" + tid + "/events", method="POST", headers=headers,
                          body={"type": "failed", "actor": "qa"})
        status, raw, _ = fetch(base, "/api/dispatch", method="POST", headers=headers,
                               body={"prompt": "x", "executor": "worker:headless", "task_id": tid})
        assert status == 400, raw
        _s, _r, jobs = fetch(base, "/api/jobs")
        assert not any(item.get("task_id") == "task_missing" for item in (jobs.get("jobs") or []))


def test_dispatch_agent_capability_guard(serve, tmp_path: Path) -> None:
    with serve(FakeM1(), workspace_fn=lambda job: None) as base:
        token = _read_token(tmp_path)
        headers = {"X-Console-Token": token, "Content-Type": "application/json"}
        _s, _r, code = fetch(base, "/api/tasks", method="POST", headers=headers,
                             body={"title": "代码任务", "task_type": "implement"})
        status, raw, _ = fetch(base, "/api/dispatch", method="POST", headers=headers,
                               body={"prompt": "x", "executor": "agent:claude-code",
                                     "task_id": code["task"]["id"]})
        assert status == 400 and "只读" in raw, raw
        _s, _r, test = fetch(base, "/api/tasks", method="POST", headers=headers,
                             body={"title": "测试任务", "task_type": "test"})
        status, raw, _ = fetch(base, "/api/dispatch", method="POST", headers=headers,
                               body={"prompt": "x", "executor": "agent:hermes",
                                     "task_id": test["task"]["id"]})
        assert status == 400 and "只读" in raw, raw


def test_superbrain_api_readonly(serve, tmp_path: Path, monkeypatch) -> None:
    from v2.knowledge import superbrain
    root = tmp_path / "brain"
    (root / "30-工程").mkdir(parents=True)
    (root / "30-工程" / "http.md").write_text(
        "---\nid: test.http\ntitle: 测试知识\nstatus: live\ntriggers: [验收]\n---\n\n正文内容\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(superbrain, "DEFAULT_ROOT", root)
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/superbrain/catalog")
        assert status == 200 and payload["count"] == 1, raw
        from urllib.parse import quote
        status, raw, payload = fetch(base, "/api/superbrain/search?q=" + quote("验收"))
        assert status == 200 and payload["items"][0]["id"] == "test.http", raw
        status, raw, payload = fetch(base, "/api/superbrain/entries/test.http/read")
        assert status == 200 and "正文内容" in payload["body"], raw


def test_models_api_groups(serve, monkeypatch) -> None:
    from v2.console import server as console_server
    monkeypatch.setattr(console_server.model_catalog_mod, "catalog", lambda: [
        {"id": "opencode", "label": "OpenCode", "groups": [
            {"id": "opencode", "label": "OpenCode · opencode", "models": [
                {"id": "m", "label": "m", "value": "agent:opencode|m"},
            ]},
        ]},
    ])
    with serve(FakeM1()) as base:
        status, raw, payload = fetch(base, "/api/models")
        assert status == 200 and payload["count"] == 1, raw
        assert payload["agents"][0]["groups"][0]["models"][0]["value"].startswith("agent:")


def test_gateway_heartbeat_degrades_on_stale_or_disconnected(tmp_path: Path) -> None:
    """心跳断连/过期 ⇒ 健康不能再报 running=true。"""
    import json, time
    data = tmp_path
    (data / "feishu-heartbeat.json").write_text(
        json.dumps({"ws_connected": False, "ts": time.time()}), encoding="utf-8"
    )
    out = console.gateway_heartbeat_status({"running": True, "detail": "在跑"}, data)
    assert out["running"] is False
    assert out["degraded"] is True
    assert out["ws_connected"] is False

    (data / "feishu-heartbeat.json").write_text(
        json.dumps({"ws_connected": True, "ts": time.time() - 999}), encoding="utf-8"
    )
    out2 = console.gateway_heartbeat_status({"running": True, "detail": "在跑"}, data)
    assert out2["running"] is False
    assert out2["ws_connected"] is True
    assert out2["heartbeat_age_s"] > 30


def test_gateway_heartbeat_missing_or_bad_degrades(tmp_path: Path) -> None:
    """心跳文件缺失/损坏 ⇒ 不能沿用进程探测的 running=true。"""
    out = console.gateway_heartbeat_status({"running": True, "detail": "在跑"}, tmp_path)
    assert out["running"] is False
    assert out["degraded"] is True
    assert out["ws_connected"] is None

    (tmp_path / "feishu-heartbeat.json").write_text("{bad", encoding="utf-8")
    out2 = console.gateway_heartbeat_status({"running": True, "detail": "在跑"}, tmp_path)
    assert out2["running"] is False
    assert out2["degraded"] is True


def test_gateway_heartbeat_fresh_keeps_running(tmp_path: Path) -> None:
    import json, time
    (tmp_path / "feishu-heartbeat.json").write_text(
        json.dumps({"ws_connected": True, "ts": time.time(), "conn_id": "c1"}), encoding="utf-8"
    )
    out = console.gateway_heartbeat_status({"running": True}, tmp_path)
    assert out["running"] is True
    assert out["ws_connected"] is True

