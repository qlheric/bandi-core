"""v1.2.0 综合验证测试：云原生探针/脱敏 Prometheus /metrics、K8s/Helm 供应链离线审计、
结构瘦身守恒、D-031 可丢弃 SQLite 只读索引投影与云派发策略收口。"""

from __future__ import annotations

from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import shutil
import threading
import zipfile

import pytest

from scripts import check_supply_chain
from scripts import fde as fde_cli
from v2.console import policy as policy_mod
from v2.console import server as console_server
from v2.fde import airgap_ops
from v2.fde import api as fde_api
from v2.fde import index_cache
from v2.fde import preflight
from v2.fde import writer as fde_writer

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _tree_bytes(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


class _StubRunner:
    def __init__(self) -> None:
        self.submitted: list[dict] = []

    def list(self, limit: int = 200) -> list[dict]:
        return []

    def submit(self, prompt: str, executor: str | None = None, *, kind: str | None = None, fields: dict | None = None) -> dict:
        row = {
            "job_id": f"job-{len(self.submitted) + 1}",
            "status": "queued",
            "executor": executor or "worker:default",
            "model": "",
            "capability": "",
            "kind": kind or "",
            "route": [],
            "attempt": 1,
            "position": 1,
            **(fields or {}),
        }
        self.submitted.append(row)
        return row


@contextmanager
def _running_server(data_dir: Path, *, portal_only: bool = False, require_read_auth: bool = True):
    app = console_server.ConsoleApp(
        data_dir=data_dir,
        token_path=data_dir / "console" / "token",
        require_read_auth=require_read_auth,
        job_runner=_StubRunner(),
    )
    httpd = console_server.make_server(app, host="127.0.0.1", port=0, portal_only=portal_only)
    host, port = httpd.server_address[:2]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield host, port, app
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3)


def _http_call(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict | None = None,
) -> tuple[int, str, bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        hdrs = dict(headers or {})
        raw = b""
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw if body is not None else None, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        ctype = resp.getheader("Content-Type") or ""
        return resp.status, ctype, data
    finally:
        conn.close()


# ================================================================ 1. 探针与脱敏 Prometheus /metrics


def test_probes_and_desensitized_prometheus_metrics_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BANDI_CONSOLE_TOKEN", raising=False)
    monkeypatch.delenv("BANDI_CONSOLE_TOKEN_FILE", raising=False)
    monkeypatch.delenv("BANDI_CONSOLE_TOKEN_VAULT_PATH", raising=False)
    monkeypatch.delenv("BANDI_SSO_MODE", raising=False)

    secret_customer = "SENSITIVE-BANK-CORP-XYZ"
    secret_eid = "eng-secret-bank-999"
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="tenant-alpha",
        engagement_id=secret_eid,
        customer=secret_customer,
        title="核心索引优化",
        data_level="L3",
    )

    # A) 内部 Console 监听（require_read_auth=True）
    with _running_server(tmp_path, portal_only=False, require_read_auth=True) as (host, port, app):
        token = app.get_token()

        # /healthz 免鉴权且脱敏
        st, _ct, raw = _http_call(host, port, "GET", "/healthz")
        assert st == 200
        hz = json.loads(raw.decode("utf-8"))
        assert hz["status"] == "ok" and hz["ok"] is True and hz["version"] == "1.2.0"
        assert str(tmp_path) not in raw.decode("utf-8")
        assert token not in raw.decode("utf-8")

        # /readyz 免鉴权、只读零写盘、脱敏
        before_tree = _tree_bytes(tmp_path)
        st, _ct, raw = _http_call(host, port, "GET", "/readyz")
        assert st == 200
        rz = json.loads(raw.decode("utf-8"))
        assert rz["ready"] is True and rz["checks"]["data_dir"] == "ok"
        assert _tree_bytes(tmp_path) == before_tree
        assert str(tmp_path) not in raw.decode("utf-8")

        # /metrics 无令牌必须 401
        st, _ct, _raw = _http_call(host, port, "GET", "/metrics")
        assert st == 401

        # /metrics 支持 X-Console-Token 与 Authorization: Bearer
        for hdr in ({"X-Console-Token": token}, {"Authorization": f"Bearer {token}"}):
            st, ct, raw = _http_call(host, port, "GET", "/metrics", headers=hdr)
            assert st == 200
            assert "text/plain" in ct and "0.0.4" in ct
            text = raw.decode("utf-8")
            assert 'bandi_build_info{version="1.2.0"' in text
            assert "bandi_engagements_total 1" in text
            assert 'bandi_engagements_by_data_level{data_level="L3"} 1' in text
            assert "bandi_http_requests_total{" in text
            # 严格零 PII / 零客户名 / 零 engagement_id / 零路径 / 零密钥
            assert secret_customer not in text
            assert secret_eid not in text
            assert token not in text
            assert str(tmp_path) not in text

        # 配置损坏的 BANDI_CONSOLE_TOKEN_FILE → /readyz 返回 503 且绝不泄漏路径
        bad_secret_path = tmp_path / "missing-secret.txt"
        monkeypatch.setenv("BANDI_CONSOLE_TOKEN_FILE", str(bad_secret_path))
        st, _ct, raw = _http_call(host, port, "GET", "/readyz")
        assert st == 503
        rz_bad = json.loads(raw.decode("utf-8"))
        assert rz_bad["ready"] is False and rz_bad["checks"]["auth_config"] == "fail"
        assert "missing-secret.txt" not in raw.decode("utf-8")

    # B) Portal-only 隔离监听：/portal/healthz & /portal/readyz=200，/healthz /readyz /metrics 全 404
    monkeypatch.delenv("BANDI_CONSOLE_TOKEN_FILE", raising=False)
    with _running_server(tmp_path, portal_only=True, require_read_auth=False) as (host, port, _app):
        st, _ct, raw = _http_call(host, port, "GET", "/portal/healthz")
        assert st == 200 and json.loads(raw.decode("utf-8"))["service"] == "bandi-fde-portal"
        st, _ct, raw = _http_call(host, port, "GET", "/portal/readyz")
        assert st == 200 and json.loads(raw.decode("utf-8"))["ready"] is True
        for forbidden in ("/healthz", "/readyz", "/metrics"):
            st, _ct, _raw = _http_call(host, port, "GET", forbidden)
            assert st == 404, forbidden


