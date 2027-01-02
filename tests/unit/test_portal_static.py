"""Client Portal 静态入口测试（TASK-068）：`/portal/` 由 fde-portal/dist 提供，且绝不越出 dist。

不依赖构建产物入库：用临时目录伪造 dist，直接调用 http_api.serve_static（假 handler，不起服务器）；
另对 fde-portal/src 源码做静态扫描（无外链、无 localStorage / console 输出、只走 /api/portal）。
TASK-069：前端批准 / OTP 请求体必须带 snapshot_sha256（取 EngagementView 顶层）。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_portal_static.py -q
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.portal import http_api  # noqa: E402

PORTAL_SRC = REPO_ROOT / "fde-portal" / "src"


# ---------------------------------------------------------------- 假 handler

class FakeHandler:
    """只实现 serve_static 用到的 BaseHTTPRequestHandler 接口，把响应收集到内存。"""

    def __init__(self) -> None:
        self.status: int | None = None
        self.headers_out: list[tuple[str, str]] = []
        self.wfile = io.BytesIO()
        self.close_connection = False

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, name: str, value: str) -> None:
        self.headers_out.append((name, value))

    def end_headers(self) -> None:
        pass

    def header(self, name: str) -> str:
        for k, v in self.headers_out:
            if k.lower() == name.lower():
                return v
        return ""

    @property
    def body(self) -> bytes:
        return self.wfile.getvalue()


def serve(path: str) -> FakeHandler:
    h = FakeHandler()
    http_api.serve_static(h, path)
    return h


# ---------------------------------------------------------------- 夹具

@pytest.fixture()
def dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """伪造一个构建产物目录，并在其外放“内部文件”作诱饵。"""
    root = tmp_path / "fde-portal" / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        '<!doctype html><html><head><script type="module" src="/portal/assets/app.js"></script>'
        "</head><body>portal-index</body></html>", encoding="utf-8")
    (root / "assets" / "app.js").write_text("export const x = 1", encoding="utf-8")
    (root / "assets" / "app.css").write_text("body{}", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / "fde-portal" / "secret.txt").write_text("TOPSECRET", encoding="utf-8")
    (tmp_path / "internal.json").write_text('{"token":"INTERNALTOKEN"}', encoding="utf-8")
    monkeypatch.setattr(http_api, "PORTAL_DIST", root)
    return root


# ---------------------------------------------------------------- 路由分流

def test_route_matchers() -> None:
    assert http_api.is_portal_static("/portal")
    assert http_api.is_portal_static("/portal/")
    assert http_api.is_portal_static("/portal/assets/app.js")
    assert not http_api.is_portal_static("/portalx")
    assert not http_api.is_portal_static("/fde/")
    assert not http_api.is_portal_static("/api/portal/session")
    assert http_api.is_portal_api("/api/portal/session")
    assert not http_api.is_portal_api("/api/portalx")


def test_default_dist_points_to_fde_portal() -> None:
    assert http_api.PORTAL_DIST == REPO_ROOT / "fde-portal" / "dist"


# ---------------------------------------------------------------- 正常提供

def test_index_served_for_root(dist: Path) -> None:
    for path in ("/portal", "/portal/"):
        h = serve(path)
        assert h.status == 200, path
        assert b"portal-index" in h.body
        assert h.header("Content-Type").startswith("text/html")
        assert "no-store" in h.header("Cache-Control")      # index 不缓存，便于发版
        assert h.header("X-Content-Type-Options") == "nosniff"


def test_assets_served_with_type_and_cache(dist: Path) -> None:
    h = serve("/portal/assets/app.js")
    assert h.status == 200 and h.body == b"export const x = 1"
    assert h.header("Content-Type").startswith("text/javascript")
    assert "max-age" in h.header("Cache-Control")
    h = serve("/portal/assets/app.css")
    assert h.status == 200 and h.header("Content-Type").startswith("text/css")


def test_spa_fallback_to_index(dist: Path) -> None:
    for path in ("/portal/requirements", "/portal/review/AC-1", "/portal/assets/missing.js"):
        h = serve(path)
        assert h.status == 200, path
        assert b"portal-index" in h.body, path


def test_missing_dist_returns_404_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_api, "PORTAL_DIST", tmp_path / "no-dist")
    h = serve("/portal/")
    assert h.status == 404
    assert "npm run build" in h.body.decode("utf-8")


def test_dist_without_index_is_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "assets" / "app.js").write_text("x", encoding="utf-8")
    monkeypatch.setattr(http_api, "PORTAL_DIST", root)
    assert serve("/portal/assets/app.js").status == 404


# ---------------------------------------------------------------- 越界防护

@pytest.mark.parametrize("bad", [
    "/portal/../secret.txt",
    "/portal/assets/../../secret.txt",
    "/portal/../../internal.json",
    "/portal/.env",
    "/portal/assets/.env",
    "/portal/..\\secret.txt",
    "/portal/..%5c..%5csecret.txt",
    "/portal/C:/Windows/win.ini",
    "/portal/c:secret.txt",
])
def test_traversal_rejected(dist: Path, bad: str) -> None:
    h = serve(bad)
    assert h.status == 404, bad
    assert b"TOPSECRET" not in h.body and b"SECRET=1" not in h.body and b"INTERNALTOKEN" not in h.body


# TASK-078：百分号编码 / 双重编码在任一解码阶段出现穿越形态都 404，绝不回退 200 index。
#   修复前：%2e%2e 段不以 "." 开头 ⇒ 走 SPA 回退 200（掩盖探测）→ 红。
_ENCODED_BAD = [
    "/portal/%2e%2e/secret.txt",
    "/portal/%2E%2E/secret.txt",
    "/portal/%2e%2e%2fsecret.txt",
    "/portal/%252e%252e%252fsecret.txt",
    "/portal/%25252e%25252e%25252fsecret.txt",
    "/portal/%5c..%5csecret.txt",
    "/portal/assets/%2e%2e%2f%2e%2e%2fsecret.txt",
    "/portal/%2e%2e%5c%2e%2e%5cinternal.json",
    "/portal/%2eenv",
    "/portal/%252eenv",
    "/portal/C%3a%5cWindows%5cwin.ini",
    "/portal/C%253a%255cWindows",
    "/portal/index.html%00.js",
    "/portal/%2f..%2fsecret.txt",
]


@pytest.mark.parametrize("bad", _ENCODED_BAD)
def test_encoded_traversal_rejected_without_fallback(dist: Path, bad: str) -> None:
    h = serve(bad)
    assert h.status == 404, bad
    assert b"portal-index" not in h.body, bad          # 不回退 index
    assert b"TOPSECRET" not in h.body and b"SECRET=1" not in h.body and b"INTERNALTOKEN" not in h.body


def test_normal_percent_encoding_still_served(dist: Path) -> None:
    """正常编码不误伤：%20 解码一次后按真实文件名找；找不到走 SPA 回退 200。"""
    (dist / "assets" / "my file.js").write_text("spaced", encoding="utf-8")
    h = serve("/portal/assets/my%20file.js")
    assert h.status == 200 and h.body == b"spaced"
    for path in ("/portal/review/AC%201", "/portal/%E4%B8%AD%E6%96%87", "/portal/assets/app.js?v=1"):
        h = serve(path)
        assert h.status == 200, path


def test_only_reads_inside_dist(dist: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """对一批正常 + 恶意路径，serve_static 实际读取的文件全部位于 dist 内。"""
    real_read = Path.read_bytes
    seen: list[Path] = []

    def spy(self: Path) -> bytes:
        seen.append(self.resolve())
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", spy)
    for path in ("/portal/", "/portal/assets/app.js", "/portal/x/y", "/portal/../secret.txt",
                 "/portal/assets/../../secret.txt", "/portal/.env", "/portal/..%2f..%2finternal.json",
                 *_ENCODED_BAD):
        serve(path)
    root = dist.resolve()
    assert seen, "至少应读取 index.html"
    for p in seen:
        assert p == root or root in p.parents, p
        assert not p.name.startswith(".")


def test_frontend_lifecycle_projection_four_customer_steps() -> None:
    """TASK-089 / D-043：Portal 交付阶段条只消费 lifecycle.customer_steps / customer_index（客户四步）；
    旧七段 STAGES 数组与展示已移除；types.ts 有 LifecycleProjection 且 EngagementView 带 lifecycle。
    修复前：App.tsx 内嵌七段 STAGES 数组按 view.engagement.stage 找下标 → 红。"""
    src = _sources()
    app = _strip_comments(src["App.tsx"])
    types = _strip_comments(src["types.ts"])
    assert "interface LifecycleStep" in types and "interface LifecycleProjection" in types
    m = re.search(r"export interface EngagementView \{(.*?)\n\}", types, re.S)
    assert m and re.search(r"^\s*lifecycle: LifecycleProjection$", m.group(1), re.M)
    for needle in ("view.lifecycle?.customer_steps", "view.lifecycle?.customer_index",
                   "steps.map(", "customer_steps", "customer_index"):
        assert needle in app, needle
    assert "const STAGES" not in app
    # 旧七段作为阶段 UI 数组不再出现
    assert not re.search(r"'draft'\s*,\s*'discovery'", app)
    for legacy_label in ("草拟", "调研", "构建", "运营"):
        assert legacy_label not in app, legacy_label
    # 旧七段 key 不作为阶段字面量出现（go_live 仍合法出现在 approvals['go_live'] 键路径）
    for legacy_key in ("draft", "discovery", "design", "build", "prove", "operate"):
        assert not re.search(rf"'{legacy_key}'", app), legacy_key
    assert not re.search(r"(?<!\[)='go_live'|'go_live'\s*:", app)
    assert not re.search(r"\{\s*key:\s*'go_live'", app)


# ---------------------------------------------------------------- 前端源码静态扫描

def _strip_comments(text: str) -> str:
    """去掉 /* */ 块注释与行首/空白后的 // 行注释（注释里写“禁止 xxx”不算使用）。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def _sources() -> dict[str, str]:
    files = {p.name: p.read_text(encoding="utf-8") for p in PORTAL_SRC.glob("*") if p.is_file()}
    if not files:
        pytest.skip("fde-portal/src 不存在")
    return files


