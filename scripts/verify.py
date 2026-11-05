#!/usr/bin/env python
"""两级验收脚本：运行层（runtime）+ 制度层（policy）。

* **runtime 层**（运行层）：契约指纹 / 全量测试 / M1 真跑 / 端到端。
  **T10a-2 才实现** —— 现在**故意 exit 3**，不是 exit 0。
  （假绿比没验更危险：什么都不做却 exit 0 的 verify.py，会被后来的人当成「验过了」。）
* **policy 层**（制度层）：**T10a-1 已实现**，就是本文件现在填的部分 ——
  四条制度红线（R1 / R2 / R6）+ 回执在位 + 凭据零命中。

## 用法

```bash
python scripts/verify.py --level policy    # 只跑制度层
python scripts/verify.py --level runtime   # 只跑运行层（未实现 ⇒ exit 3）
python scripts/verify.py --level all       # 两层（runtime 未实现 ⇒ exit 3）
python scripts/verify.py --root DIR        # 指定被检查的仓根（默认：仓根）
```

退出码：**0** 全绿 · **2** 有红 · **3** 运行层未实现 · **1** 环境/用法错误。

## 制度层五项的判据与口径（逐条写清，避免「凭感觉绿」）

| id | 判据 | 口径（实现口径 = 本表的说明） |
|----|------|------------------------------|
| `R1` | 不得有第二个 run 状态机 | 扫 `v2/**`（**除 `v2/bridge/**`**）的 `.py`：用 `ast` 解析（**注释与文档字符串天然不可见**）。命中判据 = ① 属性访问 `run.status`（含 `self.run.status`）；② 标识符 `run_status` / `run_state` 被**赋值**，且赋值来源**不是**「从外部快照读 status 的只读回传」（`X.get("status")` / `X["status"]`）；③ 定义了 `RunState` / `RunStatus` / `RunMachine` 类。**只读展示处**（把 M1 给的 status 原样读出并回传）**不算**违规 —— README R1 原话：「`run.status` 只许出现在 `v2/bridge/` 与**只读展示处**」。 |
| `R2` | 幂等 / 预算 / 审计只在 M1 | 扫 `v2/**`（**除 `v2/bridge/**`**）的 `.py`：用 `tokenize` 取**代码标识符**（NAME token），检查是否含 `idempot` / `budget` / `audit`。**注释（COMMENT）与字符串字面量（docstring、提示词）不算** —— 只有「实现级」标识符才算。 |
| `R6` | 判 Agent 成败只许看 `turn_end.reason.kind`，禁用「stderr 非空 = 失败」 | 扫 `v2/**`（**含 `v2/bridge/**`**）的 `.py`，**文件级 AND**：同一文件里既出现 `stderr`，又出现 `returncode` 或 `success=` ⇒ 违规。R6 不是「不许出现 stderr」——单看 stderr 不红；**拿 stderr 和 returncode/success 并列判成败**才红。 |
| `RECEIPTS` | 每单回执在位 | 扫 `<root>/.handoff/inbox/TASK-*.md` 的「状态」行；**状态含「已完成」**的卡，要求该卡的交付证据**在磁盘上存在**：<br>① 首选 `<root>/.handoff/outbox/RESULT-<同号>.md`（卡号归一化同 `delivery_gate.card_number`：`TASK-006a` ⇒ `006a`；`TASK-3` ⇒ `003`）；<br>② **或**该卡「状态」单元里**点名**的替代件（形如 `` `TASK-014b-verdict.md` ``）**确实存在于磁盘**（`outbox/` 或仓根下）—— 脑侧代跑收尾时脑会把单据名写进卡里，点名的文件在 = 证据在位。<br>缺失 ⇒ 红，并**列出缺失的卡号**。用了 ② 会在 detail 里点名用的是哪份单据（**不静默**）。 |
| `CREDENTIALS` | 凭据零命中 | 内部 `import` `touchstone` 模块（**非 subprocess**）扫 `<root>`；**有命中 ⇒ 红**（只报位置，不回显内容）。口径与 `scripts/touchstone.py` 完全一致（**同一份实现，不复制规则**）。 |

### 关于 `RECEIPTS` 的 ② 号口径（**这是判断题，需要拍板**）

仓里有一张 `TASK-015` 卡，状态写着「已完成」，但 `RESULT-015.md` **没落盘** ——
脑侧 verdict（`TASK-014b-verdict.md`）里如实记着「回执未由手产出（本 verdict 代替）」。

口径 ② 就是为这种「**脑在卡里点名了替代单据、且该单据确实在磁盘上**」的情形留的口子：
证据在位 ⇒ 算在位，但**必须点名**（不静默放行）。
若脑认为「没落 RESULT 就是没发生，不许有口子」，删掉 `_named_artifacts` /
`_artifact_exists` 两个函数与 `check_receipts` 里调用它们的那几行即可。

## 退出码的语义（别混）

* `0` = 制度层全绿。
* `2` = 制度层有红（**这是有效结论，不是脚本坏了**）。
* `3` = 运行层**未实现**。`--level runtime` 与 `--level all` 在 T10a-2 之前**一律**这个。
  `--level all` 时 **3 优先于 2**（运行层未实现 ⇒ 整体验收根本没做完，这是更本质的信息），
  制度层的红仍会**逐条打印**；想只看制度层结论请单独跑 `--level policy`。
* `1` = 环境/用法错误（root 不存在等）。

**不许假绿**：runtime 未实现时 `--level all` 必须 exit 3，不许因为 policy 层绿就 exit 0。
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import io
import re
import sys
import tokenize
from pathlib import Path
from typing import NamedTuple

# ────────────────────────────── 常量 ──────────────────────────────

#: 运行层待填清单（**还没有**对应实现，别当成已实现的功能）。
RUNTIME_CHECKS: tuple[str, ...] = (
    "契约指纹一致（check_contract_drift.py exit 0）",
    "conformance 全绿（pytest tests/conformance）",
    "M1 健康 + 一个 run 能开/能读/能续",
    "一个事件端到端 30 秒内跑完",
)

#: 制度层五项（**已实现**，见模块 docstring 的判据表）。
POLICY_CHECKS: tuple[str, ...] = (
    "R1 无第二个 run 状态机",
    "R2 幂等/预算/审计只在 M1",
    "R6 判成败只看 turn_end.reason.kind（全仓 grep stderr 无判成败逻辑）",
    "每单 RESULT 回执在位",
    "凭据扫描零命中（touchstone）",
)

#: R2 的实现级关键字（只在**代码标识符**里查；注释/docstring 不算）。
R2_KEYWORDS: tuple[str, ...] = ("idempot", "budget", "audit")

#: R1 里表示「自建 run 状态机」的类名（**确切名字**，不做前缀匹配）。
R1_STATE_CLASSES: frozenset[str] = frozenset({"RunState", "RunStatus", "RunMachine"})

#: R1 里表示 run 状态的可疑标识符。
R1_STATE_NAMES: frozenset[str] = frozenset({"run_status", "run_state"})

#: R6 的判据：文件里同时出现这两类东西 ⇒ 用 stderr 判成败了。
R6_STDERR_TOKEN = "stderr"
R6_VERDICT_TOKENS: tuple[str, ...] = ("returncode", "success=")

#: 扫描 `v2/` 时要排除的子目录（bridge 是调 M1 的地方，红线不管它）。
V2_EXCLUDED_DIRS: tuple[str, ...] = ("bridge",)


class EnvError(RuntimeError):
    """环境 / 用法错误 ⇒ 退出码 1（与「判红」的退出码 2 要分得开）。"""


# ──────────────────────────── 数据结构 ────────────────────────────


class CheckResult(NamedTuple):
    """一项制度检查的结果。

    :param cid: 检查 id（`R1` / `R2` / `R6` / `RECEIPTS` / `CREDENTIALS`）。
    :param ok: 是否通过。
    :param detail: 说明（**只报位置，不回显命中内容**）。
    """

    cid: str
    ok: bool
    detail: str

    def as_text(self) -> str:
        return f"[{'OK' if self.ok else 'FAIL'}] {self.cid} {self.detail}"


# ──────────────────────────── 通用工具 ────────────────────────────


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 强制成 UTF-8（容错）。

    **为什么必须**：Windows 控制台默认编码是 GBK(cp936)，而本脚本会打印
    `⇒` 这类**不在 GBK 字符集里**的符号 —— 不设这个，打印那一刻直接
    `UnicodeEncodeError` 崩掉（不是输出难看，是**脚本挂掉、退出码变 1**）。
    （2026-11-05 实测踩到：`--level all` 因一个 `⇒` 崩成 exit 1。）
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - 已被重定向到别处
                pass


def default_root() -> Path:
    """默认仓根（本文件在 `<仓根>/scripts/` 下 ⇒ 上两级）。"""
    return Path(__file__).resolve().parent.parent


def _v2_files(root: Path, *, include_bridge: bool = False) -> list[Path]:
    """列出 `v2/` 下要扫的 `.py` 文件。

    :param include_bridge: True ⇒ 连 `v2/bridge/` 一起扫（R6 要）；
        False ⇒ 排除 `v2/bridge/`（R1 / R2 要）。
    """
    v2 = root / "v2"
    if not v2.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(v2.rglob("*.py")):
        rel = path.relative_to(v2)
        if not include_bridge and rel.parts and rel.parts[0] in V2_EXCLUDED_DIRS:
            continue
        files.append(path)
    return files


def _read_text(path: Path) -> str | None:
    """读文本文件；读不了 / 是二进制 ⇒ None（跳过，不算红）。"""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:8000]:
        return None
    return data.decode("utf-8", errors="replace")


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:  # pragma: no cover - 防御性
        return path.as_posix()


# ────────────────────────────── R1 ──────────────────────────────


def _is_snapshot_read(node: ast.AST) -> bool:
    """这个表达式是不是「从外部对象读 status 的只读回传」？

    两种形状：
      * ``X.get("status")`` —— 调 M1 快照的 get；
      * ``X["status"]`` —— 取快照字典的 status 键。

    这两种**不构成第二个状态机**（只读 M1 给的值、原样回传），所以豁免。
    """
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "get":
            for arg in node.args:
                if isinstance(arg, ast.Constant) and arg.value == "status":
                    return True
    if isinstance(node, ast.Subscript):
        sl = node.slice
        if isinstance(sl, ast.Constant) and sl.value == "status":
            return True
    return False


def check_r1(root: Path) -> CheckResult:
    """R1：`v2/`（除 bridge）里不许有第二个 run 状态机。"""
    hits: list[str] = []
    for path in _v2_files(root, include_bridge=False):
        text = _read_text(path)
        if text is None:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        rel = _rel(root, path)
        for node in ast.walk(tree):
            # ① `run.status` 属性访问（含 `self.run.status`）。
            if isinstance(node, ast.Attribute) and node.attr == "status":
                value = node.value
                if isinstance(value, ast.Name) and value.id == "run":
                    hits.append(f"{rel}:{node.lineno} [run-status-attr]")
                elif (
                    isinstance(value, ast.Attribute)
                    and value.attr == "run"
                    and isinstance(value.value, ast.Name)
                    and value.value.id == "self"
                ):
                    hits.append(f"{rel}:{node.lineno} [run-status-attr]")
            # ③ 自建状态机类。
            if isinstance(node, ast.ClassDef) and node.name in R1_STATE_CLASSES:
                hits.append(f"{rel}:{node.lineno} [run-state-class]")
            # ② `run_status` 被赋值 —— 且不是只读快照回传。
            if isinstance(node, ast.Assign):
                names = [
                    t.id
                    for t in node.targets
                    if isinstance(t, ast.Name) and t.id in R1_STATE_NAMES
                ] + [
                    t.attr
                    for t in node.targets
                    if isinstance(t, ast.Attribute) and t.attr in R1_STATE_NAMES
                ]
                if names and not _is_snapshot_read(node.value):
                    hits.append(f"{rel}:{node.lineno} [run-status-assign]")

    if hits:
        return CheckResult(
            "R1", False, f"发现 {len(hits)} 处疑似第二个 run 状态机：" + "、".join(hits[:20])
        )
    return CheckResult("R1", True, "v2/（除 bridge）无第二个 run 状态机")


# ────────────────────────────── R2 ──────────────────────────────


def _code_identifiers(text: str) -> list[tuple[int, str]]:
    """取源码里的**代码标识符**及其行号（NAME token）。

    注释（COMMENT）与字符串字面量（docstring / 提示词）**不在其中** ——
    这正是 R2 要的「实现级」口径：写在注释里的 “budget” 不算自己实现了预算。

    **整文件 tokenize**（不是逐行）：逐行 tokenize 遇到缩进块会抛 IndentationError，
    标识符会整段漏掉（假阴性）。tokenize 自己按 INDENT/DEDENT 处理缩进。
    """
    found: list[tuple[int, str]] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        for tok in tokens:
            if tok.type == tokenize.NAME:
                found.append((tok.start[0], tok.string))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # 语法坏掉的文件：返回**已经拿到的**部分（不吞、不假装干净）。
        pass
    return found


def check_r2(root: Path) -> CheckResult:
    """R2：幂等 / 预算 / 审计**不许**在 `v2/` 里自己实现（bridge 除外）。"""
    hits: list[str] = []
    for path in _v2_files(root, include_bridge=False):
        text = _read_text(path)
        if text is None:
            continue
        rel = _rel(root, path)
        for lineno, name in _code_identifiers(text):
            low = name.lower()
            for kw in R2_KEYWORDS:
                if kw in low:
                    hits.append(f"{rel}:{lineno} [{kw}]")

    if hits:
        return CheckResult(
            "R2", False, f"发现 {len(hits)} 处实现级关键字：" + "、".join(hits[:20])
        )
    return CheckResult("R2", True, "v2/（除 bridge）无自己实现的幂等/预算/审计")


# ────────────────────────────── R6 ──────────────────────────────


def check_r6(root: Path) -> CheckResult:
    """R6：不许拿 stderr 和 returncode/success 并列判成败（**文件级**）。"""
    hits: list[str] = []
    for path in _v2_files(root, include_bridge=True):
        text = _read_text(path)
        if text is None:
            continue
        if R6_STDERR_TOKEN not in text:
            continue
        if any(tok in text for tok in R6_VERDICT_TOKENS):
            hits.append(_rel(root, path))

    if hits:
        return CheckResult(
            "R6",
            False,
            f"{len(hits)} 个文件同时出现 stderr 与 returncode/success（拿 stderr 判成败）："
            + "、".join(hits[:20]),
        )
    return CheckResult("R6", True, "v2/ 无「stderr + returncode/success」并列判成败的写法")


# ──────────────────────────── 回执在位 ────────────────────────────


def card_number(path: Path) -> str:
    """卡号（用于找对应回执）：`TASK-006a.md` ⇒ `006a`；`TASK-3.md` ⇒ `003`。

    与 `delivery_gate.card_number` 同口径（零填充到 3 位 + 原样保留字母后缀）。
    """
    match = re.search(r"TASK-(\d+)([a-z]*)", path.stem)
    if not match:
        return path.stem
    return f"{int(match.group(1)):03d}{match.group(2)}"


def read_status(card_text: str) -> str:
    """读 TASK 卡表格里的「状态」那一格（`| 状态 | xxx |`）。"""
    for line in card_text.splitlines():
        if line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and cells[0] == "状态":
                return cells[1]
    return ""


def _named_artifacts(status_cell: str) -> list[str]:
    """从「状态」单元里抠出被点名的单据文件名（反引号包着的 `.md`）。

    脑侧代跑收尾时脑会把替代单据名写进状态单元（形如 `` `TASK-014b-verdict.md` ``）。
    """
    return re.findall(r"`([^`]*\.md)`", status_cell)


def _artifact_exists(root: Path, name: str) -> bool:
    """点名的单据是不是真的在磁盘上（在 `outbox/` 或仓根下都找）。"""
    if (root / ".handoff" / "outbox" / name).exists():
        return True
    return (root / name).exists()


def check_receipts(root: Path) -> CheckResult:
    """每单「已完成」的卡都要有交付证据在位（见模块 docstring 的 RECEIPTS 口径）。"""
    inbox = root / ".handoff" / "inbox"
    outbox = root / ".handoff" / "outbox"
    if not inbox.is_dir():
        return CheckResult("RECEIPTS", True, "没有 .handoff/inbox/，无回执可查")

    missing: list[str] = []
    substituted: list[str] = []
    done = 0
    for card in sorted(inbox.glob("TASK-*.md")):
        text = _read_text(card)
        if text is None:
            continue
        status = read_status(text)
        if "已完成" not in status:
            continue
        done += 1
        num = card_number(card)
        if (outbox / f"RESULT-{num}.md").exists():
            continue
        # ② 号口径：卡里点名的替代单据**确实在磁盘上** ⇒ 证据在位（但要点名，不静默）。
        alt = [name for name in _named_artifacts(status) if _artifact_exists(root, name)]
        if alt:
            substituted.append(f"{num} 用卡内点名的 {'、'.join(alt)} 代替 RESULT-{num}.md")
            continue
        missing.append(num)

    if missing:
        detail = f"{done} 张已完成卡里缺 {len(missing)} 份回执，缺失卡号：{'、'.join(missing)}"
        if substituted:
            detail += "；" + "；".join(substituted)
        return CheckResult("RECEIPTS", False, detail)
    ok_detail = f"{done} 张已完成卡的交付证据全部在位"
    if substituted:
        ok_detail += "；" + "；".join(substituted)
    return CheckResult("RECEIPTS", True, ok_detail)


# ────────────────────────── 凭据零命中 ──────────────────────────


def _load_touchstone():
    """按文件路径加载 `touchstone` 模块（**不** subprocess，保证同一份规则）。"""
    path = Path(__file__).resolve().parent / "touchstone.py"
    spec = importlib.util.spec_from_file_location("_v2_touchstone", path)
    if spec is None or spec.loader is None:  # pragma: no cover - 防御性
        raise EnvError(f"加载不到 touchstone：{path}")
    module = importlib.util.module_from_spec(spec)
    # **必须**先注册进 sys.modules：`@dataclass` 解析时会回查
    # `sys.modules[cls.__module__].__dict__`，没注册会炸 AttributeError。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def check_credentials(root: Path) -> CheckResult:
    """凭据零命中（内部调用 touchstone 的实现，**同一份规则**）。"""
    try:
        touchstone = _load_touchstone()
    except (EnvError, OSError) as exc:
        raise EnvError(f"加载 touchstone 失败：{exc}") from exc
    findings = touchstone.scan(root)
    if findings:
        shown = "、".join(f.as_text() for f in findings[:20])
        more = f"（共 {len(findings)} 处，仅列前 20）" if len(findings) > 20 else ""
        return CheckResult("CREDENTIALS", False, f"命中 {len(findings)} 处疑似凭据{more}：{shown}")
    return CheckResult("CREDENTIALS", True, "凭据扫描零命中")


# ──────────────────────────── 制度层编排 ────────────────────────────


def run_policy(root: Path) -> list[CheckResult]:
    """跑制度层五项，返回结果列表（**一项红也继续跑完**，便于一次看到全部问题）。"""
    return [
        check_r1(root),
        check_r2(root),
        check_r6(root),
        check_receipts(root),
        check_credentials(root),
    ]


# ────────────────────────────── CLI ──────────────────────────────


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="两级验收：runtime（未实现 ⇒ exit 3）/ policy（制度层五项）。",
        epilog=(
            "制度层判据：R1=v2/(除bridge)无第二个 run 状态机；"
            "R2=v2/(除bridge)无实现级 idempot/budget/audit（注释与 docstring 不算）；"
            "R6=同文件同时出现 stderr 与 returncode/success=（拿 stderr 判成败）；"
            "RECEIPTS=每张「已完成」卡都有交付证据（同号 RESULT，或卡内点名且在磁盘上的单据）；"
            "CREDENTIALS=touchstone 零命中。"
            "退出码：0 全绿 / 2 有红 / 3 runtime 未实现 / 1 环境错误。"
        ),
    )
    parser.add_argument("--level", choices=("runtime", "policy", "all"), default="all")
    parser.add_argument("--root", default=None, help="被检查的仓根（默认：仓根）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else default_root()
    if not root.is_dir():
        print(f"verify: root 不存在或不是目录：{root}", file=sys.stderr)
        return 1

    runtime_pending = args.level in ("runtime", "all")
    if runtime_pending:
        # 运行层未实现：**必须** exit 3，不许因为 policy 层绿就假绿。
        print("verify: 运行层未实现（T10a-2 落地），按设计 exit 3。", file=sys.stderr)
        for name in RUNTIME_CHECKS:
            print(f"  [runtime] {name}", file=sys.stderr)

    if args.level == "runtime":
        return 3

    # ── 制度层 ──
    try:
        results = run_policy(root)
    except EnvError as exc:
        print(f"verify: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"verify: 环境错误：{exc}", file=sys.stderr)
        return 1

    failed = [r for r in results if not r.ok]
    for result in results:
        print(result.as_text())
    print(f"制度层：{len(results) - len(failed)}/{len(results)} 项通过")
    if failed:
        print(f"未通过：{'、'.join(r.cid for r in failed)}")

    if args.level == "all":
        # `--level all`：runtime 未实现 ⇒ **恒** exit 3（3 优先于 2）。
        # 理由：整体验收根本没做完，这是更本质的信息；制度层的红已逐条打印。
        print("运行层未实现 ⇒ 整体验收未完成（exit 3）。要看制度层结论请单独跑 --level policy。")
        return 3
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
