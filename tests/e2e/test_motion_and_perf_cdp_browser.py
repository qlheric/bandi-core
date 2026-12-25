"""Phase 2 双前端统一动效与性能 Node CDP 量化真机 E2E（独立 FDE + Portal 运行时）。

起真实独立 `v2.fde.http_app.make_fde_server`（同时挂载 `/fde/`、`/api/fde/*` 与 `/portal/`、`/api/portal/*`），
用仓内零依赖 Node CDP 脚本 `scripts/motion_perf_cdp_e2e.mjs` 驱动真实无头 Chrome/Edge，定量断言：
1. 双端 CLS 均严格 < 0.02；
2. 双端动画采样期间主线程帧耗时 P95 < 16.6ms；
3. 双端静态停留 5 秒期间：非时钟 React 重渲染 = 0、主画布 DOM 变更 = 0（同时 fde-ui 时钟阳性对照 ≥ 3 次）；
4. 双端 CDP `Emulation.setEmulatedMedia(prefers-reduced-motion: reduce)` 生效（matchMedia=true 且 CSS
   transition-duration 折叠 ≤ 1ms），解除模拟后恢复 > 50ms（阳性对照）；
5. 真实交互验证：`SlideOverSheet` 1:1 指针拖拽关闭、`Ctrl+K` 命令面板 Esc 关闭、共享滑块、Progress GPU scaleX、
   Portal 原生 `<dialog>` 二次确认弹窗打开可见与关闭、零外链请求、零 JS/Console 错误。

安全约定：控制台令牌与门户邀请令牌仅存内存并通过 stdin 传给子进程，绝不入日志/参数/报错。
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import http_app as fde_http  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth as portal_auth  # noqa: E402
from v2.portal import snapshots as portal_snapshots  # noqa: E402

FDE_DIR = REPO_ROOT / "fde-ui"
PORTAL_DIR = REPO_ROOT / "fde-portal"
CDP_SCRIPT = REPO_ROOT / "scripts" / "motion_perf_cdp_e2e.mjs"
ENG_ID = "e-motion-1"


def _find_browser() -> str:
    candidates: list[str | None] = [
        os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("chrome"),
        shutil.which("msedge"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    return ""


def _ensure_dist_built(app_dir: Path) -> None:
    dist_index = app_dir / "dist" / "index.html"
    if not dist_index.is_file():
        pytest.fail(f"{app_dir.name}/dist/index.html 缺失，请先执行构建", pytrace=False)


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "[redacted]")
    return out


def _seed_motion_fixture(data_dir: Path) -> str:
    """种一个带锁定 ARD、两条 AC、客户可见证据、已发布快照与 Approver 邀请的测试项目。"""
    fde_store.save_engagement(
        data_dir,
        fde_models.Engagement(
            tenant_id="default",
            engagement_id=ENG_ID,
            customer="星云数科",
            title="核心交易只读索引治理",
            stage="prove",
            data_level="L3",
        ),
    )
    fde_store.save_ard(
        data_dir,
        fde_models.ARD(
            engagement_id=ENG_ID,
            version=1,
            problem="晚高峰慢查询超标",
            scope="只读索引建议与回放验证",
            non_goals=("不执行 DDL 写入",),
            acceptance=(
                fde_models.AcceptanceCriterion("AC-1", "核心查询 P95 < 120ms", "离线压测报告"),
                fde_models.AcceptanceCriterion("AC-2", "零写入只读审计通过", "权限核验清单"),
            ),
            status="locked",
        ),
    )
    fde_store.save_evidence(
        data_dir,
        fde_models.Evidence(
            evidence_id="ev-motion-1",
            engagement_id=ENG_ID,
            ac_ids=("AC-1",),
            kind="report",
            ref="reports/motion-ac1.md",
            sha256="b" * 64,
            visibility="client",
        ),
    )
    fde_store.save_packet(
        data_dir,
        fde_models.GoLivePacket(
            engagement_id=ENG_ID,
            status="ready",
            evidence_ids=("ev-motion-1",),
        ),
    )
    portal_snapshots.publish_release(data_dir, ENG_ID, published_by="fde@corp.com")
    issued = portal_auth.issue_invite(
        data_dir,
        engagement_id=ENG_ID,
        email="approver@nebula.example",
        name="张总",
        role="client_approver",
        approval_role="business",
        created_by="fde@corp.com",
    )
    return issued.token


@contextlib.contextmanager
def _running_standalone_server(data_dir: Path):
    app = fde_http.FdeApp(
        data_dir=data_dir,
        token_path=data_dir / "console" / "token",
        require_read_auth=True,
    )
    console_token = app.get_token()
    srv = fde_http.make_fde_server(app, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", console_token
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_dual_frontend_motion_and_perf_cdp_gates(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("本机 PATH 未找到 node，跳过真实浏览器 CDP 量化测试")
    chrome = _find_browser()
    if not chrome:
        pytest.skip("本机未找到 Chrome/Edge，跳过真实浏览器 CDP 量化测试")
    assert CDP_SCRIPT.is_file(), f"缺少 CDP 脚本：{CDP_SCRIPT}"

    _ensure_dist_built(FDE_DIR)
    _ensure_dist_built(PORTAL_DIR)

    invite_token = _seed_motion_fixture(tmp_path)
    with _running_standalone_server(tmp_path) as (base_url, console_token):
        payload = json.dumps(
            {
                "base_url": base_url,
                "console_token": console_token,
                "portal_invite_token": invite_token,
                "engagement_id": ENG_ID,
                "idle_ms": 5000,
            }
        )
        env = dict(os.environ)
        env["CHROME_PATH"] = chrome
        proc = subprocess.run(
            [node, str(CDP_SCRIPT)],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=90,
        )
        secrets = [console_token, invite_token]
        if proc.returncode != 0:
            pytest.fail(
                f"CDP 动效量化脚本失败（exit={proc.returncode}）：\n"
                f"stderr={_redact(proc.stderr, secrets)[-1500:]}\n"
                f"stdout={_redact(proc.stdout, secrets)[-1500:]}",
                pytrace=False,
            )

    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, "CDP 脚本无 JSON 输出"
    report = json.loads(lines[-1])
    print("\n[CDP_MOTION_PERF_REPORT]", json.dumps(report, ensure_ascii=False))
    assert report["ok"] is True, (
        f"浏览器错误/外链检出: js={report['js_errors']} "
        f"console={report['console_errors']} ext={report['external_urls']}"
    )

    ui = report["fde_ui"]
    portal = report["fde_portal"]

    # 1. 双端 CLS 严格 < 0.02
    assert ui["cls"] < 0.02, f"fde-ui CLS 超标：{ui['cls']}"
    assert portal["cls"] < 0.02, f"fde-portal CLS 超标：{portal['cls']}"
    assert ui["loading_appearances"] == 0, f"fde-ui 出现整屏 loading 闪白：{ui['loading_appearances']}"

    # 2. 双端动画帧主线程耗时 P95 < 16.6ms（且采到有效帧）
    assert ui["frames"]["samples"] >= 20, ui["frames"]
    assert ui["frames"]["work_p95_ms"] < 16.6, f"fde-ui 动画帧耗时 P95 超标：{ui['frames']}"
    assert portal["frames"]["samples"] >= 15, portal["frames"]
    assert portal["frames"]["work_p95_ms"] < 16.6, f"fde-portal 动画帧耗时 P95 超标：{portal['frames']}"

    # 3. 双端 5 秒静置零重渲染 / 零主画布 DOM 变更（+ fde-ui 时钟阳性对照）
    assert ui["idle"]["appRerenders"] == 0, ui["idle"]
    assert ui["idle"]["nonClockFnRenders"] == 0, ui["idle"]
    assert ui["idle"]["mainDomMutations"] == 0, ui["idle"]
    assert ui["idle"]["clockTextMutations"] >= 3, f"时钟阳性对照失效：{ui['idle']}"

    assert portal["idle"]["appRerenders"] == 0, portal["idle"]
    assert portal["idle"]["nonClockFnRenders"] == 0, portal["idle"]
    assert portal["idle"]["mainDomMutations"] == 0, portal["idle"]

    # 4. 双端 CDP prefers-reduced-motion: reduce 降级生效 + 恢复阳性对照
    for name, block in (("fde-ui", ui["reduced_motion"]), ("fde-portal", portal["reduced_motion"])):
        assert block["emulated_matches"] is True, f"{name} reduced-motion 模拟未生效：{block}"
        assert 0 <= block["emulated_transition_s"] <= 0.001, f"{name} reduced-motion 过渡未折叠：{block}"
        assert block["restored_matches"] is False, f"{name} reduced-motion 未恢复：{block}"
        assert block["restored_transition_s"] >= 0.05, f"{name} 正常态过渡阳性对照失效：{block}"

    # 5. 关键交互与合成层实测
    assert ui["drag_sheet_closed"] is True, "SlideOverSheet 指针拖拽关闭失败"
    assert ui["palette_closed"] is True, "CommandPalette Esc 关闭失败"
    assert ui["has_vertical_slider"] is True, "fde-ui 左侧共享滑块未挂载"
    assert ui["progress_uses_scalex"] is True, "fde-ui Progress 未使用 GPU scaleX"
    assert portal["url_clean_after_redeem"] is True, "Portal 兑换后 URL 仍含 token"
    assert portal["has_portal_slider"] is True, "Portal 左侧共享滑块未挂载"
    assert portal["dialog_open_opacity"] >= 0.95, f"Portal 原生 <dialog> 打开未达不透明：{portal['dialog_open_opacity']}"
