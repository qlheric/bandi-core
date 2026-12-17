"""TASK-100：岗位能力验收矩阵 + 交接备份/恢复演练契约内核测试。"""
from __future__ import annotations

import ast
import copy
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import capability_matrix as cm  # noqa: E402
from v2.fde import handover_drill as hd  # noqa: E402

CAP = "v2/fde/capability_matrix.py"
HAND = "v2/fde/handover_drill.py"


# ---------------------------------------------------------------------------
# 构造器
# ---------------------------------------------------------------------------


def _capability(**overrides) -> dict:
    base = {
        "capability": "index_review",
        "test_id": "cap-1",
        "checks": ["single_task", "negative_control", "artifact_trace"],
        "input_ref": "fixture:in",
        "expected_ref": "exp:1",
        "observed_ref": "obs:1",
        "negative_control_ref": "neg:1",
        "reviewer": "reviewer@local",
        "passed": True,
    }
    base.update(overrides)
    return base


def _matrix() -> dict:
    """合法两角色多能力矩阵。"""
    return {
        "format_version": 1,
        "engagement_id": "e1",
        "version": 1,
        "roles": [
            {
                "role": "builder",
                "capabilities": [
                    _capability(test_id="cap-1"),
                    _capability(
                        test_id="cap-2",
                        capability="artifact_publish",
                        checks=["single_task", "artifact_trace"],
                    ),
                ],
            },
            {
                "role": "reviewer",
                "capabilities": [
                    _capability(
                        test_id="cap-3",
                        capability="index_approval",
                        checks=["single_task", "human_review", "negative_control"],
                        reviewer="reviewer2@local",
                    )
                ],
            },
        ],
    }


def _drill() -> dict:
    """合法全动作演练记录。"""
    return {
        "format_version": 1,
        "engagement_id": "e1",
        "version": 1,
        "operator": "客户运维-张三",
        "performed": ["use", "troubleshoot", "restore", "train"],
        "backup_ref": "backup:2026-12-17",
        "restore_ref": "restore:2026-12-17",
        "solution_manifest_ref": "manifest:v1",
        "evidence_refs": ["ev:1", "ev:2"],
        "restore_verified": True,
        "secrets_rotated": True,
        "verified_by": "fde@local",
        "verified_at": "2026-12-17T10:00:00Z",
    }


# ===========================================================================
# A. capability_matrix
# ===========================================================================


# --- 合法路径 ---------------------------------------------------------------


def test_matrix_valid_two_roles_validate_passes() -> None:
    assert cm.validate_matrix(_matrix()) is None


def test_matrix_valid_gate_ready_and_counts() -> None:
    r = cm.evaluate_matrix(_matrix())
    assert r["ready"] is True
    assert r["blocked_reasons"] == []
    assert r["role_count"] == 2
    assert r["capability_count"] == 3
    assert r["passed_count"] == 3
    assert r["failed_capabilities"] == []
    assert r["roles_without_passing"] == []


def test_matrix_exports() -> None:
    assert cm.CAPABILITY_CHECKS == (
        "single_task",
        "batch_task",
        "negative_control",
        "artifact_trace",
        "human_review",
    )
    for name in ("CapabilityError", "CAPABILITY_CHECKS", "validate_matrix", "evaluate_matrix"):
        assert name in cm.__all__
        assert hasattr(cm, name)


def test_matrix_error_default_code_invalid() -> None:
    err = cm.CapabilityError("x")
    assert err.code == "invalid"
    assert isinstance(err, Exception)


# --- 任一 passed false ------------------------------------------------------


def test_matrix_one_failed_not_ready_exact_blocker_and_failed_item() -> None:
    data = _matrix()
    data["roles"][0]["capabilities"][0]["passed"] = False
    r = cm.evaluate_matrix(data)
    assert r["ready"] is False
    assert r["blocked_reasons"] == ["capability_failed:builder:index_review:cap-1"]
    assert r["failed_capabilities"] == [
        {"role": "builder", "capability": "index_review", "test_id": "cap-1"}
    ]
    assert r["roles_without_passing"] == []
    assert r["passed_count"] == 2
    assert r["capability_count"] == 3


