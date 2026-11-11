"""班底 · 开发任务八步门编排器（v0.1，只读）

把「AI 代码八步质量门」（六道确定性门）与三件现成代码审查件串成一条**可执行**的验收入口：

    第 0 步 门自身健康：六门 `--self-test` 必须 exit 2（能红），否则判「门故障 ⇒ 转人工」
    第 1 步 六道确定性门（D，blocking）：
        ① 需求覆盖账        requirement-coverage.mjs <root> --map <requirements.json>
        ② 边界条件          edge-conditions.mjs <root>
        ③ 危险模式          dangerous-patterns.mjs <root>
        ⑥ 假测试断言探针    assertion-probe.mjs <root> [--changed ...] [--baseline ...]
        ⑦ 监控回滚存在性    observability-rollback.mjs <root> [--runbook/--rollback/--alert]
        ⑧ 签字              signoff.mjs <root> [--signoff ...] [--subject ...]
      L2 模型层（advisory，不自称门）：三件现成件由脑调用后附报告（dsh_code_review / 7d skill / michengai 或 command review）

退出码约定（与八步门一致）：0 = 绿；2 = 红（有确定性发现）；3 = 转人工（缺输入/门故障/未评估）；
本编排器自己的失败（找不到插件、python 参数错误）⇒ 3，不许当绿。

用法示例：
    python scripts/dev_gate.py --scope tracked
    python scripts/dev_gate.py --scope tracked --base HEAD~1 --changed-from-diff
    python scripts/dev_gate.py --scope root --only dangerous --json var/gates/demo.json
    python scripts/dev_gate.py --list
"""

from __future__ import annotations

import argparse
import io
import sys as _sys

# Windows 控制台默认 GBK：输出 ⇒/中文/✗ 会 UnicodeEncodeError ⇒ 统一 UTF-8
try:
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
DEFAULT_ESG = Path.home() / ".dsh" / "profiles" / "desktop" / "node_modules" / "@qlheric" / "dsh-eight-step-gate"

#: 六道门：id → (脚本, 是否需要映射表/签字等输入)
GATES: dict[str, dict[str, Any]] = {
    "requirements": {"script": "requirement-coverage.mjs", "step": "①", "needs": "map"},
    "edges": {"script": "edge-conditions.mjs", "step": "②", "needs": None},
    "dangerous": {"script": "dangerous-patterns.mjs", "step": "③", "needs": None},
    "assertions": {"script": "assertion-probe.mjs", "step": "⑥", "needs": None},
    "observability": {"script": "observability-rollback.mjs", "step": "⑦", "needs": None},
    "signoff": {"script": "signoff.mjs", "step": "⑧", "needs": None},
}

EXIT_MEANING = {0: "green", 2: "red", 3: "manual", 4: "gate-broken"}


def find_esg() -> Path:
    env = os.environ.get("ESG_HOME")
    cand = Path(env) if env else DEFAULT_ESG
    if not (cand / "cli").is_dir():
        raise SystemExit(f"找不到八步门插件：{cand}（设 ESG_HOME 或检查 desktop profile 安装）")
    return cand


def run(cmd: list[str], *, timeout: int = 300) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError as exc:
        return 127, f"命令不存在：{exc}"
    except subprocess.TimeoutExpired as exc:
        return 124, f"超时 {timeout}s：{exc}"


def health(esg: Path) -> dict[str, Any]:
    """第 0 步：六门 --self-test 必须 exit 2（能红）。"""
    result: dict[str, Any] = {}
    for gid, meta in GATES.items():
        code, out = run(["node", str(esg / "cli" / meta["script"]), "--self-test"])
        result[gid] = {
            "self_test_exit": code,
            "healthy": code == 2,  # 能红 = 健康；0 反而说明门打不着
            "tail": out.strip().splitlines()[-1] if out.strip() else "",
        }
    return result


def git_files(repo: Path) -> list[str]:
    code, out = run(["git", "-C", str(repo), "ls-files", "-z"])
    if code != 0:
        return []
    return [p for p in out.split("\x00") if p]


