"""TASK-114：FDE 重型管理台（前端）静态守护。

只读源码（去注释后再扫），核对：
1. api.ts：新增 6 个管理 API（preview/publish/listInvites/issueInvite/revokeInvite/
   setEvidenceVisibility）均走 `requestJson`（带 X-Console-Token + 401 prompt 原逻辑），
   POST 带 JSON body/Content-Type；token 仍只存既有 `bandi.console.token`。
2. App.tsx：View 含 `admin`（保留 list/overview/ard/evidence + 原门禁页），rail 有“管理”项，
   旧 `LOCAL / READ-ONLY` 标注已改（不能误导有写操作）；AdminView 的 release 发布按钮
   必须有 `window.confirm` 且**不在 mount/useEffect 中自动调用 publishRelease**；
   邀请一次性链接只经 `issued` 组件状态渲染到只读 textarea，不写 localStorage /
   sessionStorage / document.cookie / console / URL；列表/切页清空；证据可见性提示
   “需到 Release 显式发布”、失效证据禁用；无 innerHTML / dangerouslySetInnerHTML。
3. types.ts：管理类型齐全且与内核 JSON 字段一致（ReleasePreview / InviteMeta /
   InviteIssueResponse / UpdateEvidenceResponse / EvidenceVisibility）。
4. 文档/构建：dist 被 fde-ui/.gitignore 忽略（构建产物不入库）。

参照 `tests/unit/test_fde_gates_ui.py`：静态读文件，不重复跑业务测试。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

UI_DIR = REPO_ROOT / "fde-ui"
UI_SRC = UI_DIR / "src"
TYPES_TS = UI_SRC / "types.ts"
API_TS = UI_SRC / "api.ts"
APP_TSX = UI_SRC / "App.tsx"
STYLES_CSS = UI_SRC / "styles.css"


def _strip_comments(text: str) -> str:
    """去掉 /* */ 块注释与行首/空白后的 // 行注释（注释里写“禁止 xxx”不算使用）。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def _types() -> str:
    return _strip_comments(TYPES_TS.read_text(encoding="utf-8"))


def _api() -> str:
    core = UI_SRC / "api" / "core.ts"
    parts = [API_TS] + ([core] if core.is_file() else [])
    return "\n".join(_strip_comments(p.read_text(encoding="utf-8")) for p in parts)


def _app() -> str:
    """去掉注释后的 FDE UI TSX 全量源码（覆盖 App.tsx、components/、views/，防止拆分漏审）。"""
    files = sorted(UI_SRC.rglob("*.tsx"))
    return "\n".join(_strip_comments(p.read_text(encoding="utf-8")) for p in files)


def _admin_block() -> str:
    """发布与签收（AdminView）及其拆分后的子模块全量源码，确保所有安全/只读/防自动发布守护全覆盖。"""
    parts = [
        UI_SRC / "views" / "AdminView.tsx",
        UI_SRC / "components" / "ReleasePanel.tsx",
        UI_SRC / "components" / "InvitationsPanel.tsx",
        UI_SRC / "components" / "EvidenceVisibilityPanel.tsx",
        UI_SRC / "components" / "ChangeRequestPanel.tsx",
        UI_SRC / "components" / "TemplateCatalogPanel.tsx",
    ]
    return "\n".join(_strip_comments(p.read_text(encoding="utf-8")) for p in parts)


# ================================================================ A. api.ts

def test_api_exports_six_admin_functions() -> None:
    api = _api()
    expected = {
        "previewRelease": "/portal/preview",
        "listInvites": "/invites",
        "publishRelease": "/portal/publish",
        "issueInvite": "/invites",
        "revokeInvite": "/revoke",
        "setEvidenceVisibility": "/visibility",
    }
    for fn, suffix in expected.items():
        assert f"export async function {fn}(" in api, fn
        block = api[api.index(f"export async function {fn}("):]
        nxt = block.find("export async function ", 1)
        body = block if nxt < 0 else block[:nxt]
        assert suffix in body, (fn, suffix)
    # 所有路径都拼 encodeURIComponent，不直接拼原始 id
    assert "encodeURIComponent(id)" in api
    assert "encodeURIComponent(inviteId)" in api
    assert "encodeURIComponent(evidenceId)" in api


