"""Z.AI GLM API 适配器：不依赖真实 key 的协议测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from v2.console import zai_api  # noqa: E402


class _Resp:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_zai_parses_text(monkeypatch, tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("x" * 64, encoding="utf-8")
    monkeypatch.setattr(zai_api, "ZAI_KEY_FILE", key)
    monkeypatch.setattr(zai_api.urllib.request, "urlopen",
                        lambda req, timeout: _Resp({"content": [{"type": "text", "text": "OK"}]}))
    result = zai_api.run_zai("hello")
    assert result.ok and result.text == "OK"


def test_zai_missing_key_is_not_ok(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(zai_api, "ZAI_KEY_FILE", tmp_path / "missing")
    result = zai_api.run_zai("hello")
    assert result.ok is False and "key" in result.error
