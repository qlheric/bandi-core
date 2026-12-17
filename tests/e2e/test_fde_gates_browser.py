"""TASK-104：真实 Chrome 验收 FDE 工作台门禁展示（ready / blocked / corrupt / 未开始）。

真起 ConsoleApp HTTP 服务器（require_read_auth=True + 临时 token 文件）提供 `/fde/` 静态
（仓库 `fde-ui/dist`）与 `/api/fde/*`；用 Node 零依赖 CDP 脚本 `scripts/fde_gates_e2e.mjs`
驱动本机 headless Chrome/Edge，逐态断言：
1. 列表页：四类 engagement 都在；blocked / corrupt 行有「门禁未过：…」，ready / none 行没有；
2. ready：GATE / SHADOW 三行均 READY（gate-item--ready + v1），HANDOVER「交接恢复演练（READY）」is-ok；
3. blocked：三行均 BLOCKED + 阻塞原因/缺失动作，HANDOVER 非 is-ok，其它概述面板正常；
4. corrupt：三行均 CORRUPT + 「门禁文件损坏 / gate_file_corrupt」，非 is-ok，不白屏/无 JS 异常；
5. none：三行均 未开始（未生成），绝不 READY，HANDOVER 非 is-ok；
6. 无 JS exception / unhandled rejection / console error；非预期 network 日志为 0
   （/favicon.ico 404 是浏览器默认请求，按「预期 network 日志」单列）。

安全约定：内部只读 token 只存在于内存 → Node 子进程 stdin（由脚本经 CDP 写入浏览器
localStorage）；**不进命令行参数、不落盘、不打印、不进断言消息**；失败输出里的子进程
stdout/stderr 先做 token 脱敏再截断，绝不回显 stdin。

运行（仓根）：
    .venv/Scripts/python.exe -m pytest tests/e2e/test_fde_gates_browser.py -q -p no:cacheprovider -s
环境变量：CHROME_PATH 可覆盖浏览器路径；node / npm 从 PATH 查找。
缺 node / 浏览器 / 构建工具时 skip（写明原因）；脚本缺失或构建失败则 fail，绝不假绿。
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import capability_matrix as cm  # noqa: E402
from v2.fde import discovery as dis  # noqa: E402
from v2.fde import handover_drill as hd  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402

FDE_DIR = REPO_ROOT / "fde-ui"
FDE_DIST = FDE_DIR / "dist"
E2E_SCRIPT = REPO_ROOT / "scripts" / "fde_gates_e2e.mjs"

READY_ID = "e-ready"
BLOCKED_ID = "e-blocked"
CORRUPT_ID = "e-corrupt"
NONE_ID = "e-none"
READY_TITLE = "E2E门禁试点-ready"
BLOCKED_TITLE = "E2E门禁试点-blocked"
CORRUPT_TITLE = "E2E门禁试点-corrupt"
NONE_TITLE = "E2E门禁试点-none"
TITLES = {
    READY_ID: READY_TITLE,
    BLOCKED_ID: BLOCKED_TITLE,
    CORRUPT_ID: CORRUPT_TITLE,
    NONE_ID: NONE_TITLE,
}

GATE_KEYS = ("discovery", "capability", "handover")
SUBPROCESS_TIMEOUT_S = 75

#: blocked 夹具必须透传到 UI 门禁区的代表性阻塞原因（brief / matrix / drill 各取代表项）
BLOCKED_MARKERS = [
    "stakeholder_missing:real_user",
    "outcome_metrics_missing",
    "psf_feasibility_false:time",
    "capability_failed:builder:index_review:cap-1",
    "role_without_passing:builder",
    "missing_action:restore",
    "missing_action:train",
    "evidence_refs_missing",
    "restore_not_verified",
]
HANDOVER_MISSING_ACTIONS = ["troubleshoot", "restore", "train"]

EXPECTED_CHECKS = [
    "list_four_engagements",
    "list_blocked_corrupt_show_gate_hint",
    "list_ready_none_no_gate_hint",
    "ready_all_gates_ready",
    "ready_handover_is_ok",
    "blocked_all_blocked_with_reasons",
    "blocked_handover_not_ok",
    "blocked_overview_intact",
    "corrupt_all_corrupt_no_ready",
    "corrupt_handover_not_ok",
    "corrupt_not_blank",
    "none_not_started_no_ready",
    "none_handover_not_ok",
    "token_absent_from_url",
    "no_js_or_console_errors",
]


# ---------------------------------------------------------------- 环境探测 / 构建

def _find_browser() -> str:
    """CHROME_PATH 优先；否则常见 Windows 路径 + PATH 里的 chrome/chromium。找不到返回 ""。"""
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


def _run_npm_build() -> None:
    """在 fde-ui 下执行 npm run build（不联网）。缺 npm → skip；源码缺失/构建失败 → fail。"""
    if not (FDE_DIR / "src").is_dir() or not (FDE_DIR / "package.json").is_file():
        pytest.fail("fde-ui 前端源码或 package.json 缺失，无法构建 FDE 工作台前端", pytrace=False)
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm:
        pytest.skip("需要 npm 构建 fde-ui/dist，但本机 PATH 找不到 npm")
    cmd = [npm, "run", "build"]
    if os.name == "nt":
        # Windows 上 npm 是 .cmd 批处理，经 cmd.exe /c 调用最稳
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", npm, "run", "build"]
    proc = subprocess.run(cmd, cwd=str(FDE_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)
    if proc.returncode != 0 or not (FDE_DIST / "index.html").is_file():
        tail = (proc.stdout or "")[-800:] + (proc.stderr or "")[-800:]
        pytest.fail(f"fde-ui npm run build 失败（exit={proc.returncode}）：{tail}", pytrace=False)


def _ensure_dist_fresh() -> None:
    """确保 fde-ui/dist 存在且不比前端源码旧；需要时 npm run build。"""
    index = FDE_DIST / "index.html"
    sources = [FDE_DIR / "index.html", FDE_DIR / "package.json", FDE_DIR / "vite.config.ts",
               FDE_DIR / "tsconfig.json"]
    src_dir = FDE_DIR / "src"
    if src_dir.is_dir():
        sources += [p for p in src_dir.rglob("*") if p.is_file()]
    if not index.is_file():
        _run_npm_build()
        return
    dist_mtime = index.stat().st_mtime
    newest_source = max((p.stat().st_mtime for p in sources if p.is_file()), default=0.0)
    if newest_source > dist_mtime:
        _run_npm_build()


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "[redacted]")
    return out


def _tail(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else "…(截断)…" + text[-limit:]


# ---------------------------------------------------------------- 门禁夹具构造（合成数据）

def _brief(version: int, engagement_id: str) -> dict[str, Any]:
    """合法且门禁全过的 Discovery Brief（L3）。"""
    return {
        "format_version": 1,
        "engagement_id": engagement_id,
        "version": version,
        "problem": {
            "statement": "索引诊断耗时过长",
            "target_user": "DBA",
            "task": "慢查询归因",
            "frequency": "每周",
            "consequence": "上线延迟",
        },
        "maps": {
            "stakeholders": [
                {"role": "business_owner", "name": "业务甲", "responsibility": "结果负责"},
                {"role": "real_user", "name": "使用乙", "responsibility": "实际使用"},
                {"role": "data_owner", "name": "数据丙", "responsibility": "数据解释"},
                {"role": "decision_maker", "name": "裁决丁", "responsibility": "最终裁决"},
            ],
            "process": {
                "steps": ["采集慢查询", "人工归因"],
                "exceptions": ["缺执行计划"],
                "pain_points": ["耗时"],
            },
            "systems_data": {
                "systems": [{"name": "订单库", "interface": "只读账号", "owner": "平台组"}],
                "data_sources": [
                    {
                        "name": "慢查询日志",
                        "authoritative": True,
                        "fields": ["sql", "duration"],
                        "quality": "较完整",
                        "access_owner": "平台组",
                        "update_mode": "每日同步",
                    },
                ],
            },
            "risk_permissions": {
                "data_level": "L3",
                "allowed_scope": "只读脱敏样本",
                "prohibited": ["写生产库"],
                "human_review": "DBA 复核",
                "rollback": "关闭只读账号",
            },
            "value_decision": {
                "metrics": [
                    {
                        "name": "归因耗时",
                        "baseline": "120min",
                        "target": "20min",
                        "source": "工单系统",
                        "window": "每周",
                        "decision_owner": "裁决丁",
                    },
                ],
                "decision_owner": "裁决丁",
                "continue_criteria": ["达到目标"],
                "stop_conditions": ["DBA 判定不可行"],
                "pause_conditions": [],
            },
        },
        "psf": {
            "specific": {
                "who": "DBA", "task": "慢查询归因", "frequency": "每周", "consequence": "上线延迟",
            },
            "valuable": {
                "time": "节省 100min/周", "quality": "", "revenue": "", "risk": "", "adoption": "",
            },
            "feasible": {
                "data": True, "technology": True, "system": True,
                "security": True, "people": True, "time": True,
            },
            "ai_fit": "suitable",
            "ai_fit_reason": "历史样本充足",
        },
    }


def _blocked_brief(version: int, engagement_id: str) -> dict[str, Any]:
    """阻塞 Brief：缺 real_user/data_owner/decision_maker + 无结果指标/停止条件 + psf.time=False。"""
    data = _brief(version, engagement_id)
    data["maps"]["stakeholders"] = [
        {"role": "business_owner", "name": "业务甲", "responsibility": "结果负责"},
    ]
    data["maps"]["value_decision"]["metrics"] = []
    data["maps"]["value_decision"]["stop_conditions"] = []
    data["psf"]["feasible"]["time"] = False
    return data


def _capability(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "capability": "index_review",
        "test_id": "cap-1",
        "checks": ["single_task", "negative_control", "artifact_trace"],
        "input_ref": "fixture:in",
        "expected_ref": "exp:1",
        "observed_ref": "obs:1",
        "negative_control_ref": "neg:1",
        "reviewer": "reviewer@local",
        "passed": True,
    }
    base.update(overrides)
    return base


def _matrix(version: int, engagement_id: str) -> dict[str, Any]:
    """合法且门禁全过的岗位能力矩阵：两角色各有一条通过能力。"""
    return {
        "format_version": 1,
        "engagement_id": engagement_id,
        "version": version,
        "roles": [
            {
                "role": "builder",
                "capabilities": [
                    _capability(test_id="cap-1"),
                    _capability(
                        test_id="cap-2", capability="artifact_publish",
                        checks=["single_task", "artifact_trace"],
                    ),
                ],
            },
            {
                "role": "reviewer",
                "capabilities": [
                    _capability(
                        test_id="cap-3", capability="index_approval",
                        checks=["single_task", "human_review", "negative_control"],
                        reviewer="reviewer2@local",
                    )
                ],
            },
        ],
    }


def _blocked_matrix(version: int, engagement_id: str) -> dict[str, Any]:
    """阻塞矩阵：builder 全失败（无通过）→ role_without_passing；reviewer 一败一过。"""
    data = _matrix(version, engagement_id)
    data["roles"][0]["capabilities"][0]["passed"] = False
    data["roles"][0]["capabilities"][1]["passed"] = False
    data["roles"][1]["capabilities"][0]["passed"] = False
    data["roles"][1]["capabilities"].append(
        _capability(
            test_id="cap-4", capability="artifact_publish",
            checks=["single_task", "artifact_trace"], reviewer="reviewer2@local",
        )
    )
    return data


def _drill(version: int, engagement_id: str) -> dict[str, Any]:
    """合法且门禁全过的交接恢复演练记录（四动作 + 引用齐全 + 已验证/已轮换）。"""
    return {
        "format_version": 1,
        "engagement_id": engagement_id,
        "version": version,
        "operator": "客户运维-张三",
        "performed": ["use", "troubleshoot", "restore", "train"],
        "backup_ref": "backup:2026-12-17",
        "restore_ref": "restore:2026-12-17",
        "solution_manifest_ref": "manifest:v1",
        "evidence_refs": ["ev:1", "ev:2"],
        "restore_verified": True,
        "secrets_rotated": True,
        "verified_by": "fde@local",
        "verified_at": "2026-12-17T10:00:00Z",
    }


def _blocked_drill(version: int, engagement_id: str) -> dict[str, Any]:
    """阻塞演练草稿：只做 use、引用与证据缺失、恢复未验证、凭据未轮换。"""
    data = _drill(version, engagement_id)
    data["performed"] = ["use"]
    data["backup_ref"] = ""
    data["restore_ref"] = ""
    data["solution_manifest_ref"] = ""
    data["evidence_refs"] = []
    data["restore_verified"] = False
    data["secrets_rotated"] = False
    return data


def _write_raw(path: Path, content: str) -> Path:
    """写原始文本（用于构造损坏门禁文件）；必要时建父目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _seed_engagement(data_dir: Path, eid: str, *, customer_suffix: str) -> None:
    """四个 Engagement 共用的基线：Engagement（L3）+ locked ARD（2 条 AC）+ 1 条证据（覆盖 AC-1）。"""
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t-e2e", engagement_id=eid, customer=f"E2E合成客户-{customer_suffix}",
        title=TITLES[eid], stage="discovery", data_level="L3",
    ))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="合成问题", scope="合成范围", non_goals=("非目标",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "导出可用", "手工"),
        ),
        status="locked",
    ))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id=f"ev-{eid}-1", engagement_id=eid, ac_ids=("AC-1",), kind="report",
        ref=f"reports/{eid}.md", sha256="a" * 64,
    ))


