"""自动重试观测账：每次受控重试记一行，metrics 可读。"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

FILENAME = "retry-events.jsonl"


def append_retry(
    data_dir: Path,
    *,
    run_id: str,
    reason: str,
    success: bool,
    retry_run_id: str = "",
) -> None:
    path = Path(data_dir) / FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "run_id": str(run_id or ""),
        "reason": str(reason or ""),
        "success": bool(success),
        "retry_run_id": str(retry_run_id or ""),
    }
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def summarize(data_dir: Path) -> dict[str, Any]:
    path = Path(data_dir) / FILENAME
    if not path.exists():
        return {"retry_attempts": 0, "retry_succeeded": 0, "retry_rate": 0.0}
    attempts = 0
    succeeded = 0
    errors: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            errors.append(f"retry-events 第 {number} 行不是 JSON")
            continue
        if not isinstance(item, dict):
            errors.append(f"retry-events 第 {number} 行不是对象")
            continue
        attempts += 1
        if item.get("success") is True:
            succeeded += 1
    return {
        "retry_attempts": attempts,
        "retry_succeeded": succeeded,
        "retry_rate": round(succeeded / attempts, 4) if attempts else 0.0,
        "errors": errors,
    }
