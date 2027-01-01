"""单文件零外链离线高管决策一页纸简报（v4.4 · 从 G:\\fde-workbench 拔雷移植并加固）。

安全与诚实底线：
1. **彻底拔雷**：剔除一切硬编码虚构 ROI（如 160h/月）与任何数据库明细行抽样；未提供实测收益数据时
   如实标示“待上线后 30/60/90 天运营复盘实测”；
2. **强制诚实环境披露（D-076 / D-079）**：醒目展示《自测未覆盖与环境诚实披露卡》，绝不隐瞒未验证维度；
   同时严防内部泄密——仅采集 `visibility == "client"` 证据的显式自由文本缺口，不把内部证据自由备注泄露给客户；
3. **纯标准库零外链防 XSS**：强注入 `default-src 'none'; style-src 'unsafe-inline'; img-src data:;` CSP、
   零 `<script>`、零内联事件、零外链（含 HTML 实体/CSS 反转义扫描）；
4. **整文档可离线验真**：对除 `<meta name="bandi-exec-brief-sha256">` 占位符外的**整份 HTML 文档**
   （含 `<head>` / `<title>` / `<style>` / CSP / `<body>` 及尾部）计算 64 位 SHA-256，修改文档任意 1 字节
   或删改 CSP/追加隐藏块均被 `verify_exec_brief_html` 判红，并支持外部 `expected_sha256` 可信锚点核验。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
from pathlib import Path
import re
from typing import Any, Mapping

from v2.portal import milestones as portal_milestones
from v2.portal import prototypes as portal_prototypes
from v2.portal import snapshots as portal_snapshots

from . import api as fde_api
from . import clause_registry as fde_clauses
from . import evidence_fidelity as fde_fidelity
from . import security_primitives, store

EXEC_BRIEF_SCHEMA_VERSION = "bandi-exec-brief-html/1.1"
EXEC_BRIEF_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:;"
_BODY_BEGIN = "<!-- BANDI-EXEC-BRIEF-BODY:BEGIN -->"
_BODY_END = "<!-- BANDI-EXEC-BRIEF-BODY:END -->"
_SHA_PLACEHOLDER = "0" * 64
_META_SHA_RE = re.compile(r'<meta\s+name="bandi-exec-brief-sha256"\s+content="([0-9a-f]{64})"\s*/?>')
_META_CSP_RE = re.compile(r'<meta\s+http-equiv="Content-Security-Policy"\s+content="([^"]*)"\s*/?>', re.IGNORECASE)
_META_REFRESH_RE = re.compile(r'http-equiv\s*=\s*["\']?\s*refresh\b', re.IGNORECASE)
_EXTERNAL_URL_RE = re.compile(r"(?:https?|wss?|ftp)://", re.IGNORECASE)
_EVENT_ATTR_RE = re.compile(r"\bon[a-z]{2,24}\s*=", re.IGNORECASE)

_DIM_ZH: dict[str, str] = {
    "no_valid_evidence": "尚无有效交付证据",
    "missing_full_scale": "未在全量生产镜像数据规模下实测（当前非 full_prod_mirror）",
    "missing_cold_browser": "未在清缓存真机浏览器冷开首屏验证（当前缺 cold_browser）",
    "missing_dep_lock": "未完成目标环境依赖锁版本一致性核对（dep_lock_verified=false）",
    "self_declared_only": "当前全部有效证据均为人工自述，尚无隔离运行器自动实证",
}


class ExecBriefError(ValueError):
    """离线高管决策简报生成或验真错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _esc(val: Any, *, max_len: int = 240) -> str:
    cleaned = security_primitives.scrub_text_pii_and_secrets(str(val if val is not None else "").strip(), max_len=max_len)
    cleaned = _EXTERNAL_URL_RE.sub("[URL_REDACTED]", cleaned)
    return html.escape(cleaned, quote=True)


