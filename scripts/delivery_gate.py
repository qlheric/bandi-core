#!/usr/bin/env python
"""交付门禁（delivery gate）：本地八步门禁 + 机器可读 verdict。

## 为什么要有这个

autoloop 的 delivery 插件语义是：**每步读回真状态、不信上一步响应、失败可续、幂等重跑**。
本脚本把那套语义落到本仓的交付流程上：一次跑完八步，任何一步红了就**停在那一步**，
并落一份 `var/delivery/<HEAD前12>.json` 给 CI / 脑看。

## 八步

| # | id         | 跑什么              | 怎么「读回真状态」                                              |
|---|------------|---------------------|-----------------------------------------------------------------|
| 1 | `scope`    | 变更范围 vs 单据边界 | `git status --porcelain -uall` + `git diff --name-only base..HEAD` |
| 2 | `contract` | 契约漂移            | 真跑 `scripts/check_contract_drift.py`，取**真实 exit code**      |
| 3 | `secrets`  | 敏感信息扫描        | 扫变更文件，只报 `文件:行`，**不回显内容**                       |
| 4 | `tests`    | V2 全量测试         | 真跑 `.venv/Scripts/python.exe -m pytest tests -q`（真实 exit）   |
| 5 | `m1`       | M1 全量测试（跨仓） | 真跑 `mvn clean test`（真实 exit）                              |
| 6 | `docs`     | 交接四件套          | 最新「已完成」卡的回执存在 + 当前卡状态提示                      |
| 7 | `rollback` | 回滚方案可执行      | `git cat-file -e <base>` + 已跟踪文件工作树干净                  |
| 8 | `verdict`  | 汇总                | 写 `var/delivery/<sha12>.json` + `latest.json`                   |

## 语义（照 autoloop）

* **读回真状态**：每步自己重新读一次系统（git / exit code / 文件内容），
  **不缓存上一步的结论**。`read_changed()` 每次调用都重新问 git。
* **失败即停**：任一步 fail ⇒ 立刻停，后面没跑的步**不记录**；verdict 保留已跑步骤。
* **可续**：`--resume` 从上次 verdict 的失败步继续；已过的便宜步真重跑（= 重新确认），
  昂贵步（tests / m1）沿用上次结果并注明。
* **幂等**：同一 HEAD 重跑两次，verdict 除 `when` / `ms` 外内容一致。

## 用法

```bash
python scripts/delivery_gate.py                              # 全八步
python scripts/delivery_gate.py --only scope,secrets,docs    # 子集
python scripts/delivery_gate.py --base <sha>                 # 指定 base（默认 HEAD~1）
python scripts/delivery_gate.py --json                       # 只输出 verdict JSON
python scripts/delivery_gate.py --resume                     # 从上次失败步继续
```

退出码：**0** 全过 · **2** 任一步 fail · **1** 环境/用法错误（缺 git/mvn/python 等）。

**只用标准库**（argparse/json/subprocess/re/...）——它是门禁，不许带依赖。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# ────────────────────────────── 常量 ──────────────────────────────

#: 七个「检查步」的固定顺序；`verdict` 是汇总步，永远最后、永远存在。
CHECK_STEPS: tuple[str, ...] = (
    "scope",
    "contract",
    "secrets",
    "tests",
    "m1",
    "docs",
    "rollback",
)

#: 全部八步（含汇总步），用于帮助文案与「最新已完成卡」判定。
STEP_ORDER: tuple[str, ...] = CHECK_STEPS + ("verdict",)

#: 便宜步（`--resume` 时真重跑以「重新确认」）；昂贵步沿用上次结果。
CHEAP_STEPS = frozenset({"scope", "contract", "secrets", "docs", "rollback"})

#: 范围豁免**前缀**：这些目录下的文件越界由别的步管，不在本步重复判红。
#:
#: 理由（三条都是同一句话：**制度文件与单据不由 TASK 卡边界定义**）：
#: * `vendor/` —— 冻结契约的越界由第 2 步 drift **精确**判定（谁能改、怎么改，
#:   `scripts/pull_contract.ps1` 是唯一合法入口），在 scope 里重复判没有信息量。
#: * `.handoff/` —— 手脑交接**单据**（TASK 卡 / 回执 / verdict 单据）是**脑**写的，
#:   不是手的产物；卡的 `_Boundary:_` 描述的是「手允许动的**业务**文件」，
#:   管不到脑自己写的单据。
EXEMPT_PREFIXES: tuple[str, ...] = ("vendor/", ".handoff/")

#: 范围豁免**文件名**（仓根级，制度文件）：
#: * `.gitignore` —— 入库白名单制度（「先全排除，再白名单」），是仓的**制度**不是业务文件；
#:   它由仓纪律（README / `.gitignore` 自身的注释）定义，不由单张 TASK 卡定义。
#: * `.gitattributes` —— 同理（换行归一化规则 / 冻结件 `-text` 规则）。
#:
#: 按**文件名**匹配（任意层级都算制度文件），因为子目录里也可能有各自的 `.gitignore`。
EXEMPT_FILE_NAMES: tuple[str, ...] = (".gitignore", ".gitattributes")

#: 豁免项在 detail 里的统一标签（**不静默吞** —— 豁免也要让人看见）。
EXEMPT_LABEL = "已豁免（制度/单据）"

#: 跨仓默认值（可用环境变量覆盖）。
DEFAULT_M1_REPO = r"G:\Agentwork_mvp\m1-agent-run-control-plane"
DEFAULT_MAVEN_CMD = r"G:\develop\apache-maven-3.9.16\bin\mvn.cmd"

#: 门禁内部跑 pytest 时打的环境变量 —— 用来**掐断递归**：
#: 门禁跑 pytest ⇒ pytest 跑到本脚本的测试文件 ⇒ 测试再跑门禁 ⇒ 无限套娃。
GATE_ACTIVITY_ENV = "DELIVERY_GATE_ACTIVE"

#: 敏感信息模式。**刻意不把 PEM 首行标记原样写进源码**：
#: 若源码里出现「标记头 … 尾标记」这样的连续文字，扫描器扫自己就命中 ⇒ 门禁自锁。
#: 所以用字符串拼接把它拆开。
_PEM_HEAD = "BEGIN"
_PEM_TAIL = "PRIVATE" + " " + "KEY"
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 标签名也**不包含**模式本身的可辨识片段（如 ``sk-``）——
    # 报告里回显标签等于半个指纹，测试断言「detail 不含内容」会被它绊倒。
    ("openai-style-key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("auth-token-assignment", re.compile(r"AUTH_TOKEN\s*[:=]\s*\S{8,}")),
    ("private-key-block", re.compile(_PEM_HEAD + " " + ".*" + " " + _PEM_TAIL)),
)

#: 单个文件超过这个大小就不扫了（避免把大二进制拖进内存）。
MAX_SCAN_BYTES = 2 * 1024 * 1024


class EnvError(RuntimeError):
    """环境 / 用法错误 ⇒ 退出码 1（**不是** 门禁判红，两者要分得开）。"""


# ────────────────────────────── 数据结构 ──────────────────────────────


@dataclass
class Ctx:
    """一次门禁运行的上下文（每步都从这里拿**当前**的真状态）。"""

    root: Path
    base: str
    sha: str
    selected: list[str]
    card_path: Path | None
    card_id: str | None
    card_no: str | None
    boundary: list[str]
    strict_docs: bool
    m1_repo: Path
    maven_cmd: str
    notes: list[str] = field(default_factory=list)


@dataclass
class StepResult:
    """一步的结果（写进 verdict 的 `steps[]`）。"""

    id: str
    ok: bool
    detail: str
    ms: int


# ────────────────────────────── 基础工具 ──────────────────────────────


def child_env() -> dict[str, str]:
    """子进程环境：**强制 UTF-8 输出**。

    Windows 下管道里的子进程默认用 GBK 编码 stdout；若父进程按 UTF-8 解码，
    每次都会得到一堆 U+FFFD 替换字符（看起来像中文乱码，实则是编码不匹配）。
    统一在子进程侧定死 UTF-8、父进程侧按 UTF-8 解 ⇒ 编码只走一条路。
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def cmd_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """跑一条 git 命令；git 不在 PATH 上 ⇒ EnvError（退出码 1，不是判红）。"""
    if shutil.which("git") is None:
        raise EnvError("找不到 git 可执行文件（PATH 里没有 git）")
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=child_env(),
        timeout=300,
    )