def test_api_keeps_existing_token_prompt_contract() -> None:
    api = _api()
    # 原 TASK-083 契约不退化，并升级为自定义模态弹窗单例合并（替代浏览器原生 window.prompt）
    assert "const CONSOLE_TOKEN_KEY = 'bandi.console.token'" in api
    assert "window.localStorage.getItem(CONSOLE_TOKEN_KEY)" in api
    assert "headers['X-Console-Token'] = token" in api
    assert "window.prompt(" not in api
    assert "registerTokenPrompt" in api and "promptForConsoleToken(" in api
    assert "tokenPromptPromise" in api
    assert "throw new Error('401 Unauthorized')" in api
    assert "requestJson<T>(path, true)" in api
    assert "console.log" not in api and "console.error" not in api
    # 401 重试对 POST 也要带 method/body（不能把 POST 变 GET）
    assert "requestJson<T>(path, true, method, body)" in api


def test_api_post_uses_json_body() -> None:
    api = _api()
    assert "method === 'POST'" in api
    assert "headers['Content-Type'] = 'application/json'" in api
    assert "JSON.stringify(body ?? {})" in api
    # 错误提取：读 `{"error":{"code","message"}}`，安全展示
    assert "class ApiError" in api
    assert "errorFromResponse" in api
    assert "err.code" in api and "err.message" in api


def test_api_invite_issue_body_whitelist() -> None:
    """issueInvite 只发送白名单字段；ttl_hours 只在有限数字时发送。"""
    api = _api()
    start = api.index("export async function issueInvite(")
    end = api.index("export async function revokeInvite(")
    body = api[start:end]
    for key in ("email:", "name:", "role:", "approval_role:", "ttl_hours", "created_by",
                "portal_base_url"):
        assert key in body, key
    assert "Number.isFinite(input.ttl_hours)" in body
    # 不把返回的 invite_url 转存到任何 storage
    assert "localStorage" not in body and "sessionStorage" not in body


# ================================================================ B. types.ts

def test_types_declare_admin_shapes() -> None:
    types = _types()
    assert "export type EvidenceVisibility = 'client' | 'internal'" in types
    e = re.search(r"export interface Evidence \{(.*?)\n\}", types, re.S)
    assert e and "visibility?: EvidenceVisibility" in e.group(1)
    for name in ("PublishedRelease", "ReleasePreview", "PublishResponse", "InviteMeta",
                 "InvitesResponse", "InviteIssueInput", "InviteIssueResponse",
                 "UpdateEvidenceResponse"):
        assert f"export interface {name}" in types, name
    rp = re.search(r"export interface ReleasePreview \{(.*?)\n\}", types, re.S).group(1)
    for field in ("published: PublishedRelease | null", "candidate_sha256: string",
                  "changed: boolean", "candidate:", "publish_blockers: string[]"):
        assert field in rp, field
    meta = re.search(r"export interface InviteMeta \{(.*?)\n\}", types, re.S).group(1)
    for field in ("invite_id: string", "engagement_id: string", "email: string", "name: string",
                  "role:", "approval_role:", "created_at: string", "expires_at: string",
                  "used_at: string", "revoked_at: string", "created_by: string"):
        assert field in meta, field
    # InviteMeta 里绝不能出现 token 字段
    assert "token" not in meta.lower()
    assert "invite_url" not in meta
    # 一次性 invite_url 只在 InviteIssueResponse 扩展里
    iir = re.search(r"export interface InviteIssueResponse extends InviteMeta \{(.*?)\n\}",
                    types, re.S)
    assert iir and "invite_url: string" in iir.group(1)


# ================================================================ C. App.tsx

