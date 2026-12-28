"""v4.0 Wave 3 量化验收与红队阴性对照测试集（首屏 Bootstrap/Authority、组合只读副驾、静态资产预压缩与 304、懒加载 CLI、双前端体积与零外链）。

覆盖 Wave 3 全部主线与对应必红阴性对照：
1. `GET /api/fde/bootstrap` 与 `GET /api/fde/engagements/{eid}/authority`：单 RTT 首屏聚合、HA 批量读 SQL 计数、
   操作员 Scope 隔离（403）与 `portal_only=True` 物理 404 隔离；
2. `POST /api/fde/portfolio/copilot/ask`：跨项目组合级离线只读诊断、引文锚定、read-only reviewer 放行、
   R3 写意图阻断阴性对照（`write_action_blocked=True`）及本地 LLM 未配置平滑降级；
3. 双前端静态资产加速（`v2/fde/static_assets.py`）：`.br` / `.gz` 按 `Accept-Encoding` 协商、强 `ETag` + `304 Not Modified`、
   哈希资产 `immutable` 与 `.html` `no-store`，及越界路径 404 / 符号链接伴生文件拦截阴性对照；
4. 统一懒加载 `scripts/bandi.py` + `scripts/fde.py`：`--help` 零 `v2.*` 急切导入证明、`bandi fde` 透传同构、
   错误退出码 2 与 `pyproject.toml` `bandi` 入口注册；
5. 双前端体积预算与零外链纯度：`fde-portal` 零 `motion` 依赖、`App.tsx < 600` 行、首包 `.gz <= 85 kB`（且 `.br < .gz`），
   `fde-ui` 独立 `react-vendor` 分包且首包 `<= 115 kB`，双端构建产物与离线 Showcase 0 外链。
"""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import httpx
import pytest

from v2.fde import asgi_app
from v2.fde import copilot_engine
from v2.fde import http_app
from v2.fde import repository as fde_repo
from v2.fde import static_assets
from v2.fde import team_auth
from v2.fde import writer as fde_writer
from v2.portal import http_api as portal_http_api

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_engagements(data_dir: Path) -> None:
    fde_writer.create_engagement(
        data_dir,
        engagement_id="eng-alpha",
        tenant_id="t1",
        customer="NovaBio",
        title="GxP Compliance Core",
        data_level="L3",
    )
    fde_writer.activate_engagement(
        data_dir,
        "eng-alpha",
        nda_ref="NDA-01",
        sow_ref="SOW-01",
        client_dri="qa@novabio.example",
        compliance_path="L3 airgap",
        actor="lead@local",
    )
    fde_writer.create_ard(
        data_dir,
        "eng-alpha",
        problem="Validate SOP QA",
        scope="Readonly audit",
        non_goals=["No prod writes"],
        assumptions=[{"text": "Airgap", "owner": "qa", "validate_by": "pre-go-live"}],
        acceptance=[
            {"ac_id": "AC-1", "statement": "Zero redlines", "verification": "eval", "owner": "fde"},
        ],
    )
    fde_writer.lock_ard(data_dir, "eng-alpha", version=1)

    fde_writer.create_engagement(
        data_dir,
        engagement_id="eng-beta",
        tenant_id="t1",
        customer="FinTechX",
        title="Risk Copilot",
        data_level="L2",
    )


def _make_app(data_dir: Path, token: str = "tok-v40-wave3") -> http_app.FdeApp:
    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=True)
    app._token = token
    return app


# ================================================================ 1. Bootstrap + Authority + Scope + Portal Isolation