# ================================================================ 2. 供应链与 K8s/Helm 基线核查（正反例）


def test_supply_chain_and_k8s_baseline_passes_and_catches_tampering(tmp_path: Path) -> None:
    report = check_supply_chain.run_supply_chain_audit(REPO_ROOT)
    assert report["ok"] is True, report
    assert report["passed"] == report["total"] == 5

    # 复制受检子集到临时目录构造能红阴性对照
    fake_root = tmp_path / "repo"
    for rel in (
        "pyproject.toml",
        "uv.lock",
        "fde-ui/package-lock.json",
        "fde-portal/package-lock.json",
        "deploy/Dockerfile",
        "deploy/docker-compose.yml",
    ):
        dst = fake_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, dst)
    shutil.copytree(REPO_ROOT / "deploy" / "k8s", fake_root / "deploy" / "k8s")
    shutil.copytree(REPO_ROOT / "deploy" / "helm", fake_root / "deploy" / "helm")

    assert check_supply_chain.run_supply_chain_audit(fake_root)["ok"] is True

    # 阴性对照 1：篡改 K8s readOnlyRootFilesystem: false 必须红
    dep_console = fake_root / "deploy" / "k8s" / "deployment-console.yaml"
    orig_dep = dep_console.read_text(encoding="utf-8")
    dep_console.write_text(orig_dep.replace("readOnlyRootFilesystem: true", "readOnlyRootFilesystem: false"), encoding="utf-8")
    bad1 = check_supply_chain.run_supply_chain_audit(fake_root)
    assert bad1["ok"] is False
    dep_console.write_text(orig_dep, encoding="utf-8")

    # 阴性对照 2：删除 Default-Deny NetworkPolicy 必须红
    netpol = fake_root / "deploy" / "k8s" / "networkpolicy.yaml"
    orig_np = netpol.read_text(encoding="utf-8")
    netpol.write_text(orig_np.replace("podSelector: {}", "podSelector: {matchLabels: {a: b}}"), encoding="utf-8")
    bad2 = check_supply_chain.run_supply_chain_audit(fake_root)
    assert bad2["ok"] is False
    netpol.write_text(orig_np, encoding="utf-8")

    # 阴性对照 3：npm lockfile 注入非加密 http:// 包源必须红
    ui_lock = fake_root / "fde-ui" / "package-lock.json"
    orig_lock = json.loads(ui_lock.read_text(encoding="utf-8"))
    orig_lock["packages"]["node_modules/evil-pkg"] = {
        "version": "1.0.0",
        "resolved": "http://insecure.example/evil-1.0.0.tgz",
        "integrity": "sha512-abc",
    }
    ui_lock.write_text(json.dumps(orig_lock), encoding="utf-8")
    bad3 = check_supply_chain.run_supply_chain_audit(fake_root)
    assert bad3["ok"] is False


# ================================================================ 3. 结构瘦身守恒


