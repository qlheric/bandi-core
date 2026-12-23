"""v0.8.0 执行闭环单元与集成红队测试（D-022 / D-023 / D-024 / D-028 / D-038）：
1. D-023 五岗位能力包、只读守卫、SuperBrain 只读知识挂载（绝不拷贝正文、离线优雅降级）；
2. D-001/D-003/D-022 路由真派单接线（POST /api/dispatch 与 dispatch-plan）：
   - Draft 态禁派单（403 draft_engagement_dispatch_forbidden）
   - L2/L3 激活态带 fde_role 命中 worker:local-* 本地隔离执行器入队，同时遗留无 fde_role / 云端执行器仍 403 data_level_blocked
   - independent_reviewer 跨模型家族回避（同家族 pin 409 same_family_review_forbidden）且禁止写任务（403 role_readonly_violation）
3. D-022/D-028/D-038 版本化确定性 EvalRun 账本：
   - 真实磁盘字节 SHA-256 验真、不可变拒覆盖、自动转内部 Evidence（锚定 ard_version/ac_digests）
   - 失败聚类（failure_clusters）、基线回归对比（regression_diff）、回归/未全通阻断自动转证据与晋级
   - 凭实测 EvalRun 晋级 candidate 员工（拒绝自审 / 篡改 / 员工不匹配 / 普通 fde 越权 / HTTP 路径穿越）
4. v2/eval/runner.py 路径安全加固（盘符冒号与兄弟前缀逃逸拦截）与 CLI 端到端冒烟。
"""

from __future__ import annotations

import hashlib
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts import fde as fde_cli
from v2.console import server as console_server
from v2.eval import runner as eval_runner
from v2.fde import (
    agent_routing,
    api as fde_api,
    capability_packs,
    dispatch_bridge,
    eval_evidence,
    store,
    team_auth,
    writer,
)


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
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def _seed_mock_superbrain(root: Path) -> Path:
    doc = root / "40-治理" / "review-discipline.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(
        "---\n"
        "id: gov.review.v1\n"
        "title: 独立评审与验收口径\n"
        "type: pack\n"
        "status: live\n"
        "version: 1.2.0\n"
        "role: reviewer\n"
        "triggers: [审查, 验收, 测试]\n"
        "reviewDue: 2099-01-01\n"
        "---\n\n绝密内部知识正文_DO_NOT_COPY\n",
        encoding="utf-8",
    )
    stale = root / "40-治理" / "stale-doc.md"
    stale.write_text(
        "---\n"
        "id: gov.stale.v0\n"
        "title: 过期审查规范\n"
        "type: pack\n"
        "status: live\n"
        "version: 0.1.0\n"
        "role: reviewer\n"
        "triggers: [审查]\n"
        "reviewDue: 2020-01-01\n"
        "---\n\n过期正文\n",
        encoding="utf-8",
    )
    return doc


def _create_active_engagement(
    data_dir: Path,
    *,
    eid: str = "eng-v08",
    data_level: str = "L3",
    with_ard: bool = True,
) -> None:
    writer.create_engagement(
        data_dir,
        tenant_id="t-v08",
        engagement_id=eid,
        customer="测试客户",
        title="v0.8 执行闭环",
        data_level=data_level,
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-08",
        sow_ref="SOW-08",
        client_dri="dri@client.local",
        compliance_path="脱敏离线",
    )
    if with_ard:
        writer.create_ard(
            data_dir,
            eid,
            problem="执行与评测闭环脱节",
            scope="能力包 + 真派单 + 版本化 EvalRun",
            non_goals=["不接真实生产客户数据"],
            acceptance=[
                {"ac_id": "AC-1", "statement": "核心产物符合确定性断言", "verification": "eval-run"},
                {"ac_id": "AC-2", "statement": "回归变更可自动阻断", "verification": "eval-run"},
            ],
        )
        writer.lock_ard(data_dir, eid)


# ---------------------------------------------------------------- 1. D-023 岗位能力包与只读知识挂载