def test_app_keeps_old_views_and_adds_admin_view() -> None:
    app = _app()
    assert "export type ViewKey = 'inbox' | 'list' | 'governance' | 'overview' | 'ard' | 'evidence' | 'admin'" in app
    assert "admin: { index: '04', title: '发布与签收'" in app
    assert "if (view === 'ard' || view === 'evidence' || view === 'admin') return { view, id }" in app
    # rail 有「发布与签收」与独立「全局治理」入口（带稳定 data-testid）
    assert 'data-testid="nav-admin"' in app and ">发布与签收</b>" in app
    assert 'data-testid="nav-governance"' in app and ">全局治理</b>" in app
    # 既有只读门禁页保留
    assert "const EMPTY_GATES: Gates = { discovery: null, capability: null, handover: null }" in app
    assert "if (gate.status === 'ready' && gate.ready === true) return 'ready'" in app
    assert "detail.gates ?? EMPTY_GATES" in app
    assert app.count("<GateRow ") == 3
    # 旧只读标注不得残留（已有写操作，避免误导）
    assert "LOCAL / READ-ONLY" not in app
    assert "TOKEN-GATED" in app


def test_app_imports_admin_api() -> None:
    app = _app()
    for fn in ("previewRelease", "publishRelease", "listInvites", "issueInvite", "revokeInvite",
               "setEvidenceVisibility", "ApiError"):
        assert fn in app, fn
    # 管理视图挂到当前选中 engagement，并以 engagement_id 作 key（切换项目即重挂清空一次性链接）
    assert "key={current.engagement_id}" in app


def test_admin_view_mount_is_read_only_never_auto_publishes() -> None:
    admin_view = _strip_comments((UI_SRC / "views" / "AdminView.tsx").read_text(encoding="utf-8"))
    release_panel = _strip_comments((UI_SRC / "components" / "ReleasePanel.tsx").read_text(encoding="utf-8"))
    admin = _admin_block()
    # mount 只加载 preview + invites + crs
    eff = re.search(r"useEffect\(\(\) => \{(.*?)\}, \[engagementId\]\)", admin_view, re.S)
    assert eff, "AdminView 缺少 [engagementId] useEffect"
    eff_body = eff.group(1)
    assert "loadPreview()" in eff_body and "loadInvites()" in eff_body and "loadCrs()" in eff_body
    assert "publishRelease" not in eff_body
    assert "issueInvite" not in eff_body
    assert "setEvidenceVisibility" not in eff_body
    # 整个发布管理模块里 publishRelease 只在 onPublish 里调用一次
    assert admin.count("publishRelease(") == 1
    assert "const onPublish = () => {" in release_panel
    # onPublish 必须经原生 <dialog> confirmAction 确认（彻底替代 window.confirm）
    on_publish = release_panel[release_panel.index("const onPublish = () => {"):release_panel.index("return (")]
    assert "confirmAction(" in on_publish and "window.confirm(" not in on_publish
    assert "ActionConfirmModal" in release_panel
    # 发布按钮是显式 onClick={onPublish}，preview 未就绪（null）或存在 blocker 时均禁用
    assert "onClick={onPublish}" in release_panel
    assert "preview === null || blockers.length > 0" in release_panel
    # 没有 useEffect 自动调用 onPublish
    assert "onPublish()" not in release_panel[release_panel.index("return ("):]


