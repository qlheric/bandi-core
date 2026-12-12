"""Read-only FDE API projection tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api, models, store  # noqa: E402


def _seed(tmp_path: Path) -> None:
    store.save_engagement(tmp_path, models.Engagement(
        tenant_id="t", engagement_id="e1", customer="客户", title="试点", stage="design", data_level="L2",
    ))
    store.save_ard(tmp_path, models.ARD(
        engagement_id="e1", version=1, problem="p", scope="s", non_goals=(),
        acceptance=(models.AcceptanceCriterion("AC-1", "s", "v"),), status="locked",
    ))
    store.save_evidence(tmp_path, models.Evidence(
        evidence_id="ev1", engagement_id="e1", ac_ids=("AC-1",), kind="eval", ref="eval/1.json",
    ))


def test_list_and_detail_cover_acceptance(tmp_path: Path) -> None:
    _seed(tmp_path)
    items = api.list_engagements(tmp_path)
    assert len(items) == 1
    assert items[0]["ac_total"] == 1
    assert items[0]["ac_covered"] == 1
    detail = api.engagement_detail(tmp_path, "e1")
    assert detail["acceptance"][0]["covered"] is True
    assert detail["acceptance"][0]["evidence_ids"] == ["ev1"]


def test_missing_engagement_raises_key_error(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        api.engagement_detail(tmp_path, "nope")
