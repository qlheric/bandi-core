"""飞书入站消息持久化 + 崩溃后重放。

目的：网关在收单后、worker 前退出时，任务账已有任务，但不会自动重派。
这里把每条已通过鉴权/去重/产品闸门的消息先落盘（全文），处理完成才标 done；
网关启动时把超过阈值仍未 done 的记录重派一次，避免“消息丢了、账上只有 run”。

设计取舍：
- 只 append，不原地改；`done` 是另一条记录，读时按 event_id 取最新状态。
- 失败/超级长文本也不丢；路径固定 `<data_dir>/feishu-inbox.jsonl`。
- 重放会产生新 event_id（`:replay`），任务账/去重键因此不会把原事件误判重复。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

DEFAULT_MIN_AGE_S = 600.0


@dataclass(frozen=True)
class InboxRecord:
    event_id: str
    message_id: str
    chat_id: str
    open_id: str
    text: str
    is_p2p: bool
    ts: float

    def as_message_kwargs(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "message_id": self.message_id,
            "chat_id": self.chat_id,
            "open_id": self.open_id,
            "text": self.text,
            "is_p2p": self.is_p2p,
        }


class Inbox:
    """append-only JSONL 入站账。"""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _append(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    def record(self, msg: Any, *, ts: float | None = None) -> None:
        """消息通过闸门后立刻落盘；同 event_id 重复记录只保留最新。"""
        self._append(
            {
                "kind": "received",
                "event_id": str(getattr(msg, "event_id", "") or ""),
                "message_id": str(getattr(msg, "message_id", "") or ""),
                "chat_id": str(getattr(msg, "chat_id", "") or ""),
                "open_id": str(getattr(msg, "open_id", "") or ""),
                "text": str(getattr(msg, "text", "") or ""),
                "is_p2p": bool(getattr(msg, "is_p2p", False)),
                "ts": float(ts if ts is not None else time.time()),
            }
        )

    def mark_done(self, event_id: str) -> None:
        self._append({"kind": "done", "event_id": str(event_id), "ts": time.time()})

    def _latest(self) -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return latest
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            event_id = str(item.get("event_id") or "")
            if not event_id:
                continue
            if item.get("kind") == "received":
                latest[event_id] = item
            elif item.get("kind") == "done":
                latest[event_id] = {"kind": "done", "event_id": event_id, "ts": item.get("ts", 0)}
        return latest

    def pending(self, *, min_age_s: float = DEFAULT_MIN_AGE_S, now: float | None = None) -> list[InboxRecord]:
        current = float(now if now is not None else time.time())
        out: list[InboxRecord] = []
        for item in self._latest().values():
            if item.get("kind") != "received":
                continue
            age = current - float(item.get("ts") or 0)
            if age < float(min_age_s):
                continue
            out.append(
                InboxRecord(
                    event_id=str(item.get("event_id") or ""),
                    message_id=str(item.get("message_id") or ""),
                    chat_id=str(item.get("chat_id") or ""),
                    open_id=str(item.get("open_id") or ""),
                    text=str(item.get("text") or ""),
                    is_p2p=bool(item.get("is_p2p")),
                    ts=float(item.get("ts") or 0),
                )
            )
        out.sort(key=lambda record: record.ts)
        return out