def test_capability_packs_five_roles_readonly_guard_and_superbrain_mount(tmp_path: Path) -> None:
    listing = capability_packs.list_capability_packs(include_knowledge=False)
    assert listing["count"] == 5
    roles = [p["role"] for p in listing["packs"]]
    assert roles == ["fde_lead", "discovery_ard", "builder", "independent_reviewer", "ops_handover"]
    for pk in listing["packs"]:
        assert len(pk["pack_sha256"]) == 64
        assert pk["allowed_tools"] and pk["forbidden_actions"]

    # independent_reviewer 严禁写任务
    with pytest.raises(capability_packs.CapabilityPackError) as exc_write:
        capability_packs.validate_role_dispatch("independent_reviewer", requested_write=True)
    assert exc_write.value.code == "role_readonly_violation"

    with pytest.raises(capability_packs.CapabilityPackError) as exc_code:
        capability_packs.validate_role_dispatch("independent_reviewer", task_type="code")
    assert exc_code.value.code == "role_readonly_violation"

    # 允许只读任务
    guard = capability_packs.validate_role_dispatch("independent_reviewer", task_type="review")
    assert guard["readonly_only"] is True
    assert guard["requires_cross_family_review"] is True

    # 只读挂载 SuperBrain：只写指针不复制正文、过滤过期文档、不改写原 vault
    vault_root = tmp_path / "vault"
    src_doc = _seed_mock_superbrain(vault_root)
    before_bytes = src_doc.read_bytes()

    ws = tmp_path / "isolated_ws"
    ws.mkdir()
    mounted = capability_packs.mount_role_pack(ws, "independent_reviewer", superbrain_root=vault_root)
    assert mounted["mounted_knowledge_count"] == 1
    assert mounted["mounted_entry_ids"] == ["gov.review.v1"]
    assert src_doc.read_bytes() == before_bytes  # vault 纹丝未动

    pack_json = Path(mounted["pack_path"]).read_text(encoding="utf-8")
    assert "绝密内部知识正文_DO_NOT_COPY" not in pack_json
    pointer_manifest = ws / ".bandi" / "knowledge" / "manifest.json"
    assert pointer_manifest.is_file()
    for pfile in (ws / ".bandi" / "knowledge").rglob("*"):
        if pfile.is_file():
            assert "绝密内部知识正文_DO_NOT_COPY" not in pfile.read_text(encoding="utf-8")

    # 离线 / 缺失 SuperBrain 目录时优雅降级为 unavailable（不报错）
    offline = capability_packs.resolve_capability_pack(
        "builder",
        superbrain_root=tmp_path / "missing_vault",
        include_knowledge=True,
    )
    assert offline["knowledge_status"] == "unavailable"
    assert offline["knowledge_pointers"] == []


# ---------------------------------------------------------------- 2. D-001/D-003/D-022 路由真派单接线


