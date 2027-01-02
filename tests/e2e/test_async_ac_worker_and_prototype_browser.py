"""Phase 3 真机无头 Chrome Node CDP E2E（独立 v2/fde/http_app.py 运行时）。

验证：
1. L3 项目「02 资料与需求」离线安全原型试看（`<iframe srcDoc sandbox="allow-scripts">`，严禁 `allow-same-origin`，
   强注入 CSP）、快速试用反馈一键沉淀为 `confirmed_records`、含外链恶意原型被后端 fail-closed 拦截；
2. L3 项目「03 AI 工位与证据」异步投递 AI 员工作业、Alma 折叠 Transcript 有序事件流、跨家族只读 AI 实审摘要与双四眼徽章；
3. 同机实测 L3 越界 `external_cli_receipt` 返回 `403 data_level_blocked`，L1 放行 `202` 并跑通闭环；
4. 零 JS 异常、零 Console Error、零非回环外部网络请求。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import context_ledger, http_app, store, writer  # noqa: E402

FDE_DIR = REPO_ROOT / "fde-ui"
CDP_SCRIPT = REPO_ROOT / "scripts" / "async_worker_prototype_e2e.mjs"


def _find_browser() -> str:
    candidates: list[str | None] = [
        os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("chrome"),
        shutil.which("msedge"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    return ""


def _http_post(url: str, token: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Console-Token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8", errors="replace"))


@contextlib.contextmanager
def _running_server(data_dir: Path):
    app = http_app.FdeApp(data_dir=data_dir, token_path=data_dir / "console" / "token", require_read_auth=True)
    token = app.get_token()
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", token
    finally:
        srv.shutdown_gracefully(timeout_s=2.0)
        srv.server_close()
        thread.join(timeout=5)


def test_async_ac_worker_and_prototype_sandbox_browser_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    node = shutil.which("node")
    if not node:
        pytest.skip("本机未找到 node")
    chrome = _find_browser()
    if not chrome:
        pytest.skip("本机未找到 Chrome/Edge")
    assert (FDE_DIR / "dist" / "index.html").is_file(), "请先构建 fde-ui/dist"
    assert CDP_SCRIPT.is_file(), f"缺少 E2E 脚本：{CDP_SCRIPT}"

    # v4.5.1：起一个纯回环本地桩 LLM 端点，真实驱动跨家族只读盲审（cross_family_llm_blind），杜绝零模型假绿
    class _StubLocalLlmHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length") or "0")
            if n > 0:
                self.rfile.read(n)
            body = json.dumps(
                {
                    "model": "deepseek-r1-local",
                    "choices": [{"message": {"content": "跨家族只读盲审意见：产物哈希与只读约束核验通过。"}}],
                    "usage": {"total_tokens": 64},
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:  # noqa: A003
            return

    llm_srv = HTTPServer(("127.0.0.1", 0), _StubLocalLlmHandler)
    llm_port = llm_srv.server_address[1]
    llm_thread = threading.Thread(target=llm_srv.serve_forever, daemon=True)
    llm_thread.start()
    monkeypatch.setenv("BANDI_LOCAL_LLM_BASE_URL", f"http://127.0.0.1:{llm_port}/v1")
    monkeypatch.setenv("BANDI_LOCAL_LLM_MODEL", "deepseek-r1-local")
    try:
        _run_async_ac_worker_e2e_body(tmp_path, node, chrome)
    finally:
        llm_srv.shutdown()
        llm_srv.server_close()
        llm_thread.join(timeout=5)


def _run_async_ac_worker_e2e_body(tmp_path: Path, node: str, chrome: str) -> None:

    # 种 L3 + L1 两个已激活且锁定 ARD 的项目
    for eid, level in (("e-p3-l3", "L3"), ("e-p3-l1", "L1")):
        writer.create_engagement(
            tmp_path,
            tenant_id="default",
            engagement_id=eid,
            customer="星云智控",
            title=f"{level} 异步工位与原型试点",
            data_level=level,
        )
        writer.activate_engagement(
            tmp_path,
            eid,
            nda_ref="NDA-P3",
            sow_ref="SOW-P3",
            client_dri="dri@nebula.example",
            compliance_path="私有化隔离",
            actor="lead@corp.com",
        )
        writer.create_ard(
            tmp_path,
            eid,
            problem="验证异步 AI 工位与离线原型试看闭环",
            scope="只读核查与原型反馈",
            non_goals=["不写生产库"],
            acceptance=[
                {"ac_id": "AC-1", "statement": "离线只读核查通过并经跨家族 AI 实审", "verification": "事件账与哈希校验", "owner": "fde"},
            ],
        )
        writer.lock_ard(tmp_path, eid, version=1)

    eng_dir = store.engagement_dir(tmp_path, "e-p3-l3")
    proto_dir = eng_dir / "prototypes"
    proto_dir.mkdir(parents=True, exist_ok=True)
    clean_html = "<!doctype html><html><head><title>审批原型</title></head><body><h1>风控审批原型</h1><p>离线交互示例</p></body></html>"
    (proto_dir / "demo.html").write_text(clean_html, encoding="utf-8")
    (proto_dir / "evil.html").write_text(
        '<!doctype html><html><body><script src="https://evil.example/leak.js"></script></body></html>',
        encoding="utf-8",
    )

    clean_pid = context_ledger.add_prototype(
        tmp_path,
        "e-p3-l3",
        title="风控审批原型",
        artifact_ref="prototypes/demo.html",
        artifact_sha256=hashlib.sha256(clean_html.encode("utf-8")).hexdigest(),
        actor="lead@corp.com",
    )["prototype"]["prototype_id"]
    evil_pid = context_ledger.add_prototype(
        tmp_path,
        "e-p3-l3",
        title="含外链危险原型",
        artifact_ref="prototypes/evil.html",
        actor="lead@corp.com",
    )["prototype"]["prototype_id"]

    with _running_server(tmp_path) as (base_url, console_token):
        # 1) 真机无头 Chrome 跑通 L3 原型强沙箱 + 快速反馈 + 恶意原型拦截 + 异步 Transcript + 跨家族实审
        payload = json.dumps(
            {
                "base_url": base_url,
                "console_token": console_token,
                "engagement_id": "e-p3-l3",
                "clean_proto_id": clean_pid,
                "evil_proto_id": evil_pid,
            }
        )
        env = dict(os.environ)
        env["CHROME_PATH"] = chrome
        proc = subprocess.run(
            [node, str(CDP_SCRIPT)],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=90,
        )
        if proc.returncode != 0:
            out_safe = (proc.stdout + "\n" + proc.stderr).replace(console_token, "[redacted]")
            pytest.fail(f"Phase 3 CDP E2E 失败（exit={proc.returncode}）：\n{out_safe[-2000:]}", pytrace=False)

        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        report = json.loads(lines[-1])
        assert report["ok"] is True, report
        assert report["iframe_audit"]["sandbox"] == "allow-scripts"
        assert report["iframe_audit"]["hasAllowSameOrigin"] is False
        assert report["iframe_audit"]["hasCsp"] is True
        assert report["iframe_audit"]["hasTitle"] is True
        assert report["evil_blocked"] is True
        assert report["worker_audit"]["transcriptCount"] >= 4
        assert report["worker_audit"]["hasAiLine"] is True
        assert report["worker_audit"]["hasAiBox"] is True
        assert report["worker_audit"]["hasAiCrossFamilyBadge"] is True
        # Claude #6 回归守卫：仅 AI 实审尚未人类签认时，绝不可冒显示「人类四眼签认」徽章
        assert report["worker_audit"]["hasHumanFourEyesBadge"] is False

        # 核验快速反馈已真实写入 context-ledger confirmed_records
        ledger = context_ledger.summarize_context_ledger(tmp_path, "e-p3-l3")
        assert ledger["confirmed_records_count"] >= 1
        assert any("风控双签" in str(c.get("decision") or "") for c in ledger["confirmed_records"])

        # 2) 同机实测 L3 外部回执被 403 data_level_blocked 拒单，L1 放行 202
        ext_body = {
            "ac_id": "AC-1",
            "mode": "external_cli_receipt",
            "external_receipt": {
                "summary": "L1 跨家族外部核查通过",
                "artifact_ref": "reports/l1-ac1.md",
                "artifact_sha256": "c" * 64,
                "facts_cited": ["L1 合成基准实测通过"],
            },
        }
        st_l3, d_l3 = _http_post(f"{base_url}/api/fde/engagements/e-p3-l3/ac-runs/jobs", console_token, ext_body)
        assert st_l3 == 403 and d_l3["error"]["code"] == "data_level_blocked"
        st_l1, d_l1 = _http_post(f"{base_url}/api/fde/engagements/e-p3-l1/ac-runs/jobs", console_token, ext_body)
        assert st_l1 == 202 and d_l1["run_id"]