def test_admin_invite_link_only_in_component_memory() -> None:
    admin_view = _strip_comments((UI_SRC / "views" / "AdminView.tsx").read_text(encoding="utf-8"))
    inv_panel = _strip_comments((UI_SRC / "components" / "InvitationsPanel.tsx").read_text(encoding="utf-8"))
    admin = _admin_block()
    app = _app()
    # invite_url 在发布与签收模块里只出现一次：只读 textarea 的 value
    assert admin.count("invite_url") == 1
    assert "value={issued.invite_url}" in inv_panel
    assert "<textarea readOnly" in inv_panel
    # 一次性提示文案
    assert "只显示一次" in inv_panel
    assert "不要写入仓库/日志/聊天" in inv_panel
    # 不持久化、不进 console、不进 URL
    for banned in ("localStorage.", "sessionStorage", "document.cookie", "console.log(",
                   "console.error(", "JSON.stringify(issued", "window.location", "history.",
                   "indexedDB", "navigator.sendBeacon"):
        assert banned not in admin, banned
    # 整个 App.tsx 与所有视图组件不碰 storage（token 只在 api.ts 走既有 key）
    assert "localStorage." not in app and "sessionStorage" not in app and "document.cookie" not in app
    # 列表刷新/切走后清空：clearIssued 默认 true，刷新按钮显式传 true；签发成功后传 false
    assert "const loadInvites = (clearIssued = true) => {" in admin_view
    assert "if (clearIssued) setIssued(null)" in admin_view
    assert "onReloadInvites(true)" in inv_panel
    assert "onReloadInvites(false)" in inv_panel
    # 签发前清空旧链接；签发中防重复
    assert "if (issueBusy) return" in inv_panel
    assert "disabled={issueBusy}" in inv_panel
    assert "onSetIssued(null)" in inv_panel
    # 提交不调用 window.open / location 跳转（链接由人工发送）
    assert "window.open" not in admin


def test_admin_invite_revoke_requires_confirm() -> None:
    inv_panel = _strip_comments((UI_SRC / "components" / "InvitationsPanel.tsx").read_text(encoding="utf-8"))
    on_revoke = inv_panel[inv_panel.index("const onRevoke = (inviteId: string) => {"):inv_panel.index("return (")]
    assert "confirmAction(" in on_revoke and "window.confirm(" not in on_revoke
    assert "revokeInvite(engagementId, inviteId)" in on_revoke
    assert "if (revokeBusy) return" in on_revoke
    assert "onReloadInvites(true)" in on_revoke
    # 已撤销/已使用不显示可撤：canRevoke 由 !revoked_at && !used_at 决定
    assert "const canRevoke = !row.revoked_at && !row.used_at" in inv_panel
    assert "disabled={!canRevoke || revokeBusy === row.invite_id}" in inv_panel
    # 状态派生
    app = _app()
    assert "inviteState(row)" in inv_panel
    assert "已撤销" in app and "已使用" in app and "已过期" in app and "未使用" in app


def test_admin_evidence_visibility_never_auto_publishes_and_has_hint() -> None:
    ev_panel = _strip_comments((UI_SRC / "components" / "EvidenceVisibilityPanel.tsx").read_text(encoding="utf-8"))
    assert "需到发布面板显式发布才会进入客户门户当前版本" in ev_panel
    assert "本操作不会自动发布" in ev_panel
    on_vis = ev_panel[ev_panel.index("const onSetVisibility"):ev_panel.index("return (")]
    assert "setEvidenceVisibility(engagementId, evidenceId, visibility)" in on_vis
    assert "publishRelease" not in on_vis
    assert "onReloadPreview()" in on_vis and "onChanged()" in on_vis
    assert "visibility === 'client'" in on_vis and "confirmAction(" in on_vis
    # 失效证据禁切 + 已处于该值禁用
    assert "disabled={invalid || busy || vis === 'internal'}" in ev_panel
    assert "disabled={invalid || busy || vis === 'client'}" in ev_panel
    assert "const invalid = Boolean(item.invalidated_by)" in ev_panel
    assert "const vis = item.visibility ?? 'internal'" in ev_panel
    # 两个切换按钮
    assert "onSetVisibility(item.evidence_id, 'internal')" in ev_panel
    assert "onSetVisibility(item.evidence_id, 'client')" in ev_panel