def test_dispatch_bridge_and_console_post_dispatch_enforcement(tmp_path: Path) -> None:
    # A) Draft 态 Engagement 严禁派单
    writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="eng-draft", customer="草稿客户", title="未激活", data_level="L1",
    )
    with pytest.raises(dispatch_bridge.DispatchBridgeError) as exc_draft:
        dispatch_bridge.resolve_fde_dispatch(tmp_path, engagement_id="eng-draft", fde_role="builder")
    assert exc_draft.value.code == "draft_engagement_dispatch_forbidden"

    # B) 激活态 L3 与 L1 Engagement
    _create_active_engagement(tmp_path, eid="eng-l3", data_level="L3")
    _create_active_engagement(tmp_path, eid="eng-l1", data_level="L1")

    lead = team_auth.create_operator(
        tmp_path, operator_id="lead-1", email="lead@corp.local", name="Lead", role="fde_lead",
    )
    headers = {"X-Console-Token": lead["token"]}

    app = console_server.ConsoleApp(
        data_dir=tmp_path,
        require_read_auth=True,
        job_worker_factory=lambda _profile: (lambda _prompt: {"success": True, "reason_kind": "ok", "text": "done"}),
        workspace_fn=lambda _job: None,
    )
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 1) GET /api/fde/capability-packs
        st, packs_res = _http_call(base, "GET", "/api/fde/capability-packs", headers=headers)
        assert st == 200 and packs_res["count"] == 5

        # 2) Draft 态调用真实 POST /api/dispatch → 403 draft_engagement_dispatch_forbidden
        st, res = _http_call(
            base, "POST", "/api/dispatch", headers=headers,
            body={"engagement_id": "eng-draft", "fde_role": "builder", "prompt": "偷跑任务"},
        )
        assert st == 403 and res["error"]["code"] == "draft_engagement_dispatch_forbidden"

        # 3) 遗留旧路径：L3 项目不带 fde_role（默认云端/未指定执行器）→ 依然 403 data_level_blocked
        st, res = _http_call(
            base, "POST", "/api/dispatch", headers=headers,
            body={"engagement_id": "eng-l3", "prompt": "旧云端派单"},
        )
        assert st == 403 and res["error"]["code"] == "data_level_blocked"

        # 4) L3 激活态 + fde_role="builder" → 自动选本地隔离 worker:local-qwen-airgap 并真实入队 202
        st, res = _http_call(
            base, "POST", "/api/dispatch", headers=headers,
            body={
                "engagement_id": "eng-l3",
                "fde_role": "builder",
                "task_type": "code",
                "prompt": "L3 本地构建任务",
            },
        )
        assert st == 202
        assert res["fde_dispatch"]["selected_agent_id"] == "local-qwen-airgap"
        assert res["fde_dispatch"]["executor"] == "worker:local-qwen-airgap"
        assert res["fde_dispatch"]["deployment"] == "local"
        assert res["fde_dispatch"]["effective_data_level"] == "L3"
        assert dispatch_bridge.is_local_executor(res["fde_dispatch"]["executor"])

        # 5) L3 + independent_reviewer + builder_model_family="local_qwen" → 跨家族命中 local-deepseek-reviewer
        st, res = _http_call(
            base, "POST", "/api/dispatch", headers=headers,
            body={
                "engagement_id": "eng-l3",
                "fde_role": "independent_reviewer",
                "task_type": "review",
                "builder_model_family": "local_qwen",
                "prompt": "L3 跨家族独立评审",
            },
        )
        assert st == 202
        assert res["fde_dispatch"]["selected_agent_id"] == "local-deepseek-reviewer"
        assert res["fde_dispatch"]["model_family"] == "local_deepseek"

        # 6) 尝试 pin 同家族给 independent_reviewer → 409 same_family_review_forbidden
        st, res = _http_call(
            base, "POST", "/api/dispatch", headers=headers,
            body={
                "engagement_id": "eng-l3",
                "fde_role": "independent_reviewer",
                "task_type": "review",
                "builder_model_family": "local_qwen",
                "pinned_agent_id": "local-qwen-airgap",
                "prompt": "试图同家族自审",
            },
        )
        assert st == 409 and res["error"]["code"] == "same_family_review_forbidden"

        # 7) independent_reviewer 派发写任务（task_type=code）→ 403 role_readonly_violation
        st, res = _http_call(
            base, "POST", "/api/dispatch", headers=headers,
            body={
                "engagement_id": "eng-l3",
                "fde_role": "independent_reviewer",
                "task_type": "code",
                "prompt": "越权让评审写代码",
            },
        )
        assert st == 403 and res["error"]["code"] == "role_readonly_violation"

        # 8) scoped 操作员尝试越界派单 → 403 engagement_scope_forbidden
        scoped = team_auth.create_operator(
            tmp_path,
            operator_id="fde-only-l1",
            email="only-l1@corp.local",
            name="仅L1",
            role="fde",
            engagement_scopes=["eng-l1"],
        )
        st, res = _http_call(
            base, "POST", "/api/dispatch",
            headers={"X-Console-Token": scoped["token"]},
            body={"engagement_id": "eng-l3", "fde_role": "builder", "prompt": "越界派单"},
        )
        assert st == 403 and res["error"]["code"] == "engagement_scope_forbidden"

        # 9) POST /api/fde/engagements/eng-l1/dispatch-plan → L1 允许云端执行器
        st, plan_res = _http_call(
            base, "POST", "/api/fde/engagements/eng-l1/dispatch-plan", headers=headers,
            body={"fde_role": "builder", "task_type": "code"},
        )
        assert st == 200
        assert plan_res["dispatch_plan"]["effective_data_level"] == "L1"
        assert plan_res["dispatch_plan"]["selected_agent"]["agent_id"] == "claude-opus"
        assert plan_res["dispatch_plan"]["executor"] == "claude:claude-opus-5-5"

        # 10) _execution_data_level_blocker：本地隔离放行、云端仍拦截
        assert app._execution_data_level_blocker(
            {"engagement_id": "eng-l3", "executor": "worker:local-qwen-airgap", "selected_deployment": "local"}
        ) == ""
        assert app._execution_data_level_blocker(
            {"engagement_id": "eng-l3", "executor": "claude:claude-opus-5-5", "selected_deployment": "cloud"}
        ) != ""
    finally:
        httpd.shutdown()
        httpd.server_close()
        if app.job_runner is not None and hasattr(app.job_runner, "stop"):
            app.job_runner.stop(timeout=3.0)


# ---------------------------------------------------------------- 3. 版本化 EvalRun 账本、证据链、员工晋级与红队


