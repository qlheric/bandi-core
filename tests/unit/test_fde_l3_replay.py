"""FDE L3/DBA 回放入场包校验与导入器测试（本地合成包；不连 DB、不执行 SQL/DDL）。

所有测试包均在 ``tmp_path`` 内构造，使用合成 schema / 查询 / ground truth；不读取任何真实数据。
"""
from __future__ import annotations

import ast
import copy
import hashlib
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import index_advisor as ia  # noqa: E402
from v2.fde import l3_replay as lrp  # noqa: E402
from scripts import fde_l3_replay as cli  # noqa: E402

_SENTINEL = object()


# ---------------------------------------------------------------------------
# 合成回放包构造
# ---------------------------------------------------------------------------
def _meta() -> dict:
    return {"format_version": 1, "source": "desensitized_replay", "engine": "postgresql"}


def _tables() -> dict:
    return {
        "syn_orders": {
            "row_estimate": 2_000_000,
            "columns": ["order_id", "customer_id", "status", "created_at"],
            "indexes": [
                {"name": "syn_orders_pkey", "columns": ["order_id"], "unique": True}
            ],
        },
        "syn_small_items": {
            "row_estimate": 5_000,
            "columns": ["item_id", "order_id", "sku"],
            "indexes": [],
        },
    }


def _queries() -> list[dict]:
    return [
        {
            "query_id": "q-001",
            "sql": (
                "-- synthetic desensitized replay -- "
                "SELECT order_id FROM syn_orders WHERE customer_id = 1 AND status = 'paid'"
            ),
            "statement_type": "select",
            "plan": [
                {
                    "node_type": "Seq Scan",
                    "table": "syn_orders",
                    "rows": 1_800_000,
                    "filter_columns": ["status"],
                    "join_columns": ["customer_id"],
                    "order_columns": [],
                    "selectivity": 0.05,
                }
            ],
        },
        {
            "query_id": "q-002",
            "sql": (
                "-- synthetic desensitized replay -- "
                "SELECT item_id FROM syn_small_items WHERE order_id = 1"
            ),
            "statement_type": "select",
            "plan": [
                {
                    "node_type": "Seq Scan",
                    "table": "syn_small_items",
                    "rows": 4_000,
                    "filter_columns": ["order_id"],
                    "join_columns": [],
                    "order_columns": [],
                    "selectivity": 0.01,
                }
            ],
        },
        {
            "query_id": "q-003",
            "sql": (
                "-- synthetic desensitized replay -- "
                "UPDATE syn_orders SET status = 'x' WHERE order_id = 1"
            ),
            "statement_type": "update",
            "plan": [],
        },
        {
            "query_id": "q-004",
            "sql": (
                "-- synthetic desensitized replay -- "
                "SELECT order_id FROM syn_orders WHERE created_at > '2026-01-01'"
            ),
            "statement_type": "select",
            "plan": [
                {
                    "node_type": "Seq Scan",
                    "table": "syn_orders",
                    "rows": 1_200_000,
                    "filter_columns": ["created_at"],
                    "join_columns": [],
                    "order_columns": [],
                    "selectivity": 0.02,
                }
            ],
        },
        {
            "query_id": "q-005",
            "sql": (
                "-- synthetic desensitized replay -- "
                "SELECT order_id FROM syn_orders WHERE order_id = 9"
            ),
            "statement_type": "select",
            "plan": [
                {
                    "node_type": "Index Scan",
                    "table": "syn_orders",
                    "rows": 1,
                    "filter_columns": ["order_id"],
                    "join_columns": [],
                    "order_columns": [],
                    "selectivity": 0.0001,
                }
            ],
        },
    ]


def _ground_truth() -> list[dict]:
    return [
        {
            "query_id": "q-001",
            "expected_action": "recommend",
            "expected_recommendations": [
                {"table": "syn_orders", "columns": ["customer_id", "status"]}
            ],
        },
        {"query_id": "q-002", "expected_action": "no_action", "expected_recommendations": []},
        {"query_id": "q-003", "expected_action": "reject_readonly", "expected_recommendations": []},
        {
            "query_id": "q-004",
            "expected_action": "recommend",
            "expected_recommendations": [
                {"table": "syn_orders", "columns": ["created_at"]}
            ],
        },
        {"query_id": "q-005", "expected_action": "no_action", "expected_recommendations": []},
    ]