def test_matrix_role_all_failed_adds_role_without_passing_even_if_other_passes() -> None:
    data = _matrix()
    # builder 两条都失败；reviewer 全通过，整体仍应 false
    data["roles"][0]["capabilities"][0]["passed"] = False
    data["roles"][0]["capabilities"][1]["passed"] = False
    r = cm.evaluate_matrix(data)
    assert r["ready"] is False
    assert r["blocked_reasons"] == [
        "capability_failed:builder:index_review:cap-1",
        "capability_failed:builder:artifact_publish:cap-2",
        "role_without_passing:builder",
    ]
    assert r["roles_without_passing"] == ["builder"]
    assert r["failed_capabilities"] == [
        {"role": "builder", "capability": "index_review", "test_id": "cap-1"},
        {"role": "builder", "capability": "artifact_publish", "test_id": "cap-2"},
    ]
    assert r["passed_count"] == 1


def test_matrix_blocker_order_fixed_multiple_failures() -> None:
    data = {
        "format_version": 1,
        "engagement_id": "e1",
        "version": 1,
        "roles": [
            {
                "role": "alpha",
                "capabilities": [
                    _capability(test_id="t1", capability="c1", passed=False),
                    _capability(test_id="t2", capability="c2", passed=True),
                    _capability(test_id="t3", capability="c3", passed=False),
                ],
            },
            {
                "role": "beta",
                "capabilities": [
                    _capability(test_id="t4", capability="c4", passed=False),
                ],
            },
            {
                "role": "gamma",
                "capabilities": [
                    _capability(test_id="t5", capability="c5", passed=True),
                ],
            },
        ],
    }
    r = cm.evaluate_matrix(data)
    assert r["ready"] is False
    assert r["blocked_reasons"] == [
        "capability_failed:alpha:c1:t1",
        "capability_failed:alpha:c3:t3",
        "capability_failed:beta:c4:t4",
        "role_without_passing:beta",
    ]
    assert r["roles_without_passing"] == ["beta"]
    assert [f["test_id"] for f in r["failed_capabilities"]] == ["t1", "t3", "t4"]
    assert (r["role_count"], r["capability_count"], r["passed_count"]) == (3, 5, 2)


# --- validate 拒绝：顶层/角色/能力 --------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d.update(format_version=2), id="format_version_2"),
        pytest.param(lambda d: d.update(format_version="1"), id="format_version_str"),
        pytest.param(lambda d: d.update(format_version=True), id="format_version_bool"),
        pytest.param(lambda d: d.pop("format_version"), id="format_version_missing"),
        pytest.param(lambda d: d.update(version=0), id="version_zero"),
        pytest.param(lambda d: d.update(version=-1), id="version_negative"),
        pytest.param(lambda d: d.update(version="1"), id="version_str"),
        pytest.param(lambda d: d.update(version=True), id="version_bool"),
        pytest.param(lambda d: d.update(version=1.0), id="version_float"),
        pytest.param(lambda d: d.pop("version"), id="version_missing"),
        pytest.param(lambda d: d.update(engagement_id=""), id="engagement_empty"),
        pytest.param(lambda d: d.update(engagement_id="  "), id="engagement_blank"),
        pytest.param(lambda d: d.update(engagement_id=1), id="engagement_int"),
        pytest.param(lambda d: d.pop("engagement_id"), id="engagement_missing"),
        pytest.param(lambda d: d.update(roles=[]), id="roles_empty"),
        pytest.param(lambda d: d.update(roles="x"), id="roles_str"),
        pytest.param(lambda d: d.update(roles={"role": "x"}), id="roles_dict"),
        pytest.param(lambda d: d.pop("roles"), id="roles_missing"),
        pytest.param(lambda d: d.update(roles="__not_list__"), id="roles_bad_type"),
    ],
)
def test_matrix_validate_rejects_bad_top_level(mutate) -> None:
    data = _matrix()
    mutate(data)
    if data.get("roles") == "__not_list__":
        data["roles"] = "not-a-list"
    with pytest.raises(cm.CapabilityError) as exc:
        cm.validate_matrix(data)
    assert exc.value.code == "invalid"


