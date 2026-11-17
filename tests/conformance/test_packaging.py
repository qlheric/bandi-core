"""可装配包测试：touchstone 凭据扫描 + verify 两层验收（T10a-1 / T10a-2）。

## 为什么这样测

* **不依赖真仓现状** —— 一律用 `tmp_path` 造小仓（任务卡明写「不要依赖真仓现状」）。
  否则真仓一改，这些用例就跟着红（这类「用例不封闭」的坑，本仓在 TASK-010 踩过）。
* **不打印命中内容** —— 断言的是「**输出里没有**那段凭据原文」，
  不是「命中了」就完事（漏回显 = 报告本身成了第二份泄露源）。
* **负向对照** —— 每条红灯用例都要能**真的变红**（阳性对照），
  也要能**真的变绿**（阴性对照）。
* **本文件自身零命中** —— 造样本时**一律用字符串拼接**，不写连续明文模式。
  否则 `touchstone.scan(REPO_ROOT)` 会扫到这个测试文件自己（自指假阳性）。

## 用例清单（判据 §2.5 逐条对齐）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | 干净仓 ⇒ 0 命中、exit 0 | 2.3-1 |
| 2 | 假 token ⇒ 命中，**输出不含原文** | 2.3-2 |
| 3 | 令牌赋值 ⇒ 命中 | 2.3-3 |
| 4 | 私钥块标记 ⇒ 命中 | 2.3-4 |
| 5 | 占位符 ⇒ **不**命中 | 2.3-5 |
| 6 | 二进制文件 ⇒ 跳过、不崩 | 2.3-6 |
| 7 | R1：bridge 外 `run.status` ⇒ 红；bridge 内 ⇒ 绿 | 2.3-7 |
| 8 | R6：stderr 单出现 ⇒ 绿；与 returncode 并列 ⇒ 红 | 2.3-8 |
| 9 | 回执：缺 RESULT ⇒ 红并列出卡号；补上 ⇒ 绿 | 2.3-9 |
| 10 | `--level all` 在 runtime 未实现时 ⇒ exit 3（T10a-2 后**已作废**，见用例 10b） | 2.3-10 |
| 10b | 运行层已实现 ⇒ **不再有 exit 3**（M1 不在 ⇒ exit 2 且 m1 项 FAIL） | T10a-2 |
| 11 | touchstone 扫**自己**零命中 | 2.1 自指约束 |
| 12 | R2：注释/docstring 里的关键字**不算**实现级 | 2.2 R2 口径 |
| 13 | `--include-handoff`：`.handoff/` 里的假 token ⇒ 带 flag 命中、**不带不命中** | T10a-2 §2.2 |
| 14 | verify 运行层 `m1` 项：本地 `http.server` 桩 ⇒ OK；桩回 500 ⇒ FAIL | T10a-2 §2.5-2 |
| 15 | verify 运行层：M1 不可达 ⇒ `m1` 项 FAIL 且整体 exit 2（**不许 SKIP 假绿**） | T10a-2 §2.5-3 |
| 16 | `copier.yml`：存在且含 `_subdirectory` / `_exclude` / 三个问题键（**文本断言**，不新增依赖） | T10a-2 §2.5-4 |
| 17 | 装配步骤文档存在且覆盖关键动作 | T10a-2 §2.5-5（顺带） |
| 18 | `copier.yml` 没有裸 `*` 通配（会让 YAML 解析器炸） | T10a-2 §2.3 |
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

# ── 加载被测模块（脚本不在包里，用路径加载）──────────────────────────
#
# `scripts/` 不是 Python 包，所以按文件路径加载。
# 加载后要**注册进 sys.modules**（`@dataclass` 解析时会回查 `sys.modules`）。
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = REPO_ROOT / "scripts"

#: 一个**故意连不上**的 M1 地址（端口 1 = tcpmux 保留端口）。
DEAD_M1_URL = "http://127.0.0.1:1"


def _load(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_v2_test_{name}", path)
    assert spec is not None and spec.loader is not None, f"加载不到 {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


touchstone = _load("touchstone")
verify = _load("verify")


# ── 造小仓的辅助 ──────────────────────────────────────────────────────


def make_repo(tmp_path: Path) -> Path:
    """造一个最小的「仓」（`v2/` + `.handoff/`）。"""
    root = tmp_path / "repo"
    (root / "v2").mkdir(parents=True)
    (root / ".handoff" / "inbox").mkdir(parents=True)
    (root / ".handoff" / "outbox").mkdir(parents=True)
    return root


def write(path: Path, text: str) -> Path:
    """写文件（自动建父目录）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_card(root: Path, number: str, status: str = "已完成") -> Path:
    """造一张 TASK 卡（带「状态」行）。"""
    return write(
        root / ".handoff" / "inbox" / f"TASK-{number}.md",
        f"# TASK-{number}\n\n| 项 | 值 |\n|---|---|\n| 状态 | {status} |\n",
    )