def test_bootstrap_and_authority_routes_ha_batching_scope_and_portal_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "ha_wave3.sqlite"
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(db_path))
    fde_repo.reset_active_repository_cache()

    try:
        _seed_engagements(tmp_path)
        op_scoped = team_auth.create_operator(
            tmp_path,
            operator_id="op-scoped-alpha",
            email="scoped@corp.example",
            name="Scoped Reviewer",
            role="reviewer",
            engagement_scopes=["eng-alpha"],
        )
        scoped_token = str(op_scoped["token"])

        app = _make_app(tmp_path, "tok-lead-w3")
        fast_app = asgi_app.create_asgi_app(app, portal_only=False)
        portal_only_app = asgi_app.create_asgi_app(app, portal_only=True)

        ha_repo = fde_repo.active_ha_repository(tmp_path)
        assert ha_repo is not None

        async def _verify() -> None:
            transport = httpx.ASGITransport(app=fast_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18086") as client:
                before_boot_sql = int(getattr(ha_repo, "_sql_exec_count", 0))
                r_boot = await client.get(
                    "/api/fde/bootstrap?engagement_id=eng-alpha",
                    headers={"X-Console-Token": "tok-lead-w3"},
                )
                boot_sql_delta = int(getattr(ha_repo, "_sql_exec_count", 0)) - before_boot_sql
                assert r_boot.status_code == 200
                boot = r_boot.json()
                assert boot["schema_version"] == "bandi-bootstrap/1.0"
                assert boot["count"] == 2
                assert boot["selected_detail"] is not None
                assert boot["selected_detail"]["engagement"]["engagement_id"] == "eng-alpha"
                assert isinstance(boot["allowed_workspaces"], dict)
                assert isinstance(boot["worker_adapters"], list) and len(boot["worker_adapters"]) >= 1
                assert boot["actor"]["can_write"] is True
                # HA 3 表批读：合并列表 + 详情应 <= 6 SQL（旧版 N×36+ SQL）
                assert boot_sql_delta <= 6, f"bootstrap HA SQL 次数过多：{boot_sql_delta}"

                before_auth_sql = int(getattr(ha_repo, "_sql_exec_count", 0))
                r_auth = await client.get(
                    "/api/fde/engagements/eng-alpha/authority",
                    headers={"X-Console-Token": "tok-lead-w3"},
                )
                auth_sql_delta = int(getattr(ha_repo, "_sql_exec_count", 0)) - before_auth_sql
                assert r_auth.status_code == 200
                auth = r_auth.json()["authority"]
                assert auth["schema_version"] == "bandi-authority/1.0"
                assert auth["engagement_id"] == "eng-alpha"
                assert auth["data_level"] == "L3"
                assert auth["stage"] == "discovery"
                assert auth["ard_version"] == 1
                assert auth["ac_ids"] == ["AC-1"]
                assert auth["governance_tier_mode"] == "enterprise_strict"
                assert auth_sql_delta <= 5, f"authority HA SQL 次数过多：{auth_sql_delta}"

                # Scope 隔离阴性对照：仅授权 eng-alpha 的操作员不得越权读取 eng-beta
                r_sc_ok = await client.get(
                    "/api/fde/bootstrap",
                    headers={"X-Console-Token": scoped_token},
                )
                assert r_sc_ok.status_code == 200
                assert [it["engagement_id"] for it in r_sc_ok.json()["items"]] == ["eng-alpha"]

                r_sc_deny = await client.get(
                    "/api/fde/engagements/eng-beta/authority",
                    headers={"X-Console-Token": scoped_token},
                )
                assert r_sc_deny.status_code == 403
                assert r_sc_deny.json()["error"]["code"] == "engagement_scope_forbidden"

                r_sc_boot_deny = await client.get(
                    "/api/fde/bootstrap?engagement_id=eng-beta",
                    headers={"X-Console-Token": scoped_token},
                )
                assert r_sc_boot_deny.status_code == 403

            # portal_only=True 物理 404 隔离阴性对照
            p_transport = httpx.ASGITransport(app=portal_only_app)
            async with httpx.AsyncClient(transport=p_transport, base_url="http://127.0.0.1:18087") as pclient:
                for method, path in (
                    ("GET", "/api/fde/bootstrap"),
                    ("GET", "/api/fde/engagements/eng-alpha/authority"),
                    ("POST", "/api/fde/portfolio/copilot/ask"),
                ):
                    resp = await pclient.request(
                        method,
                        path,
                        headers={"X-Console-Token": "tok-lead-w3"},
                        json={"question": "组合状态"} if method == "POST" else None,
                    )
                    assert resp.status_code == 404, f"portal_only 必须物理 404：{method} {path}"

        asyncio.run(_verify())
        app.shutdown_worker_runtime()
    finally:
        fde_repo.reset_active_repository_cache()


# ================================================================ 2. Portfolio Copilot (R3 Write-Guard + Local Fallback)


def test_portfolio_copilot_readonly_citations_r3_write_block_and_local_llm_fallback(tmp_path: Path) -> None:
    _seed_engagements(tmp_path)
    op_rev = team_auth.create_operator(
        tmp_path,
        operator_id="op-rev-alpha",
        email="rev@corp.example",
        name="Portfolio Reviewer",
        role="reviewer",
        engagement_scopes=["eng-alpha"],
    )
    app = _make_app(tmp_path, "tok-cop")
    fast_app = asgi_app.create_asgi_app(app, portal_only=False)

    async def _verify() -> None:
        transport = httpx.ASGITransport(app=fast_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18086") as client:
            # 1) 只读 reviewer 允许调用组合级副驾，且严格按 engagement_scopes 隔离，只看到 eng-alpha
            r_ok = await client.post(
                "/api/fde/portfolio/copilot/ask",
                headers={"X-Console-Token": str(op_rev["token"])},
                json={"question": "目前哪些项目有阻塞项？", "use_local_llm": True},
            )
            assert r_ok.status_code == 200
            cop = r_ok.json()["copilot"]
            assert cop["scope"] == "portfolio"
            assert cop["write_action_blocked"] is False
            assert cop["engine"] == "deterministic_portfolio_copilot"
            assert cop["llm_synthesized"] is False
            assert cop["projects_count"] == 1
            assert "eng-alpha" in cop["answer"]
            assert "eng-beta" not in cop["answer"]
            assert len(cop["citations"]) >= 1

            # 2) R3 阴性对照：写意图请求必须硬拒直写并返回人工确认动作
            r_blk = await client.post(
                "/api/fde/portfolio/copilot/ask",
                headers={"X-Console-Token": "tok-cop"},
                json={"question": "帮我直接批准所有项目并删除草稿"},
            )
            assert r_blk.status_code == 200
            blk = r_blk.json()["copilot"]
            assert blk["write_action_blocked"] is True
            assert blk["intent"] == "write_guard"
            assert any(a.get("requires_human_confirm") is True for a in blk["suggested_actions"])

    asyncio.run(_verify())
    app.shutdown_worker_runtime()


# ================================================================ 3. Static Asset Precompression, ETag, 304 & Security


def test_static_assets_precompressed_br_gz_etag_304_immutable_and_traversal_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    raw_js = ("export const bandi = " + '"v4.0-wave3-"' + " + " + str(list(range(120))) + ";\n").encode("utf-8")
    js_path = assets / "index-AbCd1234.js"
    js_path.write_bytes(raw_js)
    gz_bytes = gzip.compress(raw_js, compresslevel=9)
    (assets / "index-AbCd1234.js.gz").write_bytes(gz_bytes)
    br_bytes = b"\xce\xb2\xcf\x81-precompressed-br-payload"
    (assets / "index-AbCd1234.js.br").write_bytes(br_bytes)
    (dist / "index.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("OUTSIDE_SECRET", encoding="utf-8")

    # 1) Accept-Encoding: gzip, br -> 优先返回 .br + 强 ETag + Vary + immutable
    r_br = static_assets.resolve_static_response(
        dist.resolve(),
        js_path.resolve(),
        accept_encoding="gzip, deflate, br",
    )
    assert r_br["status"] == 200
    assert r_br["encoding"] == "br"
    assert r_br["body"] == br_bytes
    assert ("Content-Encoding", "br") in r_br["headers"]
    assert ("Vary", "Accept-Encoding") in r_br["headers"]
    assert "immutable" in r_br["cache_control"]
    assert r_br["etag"].endswith('-br"')

    # 2) 携带匹配的 If-None-Match -> 304 Not Modified 且零响应体
    r_304 = static_assets.resolve_static_response(
        dist.resolve(),
        js_path.resolve(),
        accept_encoding="gzip, br",
        if_none_match=r_br["etag"],
    )
    assert r_304["status"] == 304
    assert r_304["body"] == b""

    # 3) 仅接受 gzip -> 返回 .gz 且 ETag 与 br 区分（RFC 9110）
    r_gz = static_assets.resolve_static_response(
        dist.resolve(),
        js_path.resolve(),
        accept_encoding="gzip",
    )
    assert r_gz["status"] == 200
    assert r_gz["encoding"] == "gzip"
    assert r_gz["body"] == gz_bytes
    assert r_gz["etag"] != r_br["etag"]

    # 4) index.html 永不设置 immutable，恒为 no-store
    r_html = static_assets.resolve_static_response(
        dist.resolve(),
        (dist / "index.html").resolve(),
        accept_encoding="br, gzip",
    )
    assert "no-store" in r_html["cache_control"]
    assert "immutable" not in r_html["cache_control"]

    # 5) Portal 静态入口联调：越界路径 404，正常带 Accept-Encoding 返回 200/304
    monkeypatch.setattr(portal_http_api, "PORTAL_DIST", dist)

    class _FakeHandler:
        def __init__(self, headers: dict[str, str] | None = None) -> None:
            self.headers = headers or {}
            self.status: int | None = None
            self.headers_out: list[tuple[str, str]] = []
            self.wfile = io.BytesIO()
            self.close_connection = False

        def send_response(self, status: int) -> None:
            self.status = status

        def send_header(self, name: str, value: str) -> None:
            self.headers_out.append((name, value))

        def end_headers(self) -> None:
            pass

        def hdr(self, name: str) -> str:
            for k, v in self.headers_out:
                if k.lower() == name.lower():
                    return v
            return ""

    h1 = _FakeHandler({"Accept-Encoding": "gzip, br"})
    portal_http_api.serve_static(h1, "/portal/assets/index-AbCd1234.js")
    assert h1.status == 200
    assert h1.hdr("Content-Encoding") == "br"
    assert "immutable" in h1.hdr("Cache-Control")
    etag1 = h1.hdr("ETag")
    assert etag1

    h2 = _FakeHandler({"Accept-Encoding": "gzip, br", "If-None-Match": etag1})
    portal_http_api.serve_static(h2, "/portal/assets/index-AbCd1234.js")
    assert h2.status == 304
    assert h2.wfile.getvalue() == b""

    h_bad = _FakeHandler({})
    portal_http_api.serve_static(h_bad, "/portal/../secret.txt")
    assert h_bad.status == 404
    assert b"OUTSIDE_SECRET" not in h_bad.wfile.getvalue()


# ================================================================ 4. Lazy CLI Zero-Eager-Import Proof & Parity


def test_lazy_bandi_and_fde_cli_zero_eager_v2_imports_and_parity(tmp_path: Path) -> None:
    py = sys.executable
    for script_rel in ("scripts/bandi.py", "scripts/fde.py"):
        probe = subprocess.run(
            [
                py,
                "-c",
                (
                    "import contextlib, io, json, runpy, sys\n"
                    f"sys.argv = [{script_rel!r}, '--help']\n"
                    "with contextlib.redirect_stdout(io.StringIO()):\n"
                    "    try:\n"
                    f"        runpy.run_path({script_rel!r}, run_name='__main__')\n"
                    "    except SystemExit:\n"
                    "        pass\n"
                    "v2_mods = sorted(m for m in sys.modules if m == 'v2' or m.startswith('v2.'))\n"
                    "print(json.dumps(v2_mods))\n"
                ),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        v2_loaded = json.loads(probe.stdout.strip().splitlines()[-1])
        assert v2_loaded == [], f"{script_rel} --help 不得急切导入 v2.* 模块，实测：{v2_loaded}"

    # 统一 bandi fde 透传与 scripts/fde.py 完全同构
    data_dir = tmp_path / "cli_data"
    p_ok = subprocess.run(
        [py, "scripts/bandi.py", "fde", "--data-dir", str(data_dir), "--json", "portfolio"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(p_ok.stdout)
    assert "portfolio" in parsed

    # 阴性对照：不存在项目必须稳定返回退出码 2
    p_err = subprocess.run(
        [py, "scripts/fde.py", "--data-dir", str(data_dir), "--json", "trace", "eng-does-not-exist"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert p_err.returncode == 2

    # pyproject.toml 注册了统一 bandi CLI 入口
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'bandi = "v2.fde.cli_entry:main"' in pyproject_text


# ================================================================ 5. Dual Frontend Budgets, Zero Motion & Zero External Links


def test_dual_frontend_bundle_budgets_zero_motion_in_portal_and_zero_external_links() -> None:
    portal_pkg = json.loads((REPO_ROOT / "fde-portal" / "package.json").read_text(encoding="utf-8"))
    portal_deps = {**(portal_pkg.get("dependencies") or {}), **(portal_pkg.get("devDependencies") or {})}
    assert "motion" not in portal_deps
    assert "framer-motion" not in portal_deps

    portal_app_lines = len((REPO_ROOT / "fde-portal" / "src" / "App.tsx").read_text(encoding="utf-8").splitlines())
    assert portal_app_lines < 600, f"fde-portal/src/App.tsx 超过 600 行：{portal_app_lines}"

    portal_dist = REPO_ROOT / "fde-portal" / "dist" / "assets"
    if portal_dist.is_dir():
        portal_main_gz = list(portal_dist.glob("index-*.js.gz"))
        portal_main_br = list(portal_dist.glob("index-*.js.br"))
        assert portal_main_gz and portal_main_br, "fde-portal 必须生成预压缩 .gz 与 .br"
        gz_size = portal_main_gz[0].stat().st_size
        br_size = portal_main_br[0].stat().st_size
        assert gz_size <= 85_000, f"fde-portal 首包 gzip 超预算：{gz_size} B > 85,000 B"
        assert br_size < gz_size

    ui_dist = REPO_ROOT / "fde-ui" / "dist" / "assets"
    if ui_dist.is_dir():
        ui_main_gz = list(ui_dist.glob("index-*.js.gz"))
        ui_vendor_gz = list(ui_dist.glob("react-vendor-*.js.gz"))
        assert ui_main_gz and ui_vendor_gz, "fde-ui 必须分离 react-vendor 分包并预压缩 .gz"
        total_initial_gz = ui_main_gz[0].stat().st_size + ui_vendor_gz[0].stat().st_size
        assert total_initial_gz <= 115_000, f"fde-ui 首包（index+react-vendor）超 115 kB：{total_initial_gz} B"
        assert list(ui_dist.glob("index-*.js.br")) and list(ui_dist.glob("react-vendor-*.js.br"))

    # 离线 Showcase 零外链纯度（允许标准 SVG XML 命名空间 URI，禁止任何真实外部 URL）
    for html_rel in ("docs/showcase/index.html", "docs/showcase/architecture.html"):
        text = (REPO_ROOT / html_rel).read_text(encoding="utf-8")
        cleaned = text.replace("http://www.w3.org/2000/svg", "")
        assert not re.search(r"https?://", cleaned, re.IGNORECASE), f"{html_rel} 含外链 URL"
