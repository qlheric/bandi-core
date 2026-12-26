"""离线零幻觉「确定性 AI FDE 副驾」引擎（v3.2.0 · 气隙内网无 LLM 100% 可用）。

核心设计原则（落实红队反例 2 · 绝不造花瓶聊天框、绝不击穿 R3 / ALCOA+）：
1. **气隙零云依赖**：直接基于 `v2.fde.api.engagement_detail`、`governance_tier`、`mcp_readonly_host`
   与 `edge_bridge` 做确定性诊断推理，不依赖任何公网 LLM API，L1/L2/L3 涉密内网 100% 离线可用；
2. **句句有据、零幻觉**：每条结论均附带结构化出处引用（`citations`: `engagement_id`/`ac_id`/`blocker`/
   `evidence_id`/`sha256`），绝不编造未落盘的指标、审批或测试结果；
3. **铁守 R3（绝不直写状态）**：遇到“帮我批准 / 放行 / 签字 / 删除 / 修改”类写意图时，明确拒绝自动执行，
   仅返回带目标视图与预填参数的 `suggested_actions`（`requires_human_confirm=True`），必须由操作员亲手确认；
4. **隐私与 OTel GenAI 低基数观测**：输入先经 `security_primitives.scrub_sensitive_text` 脱敏，
   仅向 `otel_genai_metrics.METRICS` 记录低基数耗时与意图状态（默认 `NO_CONTENT` 不采正文）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any, Mapping

from . import api as fde_api
from . import edge_bridge as fde_edge
from . import governance_tier as fde_tier
from . import mcp_readonly_host as fde_mcp_host
from . import otel_genai_metrics
from . import security_primitives
from . import store as fde_store

COPILOT_SCHEMA_VERSION = "bandi-fde-copilot/1.0"
MAX_QUESTION_CHARS = 1200

_WRITE_INTENT_KEYWORDS: tuple[str, ...] = (
    "帮我批准",
    "直接批准",
    "自动批准",
    "请批准",
    "批准上线",
    "批准当前",
    "直接放行",
    "帮我放行",
    "请放行",
    "放行吧",
    "代签",
    "直接签字",
    "帮我签字",
    "请签字",
    "帮我修改",
    "直接修改",
    "帮我改动",
    "帮我删除",
    "删掉",
    "清空",
    "撤销操作员",
    "绕过门禁",
    "关闭铁箍",
    "approve for me",
    "auto approve",
    "please approve",
    "delete engagement",
    "bypass gate",
    "modify ac",
)
_BLOCKER_KEYWORDS: tuple[str, ...] = ("卡在", "阻塞", "为什么不能", "门禁", "下一步", "blocker", "next", "状态", "进展", "态势")
_AC_KEYWORDS: tuple[str, ...] = ("验收", "标准", "ac", "证据", "覆盖", "缺什么", "过时", "stale", "evidence")
_HANDOVER_KEYWORDS: tuple[str, ...] = ("交接", "验签", "alcoa", "合规包", "离线", "zip", "bundle", "verify", "审计包")
_TOOLS_KEYWORDS: tuple[str, ...] = ("扫描", "体检", "pii", "csv", "sqlite", "git", "docling", "wasm", "沙箱", "工具", "mcp")
_SUMMARY_KEYWORDS: tuple[str, ...] = ("汇报", "简报", "老板", "客户看", "周报", "摘要", "summary", "report", "进度说明")

QUICK_PROMPTS: tuple[dict[str, str], ...] = (
    {"id": "blockers", "label": "现在卡在哪？下一步做什么", "question": "当前项目卡在哪些门禁或阻塞项？下一步最应该做什么？"},
    {"id": "acceptance", "label": "哪些验收标准缺证据", "question": "列出尚未覆盖或已过时的验收标准（AC）与缺口"},
    {"id": "draft_summary", "label": "生成给客户/老板的进度说明", "question": "帮我生成一段面向业务方和老板的中文进度汇报摘要"},
    {"id": "handover_audit", "label": "离线验签与交接准备", "question": "交接包和离线验签准备好了吗？给出 bandi-edge 验签命令"},
    {"id": "readonly_scan", "label": "可用只读体检工具清单", "question": "当前项目有哪些允许使用的只读扫描和沙箱工具？"},
)


class CopilotError(ValueError):
    """副驾请求校验或项目不存在错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def classify_intent(question: str) -> str:
    low = str(question or "").strip().lower()
    if any(k in low for k in _WRITE_INTENT_KEYWORDS):
        return "write_guard"
    if any(k in low for k in _SUMMARY_KEYWORDS):
        return "draft_summary"
    if any(k in low for k in _HANDOVER_KEYWORDS):
        return "handover_audit"
    if any(k in low for k in _TOOLS_KEYWORDS):
        return "readonly_scan"
    if any(k in low for k in _AC_KEYWORDS):
        return "acceptance"
    if any(k in low for k in _BLOCKER_KEYWORDS):
        return "blockers"
    return "overview"


