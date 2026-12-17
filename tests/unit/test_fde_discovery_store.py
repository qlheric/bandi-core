"""TASK-098：Discovery Brief 版本化文件存储 + CLI（check/save/show）测试。

仅本地合成数据与 tmp_path；无 DB、无网络。
"""
from __future__ import annotations

import copy
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import discovery as DIS  # noqa: E402
from v2.fde import models, store as fde_store  # noqa: E402
from scripts import fde_discovery as cli  # noqa: E402


# ---------------------------------------------------------------------------
# 构造辅助（合成数据，不含真实客户信息）
# ---------------------------------------------------------------------------


def _brief(version: int = 1, engagement_id: str = "e1") -> dict:
    return {
        "format_version": 1,
        "engagement_id": engagement_id,
        "version": version,
        "problem": {
            "statement": "索引诊断耗时过长",
            "target_user": "DBA",
            "task": "慢查询归因",
            "frequency": "每周",
            "consequence": "上线延迟",
        },
        "maps": {
            "stakeholders": [
                {"role": "business_owner", "name": "业务甲", "responsibility": "结果负责"},
                {"role": "real_user", "name": "使用乙", "responsibility": "实际使用"},
                {"role": "data_owner", "name": "数据丙", "responsibility": "数据解释"},
                {"role": "decision_maker", "name": "裁决丁", "responsibility": "最终裁决"},
            ],
            "process": {
                "steps": ["采集慢查询", "人工归因"],
                "exceptions": ["缺执行计划"],
                "pain_points": ["耗时"],
            },
            "systems_data": {
                "systems": [
                    {"name": "订单库", "interface": "只读账号", "owner": "平台组"},
                ],
                "data_sources": [
                    {
                        "name": "慢查询日志",
                        "authoritative": True,
                        "fields": ["sql", "duration"],
                        "quality": "较完整",
                        "access_owner": "平台组",
                        "update_mode": "每日同步",
                    },
                ],
            },
            "risk_permissions": {
                "data_level": "L2",
                "allowed_scope": "只读脱敏样本",
                "prohibited": ["写生产库"],
                "human_review": "DBA 复核",
                "rollback": "关闭只读账号",
            },
            "value_decision": {
                "metrics": [
                    {
                        "name": "归因耗时",
                        "baseline": "120min",
                        "target": "20min",
                        "source": "工单系统",
                        "window": "每周",
                        "decision_owner": "裁决丁",
                    },
                ],
                "decision_owner": "裁决丁",
                "continue_criteria": ["达到目标"],
                "stop_conditions": ["DBA 判定不可行"],
                "pause_conditions": [],
            },
        },
        "psf": {
            "specific": {
                "who": "DBA",
                "task": "慢查询归因",
                "frequency": "每周",
                "consequence": "上线延迟",
            },
            "valuable": {
                "time": "节省 100min/周",
                "quality": "",
                "revenue": "",
                "risk": "",
                "adoption": "",
            },
            "feasible": {
                "data": True,
                "technology": True,
                "system": True,
                "security": True,
                "people": True,
                "time": True,
            },
            "ai_fit": "suitable",
            "ai_fit_reason": "历史样本充足",
        },
    }


def _blocked_brief(version: int = 1) -> dict:
    """缺必需 role + 流程无步骤 + psf not_suitable 的阻塞 Brief。"""
    b = _brief(version)
    b["maps"]["stakeholders"] = [
        {"role": "business_owner", "name": "业务甲", "responsibility": "结果负责"},
    ]
    b["maps"]["process"]["steps"] = []
    b["psf"]["ai_fit"] = "not_suitable"
    return b


def _seed_engagement(tmp_path: Path, eid: str = "e1") -> Path:
    fde_store.save_engagement(
        tmp_path,
        models.Engagement(
            tenant_id="t",
            engagement_id=eid,
            customer="合成客户",
            title="Discovery 试点",
            stage="discovery",
            data_level="L2",
        ),
    )
    return fde_store.engagement_dir(tmp_path, eid)


def _disc_dir(tmp_path: Path, eid: str = "e1") -> Path:
    return fde_store.engagement_dir(tmp_path, eid) / "discovery"


