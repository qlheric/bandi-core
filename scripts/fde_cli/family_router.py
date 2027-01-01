"""`bandi fde`（`scripts/fde.py`）5 大名词族路由收敛器（v4.4 Change 5 · 99→5 零破坏收口）。

设计原则：
1. 将全部既有扁平交付子命令精确归入 5 大顶层族：`eng`、`ac`、`portal`、`ops`、`admin`；
2. 默认 `fde.py --help` / `bandi fde --help` 仅展示 5 大族导航，消灭 99 条扁平命令刷屏；
3. 支持 `fde.py <family> <command> ...`（含去族前缀短别名，如 `fde.py ac dispatch` → `ac-dispatch`）；
4. 100% 兼容既有扁平子命令调用（`fde.py preflight --json`、`fde.py create ...`），零破坏既有脚本与测试。
"""

from __future__ import annotations

from typing import Sequence

FAMILY_ORDER: tuple[str, ...] = ("eng", "ac", "portal", "ops", "admin")

FAMILY_DESCRIPTIONS: dict[str, str] = {
    "eng": "立项、激活、上下文台账、ARD、条款注册表、仓库/数据库摸底、POC 与治理档位",
    "ac": "AC 派单、作业流监控、盲审/晋升、证据与评测、影子回归、本地只读工具与能力包",
    "portal": "Go-Live 交付包、老板一页纸简报、离线合规包、交接归档包与上线后复盘",
    "ops": "环境预检、主动巡检、备份演练、气隙包、只读索引、SLA 分诊、合规保留与清理",
    "admin": "操作员管理、AI 员工卡路由、受控插件挂载、模板资产库与外部供应商/基准管理",
}

FAMILY_COMMANDS: dict[str, tuple[str, ...]] = {
    "eng": (
        "activate",
        "ard-create",
        "ard-lock",
        "clause-registry-save",
        "clause-registry-show",
        "context-add-fact",
        "context-add-interface",
        "context-add-prototype",
        "context-add-question",
        "context-resolve-question",
        "context-revise-fact",
        "context-show",
        "create",
        "data-opportunity-save",
        "demo-prepare",
        "intake-repo",
        "l3-accept",
        "manifest-save",
        "manifest-show",
        "pg-intake-build",
        "poc-decide",
        "poc-save",
        "portfolio",
        "profile-set",
        "quota-renegotiate",
        "trace",
    ),
    "ac": (
        "ac-ai-review",
        "ac-dispatch",
        "ac-job-cancel",
        "ac-job-start",
        "ac-job-tail",
        "ac-promote",
        "ac-review",
        "capability-packs",
        "dispatch-plan",
        "dogfood-run",
        "eval-promote-agent",
        "eval-record-evidence",
        "eval-run",
        "evidence-add",
        "evidence-invalidate",
        "local-probe",
        "local-tool-run",
        "promote-task",
        "receipt-import",
        "scorecard-save",
        "shadow-record",
        "shadow-summary",
    ),
    "portal": (
        "compliance-pack-export",
        "compliance-pack-verify",
        "exec-brief",
        "exec-brief-verify",
        "export-compliance-pack",
        "handover-export",
        "handover-report",
        "handover-report-verify",
        "handover-verify",
        "packet-save",
        "post-launch-review-add",
    ),
    "ops": (
        "airgap-build",
        "airgap-verify",
        "backup-create",
        "backup-drill",
        "index-drop",
        "index-rebuild",
        "index-stat-analyze",
        "index-status",
        "index-verify",
        "legal-hold",
        "patrol-config",
        "patrol-portfolio",
        "patrol-run",
        "preflight",
        "purge",
        "sla-triage",
    ),
    "admin": (
        "agent-list",
        "agent-register",
        "agent-route",
        "agent-transition",
        "benchmark-register",
        "operator-add",
        "operator-list",
        "operator-revoke",
        "plugin-trust",
        "plugins-mount",
        "plugins-show",
        "plugins-unmount",
        "template-export",
        "template-extract",
        "template-feedback",
        "template-import",
        "template-promote",
        "template-reuse",
        "template-review",
        "template-seed-builtins",
        "vendor-adjudicate",
        "vendor-bind",
        "vendor-status",
        "vendor-submit",
    ),
}

# 族内去冗余前缀短别名（如 `bandi fde ac dispatch` -> `ac-dispatch`）
_FAMILY_SHORTHANDS: dict[str, dict[str, str]] = {
    "ac": {
        "ai-review": "ac-ai-review",
        "dispatch": "ac-dispatch",
        "job-cancel": "ac-job-cancel",
        "job-start": "ac-job-start",
        "job-tail": "ac-job-tail",
        "promote": "ac-promote",
        "review": "ac-review",
    },
    "eng": {
        "clauses-save": "clause-registry-save",
        "clauses-show": "clause-registry-show",
    },
    "portal": {
        "packet": "packet-save",
        "brief": "exec-brief",
        "brief-verify": "exec-brief-verify",
    },
    "ops": {
        "backup": "backup-create",
        "patrol": "patrol-run",
    },
    "admin": {
        "operators": "operator-list",
        "agents": "agent-list",
    },
}


def all_mapped_commands() -> set[str]:
    out: set[str] = set()
    for cmds in FAMILY_COMMANDS.values():
        out.update(cmds)
    return out