def read_changed(root: Path, base: str) -> list[str]:
    """**读回真状态**：本次变更的文件集合。

    两个来源合起来：
    * 工作树（含未跟踪）——`git status --porcelain -uall`；
    * 已提交区间——`git diff --name-only <base>..HEAD`。

    每次调用都**重新问 git**，不缓存 ⇒ 这就是「不信上一步响应」的落点。
    """
    paths: set[str] = set()

    status = cmd_git(root, "-c", "core.quotePath=false", "status", "--porcelain", "-uall")
    for line in status.stdout.splitlines():
        if len(line) < 4:
            continue
        name = line[3:].strip()
        if " -> " in name:  # 重命名：``R  old -> new``
            name = name.split(" -> ")[-1].strip()
        name = name.strip('"').replace("\\", "/")
        if name:
            paths.add(name)

    diff = cmd_git(root, "-c", "core.quotePath=false", "diff", "--name-only", f"{base}..HEAD")
    for line in diff.stdout.splitlines():
        name = line.strip().replace("\\", "/")
        if name:
            paths.add(name)

    return sorted(paths)


def _norm(path_text: str) -> str:
    """统一成小写 + 正斜杠（Windows 上比较路径用）。"""
    return path_text.replace("\\", "/").rstrip("/").lower()


def _is_absolute(text: str) -> bool:
    """是不是绝对路径（POSIX 根或 Windows 盘符）。"""
    return text.startswith("/") or bool(re.match(r"^[a-z]:", text))


