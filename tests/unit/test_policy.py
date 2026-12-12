from v2.console import policy


def test_auto_accept_requires_explicit_opt_in() -> None:
    # 客户交付默认关闭：未显式勾选 ⇒ 即使 test/report PASS 也不自动签。
    assert not policy.should_auto_accept({"task_type": "test"}, {"verdict": "PASS"})
    assert not policy.should_auto_accept({"task_type": "report"}, {"verdict": "PASS"})
    assert policy.should_auto_accept(
        {"task_type": "test", "auto_accept": True}, {"verdict": "PASS"}
    )
    assert policy.should_auto_accept(
        {"task_type": "report", "auto_accept": True}, {"verdict": "PASS"}
    )
    assert not policy.should_auto_accept(
        {"task_type": "implement", "auto_accept": True}, {"verdict": "PASS"}
    )
    assert not policy.should_auto_accept(
        {"task_type": "test", "auto_accept": True}, {"verdict": "FAIL"}
    )


def test_data_level_gate_blocks_fde_unclassified_and_l2_l3() -> None:
    assert policy.cloud_dispatch_blocker({"engagement_id": "e1"}) != ""
    assert policy.cloud_dispatch_blocker({"engagement_id": "e1", "data_level": "L1"}) == ""
    assert policy.cloud_dispatch_blocker({"engagement_id": "e1", "data_level": "L2"}) != ""
    assert policy.cloud_dispatch_blocker({"engagement_id": "e1", "data_level": "L3"}) != ""
    # 旧内部任务（无 engagement_id / 无分级）兼容，不声称 fail-closed。
    assert policy.cloud_dispatch_blocker({}) == ""


def test_high_risk_requires_approval() -> None:
    assert policy.requires_approval({"risk": "high"})
    assert not policy.requires_approval({"risk": "low"})


def test_policy_values_match_owner_decision() -> None:
    assert policy.DEFAULT_SLA_HOURS == 24
    assert policy.MAX_TASK_TOKENS == 500_000
    assert policy.MAX_TASK_COST_USD == 5.0


def test_orca_dispatch_blocks_unapproved_high_risk() -> None:
    blocker = policy.orca_dispatch_blocker(
        {"status": "todo", "risk": "high", "approved": False}
    )
    assert "批准" in blocker


def test_orca_dispatch_allows_approved_high_risk() -> None:
    assert policy.orca_dispatch_blocker(
        {"status": "todo", "risk": "high", "approved": True}
    ) == ""


def test_orca_dispatch_blocks_run_id_and_terminal() -> None:
    assert policy.orca_dispatch_blocker(
        {"status": "todo", "run_id": "workspace-1"}
    )
    assert "done" in policy.orca_dispatch_blocker({"status": "done"})
