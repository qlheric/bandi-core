"""单文件离线 HTML 客户交付与验收报告生成器（v1.3.0 · D-036 / D-038 / D-019）。

安全与隐私红线：
1. **纯标准库、纯内联、零外链**：不引入任何外部 CSS/JS/字体/图片 URL，不含 `<script>` 标签，
   离线气隙环境双击即可打开或直接打印 PDF；
2. **白名单脱敏**：仅包含客户可见（`visibility == "client"`）证据，严禁泄漏内部证据 ID/内容、
   操作员或客户 DRI 邮箱、邀请链接、OTP、令牌、密钥或服务器绝对路径；
3. **防 XSS**：所有业务字段严格通过 `html.escape(..., quote=True)` 转义；
4. **损坏 fail-closed**：`SolutionManifest` 或 `events.jsonl` 损坏时拒绝生成报告；
5. **可离线验真**：内嵌 64 位 SHA-256 摘要（对报告正文区计算），提供 `verify_handover_report_html`
   独立核对报告是否被篡改；
6. **诚实度量（D-019）**：始终如实展示 `l3_acceptance` / `dba_reviewed` 与未满足阻塞项，绝不假绿。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
import os
from pathlib import Path
import re
from typing import Any
import uuid

from v2.portal import snapshots as portal_snapshots

from . import api as fde_api
from . import events as fde_events
from . import store

REPORT_SCHEMA_VERSION = "fde-handover-report-html-v1"
_BODY_BEGIN = "<!-- BANDI-REPORT-BODY:BEGIN -->"
_BODY_END = "<!-- BANDI-REPORT-BODY:END -->"
_META_SHA_RE = re.compile(r'<meta\s+name="bandi-report-sha256"\s+content="([0-9a-f]{64})"\s*/?>')


class HandoverReportError(ValueError):
    """离线交付报告生成或验真错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _safe_ref_label(ref: Any) -> str:
    """脱敏证据引用：去掉 Windows 盘符或类 Unix 绝对路径前缀，仅保留相对逻辑名。"""
    text = str(ref or "").strip()
    if not text:
        return "—"
    norm = text.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", norm) or norm.startswith("/"):
        return Path(norm).name or "artifact"
    return norm[:160]


def _badge(label: str, kind: str = "neutral") -> str:
    return f'<span class="badge badge--{_esc(kind)}">{_esc(label)}</span>'


def _bool_badge(flag: bool, yes_label: str = "PASS / YES", no_label: str = "NO / PENDING") -> str:
    return _badge(yes_label if flag else no_label, "ok" if flag else "warn")


_INLINE_CSS = """
:root{--bg:#f8fafc;--card:#ffffff;--ink:#0f172a;--muted:#475569;--line:#e2e8f0;--accent:#0f4c81;--ok:#047857;--ok-bg:#ecfdf5;--warn:#b45309;--warn-bg:#fffbeb;--bad:#b91c1c;--bad-bg:#fef2f2}
*{box-sizing:border-box}
body{margin:0;padding:28px 20px 48px;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;line-height:1.55;font-size:14px}
.wrap{max-width:960px;margin:0 auto}
.hero{background:linear-gradient(135deg,#0f172a 0%,#1e3a5f 100%);color:#f8fafc;padding:28px 32px;border-radius:12px;margin-bottom:20px}
.hero__kicker{font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:#93c5fd;margin-bottom:6px}
.hero h1{margin:0 0 8px;font-size:24px;font-weight:700}
.hero__meta{display:flex;flex-wrap:wrap;gap:10px 18px;font-size:13px;color:#cbd5e1;margin-top:10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:20px 24px;margin-bottom:16px}
.card h2{margin:0 0 12px;font-size:16px;color:var(--accent);border-bottom:1px solid var(--line);padding-bottom:8px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
.kpi{border:1px solid var(--line);border-radius:8px;padding:12px 14px;background:#fcfdff}
.kpi__label{font-size:12px;color:var(--muted);margin-bottom:4px}
.kpi__val{font-size:18px;font-weight:700}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid transparent}
.badge--ok{color:var(--ok);background:var(--ok-bg);border-color:#a7f3d0}
.badge--warn{color:var(--warn);background:var(--warn-bg);border-color:#fde68a}
.badge--bad{color:var(--bad);background:var(--bad-bg);border-color:#fecaca}
.badge--neutral{color:var(--muted);background:#f1f5f9;border-color:var(--line)}
.honesty{border-left:4px solid var(--warn);background:var(--warn-bg);padding:14px 16px;border-radius:6px;margin-bottom:16px}
.honesty strong{color:var(--warn)}
table{width:100%;border-collapse:collapse;font-size:13px;margin-top:6px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:#f8fafc;color:var(--muted);font-weight:600}
code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;background:#f1f5f9;padding:1px 5px;border-radius:4px}
ul.clean{margin:6px 0 0;padding-left:18px}
.footer{font-size:12px;color:var(--muted);text-align:center;margin-top:24px;padding-top:14px;border-top:1px dashed var(--line)}
@media print{body{background:#fff;padding:0}.card,.hero{break-inside:avoid}}
""".strip()