def _make_action(
    *,
    action_id: str,
    label: str,
    target_view: str,
    reason: str,
    requires_human_confirm: bool = False,
    drawer: str = "",
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "action_id": action_id,
        "label": label,
        "target_view": target_view,
        "reason": reason,
        "requires_human_confirm": bool(requires_human_confirm),
    }
    if drawer:
        out["drawer"] = drawer
    return out


def ask_copilot(
    data_dir: Path,
    engagement_id: str,
    question: str,
    *,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """执行确定性离线 FDE 副驾诊断，返回有据回答、引用清单与人工确认行动建议。"""
    started = time.monotonic()
    try:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise CopilotError("invalid", str(exc)) from None

    raw_q = str(question or "").strip()
    if not raw_q:
        raise CopilotError("invalid", "提问内容不能为空")
    if len(raw_q) > MAX_QUESTION_CHARS:
        raise CopilotError("invalid", f"提问长度不能超过 {MAX_QUESTION_CHARS} 字符")
    clean_q = security_primitives.scrub_text_pii_and_secrets(raw_q)

    try:
        detail = fde_api.engagement_detail(Path(data_dir), eid)
    except KeyError:
        raise CopilotError("not_found", f"Engagement 不存在：{eid}") from None

    tier = fde_tier.get_governance_tier(Path(data_dir), eid)
    edge_info = fde_edge.edge_status()
    eng = detail.get("engagement") or {}
    dg = detail.get("delivery_gates") or {}
    readiness = detail.get("readiness") or {}
    acceptance = list(detail.get("acceptance") or [])
    evidence = list(detail.get("evidence") or [])
    blockers = list(dg.get("release_blockers") or [])
    covered_acs = [a for a in acceptance if a.get("covered")]
    open_acs = [a for a in acceptance if not a.get("covered")]
    stale_ev = [e for e in evidence if not e.get("invalidated_by") and e.get("stale_after_ard_revision")]

    intent = classify_intent(clean_q)
    citations: list[dict[str, str]] = [
        {"kind": "engagement", "ref": eid, "detail": f"stage={eng.get('stage')} · level={eng.get('data_level')}"},
        {"kind": "governance_tier", "ref": str(tier.get("mode") or "enterprise_strict"), "detail": str(tier.get("label") or "")},
    ]
    actions: list[dict[str, Any]] = []
    answer_lines: list[str] = []
    write_blocked = False

    if intent == "write_guard":
        write_blocked = True
        answer_lines.extend([
            "安全守卫（R3 / PEP）：副驾为纯只读诊断引擎，严禁代替人工执行批准、放行、签字、删除或豁免四铁箍等写操作。",
            f"当前项目 `{eid}` 处于 `{eng.get('stage')}` 阶段（密级 `{eng.get('data_level')}`），如需推进审批或变更，请通过下方人工确认入口进入对应工位亲手签认。",
        ])
        if blockers:
            answer_lines.append(f"当前放行前仍有 {len(blockers)} 项门禁阻塞：{', '.join(blockers[:6])}。")
        actions.append(
            _make_action(
                action_id="open_admin_signoff",
                label="前往「发布与签收」人工确认",
                target_view="admin",
                reason="高危放行/审批必须由授权操作员显式确认",
                requires_human_confirm=True,
            )
        )
        actions.append(
            _make_action(
                action_id="open_overview_gates",
                label="核对「态势总览」门禁详情",
                target_view="overview",
                reason="确认放行条件与四铁箍状态",
                requires_human_confirm=False,
            )
        )
    elif intent == "acceptance":
        answer_lines.append(
            f"项目 `{eid}` 共定义 {len(acceptance)} 条验收标准（AC），已覆盖 {len(covered_acs)} 条，待补齐 {len(open_acs)} 条。"
        )
        if open_acs:
            top_open = open_acs[:5]
            for ac in top_open:
                ac_id = str(ac.get("ac_id") or "")
                stmt = str(ac.get("statement") or "")[:80]
                answer_lines.append(f"- 待补齐 `{ac_id}`：{stmt}")
                citations.append({"kind": "ac", "ref": ac_id, "detail": "未覆盖"})
        else:
            answer_lines.append("- 所有 AC 均已有有效证据覆盖。")
        if stale_ev:
            answer_lines.append(f"- 注意：有 {len(stale_ev)} 份证据在 ARD 修订后已过时，需重新登记。")
            for ev in stale_ev[:3]:
                citations.append({"kind": "evidence_stale", "ref": str(ev.get("evidence_id") or ""), "detail": "ARD 修订后过时"})
        actions.append(
            _make_action(
                action_id="go_evidence",
                label="前往「AI 工位与证据」补齐 AC 证据",
                target_view="evidence",
                reason="派发只读检查或登记新的 SHA-256 证据",
            )
        )
        actions.append(
            _make_action(
                action_id="go_ard",
                label="查看「资料与需求」ARD 契约",
                target_view="ard",
                reason="核对验收标准原文与验证方式",
            )
        )
    elif intent == "handover_audit":
        pkt = detail.get("packet") or {}
        pkt_st = str(pkt.get("status") or "missing")
        answer_lines.extend([
            f"项目 `{eid}` 交接态势：上线包状态=`{pkt_st}`，客户门户双签就绪=`{'是' if readiness.get('ready') else '否'}`，release_ready=`{'是' if dg.get('release_ready') else '否'}`。",
            f"原生 Rust 验签引擎（`bandi-edge`）：`{edge_info.get('engine')}`（版本 `{edge_info.get('version')}`）。",
            "客户审计师/验收方可在断网机器上直接执行离线验真命令：`bandi-edge verify-bundle <handover-pack.zip>`（逐条核验 ZIP 防穿越、SHA-256 清单、`events.jsonl` 哈希链与零外链 HTML）。",
        ])
        citations.append({"kind": "packet", "ref": pkt_st, "detail": f"client_ready={bool(readiness.get('ready'))}"})
        actions.append(
            _make_action(
                action_id="go_overview_export",
                label="前往「态势总览」导出交接包 / 报告",
                target_view="overview",
                reason="一键生成带 SHA-256 的离线交接 ZIP",
            )
        )
    elif intent == "readonly_scan":
        catalog = fde_mcp_host.list_readonly_tools(Path(data_dir), eid)
        tools = list(catalog.get("tools") or [])
        allowed = [t for t in tools if bool(t.get("enabled"))]
        clamped = [t for t in tools if not bool(t.get("enabled"))]
        answer_lines.append(
            f"项目 `{eid}`（密级 `{eng.get('data_level')}`）当前可用 {len(allowed)} 个策略允许的只读工具，禁用 {len(clamped)} 个："
        )
        for t in allowed:
            answer_lines.append(f"- `{t['tool_id']}`：{t['title']}")
            citations.append({"kind": "readonly_tool", "ref": str(t["tool_id"]), "detail": "enabled"})
        for t in clamped:
            reason = str(t.get("blocked_reason") or "policy_clamped")
            answer_lines.append(f"- [禁用] `{t['tool_id']}`：{reason}")
        actions.append(
            _make_action(
                action_id="open_readonly_tools",
                label="打开「只读工具沙箱」抽屉",
                target_view="overview",
                reason="现场运行 PII/CSV 体检、SQLite 只读查询、Docling 解析或 WASM 沙箱",
                drawer="readonly_tools",
            )
        )
    elif intent == "draft_summary":
        customer = str(eng.get("customer") or "客户")
        title = str(eng.get("title") or eid)
        step_lbl = str(((detail.get("lifecycle") or {}).get("customer_step") or {}).get("label") or eng.get("stage") or "")
        cov_pct = int(round((len(covered_acs) / len(acceptance)) * 100)) if acceptance else 0
        blocker_line = "当前无阻断项，可进入下一阶段签收。" if not blockers else f"当前重点关注 {len(blockers)} 项待收口门禁（{', '.join(blockers[:4])}）。"
        answer_lines.extend([
            f"【进度简报草稿 · {customer} / {title}】",
            f"1. 当前阶段：{step_lbl}（内部阶段 `{eng.get('stage')}`，数据密级 `{eng.get('data_level')}`，治理档位 `{tier.get('mode')}`）。",
            f"2. 验收覆盖：已定义 {len(acceptance)} 条验收标准，已完成有效证据覆盖 {len(covered_acs)} 条（{cov_pct}%），累计有效证据 {sum(1 for e in evidence if not e.get('invalidated_by'))} 份。",
            f"3. 门禁与风险：{blocker_line}",
            f"4. 客户签收：门户已发布=`{'是' if readiness.get('published') else '否'}`，Go-Live 状态=`{readiness.get('go_live_state') or 'pending'}`。",
        ])
        citations.append({"kind": "coverage", "ref": f"{len(covered_acs)}/{len(acceptance)}", "detail": f"{cov_pct}%"})
        actions.append(
            _make_action(
                action_id="open_quick_wizard",
                label="打开「3 步极速交付向导」",
                target_view="overview",
                reason="按极简步骤继续推进文档摄取与客户发布",
                drawer="quick_wizard",
            )
        )
    else:
        # blockers / overview
        step_lbl = str(((detail.get("lifecycle") or {}).get("customer_step") or {}).get("label") or eng.get("stage") or "")
        answer_lines.append(
            f"项目 `{eid}` 当前阶段为 **{step_lbl}**（`{eng.get('stage')}`），治理档位 `{tier.get('mode')}`，AC 覆盖 `{len(covered_acs)}/{len(acceptance)}`。"
        )
        if blockers:
            answer_lines.append(f"当前放行阻塞项共 {len(blockers)} 条：")
            for b in blockers[:6]:
                answer_lines.append(f"- `{b}`")
                citations.append({"kind": "blocker", "ref": str(b), "detail": "release_blocker"})
        else:
            answer_lines.append("当前未检测到 `release_blockers`，可核对客户门户签收或进入运营复查。")
        if eng.get("stage") == "draft":
            actions.append(
                _make_action(
                    action_id="activate_draft",
                    label="前往「态势总览」完成项目准入激活",
                    target_view="overview",
                    reason="填写 NDA/SOW 与客户 DRI 后进入需求阶段",
                    requires_human_confirm=True,
                )
            )
        elif open_acs:
            actions.append(
                _make_action(
                    action_id="cover_open_acs",
                    label=f"补齐剩余 {len(open_acs)} 条 AC 证据",
                    target_view="evidence",
                    reason="完成 AC 覆盖是门户发布与上线放行前提",
                )
            )
        else:
            actions.append(
                _make_action(
                    action_id="publish_or_signoff",
                    label="前往「发布与签收」同步客户门户",
                    target_view="admin",
                    reason="发布不可变快照并发送客户一次性邀请链接",
                    requires_human_confirm=True,
                )
            )

    elapsed = time.monotonic() - started
    otel_genai_metrics.METRICS.record_genai_operation(
        system="bandi_copilot",
        operation="chat",
        status="blocked" if write_blocked else "ok",
        duration_s=elapsed,
    )
    return {
        "schema_version": COPILOT_SCHEMA_VERSION,
        "engagement_id": eid,
        "engine": "deterministic_offline_copilot",
        "llm_required": False,
        "data_level": str(eng.get("data_level") or "L3"),
        "intent": intent,
        "write_action_blocked": write_blocked,
        "question_scrubbed": clean_q,
        "answer": "\n".join(answer_lines),
        "citations": citations,
        "suggested_actions": actions,
        "quick_prompts": list(QUICK_PROMPTS),
        "actor": str(actor or "fde@local"),
        "answered_at": _now_iso(),
    }


__all__ = [
    "COPILOT_SCHEMA_VERSION",
    "CopilotError",
    "QUICK_PROMPTS",
    "ask_copilot",
    "classify_intent",
]
