"""Z.AI (GLM) Anthropic-compatible API 适配器（只读文本）。

Key 只从用户目录/环境读取，不打印、不提交。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from v2.console.executors_adapters import AdapterResult

ZAI_ENDPOINT = "https://api.z.ai/api/anthropic/v1/messages"
ZAI_KEY_FILE = Path(os.environ.get("BANDI_ZAI_KEY_FILE") or
                    (Path.home() / ".zcode" / "zai-api-key"))
ZAI_MODEL = "GLM-5.3"


def run_zai(prompt: str, *, model: str = ZAI_MODEL,
            timeout_s: float = 120.0, cwd: Path | str | None = None) -> AdapterResult:
    try:
        key = ZAI_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError as exc:
        return AdapterResult(ok=False, exit=None, text="", duration_ms=0,
                             error=f"读不到 Z.AI key：{exc}", model=model,
                             executor="zai")
    body = json.dumps({
        "model": model or ZAI_MODEL,
        "max_tokens": 4096,
        "messages": [{"role": "user", "content": str(prompt)}],
    }).encode("utf-8")
    req = urllib.request.Request(
        ZAI_ENDPOINT, data=body, method="POST",
        headers={"Content-Type": "application/json", "x-api-key": key,
                 "anthropic-version": "2023-06-01"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = (exc.read() or b"").decode("utf-8", "replace")[:500]
        return AdapterResult(ok=False, exit=exc.code, text="", duration_ms=0,
                             error=f"Z.AI HTTP {exc.code}: {detail}", model=model,
                             executor="zai")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return AdapterResult(ok=False, exit=None, text="", duration_ms=0,
                             error=f"Z.AI 请求失败：{exc}", model=model,
                             executor="zai")
    parts = payload.get("content") if isinstance(payload, dict) else None
    text = "".join(
        str(item.get("text") or "") for item in (parts or [])
        if isinstance(item, dict) and item.get("type") == "text"
    ).strip()
    if not text:
        return AdapterResult(ok=False, exit=0, text="", duration_ms=0,
                             error="Z.AI 没有返回正文", model=model, executor="zai")
    return AdapterResult(ok=True, exit=0, text=text, duration_ms=0,
                         error="", model=model, executor="zai")


__all__ = ["run_zai", "ZAI_KEY_FILE", "ZAI_MODEL"]
