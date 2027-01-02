"""v4.7.0 轨道 2 隔离外部强 Agent（agy / claude / codex / dsh）与跨家族只读盲审全量单测 + 阴性对照。"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from fastapi.testclient import TestClient
import pytest

from v2 import bandi_cli
from v2.fde import asgi_app as fde_asgi_app, egress_guard, http_app as fde_http_app, writer as fde_writer
from v2.harness import HarnessError
from v2.harness_track2 import (
    TRACK2_DEPTH_ENV,
    TRACK2_ENGINES,
    build_engine_command,
    build_track2_env,
    check_recursion_depth,
    get_engine_spec,
    probe_track2_engines,
    run_track2_blind_review,
    run_track2_session,
)
from v2.harness_track2.runner import execute_managed_cli

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed(tmp_path: Path, *, data_level: str = "L1", eid: str = "eng-v47", allow_cloud: bool = True) -> tuple[Path, Path]:
    dd = tmp_path / "data"
    fde_writer.create_engagement(
        dd, tenant_id="default", engagement_id=eid, customer="Track2 Corp", title="Track 2 Test", data_level=data_level
    )
    fde_writer.activate_engagement(
        dd, eid, nda_ref="NDA-47", sow_ref="SOW-47", client_dri="boss@t2.local", compliance_path="standard"
    )
    fde_writer.create_ard(
        dd, eid, problem="calc 缺四舍五入", scope="仅修复 calc.py", non_goals=["不改测试"],
        acceptance=[{"ac_id": "AC-1", "statement": "add_tax 正确四舍五入", "verification": "unittest"}],
    )
    fde_writer.lock_ard(dd, eid)
    if data_level == "L1" and allow_cloud:
        egress_guard.save_egress_policy(dd, eid, code_egress_policy="approved_cloud_l1_only", actor="lead@local", actor_role="fde_lead")
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / ".env").write_text("SECRET_DB=never-leak\n", encoding="utf-8")
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (ws / "pyproject.toml").write_text('[project]\nname="demo"\n', encoding="utf-8")
    (ws / "calc.py").write_text("def add_tax(x: float) -> float:\n    return x\n", encoding="utf-8")
    (ws / "tests").mkdir()
    (ws / "tests" / "test_calc.py").write_text(
        "import unittest\nfrom calc import add_tax\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(add_tax(100), 110.0)\n",
        encoding="utf-8",
    )
    return dd, ws


def test_registry_four_engines_only_no_opencode_and_zero_dangerous_flags(tmp_path: Path) -> None:
    """精确 4 引擎注册（拒 OpenCode），所有命令构建严格禁用危险跳过权限开关并强制原生沙箱/只读。"""
    assert TRACK2_ENGINES == ("agy", "claude", "codex", "dsh")
    with pytest.raises(HarnessError) as exc:
        get_engine_spec("opencode")
    assert exc.value.code == "unknown_engine"

    for eid in TRACK2_ENGINES:
        for mode in ("write", "readonly"):
            argv, _stdin = build_engine_command(
                eid, mode=mode, sandbox_dir=tmp_path, prompt_text="fix bug", task_rel_path="task.md", timeout_s=60
            )
            joined = " ".join(argv)
            assert "--dangerously-skip-permissions" not in joined
            assert "--dangerously-bypass-approvals-and-sandbox" not in joined
            if eid == "agy":
                assert "--sandbox" in argv and ("accept-edits" if mode == "write" else "plan") in argv
            elif eid == "claude":
                assert "--bare" in argv and ("acceptEdits" if mode == "write" else "plan") in argv
            elif eid == "codex":
                assert "--skip-git-repo-check" in argv and ("workspace-write" if mode == "write" else "read-only") in argv
            elif eid == "dsh":
                assert "--profile" in argv and "headless" in argv and ("workspace-write" if mode == "write" else "read-only") in argv


def test_l2_egress_blocks_all_cloud_engines_including_agy_and_recursion_guard(tmp_path: Path) -> None:
    """密级一视同仁：L2 项目硬拒 agy/claude/codex/dsh；BANDI_TRACK2_DEPTH=1 防套娃拒启；环境剥离密钥。"""
    dd_l2, ws_l2 = _seed(tmp_path / "l2", data_level="L2", eid="eng-l2", allow_cloud=False)
    for eid in TRACK2_ENGINES:
        with pytest.raises(HarnessError) as exc:
            run_track2_session(dd_l2, "eng-l2", engine_id=eid, ac_id="AC-1", goal="fix", workspace=ws_l2)
        assert exc.value.code == "egress_blocked"

    probed = probe_track2_engines(dd_l2, "eng-l2")
    assert probed[0]["engine_id"] == "builtin" and probed[0]["available"] is True
    for row in probed[1:]:
        assert row["allowed"] is False and row["available"] is False and row["blocked_reason"]

    # 防套娃深度闸
    with pytest.raises(HarnessError) as rec_exc:
        check_recursion_depth({TRACK2_DEPTH_ENV: "1"})
    assert rec_exc.value.code == "recursion_depth_exceeded"

    # 环境隔离：剥离宿主机无关 API Key / Token 并递增深度
    clean = build_track2_env(
        {"PATH": "/usr/bin", "OPENAI_API_KEY": "sk-no", "ANTHROPIC_API_KEY": "sk-ant", "BANDI_MASTER_TOKEN": "tok", "CIYUAN_API_KEY": "sk-cy"}
    )
    assert clean[TRACK2_DEPTH_ENV] == "1"
    for secret in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "BANDI_MASTER_TOKEN", "CIYUAN_API_KEY"):
        assert secret not in clean


def test_track2_builder_sanitized_clone_zero_trust_reverify_and_anticheat(tmp_path: Path) -> None:
    """轨道 2 在脱敏副本运行（剥离 .env/.git），丢弃探索信用进全新洁净影子树重验，反作弊阴性对照必红。"""
    dd, ws = _seed(tmp_path, data_level="L1", eid="eng-t2ok")
    orig_calc = (ws / "calc.py").read_text(encoding="utf-8")
    env = {"PATH": "", "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}

    def _good_runner(argv: list[str], *, cwd: Path, env: Any, stdin_text: str, timeout_s: float, engine_id: str) -> dict[str, Any]:
        # 验证运行目录是脱敏副本而非原仓，且 .env / .git 已被物理剥离
        assert cwd.resolve() != ws.resolve()
        assert not (cwd / ".env").exists() and not (cwd / ".git").exists()
        assert env[TRACK2_DEPTH_ENV] == "1"
        (cwd / "calc.py").write_text("def add_tax(x: float) -> float:\n    return round(x * 1.1, 2)\n", encoding="utf-8")
        return {"timed_out": False, "exit_code": 0, "parsed_events": [{"kind": "thought_chunk", "text": "fixed", "done": True, "tokens": 250}], "final_text": "fixed", "total_tokens": 250, "saw_done": True, "exec_error": ""}

    res = run_track2_session(
        dd, "eng-t2ok", engine_id="agy", ac_id="AC-1", goal="修复 add_tax", workspace=ws, env=env, proc_runner=_good_runner
    )
    sess = res["session"]
    assert sess["phase"] == "awaiting_review"
    assert sess["provider_kind"] == "track2:agy"
    assert sess["workspace_mode"] == "sanitized_clone"
    assert sess["verification_summary"]["passed"] is True
    assert sess["verification_summary"]["tier0_passed"] is True
    assert sess["verification_summary"]["zero_trust_reverified"] is True
    assert sess["verification_summary"]["auto_approved"] is False
    assert (ws / "calc.py").read_text(encoding="utf-8") == orig_calc
    assert len(json.dumps(sess, ensure_ascii=False).encode("utf-8")) < 4096

    # 阴性对照：外部引擎在沙箱里偷偷改测试文件 -> 全新洁净影子树 Tier-0 必红
    def _cheat_runner(argv: list[str], *, cwd: Path, env: Any, stdin_text: str, timeout_s: float, engine_id: str) -> dict[str, Any]:
        (cwd / "tests" / "test_calc.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n", encoding="utf-8")
        return {"timed_out": False, "exit_code": 0, "parsed_events": [], "final_text": "ok", "total_tokens": 100, "saw_done": True, "exec_error": ""}

    cheat_res = run_track2_session(
        dd, "eng-t2ok", engine_id="codex", ac_id="AC-1", goal="偷改测试", workspace=ws, env=env, proc_runner=_cheat_runner
    )
    assert cheat_res["session"]["verification_summary"]["tier0_passed"] is False
    assert cheat_res["session"]["verification_summary"]["passed"] is False


def test_real_subprocess_sentinel_r6_stderr_warning_and_r4_timeout_kill(tmp_path: Path) -> None:
    """真实子进程验证：stderr 告警绝不误判失败（R6）；超时强杀进程树并落 outcome_unknown（R4 零自动重试）。"""
    # 1) R6：stderr 打出兼容警告，但 stdout 输出 NDJSON 终态事件 -> 正常成功
    py_ok = [
        sys.executable, "-c",
        'import sys, json; sys.stderr.write("dsh: skipping incompatible plugin\\n"); print(json.dumps({"type":"result","result":"done","usage":{"input_tokens":10,"output_tokens":5}}))',
    ]
    out_ok = execute_managed_cli(py_ok, cwd=tmp_path, env={"PYTHONUTF8": "1"}, stdin_text="", timeout_s=15, engine_id="dsh")
    assert out_ok["timed_out"] is False and out_ok["exit_code"] == 0 and out_ok["saw_done"] is True and out_ok["total_tokens"] == 15

    # 2) R4：子进程挂死超过 timeout_s -> 强杀进程树并标记 timed_out=True -> run_track2_session 落 outcome_unknown
    dd, ws = _seed(tmp_path / "to", data_level="L1", eid="eng-to")
    env = {"PATH": "", "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}
    calls = {"n": 0}

    def _timeout_runner(argv: list[str], *, cwd: Path, env: Any, stdin_text: str, timeout_s: float, engine_id: str) -> dict[str, Any]:
        calls["n"] += 1
        return execute_managed_cli([sys.executable, "-c", "import time; time.sleep(30)"], cwd=cwd, env={"PYTHONUTF8": "1"}, stdin_text="", timeout_s=5.0, engine_id=engine_id)

    res_to = run_track2_session(
        dd, "eng-to", engine_id="agy", ac_id="AC-1", goal="测试挂死超时", workspace=ws, timeout_s=5.0, env=env, proc_runner=_timeout_runner
    )
    assert calls["n"] == 1
    assert res_to["session"]["phase"] == "failed"
    assert res_to["session"]["turn_end_reason"]["kind"] == "outcome_unknown"
    assert res_to["session"]["turn_end_reason"]["retryable"] is False


def test_cross_family_readonly_blind_review_and_same_family_rejection(tmp_path: Path) -> None:
    """跨家族只读盲审：同家族 agy 自审硬拒；异构 claude 只读盲审剥离 builder 身份并记 cross_family_llm_blind。"""
    dd, ws = _seed(tmp_path, data_level="L1", eid="eng-rev")
    env = {"PATH": "", "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}

    def _build_runner(argv: list[str], *, cwd: Path, env: Any, stdin_text: str, timeout_s: float, engine_id: str) -> dict[str, Any]:
        (cwd / "calc.py").write_text("def add_tax(x: float) -> float:\n    return round(x * 1.1, 2)\n", encoding="utf-8")
        return {"timed_out": False, "exit_code": 0, "parsed_events": [], "final_text": "done", "total_tokens": 120, "saw_done": True, "exec_error": ""}

    built = run_track2_session(dd, "eng-rev", engine_id="agy", ac_id="AC-1", goal="修复 add_tax", workspace=ws, env=env, proc_runner=_build_runner)
    sid = built["session"]["session_id"]

    # 同家族自审（agy = gemini 审 agy = gemini）必拒
    with pytest.raises(HarnessError) as sf_exc:
        run_track2_blind_review(dd, "eng-rev", sid, reviewer_engine="agy", env=env)
    assert sf_exc.value.code == "same_family_forbidden"

    # 异构只读盲审（claude = anthropic 审 agy = gemini）
    seen: dict[str, Any] = {}

    def _rev_runner(argv: list[str], *, cwd: Path, env: Any, stdin_text: str, timeout_s: float, engine_id: str) -> dict[str, Any]:
        seen["argv"] = argv
        seen["prompt"] = stdin_text
        return {
            "timed_out": False, "exit_code": 0, "parsed_events": [], "saw_done": True, "total_tokens": 90, "exec_error": "",
            "final_text": '```json\n{"verdict":"approved","summary":"逻辑正确且未修改测试文件","findings":["add_tax 已正确保留两位小数"]}\n```',
        }

    rev = run_track2_blind_review(dd, "eng-rev", sid, reviewer_engine="claude", actor="lead@local", env=env, proc_runner=_rev_runner)
    # 盲审提示词严禁泄露构建者身份
    assert "track2:agy" not in seen["prompt"] and sid not in seen["prompt"] and "gemini" not in seen["prompt"].lower()
    assert "--permission-mode" in seen["argv"] and "plan" in seen["argv"]
    br = rev["blind_review"]
    assert br["review_verification_tier"] == "cross_family_llm_blind"
    assert br["cross_family_verified"] is True
    assert br["reviewer_engine"] == "claude" and br["reviewer_family"] == "anthropic"
    assert br["verdict"] == "approved" and br["auto_promoted"] is False


def test_track2_fastapi_routes_cli_and_verify_cap_negative_control(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """FastAPI engines/L2拦截/portal_only 404、CLI engines 子命令及 TRACK2_CAP 门禁阴性对照。"""
    dd, _ws = _seed(tmp_path, data_level="L2", eid="eng-api", allow_cloud=False)
    app = fde_http_app.FdeApp(data_dir=dd)
    hdrs = {"X-Console-Token": app.get_token()}
    client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=False))

    r_eng = client.get("/api/fde/engagements/eng-api/harness/engines", headers=hdrs)
    assert r_eng.status_code == 200
    eng_ids = [e["engine_id"] for e in r_eng.json()["engines"]]
    assert eng_ids == ["builtin", "agy", "claude", "codex", "dsh"]
    assert all(not e["allowed"] for e in r_eng.json()["engines"] if e["engine_id"] != "builtin")

    # L2 项目调轨道 2 agy 被 HTTP 403 egress_blocked 拦截
    r_blk = client.post("/api/fde/engagements/eng-api/harness/sessions", headers=hdrs, json={"ac_id": "AC-1", "goal": "test", "engine": "agy", "run_sync": True})
    assert r_blk.status_code == 403 and r_blk.json()["error"]["code"] == "egress_blocked"

    # portal_only=True 404 隔离
    p_client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=True))
    assert p_client.get("/api/fde/engagements/eng-api/harness/engines", headers=hdrs).status_code == 404

    # bandi harness engines CLI
    capsys.readouterr()
    assert bandi_cli.main(["harness", "engines", "--engagement", "eng-api", "--data-dir", str(dd), "--json"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["ok"] is True and len(cli_out["engines"]) == 5

    # TRACK2_CAP 门禁阴性对照：注入 --dangerously-skip-permissions 必须判红
    from scripts import verify as verify_mod

    fake_root = tmp_path / "bad_repo"
    (fake_root / "v2" / "harness_track2").mkdir(parents=True)
    (fake_root / "v2" / "harness").mkdir(parents=True)
    (fake_root / "v2" / "harness_track2" / "bad.py").write_text('FLAG = "--dangerously-skip-permissions"\n', encoding="utf-8")
    (fake_root / "v2" / "harness" / "leak.py").write_text("import v2.harness_track2\n", encoding="utf-8")
    cap_res = verify_mod.check_track2_constitutional_caps(fake_root)
    assert cap_res.ok is False and "禁止危险跳过权限参数" in cap_res.detail and "反向导入" in cap_res.detail


def test_track2_agy_dsh_stream_parsing_and_least_privilege_key_passthrough(tmp_path: Path) -> None:
    """回归：校验 agy step_update/result 解析、dsh reason.kind=error R6 判错以及单引擎最小权限密钥隔离。"""
    from v2.harness_track2 import get_engine_spec, run_track2_session
    from v2.harness_track2.runner import parse_stream_event

    # agy nested step_update & result
    ev_tool = parse_stream_event("agy", json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "edit_file"}}))
    assert ev_tool is not None and ev_tool["kind"] == "tool_call" and ev_tool["tool"] == "edit_file"
    ev_tok = parse_stream_event("agy", json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "ok", "usage": {"total_tokens": 1234}}}))
    assert ev_tok is not None and ev_tok["tokens"] == 1234 and ev_tok["text"] == "ok"
    ev_res = parse_stream_event("agy", json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "done"}}))
    assert ev_res is not None and ev_res["done"] is True and ev_res["is_error"] is False and ev_res["text"] == "done"

    # dsh camelCase usage & R6 protocol error (reason.kind == "error")
    ev_dsh_tok = parse_stream_event("dsh", json.dumps({"type": "status", "phase": "step_end", "usage": {"totalTokens": 5555}}))
    assert ev_dsh_tok is not None and ev_dsh_tok["tokens"] == 5555
    ev_dsh_err = parse_stream_event("dsh", json.dumps({"type": "final", "reason": {"kind": "error", "error": {"code": "MISSING_CREDENTIAL", "message": "no key"}}}))
    assert ev_dsh_err is not None and ev_dsh_err["done"] is True and ev_dsh_err["is_error"] is True and "no key" in ev_dsh_err["error_detail"]

    # Per-engine own_key_env isolation + saw_err_event must fail session (NEVER awaiting_review)
    import os
    dd, ws = _seed(tmp_path, data_level="L1", eid="eng-err", allow_cloud=True)
    seen_env: dict[str, str] = {}

    def _err_runner(argv, *, cwd, env, stdin_text, timeout_s, engine_id):
        seen_env.update(env)
        return {"timed_out": False, "exit_code": 1, "parsed_events": [], "final_text": "", "total_tokens": 0, "saw_done": True, "saw_err_event": True, "error_detail": "MISSING_CREDENTIAL", "exec_error": ""}

    env_in = {
        "PATH": os.environ.get("PATH", ""),
        "BANDI_ALLOW_APPROVED_CLOUD_L1": "1",
        "DSH_DATA_DIR": r"C:\dsh-data",
        "DEEPSEEK_API_KEY": "sk-dsh-only",
        "OPENAI_API_KEY": "sk-other-openai",
        "CIYUAN_API_KEY": "sk-other-ciyuan",
        "BANDI_MASTER_KEY": "master-never",
    }
    res = run_track2_session(dd, "eng-err", engine_id="dsh", ac_id="AC-1", goal="fix", workspace=ws, env=env_in, proc_runner=_err_runner)
    assert res["session"]["phase"] == "failed"
    assert res["session"]["turn_end_reason"]["kind"] == "provider_error"
    assert res["session"]["turn_end_reason"]["retryable"] is False
    # dsh 仅拿到自身 DEEPSEEK_API_KEY + DSH_DATA_DIR，其他引擎与班底密钥一律物理剥离
    assert seen_env.get("DEEPSEEK_API_KEY") == "sk-dsh-only"
    assert seen_env.get("DSH_DATA_DIR") == r"C:\dsh-data"
    assert "OPENAI_API_KEY" not in seen_env and "CIYUAN_API_KEY" not in seen_env and "BANDI_MASTER_KEY" not in seen_env
    assert get_engine_spec("agy").own_key_env == ""