@pytest.fixture()
def seeded(tmp_path: Path) -> Path:
    """tmp data_dir + 四个 Engagement 的门禁四态（ready / blocked / corrupt / none）。"""
    data_dir = tmp_path / "var"
    data_dir.mkdir()
    for eid, suffix in ((READY_ID, "ready"), (BLOCKED_ID, "blocked"),
                        (CORRUPT_ID, "corrupt"), (NONE_ID, "none")):
        _seed_engagement(data_dir, eid, customer_suffix=suffix)

    # ready：三份合法门禁文件经 save_*（TASK-098/101）写入
    dis.save_brief(data_dir, _brief(1, READY_ID))
    cm.save_capability_matrix(data_dir, _matrix(1, READY_ID))
    hd.save_handover_drill(data_dir, _drill(1, READY_ID))

    # blocked：合法形状但门禁不通过的文件经 save_* 写入
    dis.save_brief(data_dir, _blocked_brief(1, BLOCKED_ID))
    cm.save_capability_matrix(data_dir, _blocked_matrix(1, BLOCKED_ID))
    hd.save_handover_drill(data_dir, _blocked_drill(1, BLOCKED_ID))

    # corrupt：不走 save_*，直接写坏 JSON / 坏形状（三种各不相同）
    root = fde_store.engagement_dir(data_dir, CORRUPT_ID)
    _write_raw(root / "discovery" / "brief-1.json", "{ 这不是合法 JSON")
    _write_raw(root / "capability" / "matrix-1.json", "[]")
    _write_raw(
        root / "handover" / "drill-1.json",
        json.dumps({"format_version": 1, "engagement_id": CORRUPT_ID, "version": 1}),
    )

    # none：不写任何门禁文件
    return data_dir


