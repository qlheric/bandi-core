"""产物中心的**只读**采集层（TASK-053 / T16c）。

## 这一层负责什么

把散在四个地方的可交付产物**汇成一张表**，给驾驶舱与产物中心两个页签用：

| kind | 来源 | 口径 |
|---|---|---|
| `daily` | `var/daily-report.log` 里 `^{"ts"` 开头的 JSON 行 | 每天一行统计（不是渲染好的卡片） |
| `brief` | `var/ai-briefs/YYYY-MM-DD.md` | AIHOT 每日简报 |
| `report` | `docs/reports/*.md`（排除 `_模板*`） | 月度能力报告 |
| `handoff` | `.handoff/outbox/*.md` | 交付回执 / 判定单 |

外加**内容预览**（`read_content`）：只许读白名单根下的文本产物。

## 铁律（这一层的口径）

* **只读** —— 本模块**只**读文件，**不写、不删、不改**任何产物；
* **不编** —— 读不到的来源**不假装是空的**：那条来源在 `errors` 里说清原因，
  并且它的 `available` 是 `False`；**整体不 500**；
* **不泄密** —— 列表只取标题/摘要/路径/大小/时间；
* **路径是相对仓根的** —— 页面显示的 `path` 一律相对仓根（可复制、可定位）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

#: 仓根（本文件在 `<仓根>/v2/console/` 下 ⇒ 上两级）。
REPO_ROOT = Path(__file__).resolve().parents[2]

#: 产物类型（`all` = 全部）。
KIND_ALL = "all"
KIND_DAILY = "daily"
KIND_BRIEF = "brief"
KIND_REPORT = "report"
KIND_HANDOFF = "handoff"

#: 全部合法的 kind（`all` 之外的具体类型）。
KINDS: tuple[str, ...] = (KIND_DAILY, KIND_BRIEF, KIND_REPORT, KIND_HANDOFF)

#: 列表缺省条数 / 上限（**上限 200** —— 面板用，超了先收窄筛选）。
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

#: 来源标识：`files` = 真实文件；`log` = 日志行。
SOURCE_FILES = "files"
SOURCE_LOG = "log"

#: 日报事实日志（相对仓根）。
DAILY_LOG_REL = "var/daily-report.log"
#: AI 简报目录（相对仓根）。
BRIEF_DIR_REL = "var/ai-briefs"
#: 月报目录（相对仓根）。
REPORT_DIR_REL = "docs/reports"
#: 交付单据目录（相对仓根）。
HANDOFF_DIR_REL = ".handoff/outbox"

#: 日报日志里「一行统计」的判据（**以 `{"ts"` 开头**的 JSON 行）。
DAILY_LINE_PREFIX = '{"ts"'

#: 报告目录里要排除的模板文件前缀（`_模板*` 不算产物）。
REPORT_EXCLUDE_PREFIX = "_模板"

#: Markdown 首个一级标题（`# 标题`）。
_MD_TITLE = re.compile(r"^#\s+(.+?)\s*$")

#: 内容预览允许的后缀。
CONTENT_ALLOWED_SUFFIXES: frozenset[str] = frozenset({".md", ".json", ".log"})

#: 内容预览的体积上限（**256 KB** —— 超过 ⇒ 413，不硬读）。
CONTENT_MAX_BYTES = 256 * 1024

#: 内容预览的**白名单根**（相对仓根）—— 只许读这几个地方。
CONTENT_WHITELIST_DIRS: tuple[str, ...] = (
    REPORT_DIR_REL,
    HANDOFF_DIR_REL,
    BRIEF_DIR_REL,
)

#: 内容预览的**白名单单文件**（相对仓根）。
CONTENT_WHITELIST_FILES: tuple[str, ...] = (DAILY_LOG_REL,)


class ArtifactError(RuntimeError):
    """某个来源读不到（不可用）——**记进 errors，不抛到 HTTP 层**。"""


class ContentNotFound(ArtifactError):
    """内容预览：文件不存在 / 读不到 ⇒ HTTP 404。"""


class ContentForbidden(ArtifactError):
    """内容预览：不在白名单 / 后缀不对 ⇒ HTTP 400。"""


class ContentTooLarge(ArtifactError):
    """内容预览：文件太大 ⇒ HTTP 413。"""


@dataclass
class ArtifactItem:
    """一条产物（**只读视图** —— 字段与 API 契约一一对应）。"""

    kind: str
    date: str | None
    title: str
    summary: str
    path: str
    size: int
    mtime: str | None
    available: bool = True
    #: 附加信息（如 handoff 的 `RESULT` / `verdict` / `other` 细分）。
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """转成 API 响应里的一项。"""
        out: dict[str, Any] = {
            "kind": self.kind,
            "date": self.date,
            "title": self.title,
            "summary": self.summary,
            "path": self.path,
            "size": self.size,
            "mtime": self.mtime,
            "available": self.available,
        }
        if self.extra:
            out["extra"] = dict(self.extra)
        return out


@dataclass
class ArtifactCollection:
    """采集结果：产物列表 + 出错说明 + 是否被截断。"""

    items: list[ArtifactItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    truncated: bool = False
    source: str = SOURCE_FILES

    def as_dict(self) -> dict[str, Any]:
        """转成 API 响应体。"""
        return {
            "items": [item.as_dict() for item in self.items],
            "source": self.source,
            "truncated": self.truncated,
            "errors": list(self.errors),
        }


# ═══════════════════════════ 小工具 ═══════════════════════════


def _iso(ts: float) -> str:
    """时间戳 ⇒ 本地时间 ISO 串（秒精度）。"""
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def _rel_to_repo(path: Path, repo_root: Path) -> str:
    """绝对路径 ⇒ 相对仓根的 POSIX 路径（不在仓内则给绝对路径）。"""
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _file_stat(path: Path) -> tuple[int, str | None]:
    """取文件大小与 mtime（读不到 ⇒ `(0, None)`）。"""
    try:
        stat = path.stat()
    except OSError:
        return (0, None)
    return (int(stat.st_size), _iso(stat.st_mtime))


def _md_title(text: str, fallback: str) -> str:
    """取 Markdown 首个 `# ` 标题（没有就用 fallback）。"""
    for line in text.splitlines():
        match = _MD_TITLE.match(line.strip())
        if match:
            return match.group(1).strip()
    return fallback


def _first_paragraph(text: str) -> str:
    """取首段（**连续的非空行**合起来，截 200 字）。

    **跳过一级标题行** —— 标题已经单列成 `title` 了，
    摘要里再带一遍 `# 标题` 就是重复。
    """
    chunks: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if _MD_TITLE.match(line):
            if chunks:
                break
            continue
        if not line:
            if chunks:
                break
            continue
        chunks.append(line)
    return " ".join(chunks)[:200]


def _num(value: Any) -> str:
    """数字 ⇒ 字符串（不是数字就写 `—`，**不编**）。"""
    if isinstance(value, bool):
        return "—"
    if isinstance(value, (int, float)):
        return str(int(value))
    return "—"


def _date_from_mtime(mtime: str | None) -> str | None:
    """mtime ⇒ 日期（`YYYY-MM-DD`）。"""
    if not mtime:
        return None
    return mtime[:10] or None


def _handoff_subtype(name: str) -> str:
    """单据细分：`RESULT` / `verdict` / `other`。"""
    stem = name.lower()
    if "verdict" in stem:
        return "verdict"
    if "result" in stem:
        return "RESULT"
    return "other"


# ═══════════════════════════ 各来源的采集 ═══════════════════════════


def collect_daily(repo_root: Path) -> list[ArtifactItem]:
    """采集**日报**（`var/daily-report.log` 里 `^{"ts"` 的 JSON 行）。

    * `date` = 行里的 `date` 字段；
    * `title` = `班底日报 · <date>`；
    * `summary` = `共 N 项 / 成功 x / 失败 y / 来源 z`；
    * **按日期倒序**（新的在前）—— 日志是追加式，末尾才是最新。

    :raises ArtifactError: 日志读不到（不存在 / 不可读）。
    """
    path = repo_root / DAILY_LOG_REL
    if not path.is_file():
        raise ArtifactError(f"日报事实日志不存在：{DAILY_LOG_REL}")
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ArtifactError(f"日报事实日志读不了：{exc}") from exc

    size, mtime = _file_stat(path)
    items: list[ArtifactItem] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped.startswith(DAILY_LINE_PREFIX):
            continue
        try:
            record = json.loads(stripped)
        except (TypeError, ValueError):
            # 坏行**跳过**（不崩、不编）—— 但仍算「日志可读」。
            continue
        if not isinstance(record, Mapping):
            continue
        date = str(record.get("date") or "").strip() or None
        summary = (
            f"共 {_num(record.get('total'))} 项 / 成功 {_num(record.get('succeeded'))} / "
            f"失败 {_num(record.get('failed'))} / 来源 {record.get('source') or '—'}"
        )
        items.append(
            ArtifactItem(
                kind=KIND_DAILY,
                date=date,
                title=f"班底日报 · {date or '（无日期）'}",
                summary=summary,
                path=DAILY_LOG_REL,
                size=size,
                mtime=mtime,
                extra={"sent": bool(record.get("sent"))},
            )
        )

    # 按日期倒序（新的在前）。
    items.sort(key=lambda item: (item.date or "", item.mtime or ""), reverse=True)
    return items


def collect_brief(repo_root: Path) -> list[ArtifactItem]:
    """采集 **AI 简报**（`var/ai-briefs/YYYY-MM-DD.md`）。

    标题取文件首个 `# ` 标题，摘要取首段。

    :raises ArtifactError: 目录读不到。
    """
    folder = repo_root / BRIEF_DIR_REL
    if not folder.is_dir():
        raise ArtifactError(f"简报目录不存在：{BRIEF_DIR_REL}")
    try:
        paths = sorted(folder.glob("*.md"))
    except OSError as exc:
        raise ArtifactError(f"简报目录读不了：{exc}") from exc
    items: list[ArtifactItem] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ArtifactError(f"简报读不了（{path.name}）：{exc}") from exc
        size, mtime = _file_stat(path)
        items.append(
            ArtifactItem(
                kind=KIND_BRIEF,
                date=path.stem,
                title=_md_title(text, path.stem),
                summary=_first_paragraph(text),
                path=_rel_to_repo(path, repo_root),
                size=size,
                mtime=mtime,
            )
        )
    items.sort(key=lambda item: (item.date or "", item.mtime or ""), reverse=True)
    return items


def collect_report(repo_root: Path) -> list[ArtifactItem]:
    """采集 **月度报告**（`docs/reports/*.md`，排除 `_模板*`）。

    :raises ArtifactError: 目录读不到。
    """
    folder = repo_root / REPORT_DIR_REL
    if not folder.is_dir():
        raise ArtifactError(f"报告目录不存在：{REPORT_DIR_REL}")
    try:
        paths = sorted(folder.glob("*.md"))
    except OSError as exc:
        raise ArtifactError(f"报告目录读不了：{exc}") from exc
    items: list[ArtifactItem] = []
    for path in paths:
        if path.name.startswith(REPORT_EXCLUDE_PREFIX):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ArtifactError(f"报告读不了（{path.name}）：{exc}") from exc
        size, mtime = _file_stat(path)
        items.append(
            ArtifactItem(
                kind=KIND_REPORT,
                date=_date_from_mtime(mtime),
                title=_md_title(text, path.stem),
                summary=_first_paragraph(text),
                path=_rel_to_repo(path, repo_root),
                size=size,
                mtime=mtime,
            )
        )
    items.sort(key=lambda item: (item.mtime or "", item.date or ""), reverse=True)
    return items


def collect_handoff(repo_root: Path) -> list[ArtifactItem]:
    """采集 **交付单据**（`.handoff/outbox/*.md`）。

    标题取首个 `# `，没有就用文件名；细分（`RESULT` / `verdict` / `other`）放 `extra`。

    :raises ArtifactError: 目录读不到。
    """
    folder = repo_root / HANDOFF_DIR_REL
    if not folder.is_dir():
        raise ArtifactError(f"单据目录不存在：{HANDOFF_DIR_REL}")
    try:
        paths = sorted(folder.glob("*.md"))
    except OSError as exc:
        raise ArtifactError(f"单据目录读不了：{exc}") from exc
    items: list[ArtifactItem] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ArtifactError(f"单据读不了（{path.name}）：{exc}") from exc
        size, mtime = _file_stat(path)
        subtype = _handoff_subtype(path.name)
        items.append(
            ArtifactItem(
                kind=KIND_HANDOFF,
                date=_date_from_mtime(mtime),
                title=_md_title(text, path.stem),
                summary=f"{subtype} · {_first_paragraph(text)}".strip(" ·"),
                path=_rel_to_repo(path, repo_root),
                size=size,
                mtime=mtime,
                extra={"subtype": subtype},
            )
        )
    items.sort(key=lambda item: (item.mtime or "", item.date or ""), reverse=True)
    return items


#: 各 kind 的采集器（`all` 走全部）。
_COLLECTORS = {
    KIND_DAILY: collect_daily,
    KIND_BRIEF: collect_brief,
    KIND_REPORT: collect_report,
    KIND_HANDOFF: collect_handoff,
}


# ═══════════════════════════ 对外主入口 ═══════════════════════════


def collect(
    repo_root: Path,
    *,
    kind: str = KIND_ALL,
    limit: int = DEFAULT_LIMIT,
) -> ArtifactCollection:
    """采集产物（**统一口径**：一个来源坏掉不影响其它来源）。

    * `kind` 不认识 ⇒ 抛 `ValueError`（由 HTTP 层回 400）；
    * `limit` 会被夹到 `[1, MAX_LIMIT]`；
    * 任何一个来源读不到 ⇒ **该来源不产出条目**，并在 `errors` 里写明原因；
    * `truncated` = 命中的条数**超过** `limit`（截断了）。
    """
    if kind != KIND_ALL and kind not in KINDS:
        raise ValueError(f"不知道的 kind：{kind!r}（可用：all / {' / '.join(KINDS)}）")

    limit = max(1, min(int(limit), MAX_LIMIT))
    wanted: Iterable[str] = KINDS if kind == KIND_ALL else (kind,)

    result = ArtifactCollection()
    for one in wanted:
        collector = _COLLECTORS[one]
        try:
            result.items.extend(collector(repo_root))
        except ArtifactError as exc:
            result.errors.append(f"{one}: {exc}")
        except Exception as exc:  # noqa: BLE001 - 一个来源崩了不许带崩整页
            result.errors.append(f"{one}: 采集异常 {type(exc).__name__}: {exc}")

    # 混合来源时统一按「日期/时间倒序」排。
    result.items.sort(key=_sort_key, reverse=True)

    total = len(result.items)
    if total > limit:
        result.items = result.items[:limit]
        result.truncated = True

    # 来源标识：**全是日报行** ⇒ `log`；其余 ⇒ `files`。
    if result.items and all(item.kind == KIND_DAILY for item in result.items):
        result.source = SOURCE_LOG
    else:
        result.source = SOURCE_FILES
    return result


def _sort_key(item: ArtifactItem) -> tuple[str, str]:
    """排序键：有日期按日期，没日期按 mtime（新的在前）。"""
    return (item.date or "", item.mtime or "")


# ═══════════════════════════ 内容预览（白名单）═══════════════════


def _resolve_within(repo_root: Path, rel_path: str) -> Path:
    """把相对路径解析成绝对路径，并确认它**仍在白名单根内**。

    **防 `..` 逃逸**：`Path.resolve()` 会把 `..` 消掉 ⇒ 再用
    `relative_to` 确认结果仍在白名单根（或白名单单文件）里。

    :raises ContentForbidden: 路径非法 / 不在白名单 / 逃逸出去了。
    """
    if not rel_path or not rel_path.strip():
        raise ContentForbidden("path 不能为空")
    candidate = Path(rel_path.strip())
    if candidate.is_absolute():
        raise ContentForbidden("path 必须是相对仓根的路径")
    try:
        resolved = (repo_root / candidate).resolve()
    except OSError as exc:
        raise ContentForbidden(f"路径解析失败：{exc}") from exc

    root = repo_root.resolve()
    for allowed in CONTENT_WHITELIST_DIRS:
        allowed_root = (root / allowed).resolve()
        try:
            resolved.relative_to(allowed_root)
        except ValueError:
            continue
        return resolved

    for allowed_file in CONTENT_WHITELIST_FILES:
        allowed_path = (root / allowed_file).resolve()
        if resolved == allowed_path:
            return resolved

    raise ContentForbidden(
        "这个路径不在可读白名单里（只许："
        + "、".join(CONTENT_WHITELIST_DIRS + CONTENT_WHITELIST_FILES)
        + "）"
    )


def read_content(repo_root: Path, rel_path: str) -> dict[str, Any]:
    """读一个产物的内容（**只读**、**白名单**、**有体积闸门**）。

    :return: `{path, size, mtime, content}`；
    :raises ContentForbidden: 不在白名单 / 后缀不对 ⇒ 400；
    :raises ContentTooLarge: 超过 `CONTENT_MAX_BYTES` ⇒ 413；
    :raises ContentNotFound: 文件不存在 / 读不到 ⇒ 404。
    """
    resolved = _resolve_within(repo_root, rel_path)

    suffix = resolved.suffix.lower()
    if suffix not in CONTENT_ALLOWED_SUFFIXES:
        raise ContentForbidden(
            f"只许读这些后缀：{'、'.join(sorted(CONTENT_ALLOWED_SUFFIXES))}"
        )

    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise ContentNotFound(f"读不到这个文件：{exc}") from exc

    if size > CONTENT_MAX_BYTES:
        raise ContentTooLarge(
            f"文件太大（{size} 字节 > {CONTENT_MAX_BYTES} 字节）—— 不预览"
        )

    try:
        content = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ContentNotFound(f"读不到这个文件：{exc}") from exc

    _size, mtime = _file_stat(resolved)
    return {
        "path": _rel_to_repo(resolved, repo_root),
        "size": size,
        "mtime": mtime,
        "content": content,
    }
