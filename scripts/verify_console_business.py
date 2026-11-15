"""前端业务口径断言：状态、流转、任务口径，不是只看截图。"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:18086/"


def _get(path: str) -> dict:
    with urllib.request.urlopen(BASE.rstrip("/") + path, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    board = _get("/api/board")
    metrics = _get("/api/metrics")
    task_total = int(board.get("task_total") or 0)
    metric_total = int(metrics.get("total") or 0)
    assert task_total == metric_total, (task_total, metric_total)

    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            args=["--disable-gpu"],
        )
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        page.on("pageerror", lambda exc: errors.append(str(exc)[:300]))
        page.goto(BASE, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(3500)

        assert not errors, errors
        stages = page.locator("#flow-rail .flow-stage")
        assert stages.count() == 5, stages.count()
        text = page.locator("#flow-rail").inner_text()
        for label in ("接单", "推进", "待验收", "完成", "卡住"):
            assert label in text, label
        assert page.locator("#btn-flow-new").count() == 1
        overflow = page.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
        assert not overflow
        page.screenshot(path=str(Path("var/console-business-check.png")))
        browser.close()

    print(f"OK task_total={task_total} flow=5 overflow=no")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