def build_client_honesty_disclosure(evidence_items: list[Mapping[str, Any]]) -> dict[str, Any]:
    """生成客户脱敏版环境真伪诚实披露摘要（绝不泄露内部 evidence_id、宿主机路径或内部证据自由文本备注）。"""
    raw = fde_fidelity.summarize_fidelity_gaps(evidence_items)
    client_only_items = [
        e for e in evidence_items if isinstance(e, Mapping) and str(e.get("visibility") or "internal") == "client"
    ]
    client_raw = fde_fidelity.summarize_fidelity_gaps(client_only_items)
    missing = [str(x) for x in (raw.get("missing_dimensions") or [])]
    # 自由文本显式缺口仅采集客户可见证据，杜绝把 visibility=internal 的内部编号/备注带出给客户
    explicit = [str(x) for x in (client_raw.get("explicit_unverified_gaps") or [])]
    total_valid = int(raw.get("valid_evidence_count") or 0)
    client_valid = int(client_raw.get("valid_evidence_count") or 0)
    internal_valid = max(0, total_valid - client_valid)
    self_declared_dims = [str(x) for x in (raw.get("self_declared_dimensions") or [])]
    v_sources = [str(x) for x in (raw.get("verification_sources") or [])]
    if raw.get("honesty_banner_required", True):
        if self_declared_dims:
            honesty_stmt = (
                "本报告仅代表当前已入账测试事实；部分维度目前仅由团队人工自报、尚未经班底运行器或受信探针回执验真（暂不计入已验），"
                "请勿将其直接等同于运行器客观实证结论。"
            )
        else:
            honesty_stmt = (
                "本报告仅代表当前已入账测试事实；上方列出的未验证环境维度尚未在真实全量生产条件下完成实测，请勿将其等同于全量生产结论。"
            )
    else:
        honesty_stmt = "当前有效证据已覆盖全量镜像、冷开首屏、依赖锁核对与运行器/受信探针实证，且无未决显式缺口。"
    return {
        "schema_version": str(raw.get("schema_version") or "1.0"),
        "valid_evidence_count": total_valid,
        "client_valid_evidence_count": client_valid,
        "internal_valid_evidence_count": internal_valid,
        "runner_verified_count": int(raw.get("runner_verified_count") or 0),
        "demo_only_count": len(raw.get("demo_only_evidence_ids") or []),
        "self_declared_only": bool(raw.get("self_declared_only", False)),
        "self_declared_dimensions": self_declared_dims,
        "verification_sources": v_sources,
        "has_full_prod_mirror": bool(raw.get("has_full_prod_mirror", False)),
        "has_cold_browser": bool(raw.get("has_cold_browser", False)),
        "has_dep_lock_verified": bool(raw.get("has_dep_lock_verified", False)),
        "observed_data_scales": list(raw.get("observed_data_scales") or []),
        "observed_surfaces": list(raw.get("observed_surfaces") or []),
        "missing_dimensions": missing,
        "missing_labels_zh": [_DIM_ZH.get(d, d) for d in missing],
        "explicit_unverified_gaps": explicit,
        "honesty_banner_required": bool(raw.get("honesty_banner_required", True)),
        "honesty_statement": honesty_stmt,
    }