def path_allowed(rel: str, boundary: list[str], root: Path) -> bool:
    """`rel`（仓相对路径）是否落在 `_Boundary:_` 列出的范围内。

    支持三种写法：
    * `a/b/c.py`      —— 精确文件；
    * `a/b/**`        —— 目录前缀（`**` 只在末尾时当「整棵子树」）；
    * `G:\\x\\y\\**`  —— 绝对路径前缀。
    """
    root_norm = _norm(str(root))
    target = _norm(rel)
    target_abs = target if _is_absolute(target) else f"{root_norm}/{target}"

    for raw in boundary:
        item = raw.strip().replace("\\", "/").rstrip("/")
        if not item:
            continue
        if item.endswith("/**"):
            prefix = item[:-3].rstrip("/")
            if not _is_absolute(prefix):
                prefix = f"{root_norm}/{prefix}"
            if target_abs.startswith(_norm(prefix) + "/"):
                return True
        else:
            if not _is_absolute(item):
                item = f"{root_norm}/{item}"
            if target_abs == _norm(item):
                return True
    return False


def is_exempt(rel: str) -> bool:
    """这个文件是不是「制度文件 / 单据」（不该由 `scope` 步判越界）。

    判据两张：
    * **前缀**（`EXEMPT_PREFIXES`）：`vendor/`（漂移步精确管）、`.handoff/`（脑的单据）；
    * **文件名**（`EXEMPT_FILE_NAMES`）：`.gitignore` / `.gitattributes`（仓的制度文件）。

    理由：**制度文件与单据不由 TASK 卡边界定义**（见常量块的注释）。
    """
    low = rel.replace("\\", "/").lower()
    if any(low.startswith(prefix) for prefix in EXEMPT_PREFIXES):
        return True
    return low.rsplit("/", 1)[-1] in EXEMPT_FILE_NAMES


def _exempt_note(exempted: list[str]) -> str:
    """把豁免文件写进 detail（**不静默吞**：豁免也要让人看见）。"""
    if not exempted:
        return ""
    shown = "、".join(exempted[:20])
    more = f"（共 {len(exempted)} 个，仅列前 20）" if len(exempted) > 20 else ""
    return f"；{EXEMPT_LABEL} {len(exempted)} 个：{shown}{more}"


# ────────────────────────────── TASK 卡 ──────────────────────────────