def prepare_scope(repo: Path, scope: str, base_ref: str | None = None, max_files: int = 4000, max_bytes: int = 2_000_000) -> tuple[Path, str]:
    """把被审范围铺到一个临时目录（避免工作区里的 var/ 夹具/日志被误审）。"""
    if scope == "root":
        return repo, "root(工作区原样)"
    if scope == "changed":
        ref = base_ref or "HEAD~1"
        code, out = run(["git", "-C", str(repo), "diff", "--name-only", ref])
        if code != 0:
            raise SystemExit(f"--scope changed 需要可用的 --base（{ref}）：{out.strip()[:160]}")
        files = [p.strip() for p in out.splitlines() if p.strip()]
        if not files:
            return repo, f"changed(空：{ref} 无改动)  —— 本门未评估任何文件"
    else:
        files = git_files(repo)
    if not files:
        raise SystemExit("--scope tracked 需要 git 仓库；取不到 tracked 文件")
    tmp = Path(tempfile.mkdtemp(prefix="dev-gate-scope-"))
    copied = skipped = 0
    for rel in files[:max_files]:
        src = repo / rel
        if not src.is_file():
            continue
        try:
            if src.stat().st_size > max_bytes:
                skipped += 1
                continue
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            copied += 1
        except OSError:
            skipped += 1
    return tmp, f"{scope}({copied} 文件，跳过 {skipped})"


def rel_path(value: str | None, root: Path) -> str | None:
    """把路径转成**相对 root 的 POSIX 路径**（八步门 CLI 只认这种口径）。

    绝对路径传进去会被门当成"找不到"（实测 OR-01/OR-02/OR-03/SG-01 全红）；
    相对 POSIX 路径才是正确输入。目标不在 root 内 ⇒ 原样返回（由门报错，不掩盖）。
    """
    if not value:
        return None
    p = Path(value)
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(p)


