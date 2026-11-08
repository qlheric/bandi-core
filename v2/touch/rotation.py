"""**运行账轮转** —— 让「只追加」的文件**不会无限长**（T17a / TASK-047）。

## 为什么要它（审查待办 2/3）

去重表（`feishu-events.jsonl`）与审批状态账（`feishu-approvals.jsonl`）
都是**只追加**的 JSONL —— 跑得越久越大 ⇒ 迟早撑爆磁盘、拖慢读。

本模块给它们一个**统一的轮转口径**：

1. **超限就改名** —— 文件大小超过 `max_bytes` ⇒ 把它改名成
   `<原名>.YYYY-MM-DD.<n>.bak`（同一天同一秒撞名 ⇒ `<n>` 递增），
   然后**新建一个空文件**接着写；
2. **过期就清** —— `.bak` 里日期比 `keep_days` 天前更早的 ⇒ 删掉；
3. **坏了不崩** —— 路径不存在 / 不可写 / 磁盘满 ⇒ **原文件不碰**，
   返回一个「没轮转」的结果（**账本服务不许因为轮转失败而停摆**）。

## 原子性（关键）

轮转用 `os.replace`（同目录内**原子改名**）⇒ 要么改名成功、要么**原封不动**。
**先改名后建空文件**：万一建空文件失败 ⇒ 内容**还在 `.bak` 里**（**不丢数据**），
只是新文件暂时不存在（下一笔追加会重新创建）。

## 命名口径

* `<原名>` —— 含扩展名（`feishu-events.jsonl`）；
* 日期 —— **本地时区**的那一天（`YYYY-MM-DD`）；
* `<n>` —— 从 `1` 起，**同秒冲突**时递增（撞了就往后找空位）。

## 参数语义（**故意选得保守**）

* `max_bytes <= 0` ⇒ **关闭轮转**（只清理旧备份）；
* `keep_days <= 0` ⇒ **不清理任何备份**（明确关闭清理）——
  与「保留 0 天」这种读法冲突时，**以「关掉」为准**（更安全 ⇒ 不误删）。
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

#: 本模块的日志器（**不打印内容**，只记文件名）。
LOGGER = logging.getLogger("v2.touch.rotation")

#: 备份文件名的匹配式 —— `<原名>.<YYYY-MM-DD>.<n>.bak`。
#:
#: **为什么用正则而不是 `str.split`**：原名本身**可能带点**
#: （`feishu-events.jsonl`）⇒ 按最后三段拆最稳。
BACKUP_PATTERN = re.compile(
    r"^(?P<stem>.+)\.(?P<date>\d{4}-\d{2}-\d{2})\.(?P<seq>\d+)\.bak$"
)

#: 备份文件的扩展名。
BACKUP_SUFFIX = ".bak"


@dataclass(frozen=True)
class RotateResult:
    """一次轮转的结果（**纯数据**，便于单测断言）。

    * `rotated` —— 这次**有没有真的轮转**（改名 + 新建空文件）；
    * `backup` —— 改名出来的备份文件位置（**没轮转 ⇒ `None`**）；
    * `pruned` —— 这次**清掉了哪些过期备份**（新到旧）。
    """

    rotated: bool = False
    backup: Path | None = None
    pruned: list[Path] = field(default_factory=list)


def _backup_dir_and_prefix(path: Path) -> tuple[Path, str]:
    """备份文件所在的目录与**前缀**（`<原名>.`）。

    备份名 = `<前缀><日期>.<序号>.bak` ⇒ 前缀必须**带原扩展名**。
    """
    return path.parent, f"{path.name}."


def _existing_backups(path: Path) -> list[Path]:
    """列出这个文件对应的**所有备份**（按文件名排序 ⇒ 老的在前）。"""
    directory, prefix = _backup_dir_and_prefix(path)
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    backups = [
        entry
        for entry in entries
        if entry.name.startswith(prefix)
        and entry.name.endswith(BACKUP_SUFFIX)
        and BACKUP_PATTERN.match(entry.name)
    ]
    backups.sort(key=lambda item: item.name)
    return backups


def _next_backup_path(path: Path, *, day: str) -> Path:
    """给今天的这一轮找**没被占用的**备份名（撞名就加序号）。"""
    directory, prefix = _backup_dir_and_prefix(path)
    seq = 1
    candidate = directory / f"{prefix}{day}.{seq}{BACKUP_SUFFIX}"
    while candidate.exists():
        seq += 1
        candidate = directory / f"{prefix}{day}.{seq}{BACKUP_SUFFIX}"
    return candidate


def _backup_date(path: Path) -> str | None:
    """从备份文件名里取出**日期段**（`YYYY-MM-DD`）；认不出 ⇒ `None`。"""
    match = BACKUP_PATTERN.match(path.name)
    if match is None:
        return None
    return match.group("date")


def _parse_day(day: str) -> datetime | None:
    """把 `YYYY-MM-DD` 解析成 `datetime`（解析不了 ⇒ `None`）。"""
    try:
        return datetime.strptime(day, "%Y-%m-%d")
    except (TypeError, ValueError):
        return None


def prune_old_backups(path: Path, *, keep_days: int, now: float) -> list[Path]:
    """清掉 `keep_days` 天**之前**的备份 ⇒ 返回清掉的文件列表。

    * `keep_days <= 0` ⇒ **不清**（明确关闭清理 ⇒ 不误删）；
    * 日期段认不出的备份 ⇒ **保留**（不猜 ⇒ 不误删）；
    * 删不掉（权限/占用）⇒ **跳过**（不许因为删备份把调用方搞崩）。

    **口径按「日期」比**（不是按秒）⇒ 今天 10:00 轮转出来的备份
    与 7 天前 00:00 的备份**都算「还留着」**（保留最近 `keep_days` 个自然日）。
    """
    if keep_days <= 0:
        return []
    today = datetime.fromtimestamp(float(now)).date()
    cutoff = today - timedelta(days=int(keep_days))
    pruned: list[Path] = []
    for backup in _existing_backups(path):
        day = _backup_date(backup)
        if day is None:
            continue
        parsed = _parse_day(day)
        if parsed is None:
            continue
        if parsed.date() >= cutoff:
            continue
        try:
            backup.unlink()
        except OSError as exc:
            LOGGER.warning("删不掉旧备份（跳过）：%s（%s）", backup.name, exc)
            continue
        pruned.append(backup)
    return pruned


def rotate_if_needed(
    path: Path,
    *,
    max_bytes: int,
    keep_days: int,
    now: float,
) -> RotateResult:
    """文件超限就轮转 ⇒ 返回 `RotateResult`。

    :param path: 目标文件（**不存在 ⇒ 什么都不做**）；
    :param max_bytes: 轮转阈值（字节）；**`<= 0` ⇒ 关闭轮转**；
    :param keep_days: 备份保留天数；**`<= 0` ⇒ 不清理**；
    :param now: 当前时间（epoch 秒）—— **可注入** ⇒ 测得到、不用真等。

    **失败不崩**：路径是目录 / 不可写 / 磁盘满 ⇒ 返回「没轮转」的结果，
    **原文件不碰**（账本服务不许因为轮转失败而停摆）。
    """
    target = Path(path)
    pruned = prune_old_backups(target, keep_days=keep_days, now=now)

    if max_bytes <= 0:
        return RotateResult(rotated=False, backup=None, pruned=pruned)

    try:
        size = target.stat().st_size
    except OSError:
        # 文件不存在 / 读不到 ⇒ 没东西可轮转（**不是错误**）。
        return RotateResult(rotated=False, backup=None, pruned=pruned)
    if size <= max_bytes:
        return RotateResult(rotated=False, backup=None, pruned=pruned)

    day = datetime.fromtimestamp(float(now)).strftime("%Y-%m-%d")
    backup = _next_backup_path(target, day=day)
    try:
        # **原子改名** ⇒ 失败时原文件**原封不动**。
        os.replace(target, backup)
    except OSError as exc:
        LOGGER.warning("轮转失败（原文件保留）：%s（%s）", target.name, exc)
        return RotateResult(rotated=False, backup=None, pruned=pruned)

    # 改名成功 ⇒ 建一个**空文件**接着写。
    # 建不出来 ⇒ 内容**还在备份里**（**不丢数据**）⇒ 只记日志。
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    except OSError as exc:
        LOGGER.warning("轮转后建新文件失败（内容仍在备份里）：%s（%s）", target.name, exc)

    LOGGER.info("已轮转：%s ⇒ %s", target.name, backup.name)
    return RotateResult(rotated=True, backup=backup, pruned=pruned)