def test_matrix_rejects_non_dict_top() -> None:
    for bad in ([], "x", 1, None):
        with pytest.raises(cm.CapabilityError) as exc:
            cm.validate_matrix(bad)
        assert exc.value.code == "invalid"


def test_matrix_rejects_duplicate_role() -> None:
    data = _matrix()
    data["roles"][1]["role"] = "builder"
    with pytest.raises(cm.CapabilityError) as exc:
        cm.validate_matrix(data)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d["roles"][0].update(role=""), id="role_empty"),
        pytest.param(lambda d: d["roles"][0].update(role="  "), id="role_blank"),
        pytest.param(lambda d: d["roles"][0].update(role=1), id="role_int"),
        pytest.param(lambda d: d["roles"][0].pop("role"), id="role_missing"),
        pytest.param(lambda d: d["roles"][0].update(capabilities=[]), id="caps_empty"),
        pytest.param(lambda d: d["roles"][0].update(capabilities="x"), id="caps_str"),
        pytest.param(lambda d: d["roles"][0].update(capabilities=None), id="caps_none"),
        pytest.param(lambda d: d["roles"][0].pop("capabilities"), id="caps_missing"),
    ],
)
def test_matrix_validate_rejects_bad_role(mutate) -> None:
    data = _matrix()
    mutate(data)
    with pytest.raises(cm.CapabilityError) as exc:
        cm.validate_matrix(data)
    assert exc.value.code == "invalid"


def test_matrix_rejects_duplicate_test_id_across_roles() -> None:
    data = _matrix()
    data["roles"][1]["capabilities"][0]["test_id"] = "cap-1"  # 与 builder 的 cap-1 重复
    with pytest.raises(cm.CapabilityError) as exc:
        cm.validate_matrix(data)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize(
    "field",
    [
        "capability",
        "test_id",
        "input_ref",
        "expected_ref",
        "observed_ref",
        "negative_control_ref",
        "reviewer",
    ],
)
def test_matrix_missing_or_bad_required_ref_and_reviewer(field: str) -> None:
    # 缺失
    data = _matrix()
    data["roles"][0]["capabilities"][0].pop(field)
    with pytest.raises(cm.CapabilityError) as exc:
        cm.validate_matrix(data)
    assert exc.value.code == "invalid"
    # 空串
    data = _matrix()
    data["roles"][0]["capabilities"][0][field] = ""
    with pytest.raises(cm.CapabilityError):
        cm.validate_matrix(data)
    # 非 str
    data = _matrix()
    data["roles"][0]["capabilities"][0][field] = 123
    with pytest.raises(cm.CapabilityError):
        cm.validate_matrix(data)


@pytest.mark.parametrize(
    "checks",
    [
        [],
        ["unknown_check"],
        ["single_task", "single_task"],
        ["single_task", ""],
        ["single_task", 1],
        "single_task",
        None,
        ["single_task", "  "],
    ],
)
def test_matrix_validate_rejects_bad_checks(checks) -> None:
    data = _matrix()
    data["roles"][0]["capabilities"][0]["checks"] = checks
    with pytest.raises(cm.CapabilityError) as exc:
        cm.validate_matrix(data)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize("passed", [1, 0, "true", None, [], "yes"])
def test_matrix_validate_rejects_non_bool_passed(passed) -> None:
    data = _matrix()
    data["roles"][0]["capabilities"][0]["passed"] = passed
    with pytest.raises(cm.CapabilityError) as exc:
        cm.validate_matrix(data)
    assert exc.value.code == "invalid"


# --- 纯函数 / 确定性 / extra ------------------------------------------------


def test_matrix_does_not_mutate_input_and_deterministic() -> None:
    data = _matrix()
    snapshot = copy.deepcopy(data)
    r1 = cm.evaluate_matrix(data)
    r2 = cm.evaluate_matrix(data)
    assert data == snapshot
    assert r1 == r2
    assert r1 == cm.evaluate_matrix(copy.deepcopy(data))