def test_admin_error_display_is_safe_code_and_message() -> None:
    app = _app()
    admin = _admin_block()
    # errorText 只读 ApiError 的 code/message，不把 raw 响应体塞进 UI
    assert "function errorText(" in app
    assert "cause instanceof ApiError" in app
    assert "${cause.code}: ${cause.message}" in app
    # 各处错误展示走 errorText
    for state in ("previewErr", "publishErr", "issueErr", "revokeErr", "invitesErr", "evidenceErr"):
        assert state in admin, state
    assert "errorText(cause)" in admin
    # 没有 dangerouslySetInnerHTML / innerHTML（防 raw invite_url 注入）
    assert "dangerouslySetInnerHTML" not in app
    assert "innerHTML" not in app
    # 没有把 raw 响应体/错误对象直接 stringify 进 UI
    assert "String(cause)" not in admin
    assert "JSON.stringify(cause" not in admin


def test_admin_ui_copy_says_internal_console_only() -> None:
    admin = _admin_block()
    assert "仅内部工作台" in admin
    assert "预览只读" in admin
    assert "发布必须显式点击并确认" in admin


# ================================================================ D. styles.css / build hygiene

def test_styles_define_admin_classes_and_narrow_layout() -> None:
    css = STYLES_CSS.read_text(encoding="utf-8")
    for cls in (".admin-grid", ".admin-btn", ".admin-form", ".admin-error", ".admin-ok",
                ".admin-once", ".admin-row", ".admin-table", ".admin-blockers"):
        assert cls in css, cls
    assert ".admin-grid { grid-template-columns: 1fr; }" in css  # 窄屏单列
    assert ".admin-row { flex-direction: column; align-items: stretch; }" in css


# ================================================================ E. TASK-115：Change Request 管理面板

def test_task115_api_functions_and_paths() -> None:
    api = _api()
    expected = {
        "listChangeRequests": "/change-requests",
        "assessChangeRequest": "/assess",
        "emergencyLeadChangeRequest": "/emergency-lead",
        "recordChangeRequestPostReview": "/post-review",
    }
    for fn, suffix in expected.items():
        assert f"export async function {fn}(" in api, fn
        block = api[api.index(f"export async function {fn}("):]
        nxt = block.find("export async function ", 1)
        body = block if nxt < 0 else block[:nxt]
        assert suffix in body, (fn, suffix)
    # 列表走 GET（getJson），三个动作走 POST（postJson）
    lst = api[api.index("export async function listChangeRequests("):]
    lst = lst[: lst.find("export async function ", 1) if lst.find("export async function ", 1) > 0 else len(lst)]
    assert "getJson<ChangeRequestsResponse>" in lst
    for fn in ("assessChangeRequest", "emergencyLeadChangeRequest", "recordChangeRequestPostReview"):
        block = api[api.index(f"export async function {fn}("):]
        nxt = block.find("export async function ", 1)
        assert "postJson<ChangeRequestResponse>" in (block if nxt < 0 else block[:nxt]), fn
    assert "encodeURIComponent(crId)" in api


def test_task115_api_never_sends_actor_role() -> None:
    api = _api()
    start = api.index("export async function assessChangeRequest(")
    section = api[start:]
    assert "actor_role" not in section, "CR action 请求体不得传 actor_role"
    # 只用服务端支持字段
    for key in ("risk_tier:", "impact_analysis:", "catalog_ref", "catalog_version",
                "decision:", "comment", "summary:", "evidence_refs:"):
        assert key in section, key
    # evidence_refs 直接传 string[]（不 JSON.stringify 成字符串）
    assert "evidence_refs: input.evidence_refs" in section