def test_structural_slimming_targets_and_compatibility() -> None:
    server_lines = (REPO_ROOT / "v2" / "console" / "server.py").read_text(encoding="utf-8").splitlines()
    routes_lines = (REPO_ROOT / "v2" / "console" / "fde_routes.py").read_text(encoding="utf-8").splitlines()
    cli_lines = (REPO_ROOT / "scripts" / "fde.py").read_text(encoding="utf-8").splitlines()
    assert len(server_lines) < 3500, f"server.py 仍过长：{len(server_lines)}"
    assert len(routes_lines) < 920, f"fde_routes.py 仍接近红线：{len(routes_lines)}"
    assert len(cli_lines) < 200, f"scripts/fde.py 未收敛：{len(cli_lines)}"
    assert (REPO_ROOT / "fde-ui" / "src" / "components" / "adminHelpers.tsx").is_file()
    # 兼容导出符号守恒
    for name in (
        "validate_port",
        "probe_processes",
        "ProcessProbeCache",
        "read_chain_runs",
        "summarize_snapshot",
        "read_brief_next_run",
        "gateway_heartbeat_status",
    ):
        assert hasattr(console_server, name), name


# ================================================================ 4. D-031 可丢弃 SQLite 只读索引投影


def test_d031_disposable_sqlite_index_lifecycle_drift_corrupt_and_backup_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("BANDI_FDE_INDEX_AUTO_REFRESH", raising=False)
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="t-fin",
        engagement_id="eng-alpha",
        customer="ACME-FIN",
        title="SQL 诊断顾问",
        data_level="L2",
    )
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="t-med",
        engagement_id="eng-beta",
        customer="BETA-MED",
        title="病历质控",
        data_level="L3",
    )

    # 1) 未建索引：list_engagements 零写盘且返回正确文件真源
    before = _tree_bytes(tmp_path)
    rows = fde_api.list_engagements(tmp_path)
    assert len(rows) == 2
    assert _tree_bytes(tmp_path) == before
    assert index_cache.index_status(tmp_path)["exists"] is False

    # 2) CLI index-rebuild 建索引 + index-verify 零差异通过
    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "index-rebuild"]) == 0
    rebuilt = json.loads(capsys.readouterr().out)["index_rebuild"]
    assert rebuilt["engagement_count"] == 2 and rebuilt["disposable"] is True
    assert index_cache.index_path(tmp_path).is_file()

    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "index-verify"]) == 0
    ver = json.loads(capsys.readouterr().out)["index_verify"]
    assert ver["parity_ok"] is True and ver["index_hit"] is True and ver["diff_ids"] == []

    # 3) 过滤查询命中 SQLite 且零磁盘副作用
    snap_with_index = _tree_bytes(tmp_path)
    filtered = fde_api.list_engagements(tmp_path, tenant_id="t-med", data_level="L3", q="病历")
    assert [r["engagement_id"] for r in filtered] == ["eng-beta"]
    assert _tree_bytes(tmp_path) == snap_with_index

    # 4) 同字节长度原地改写文件真源（L2 → L3）→ 指纹立变，list_engagements 无副作用回退文件真源
    eng_file = tmp_path / "fde" / "engagements" / "eng-alpha" / "engagement.json"
    raw_txt = eng_file.read_text(encoding="utf-8")
    assert '"data_level": "L2"' in raw_txt
    eng_file.write_text(raw_txt.replace('"data_level": "L2"', '"data_level": "L3"'), encoding="utf-8")
    assert index_cache.index_status(tmp_path)["fresh"] is False
    snap_after_edit = _tree_bytes(tmp_path)
    live_rows = fde_api.list_engagements(tmp_path)
    assert {r["engagement_id"]: r["data_level"] for r in live_rows} == {"eng-alpha": "L3", "eng-beta": "L3"}
    assert _tree_bytes(tmp_path) == snap_after_edit  # 读路径绝不偷偷写盘

    # 5) 索引文件损坏 → 自动回退文件真源，不 500，重建即自愈
    index_cache.index_path(tmp_path).write_bytes(b"corrupt-sqlite-bytes-not-valid")
    assert index_cache.index_status(tmp_path)["corrupt"] is True
    assert len(fde_api.list_engagements(tmp_path)) == 2
    index_cache.rebuild_index(tmp_path)
    assert index_cache.index_status(tmp_path)["fresh"] is True
    assert index_cache.index_status(tmp_path)["corrupt"] is False

    # 6) 备份归档必须排除可丢弃 .index/ 目录
    bk_zip = tmp_path / "backup.zip"
    airgap_ops.create_data_backup(tmp_path, bk_zip)
    with zipfile.ZipFile(bk_zip, "r") as zf:
        names = zf.namelist()
    assert not any(".index/" in n for n in names), names

    # 7) HTTP GET /api/fde/system/index & POST /api/fde/system/index/rebuild & 过滤 GET /api/fde/engagements
    with _running_server(tmp_path, portal_only=False, require_read_auth=True) as (host, port, app):
        hdr = {"X-Console-Token": app.get_token()}
        st, _ct, raw = _http_call(host, port, "GET", "/api/fde/system/index", headers=hdr)
        assert st == 200
        body = json.loads(raw.decode("utf-8"))
        assert body["index_status"]["fresh"] is True and body["parity"]["parity_ok"] is True

        st, _ct, raw = _http_call(host, port, "GET", "/api/fde/engagements?tenant_id=t-fin", headers=hdr)
        assert st == 200
        lst = json.loads(raw.decode("utf-8"))
        assert [row["engagement_id"] for row in lst["items"]] == ["eng-alpha"]

        st, _ct, raw = _http_call(host, port, "POST", "/api/fde/system/index/rebuild", headers=hdr, body={})
        assert st == 200 and json.loads(raw.decode("utf-8"))["index_rebuild"]["engagement_count"] == 2

    # 8) index-drop 丢弃索引后系统仍完全正常；开启 AUTO_REFRESH 后写入自动同步刷新
    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "index-drop"]) == 0
    assert not index_cache.index_path(tmp_path).exists()
    assert len(fde_api.list_engagements(tmp_path)) == 2

    monkeypatch.setenv("BANDI_FDE_INDEX_AUTO_REFRESH", "1")
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="t-auto",
        engagement_id="eng-gamma",
        customer="GAMMA",
        title="自动刷新测试",
        data_level="L1",
    )
    st_auto = index_cache.index_status(tmp_path)
    assert st_auto["exists"] is True and st_auto["fresh"] is True and st_auto["engagement_count"] == 3