def _collect_published_meta(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    try:
        loaded = portal_snapshots.published_snapshot(Path(data_dir), engagement_id)
    except (portal_snapshots.SnapshotError, OSError, ValueError):
        return {"published": False, "snapshot_sha256": "", "captured_at": ""}
    if loaded is None:
        return {"published": False, "snapshot_sha256": "", "captured_at": ""}
    return {
        "published": True,
        "snapshot_sha256": str(loaded.sha256 or ""),
        "captured_at": str(loaded.captured_at or ""),
    }


def render_handover_report_html(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读生成单文件脱敏离线 HTML 客户交付/验收报告（零写盘、零外链、防 XSS）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise HandoverReportError("invalid", str(exc)) from exc

    try:
        detail = fde_api.engagement_detail(Path(data_dir), eid)
    except (KeyError, ValueError) as exc:
        raise HandoverReportError("not_found", f"Engagement 不存在：{eid}") from exc

    manifest = detail.get("solution_manifest")
    if isinstance(manifest, dict) and manifest.get("status") == "corrupt":
        raise HandoverReportError("manifest_corrupt", "SolutionManifest 已损坏，拒绝导出离线交付报告")

    log_path = fde_events.event_log_path(Path(data_dir), eid)
    events_count = 0
    if log_path.is_file():
        try:
            records = fde_events.load_events(Path(data_dir), eid)
            if not fde_events.verify_events(records, engagement_id=eid):
                raise ValueError("event hash chain mismatch")
            events_count = len(records)
        except (fde_events.EventLogError, OSError, ValueError) as exc:
            raise HandoverReportError("event_log_corrupt", "事件账已损坏，拒绝导出离线交付报告") from exc

    eng = detail.get("engagement") or {}
    intake = detail.get("intake") or {}
    ard = detail.get("ard")
    acceptance = list(detail.get("acceptance") or [])
    raw_evidence = list(detail.get("evidence") or [])
    readiness = detail.get("readiness") or {}
    delivery_gates = detail.get("delivery_gates") or {}
    lifecycle = detail.get("lifecycle") or {}
    poc = detail.get("poc_contract")
    shadow_sum = detail.get("shadow_summary") or {}
    value_op = detail.get("value_operate") or {}
    ladder = detail.get("realism_ladder") or {}
    pub_meta = _collect_published_meta(Path(data_dir), eid)

    # 仅保留客户可见证据（严格过滤 visibility != "client"）；D-044 显式拆出当前有效与历史已作废计数
    client_evidence: list[dict[str, Any]] = []
    client_ev_ids: set[str] = set()
    client_valid_count = 0
    client_invalidated_count = 0
    for ev in raw_evidence:
        if str(ev.get("visibility") or "internal") != "client":
            continue
        ev_id = str(ev.get("evidence_id") or "")
        if ev.get("invalidated_by"):
            client_invalidated_count += 1
        elif not ev.get("stale_after_ard_revision"):
            client_ev_ids.add(ev_id)
            client_valid_count += 1
        client_evidence.append(ev)

    l3_acceptance = bool(ladder.get("l3_acceptance", False))
    dba_reviewed = bool(ladder.get("dba_reviewed", False))
    ac_total = len(acceptance)
    ac_covered = sum(1 for item in acceptance if item.get("covered"))
    generated_at = _now_iso()

    # 构建 AC 表格行（只展示客户可见的关联证据 ID）
    ac_rows_html: list[str] = []
    for ac in acceptance:
        ev_refs = [eid_item for eid_item in (ac.get("evidence_ids") or []) if str(eid_item) in client_ev_ids]
        ev_cell = ", ".join(f"<code>{_esc(x)}</code>" for x in ev_refs) if ev_refs else "—"
        ac_rows_html.append(
            "<tr>"
            f"<td><code>{_esc(ac.get('ac_id'))}</code></td>"
            f"<td>{_esc(ac.get('statement'))}</td>"
            f"<td>{_esc(ac.get('verification'))}</td>"
            f"<td>{_bool_badge(bool(ac.get('covered')), '已覆盖', '缺口')}</td>"
            f"<td>{ev_cell}</td>"
            "</tr>"
        )
    if not ac_rows_html:
        ac_rows_html.append('<tr><td colspan="5">尚未建立或锁定 ARD 验收标准。</td></tr>')

    # 客户可见证据表
    ev_rows_html: list[str] = []
    for ev in client_evidence:
        status_tag = _badge("已作废", "bad") if ev.get("invalidated_by") else (
            _badge("ARD修订后待复验", "warn") if ev.get("stale_after_ard_revision") else _badge("有效", "ok")
        )
        sha_short = str(ev.get("sha256") or "")[:16] or "—"
        ev_rows_html.append(
            "<tr>"
            f"<td><code>{_esc(ev.get('evidence_id'))}</code></td>"
            f"<td>{_esc(ev.get('kind'))}</td>"
            f"<td>{_esc(', '.join(str(a) for a in (ev.get('ac_ids') or [])))}</td>"
            f"<td><code>{_esc(_safe_ref_label(ev.get('ref')))}</code></td>"
            f"<td><code>{_esc(sha_short)}</code></td>"
            f"<td>{status_tag}</td>"
            "</tr>"
        )
    if not ev_rows_html:
        ev_rows_html.append('<tr><td colspan="6">暂无标记为客户可见（visibility=client）的证据条目。</td></tr>')

    release_blockers = list(delivery_gates.get("release_blockers") or [])
    operate_blockers = list(delivery_gates.get("operate_blockers") or [])
    blockers_html = (
        '<ul class="clean">' + "".join(f"<li><code>{_esc(b)}</code></li>" for b in release_blockers) + "</ul>"
        if release_blockers
        else "<p>无放行阻塞项。</p>"
    )

    manifest_section = (
        "<table><tbody>"
        f"<tr><th>交付物版本 / 核心版本</th><td><code>{_esc(manifest.get('version'))}</code> / <code>{_esc(manifest.get('core_version'))}</code></td></tr>"
        f"<tr><th>定制层级 / 类型</th><td>{_esc(manifest.get('customization_tier'))} · {_esc(manifest.get('deliverable_kind'))}</td></tr>"
        f"<tr><th>跟随核心升级支持</th><td>{_bool_badge(bool(manifest.get('upgrade_supported')), '支持', '不支持（L3 Fork）')}</td></tr>"
        f"<tr><th>回滚引用 / Runbook</th><td><code>{_esc(manifest.get('rollback_ref'))}</code> · <code>{_esc(_safe_ref_label(manifest.get('runbook_ref')))}</code></td></tr>"
        "</tbody></table>"
        if isinstance(manifest, dict) and manifest.get("status") == "valid"
        else "<p>尚未登记 SolutionManifest。</p>"
    )

    scorecard = value_op.get("scorecard") if isinstance(value_op, dict) else None
    operate_cfg = (scorecard or {}).get("operate_config") if isinstance(scorecard, dict) else {}
    poc_summary = (
        f"决策：{_badge(str(poc.get('decision') or 'pending'), 'ok' if poc.get('decision') == 'go' else 'warn')} · "
        f"周期：{_esc(poc.get('start_date'))} ~ {_esc(poc.get('target_end_date'))}"
        if isinstance(poc, dict)
        else "未配置 POC Contract"
    )

    customer_step = (lifecycle.get("customer_step") or {}).get("label") or "—"
    internal_phase = (lifecycle.get("internal_phase") or {}).get("label") or str(eng.get("stage") or "—")

    body_html = (
        '<div class="wrap">'
        '<header class="hero">'
        '<div class="hero__kicker">BANDI FDE · OFFLINE CLIENT HANDOVER &amp; ACCEPTANCE REPORT</div>'
        f'<h1>{_esc(eng.get("title") or eid)}</h1>'
        '<div class="hero__meta">'
        f'<span>客户：<b>{_esc(eng.get("customer") or "—")}</b></span>'
        f'<span>项目 ID：<code>{_esc(eid)}</code></span>'
        f'<span>数据密级：{_badge(str(eng.get("data_level") or "L3"), "bad" if eng.get("data_level") == "L3" else "warn")}</span>'
        f'<span>生命周期：{_esc(customer_step)}（{_esc(internal_phase)}）</span>'
        f'<span>生成时间：{_esc(generated_at)}</span>'
        "</div>"
        "</header>"
        '<section class="honesty">'
        "<strong>诚实边界声明（D-019 / D-007）：</strong>"
        f" 当前 <code>l3_acceptance={_esc(str(l3_acceptance).lower())}</code>、"
        f"<code>dba_reviewed={_esc(str(dba_reviewed).lower())}</code>、"
        f"真实度阶梯当前已达 <code>{_esc(ladder.get('current_level') or 'L0')}</code>。"
        " 未经客户 DBA 独立签认的脱敏真实回放前，本报告不构成生产性能承诺，且系统严禁自动向客户生产库执行写操作。"
        "</section>"
        '<section class="card">'
        "<h2>1. 三段交付门禁总览（D-038）</h2>"
        '<div class="grid">'
        f'<div class="kpi"><div class="kpi__label">客户审批双签（client_approved）</div><div class="kpi__val">{_bool_badge(bool(delivery_gates.get("client_approved")), "已签认", "待客户签认")}</div></div>'
        f'<div class="kpi"><div class="kpi__label">交付放行门（release_ready）</div><div class="kpi__val">{_bool_badge(bool(delivery_gates.get("release_ready")), "就绪", "未就绪")}</div></div>'
        f'<div class="kpi"><div class="kpi__label">运营就绪门（operate_ready）</div><div class="kpi__val">{_bool_badge(bool(delivery_gates.get("operate_ready")), "就绪", "待补齐")}</div></div>'
        f'<div class="kpi"><div class="kpi__label">AC 证据覆盖 / 事件链</div><div class="kpi__val">{ac_covered}/{ac_total} AC · {events_count} 事件</div></div>'
        "</div>"
        f"<div style=\"margin-top:12px\"><b>当前放行阻塞项：</b>{blockers_html}</div>"
        "</section>"
        '<section class="card">'
        "<h2>2. 合规准入与客户 Portal 发布快照</h2>"
        "<table><tbody>"
        f"<tr><th>NDA / SOW 引用</th><td><code>{_esc(intake.get('nda_ref') or '—')}</code> / <code>{_esc(intake.get('sow_ref') or '—')}</code></td></tr>"
        f"<tr><th>安全合规路径 / 客户 DRI</th><td>{_esc(intake.get('compliance_path') or '—')} · DRI 已登记：{_bool_badge(bool(str(intake.get('client_dri') or '').strip()), '是', '否')}</td></tr>"
        f"<tr><th>Portal 发布状态</th><td>{_bool_badge(bool(pub_meta['published']), '已发布不可变快照', '未发布')} · SHA-256：<code>{_esc(pub_meta['snapshot_sha256'][:16] or '—')}</code> · {_esc(pub_meta['captured_at'] or '—')}</td></tr>"
        f"<tr><th>Go-Live 双签状态</th><td><code>{_esc(readiness.get('go_live_state') or 'pending')}</code>（AC 就绪：{_esc(str(bool(readiness.get('ac_ready'))).lower())}）</td></tr>"
        "</tbody></table>"
        "</section>"
        '<section class="card">'
        f"<h2>3. ARD 验收标准与覆盖状态（v{_esc((ard or {}).get('version') or 0)} · {_esc((ard or {}).get('status') or 'missing')}）</h2>"
        "<table><thead><tr><th>AC ID</th><th>验收陈述</th><th>核验方式</th><th>覆盖状态</th><th>客户可见证据</th></tr></thead>"
        f"<tbody>{''.join(ac_rows_html)}</tbody></table>"
        "</section>"
        '<section class="card">'
        f"<h2>4. 客户可见证据清单（当前有效 {client_valid_count} 条 · 历史已作废 {client_invalidated_count} 条 · 合计 {len(client_evidence)} 条，已自动剥离全部内部证据）</h2>"
        "<table><thead><tr><th>证据 ID</th><th>类型</th><th>关联 AC</th><th>脱敏引用</th><th>SHA-256 前缀</th><th>状态</th></tr></thead>"
        f"<tbody>{''.join(ev_rows_html)}</tbody></table>"
        "</section>"
        '<section class="card">'
        "<h2>5. SolutionManifest 架构版本与回滚基线（D-014 / D-015）</h2>"
        f"{manifest_section}"
        "</section>"
        '<section class="card">'
        "<h2>6. POC / 渐进灰度与 Operate 运营就绪（D-006 / D-035 / D-046）</h2>"
        "<table><tbody>"
        f"<tr><th>POC Contract</th><td>{poc_summary}</td></tr>"
        f"<tr><th>ShadowRun 门禁</th><td>{_bool_badge(bool(shadow_sum.get('shadow_gate_ready')), '已通过', '未通过')}（批次：{int(shadow_sum.get('run_count') or 0)}，最高阶段：<code>{_esc(((shadow_sum.get('rollout') or {}).get('current_max_stage')) or 'none')}</code>）</td></tr>"
        f"<tr><th>Operate 监控 / 回归 / SLA</th><td>监控={_esc(str(bool((operate_cfg or {}).get('monitoring_enabled'))).lower())} · 漂移检测={_esc(str(bool((operate_cfg or {}).get('drift_check_enabled'))).lower())} · SLA={_esc((operate_cfg or {}).get('sla_target') or '—')} · 回滚手册=<code>{_esc(_safe_ref_label((operate_cfg or {}).get('rollback_runbook_ref')))}</code></td></tr>"
        f"<tr><th>Operate 待补齐项</th><td>{_esc(', '.join(operate_blockers) if operate_blockers else '无')}</td></tr>"
        "</tbody></table>"
        "</section>"
        "</div>"
    )

    report_sha = hashlib.sha256(body_html.encode("utf-8")).hexdigest()
    full_html = (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="utf-8" />\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        f'<meta name="bandi-report-schema" content="{REPORT_SCHEMA_VERSION}" />\n'
        f'<meta name="bandi-report-sha256" content="{report_sha}" />\n'
        f"<title>交付验收报告 · {_esc(eng.get('title') or eid)}</title>\n"
        f"<style>{_INLINE_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        f"{_BODY_BEGIN}{body_html}{_BODY_END}\n"
        '<footer class="footer">'
        f"Bandi FDE Offline Handover Report ({REPORT_SCHEMA_VERSION}) · "
        f"SHA-256: <code>{report_sha}</code> · 纯离线单文件（零外链 / 已脱敏）"
        "</footer>\n"
        "</body>\n"
        "</html>\n"
    )

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "engagement_id": eid,
        "generated_at": generated_at,
        "report_sha256": report_sha,
        "bytes": len(full_html.encode("utf-8")),
        "client_evidence_count": len(client_evidence),
        "client_valid_evidence_count": client_valid_count,
        "client_invalidated_evidence_count": client_invalidated_count,
        "ac_total": ac_total,
        "ac_covered": ac_covered,
        "l3_acceptance": l3_acceptance,
        "dba_reviewed": dba_reviewed,
        "html": full_html,
    }


def export_handover_report(data_dir: Path, engagement_id: str, out_html: Path) -> dict[str, Any]:
    """生成并原子落盘单文件离线 HTML 交付/验收报告。"""
    rendered = render_handover_report_html(Path(data_dir), engagement_id)
    target = Path(out_html)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    raw_bytes = rendered["html"].encode("utf-8")
    try:
        tmp_path.write_bytes(raw_bytes)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return {
        **{k: v for k, v in rendered.items() if k != "html"},
        "filename": target.name,
        "path": str(target),
    }


def verify_handover_report_html(html_text: str) -> dict[str, Any]:
    """独立离线验真单文件 HTML 交付报告的完整性和 SHA-256 指纹。"""
    text = str(html_text or "")
    m = _META_SHA_RE.search(text)
    if not m:
        raise HandoverReportError("corrupt", "HTML 报告缺少 bandi-report-sha256 元数据指纹")
    declared = m.group(1)
    start = text.find(_BODY_BEGIN)
    end = text.find(_BODY_END)
    if start < 0 or end < 0 or end <= start:
        raise HandoverReportError("corrupt", "HTML 报告缺少正文验真边界标记")
    body = text[start + len(_BODY_BEGIN) : end]
    actual = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if actual != declared:
        raise HandoverReportError("integrity_error", "HTML 报告正文哈希校验失败（报告已被篡改）")
    return {
        "verified": True,
        "schema_version": REPORT_SCHEMA_VERSION,
        "report_sha256": actual,
        "body_bytes": len(body.encode("utf-8")),
    }


__all__ = [
    "HandoverReportError",
    "REPORT_SCHEMA_VERSION",
    "export_handover_report",
    "render_handover_report_html",
    "verify_handover_report_html",
]