def test_matrix_ignores_unknown_extra() -> None:
    data = _matrix()
    data["vendor_extra"] = {"anything": 1}
    data["roles"][0]["extra_role_field"] = "ignored"
    data["roles"][0]["capabilities"][0]["extra_cap_field"] = [1, 2, 3]
    assert cm.validate_matrix(data) is None
    r = cm.evaluate_matrix(data)
    assert r["ready"] is True


# ===========================================================================
# B. handover_drill
# ===========================================================================


# --- 合法路径 ---------------------------------------------------------------


def test_handover_valid_all_actions_ready() -> None:
    assert hd.validate_handover_drill(_drill()) is None
    r = hd.evaluate_handover_drill(_drill())
    assert r["ready_for_handover"] is True
    assert r["blocked_reasons"] == []
    assert r["missing_actions"] == []
    assert r["performed"] == ["use", "troubleshoot", "restore", "train"]
    assert r["operator"] == "客户运维-张三"
    assert r["evidence_count"] == 2


def test_handover_exports_and_error() -> None:
    assert hd.HANDOVER_ACTIONS == ("use", "troubleshoot", "restore", "train")
    for name in (
        "HandoverError",
        "HANDOVER_ACTIONS",
        "validate_handover_drill",
        "evaluate_handover_drill",
    ):
        assert name in hd.__all__
        assert hasattr(hd, name)
    err = hd.HandoverError("x")
    assert err.code == "invalid"
    assert isinstance(err, Exception)


# --- 缺动作 -----------------------------------------------------------------


@pytest.mark.parametrize(
    "missing, expected_reasons, expected_missing",
    [
        (["use"], ["missing_action:use"], ["use"]),
        (["troubleshoot"], ["missing_action:troubleshoot"], ["troubleshoot"]),
        (["restore"], ["missing_action:restore"], ["restore"]),
        (["train"], ["missing_action:train"], ["train"]),
        (
            ["train", "use"],
            ["missing_action:use", "missing_action:train"],
            ["use", "train"],
        ),
        (
            ["restore", "train"],
            ["missing_action:restore", "missing_action:train"],
            ["restore", "train"],
        ),
    ],
)
def test_handover_missing_actions_blockers_and_order(missing, expected_reasons, expected_missing) -> None:
    data = _drill()
    data["performed"] = [a for a in hd.HANDOVER_ACTIONS if a not in missing]
    r = hd.evaluate_handover_drill(data)
    assert r["ready_for_handover"] is False
    assert r["blocked_reasons"] == expected_reasons
    assert r["missing_actions"] == expected_missing


def test_handover_subset_performed_allowed_by_validate() -> None:
    data = _drill()
    data["performed"] = ["train"]
    assert hd.validate_handover_drill(data) is None
    r = hd.evaluate_handover_drill(data)
    assert r["missing_actions"] == ["use", "troubleshoot", "restore"]
    assert r["performed"] == ["train"]
    assert r["ready_for_handover"] is False


# --- 引用 / 证据 -------------------------------------------------------------


@pytest.mark.parametrize(
    "field, blocker",
    [
        ("backup_ref", "backup_ref_missing"),
        ("restore_ref", "restore_ref_missing"),
        ("solution_manifest_ref", "solution_manifest_ref_missing"),
    ],
)
@pytest.mark.parametrize("blank", ["", "   "])
def test_handover_ref_blank_passes_validate_but_gate_blocks(field: str, blocker: str, blank: str) -> None:
    data = _drill()
    data[field] = blank
    # refs 允许空字符串通过 validate（key 存在且为 str）
    assert hd.validate_handover_drill(data) is None
    r = hd.evaluate_handover_drill(data)
    assert r["ready_for_handover"] is False
    assert r["blocked_reasons"] == [blocker]


def test_handover_evidence_refs_empty_gate_blocks() -> None:
    data = _drill()
    data["evidence_refs"] = []
    assert hd.validate_handover_drill(data) is None
    r = hd.evaluate_handover_drill(data)
    assert r["ready_for_handover"] is False
    assert r["blocked_reasons"] == ["evidence_refs_missing"]
    assert r["evidence_count"] == 0