# ================================================================ 5. 云派发数据分级策略收口


def test_strict_cloud_data_level_policy_closure_and_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BANDI_STRICT_CLOUD_DATA_LEVEL", raising=False)
    # 非严格模式：纯空任务保持旧兼容，但带 tenant_id / customer 未定级立即拦截
    assert policy_mod.cloud_dispatch_blocker({}) == ""
    assert policy_mod.cloud_dispatch_blocker({"tenant_id": "t1"}) != ""
    assert policy_mod.cloud_dispatch_blocker({"customer": "ACME"}) != ""
    assert policy_mod.cloud_dispatch_blocker({"tenant_id": "t1", "data_level": "L1"}) == ""
    assert policy_mod.cloud_dispatch_blocker({}, strict_unclassified=True) != ""

    # 开启 BANDI_STRICT_CLOUD_DATA_LEVEL=1 → 连无归属空任务也按 L3 拒绝，L1 才放行
    monkeypatch.setenv("BANDI_STRICT_CLOUD_DATA_LEVEL", "1")
    assert policy_mod.is_strict_cloud_policy_enabled() is True
    assert policy_mod.cloud_dispatch_blocker({}) != ""
    assert policy_mod.cloud_dispatch_blocker({"data_level": "L1"}) == ""

    # 真 HTTP /api/dispatch：严格策略下无 engagement_id 未定级派单必须 403 data_level_blocked
    with _running_server(tmp_path, portal_only=False, require_read_auth=True) as (host, port, app):
        hdr = {"X-Console-Token": app.get_token()}
        st, _ct, raw = _http_call(
            host,
            port,
            "POST",
            "/api/dispatch",
            headers=hdr,
            body={"prompt": "无归属未定级任务尝试派云"},
        )
        assert st == 403
        assert json.loads(raw.decode("utf-8"))["error"]["code"] == "data_level_blocked"

        # 显式标 L1 放行
        st_ok, _ct, _raw = _http_call(
            host,
            port,
            "POST",
            "/api/dispatch",
            headers=hdr,
            body={"prompt": "公开 L1 文档任务", "data_level": "L1"},
        )
        assert st_ok == 202

    # Preflight 校验：=1 为 pass；未设为 warn；严格私有化下显式 =0 必 fail
    r_pass = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=False)
    by_name = {c["name"]: c for c in r_pass["checks"]}
    assert r_pass["schema_version"] == "1.2.0"
    assert by_name["cloud_data_level_policy"]["status"] == "pass"
    assert by_name["index_projection"]["status"] == "pass"

    monkeypatch.delenv("BANDI_STRICT_CLOUD_DATA_LEVEL", raising=False)
    r_warn = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=False)
    assert {c["name"]: c for c in r_warn["checks"]}["cloud_data_level_policy"]["status"] == "warn"

    monkeypatch.setenv("BANDI_STRICT_CLOUD_DATA_LEVEL", "0")
    r_fail = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=True)
    assert {c["name"]: c for c in r_fail["checks"]}["cloud_data_level_policy"]["status"] == "fail"
    assert r_fail["ready"] is False