def _snapshot(base: Path) -> dict[str, tuple[int, int, bytes]]:
    """文件集合 + (size, mtime_ns, bytes)，用于断言未写盘。"""
    snap: dict[str, tuple[int, int, bytes]] = {}
    if not base.exists():
        return snap
    for p in sorted(base.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            st = p.stat()
            snap[str(p)] = (st.st_size, st.st_mtime_ns, p.read_bytes())
    return snap


def _canonical(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def _write_json(path: Path, data) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# 1. 基本保存 / 加载 / 版本列表 / 最新版本
# ---------------------------------------------------------------------------


def test_save_brief_creates_brief_1_and_loads_canonical(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    brief = _brief()
    path = DIS.save_brief(tmp_path, brief)
    assert path == _disc_dir(tmp_path) / "brief-1.json"
    assert path.is_file()
    assert _canonical(json.loads(path.read_text(encoding="utf-8"))) == _canonical(brief)

    loaded = DIS.load_brief(tmp_path, "e1", 1)
    assert _canonical(loaded) == _canonical(brief)


def test_save_second_version_keeps_first(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    p1 = DIS.save_brief(tmp_path, _brief(1))
    bytes1 = p1.read_bytes()

    b2 = _brief(2)
    b2["problem"]["statement"] = "第二版问题陈述"
    p2 = DIS.save_brief(tmp_path, b2)

    assert p1.name == "brief-1.json" and p2.name == "brief-2.json"
    assert p1.read_bytes() == bytes1  # 旧版本原样保留
    assert sorted(p.name for p in _disc_dir(tmp_path).iterdir()) == [
        "brief-1.json",
        "brief-2.json",
    ]
    assert DIS.load_brief(tmp_path, "e1", 1)["problem"]["statement"] == "索引诊断耗时过长"
    assert DIS.load_brief(tmp_path, "e1", 2)["problem"]["statement"] == "第二版问题陈述"


def test_list_brief_versions_sorted_ignores_unrelated(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    DIS.save_brief(tmp_path, _brief(1))
    DIS.save_brief(tmp_path, _brief(3))
    DIS.save_brief(tmp_path, _brief(2))
    d = _disc_dir(tmp_path)
    # 无关文件/坏文件名/子目录
    (d / "notes.txt").write_text("hello", encoding="utf-8")
    (d / "brief-0.json").write_text("{}", encoding="utf-8")
    (d / "brief-01.json").write_text("{}", encoding="utf-8")
    (d / "brief-abc.json").write_text("{}", encoding="utf-8")
    (d / "brief-9.json.tmp").write_text("{}", encoding="utf-8")
    (d / "brief-8.json").mkdir()
    assert DIS.list_brief_versions(tmp_path, "e1") == [1, 2, 3]
    # 无关文件未被删除/改写
    assert (d / "notes.txt").read_text(encoding="utf-8") == "hello"
    assert (d / "brief-0.json").read_text(encoding="utf-8") == "{}"


def test_list_brief_versions_missing_dir_returns_empty(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    assert DIS.list_brief_versions(tmp_path, "e1") == []
    assert not _disc_dir(tmp_path).exists()


def test_latest_brief_max_version_and_none_when_empty(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    assert DIS.latest_brief(tmp_path, "e1") is None
    DIS.save_brief(tmp_path, _brief(1))
    assert DIS.latest_brief(tmp_path, "e1")[0] == 1
    b4 = _brief(4)
    b4["problem"]["statement"] = "最新版"
    DIS.save_brief(tmp_path, _brief(2))
    DIS.save_brief(tmp_path, b4)
    version, latest = DIS.latest_brief(tmp_path, "e1")
    assert version == 4
    assert latest["problem"]["statement"] == "最新版"


# ---------------------------------------------------------------------------
# 2. 幂等 / 冲突 / 不覆盖 / 无残留
# ---------------------------------------------------------------------------


def test_save_brief_idempotent_same_content_no_rewrite(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    path = DIS.save_brief(tmp_path, _brief(1))
    before = path.stat()
    before_bytes = path.read_bytes()

    # 键顺序不同的等价内容（canonical 相同）
    reordered = _brief(1)
    reordered = dict(reversed(list(reordered.items())))
    path2 = DIS.save_brief(tmp_path, reordered)

    after = path.stat()
    assert path2 == path
    assert path.read_bytes() == before_bytes
    assert after.st_mtime_ns == before.st_mtime_ns  # 不重写


def test_save_brief_version_conflict_keeps_old_no_tmp(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    path = DIS.save_brief(tmp_path, _brief(1))
    old_bytes = path.read_bytes()

    changed = _brief(1)
    changed["problem"]["statement"] = "篡改后的内容"
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.save_brief(tmp_path, changed)
    assert ei.value.code == "version_conflict"

    assert path.read_bytes() == old_bytes  # 旧文件字节不变
    files = sorted(p.name for p in _disc_dir(tmp_path).iterdir())
    assert files == ["brief-1.json"]  # 无 .tmp 残留
    assert not any(p.name.endswith(".tmp") for p in _disc_dir(tmp_path).rglob("*"))


def test_save_brief_conflict_on_disk_corrupt_is_corrupt_and_not_overwritten(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    d = _disc_dir(tmp_path)
    d.mkdir(parents=True)
    bad = d / "brief-1.json"
    bad.write_text("{broken", encoding="utf-8")
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.save_brief(tmp_path, _brief(1))
    assert ei.value.code == "corrupt"
    assert bad.read_text(encoding="utf-8") == "{broken"


def test_save_brief_invalid_brief_raises_invalid_no_write(tmp_path: Path) -> None:
    eng_dir = _seed_engagement(tmp_path)
    before = _snapshot(eng_dir)
    bad_cases = [
        "not a dict",
        [],
        {},
        {**_brief(), "problem": None},
        {**_brief(), "format_version": 2},
        {**_brief(), "version": 0},
        {**_brief(), "version": True},
        {**_brief(), "maps": "x"},
    ]
    for bad in bad_cases:
        with pytest.raises(DIS.DiscoveryError) as ei:
            DIS.save_brief(tmp_path, bad)
        assert ei.value.code == "invalid", bad
    assert not _disc_dir(tmp_path).exists()
    assert _snapshot(eng_dir) == before


def test_save_brief_missing_engagement_not_found_no_dir(tmp_path: Path) -> None:
    before_root = _snapshot(tmp_path)
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.save_brief(tmp_path, _brief(1, engagement_id="ghost"))
    assert ei.value.code == "not_found"
    assert not (tmp_path / "fde").exists()  # 不建目录
    assert _snapshot(tmp_path) == before_root


@pytest.mark.parametrize("bad_eid", ["../evil", "a/b", "a\\b", "..", " ", ""])
def test_save_brief_path_traversal_engagement_rejected(tmp_path: Path, bad_eid: str) -> None:
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.save_brief(tmp_path, _brief(1, engagement_id=bad_eid))
    assert ei.value.code == "invalid"
    assert not (tmp_path / "fde").exists()


def test_load_brief_corrupt_json_raises_corrupt(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    d = _disc_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "brief-1.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.load_brief(tmp_path, "e1", 1)
    assert ei.value.code == "corrupt"


def test_load_brief_non_object_raises_corrupt(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    d = _disc_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "brief-1.json").write_text("[1,2]", encoding="utf-8")
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.load_brief(tmp_path, "e1", 1)
    assert ei.value.code == "corrupt"


def test_load_brief_missing_raises_not_found(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.load_brief(tmp_path, "e1", 1)
    assert ei.value.code == "not_found"


def test_load_brief_invalid_shape_raises_invalid(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    d = _disc_dir(tmp_path)
    d.mkdir(parents=True)
    bad = _brief(1)
    bad["psf"]["feasible"]["data"] = "yes"
    (d / "brief-1.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.load_brief(tmp_path, "e1", 1)
    assert ei.value.code == "invalid"


def test_load_brief_missing_required_role_still_returned(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    blocked = _blocked_brief(1)
    path = DIS.save_brief(tmp_path, blocked)
    loaded = DIS.load_brief(tmp_path, "e1", 1)
    assert loaded["maps"]["stakeholders"] == blocked["maps"]["stakeholders"]
    gate = DIS.evaluate_brief_gate(loaded)
    assert gate["ready_for_ard"] is False
    assert "stakeholder_missing:real_user" in gate["blocked_reasons"]
    assert path.is_file()


def test_load_brief_returns_independent_dict(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    DIS.save_brief(tmp_path, _brief(1))
    a = DIS.load_brief(tmp_path, "e1", 1)
    a["problem"]["statement"] = "被外部修改"
    b = DIS.load_brief(tmp_path, "e1", 1)
    assert b["problem"]["statement"] == "索引诊断耗时过长"


@pytest.mark.parametrize("bad_version", [0, -1, True, False, "1", "1/../x", 1.0, None])
def test_invalid_version_rejected(tmp_path: Path, bad_version) -> None:
    _seed_engagement(tmp_path)
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.load_brief(tmp_path, "e1", bad_version)
    assert ei.value.code == "invalid"
    with pytest.raises(DIS.DiscoveryError) as ei2:
        DIS.save_brief(tmp_path, {**_brief(), "version": bad_version})
    assert ei2.value.code == "invalid"


def test_latest_brief_corrupt_max_raises_corrupt_not_skipped(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    DIS.save_brief(tmp_path, _brief(1))
    d = _disc_dir(tmp_path)
    (d / "brief-2.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.latest_brief(tmp_path, "e1")
    assert ei.value.code == "corrupt"


def test_latest_brief_invalid_engagement_rejected(tmp_path: Path) -> None:
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.latest_brief(tmp_path, "../x")
    assert ei.value.code == "invalid"
    with pytest.raises(DIS.DiscoveryError) as ei2:
        DIS.list_brief_versions(tmp_path, "a/b")
    assert ei2.value.code == "invalid"


# ---------------------------------------------------------------------------
# 3. 只读性与隔离
# ---------------------------------------------------------------------------


def test_readonly_operations_do_not_modify_files(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    DIS.save_brief(tmp_path, _brief(1))
    DIS.save_brief(tmp_path, _brief(2))
    before = _snapshot(tmp_path)
    assert DIS.load_brief(tmp_path, "e1", 1)["version"] == 1
    assert DIS.list_brief_versions(tmp_path, "e1") == [1, 2]
    assert DIS.latest_brief(tmp_path, "e1")[0] == 2
    assert _snapshot(tmp_path) == before


def test_save_does_not_touch_engagement_or_other_files(tmp_path: Path) -> None:
    eng_dir = _seed_engagement(tmp_path)
    eng_file = eng_dir / "engagement.json"
    eng_bytes = eng_file.read_bytes()
    other = eng_dir / "ard-v1.json"
    other.write_text("{}", encoding="utf-8")
    before_other = _snapshot(eng_dir)

    DIS.save_brief(tmp_path, _brief(1))

    assert eng_file.read_bytes() == eng_bytes
    after = _snapshot(eng_dir)
    # 仅新增 discovery/brief-1.json
    new_keys = set(after) - set(before_other)
    assert len(new_keys) == 1
    new_key = Path(new_keys.pop())
    assert new_key.parts[-2:] == ("discovery", "brief-1.json")
    for k in before_other:
        assert after[k] == before_other[k]


def test_new_dir_only_created_on_save(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    assert not _disc_dir(tmp_path).exists()
    with pytest.raises(DIS.DiscoveryError):
        DIS.save_brief(tmp_path, {"bad": 1})
    assert not _disc_dir(tmp_path).exists()
    DIS.save_brief(tmp_path, _brief(1))
    assert _disc_dir(tmp_path).is_dir()


def test_save_and_load_convert_bare_keyerror_to_invalid(tmp_path: Path, monkeypatch) -> None:
    """validate_brief 若抛裸 KeyError（坏类型/缺键），存储层必须转 DiscoveryError("invalid")。"""
    _seed_engagement(tmp_path)

    def _boom(_data):
        raise KeyError("problem")

    monkeypatch.setattr(DIS, "validate_brief", _boom)
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.save_brief(tmp_path, _brief(1))
    assert ei.value.code == "invalid"
    assert not _disc_dir(tmp_path).exists()

    d = _disc_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "brief-1.json").write_text(json.dumps(_brief(1), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(DIS.DiscoveryError) as ei2:
        DIS.load_brief(tmp_path, "e1", 1)
    assert ei2.value.code == "invalid"


def test_exported_in_all() -> None:
    for name in (
        "save_brief",
        "load_brief",
        "list_brief_versions",
        "latest_brief",
        "validate_brief",
        "evaluate_brief_gate",
        "evaluate_evidence_gate",
    ):
        assert name in DIS.__all__


# ---------------------------------------------------------------------------
# 4. CLI check
# ---------------------------------------------------------------------------


def test_cli_check_ready_json_exit_0(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    before = _snapshot(tmp_path)
    code, out, err = _run_cli(["check", "--input", str(inp), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["gate"]["ready_for_ard"] is True
    assert data["gate"]["blocked_reasons"] == []
    assert data["evidence_gate"] is None
    assert err == ""
    assert _snapshot(tmp_path) == before  # check 不写盘


def test_cli_check_summary_exit_0(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    code, out, err = _run_cli(["check", "--input", str(inp)])
    assert code == 0
    assert "ready_for_ard: true" in out
    assert "evidence_gate: null" in out
    assert err == ""


def test_cli_check_blocked_exit_1(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _blocked_brief(1))
    code, out, err = _run_cli(["check", "--input", str(inp), "--json"])
    assert code == 1
    data = json.loads(out)
    assert data["gate"]["ready_for_ard"] is False
    assert "process_steps_missing" in data["gate"]["blocked_reasons"]
    assert err == ""


def test_cli_check_bad_file_exit_2_no_traceback(tmp_path: Path) -> None:
    code, out, err = _run_cli(["check", "--input", str(tmp_path / "missing.json"), "--json"])
    assert code == 2
    assert out == ""
    assert "Traceback" not in err and "错误" in err


def test_cli_check_bad_json_exit_2_no_traceback(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    code, out, err = _run_cli(["check", "--input", str(bad)])
    assert code == 2
    assert "Traceback" not in err


def test_cli_check_invalid_structure_exit_2_no_traceback(tmp_path: Path) -> None:
    bad = _write_json(tmp_path / "bad.json", {"format_version": 1})
    code, out, err = _run_cli(["check", "--input", str(bad), "--json"])
    assert code == 2
    assert "Traceback" not in err
    assert "invalid" in err


def test_cli_check_claims_without_target_exit_2(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    claims = _write_json(tmp_path / "claims.json", [])
    code, out, err = _run_cli(["check", "--input", str(inp), "--claims", str(claims)])
    assert code == 2
    assert "Traceback" not in err


def test_cli_check_target_without_claims_exit_2(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    code, out, err = _run_cli(["check", "--input", str(inp), "--target", "poc"])
    assert code == 2
    assert "Traceback" not in err


def test_cli_check_claims_poc_synthetic_passes_exit_0(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    claims = _write_json(
        tmp_path / "claims.json",
        [{"tier": "poc", "source": "synthetic", "valid": True, "ref": "p1"}],
    )
    code, out, err = _run_cli(
        ["check", "--input", str(inp), "--claims", str(claims), "--target", "poc", "--json"]
    )
    assert code == 0
    data = json.loads(out)
    assert data["evidence_gate"]["gate_satisfied"] is True
    assert data["evidence_gate"]["target"] == "poc"


def test_cli_check_claims_mvd_real_passes_exit_0(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    claims = _write_json(
        tmp_path / "claims.json",
        [
            {"tier": "poc", "source": "synthetic", "valid": True, "ref": "p1"},
            {"tier": "mvd", "source": "real", "valid": True, "ref": "m1"},
        ],
    )
    code, out, err = _run_cli(
        ["check", "--input", str(inp), "--claims", str(claims), "--target", "mvd", "--json"]
    )
    assert code == 0
    data = json.loads(out)
    assert data["evidence_gate"]["gate_satisfied"] is True
    assert data["evidence_gate"]["accepted_by_tier"]["mvd"] == ["m1"]


def test_cli_check_claims_mvd_synthetic_blocked_exit_1(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    claims = _write_json(
        tmp_path / "claims.json",
        [
            {"tier": "poc", "source": "synthetic", "valid": True, "ref": "p1"},
            {"tier": "mvd", "source": "synthetic", "valid": True, "ref": "m1"},
        ],
    )
    code, out, err = _run_cli(
        ["check", "--input", str(inp), "--claims", str(claims), "--target", "mvd", "--json"]
    )
    assert code == 1
    data = json.loads(out)
    assert data["gate"]["ready_for_ard"] is True
    assert data["evidence_gate"]["gate_satisfied"] is False
    assert data["evidence_gate"]["missing"] == ["mvd"]


def test_cli_check_bad_claims_exit_2(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    claims = _write_json(tmp_path / "claims.json", {"not": "a list"})
    code, out, err = _run_cli(
        ["check", "--input", str(inp), "--claims", str(claims), "--target", "poc"]
    )
    assert code == 2
    assert "Traceback" not in err


def test_cli_check_bad_target_exit_2(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    claims = _write_json(tmp_path / "claims.json", [])
    code, out, err = _run_cli(
        ["check", "--input", str(inp), "--claims", str(claims), "--target", "bogus"]
    )
    assert code == 2
    assert "Traceback" not in err


def test_cli_check_brief_blocked_and_evidence_ok_still_exit_1(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _blocked_brief(1))
    claims = _write_json(
        tmp_path / "claims.json",
        [{"tier": "poc", "source": "synthetic", "valid": True, "ref": "p1"}],
    )
    code, out, err = _run_cli(
        ["check", "--input", str(inp), "--claims", str(claims), "--target", "poc", "--json"]
    )
    assert code == 1
    data = json.loads(out)
    assert data["gate"]["ready_for_ard"] is False
    assert data["evidence_gate"]["gate_satisfied"] is True


# ---------------------------------------------------------------------------
# 5. CLI save
# ---------------------------------------------------------------------------


def test_cli_save_success_writes_file_json(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    code, out, err = _run_cli(
        ["save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp), "--json"]
    )
    assert code == 0
    data = json.loads(out)
    assert data["engagement_id"] == "e1"
    assert data["version"] == 1
    assert data["gate"]["ready_for_ard"] is True
    assert Path(data["path"]) == _disc_dir(tmp_path) / "brief-1.json"
    assert Path(data["path"]).is_file()
    assert err == ""


def test_cli_save_summary_does_not_echo_brief_text(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    brief = _brief(1)
    brief["problem"]["statement"] = "敏感原文不应出现在摘要"
    inp = _write_json(tmp_path / "brief.json", brief)
    code, out, err = _run_cli(
        ["save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp)]
    )
    assert code == 0
    assert "敏感原文不应出现在摘要" not in out
    assert "version: 1" in out


def test_cli_save_conflict_exit_1_no_overwrite(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    assert (
        _run_cli(["save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp)])[0]
        == 0
    )
    path = _disc_dir(tmp_path) / "brief-1.json"
    old = path.read_bytes()
    changed = _brief(1)
    changed["problem"]["statement"] = "冲突版本"
    inp2 = _write_json(tmp_path / "brief2.json", changed)
    code, out, err = _run_cli(
        ["save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp2)]
    )
    assert code == 1
    assert "version_conflict" in err
    assert "Traceback" not in err
    assert path.read_bytes() == old


def test_cli_save_engagement_mismatch_exit_2_no_write(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    code, out, err = _run_cli(
        ["save", "--data-dir", str(tmp_path), "--engagement", "other", "--input", str(inp)]
    )
    assert code == 2
    assert not _disc_dir(tmp_path).exists()
    assert "Traceback" not in err


def test_cli_save_unknown_engagement_exit_2(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1, engagement_id="ghost"))
    code, out, err = _run_cli(
        ["save", "--data-dir", str(tmp_path), "--engagement", "ghost", "--input", str(inp)]
    )
    assert code == 2
    assert "Traceback" not in err
    assert not (tmp_path / "fde").exists()


def test_cli_save_bad_brief_exit_2_no_write(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    bad = _brief(1)
    bad["psf"]["feasible"] = {"data": True}
    inp = _write_json(tmp_path / "bad.json", bad)
    code, out, err = _run_cli(
        ["save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp)]
    )
    assert code == 2
    assert not _disc_dir(tmp_path).exists()


def test_cli_save_bad_json_exit_2(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    code, out, err = _run_cli(
        ["save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(bad)]
    )
    assert code == 2
    assert "Traceback" not in err


def test_cli_save_idempotent_same_content_exit_0(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    argv = ["save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp), "--json"]
    assert _run_cli(argv)[0] == 0
    path = _disc_dir(tmp_path) / "brief-1.json"
    before = path.stat().st_mtime_ns
    code, out, err = _run_cli(argv)
    assert code == 0
    assert path.stat().st_mtime_ns == before


# ---------------------------------------------------------------------------
# 6. CLI show
# ---------------------------------------------------------------------------


def test_cli_show_latest_and_specific_version(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    DIS.save_brief(tmp_path, _brief(1))
    b2 = _brief(2)
    b2["problem"]["statement"] = "第二版"
    DIS.save_brief(tmp_path, b2)
    before = _snapshot(tmp_path)

    code, out, err = _run_cli(
        ["show", "--data-dir", str(tmp_path), "--engagement", "e1", "--json"]
    )
    assert code == 0
    data = json.loads(out)
    assert data["version"] == 2
    assert data["brief"]["problem"]["statement"] == "第二版"
    assert data["gate"]["ready_for_ard"] is True

    code1, out1, err1 = _run_cli(
        ["show", "--data-dir", str(tmp_path), "--engagement", "e1", "--version", "1", "--json"]
    )
    assert code1 == 0
    assert json.loads(out1)["version"] == 1
    assert json.loads(out1)["brief"]["problem"]["statement"] == "索引诊断耗时过长"
    assert _snapshot(tmp_path) == before  # show 不写盘


def test_cli_show_summary(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    DIS.save_brief(tmp_path, _brief(1))
    code, out, err = _run_cli(["show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 0
    assert "version: 1" in out
    assert "ready_for_ard: true" in out


def test_cli_show_no_versions_exit_1(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    code, out, err = _run_cli(["show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 1
    assert "Traceback" not in err
    assert out == ""


def test_cli_show_missing_version_exit_2(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    DIS.save_brief(tmp_path, _brief(1))
    code, out, err = _run_cli(
        ["show", "--data-dir", str(tmp_path), "--engagement", "e1", "--version", "5"]
    )
    assert code == 2
    assert "Traceback" not in err


def test_cli_show_corrupt_exit_2(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    d = _disc_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "brief-1.json").write_text("{corrupt", encoding="utf-8")
    code, out, err = _run_cli(["show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 2
    assert "Traceback" not in err


def test_cli_show_bad_version_arg_exit_2(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    code, out, err = _run_cli(
        ["show", "--data-dir", str(tmp_path), "--engagement", "e1", "--version", "abc"]
    )
    assert code == 2
    assert "Traceback" not in err


def test_cli_show_path_traversal_engagement_exit_2(tmp_path: Path) -> None:
    code, out, err = _run_cli(["show", "--data-dir", str(tmp_path), "--engagement", "../x"])
    assert code == 2
    assert "Traceback" not in err


def test_cli_help_exit_0() -> None:
    code, out, err = _run_cli(["--help"])
    assert code == 0
    assert "check" in out and "save" in out and "show" in out


def test_cli_check_show_readonly_does_not_create_data_dir(tmp_path: Path) -> None:
    inp = _write_json(tmp_path / "brief.json", _brief(1))
    assert _run_cli(["check", "--input", str(inp), "--json"])[0] == 0
    code, out, err = _run_cli(["show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 1
    assert not (tmp_path / "fde").exists()