def _json_bytes(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _jsonl_bytes(rows: list[dict]) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")


def _to_bytes(value, *, jsonl: bool = False) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return _jsonl_bytes(value) if jsonl else _json_bytes(value)


def _default_manifest(files_stats: dict[str, dict]) -> dict:
    return {
        "format_version": 1,
        "package_id": "l3-pkg-001",
        "source_kind": "desensitized_replay",
        "source_system": "合成脱敏回放数据集（本地测试）",
        "window": {
            "start": "2026-01-01T00:00:00+00:00",
            "end": "2026-02-01T00:00:00+00:00",
        },
        "owner": "合成数据 owner",
        "anonymization": {
            "method": "synthetic-anonymization",
            "reviewed_by": "合成脱敏复核人",
            "reviewed_at": "2026-02-02T00:00:00+00:00",
        },
        "dba_review": {
            "reviewer": "合成 DBA",
            "role": "DBA",
            "reviewed_at": "2026-02-03T00:00:00+00:00",
            "decision": "approved",
        },
        "contains_raw_customer_data": False,
        "files": files_stats,
    }


def _manifest_mutator(fn):
    """返回一个“深拷贝默认 manifest 后原地改”的可调用对象。"""

    def _apply(manifest: dict) -> dict:
        changed = copy.deepcopy(manifest)
        fn(changed)
        return changed

    return _apply


def _write_package(
    base: Path,
    *,
    meta=_SENTINEL,
    tables=_SENTINEL,
    queries=_SENTINEL,
    ground_truth=_SENTINEL,
    manifest=_SENTINEL,
    write_manifest: bool = True,
) -> Path:
    """在 base 写合成回放包；值为 None 表示不写该数据文件；bytes/str 原样写入。"""
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    values = {
        "meta.json": _meta() if meta is _SENTINEL else meta,
        "tables.json": _tables() if tables is _SENTINEL else tables,
        "queries.jsonl": _queries() if queries is _SENTINEL else queries,
        "ground_truth.jsonl": _ground_truth() if ground_truth is _SENTINEL else ground_truth,
    }
    files_stats: dict[str, dict] = {}
    for name in ("meta.json", "tables.json", "queries.jsonl", "ground_truth.jsonl"):
        value = values[name]
        if value is None:
            continue
        raw = _to_bytes(value, jsonl=name.endswith(".jsonl"))
        (base / name).write_bytes(raw)
        files_stats[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    if write_manifest:
        if manifest is _SENTINEL:
            manifest_value = _default_manifest(files_stats)
        elif callable(manifest):
            manifest_value = manifest(_default_manifest(files_stats))
        else:
            manifest_value = manifest
        if isinstance(manifest_value, (bytes, bytearray)):
            (base / "manifest.json").write_bytes(bytes(manifest_value))
        elif isinstance(manifest_value, str):
            (base / "manifest.json").write_bytes(manifest_value.encode("utf-8"))
        else:
            (base / "manifest.json").write_bytes(_json_bytes(manifest_value))
    return base


def _dir_snapshot(base: Path) -> dict[str, bytes]:
    """记录目录内全部文件字节/目录/符号链接；忽略 Python 缓存副产品。"""
    snap: dict[str, bytes] = {}
    if not base.exists():
        return snap
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base)
        if any(part in {"__pycache__", ".pytest_cache"} for part in rel.parts):
            continue
        key = rel.as_posix()
        if p.is_symlink():
            snap[key] = b"<symlink>"
        elif p.is_dir():
            snap[key + "/"] = b"<dir>"
        elif p.is_file():
            snap[key] = p.read_bytes()
    return snap


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")


# ---------------------------------------------------------------------------
# 正常包：加载 / 校验 / 评估 / 只读
# ---------------------------------------------------------------------------
def test_valid_package_load_evaluate_and_readonly(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg")
    before = _dir_snapshot(tmp_path)

    loaded = lrp.load_replay_package(pkg)
    manifest = loaded["manifest"]
    assert manifest["package_id"] == "l3-pkg-001"
    assert loaded["manifest_sha256"] == hashlib.sha256(
        (pkg / "manifest.json").read_bytes()
    ).hexdigest()
    assert loaded["input"]["source"] == "desensitized_replay"
    assert [q["query_id"] for q in loaded["input"]["queries"]] == [
        "q-001",
        "q-002",
        "q-003",
        "q-004",
        "q-005",
    ]
    assert list(loaded["ground_truth"]) == ["q-001", "q-002", "q-003", "q-004", "q-005"]
    assert [c["case_id"] for c in loaded["cases"]] == [
        "q-001",
        "q-002",
        "q-003",
        "q-004",
        "q-005",
    ]
    assert all(c["source"] == "desensitized_replay" for c in loaded["cases"])
    assert loaded["cases"][0]["ground_truth"] == {
        "expected_action": "recommend",
        "expected_recommendations": [
            {"table": "syn_orders", "columns": ["customer_id", "status"]}
        ],
    }
    assert loaded["cases"][0]["tables"] == loaded["input"]["tables"]
    assert loaded["cases"][2]["statement_type"] == "update"
    assert loaded["cases"][2]["plan"] == []

    direct = ia.evaluate_cases(copy.deepcopy(loaded["cases"]))
    assert loaded["metrics"] == direct["metrics"]
    assert loaded["negative_controls"] == direct["negative_controls"]

    metrics = loaded["metrics"]
    assert metrics["total_cases"] == 5
    assert metrics["tp"] == 2
    assert metrics["fp"] == 0
    assert metrics["fn"] == 0
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == 1.0
    assert metrics["f1"] == 1.0
    assert metrics["verdict_matches"] == 5
    assert metrics["accuracy"] == 1.0
    assert loaded["negative_controls"] == {
        "total": 3,
        "passed": 3,
        "all_passed": True,
        "failed_case_ids": [],
    }
    json.dumps(loaded, ensure_ascii=False, allow_nan=False)

    result = lrp.evaluate_replay_package(pkg)
    assert result["format_version"] == 1
    assert result["package_id"] == "l3-pkg-001"
    assert result["validated"] is True
    assert result["source"] == "desensitized_replay"
    assert result["dba_reviewed"] is True
    assert result["dba_review"] == {
        "reviewer": manifest["dba_review"]["reviewer"],
        "role": manifest["dba_review"]["role"],
        "reviewed_at": manifest["dba_review"]["reviewed_at"],
        "decision": "approved",
    }
    assert result["contains_raw_customer_data"] is False
    assert result["l3_acceptance"] is False
    assert result["l3_acceptance_note"] == lrp.L3_ACCEPTANCE_NOTE
    assert "独立 DBA/人复核" in result["l3_acceptance_note"]
    assert result["metrics"] == loaded["metrics"]
    assert result["negative_controls"] == loaded["negative_controls"]
    assert result["case_count"] == 5
    assert len(result["manifest_sha256"]) == 64
    assert result["manifest_sha256"] == loaded["manifest_sha256"]
    assert result["files"] == manifest["files"]
    assert "non_claims" not in result
    json.dumps(result, ensure_ascii=False, allow_nan=False)

    summary = lrp.validate_replay_package(pkg)
    assert summary == {
        "validated": True,
        "package_id": "l3-pkg-001",
        "dba_reviewed": True,
        "contains_raw_customer_data": False,
        "file_count": 4,
        "query_count": 5,
        "ground_truth_count": 5,
        "errors": [],
    }

    assert _dir_snapshot(tmp_path) == before


def test_manifest_cannot_claim_l3_acceptance(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path / "pkg",
        manifest=_manifest_mutator(
            lambda m: m.update({"l3_acceptance": True, "dba_reviewed": True})
        ),
    )
    result = lrp.evaluate_replay_package(pkg)
    assert result["l3_acceptance"] is False
    assert result["validated"] is True
    assert result["dba_reviewed"] is True


def test_unknown_top_level_manifest_key_and_unrelated_package_files_ignored(
    tmp_path: Path,
) -> None:
    pkg = _write_package(
        tmp_path / "pkg",
        manifest=_manifest_mutator(lambda m: m.__setitem__("extra_note", "ignored")),
    )
    (pkg / "notes.txt").write_text("unrelated", encoding="utf-8")
    (pkg / "extra_bad.jsonl").write_text("{not json\n", encoding="utf-8")
    loaded = lrp.load_replay_package(pkg)
    assert loaded["manifest"]["extra_note"] == "ignored"
    assert [c["case_id"] for c in loaded["cases"]] == [
        "q-001",
        "q-002",
        "q-003",
        "q-004",
        "q-005",
    ]


def test_blank_lines_in_jsonl_skipped(tmp_path: Path) -> None:
    gt = (
        "\n"
        + "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in _ground_truth())
        + "\n  \n"
    )
    pkg = _write_package(tmp_path / "pkg", ground_truth=gt)
    loaded = lrp.load_replay_package(pkg)
    assert len(loaded["ground_truth"]) == 5
    assert len(loaded["cases"]) == 5


def test_metrics_reflect_ground_truth_mismatch(tmp_path: Path) -> None:
    gt = _ground_truth()
    gt[0]["expected_recommendations"] = [
        {"table": "syn_orders", "columns": ["status", "customer_id"]}
    ]
    pkg = _write_package(tmp_path / "pkg", ground_truth=gt)
    result = lrp.evaluate_replay_package(pkg)
    metrics = result["metrics"]
    assert metrics["tp"] == 1
    assert metrics["fp"] == 1
    assert metrics["fn"] == 1
    assert metrics["precision"] == 0.5
    assert metrics["recall"] == 0.5
    assert metrics["f1"] == 0.5
    assert metrics["verdict_matches"] == 5
    assert result["negative_controls"]["all_passed"] is True
    assert result["negative_controls"]["total"] == 3


def test_window_both_naive_accepted(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path / "pkg",
        manifest=_manifest_mutator(
            lambda m: m.__setitem__(
                "window",
                {"start": "2026-01-01T00:00:00", "end": "2026-02-01T00:00:00"},
            )
        ),
    )
    assert lrp.validate_replay_package(pkg)["validated"] is True


# ---------------------------------------------------------------------------
# 坏包：包目录 / manifest 文件本身
# ---------------------------------------------------------------------------
def test_missing_or_invalid_package_dir_rejected(tmp_path: Path) -> None:
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(tmp_path / "missing")
    assert exc.value.code == "invalid"

    afile = tmp_path / "afile.txt"
    afile.write_text("x", encoding="utf-8")
    with pytest.raises(lrp.ReplayPackageError) as exc2:
        lrp.load_replay_package(afile)
    assert exc2.value.code == "invalid"

    for bad in (None, "", 123, b"path"):
        with pytest.raises(lrp.ReplayPackageError) as exc3:
            lrp.load_replay_package(bad)
        assert exc3.value.code == "invalid"


def test_missing_manifest_rejected(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg", write_manifest=False)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "manifest.json" in str(exc.value)


def test_manifest_symlink_rejected(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg")
    manifest_bytes = (pkg / "manifest.json").read_bytes()
    (pkg / "manifest.json").unlink()
    outside = tmp_path / "outside_manifest.json"
    outside.write_bytes(manifest_bytes)
    _symlink_or_skip(pkg / "manifest.json", outside)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "符号链接" in str(exc.value)


def test_manifest_directory_rejected(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg", write_manifest=False)
    (pkg / "manifest.json").mkdir()
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "manifest.json" in str(exc.value)


@pytest.mark.parametrize(
    "raw",
    [
        b"{not json",
        b"[1, 2, 3]",
        b'"just a string"',
        b"123",
        b"null",
        b"\xff\xfe\x00bad",
    ],
)
def test_manifest_bad_json_or_non_object_rejected(tmp_path: Path, raw: bytes) -> None:
    pkg = _write_package(tmp_path / "pkg", manifest=raw)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


# ---------------------------------------------------------------------------
# 坏包：manifest 字段
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "field",
    [
        "format_version",
        "package_id",
        "source_kind",
        "source_system",
        "window",
        "owner",
        "anonymization",
        "dba_review",
        "contains_raw_customer_data",
        "files",
    ],
)
def test_manifest_missing_required_field_rejected(tmp_path: Path, field: str) -> None:
    pkg = _write_package(
        tmp_path / "pkg", manifest=_manifest_mutator(lambda m: m.pop(field))
    )
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert field in str(exc.value)


@pytest.mark.parametrize(
    "label, mutate",
    [
        ("format_version_2", lambda m: m.__setitem__("format_version", 2)),
        ("format_version_0", lambda m: m.__setitem__("format_version", 0)),
        ("format_version_str", lambda m: m.__setitem__("format_version", "1")),
        ("format_version_bool", lambda m: m.__setitem__("format_version", True)),
        ("format_version_none", lambda m: m.__setitem__("format_version", None)),
        ("package_id_empty", lambda m: m.__setitem__("package_id", "")),
        ("package_id_blank", lambda m: m.__setitem__("package_id", "   ")),
        ("package_id_int", lambda m: m.__setitem__("package_id", 1)),
        ("source_kind_synthetic", lambda m: m.__setitem__("source_kind", "synthetic")),
        ("source_kind_none", lambda m: m.__setitem__("source_kind", None)),
        ("source_system_empty", lambda m: m.__setitem__("source_system", "")),
        ("source_system_blank", lambda m: m.__setitem__("source_system", "  ")),
        ("source_system_int", lambda m: m.__setitem__("source_system", 5)),
        ("owner_empty", lambda m: m.__setitem__("owner", "")),
        ("owner_list", lambda m: m.__setitem__("owner", ["x"])),
        ("window_list", lambda m: m.__setitem__("window", [])),
        ("window_missing_start", lambda m: m["window"].pop("start")),
        ("window_missing_end", lambda m: m["window"].pop("end")),
        ("window_bad_start", lambda m: m["window"].__setitem__("start", "not-a-date")),
        ("window_bad_end", lambda m: m["window"].__setitem__("end", 123)),
        ("window_equal", lambda m: m["window"].__setitem__("end", m["window"]["start"])),
        (
            "window_inverted",
            lambda m: m["window"].__setitem__("end", "2025-12-31T23:59:59+00:00"),
        ),
        (
            "window_mixed_tz",
            lambda m: m["window"].__setitem__("start", "2026-01-01T00:00:00"),
        ),
    ],
)
def test_manifest_bad_scalar_and_window_fields_rejected(tmp_path: Path, label, mutate) -> None:
    pkg = _write_package(
        tmp_path / "pkg", manifest=_manifest_mutator(mutate)
    )
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "manifest." in str(exc.value)


@pytest.mark.parametrize(
    "label, mutate",
    [
        ("anon_not_dict", lambda m: m.__setitem__("anonymization", [])),
        ("anon_missing_method", lambda m: m["anonymization"].pop("method")),
        ("anon_method_empty", lambda m: m["anonymization"].__setitem__("method", "")),
        ("anon_method_int", lambda m: m["anonymization"].__setitem__("method", 1)),
        ("anon_missing_reviewed_by", lambda m: m["anonymization"].pop("reviewed_by")),
        ("anon_reviewed_by_blank", lambda m: m["anonymization"].__setitem__("reviewed_by", " ")),
        ("anon_missing_reviewed_at", lambda m: m["anonymization"].pop("reviewed_at")),
        ("anon_bad_reviewed_at", lambda m: m["anonymization"].__setitem__("reviewed_at", "oops")),
        ("dba_not_dict", lambda m: m.__setitem__("dba_review", [])),
        ("dba_missing_reviewer", lambda m: m["dba_review"].pop("reviewer")),
        ("dba_reviewer_empty", lambda m: m["dba_review"].__setitem__("reviewer", "")),
        ("dba_reviewer_int", lambda m: m["dba_review"].__setitem__("reviewer", 7)),
        ("dba_missing_role", lambda m: m["dba_review"].pop("role")),
        ("dba_role_blank", lambda m: m["dba_review"].__setitem__("role", "  ")),
        ("dba_missing_reviewed_at", lambda m: m["dba_review"].pop("reviewed_at")),
        ("dba_bad_reviewed_at", lambda m: m["dba_review"].__setitem__("reviewed_at", "oops")),
        ("dba_decision_pending", lambda m: m["dba_review"].__setitem__("decision", "pending")),
        ("dba_decision_empty", lambda m: m["dba_review"].__setitem__("decision", "")),
        ("dba_decision_upper", lambda m: m["dba_review"].__setitem__("decision", "APPROVED")),
        ("dba_decision_missing", lambda m: m["dba_review"].pop("decision")),
        ("raw_true", lambda m: m.__setitem__("contains_raw_customer_data", True)),
        ("raw_none", lambda m: m.__setitem__("contains_raw_customer_data", None)),
        ("raw_zero", lambda m: m.__setitem__("contains_raw_customer_data", 0)),
        ("raw_str", lambda m: m.__setitem__("contains_raw_customer_data", "false")),
    ],
)
def test_manifest_bad_anonymization_dba_review_and_flag_rejected(
    tmp_path: Path, label, mutate
) -> None:
    pkg = _write_package(tmp_path / "pkg", manifest=_manifest_mutator(mutate))
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "manifest." in str(exc.value)


@pytest.mark.parametrize(
    "label, mutate",
    [
        ("files_not_dict", lambda m: m.__setitem__("files", [])),
        ("files_missing_one", lambda m: m["files"].pop("ground_truth.jsonl")),
        (
            "files_extra_key",
            lambda m: m["files"].__setitem__(
                "extra.json", {"sha256": "0" * 64, "bytes": 0}
            ),
        ),
        (
            "files_extra_manifest_key",
            lambda m: m["files"].__setitem__(
                "manifest.json", {"sha256": "0" * 64, "bytes": 0}
            ),
        ),
        ("files_entry_not_dict", lambda m: m["files"].__setitem__("meta.json", [])),
        ("files_sha_missing", lambda m: m["files"]["meta.json"].pop("sha256")),
        ("files_sha_short", lambda m: m["files"]["meta.json"].__setitem__("sha256", "0" * 63)),
        ("files_sha_upper", lambda m: m["files"]["meta.json"].__setitem__("sha256", "A" * 64)),
        ("files_sha_nonhex", lambda m: m["files"]["meta.json"].__setitem__("sha256", "z" * 64)),
        ("files_sha_int", lambda m: m["files"]["meta.json"].__setitem__("sha256", 1)),
        ("files_bytes_missing", lambda m: m["files"]["meta.json"].pop("bytes")),
        ("files_bytes_negative", lambda m: m["files"]["meta.json"].__setitem__("bytes", -1)),
        ("files_bytes_bool", lambda m: m["files"]["meta.json"].__setitem__("bytes", True)),
        ("files_bytes_float", lambda m: m["files"]["meta.json"].__setitem__("bytes", 1.0)),
        ("files_bytes_str", lambda m: m["files"]["meta.json"].__setitem__("bytes", "1")),
    ],
)
def test_manifest_bad_files_section_rejected(tmp_path: Path, label, mutate) -> None:
    pkg = _write_package(tmp_path / "pkg", manifest=_manifest_mutator(mutate))
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "manifest.files" in str(exc.value)


def test_manifest_errors_do_not_echo_values(tmp_path: Path) -> None:
    marker = "SECRET_MARKER_MANIFEST_108"
    pkg = _write_package(
        tmp_path / "pkg",
        manifest=_manifest_mutator(
            lambda m: m["dba_review"].__setitem__("decision", marker)
        ),
    )
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    msg = str(exc.value)
    assert "manifest.dba_review.decision" in msg
    assert marker not in msg
    assert len(msg) < 300
    assert "\n" not in msg


# ---------------------------------------------------------------------------
# 坏包：数据文件缺失 / symlink / 哈希 / 字节数 / 大小
# ---------------------------------------------------------------------------
def test_missing_data_file_rejected(tmp_path: Path) -> None:
    for missing in ("meta.json", "tables.json", "queries.jsonl", "ground_truth.jsonl"):
        pkg = _write_package(tmp_path / f"pkg-{missing}")
        (pkg / missing).unlink()
        with pytest.raises(lrp.ReplayPackageError) as exc:
            lrp.load_replay_package(pkg)
        assert exc.value.code == "integrity_error"
        assert missing in str(exc.value)


def test_symlink_data_file_rejected_even_inside_package(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg")
    for name in ("meta.json", "tables.json", "queries.jsonl", "ground_truth.jsonl"):
        target = pkg / (name + ".real")
        (pkg / name).rename(target)
        _symlink_or_skip(pkg / name, target)
        with pytest.raises(lrp.ReplayPackageError) as exc:
            lrp.load_replay_package(pkg)
        assert exc.value.code == "integrity_error"
        assert "符号链接" in str(exc.value)
        (pkg / name).unlink()
        target.rename(pkg / name)


def test_hash_mismatch_rejected_without_echoing_content(tmp_path: Path) -> None:
    marker = "SECRET_MARKER_HASH_108"
    for name in ("meta.json", "tables.json", "queries.jsonl", "ground_truth.jsonl"):
        pkg = _write_package(tmp_path / f"pkg-{name}")
        raw = (pkg / name).read_bytes()
        (pkg / name).write_bytes(raw + b"\n" + marker.encode("utf-8") + b"\n")
        with pytest.raises(lrp.ReplayPackageError) as exc:
            lrp.load_replay_package(pkg)
        assert exc.value.code == "integrity_error"
        assert name in str(exc.value)
        assert marker not in str(exc.value)


def test_manifest_sha256_mismatch_rejected(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path / "pkg",
        manifest=_manifest_mutator(
            lambda m: m["files"]["tables.json"].__setitem__("sha256", "0" * 64)
        ),
    )
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "integrity_error"
    assert "tables.json" in str(exc.value)


def test_manifest_bytes_mismatch_rejected(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path / "pkg",
        manifest=_manifest_mutator(
            lambda m: m["files"]["queries.jsonl"].__setitem__(
                "bytes", m["files"]["queries.jsonl"]["bytes"] + 1
            )
        ),
    )
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "integrity_error"
    assert "queries.jsonl" in str(exc.value)


def test_file_size_limit_rejected(tmp_path: Path, monkeypatch) -> None:
    pkg = _write_package(tmp_path / "pkg")
    manifest_size = (pkg / "manifest.json").stat().st_size
    monkeypatch.setattr(lrp, "MAX_REPLAY_FILE_BYTES", manifest_size + 1)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code in ("invalid", "integrity_error")
    assert "上限" in str(exc.value)


# ---------------------------------------------------------------------------
# 坏包：meta / tables / queries
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "meta",
    [
        {"format_version": 1, "source": "synthetic", "engine": "postgresql"},
        {"format_version": 1, "source": "counterfactual", "engine": "postgresql"},
        {"format_version": 1, "engine": "postgresql"},
        {"format_version": 1, "source": "", "engine": "postgresql"},
        {"format_version": 1, "source": None, "engine": "postgresql"},
        {"format_version": 1, "source": "desensitized_replay", "engine": 123},
        {"format_version": 1, "source": "desensitized_replay", "extra": "x"},
        {"format_version": 2, "source": "desensitized_replay", "engine": "postgresql"},
        "{not json",
        "[1, 2, 3]",
    ],
)
def test_meta_source_or_schema_rejected(tmp_path: Path, meta) -> None:
    pkg = _write_package(tmp_path / "pkg", meta=meta)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


def test_tables_bad_schema_rejected(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path / "pkg", tables={"syn_orders": {"row_estimate": "big"}}
    )
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


def test_queries_duplicate_query_id_rejected(tmp_path: Path) -> None:
    queries = _queries()
    queries.append(copy.deepcopy(queries[0]))
    pkg = _write_package(tmp_path / "pkg", queries=queries)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


def test_queries_bad_json_line_rejected_without_echoing_line(tmp_path: Path) -> None:
    marker = "SECRET_MARKER_QUERY_108"
    text = (
        json.dumps(_queries()[0], ensure_ascii=False)
        + "\n"
        + '{"query_id": "'
        + marker
        + '" oops\n'
    )
    pkg = _write_package(tmp_path / "pkg", queries=text)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert marker not in str(exc.value)


def test_deeply_nested_json_rejected_as_replay_error(tmp_path: Path) -> None:
    deep = "[" * 5000 + "]" * 5000

    pkg_manifest = _write_package(tmp_path / "pkg-manifest", manifest=deep)
    with pytest.raises(lrp.ReplayPackageError) as exc1:
        lrp.load_replay_package(pkg_manifest)
    assert exc1.value.code == "invalid"

    pkg_gt = _write_package(tmp_path / "pkg-gt", ground_truth=deep + "\n")
    with pytest.raises(lrp.ReplayPackageError) as exc2:
        lrp.load_replay_package(pkg_gt)
    assert exc2.value.code == "invalid"

    pkg_queries = _write_package(tmp_path / "pkg-queries", queries=deep + "\n")
    with pytest.raises(lrp.ReplayPackageError) as exc3:
        lrp.load_replay_package(pkg_queries)
    assert exc3.value.code == "invalid"

    pkg_meta = _write_package(tmp_path / "pkg-meta", meta=deep)
    with pytest.raises(lrp.ReplayPackageError) as exc4:
        lrp.load_replay_package(pkg_meta)
    assert exc4.value.code == "invalid"


# ---------------------------------------------------------------------------
# 坏包：ground_truth
# ---------------------------------------------------------------------------
def test_ground_truth_missing_query_rejected(tmp_path: Path) -> None:
    rows = _ground_truth()
    rows.pop()
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "缺少" in str(exc.value)


def test_ground_truth_extra_query_rejected(tmp_path: Path) -> None:
    rows = _ground_truth()
    rows.append(
        {"query_id": "q-extra", "expected_action": "no_action", "expected_recommendations": []}
    )
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "多余" in str(exc.value)


def test_ground_truth_duplicate_query_id_rejected(tmp_path: Path) -> None:
    rows = _ground_truth()
    rows.append(copy.deepcopy(rows[0]))
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "重复 query_id" in str(exc.value)


@pytest.mark.parametrize(
    "action",
    ["maybe", "", None, 1, ["recommend"], "RECOMMEND"],
)
def test_ground_truth_bad_action_rejected(tmp_path: Path, action) -> None:
    rows = _ground_truth()
    rows[0]["expected_action"] = action
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "expected_action" in str(exc.value)


def test_ground_truth_missing_action_rejected(tmp_path: Path) -> None:
    rows = _ground_truth()
    rows[0].pop("expected_action")
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize(
    "index, recs",
    [
        (0, []),  # recommend 必须非空
        (1, [{"table": "syn_orders", "columns": ["status"]}]),  # no_action 必须空
        (2, [{"table": "syn_orders", "columns": ["status"]}]),  # reject_readonly 必须空
    ],
)
def test_ground_truth_action_recommendation_consistency_rejected(
    tmp_path: Path, index: int, recs: list
) -> None:
    rows = _ground_truth()
    rows[index]["expected_recommendations"] = recs
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize(
    "bad_recs",
    [
        "not-list",
        None,
        [{"table": "", "columns": ["status"]}],
        [{"table": "   ", "columns": ["status"]}],
        [{"table": 1, "columns": ["status"]}],
        [{"columns": ["status"]}],
        [{"table": "syn_orders", "columns": []}],
        [{"table": "syn_orders", "columns": "status"}],
        [{"table": "syn_orders"}],
        [{"table": "syn_orders", "columns": [""]}],
        [{"table": "syn_orders", "columns": ["  "]}],
        [{"table": "syn_orders", "columns": [1]}],
        ["not-dict"],
    ],
)
def test_ground_truth_bad_recommendations_rejected(tmp_path: Path, bad_recs) -> None:
    rows = _ground_truth()
    rows[0]["expected_action"] = "recommend"
    rows[0]["expected_recommendations"] = bad_recs
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


@pytest.mark.parametrize(
    "raw",
    [
        b"{not json\n",
        b"[1, 2, 3]\n",
        b'"just a string"\n',
        b"123\n",
        b"\xff\xfe\x00bad",
        b"",
        b"\n\n   \n",
    ],
)
def test_ground_truth_bad_json_or_non_object_rejected(tmp_path: Path, raw: bytes) -> None:
    pkg = _write_package(tmp_path / "pkg", ground_truth=raw)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"


def test_ground_truth_bad_json_line_no_echo(tmp_path: Path) -> None:
    marker = "SECRET_MARKER_GT_108"
    raw = (
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in _ground_truth())
        + '{"query_id": "'
        + marker
        + '" oops\n'
    )
    pkg = _write_package(tmp_path / "pkg", ground_truth=raw)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    msg = str(exc.value)
    assert exc.value.code == "invalid"
    assert "第 6 行" in msg
    assert marker not in msg
    assert len(msg) < 300
    assert "\n" not in msg


@pytest.mark.parametrize("bad_qid", [None, "", "   ", 1])
def test_ground_truth_missing_or_bad_query_id_rejected(tmp_path: Path, bad_qid) -> None:
    rows = _ground_truth()
    if bad_qid is None:
        rows[0].pop("query_id")
    else:
        rows[0]["query_id"] = bad_qid
    pkg = _write_package(tmp_path / "pkg", ground_truth=rows)
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.load_replay_package(pkg)
    assert exc.value.code == "invalid"
    assert "query_id" in str(exc.value)


# ---------------------------------------------------------------------------
# 公共 API / 导出
# ---------------------------------------------------------------------------
def test_validate_manifest_public_api_and_exports() -> None:
    files_stats = {
        name: {"sha256": hashlib.sha256(b"x").hexdigest(), "bytes": 1}
        for name in ("meta.json", "tables.json", "queries.jsonl", "ground_truth.jsonl")
    }
    manifest = _default_manifest(files_stats)
    assert lrp.validate_manifest(manifest) == manifest

    bad = copy.deepcopy(manifest)
    bad["dba_review"].pop("reviewer")
    with pytest.raises(lrp.ReplayPackageError) as exc:
        lrp.validate_manifest(bad)
    assert exc.value.code == "invalid"
    assert "manifest.dba_review.reviewer" in str(exc.value)

    with pytest.raises(lrp.ReplayPackageError) as exc2:
        lrp.validate_manifest([])
    assert exc2.value.code == "invalid"

    assert issubclass(lrp.ReplayPackageError, Exception)
    assert set(lrp.__all__) == {
        "ReplayPackageError",
        "validate_manifest",
        "load_replay_package",
        "validate_replay_package",
        "evaluate_replay_package",
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def test_cli_validate_json_exit_0(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg")
    code, out, err = _run_cli(["validate", "--package", str(pkg), "--json"])
    assert code == 0
    assert err == ""
    data = json.loads(out)
    assert data == lrp.validate_replay_package(pkg)
    assert data["validated"] is True
    assert data["dba_reviewed"] is True
    assert data["contains_raw_customer_data"] is False
    assert data["file_count"] == 4
    assert data["query_count"] == 5
    assert data["ground_truth_count"] == 5
    assert data["errors"] == []


def test_cli_evaluate_json_exit_0(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg")
    code, out, err = _run_cli(["evaluate", "--package", str(pkg), "--json"])
    assert code == 0
    assert err == ""
    data = json.loads(out)
    assert data["validated"] is True
    assert data["package_id"] == "l3-pkg-001"
    assert data["source"] == "desensitized_replay"
    assert data["dba_reviewed"] is True
    assert data["dba_review"]["decision"] == "approved"
    assert data["contains_raw_customer_data"] is False
    assert data["l3_acceptance"] is False
    assert data["l3_acceptance_note"] == lrp.L3_ACCEPTANCE_NOTE
    assert data["case_count"] == 5
    assert data["metrics"]["tp"] == 2
    assert data["negative_controls"]["all_passed"] is True
    assert len(data["manifest_sha256"]) == 64


def test_cli_summaries_exit_0_and_no_raw_content(tmp_path: Path) -> None:
    queries = _queries()
    queries[0]["sql"] = (
        "-- synthetic -- SELECT order_id FROM syn_orders WHERE status = 'SQL_MARKER_108'"
    )
    gt = _ground_truth()
    gt[0]["dba_note"] = "GT_MARKER_108"
    pkg = _write_package(tmp_path / "pkg", queries=queries, ground_truth=gt)

    code, out, err = _run_cli(["validate", "--package", str(pkg)])
    assert code == 0
    assert err == ""
    assert "l3_acceptance=false" in out
    assert "package_id: l3-pkg-001" in out
    assert "file_count: 4" in out
    assert "query_count: 5" in out
    assert "ground_truth_count: 5" in out
    assert "SQL_MARKER_108" not in out
    assert "GT_MARKER_108" not in out

    code2, out2, err2 = _run_cli(["evaluate", "--package", str(pkg)])
    assert code2 == 0
    assert err2 == ""
    assert "l3_acceptance: false" in out2
    assert "case_count: 5" in out2
    assert "tp=2" in out2
    assert "negative_controls: total=3 passed=3 all_passed=true" in out2
    assert "独立 DBA/人复核" in out2
    assert "SQL_MARKER_108" not in out2
    assert "GT_MARKER_108" not in out2

    for argv in (
        ["validate", "--package", str(pkg), "--json"],
        ["evaluate", "--package", str(pkg), "--json"],
    ):
        code3, out3, err3 = _run_cli(argv)
        assert code3 == 0
        assert err3 == ""
        assert "SQL_MARKER_108" not in out3
        assert "GT_MARKER_108" not in out3


@pytest.mark.parametrize("cmd", ["validate", "evaluate"])
def test_cli_bad_package_exit_2_no_traceback(tmp_path: Path, cmd: str) -> None:
    pkg = _write_package(tmp_path / "pkg")
    gt = pkg / "ground_truth.jsonl"
    gt.write_bytes(gt.read_bytes() + b"\n")
    code, out, err = _run_cli([cmd, "--package", str(pkg), "--json"])
    assert code == 2
    assert out == ""
    assert "Traceback" not in err
    assert "错误" in err
    assert "integrity_error" in err
    assert len(err) < 400


@pytest.mark.parametrize("cmd", ["validate", "evaluate"])
def test_cli_missing_package_exit_2_no_traceback(tmp_path: Path, cmd: str) -> None:
    code, out, err = _run_cli([cmd, "--package", str(tmp_path / "nope"), "--json"])
    assert code == 2
    assert out == ""
    assert "Traceback" not in err
    assert "错误" in err
    assert "invalid" in err


def test_cli_help_exit_0_and_disclaims_l3() -> None:
    code, out, _err = _run_cli(["--help"])
    assert code == 0
    assert "validate" in out
    assert "evaluate" in out
    assert "L3" in out
    assert "l3_acceptance" in out
    assert "入场" in out

    code2, out2, _err2 = _run_cli(["validate", "--help"])
    assert code2 == 0
    assert "--package" in out2
    assert "--json" in out2
    assert "L3" in out2

    code3, out3, _err3 = _run_cli(["evaluate", "--help"])
    assert code3 == 0
    assert "--package" in out3
    assert "--json" in out3
    assert "L3" in out3


def test_cli_does_not_write_files(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg")
    watched = [tmp_path, REPO_ROOT / "scripts", REPO_ROOT / "v2" / "fde"]
    before = {str(p): _dir_snapshot(p) for p in watched}
    for argv in (
        ["validate", "--package", str(pkg), "--json"],
        ["evaluate", "--package", str(pkg), "--json"],
        ["validate", "--package", str(pkg)],
        ["evaluate", "--package", str(pkg)],
    ):
        code, _out, err = _run_cli(argv)
        assert code == 0
        assert err == ""
    after = {str(p): _dir_snapshot(p) for p in watched}
    assert after == before


# ---------------------------------------------------------------------------
# 静态卫生：纯标准库、无 DB/网络/子进程/执行 SQL
# ---------------------------------------------------------------------------
FORBIDDEN_MODULES = {
    "sqlite3",
    "psycopg",
    "psycopg2",
    "pymysql",
    "mysql",
    "sqlalchemy",
    "urllib",
    "requests",
    "httpx",
    "socket",
    "subprocess",
    "http",
    "asyncio",
}

FORBIDDEN_CALL_NAMES = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "system",
    "popen",
    "Popen",
    "connect",
    "execute",
    "executemany",
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize(
    "path",
    [
        REPO_ROOT / "v2" / "fde" / "l3_replay.py",
        REPO_ROOT / "scripts" / "fde_l3_replay.py",
    ],
)
def test_new_modules_do_not_import_db_network_subprocess(path: Path) -> None:
    imported = _imported_modules(path)
    assert not (imported & FORBIDDEN_MODULES), imported & FORBIDDEN_MODULES


def test_l3_replay_only_uses_allowed_imports() -> None:
    imported = _imported_modules(REPO_ROOT / "v2" / "fde" / "l3_replay.py")
    allowed = {
        "__future__",
        "hashlib",
        "json",
        "stat",
        "datetime",
        "pathlib",
        "typing",
        "index_advisor",
        "index_review",
    }
    assert imported <= allowed, imported - allowed


def test_l3_replay_cli_only_uses_allowed_imports() -> None:
    imported = _imported_modules(REPO_ROOT / "scripts" / "fde_l3_replay.py")
    allowed = {"__future__", "argparse", "json", "sys", "pathlib", "typing", "v2"}
    assert imported <= allowed, imported - allowed


def test_no_eval_exec_or_db_calls() -> None:
    for path in (
        REPO_ROOT / "v2" / "fde" / "l3_replay.py",
        REPO_ROOT / "scripts" / "fde_l3_replay.py",
    ):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            else:
                continue
            assert name not in FORBIDDEN_CALL_NAMES, f"{path.name}: 出现禁止调用 {name}"