# ---------------------------------------------------------------- 服务器夹具

@contextlib.contextmanager
def _running_fde(tmp_path: Path, data_dir: Path):
    """真起 ConsoleApp + 内部服务器（回环随机端口，require_read_auth=True，临时 token 文件）。

    yield (base_url, token)；token 只供调用方放进 Node stdin，绝不打印/落盘。
    """
    app = console.ConsoleApp(
        client=object(),
        chain_log=tmp_path / "no-chain.jsonl",
        repo_root=tmp_path,
        data_dir=data_dir,
        token_path=tmp_path / "console" / "token",
        job_runner=object(),
        require_read_auth=True,
    )
    token = app.get_token()
    httpd = console.make_server(app, host="127.0.0.1", port=0, portal_only=False)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", token
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _http_get(url: str, token: str | None = None) -> tuple[int, bytes]:
    """本地回环 GET；不打印 token。返回 (状态码, body)。"""
    headers = {"X-Console-Token": token} if token else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


# ---------------------------------------------------------------- Python 侧数据层断言

def _assert_fixture_states(data_dir: Path) -> dict[str, str]:
    """直接读 API gates 确认夹具确实产生四态；返回各 id 的 next_action（给 Node 断言对照）。"""
    ready = fde_api.engagement_detail(data_dir, READY_ID)["gates"]
    for key in GATE_KEYS:
        gate = ready[key]
        assert gate and gate["status"] == "ready" and gate["ready"] is True, f"ready 夹具 {key} 应为 ready"
        assert gate["latest_version"] == 1, f"ready 夹具 {key} 版本应为 1"
        assert gate["blocked_reasons"] == [], f"ready 夹具 {key} 不应有阻塞原因"

    blocked = fde_api.engagement_detail(data_dir, BLOCKED_ID)["gates"]
    for key in GATE_KEYS:
        gate = blocked[key]
        assert gate and gate["status"] == "blocked" and gate["ready"] is False, f"blocked 夹具 {key} 应为 blocked"
        assert gate["latest_version"] == 1, f"blocked 夹具 {key} 版本应为 1"
    assert blocked["discovery"]["missing_required_roles"] == ["real_user", "data_owner", "decision_maker"]
    assert blocked["discovery"]["outcome_metrics_count"] == 0
    assert blocked["capability"]["passed_count"] == 1
    assert blocked["capability"]["capability_count"] == 4
    assert blocked["capability"]["roles_without_passing"] == ["builder"]
    assert blocked["handover"]["missing_actions"] == HANDOVER_MISSING_ACTIONS
    assert blocked["handover"]["evidence_count"] == 0
    all_blocked_reasons = [r for key in GATE_KEYS for r in blocked[key]["blocked_reasons"]]
    for marker in BLOCKED_MARKERS:
        assert marker in all_blocked_reasons, f"blocked 夹具缺少代表性阻塞原因：{marker}"

    corrupt = fde_api.engagement_detail(data_dir, CORRUPT_ID)["gates"]
    for key in GATE_KEYS:
        gate = corrupt[key]
        assert gate and gate["status"] == "corrupt" and gate["ready"] is False, f"corrupt 夹具 {key} 应为 corrupt"
        assert gate["latest_version"] is None, f"corrupt 夹具 {key} latest_version 应为 None"
        assert gate["blocked_reasons"] == ["gate_file_corrupt"], f"corrupt 夹具 {key} 原因应为 gate_file_corrupt"

    none = fde_api.engagement_detail(data_dir, NONE_ID)["gates"]
    for key in GATE_KEYS:
        assert none[key] is None, f"none 夹具 {key} 应为 None"

    items = {item["engagement_id"]: item for item in fde_api.list_engagements(data_dir)}
    assert set(items) == {READY_ID, BLOCKED_ID, CORRUPT_ID, NONE_ID}, "列表应为四类 engagement"
    # 列表派生 next_action 与详情一致（Node 端也会对照 UI 的 NEXT HUMAN DECISION 文案）
    return {key: str(items[eid]["next_action"]) for key, eid in (
        ("ready", READY_ID), ("blocked", BLOCKED_ID), ("corrupt", CORRUPT_ID), ("none", NONE_ID),
    )}


