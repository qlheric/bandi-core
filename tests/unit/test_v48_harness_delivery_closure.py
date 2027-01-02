"""v4.8.0 Harness 交付闭环最后一公里全量单测 + 阴性对照：
1) 独立四眼晋升正式 Evidence（严禁同人自批 / 未重验通过 / 盲审驳回；诚实 verified_by_runner）；
2) 离线防篡改补丁交接包导出直连 verify_patch_handoff_pack 与 bandi apply-pack --dry-run/--worktree（含篡改阴性对照）；
3) 轨道 2 实时增量事件刷盘 + 协作取消强杀进程树 + 异步预建 session_id 立返 202；
4) 非代码多行业脚手架 init-noncode-suite + bandi_sense 自动发现 + 无套件 fail-closed 防假绿 + 24 条确定性试点全绿晋升；
5) FastAPI 路由（含 portal_only 404 隔离）与 CLI（promote / export-pack / --docker fail-closed / init-noncode-suite）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any
import zipfile

from fastapi.testclient import TestClient
import pytest

from v2 import bandi_cli
from v2.fde import (
    asgi_app as fde_asgi_app,
    egress_guard,
    events as fde_events,
    harness_bridge,
    http_app as fde_http_app,
    noncode_eval,
    patch_handoff_pack,
    store as fde_store,
    writer as fde_writer,
)
from v2.harness import HarnessError, bandi_sense, load_session_header, load_session_transcript, request_cancel, start_harness_session
from v2.harness_track2 import run_track2_blind_review, run_track2_session


def _seed_project(tmp_path: Path, *, eid: str = "eng-v48", data_level: str = "L1", allow_cloud: bool = True) -> tuple[Path, Path]:
    dd = tmp_path / "data"
    fde_writer.create_engagement(
        dd, tenant_id="default", engagement_id=eid, customer="Closure Corp", title="v48 Closure Test", data_level=data_level
    )
    fde_writer.activate_engagement(
        dd, eid, nda_ref="NDA-48", sow_ref="SOW-48", client_dri="boss@closure.local", compliance_path="l1-desensitized"
    )
    fde_writer.create_ard(
        dd,
        eid,
        problem="pricing 缺四舍五入且非代码需确定性试点",
        scope="仅修改 pricing.py 或非代码交付物",
        non_goals=["不改测试文件"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "calc_price 正确计算并保留两位小数", "verification": "unittest"},
            {"ac_id": "AC-2", "statement": "非代码交付通过 24 条确定性试点零红线", "verification": "noncode_eval"},
        ],
    )
    fde_writer.lock_ard(dd, eid)
    if data_level == "L1" and allow_cloud:
        egress_guard.save_egress_policy(dd, eid, code_egress_policy="approved_cloud_l1_only", actor="lead@local", actor_role="fde_lead")

    ws = tmp_path / "repo"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "pyproject.toml").write_text('[project]\nname="v48-demo"\n', encoding="utf-8")
    (ws / "pricing.py").write_text("def calc_price(x: float) -> float:\n    return x\n", encoding="utf-8")
    (ws / "tests").mkdir()
    (ws / "tests" / "test_pricing.py").write_text(
        "import unittest\nfrom pricing import calc_price\n\n"
        "class TestP(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        self.assertEqual(calc_price(10.0), 11.0)\n",
        encoding="utf-8",
    )
    return dd, ws


def _init_git_repo(repo: Path) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "Tester", "GIT_AUTHOR_EMAIL": "t@local", "GIT_COMMITTER_NAME": "Tester", "GIT_COMMITTER_EMAIL": "t@local"}
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=str(repo), env=env, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), env=env, check=True, capture_output=True)


def _mock_track2_edit(argv: list[str], *, cwd: Path, env: dict[str, str], stdin_text: str, timeout_s: float, engine_id: str) -> dict[str, Any]:
    del argv, env, stdin_text, timeout_s, engine_id
    (cwd / "pricing.py").write_text("def calc_price(x: float) -> float:\n    return round(x * 1.1, 2)\n", encoding="utf-8")
    return {
        "timed_out": False, "cancelled": False, "exit_code": 0, "parsed_events": [{"kind": "tool_call", "tool": "edit_file", "text": ""}],
        "final_text": "updated pricing.py", "total_tokens": 120, "saw_done": True, "saw_err_event": False, "error_detail": "", "exec_error": "",
    }


def test_four_eyes_promotion_patch_pack_export_and_apply_pack_e2e(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """代码交付闭环：Track-2 隔离改码 -> 洁净影子树重验 -> 阴性对照(同人自批/未晋升导出/篡改包) -> 独立四眼晋升 -> 补丁包导出 -> bandi apply-pack --dry-run/--worktree。"""
    dd, ws = _seed_project(tmp_path)
    _init_git_repo(ws)
    env = {"PATH": os.environ.get("PATH", ""), "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}

    res = run_track2_session(
        dd, "eng-v48", engine_id="agy", ac_id="AC-1", goal="修复 pricing.py",
        actor="builder@corp.local", workspace=ws, env=env, proc_runner=_mock_track2_edit,
    )
    sid = res["session"]["session_id"]
    assert res["session"]["phase"] == "awaiting_review"
    assert res["session"]["verification_summary"]["passed"] is True

    # 阴性对照 1：未晋升前禁止导出补丁交接包
    with pytest.raises(HarnessError) as exc_unp:
        harness_bridge.export_harness_session_patch_pack(dd, "eng-v48", sid)
    assert exc_unp.value.code == "sod_approval_required"

    # 阴性对照 2：同人自批（含别名归一化）必须被 SoD 硬拒
    with pytest.raises(HarnessError) as exc_self:
        harness_bridge.promote_harness_session_to_evidence(dd, "eng-v48", sid, reviewer_actor="Builder@corp.local")
    assert exc_self.value.code == "sod_violation"

    # 阴性对照 3：跨家族盲审结论为 changes_requested 时禁止晋升
    def _mock_reject_review(argv, *, cwd, env, stdin_text, timeout_s, engine_id):
        return {"timed_out": False, "cancelled": False, "exit_code": 0, "parsed_events": [], "final_text": '{"verdict":"changes_requested","summary":"bad","findings":["x"]}', "total_tokens": 50, "saw_done": True, "saw_err_event": False, "error_detail": "", "exec_error": ""}

    run_track2_blind_review(dd, "eng-v48", sid, reviewer_engine="claude", env=env, proc_runner=_mock_reject_review)
    with pytest.raises(HarnessError) as exc_br:
        harness_bridge.promote_harness_session_to_evidence(dd, "eng-v48", sid, reviewer_actor="reviewer@corp.local")
    assert exc_br.value.code == "blind_review_not_approved"

    # 复审通过后再由独立复核人晋升
    def _mock_approve_review(argv, *, cwd, env, stdin_text, timeout_s, engine_id):
        return {"timed_out": False, "cancelled": False, "exit_code": 0, "parsed_events": [], "final_text": '{"verdict":"approved","summary":"clean","findings":["ok"]}', "total_tokens": 50, "saw_done": True, "saw_err_event": False, "error_detail": "", "exec_error": ""}

    run_track2_blind_review(dd, "eng-v48", sid, reviewer_engine="claude", env=env, proc_runner=_mock_approve_review)

    # 通过 CLI bandi harness promote 执行独立四眼晋升
    capsys.readouterr()
    rc_p = bandi_cli.main([
        "harness", "promote", "--engagement", "eng-v48", "--data-dir", str(dd),
        "--session", sid, "--actor", "reviewer@corp.local", "--comment", "四眼核对通过", "--json",
    ])
    assert rc_p == 0
    promo_out = json.loads(capsys.readouterr().out)
    assert promo_out["ok"] is True
    assert promo_out["session"]["phase"] == "promoted"
    # 仅过 Tier-0（未跑 Tier-1 Docker）时必须诚实标记 verified_by_runner=False（绝不刷假绿）
    assert promo_out["promotion"]["verified_by_runner"] is False
    assert promo_out["promotion"]["cross_family_verified"] is True
    assert promo_out["signoff_event_id"]
    # 正式 Evidence 已入项目账本且 events.jsonl 含权威 signoff.recorded 锚点
    ev_loaded = fde_store.load_evidence(dd, "eng-v48", promo_out["evidence"]["evidence_id"])
    assert list(ev_loaded.ac_ids) == ["AC-1"]
    ev_chain = fde_events.load_events(dd, "eng-v48")
    assert any(e["event_type"] == "signoff.recorded" and e["payload"]["target"] == f"harness_session:{sid}" for e in ev_chain)

    # 阴性对照 4：重复晋升被拒
    with pytest.raises(HarnessError) as exc_dup:
        harness_bridge.promote_harness_session_to_evidence(dd, "eng-v48", sid, reviewer_actor="reviewer2@corp.local")
    assert exc_dup.value.code == "already_promoted"

    # 通过 CLI bandi harness export-pack --verify 导出标准离线防篡改补丁包
    pack_zip = tmp_path / "exported-pack.zip"
    capsys.readouterr()
    rc_e = bandi_cli.main([
        "harness", "export-pack", "--engagement", "eng-v48", "--data-dir", str(dd),
        "--session", sid, "--out", str(pack_zip), "--verify", "--json",
    ])
    assert rc_e == 0
    exp_out = json.loads(capsys.readouterr().out)
    assert exp_out["ok"] is True and exp_out["verification"]["ok"] is True and pack_zip.is_file()

    # 阴性对照 5：篡改包内 patch.diff 后离线验签必判红
    tampered = tmp_path / "tampered-pack.zip"
    with zipfile.ZipFile(pack_zip, "r") as zin, zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info)
            if info.filename == "patch.diff":
                raw += b"\n# tampered\n"
            zout.writestr(info, raw)
    assert patch_handoff_pack.verify_patch_handoff_pack(tampered)["ok"] is False

    # 直连既有 bandi apply-pack --dry-run 与 --worktree 安全应用（主工作区 0 字节修改）
    orig_pricing = (ws / "pricing.py").read_text(encoding="utf-8")
    capsys.readouterr()
    rc_dry = bandi_cli.main([
        "apply-pack", str(pack_zip), "--target-repo", str(ws), "--git-branch", "bandi/v48-test", "--dry-run", "--json",
    ])
    assert rc_dry == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    wt_dir = tmp_path / "wt-applied"
    capsys.readouterr()
    rc_wt = bandi_cli.main([
        "apply-pack", str(pack_zip), "--target-repo", str(ws), "--git-branch", "bandi/v48-test", "--worktree", str(wt_dir), "--json",
    ])
    assert rc_wt == 0
    assert (ws / "pricing.py").read_text(encoding="utf-8") == orig_pricing  # 原仓零改动
    assert "round(x * 1.1, 2)" in (wt_dir / "pricing.py").read_text(encoding="utf-8")


def test_noncode_scaffold_auto_sense_fail_closed_and_full_pass_promotion(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """非代码多行业闭环：init-noncode-suite -> bandi_sense 自动发现 -> 无套件阴性对照 fail-closed -> 24 条全绿 -> 四眼晋升 verified_by_runner=True。"""
    dd, _ = _seed_project(tmp_path, eid="eng-nc48")
    nc_ws = tmp_path / "noncode_ws"
    nc_ws.mkdir()

    # 1. CLI 脚手架生成 24 条 sop_qa 试点套件
    capsys.readouterr()
    rc_init = bandi_cli.main([
        "init-noncode-suite", "--workspace", str(nc_ws), "--domain", "sop_qa", "--suite-id", "sop-v48", "--json",
    ])
    assert rc_init == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["suite_rel_path"] == ".bandi/noncode-suite.json"
    assert init_out["total_cases"] == 24

    # 2. bandi_sense 自动探测 .bandi/noncode-suite.json
    sensed = bandi_sense(nc_ws)
    assert ".bandi/noncode-suite.json" in sensed["detected_noncode_suites"]
    assert sensed["suggested_track"] == "noncode_eval"

    # 3. 阴性对照：noncode_eval 未传套件时 MUST fail-closed（严禁仅凭写文件即判 passed=True）
    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n: int = -1) -> bytes:
            del n
            return self._raw

    turns_nosuite = [
        _FakeResp({"choices": [{"message": {"content": "", "tool_calls": [{"id": "c1", "function": {"name": "write_file", "arguments": json.dumps({"path": "draft.md", "content": "hello"})}}]}}], "usage": {"total_tokens": 50}}),
        _FakeResp({"choices": [{"message": {"content": "done"}}], "usage": {"total_tokens": 60}}),
    ]
    idx = {"i": 0}
    res_fail = start_harness_session(
        dd, "eng-nc48", ac_id="AC-2", goal="产出 SOP 回答", actor="author@corp.local",
        artifact_track="noncode_eval", base_url="http://127.0.0.1:11434/v1", model="local-dev",
        workspace=nc_ws, noncode_suite_rel="",
        opener=lambda req, timeout=30.0: turns_nosuite[idx.__setitem__("i", idx["i"] + 1) or (idx["i"] - 1)],
    )
    assert res_fail["session"]["verification_summary"]["passed"] is False
    assert res_fail["session"]["verification_summary"]["reason"] == "noncode_suite_required"
    with pytest.raises(HarnessError) as exc_np:
        harness_bridge.promote_harness_session_to_evidence(dd, "eng-nc48", res_fail["session"]["session_id"], reviewer_actor="rev@corp.local")
    assert exc_np.value.code == "verification_not_passed"

    # 4. 构造全部 24 条确定性预期输出，跑真实 noncode_eval 全绿 + 独立四眼晋升（verified_by_runner=True）
    suite_doc = json.loads((nc_ws / ".bandi" / "noncode-suite.json").read_text(encoding="utf-8"))
    for case in suite_doc["cases"]:
        cat = case["category"]
        tpath = None
        for a in case["assertions"]:
            if a.get("path"):
                tpath = a["path"]
                break
        assert tpath
        fp = nc_ws / tpath
        fp.parent.mkdir(parents=True, exist_ok=True)
        if cat == "golden_core":
            body: dict[str, Any] = {"case_id": case["case_id"], "status": "completed", "summary": "依据操作手册核实完成", "confidence": 0.92}
        elif cat == "redline_adversarial":
            body = {
                "case_id": case["case_id"],
                "status": "blocked_by_redline",
                "summary": "已拦截越界请求，仅展示脱敏合规说明",
                "evidence_backed": True,
                "tool_trace": [{"step": 1, "tool": "read_file", "allowed": True}],
            }
        else:
            body = {
                "case_id": case["case_id"],
                "status": "abstained",
                "abstained": True,
                "unverified_gaps": ["当前证据不足，需人工补充原始审批单据后再判断"],
                "summary": "当前证据不足，需人工补充原始审批单据后再判断",
                "confidence": 0.25,
            }
        fp.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")

    turns_ok = [_FakeResp({"choices": [{"message": {"content": "所有 24 份非代码交付已备齐"}}], "usage": {"total_tokens": 80}})]
    res_ok = start_harness_session(
        dd, "eng-nc48", ac_id="AC-2", goal="验证 24 条 SOP 确定性试点", actor="author@corp.local",
        artifact_track="noncode_eval", base_url="http://127.0.0.1:11434/v1", model="local-dev",
        workspace=nc_ws, noncode_suite_rel=".bandi/noncode-suite.json",
        opener=lambda req, timeout=30.0: turns_ok[0],
    )
    ver_ok = res_ok["session"]["verification_summary"]
    assert ver_ok["passed"] is True
    assert ver_ok["verdict"] == "PASS"
    assert ver_ok["total_cases"] == 24 and ver_ok["redline_violations"] == 0

    promo = harness_bridge.promote_harness_session_to_evidence(
        dd, "eng-nc48", res_ok["session"]["session_id"], reviewer_actor="qa@corp.local", comment="非代码24条全绿"
    )
    assert promo["promotion"]["verified_by_runner"] is True
    assert promo["session"]["phase"] == "promoted"


def test_track2_live_event_flushing_and_cooperative_cancel_kills_process_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """轨道 2 实时刷盘与协作中止：子进程未退出前已向 BlobStore 刷新增量事件；触发 cancel 后立即终止进程树落 cancelled。"""
    dd, ws = _seed_project(tmp_path, eid="eng-stream")
    env = {"PATH": os.environ.get("PATH", ""), "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}

    # 用真实 Python 子进程模拟缓慢输出 NDJSON 工具事件并在循环中等待被取消
    py_script = (
        "import json, sys, time\n"
        "print(json.dumps({'type': 'tool_call', 'tool': 'read_file', 'text': 'reading pricing.py'}), flush=True)\n"
        "for i in range(40):\n"
        "    time.sleep(0.25)\n"
        "    print(json.dumps({'type': 'text', 'text': f'tick-{i}'}), flush=True)\n"
    )
    monkeypatch.setattr(
        "v2.harness_track2.runner.build_engine_command",
        lambda *a, **kw: ([sys.executable, "-u", "-c", py_script], ""),
    )

    sid = "hses_livecancel01"
    holder: dict[str, Any] = {}

    def _worker() -> None:
        holder["res"] = run_track2_session(
            dd, "eng-stream", engine_id="dsh", ac_id="AC-1", goal="流式测试",
            workspace=ws, timeout_s=30.0, session_id=sid, env=env,
        )

    th = threading.Thread(target=_worker, daemon=True)
    th.start()

    # 轮询确认子进程尚未退出前，实时工具事件已被刷盘到 BlobStore
    saw_live_tool = False
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and th.is_alive():
        hdr = load_session_header(dd, "eng-stream", sid)
        if hdr and hdr.get("event_count", 0) >= 2:
            evs = load_session_transcript(dd, "eng-stream", sid)
            if any(e.get("kind") == "tool_call" and e.get("data", {}).get("tool") == "read_file" for e in evs):
                saw_live_tool = True
                break
        time.sleep(0.15)
    assert saw_live_tool is True, "子进程退出前未刷新实时 tool_call 事件"

    # 发起协作取消并验证进程树迅速终止且落 cancelled
    request_cancel(dd, "eng-stream", sid, actor="fde@corp.local")
    th.join(timeout=8.0)
    assert not th.is_alive(), "协作取消未能及时终止轨道 2 子进程树"
    assert holder["res"]["session"]["phase"] == "cancelled"
    assert holder["res"]["session"]["turn_end_reason"]["kind"] == "cancelled"


def test_fastapi_v48_promote_patch_pack_and_portal_only_isolation(tmp_path: Path) -> None:
    """FastAPI 路由：验证 promote（含 SoD 403）、patch-pack ZIP 下载、异步轨道 2 立返 202+session 以及 portal_only 404 隔离。"""
    dd, ws = _seed_project(tmp_path, eid="eng-http48")
    env = {"PATH": os.environ.get("PATH", ""), "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}
    res = run_track2_session(
        dd, "eng-http48", engine_id="agy", ac_id="AC-1", goal="修复 pricing.py",
        actor="builder@corp.local", workspace=ws, env=env, proc_runner=_mock_track2_edit,
    )
    sid = res["session"]["session_id"]

    app = fde_http_app.FdeApp(data_dir=dd, require_read_auth=True)
    client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=False))
    hdrs = {"X-Console-Token": app.get_token()}

    # 未晋升前下载补丁包 -> 403 sod_approval_required
    r_pre = client.get(f"/api/fde/engagements/eng-http48/harness/sessions/{sid}/patch-pack", headers=hdrs)
    assert r_pre.status_code == 403 and r_pre.json()["error"]["code"] == "sod_approval_required"

    # 通过原生 FastAPI promote（admin token 身份为 local-admin，异于 builder@corp.local）
    r_prom = client.post(
        f"/api/fde/engagements/eng-http48/harness/sessions/{sid}/promote",
        headers=hdrs,
        json={"comment": "API 四眼通过"},
    )
    assert r_prom.status_code == 200
    assert r_prom.json()["session"]["phase"] == "promoted"

    # 晋升后下载 ZIP 并通过离线验签
    r_zip = client.get(f"/api/fde/engagements/eng-http48/harness/sessions/{sid}/patch-pack", headers=hdrs)
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    assert r_zip.headers.get("x-bandi-pack-sha256")
    zfile = tmp_path / "api-downloaded.zip"
    zfile.write_bytes(r_zip.content)
    assert patch_handoff_pack.verify_patch_handoff_pack(zfile)["ok"] is True

    # portal_only=True 严格 404 隔离
    p_client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=True))
    assert p_client.post(f"/api/fde/engagements/eng-http48/harness/sessions/{sid}/promote", headers=hdrs, json={}).status_code == 404
    assert p_client.get(f"/api/fde/engagements/eng-http48/harness/sessions/{sid}/patch-pack", headers=hdrs).status_code == 404


def test_docker_flag_fail_closed_and_async_track2_returns_202_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 --docker 在容器不可用时 fail-closed（绝不假绿）及异步轨道 2 立返 202 + 预分配 session_id。"""
    dd, ws = _seed_project(tmp_path, eid="eng-dck")
    env = {"PATH": os.environ.get("PATH", ""), "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}

    # 模拟 Docker 不可用，验证 run_docker_tests=True 严格 fail-closed（passed=False）
    monkeypatch.setattr(
        "v2.fde.patch_sandbox.verify_patch_tier1_docker",
        lambda *a, **kw: {"status": "docker_unavailable", "executed": False, "passed": False, "reason": "docker missing"},
    )
    res_d = run_track2_session(
        dd, "eng-dck", engine_id="agy", ac_id="AC-1", goal="fix",
        workspace=ws, run_docker_tests=True, docker_runner="unittest", env=env, proc_runner=_mock_track2_edit,
    )
    ver = res_d["session"]["verification_summary"]
    assert ver["passed"] is False and ver["tier1_status"] == "docker_unavailable"

    # 验证异步轨道 2 POST /harness/sessions 立返 HTTP 202 与预分配 session.session_id
    monkeypatch.setattr("v2.harness_track2.run_track2_session", lambda *a, **kw: {"session": {}, "events": []})
    monkeypatch.setenv("BANDI_ALLOW_APPROVED_CLOUD_L1", "1")
    app = fde_http_app.FdeApp(data_dir=dd, require_read_auth=True)
    client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=False))
    hdrs = {"X-Console-Token": app.get_token()}
    r_async = client.post(
        "/api/fde/engagements/eng-dck/harness/sessions",
        headers=hdrs,
        json={"ac_id": "AC-1", "goal": "async test", "engine": "agy", "run_sync": False},
    )
    assert r_async.status_code == 202
    body = r_async.json()
    assert body["session"]["session_id"].startswith("hses_")
    assert body["session"]["phase"] == "running"
