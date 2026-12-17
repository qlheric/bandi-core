"""TASK-101：岗位能力矩阵 / 交接演练 版本化文件存储 + 门禁 CLI（check/save/show）测试。

仅本地合成数据与 tmp_path；无 DB、无网络、不执行真实备份/恢复。
"""
from __future__ import annotations

import ast
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import capability_matrix as cm  # noqa: E402
from v2.fde import handover_drill as hd  # noqa: E402
from v2.fde import models, store as fde_store  # noqa: E402
from scripts import fde_gates as cli  # noqa: E402


# ---------------------------------------------------------------------------
# 构造辅助（合成数据，不含真实客户信息）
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


def _matrix(version: int = 1, engagement_id: str = "e1") -> dict:
    """合法两角色多能力矩阵。"""
    return {
        "format_version": 1,
        "engagement_id": engagement_id,
        "version": version,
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


def _blocked_matrix(version: int = 1, engagement_id: str = "e1") -> dict:
    """门禁不通过的矩阵：builder 全部 passed=False，reviewer 有一条失败。"""
    data = _matrix(version, engagement_id)
    data["roles"][0]["capabilities"][0]["passed"] = False
    data["roles"][0]["capabilities"][1]["passed"] = False
    data["roles"][1]["capabilities"][0]["passed"] = False
    return data


def _drill(version: int = 1, engagement_id: str = "e1") -> dict:
    """合法全动作演练记录。"""
    return {
        "format_version": 1,
        "engagement_id": engagement_id,
        "version": version,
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


def _blocked_drill(version: int = 1, engagement_id: str = "e1") -> dict:
    """门禁不通过的草稿：只做了 use，引用与证据缺失、恢复未验证、凭据未轮换。"""
    data = _drill(version, engagement_id)
    data["performed"] = ["use"]
    data["backup_ref"] = ""
    data["restore_ref"] = ""
    data["solution_manifest_ref"] = ""
    data["evidence_refs"] = []
    data["restore_verified"] = False
    data["secrets_rotated"] = False
    return data


def _seed_engagement(tmp_path: Path, eid: str = "e1") -> Path:
    fde_store.save_engagement(
        tmp_path,
        models.Engagement(
            tenant_id="t",
            engagement_id=eid,
            customer="合成客户",
            title="能力矩阵/交接演练试点",
            stage="discovery",
            data_level="L2",
        ),
    )
    return fde_store.engagement_dir(tmp_path, eid)


def _store_dir(tmp_path: Path, eid: str = "e1") -> Path:
    """capability/ 或 handover/ 的父目录（即 engagement 目录）。"""
    return fde_store.engagement_dir(tmp_path, eid)


def _kind_dir(tmp_path: Path, kind: str, eid: str = "e1") -> Path:
    return _store_dir(tmp_path, eid) / kind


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


def _canonical(data) -> str:
    """与模块内 _canonical_json 完全一致（sort_keys + 紧凑分隔符）。"""
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _write_json(path: Path, data) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


#: 两种目标的统一适配表：存储测试与 CLI 测试都按 kind 参数化，避免复制两套流程
KINDS = {
    "capability": {
        "mod": cm,
        "error": cm.CapabilityError,
        "save": cm.save_capability_matrix,
        "load": cm.load_capability_matrix,
        "list": cm.list_capability_versions,
        "latest": cm.latest_capability_matrix,
        "make": _matrix,
        "blocked": _blocked_matrix,
        "validate": cm.validate_matrix,
        "evaluate": cm.evaluate_matrix,
        "dirname": "capability",
        "prefix": "matrix-",
        "ready_key": "ready",
        "body_key": "matrix",
    },
    "handover": {
        "mod": hd,
        "error": hd.HandoverError,
        "save": hd.save_handover_drill,
        "load": hd.load_handover_drill,
        "list": hd.list_handover_versions,
        "latest": hd.latest_handover_drill,
        "make": _drill,
        "blocked": _blocked_drill,
        "validate": hd.validate_handover_drill,
        "evaluate": hd.evaluate_handover_drill,
        "dirname": "handover",
        "prefix": "drill-",
        "ready_key": "ready_for_handover",
        "body_key": "drill",
    },
}

KIND_NAMES = ["capability", "handover"]


# ===========================================================================
# 1. 存储：保存 / 加载 / 列表 / 最新版本
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_creates_version_file_and_loads_canonical(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    item = cfg["make"](1)
    path = cfg["save"](tmp_path, item)
    assert path == _kind_dir(tmp_path, cfg["dirname"]) / f"{cfg['prefix']}1.json"
    assert path.is_file()
    assert _canonical(json.loads(path.read_text(encoding="utf-8"))) == _canonical(item)

    loaded = cfg["load"](tmp_path, "e1", 1)
    assert _canonical(loaded) == _canonical(item)


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_two_versions_coexist_list_sorted_latest_is_max(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    p1 = cfg["save"](tmp_path, cfg["make"](1))
    bytes1 = p1.read_bytes()
    p2 = cfg["save"](tmp_path, cfg["make"](2))
    p3 = cfg["save"](tmp_path, cfg["make"](3))

    assert [p1.name, p2.name, p3.name] == [
        f"{cfg['prefix']}1.json",
        f"{cfg['prefix']}2.json",
        f"{cfg['prefix']}3.json",
    ]
    assert p1.read_bytes() == bytes1  # 旧版本原样保留
    assert cfg["list"](tmp_path, "e1") == [1, 2, 3]

    version, latest = cfg["latest"](tmp_path, "e1")
    assert version == 3
    assert _canonical(latest) == _canonical(cfg["make"](3))


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_versions_saved_out_of_order_list_sorted(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    for v in (3, 1, 2):
        cfg["save"](tmp_path, cfg["make"](v))
    assert cfg["list"](tmp_path, "e1") == [1, 2, 3]
    assert cfg["latest"](tmp_path, "e1")[0] == 3


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_list_missing_dir_returns_empty_and_creates_nothing(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    assert cfg["list"](tmp_path, "e1") == []
    assert not _kind_dir(tmp_path, cfg["dirname"]).exists()
    assert cfg["latest"](tmp_path, "e1") is None
    assert not _kind_dir(tmp_path, cfg["dirname"]).exists()


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_list_ignores_unrelated_files_and_bad_names(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    cfg["save"](tmp_path, cfg["make"](1))
    cfg["save"](tmp_path, cfg["make"](2))
    d = _kind_dir(tmp_path, cfg["dirname"])
    prefix = cfg["prefix"]
    (d / "notes.txt").write_text("hello", encoding="utf-8")
    (d / f"{prefix}0.json").write_text("{}", encoding="utf-8")
    (d / f"{prefix}01.json").write_text("{}", encoding="utf-8")
    (d / f"{prefix}abc.json").write_text("{}", encoding="utf-8")
    (d / f"{prefix}9.json.tmp").write_text("{}", encoding="utf-8")
    (d / f"{prefix}8.json").mkdir()  # 子目录不算版本
    assert cfg["list"](tmp_path, "e1") == [1, 2]
    # 无关文件未被删除/改写
    assert (d / "notes.txt").read_text(encoding="utf-8") == "hello"
    assert (d / f"{prefix}0.json").read_text(encoding="utf-8") == "{}"


# ===========================================================================
# 2. 存储：幂等 / 冲突 / 损坏 / 不覆盖 / 无 tmp 残留
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_same_content_idempotent_no_rewrite(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    path = cfg["save"](tmp_path, cfg["make"](1))
    before_bytes = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    # 顶层键顺序不同的等价内容（canonical 相同）
    reordered = dict(reversed(list(cfg["make"](1).items())))
    path2 = cfg["save"](tmp_path, reordered)

    assert path2 == path
    assert path.read_bytes() == before_bytes
    assert path.stat().st_mtime_ns == before_mtime  # 不重写


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_version_conflict_keeps_old_and_no_tmp(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    path = cfg["save"](tmp_path, cfg["make"](1))
    old_bytes = path.read_bytes()

    changed = cfg["make"](1)
    if kind == "capability":
        changed["roles"][0]["capabilities"][0]["observed_ref"] = "obs:changed"
    else:
        changed["operator"] = "客户运维-李四"
    with pytest.raises(cfg["error"]) as ei:
        cfg["save"](tmp_path, changed)
    assert ei.value.code == "version_conflict"

    assert path.read_bytes() == old_bytes  # 旧文件字节不变
    d = _kind_dir(tmp_path, cfg["dirname"])
    assert sorted(p.name for p in d.iterdir()) == [f"{cfg['prefix']}1.json"]
    assert not any(p.name.endswith(".tmp") for p in d.rglob("*"))


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_corrupt_existing_file_is_corrupt_and_not_overwritten(
    tmp_path: Path, kind: str
) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    d = _kind_dir(tmp_path, cfg["dirname"])
    d.mkdir(parents=True)
    bad = d / f"{cfg['prefix']}1.json"
    bad.write_text("{broken", encoding="utf-8")
    with pytest.raises(cfg["error"]) as ei:
        cfg["save"](tmp_path, cfg["make"](1))
    assert ei.value.code == "corrupt"
    assert bad.read_text(encoding="utf-8") == "{broken"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_existing_non_object_is_corrupt(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    d = _kind_dir(tmp_path, cfg["dirname"])
    d.mkdir(parents=True)
    bad = d / f"{cfg['prefix']}1.json"
    bad.write_text("[1,2]", encoding="utf-8")
    with pytest.raises(cfg["error"]) as ei:
        cfg["save"](tmp_path, cfg["make"](1))
    assert ei.value.code == "corrupt"
    assert bad.read_text(encoding="utf-8") == "[1,2]"


# ===========================================================================
# 3. 存储：坏输入 / 未知 engagement / 路径穿越 / 坏版本
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_invalid_input_raises_invalid_no_write(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    eng_dir = _seed_engagement(tmp_path)
    before = _snapshot(eng_dir)
    bad_cases = [
        "not a dict",
        [],
        {},
        None,
        123,
        {**cfg["make"](), "format_version": 2},
        {**cfg["make"](), "version": 0},
        {**cfg["make"](), "version": -1},
        {**cfg["make"](), "version": True},
        {**cfg["make"](), "version": "1"},
        {**cfg["make"](), "roles": "x"} if kind == "capability" else {**cfg["make"](), "performed": "x"},
    ]
    for bad in bad_cases:
        with pytest.raises(cfg["error"]) as ei:
            cfg["save"](tmp_path, bad)
        assert ei.value.code == "invalid", bad
    assert not _kind_dir(tmp_path, cfg["dirname"]).exists()
    assert _snapshot(eng_dir) == before


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_unknown_engagement_not_found_no_dir(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    before_root = _snapshot(tmp_path)
    with pytest.raises(cfg["error"]) as ei:
        cfg["save"](tmp_path, cfg["make"](1, engagement_id="ghost"))
    assert ei.value.code == "not_found"
    assert not (tmp_path / "fde").exists()  # 不建目录
    assert _snapshot(tmp_path) == before_root


@pytest.mark.parametrize("kind", KIND_NAMES)
@pytest.mark.parametrize("bad_eid", ["../evil", "a/b", "a\\b", "..", " ", ""])
def test_save_path_traversal_engagement_not_found_no_dir(
    tmp_path: Path, kind: str, bad_eid: str
) -> None:
    """save 走 load_engagement：非法 eid 统一 not_found，且不建任何目录。"""
    cfg = KINDS[kind]
    with pytest.raises(cfg["error"]) as ei:
        cfg["save"](tmp_path, cfg["make"](1, engagement_id=bad_eid))
    assert ei.value.code in ("not_found", "invalid")
    assert not (tmp_path / "fde").exists()


@pytest.mark.parametrize("kind", KIND_NAMES)
@pytest.mark.parametrize("bad_eid", ["../evil", "a/b", "a\\b", "..", " ", ""])
def test_read_ops_path_traversal_engagement_invalid(
    tmp_path: Path, kind: str, bad_eid: str
) -> None:
    cfg = KINDS[kind]
    with pytest.raises(cfg["error"]) as ei:
        cfg["load"](tmp_path, bad_eid, 1)
    assert ei.value.code == "invalid"
    with pytest.raises(cfg["error"]) as ei2:
        cfg["list"](tmp_path, bad_eid)
    assert ei2.value.code == "invalid"
    with pytest.raises(cfg["error"]) as ei3:
        cfg["latest"](tmp_path, bad_eid)
    assert ei3.value.code == "invalid"


@pytest.mark.parametrize("kind", KIND_NAMES)
@pytest.mark.parametrize("bad_version", [0, -1, True, False, "1", "1/../x", 1.0, None])
def test_invalid_version_param_rejected(tmp_path: Path, kind: str, bad_version) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    with pytest.raises(cfg["error"]) as ei:
        cfg["load"](tmp_path, "e1", bad_version)
    assert ei.value.code == "invalid"
    with pytest.raises(cfg["error"]) as ei2:
        cfg["save"](tmp_path, {**cfg["make"](), "version": bad_version})
    assert ei2.value.code == "invalid"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_non_str_engagement_id_rejected(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    with pytest.raises(cfg["error"]) as ei:
        cfg["load"](tmp_path, None, 1)
    assert ei.value.code == "invalid"
    with pytest.raises(cfg["error"]) as ei2:
        cfg["list"](tmp_path, 123)
    assert ei2.value.code == "invalid"


# ===========================================================================
# 4. 存储：读取路径的错误区分（not_found / corrupt）
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_load_missing_version_not_found(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    with pytest.raises(cfg["error"]) as ei:
        cfg["load"](tmp_path, "e1", 1)
    assert ei.value.code == "not_found"
    assert not _kind_dir(tmp_path, cfg["dirname"]).exists()


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_load_corrupt_json_corrupt(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    d = _kind_dir(tmp_path, cfg["dirname"])
    d.mkdir(parents=True)
    (d / f"{cfg['prefix']}1.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(cfg["error"]) as ei:
        cfg["load"](tmp_path, "e1", 1)
    assert ei.value.code == "corrupt"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_load_non_object_corrupt(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    d = _kind_dir(tmp_path, cfg["dirname"])
    d.mkdir(parents=True)
    (d / f"{cfg['prefix']}1.json").write_text("[1,2]", encoding="utf-8")
    with pytest.raises(cfg["error"]) as ei:
        cfg["load"](tmp_path, "e1", 1)
    assert ei.value.code == "corrupt"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_load_invalid_shape_is_corrupt_not_invalid(tmp_path: Path, kind: str) -> None:
    """磁盘上的文件形状非法 → corrupt（文件无法作为该契约使用），与 not_found 区分。"""
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    d = _kind_dir(tmp_path, cfg["dirname"])
    d.mkdir(parents=True)
    bad = cfg["make"](1)
    if kind == "capability":
        bad["roles"][0]["capabilities"][0]["passed"] = "yes"
    else:
        bad["restore_verified"] = "yes"
    (d / f"{cfg['prefix']}1.json").write_text(
        json.dumps(bad, ensure_ascii=False), encoding="utf-8"
    )
    with pytest.raises(cfg["error"]) as ei:
        cfg["load"](tmp_path, "e1", 1)
    assert ei.value.code == "corrupt"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_latest_corrupt_max_raises_corrupt_not_skipped(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    cfg["save"](tmp_path, cfg["make"](1))
    d = _kind_dir(tmp_path, cfg["dirname"])
    (d / f"{cfg['prefix']}2.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(cfg["error"]) as ei:
        cfg["latest"](tmp_path, "e1")
    assert ei.value.code == "corrupt"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_load_returns_independent_dict(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    cfg["save"](tmp_path, cfg["make"](1))
    a = cfg["load"](tmp_path, "e1", 1)
    if kind == "capability":
        a["roles"][0]["capabilities"][0]["observed_ref"] = "被外部修改"
    else:
        a["operator"] = "被外部修改"
    b = cfg["load"](tmp_path, "e1", 1)
    if kind == "capability":
        assert b["roles"][0]["capabilities"][0]["observed_ref"] == "obs:1"
    else:
        assert b["operator"] == "客户运维-张三"


# ===========================================================================
# 5. 存储：只读性 / 不写其它文件 / 只做 validate 不做 gate
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_readonly_operations_do_not_modify_anything(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    cfg["save"](tmp_path, cfg["make"](1))
    cfg["save"](tmp_path, cfg["make"](2))
    before = _snapshot(tmp_path)
    assert cfg["load"](tmp_path, "e1", 1)["version"] == 1
    assert cfg["list"](tmp_path, "e1") == [1, 2]
    assert cfg["latest"](tmp_path, "e1")[0] == 2
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_does_not_touch_engagement_or_other_files(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    eng_dir = _seed_engagement(tmp_path)
    eng_file = eng_dir / "engagement.json"
    eng_bytes = eng_file.read_bytes()
    other = eng_dir / "ard-v1.json"
    other.write_text("{}", encoding="utf-8")
    before = _snapshot(eng_dir)

    cfg["save"](tmp_path, cfg["make"](1))

    assert eng_file.read_bytes() == eng_bytes
    after = _snapshot(eng_dir)
    new_keys = set(after) - set(before)
    assert len(new_keys) == 1
    new_key = Path(new_keys.pop())
    assert new_key.parts[-2:] == (cfg["dirname"], f"{cfg['prefix']}1.json")
    for k in before:
        assert after[k] == before[k]


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_save_blocked_draft_allowed_and_gate_stays_false(tmp_path: Path, kind: str) -> None:
    """save 只做 validate、不做 gate：未通过门禁的草稿也能保存，门禁结果由 evaluate 派生。"""
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    blocked = cfg["blocked"](1)
    cfg["validate"](blocked)

    path = cfg["save"](tmp_path, blocked)
    assert path.is_file()
    loaded = cfg["load"](tmp_path, "e1", 1)
    assert _canonical(loaded) == _canonical(blocked)

    gate = cfg["evaluate"](loaded)
    assert gate[cfg["ready_key"]] is False
    assert gate["blocked_reasons"]  # 有 blocker，但文件仍已落盘


def test_handover_drill_partial_actions_saved(tmp_path: Path) -> None:
    """只完成部分动作的演练草稿也允许保存（保留阻塞状态）。"""
    _seed_engagement(tmp_path)
    partial = _drill(1)
    partial["performed"] = ["use", "train"]
    path = hd.save_handover_drill(tmp_path, partial)
    assert path.is_file()
    gate = hd.evaluate_handover_drill(hd.load_handover_drill(tmp_path, "e1", 1))
    assert gate["ready_for_handover"] is False
    assert gate["missing_actions"] == ["troubleshoot", "restore"]


def test_capability_matrix_failed_items_saved(tmp_path: Path) -> None:
    """含 passed=False 能力的矩阵也能保存（草稿），gate 由 evaluate 派生。"""
    _seed_engagement(tmp_path)
    data = _matrix(1)
    data["roles"][0]["capabilities"][0]["passed"] = False
    path = cm.save_capability_matrix(tmp_path, data)
    assert path.is_file()
    gate = cm.evaluate_matrix(cm.load_capability_matrix(tmp_path, "e1", 1))
    assert gate["ready"] is False
    assert gate["blocked_reasons"] == ["capability_failed:builder:index_review:cap-1"]


def test_save_converts_bare_keyerror_to_error_code(tmp_path: Path, monkeypatch) -> None:
    """validate_* 若抛裸 KeyError（坏类型/缺键），存储层必须转成契约错误而非裸抛。"""
    _seed_engagement(tmp_path)

    def _boom(_data):
        raise KeyError("roles")

    monkeypatch.setattr(cm, "validate_matrix", _boom)
    with pytest.raises(cm.CapabilityError) as ei:
        cm.save_capability_matrix(tmp_path, _matrix(1))
    assert ei.value.code == "invalid"
    assert not _kind_dir(tmp_path, "capability").exists()

    monkeypatch.setattr(hd, "validate_handover_drill", _boom)
    with pytest.raises(hd.HandoverError) as ei2:
        hd.save_handover_drill(tmp_path, _drill(1))
    assert ei2.value.code == "invalid"
    assert not _kind_dir(tmp_path, "handover").exists()


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_exports_in_all(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    for name in ("save", "load", "list", "latest"):
        assert cfg[name].__name__ in cfg["mod"].__all__


# ===========================================================================
# 6. CLI：check
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_check_ready_json_exit_0(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    inp = _write_json(tmp_path / "in.json", cfg["make"](1))
    before = _snapshot(tmp_path)
    code, out, err = _run_cli([kind, "check", "--input", str(inp), "--json"])
    assert code == 0
    data = json.loads(out)
    assert set(data) == {"gate"}  # 固定 {"gate": ...} shape
    assert data["gate"][cfg["ready_key"]] is True
    assert data["gate"]["blocked_reasons"] == []
    assert err == ""
    assert _snapshot(tmp_path) == before  # check 不写盘


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_check_blocked_exit_1(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    inp = _write_json(tmp_path / "in.json", cfg["blocked"](1))
    code, out, err = _run_cli([kind, "check", "--input", str(inp), "--json"])
    assert code == 1
    data = json.loads(out)
    assert data["gate"][cfg["ready_key"]] is False
    assert data["gate"]["blocked_reasons"]
    assert err == ""


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_check_summary_exit_0(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    inp = _write_json(tmp_path / "in.json", cfg["make"](1))
    code, out, err = _run_cli([kind, "check", "--input", str(inp)])
    assert code == 0
    assert f"{cfg['ready_key']}: true" in out
    assert err == ""


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_check_missing_file_exit_2_no_traceback(tmp_path: Path, kind: str) -> None:
    code, out, err = _run_cli(
        [kind, "check", "--input", str(tmp_path / "missing.json"), "--json"]
    )
    assert code == 2
    assert out == ""
    assert "Traceback" not in err and "错误" in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_check_bad_json_exit_2_no_traceback(tmp_path: Path, kind: str) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    code, out, err = _run_cli([kind, "check", "--input", str(bad)])
    assert code == 2
    assert "Traceback" not in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_check_invalid_structure_exit_2(tmp_path: Path, kind: str) -> None:
    bad = _write_json(tmp_path / "bad.json", {"format_version": 1})
    code, out, err = _run_cli([kind, "check", "--input", str(bad), "--json"])
    assert code == 2
    assert "Traceback" not in err
    assert "invalid" in err


# ===========================================================================
# 7. CLI：save
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_success_writes_file_json(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "in.json", cfg["make"](1))
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1",
         "--input", str(inp), "--json"]
    )
    assert code == 0
    data = json.loads(out)
    assert data["engagement_id"] == "e1"
    assert data["version"] == 1
    assert data["gate"][cfg["ready_key"]] is True
    expected = _kind_dir(tmp_path, cfg["dirname"]) / f"{cfg['prefix']}1.json"
    assert Path(data["path"]) == expected
    assert expected.is_file()
    assert err == ""


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_blocked_draft_succeeds_exit_0(tmp_path: Path, kind: str) -> None:
    """save 只做 validate：未通过门禁的草稿也保存成功，但输出 gate 为 false。"""
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "in.json", cfg["blocked"](1))
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1",
         "--input", str(inp), "--json"]
    )
    assert code == 0
    data = json.loads(out)
    assert data["gate"][cfg["ready_key"]] is False
    assert (_kind_dir(tmp_path, cfg["dirname"]) / f"{cfg['prefix']}1.json").is_file()


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_summary_does_not_echo_input_text(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    item = cfg["make"](1)
    if kind == "capability":
        item["roles"][0]["capabilities"][0]["reviewer"] = "敏感原文不应出现在摘要"
        sensitive = "敏感原文不应出现在摘要"
    else:
        item["operator"] = "敏感原文不应出现在摘要"
        sensitive = "敏感原文不应出现在摘要"
    inp = _write_json(tmp_path / "in.json", item)
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp)]
    )
    assert code == 0
    assert sensitive not in out
    assert "version: 1" in out


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_conflict_exit_1_no_overwrite(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "in.json", cfg["make"](1))
    assert _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp)]
    )[0] == 0
    path = _kind_dir(tmp_path, cfg["dirname"]) / f"{cfg['prefix']}1.json"
    old = path.read_bytes()

    changed = cfg["make"](1)
    if kind == "capability":
        changed["roles"][0]["capabilities"][0]["expected_ref"] = "exp:changed"
    else:
        changed["verified_at"] = "2026-12-18T00:00:00Z"
    inp2 = _write_json(tmp_path / "in2.json", changed)
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp2)]
    )
    assert code == 1
    assert "version_conflict" in err
    assert "Traceback" not in err
    assert path.read_bytes() == old


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_engagement_mismatch_exit_2_no_write(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "in.json", cfg["make"](1))
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "other",
         "--input", str(inp)]
    )
    assert code == 2
    assert not _kind_dir(tmp_path, cfg["dirname"]).exists()
    assert "Traceback" not in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_unknown_engagement_exit_2(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    inp = _write_json(tmp_path / "in.json", cfg["make"](1, engagement_id="ghost"))
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "ghost",
         "--input", str(inp)]
    )
    assert code == 2
    assert "Traceback" not in err
    assert not (tmp_path / "fde").exists()


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_bad_input_exit_2_no_write(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    bad = cfg["make"](1)
    if kind == "capability":
        bad["roles"][0]["capabilities"][0]["checks"] = []
    else:
        bad["performed"] = []
    inp = _write_json(tmp_path / "bad.json", bad)
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(inp)]
    )
    assert code == 2
    assert not _kind_dir(tmp_path, cfg["dirname"]).exists()


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_bad_json_exit_2(tmp_path: Path, kind: str) -> None:
    _seed_engagement(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    code, out, err = _run_cli(
        [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1", "--input", str(bad)]
    )
    assert code == 2
    assert "Traceback" not in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_save_idempotent_same_content_exit_0(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    inp = _write_json(tmp_path / "in.json", cfg["make"](1))
    argv = [kind, "save", "--data-dir", str(tmp_path), "--engagement", "e1",
            "--input", str(inp), "--json"]
    assert _run_cli(argv)[0] == 0
    path = _kind_dir(tmp_path, cfg["dirname"]) / f"{cfg['prefix']}1.json"
    before = path.stat().st_mtime_ns
    code, out, err = _run_cli(argv)
    assert code == 0
    assert path.stat().st_mtime_ns == before


# ===========================================================================
# 8. CLI：show
# ===========================================================================


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_show_latest_and_specific_version(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    cfg["save"](tmp_path, cfg["make"](1))
    cfg["save"](tmp_path, cfg["make"](2))
    before = _snapshot(tmp_path)

    code, out, err = _run_cli(
        [kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1", "--json"]
    )
    assert code == 0
    data = json.loads(out)
    assert data["version"] == 2
    assert data[cfg["body_key"]]["version"] == 2
    assert data["gate"][cfg["ready_key"]] is True

    code1, out1, err1 = _run_cli(
        [kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1",
         "--version", "1", "--json"]
    )
    assert code1 == 0
    assert json.loads(out1)["version"] == 1
    assert _snapshot(tmp_path) == before  # show 不写盘


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_show_summary(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    cfg["save"](tmp_path, cfg["make"](1))
    code, out, err = _run_cli([kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 0
    assert "version: 1" in out
    assert f"{cfg['ready_key']}: true" in out


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_show_no_versions_exit_1(tmp_path: Path, kind: str) -> None:
    _seed_engagement(tmp_path)
    code, out, err = _run_cli([kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 1
    assert "Traceback" not in err
    assert out == ""


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_show_missing_version_exit_2(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    cfg["save"](tmp_path, cfg["make"](1))
    code, out, err = _run_cli(
        [kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1", "--version", "5"]
    )
    assert code == 2
    assert "Traceback" not in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_show_corrupt_exit_2(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    _seed_engagement(tmp_path)
    d = _kind_dir(tmp_path, cfg["dirname"])
    d.mkdir(parents=True)
    (d / f"{cfg['prefix']}1.json").write_text("{corrupt", encoding="utf-8")
    code, out, err = _run_cli([kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 2
    assert "Traceback" not in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_show_bad_version_arg_exit_2(tmp_path: Path, kind: str) -> None:
    _seed_engagement(tmp_path)
    code, out, err = _run_cli(
        [kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1", "--version", "abc"]
    )
    assert code == 2
    assert "Traceback" not in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_show_path_traversal_engagement_exit_2(tmp_path: Path, kind: str) -> None:
    code, out, err = _run_cli([kind, "show", "--data-dir", str(tmp_path), "--engagement", "../x"])
    assert code == 2
    assert "Traceback" not in err


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_check_show_readonly_does_not_create_data_dir(tmp_path: Path, kind: str) -> None:
    cfg = KINDS[kind]
    inp = _write_json(tmp_path / "in.json", cfg["make"](1))
    assert _run_cli([kind, "check", "--input", str(inp), "--json"])[0] == 0
    code, out, err = _run_cli([kind, "show", "--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 1
    assert not (tmp_path / "fde").exists()


# ===========================================================================
# 9. CLI：--help / 静态无 DB / 网络 / 实际备份恢复
# ===========================================================================


def test_cli_help_exit_0() -> None:
    code, out, err = _run_cli(["--help"])
    assert code == 0
    assert "capability" in out and "handover" in out


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_cli_kind_help_exit_0(kind: str) -> None:
    code, out, err = _run_cli([kind, "--help"])
    assert code == 0
    assert "check" in out and "save" in out and "show" in out


def test_cli_no_subcommand_exit_2() -> None:
    code, out, err = _run_cli([])
    assert code == 2


_CLI_PATH = REPO_ROOT / "scripts" / "fde_gates.py"

#: CLI 绝不允许的导入（DB / 网络 / 子进程）
_FORBIDDEN_CLI_IMPORTS = {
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
    "asyncio",
    "multiprocessing",
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names


def test_cli_imports_no_db_network_subprocess() -> None:
    imported = _imported_modules(_CLI_PATH)
    assert not (imported & _FORBIDDEN_CLI_IMPORTS), imported & _FORBIDDEN_CLI_IMPORTS


def test_cli_does_not_invoke_real_backup_or_restore_commands() -> None:
    """静态：CLI 源码不出现真实备份/恢复/数据库命令，也不调用 subprocess.run 之类。"""
    src = _CLI_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            assert name not in {"system", "popen", "run", "Popen", "check_output", "connect"}
    for marker in ("pg_dump", "pg_restore", "mysqldump", "mysql ", "rsync", "sqlite3 "):
        assert marker not in src, marker


def test_cli_main_is_callable_with_argv_list() -> None:
    """main(argv) 可由测试直接调用（无需 subprocess）。"""
    code, out, err = _run_cli(["--help"])
    assert code == 0
    assert isinstance(code, int)