# ---------------------------------------------------------------- 测试主体

def test_fde_gates_browser_e2e(tmp_path: Path, seeded: Path) -> None:
    # 环境检查：缺 node / 浏览器 → 明确 skip；缺 dist → 构建（缺构建工具 skip / 失败 fail）
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node 运行 scripts/fde_gates_e2e.mjs（本机 PATH 找不到 node）")
    browser = _find_browser()
    if not browser:
        pytest.skip("需要 Chrome/Edge 运行真实浏览器门禁 E2E（未找到浏览器，可设 CHROME_PATH）")
    if not E2E_SCRIPT.is_file():
        pytest.fail(f"缺少门禁 E2E 脚本：{E2E_SCRIPT}", pytrace=False)
    _ensure_dist_fresh()

    data_dir = seeded
    expected_next_action = _assert_fixture_states(data_dir)

    started = time.monotonic()
    with _running_fde(tmp_path, data_dir) as (base_url, token):
        secrets = [token]

        # 前置：确认真实开启了 read auth（无 token 401；带 token 200；/fde/ 静态 200）
        status_no_token, _ = _http_get(f"{base_url}/api/fde/engagements")
        assert status_no_token == 401, f"require_read_auth=True 时无 token 应 401，实际 {status_no_token}"
        status_api, api_body = _http_get(f"{base_url}/api/fde/engagements", token)
        assert status_api == 200, f"带测试 token 访问 /api/fde/engagements 应 200，实际 {status_api}"
        api_payload = json.loads(api_body.decode("utf-8"))
        assert api_payload.get("count") == 4, "API 列表应返回 4 个项目"
        status_ui, ui_body = _http_get(f"{base_url}/fde/")
        assert status_ui == 200 and b"/fde/assets/" in ui_body, "/fde/ 应返回 fde-ui dist 的 index.html"

        payload = {
            "token": token,
            "ready_id": READY_ID,
            "blocked_id": BLOCKED_ID,
            "corrupt_id": CORRUPT_ID,
            "none_id": NONE_ID,
            "ready_title": READY_TITLE,
            "blocked_title": BLOCKED_TITLE,
            "corrupt_title": CORRUPT_TITLE,
            "none_title": NONE_TITLE,
            "blocked_markers": BLOCKED_MARKERS,
            "handover_missing_actions": HANDOVER_MISSING_ACTIONS,
            "next_action": expected_next_action,
        }
        env = dict(os.environ)
        env["CHROME_PATH"] = browser
        try:
            proc = subprocess.run(
                [node, str(E2E_SCRIPT), "--base-url", base_url],
                cwd=str(REPO_ROOT),
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT_S,
                env=env,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(f"fde_gates_e2e.mjs 超时（>{SUBPROCESS_TIMEOUT_S}s）", pytrace=False)
    elapsed = time.monotonic() - started

    # 子进程输出：只保留脱敏后的摘要/stderr 尾部；**绝不回显 stdin/token**
    raw_stdout = proc.stdout.decode("utf-8", errors="replace")
    raw_stderr = proc.stderr.decode("utf-8", errors="replace")
    for secret in secrets:  # 防御：脚本违约把 token 写进输出 → 判失败但不回显 token
        if secret and secret in raw_stdout + raw_stderr:
            pytest.fail("fde_gates_e2e.mjs 输出中出现 raw token（契约违约，内容已隐藏）", pytrace=False)
    safe_stdout = _redact(raw_stdout, secrets)
    safe_stderr = _redact(raw_stderr, secrets)

    lines = [ln for ln in safe_stdout.splitlines() if ln.strip()]
    summary: dict[str, Any] = {}
    if lines:
        try:
            parsed = json.loads(lines[-1])
            if isinstance(parsed, dict):
                summary = parsed
        except ValueError:
            summary = {}

    context = (
        f"exit={proc.returncode} 用时={elapsed:.1f}s\n"
        f"summary={_tail(json.dumps(summary, ensure_ascii=False), 2000)}\n"
        f"stderr={_tail(safe_stderr, 1500)}"
    )
    assert proc.returncode == 0, f"真实 Chrome 门禁 E2E 失败：\n{context}"
    assert summary.get("ok") is True, f"门禁 E2E summary 未标记 ok：\n{context}"
    checks = summary.get("checks") or {}
    for name in EXPECTED_CHECKS:
        assert checks.get(name) is True, f"检查项 {name} 未通过：\n{context}"
    assert summary.get("errors") == [], f"浏览器出现 JS/console 错误：\n{context}"
    assert summary.get("unexpected_network_log_count", 0) == 0, (
        f"出现非预期 network 错误日志：{summary.get('unexpected_network_logs')}\n{context}"
    )

    # summary 核心：四态的 GATE / SHADOW 三门禁状态与 HANDOVER 演练项
    views = summary.get("views") or {}
    expected_status = {
        "ready": ["READY", "READY", "READY"],
        "blocked": ["BLOCKED", "BLOCKED", "BLOCKED"],
        "corrupt": ["CORRUPT", "CORRUPT", "CORRUPT"],
        "none": ["未开始", "未开始", "未开始"],
    }
    for key, statuses in expected_status.items():
        rows = (views.get(key) or {}).get("gate_rows") or []
        assert [r.get("status") for r in rows] == statuses, f"{key} 门禁状态不符：{rows}"
    for key in ("blocked", "corrupt", "none"):
        assert (views.get(key) or {}).get("handover", {}).get("is_ok") is False, f"{key} HANDOVER 不应 is-ok"
    assert (views.get("ready") or {}).get("handover", {}).get("is_ok") is True, "ready HANDOVER 应 is-ok"

    core = {
        "exit": proc.returncode,
        "elapsed_s": round(elapsed, 1),
        "browser": summary.get("browser"),
        "ok": summary.get("ok"),
        "checks": checks,
        "errors": summary.get("errors"),
        "unexpected_network_log_count": summary.get("unexpected_network_log_count"),
        "expected_network_log_count": summary.get("expected_network_log_count"),
        "view_gate_status": {
            k: [r.get("status") for r in (views.get(k) or {}).get("gate_rows") or []]
            for k in ("ready", "blocked", "corrupt", "none")
        },
    }
    print(f"[fde-gates-browser-e2e] {json.dumps(core, ensure_ascii=False)}")
