"""TASK-116：Template Catalog 版本化文件存储（v2/fde/template_store.py）单测。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import template_catalog as tc  # noqa: E402
from v2.fde import template_store as ts  # noqa: E402


# ---------------------------------------------------------------------------
# 合成 fixture
# ---------------------------------------------------------------------------


def _evidence(**overrides) -> dict:
    base = {
        "engagement_id": "e1",
        "customer_ref": "cust-a",
        "success": True,
        "evidence_ref": "ev:1",
        "verified_by": "reviewer@local",
        "notes": "",
    }
    base.update(overrides)
    return base


def _template(**overrides) -> dict:
    base = {
        "format_version": 1,
        "template_id": "tpl-1",
        "name": "index review template",
        "level": "pattern",
        "owner": "product-owner@local",
        "version": "1.0.0",
        "measured_at": "2026-12-17",
        "limitations": ["仅适用于索引评审"],
        "evaluation_ref": "eval:1",
        "upgrade_policy": "语义化版本，破坏性变更升主版本",
        "deprecation_policy": "弃用前提前一个版本公告",
        "product_feedback": {
            "knowledge_refs": [],
            "component_refs": [],
            "lesson_refs": [],
        },
        "reuse_evidence": [],
    }
    base.update(overrides)
    return base


def _accelerator(**overrides) -> dict:
    base = _template(
        template_id="tpl-acc",
        level="accelerator",
        product_feedback={
            "knowledge_refs": ["kb:1"],
            "component_refs": [],
            "lesson_refs": [],
        },
        reuse_evidence=[_evidence()],
    )
    base.update(overrides)
    return base


def _certified(**overrides) -> dict:
    base = _template(
        template_id="tpl-cert",
        level="certified_solution",
        product_feedback={
            "knowledge_refs": ["kb:1"],
            "component_refs": ["cmp:1"],
            "lesson_refs": [],
        },
        reuse_evidence=[
            _evidence(engagement_id="e1", customer_ref="cust-a", evidence_ref="ev:1"),
            _evidence(engagement_id="e2", customer_ref="cust-b", evidence_ref="ev:2"),
        ],
    )
    base.update(overrides)
    return base


def _path_for(data_dir: Path, template_id: str, version: str) -> Path:
    """独立重算存储路径（与实现同布局：templates/<sha256(id)>/<sha256(version)>.json）。"""
    tid = hashlib.sha256(template_id.encode("utf-8")).hexdigest()
    ver = hashlib.sha256(version.encode("utf-8")).hexdigest()
    return Path(data_dir) / "fde" / "template-catalog" / "templates" / tid / f"{ver}.json"


# ---------------------------------------------------------------------------
# 正例：保存 / 读取 / 列表 / 评估一致
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("builder", [_template, _accelerator, _certified])
def test_save_get_list_roundtrip(tmp_path: Path, builder):
    data = builder()
    original = copy.deepcopy(data)
    result = ts.save_template(tmp_path, data)

    assert data == original  # 不修改输入
    assert result["template_id"] == data["template_id"]
    assert result["version"] == data["version"]
    assert result["idempotent"] is False
    assert result["eligible"] is True
    assert result["blocked_reasons"] == []
    assert result["level"] == data["level"]

    path = Path(result["path"])
    assert path == _path_for(tmp_path, data["template_id"], data["version"])
    assert path.is_file()
    # 落在 <data_dir>/fde/template-catalog 下
    root = ts.store_root(tmp_path).resolve()
    assert root in path.resolve().parents

    # 文件内容为合法 UTF-8 JSON，读回 == 输入
    raw = path.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw) == data
    assert ts.get_template(tmp_path, data["template_id"], data["version"]) == data

    # 列表条目字段 + 评估结果与内核一致
    report = tc.evaluate_template(data)
    rows = ts.list_templates(tmp_path)
    assert len(rows) == 1
    row = rows[0]
    for key in ("template_id", "name", "level", "owner", "version", "measured_at",
                "eligible", "blocked_reasons", "successful_reuses", "distinct_customers",
                "path"):
        assert key in row
    assert row["eligible"] == report["eligible"]
    assert row["blocked_reasons"] == report["blocked_reasons"]
    assert row["successful_reuses"] == report["successful_reuses"]
    assert row["distinct_customers"] == report["distinct_customers"]
    assert row["level"] == data["level"]  # 不自动改 level


def test_save_does_not_change_level_even_when_not_eligible(tmp_path: Path):
    data = _accelerator(reuse_evidence=[], product_feedback={
        "knowledge_refs": [], "component_refs": [], "lesson_refs": []})
    data["level"] = "certified_solution"
    result = ts.save_template(tmp_path, data)
    assert result["eligible"] is False
    assert result["level"] == "certified_solution"
    assert result["blocked_reasons"] == [
        "product_feedback_missing",
        "insufficient_successful_reuses:0/2",
        "insufficient_distinct_customers:0/2",
    ]
    saved = ts.get_template(tmp_path, data["template_id"], data["version"])
    assert saved["level"] == "certified_solution"


def test_file_is_canonical_sorted_json(tmp_path: Path):
    data = _template(extra_unknown={"z": 1, "a": "中文"})
    result = ts.save_template(tmp_path, data)
    raw = Path(result["path"]).read_text(encoding="utf-8")
    expected = json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    assert raw == expected
    # 未知顶层键原样保留（不删不改）
    assert ts.get_template(tmp_path, data["template_id"], data["version"]) == data


def test_list_sorted_stably(tmp_path: Path):
    ts.save_template(tmp_path, _template(template_id="tpl-b", version="1.0.0"))
    ts.save_template(tmp_path, _template(template_id="tpl-a", version="2.0.0"))
    ts.save_template(tmp_path, _template(template_id="tpl-a", version="1.0.0"))
    rows = ts.list_templates(tmp_path)
    assert [(r["template_id"], r["version"]) for r in rows] == [
        ("tpl-a", "1.0.0"), ("tpl-a", "2.0.0"), ("tpl-b", "1.0.0"),
    ]


# ---------------------------------------------------------------------------
# 幂等 / 冲突 / 损坏
# ---------------------------------------------------------------------------


def test_same_version_same_content_idempotent_no_rewrite(tmp_path: Path):
    data = _template()
    first = ts.save_template(tmp_path, data)
    path = Path(first["path"])
    before = path.read_bytes()
    mtime_before = path.stat().st_mtime_ns
    second = ts.save_template(tmp_path, copy.deepcopy(data))
    assert second["idempotent"] is True
    assert second["path"] == first["path"]
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == mtime_before


def test_same_version_different_content_conflict_keeps_original(tmp_path: Path):
    data = _template()
    first = ts.save_template(tmp_path, data)
    path = Path(first["path"])
    before = path.read_bytes()
    changed = _template(name="changed name")
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.save_template(tmp_path, changed)
    assert exc.value.code == "version_conflict"
    assert path.read_bytes() == before
    assert ts.get_template(tmp_path, "tpl-1", "1.0.0")["name"] == data["name"]


def test_invalid_input_raises_invalid_without_echo(tmp_path: Path):
    bad = _template(owner="")
    bad["name"] = "SECRET-BODY-DO-NOT-ECHO"
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.save_template(tmp_path, bad)
    assert exc.value.code == "invalid"
    assert "SECRET-BODY-DO-NOT-ECHO" not in str(exc.value)
    assert not (ts.store_root(tmp_path)).exists()  # 校验失败不创建存储根


def test_non_dict_input_invalid(tmp_path: Path):
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.save_template(tmp_path, ["not", "a", "dict"])
    assert exc.value.code == "invalid"


def test_corrupt_file_not_overwritten_and_reported(tmp_path: Path):
    data = _template()
    path = _path_for(tmp_path, data["template_id"], data["version"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    before = path.read_bytes()

    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.save_template(tmp_path, data)
    assert exc.value.code == "corrupt"
    assert path.read_bytes() == before

    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.get_template(tmp_path, data["template_id"], data["version"])
    assert exc.value.code == "corrupt"

    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.list_templates(tmp_path)
    assert exc.value.code == "corrupt"
    assert path.read_bytes() == before  # 不修复不覆盖


@pytest.mark.parametrize("content", [
    "[]", '"str"', "null",
    json.dumps({"format_version": 1}),  # 不符合契约
])
def test_corrupt_structured_file(tmp_path: Path, content: str):
    data = _template()
    path = _path_for(tmp_path, data["template_id"], data["version"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.get_template(tmp_path, data["template_id"], data["version"])
    assert exc.value.code == "corrupt"
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.save_template(tmp_path, data)
    assert exc.value.code == "corrupt"


def test_misplaced_file_detected_as_corrupt(tmp_path: Path):
    """把 A 版本内容放到 B 版本路径下：必须判 corrupt（不静默当合法）。"""
    data = _template()
    ts.save_template(tmp_path, data)
    wrong_path = _path_for(tmp_path, data["template_id"], "9.9.9")
    wrong_path.parent.mkdir(parents=True, exist_ok=True)
    wrong_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.get_template(tmp_path, data["template_id"], "9.9.9")
    assert exc.value.code == "corrupt"
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.list_templates(tmp_path)
    assert exc.value.code == "corrupt"


def test_get_not_found_and_read_paths_do_not_create_dirs(tmp_path: Path):
    data_dir = tmp_path / "data"
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.get_template(data_dir, "tpl-1", "1.0.0")
    assert exc.value.code == "not_found"
    assert ts.list_templates(data_dir) == []
    assert not data_dir.exists()


def test_get_invalid_args(tmp_path: Path):
    for tid, ver in [("", "1"), ("  ", "1"), ("tpl", ""), (None, "1"), ("tpl", 1)]:
        with pytest.raises(ts.TemplateStoreError) as exc:
            ts.get_template(tmp_path, tid, ver)  # type: ignore[arg-type]
        assert exc.value.code == "invalid"


# ---------------------------------------------------------------------------
# 路径安全
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tid", [
    "../escape", "a/b", "a\\b", "..", "C:/Windows/System32", "CON", "NUL",
    "tpl with space", "模板-中文", "a" * 300,
])
def test_weird_ids_roundtrip_inside_root(tmp_path: Path, tid: str):
    data = _template(template_id=tid, version="v/../1")
    result = ts.save_template(tmp_path, data)
    path = Path(result["path"]).resolve()
    root = ts.store_root(tmp_path).resolve()
    assert root in path.parents
    assert ts.get_template(tmp_path, tid, "v/../1") == data
    rows = ts.list_templates(tmp_path)
    assert rows[0]["template_id"] == tid
    # 除存储根内预期的目录外，没有文件逃逸到 tmp_path 直下
    assert not any(p.is_file() for p in tmp_path.iterdir())


def test_similar_ids_do_not_collide(tmp_path: Path):
    ts.save_template(tmp_path, _template(template_id="tpl-1", version="1"))
    ts.save_template(tmp_path, _template(template_id="tpl-2", version="1"))
    ts.save_template(tmp_path, _template(template_id="tpl-1", version="2"))
    assert len(ts.list_templates(tmp_path)) == 3


# ---------------------------------------------------------------------------
# 过滤
# ---------------------------------------------------------------------------


def _seed(tmp_path: Path) -> None:
    ts.save_template(tmp_path, _template(template_id="tpl-p"))
    ts.save_template(tmp_path, _accelerator(template_id="tpl-a"))
    ts.save_template(tmp_path, _accelerator(
        template_id="tpl-a2", owner="other-owner@local",
        reuse_evidence=[_evidence(customer_ref="cust-z")],
    ))
    ts.save_template(tmp_path, _certified(template_id="tpl-c"))
    # 不 eligible 的 accelerator：客户 cust-x 但 success=False
    ts.save_template(tmp_path, _accelerator(
        template_id="tpl-a3",
        reuse_evidence=[_evidence(customer_ref="cust-x", success=False)],
    ))


def test_list_filters(tmp_path: Path):
    _seed(tmp_path)
    assert [r["template_id"] for r in ts.list_templates(tmp_path, level="accelerator")] == [
        "tpl-a", "tpl-a2", "tpl-a3"]
    assert [r["template_id"] for r in ts.list_templates(tmp_path, owner="other-owner@local")] == [
        "tpl-a2"]
    assert [r["template_id"] for r in ts.list_templates(tmp_path, customer="cust-b")] == [
        "tpl-c"]
    # 失败复用不计入 customer 匹配
    assert ts.list_templates(tmp_path, customer="cust-x") == []
    assert [r["template_id"] for r in ts.list_templates(tmp_path, eligible_only=True)] == [
        "tpl-a", "tpl-a2", "tpl-c", "tpl-p"]
    assert ts.list_templates(tmp_path, level="accelerator", customer="cust-z")[0][
        "template_id"] == "tpl-a2"
    assert ts.list_templates(tmp_path, level="nonexistent") == []


# ---------------------------------------------------------------------------
# 原子写 / 失败清理
# ---------------------------------------------------------------------------


def test_atomic_write_failure_cleans_tmp_and_leaves_no_target(tmp_path: Path, monkeypatch):
    data = _template()
    path = _path_for(tmp_path, data["template_id"], data["version"])

    def boom(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(ts.os, "replace", boom)
    with pytest.raises(ts.TemplateStoreError) as exc:
        ts.save_template(tmp_path, data)
    assert exc.value.code == "io_error"
    assert not path.exists()
    leftovers = [p for p in path.parent.iterdir() if p.name.startswith(".tmp-")]
    assert leftovers == []


def test_atomic_write_no_tmp_residue_on_success(tmp_path: Path):
    data = _template()
    result = ts.save_template(tmp_path, data)
    parent = Path(result["path"]).parent
    assert [p.name for p in parent.iterdir()] == [Path(result["path"]).name]
    assert not any("tmp" in p.name for p in ts.store_root(tmp_path).rglob("*"))


# ---------------------------------------------------------------------------
# 并发：锁
# ---------------------------------------------------------------------------


def test_threads_save_distinct_versions_no_loss(tmp_path: Path):
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        try:
            ts.save_template(tmp_path, _template(template_id="tpl-conc", version=f"1.0.{i}"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    rows = ts.list_templates(tmp_path)
    assert len(rows) == 12
    assert len({r["version"] for r in rows}) == 12


def test_threads_save_same_version_conflict_or_idempotent(tmp_path: Path):
    """同版本不同内容并发：只允许一个内容落盘，其余 conflict 或幂等；绝不覆盖。"""
    variants = [_template(template_id="tpl-same", version="1.0.0", name=f"n-{i}")
                for i in range(8)]
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(v: dict) -> None:
        try:
            r = ts.save_template(tmp_path, v)
            out = "idem" if r["idempotent"] else "created"
        except ts.TemplateStoreError as exc:
            out = exc.code
        with lock:
            outcomes.append(out)

    threads = [threading.Thread(target=worker, args=(v,)) for v in variants]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("created") == 1
    assert all(o in ("created", "idem", "version_conflict") for o in outcomes)
    saved = ts.get_template(tmp_path, "tpl-same", "1.0.0")
    assert saved["name"] in {v["name"] for v in variants}
    # 落盘的正是 created 的那个内容之一；再存它必须幂等
    assert ts.save_template(tmp_path, saved)["idempotent"] is True


def test_lock_file_under_root(tmp_path: Path):
    ts.save_template(tmp_path, _template())
    lock_path = ts.store_root(tmp_path) / ".template-catalog.lock"
    assert lock_path.is_file()