def test_task115_types_declare_cr_shapes() -> None:
    types = _types()
    for name in ("ChangeRequest", "ChangeRequestsResponse", "ChangeRequestApproval",
                 "ChangeRequestPostReview", "AssessChangeRequestInput", "EmergencyLeadInput",
                 "PostReviewInput", "ChangeRequestResponse"):
        assert f"export interface {name}" in types, name
    assert "export type AssessRiskTier = 'standard' | 'normal' | 'high' | 'emergency'" in types
    cr = re.search(r"export interface ChangeRequest \{(.*?)\n\}", types, re.S).group(1)
    for field in ("cr_id: string", "engagement_id: string", "title: string", "description: string",
                  "status:", "risk_tier:", "impact_analysis: string", "assessed_by: string",
                  "approvals: ChangeRequestApproval[]", "catalog_ref: string",
                  "catalog_version: string", "post_review_due_at: string",
                  "post_review: ChangeRequestPostReview"):
        assert field in cr, field
    resp = re.search(r"export interface ChangeRequestsResponse \{(.*?)\n\}", types, re.S).group(1)
    assert "engagement_id: string" in resp and "change_requests: ChangeRequest[]" in resp


def test_task115_app_imports_and_panel_copy() -> None:
    app = _app()
    admin_view = _strip_comments((UI_SRC / "views" / "AdminView.tsx").read_text(encoding="utf-8"))
    cr_panel = _strip_comments((UI_SRC / "components" / "ChangeRequestPanel.tsx").read_text(encoding="utf-8"))
    for fn in ("listChangeRequests", "assessChangeRequest", "emergencyLeadChangeRequest",
               "recordChangeRequestPostReview"):
        assert fn in app, fn
    # 面板标题与加载（data-testid 稳定锚点）
    assert 'data-testid="panel-change-requests"' in cr_panel
    assert "变更单治理（CR）" in cr_panel
    assert "loadCrs()" in admin_view
    assert "useEffect(() => {\n    loadPreview()\n    loadInvites()\n    loadCrs()" in admin_view
    # 权限/语义文案：FDE 评估不自动批准客户、Lead 首签仅 emergency、复盘不替代客户审批
    assert "FDE 评估不自动批准客户 CR" in cr_panel
    assert "FDE Lead 首签仅对 emergency 档" in cr_panel
    assert "紧急复盘为紧急变更批准后的内部记录，不替代客户审批" in cr_panel
    assert "仅内部工作台" in cr_panel
    # CR 操作区不提供客户身份选项（不允许选择 client 身份代签）
    cr_ops = cr_panel[cr_panel.index("admin-cr__ops"):]
    for banned in ("client_approver", "client_reviewer", "client"):
        assert banned not in cr_ops, banned
    assert "不允许选择客户身份" in cr_ops


def test_task115_actions_require_confirm_for_lead_and_are_not_auto() -> None:
    admin_view = _strip_comments((UI_SRC / "views" / "AdminView.tsx").read_text(encoding="utf-8"))
    cr_panel = _strip_comments((UI_SRC / "components" / "ChangeRequestPanel.tsx").read_text(encoding="utf-8"))
    # 三类动作不自动触发（useEffect 只加载列表）
    eff = re.search(r"useEffect\(\(\) => \{(.*?)\}, \[engagementId\]\)", admin_view, re.S).group(1)
    for fn in ("assessChangeRequest", "emergencyLeadChangeRequest", "recordChangeRequestPostReview"):
        assert fn not in eff, fn
        assert cr_panel.count(fn + "(") == 1, fn
    # Lead 首签必须经 confirmAction 弹窗确认，并明确 FDE Lead 身份
    lead = cr_panel[cr_panel.index("const onEmergencyLead = (event: React.FormEvent) => {"):cr_panel.index("const onPostReview")]
    assert "confirmAction(" in lead and "window.confirm(" not in lead
    assert "FDE Lead 身份" in lead and "不代表客户决定" in lead
    assert "emergencyLeadChangeRequest(engagementId, selectedCr.cr_id" in lead
    # 评估/复盘/首签均防重复提交
    for busy in ("assessBusy", "leadBusy", "reviewBusy"):
        assert f"if (!selectedCr || {busy}) return" in cr_panel, busy
    assert "disabled={assessBusy || selectedCr.status !== 'requested'}" in cr_panel
    assert "disabled={leadBusy || !leadCanSubmit}" in cr_panel
    assert "disabled={reviewBusy || !reviewCanSubmit}" in cr_panel