# --- 布尔门 -----------------------------------------------------------------


def test_handover_restore_not_verified_blocks() -> None:
    data = _drill()
    data["restore_verified"] = False
    r = hd.evaluate_handover_drill(data)
    assert r["ready_for_handover"] is False
    assert r["blocked_reasons"] == ["restore_not_verified"]


def test_handover_secrets_not_rotated_blocks() -> None:
    data = _drill()
    data["secrets_rotated"] = False
    r = hd.evaluate_handover_drill(data)
    assert r["ready_for_handover"] is False
    assert r["blocked_reasons"] == ["secrets_not_rotated"]


def test_handover_combined_blockers_fixed_order() -> None:
    data = _drill()
    data["performed"] = ["train"]  # 缺 use/troubleshoot/restore
    data["backup_ref"] = ""
    data["restore_ref"] = "  "
    data["solution_manifest_ref"] = ""
    data["evidence_refs"] = []
    data["restore_verified"] = False
    data["secrets_rotated"] = False
    r = hd.evaluate_handover_drill(data)
    assert r["ready_for_handover"] is False
    assert r["blocked_reasons"] == [
        "missing_action:use",
        "missing_action:troubleshoot",
        "missing_action:restore",
        "backup_ref_missing",
        "restore_ref_missing",
        "solution_manifest_ref_missing",
        "evidence_refs_missing",
        "restore_not_verified",
        "secrets_not_rotated",
    ]
    assert r["missing_actions"] == ["use", "troubleshoot", "restore"]


# --- validate 拒绝 ----------------------------------------------------------


@pytest.mark.parametrize(
    "performed",
    [
        [],
        ["use", "use"],
        ["use", "unknown"],
        ["USE"],
        "use",
        None,
        ["use", 1],
        ["use", ""],
        ["use", "  "],
        {"use": True},
    ],
)
def test_handover_validate_rejects_bad_performed(performed) -> None:
    data = _drill()
    data["performed"] = performed
    with pytest.raises(hd.HandoverError) as exc:
        hd.validate_handover_drill(data)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize("bad_value", [1, None, "", "  "])
def test_handover_validate_rejects_bad_evidence_refs_element(bad_value) -> None:
    data = _drill()
    data["evidence_refs"] = ["ev:1", bad_value]
    with pytest.raises(hd.HandoverError) as exc:
        hd.validate_handover_drill(data)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize("bad_value", ["ev:1", None, {"a": 1}])
def test_handover_validate_rejects_non_list_evidence_refs(bad_value) -> None:
    data = _drill()
    data["evidence_refs"] = bad_value
    with pytest.raises(hd.HandoverError):
        hd.validate_handover_drill(data)


@pytest.mark.parametrize("field", ["restore_verified", "secrets_rotated"])
@pytest.mark.parametrize("bad_value", [1, 0, "true", None, []])
def test_handover_validate_rejects_bad_bool(field: str, bad_value) -> None:
    data = _drill()
    data[field] = bad_value
    with pytest.raises(hd.HandoverError) as exc:
        hd.validate_handover_drill(data)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d.update(format_version=2), id="format_2"),
        pytest.param(lambda d: d.update(format_version=True), id="format_bool"),
        pytest.param(lambda d: d.pop("format_version"), id="format_missing"),
        pytest.param(lambda d: d.update(version=0), id="version_zero"),
        pytest.param(lambda d: d.update(version=-3), id="version_negative"),
        pytest.param(lambda d: d.update(version=True), id="version_bool"),
        pytest.param(lambda d: d.update(version="1"), id="version_str"),
        pytest.param(lambda d: d.pop("version"), id="version_missing"),
        pytest.param(lambda d: d.update(operator=""), id="operator_empty"),
        pytest.param(lambda d: d.update(operator="   "), id="operator_blank"),
        pytest.param(lambda d: d.update(operator=1), id="operator_int"),
        pytest.param(lambda d: d.pop("operator"), id="operator_missing"),
        pytest.param(lambda d: d.update(verified_by=""), id="verified_by_empty"),
        pytest.param(lambda d: d.pop("verified_by"), id="verified_by_missing"),
        pytest.param(lambda d: d.update(verified_at=""), id="verified_at_empty"),
        pytest.param(lambda d: d.pop("verified_at"), id="verified_at_missing"),
        pytest.param(lambda d: d.update(engagement_id=""), id="engagement_empty"),
        pytest.param(lambda d: d.pop("engagement_id"), id="engagement_missing"),
    ],
)
def test_handover_validate_rejects_bad_fields(mutate) -> None:
    data = _drill()
    mutate(data)
    with pytest.raises(hd.HandoverError) as exc:
        hd.validate_handover_drill(data)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize("field", ["backup_ref", "restore_ref", "solution_manifest_ref"])