def _ts_function(code: str, name: str) -> tuple[str, str]:
    """从 TS 源码里取 `export function <name>(参数) ... { 函数体 }`，返回 (参数, 函数体)；找不到则失败。"""
    m = re.search(rf"export function {name}\((.*?)\)[^{{]*\{{(.*?)\n\}}", code, re.S)
    assert m, f"api.ts 缺少 export function {name}"
    return m.group(1), m.group(2)


def test_frontend_has_no_external_urls_or_leaky_storage() -> None:
    for name, raw in _sources().items():
        assert not re.search(r"https?://", raw), f"{name} 含外链 URL"     # 原文（含注释）也不许有
        code = _strip_comments(raw)
        assert "localStorage" not in code, f"{name} 使用了 localStorage"
        assert not re.search(r"console\.(log|info|debug|warn|error)", code), f"{name} 写 console"
        assert "@import" not in code, f"{name} 引入外部样式"
    index = (REPO_ROOT / "fde-portal" / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"https?://", index)


def test_frontend_uses_portal_api_only() -> None:
    src = _sources()
    api = src["api.ts"]
    assert "const API_BASE = '/api/portal'" in api
    all_code = "".join(_strip_comments(t) for t in src.values())
    assert "X-Console-Token" not in all_code          # 不碰内部 token
    for path in ("/auth/redeem", "/session", "/engagement", "/approvals/ac", "/change-requests",
                 "/decide", "/uploads", "/auth/logout"):
        assert path in api, path
    assert "credentials: 'same-origin'" in api
    assert "X-Portal-CSRF" in api and "sessionStorage" in api and "'portal_csrf'" in api


