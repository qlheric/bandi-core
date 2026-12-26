"""v2.3 Phase 1 & Phase 3 单测：本地模型 reasoning 剥离/参数透传、AC 复核步数预算与 Portal 只读脱敏治理证明。"""

from __future__ import annotations

import hashlib
import http.client
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from v2.console import server as console
from v2.fde import (
    ac_worker,
    external_receipts,
    local_executor,
    plugin_mount,
    vendor_governance,
    writer as fde_writer,
)
from v2.portal import auth as portal_auth
from v2.portal import snapshots as portal_snapshots
from v2.portal import store as portal_store


class _FakeHttpResp:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._data if n < 0 else self._data[:n]

    def __enter__(self) -> "_FakeHttpResp":
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False


def test_strip_reasoning_blocks_and_reasoning_effort_payload(tmp_path: Path) -> None:
    cleaned, stripped = local_executor.strip_reasoning_blocks(
        "<think>先在内部草稿里分析一下 A 和 B</think>\n最终结论：通过校验。"
    )
    assert stripped is True
    assert cleaned == "最终结论：通过校验。"

    unclosed, stripped_unclosed = local_executor.strip_reasoning_blocks(
        "前置正文结论。\n<think>截断的内部思考"
    )
    assert stripped_unclosed is True
    assert unclosed == "前置正文结论。"

    plain, stripped_plain = local_executor.strip_reasoning_blocks("纯结论文本")
    assert stripped_plain is False
    assert plain == "纯结论文本"

    captured_bodies: list[dict[str, Any]] = []

    def fake_opener(req: Any, timeout: float = 0.0) -> _FakeHttpResp:
        body = json.loads(req.data.decode("utf-8"))
        captured_bodies.append(body)
        return _FakeHttpResp(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "<think>隐藏推理</think>本地审核结论：未发现越权。",
                        }
                    }
                ]
            }
        )

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "readme.md").write_text("# demo\n", encoding="utf-8")
    res = local_executor.run_local_readonly_tool_loop(
        "检查工作区",
        workspace=ws,
        executor_or_profile="local-deepseek",
        env={
            "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1",
            "BANDI_LOCAL_LLM_MODEL": "qwen3:8b",
            "BANDI_LOCAL_LLM_REASONING_EFFORT": "none",
        },
        opener=fake_opener,
    )
    assert res["success"] is True
    assert res["reasoning_stripped"] is True
    assert res["text"] == "本地审核结论：未发现越权。"
    assert captured_bodies[0].get("reasoning_effort") == "none"


def test_ac_ai_review_multi_step_local_model_succeeds_within_4_steps(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-v23",
        engagement_id="eng-v23-steps",
        customer="ACME-SYNTH",
        title="v2.3 多步本地复核测试",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        data_dir,
        "eng-v23-steps",
        nda_ref="NDA-23",
        sow_ref="SOW-23",
        client_dri="dri@synth.example",
        compliance_path="本地隔离",
    )
    fde_writer.create_ard(
        data_dir,
        "eng-v23-steps",
        problem="验证本地模型 3 步工具链不误报超步",
        scope="ac-ai-review 本地工具调用循环",
        non_goals=["不出网"],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "本地模型可先读文件再给结论",
                "verification": "pytest",
                "owner": "fde",
            }
        ],
    )
    fde_writer.lock_ard(data_dir, "eng-v23-steps", 1)

    exec_res = ac_worker.dispatch_ac_run(
        data_dir,
        "eng-v23-steps",
        ac_id="AC-1",
        mode="deterministic_workspace_check",
        actor="builder@synth.example",
    )
    run_id = exec_res["ac_run"]["run_id"]

    calls = {"n": 0}

    def three_step_opener(req: Any, timeout: float = 0.0) -> _FakeHttpResp:
        calls["n"] += 1
        if calls["n"] == 1:
            return _FakeHttpResp(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc-1",
                                        "type": "function",
                                        "function": {"name": "list_files", "arguments": '{"path": "."}'},
                                    }
                                ],
                            }
                        }
                    ]
                }
            )
        if calls["n"] == 2:
            return _FakeHttpResp(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc-2",
                                        "type": "function",
                                        "function": {
                                            "name": "search_text",
                                            "arguments": '{"query": "AC-1"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            )
        return _FakeHttpResp(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "<think>完成两次只读核查</think>复核结论：产物完整且符合约束。",
                        }
                    }
                ]
            }
        )

    rev = ac_worker.run_cross_family_ai_review(
        data_dir,
        "eng-v23-steps",
        run_id,
        actor="reviewer@synth.example",
        require_llm=True,
        env={
            "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1",
            "BANDI_LOCAL_LLM_MODEL": "qwen3:8b",
            "BANDI_LOCAL_LLM_REASONING_EFFORT": "none",
        },
        opener=three_step_opener,
    )
    assert calls["n"] == 3
    assert rev["ai_review"]["verifier_mode"] == "local_model_readonly"
    assert "<think>" not in rev["review_artifact_markdown"]
    assert "产物完整且符合约束" in rev["review_artifact_markdown"]


