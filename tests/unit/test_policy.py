from v2.console import policy


def test_auto_accept_only_test_report_pass() -> None:
    assert policy.should_auto_accept({"task_type": "test"}, {"verdict": "PASS"})
    assert policy.should_auto_accept({"task_type": "report"}, {"verdict": "PASS"})
    assert not policy.should_auto_accept({"task_type": "implement"}, {"verdict": "PASS"})
    assert not policy.should_auto_accept({"task_type": "test"}, {"verdict": "FAIL"})


def test_high_risk_requires_approval() -> None:
    assert policy.requires_approval({"risk": "high"})
    assert not policy.requires_approval({"risk": "low"})


def test_policy_values_match_owner_decision() -> None:
    assert policy.DEFAULT_SLA_HOURS == 24
    assert policy.MAX_TASK_TOKENS == 500_000
    assert policy.MAX_TASK_COST_USD == 5.0
