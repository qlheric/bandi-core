"""v1.1.0 单元、密码学交叉验真与端到端红队测试：
1. 私有化本地隔离模型执行器桥（v2/fde/local_executor.py + ConsoleApp._make_job_worker）：
   - SSRF / D-007 阻断（云端域名、公网 IP、169.254 元数据、IPv4-mapped IPv6、内嵌凭据、ollama:*）
   - 真实回环 OpenAI-compatible 服务端（/v1/models 探针 + /v1/chat/completions 推理 + 工作区隔离产物 + EvalRun 验真）
   - 真实 Console POST /api/dispatch 不注入 mock worker，直接经 _make_job_worker 跑通 L3 本地任务
2. 纯标准库 OIDC RS256 + JWKS（离线文件 & 受控回环 URL + kid 轮换）与 OpenSSL 真签名交叉验真：
   - 抗 alg=none、抗 HS256 公钥算法混淆、拒绝 <2048 位弱 RSA 密钥、拒绝错误 iss/aud/过期/篡改
   - HTTP Authorization: Bearer <rs256-jwt> 真鉴权与 engagement_scopes 隔离
3. 启动期受控秘密桥（Vault KV2 主令牌加载 fail-closed、SSO *_FILE 秘密挂卷、security-status & preflight）
4. HTTP / CLI / Preflight 全量对齐：eval-record-evidence、template-review、template-promote --require-verified-review、local-probe 与 preflight --probe-local-llm。
"""

from __future__ import annotations

