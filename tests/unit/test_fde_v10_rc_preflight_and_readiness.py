"""v1.0.0-rc 全仓交付预检引擎、私有化硬门、RBAC/Scope 隔离与 CLI 退出码测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts import fde as fde_cli
from v2.console import server as console_server
from v2.fde import agent_routing, events, preflight, store, team_auth, writer

REPO_ROOT = Path(__file__).resolve().parents[2]


def _http_get(base_url: str, path: str, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(f"{base_url}{path}", method="GET", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def test_preflight_normal_vs_strict_privatization_and_secret_non_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 清理环境确保处于本地默认态
    for env_key in (
        "BANDI_CONSOLE_TOKEN",
        "BANDI_CONSOLE_TOKEN_FILE",
        "BANDI_SSO_MODE",
        "BANDI_SSO_ISSUER",
        "BANDI_SSO_AUDIENCE",
        "BANDI_SSO_HS256_SECRET",
        "BANDI_SSO_HS256_SECRET_FILE",
        "BANDI_SECRET_PROVIDER",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # 1) 常规模式：本地无 SSO/env 时给 warn，但 0 fail => ready=True
    normal = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=False)
    assert normal["contract_version"] == "v1.0"
    assert normal["ready"] is True
    assert normal["summary"]["fail"] == 0
    by_name = {c["name"]: c for c in normal["checks"]}
    assert by_name["contract_schema"]["status"] == "pass"
    assert by_name["deploy_artifacts"]["status"] == "pass"
    assert by_name["capability_packs"]["status"] == "pass"
    assert by_name["agent_routing_integrity"]["status"] == "pass"
    assert by_name["sso_and_secrets"]["status"] == "warn"

    # 2) 严格私有化模式：缺少 env/secret_file 或 SSO 时必 fail => ready=False
    strict_fail = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=True)
    assert strict_fail["ready"] is False
    assert {c["name"]: c for c in strict_fail["checks"]}["sso_and_secrets"]["status"] == "fail"

    # 3) 配齐受控令牌与 OIDC HS256 → 严格私有化全绿且报告绝不回显明文秘密
    secret_token = "SUPER-SECRET-TOKEN-V10-DO-NOT-ECHO"
    secret_jwt = "SUPER-SECRET-JWT-SIGNING-KEY-V10"
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN", secret_token)
    monkeypatch.setenv("BANDI_SSO_MODE", "oidc_hs256")
    monkeypatch.setenv("BANDI_SSO_ISSUER", "https://idp.corp.internal")
    monkeypatch.setenv("BANDI_SSO_AUDIENCE", "bandi-fde")
    monkeypatch.setenv("BANDI_SSO_HS256_SECRET", secret_jwt)

    strict_ok = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=True)
    assert strict_ok["ready"] is True
    assert strict_ok["summary"]["fail"] == 0
    assert {c["name"]: c for c in strict_ok["checks"]}["sso_and_secrets"]["status"] == "pass"
    blob = json.dumps(strict_ok, ensure_ascii=False)
    assert secret_token not in blob
    assert secret_jwt not in blob


def test_preflight_detects_corrupt_template_tampered_events_and_ollama_regression(tmp_path: Path) -> None:
    # A) 损坏模板文件必红
    bad_tpl = tmp_path / "fde" / "template-catalog" / "templates" / ("a" * 64) / ("b" * 64 + ".json")
    bad_tpl.parent.mkdir(parents=True, exist_ok=True)
    bad_tpl.write_text("{corrupt-template", encoding="utf-8")
    r_tpl = preflight.run_preflight(REPO_ROOT, tmp_path)
    assert r_tpl["ready"] is False
    assert {c["name"]: c for c in r_tpl["checks"]}["template_catalog_integrity"]["status"] == "fail"
    bad_tpl.unlink()

    # B) 单项目未达 release_ready 与事件链篡改均必红
    writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="eng-pre", customer="预检客户", title="预检项目", data_level="L3",
    )
    writer.activate_engagement(
        tmp_path, "eng-pre", nda_ref="NDA-1", sow_ref="SOW-1", client_dri="dri@x.local", compliance_path="离线",
    )
    r_unready = preflight.run_preflight(REPO_ROOT, tmp_path, engagement_id="eng-pre")
    assert r_unready["ready"] is False
    eng_chk = {c["name"]: c for c in r_unready["checks"]}["engagement_release_readiness"]
    assert eng_chk["status"] == "fail"
    assert "l3_acceptance=False" in eng_chk["detail"]

    # 篡改 events.jsonl
    ev_path = events.event_log_path(tmp_path, "eng-pre")
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    ev_path.write_text('{"corrupt_chain": true}\n', encoding="utf-8")
    r_tamper = preflight.run_preflight(REPO_ROOT, tmp_path, engagement_id="eng-pre")
    eng_chk2 = {c["name"]: c for c in r_tamper["checks"]}["engagement_release_readiness"]
    assert eng_chk2["status"] == "fail" and "哈希链" in eng_chk2["detail"]

    # C) 注册入口即拒绝 ollama:*；即便磁盘被人工篡改偷塞 ollama:*，preflight 依然必红
    with pytest.raises(agent_routing.AgentRoutingError) as exc_ol:
        agent_routing.register_agent_card(
            tmp_path,
            agent_id="bad-local",
            display_name="非法旧执行器",
            model_family="local_x",
            deployment="local",
            max_data_level="L3",
            capabilities=["builder"],
            executor_ref="ollama:qwen",
        )
    assert exc_ol.value.code == "invalid"

    cards_path = agent_routing.agent_cards_path(tmp_path)
    cards_path.parent.mkdir(parents=True, exist_ok=True)
    tampered_cards = agent_routing.default_agent_cards() + [
        {
            "agent_id": "bad-local",
            "display_name": "篡改旧执行器",
            "model_family": "local_x",
            "deployment": "local",
            "max_data_level": "L3",
            "status": "active",
            "origin": "registered",
            "executor_ref": "ollama:qwen",
            "capabilities": ["builder"],
            "readonly_only": False,
            "cost_tier": "low",
            "eval_records": [],
            "updated_at": "2026-12-23T00:00:00+00:00",
        }
    ]
    cards_path.write_text(json.dumps({"version": 1, "agents": tampered_cards}), encoding="utf-8")
    r_ol = preflight.run_preflight(REPO_ROOT, tmp_path)
    assert r_ol["ready"] is False
    assert {c["name"]: c for c in r_ol["checks"]}["agent_routing_integrity"]["status"] == "fail"


def test_http_preflight_rbac_scope_and_cli_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    for env_key in ("BANDI_CONSOLE_TOKEN", "BANDI_CONSOLE_TOKEN_FILE", "BANDI_SSO_MODE"):
        monkeypatch.delenv(env_key, raising=False)

    writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="eng-scope-a", customer="A", title="A", data_level="L2",
    )
    writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="eng-scope-b", customer="B", title="B", data_level="L3",
    )
    fde_op = team_auth.create_operator(
        tmp_path, operator_id="fde-1", email="fde@corp.local", name="FDE", role="fde",
    )
    lead_scoped = team_auth.create_operator(
        tmp_path,
        operator_id="lead-a",
        email="lead-a@corp.local",
        name="LeadA",
        role="fde_lead",
        engagement_scopes=["eng-scope-a"],
    )

    app = console_server.ConsoleApp(data_dir=tmp_path, repo_root=REPO_ROOT, require_read_auth=True)
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 普通 fde → 403 forbidden
        st, err = _http_get(base, "/api/fde/system/preflight", {"X-Console-Token": fde_op["token"]})
        assert st == 403 and err["error"]["code"] == "forbidden"

        # scoped lead 越界查 eng-scope-b → 403 engagement_scope_forbidden
        st, err = _http_get(
            base, "/api/fde/system/preflight?engagement_id=eng-scope-b", {"X-Console-Token": lead_scoped["token"]},
        )
        assert st == 403 and err["error"]["code"] == "engagement_scope_forbidden"

        # scoped lead 正常查询 → 200 且仅统计 1 个授权项目
        st, ok = _http_get(base, "/api/fde/system/preflight", {"X-Console-Token": lead_scoped["token"]})
        assert st == 200
        assert ok["preflight"]["contract_version"] == "v1.0"
        pf_chk = {c["name"]: c for c in ok["preflight"]["checks"]}["portfolio_integrity"]
        assert "授权项目 1 个" in pf_chk["detail"]
    finally:
        httpd.shutdown()
        httpd.server_close()

    # CLI exit code 语义：常规 0、严格私有化未配齐 2
    capsys.readouterr()
    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "preflight"]) == 0
    out_ok = json.loads(capsys.readouterr().out)
    assert out_ok["preflight"]["ready"] is True

    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "preflight", "--strict-privatization"]) == 2
    out_fail = json.loads(capsys.readouterr().out)
    assert out_fail["preflight"]["ready"] is False
