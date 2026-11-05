"""把 `var/feishu-first-sender.json` 里的 open_id 写进 `var/feishu-allow.json`。

**老大确认过 open_id 是自己的之后**跑这个（一次一步，不猜）。

```bash
python scripts/feishu_allow.py --show     # 只读：打印当前配置（不含 secret）
python scripts/feishu_allow.py            # 只打印将要写入的内容（不写盘）
python scripts/feishu_allow.py --confirm  # 真写盘
```

* `--show` —— **只读**打印 allow 文件当前内容 + 首个发送者记录
  （**不含 secret**，open_id 只显示**前 8 位**）；
* 不带 `--confirm` ⇒ 只**打印**将要写入的内容（**不写盘**）；
* 带 `--confirm` ⇒ 写入 `var/feishu-allow.json` 的 `owner_open_ids`（**保留**已有的
  `allowed_chat_ids`），并把该会话加进 `allowed_chat_ids`（锁死后不再走引导期），
  然后**提示需要重启网关**。

**锁死之后引导通道自动关闭** —— owner 名单非空 ⇒ `is_bootstrap` 一律 `False`
（见 `v2/touch/config.py`）⇒ 陌生人在引导会话里发消息也会被「无权限」挡住。

**红线**：**不打印 secret**；open_id **只回显前 8 位**（完整值在文件里，不进日志）。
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

#: open_id 在**输出**里只显示这么多位（红线：完整值不进日志）。
OPEN_ID_PREFIX_LEN = 8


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


def _mask_open_id(open_id: str) -> str:
    """open_id 脱敏（**只显示前 8 位**）—— 完整值在文件里，不进输出。"""
    text = str(open_id or "")
    if len(text) <= OPEN_ID_PREFIX_LEN:
        return text
    return f"{text[:OPEN_ID_PREFIX_LEN]}…"


def _load_json(path: Path) -> dict:
    """读一个 JSON 对象文件（不存在 / 坏 JSON ⇒ 空 dict）。"""
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _cmd_show() -> int:
    """`--show` —— **只读**打印当前配置（**不含 secret**）。"""
    print("── 白名单文件（不含 secret）──")
    print(f"  文件：{ALLOW_FILE}")
    if ALLOW_FILE.exists():
        current = _load_json(ALLOW_FILE)
        owners = current.get("owner_open_ids") or []
        chats = current.get("allowed_chat_ids") or []
        print(f"  owner_open_ids：{[ _mask_open_id(x) for x in owners ] or '（空 ⇒ 引导期）'}")
        print(f"  allowed_chat_ids：{chats or '（空 ⇒ 引导期）'}")
    else:
        print("  （文件不存在 ⇒ 两个名单都空 ⇒ 引导期）")

    print("── 首个发送者记录 ──")
    print(f"  文件：{FIRST_SENDER_FILE}")
    if FIRST_SENDER_FILE.exists():
        record = _load_json(FIRST_SENDER_FILE)
        print(f"  open_id：{_mask_open_id(record.get('open_id') or '')}")
        print(f"  chat_id：{record.get('chat_id') or ''}")
        others = record.get("others") or []
        if others:
            print(f"  others（别人也发过消息）：{[ _mask_open_id(x) for x in others ]}")
        print("  ⇒ 确认这个 open_id 是老大自己的之后，跑 --confirm 锁死。")
    else:
        print("  （还没有记录 ⇒ 引导期第一条消息到达后自动写入）")

    print("── 引导会话 ──")
    bootstrap_file = VAR_DIR / "feishu-bootstrap-chat.txt"
    if bootstrap_file.exists():
        print(f"  chat_id：{bootstrap_file.read_text(encoding='utf-8').strip()}")
    else:
        print("  （未设）")
    return 0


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
    parser.add_argument(
        "--show",
        action="store_true",
        help="只读打印当前配置（不含 secret；open_id 只显示前 8 位）",
    )
    args = parser.parse_args(argv)

    if args.show:
        return _cmd_show()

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

    # **不回显 open_id 全值** —— 只显示前 8 位（红线）。
    print("首个发送者记录：")
    print(f"  open_id：{_mask_open_id(open_id)}")
    print(f"  chat_id：{chat_id}")
    others = record.get("others") or []
    if others:
        print(f"  others（别人也发过消息）：{[ _mask_open_id(x) for x in others ]}")
    print(f"将要写入 {ALLOW_FILE}")
    print(
        json.dumps(
            {
                "owner_open_ids": [_mask_open_id(x) for x in owners],
                "allowed_chat_ids": chats,
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    if not args.confirm:
        print("\n（**没写盘** —— 确认 open_id 是老大自己的之后，加 --confirm 重跑）")
        return 0

    ALLOW_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("\n已写入", ALLOW_FILE)
    print(
        "⇒ **需要重启网关**"
        "（`python scripts/feishu_gateway.py start`）让它读新白名单；"
        "重启后引导通道关闭（owner 名单非空 ⇒ 陌生人一律「无权限」）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