def card_key(path: Path) -> tuple[int, str]:
    """`TASK-006a.md` ⇒ (6, "a")；`TASK-009.md` ⇒ (9, "")。

    同号时 `""` < `"a"` ⇒ 拆单前的母单排在前面。
    """
    match = re.search(r"TASK-(\d+)([a-z]*)", path.stem)
    if not match:
        return (-1, path.stem)
    return (int(match.group(1)), match.group(2))


def card_number(path: Path) -> str:
    """卡号（用于找对应回执）：`TASK-006a.md` ⇒ ``006a``。"""
    match = re.search(r"TASK-(\d+)([a-z]*)", path.stem)
    if not match:
        return path.stem
    return f"{int(match.group(1)):03d}{match.group(2)}"


def list_cards(root: Path) -> list[Path]:
    """inbox 里所有 TASK 卡，按卡号排序（旧的在前）。"""
    inbox = root / ".handoff" / "inbox"
    if not inbox.is_dir():
        return []
    return sorted(inbox.glob("TASK-*.md"), key=card_key)


def read_boundary(card_text: str) -> list[str]:
    """从 TASK 卡里抠出 `_Boundary:_` 那一行的反引号列表。"""
    for line in card_text.splitlines():
        if "_Boundary:_" not in line:
            continue
        match = re.search(r"_Boundary:_\s*\|(.*?)\|", line)
        if not match:
            continue
        return [item for item in re.findall(r"`([^`]+)`", match.group(1))]
    return []


def read_status(card_text: str) -> str:
    """读 `| 状态 | ... |` 那一格。"""
    for line in card_text.splitlines():
        if line.strip().startswith("| 状态"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) >= 2:
                return cells[1]
    return ""


def result_path(root: Path, number: str) -> Path:
    """某张卡对应的回执路径。"""
    return root / ".handoff" / "outbox" / f"RESULT-{number}.md"


# ────────────────────────────── 八步实现 ──────────────────────────────


def step_scope(ctx: Ctx) -> tuple[bool, str]:
    """第 1 步：变更范围 vs 单据边界。

    越界 = 既不在 `_Boundary:_` 内、又不是**制度文件 / 单据**（见 `is_exempt`）。
    豁免的文件**要在 detail 里列出来**（不静默吞）——门禁要让人看见「哪些没判」，
    否则「没报越界」和「漏看了」就分不开了。
    """
    changed = read_changed(ctx.root, ctx.base)
    if not ctx.boundary:
        ctx.notes.append("scope：最新 TASK 卡没有 _Boundary:_，范围无法判定")
        return False, "边界为空（最新 TASK 卡未写 _Boundary:_）⇒ 无法判范围，fail-closed"

    violations: list[str] = []
    exempted: list[str] = []
    allowed = 0
    for path in changed:
        if is_exempt(path):
            exempted.append(path)
        elif path_allowed(path, ctx.boundary, ctx.root):
            allowed += 1
        else:
            violations.append(path)

    if violations:
        shown = "、".join(violations[:20])
        more = f"（共 {len(violations)} 个，仅列前 20）" if len(violations) > 20 else ""
        return (
            False,
            f"越界 {len(violations)} 个文件，不在 {ctx.card_id} 的 _Boundary:_ 内{more}：{shown}"
            + _exempt_note(exempted),
        )
    return (
        True,
        f"{len(changed)} 个变更文件：{allowed} 个落在 {ctx.card_id} 的 _Boundary:_ 内"
        + _exempt_note(exempted),
    )


def step_contract(ctx: Ctx) -> tuple[bool, str]:
    """第 2 步：契约漂移（真跑漂移脚本，取真实 exit code）。"""
    script = ctx.root / "scripts" / "check_contract_drift.py"
    if not script.is_file():
        raise EnvError(f"找不到漂移脚本：{script}")
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(ctx.root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=child_env(),
        timeout=300,
    )
    lines = (proc.stdout + proc.stderr).strip().splitlines()
    detail = f"check_contract_drift exit {proc.returncode}"
    if lines:
        detail += f"；{lines[-1].strip()}"
    return proc.returncode == 0, detail