def run_cli(script: str, args: list[str]) -> subprocess.CompletedProcess:
    """跑 scripts/<script>.py 的 CLI，拿真实退出码与输出。"""
    return subprocess.run(
        [sys.executable, str(SCRIPTS / f"{script}.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def run_verify_cli(args: list[str]) -> subprocess.CompletedProcess:
    """跑 `scripts/verify.py` 的 CLI（cwd = 真仓根，让它能找到 `v2/`）。"""
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "verify.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


# ── HTTP 桩（验运行层的 `m1` 项用）───────────────────────────────────


class _StubHandler(BaseHTTPRequestHandler):
    """回固定状态的 `/healthz` 桩。

    * `stub_status` = 200 ⇒ 回 `{"ok": true, "degraded": false}`；
    * `stub_status` = 500 ⇒ 回 500 + 错误正文。

    **为什么用标准库 `http.server`**：不新增依赖（任务卡纪律：纯标准库）。
    """

    stub_status = 200
    stub_body = b'{"ok":true,"degraded":false}'

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名
        self.send_response(self.stub_status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.stub_body)))
        self.end_headers()
        self.wfile.write(self.stub_body)

    def log_message(self, *args) -> None:  # noqa: A003 - 静音 stderr
        """**别打访问日志** —— 会污染 pytest 的输出。"""


@pytest.fixture
def stub_m1():
    """起一个本地 HTTP 桩，yield `(base_url, handler类)`；用完必关。"""
    handler = type("_Handler", (_StubHandler,), {"stub_status": 200})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield f"http://{host}:{port}", handler
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ── 1. touchstone：干净仓 ───────────────────────────────────────────


def test_touchstone_clean_repo_has_no_findings(tmp_path: Path) -> None:
    """判据 2.3-1：干净临时仓 ⇒ 0 命中、exit 0。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "app.py", "def f():\n    return 1\n")
    write(root / "README.md", "hello\n")

    findings = touchstone.scan(root)
    assert findings == [], f"干净仓不该有命中：{findings}"

    proc = run_cli("touchstone", ["--root", str(root)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "命中 0 处" in proc.stdout


# ── 2. touchstone：假 token 命中，且不回显原文 ───────────────────────


def test_touchstone_detects_fake_key_without_echoing_it(tmp_path: Path) -> None:
    """判据 2.3-2：写 `sk-` + 24 位假 token ⇒ 命中，**输出不含 token 原文**。"""
    root = make_repo(tmp_path)
    # **拼接构造**：测试文件自身若含连续的明文模式，被 touchstone 扫到就是自指假阳性。
    fake = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1"
    write(root / "conf.py", f"KEY = '{fake}'\n")

    findings = touchstone.scan(root)
    assert len(findings) == 1, findings
    assert findings[0].rule == "openai-style-key"
    assert findings[0].path == "conf.py"

    proc = run_cli("touchstone", ["--root", str(root)])
    assert proc.returncode == 2, proc.stdout + proc.stderr
    combined = proc.stdout + proc.stderr
    assert fake not in combined, "输出里出现了凭据原文 —— 报告本身成了第二份泄露源"
    assert "conf.py:1" in combined, combined

    # JSON 输出同样不许带原文。
    proc_json = run_cli("touchstone", ["--root", str(root), "--json"])
    assert proc_json.returncode == 2
    assert fake not in proc_json.stdout
    payload = json.loads(proc_json.stdout.strip())
    assert payload["count"] == 1
    assert payload["findings"][0]["path"] == "conf.py"
    assert payload["findings"][0]["line"] == 1


# ── 3. touchstone：令牌赋值命中 ──────────────────────────────────────


def test_touchstone_detects_token_assignment(tmp_path: Path) -> None:
    """判据 2.3-3：令牌赋值 ⇒ 命中。

    标签与值都用**拼接**构造 —— 本测试文件会被真仓扫描扫到，
    写明文就等于自己给自己造一个命中（自指假阳性）。
    """
    root = make_repo(tmp_path)
    label = "AUTH_" + "TOKEN"
    value = "abcdefghijklmnop1234"
    write(root / "cfg.py", f'{label} = "{value}"\n')

    findings = touchstone.scan(root)
    assert len(findings) == 1, findings
    assert findings[0].rule == "auth-token-assignment"


# ── 4. touchstone：私钥块标记命中 ────────────────────────────────────


def test_touchstone_detects_private_key_block(tmp_path: Path) -> None:
    """判据 2.3-4：私钥块标记 ⇒ 命中（测试里用字符串拼接构造）。"""
    root = make_repo(tmp_path)
    head = "-" * 5 + "BEGIN " + "RSA " + "PRIVATE" + " KEY" + "-" * 5
    write(root / "id_rsa.txt", f"{head}\nMIIEow...\n")

    findings = touchstone.scan(root)
    assert len(findings) == 1, findings
    assert findings[0].rule == "private-key-block"
    assert findings[0].path == "id_rsa.txt"


# ── 5. touchstone：占位符不命中 ──────────────────────────────────────


@pytest.mark.parametrize(
    "line",
    [
        'AUTH_TOKEN = "<redacted>"',
        "AUTH_TOKEN = '${AUTH_TOKEN}'",
        'AUTH_TOKEN = "your-token-here"',
        "AUTH_TOKEN = '********'",
        'AUTH_TOKEN = "REPLACE_ME"',
        "AUTH_TOKEN = 'example-token-value'",
        'password = "xxxxxxxxxxxx"',
    ],
)
def test_touchstone_ignores_placeholders(tmp_path: Path, line: str) -> None:
    """判据 2.3-5：占位符 ⇒ **不命中**。"""
    root = make_repo(tmp_path)
    write(root / "cfg.py", f"{line}\n")

    findings = touchstone.scan(root)
    assert findings == [], f"占位符不该命中：{findings}（行：{line}）"


# ── 6. touchstone：二进制跳过 ────────────────────────────────────────


def test_touchstone_skips_binary_files(tmp_path: Path) -> None:
    """判据 2.3-6：二进制文件（含 NUL）⇒ 跳过、不崩。"""
    root = make_repo(tmp_path)
    (root / "blob.bin").write_bytes(b"\x00\x01\x02binary\x00data")
    # 旁边放一个**真命中**的文本文件 ⇒ 证明二进制被跳过、文本没被跳过。
    fake = "sk-" + "Z9y8X7w6V5u4T3s2R1q0"
    write(root / "conf.py", f"KEY = '{fake}'\n")

    findings = touchstone.scan(root)
    assert [f.path for f in findings] == ["conf.py"], findings

    proc = run_cli("touchstone", ["--root", str(root)])
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "blob.bin" not in proc.stdout


# ── 7. verify R1 ─────────────────────────────────────────────────────


def test_verify_r1_flags_run_status_outside_bridge(tmp_path: Path) -> None:
    """判据 2.3-7：bridge 外放 `run.status` ⇒ R1 红。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "bad.py", "def f(run):\n    return run.status\n")

    result = verify.check_r1(root)
    assert not result.ok, result.detail
    assert "run-status-attr" in result.detail
    assert "bad.py" in result.detail