import base64
import http.server
import io
import json
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts import fde as fde_cli
from v2.console import auth as console_auth
from v2.console import server as console_server
from v2.fde import (
    eval_evidence,
    local_executor,
    preflight,
    secret_provider,
    sso_oidc,
    store,
    team_auth,
    template_extract,
    writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _http_call(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def _generate_rsa_keypair_via_openssl(bits: int = 2048) -> tuple[int, int, int, bytes]:
    """用本机 OpenSSL 生成真实 RSA 密钥并返回 (n, e, d, pem_bytes)，供交叉验真。"""
    openssl = shutil.which("openssl")
    assert openssl, "测试环境需要 openssl 用于生成 RSA 测试密钥"
    cp_gen = subprocess.run([openssl, "genrsa", str(bits)], capture_output=True, check=True)
    pem_bytes = cp_gen.stdout
    cp_txt = subprocess.run(
        [openssl, "rsa", "-text", "-noout"],
        input=pem_bytes,
        capture_output=True,
        check=True,
    )
    text = cp_txt.stdout.decode("utf-8", errors="replace")

    def _extract_hex_block(label: str) -> int:
        lines = text.splitlines()
        collecting = False
        hex_parts: list[str] = []
        for ln in lines:
            if not collecting:
                if ln.strip().startswith(label):
                    collecting = True
                    continue
            else:
                if ln.startswith("    ") or ln.startswith("\t"):
                    hex_parts.append(ln.strip().replace(":", ""))
                else:
                    break
        assert hex_parts, f"未在 openssl 输出中找到 {label}"
        return int("".join(hex_parts), 16)

    n = _extract_hex_block("modulus:")
    d = _extract_hex_block("privateExponent:")
    e = 65537
    return n, e, d, pem_bytes


def _openssl_rs256_sign_jwt(claims: dict[str, Any], pem_bytes: bytes, *, kid: str = "") -> str:
    """使用真实 `openssl dgst -sha256 -sign` 签发标准 RS256 JWT，与纯标准库验签做跨实现交叉验证。"""
    openssl = shutil.which("openssl")
    assert openssl
    header: dict[str, Any] = {"alg": "RS256", "typ": "JWT"}
    if kid:
        header["kid"] = kid
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")
    h_b64 = b64(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    with tempfile.NamedTemporaryFile(delete=False, suffix=".pem") as kf:
        kf.write(pem_bytes)
        key_path = Path(kf.name)
    try:
        cp = subprocess.run(
            [openssl, "dgst", "-sha256", "-sign", str(key_path)],
            input=signing_input,
            capture_output=True,
            check=True,
        )
    finally:
        key_path.unlink(missing_ok=True)
    return f"{h_b64}.{p_b64}.{b64(cp.stdout)}"


def _start_mock_local_openai_server(expected_api_key: str) -> tuple[http.server.ThreadingHTTPServer, str, list[dict[str, Any]]]:
    received: list[dict[str, Any]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _send(self, status: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if expected_api_key and self.headers.get("Authorization") != f"Bearer {expected_api_key}":
                self._send(401, {"error": "unauthorized"})
                return
            if self.path == "/v1/models":
                self._send(200, {"object": "list", "data": [{"id": "qwen2.5-coder-local"}, {"id": "deepseek-r1-local"}]})
                return
            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if expected_api_key and self.headers.get("Authorization") != f"Bearer {expected_api_key}":
                self._send(401, {"error": "unauthorized"})
                return
            if self.path == "/v1/chat/completions":
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append(body)
                user_prompt = body["messages"][-1]["content"]
                self._send(
                    200,
                    {
                        "id": "chatcmpl-local-1",
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": f"LOCAL_AIRGAP_OK::{user_prompt[:40]}",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                    },
                )
                return
            self._send(404, {"error": "not_found"})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    return srv, url, received


def _seed_active_eng(data_dir: Path, eid: str, *, data_level: str = "L3") -> Path:
    writer.create_engagement(
        data_dir,
        tenant_id="t-v11",
        engagement_id=eid,
        customer="脱敏测试客户",
        title=f"v1.1-{eid}",
        data_level=data_level,
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-11",
        sow_ref="SOW-11",
        client_dri="dri@v11.local",
        compliance_path="离线脱敏",
    )
    writer.create_ard(
        data_dir,
        eid,
        problem="本地执行器与企业 OIDC RS256 闭环",
        scope="v1.1 能力",
        non_goals=["不接真实客户数据"],
        acceptance=[{"ac_id": "AC-1", "statement": "本地推理与预检均通过", "verification": "eval"}],
    )
    writer.lock_ard(data_dir, eid)
    return store.engagement_dir(data_dir, eid)


# ---------------------------------------------------------------- 1. 私有化本地执行器桥与真派单


def test_local_executor_ssrf_guards_and_real_console_dispatch_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A) 严禁 ollama:* 与非 local-* 执行器
    with pytest.raises(local_executor.LocalExecutorError) as exc_ol:
        local_executor.make_local_worker("ollama:qwen")
    assert exc_ol.value.code == "retired_executor"

    with pytest.raises(local_executor.LocalExecutorError) as exc_non:
        local_executor.make_local_worker("worker:headless")
    assert exc_non.value.code == "invalid_executor"

    # B) SSRF & D-007 云端防外泄红线（默认仅回环）
    for bad_url in (
        "https://api.openai.com/v1",
        "https://api.anthropic.com/v1",
        "https://api.deepseek.com/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://[::ffff:169.254.169.254]/v1",
        "http://8.8.8.8:8000/v1",
        "http://10.1.2.3:8000/v1",
        "http://user:pass@127.0.0.1:8000/v1",
        "http://127.0.0.1:8000/v1?x=1",
    ):
        with pytest.raises(local_executor.LocalExecutorError) as exc_bad:
            local_executor.validate_local_base_url(bad_url, env={})
        assert exc_bad.value.code == "unsafe_endpoint", f"应拦截 {bad_url}"

    # 显式授权私网放行 RFC1918，但依然硬拒 169.254 元数据与公有云域名
    assert local_executor.validate_local_base_url(
        "http://10.1.2.3:8000/v1",
        env={local_executor.LOCAL_LLM_ALLOW_PRIVATE_NET_ENV: "1"},
    ) == "http://10.1.2.3:8000/v1"
    for still_bad in ("http://169.254.169.254/v1", "https://api.openai.com/v1", "http://8.8.8.8:8000/v1"):
        with pytest.raises(local_executor.LocalExecutorError):
            local_executor.validate_local_base_url(
                still_bad,
                env={
                    local_executor.LOCAL_LLM_ALLOW_PRIVATE_NET_ENV: "1",
                    local_executor.LOCAL_LLM_ALLOWED_HOSTS_ENV: "api.openai.com,169.254.169.254",
                },
            )

    # C) 启动真实回环 OpenAI-compatible 服务，全链路走真实 Console POST /api/dispatch（零 mock worker）
    api_secret = "LOCAL-VLLM-SECRET-DO-NOT-LEAK-999"
    key_file = tmp_path / "local_llm.key"
    key_file.write_text(api_secret + "\n", encoding="utf-8")

    srv, base_v1, received = _start_mock_local_openai_server(api_secret)
    try:
        monkeypatch.setenv(local_executor.LOCAL_LLM_BASE_URL_ENV, base_v1)
        monkeypatch.setenv(local_executor.LOCAL_LLM_MODEL_ENV, "qwen2.5-coder-local")
        monkeypatch.setenv(local_executor.LOCAL_LLM_API_KEY_FILE_ENV, str(key_file))

        # 1) 只读探针可达且不泄露密钥
        probe = local_executor.probe_local_endpoint("worker:local-qwen-airgap")
        assert probe["reachable"] is True
        assert probe["models_count"] == 2
        assert probe["model_listed"] is True
        assert api_secret not in json.dumps(probe)

        # 2) 直接走真实 ConsoleApp._make_job_worker（不传 job_worker_factory！）
        eng_dir = _seed_active_eng(tmp_path, "eng-local-exec", data_level="L3")
        ws = eng_dir / "work_local"
        ws.mkdir(parents=True, exist_ok=True)
        lead = team_auth.create_operator(
            tmp_path, operator_id="lead-l", email="lead@v11.local", name="Lead", role="fde_lead",
        )
        app = console_server.ConsoleApp(
            data_dir=tmp_path,
            require_read_auth=True,
            workspace_fn=lambda _job: {"path": str(ws)},
        )
        httpd = console_server.make_server(app, host="127.0.0.1", port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            st, dispatched = _http_call(
                base,
                "POST",
                "/api/dispatch",
                headers={"X-Console-Token": lead["token"]},
                body={
                    "engagement_id": "eng-local-exec",
                    "fde_role": "builder",
                    "task_type": "code",
                    "prompt": "生成只读索引优化建议方案",
                },
            )
            assert st == 202
            job_id = dispatched["job_id"]
            assert dispatched["fde_dispatch"]["executor"] == "worker:local-qwen-airgap"

            # 等待后台线程完成本地推理
            deadline = time.monotonic() + 8.0
            final_job: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                st_j, j_res = _http_call(base, "GET", f"/api/jobs/{job_id}", headers={"X-Console-Token": lead["token"]})
                job_obj = j_res.get("job") if isinstance(j_res, dict) and "job" in j_res else j_res
                if st_j == 200 and isinstance(job_obj, dict) and job_obj.get("status") in ("ok", "failed", "timeout"):
                    final_job = job_obj
                    break
                time.sleep(0.1)

            assert final_job is not None and final_job["status"] == "ok", final_job
            assert len(received) == 1
            assert (ws / ".bandi" / "local-worker-output.md").is_file()
            out_text = (ws / ".bandi" / "local-worker-output.md").read_text(encoding="utf-8")
            assert "LOCAL_AIRGAP_OK::" in out_text
            assert api_secret not in out_text

            # 用确定性 EvalRun 核验该本地执行产物
            ev_run = eval_evidence.execute_eval_run(
                tmp_path,
                "eng-local-exec",
                run_id="run-local-e2e",
                suite_name="local-airgap-verify",
                workspace=ws,
                cases=[
                    {
                        "case_id": "c-local-out",
                        "assertions": [
                            {
                                "type": "file_contains",
                                "path": ".bandi/local-worker-output.md",
                                "contains": "LOCAL_AIRGAP_OK::",
                            }
                        ],
                    }
                ],
                ac_ids=["AC-1"],
                auto_record_evidence=True,
            )
            assert ev_run["eval_run"]["verdict"] == "PASS"
            assert ev_run["evidence"]["evidence_id"] == "ev-eval-run-local-e2e"
        finally:
            httpd.shutdown()
            httpd.server_close()
            if app.job_runner is not None and hasattr(app.job_runner, "stop"):
                app.job_runner.stop(timeout=3.0)
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------- 2. OIDC RS256 / JWKS + OpenSSL 交叉验真


def test_oidc_rs256_jwks_file_url_rotation_and_security_redteam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sso_oidc.clear_jwks_cache()
    n1, e1, d1, pem1 = _generate_rsa_keypair_via_openssl(2048)
    n2, e2, d2, pem2 = _generate_rsa_keypair_via_openssl(2048)
    jwk1 = sso_oidc.build_rsa_jwk(n1, e1, kid="key-2026-a")
    jwk2 = sso_oidc.build_rsa_jwk(n2, e2, kid="key-2026-b")

    jwks_file = tmp_path / "idp-jwks.json"
    jwks_file.write_text(json.dumps({"keys": [jwk1]}), encoding="utf-8")

    now = int(time.time())
    claims = {
        "sub": "alice-rs256",
        "email": "alice@corp.internal",
        "role": "fde_lead",
        "engagement_scopes": ["eng-rs-1"],
        "iss": "https://idp.corp.internal",
        "aud": "bandi-fde",
        "exp": now + 600,
    }

    # A) OpenSSL 真实 RS256 签名与纯标准库 mint_rs256_jwt 双重交叉验真
    tok_openssl = _openssl_rs256_sign_jwt(claims, pem1, kid="key-2026-a")
    tok_stdlib = sso_oidc.mint_rs256_jwt(claims, n=n1, d=d1, kid="key-2026-a")
    assert tok_openssl == tok_stdlib  # 确定性 PKCS#1 v1.5 字节完全一致！

    env_file = {
        sso_oidc.SSO_MODE_ENV: "oidc_rs256",
        sso_oidc.SSO_JWKS_FILE_ENV: str(jwks_file),
        sso_oidc.SSO_ISSUER_ENV: "https://idp.corp.internal",
        sso_oidc.SSO_AUDIENCE_ENV: "bandi-fde",
    }
    actor = sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {tok_openssl}"}, env=env_file, now_ts=now)
    assert actor is not None
    assert actor.operator_id == "sso:alice-rs256"
    assert actor.role == "fde_lead"
    assert actor.engagement_scopes == ("eng-rs-1",)

    # B) 红队攻击：alg=none / HS256 公钥算法混淆 / 篡改 payload / 弱 1024 位 RSA / 错误 iss/aud / 过期
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")
    none_tok = f"{b64(json.dumps({'alg': 'none', 'typ': 'JWT'}).encode())}.{b64(json.dumps(claims).encode())}.sig"
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {none_tok}"}, env=env_file, now_ts=now) is None

    # 试图拿公钥 JSON / n 当 HS256 对称密钥签伪造 token（经典算法混淆攻击）
    hs_confused = sso_oidc.mint_hs256_jwt(claims, secret=jwk1["n"][:64])
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {hs_confused}"}, env=env_file, now_ts=now) is None

    # 篡改载荷 1 字符
    hp, pp, sp = tok_openssl.split(".")
    tampered_claims = dict(claims, role="tenant_admin")
    tampered_tok = f"{hp}.{b64(json.dumps(tampered_claims, separators=(',', ':')).encode())}.{sp}"
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {tampered_tok}"}, env=env_file, now_ts=now) is None

    # 弱 1024 位 RSA 公钥必被 parse_rsa_jwks 拒绝
    n_weak, e_weak, _d_weak, _pem_weak = _generate_rsa_keypair_via_openssl(1024)
    weak_jwk = {"kty": "RSA", "kid": "weak", "n": sso_oidc._int_to_b64url(n_weak), "e": sso_oidc._int_to_b64url(e_weak)}
    assert sso_oidc.parse_rsa_jwks({"keys": [weak_jwk]}) == []

    # 非法 JWKS URL（非回环明文 http 或云元数据 IP）必拒
    assert sso_oidc.validate_jwks_url("http://idp.corp.internal/jwks.json") is None
    assert sso_oidc.validate_jwks_url("http://169.254.169.254/jwks.json") is None
    assert sso_oidc.validate_jwks_url("https://idp.corp.internal/.well-known/jwks.json") is not None

    # C) 受控回环 JWKS URL + kid 轮换自动刷新
    active_jwks = {"keys": [jwk1]}

    class _JwksHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def do_GET(self) -> None:
            raw = json.dumps(active_jwks).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    jwks_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _JwksHandler)
    threading.Thread(target=jwks_srv.serve_forever, daemon=True).start()
    jwks_url = f"http://127.0.0.1:{jwks_srv.server_address[1]}/jwks.json"
    try:
        env_url = {
            sso_oidc.SSO_MODE_ENV: "oidc_rs256",
            sso_oidc.SSO_JWKS_URL_ENV: jwks_url,
            sso_oidc.SSO_ISSUER_ENV: "https://idp.corp.internal",
            sso_oidc.SSO_AUDIENCE_ENV: "bandi-fde",
        }
        assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {tok_openssl}"}, env=env_url, now_ts=now) is not None

        # 密钥轮换到 key-2026-b（清空缓存模拟超冷却窗口后刷新）
        active_jwks["keys"] = [jwk2]
        sso_oidc.clear_jwks_cache()
        tok_k2 = _openssl_rs256_sign_jwt(claims, pem2, kid="key-2026-b")
        actor_k2 = sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {tok_k2}"}, env=env_url, now_ts=now)
        assert actor_k2 is not None and actor_k2.operator_id == "sso:alice-rs256"

        # 真实 HTTP Console 端到端 RS256 鉴权 + scope 隔离
        _seed_active_eng(tmp_path, "eng-rs-1", data_level="L2")
        _seed_active_eng(tmp_path, "eng-rs-2", data_level="L3")
        monkeypatch.setenv(sso_oidc.SSO_MODE_ENV, "oidc_rs256")
        monkeypatch.setenv(sso_oidc.SSO_JWKS_FILE_ENV, str(jwks_file))
        monkeypatch.setenv(sso_oidc.SSO_ISSUER_ENV, "https://idp.corp.internal")
        monkeypatch.setenv(sso_oidc.SSO_AUDIENCE_ENV, "bandi-fde")
        monkeypatch.setenv("BANDI_CONSOLE_TOKEN", "MASTER-TOK-FOR-RS256-TEST")

        app = console_server.ConsoleApp(data_dir=tmp_path, repo_root=REPO_ROOT, require_read_auth=True)
        httpd = console_server.make_server(app, host="127.0.0.1", port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            st_ok, pf = _http_call(base, "GET", "/api/fde/portfolio", headers={"Authorization": f"Bearer {tok_openssl}"})
            assert st_ok == 200 and pf["portfolio"]["total_engagements"] == 1
            assert pf["portfolio"]["engagements"][0]["engagement_id"] == "eng-rs-1"

            st_deny, _ = _http_call(base, "GET", "/api/fde/engagements/eng-rs-2", headers={"Authorization": f"Bearer {tok_openssl}"})
            assert st_deny == 403

            # 严格私有化预检认可 oidc_rs256 + 有效 JWKS 文件
            st_pre, pre_res = _http_call(
                base, "GET", "/api/fde/system/preflight?strict=1", headers={"Authorization": f"Bearer {tok_openssl}"},
            )
            assert st_pre == 200 and pre_res["preflight"]["ready"] is True
            sso_chk = {c["name"]: c for c in pre_res["preflight"]["checks"]}["sso_and_secrets"]
            assert sso_chk["status"] == "pass" and "oidc_rs256" in sso_chk["detail"]
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        jwks_srv.shutdown()
        jwks_srv.server_close()


# ---------------------------------------------------------------- 3. 启动期 Vault KV2 / File 密钥桥接


def test_startup_secret_bridge_vault_kv2_and_sso_secret_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for k in (
        "BANDI_CONSOLE_TOKEN",
        "BANDI_CONSOLE_TOKEN_FILE",
        "BANDI_CONSOLE_TOKEN_VAULT_PATH",
        "BANDI_SSO_MODE",
        "BANDI_SSO_HS256_SECRET",
        "BANDI_SSO_HS256_SECRET_FILE",
        "BANDI_SSO_PROXY_SECRET",
        "BANDI_SSO_PROXY_SECRET_FILE",
        "VAULT_ADDR",
        "VAULT_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)

    # A) Vault KV2 启动加载 Console 主令牌（绝不落盘 var/console/token）
    class _FakeResp(io.BytesIO):
        status = 200
        def __enter__(self) -> "_FakeResp":
            return self
        def __exit__(self, *_a: Any) -> None:
            return None

    def _vault_opener(req: Any, timeout: float = 5.0) -> _FakeResp:
        assert req.headers.get("X-vault-token") == "s.vault-root-test"
        return _FakeResp(json.dumps({"data": {"data": {"console_token": "VAULT-LOADED-TOKEN-XYZ"}}}).encode("utf-8"))

    src, tok = secret_provider.resolve_console_master_token(
        env={
            "BANDI_SECRET_PROVIDER": "vault_kv2",
            "VAULT_ADDR": "https://vault.internal:8200",
            "VAULT_TOKEN": "s.vault-root-test",
            "BANDI_CONSOLE_TOKEN_VAULT_PATH": "secret/data/bandi/console",
        },
        opener=_vault_opener,
    )
    assert src == "vault_kv2" and tok == "VAULT-LOADED-TOKEN-XYZ"

    # Vault 配置后但连接失败时，load_or_create_token 必须 fail-closed 抛错，绝不静默生成明文文件
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN_VAULT_PATH", "secret/data/bandi/console")
    monkeypatch.setenv("VAULT_ADDR", "http://127.0.0.1:1")
    monkeypatch.setenv("VAULT_TOKEN", "s.bad")
    tok_path = tmp_path / "console" / "token"
    with pytest.raises(secret_provider.SecretProviderError):
        console_auth.load_or_create_token(tok_path)
    assert not tok_path.exists()

    # B) SSO HS256 / Trusted Proxy 通过 *_FILE 挂卷加载密钥
    hs_file = tmp_path / "hs256.secret"
    hs_file.write_text("FILE-HS256-SECRET-32BYTES-LONG!!\n", encoding="utf-8")
    now = int(time.time())
    jwt_tok = sso_oidc.mint_hs256_jwt(
        {
            "sub": "bob-file",
            "email": "bob@corp.internal",
            "role": "fde",
            "iss": "https://idp.file",
            "aud": "bandi",
            "exp": now + 300,
        },
        secret="FILE-HS256-SECRET-32BYTES-LONG!!",
    )
    env_hs_file = {
        sso_oidc.SSO_MODE_ENV: "oidc_hs256",
        sso_oidc.SSO_HS256_SECRET_FILE_ENV: str(hs_file),
        sso_oidc.SSO_ISSUER_ENV: "https://idp.file",
        sso_oidc.SSO_AUDIENCE_ENV: "bandi",
    }
    assert sso_oidc.sso_status_summary(env=env_hs_file)["configured"] is True
    actor = sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {jwt_tok}"}, env=env_hs_file, now_ts=now)
    assert actor is not None and actor.email == "bob@corp.internal"


# ---------------------------------------------------------------- 4. HTTP / CLI / Preflight 全量对齐


def test_v11_http_cli_parity_eval_record_evidence_template_review_and_local_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    eng_dir = _seed_active_eng(tmp_path, "eng-v11-par", data_level="L2")
    ws = eng_dir / "assets"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "ok.txt").write_text("PASS_MARKER", encoding="utf-8")

    # 执行一次未自动登记证据的全通 EvalRun
    eval_evidence.execute_eval_run(
        tmp_path,
        "eng-v11-par",
        run_id="run-stand-1",
        suite_name="par-suite",
        workspace=ws,
        cases=[{"case_id": "c1", "assertions": [{"type": "file_contains", "path": "ok.txt", "contains": "PASS_MARKER"}]}],
        auto_record_evidence=False,
    )

    lead = team_auth.create_operator(
        tmp_path, operator_id="lead-p", email="lead@par.local", name="Lead", role="fde_lead",
    )
    scoped_other = team_auth.create_operator(
        tmp_path, operator_id="fde-o", email="other@par.local", name="Other", role="fde", engagement_scopes=["eng-other"],
    )

    srv, base_v1, _ = _start_mock_local_openai_server("")
    try:
        monkeypatch.setenv(local_executor.LOCAL_LLM_BASE_URL_ENV, base_v1)
        monkeypatch.setenv(local_executor.LOCAL_LLM_MODEL_ENV, "qwen2.5-coder-local")

        app = console_server.ConsoleApp(data_dir=tmp_path, repo_root=REPO_ROOT, require_read_auth=True)
        httpd = console_server.make_server(app, host="127.0.0.1", port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            # 1) 越界操作员补登证据 → 403
            st_d, _ = _http_call(
                base,
                "POST",
                "/api/fde/engagements/eng-v11-par/eval-runs/run-stand-1/record-evidence",
                headers={"X-Console-Token": scoped_other["token"]},
                body={"ac_ids": ["AC-1"]},
            )
            assert st_d == 403

            # 2) 授权操作员补登证据 → 201
            st_ok, ev_res = _http_call(
                base,
                "POST",
                "/api/fde/engagements/eng-v11-par/eval-runs/run-stand-1/record-evidence",
                headers={"X-Console-Token": lead["token"]},
                body={"ac_ids": ["AC-1"]},
            )
            assert st_ok == 201 and ev_res["evidence"]["evidence_id"] == "ev-eval-run-stand-1"

            # 3) HTTP preflight?probe_local=1 包含 local_llm_runtime=pass
            st_pre, pre_res = _http_call(
                base,
                "GET",
                "/api/fde/system/preflight?probe_local=1",
                headers={"X-Console-Token": lead["token"]},
            )
            assert st_pre == 200
            llm_chk = {c["name"]: c for c in pre_res["preflight"]["checks"]}["local_llm_runtime"]
            assert llm_chk["status"] == "pass"
        finally:
            httpd.shutdown()
            httpd.server_close()

        # 4) CLI: local-probe、preflight --probe-local-llm、eval-record-evidence、template-review + template-promote --require-verified-review
        capsys.readouterr()
        assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "local-probe"]) == 0
        assert json.loads(capsys.readouterr().out)["local_probe"]["reachable"] is True

        assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "preflight", "--probe-local-llm"]) == 0
        pre_cli = json.loads(capsys.readouterr().out)["preflight"]
        assert {c["name"]: c for c in pre_cli["checks"]}["local_llm_runtime"]["status"] == "pass"

        # 另跑一次 EvalRun 通过 CLI 补登证据
        eval_evidence.execute_eval_run(
            tmp_path,
            "eng-v11-par",
            run_id="run-cli-2",
            suite_name="par-suite",
            workspace=ws,
            cases=[{"case_id": "c1", "assertions": [{"type": "file_contains", "path": "ok.txt", "contains": "PASS_MARKER"}]}],
            auto_record_evidence=False,
        )
        assert fde_cli.main([
            "--data-dir", str(tmp_path), "--json", "eval-record-evidence", "eng-v11-par", "run-cli-2", "--ac", "AC-1",
        ]) == 0
        assert json.loads(capsys.readouterr().out)["evidence"]["evidence_id"] == "ev-eval-run-cli-2"

        # CLI 两阶段模板复核 + 严格升格
        template_extract.extract_and_save_pattern_template(
            tmp_path,
            "eng-v11-par",
            template_id="cli-v11-tpl",
            name="v1.1 模板",
            owner="fde-core",
            version="0.1.0",
            verified_by="lead@par.local",
        )
        assert fde_cli.main([
            "--data-dir", str(tmp_path), "--json", "template-reuse", "cli-v11-tpl",
            "--base-version", "0.1.0", "--new-version", "0.2.0",
            "--engagement", "eng-v11-par", "--customer-ref", "cust-par-01",
            "--evidence-ref", "ev:par-1", "--verified-by", "fde@par.local",
        ]) == 0
        capsys.readouterr()
        assert fde_cli.main([
            "--data-dir", str(tmp_path), "--json", "template-feedback", "cli-v11-tpl",
            "--base-version", "0.2.0", "--new-version", "0.3.0", "--knowledge", "kb:par-1",
        ]) == 0
        capsys.readouterr()

        # 未签认复核时 --require-verified-review 必返回退出码 2
        assert fde_cli.main([
            "--data-dir", str(tmp_path), "--json", "template-promote", "cli-v11-tpl",
            "--base-version", "0.3.0", "--new-version", "0.4.0",
            "--to", "accelerator", "--actor", "lead@par.local", "--reviewed-by", "rev@par.local",
            "--require-verified-review",
        ]) == 2
        capsys.readouterr()

        # 先执行 template-review 再严格升格 → 退出码 0 且 verified_two_party
        assert fde_cli.main([
            "--data-dir", str(tmp_path), "--json", "template-review", "cli-v11-tpl",
            "--base-version", "0.3.0", "--to", "accelerator", "--reviewer", "rev@par.local", "--note", "通过",
        ]) == 0
        capsys.readouterr()
        assert fde_cli.main([
            "--data-dir", str(tmp_path), "--json", "template-promote", "cli-v11-tpl",
            "--base-version", "0.3.0", "--new-version", "0.4.0",
            "--to", "accelerator", "--actor", "lead@par.local", "--reviewed-by", "rev@par.local",
            "--require-verified-review",
        ]) == 0
        promo_out = json.loads(capsys.readouterr().out)
        assert promo_out["template"]["promotion_record"]["review_attestation_mode"] == "verified_two_party"
    finally:
        srv.shutdown()
        srv.server_close()