def test_eval_run_evidence_regression_tamper_and_agent_promotion(tmp_path: Path) -> None:
    _create_active_engagement(tmp_path, eid="eng-eval", data_level="L2")
    ws = tmp_path / "ws_eval"
    ws.mkdir()
    (ws / "report.txt").write_text("bandi_ok\nmetrics=99\n", encoding="utf-8")
    (ws / "meta.json").write_text(json.dumps({"ready": True}), encoding="utf-8")

    # 注册一名待晋级的 candidate 员工
    agent_routing.register_agent_card(
        tmp_path,
        agent_id="cand-local-01",
        display_name="本地候选构建员",
        model_family="local_llama",
        deployment="local",
        max_data_level="L3",
        capabilities=["builder"],
        executor_ref="worker:local-llama-01",
    )

    cases_pass = [
        {
            "case_id": "c-file",
            "task_id": "t-eval-1",
            "assertions": [{"type": "file_contains", "path": "report.txt", "contains": "bandi_ok"}],
        },
        {
            "case_id": "c-hash",
            "task_id": "t-eval-2",
            "assertions": [
                {
                    "type": "file_sha256",
                    "path": "meta.json",
                    "sha256": hashlib.sha256((ws / "meta.json").read_bytes()).hexdigest(),
                }
            ],
        },
    ]

    # 1) 执行全通 EvalRun 并自动转内部 Evidence
    r1 = eval_evidence.execute_eval_run(
        tmp_path,
        "eng-eval",
        run_id="run-001",
        suite_name="core-delivery",
        suite_version="1.0.0",
        workspace=ws,
        cases=cases_pass,
        target_agent_id="cand-local-01",
        ac_ids=["AC-1"],
        actor="fde@corp.local",
        auto_record_evidence=True,
    )
    er1 = r1["eval_run"]
    assert er1["verdict"] == "PASS"
    assert er1["pass_rate"] == 1.0
    assert er1["failure_clusters"] == []
    assert er1["regression_diff"] is None

    # 校验磁盘真实字节 SHA-256
    run1_file = eval_evidence.eval_run_path(tmp_path, "eng-eval", "run-001")
    assert hashlib.sha256(run1_file.read_bytes()).hexdigest() == er1["artifact_sha256"]
    assert eval_evidence.verify_eval_run_artifact(tmp_path, "eng-eval", "run-001")["verified"] is True

    # 校验自动落盘的内部 Evidence（锚定 ard_version 与 ac_digests，默认 internal）
    ev = r1["evidence"]
    assert ev is not None
    assert ev["evidence_id"] == "ev-eval-run-001"
    assert ev["visibility"] == "internal"
    assert ev["sha256"] == er1["artifact_sha256"]
    assert ev["ard_version"] == 1
    assert "AC-1" in ev["ac_digests"]

    # 不可变保护：重复 run_id 必拒
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_dup:
        eval_evidence.execute_eval_run(
            tmp_path, "eng-eval", run_id="run-001", suite_name="core-delivery", workspace=ws, cases=cases_pass,
        )
    assert exc_dup.value.code == "already_exists"

    # 2) 制造回归（破坏 report.txt 内容）→ 检查 failure_clusters & regression_diff & 阻断自动转证据
    (ws / "report.txt").write_text("broken_output\n", encoding="utf-8")
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_fail_ev:
        eval_evidence.execute_eval_run(
            tmp_path,
            "eng-eval",
            run_id="run-002",
            suite_name="core-delivery",
            suite_version="1.0.1",
            workspace=ws,
            cases=cases_pass,
            target_agent_id="cand-local-01",
            ac_ids=["AC-1"],
            auto_record_evidence=True,
        )
    assert exc_fail_ev.value.code == "eval_not_passed"

    # 虽拒自动转证据，但 run-002 不可变账本已诚实留痕且检出回归
    summary = eval_evidence.summarize_eval_runs(tmp_path, "eng-eval")
    assert summary["run_count"] == 2
    assert summary["regression_detected"] is True
    latest = summary["latest_run"]
    assert latest["run_id"] == "run-002"
    assert latest["pass_rate"] == 0.5
    assert latest["regression_diff"]["baseline_run_id"] == "run-001"
    assert latest["regression_diff"]["newly_failed_cases"] == ["c-file"]
    assert latest["regression_diff"]["pass_rate_delta"] == -0.5
    assert latest["failure_clusters"][0]["reason_type"] == "file_contains"
    assert latest["failure_clusters"][0]["case_ids"] == ["c-file"]

    # 回归批次禁止晋级员工
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_reg_promo:
        eval_evidence.promote_agent_with_eval_run(
            tmp_path,
            "eng-eval",
            "run-002",
            agent_id="cand-local-01",
            actor="lead@corp.local",
            reviewed_by="reviewer@corp.local",
        )
    assert exc_reg_promo.value.code == "eval_regression_detected"

    # 3) 员工晋级安全校验：禁自审 / 禁错配员工 / 独立复核成功 / 篡改产物必拒
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_self:
        eval_evidence.promote_agent_with_eval_run(
            tmp_path,
            "eng-eval",
            "run-001",
            agent_id="cand-local-01",
            actor="lead@corp.local",
            reviewed_by="lead@corp.local",
        )
    assert exc_self.value.code == "self_review_forbidden"

    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_mis:
        eval_evidence.promote_agent_with_eval_run(
            tmp_path,
            "eng-eval",
            "run-001",
            agent_id="antigravity-candidate",
            actor="lead@corp.local",
            reviewed_by="reviewer@corp.local",
        )
    assert exc_mis.value.code == "agent_mismatch"

    promoted = eval_evidence.promote_agent_with_eval_run(
        tmp_path,
        "eng-eval",
        "run-001",
        agent_id="cand-local-01",
        actor="lead@corp.local",
        reviewed_by="reviewer@corp.local",
        reason="v0.8 实测验真晋级",
    )
    assert promoted["agent"]["status"] == "verified"
    assert promoted["artifact_sha256"] == er1["artifact_sha256"]

    # 篡改磁盘上 run-001.json 一个字节 → verify 立即报 integrity_error
    run1_file.write_bytes(run1_file.read_bytes() + b" ")
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_tamper:
        eval_evidence.verify_eval_run_artifact(tmp_path, "eng-eval", "run-001")
    assert exc_tamper.value.code == "integrity_error"


