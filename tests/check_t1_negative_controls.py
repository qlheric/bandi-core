#!/usr/bin/env python
"""T1 阴性对照**自检**脚本（判据 §4.2 逐条验证「真能红」）。

**为什么要有这个脚本**：契约校验类改动，**阳性通过证明不了任何事** ——
必须证明「破坏一个必填字段就变红」。本脚本对判据点名的**六条**阴性对照
逐条做「破坏 ⇒ 必须被拒」。

跑法（仓根）::

    .\\.venv\\Scripts\\python.exe tests\\check_t1_negative_controls.py

退出码：0 = 六条全部「能红」；1 = 有哪条拦不住。

**为什么放在 `tests/` 而不是 `scripts/`**：TASK-001 的 `_Boundary:_` 只许动
`v2/**`、`tests/**`、`RESULT-003.md`、`pyproject.toml` —— 放进 `scripts/` 就是越界
（库规 §3.1：边界必须覆盖判据实际需要的一切产物，反之亦然）。

**Windows 注意**：控制台默认 GBK，输出 `⇒` / `——` 会崩 ⇒ 开头强制 UTF-8。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Windows 控制台默认 GBK ⇒ 强制 UTF-8 输出（否则打 `⇒` 就 UnicodeEncodeError）。
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):  # pragma: no cover - 非 Windows 环境
        pass

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from v2.domain.dedup import MAX_HOPS_DEFAULT, DedupRegistry, HopsExceeded, check_hops  # noqa: E402
from v2.domain.event import Event, EventError, parse_event  # noqa: E402
from v2.domain.rules import RulesError, parse_rules  # noqa: E402
from v2.gate.signature import SECRET_ENV_VAR, SignatureFailure, sign, verify  # noqa: E402
from v2.scheduler.queue import Job, Scheduler  # noqa: E402

SECRET = "negative-control-secret"
NOW = 1_762_000_000.0
RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} -- {detail}")


# -- (1) 事件删掉 id => 校验必须拒绝 ----------------------------------------


def check_event_missing_id() -> None:
    payload = {"id": "ev-1", "type": "feedback.new"}
    del payload["id"]
    try:
        parse_event(payload)
    except EventError as exc:
        record("(1) 事件删掉 id => 拒绝", True, f"被拒：{str(exc).splitlines()[0][:70]}")
    else:
        record("(1) 事件删掉 id => 拒绝", False, "**没被拒** -- 校验链坏了")


# -- (2) hops 超 maxHops => 熔断拒绝且原因可读 -------------------------------


def check_hops_exceeded() -> None:
    event = Event(id="ev-2", type="feedback.new", hops=MAX_HOPS_DEFAULT + 1)
    try:
        check_hops(event)
    except HopsExceeded as exc:
        readable = str(MAX_HOPS_DEFAULT) in str(exc) and str(MAX_HOPS_DEFAULT + 1) in str(exc)
        record("(2) hops 超 maxHops => 熔断拒绝且原因可读", readable, f"被拒，原因={exc}")
    else:
        record("(2) hops 超 maxHops => 熔断拒绝且原因可读", False, "**没被拒** -- 熔断没生效")


# -- (3) 同 dedup_key 第二条 => 判重、不产生第二事项 ------------------------


def check_duplicate_dedup() -> None:
    registry = DedupRegistry()
    first = Event(id="ev-3", type="feedback.new", dedup_key="issue-42")
    registry.register(first)
    second = Event(id="ev-4", type="feedback.new", dedup_key="issue-42")
    decision = registry.check(second)
    record(
        "(3) 同 dedup_key 第二条 => 判重",
        decision.duplicate is True,
        f"duplicate={decision.duplicate}，原因={decision.reason}",
    )


# -- (4) 签名三类失败 + 缺密钥 ---------------------------------------------


def check_signature_failures() -> None:
    good = sign("wh-1", 1_762_000_000, '{"a":1}', secret=SECRET)
    prefix, payload = good.split(",", 1)
    flipped = ("B" if payload[0] != "B" else "C") + payload[1:]
    try:
        verify(
            "wh-1",
            1_762_000_000,
            '{"a":1}',
            f"{prefix},{flipped}",
            secret=SECRET,
            now=1_762_000_000,
        )
    except SignatureFailure as exc:
        record("(4a) 签名篡改一个字节 => bad_signature", exc.reason == "bad_signature", f"reason={exc.reason}")
    else:
        record("(4a) 签名篡改一个字节 => bad_signature", False, "**没被拒**")

    try:
        verify(
            "wh-1",
            1_762_000_000,
            '{"a":1}',
            good,
            secret=SECRET,
            now=1_762_000_000 + 301,
        )
    except SignatureFailure as exc:
        record("(4b) 时间戳超 300s => stale_timestamp", exc.reason == "stale_timestamp", f"reason={exc.reason}")
    else:
        record("(4b) 时间戳超 300s => stale_timestamp", False, "**没被拒**")

    os.environ.pop(SECRET_ENV_VAR, None)
    try:
        verify("wh-1", 1_762_000_000, '{"a":1}', good, now=1_762_000_000)
    except SignatureFailure as exc:
        record("(4c) 不设 V2_WEBHOOK_SECRET => missing_secret", exc.reason == "missing_secret", f"reason={exc.reason}")
    else:
        record("(4c) 不设 V2_WEBHOOK_SECRET => missing_secret", False, "**放行了** -- fail closed 失效")


# -- (5) rules.json 的 id 用大写 => 报错且指出位置 --------------------------


def check_rules_uppercase_id() -> None:
    import json

    payload = {
        "timezone": "Asia/Shanghai",
        "sources": {"Feedback": {"name": "用户反馈"}},
        "agents": {"a": {"name": "A", "worker": "w", "use": "codex"}},
        "rules": [],
    }
    try:
        parse_rules(json.dumps(payload, ensure_ascii=False), now=NOW, timezone="Asia/Shanghai")
    except RulesError as exc:
        joined = "\n".join(exc.issues)
        located = "来源的编号" in joined and "Feedback" in joined
        record("(5) rules.json 的 id 用大写 => 报错且指出位置", located, f"issues={exc.issues}")
    else:
        record("(5) rules.json 的 id 用大写 => 报错且指出位置", False, "**没被拒** -- 规则校验没生效")


# -- (6) window 右端过期 => 保持 + 标记需人工（不是杀掉） -------------------


def check_expired_window_kept() -> None:
    scheduler = Scheduler()
    job = Job(
        event=Event(id="ev-5", type="dispatch.request"),
        due="2020-01-01 00:00",
        dispatch_status="pending",
    )
    scheduler.submit(job)
    ready = scheduler.next_ready()
    kept = scheduler.pending_count() == 1
    status_kept = job.dispatch_status == "pending"
    marked = bool(job.needs_human) and "窗口过期" in (job.needs_human or "")
    not_killed = ready is None
    record(
        "(6) window 右端过期 => 保持 + 标记需人工（不是杀掉）",
        kept and status_kept and marked and not_killed,
        f"未给出={not_killed} 仍在队列={kept} 状态未变={status_kept} 标记={marked!r}",
    )


def main() -> int:
    print("=== T1 阴性对照自检（判据 4.2 六条）===")
    check_event_missing_id()
    check_hops_exceeded()
    check_duplicate_dedup()
    check_signature_failures()
    check_rules_uppercase_id()
    check_expired_window_kept()

    failed = [name for name, ok, _ in RESULTS if not ok]
    print()
    print(f"合计 {len(RESULTS)} 条，失败 {len(failed)} 条")
    if failed:
        for name in failed:
            print(f"  FAILED: {name}")
        return 1
    print("OK: 六条阴性对照全部「真能红」")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