def test_frontend_four_pages_present() -> None:
    """v4.5.1：门户已拆分懒加载路由子页（portalRoutePages.tsx）与独立登录页（PortalAuthGate.tsx），
    按语义校验四个核心路由、邀请失效引导与地址栏 token 清理，严禁靠 App.tsx 注释藏旧字面量凑绿。"""
    src = _sources()
    app = _strip_comments(src["App.tsx"])
    all_code = "\n".join(_strip_comments(v) for v in src.values())
    for route_key in ("'overview'", "'requirements'", "'evidence'", "'requests'"):
        assert route_key in app, route_key
    assert "PortalAuthGate" in app
    assert "邀请链接" in all_code
    assert "OTP 通道未配置" in all_code
    assert "replaceState" in app       # token 兑换后从地址栏移除


def test_frontend_submits_snapshot_sha() -> None:
    """TASK-069 §3.1-7：decideAc / requestGoLiveOtp / decideGoLive 的请求体都带 snapshot_sha256；
    App 与懒加载路由页把 EngagementView 顶层 snapshot_sha256 传给 decideAc；TASK-113 起 Go-Live OTP 入口由 view.smtp_ready 驱动。"""
    src = _sources()
    api = _strip_comments(src["api.ts"])
    app = _strip_comments(src["App.tsx"])
    all_code = "\n".join(_strip_comments(v) for v in src.values())
    types = _strip_comments(src["types.ts"])

    params, body = _ts_function(api, "decideAc")
    assert "snapshotSha" in params
    assert "'/approvals/ac'" in body and "snapshot_sha256: snapshotSha" in body
    for name, path in (("requestGoLiveOtp", "/otp/go-live"), ("decideGoLive", "/approvals/go-live")):
        params, body = _ts_function(api, name)
        assert "snapshotSha" in params, name
        assert f"'{path}'" in body, name
        assert "snapshot_sha256: snapshotSha" in body, name

    # EngagementView 顶层带 snapshot_sha256
    m = re.search(r"export interface EngagementView \{(.*?)\n\}", types, re.S)
    assert m and re.search(r"^\s*snapshot_sha256: string$", m.group(1), re.M)
    # 路由页：AcRow 取顶层 SHA 并在 decideAc 调用中传入（不是 go_live 的历史 SHA）
    assert "snapshotSha={view.snapshot_sha256}" in all_code
    assert re.search(r"api\.decideAc\(acId, snapshotSha,", all_code)
    assert not re.search(r"api\.decide\w*\([^)]*go_live\.snapshot_sha256", all_code)
    assert not re.search(r"api\.decide\w*\([^)]*gl\.snapshot_sha256", all_code)
    # TASK-113：不再有 OTP_CHANNEL_READY=false 硬编码开关；改由后端 view.smtp_ready 驱动
    assert "OTP_CHANNEL_READY" not in all_code
    assert "view.smtp_ready" in all_code


