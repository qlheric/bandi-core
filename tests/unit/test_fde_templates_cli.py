"""TASK-116：scripts/fde_templates.py CLI 测试（check / save / list / show）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import fde_templates as cli  # noqa: E402
from v2.fde import template_store as ts  # noqa: E402


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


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
        product_feedback={"knowledge_refs": ["kb:1"], "component_refs": [], "lesson_refs": []},
        reuse_evidence=[{
            "engagement_id": "e1", "customer_ref": "cust-a", "success": True,
            "evidence_ref": "ev:1", "verified_by": "reviewer@local", "notes": "",
        }],
    )
    base.update(overrides)
    return base


def _write(tmp_path: Path, name: str, payload) -> Path:
    path = tmp_path / name
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _run(capsys: pytest.CaptureFixture, argv: list[str]) -> tuple[int, str, str]:
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


# ---------------------------------------------------------------------------
# --help
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [
    ["--help"], ["check", "--help"], ["save", "--help"], ["list", "--help"], ["show", "--help"],
])
def test_help_exit_zero(capsys: pytest.CaptureFixture, argv: list[str]):
    code, out, _ = _run(capsys, argv)
    assert code == 0
    assert out.strip()


def test_missing_command_exit_2(capsys: pytest.CaptureFixture):
    code, _, err = _run(capsys, [])
    assert code == 2
    assert err


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def test_check_valid_eligible_exit_0(tmp_path: Path, capsys):
    f = _write(tmp_path, "t.json", _template())
    code, out, err = _run(capsys, ["check", str(f)])
    assert code == 0 and err == ""
    assert "eligible: true" in out
    assert "level: pattern" in out


def test_check_valid_not_eligible_exit_0_and_require_eligible_exit_2(tmp_path: Path, capsys):
    bad = _accelerator(reuse_evidence=[], product_feedback={
        "knowledge_refs": [], "component_refs": [], "lesson_refs": []})
    f = _write(tmp_path, "t.json", bad)
    code, out, err = _run(capsys, ["check", str(f)])
    assert code == 0 and err == ""
    assert "eligible: false" in out
    assert "product_feedback_missing" in out

    code, _, err = _run(capsys, ["check", str(f), "--require-eligible"])
    assert code == 2
    assert "eligible" in err

    code, _, _ = _run(capsys, ["check", "--require-eligible", str(f)])
    assert code == 2


def test_check_json_output(tmp_path: Path, capsys):
    f = _write(tmp_path, "t.json", _accelerator())
    code, out, _ = _run(capsys, ["--json", "check", str(f)])
    assert code == 0
    payload = json.loads(out)
    assert payload["valid"] is True
    assert payload["eligible"] is True
    assert payload["level"] == "accelerator"
    assert payload["blocked_reasons"] == []


def test_check_invalid_schema_exit_2_no_echo(tmp_path: Path, capsys):
    t = _template(owner="")
    t["name"] = "SECRET-CHECK-BODY"
    f = _write(tmp_path, "t.json", t)
    code, out, err = _run(capsys, ["check", str(f)])
    assert code == 2
    assert "invalid" in err
    assert "SECRET-CHECK-BODY" not in out + err


def test_check_bad_json_and_missing_file_exit_2(tmp_path: Path, capsys):
    bad = _write(tmp_path, "bad.json", "{not json")
    code, out, err = _run(capsys, ["check", str(bad)])
    assert code == 2 and "SECRET" not in out + err and err
    code, _, err = _run(capsys, ["check", str(tmp_path / "nope.json")])
    assert code == 2 and err


def test_check_is_read_only(tmp_path: Path, capsys):
    f = _write(tmp_path, "t.json", _template())
    data_dir = tmp_path / "data"
    code, _, _ = _run(capsys, ["check", str(f), "--data-dir", str(data_dir)])
    assert code == 0
    assert not data_dir.exists()


# ---------------------------------------------------------------------------
# save
# ---------------------------------------------------------------------------


def test_save_then_idempotent_then_conflict(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    f = _write(tmp_path, "t.json", _template())
    code, out, err = _run(capsys, ["save", str(f), "--data-dir", str(data_dir)])
    assert code == 0 and err == ""
    assert "已保存" in out
    assert "template_id: tpl-1" in out
    assert "eligible: true" in out

    code, out2, _ = _run(capsys, ["--data-dir", str(data_dir), "save", "--json", str(f)])
    assert code == 0
    payload = json.loads(out2)
    assert payload["idempotent"] is True
    assert payload["template_id"] == "tpl-1"

    path = Path(payload["path"])
    before = path.read_bytes()
    f2 = _write(tmp_path, "t2.json", _template(name="changed"))
    code, out3, err = _run(capsys, ["save", str(f2), "--data-dir", str(data_dir)])
    assert code == 2
    assert "version_conflict" in err
    assert path.read_bytes() == before
    assert out3 == ""


def test_save_invalid_exit_2(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    f = _write(tmp_path, "t.json", _template(level="bogus"))
    code, _, err = _run(capsys, ["save", str(f), "--data-dir", str(data_dir)])
    assert code == 2
    assert "invalid" in err
    assert not data_dir.exists()


def test_save_corrupt_existing_exit_2(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    data = _template()
    path = ts._template_path(data_dir, data["template_id"], data["version"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    f = _write(tmp_path, "t.json", data)
    code, _, err = _run(capsys, ["save", str(f), "--data-dir", str(data_dir)])
    assert code == 2
    assert "corrupt" in err
    assert path.read_text(encoding="utf-8") == "{broken"


def test_save_non_object_json_exit_2(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    f = _write(tmp_path, "t.json", "[1,2,3]")
    code, _, err = _run(capsys, ["save", str(f), "--data-dir", str(data_dir)])
    assert code == 2 and err
    assert not data_dir.exists()


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def test_list_empty_when_no_dir(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    code, out, err = _run(capsys, ["list", "--data-dir", str(data_dir)])
    assert code == 0 and err == ""
    assert "模板版本数: 0" in out
    assert not data_dir.exists()

    code, out, _ = _run(capsys, ["list", "--data-dir", str(data_dir), "--json"])
    assert code == 0
    assert json.loads(out) == {"templates": [], "count": 0}


def test_list_filters_and_json(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    ts.save_template(data_dir, _template())
    ts.save_template(data_dir, _accelerator())
    ts.save_template(data_dir, _accelerator(template_id="tpl-acc2",
                                            reuse_evidence=[{
                                                "engagement_id": "e2",
                                                "customer_ref": "cust-b",
                                                "success": True,
                                                "evidence_ref": "ev:2",
                                                "verified_by": "reviewer@local",
                                            }], owner="other@local"))
    code, out, _ = _run(capsys, ["list", "--data-dir", str(data_dir), "--level", "accelerator",
                                 "--json"])
    assert code == 0
    payload = json.loads(out)
    assert [r["template_id"] for r in payload["templates"]] == ["tpl-acc", "tpl-acc2"]
    assert payload["count"] == 2

    code, out, _ = _run(capsys, ["list", "--data-dir", str(data_dir), "--customer", "cust-b",
                                 "--json"])
    assert [r["template_id"] for r in json.loads(out)["templates"]] == ["tpl-acc2"]

    code, out, _ = _run(capsys, ["list", "--data-dir", str(data_dir), "--owner", "other@local"])
    assert "tpl-acc2@1.0.0" in out and "tpl-acc@1.0.0" not in out


def test_list_corrupt_exit_2(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    data = _template()
    path = ts._template_path(data_dir, data["template_id"], data["version"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    code, out, err = _run(capsys, ["list", "--data-dir", str(data_dir)])
    assert code == 2
    assert "corrupt" in err
    assert out == ""


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def test_show_ok_and_json(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    data = _accelerator()
    ts.save_template(data_dir, data)
    code, out, err = _run(capsys, ["show", "tpl-acc", "1.0.0", "--data-dir", str(data_dir)])
    assert code == 0 and err == ""
    assert "template_id: tpl-acc" in out
    assert "eligible: true" in out
    # 完整模板 JSON 可被解析回来
    body = out.split("template:\n", 1)[1]
    assert json.loads(body) == data

    code, out, _ = _run(capsys, ["--json", "show", "tpl-acc", "1.0.0",
                                 "--data-dir", str(data_dir)])
    assert code == 0
    payload = json.loads(out)
    assert payload["template"] == data
    assert payload["report"]["eligible"] is True


def test_show_not_found_exit_2(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    code, _, err = _run(capsys, ["show", "missing", "1.0.0", "--data-dir", str(data_dir)])
    assert code == 2
    assert "not_found" in err
    assert not data_dir.exists()


def test_show_corrupt_exit_2(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    data = _template()
    path = ts._template_path(data_dir, data["template_id"], data["version"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all", encoding="utf-8")
    code, _, err = _run(capsys, ["show", "tpl-1", "1.0.0", "--data-dir", str(data_dir)])
    assert code == 2
    assert "corrupt" in err


def test_default_data_dir_is_repo_var(capsys, monkeypatch):
    """缺省 --data-dir 指向 <仓根>/var（用 list 验证，不写盘）。"""
    seen: list[Path] = []
    monkeypatch.setattr(cli.store, "list_templates",
                        lambda data_dir, **kw: seen.append(Path(data_dir)) or [])
    code, _, _ = _run(capsys, ["list"])
    assert code == 0
    assert seen == [REPO_ROOT / "var"]