def _seed_portal_attestation_data(data_dir: Path, eid: str) -> str:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-portal",
        engagement_id=eid,
        customer="SYNTH-PHARMA",
        title="医药合规试点",
        data_level="L3",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-P",
        sow_ref="SOW-P",
        client_dri="client@synth.example",
        compliance_path="GxP ALCOA+",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="验证客户门户治理证明隔离边界",
        scope="Portal 只读脱敏证明接口",
        non_goals=["不泄内部 Rubric 正文与供应商清单"],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "客户可见合规证明且不泄内部敏感域",
                "verification": "HTTP API 测试",
                "owner": "qa",
            }
        ],
    )
    fde_writer.lock_ard(data_dir, eid, 1)
    vendor_governance.save_operating_profile(
        data_dir,
        eid,
        operating_mode="hybrid",
        compliance_profile="alcoa_plus",
        vendor_gate_required=True,
        actor="fde@synth.example",
    )
    pub_sha = portal_snapshots.publish_release(data_dir, eid, published_by="fde@synth.example").sha256

    # 挂载一个带“内部机密 Rubric 正文”的受信任能力包，验证正文绝不泄露到 Portal
    content_sha = hashlib.sha256(b"vert.pharma-gxp@0.1.0:portal-test").hexdigest()
    pkg_sha = hashlib.sha256(b"vert.pharma-gxp@0.1.0:portal-pkg").hexdigest()
    fix_sha = hashlib.sha256(b"nc-portal-fixture").hexdigest()
    plugin_spec = {
        "plugin_id": "vert.pharma-gxp",
        "version": "0.1.0",
        "plugin_kind": "vertical",
        "content_sha256": content_sha,
        "package_sha256": pkg_sha,
        "allowed_data_levels": ["L1", "L2", "L3"],
        "requires_local_only": True,
        "allowed_local_tools": ["list_files", "read_file", "search_text"],
        "declared_tools": [{"tool_id": "sop-version-quarantine", "tool_version": "0.1.0", "readonly": True}],
        "negative_controls": [
            {"control_id": "nc-obsolete", "fixture_sha256": fix_sha, "expected_failure_code": "OBSOLETE_SOP"}
        ],
        "forbidden_actions": ["adopt_obsolete_sop"],
        "redlines": [{"code": "RL_OBSOLETE_SOP", "severity": "critical", "summary": "禁用作废 SOP"}],
        "rubrics": [
            {
                "rubric_id": "secret-internal-rubric",
                "title": "内部医药复核清单",
                "status": "verified",
                "target_roles": ["independent_reviewer"],
                "body": "INTERNAL_RUBRIC_SECRET_SHOULD_NEVER_APPEAR_IN_PORTAL",
            }
        ],
    }
    plugin_mount.register_trusted_plugin(
        data_dir, plugin_spec, actor="fde-a@synth.example", reviewed_by="qa-b@synth.example"
    )
    plugin_mount.mount_plugins(
        data_dir,
        eid,
        {"schema_version": "1.0", "plugins": [plugin_spec]},
        actor="fde-a@synth.example",
    )

    # 导入一份标准 tool_receipt/1.0 回执（验证脱敏聚合计数正确且不泄露内部字段）
    cmd_spec = {"tool_id": "sop-version-quarantine", "action": "quarantine", "args_redacted": ["--readonly"]}
    _, cmd_digest = external_receipts.compute_tool_command_digest(cmd_spec)
    tool_receipt = {
        "schema_version": "tool_receipt/1.0",
        "tool_id": "sop-version-quarantine",
        "tool_version": "0.1.0",
        "plugin_id": "vert.pharma-gxp",
        "plugin_version": "0.1.0",
        "plugin_content_sha256": content_sha,
        "command_spec": cmd_spec,
        "command_digest": cmd_digest,
        "input_sha256": hashlib.sha256(b"input-a").hexdigest(),
        "artifact_sha256": hashlib.sha256(b"output-a").hexdigest(),
        "verdict": "PASS",
        "pii_scrubbed": True,
        "negative_control": {
            "control_id": "nc-obsolete",
            "fixture_sha256": fix_sha,
            "expected_failure_code": "OBSOLETE_SOP",
            "observed_failure_code": "OBSOLETE_SOP",
            "passed": True,
        },
        "redline_violations": [],
        "metrics": {"active_docs": 12, "quarantined_obsolete": 3},
        "l3_acceptance": False,
        "dba_reviewed": False,
    }
    external_receipts.import_tool_run_receipt(
        data_dir,
        eid,
        json.dumps(tool_receipt, ensure_ascii=False).encode("utf-8"),
        imported_by="fde-a@synth.example",
        producer="tool-forge",
    )
    return pub_sha