def test_frontend_logout_clears_csrf_only_after_server_confirms() -> None:
    """TASK-075 §D-10/11：api.logout 只有请求成功（服务端 200）后才 clearCsrf，不在 finally 里清；
    App 的 onLogout 不再吞错后无条件进入 logged_out，失败时 Portal 展示真实错误。
    修复前：logout() 用 try/finally 清 CSRF、App catch {} 后 setBoot(logged_out) → 红。"""
    src = _sources()
    api = _strip_comments(src["api.ts"])
    app = _strip_comments(src["App.tsx"])

    m = re.search(r"export async function logout\(\)[^{]*\{(.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 export async function logout"
    body = m.group(1)
    assert "finally" not in body and "catch" not in body
    req, clear = body.find("await request"), body.find("clearCsrf()")
    assert 0 <= req < clear, "clearCsrf 必须在 await request 成功之后"

    m = re.search(r"const onLogout = useCallback\(async \(\) => \{(.*?)\n  \}, \[\]\)", app, re.S)
    assert m, "App.tsx 缺少 onLogout"
    block = m.group(1)
    assert "catch" not in block
    call, done = block.find("await api.logout()"), block.find("'logged_out'")
    assert 0 <= call < done, "只有 api.logout() resolve 后才能进入 logged_out"
    assert "onLogout: () => Promise<void>" in app
    assert "setLogoutError(errorText(err))" in app


def test_frontend_csrf_failed_recovers_once_via_session() -> None:
    """TASK-079 §D：request() 对 403 csrf_failed 的非 GET 请求调一次 GET /session 取新 token，
    并且只重试一次（csrfRetried 防循环）；redeem（csrf:false）不触发；不引入 localStorage / console / 外链。
    修复前：request() 对 csrf_failed 直接抛错、无 /session 恢复、无重试标记 → 红。"""
    raw = _sources()["api.ts"]
    api = _strip_comments(raw)
    m = re.search(r"async function recoverCsrf\(\)[^{]*\{(.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 recoverCsrf"
    rec = m.group(1)
    assert "request<" in rec and "'GET', '/session'" in rec and "setCsrf(token)" in rec
    assert "catch" in rec and "return ''" in rec                   # 失败 ⇒ 放弃（调用方抛原错误）

    m = re.search(r"async function request<T>\((.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 request<T>"
    body = m.group(1)
    assert "'csrf_failed'" in body and "res.status === 403" in body
    assert "method !== 'GET'" in body and "opts.csrf !== false" in body
    assert "!opts.csrfRetried" in body                             # 已重试过 ⇒ 不再重试
    assert "csrfRetried: true" in body                             # 重试时打标记（只重试一次）
    assert body.count("recoverCsrf()") == 1
    assert body.count("return request<T>(") == 1
    # 恢复逻辑只在 csrf_failed 分支：401 / 5xx / 网络错误不重试
    assert "network_error" in body and body.index("recoverCsrf()") > body.index("'csrf_failed'")
    # redeem 仍不带 CSRF（不会触发恢复）；logout 仍在成功后才清 CSRF
    assert re.search(r"'/auth/redeem', \{ token \}, \{ csrf: false \}", api)
    for name, code in _sources().items():
        stripped = _strip_comments(code)
        assert "localStorage" not in stripped, name
        assert not re.search(r"console\.(log|info|debug|warn|error)", stripped), name
        assert not re.search(r"https?://", code), name


def test_frontend_get_session_adopts_rotated_csrf() -> None:
    """TASK-075 §D-10：getSession 读取响应里的 csrf_token 并 setCsrf（CSRF 丢失后可恢复）。"""
    api = _strip_comments(_sources()["api.ts"])
    m = re.search(r"export async function getSession\(\)[^{]*\{(.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 export async function getSession"
    assert "'/session'" in m.group(1) and "setCsrf(res.csrf_token)" in m.group(1)


def test_frontend_active_session_and_recover_verifies_identity_before_token() -> None:
    """TASK-080 §B-5：api.ts 保存页面绑定的 activeSession（仅模块内存）；
    redeem / getSession 成功后写入；recoverCsrf 在 setCsrf / 返回 token 之前比较 session_id 与
    engagement_id，不一致清 CSRF、抛 session_changed 且不返回 token。
    修复前：recoverCsrf 只取 csrf_token，直接 setCsrf 并返回，不核身份 → 红。"""
    raw = _sources()["api.ts"]
    api = _strip_comments(raw)
    # 模块内存变量（不是 localStorage / console）
    assert re.search(r"let activeSession: SessionView \| null = null", api)
    assert "localStorage" not in api and not re.search(r"console\.(log|info|debug|warn|error)", api)

    m = re.search(r"export async function redeem\([^{]*\{(.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 export async function redeem"
    assert "activeSession = res.session" in m.group(1)

    m = re.search(r"export async function getSession\(\)[^{]*\{(.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 export async function getSession"
    assert "activeSession = res.session" in m.group(1)

    m = re.search(r"async function recoverCsrf\(\)[^{]*\{(.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 recoverCsrf"
    rec = m.group(1)
    # 必须先核对身份：比较 session_id 与 engagement_id（还有 email / role）
    assert "session_id" in rec and "engagement_id" in rec
    assert "current.session_id === activeSession.session_id" in rec
    assert "current.engagement_id === activeSession.engagement_id" in rec
    # 不一致分支：clearCsrf + 抛 session_changed，分支内不 setCsrf、不返回 token
    mb = re.search(r"if \(!sameIdentity\) \{(.*?)\n  \}", rec, re.S)
    assert mb, "recoverCsrf 缺少 !sameIdentity 分支"
    branch = mb.group(1)
    assert "clearCsrf()" in branch
    assert "throw new PortalApiError(401, 'session_changed'" in branch
    assert "setCsrf" not in branch and "return token" not in branch
    # 核对在 setCsrf(token) 之前；setCsrf/返回 token 在其中且仅在其中
    idx_if = rec.index("if (!sameIdentity)")
    idx_set = rec.index("setCsrf(token)")
    idx_ret = rec.index("return token")
    assert 0 <= idx_if < idx_set < idx_ret


def test_frontend_request_injects_expected_engagement_id_for_writes() -> None:
    """TASK-080 §B-5：request() 对非 GET 写请求体注入 activeSession.engagement_id（浅拷贝不改原对象），
    csrf:false（redeem）不注入；body 已显式带 engagement_id 时不改（交给服务端 403）。
    修复前：request() 原样 JSON.stringify(body)，写请求不带 engagement_id → 红。"""
    api = _strip_comments(_sources()["api.ts"])
    m = re.search(r"function withExpectedEngagement\((.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 withExpectedEngagement"
    helper = m.group(1)
    assert "opts.csrf === false" in helper
    assert "engagement_id: activeSession.engagement_id" in helper
    assert "hasOwnProperty.call(body, 'engagement_id')" in helper      # 已显式带 ⇒ 不改
    assert "{ ...(body as Record<string, unknown>), engagement_id" in helper  # 浅拷贝

    m = re.search(r"async function request<T>\((.*?)\n\}", api, re.S)
    assert m, "api.ts 缺少 request<T>"
    body = m.group(1)
    assert "method !== 'GET' ? withExpectedEngagement(body, opts) : body" in body
    assert "JSON.stringify(outgoing)" in body
    # 重试沿用同一已附加预期归属的 outgoing（不重新注入、不改原文）
    assert "return request<T>(method, path, outgoing, { ...opts, csrfRetried: true })" in body
    # redeem 仍是 csrf:false，不注入 engagement_id
    assert re.search(r"'/auth/redeem', \{ token \}, \{ csrf: false \}", api)
