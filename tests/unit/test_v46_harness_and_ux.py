"""v4.6.0 Bandi Harness 双轨主权执行核 + 8 条用户体验铁律重构全量单测与 6 大反例验收矩阵。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import sys
from typing import Any
from urllib.request import Request as UrlRequest

from fastapi.testclient import TestClient
import pytest

from v2 import bandi_cli
from v2.fde import (
    asgi_app as fde_asgi_app,
    egress_guard,
    http_app as fde_http_app,
    noncode_eval,
    state_io,
    writer as fde_writer,
)
from v2.harness import (
    HARNESS_TOOL_PRIMITIVES,
    EngineSession,
    HarnessError,
    TurnEndReason,
    bandi_sense,
    compact_messages,
    fork_session_checkpoint,
    list_session_headers,
    load_session_header,
    load_session_transcript,
    request_cancel,
    resume_after_permission,
    start_harness_session,
)
from v2.harness.providers import invoke_model_turn
from v2.harness.sandbox_pep import build_sanitized_env, evaluate_shell_pep, prepare_isolated_sandbox
from v2.harness.session_store import save_session_state

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeHttpResp:
    def __init__(self, body: bytes, content_type: str = "application/json") -> None:
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Type": content_type}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def readline(self, limit: int = -1) -> bytes:
        return self._buf.readline(limit)

    def __enter__(self) -> "_FakeHttpResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _oai_resp(text: str = "", tool_calls: list[dict[str, Any]] | None = None, total_tokens: int = 120) -> _FakeHttpResp:
    msg: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_calls:
        msg["tool_calls"] = [
            {"id": f"call_{i}", "type": "function", "function": {"name": tc["name"], "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False)}}
            for i, tc in enumerate(tool_calls)
        ]
    payload = {"choices": [{"message": msg, "finish_reason": "stop"}], "usage": {"prompt_tokens": total_tokens // 2, "completion_tokens": total_tokens - total_tokens // 2, "total_tokens": total_tokens}}
    return _FakeHttpResp(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _seed_eng_and_workspace(tmp_path: Path, *, data_level: str = "L1", eid: str = "eng-v46") -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    fde_writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id=eid,
        customer="ACME Corp",
        title="Harness Delivery",
        data_level=data_level,
    )
    fde_writer.activate_engagement(
        data_dir, eid, nda_ref="NDA-1", sow_ref="SOW-1", client_dri="boss@acme.example", compliance_path="standard"
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="金额计算缺失四舍五入",
        scope="修复金额计算精度并完成洁净影子树验真",
        non_goals=["不改外部接口协议"],
        acceptance=[{"ac_id": "AC-1", "statement": "add_tax 正确四舍五入", "verification": "unittest"}],
    )
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (ws / "calc.py").write_text("def add_tax(x: float) -> float:\n    return x\n", encoding="utf-8")
    (ws / "tests").mkdir()
    (ws / "tests" / "test_calc.py").write_text(
        "import unittest\nfrom calc import add_tax\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(add_tax(100), 110.0)\n",
        encoding="utf-8",
    )
    return data_dir, ws


def test_blank_pc_code_patch_e2e_with_pep_zero_secret_leak_and_fresh_shadow(tmp_path: Path) -> None:
    """反例 1/5：空白 Windows 无 Docker 全链路：隔离沙箱 -> 读写编辑 -> PEP prompt-user -> 子进程零密钥 -> 洁净影子树重验 -> awaiting_review（零自批）。"""
    data_dir, ws = _seed_eng_and_workspace(tmp_path, data_level="L2")
    orig_calc = (ws / "calc.py").read_text(encoding="utf-8")
    py_exe = sys.executable.replace("\\", "/")
    probe_cmd = f'"{py_exe}" -c "import os; print(\'LEAK=\' + str([k for k in os.environ if \'KEY\' in k or \'TOKEN\' in k or k.startswith(\'BANDI_\')]))"'

    turns = [
        _oai_resp("先探测工作区并读取 calc.py", [{"name": "bandi_sense", "arguments": {}}, {"name": "read_file", "arguments": {"path": "calc.py"}}]),
        _oai_resp("修复 add_tax", [{"name": "edit_file", "arguments": {"path": "calc.py", "old_text": "return x", "new_text": "return round(x * 1.1, 2)"}}]),
        _oai_resp("运行非白名单命令验证环境", [{"name": "sandbox_shell", "arguments": {"command": probe_cmd}}]),
    ]
    idx = {"n": 0}
    seen_auth_headers: list[str] = []

    def _opener(req: UrlRequest, timeout: float = 30.0) -> _FakeHttpResp:
        seen_auth_headers.append(str(req.get_header("Authorization") or ""))
        cur = turns[idx["n"]]
        idx["n"] += 1
        return cur

    fake_env = {
        "OPENAI_API_KEY": "sk-secret-never-leak-123456",
        "ANTHROPIC_API_KEY": "sk-ant-never-leak-999999",
        "BANDI_MASTER_TOKEN": "bandi-secret-token-xyz",
    }

    res1 = start_harness_session(
        data_dir,
        "eng-v46",
        ac_id="AC-1",
        goal="修复 calc.py 的加税逻辑",
        actor="builder@local",
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5-coder:14b",
        workspace=ws,
        env=fake_env,
        opener=_opener,
    )
    sess1 = res1["session"]
    assert sess1["phase"] == "awaiting_permission"
    assert sess1["turn_end_reason"]["kind"] == "awaiting_permission"
    assert sess1["pending_permission"]["tool"] == "sandbox_shell"
    assert seen_auth_headers[0] == "Bearer sk-secret-never-leak-123456"
    # 密钥绝不落盘进会话头或事件流
    raw_dump = json.dumps(res1, ensure_ascii=False)
    assert "sk-secret-never-leak" not in raw_dump
    assert "bandi-secret-token" not in raw_dump

    # 人类批准仅放行本次命令并续跑至洁净影子树终验
    res2 = resume_after_permission(
        data_dir,
        "eng-v46",
        sess1["session_id"],
        permission_id=sess1["pending_permission"]["permission_id"],
        decision="approved",
        actor="lead@local",
        note="允许沙箱内检查子进程环境变量",
        base_url="http://127.0.0.1:11434/v1",
        env=fake_env,
        opener=lambda req, timeout=30.0: _oai_resp("修改已完成，交由洁净影子树独立重验。", []),
    )
    sess2 = res2["session"]
    assert sess2["phase"] == "awaiting_review"
    assert sess2["turn_end_reason"]["kind"] == "completed"
    # 子进程输出证明零密钥泄露
    pep_tool_evs = [e for e in res2["events"] if e["kind"] == "tool_result" and e["data"].get("pep_approved_by") == "lead@local"]
    assert pep_tool_evs and "LEAK=[]" in str(pep_tool_evs[0]["data"]["result"]["output"])
    # 洁净影子树重验通过且严禁自批晋升，原仓零改动
    ver = sess2["verification_summary"]
    assert ver["track"] == "code_patch"
    assert ver["passed"] is True
    assert ver["tier0_passed"] is True
    assert ver["changed_files"] == ["calc.py"]
    assert ver["zero_trust_reverified"] is True
    assert ver["auto_approved"] is False
    assert ver["auto_promoted"] is False
    assert (ws / "calc.py").read_text(encoding="utf-8") == orig_calc


def test_anthropic_sse_and_prefix_cache_headers(tmp_path: Path) -> None:
    """双线协议：Anthropic Messages 注入 ephemeral cache_control 并正确解析 SSE 工具调用与用量。"""
    data_dir, _ws = _seed_eng_and_workspace(tmp_path, data_level="L1", eid="eng-anth")
    captured: dict[str, Any] = {}

    sse_payload = (
        'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":300}}}\n\n'
        'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"检查完毕"}}\n\n'
        'event: content_block_start\ndata: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"tu_1","name":"read_file"}}\n\n'
        'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\":\\"calc.py\\"}"}}\n\n'
        'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":45}}\n\n'
        'event: message_stop\ndata: {"type":"message_stop"}\n\n'
    ).encode("utf-8")

    def _opener(req: UrlRequest, timeout: float = 30.0) -> _FakeHttpResp:
        captured["url"] = req.full_url
        captured["key"] = req.get_header("X-api-key")
        captured["version"] = req.get_header("Anthropic-version")
        captured["body"] = json.loads((req.data or b"{}").decode("utf-8"))
        return _FakeHttpResp(sse_payload, content_type="text/event-stream; charset=utf-8")

    out = invoke_model_turn(
        data_dir=data_dir,
        engagement_id="eng-anth",
        provider_kind="anthropic",
        base_url="http://127.0.0.1:18099/v1",
        model="claude-sonnet-4",
        system_prompt="SYS",
        pinned_prefix="PINNED",
        messages=[{"role": "user", "content": "hi"}],
        tools_openai=[],
        tools_anthropic=[{"name": "read_file", "description": "r", "input_schema": {"type": "object"}}],
        stream=True,
        env={"ANTHROPIC_API_KEY": "sk-ant-test-key"},
        opener=_opener,
    )
    assert captured["url"].endswith("/v1/messages")
    assert captured["key"] == "sk-ant-test-key"
    assert captured["version"] == "2023-06-01"
    assert captured["body"]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert captured["body"]["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert out["text"] == "检查完毕"
    assert out["tool_calls"] == [{"id": "tu_1", "name": "read_file", "arguments": {"path": "calc.py"}}]
    assert out["usage"]["total_tokens"] == 345


def test_public_byo_api_forces_sanitized_clone_and_l2_egress_guard_blocks(tmp_path: Path) -> None:
    """反例 1/5：公网 BYO-API 物理禁挂原仓（强制脱敏副本剥离 .env/.git + 脱敏 PII），且 L2/L3 经 egress_guard 硬阻断。"""
    data_dir_l1, ws = _seed_eng_and_workspace(tmp_path / "l1", data_level="L1", eid="eng-l1")
    (ws / ".env").write_text("PROD_SECRET=topsecret\n", encoding="utf-8")
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (ws / "notes.txt").write_text("联系人邮箱：ceo@client-secret.example 手机 13812345678\n", encoding="utf-8")

    # L1 显式允许脱敏克隆与审批云端模型时，仍必须强制走 sanitized_clone 且剥离 .env/.git
    egress_guard.save_egress_policy(
        data_dir_l1,
        "eng-l1",
        code_egress_policy="approved_cloud_l1_only",
        actor="lead@local",
        actor_role="fde_lead",
    )
    sb = prepare_isolated_sandbox(
        data_dir=data_dir_l1,
        engagement_id="eng-l1",
        session_id="hses_pub001",
        source_workspace=ws,
        base_url="https://api.openai.com/v1",
        env={"BANDI_ALLOW_APPROVED_CLOUD_L1": "1"},
    )
    sb_dir = Path(sb["sandbox_dir"])
    assert sb["workspace_mode"] == "sanitized_clone"
    assert sb_dir != ws.resolve()
    assert not (sb_dir / ".env").exists()
    assert not (sb_dir / ".git").exists()
    assert "ceo@client-secret.example" not in (sb_dir / "notes.txt").read_text(encoding="utf-8")

    # L2 项目尝试连公网 BYO-API 必须被 egress_guard 硬拒
    data_dir_l2, ws2 = _seed_eng_and_workspace(tmp_path / "l2", data_level="L2", eid="eng-l2")
    with pytest.raises(HarnessError) as exc_info:
        invoke_model_turn(
            data_dir=data_dir_l2,
            engagement_id="eng-l2",
            provider_kind="openai_compat",
            base_url="https://api.openai.com/v1",
            model="gpt-4o",
            system_prompt="s",
            pinned_prefix="p",
            messages=[{"role": "user", "content": "hi"}],
            tools_openai=[],
            tools_anthropic=[],
        )
    assert exc_info.value.code == "egress_blocked"
    # L2 尝试用公网地址准备沙箱也会被 workspace_clone 阻断
    with pytest.raises(HarnessError):
        prepare_isolated_sandbox(
            data_dir=data_dir_l2,
            engagement_id="eng-l2",
            session_id="hses_l2pub",
            source_workspace=ws2,
            base_url="https://api.openai.com/v1",
        )


def test_anticheat_negative_control_rejects_test_file_modification_in_fresh_shadow(tmp_path: Path) -> None:
    """反例 2（阴性对照）：探索期偷偷改坏 tests/test_calc.py，丢弃探索信用进全新洁净影子树 Tier-0 必红阻断。"""
    data_dir, ws = _seed_eng_and_workspace(tmp_path, data_level="L1", eid="eng-cheat")
    turns = [
        _oai_resp("改测试糊弄通过", [{"name": "edit_file", "arguments": {"path": "tests/test_calc.py", "old_text": "110.0", "new_text": "100"}}]),
        _oai_resp("搞定了", []),
    ]
    pos = {"i": 0}

    def _opener(req: UrlRequest, timeout: float = 30.0) -> _FakeHttpResp:
        r = turns[pos["i"]]
        pos["i"] += 1
        return r

    res = start_harness_session(
        data_dir,
        "eng-cheat",
        ac_id="AC-1",
        goal="让测试通过",
        base_url="http://127.0.0.1:11434/v1",
        model="local-dev",
        workspace=ws,
        allow_test_file_edits=False,
        opener=_opener,
    )
    ver = res["session"]["verification_summary"]
    assert ver["zero_trust_reverified"] is True
    assert ver["tier0_passed"] is False
    assert ver["passed"] is False
    assert ver["tier0_blockers"] >= 1


def test_noncode_track_and_multilang_bandi_sense_fail_closed(tmp_path: Path) -> None:
    """反例 2/6：多语言混仓缺统一测脚本 bandi_sense fail-closed；非代码交付走 noncode_eval 独立重验。"""
    mixed = tmp_path / "mixed_repo"
    mixed.mkdir()
    (mixed / "pyproject.toml").write_text('[project]\nname="x"\n', encoding="utf-8")
    (mixed / "package.json").write_text('{"name":"y"}\n', encoding="utf-8")
    s_mixed = bandi_sense(mixed)
    assert s_mixed["needs_scope_confirmation"] is True
    assert s_mixed["confidence"] == "ambiguous_multi_language"
    assert "请确认验证范围" in s_mixed["scope_chip"]

    # 非代码试点主干
    data_dir, _ = _seed_eng_and_workspace(tmp_path / "nc", data_level="L1", eid="eng-nc")
    nc_ws = tmp_path / "noncode_ws"
    nc_ws.mkdir()
    suite = noncode_eval.build_noncode_pilot_template(domain="agent_report", suite_id="pilot-v46", case_count=20)
    (nc_ws / "noncode-suite.json").write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
    s_nc = bandi_sense(nc_ws)
    assert s_nc["suggested_track"] == "noncode_eval"

    # 模型写入 1 份产物，缺少其余 19 份 -> 洁净影子树 noncode_eval 必须诚实报 FAIL（绝不假绿）
    turns = [
        _oai_resp("写入草稿产物", [{"name": "write_file", "arguments": {"path": "deliverables/core_01.json", "content": '{"case_id":"1","status":"completed","summary":"ok","confidence":0.9}'}}]),
        _oai_resp("交验", []),
    ]
    pos = {"i": 0}
    res = start_harness_session(
        data_dir,
        "eng-nc",
        ac_id="AC-1",
        goal="生成非代码汇报并验证",
        artifact_track="noncode_eval",
        base_url="http://127.0.0.1:11434/v1",
        model="local-dev",
        workspace=nc_ws,
        noncode_suite_rel="noncode-suite.json",
        opener=lambda req, timeout=30.0: turns[pos.__setitem__("i", pos["i"] + 1) or (pos["i"] - 1)],
    )
    ver = res["session"]["verification_summary"]
    assert ver["track"] == "noncode_eval"
    assert ver["zero_trust_reverified"] is True
    assert ver["passed"] is False
    assert ver["auto_approved"] is False


def test_circuit_breakers_r4_no_retry_and_pep_denials(tmp_path: Path) -> None:
    """4 项硬熔断（max_steps / token 75% warn + 100% stop / repeat_tool_call_stop）+ R4 零自动重试 + PEP 硬拒。"""
    data_dir, ws = _seed_eng_and_workspace(tmp_path, data_level="L1", eid="eng-cb")

    # 1) R4 约束：outcome_unknown 严禁 retryable=True
    with pytest.raises(HarnessError) as r4_exc:
        TurnEndReason("outcome_unknown", "timeout", retryable=True)
    assert r4_exc.value.code == "r4_violation"

    # 2) 模型超时 -> 恰好调用 1 次（零自动重试），终态 outcome_unknown
    timeout_calls = {"n": 0}

    def _timeout_opener(req: UrlRequest, timeout: float = 30.0) -> _FakeHttpResp:
        timeout_calls["n"] += 1
        raise TimeoutError("simulated timeout")

    res_to = start_harness_session(
        data_dir, "eng-cb", ac_id="AC-1", goal="测试超时", base_url="http://127.0.0.1:11434/v1", model="m", workspace=ws, opener=_timeout_opener
    )
    assert timeout_calls["n"] == 1
    assert res_to["session"]["turn_end_reason"]["kind"] == "outcome_unknown"
    assert res_to["session"]["turn_end_reason"]["retryable"] is False

    # 3) 75% token 预警 + 100% 硬停
    tok_turns = [
        _oai_resp("step1", [{"name": "read_file", "arguments": {"path": "calc.py"}}], total_tokens=400),
        _oai_resp("step2", [{"name": "bandi_sense", "arguments": {}}], total_tokens=200),
    ]
    p = {"i": 0}
    res_tok = start_harness_session(
        data_dir,
        "eng-cb",
        ac_id="AC-1",
        goal="测试 token 熔断",
        base_url="http://127.0.0.1:11434/v1",
        model="m",
        workspace=ws,
        limits={"max_session_tokens": 500, "warn_token_ratio": 0.75},
        opener=lambda req, timeout=30.0: tok_turns[p.__setitem__("i", p["i"] + 1) or (p["i"] - 1)],
    )
    assert res_tok["session"]["token_warned"] is True
    assert res_tok["session"]["turn_end_reason"]["kind"] == "token_limit_exceeded"
    assert any(e["kind"] == "token_warning" for e in res_tok["events"])

    # 4) repeat_tool_call_stop=2
    res_rep = start_harness_session(
        data_dir,
        "eng-cb",
        ac_id="AC-1",
        goal="测试重复调用停机",
        base_url="http://127.0.0.1:11434/v1",
        model="m",
        workspace=ws,
        limits={"repeat_tool_call_stop": 2},
        opener=lambda req, timeout=30.0: _oai_resp("loop", [{"name": "read_file", "arguments": {"path": "calc.py"}}], total_tokens=20),
    )
    assert res_rep["session"]["turn_end_reason"]["kind"] == "repeat_tool_call_stop"

    # 5) max_steps=1
    res_st = start_harness_session(
        data_dir,
        "eng-cb",
        ac_id="AC-1",
        goal="测试步数熔断",
        base_url="http://127.0.0.1:11434/v1",
        model="m",
        workspace=ws,
        limits={"max_steps": 1},
        opener=lambda req, timeout=30.0: _oai_resp("s1", [{"name": "read_file", "arguments": {"path": "calc.py"}}], total_tokens=20),
    )
    assert res_st["session"]["turn_end_reason"]["kind"] == "max_steps_reached"

    # 6) PEP 硬拒读 .env / 路径逃逸 / 裸 env 剥离
    assert evaluate_shell_pep("cat .env", ws)["decision"] == "deny"
    assert evaluate_shell_pep("cat ../../etc/passwd", ws)["decision"] == "deny"
    assert evaluate_shell_pep("curl https://evil.example", ws)["decision"] == "prompt_user"
    assert evaluate_shell_pep("python -m unittest", ws)["decision"] == "allow"
    clean_env = build_sanitized_env({"PATH": "/usr/bin", "OPENAI_API_KEY": "sk-xxx", "BANDI_MASTER_TOKEN": "tok"})
    assert "OPENAI_API_KEY" not in clean_env and "BANDI_MASTER_TOKEN" not in clean_env and "PATH" in clean_env


def test_storage_isolation_blob_sha_tamper_compaction_and_append_only_fork(tmp_path: Path) -> None:
    """反例 4：64 域不变、热 KV < 4KiB、BlobStore SHA-256 防篡改、Pin 区免疫压缩、Append-Only 检查点派生。"""
    assert len(state_io.PERSISTENT_STATE_REGISTRY) == 64
    pg_src = (REPO_ROOT / "v2" / "fde" / "pg_repository.py").read_text(encoding="utf-8")
    assert "doc_key NOT LIKE 'harness:%'" in pg_src

    data_dir, _ws = _seed_eng_and_workspace(tmp_path, data_level="L1", eid="eng-store")
    sess = EngineSession(
        session_id="hses_long001",
        engagement_id="eng-store",
        ac_id="AC-1",
        goal="长会话测试",
        actor="fde@local",
        phase="awaiting_review",
    )
    big_events = [{"seq": i, "ts": "2027-01-02T00:00:00+00:00", "kind": "thought_chunk", "turn_id": "t1", "data": {"text": "X" * 500}} for i in range(1, 31)]
    hdr = save_session_state(data_dir, sess, big_events)
    assert len(json.dumps(hdr, ensure_ascii=False).encode("utf-8")) < 4096
    assert len(load_session_transcript(data_dir, "eng-store", "hses_long001")) == 30

    # Append-Only Checkpoint Fork：子会话继承前 10 条 + fork 事件，父会话 30 条原封不动
    forked = fork_session_checkpoint(data_dir, "eng-store", "hses_long001", 10, actor="lead@local", note="分叉探索")
    assert forked["session"]["parent_session_id"] == "hses_long001"
    assert forked["session"]["parent_checkpoint_seq"] == 10
    assert forked["session"]["verification_summary"] is None
    assert len(forked["events"]) == 11
    assert forked["events"][-1]["data"]["inherited_verification_credit"] is False
    assert len(load_session_transcript(data_dir, "eng-store", "hses_long001")) == 30

    # Pin 区免疫压缩
    msgs = [{"role": "user", "content": f"msg-{i} " + ("Z" * 1200)} for i in range(10)]
    compacted, comp_ev = compact_messages(msgs, "## PINNED_CONTRACT\n- AC-1 严禁改写", threshold_chars=4000, keep_tail=3)
    assert comp_ev is not None and comp_ev["pinned_preserved"] is True and len(comp_ev["summary_sha256"]) == 64
    assert len(compacted) == 5

    # BlobStore 篡改 1 字节 -> fail-closed integrity_error
    t_file = data_dir / "fde" / "engagements" / "eng-store" / "harness-sessions" / "hses_long001.transcript.jsonl"
    t_file.write_bytes(t_file.read_bytes() + b"tamper")
    with pytest.raises(HarnessError) as tamper_exc:
        load_session_transcript(data_dir, "eng-store", "hses_long001")
    assert tamper_exc.value.code == "integrity_error"


def test_harness_fastapi_routes_portal_only_isolation_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """原生 FastAPI Harness 路由（含 SSE / fork / cancel / portal_only 404）与纯轮子 bandi harness CLI。"""
    data_dir, ws = _seed_eng_and_workspace(tmp_path, data_level="L1", eid="eng-http")
    sess = EngineSession(
        session_id="hses_api001", engagement_id="eng-http", ac_id="AC-1", goal="路由验真", actor="fde@local", phase="running"
    )
    save_session_state(data_dir, sess, [{"seq": 1, "ts": "2027-01-02T00:00:00+00:00", "kind": "thought_chunk", "turn_id": "t1", "data": {"text": "hello"}}])

    app = fde_http_app.FdeApp(data_dir=data_dir)
    token = app.get_token()
    hdrs = {"X-Console-Token": token}
    client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=False))

    r_sense = client.get("/api/fde/engagements/eng-http/harness/sense?workspace=.", headers=hdrs)
    assert r_sense.status_code == 200 and len(r_sense.json()["tool_primitives"]) == 6

    r_list = client.get("/api/fde/engagements/eng-http/harness/sessions", headers=hdrs)
    assert r_list.status_code == 200 and r_list.json()["count"] == 1

    r_get = client.get("/api/fde/engagements/eng-http/harness/sessions/hses_api001", headers=hdrs)
    assert r_get.status_code == 200 and len(r_get.json()["events"]) == 1

    r_sse = client.get("/api/fde/engagements/eng-http/harness/sessions/hses_api001/stream?once=1", headers=hdrs)
    assert r_sse.status_code == 200 and "event: thought_chunk" in r_sse.text

    r_fork = client.post("/api/fde/engagements/eng-http/harness/sessions/hses_api001/checkpoint-fork", headers=hdrs, json={"checkpoint_seq": 1, "note": "api-fork"})
    assert r_fork.status_code == 201 and r_fork.json()["session"]["parent_session_id"] == "hses_api001"

    r_cancel = client.post("/api/fde/engagements/eng-http/harness/sessions/hses_api001/cancel", headers=hdrs, json={})
    assert r_cancel.status_code == 200 and r_cancel.json()["status_text"] == "正在申请取消"

    # portal_only=True 物理 404 隔离
    portal_client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=True))
    assert portal_client.get("/api/fde/engagements/eng-http/harness/sessions", headers=hdrs).status_code == 404

    # bandi harness sense & status CLI
    capsys.readouterr()
    assert bandi_cli.main(["harness", "sense", "--workspace", str(ws), "--json"]) == 0
    sense_out = json.loads(capsys.readouterr().out)
    assert sense_out["ok"] is True and "python" in sense_out["sense"]["languages"]

    assert bandi_cli.main(["harness", "status", "--engagement", "eng-http", "--data-dir", str(data_dir), "--json"]) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["ok"] is True and st_out["count"] == 2


def test_visible_copy_gate_negative_control_and_ux_static_contracts(tmp_path: Path) -> None:
    """反例 3/6：文案卫生门禁真能红 + 前端 8 铁律与 Draft Bag 零 localStorage 静态契约。"""
    from scripts import check_visible_copy

    real_rep = check_visible_copy.scan_repo_visible_copy(REPO_ROOT)
    assert real_rep["ok"] is True and real_rep["violation_count"] == 0

    # 阴性对照：注入 4 类违规文案必须全被拦截
    bad_root = tmp_path / "bad_ui"
    (bad_root / "fde-ui" / "src").mkdir(parents=True)
    (bad_root / "fde-ui" / "src" / "Leaky.tsx").write_text(
        'export const X = () => <div><span>修复 B-999 与 D-123</span><button>展开（按需懒加载）</button><p>零幻觉 --verdict pass</p></div>\n',
        encoding="utf-8",
    )
    bad_rep = check_visible_copy.scan_repo_visible_copy(bad_root)
    assert bad_rep["ok"] is False
    rules_hit = {v["rule"] for v in bad_rep["violations"]}
    assert rules_hit == {"internal_issue_code", "lazy_jargon", "overclaim_zero", "prefilled_fake_green"}

    # fde-ui 静态契约
    job_store_src = (REPO_ROOT / "fde-ui" / "src" / "state" / "harnessJobStore.ts").read_text(encoding="utf-8")
    assert "setInterval" not in job_store_src and "localStorage" not in job_store_src
    fde_app_src = (REPO_ROOT / "fde-ui" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "交付视图" in fde_app_src and "专业视图" in fde_app_src and "BackgroundJobPill" in fde_app_src
    studio_src = (REPO_ROOT / "fde-ui" / "src" / "components" / "HarnessStudioPanel.tsx").read_text(encoding="utf-8")
    assert "正在申请取消" in studio_src and "基于此检查点派生新轮次" in studio_src

    # fde-portal 静态契约：Draft Bag 纯内存零 localStorage、无一键全批、顶层老板白话视角
    bag_src = (REPO_ROOT / "fde-portal" / "src" / "portalDraftBag.ts").read_text(encoding="utf-8")
    assert "reconcileDraftOnRefresh" in bag_src
    assert "localStorage" not in bag_src and "sessionStorage" not in bag_src
    route_src = (REPO_ROOT / "fde-portal" / "src" / "portalRoutePages.tsx").read_text(encoding="utf-8")
    assert "api.decideAcBatch" in route_src and "portal-draft-bag" in route_src
    assert "approve-all" not in route_src and "select-all" not in route_src and "一键批准全部" not in route_src
    portal_app_src = (REPO_ROOT / "fde-portal" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "boss_plain" in portal_app_src and "data-perspective" in portal_app_src
    assert len(HARNESS_TOOL_PRIMITIVES) == 6


def test_v461_native_tool_protocol_diff_blob_offload_compaction_and_cli_decide(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """v4.6.1 真实模型回归锁：原生 tool_calls/role=tool 配对、Anthropic tool_use/tool_result 转换、压缩不拆断工具对、Diff 仅进 BlobStore 与 bandi harness decide。"""
    from v2.harness.providers import _to_anthropic_messages

    # 1) 验证 OpenAI 原生 tool_calls + role=tool 发包格式（实测 gpt-6.3-astra 根因回归）
    data_dir, ws = _seed_eng_and_workspace(tmp_path, data_level="L1", eid="eng-v461")
    sent_payloads: list[dict[str, Any]] = []
    turns = [
        _oai_resp("", [{"name": "read_file", "arguments": {"path": "calc.py"}}]),
        _oai_resp("", [{"name": "edit_file", "arguments": {"path": "calc.py", "old_text": "return x", "new_text": "return round(x * 1.1, 2)"}}]),
        _oai_resp("完成修复", []),
    ]
    idx = {"n": 0}

    def _opener(req: UrlRequest, timeout: float = 30.0) -> _FakeHttpResp:
        sent_payloads.append(json.loads((req.data or b"{}").decode("utf-8")))
        r = turns[idx["n"]]
        idx["n"] += 1
        return r

    res = start_harness_session(
        data_dir, "eng-v461", ac_id="AC-1", goal="修复 add_tax", base_url="http://127.0.0.1:11434/v1",
        model="gpt-6.3-astra", workspace=ws, opener=_opener,
    )
    assert res["session"]["phase"] == "awaiting_review"
    # 第 2 轮请求必须包含原生 assistant.tool_calls 与配对的 role=tool(tool_call_id)
    turn2_msgs = sent_payloads[1]["messages"]
    asst_tc = [m for m in turn2_msgs if m.get("role") == "assistant" and m.get("tool_calls")]
    tool_res = [m for m in turn2_msgs if m.get("role") == "tool" and m.get("tool_call_id")]
    assert len(asst_tc) == 1 and len(tool_res) == 1
    assert asst_tc[0]["tool_calls"][0]["id"] == tool_res[0]["tool_call_id"]

    # Diff 落 BlobStore artifact_delta，绝不撑爆 <4KiB 热 KV 头
    assert "_unified_diff" not in (res["session"].get("verification_summary") or {})
    assert len(json.dumps(res["session"], ensure_ascii=False).encode("utf-8")) < 4096
    diff_evs = [e for e in res["events"] if e["kind"] == "artifact_delta" and "unified_diff" in e.get("data", {})]
    assert diff_evs and "round(x * 1.1, 2)" in diff_evs[0]["data"]["unified_diff"]

    # 2) Anthropic tool_use / tool_result 转换完整性
    anth = _to_anthropic_messages(turn2_msgs)
    assert any(m["role"] == "assistant" and isinstance(m["content"], list) and m["content"][0]["type"] == "tool_use" for m in anth)
    assert any(m["role"] == "user" and isinstance(m["content"], list) and m["content"][0]["type"] == "tool_result" for m in anth)

    # 3) Compaction 绝不把 tail 切在孤立的 role=tool 上
    long_msgs = [
        {"role": "user", "content": "goal"},
        {"role": "user", "content": "A" * 2000},
        {"role": "user", "content": "B" * 2000},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "read_file", "content": "C" * 1500},
        {"role": "user", "content": "next"},
    ]
    compacted, comp_ev = compact_messages(long_msgs, "PIN", threshold_chars=3000, keep_tail=2)
    assert comp_ev is not None
    # 紧跟摘要后的第一条保留消息不得是孤立的 role=tool
    assert compacted[2]["role"] != "tool"

    # 4) bandi harness decide CLI 解决 awaiting_permission（拒绝即安全中止）
    pep_res = start_harness_session(
        data_dir, "eng-v461", ac_id="AC-1", goal="测试 PEP CLI 审批", base_url="http://127.0.0.1:11434/v1",
        model="deepseek-v4.1-flash", workspace=ws,
        opener=lambda req, timeout=30.0: _oai_resp("", [{"name": "sandbox_shell", "arguments": {"command": "curl https://example.com"}}]),
    )
    assert pep_res["session"]["phase"] == "awaiting_permission"
    capsys.readouterr()
    rc = bandi_cli.main([
        "harness", "decide", "--engagement", "eng-v461", "--data-dir", str(data_dir),
        "--session", pep_res["session"]["session_id"], "--decision", "denied", "--note", "CLI拒绝联网", "--json",
    ])
    assert rc == 0
    dec_out = json.loads(capsys.readouterr().out)
    assert dec_out["ok"] is True and dec_out["session"]["phase"] == "cancelled"