def test_verify_r1_allows_run_status_inside_bridge(tmp_path: Path) -> None:
    """判据 2.3-7（续）：`v2/bridge/` 里放 `run.status` ⇒ R1 通过。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "bridge" / "client.py", "def f(run):\n    return run.status\n")

    result = verify.check_r1(root)
    assert result.ok, result.detail


def test_verify_r1_allows_readonly_snapshot_pass_through(tmp_path: Path) -> None:
    """判据 2.2-R1 口径：只读展示处（从快照读 status 原样回传）**不算**第二个状态机。"""
    root = make_repo(tmp_path)
    write(
        root / "v2" / "chain.py",
        "def f(snapshot):\n    run_status = snapshot.get('status')\n    return run_status\n",
    )

    result = verify.check_r1(root)
    assert result.ok, result.detail


def test_verify_r1_allows_conditional_snapshot_read(tmp_path: Path) -> None:
    """只读回传包在条件表达式里（另一支 None）仍不算第二个状态机。"""
    root = make_repo(tmp_path)
    write(
        root / "v2" / "approvals.py",
        "def f(snapshot):\n"
        "    run_status = snapshot.get('status') if isinstance(snapshot, dict) else None\n"
        "    return run_status\n",
    )
    result = verify.check_r1(root)
    assert result.ok, result.detail


def test_verify_r1_rejects_conditional_state_assignment(tmp_path: Path) -> None:
    """条件表达式另一支写死状态 ⇒ 仍必须红。"""
    root = make_repo(tmp_path)
    write(
        root / "v2" / "bad.py",
        "def f(snapshot):\n"
        "    run_status = snapshot.get('status') if isinstance(snapshot, dict) else 'running'\n"
        "    return run_status\n",
    )
    result = verify.check_r1(root)
    assert not result.ok, result.detail


# ── 8. verify R6 ─────────────────────────────────────────────────────


def test_verify_r6_passes_when_stderr_alone(tmp_path: Path) -> None:
    """判据 2.3-8：文件含 `stderr` 但无 `returncode` ⇒ 通过。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "worker.py", "def f():\n    return proc.stderr\n")

    result = verify.check_r6(root)
    assert result.ok, result.detail


