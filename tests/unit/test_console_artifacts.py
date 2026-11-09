"""产物中心的测试（TASK-053 / T16c）。

## 用例清单（对齐 TASK-053 判据 §4.1）

| # | 用例 | 覆盖 |
|---|------|------|
| 1 | 日报：从 JSON 行派生（日期倒序 / 标题 / 摘要口径） | §2.1 daily |
| 2 | 日报：坏行跳过，不崩 | §2.1 |
| 3 | 简报：标题取首个 `#`、摘要取首段 | §2.1 brief |
| 4 | 报告：排除 `_模板*` | §2.1 report |
| 5 | 回执：细分 RESULT / verdict / other | §2.1 handoff |
| 6 | 采集：kind=all 四类都有 | §2.1 |
| 7 | 采集：kind 过滤只出该类 | §2.1 |
| 8 | 采集：limit 截断 ⇒ truncated=True | §2.1 |
| 9 | 采集：来源读不到 ⇒ errors + **不 500** | §2.1 |
| 10 | 采集：非法 kind ⇒ ValueError | §2.1 |
| 11 | 内容预览：白名单内文件可读 | §2.2 |
| 12 | 内容预览：`..` 逃逸 ⇒ ContentForbidden | §2.2 |
| 13 | 内容预览：白名单外 ⇒ ContentForbidden | §2.2 |
| 14 | 内容预览：绝对路径 ⇒ ContentForbidden | §2.2 |
| 15 | 内容预览：后缀不对 ⇒ ContentForbidden | §2.2 |
| 16 | 内容预览：超 256KB ⇒ ContentTooLarge | §2.2 |
| 17 | 内容预览：文件不存在 ⇒ ContentNotFound | §2.2 |
| 18 | 阴性对照：**删一个必填字段**（日报行缺 date）⇒ 仍不崩、date 为 null | §2.1 |

## 测试纪律

* **不碰真仓** —— 全部用 `tmp_path` 造目录；
* **不碰真 DSH** —— 只测纯函数与采集层；
* **不断言机器状态** —— 只断言**形状**与**口径**。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import artifacts as art  # noqa: E402


# ══════════════════════════ 夹具 ══════════════════════════


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """造一个**假仓根**，四类产物各来几份。"""
    root = tmp_path / "repo"

    # 日报事实日志
    daily = root / "var" / "daily-report.log"
    daily.parent.mkdir(parents=True, exist_ok=True)
    daily.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2026-11-07T09:00:00+08:00",
                        "date": "2026-11-06",
                        "sent": True,
                        "total": 7,
                        "succeeded": 3,
                        "failed": 1,
                        "source": "m1_list",
                    }
                ),
                "这行是普通日志，不是 JSON 行 —— 必须跳过",
                json.dumps(
                    {
                        "ts": "2026-11-09T08:59:59+08:00",
                        "date": "2026-11-08",
                        "sent": True,
                        "total": 1,
                        "succeeded": 0,
                        "failed": 0,
                        "source": "m1_list",
                    }
                ),
                '{"ts": "坏 JSON —— 必须跳过"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # AI 简报
    briefs = root / "var" / "ai-briefs"
    briefs.mkdir(parents=True, exist_ok=True)
    (briefs / "2026-11-08.md").write_text(
        "# 班底 AI 简报 · 2026-11-08\n\n来源：AIHOT\n\n**一句话**：今天的大事件\n",
        encoding="utf-8",
    )
    (briefs / "2026-11-09.md").write_text(
        "# 班底 AI 简报 · 2026-11-09\n\n来源：AIHOT\n\n**一句话**：明天的大事件\n",
        encoding="utf-8",
    )

    # 月报
    reports = root / "docs" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "java-capability-2026-11.md").write_text(
        "# 2026-11 月度能力报告\n\n本期是基线期。\n", encoding="utf-8"
    )
    (reports / "_模板-月度能力报告.md").write_text(
        "# 模板标题\n\n这是模板，不是产物。\n", encoding="utf-8"
    )

    # 交付单据
    outbox = root / ".handoff" / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / "RESULT-001.md").write_text("# 回执一\n\n改了什么。\n", encoding="utf-8")
    (outbox / "T17a-verdict.md").write_text("# 判定单\n\n过没过。\n", encoding="utf-8")
    (outbox / "BACKLOG.md").write_text("没有标题的单据。\n", encoding="utf-8")

    return root


# ══════════════════════════ 1. 日报 ══════════════════════════


def test_daily_is_parsed_from_json_lines(repo: Path) -> None:
    """日报：从 `^{"ts"` 的 JSON 行派生。"""
    items = art.collect_daily(repo)
    assert len(items) == 2, f"只该认两条 JSON 行，实际 {len(items)}"
    assert items[0].date == "2026-11-08", "新的在前"
    assert items[1].date == "2026-11-06"
    assert items[0].title == "班底日报 · 2026-11-08"
    assert "共 1 项" in items[0].summary
    assert "成功 0" in items[0].summary
    assert "失败 0" in items[0].summary
    assert "m1_list" in items[0].summary


def test_daily_skips_broken_lines(repo: Path) -> None:
    """坏行**跳过**，不许把整份日志判成读不了。"""
    items = art.collect_daily(repo)
    assert len(items) == 2


def test_daily_missing_file_raises_artifact_error(tmp_path: Path) -> None:
    """日报日志不存在 ⇒ 抛 `ArtifactError`（由上层记进 errors）。"""
    with pytest.raises(art.ArtifactError):
        art.collect_daily(tmp_path)


# ══════════════════════════ 2. 简报 ══════════════════════════


def test_brief_title_and_summary(repo: Path) -> None:
    """简报：标题取首个 `# `，摘要取首段。"""
    items = art.collect_brief(repo)
    assert len(items) == 2
    assert items[0].date == "2026-11-09", "新的在前"
    assert items[0].title == "班底 AI 简报 · 2026-11-09"
    assert "AIHOT" in items[0].summary
    assert items[0].path == "var/ai-briefs/2026-11-09.md", "路径要相对仓根"


def test_brief_missing_dir_raises(tmp_path: Path) -> None:
    """简报目录不存在 ⇒ `ArtifactError`。"""
    with pytest.raises(art.ArtifactError):
        art.collect_brief(tmp_path)


# ══════════════════════════ 3. 报告 ══════════════════════════


def test_report_excludes_template(repo: Path) -> None:
    """报告：**排除 `_模板*`**。"""
    items = art.collect_report(repo)
    titles = [item.title for item in items]
    assert len(items) == 1, f"模板不该算产物，实际 {titles}"
    assert items[0].title == "2026-11 月度能力报告"


# ══════════════════════════ 4. 回执 ══════════════════════════


def test_handoff_subtypes(repo: Path) -> None:
    """回执：细分 `RESULT` / `verdict` / `other`。"""
    items = art.collect_handoff(repo)
    by_title = {item.extra["subtype"]: item for item in items}
    assert set(by_title) == {"RESULT", "verdict", "other"}
    assert by_title["RESULT"].title == "回执一"
    assert by_title["verdict"].title == "判定单"
    assert by_title["other"].title == "BACKLOG", "没标题就用文件名"


# ══════════════════════════ 5. 采集（对外主入口）══════════════════════════


def test_collect_all_four_kinds(repo: Path) -> None:
    """`kind=all` ⇒ 四类都有。"""
    result = art.collect(repo, kind="all", limit=100)
    kinds = {item.kind for item in result.items}
    assert kinds == {"daily", "brief", "report", "handoff"}
    assert result.errors == []
    assert result.truncated is False
    assert result.source == "files"


def test_collect_filters_by_kind(repo: Path) -> None:
    """`kind=brief` ⇒ 只出简报。"""
    result = art.collect(repo, kind="brief", limit=100)
    assert result.items
    assert all(item.kind == "brief" for item in result.items)


def test_collect_truncates(repo: Path) -> None:
    """超 `limit` ⇒ 截断且 `truncated=True`。"""
    result = art.collect(repo, kind="all", limit=2)
    assert len(result.items) == 2
    assert result.truncated is True


def test_collect_limit_is_capped_at_max(repo: Path) -> None:
    """`limit` 上限 200（超了也夹住）。"""
    result = art.collect(repo, kind="all", limit=100000)
    assert len(result.items) <= art.MAX_LIMIT


def test_unreadable_source_yields_error_not_exception(repo: Path) -> None:
    """**一个来源坏掉 ⇒ 记 errors + 其它来源照常**，不许整体炸。"""
    # 把简报目录换成读不了的东西（用文件占位目录名）。
    briefs = repo / "var" / "ai-briefs"
    for item in briefs.iterdir():
        item.unlink()
    briefs.rmdir()
    briefs.write_text("我是个文件，不是目录", encoding="utf-8")

    result = art.collect(repo, kind="all", limit=100)
    assert result.errors, "坏掉的来源必须进 errors"
    assert any("brief" in e for e in result.errors)
    kinds = {item.kind for item in result.items}
    assert "daily" in kinds and "report" in kinds, "其它来源不许受牵连"


def test_collect_unknown_kind_raises_value_error(repo: Path) -> None:
    """不认识的 kind ⇒ `ValueError`。"""
    with pytest.raises(ValueError):
        art.collect(repo, kind="nope", limit=10)


# ══════════════════════════ 6. 阴性对照 ══════════════════════════


def test_daily_row_missing_date_does_not_crash(repo: Path) -> None:
    """**阴性对照**：日报行**缺 `date`** ⇒ 不崩、`date` 为 `None`。

    **为什么**：缺字段是常态（上游改口径）⇒ 崩了就等于整个页面挂掉。
    """
    daily = repo / "var" / "daily-report.log"
    daily.write_text(
        json.dumps({"ts": "2026-11-10T09:00:00+08:00", "total": 2}) + "\n",
        encoding="utf-8",
    )
    items = art.collect_daily(repo)
    assert len(items) == 1
    assert items[0].date is None
    assert items[0].title == "班底日报 · （无日期）"
    assert "共 2 项" in items[0].summary


def test_daily_row_missing_numbers_writes_dash_not_guess(repo: Path) -> None:
    """**阴性对照**：数字字段缺了 ⇒ 写 `—`，**不许编 0**。"""
    daily = repo / "var" / "daily-report.log"
    daily.write_text(
        json.dumps({"ts": "2026-11-10T09:00:00+08:00", "date": "2026-11-09"}) + "\n",
        encoding="utf-8",
    )
    items = art.collect_daily(repo)
    assert "共 — 项" in items[0].summary
    assert "成功 —" in items[0].summary


# ══════════════════════════ 7. 内容预览 ══════════════════════════


def test_content_reads_whitelisted_file(repo: Path) -> None:
    """白名单内的文件可读。"""
    payload = art.read_content(repo, "var/ai-briefs/2026-11-09.md")
    assert "班底 AI 简报" in payload["content"]
    assert payload["path"] == "var/ai-briefs/2026-11-09.md"
    assert payload["size"] > 0
    assert payload["mtime"]


def test_content_allows_daily_log_single_file(repo: Path) -> None:
    """白名单单文件 `var/daily-report.log` 可读。"""
    payload = art.read_content(repo, "var/daily-report.log")
    assert '"ts"' in payload["content"]


def test_content_rejects_path_escape(repo: Path) -> None:
    """**防 `..` 逃逸**：跳出白名单根 ⇒ `ContentForbidden`。"""
    with pytest.raises(art.ContentForbidden):
        art.read_content(repo, "../../../etc/passwd")


def test_content_rejects_outside_whitelist(repo: Path) -> None:
    """白名单**外**的仓内文件 ⇒ `ContentForbidden`。"""
    secret = repo / "secret.md"
    secret.write_text("不该被读到", encoding="utf-8")
    with pytest.raises(art.ContentForbidden):
        art.read_content(repo, "secret.md")


def test_content_rejects_absolute_path(repo: Path) -> None:
    """绝对路径 ⇒ `ContentForbidden`（只许相对仓根）。"""
    with pytest.raises(art.ContentForbidden):
        art.read_content(repo, str(repo / "var" / "ai-briefs" / "2026-11-09.md"))


def test_content_rejects_bad_suffix(repo: Path) -> None:
    """后缀不对（`.py`）⇒ `ContentForbidden`。"""
    evil = repo / "docs" / "reports" / "x.py"
    evil.parent.mkdir(parents=True, exist_ok=True)
    evil.write_text("print(1)", encoding="utf-8")
    with pytest.raises(art.ContentForbidden):
        art.read_content(repo, "docs/reports/x.py")


def test_content_rejects_oversize(repo: Path) -> None:
    """超过 256KB ⇒ `ContentTooLarge`。"""
    big = repo / "docs" / "reports" / "big.md"
    big.parent.mkdir(parents=True, exist_ok=True)
    big.write_text("x" * (art.CONTENT_MAX_BYTES + 1), encoding="utf-8")
    with pytest.raises(art.ContentTooLarge):
        art.read_content(repo, "docs/reports/big.md")


def test_content_missing_file_raises_not_found(repo: Path) -> None:
    """白名单内但文件不存在 ⇒ `ContentNotFound`。"""
    with pytest.raises(art.ContentNotFound):
        art.read_content(repo, "var/ai-briefs/2099-01-01.md")


def test_content_empty_path_raises(repo: Path) -> None:
    """空 path ⇒ `ContentForbidden`。"""
    with pytest.raises(art.ContentForbidden):
        art.read_content(repo, "  ")
