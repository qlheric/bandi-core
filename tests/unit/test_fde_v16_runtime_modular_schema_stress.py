"""v1.6.0 有界线程池 HTTP 运行时、优雅排空、Portal 模块瘦身、三方 Schema 守卫与 100 项目并发/R4 压测。"""

from __future__ import annotations

from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Iterator

from scripts import check_fde_schema_sync
from scripts import stress_v16_concurrency_recovery as stress_v16
from v2.console import http_runtime
from v2.console import server as console_server

REPO_ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def _running_bounded_server(
    data_dir: Path,
    *,
    portal_only: bool = False,
    max_workers: int = 8,
    request_timeout_s: float = 5.0,
) -> Iterator[tuple[str, int, console_server.ConsoleHTTPServer, console_server.ConsoleApp]]:
    app = console_server.ConsoleApp(data_dir=data_dir, require_read_auth=True)
    srv = console_server.make_server(
        app,
        host="127.0.0.1",
        port=0,
        portal_only=portal_only,
        max_workers=max_workers,
        request_timeout_s=request_timeout_s,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv.server_address[0], srv.server_address[1], srv, app
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)


def _http_get(host: str, port: int, path: str, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def test_bounded_http_runtime_draining_probes_and_metrics(tmp_path: Path) -> None:
    # 1) Console 监听：验证有界线程池配置、正常 /readyz 200、begin_drain 后 /readyz 503 与脱敏 /metrics
    with _running_bounded_server(tmp_path, portal_only=False, max_workers=6, request_timeout_s=4.5) as (
        host,
        port,
        srv,
        app,
    ):
        assert isinstance(srv, http_runtime.BoundedConsoleHTTPServer)
        assert srv.max_workers == 6
        assert srv.request_timeout_s == 4.5
        assert srv.draining is False

        st_ok, raw_ok = _http_get(host, port, "/readyz")
        assert st_ok == 200
        assert json.loads(raw_ok.decode("utf-8"))["status"] == "ready"

        # 触发优雅排空：/readyz 立即返回 503 draining
        srv.begin_drain()
        assert srv.draining is True
        st_drain, raw_drain = _http_get(host, port, "/readyz")
        assert st_drain == 503
        body_drain = json.loads(raw_drain.decode("utf-8"))
        assert body_drain["status"] == "draining" and body_drain["ready"] is False
        assert body_drain["checks"]["draining"] == "draining"

        # /metrics 暴露低基数运行态指标且绝不泄露路径或令牌
        token = app.get_token()
        st_m, raw_m = _http_get(host, port, "/metrics", headers={"X-Console-Token": token})
        assert st_m == 200
        text_m = raw_m.decode("utf-8")
        assert "bandi_http_draining 1" in text_m
        assert "bandi_http_max_workers 6" in text_m
        assert "bandi_http_inflight_requests " in text_m
        assert str(tmp_path) not in text_m
        assert token not in text_m

        # 排空等待在无在途请求时迅速返回 True
        t0 = time.monotonic()
        assert srv.wait_for_drain(timeout_s=2.0) is True
        assert (time.monotonic() - t0) < 1.0

    # 2) Portal-only 监听：/portal/readyz 同样感知 draining 状态返回 503
    with _running_bounded_server(tmp_path, portal_only=True, max_workers=4) as (host, port, srv, _app):
        st1, _ = _http_get(host, port, "/portal/readyz")
        assert st1 == 200
        srv.begin_drain()
        st2, raw2 = _http_get(host, port, "/portal/readyz")
        assert st2 == 503
        assert json.loads(raw2.decode("utf-8"))["status"] == "draining"


def test_portal_http_api_modular_slimming_targets() -> None:
    api_path = REPO_ROOT / "v2" / "portal" / "http_api.py"
    support_path = REPO_ROOT / "v2" / "portal" / "http_support.py"
    assert support_path.is_file()
    lines = api_path.read_text(encoding="utf-8").splitlines()
    # 原 1,115 行，v1.6.0 瘦身后应稳稳低于 950 行
    assert len(lines) < 950, f"v2/portal/http_api.py 仍过大：{len(lines)} 行"


def test_three_way_schema_sync_guard_passes_and_catches_drift(tmp_path: Path) -> None:
    # 正例：当前真实仓库三方一致
    ok_report = check_fde_schema_sync.check_schema_sync(REPO_ROOT)
    assert ok_report["ok"] is True, ok_report
    assert ok_report["schema_required_count"] >= 23
    assert ok_report["findings"] == []

    # 阴性对照（能红断言）：在临时副本的 Schema 中加入一个前端/后端均未实现的字段，守卫必须检出漂移
    fake_root = tmp_path / "fake-repo"
    (fake_root / "openspec" / "contracts").mkdir(parents=True)
    (fake_root / "fde-ui" / "src").mkdir(parents=True)
    (fake_root / "fde-portal" / "src").mkdir(parents=True)

    schema_obj = json.loads(
        (REPO_ROOT / "openspec" / "contracts" / "fde-api-v1.0.schema.json").read_text(encoding="utf-8")
    )
    schema_obj["required"].append("fabricated_missing_contract_field")
    (fake_root / "openspec" / "contracts" / "fde-api-v1.0.schema.json").write_text(
        json.dumps(schema_obj), encoding="utf-8"
    )
    shutil.copy2(REPO_ROOT / "fde-ui" / "src" / "types.ts", fake_root / "fde-ui" / "src" / "types.ts")
    shutil.copy2(REPO_ROOT / "fde-portal" / "src" / "types.ts", fake_root / "fde-portal" / "src" / "types.ts")

    bad_report = check_fde_schema_sync.check_schema_sync(fake_root)
    assert bad_report["ok"] is False
    joined = json.dumps(bad_report["findings"], ensure_ascii=False)
    assert "fabricated_missing_contract_field" in joined


def test_100_engagement_scale_concurrency_lock_order_and_r4_stress() -> None:
    res = stress_v16.run_stress_suite(engagements=100, workers=6, writes_per_worker=5)
    assert res["passed"] is True, res
    assert res["zero_external_customer_data"] is True
    assert res["scale_index_parity"]["ok"] is True
    assert res["scale_index_parity"]["engagement_count"] == 100
    assert res["scale_index_parity"]["in_sync"] is True
    assert res["concurrency_lock_order"]["ok"] is True
    assert res["concurrency_lock_order"]["errors"] == []
    assert res["concurrency_lock_order"]["chain_ok"] is True
    assert res["r4_recovery_guard"]["ok"] is True
    assert res["r4_recovery_guard"]["blocked_without_evidence"] is True