def test_verify_r6_marks_local_agent_adapters_out_of_scope(tmp_path: Path) -> None:
    """R6 不覆盖本地 CLI Agent，也不能把它算成绿。"""
    root = make_repo(tmp_path)
    write(
        root / "v2" / "console" / "agent_adapters.py",
        "def f(proc):\n    return proc.returncode == 0 and not proc.stderr\n",
    )
    result = verify.check_r6(root)
    assert result.ok, result.detail
    assert "未覆盖" in result.detail
    assert "agent_adapters.py" in result.detail


def test_verify_r6_flags_stderr_with_returncode(tmp_path: Path) -> None:
    """判据 2.3-8（续）：同时含 `returncode` 且用它判 `success` ⇒ 红。"""
    root = make_repo(tmp_path)
    write(
        root / "v2" / "worker.py",
        "def f(proc):\n    success = proc.returncode == 0 and not proc.stderr\n    return success\n",
    )

    result = verify.check_r6(root)
    assert not result.ok, result.detail
    assert "worker.py" in result.detail


# ── 9. verify 回执在位 ───────────────────────────────────────────────


def test_verify_receipts_flags_missing_result(tmp_path: Path) -> None:
    """判据 2.3-9：造 `TASK-099.md` 标已完成但无 `RESULT-099.md` ⇒ 红并列出 099。"""
    root = make_repo(tmp_path)
    make_card(root, "099")

    result = verify.check_receipts(root)
    assert not result.ok, result.detail
    assert "099" in result.detail


