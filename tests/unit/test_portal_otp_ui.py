"""TASK-113：Portal Go-Live OTP 前端入口静态/契约测试。

覆盖（只扫 fde-portal/src 源码，不起服务器、不联网）：
1. 不再有 `OTP_CHANNEL_READY = false` 硬编码开关；`smtp_ready === false` 时保留 fail-closed 提示；
2. `view.smtp_ready` / `smtp_ready` 驱动：发送邮箱验证码（requestGoLiveOtp）→ 用户手动输入 6 位数字
   → decideGoLive(..., 'approved', '', challengeId, otpCode)；
3. OTP 输入 6 位数字限制（inputMode="numeric" / maxLength={6} / 非数字过滤 / isOtpCode）；
4. challenge/code 只存在组件内存：不写 localStorage / sessionStorage / document.cookie / URL query/hash /
   console / 日志（去掉注释后源码检查），不自动重试/自动跳步；
5. 清零：useEffect 依赖 view.snapshot_sha256 / session.email / session.approval_role / view.smtp_ready；
6. types.ts EngagementView 带 smtp_ready: boolean；api.ts 保留 requestGoLiveOtp/decideGoLive 路径与字段不变，
   并移除“OTP_CHANNEL_READY=false / 本单界面不启用”的过时注释。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_portal_otp_ui.py -q -p no:cacheprovider
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PORTAL_SRC = REPO_ROOT / "fde-portal" / "src"


def _strip_comments(text: str) -> str:
    """去掉 /* */ 块注释与行注释（注释里写“禁止 xxx”不算使用）。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def _sources() -> dict[str, str]:
    files = {p.name: p.read_text(encoding="utf-8") for p in PORTAL_SRC.glob("*") if p.is_file()}
    if not files:
        pytest.skip("fde-portal/src 不存在")
    return files


def _app_code() -> str:
    src = _sources()
    parts = [src["App.tsx"]]
    if "portalRoutePages.tsx" in src:
        parts.append(src["portalRoutePages.tsx"])
    return _strip_comments("\n".join(parts))


def _function_body(code: str, name: str) -> str:
    """从 TS 源码取 `function <name>(...) ... { ... }` 的函数体（按花括号配平定界）。"""
    m = re.search(rf"(?:export\s+)?(?:async\s+)?function\s+{re.escape(name)}\s*\(", code)
    assert m, f"缺少 function {name}"
    # 先找参数列表的右括号（参数里可能有对象解构的 { }），再从后面的第一个 { 开始配平
    paren = code.index("(", m.end())
    pdepth = 0
    k = paren
    while k < len(code):
        if code[k] == "(":
            pdepth += 1
        elif code[k] == ")":
            pdepth -= 1
            if pdepth == 0:
                break
        k += 1
    i = code.index("{", k)
    depth = 0
    for j in range(i, len(code)):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return code[i + 1:j]
    raise AssertionError(f"function {name} 花括号不配平")


# ---------------------------------------------------------------- 1. 去掉硬编码开关，保留 fail-closed 提示

def test_no_hardcoded_otp_channel_ready_flag() -> None:
    app = _app_code()
    assert not re.search(r"OTP_CHANNEL_READY\s*=\s*false", app)
    assert "OTP_CHANNEL_READY" not in app
    # B-017：未配置邮箱 SMTP 时不再展示误导性的“暂不能在线完成批准”死按钮，改为内联展示离线双签通道
    assert "暂不能在线完成 Go-Live 批准，请联系 FDE" not in app
    m = re.search(r"!smtpReady && myTurn && \((.*?)\)\s*\}", app, re.S)
    assert m, "缺少 !smtpReady 时的内联离线 Go-Live 通道分支"
    block = m.group(1)
    assert "OfflineGoLiveForm" in block
    assert "邮箱 OTP 通道未配置" in block
    # 必须由后端 view.smtp_ready 驱动（Boolean 安全降级 / 缺失视 false）
    assert re.search(r"Boolean\(view\.smtp_ready\)", app)
    assert "!myTurn" in app and "当前不是你的批准步骤。" in app


# ---------------------------------------------------------------- 2. 申请验证码 → 输入 → 批准

def test_otp_send_and_approve_wiring() -> None:
    app = _app_code()
    zone = _function_body(app, "GoLiveZone")
    # 申请：requestGoLiveOtp(view.snapshot_sha256)；只存 challenge_id 到内存 state
    assert "api.requestGoLiveOtp(view.snapshot_sha256)" in zone
    assert "challenge_id" in zone and "setChallengeId(cid)" in zone
    # 成功提示 + 失败不伪造 challenge
    assert "验证码已发送，请查收邮箱（10 分钟内有效）" in zone
    assert "setChallengeId('')" in zone
    # 批准：decideGoLive(view.snapshot_sha256, 'approved', '', challengeId, otpCode, goLiveMeaning, ...)
    assert "api.decideGoLive(view.snapshot_sha256, 'approved', '', challengeId, otpCode, goLiveMeaning" in zone
    # 按钮文案「以…身份批准 Go-Live」
    assert "以${approvalRoleLabel(myStep)}身份批准 Go-Live" in zone
    # 未发送 challenge / 码不足 6 位 / attestation 异常阻断时批准按钮禁用
    m = re.search(
        r"disabled=\{approving \|\| sending \|\| (?:signoffBlocked \|\| )?!challengeId \|\| !api\.isOtpCode\(otpCode\)\}",
        zone,
    )
    assert m, "批准按钮缺少 challenge + 6 位数字 禁用条件"
    # 不自动重试 / 不自动跳步 / 不代替用户批准：GoLiveZone 无 setTimeout/自动调用 decideGoLive/自动填码
    assert "setTimeout" not in zone
    assert "setInterval" not in zone
    assert zone.count("decideGoLive") == 1
    assert zone.count("requestGoLiveOtp") == 1
    # 发送中/批准中防重复点击
    assert "sending" in zone and "approving" in zone
    assert "发送中…" in zone and "重新发送邮箱验证码" in zone
    # 成功后刷新 engagement 并清内存
    assert "await reload()" in zone