def test_handover_validate_rejects_missing_or_nonstr_ref(field: str) -> None:
    data = _drill()
    data.pop(field)
    with pytest.raises(hd.HandoverError) as exc:
        hd.validate_handover_drill(data)
    assert exc.value.code == "invalid"
    data = _drill()
    data[field] = 123
    with pytest.raises(hd.HandoverError):
        hd.validate_handover_drill(data)
    data = _drill()
    data[field] = None
    with pytest.raises(hd.HandoverError):
        hd.validate_handover_drill(data)


def test_handover_rejects_non_dict_top() -> None:
    for bad in ([], "x", 1, None):
        with pytest.raises(hd.HandoverError) as exc:
            hd.validate_handover_drill(bad)
        assert exc.value.code == "invalid"


# --- 纯函数 / 确定性 / extra ------------------------------------------------


def test_handover_does_not_mutate_input_and_deterministic() -> None:
    data = _drill()
    snapshot = copy.deepcopy(data)
    r1 = hd.evaluate_handover_drill(data)
    r2 = hd.evaluate_handover_drill(data)
    assert data == snapshot
    assert r1 == r2
    # 返回的 performed 是副本，篡改报告不影响输入
    r1["performed"].append("zzz")
    assert data == snapshot


def test_handover_ignores_unknown_extra() -> None:
    data = _drill()
    data["vendor_extra"] = {"anything": [1, 2]}
    assert hd.validate_handover_drill(data) is None
    r = hd.evaluate_handover_drill(data)
    assert r["ready_for_handover"] is True


# ===========================================================================
# C. 静态纯净性：无 DB / 网络 / subprocess / I/O
# ===========================================================================

_FORBIDDEN_IMPORTS = {
    "sqlite3",
    "dbm",
    "shelve",
    "pickle",
    "socket",
    "urllib",
    "http",
    "requests",
    "httpx",
    "subprocess",
    "os",
    "io",
    "pathlib",
    "shutil",
    "tempfile",
    "asyncio",
    "multiprocessing",
    "threading",
}


def _imported_modules(rel_path: str) -> set[str]:
    tree = ast.parse((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize("rel_path", [CAP, HAND])
def test_module_imports_only_stdlib_typing(rel_path: str) -> None:
    imported = _imported_modules(rel_path)
    assert not (imported & _FORBIDDEN_IMPORTS), imported & _FORBIDDEN_IMPORTS
    assert imported <= {"__future__", "typing"}, imported


@pytest.mark.parametrize("rel_path", [CAP, HAND])
def test_module_has_no_io_or_exec_calls(rel_path: str) -> None:
    src = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden_names = {"open", "exec", "eval", "compile", "__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in forbidden_names:
            raise AssertionError(f"forbidden name: {node.id}")
        if isinstance(node, ast.Attribute) and node.attr in {"system", "popen", "run"}:
            raise AssertionError(f"forbidden attribute: {node.attr}")
    # 无网络/子进程/DB/落盘关键词出现在代码字符串里（注释/docstring 除外：只看调用）
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in {"connect", "urlopen", "Popen", "mkdir", "write_text", "write_bytes"}:
                raise AssertionError(f"forbidden call: {name}")