def gate_cmd(gid: str, esg: Path, root: Path, args: argparse.Namespace, changed: list[str]) -> list[str]:
    base = ["node", str(esg / "cli" / GATES[gid]["script"]), str(root)]
    if gid == "requirements":
        if not args.map:
            return []
        return base + ["--map", str(rel_path(args.map, root))] + (["--json"] if args.json else [])
    if gid == "assertions":
        extra = []
        if changed:
            extra += ["--changed", ",".join(changed)]
        if args.baseline:
            extra += ["--baseline", str(rel_path(args.baseline, root))]
        return base + extra + (["--json"] if args.json else [])
    if gid == "observability":
        extra = []
        for flag, val in (("--runbook", args.runbook), ("--rollback", args.rollback), ("--alert", args.alert)):
            if val:
                extra += [flag, str(rel_path(val, root))]
        return base + extra + (["--json"] if args.json else [])
    if gid == "signoff":
        extra = []
        if args.signoff:
            extra += ["--signoff", str(rel_path(args.signoff, root))]
        if args.subject:
            extra += ["--subject", args.subject]
        if args.max_age_hours:
            extra += ["--max-age-hours", str(args.max_age_hours)]
        return base + extra + (["--json"] if args.json else [])
    return base + (["--json"] if args.json else [])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="班底开发任务八步门编排器（只读）")
    ap.add_argument("--root", default=str(REPO))
    ap.add_argument("--scope", choices=["tracked", "changed", "root"], default="tracked",
                    help="tracked=全部入库文件；changed=改动文件（配合 --base）；root=工作区原样")
    ap.add_argument("--map", help="第①步需求映射表 JSON；不给 ⇒ 该门判转人工")
    ap.add_argument("--base", help="git base（用于 --changed-from-diff）")
    ap.add_argument("--changed", help="逗号分隔的改动文件（给第⑥步）")
    ap.add_argument("--changed-from-diff", action="store_true")
    ap.add_argument("--baseline", help="断言数基线 JSON（第⑥步配套）")
    ap.add_argument("--runbook", help="第⑦步 runbook 路径")
    ap.add_argument("--rollback", help="第⑦步回滚脚本路径")
    ap.add_argument("--alert", help="第⑦步告警规则路径")
    ap.add_argument("--signoff", help="第⑧步签字记录路径")
    ap.add_argument("--subject", help="第⑧步签字对象（默认 HEAD sha）")
    ap.add_argument("--max-age-hours", type=int, help="第⑧步签字有效期")
    ap.add_argument("--only", help="只跑某门（逗号分隔）")
    ap.add_argument("--json", nargs="?", const=str(REPO / "var" / "gates" / "verdict.json"), help="把结果写 JSON")
    ap.add_argument("--list", action="store_true", help="只列门，不跑")
    args = ap.parse_args(argv)

    if args.list:
        for gid, meta in GATES.items():
            print(f"  {meta['step']} {gid:<14} {meta['script']}")
        return 0

    root = Path(args.root).resolve()
    esg = find_esg()
    selected = [g.strip() for g in args.only.split(",")] if args.only else list(GATES)
    for gid in selected:
        if gid not in GATES:
            print(f"未知门：{gid}", file=sys.stderr)
            return 3

    changed: list[str] = []
    if args.changed:
        changed = [p.strip() for p in args.changed.split(",") if p.strip()]
    if args.changed_from_diff:
        base = args.base or "HEAD~1"
        code, out = run(["git", "-C", str(root), "diff", "--name-only", base, "HEAD"])
        if code == 0:
            changed = [p for p in out.splitlines() if p.strip()]

    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    h = health(esg)
    healthy = all(v["healthy"] for v in h.values() if v is not None)

    scope_dir, scope_desc = prepare_scope(root, args.scope, args.base)
    full_dir = scope_dir
    full_desc = scope_desc
    try:
        results: dict[str, Any] = {}
        for gid in selected:
            use_dir, use_desc = scope_dir, scope_desc
            if args.scope == "changed" and gid in ("requirements", "observability", "signoff"):
                # 这些门要读映射表/产物（不在改动集里）⇒ 一律用全量 tracked 范围
                if full_desc.startswith("changed"):
                    full_dir, full_desc = prepare_scope(root, "tracked")
                use_dir, use_desc = full_dir, full_desc
            cmd = gate_cmd(gid, esg, use_dir, args, changed)
            if not cmd:
                results[gid] = {"exit": 3, "meaning": "manual", "reason": "缺输入（例如第①步没给 --map）"}
                continue
            code, out = run(cmd)
            results[gid] = {
                "exit": code,
                "meaning": EXIT_MEANING.get(code, "unknown"),
                "tail": out.strip().splitlines()[-1] if out.strip() else "",
                "cmd": " ".join(cmd),
            }
            print(f"\n── {GATES[gid]['step']} {gid} ⇒ exit {code}（{results[gid]['meaning']}）")
            for line in out.strip().splitlines()[-8:]:
                print("   " + line)
    finally:
        for d in {scope_dir, full_dir}:
            if d != root:
                shutil.rmtree(d, ignore_errors=True)

    any_red = any(r["exit"] == 2 for r in results.values())
    any_broken = (not healthy) or any(r["exit"] not in (0, 2, 3) for r in results.values())
    any_manual = any(r["exit"] == 3 for r in results.values())
    overall = 2 if any_red else (3 if (any_broken or any_manual) else 0)

    verdict = {
        "ts": started,
        "root": str(root),
        "scope": scope_desc,
        "gates": results,
        "health": h,
        "overall": overall,
        "overall_meaning": EXIT_MEANING[overall],
        "l2": [
            "dsh_code_review（原生，跨家族）——必须带 file:line + 需求 id，只作 advisory",
            "7d-code-reviewer skill —— 7 维报告（命名/安全/性能/异常处理…）",
            "michengai dsh-code-review 或 dsh-command-code-review —— 补位专项检查",
            "L3 人工签字：老大（小改可由脑代签并落 signoff 记录）",
        ],
    }
    if args.json:
        out_path = Path(args.json)
        if not out_path.is_absolute():
            out_path = root / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nverdict → {out_path}")

    print("\n══ 结论 ══")
    print(f"  {EXIT_MEANING[overall].upper()}（exit {overall}）  范围={scope_desc}")
    if any_broken:
        print("  门故障 ⇒ 按规范转人工，**不许当通过**")
    for gid, r in results.items():
        print(f"  {GATES[gid]['step']} {gid}: exit {r['exit']}（{r['meaning']}）")
    print("  L2（advisory，脑跑三件现成件后附 file:line；不进合并门）")
    return overall


if __name__ == "__main__":
    raise SystemExit(main())