def step_secrets(ctx: Ctx) -> tuple[bool, str]:
    """第 3 步：敏感信息扫描（**只报位置，不回显内容**）。"""
    changed = read_changed(ctx.root, ctx.base)
    self_path = Path(__file__).resolve()
    hits: list[str] = []
    scanned = 0

    for rel in changed:
        target = ctx.root / rel
        try:
            if not target.is_file():
                continue
            if target.resolve() == self_path:
                # 扫描器自己：源码里写着模式定义，扫自己容易自指假阳性。
                continue
            if target.stat().st_size > MAX_SCAN_BYTES:
                continue
            data = target.read_bytes()
        except OSError:
            continue
        if b"\x00" in data[:8000]:
            continue  # 二进制
        scanned += 1
        for lineno, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(line):
                    hits.append(f"{rel}:{lineno} [{label}]")

    if hits:
        shown = "、".join(hits[:20])
        more = f"（共 {len(hits)} 处，仅列前 20）" if len(hits) > 20 else ""
        return False, f"命中 {len(hits)} 处疑似敏感信息{more}（只报位置，不回显内容）：{shown}"
    return True, f"{scanned} 个变更文件未命中敏感信息模式"


def _pytest_summary(text: str) -> str:
    """从 pytest 输出里抠出摘要行，并**剔掉所有耗时**。

    pytest 的摘要是 ``220 passed in 162.31s (0:02:42)`` —— 里面三处耗时每次都不同。
    若原样写进 verdict 的 detail，同一 HEAD 重跑两次的 detail 就不一致，
    **幂等就废了**。所以只保留 ``220 passed`` 这一段（失败数也保留）。
    """
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if not re.match(r"^\d+ (passed|failed|error|no tests ran)", line) and " passed" not in line and " failed" not in line:
            continue
        # 砍掉 ``in 162.31s (0:02:42)`` 这类耗时尾巴。
        line = re.sub(r"\s+in\s+[\d.]+s\s*(\(\d+:\d{2}:\d{2}\))?", "", line)
        # 砍掉 ``--tb=short`` 之类的选项尾巴（如果有）。
        return line.strip()
    return "无摘要"