def test_verify_receipts_passes_after_result_added(tmp_path: Path) -> None:
    """判据 2.3-9（续）：补上 `RESULT-099.md` ⇒ 通过。"""
    root = make_repo(tmp_path)
    make_card(root, "099")
    write(root / ".handoff" / "outbox" / "RESULT-099.md", "# 回执\n")

    result = verify.check_receipts(root)
    assert result.ok, result.detail


def test_verify_receipts_ignores_cards_not_done(tmp_path: Path) -> None:
    """口径补充：状态不是「已完成」的卡**不要求**回执（否则死锁）。"""
    root = make_repo(tmp_path)
    make_card(root, "098", status="待执行")

    result = verify.check_receipts(root)
    assert result.ok, result.detail


# ── 10. 运行层已实现 ⇒ 不再有 exit 3（T10a-2）────────────────────────


def test_verify_runtime_no_longer_exits_3(tmp_path: Path) -> None:
    """T10a-2：运行层**已实现** ⇒ 不再能 exit 3。

    **为什么有这条**：T10a-1 时期 `--level all` 故意 exit 3（防假绿）。
    运行层填成真的以后，3 这个码**必须消失** —— 留在那儿会让
    「跑不动」（环境问题，该是 1）和「跑红了」（该是 2）分不清。

    这里用「M1 不可达」制造红灯 ⇒ 期望 **exit 2**（判红），**不是 3**。
    """
    root = make_repo(tmp_path)

    proc = run_verify_cli(
        ["--level", "runtime", "--root", str(root), "--checks", "m1",
         "--m1-base-url", DEAD_M1_URL]
    )
    assert proc.returncode == 2, (
        f"运行层已实现 ⇒ 应为 2（判红），实际 {proc.returncode}：\n{proc.stdout}"
    )
    assert proc.returncode != 3, "exit 3 已作废（运行层不再未实现）"

    proc_all = run_verify_cli(["--level", "all", "--root", str(root)])
    assert proc_all.returncode != 3, (
        f"`--level all` 也不该再是 3，实际 {proc_all.returncode}：\n{proc_all.stdout}"
    )
    assert proc_all.returncode in (1, 2), proc_all.stdout


def test_verify_runtime_reports_exit_1_on_bad_root() -> None:
    """口径补充：root 不存在 ⇒ exit 1（环境错误，与判红 2 分开）。"""
    proc = run_verify_cli(["--level", "runtime", "--root", "/nonexistent-root-xyz"])
    assert proc.returncode == 1, proc.stdout + proc.stderr


def test_verify_runtime_exits_1_when_venv_missing(tmp_path: Path) -> None:
    """口径补充：选了 `contract`/`conformance` 而 venv 不在 ⇒ **exit 1**（环境错误）。

    **为什么要分清 1 与 2**：venv 不在 ⇒「环境没准备好」（1）；
    契约测试真的红 ⇒「契约坏了」（2）。混成一个码，人就不知道该修环境还是该修代码。
    """
    root = make_repo(tmp_path)
    (root / "tests" / "conformance").mkdir(parents=True)

    proc = run_verify_cli(
        ["--level", "runtime", "--root", str(root), "--checks", "conformance"]
    )
    assert proc.returncode == 1, (
        f"venv 不在 ⇒ 应为 1（环境错误），实际 {proc.returncode}：\n{proc.stdout}"
    )
    assert "venv" in (proc.stdout + proc.stderr)


# ── 11. touchstone 扫自己零命中 ──────────────────────────────────────


def test_touchstone_scan_itself_has_no_findings() -> None:
    """判据 2.1 自指约束：脚本自身零命中（模式用拼接构造，不许退化成明文）。"""
    findings = touchstone.scan(SCRIPTS)
    assert findings == [], f"touchstone 扫自己不该命中：{findings}"


def test_touchstone_scan_repo_has_no_findings() -> None:
    """反向验证：真仓当前零命中（凭据红线）。"""
    findings = touchstone.scan(REPO_ROOT)
    assert findings == [], f"真仓出现疑似凭据：{findings}"


# ── 12. verify R2：注释/docstring 不算实现级 ─────────────────────────


