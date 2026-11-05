"""把 `var/feishu-first-sender.json` 里的 open_id 写进 `var/feishu-allow.json`。

**老大确认过 open_id 是自己的之后**跑这个（一次一步，不猜）。

```bash
python scripts/feishu_allow.py --confirm
```

* 不带 `--confirm` ⇒ 只**打印**将要写入的内容（**不写盘**）；
* 带 `--confirm` ⇒ 写入 `var/feishu-allow.json` 的 `owner_open_ids`（**保留**已有的
  `allowed_chat_ids`），并把该会话加进 `allowed_chat_ids`（锁死后不再走引导期）。
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VAR_DIR = REPO_ROOT / "var"
ALLOW_FILE = VAR_DIR / "feishu-allow.json"
FIRST_SENDER_FILE = VAR_DIR / "feishu-first-sender.json"


def _force_utf8_stdout() -> None:
    """stdout 换 UTF-8（Windows 终端默认 GBK ⇒ 汉字会崩）。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        buffer = getattr(stream, "buffer", None) if stream else None
        if buffer is None:
            continue
        try:
            setattr(
                sys,
                name,
                io.TextIOWrapper(buffer, encoding="utf-8", errors="replace", line_buffering=True),
            )
        except (ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdout()
    parser = argparse.ArgumentParser(
        prog="feishu_allow.py",
        description="把首个发送者的 open_id 锁进白名单",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="真写盘（不带它只打印）",
    )
    args = parser.parse_args(argv)

    if not FIRST_SENDER_FILE.exists():
        print(f"还没有首个发送者记录：{FIRST_SENDER_FILE}")
        print("⇒ 先在飞书里给机器人发一句消息，再跑本脚本。")
        return 1

    record = json.loads(FIRST_SENDER_FILE.read_text(encoding="utf-8"))
    open_id = str(record.get("open_id") or "")
    chat_id = str(record.get("chat_id") or "")
    if not open_id:
        print(f"首个发送者记录里没有 open_id：{record!r}")
        return 1

    current = {"owner_open_ids": [], "allowed_chat_ids": []}
    if ALLOW_FILE.exists():
        loaded = json.loads(ALLOW_FILE.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            current = {
                "owner_open_ids": list(loaded.get("owner_open_ids") or []),
                "allowed_chat_ids": list(loaded.get("allowed_chat_ids") or []),
            }

    owners = list(current["owner_open_ids"])
    if open_id not in owners:
        owners.append(open_id)
    chats = list(current["allowed_chat_ids"])
    if chat_id and chat_id not in chats:
        chats.append(chat_id)

    payload = {"owner_open_ids": owners, "allowed_chat_ids": chats}

    print("首个发送者记录：", json.dumps(record, ensure_ascii=False))
    print("将要写入", ALLOW_FILE)
    print(json.dumps(payload, ensure_ascii=False, indent=2))

    if not args.confirm:
        print("\n（**没写盘** —— 确认 open_id 是老大自己的之后，加 --confirm 重跑）")
        return 0

    ALLOW_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("\n已写入", ALLOW_FILE)
    print("⇒ **重启网关**（`python scripts/feishu_gateway.py start`）让它读新白名单。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
