"""IANA 时区解析（带本机兜底）。

**为什么需要自己兜一层**：本机 Python **不带 IANA 时区库**（`tzdata` 没装、
`zoneinfo.TZPATH` 为空、`available_timezones()` 返回空集）。而 autoloop `rules.ts`
的时区校验靠 `Intl.DateTimeFormat` —— 不兜底的话，`rules.json` 里合法的
`"Asia/Shanghai"` 会被误判成「不是有效的时区」，整份规则文件直接红。

兜底来源（按序探测，都没有才算失败）：

1. `zoneinfo` 默认路径（装了 `tzdata` 或系统自带 `/usr/share/zoneinfo` 时命中）；
2. Git for Windows 自带的 `mingw64/share/zoneinfo`（本机命中，598 个时区）。

**探测不到就 fail closed**（时区一律判非法）：宁可让规则文件红，也不放行一个
算不出偏移的时区 —— 算错偏移会让 cron 在错误时刻触发，比拒绝危险。
"""

from __future__ import annotations

import os
import shutil
import zoneinfo
from functools import lru_cache
from pathlib import Path


class ZoneUnavailable(RuntimeError):
    """本机没有可用的 IANA 时区库 —— cron 语义无法计算（fail closed）。"""


def _expansions(base: Path) -> list[str]:
    """给定一个基准目录，列出它及其上溯目录可能承载 IANA 库的位置。

    **为什么这样枚举**：Git for Windows 的 `git.exe` 有两种常见落位 ——
    `<root>\\cmd\\git.exe` 与 `<root>\\mingw64\\bin\\git.exe`，而时区库恒定在
    `<root>\\mingw64\\share\\zoneinfo`。若只按固定层级拼（`parent.parent/share`），
    在 `cmd\\git.exe` 布局下会推出 `<root>\\share\\zoneinfo`（不存在）⇒
    **换台没装 tzdata 的机器就会误判时区**。所以这里从基准目录往上扫若干层，
    每层都试 `share/zoneinfo`、`mingw64/share/zoneinfo`、`usr/share/zoneinfo`。
    """
    out: list[str] = []
    # 上溯 4 层足够覆盖 mingw64\bin、cmd、libexec\git-core 等各种落位。
    for ancestor in (base, *list(base.parents)[:4]):
        out.append(str(ancestor / "share" / "zoneinfo"))
        out.append(str(ancestor / "mingw64" / "share" / "zoneinfo"))
        out.append(str(ancestor / "usr" / "share" / "zoneinfo"))
    return out


def _candidate_tzpaths() -> list[str]:
    """候选时区库目录（按优先级，去重）。

    覆盖 Git for Windows 的两种 `git.exe` 落位（`cmd\\git.exe` 与
    `mingw64\\bin\\git.exe`）以及 `GIT_EXEC_PATH` 分支；详见 `_expansions`。
    """
    candidates: list[str] = []

    # GIT_EXEC_PATH 指向 Git 的 mingw64 子目录（如 .../mingw64/libexec/git-core）
    # ⇒ 其上溯目录里的 share/zoneinfo 就是 IANA 库。
    git_exec = os.environ.get("GIT_EXEC_PATH")
    if git_exec:
        candidates.extend(_expansions(Path(git_exec)))

    git_bin = shutil.which("git")
    if git_bin:
        candidates.extend(_expansions(Path(git_bin).resolve().parent))

    seen: set[str] = set()
    unique: list[str] = []
    for path in candidates:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


@lru_cache(maxsize=1)
def _tz_library_ready() -> bool:
    """把可用的 IANA 库挂到 `zoneinfo` 上；返回是否成功。"""
    if zoneinfo.available_timezones():
        return True

    for path in _candidate_tzpaths():
        if not os.path.isdir(path):
            continue
        zoneinfo.reset_tzpath([path])
        if zoneinfo.available_timezones():
            return True

    # 全部落空 ⇒ 还原成空路径，并让调用方走 fail closed 分支。
    zoneinfo.reset_tzpath([])
    return False


@lru_cache(maxsize=1)
def available_timezones() -> frozenset[str]:
    """本机可用的 IANA 时区名集合（探测不到时为空集）。"""
    if not _tz_library_ready():
        return frozenset()
    return frozenset(zoneinfo.available_timezones())


def is_valid_timezone(name: object) -> bool:
    """时区名是否有效。

    口径对齐 autoloop `rules.ts` 的 `isZone`：`Intl.DateTimeFormat` 能构造即有效。
    Python 侧用 `ZoneInfo` 能加载即等价（两者都以 IANA 名为准）。
    """
    if not isinstance(name, str) or not name.strip():
        return False
    if not _tz_library_ready():
        return False
    try:
        zoneinfo.ZoneInfo(name)
    except Exception:  # ZoneInfoNotFoundError / ValueError
        return False
    return True


def zone(name: str) -> zoneinfo.ZoneInfo:
    """取时区对象；名字非法或本机无库就抛（调用方应先校验名字）。"""
    if not _tz_library_ready():
        raise ZoneUnavailable(
            "本机没有可用的 IANA 时区库（tzdata 未装，且未找到兜底目录）"
        )
    return zoneinfo.ZoneInfo(name)
