"""用户可见文案与 CLI 模板静态卫生守卫（v4.6.0）。

防止内部工程术语与假绿引导泄入最终用户界面：
1. 禁止在 UI 可见文案中泄露内部问题单编号（`B-\\d{3}` / `D-\\d{3}`）；
2. 禁止在 UI 标签/标题中暴露工程词 `（按需懒加载）` / `（懒加载）`；
3. 禁止在用户可见文本中宣称无法证伪的绝对词 `零幻觉` / `零误报`；
4. 禁止在引导命令或 UI 提示中预填假绿结论参数（`--verdict pass` / `--decision approved` / `--samples 100`）。

退出码：0 全净 / 2 发现违规文案。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

_BLOCK_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_LINE_COMMENT_RE = re.compile(r"(?m)^\s*//.*$")
_INLINE_COMMENT_RE = re.compile(r"(?<!:)//[^\n]*")
_PY_COMMENT_RE = re.compile(r"(?m)^\s*#.*$")

# 仅检查用户可见字符串（排除代码注释与 data-testid）
_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("internal_issue_code", re.compile(r"\b[BD]-\d{3}\b"), "禁止在用户可见文案中泄露内部跟踪编号（B-xxx / D-xxx）"),
    ("lazy_jargon", re.compile(r"[（(](?:按需)?懒加载[）)]"), "禁止在 UI 文案中暴露前端实现词（懒加载）"),
    ("overclaim_zero", re.compile(r"零幻觉|零误报"), "禁止在可见文案中出现不可证伪的绝对宣称（零幻觉/零误报）"),
    (
        "prefilled_fake_green",
        re.compile(r"--verdict\s+pass\b|--decision\s+approved\b|--samples\s+100\b", re.I),
        "禁止在命令模板/UI 中预填假绿结论参数",
    ),
)

_SKIP_LINE_TOKENS: tuple[str, ...] = ("data-testid=", "aria-testid=", "import ", "from '", 'from "')
_JSX_OR_STR_RE = re.compile(r"""(?:'([^'\n\\]*(?:\\.[^'\n\\]*)*)'|"([^"\n\\]*(?:\\.[^"\n\\]*)*)"|`([^`\n\\]*(?:\\.[^`\n\\]*)*)`|>([^<>{}\n]+)<)""")


def _strip_comments_ts(src: str) -> str:
    no_block = _BLOCK_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), src)
    out_lines: list[str] = []
    for line in no_block.splitlines():
        if _LINE_COMMENT_RE.match(line):
            out_lines.append("")
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def _scan_file(root: Path, path: Path, *, is_python: bool = False) -> list[dict[str, Any]]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    cleaned = _PY_COMMENT_RE.sub("", raw) if is_python else _strip_comments_ts(raw)
    rel = path.relative_to(root).as_posix()
    findings: list[dict[str, Any]] = []

    for lineno, line in enumerate(cleaned.splitlines(), 1):
        stripped = line.strip()
        if not stripped or any(tok in stripped for tok in _SKIP_LINE_TOKENS):
            continue
        if is_python:
            # 跳过纯 Python docstring / 注释说明行，仅扫描引号内的用户提示或命令模板
            if stripped.startswith(('"""', "'''")):
                continue
        segments = [next((g for g in m.groups() if g), "") for m in _JSX_OR_STR_RE.finditer(line)]
        if not segments:
            continue
        joined = " ".join(segments)
        for rule_id, pat, reason in _RULES:
            m = pat.search(joined)
            if m:
                findings.append(
                    {
                        "file": rel,
                        "line": lineno,
                        "rule": rule_id,
                        "match": m.group(0),
                        "reason": reason,
                    }
                )
    return findings


def scan_repo_visible_copy(root: Path) -> dict[str, Any]:
    root = Path(root).resolve()
    findings: list[dict[str, Any]] = []
    checked_files = 0

    for ui_dir in ("fde-ui/src", "fde-portal/src"):
        base = root / ui_dir
        if not base.is_dir():
            continue
        for ext in ("*.ts", "*.tsx"):
            for fp in sorted(base.rglob(ext)):
                if fp.name.endswith(".d.ts") or fp.name.endswith(".test.ts") or fp.name.endswith(".test.tsx"):
                    continue
                checked_files += 1
                findings.extend(_scan_file(root, fp, is_python=False))

    for py_rel in ("v2/fde/harness_driver.py",):
        fp = root / py_rel
        if fp.is_file():
            checked_files += 1
            findings.extend(_scan_file(root, fp, is_python=True))

    return {
        "schema_version": "bandi-visible-copy-gate/1.0",
        "ok": len(findings) == 0,
        "checked_files": checked_files,
        "violation_count": len(findings),
        "violations": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查用户可见文案是否泄露内部编号、实现术语或假绿预填参数")
    parser.add_argument("--root", default="", help="仓库根目录（默认自动定位）")
    parser.add_argument("--json", action="store_true", default=False)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent.parent
    report = scan_repo_visible_copy(root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report["ok"]:
        print(f"[OK] VISIBLE_COPY 已扫 {report['checked_files']} 个前端/模板文件，零文案违规")
    else:
        print(f"[FAIL] VISIBLE_COPY 发现 {report['violation_count']} 处可见文案违规：")
        for v in report["violations"][:20]:
            print(f"  - {v['file']}:{v['line']} [{v['rule']}] {v['match']!r} -> {v['reason']}")
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
