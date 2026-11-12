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
    assert not any(p.startswith(("L2-2", "L2-3")) and "未执行且未写原因" in p for p in out2["problems"])


def test_cli_writes_json(tmp_path: Path) -> None:
    report = tmp_path / "7d.md"
    report.write_text("# 7d\nok", encoding="utf-8")
    target = tmp_path / "l2.json"
    rc = l2_review.main(["--seven-d", str(report), "--out", str(target), "--strict"])
    assert rc == 2  # 另外两件缺 ⇒ 红
    data = json.loads(target.read_text(encoding="utf-8"))
    assert len(data["rows"]) == 3
    assert data["rows"][0]["status"] == "executed"

def test_default_missing_pieces_without_reason_is_red() -> None:
    """默认口径也钉住“缺件且无原因 ⇒ 红”，不能只有 --strict 才红。"""
    out = l2_review.collect()
    assert out["ok"] is False
    assert any("L2-1" in p for p in out["problems"])
    assert any("未执行且未写原因" in p for p in out["problems"])


def test_default_not_run_with_reason_is_ok(tmp_path: Path) -> None:
    """默认口径：7d 有报告，命令件未执行但写了原因 ⇒ 在账（not_run）。"""
    a = tmp_path / "7d.md"
    a.write_text("# 7d\nok", encoding="utf-8")
    out = l2_review.collect(
        seven_d=str(a),
        review_reason="命令入口不可用，本轮未发",
        code_review_reason="命令入口不可用，本轮未发",
    )
    assert out["ok"] is True, out["problems"]
    assert [r["status"] for r in out["rows"]] == ["executed", "not_run", "not_run"]


def test_strict_accepts_substitutes(tmp_path: Path) -> None:
    """--strict 下有替代件就算在账，不再误报“缺报告/记录”。"""
    a = tmp_path / "7d.md"
    b = tmp_path / "sub-review.md"
    c = tmp_path / "sub-code-review.md"
    for p in (a, b, c):
        p.write_text("# 替代件\n内容", encoding="utf-8")
    out = l2_review.collect(
        seven_d=str(a),
        review_substitute=str(b),
        code_review_substitute=str(c),
        strict=True,
    )
    assert out["ok"] is True, out["problems"]
    assert [r["status"] for r in out["rows"]] == ["executed", "substituted", "substituted"]


def test_out_must_not_overwrite_input(tmp_path: Path) -> None:
    """P3：--out 不得等于任一输入报告。"""
    report = tmp_path / "7d.md"
    report.write_text("# 7d\nkeep-me", encoding="utf-8")
    rc = l2_review.main(["--seven-d", str(report), "--out", str(report)])
    assert rc == 2
    assert report.read_text(encoding="utf-8") == "# 7d\nkeep-me"


def test_cli_survives_gbk_stdout(tmp_path: Path) -> None:
    """P1：GBK 控制台下摘要不得抛 UnicodeEncodeError（退出码仍按账走）。"""
    import io

    a = tmp_path / "7d.md"
    b = tmp_path / "sub-review.md"
    c = tmp_path / "sub-code-review.md"
    for p in (a, b, c):
        p.write_text("# x\nok", encoding="utf-8")
    target = tmp_path / "l2.json"
    old = sys.stdout
    sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding="gbk", errors="strict")
    try:
        rc = l2_review.main(
            [
                "--seven-d", str(a),
                "--review-substitute", str(b),
                "--code-review-substitute", str(c),
                "--out", str(target),
            ]
        )
    finally:
        sys.stdout = old
    assert rc == 0
    assert target.is_file()
