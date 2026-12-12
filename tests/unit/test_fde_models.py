"""FDE v0.1 五对象：schema 与 file-first store 的最小测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models  # noqa: E402
from v2.fde import store  # noqa: E402


def _engagement() -> models.Engagement:
    return models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="索引优化"
    )


def _ard() -> models.ARD:
    return models.ARD(
        engagement_id="e1",
        version=1,
        problem="慢查询",
        scope="只读诊断",
        non_goals=("不改生产库",),
        acceptance=(
            models.AcceptanceCriterion(
                ac_id="AC-1", statement="给出慢查询归因", verification="DBA 复核"
            ),
        ),
    )


def test_engagement_requires_valid_ids_and_level() -> None:
    assert _engagement().data_level == "L3"
    with pytest.raises(ValueError):
        models.Engagement(tenant_id="", engagement_id="e", customer="c", title="t")
    with pytest.raises(ValueError):
        models.Engagement(tenant_id="t", engagement_id="e", customer="c", title="t", data_level="L4")


def test_ard_requires_unique_acceptance_ids() -> None:
    ac = models.AcceptanceCriterion(ac_id="AC-1", statement="s", verification="v")
    with pytest.raises(ValueError):
        models.ARD(
            engagement_id="e", version=1, problem="p", scope="s", non_goals=(),
            acceptance=(ac, ac),
        )


def test_signed_packet_requires_evidence_and_signoff() -> None:
    with pytest.raises(ValueError):
        models.GoLivePacket(engagement_id="e", status="signed")
    packet = models.GoLivePacket(
        engagement_id="e", status="signed", evidence_ids=("ev1",),
        signoffs=({"by": "DRI", "at": "2026-12-12"},),
    )
    assert packet.status == "signed"


def test_file_first_roundtrip(tmp_path: Path) -> None:
    engagement = _engagement()
    store.save_engagement(tmp_path, engagement)
    assert store.load_engagement(tmp_path, "e1") == engagement

    ard = _ard()
    store.save_ard(tmp_path, ard)
    loaded_ard = store.load_ard(tmp_path, "e1", 1)
    assert loaded_ard.acceptance[0].ac_id == "AC-1"

    evidence = models.Evidence(
        evidence_id="ev1", engagement_id="e1", ac_ids=("AC-1",),
        kind="explain", ref="explain/q1.txt", sha256="a" * 64,
    )
    store.save_evidence(tmp_path, evidence)
    assert store.load_evidence(tmp_path, "e1", "ev1").valid is True

    packet = models.GoLivePacket(
        engagement_id="e1", status="signed", evidence_ids=("ev1",),
        signoffs=({"by": "DRI", "at": "2026-12-12"},),
    )
    store.save_packet(tmp_path, packet)
    assert store.load_packet(tmp_path, "e1").status == "signed"