def test_task115_error_display_and_refs_parsing() -> None:
    admin_view = _strip_comments((UI_SRC / "views" / "AdminView.tsx").read_text(encoding="utf-8"))
    cr_panel = _strip_comments((UI_SRC / "components" / "ChangeRequestPanel.tsx").read_text(encoding="utf-8"))
    assert "crsErr" in admin_view and "setCrsErr(errorText(cause))" in admin_view
    for state in ("assessErr", "leadErr", "reviewErr"):
        assert state in cr_panel, state
    assert "setAssessErr(errorText(cause))" in cr_panel
    assert "setLeadErr(errorText(cause))" in cr_panel
    assert "setReviewErr(errorText(cause))" in cr_panel
    # evidence_refs 文本 -> string[]（过滤空值）
    assert "function parseEvidenceRefs(text: string): string[]" in _app()
    assert "parseEvidenceRefs(" in cr_panel
    assert "const refs = parseEvidenceRefs(reviewRefsText)" in cr_panel
    assert "evidence_refs: refs" in cr_panel
    # 失败不吞错、不自动重试：只在 catch 里 setErr
    assert ".catch((cause: unknown) => setAssessErr(errorText(cause)))" in cr_panel


def test_task115_cr_panel_does_not_touch_storage_or_url() -> None:
    cr_panel = _strip_comments((UI_SRC / "components" / "ChangeRequestPanel.tsx").read_text(encoding="utf-8"))
    for banned in ("localStorage.", "sessionStorage", "document.cookie", "console.log(",
                   "console.error(", "window.location", "history.", "indexedDB"):
        assert banned not in cr_panel, banned
    # token 仍只经 api.ts 既有 header/localStorage key
    api = _api()
    assert "headers['X-Console-Token'] = token" in api
    assert "bandi.console.token" in api
    # CR 面板不用 section.panel（保持三块 section.panel 结构稳定）
    assert 'className="panel admin-cr"' in cr_panel


def test_fde_ui_dist_is_gitignored() -> None:
    ignore = (UI_DIR / ".gitignore").read_text(encoding="utf-8")
    assert "dist" in ignore
    # 构建产物不入库
    import subprocess
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", "fde-ui/dist/index.html"],
        capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr


# ================================================================ F. TASK-117：TEMPLATES 面板（Template Catalog 只读）

def _tpl_block() -> str:
    """独立只读 TemplateCatalogPanel 组件源码。"""
    return _strip_comments((UI_SRC / "components" / "TemplateCatalogPanel.tsx").read_text(encoding="utf-8"))


def test_task117_api_templates_functions_are_read_only_get() -> None:
    api = _api()
    for fn in ("listTemplates", "getTemplate"):
        assert f"export async function {fn}(" in api, fn
    lst = api[api.index("export async function listTemplates("):api.index("export async function getTemplate(")]
    assert "/api/fde/templates" in lst and "getJson<TemplatesResponse>" in lst
    assert "URLSearchParams" in lst and "params.set('level'" in lst and "params.set('eligible_only'" in lst
    assert "postJson" not in lst
    det_all = api[api.index("export async function getTemplate("):]
    nxt_fn = det_all.find("export async function ", 1)
    det = det_all if nxt_fn < 0 else det_all[:nxt_fn]
    assert "getJson<TemplateDetailResponse>" in det
    assert "/api/fde/templates/${encodeURIComponent(templateId)}/${encodeURIComponent(version)}" in det
    assert "postJson" not in det
    # 401 走统一 token 弹窗契约（带 X-Console-Token 且单次并发合并，不写 console）
    assert "promptForConsoleToken(" in api and "headers['X-Console-Token'] = token" in api
    assert "console.log" not in api and "console.error" not in api