def _http_call(host: str, port: int, method: str, path: str, body: Any = None, *, cookie: str = "") -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(host, port, timeout=10)
    hdrs: dict[str, str] = {}
    raw = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if cookie:
        hdrs["Cookie"] = cookie
    try:
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


def test_portal_attestation_isolation_auth_and_snapshot_stability(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    data_dir.mkdir()
    pub_sha_before = _seed_portal_attestation_data(data_dir, "e-att-1")
    _seed_portal_attestation_data(data_dir, "e-att-2")

    app = console.ConsoleApp(
        client=object(),
        chain_log=tmp_path / "no-chain.jsonl",
        repo_root=tmp_path,
        data_dir=data_dir,
        token_path=tmp_path / "console" / "token",
        job_runner=object(),
    )
    httpd = console.make_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[0], httpd.server_address[1]
    try:
        # 1) 未登录 → 401
        st, payload = _http_call(host, port, "GET", "/api/portal/attestation")
        assert st == 401
        assert payload["error"]["code"] == "unauthenticated"

        # 2) 写操作 → 405
        st, payload = _http_call(host, port, "POST", "/api/portal/attestation", body={})
        assert st == 405
        assert payload["error"]["code"] == "method_not_allowed"

        # 3) 兑换 e-att-1 邀请并建立会话
        issued = portal_auth.issue_invite(
            data_dir,
            engagement_id="e-att-1",
            email="qa@client.example",
            name="Client QA",
            role="client_reviewer",
            created_by="fde@synth.example",
        )
        conn = http.client.HTTPConnection(host, port, timeout=10)
        conn.request(
            "POST",
            "/api/portal/auth/redeem",
            body=json.dumps({"token": issued.token}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        r = conn.getresponse()
        r.read()
        cookies = [v.split(";", 1)[0] for k, v in r.getheaders() if k.lower() == "set-cookie"]
        conn.close()
        cookie_hdr = "; ".join(cookies)

        # 4) 跨项目访问 → 403
        st, payload = _http_call(
            host, port, "GET", "/api/portal/attestation?engagement_id=e-att-2", cookie=cookie_hdr
        )
        assert st == 403
        assert payload["error"]["code"] == "engagement_forbidden"

        # 5) 正常获取 e-att-1 脱敏证明，并校验零敏感泄露
        st, att = _http_call(host, port, "GET", "/api/portal/attestation", cookie=cookie_hdr)
        assert st == 200
        assert att["engagement_id"] == "e-att-1"
        assert att["compliance_profile"] == "alcoa_plus"
        assert att["plugin_mount"]["status"] == "active"
        assert att["plugin_mount"]["requires_local_only"] is True
        assert att["plugin_mount"]["rubrics_count"] == 1
        assert att["plugin_mount"]["plugins"][0]["plugin_id"] == "vert.pharma-gxp"
        assert att["receipts_attestation"]["tool_run_count"] == 1
        assert att["receipts_attestation"]["verified_tool_run_count"] == 1
        assert att["receipts_attestation"]["l3_acceptance"] is False
        assert att["receipts_attestation"]["dba_reviewed"] is False

        dumped = json.dumps(att, ensure_ascii=False)
        assert "INTERNAL_RUBRIC_SECRET_SHOULD_NEVER_APPEAR_IN_PORTAL" not in dumped
        assert "fde-a@synth.example" not in dumped
        assert "vendor_governance" not in dumped
        assert "trusted_benchmarks" not in dumped
        assert "task_catalog" not in dumped

        # 6) 原 /api/portal/engagement 审批快照 SHA 100% 保持不变（零漂移）
        st, eng_view = _http_call(host, port, "GET", "/api/portal/engagement", cookie=cookie_hdr)
        assert st == 200
        assert eng_view["snapshot_sha256"] == pub_sha_before
        assert "plugin_mount" not in eng_view

        # 7) 篡改插件挂载快照后，attestation 必须 fail-closed 返回 status="corrupt"
        ptr_file = plugin_mount.active_mount_path(data_dir, "e-att-1")
        ptr_file.write_text("{corrupt-json", encoding="utf-8")
        st, att_corrupt = _http_call(host, port, "GET", "/api/portal/attestation", cookie=cookie_hdr)
        assert st == 200
        assert att_corrupt["plugin_mount"]["status"] == "corrupt"
        assert att_corrupt["plugin_mount"]["requires_local_only"] is True
        assert "error" not in att_corrupt["plugin_mount"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
