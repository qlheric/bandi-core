#!/usr/bin/env python
"""契约冻结校验：比对 `vendor/**` 与 `vendor/FREEZE.sha256`。

`vendor/` 里的五份契约是**只读冻结件**。它们能变的唯一合法路径是一条显式升级动作
（`scripts/pull_contract.ps1` = 拷源 → 重生成 FREEZE → 重跑 conformance），
任何"顺手改一下"都会被本脚本抓出来。

用法::

    python scripts/check_contract_drift.py             # 校验：一致 exit 0 / 漂移 exit 2
    python scripts/check_contract_drift.py --write     # 重生成 FREEZE.sha256（升级契约后用）
    python scripts/check_contract_drift.py --root DIR  # 指定仓根（默认本文件上一级）

退出码：

* ``0`` 一致
* ``2`` 漂移（内容变 / 少文件 / 多文件），会逐个点名
* ``1`` 用法或环境错误（vendor 不存在、FREEZE 缺失/损坏）

本脚本**只用标准库**：没有 jsonschema 也必须能跑（它是门禁，不是业务）。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

FREEZE_NAME = "FREEZE.sha256"
VENDOR_DIRNAME = "vendor"


def _force_utf8_stdio() -> None:
    """Windows 管道默认 GBK；中文 OK/ERROR 必须按 UTF-8 写出。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_vendor(vendor: Path) -> dict[str, str]:
    """返回 {相对 vendor 的 posix 路径: sha256}，跳过 FREEZE 自身。"""
    hashes: dict[str, str] = {}
    for path in sorted(vendor.rglob("*")):
        if not path.is_file():
            continue
        if path.parent == vendor and path.name == FREEZE_NAME:
            continue
        hashes[path.relative_to(vendor).as_posix()] = sha256_of(path)
    return hashes


def read_freeze(freeze: Path) -> dict[str, str]:
    """读 FREEZE.sha256（格式：``<64 位 sha256>  <相对路径>``，按路径排序）。"""
    frozen: dict[str, str] = {}
    for lineno, raw in enumerate(freeze.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            raise ValueError(f"{freeze}:{lineno} 格式不对：{raw!r}")
        digest, rel = parts
        frozen[rel.strip()] = digest.lower()
    return frozen


def write_freeze(freeze: Path, hashes: dict[str, str]) -> None:
    lines = [f"{digest}  {rel}" for rel, digest in sorted(hashes.items())]
    freeze.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def check(root: Path) -> int:
    vendor = root / VENDOR_DIRNAME
    freeze = vendor / FREEZE_NAME

    if not vendor.is_dir():
        print(f"ERROR: 找不到 {vendor}", file=sys.stderr)
        return 1
    if not freeze.is_file():
        print(
            f"ERROR: 找不到 {freeze}\n"
            f"       首次使用或刚升级契约：跑 `python scripts/check_contract_drift.py --write` 生成",
            file=sys.stderr,
        )
        return 1
    try:
        frozen = read_freeze(freeze)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    actual = scan_vendor(vendor)

    problems: list[tuple[str, str, str, str]] = []
    for rel in sorted(set(frozen) | set(actual)):
        expected = frozen.get(rel)
        got = actual.get(rel)
        if expected is None:
            problems.append(("EXTRA", rel, "-", got or "-"))
        elif got is None:
            problems.append(("MISSING", rel, expected, "-"))
        elif expected != got:
            problems.append(("CHANGED", rel, expected, got))

    if problems:
        print(f"DRIFT: {len(problems)} 个文件与 {FREEZE_NAME} 不一致")
        for kind, rel, expected, got in problems:
            print(f"  {kind:<7} {rel}")
            if expected != "-":
                print(f"          expected {expected}")
            if got != "-":
                print(f"          actual   {got}")
        print(
            "→ 契约只读：请恢复源字节，或用 `scripts/pull_contract.ps1` 显式升级并重生成 FREEZE",
            file=sys.stderr,
        )
        return 2

    by_contract: dict[str, int] = {}
    for rel in actual:
        top = rel.split("/", 1)[0]
        by_contract[top] = by_contract.get(top, 0) + 1
    detail = "、".join(f"{name} {count}" for name, count in sorted(by_contract.items()))
    print(f"OK: {len(actual)} 个文件与 {FREEZE_NAME} 一致（{detail}）")
    return 0


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description="vendor/ 契约冻结校验")
    parser.add_argument("--root", default=None, help="仓根目录（默认本文件上一级）")
    parser.add_argument("--write", action="store_true", help="重生成 FREEZE.sha256")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[1]
    vendor = root / VENDOR_DIRNAME
    if args.write:
        if not vendor.is_dir():
            print(f"ERROR: 找不到 {vendor}", file=sys.stderr)
            return 1
        hashes = scan_vendor(vendor)
        write_freeze(vendor / FREEZE_NAME, hashes)
        print(f"WROTE: {vendor / FREEZE_NAME}（{len(hashes)} 个文件）")
        return 0
    return check(root)


if __name__ == "__main__":
    raise SystemExit(main())