def test_task117_types_declare_template_shapes() -> None:
    types = _types()
    for name in ("TemplateCatalogItem", "TemplatesResponse", "TemplateFilters", "TemplateReport",
                 "TemplateDetailResponse"):
        assert f"export interface {name}" in types, name
    assert "export type TemplateLevel = 'pattern' | 'accelerator' | 'certified_solution'" in types
    item = re.search(r"export interface TemplateCatalogItem \{(.*?)\n\}", types, re.S).group(1)
    for field in ("template_id: string", "name: string", "level:", "owner: string", "version: string",
                  "eligible: boolean", "blocked_reasons: string[]", "successful_reuses: number",
                  "distinct_customers: string[]", "feedback_ref_count: number"):
        assert field in item, field
    det = re.search(r"export interface TemplateDetailResponse \{(.*?)\n\}", types, re.S).group(1)
    assert "template: Record<string, unknown>" in det and "report: TemplateReport" in det


def test_task117_app_panel_read_only_and_semantics() -> None:
    app = _app()
    panel = _tpl_block()
    for fn in ("listTemplates", "getTemplate"):
        assert fn in app, fn
    # 进入面板自动加载（只读），无写操作自动触发
    assert "loadTemplates()" in panel
    # 标题/只读说明/空状态/CLI 保存提示（纯只读 + data-testid）
    assert 'data-testid="panel-template-catalog"' in panel
    assert "复用模板目录" in panel
    assert "仅内部工作台" in panel
    assert "不等于人工认证或对外承诺" in panel
    assert "scripts/fde_templates.py save" in panel
    # 列表列：等级/版本/owner/eligible/blocked_reasons/复用统计
    for text in ("row.template_id", "row.name", "row.level", "row.version", "row.owner",
                 "row.eligible", "row.blocked_reasons", "row.successful_reuses",
                 "row.distinct_customers", "row.feedback_ref_count"):
        assert text in panel, text
    # eligible=false 不得显示成已认证/合格
    assert "契约评估合格（eligible=true）" in panel
    assert "未满足契约门禁（eligible=false）" in panel
    # 过滤：level / owner / customer / eligible_only（稳定 data-testid）
    for tid in ("tpl-filter-level", "tpl-filter-owner", "tpl-filter-customer", "tpl-filter-eligible"):
        assert f'data-testid="{tid}"' in panel, tid
    # 过滤调 API（listTemplates 带过滤）
    loader = panel[panel.index("const loadTemplates = () => {"):panel.index("const onViewTemplate")]
    for key in ("level: tplLevel", "owner: tplOwner", "customer: tplCustomer",
                "eligible_only: tplEligibleOnly"):
        assert key in loader, key
    assert "if (filters?.eligible_only) params.set('eligible_only', '1')" in _api()
    # 详情：安全 JSON（<pre> + JSON.stringify），无 dangerouslySetInnerHTML
    assert '<pre className="admin-tpl__json">{JSON.stringify(tplDetail.template, null, 2)}</pre>' in panel
    assert "dangerouslySetInnerHTML" not in app and ".innerHTML" not in app
    # 只读：无保存/认证/升级按钮，无 POST 调用
    cleaned = (
        panel.replace("不等于人工认证或对外承诺", "")
        .replace("认证方案（certified_solution）", "")
    )
    for banned in ("保存模板", "认证", "升级", "publishRelease", "postJson"):
        assert banned not in cleaned, banned
    assert "不提供任何写入或状态变更入口" in panel
    # 详情失败安全错误 + 不写 storage / log / URL
    assert "setTplDetailErr(errorText(cause))" in panel
    assert "setTemplatesErr(errorText(cause))" in panel
    for banned in ("localStorage.", "sessionStorage", "document.cookie", "console.log(",
                   "console.error(", "window.location", "history."):
        assert banned not in panel, banned


def test_task117_styles_define_template_classes() -> None:
    css = STYLES_CSS.read_text(encoding="utf-8")
    for cls in (".admin-tpl", ".admin-tpl__filters", ".admin-tpl__badge", ".admin-tpl__detail",
                ".admin-tpl__json"):
        assert cls in css, cls
