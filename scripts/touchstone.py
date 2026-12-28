#!/usr/bin/env python
"""凭据扫描器（touchstone）—— 扫全仓，**只报位置，绝不回显命中内容**。

## 为什么要有这个

「把这份仓拷到备份机上」之前要确认里面没有真凭据。
人工翻文件漏一个字就是泄露，所以交给脚本；而且**报告里只出现 `路径:行号`**，
连命中内容都不给 —— 报告本身也就不会变成第二份泄露源。

## 用法

```bash
python scripts/touchstone.py                # 扫仓根
python scripts/touchstone.py --root DIR     # 扫别的目录
python scripts/touchstone.py --json         # 单行 JSON（给机器读）
python scripts/touchstone.py --include-handoff   # 连 .handoff/ 一起扫（人工审计用）
```

退出码：**0** 无命中 · **2** 有命中 · **1** 环境错误（root 不存在 / 不可读）。

## 口径（判据与实现一一对应）

* **扫描范围**：`--root` 下**所有文本文件**；跳过目录 `.git`、`.venv`、`vendor/`、
  `var/`、`__pycache__`、`.pytest_cache`、`.handoff`（**除非** `--include-handoff`）；
  含 NUL 字节的文件判为**二进制**跳过（读前 8000 字节判定）；单文件超过 8 MB 跳过（防把大文件拖进内存）。
* **命中规则**：四条，规则名见输出里的 `[规则名]`（`_RULES`）。
* **占位符白名单**：命中片段里出现下列任一标记 ⇒ **不算命中**
  （`<...>` / `***` / `${...}` / 连续 4 个以上 `x` / `your-` / `example` /
  `placeholder` / `REPLACE_ME` / `...`）。
* **自身零命中**：规则模式**用字符串拼接构造**，源码里不出现连续的明文模式 ⇒
  本脚本扫自己零命中（测试会真扫自己，这条不许退化）。
* **只报位置**：输出形如 `相对路径:行号 [规则名]`，**永不打印命中内容**。

## 关于 `.handoff/` 为什么跳过（口径说明，**这条是判断题，不是随手定的**）

`.handoff/` 装的是**制度单据**（TASK 卡 / RESULT 回执 / verdict），
单据里天然会出现「规则示例」—— 比如 TASK 卡里写着「`AUTH_TOKEN = "..."` ⇒ 命中」
这类**示例本身**。扫单据 ⇒ **规则文档被自己的规则命中**（自我指涉假阳性），
红的是文档，不是泄露。

先例：仓里既有的 `scripts/delivery_gate.py` 把 `.handoff/` 与 `vendor/` 一起列进
`EXEMPT_PREFIXES`（理由：单据由脑维护，不归代码仓的边界管），本脚本沿用同一制度。

**要改口径**：把 `SKIP_DIRS` 里的 `".handoff"` 删掉即可（一个常量）；
或者用 `--include-handoff`（**只影响这一次扫描**，不改全局口径）。

## `--include-handoff`：连单据一起扫（**人工审计用**）

默认跳过 `.handoff/`（上面的理由）。但「这个仓能不能拷到备用机上」这个问题，
**单据里也可能有真凭据**（有人把 key 贴进卡里/回执里）⇒ 人工审计时
要能连单据一起扫。

* `--include-handoff` ⇒ **这一次**扫描把 `.handoff/` 也扫进去。
* **不传** ⇒ 行为与从前**一字不差**（`.handoff/` 照旧跳过）。
* **输出与退出码语义不变**（0 无命中 / 2 有命中 / 1 环境错误）。
* **它不是默认**：默认扫单据会把「规则示例」判成泄露 ⇒ **满屏假红**，
  人就不看了 —— 那比不扫还糟。要扫就**显式**要。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

# ────────────────────────────── 规则 ──────────────────────────────
#
# 模式一律**用拼接构造**：源码里若出现连续的明文模式，本脚本扫自己就自命中。
# （delivery_gate.py 的 secrets 步踩过同一坑，这里沿用同一手法。）
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # OpenAI 风格密钥：前缀 + 20 位以上字母数字。
    ("openai-style-key", re.compile("s" + "k-" + "[A-Za-z0-9]{20,}")),
    # 令牌赋值：标签 + 分隔符 + 16 位以上字母数字/下划线/连字符（可带引号，可不带）。
    ("auth-token-assignment", re.compile("AUTH_" + "TOKEN" + r"\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{16,}")),
    # PEM 私钥块首行。
    ("private-key-block", re.compile("-" * 5 + "BEGIN " + "[A-Z ]*" + "PRIVATE" + " KEY" + "-" * 5)),
    # 口令字面量：**只认带引号的**（`password = os.getenv(...)` 不算，那是取不是写）。
    ("password-literal", re.compile("pass" + "word" + r"\s*[:=]\s*[\"'][^\"']{8,}[\"']")),
)

#: 占位符标记（命中片段里出现任一 ⇒ 不算命中）。
#: 用意：把「这里是示例不是真凭据」从人的判断变成脚本的判断。
_PLACEHOLDERS: tuple[re.Pattern[str], ...] = (
    re.compile(r"<[^>]*>"),          # <redacted> 之类
    re.compile(r"\*\*\*"),            # ***
    re.compile(r"\$\{[^}]*\}"),       # ${...}
    re.compile(r"x{4,}", re.I),       # xxxx
    re.compile(r"your[-_]", re.I),    # your-*
    re.compile(r"example", re.I),
    re.compile(r"placeholder", re.I),
    re.compile(r"replace_me", re.I),
    re.compile(r"\.\.\."),            # ...
)

#: 跳过的目录名（任意层级都跳；遍历时直接剪枝，不进去）。
#:
#: `.handoff` 的理由见模块 docstring「关于 `.handoff/` 为什么跳过」。
#: `--include-handoff` 会把它**从跳过集里去掉**（只影响这一次扫描）。
# 仅跳过版本库外/gitignored 缓存与构建产物；严禁跳过受 .gitignore 白名单纳管的 `.agents`。
SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "vendor",
        "var",
        "__pycache__",
        ".pytest_cache",
        ".handoff",
        "node_modules",
        "target",
        "dist",
        "build",
    }
)

#: `--include-handoff` 时**从跳过集里拿掉**的目录（单据目录）。
HANDOFF_DIRNAME = ".handoff"

#: 二进制判定：前 N 字节里有 NUL 就当二进制。
BINARY_SNIFF_BYTES = 8000

#: 单文件大小上限（超过就跳过，不拖进内存）。
MAX_SCAN_BYTES = 8 * 1024 * 1024


class EnvError(RuntimeError):
    """环境 / 用法错误 ⇒ 退出码 1（与「扫到东西」的退出码 2 要分得开）。"""


# ──────────────────────────── 数据结构 ────────────────────────────


class Finding(NamedTuple):
    """一处命中。**只带位置与规则名，不带内容**（内容永不进这里）。

    用 NamedTuple 而不是 dataclass：dataclass 在被 `importlib` 动态加载时
    要求模块已注册进 `sys.modules`（否则 `verify.py` 加载它会炸）。
    """

    path: str
    line: int
    rule: str

    def as_text(self) -> str:
        return f"{self.path}:{self.line} [{self.rule}]"


# ──────────────────────────── 核心逻辑 ────────────────────────────


def is_placeholder(fragment: str) -> bool:
    """命中片段是不是「占位符」？是 ⇒ 不算真凭据。"""
    return any(p.search(fragment) for p in _PLACEHOLDERS)


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:BINARY_SNIFF_BYTES]


def skip_dirs(*, include_handoff: bool = False) -> frozenset[str]:
    """这一次扫描要跳过的目录名集合。

    :param include_handoff: True ⇒ **不跳** `.handoff/`（连单据一起扫）。
    """
    if include_handoff:
        return frozenset(d for d in SKIP_DIRS if d != HANDOFF_DIRNAME)
    return SKIP_DIRS


def iter_text_files(root: Path, *, include_handoff: bool = False):
    """产出 root 下所有「要扫的」文本文件（已跳目录 / 二进制 / 超大文件）。

    用 `os.walk` **剪枝**：跳过目录根本不进去（`.venv` / `vendor` 很大，
    进去遍历就是白烧时间）。
    """
    skip = skip_dirs(include_handoff=include_handoff)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def scan_file(path: Path, rel: str) -> list[Finding]:
    """扫一个文件，返回命中列表（只报位置）。"""
    try:
        if path.stat().st_size > MAX_SCAN_BYTES:
            return []
        data = path.read_bytes()
    except OSError:
        return []
    if _is_binary(data):
        return []

    findings: list[Finding] = []
    text = data.decode("utf-8", errors="replace")
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule, pattern in _RULES:
            for match in pattern.finditer(line):
                fragment = match.group(0)
                if is_placeholder(fragment):
                    continue
                findings.append(Finding(path=rel, line=lineno, rule=rule))
    return findings


def scan(root: Path, *, include_handoff: bool = False) -> list[Finding]:
    """扫整个 root，返回全部命中（按路径 + 行号排序）。

    :param include_handoff: True ⇒ 连 `.handoff/` 一起扫（人工审计用）。
    """
    if not root.exists():
        raise EnvError(f"root 不存在：{root}")
    if not root.is_dir():
        raise EnvError(f"root 不是目录：{root}")
    findings: list[Finding] = []
    for path in iter_text_files(root, include_handoff=include_handoff):
        rel = path.relative_to(root).as_posix()
        findings.extend(scan_file(path, rel))
    findings.sort(key=lambda f: (f.path, f.line, f.rule))
    return findings


# ────────────────────────────── CLI ──────────────────────────────


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 强制成 UTF-8（容错）。

    **为什么必须**：Windows 控制台默认编码是 GBK(cp936)，中文输出会被
    mangle 成乱码（不崩，但人没法读、机器也没法比对）。
    （2026-11-05 实测踩到：子进程捕获 stdout 时全是 `?`。）
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - 已被重定向到别处
                pass


def default_root() -> Path:
    """默认扫仓根（本文件在 `<仓根>/scripts/` 下 ⇒ 上两级）。"""
    return Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="凭据扫描：只报 路径:行号 [规则名]，绝不回显命中内容。",
    )
    parser.add_argument("--root", default=None, help="扫描根目录（默认：仓根）")
    parser.add_argument("--json", action="store_true", help="输出单行 JSON")
    parser.add_argument(
        "--include-handoff",
        action="store_true",
        help="连 .handoff/ 单据一起扫（人工审计用；默认跳过，见模块 docstring）",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else default_root()

    try:
        findings = scan(root, include_handoff=args.include_handoff)
    except EnvError as exc:
        print(f"touchstone: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:  # 权限 / IO 层面的环境问题
        print(f"touchstone: 读目录失败：{exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = {
            "findings": [f._asdict() for f in findings],
            "count": len(findings),
        }
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return 2 if findings else 0

    print(f"命中 {len(findings)} 处")
    for finding in findings:
        print(finding.as_text())
    return 2 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
