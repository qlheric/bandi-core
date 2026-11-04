#!/usr/bin/env python
"""两级验收脚本（运行层 + 制度层）—— **T10 才实现**（交接件 §五 的可装配包单）。

现在**故意 exit 3**，不是 exit 0：

    假绿比没验更危险 —— 一个什么都不做却 exit 0 的 verify.py，
    会被后来的人当成"验过了"，而这正是本轮最想避免的失败模式。

所以：本文件现在只做两件事 ——
  1. 明确喊出「未实现」；
  2. 把 T10 要验的两层写成机器可读清单，让 T10 有明确的填空位置。

用法（T10 之后）::

    python scripts/verify.py                # 两层都跑
    python scripts/verify.py --level runtime  # 只跑运行层
    python scripts/verify.py --level policy   # 只跑制度层

退出码：0 全绿 / 2 有红 / 3 未实现（当前）
"""

from __future__ import annotations

import argparse
import sys

#: T10 要填的清单。现在只是占位（**没有**对应实现，别当成已实现的功能）。
RUNTIME_CHECKS: tuple[str, ...] = (
    "契约指纹一致（check_contract_drift.py exit 0）",
    "conformance 全绿（pytest tests/conformance）",
    "M1 健康 + 一个 run 能开/能读/能续",
    "一个事件端到端 30 秒内跑完",
)

POLICY_CHECKS: tuple[str, ...] = (
    "R1 无第二个 run 状态机",
    "R2 幂等/预算/审计只在 M1",
    "R6 判成败只看 turn_end.reason.kind（全仓 grep stderr 无判成败逻辑）",
    "凭据扫描零命中（touchstone）",
    "每单 RESULT 在位且判据可复跑",
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="两级验收（T10 实现）")
    parser.add_argument("--level", choices=("runtime", "policy", "all"), default="all")
    parser.parse_args(argv)

    print("verify.py: 未实现（T10 落地，交接件 §五）。", file=sys.stderr)
    print("待填清单：", file=sys.stderr)
    for name in RUNTIME_CHECKS:
        print(f"  [runtime] {name}", file=sys.stderr)
    for name in POLICY_CHECKS:
        print(f"  [policy ] {name}", file=sys.stderr)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
