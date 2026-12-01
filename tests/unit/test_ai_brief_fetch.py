"""AIHOT 简报请求头回归：服务端要求 Accept-Encoding，客户端要能解压。"""
from __future__ import annotations

import gzip
import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BRIEF = REPO_ROOT / "var" / "ai-briefs" / "brief.py"


def _load_brief():
    spec = importlib.util.spec_from_file_location("bandi_brief", BRIEF)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _Resp:
    def __init__(self, body: bytes) -> None:
        self._body = body
        self.headers = {"Content-Encoding": "gzip"}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_sends_accept_encoding_and_decompresses(tmp_path, monkeypatch) -> None:
    brief = _load_brief()
    body = gzip.compress("# AIHOT 精选\n\n内容".encode("utf-8"))
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["headers"] = dict(req.header_items())
        return _Resp(body)

    monkeypatch.setattr(brief.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(brief, "RAW_DIR", tmp_path)
    text = brief._fetch("/latest?limit=1", "probe")
    assert text.startswith("# AIHOT")
    assert "Accept-Encoding" in {key.title() for key in seen["headers"]}