def step_tests(ctx: Ctx) -> tuple[bool, str]:
    """第 4 步：V2 全量测试（真跑，取真实 exit code）。"""
    python = ctx.root / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        python = Path(sys.executable)
        ctx.notes.append(f"tests：仓里没有 .venv，改用当前解释器 {python}")
    env = child_env()
    env[GATE_ACTIVITY_ENV] = "1"  # 掐断递归：本仓的 pytest 会跑门禁的测试文件
    proc = subprocess.run(
        [str(python), "-m", "pytest", "tests", "-q"],
        cwd=str(ctx.root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=7200,
    )
    summary = _pytest_summary(proc.stdout + proc.stderr)
    return proc.returncode == 0, f"pytest exit {proc.returncode}；摘要：{summary}"


def step_m1(ctx: Ctx) -> tuple[bool, str]:
    """第 5 步：M1 全量测试（跨仓，真跑 maven）。"""
    maven = Path(ctx.maven_cmd)
    if not maven.exists():
        raise EnvError(f"找不到 Maven：{maven}（用环境变量 MAVEN_CMD 指定）")
    pom = ctx.m1_repo / "java" / "control-plane" / "pom.xml"
    if not pom.is_file():
        raise EnvError(f"找不到 M1 pom：{pom}（用环境变量 M1_REPO 指定）")
    proc = subprocess.run(
        [str(maven), "-f", str(pom), "clean", "test"],
        cwd=str(ctx.m1_repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=child_env(),
        timeout=7200,
    )
    text = proc.stdout + proc.stderr
    summary = ""
    matches = re.findall(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)", text)
    if matches:
        summary = f"；最后一条：Tests run {matches[-1][0]}, Failures {matches[-1][1]}, Errors {matches[-1][2]}"
    return proc.returncode == 0, f"mvn clean test exit {proc.returncode}{summary}"


def step_docs(ctx: Ctx) -> tuple[bool, str]:
    """第 6 步：交接四件套。

    **硬判两项**：
    1. 存在一张状态为「已完成」的 TASK 卡；
    2. 该卡对应的 `RESULT-<卡号>.md` 存在（没落文件 = 没发生）。

    **只提示、不计 fail**：当前卡的状态、当前卡的回执是否已落盘、交接件 mtime
    是否晚于最后一次提交。理由：卡状态由**脑**维护（手不动状态字段），
    若门禁把「脑还没验收」当成代码问题，就会形成
    「写回执 → 脑验收 → 跑门禁」的死锁。要硬判状态用 `--strict-docs`。
    """
    if ctx.card_path is None or ctx.card_id is None:
        return False, "找不到 TASK 卡（.handoff/inbox/TASK-*.md）"

    root = ctx.root
    current_result = result_path(root, ctx.card_no or ctx.card_id)
    current_exists = current_result.is_file()
    current_status = read_status(ctx.card_path.read_text(encoding="utf-8", errors="replace"))

    cards = list_cards(root)
    done_card = None
    for card in reversed(cards):
        status = read_status(card.read_text(encoding="utf-8", errors="replace"))
        if "已完成" in status:
            done_card = card
            break
    if done_card is None:
        detail = "没有任何一张状态为「已完成」的 TASK 卡 ⇒ 四件套不完整"
        return (False, detail) if ctx.strict_docs else (True, detail + "（提示，不计 fail）")

    done_result = result_path(root, card_number(done_card))
    if not done_result.is_file():
        rel = done_result.relative_to(root).as_posix()
        return False, f"最新已完成卡 {done_card.name} 的回执缺失：{rel}"

    # 提示项 1：当前卡状态
    if "已完成" not in current_status:
        ctx.notes.append(f"docs：当前卡 {ctx.card_id} 状态为「{current_status}」（脑还没验收，提示，不计 fail）")
    # 提示项 2：当前卡回执是否已落盘
    if not current_exists:
        ctx.notes.append(f"docs：当前卡 {ctx.card_id} 的回执还没落盘（提示，不计 fail）")
    # 提示项 3：交接件 mtime vs 最后一次提交
    handoff_mtime = ctx.card_path.stat().st_mtime
    if current_exists:
        handoff_mtime = max(handoff_mtime, current_result.stat().st_mtime)
    commit = cmd_git(root, "log", "-1", "--format=%ct")
    if commit.returncode == 0 and commit.stdout.strip().isdigit():
        if handoff_mtime < int(commit.stdout.strip()):
            ctx.notes.append("docs：交接件 mtime 早于最后一次提交（提示，不计 fail）")

    detail = f"最新已完成卡 {done_card.stem} 的回执在"
    if "已完成" not in current_status and ctx.strict_docs:
        return False, f"{ctx.card_id} 状态为「{current_status}」，不是「已完成」"
    if not current_exists and ctx.strict_docs:
        rel = current_result.relative_to(root).as_posix()
        return False, f"当前卡 {ctx.card_id} 的回执缺失：{rel}"
    return True, detail


def step_rollback(ctx: Ctx) -> tuple[bool, str]:
    """第 7 步：回滚方案可执行。"""
    exists = cmd_git(ctx.root, "cat-file", "-e", ctx.base)
    if exists.returncode != 0:
        return False, f"base {ctx.base} 不是本仓的对象 ⇒ 无法作为回滚点"

    unstaged = cmd_git(ctx.root, "diff", "--quiet")
    staged = cmd_git(ctx.root, "diff", "--cached", "--quiet")
    if unstaged.returncode != 0 or staged.returncode != 0:
        return False, "工作树里已跟踪文件有未提交改动 ⇒ git revert 覆盖不到它们"

    return True, f"base {ctx.base[:12]} 是合法对象，已跟踪文件工作树干净；命令：git revert {ctx.base}"


STEP_FUNCS = {
    "scope": step_scope,
    "contract": step_contract,
    "secrets": step_secrets,
    "tests": step_tests,
    "m1": step_m1,
    "docs": step_docs,
    "rollback": step_rollback,
}


# ────────────────────────────── verdict ──────────────────────────────


def verdict_dir(root: Path) -> Path:
    """verdict 落盘目录（`var/` 在 .gitignore 里 ⇒ 是运行产物，不入库）。"""
    return root / "var" / "delivery"


def write_verdict(root: Path, verdict: dict) -> Path:
    """写 `var/delivery/<HEAD前12>.json` + `var/delivery/latest.json`。"""
    directory = verdict_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{verdict['sha'][:12]}.json"
    payload = json.dumps(verdict, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    target.write_text(payload, encoding="utf-8", newline="\n")
    (directory / "latest.json").write_text(payload, encoding="utf-8", newline="\n")
    return target


def load_latest_verdict(root: Path) -> dict | None:
    """读回上次的 verdict（`--resume` 用）。读不到就当没有。"""
    latest = verdict_dir(root) / "latest.json"
    if not latest.is_file():
        return None
    try:
        return json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# ────────────────────────────── 运行 ──────────────────────────────


def parse_only(text: str | None) -> list[str]:
    """解析 `--only`：逗号分隔的步 id；空 ⇒ 全七步检查。"""
    if not text or not text.strip():
        return list(CHECK_STEPS)
    wanted = [item.strip() for item in text.split(",") if item.strip()]
    unknown = [item for item in wanted if item not in STEP_ORDER]
    if unknown:
        raise EnvError(f"未知步骤 id：{'、'.join(unknown)}；可选：{','.join(STEP_ORDER)}")
    # 保持固定顺序（`--only` 的书写顺序不影响执行顺序）。
    return [step for step in CHECK_STEPS if step in wanted]


def build_context(args: argparse.Namespace) -> Ctx:
    """建上下文：读真状态（仓库根、HEAD、base、卡片、边界）。"""
    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[1]
    if not root.is_dir():
        raise EnvError(f"仓根不存在：{root}")
    if not (root / ".git").exists():
        raise EnvError(f"{root} 不是 git 仓库")

    top = cmd_git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise EnvError(f"{root} 不是 git 仓库（git rev-parse 失败）")
    root = Path(top.stdout.strip()).resolve()

    sha = cmd_git(root, "rev-parse", "HEAD")
    if sha.returncode != 0:
        raise EnvError("读不到 HEAD（是不是还没有任何提交？）")
    head = sha.stdout.strip()

    base = args.base or "HEAD~1"
    check_base = cmd_git(root, "cat-file", "-e", base)
    if check_base.returncode != 0:
        raise EnvError(f"base {base} 不是本仓的对象（HEAD~1 存在吗？）")

    # 最新 TASK 卡（`--card` 可指定）
    cards = list_cards(root)
    card: Path | None = None
    if args.card:
        wanted = args.card.strip()
        card = next((c for c in cards if c.stem.upper() == wanted.upper()), None)
        if card is None:
            raise EnvError(f"找不到 TASK 卡：{wanted}")
    elif cards:
        card = cards[-1]

    boundary: list[str] = []
    if card is not None:
        boundary = read_boundary(card.read_text(encoding="utf-8", errors="replace"))

    return Ctx(
        root=root,
        base=base,
        sha=head,
        selected=parse_only(args.only),
        card_path=card,
        card_id=card.stem if card else None,
        card_no=card_number(card) if card else None,
        boundary=boundary,
        strict_docs=bool(args.strict_docs),
        m1_repo=Path(os.environ.get("M1_REPO", DEFAULT_M1_REPO)),
        maven_cmd=os.environ.get("MAVEN_CMD", DEFAULT_MAVEN_CMD),
    )


def run_gate(ctx: Ctx, *, resume: bool) -> tuple[dict, int]:
    """跑门禁：返回 (verdict, 退出码)。"""
    steps: list[StepResult] = []
    exit_code = 0
    failed = False

    # ── `--resume`：从上次 verdict 的失败步继续 ──
    start_index = 0
    previous: dict | None = None
    if resume:
        previous = load_latest_verdict(ctx.root)  # 注意：传 **root**，不是 ctx
        if previous is None:
            ctx.notes.append("resume：没找到上次的 verdict（var/delivery/latest.json），从头跑")
        else:
            failed_ids = [s.get("id") for s in previous.get("steps", []) if not s.get("ok")]
            if failed_ids:
                first = failed_ids[0]
                if first in ctx.selected:
                    start_index = ctx.selected.index(first)
                else:
                    ctx.notes.append(f"resume：上次失败步 {first} 不在本次 --only 范围内，从头跑")
            else:
                ctx.notes.append("resume：上次没有失败步，全部重跑（重新确认）")

    for index, step_id in enumerate(ctx.selected):
        # 失败步之前的步：便宜步真重跑 = 「重新确认」；昂贵步沿用上次结果并注明。
        if index < start_index and previous is not None:
            prev_entry = next((s for s in previous.get("steps", []) if s.get("id") == step_id), None)
            if step_id not in CHEAP_STEPS and prev_entry is not None:
                steps.append(
                    StepResult(
                        id=step_id,
                        ok=bool(prev_entry.get("ok")),
                        detail=f"{prev_entry.get('detail', '')}（resume：昂贵步沿用上次结果，未重跑）",
                        ms=0,
                    )
                )
                continue

        started = time.perf_counter()
        try:
            ok, detail = STEP_FUNCS[step_id](ctx)
        except EnvError:
            raise
        except Exception as exc:  # 步骤内部炸了 ⇒ 判红，不是环境错
            ok, detail = False, f"步骤异常：{type(exc).__name__}: {exc}"
        elapsed = int((time.perf_counter() - started) * 1000)

        steps.append(StepResult(id=step_id, ok=ok, detail=detail, ms=elapsed))
        if not ok:
            failed = True
            exit_code = 2
            break  # 失败即停：后面的步不记录

    verdict = {
        "sha": ctx.sha,
        "base": ctx.base,
        "when": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "steps": [{"id": s.id, "ok": s.ok, "detail": s.detail, "ms": s.ms} for s in steps],
        "status": "failure" if failed else "success",
        "rollback_cmd": f"git revert {ctx.base}",
        "notes": list(ctx.notes),
    }
    return verdict, exit_code


def print_human(verdict: dict, verdict_file: Path | None) -> None:
    """人读的输出（`--json` 时这段不出现在 stdout）。"""
    for step in verdict["steps"]:
        mark = "OK  " if step["ok"] else "FAIL"
        print(f"[{mark}] {step['id']:<9} {step['detail']}  ({step['ms']}ms)")
    for note in verdict.get("notes", []):
        print(f"[提示] {note}")
    if verdict_file is not None:
        print(f"[verdict] {verdict_file}")
    print(f"[结果] status={verdict['status']}  sha={verdict['sha'][:12]}  base={verdict['base']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="交付门禁：八步本地门禁（读回真状态 / 失败即停 / 可续 / 幂等）"
    )
    parser.add_argument("--only", default=None, help="只跑这些步（逗号分隔）：" + ",".join(STEP_ORDER))
    parser.add_argument("--base", default=None, help="回滚基点（默认 HEAD~1）")
    parser.add_argument("--json", action="store_true", help="只输出 verdict JSON")
    parser.add_argument("--resume", action="store_true", help="从上次 verdict 的失败步继续")
    parser.add_argument("--root", default=None, help="仓根目录（默认本文件上一级）")
    parser.add_argument("--card", default=None, help="指定 TASK 卡（默认最新一张）")
    parser.add_argument("--strict-docs", action="store_true", help="把「卡片状态=已完成」当硬判（默认只提示）")
    args = parser.parse_args(argv)

    try:
        ctx = build_context(args)
        verdict, exit_code = run_gate(ctx, resume=args.resume)
        # 汇总步永远存在、永远最后（它就是这份文件本身）。
        verdict["steps"].append(
            {"id": "verdict", "ok": True, "detail": "verdict 已汇总", "ms": 0}
        )
        target = write_verdict(ctx.root, verdict)
    except EnvError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(verdict, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print_human(verdict, target)
    return exit_code


if __name__ == "__main__":
    # Windows 控制台默认 GBK，输出中文会 UnicodeEncodeError ⇒ 重配成 UTF-8。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - 非 tty 时可能不支持
                pass
    raise SystemExit(main())
