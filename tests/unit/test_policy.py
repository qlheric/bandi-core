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


# ── TASK-074：Engagement 权威等级合成（只紧不松）──


def test_effective_level_engagement_strict_beats_task_loose() -> None:
    # Engagement L3 + 任务声称 L1 ⇒ 仍是 L3（任务不能降级）
    assert policy.effective_data_level("L3", "L1") == "L3"
    assert policy.effective_data_level("L3", "L2") == "L3"
    assert policy.effective_data_level("L2", "L1") == "L2"


def test_effective_level_task_can_only_tighten() -> None:
    # Engagement L1 + 任务 L3 ⇒ L3（任务可以更严）
    assert policy.effective_data_level("L1", "L3") == "L3"
    assert policy.effective_data_level("L1", "L2") == "L2"
    assert policy.effective_data_level("L1", "L1") == "L1"


def test_effective_level_empty_task_uses_engagement() -> None:
    assert policy.effective_data_level("L1") == "L1"
    assert policy.effective_data_level("L1", "") == "L1"
    assert policy.effective_data_level("L2", None) == "L2"
    # 大小写/首尾空白按现有口径规整
    assert policy.effective_data_level(" l1 ", "  ") == "L1"
    assert policy.effective_data_level("l1", " l2 ") == "L2"


def test_effective_level_unknown_task_level_is_l3() -> None:
    assert policy.effective_data_level("L1", "L0") == "L3"
    assert policy.effective_data_level("L1", "public") == "L3"


def test_effective_level_missing_or_invalid_engagement_is_l3() -> None:
    # Engagement 等级缺失/非法 ⇒ fail-closed L3，任务写 L1 也救不回来
    assert policy.effective_data_level("", "L1") == "L3"
    assert policy.effective_data_level(None, "L1") == "L3"
    assert policy.effective_data_level("L9", "L1") == "L3"
    assert policy.effective_data_level("L9") == "L3"


def test_effective_level_feeds_cloud_gate() -> None:
    # 合成结果喂给云派单闸：只有 L1 能过
    for eng, task, ok in [
        ("L1", "", True), ("L1", "L1", True), ("L3", "L1", False),
        ("L2", "L1", False), ("L1", "L3", False), ("", "L1", False),
    ]:
        level = policy.effective_data_level(eng, task)
        blocker = policy.cloud_dispatch_blocker({"engagement_id": "e1", "data_level": level})
        assert (blocker == "") is ok, (eng, task, level, blocker)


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