def test_http_eval_runs_workspace_jail_and_rbac_and_runner_path_hardening(tmp_path: Path) -> None:
    # A) v2/eval/runner.py 路径逃逸红队：冒号与兄弟前缀目录逃逸均返回 UNKNOWN
    ws = tmp_path / "ws"
    ws.mkdir()
    sibling = tmp_path / "ws_evil"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("SECRET", encoding="utf-8")

    for bad_rel in ("../ws_evil/secret.txt", "C:evil.txt", "C:/Windows/win.ini"):
        case = eval_runner.EvalCase(
            case_id="c-escape",
            task_id="t-escape",
            assertions=(eval_runner.Assertion(type="file_exists", path=bad_rel),),
        )
        res = eval_runner.run_case(case, ws)
        assert res.verdict == "UNKNOWN"

    # B) HTTP 入口工作区囚禁 + 权限隔离
    _create_active_engagement(tmp_path, eid="eng-http-eval", data_level="L2")
    eng_dir = store.engagement_dir(tmp_path, "eng-http-eval")
    sub_ws = eng_dir / "artifacts"
    sub_ws.mkdir(parents=True, exist_ok=True)
    (sub_ws / "ok.txt").write_text("pass-marker", encoding="utf-8")

    agent_routing.register_agent_card(
        tmp_path,
        agent_id="cand-http-01",
        display_name="HTTP候选员",
        model_family="local_gemma",
        deployment="local",
        max_data_level="L2",
        capabilities=["builder"],
        executor_ref="worker:local-gemma-01",
    )

    fde_op = team_auth.create_operator(
        tmp_path, operator_id="fde-1", email="fde@corp.local", name="FDE", role="fde",
    )
    lead_op = team_auth.create_operator(
        tmp_path, operator_id="lead-1", email="lead@corp.local", name="Lead", role="fde_lead",
    )

    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 路径逃逸 → 400 invalid_workspace
        for bad_sub in ("../escape", "C:\\Windows", "/etc"):
            st, res = _http_call(
                base, "POST", "/api/fde/engagements/eng-http-eval/eval-runs",
                headers={"X-Console-Token": fde_op["token"]},
                body={
                    "run_id": "bad-ws",
                    "suite_name": "s",
                    "workspace_subdir": bad_sub,
                    "cases": [{"case_id": "c1", "title": "t", "assertions": [{"type": "file_exists", "path": "ok.txt"}]}],
                },
            )
            assert st == 400 and res["error"]["code"] == "invalid_workspace"

        # 合法相对子目录执行 EvalRun → 201
        st, created = _http_call(
            base, "POST", "/api/fde/engagements/eng-http-eval/eval-runs",
            headers={"X-Console-Token": fde_op["token"]},
            body={
                "run_id": "http-run-1",
                "suite_name": "http-suite",
                "workspace_subdir": "artifacts",
                "target_agent_id": "cand-http-01",
                "ac_ids": ["AC-1"],
                "auto_record_evidence": True,
                "cases": [
                    {
                        "case_id": "c1",
                        "task_id": "t-http-1",
                        "assertions": [{"type": "file_contains", "path": "ok.txt", "contains": "pass-marker"}],
                    }
                ],
            },
        )
        assert st == 201
        assert created["eval_run"]["verdict"] == "PASS"

        # GET /api/fde/engagements/eng-http-eval/eval-runs
        st, listed = _http_call(
            base, "GET", "/api/fde/engagements/eng-http-eval/eval-runs",
            headers={"X-Console-Token": fde_op["token"]},
        )
        assert st == 200 and listed["eval_summary"]["run_count"] == 1

        # 普通 fde 调用 promote-agent → 403 forbidden
        st, denied = _http_call(
            base, "POST", "/api/fde/engagements/eng-http-eval/eval-runs/http-run-1/promote-agent",
            headers={"X-Console-Token": fde_op["token"]},
            body={"agent_id": "cand-http-01", "reviewed_by": "reviewer@corp.local"},
        )
        assert st == 403 and denied["error"]["code"] == "forbidden"

        # fde_lead 调用 promote-agent → 200 verified
        st, ok = _http_call(
            base, "POST", "/api/fde/engagements/eng-http-eval/eval-runs/http-run-1/promote-agent",
            headers={"X-Console-Token": lead_op["token"]},
            body={"agent_id": "cand-http-01", "reviewed_by": "reviewer@corp.local"},
        )
        assert st == 200 and ok["agent"]["status"] == "verified"

        # GET /api/fde/system/security-status 应指向当前有效契约
        st, sec = _http_call(
            base, "GET", "/api/fde/system/security-status",
            headers={"X-Console-Token": lead_op["token"]},
        )
        assert st == 200 and sec["contract_schema"]["version"] in ("v0.8", "v0.9", "v1.0") and sec["contract_schema"]["present"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------- 4. CLI 端到端冒烟


def test_cli_v08_capability_packs_dispatch_plan_and_eval_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    _create_active_engagement(tmp_path, eid="eng-cli-v08", data_level="L3")
    ws = tmp_path / "cli_ws"
    ws.mkdir()
    (ws / "out.md").write_text("ready_cli\n", encoding="utf-8")
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(
        json.dumps(
            [{"case_id": "cli-c1", "task_id": "cli-t1", "assertions": [{"type": "file_contains", "path": "out.md", "contains": "ready_cli"}]}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    capsys.readouterr()
    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "capability-packs"]) == 0
    out_cp = json.loads(capsys.readouterr().out)
    assert out_cp["count"] == 5

    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "dispatch-plan", "eng-cli-v08", "--role", "builder"]) == 0
    out_dp = json.loads(capsys.readouterr().out)
    assert out_dp["dispatch_plan"]["executor"] == "worker:local-qwen-airgap"

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "agent-register",
        "--id", "cand-cli", "--name", "CLI候选", "--family", "local_cli",
        "--deployment", "local", "--max-data-level", "L3", "--capability", "builder",
        "--executor-ref", "worker:local-cli-01",
    ]) == 0
    capsys.readouterr()

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "eval-run", "eng-cli-v08",
        "--run-id", "cli-run-1", "--suite", "cli-smoke",
        "--cases", str(cases_file), "--workspace", str(ws),
        "--target-agent", "cand-cli", "--ac", "AC-1", "--record-evidence",
    ]) == 0
    out_er = json.loads(capsys.readouterr().out)
    assert out_er["eval_run"]["verdict"] == "PASS"
    assert out_er["evidence"]["evidence_id"] == "ev-eval-cli-run-1"

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "eval-promote-agent", "eng-cli-v08", "cli-run-1",
        "--agent-id", "cand-cli", "--actor", "lead@corp.local", "--reviewed-by", "reviewer@corp.local",
    ]) == 0
    out_ep = json.loads(capsys.readouterr().out)
    assert out_ep["agent"]["status"] == "verified"

    # EngagementDetail 同步暴露 eval_summary
    detail = fde_api.engagement_detail(tmp_path, "eng-cli-v08")
    assert detail["eval_summary"]["run_count"] == 1
    assert detail["eval_summary"]["latest_run"]["run_id"] == "cli-run-1"
