"""v4.5.1 Phase 1 止血、减法、预算救援、原子批签与门禁诚实校准全量回归 + 阴性对照单测。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import re
import warnings

import pytest

from v2 import bandi_cli
from v2.console import policy as console_policy
from v2.fde import (
    ac_worker,
    ac_worker_review,
    egress_guard,
    harness_driver,
    http_app,
    local_executor,
    mcp_readonly_host,
    preflight,
    state_io,
    store as fde_store,
    writer as fde_writer,
)
from v2.portal import (
    approvals as portal_approvals,
    auth as portal_auth,
    snapshots as portal_snapshots,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_active_engagement(
    data_dir: Path,
    eid: str = "eng-v451",
    *,
    data_level: str = "L1",
    ac_count: int = 2,
) -> Path:
    """创建已激活且带已锁定 ARD 的最小交付项目，返回项目目录。"""
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-v451",
        engagement_id=eid,
        customer="Acme Corp",
        title="v451 Hemostasis Verification",
        data_level=data_level,
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-451",
        sow_ref="SOW-451",
        client_dri="dri@acme.com",
        compliance_path="private_local",
        actor="fde@test.local",
    )
    acceptance = [
        {
            "ac_id": f"AC-{i}",
            "statement": f"验收项 {i} 功能正常可验证",
            "verification": f"通过自动化与人工复核验证 AC-{i}",
            "owner": "fde@test.local",
        }
        for i in range(1, ac_count + 1)
    ]
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="需要可验证交付与原子批签",
        scope="v4.5.1 止血与批签验证范围",
        non_goals=["不改 vendor 五份只读契约"],
        acceptance=acceptance,
    )
    fde_writer.lock_ard(data_dir, eid)
    return fde_store.engagement_dir(data_dir, eid)


class _DummyHttpResp:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._raw if n < 0 else self._raw[:n]

    def __enter__(self) -> "_DummyHttpResp":
        return self

    def __exit__(self, *args) -> None:
        return None


# ── 1. 正交单义出口环境变量 + 旧变量弃用告警 ─────────────────────────


def test_orthogonal_egress_env_flags_and_legacy_deprecation(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-l1", data_level="L1")
    egress_guard.save_egress_policy(
        tmp_path,
        "eng-l1",
        code_egress_policy="approved_cloud_l1_only",
        actor="lead@test.local",
        actor_role="fde_lead",
        note="L1 cloud test",
    )

    # 新单义开关互不冲突：REQUIRE_LOCAL_ONLY_STRICT=1 令 preflight 通过，
    # 同时 ALLOW_APPROVED_CLOUD_L1=1 在已授权 L1 上按项目持久化策略放行
    env_both = {
        egress_guard.ALLOW_APPROVED_CLOUD_L1_ENV: "1",
        egress_guard.REQUIRE_LOCAL_ONLY_STRICT_ENV: "1",
    }
    assert console_policy.is_strict_cloud_policy_enabled(env_both) is True
    chk = preflight._check_cloud_data_level_policy(True, env=env_both)
    assert chk["status"] == "pass"
    res_allow = egress_guard.enforce_egress(
        tmp_path,
        "eng-l1",
        channel="external_llm",
        env=env_both,
    )
    assert res_allow["allowed"] is True

    # 显式关闭 ALLOW_APPROVED_CLOUD_L1=0 时即使项目策略为 approved_cloud_l1_only 也强制阻断
    env_deny = {
        egress_guard.ALLOW_APPROVED_CLOUD_L1_ENV: "0",
        egress_guard.REQUIRE_LOCAL_ONLY_STRICT_ENV: "1",
    }
    with pytest.raises(egress_guard.EgressGuardError) as exc_info:
        egress_guard.enforce_egress(tmp_path, "eng-l1", channel="external_llm", env=env_deny)
    assert exc_info.value.code == "egress_policy_blocked"

    # 旧变量兼容触发 DeprecationWarning
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert console_policy.is_strict_cloud_policy_enabled({"BANDI_STRICT_CLOUD_DATA_LEVEL": "1"}) is True
        assert any(issubclass(w.category, DeprecationWarning) for w in caught)


# ── 2. ac_worker 同步路径严禁绕过 egress_guard ───────────────────────


def test_sync_ac_worker_cannot_bypass_egress_guard(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-strict", data_level="L1")
    egress_guard.save_egress_policy(
        tmp_path,
        "eng-strict",
        code_egress_policy="strict_local_only",
        actor="lead@test.local",
        actor_role="fde_lead",
        note="显式锁死本地只出网策略",
    )
    # 显式配置 strict_local_only 时，同步路径 external_cli_receipt 必须被拦截
    with pytest.raises(ac_worker.AcWorkerError) as exc_info:
        ac_worker.dispatch_ac_run(
            tmp_path,
            "eng-strict",
            ac_id="AC-1",
            mode="external_cli_receipt",
            actor="fde@test.local",
            external_receipt={
                "source_tool": "external-cli",
                "summary": "Attempt bypass",
                "artifact_sha256": "a" * 64,
            },
        )
    assert exc_info.value.code in ("egress_policy_blocked", "data_level_blocked")

    # 即使放宽为 approved_cloud_l1_only，只要环境变量 BANDI_ALLOW_APPROVED_CLOUD_L1=0 也必须阻断
    egress_guard.save_egress_policy(
        tmp_path,
        "eng-strict",
        code_egress_policy="approved_cloud_l1_only",
        actor="lead@test.local",
        actor_role="fde_lead",
        note="测试环境级覆盖",
    )
    with pytest.raises(ac_worker.AcWorkerError) as exc_env:
        ac_worker.dispatch_ac_run(
            tmp_path,
            "eng-strict",
            ac_id="AC-1",
            mode="external_cli_receipt",
            actor="fde@test.local",
            env={egress_guard.ALLOW_APPROVED_CLOUD_L1_ENV: "0"},
            external_receipt={
                "source_tool": "external-cli",
                "summary": "Attempt env bypass",
                "artifact_sha256": "a" * 64,
            },
        )
    assert exc_env.value.code in ("egress_policy_blocked", "data_level_blocked")


# ── 3. 真盲审：剔除构建者身份、分块 diff、三档诚实分级 ───────────────


def test_true_blind_review_tiers_and_prompt_isolation(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-rev", data_level="L2")
    ws = fde_store.engagement_dir(tmp_path, "eng-rev")
    # 跑一个确定性本地 AC Run（无 LLM，生成产物文件）
    dispatched = ac_worker.dispatch_ac_run(
        tmp_path,
        "eng-rev",
        ac_id="AC-1",
        mode="deterministic_workspace_check",
        workspace=ws,
        actor="builder@test.local",
    )
    run_id = dispatched["ac_run"]["run_id"]
    builder_agent = str(dispatched["ac_run"].get("builder_agent_id") or "")
    # 写入超长产物（> 5000 字符，尾部含特征标记），验证分块盲审不会机械截断丢失尾部
    art_rel = dispatched["ac_run"]["artifact_ref"]
    art_path = ws / art_rel
    long_tail_marker = "TAIL_DEFECT_SENTINEL_451"
    big_content = "# 产物正文\n" + ("A" * 5000) + f"\n尾部关键缺陷：{long_tail_marker}\n"
    art_path.write_text(big_content, encoding="utf-8")
    # 更新 record 的 artifact_sha256 + execution_sha256 保持完整性校验通过
    run_file = ac_worker._run_path(tmp_path, "eng-rev", run_id)
    rec = json.loads(run_file.read_text(encoding="utf-8"))
    import hashlib

    rec["artifact_sha256"] = hashlib.sha256(art_path.read_bytes()).hexdigest()
    rec["execution_sha256"] = ac_worker._canonical_sha256(ac_worker._execution_core(rec))
    run_file.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    # (A) 零 LLM 确定性结构核查：严禁宣称 cross_family_verified=True
    res_struct = ac_worker_review.run_cross_family_ai_review(
        tmp_path,
        "eng-rev",
        run_id,
        actor="reviewer@test.local",
        env={},
    )
    ai_struct = res_struct["ai_review"]
    assert ai_struct["review_verification_tier"] == "structural_only"
    assert ai_struct["cross_family_verified"] is False

    # (B) 真跨家族 LLM 盲审：验证提示词不含 builder_agent_id/builder_family，含尾部哨兵，且分级为 cross_family_llm_blind
    captured_prompts: list[str] = []

    def fake_opener(req, timeout=30):
        body = json.loads(req.data.decode("utf-8"))
        for msg in body.get("messages") or []:
            captured_prompts.append(str(msg.get("content") or ""))
        return _DummyHttpResp(
            {
                "model": "deepseek-r1-local",
                "choices": [{"message": {"content": "盲审发现尾部关键缺陷，已核验。"}}],
                "usage": {"total_tokens": 128},
            }
        )

    res_blind = ac_worker_review.run_cross_family_ai_review(
        tmp_path,
        "eng-rev",
        run_id,
        verifier_family_override="deepseek",
        actor="reviewer@test.local",
        env={
            local_executor.LOCAL_LLM_BASE_URL_ENV: "http://127.0.0.1:11434/v1",
            "BANDI_LOCAL_LLM_MODEL": "deepseek-r1-local",
        },
        opener=fake_opener,
    )
    ai_blind = res_blind["ai_review"]
    assert ai_blind["review_verification_tier"] == "cross_family_llm_blind"
    assert ai_blind["cross_family_verified"] is True
    combined_prompt = "\n".join(captured_prompts)
    if builder_agent:
        assert builder_agent not in combined_prompt
    assert "builder_family" not in combined_prompt.lower()
    assert long_tail_marker in combined_prompt


# ── 4. harness_driver 禁预填成功结论 & 全量收敛为可安装 bandi 子命令 ─


def test_harness_driver_never_prefills_pass_or_scripts_path() -> None:
    src = (REPO_ROOT / "v2" / "fde" / "harness_driver.py").read_text(encoding="utf-8")
    assert "scripts/fde_portal_admin.py" not in src
    assert "--verdict pass" not in src
    assert "--samples 100" not in src
    assert "--decision approved" not in src


# ── 5. mcp_readonly_host NameError 修复 + local_executor 参数实接线 ──


def test_mcp_docling_no_nameerror_and_local_chat_params(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _seed_active_engagement(tmp_path, "eng-bug", data_level="L2")
    sample_doc = ws / "spec.txt"
    sample_doc.write_text("业务规范示例文本", encoding="utf-8")

    # Stub docling_bridge.parse_document_readonly，验证传入 eng.engagement_id 不再触发 NameError
    seen_calls: list[dict] = []

    def fake_parse(path, *, data_level, data_dir, engagement_id):
        seen_calls.append({"engagement_id": engagement_id, "data_level": data_level})
        return {"parser_backend": "stub", "source_sha256": "b" * 64, "markdown": "ok", "pii_detected_kinds": []}

    monkeypatch.setattr(mcp_readonly_host.docling_bridge, "parse_document_readonly", fake_parse)
    out = mcp_readonly_host.run_readonly_tool(
        tmp_path,
        "eng-bug",
        "readonly_docling_parse",
        {"rel_path": "spec.txt"},
        workspace_root=ws,
        actor="fde@test.local",
    )
    assert out["verdict"] == "PASS"
    assert seen_calls and seen_calls[0]["engagement_id"] == "eng-bug"

    # local_executor.run_local_chat_completion 实接线 max_tokens 与 force_final_synthesis
    captured: list[dict] = []

    def fake_opener(req, timeout=30):
        captured.append(json.loads(req.data.decode("utf-8")))
        return _DummyHttpResp({"model": "local-m", "choices": [{"message": {"content": "结论输出"}}]})

    chat_res = local_executor.run_local_chat_completion(
        "请总结",
        cwd=ws,
        executor_or_profile="worker:local-qwen",
        max_tokens=512,
        force_final_synthesis=True,
        env={
            local_executor.LOCAL_LLM_BASE_URL_ENV: "http://127.0.0.1:11434/v1",
            "BANDI_LOCAL_LLM_MODEL": "local-m",
        },
        opener=fake_opener,
    )
    assert chat_res["success"] is True
    assert captured and captured[0].get("max_tokens") == 512
    assert "不再请求任何工具调用" in captured[0]["messages"][0]["content"]

    with pytest.raises(local_executor.LocalExecutorError):
        local_executor.run_local_chat_completion(
            "bad",
            cwd=ws,
            executor_or_profile="worker:local-qwen",
            max_tokens=0,
            env={
                local_executor.LOCAL_LLM_BASE_URL_ENV: "http://127.0.0.1:11434/v1",
                "BANDI_LOCAL_LLM_MODEL": "local-m",
            },
            opener=fake_opener,
        )


# ── 6. Release publish TOCTOU 锁 + Portal 单事务原子批签与全回滚 ────


def test_release_toctou_and_atomic_portal_batch_signoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from v2.portal import admin as portal_admin

    _seed_active_engagement(tmp_path, "eng-batch", data_level="L2", ac_count=2)
    preview = portal_admin.release_preview(tmp_path, "eng-batch")
    cand_sha = preview["candidate_sha256"]

    # (A) 错误 candidate sha256 必须拒发（SnapshotStale）
    with pytest.raises(portal_snapshots.SnapshotStale):
        portal_snapshots.publish_release(
            tmp_path,
            "eng-batch",
            published_by="fde@test.local",
            expected_candidate_sha256="0" * 64,
        )

    # 正确 candidate sha256 成功发布
    snap = portal_snapshots.publish_release(
        tmp_path,
        "eng-batch",
        published_by="fde@test.local",
        expected_candidate_sha256=cand_sha,
    )

    # (B) 原子批签负向校验：空列表 / 重复 AC / 缺 decision / 驳回无理由 / 过期 SHA / 缺诚实确认
    with pytest.raises(portal_approvals.ApprovalError) as e_empty:
        portal_approvals.approve_ac_batch(
            tmp_path,
            engagement_id="eng-batch",
            decisions=[],
            actor_email="boss@acme.com",
            actor_role="client_approver",
            expected_snapshot_sha256=snap.sha256,
        )
    assert e_empty.value.code == "invalid"

    with pytest.raises(portal_approvals.ApprovalError) as e_dup:
        portal_approvals.approve_ac_batch(
            tmp_path,
            engagement_id="eng-batch",
            decisions=[
                {"ac_id": "AC-1", "decision": "approved"},
                {"ac_id": "AC-1", "decision": "approved"},
            ],
            actor_email="boss@acme.com",
            actor_role="client_approver",
            expected_snapshot_sha256=snap.sha256,
            honesty_gaps_acknowledged=True,
        )
    assert e_dup.value.code == "invalid"

    with pytest.raises(portal_approvals.ApprovalError) as e_no_dec:
        portal_approvals.approve_ac_batch(
            tmp_path,
            engagement_id="eng-batch",
            decisions=[{"ac_id": "AC-1"}],
            actor_email="boss@acme.com",
            actor_role="client_approver",
            expected_snapshot_sha256=snap.sha256,
            honesty_gaps_acknowledged=True,
        )
    assert e_no_dec.value.code == "decision_invalid"

    with pytest.raises(portal_approvals.ApprovalError) as e_rej_empty:
        portal_approvals.approve_ac_batch(
            tmp_path,
            engagement_id="eng-batch",
            decisions=[{"ac_id": "AC-1", "decision": "rejected", "comment": "   "}],
            actor_email="boss@acme.com",
            actor_role="client_approver",
            expected_snapshot_sha256=snap.sha256,
        )
    assert e_rej_empty.value.code == "comment_required"

    with pytest.raises(portal_snapshots.SnapshotStale):
        portal_approvals.approve_ac_batch(
            tmp_path,
            engagement_id="eng-batch",
            decisions=[{"ac_id": "AC-1", "decision": "approved"}],
            actor_email="boss@acme.com",
            actor_role="client_approver",
            expected_snapshot_sha256="f" * 64,
            honesty_gaps_acknowledged=True,
        )

    # 无真实环境证据时 honesty_banner_required=True，未勾选 honesty_gaps_acknowledged 必须被拒（honesty_ack_required）
    with pytest.raises(portal_approvals.ApprovalError) as e_honesty:
        portal_approvals.approve_ac_batch(
            tmp_path,
            engagement_id="eng-batch",
            decisions=[{"ac_id": "AC-1", "decision": "approved"}],
            actor_email="boss@acme.com",
            actor_role="client_approver",
            expected_snapshot_sha256=snap.sha256,
            honesty_gaps_acknowledged=False,
        )
    assert e_honesty.value.code == "honesty_ack_required"

    # (C) 中途失败全回滚阴性对照：第 2 条写事件失败时，第 1 条已落盘记录必须彻底回滚！
    orig_save = portal_approvals._save_and_sync_event
    calls = {"n": 0}

    def flaky_save(dd: Path, rec: portal_approvals.ApprovalRecord) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise portal_approvals.ApprovalError("corrupt", "simulated mid-batch crash")
        orig_save(dd, rec)

    monkeypatch.setattr(portal_approvals, "_save_and_sync_event", flaky_save)
    with pytest.raises(portal_approvals.ApprovalError):
        portal_approvals.approve_ac_batch(
            tmp_path,
            engagement_id="eng-batch",
            decisions=[
                {"ac_id": "AC-1", "decision": "approved"},
                {"ac_id": "AC-2", "decision": "rejected", "comment": "需补真实环境压测"},
            ],
            actor_email="boss@acme.com",
            actor_role="client_approver",
            expected_snapshot_sha256=snap.sha256,
            honesty_gaps_acknowledged=True,
        )
    # 断言零半签认残留
    assert portal_approvals.list_approvals(tmp_path, "eng-batch", kind="ac") == []

    # (D) 恢复后全量原子批签成功，且重复提交幂等
    monkeypatch.setattr(portal_approvals, "_save_and_sync_event", orig_save)
    recs = portal_approvals.approve_ac_batch(
        tmp_path,
        engagement_id="eng-batch",
        decisions=[
            {"ac_id": "AC-1", "decision": "approved", "comment": "已验收"},
            {"ac_id": "AC-2", "decision": "rejected", "comment": "需补真实环境压测"},
        ],
        actor_email="boss@acme.com",
        actor_role="client_approver",
        expected_snapshot_sha256=snap.sha256,
        honesty_gaps_acknowledged=True,
    )
    assert len(recs) == 2
    assert {r.subject_id: r.decision for r in recs} == {"AC-1": "approved", "AC-2": "rejected"}
    recs_again = portal_approvals.approve_ac_batch(
        tmp_path,
        engagement_id="eng-batch",
        decisions=[
            {"ac_id": "AC-1", "decision": "approved", "comment": "已验收"},
            {"ac_id": "AC-2", "decision": "rejected", "comment": "需补真实环境压测"},
        ],
        actor_email="boss@acme.com",
        actor_role="client_approver",
        expected_snapshot_sha256=snap.sha256,
        honesty_gaps_acknowledged=True,
    )
    assert [r.approval_id for r in recs_again] == [r.approval_id for r in recs]


# ── 7. 持久化域数量守恒 & 零 importlib/字符串拼接绕过剧场 ─────────────


def test_state_registry_exact_and_no_r2_obfuscation_theater(tmp_path: Path) -> None:
    assert len(state_io.PERSISTENT_STATE_REGISTRY) == 64
    app = http_app.FdeApp(data_dir=tmp_path)
    assert not hasattr(app, "_dispatch_jobs")
    assert hasattr(app, "_dispatch_queue")

    for py_file in (REPO_ROOT / "v2").rglob("*.py"):
        if "__pycache__" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8", errors="replace")
        assert 'import_module("v2.console.audit")' not in text, str(py_file)
        assert '"append_" + "audit"' not in text, str(py_file)
        assert '"audit_" + "request_context"' not in text, str(py_file)


# ── 8. verify.py & audit_legacy_retirement.py 新守卫 + 阴性对照 ───────


def test_frozen_boundary_and_harness_caps_negative_controls(tmp_path: Path) -> None:
    import scripts.audit_legacy_retirement as retire_mod
    import scripts.verify as verify_mod

    # 真实仓全绿
    assert verify_mod.check_frozen_conformance_boundary(REPO_ROOT).ok
    assert verify_mod.check_harness_constitutional_caps(REPO_ROOT).ok
    guard = retire_mod.verify_retired_clean(REPO_ROOT)
    assert guard["ok"] is True
    assert guard["frozen_boundary_violations"] == []

    # 阴性对照 1：活跃目录 v2/fde 导入冻结契约参考包 v2.approval 必须判红
    bad_root = tmp_path / "repo_frozen"
    (bad_root / "v2" / "fde").mkdir(parents=True)
    (bad_root / "v2" / "fde" / "leak.py").write_text("import v2.approval\n", encoding="utf-8")
    res_frozen = verify_mod.check_frozen_conformance_boundary(bad_root)
    assert not res_frozen.ok
    assert "v2.approval" in res_frozen.detail
    retire_bad = retire_mod.verify_retired_clean(bad_root)
    assert retire_bad["ok"] is False
    assert retire_bad["frozen_boundary_violations"]

    # 阴性对照 2：v2/harness/ 超过 6 个工具原语或裸透传 os.environ 必须判红
    bad_harness = tmp_path / "repo_harness"
    (bad_harness / "v2" / "harness").mkdir(parents=True)
    (bad_harness / "v2" / "harness" / "core.py").write_text(
        "import os, subprocess\n"
        "HARNESS_TOOL_PRIMITIVES = ('a', 'b', 'c', 'd', 'e', 'f', 'g')\n"
        "def run():\n"
        "    subprocess.run(['echo', 'hi'], env=os.environ.copy())\n",
        encoding="utf-8",
    )
    res_cap = verify_mod.check_harness_constitutional_caps(bad_harness)
    assert not res_cap.ok
    assert "工具原语超限" in res_cap.detail
    assert "os.environ" in res_cap.detail


# ── 9. 前端 P0 静态守卫 + CLI 分组无内部研发工单号 ────────────────────


def test_frontend_p0_guards_and_clean_grouped_cli_help(capsys: pytest.CaptureFixture[str]) -> None:
    css = (REPO_ROOT / "fde-ui" / "src" / "styles.css").read_text(encoding="utf-8")
    for token in ("--accent:", "--surface:", "--surface-2:", "--border:", "--warn:", "--bad:"):
        assert token in css, f"missing CSS token {token}"

    batch_tsx = (REPO_ROOT / "fde-ui" / "src" / "components" / "AcBatchLauncher.tsx").read_text(encoding="utf-8")
    assert "batchAcIds.length === 0" in batch_tsx
    assert "selected.length > 0 ? selected : acIds" not in batch_tsx

    release_tsx = (REPO_ROOT / "fde-ui" / "src" / "components" / "ReleasePanel.tsx").read_text(encoding="utf-8")
    ui_api_ts = (REPO_ROOT / "fde-ui" / "src" / "api.ts").read_text(encoding="utf-8")
    assert "lockedCandidateSha" in release_tsx and "preview === null" in release_tsx
    assert "expected_candidate_sha256" in ui_api_ts

    portal_app = (REPO_ROOT / "fde-portal" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert ".catch(() => null)" not in portal_app
    assert "fetch_error" in portal_app
    assert "邀请链接无效/已过期，请联系 FDE 重发" not in portal_app
    assert len(portal_app.splitlines()) < 600

    # CLI 顶层 --help 分组清晰、无内部工单编号 D-xxx / B-xxx
    with pytest.raises(SystemExit) as exc_help:
        bandi_cli.main(["--help"])
    assert exc_help.value.code == 0
    help_text = capsys.readouterr().out
    assert "release" in help_text and "invite" in help_text and "evidence" in help_text
    assert not re.search(r"\b[DB]-\d{3}\b", help_text)
    assert "懒加载" not in help_text
