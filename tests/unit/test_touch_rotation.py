"""`v2.touch.rotation` 的单测 —— 运行账轮转（TASK-047 / T17a）。

**测什么**（**每条都是判据**）：

1. 超限 ⇒ 改名存档 + 新建空文件；
2. 没超限 ⇒ **原封不动**；
3. 旧备份被清掉（`keep_days` 之前的）；
4. **原子性**：改名失败 ⇒ 原文件**不坏**；
5. 坏路径 / 不存在 ⇒ **不崩**；
6. 同日同秒撞名 ⇒ 加序号。

**不测什么**：业务语义（去重判定/审批判定）—— 那是 `test_touch_gateway.py` 的活。
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pytest

from v2.touch import rotation

#: 一个**固定**的时间戳（2026-11-08 12:00:00 **本地时间**）⇒ 备份名可预测。
FIXED_NOW = datetime(2026, 11, 8, 12, 0, 0).timestamp()


def _write(path: Path, text: str) -> Path:
    """写一个文件（**建父目录**）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ────────────────────────── 1. 超限 ⇒ 轮转 ──────────────────────────


def test_rotate_when_over_limit_creates_backup_and_empty_file(tmp_path: Path) -> None:
    """超限 ⇒ 原文件被改名成 `.bak`，**当前文件变成空的**（接着写）。"""
    target = _write(tmp_path / "feishu-events.jsonl", "x" * 500)

    result = rotation.rotate_if_needed(
        target, max_bytes=100, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is True
    assert result.backup is not None and result.backup.exists()
    assert result.backup.read_text(encoding="utf-8") == "x" * 500, "备份必须留全内容"
    assert target.exists(), "轮转后当前文件必须存在（接着写）"
    assert target.read_text(encoding="utf-8") == "", "轮转后当前文件必须是空的"


def test_backup_name_contains_date_and_sequence(tmp_path: Path) -> None:
    """备份名口径：`<原名>.<YYYY-MM-DD>.<n>.bak`。"""
    target = _write(tmp_path / "feishu-events.jsonl", "x" * 500)

    result = rotation.rotate_if_needed(
        target, max_bytes=100, keep_days=7, now=FIXED_NOW
    )

    assert result.backup is not None
    assert result.backup.name.startswith("feishu-events.jsonl.")
    assert result.backup.name.endswith(".bak")
    assert "2026-11-08.1.bak" in result.backup.name, "备份名必须带当天日期"


# ────────────────────────── 2. 未超限 ⇒ 不动 ──────────────────────────


def test_rotate_below_limit_leaves_file_untouched(tmp_path: Path) -> None:
    """没超限 ⇒ **一个字都不许动**（也不许产生备份）。"""
    target = _write(tmp_path / "feishu-events.jsonl", "x" * 50)

    result = rotation.rotate_if_needed(
        target, max_bytes=100, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is False
    assert result.backup is None
    assert target.read_text(encoding="utf-8") == "x" * 50
    assert list(tmp_path.glob("*.bak")) == [], "没超限不许产生备份"


def test_rotate_max_bytes_zero_disables_rotation(tmp_path: Path) -> None:
    """`max_bytes <= 0` ⇒ **关闭轮转**（文件再大也不动）。"""
    target = _write(tmp_path / "feishu-events.jsonl", "x" * 5000)

    result = rotation.rotate_if_needed(
        target, max_bytes=0, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is False
    assert target.read_text(encoding="utf-8") == "x" * 5000


# ────────────────────────── 3. 清理旧备份 ──────────────────────────


def test_prune_removes_backups_older_than_keep_days(tmp_path: Path) -> None:
    """`keep_days` 之前的备份 ⇒ 删掉；之后的 ⇒ **留着**。"""
    target = tmp_path / "feishu-events.jsonl"
    old = _write(tmp_path / "feishu-events.jsonl.2026-10-01.1.bak", "old")
    recent = _write(tmp_path / "feishu-events.jsonl.2026-11-07.1.bak", "recent")

    result = rotation.rotate_if_needed(
        target, max_bytes=100, keep_days=7, now=FIXED_NOW
    )

    assert old.exists() is False, "7 天前的备份必须清掉"
    assert recent.exists() is True, "7 天内的备份必须留着"
    assert result.pruned == [old]


def test_prune_keeps_everything_when_keep_days_zero(tmp_path: Path) -> None:
    """`keep_days <= 0` ⇒ **不删任何备份**（明确关闭清理 ⇒ 不误删）。"""
    target = tmp_path / "feishu-events.jsonl"
    old = _write(tmp_path / "feishu-events.jsonl.2020-01-01.1.bak", "old")

    rotation.rotate_if_needed(target, max_bytes=100, keep_days=0, now=FIXED_NOW)

    assert old.exists() is True, "keep_days=0 不许删备份"


def test_prune_ignores_files_that_are_not_backups(tmp_path: Path) -> None:
    """不是备份名的文件（哪怕旧）⇒ **不许删**（只认自己的备份格式）。"""
    target = tmp_path / "feishu-events.jsonl"
    other = _write(tmp_path / "feishu-events.jsonl.old", "别的文件")
    also = _write(tmp_path / "别的账.2020-01-01.1.bak", "别的账")

    rotation.rotate_if_needed(target, max_bytes=100, keep_days=7, now=FIXED_NOW)

    assert other.exists() is True
    assert also.exists() is True


# ────────────────────────── 4. 原子性 / 坏路径 ──────────────────────────


def test_rotate_failure_leaves_original_file_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """改名失败 ⇒ **原文件原封不动**（账本服务不许因为轮转失败而丢数据）。

    **怎么做**：把 `os.replace` 打成抛异常 ⇒ 模拟「文件被占用 / 磁盘满」。
    """
    target = _write(tmp_path / "feishu-events.jsonl", "重要数据")

    def boom(*_args, **_kwargs):
        raise OSError("文件被占用")

    monkeypatch.setattr(rotation.os, "replace", boom)

    result = rotation.rotate_if_needed(
        target, max_bytes=10, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is False
    assert result.backup is None
    assert target.read_text(encoding="utf-8") == "重要数据", "原文件必须完好"


def test_rotate_missing_file_is_noop(tmp_path: Path) -> None:
    """文件不存在 ⇒ **不崩**、不产生备份。"""
    result = rotation.rotate_if_needed(
        tmp_path / "根本没有.jsonl", max_bytes=100, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is False
    assert result.backup is None
    assert result.pruned == []


def test_rotate_on_directory_path_does_not_crash(tmp_path: Path) -> None:
    """路径是个**目录**（坏路径）⇒ 不崩，原样不动。"""
    target = tmp_path / "是个目录"
    target.mkdir()

    result = rotation.rotate_if_needed(
        target, max_bytes=10, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is False
    assert target.is_dir()


def test_rotate_on_directory_with_linux_stat_size_does_not_rotate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：Linux 目录 `st_size` 通常为 4096（> max_bytes）⇒ 仍绝不轮转目录。"""
    import pathlib
    import stat as stat_mod

    target = tmp_path / "linux_dir"
    target.mkdir()
    real_stat = pathlib.Path.stat

    class _FakeDirStat:
        st_mode = stat_mod.S_IFDIR | 0o755
        st_size = 4096

    def _fake_stat(self: Path, *args, **kwargs):
        if self == target:
            return _FakeDirStat()
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "stat", _fake_stat)

    result = rotation.rotate_if_needed(
        target, max_bytes=10, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is False
    assert result.backup is None
    assert target.is_dir()


def test_prune_survives_unreadable_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """列目录失败（权限/IO 故障）⇒ **不崩**，只是这次没清掉东西。"""
    import pathlib

    target = tmp_path / "账.jsonl"
    _write(target, "x" * 100)

    def boom(*_args, **_kwargs):
        raise OSError("读不到")

    monkeypatch.setattr(pathlib.Path, "iterdir", boom)

    pruned = rotation.prune_old_backups(target, keep_days=7, now=FIXED_NOW)

    assert pruned == [], "列目录失败 ⇒ 当作「没什么可清」，不许崩"


# ────────────────────────── 5. 撞名 ⇒ 加序号 ──────────────────────────


def test_second_rotation_same_day_uses_next_sequence(tmp_path: Path) -> None:
    """同一天连转两次 ⇒ 第二次用 `.2`（**不许覆盖第一次的备份**）。"""
    target = _write(tmp_path / "feishu-events.jsonl", "第一轮" * 10)

    first = rotation.rotate_if_needed(
        target, max_bytes=10, keep_days=7, now=FIXED_NOW
    )
    _write(target, "第二轮" * 10)
    second = rotation.rotate_if_needed(
        target, max_bytes=10, keep_days=7, now=FIXED_NOW
    )

    assert first.backup is not None and second.backup is not None
    assert first.backup != second.backup
    assert first.backup.read_text(encoding="utf-8") == "第一轮" * 10
    assert second.backup.read_text(encoding="utf-8") == "第二轮" * 10


# ────────────────────────── 6. 基准：10,000 条键 ──────────────────────────


def test_rotate_handles_ten_thousand_lines(tmp_path: Path) -> None:
    """**量级对照**：1 万行的账本轮转后**内容一点不丢**。"""
    target = tmp_path / "feishu-events.jsonl"
    lines = "\n".join(f'{{"key": "event:e{i}"}}' for i in range(10_000))
    _write(target, lines)

    result = rotation.rotate_if_needed(
        target, max_bytes=1000, keep_days=7, now=FIXED_NOW
    )

    assert result.rotated is True
    assert result.backup is not None
    assert len(result.backup.read_text(encoding="utf-8").splitlines()) == 10_000


def test_rotation_is_fast_enough_for_10k_lines(tmp_path: Path) -> None:
    """**耗时对照**：1 万行账本轮转 **< 1 秒**（不许卡住网关）。"""
    target = tmp_path / "feishu-events.jsonl"
    _write(target, "\n".join(f'{{"key": "event:e{i}"}}' for i in range(10_000)))

    started = time.perf_counter()
    rotation.rotate_if_needed(target, max_bytes=1000, keep_days=7, now=FIXED_NOW)
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0, f"轮转 1 万行花了 {elapsed:.3f}s —— 太慢"


# ══════════════ T17c（TASK-051）：跨备份合并（`.bak` 启动加载）══════════════


def _write_jsonl(path: Path, records: list[dict]) -> Path:
    """写一个 JSONL 文件（**一行一个对象**）。"""
    import json as _json

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(_json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )
    return path


def test_read_jsonl_with_backups_merges_across_backup_and_current(
    tmp_path: Path,
) -> None:
    """**判据 1（跨备份合并）**：`.bak` 里的键 **+** 当前文件里的键 ⇒ 都在。"""
    target = tmp_path / "feishu-events.jsonl"
    _write_jsonl(
        tmp_path / "feishu-events.jsonl.2026-11-07.1.bak",
        [{"key": "event:old"}, {"key": "event:mid"}],
    )
    _write_jsonl(target, [{"key": "event:new"}])

    rows = rotation.read_jsonl_with_backups(target, keep_days=7, now=FIXED_NOW)

    keys = {r.get("key") for r in rows}
    assert keys == {"event:old", "event:mid", "event:new"}, rows


def test_read_jsonl_with_backups_ignores_backups_outside_window(
    tmp_path: Path,
) -> None:
    """**判据 2（窗口过滤）**：超出 `keep_days` 的备份 **不读**。"""
    target = tmp_path / "feishu-events.jsonl"
    _write_jsonl(
        tmp_path / "feishu-events.jsonl.2026-01-01.1.bak",
        [{"key": "event:ancient"}],
    )
    _write_jsonl(target, [{"key": "event:fresh"}])

    rows = rotation.read_jsonl_with_backups(target, keep_days=7, now=FIXED_NOW)

    keys = {r.get("key") for r in rows}
    assert keys == {"event:fresh"}, rows


def test_read_jsonl_with_backups_keep_days_zero_reads_everything(
    tmp_path: Path,
) -> None:
    """**判据 3（`keep_days=0`）**：**不做日期过滤**（与「关闭清理」对齐）。"""
    target = tmp_path / "feishu-events.jsonl"
    _write_jsonl(
        tmp_path / "feishu-events.jsonl.2020-01-01.1.bak",
        [{"key": "event:ancient"}],
    )

    rows = rotation.read_jsonl_with_backups(target, keep_days=0, now=FIXED_NOW)

    keys = {r.get("key") for r in rows}
    assert keys == {"event:ancient"}, rows


def test_read_jsonl_with_backups_skips_bad_lines(tmp_path: Path) -> None:
    """**判据 4（坏行）**：坏行 **跳过**，其它键照样读得到。"""
    target = tmp_path / "feishu-events.jsonl"
    (tmp_path / "feishu-events.jsonl.2026-11-07.1.bak").write_text(
        "{not json\n" + '{"key": "event:good"}\n',
        encoding="utf-8",
    )
    target.write_text(
        "[1, 2, 3]\n" + '{"key": "event:good2"}\n' + "\n",
        encoding="utf-8",
    )

    rows = rotation.read_jsonl_with_backups(target, keep_days=7, now=FIXED_NOW)

    keys = {r.get("key") for r in rows}
    assert keys == {"event:good", "event:good2"}, rows


def test_read_jsonl_with_backups_same_key_later_wins(tmp_path: Path) -> None:
    """**判据 5（同 key 后者胜）**：同键 **只留最新一条**（当前文件里的赢）。"""
    target = tmp_path / "feishu-events.jsonl"
    _write_jsonl(
        tmp_path / "feishu-events.jsonl.2026-11-07.1.bak",
        [{"key": "event:dup", "at": "old"}],
    )
    _write_jsonl(target, [{"key": "event:dup", "at": "new"}])

    rows = rotation.read_jsonl_with_backups(target, keep_days=7, now=FIXED_NOW)

    same = [r for r in rows if r.get("key") == "event:dup"]
    assert len(same) == 1, f"同键只该留一条，实际 {len(same)} 条"
    assert same[0].get("at") == "new", "后写的（当前文件里的）必须赢"


def test_read_jsonl_with_backups_missing_file_returns_empty(
    tmp_path: Path,
) -> None:
    """**判据 6（文件不存在）**：返回 **空列表**（不是错误，不是崩溃）。"""
    rows = rotation.read_jsonl_with_backups(
        tmp_path / "根本没有.jsonl", keep_days=7, now=FIXED_NOW
    )
    assert rows == []


def test_read_jsonl_with_backups_custom_key_fn(tmp_path: Path) -> None:
    """**判据 7（自定义 `key_fn`）**：按给定的取键方式合并。"""
    target = tmp_path / "feishu-events.jsonl"
    _write_jsonl(
        tmp_path / "feishu-events.jsonl.2026-11-07.1.bak",
        [{"id": "a"}, {"id": "b"}],
    )
    _write_jsonl(target, [{"id": "b"}, {"id": "c"}])

    rows = rotation.read_jsonl_with_backups(
        target, keep_days=7, now=FIXED_NOW, key_fn=lambda r: r.get("id")
    )

    ids = [r.get("id") for r in rows]
    assert sorted(ids) == ["a", "b", "c"], rows
    dup = [r for r in rows if r.get("id") == "b"]
    assert len(dup) == 1, "同 id 只留一条"


def test_read_jsonl_with_backups_records_without_key_are_not_merged(
    tmp_path: Path,
) -> None:
    """**判据 8（没键的记录）**：**各自独立**（一条都不许被合并掉）。

    审批状态账的记录**没有 `key` 字段** ⇒ 若被合并 ⇒ 少读一条 ⇒ 漏提醒。
    """
    target = tmp_path / "feishu-approvals.jsonl"
    _write_jsonl(
        tmp_path / "feishu-approvals.jsonl.2026-11-07.1.bak",
        [{"kind": "approval_pending", "card_id": 1}],
    )
    _write_jsonl(
        target,
        [
            {"kind": "approval_pending", "card_id": 2},
            {"kind": "approval_decided", "card_id": 3},
        ],
    )

    rows = rotation.read_jsonl_with_backups(target, keep_days=7, now=FIXED_NOW)

    assert len(rows) == 3, f"没键的记录不许被合并，实际只剩 {len(rows)} 条"


def test_read_jsonl_with_backups_raises_when_nothing_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**判据 9（故障 ≠ 空）**：账本在、但**一个都读不出来** ⇒ 抛异常。"""
    target = tmp_path / "feishu-events.jsonl"
    target.write_text('{"key": "event:x"}\n', encoding="utf-8")

    original = Path.read_text

    def boom(self, *args, **kwargs):
        if self.name == "feishu-events.jsonl":
            raise OSError("读不出来")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", boom)

    with pytest.raises(rotation.FactLogUnavailable):
        rotation.read_jsonl_with_backups(target, keep_days=7, now=FIXED_NOW)


def test_read_jsonl_with_backups_orders_old_to_new(tmp_path: Path) -> None:
    """**判据 10（顺序）**：备份 **旧→新**，当前文件 **最后** ⇒ 后写覆盖前写。"""
    target = tmp_path / "feishu-events.jsonl"
    _write_jsonl(
        tmp_path / "feishu-events.jsonl.2026-11-06.1.bak",
        [{"key": "event:a"}],
    )
    _write_jsonl(
        tmp_path / "feishu-events.jsonl.2026-11-07.1.bak",
        [{"key": "event:b"}],
    )
    _write_jsonl(target, [{"key": "event:c"}])

    rows = rotation.read_jsonl_with_backups(target, keep_days=7, now=FIXED_NOW)

    assert [r.get("key") for r in rows] == ["event:a", "event:b", "event:c"], rows