def render_exec_brief_html(
    data_dir: Path,
    engagement_id: str,
    *,
    measured_roi_summary: str = "",
) -> dict[str, Any]:
    """只读生成单文件零外链离线高管一页纸 HTML 简报与整文档 64 位 SHA-256。"""
    root = Path(data_dir)
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise ExecBriefError("invalid", str(exc)) from exc
    try:
        detail = fde_api.engagement_detail(root, eid)
    except (KeyError, ValueError) as exc:
        raise ExecBriefError("not_found", f"Engagement 不存在：{eid}") from exc

    eng = detail.get("engagement") if isinstance(detail.get("engagement"), Mapping) else {}
    ard = detail.get("ard") if isinstance(detail.get("ard"), Mapping) else None
    ev_items = list(detail.get("evidence") or [])
    readiness = detail.get("readiness") if isinstance(detail.get("readiness"), Mapping) else {}
    honesty = build_client_honesty_disclosure(ev_items)
    clauses = fde_clauses.portal_clause_registry_view(root, eid)
    milestones = portal_milestones.list_milestones_client_view(root, eid)

    snap_sha = ""
    try:
        snap_sha = portal_snapshots.current_snapshot_sha(root, eid)
    except (portal_snapshots.SnapshotError, ValueError, OSError):
        snap_sha = ""

    ac_list = list(ard.get("acceptance") or []) if isinstance(ard, Mapping) else []
    valid_client_evs = [
        e
        for e in ev_items
        if isinstance(e, Mapping)
        and str(e.get("visibility") or "internal") == "client"
        and not e.get("invalidated_by")
        and not e.get("stale_after_ard_revision")
    ]
    covered_acs = {
        str(ac)
        for e in valid_client_evs
        for ac in (e.get("ac_ids") or [])
        if str(ac).strip()
    }
    ac_total = len(ac_list)
    ac_covered = sum(1 for a in ac_list if str(a.get("ac_id") or "") in covered_acs)

    roi_text = (
        _esc(measured_roi_summary, max_len=160)
        if str(measured_roi_summary or "").strip()
        else "待上线后 30/60/90 天运营复盘实测（严禁虚构预估节省工时）"
    )

    missing_lis = "".join(f"<li>{_esc(lbl, max_len=200)}</li>" for lbl in honesty["missing_labels_zh"])
    gap_lis = "".join(f"<li>{_esc(g, max_len=200)}</li>" for g in honesty["explicit_unverified_gaps"])
    honesty_items_html = (
        f"<ul>{missing_lis}{gap_lis}</ul>"
        if (missing_lis or gap_lis)
        else "<p>当前已入账有效证据均已覆盖核心真实生产维度，无未决缺口。</p>"
    )

    clause_rows = []
    for c in clauses:
        acs = c.get("ac_ids") or []
        stale_acs = c.get("stale_ac_ids") or []
        done = sum(1 for a in acs if a in covered_acs)
        stale_note = f"（已失效待同步：{', '.join(stale_acs)}）" if stale_acs else ""
        clause_rows.append(
            "<tr>"
            f"<td><code>{_esc(c['clause_id'], max_len=32)}</code></td>"
            f"<td>{_esc(c['title'], max_len=160)}</td>"
            f"<td>{_esc(', '.join(acs) + stale_note, max_len=160)}</td>"
            f"<td>{done}/{len(acs)}</td>"
            "</tr>"
        )
    if not clause_rows:
        clause_rows.append("<tr><td colspan='4'>暂未登记合同条款映射（可通过 clause-registry-save 补录）</td></tr>")

    ms_rows = []
    for m in milestones:
        latest = m.get("latest") if isinstance(m.get("latest"), Mapping) else None
        status_zh = {"pending": "待阶段确认", "approved": "已阶段确认（非终验）", "rejected": "阶段驳回待整改"}.get(
            str(m.get("status") or "pending"), str(m.get("status") or "pending")
        )
        who = f" · {_esc(latest.get('approver'), max_len=60)}" if latest else ""
        ms_rows.append(
            "<tr>"
            f"<td>{_esc(m.get('title'), max_len=120)}</td>"
            f"<td>{_esc(m.get('payment_ratio') or '—', max_len=32)}</td>"
            f"<td>{status_zh}{who}</td>"
            "</tr>"
        )
    if not ms_rows:
        ms_rows.append("<tr><td colspan='3'>暂未配置分期演示里程碑</td></tr>")

    generated_at = _now_iso()
    honesty_cls = "honesty-warn" if honesty["honesty_banner_required"] else "honesty-ok"
    body_html = f"""{_BODY_BEGIN}
  <main class="wrap">
    <header class="hero">
      <div class="kicker">BANDI EXECUTIVE BRIEF · 离线零外链只读决策一页纸</div>
      <h1>{_esc(eng.get('customer') or eid, max_len=80)} · {_esc(eng.get('title') or '交付项目', max_len=120)}</h1>
      <div class="meta">项目编号：<code>{_esc(eid, max_len=64)}</code> · 生成时间：{generated_at} · 已发布快照：<code>{_esc(snap_sha[:12] if snap_sha else '尚未发布', max_len=32)}</code></div>
    </header>

    <section class="card {honesty_cls}">
      <h2>自测未覆盖与环境诚实披露卡（D-076 / D-079）</h2>
      <p>{_esc(honesty['honesty_statement'], max_len=240)}</p>
      {honesty_items_html}
    </section>

    <section class="grid">
      <div class="kpi"><span>工程 AC 覆盖（客户可见有效证据）</span><b>{ac_covered} / {ac_total}</b></div>
      <div class="kpi"><span>客户已批准 AC / Go-Live 状态</span><b>{int(readiness.get('ac_approved') or 0)}/{int(readiness.get('ac_total') or ac_total)} · {_esc(readiness.get('go_live_state') or 'unpublished', max_len=32)}</b></div>
      <div class="kpi"><span>隔离运行器自动实证 / 有效证据</span><b>{honesty['runner_verified_count']} / {honesty['valid_evidence_count']}</b></div>
      <div class="kpi"><span>实测收益与 ROI 口径</span><b class="small">{roi_text}</b></div>
    </section>

    <section class="card">
      <h2>合同条款 ↔ 验收标准进度对照</h2>
      <table>
        <thead><tr><th>条款</th><th>业务承诺目标</th><th>关联 AC</th><th>证据覆盖</th></tr></thead>
        <tbody>{''.join(clause_rows)}</tbody>
      </table>
    </section>

    <section class="card">
      <h2>分期里程碑进展（阶段确认，不替代 Go-Live 终验）</h2>
      <table>
        <thead><tr><th>阶段里程碑</th><th>比例/备注</th><th>当前状态</th></tr></thead>
        <tbody>{''.join(ms_rows)}</tbody>
      </table>
    </section>

    <footer class="foot">
      本简报为纯离线静态脱敏副本（零外链、零脚本、零客户明细数据），整份文档任何 1 字节篡改均会被离线 SHA-256 校验检出。
    </footer>
  </main>
{_BODY_END}"""

    template_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="{EXEC_BRIEF_CSP}">
  <meta name="bandi-exec-brief-sha256" content="{_SHA_PLACEHOLDER}">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>高管决策简报 · {_esc(eng.get('customer') or eid, max_len=60)}</title>
  <style>
    :root{{--bg:#f8fafc;--card:#fff;--ink:#0f172a;--muted:#475569;--line:#e2e8f0;--accent:#1e3a5f;--warn:#b45309;--warn-bg:#fffbeb;--ok:#047857;--ok-bg:#ecfdf5}}
    *{{box-sizing:border-box}}
    body{{margin:0;padding:22px;background:var(--bg);color:var(--ink);font-family:"Microsoft YaHei","PingFang SC","Segoe UI",sans-serif;line-height:1.55;font-size:14px}}
    .wrap{{max-width:920px;margin:0 auto}}
    .hero{{background:linear-gradient(135deg,#0f172a,#1e3a5f);color:#f8fafc;padding:24px 28px;border-radius:12px;margin-bottom:16px}}
    .kicker{{font-size:11px;letter-spacing:.1em;color:#93c5fd;margin-bottom:6px}}
    .hero h1{{margin:0 0 8px;font-size:22px}}
    .meta{{font-size:12px;color:#cbd5e1}}
    .card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 22px;margin-bottom:14px}}
    .card h2{{margin:0 0 10px;font-size:16px;color:var(--accent)}}
    .honesty-warn{{border-left:5px solid var(--warn);background:var(--warn-bg)}}
    .honesty-warn h2{{color:var(--warn)}}
    .honesty-ok{{border-left:5px solid var(--ok);background:var(--ok-bg)}}
    .honesty-ok h2{{color:var(--ok)}}
    .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin-bottom:14px}}
    .kpi{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}}
    .kpi span{{display:block;font-size:12px;color:var(--muted)}}
    .kpi b{{font-size:19px}}
    .kpi b.small{{font-size:13px;font-weight:600}}
    table{{width:100%;border-collapse:collapse;font-size:13px}}
    th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}}
    th{{background:#f8fafc;color:var(--muted)}}
    code{{font-family:Consolas,monospace;font-size:12px;background:#eef2f7;padding:1px 5px;border-radius:4px}}
    .foot{{font-size:12px;color:var(--muted);text-align:center;margin-top:16px}}
    @media print{{body{{background:#fff;padding:0}}}}
  </style>
</head>
<body>
{body_html}
</body>
</html>
"""
    doc_sha = hashlib.sha256(template_html.encode("utf-8")).hexdigest()
    full_html = template_html.replace(
        f'<meta name="bandi-exec-brief-sha256" content="{_SHA_PLACEHOLDER}">',
        f'<meta name="bandi-exec-brief-sha256" content="{doc_sha}">',
        1,
    )
    return {
        "schema_version": EXEC_BRIEF_SCHEMA_VERSION,
        "engagement_id": eid,
        "body_sha256": doc_sha,
        "doc_sha256": doc_sha,
        "honesty_banner_required": honesty["honesty_banner_required"],
        "html": full_html,
    }


def verify_exec_brief_html(html_text: str, *, expected_sha256: str = "") -> dict[str, Any]:
    """独立离线验真单文件高管一页纸 HTML：覆盖整份文档 SHA-256、CSP 完整度、零脚本/事件、零外链。"""
    text = str(html_text or "")
    errors: list[str] = []
    decoded_text = portal_prototypes._deep_unescape_html(text)
    if "<script" in text.lower() or "<script" in decoded_text.lower():
        errors.append("forbidden_script_tag")
    if _EVENT_ATTR_RE.search(text) or _EVENT_ATTR_RE.search(decoded_text):
        errors.append("forbidden_event_handler")
    if _META_REFRESH_RE.search(text) or _META_REFRESH_RE.search(decoded_text):
        errors.append("forbidden_meta_refresh")
    if _EXTERNAL_URL_RE.search(text) or _EXTERNAL_URL_RE.search(decoded_text):
        errors.append("forbidden_external_url")

    # 检查内联 <style> 块是否含 CSS 逃逸外链
    for style_match in re.finditer(r"<style\b[^>]*>(.*?)</style>", text, flags=re.IGNORECASE | re.S):
        css_norm = portal_prototypes._unescape_css(portal_prototypes._deep_unescape_html(style_match.group(1)))
        if portal_prototypes._CSS_EXTERNAL_RE.search(css_norm) or portal_prototypes._EXTERNAL_URL_RE.search(css_norm):
            errors.append("forbidden_external_css")
            break

    csp_matches = _META_CSP_RE.findall(text)
    if len(csp_matches) != 1 or csp_matches[0].strip() != EXEC_BRIEF_CSP:
        errors.append("invalid_or_missing_csp")

    sha_matches = list(_META_SHA_RE.finditer(text))
    declared_sha = sha_matches[0].group(1) if len(sha_matches) == 1 else ""
    if len(sha_matches) == 0:
        errors.append("missing_sha256_meta")
    elif len(sha_matches) > 1:
        errors.append("duplicate_sha256_meta")

    start = text.find(_BODY_BEGIN)
    end = text.find(_BODY_END)
    if start < 0 or end < 0 or end < start:
        errors.append("missing_body_markers")

    actual_sha = ""
    if declared_sha:
        m0 = sha_matches[0]
        normalized = (
            text[: m0.start(1)]
            + _SHA_PLACEHOLDER
            + text[m0.end(1) :]
        )
        actual_sha = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        if actual_sha != declared_sha:
            errors.append("sha256_mismatch")
        if expected_sha256 and declared_sha != str(expected_sha256).strip().lower():
            errors.append("expected_sha256_mismatch")

    return {
        "valid": len(errors) == 0,
        "declared_sha256": declared_sha,
        "actual_sha256": actual_sha,
        "errors": sorted(set(errors)),
    }


__all__ = [
    "EXEC_BRIEF_SCHEMA_VERSION",
    "EXEC_BRIEF_CSP",
    "ExecBriefError",
    "build_client_honesty_disclosure",
    "render_exec_brief_html",
    "verify_exec_brief_html",
]