# ---------------------------------------------------------------- 3. OTP 输入 6 位数字限制

def test_otp_input_six_digit_numeric_only() -> None:
    app = _app_code()
    assert "inputMode=\"numeric\"" in app
    assert "autoComplete=\"one-time-code\"" in app
    assert "maxLength={6}" in app
    assert "e.target.value.replace(/\\D/g, '').slice(0, 6)" in app
    api = _strip_comments(_sources()["api.ts"])
    m = re.search(r"export function isOtpCode\(value: string\): boolean \{.*?\n\}", api, re.S)
    assert m, "api.ts 缺少 isOtpCode"
    assert r"/^\d{6}$/.test(value)" in m.group(0)


# ---------------------------------------------------------------- 4. 不写 storage/console/URL/日志

def test_otp_secrets_never_persisted_or_logged() -> None:
    for name, raw in _sources().items():
        code = _strip_comments(raw)
        assert "localStorage" not in code, f"{name} 使用 localStorage"
        assert not re.search(r"console\.(log|info|debug|warn|error)", code), f"{name} 写 console"
        assert "document.cookie" not in code, f"{name} 碰 document.cookie"
        assert not re.search(r"location\.(href|search|hash)\s*=", code), f"{name} 改 URL"
        assert "history.pushState" not in code, f"{name} 改 URL"
    app = _app_code()
    zone = _function_body(app, "GoLiveZone")
    # sessionStorage 只在 api.ts 存 CSRF；App.tsx 完全不碰 storage
    assert "sessionStorage" not in app
    # 不允许把 challenge/code 放进 URL 查询串（模板串 / URLSearchParams）
    assert not re.search(r"URLSearchParams|searchParams\.set", zone)
    assert "otp_code:" not in app and "otp_challenge_id:" not in app   # 字段名只在 api.ts
    # challenge / code 只在 useState 内存；无 ref 持久化到模块级/全局
    assert re.search(r"useState\(''\)", zone)
    # 不把 code 写进 title / hash / cookie
    assert not re.search(r"document\.title\s*=", zone)
    # 输入框 type=password（不把 OTP 明文字面显示在 DOM 文本里）
    assert 'type="password"' in zone
    # api.ts 里移除过时注释
    raw_api = _sources()["api.ts"]
    assert "OTP_CHANNEL_READY=false" not in raw_api
    assert "本单界面不启用" not in raw_api


# ---------------------------------------------------------------- 5. 清零（快照/会话/通道变化）

def test_otp_state_resets_on_snapshot_session_or_channel_change() -> None:
    app = _app_code()
    zone = _function_body(app, "GoLiveZone")
    m = re.search(r"useEffect\(\(\) => \{(.*?)\}, \[(.*?)\]\)", zone, re.S)
    assert m, "GoLiveZone 缺少清零 useEffect"
    body, deps = m.group(1), m.group(2)
    for dep in ("view.snapshot_sha256", "session.email", "session.approval_role", "view.smtp_ready"):
        assert dep in deps, f"清零 useEffect 缺少依赖 {dep}"
    for clear in ("setChallengeId('')", "setOtpCode('')", "setOtpNote('')", "setOtpError('')"):
        assert clear in body, f"清零 useEffect 缺少 {clear}"


# ---------------------------------------------------------------- 6. types.ts / api.ts 契约

def test_types_and_api_contract_unchanged_paths() -> None:
    src = _sources()
    types = _strip_comments(src["types.ts"])
    m = re.search(r"export interface EngagementView \{(.*?)\n\}", types, re.S)
    assert m, "EngagementView 缺失"
    assert re.search(r"^\s*smtp_ready: boolean$", m.group(1), re.M)
    api = _strip_comments(src["api.ts"])
    assert "'/otp/go-live'" in api and "'/approvals/go-live'" in api
    params, body = _api_fn(api, "requestGoLiveOtp")
    assert "snapshotSha" in params and "snapshot_sha256: snapshotSha" in body
    params, body = _api_fn(api, "decideGoLive")
    for key in ("snapshotSha", "decision", "comment", "otpChallengeId", "otpCode"):
        assert key in params, key
    assert "otp_challenge_id: otpChallengeId" in body and "otp_code: otpCode" in body
    assert "snapshot_sha256: snapshotSha" in body


def _api_fn(code: str, name: str) -> tuple[str, str]:
    m = re.search(rf"export function {name}\((.*?)\)[^{{]*\{{(.*?)\n\}}", code, re.S)
    assert m, f"api.ts 缺少 export function {name}"
    return m.group(1), m.group(2)


# ---------------------------------------------------------------- 7. 错误语义：不发请求当用户取消 / 不自动补救

def test_error_semantics_no_auto_bypass() -> None:
    app = _app_code()
    # 前端错误映射涵盖后端 OTP 错误码（由 PortalApiError.code 呈现）
    for code in ("smtp_send_failed", "smtp_not_configured"):
        assert f"'{code}'" in app, code
    # 发送失败后没有 challenge，批准按钮仍被 !challengeId 禁用（失败不可批准）
    assert "setChallengeId('')" in _function_body(app, "GoLiveZone")
    # 不吞错：失败显示 errorText(err)
    zone = _function_body(app, "GoLiveZone")
    assert "errorText(err)" in zone
    # 不改后端规则：api.ts 不出现 X-Console-Token
    all_code = "".join(_strip_comments(t) for t in _sources().values())
    assert "X-Console-Token" not in all_code