def test_verify_r2_ignores_comments_and_docstrings(tmp_path: Path) -> None:
    """判据 2.2-R2 口径：注释与 docstring 里的关键字**不算**自己实现。"""
    root = make_repo(tmp_path)
    write(
        root / "v2" / "svc.py",
        '"""这个模块会算 budget。"""\n'
        "# 将来也许要加 idempot 与 audit\n"
        "def f():\n"
        "    return 1\n",
    )

    result = verify.check_r2(root)
    assert result.ok, result.detail


def test_verify_r2_flags_implementation_identifier(tmp_path: Path) -> None:
    """反向验证：真的自己实现了预算 ⇒ 红。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "svc.py", "def f():\n    budget_remaining = 10\n    return budget_remaining\n")

    result = verify.check_r2(root)
    assert not result.ok, result.detail
    assert "budget" in result.detail


def test_verify_r2_allowlist_still_flags_run_budget(tmp_path: Path) -> None:
    """白名单只放本地账本；run 级预算实现仍必须红。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "console" / "policy.py", "run_budget = 1\n")
    result = verify.check_r2(root)
    assert not result.ok, result.detail
    assert "run_budget" in result.detail


# ── 13. verify --level policy 的退出码 ───────────────────────────────


def test_verify_policy_exit_2_when_a_check_is_red(tmp_path: Path) -> None:
    """口径补充：制度层有红 ⇒ exit 2（**有效结论**，不是脚本坏了）。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "bad.py", "def f(run):\n    return run.status\n")

    proc = run_verify_cli(["--level", "policy", "--root", str(root)])
    assert proc.returncode == 2, f"退出码应为 2，实际 {proc.returncode}：\n{proc.stdout}"
    assert "[FAIL] R1" in proc.stdout


def test_verify_policy_exit_0_when_all_green(tmp_path: Path) -> None:
    """口径补充：制度层全绿 ⇒ exit 0。"""
    root = make_repo(tmp_path)
    write(root / "v2" / "ok.py", "def f():\n    return 1\n")
    make_card(root, "099")
    write(root / ".handoff" / "outbox" / "RESULT-099.md", "# 回执\n")

    proc = run_verify_cli(["--level", "policy", "--root", str(root)])
    assert proc.returncode == 0, f"退出码应为 0，实际 {proc.returncode}：\n{proc.stdout}"
    assert "5/5 项通过" in proc.stdout


def test_verify_policy_exit_1_on_bad_root() -> None:
    """口径补充：root 不存在 ⇒ exit 1（环境错误，与判红区分开）。"""
    proc = run_verify_cli(["--level", "policy", "--root", "/nonexistent-root-xyz"])
    assert proc.returncode == 1, proc.stdout + proc.stderr


# ══════════════════════ T10a-2 追加用例 ══════════════════════


# ── 14. touchstone --include-handoff ────────────────────────────────


def test_touchstone_include_handoff_scans_handoff_dir(tmp_path: Path) -> None:
    """T10a-2 §2.2：`--include-handoff` ⇒ `.handoff/` 里的假 token **命中**。

    **不带**该 flag ⇒ **不命中**（默认跳过单据：单据里天然有「规则示例」，
    扫它就是自我指涉假阳性）。
    """
    root = make_repo(tmp_path)
    fake = "sk-" + "Q1w2E3r4T5y6U7i8O9p0A1"
    write(root / ".handoff" / "inbox" / "TASK-099.md", f"# 卡\n\nKEY = '{fake}'\n")

    # ① 默认（不带 flag）⇒ 不命中。
    assert touchstone.scan(root) == [], "默认不该扫 .handoff/（单据里有规则示例）"

    proc = run_cli("touchstone", ["--root", str(root)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "命中 0 处" in proc.stdout

    # ② 带 flag ⇒ 命中，且**仍不回显原文**。
    findings = touchstone.scan(root, include_handoff=True)
    assert len(findings) == 1, findings
    assert findings[0].rule == "openai-style-key"
    assert findings[0].path == ".handoff/inbox/TASK-099.md"

    proc = run_cli("touchstone", ["--root", str(root), "--include-handoff"])
    assert proc.returncode == 2, proc.stdout + proc.stderr
    combined = proc.stdout + proc.stderr
    assert fake not in combined, "输出里出现了凭据原文 —— 报告本身成了第二份泄露源"
    assert ".handoff/inbox/TASK-099.md:3" in combined, combined

    # ③ 语义不变：JSON 模式也照旧（count + 位置，无原文）。
    proc_json = run_cli("touchstone", ["--root", str(root), "--include-handoff", "--json"])
    assert proc_json.returncode == 2
    payload = json.loads(proc_json.stdout.strip())
    assert payload["count"] == 1
    assert payload["findings"][0]["path"] == ".handoff/inbox/TASK-099.md"


def test_touchstone_include_handoff_still_ignores_other_skip_dirs(tmp_path: Path) -> None:
    """口径补充：`--include-handoff` **只**放开 `.handoff/`；`.git/` / `.venv/` 照跳。"""
    root = make_repo(tmp_path)
    fake = "sk-" + "V2u3I4o5P6a7S8d9F0g1H2"
    write(root / ".git" / "config.py", f"KEY = '{fake}'\n")
    write(root / ".venv" / "lib.py", f"KEY = '{fake}'\n")

    findings = touchstone.scan(root, include_handoff=True)
    assert findings == [], f".git/.venv 照该跳：{findings}"


# ── 15. verify 运行层 `m1` 项（HTTP 桩）──────────────────────────────


def test_verify_runtime_m1_check_passes_with_healthy_stub(stub_m1) -> None:
    """T10a-2 §2.5-2：本地 `http.server` 桩回 `{"ok":true,"degraded":false}` ⇒ `m1` 项 OK。"""
    base_url, _handler = stub_m1

    result = verify.check_m1(base_url)
    assert result.ok, result.detail
    assert "[OK] m1" in result.as_text()


def test_verify_runtime_m1_check_fails_on_http_500(stub_m1) -> None:
    """T10a-2 §2.5-2（续）：桩回 **500** ⇒ `m1` 项 **FAIL**（不是 SKIP）。"""
    base_url, handler = stub_m1
    handler.stub_status = 500
    handler.stub_body = b'{"error":"boom"}'

    result = verify.check_m1(base_url)
    assert not result.ok, result.detail
    assert "[FAIL] m1" in result.as_text()


def test_verify_runtime_m1_check_fails_on_degraded(stub_m1) -> None:
    """口径补充：`degraded=true` ⇒ **FAIL**（降级态不算健康）。"""
    base_url, handler = stub_m1
    handler.stub_status = 200
    handler.stub_body = b'{"ok":true,"degraded":true}'

    result = verify.check_m1(base_url)
    assert not result.ok, result.detail
    assert "degraded" in result.detail


def test_verify_runtime_m1_check_fails_when_unreachable() -> None:
    """口径补充：M1 不可达 ⇒ **FAIL** + 提示「先起 M1」（**不许 SKIP 假装绿**）。"""
    result = verify.check_m1(DEAD_M1_URL, timeout_s=2.0)
    assert not result.ok, result.detail
    assert not result.skipped, "不许 SKIP —— M1 没起就是没起"
    assert "先起 M1" in result.detail


def test_verify_runtime_rejects_invalid_m1_base_url() -> None:
    """口径补充：M1 地址非法 ⇒ `EnvError`（**环境错误 ⇒ exit 1**，不是判红）。"""
    for bad in ("", "not-a-url", "ftp://127.0.0.1:18085", "http://"):
        with pytest.raises(verify.EnvError):
            verify.validate_m1_base_url(bad)


# ── 16. verify 运行层：M1 不可达 ⇒ exit 2 且 `m1` 项 FAIL ────────────


def test_verify_runtime_exits_2_when_m1_unreachable(tmp_path: Path) -> None:
    """T10a-2 §2.5-3：M1 不可达 ⇒ `m1` 项 **FAIL** 且整体 **exit 2**。

    **这是可测的真实行为**（不需要真 M1）：把 M1 指向一个连不上的地址，
    跑运行层 ⇒ 必须「红」而不是「跳过」。
    """
    root = make_repo(tmp_path)

    proc = run_verify_cli(
        ["--level", "runtime", "--root", str(root), "--checks", "m1",
         "--m1-base-url", DEAD_M1_URL]
    )
    assert proc.returncode == 2, f"应为 exit 2，实际 {proc.returncode}：\n{proc.stdout}"
    assert "[FAIL] m1" in proc.stdout, proc.stdout
    assert "[SKIP] m1" not in proc.stdout, "M1 不可达不许 SKIP（那是假绿）"
    assert "先起 M1" in proc.stdout, proc.stdout


# ── 17. copier.yml（**文本断言**，不新增依赖）────────────────────────


def test_copier_yml_exists_and_has_required_keys() -> None:
    """T10a-2 §2.5-4：`copier.yml` 存在且含关键键名。

    **为什么是文本断言而不是 YAML 解析**：`pyyaml` **不在**本仓依赖里，
    而任务卡明令「不许为此新增依赖」⇒ 用文本断言（存在 + 含关键键名）。
    """
    path = REPO_ROOT / "copier.yml"
    assert path.is_file(), f"缺 {path}"
    text = path.read_text(encoding="utf-8")

    for key in ("_subdirectory:", "_exclude:", "_tasks:"):
        assert key in text, f"copier.yml 缺 {key}"
    for key in ("project_name:", "m1_repo:", "m1_base_url:"):
        assert key in text, f"copier.yml 缺问题键 {key}"
    # `vendor/` **必须保留**（冻结契约的只读真源）⇒ 不许出现在 _exclude 里。
    exclude_block = text.split("_exclude:", 1)[1].split("_tasks:", 1)[0]
    assert "vendor/" not in exclude_block, "vendor/ 是契约冻结件，必须随包走"


def test_copier_yml_has_no_bare_star_glob() -> None:
    """T10a-2 §2.3：`copier.yml` 里**不许有裸 `*` 开头的列表项**。

    **这个坑是真的**（2026-11-05 实测）：`_exclude` 里裸写 `*.pyc`
    ⇒ YAML 把 `*` 当**锚点引用**（alias）⇒ 解析器直接报
    `ScannerError: expected alphabetic or numeric character` ⇒ **copier 用不了这份配置**。

    **为什么用文本断言而不是 YAML 解析**：本仓**没有** `pyyaml`，
    任务卡也明令不许为此新增依赖 ⇒ 只断言「没有裸 `*`」这一条真风险
    （YAML 解析器已在本单用临时装的 pyyaml 单独验过：`_subdirectory` /
    `_exclude` / 三个问题键 / `_tasks` 全部解析正常）。
    """
    path = REPO_ROOT / "copier.yml"
    assert path.is_file(), f"缺 {path}"

    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw.strip()
        if not stripped.startswith("- "):
            continue
        value = stripped[2:].strip()
        if value.startswith("*") and not value.startswith(('"', "'")):
            raise AssertionError(
                f"copier.yml:{lineno} 裸 `*` 开头的列表项会让 YAML 解析器炸"
                f"（`*` 被当成锚点引用）—— 请加引号：{stripped!r}"
            )


def test_docs_assembly_guide_exists_and_covers_steps() -> None:
    """T10a-2 §2.5-5（顺带）：装配步骤文档存在且覆盖八步的关键动作。"""
    path = REPO_ROOT / "docs" / "备用机装配步骤.md"
    assert path.is_file(), f"缺 {path}"
    text = path.read_text(encoding="utf-8")
    for needle in (
        "python -m venv .venv",
        "dev_up.ps1",
        "verify.py --level all",
        "touchstone.py",
        "18085",
    ):
        assert needle in text, f"装配步骤缺 {needle}"