def format_root_help(prog: str = "bandi fde") -> str:
    lines = [
        f"usage: {prog} [--data-dir DATA_DIR] [--json] <family> <command> [args...]",
        "",
        "班底 FDE 交付主干 CLI（v4.4 收敛为 5 大名词族；全部既有扁平子命令作为隐藏别名继续 100% 兼容）：",
        "",
        "command families:",
    ]
    for fam in FAMILY_ORDER:
        cnt = len(FAMILY_COMMANDS[fam])
        lines.append(f"  {fam:<8} ({cnt:>2} 项) {FAMILY_DESCRIPTIONS[fam]}")
    lines.extend(
        [
            "",
            "options:",
            "  -h, --help            显示本 5 大族概览帮助",
            "  --data-dir DATA_DIR   数据目录（默认 <仓根>/var）",
            "  --json                输出机器可读 JSON",
            "  --list-all-commands   列出全部 5 大族及所有兼容子命令清单",
            "",
            f"查看单族子命令示例：{prog} eng --help | {prog} ops --help",
        ]
    )
    return "\n".join(lines)


def format_family_help(family: str, prog: str = "bandi fde") -> str:
    cmds = FAMILY_COMMANDS[family]
    shorts = _FAMILY_SHORTHANDS.get(family) or {}
    lines = [
        f"usage: {prog} {family} <command> [args...]",
        "",
        f"[{family}] {FAMILY_DESCRIPTIONS[family]}",
        "",
        "commands:",
    ]
    for c in cmds:
        lines.append(f"  {c}")
    if shorts:
        lines.append("")
        lines.append("shorthands:")
        for short, target in sorted(shorts.items()):
            lines.append(f"  {short:<14} -> {target}")
    lines.append("")
    lines.append(f"查看单个子命令详细参数：{prog} {family} <command> --help")
    return "\n".join(lines)


def format_all_commands(prog: str = "bandi fde") -> str:
    lines = [f"{prog} 全部 5 大族与兼容子命令映射清单："]
    for fam in FAMILY_ORDER:
        lines.append(f"\n[{fam}] {FAMILY_DESCRIPTIONS[fam]}")
        for c in FAMILY_COMMANDS[fam]:
            lines.append(f"  - {c}")
    return "\n".join(lines)


def _find_first_positional(argv: Sequence[str]) -> int | None:
    """定位首个非全局开关的位置参数索引（跳过 `--data-dir <val>` / `--data-dir=<val>` / `--json`）。"""
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--":
            return i + 1 if (i + 1) < n else None
        if tok == "--data-dir":
            i += 2
            continue
        if tok.startswith("--data-dir=") or tok == "--json":
            i += 1
            continue
        if tok.startswith("-"):
            return None
        return i
    return None


def _hoist_leading_global_flags(tokens: Sequence[str]) -> tuple[list[str], list[str]]:
    """提取紧跟在家族名后的全局选项（--data-dir / --json），保持 `fde eng --data-dir X --json portfolio` 可用。"""
    hoisted: list[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "--":
            return hoisted, list(tokens[i:])
        if tok == "--data-dir" and (i + 1) < n:
            hoisted.extend([tok, tokens[i + 1]])
            i += 2
            continue
        if tok.startswith("--data-dir=") or tok == "--json":
            hoisted.append(tok)
            i += 1
            continue
        break
    return hoisted, list(tokens[i:])


def resolve_family_argv(argv: Sequence[str], *, prog: str = "bandi fde") -> tuple[list[str] | None, str, int]:
    """解析 5 大族前缀与简洁帮助。

    返回 `(normalized_argv, message, exit_code)`:
    - 若 `normalized_argv` 为 `None`，调用方直接打印 `message`（若非空）并以 `exit_code` 退出；
    - 否则将 `normalized_argv` 交给既有 `scripts/fde.py` 子命令解析器执行。
    """
    tokens = list(argv)
    if not tokens:
        return None, format_root_help(prog), 2

    first_pos = _find_first_positional(tokens)
    root_opts = tokens if first_pos is None else tokens[:first_pos]
    # 仅在根选项区（首位置参数及 `--` 之前）识别 --list-all-commands，绝不劫持子命令参数值
    if "--" in root_opts:
        root_opts = root_opts[: root_opts.index("--")]
    if "--list-all-commands" in root_opts:
        return None, format_all_commands(prog), 0

    if first_pos is None:
        if any(t in ("-h", "--help") for t in root_opts):
            return None, format_root_help(prog), 0
        return tokens, "", 0

    head = tokens[first_pos]
    if head not in FAMILY_COMMANDS:
        # 既有 99 条扁平子命令 100% 透明兼容直通
        return tokens, "", 0

    prefix = list(tokens[:first_pos])
    hoisted, rest = _hoist_leading_global_flags(tokens[first_pos + 1 :])
    prefix.extend(hoisted)
    if not rest or rest[0] in ("-h", "--help"):
        return None, format_family_help(head, prog), 0

    action = rest[0]
    fam_set = set(FAMILY_COMMANDS[head])
    mapped = _FAMILY_SHORTHANDS.get(head, {}).get(action, action)
    if mapped not in fam_set:
        err = (
            f"错误：家族 '{head}' 下不存在子命令 '{action}'。\n"
            f"请运行 `{prog} {head} --help` 查看该族可用命令。"
        )
        return None, err, 2

    return [*prefix, mapped, *rest[1:]], "", 0
