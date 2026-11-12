"""L2 收集器（scripts/l2_review.py）的单元测试 —— 只读、不执行命令。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import l2_review  # noqa: E402


def test_collect_all_pieces_ok(tmp_path: Path) -> None:
    a = tmp_path / "7d.md"
    b = tmp_path / "review.md"
    c = tmp_path / "code-review.md"
    for p, text in ((a, "# 7d 报告\n内容"), (b, "# /review\n内容"), (c, "# /code-review\n内容")):
        p.write_text(text, encoding="utf-8")
    out = l2_review.collect(seven_d=str(a), review=str(b), code_review=str(c), strict=True)
    assert out["ok"] is True
    assert [r["status"] for r in out["rows"]] == ["executed", "executed", "executed"]


def test_strict_missing_details_fails() -> None:
    out = l2_review.collect(strict=True)
    assert out["ok"] is False
    assert any("L2-2" in p for p in out["problems"])
    assert any("L2-3" in p for p in out["problems"])


def test_missing_pieces_need_reason_in_strict() -> None:
    out = l2_review.collect(seven_d=None, review_reason="", code_review_reason="", strict=True)
    assert out["ok"] is False
    out2 = l2_review.collect(
        seven_d=None,
        review_reason="DSH 交互命令未发",
        code_review_reason="DSH 交互命令未发",
        strict=True,
    )
    # 7d 也缺 ⇒ 仍红；但命令件的"未执行无原因"问题消失
    assert not any("未执行且未写原因" in p for p in out2["problems"])


def test_cli_writes_json(tmp_path: Path) -> None:
    report = tmp_path / "7d.md"
    report.write_text("# 7d\nok", encoding="utf-8")
    target = tmp_path / "l2.json"
    rc = l2_review.main(["--seven-d", str(report), "--out", str(target), "--strict"])
    assert rc == 2  # 另外两件缺 ⇒ 红
    data = json.loads(target.read_text(encoding="utf-8"))
    assert len(data["rows"]) == 3
    assert data["rows"][0]["status"] == "executed"
