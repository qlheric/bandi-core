"""FDE Portal 最小操作面 CLI（TASK-082）：发布 / 邀请 / 证据可见性 / CR / 状态。

本地操作员入口：直接调用 `v2.portal.admin` → 现有 Portal 内核（不联网、不起服务、不新增网络暴露面）。
不绕开审批状态机，不签发 FDE 批准票（只有 FDE 评估与 FDE Lead 首签，没有 client 决定命令）。

使用说明（默认 data-dir = <仓根>/var，与 Console 一致）：
    python scripts/fde_portal_admin.py release preview <engagement_id>
    python scripts/fde_portal_admin.py release publish <engagement_id> --published-by fde@local
    python scripts/fde_portal_admin.py invite issue <engagement_id> --email a@c.com --name 张三 \\
        --role client_reviewer [--approval-role business|risk] [--ttl-hours 24]
    python scripts/fde_portal_admin.py invite list <engagement_id>
    python scripts/fde_portal_admin.py invite revoke <invite_id> [--actor-email fde@local] [--reason ...]
    python scripts/fde_portal_admin.py evidence set-visibility <engagement_id> <evidence_id> --visibility client
    python scripts/fde_portal_admin.py cr list <engagement_id>
    python scripts/fde_portal_admin.py cr assess <engagement_id> <cr_id> --risk-tier high --impact-analysis "..."
    python scripts/fde_portal_admin.py cr assess <engagement_id> <cr_id> --risk-tier standard \\
        --impact-analysis "..." --catalog-ref std-export --catalog-version 2026.1
    python scripts/fde_portal_admin.py cr emergency-lead <engagement_id> <cr_id> --decision approved
    python scripts/fde_portal_admin.py cr post-review <engagement_id> <cr_id> \\
        --summary "复盘结论" --evidence-ref incident-42 [--evidence-ref postmortem-7]
    python scripts/fde_portal_admin.py status <engagement_id>

全局选项：`--data-dir PATH`、`--json`（机器可读输出；写在子命令前或后均可）。

安全口径：
- `invite issue` 的 raw token **只**出现在本次输出的 `invite_url` 里供操作员发送；
  不写任何文件 / 审计 / 日志（磁盘只存 sha256 哈希）。
- `invite list` 绝不返回 token / token_hash。
- `release preview` 只读，不写指针/快照/outbox；发布只能显式 `release publish`。
- TASK-088：`release preview` 只读展示 `publish_blockers`（紧急变更复盘逾期）；`release publish`
  遇到逾期阻塞返回清晰错误 + 非 0；`cr post-review` 只登记复盘结论（不可重复覆盖）。
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import urllib.parse
from pathlib import Path

#: 仓根（本文件在 `<仓根>/scripts/` 下 ⇒ 上一级）。
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.portal import admin  # noqa: E402
from v2.portal.models import PortalError  # noqa: E402
from v2.portal.snapshots import SnapshotError  # noqa: E402

#: 默认客户门户地址（与 Console portal-only 监听口径一致）
DEFAULT_PORTAL_BASE_URL = "http://127.0.0.1:18087"

EXIT_OK = 0
EXIT_ERROR = 2


# ---------------------------------------------------------------- 输出工具

def _force_utf8_streams() -> None:
    """Windows 终端默认 GBK ⇒ 汉字可能崩；仅在流不是 UTF-8 时包一层 UTF-8。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding in ("utf8", "utf_8"):
            continue
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            continue
        try:
            setattr(sys, name, io.TextIOWrapper(buffer, encoding="utf-8", errors="replace",
                                                line_buffering=True))
        except (ValueError, OSError):  # pragma: no cover - 极端环境兜底
            continue


def _emit_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _err(message: str) -> None:
    print(f"错误：{message}", file=sys.stderr)


def _build_invite_url(base_url: str, raw_token: str) -> str:
    """拼邀请链接：<base>/portal/?token=<raw>；B-010 剥离末尾重复 /portal 防双路径拼接。"""
    base = (base_url or DEFAULT_PORTAL_BASE_URL).strip().rstrip("/")
    while base.lower().endswith("/portal"):
        base = base[:-7].rstrip("/")
    query = urllib.parse.urlencode({"token": raw_token})
    return f"{base}/portal/?{query}"


# ---------------------------------------------------------------- 子命令实现

def _cmd_release_preview(args: argparse.Namespace) -> int:
    result = admin.release_preview(Path(args.data_dir), args.engagement_id)
    if args.json:
        _emit_json(result)
        return EXIT_OK
    pub = result["published"]
    print(f"engagement: {args.engagement_id}")
    if pub is None:
        print("当前发布: （无）")
    else:
        print(f"当前发布 sha: {pub['snapshot_sha256']}")
        print(f"  captured_at: {pub['captured_at']}  published_at: {pub['published_at'] or '-'}"
              f"  published_by: {pub['published_by'] or '-'}")
    print(f"候选 sha: {result['candidate_sha256']}")
    print(f"是否有变化: {'是' if result['changed'] else '否'}")
    cand = result["candidate"] or {}
    ard = cand.get("ard") or {}
    print("候选摘要（白名单字段计数）:")
    print(f"  ARD 版本: {ard.get('version', '-')}  AC 数: {len(cand.get('acceptance') or [])}"
          f"  证据数: {len(cand.get('evidence') or [])}")
    packet = cand.get("packet")
    print(f"  packet: {packet.get('status') if isinstance(packet, dict) else '-'}")
    # TASK-088：发布阻塞项（只读展示；逾期未复盘紧急变更会阻止 release publish）
    blockers = result.get("publish_blockers") or []
    if blockers:
        print("发布阻塞项（必须先补复盘后才能 release publish）:")
        for item in blockers:
            print(f"  - {item}")
    else:
        print("发布阻塞项: 无")
    return EXIT_OK


def _cmd_release_publish(args: argparse.Namespace) -> int:
    try:
        snap = admin.publish_release(Path(args.data_dir), args.engagement_id,
                                     published_by=args.published_by)
    except SnapshotError as exc:
        if exc.code == "emergency_post_review_overdue":
            # 清晰错误 + 非 0，不打印 traceback：先补紧急变更复盘
            _err(f"{exc.code}: {exc}")
            return EXIT_ERROR
        raise
    result = {"snapshot_sha256": snap.sha256, "captured_at": snap.captured_at,
              "published_by": args.published_by}
    if args.json:
        _emit_json(result)
        return EXIT_OK
    print(f"已发布 {args.engagement_id}: sha={snap.sha256} captured_at={snap.captured_at}")
    return EXIT_OK


def _cmd_invite_issue(args: argparse.Namespace) -> int:
    issued = admin.issue_client_invite(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        email=args.email,
        name=args.name,
        role=args.role,
        created_by=args.created_by,
        approval_role=args.approval_role or "",
        ttl_hours=args.ttl_hours,
    )
    invite_url = _build_invite_url(args.portal_base_url, issued.token)
    meta = admin.invite_meta(issued.invite)
    if args.json:
        # raw token 只经 invite_url 一次性输出；不另设 token 字段
        _emit_json({**meta, "invite_url": invite_url})
        return EXIT_OK
    print(f"已签发邀请: {meta['invite_id']}  role={meta['role']}"
          f"  approval_role={meta['approval_role'] or '-'}")
    print(f"  email: {meta['email']}  name: {meta['name']}  过期: {meta['expires_at']}")
    print("邀请链接（请直接发给客户，勿落盘/勿进日志）:")
    print(invite_url)
    return EXIT_OK


def _cmd_invite_list(args: argparse.Namespace) -> int:
    rows = admin.list_invites(Path(args.data_dir), args.engagement_id)
    if args.json:
        _emit_json({"engagement_id": args.engagement_id, "invites": rows})
        return EXIT_OK
    print(f"engagement: {args.engagement_id}  邀请数: {len(rows)}")
    for row in rows:
        state = "已撤销" if row["revoked_at"] else ("已使用" if row["used_at"] else "未使用")
        print(f"  {row['invite_id']}  {row['email']}  role={row['role']}"
              f"  approval_role={row['approval_role'] or '-'}  {state}"
              f"  过期: {row['expires_at']}")
    return EXIT_OK


def _cmd_account_revoke(args: argparse.Namespace) -> int:
    revoked = admin.revoke_portal_account(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        email=args.email,
        actor_email=args.actor_email,
        reason=args.reason,
    )
    payload = {"ok": True, "engagement_id": args.engagement_id, "email": args.email, "revoked": bool(revoked)}
    if args.json:
        _emit_json(payload)
        return EXIT_OK
    print(f"已处理账号撤销 {args.engagement_id} / {args.email}（revoked={revoked}）")
    return EXIT_OK


def _cmd_invite_revoke(args: argparse.Namespace) -> int:
    inv = admin.revoke_client_invite(Path(args.data_dir), args.invite_id,
                                     actor_email=args.actor_email, reason=args.reason)
    meta = admin.invite_meta(inv)
    if args.json:
        _emit_json(meta)
        return EXIT_OK
    print(f"已撤销邀请 {meta['invite_id']}  revoked_at={meta['revoked_at']}")
    return EXIT_OK


def _cmd_evidence_set_visibility(args: argparse.Namespace) -> int:
    ev = admin.set_evidence_visibility(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        evidence_id=args.evidence_id,
        visibility=args.visibility,
        actor_email=args.actor_email,
    )
    if args.json:
        _emit_json({"evidence": ev.as_dict()})
        return EXIT_OK
    print(f"证据 {ev.evidence_id} 可见性已设为 {ev.visibility}（尚未发布；需 release publish 才生效）")
    return EXIT_OK


def _cmd_cr_list(args: argparse.Namespace) -> int:
    rows = admin.list_change_requests(Path(args.data_dir), args.engagement_id)
    if args.json:
        _emit_json({"engagement_id": args.engagement_id, "change_requests": rows})
        return EXIT_OK
    print(f"engagement: {args.engagement_id}  CR 数: {len(rows)}")
    for cr in rows:
        # TASK-088：emergency 且已批准时附带复盘期限/是否已复盘（只显示是否与期限，不回显正文）
        extra = ""
        if cr.get("risk_tier") == "emergency" and cr.get("post_review_due_at"):
            reviewed = "已复盘" if (cr.get("post_review") or {}).get("reviewed_at") else "未复盘"
            extra = f"  post_review_due_at={cr['post_review_due_at']}  {reviewed}"
        print(f"  {cr['cr_id']}  status={cr['status']}  risk_tier={cr['risk_tier'] or '-'}"
              f"  title={cr['title']}{extra}")
    return EXIT_OK


def _cmd_cr_assess(args: argparse.Namespace) -> int:
    cr = admin.assess_change_request_as_fde(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        cr_id=args.cr_id,
        risk_tier=args.risk_tier,
        impact_analysis=args.impact_analysis,
        catalog_ref=args.catalog_ref,
        catalog_version=args.catalog_version,
        actor_email=args.actor_email,
    )
    data = cr.as_dict()
    if args.json:
        _emit_json(data)
        return EXIT_OK
    print(f"CR {data['cr_id']} 已评估: status={data['status']} risk_tier={data['risk_tier']}")
    if data.get("catalog_ref"):
        print(f"  预授权目录: catalog_ref={data['catalog_ref']}"
              f"  catalog_version={data['catalog_version']}")
    if data.get("post_review_due_at"):
        print(f"  复盘期限: {data['post_review_due_at']}（紧急变更批准后 24h 内需登记复盘）")
    return EXIT_OK


def _cmd_cr_emergency_lead(args: argparse.Namespace) -> int:
    cr = admin.emergency_lead_decide(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        cr_id=args.cr_id,
        decision=args.decision,
        comment=args.comment,
        actor_email=args.actor_email,
    )
    data = cr.as_dict()
    if args.json:
        _emit_json(data)
        return EXIT_OK
    print(f"CR {data['cr_id']} FDE Lead 首签: decision={args.decision} status={data['status']}")
    return EXIT_OK


def _cmd_cr_post_review(args: argparse.Namespace) -> int:
    """TASK-088：登记已批准紧急 CR 的 24h 复盘结论（不可重复覆盖）。"""
    cr = admin.record_emergency_post_review(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        cr_id=args.cr_id,
        summary=args.summary,
        evidence_refs=list(args.evidence_ref or []),
        actor_email=args.actor_email,
        actor_role=args.actor_role,
    )
    data = cr.as_dict()
    if args.json:
        _emit_json(data)
        return EXIT_OK
    pr = data.get("post_review") or {}
    refs = pr.get("evidence_refs") or []
    print(f"CR {data['cr_id']} 紧急变更复盘已登记: status={data['status']}"
          f"  reviewed_by={pr.get('reviewed_by', '-')}  reviewed_at={pr.get('reviewed_at', '-')}"
          f"  引用数={len(refs)}")
    return EXIT_OK


def _cmd_cr_draft_for_client(args: argparse.Namespace) -> int:
    cr = admin.draft_change_request_for_client_as_fde(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        on_behalf_of_email=args.on_behalf_of,
        title=args.title,
        description=args.description,
        risk_tier=args.risk_tier,
        impact_analysis=args.impact_analysis,
        rationale=args.rationale,
        expected_date=args.expected_date,
        affected_ac_ids=list(args.ac or []),
        catalog_ref=args.catalog_ref,
        catalog_version=args.catalog_version,
        actor_email=args.actor_email,
        actor_role=args.actor_role,
    )
    if args.json:
        _emit_json(cr.as_dict())
        return EXIT_OK
    print(f"已代客起草变更单：{cr.cr_id}（status={cr.status}，on_behalf_of={cr.on_behalf_of_email}）")
    return EXIT_OK


def _cmd_go_live_code_issue(args: argparse.Namespace) -> int:
    issued = admin.issue_offline_go_live_code(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        email=args.email,
        step=args.step,
        snapshot_sha256=args.snapshot_sha256,
        issued_by=args.issued_by,
        ttl_minutes=args.ttl_minutes,
    )
    payload = {
        "code_id": issued.code_id,
        "code": issued.code,
        "engagement_id": issued.engagement_id,
        "email": issued.email,
        "step": issued.step,
        "snapshot_sha256": issued.snapshot_sha256,
        "expires_at": issued.expires_at,
    }
    if args.json:
        _emit_json(payload)
        return EXIT_OK
    print("已签发离线 Go-Live 双签核验码（仅显示一次）：")
    print(f"  code_id: {issued.code_id}")
    print(f"  code:    {issued.code}")
    print(f"  step:    {issued.step} ({issued.email}) · 过期：{issued.expires_at}")
    return EXIT_OK


def _cmd_status(args: argparse.Namespace) -> int:
    result = admin.portal_status(Path(args.data_dir), args.engagement_id)
    if args.json:
        _emit_json(result)
        return EXIT_OK
    r = result["readiness"]
    print(f"engagement: {args.engagement_id}")
    print(f"已发布 sha: {result['snapshot_sha256'] or '（无）'}")
    if result.get("published_at"):
        print(f"published_at: {result['published_at']}")
    print(f"readiness: published={r.get('published')} ready={r.get('ready')}"
          f" go_live={r.get('go_live_state')} AC {r.get('ac_approved')}/{r.get('ac_total')}"
          f"（pending={r.get('ac_pending')} rejected={r.get('ac_rejected')}"
          f" outdated={r.get('ac_outdated')}）")
    if r.get("emergency_overdue"):
        print("紧急变更复盘逾期: " + ", ".join(r.get("emergency_post_review_overdue") or []))
    return EXIT_OK


# ---------------------------------------------------------------- 参数解析

def _add_global_options(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    """给子命令也挂上全局选项（default=SUPPRESS，避免覆盖写在子命令之前的全局值）。"""
    kw = {"default": argparse.SUPPRESS} if suppress_defaults else {}
    parser.add_argument("--data-dir", help="数据目录（缺省 <仓根>/var，与 Console 一致）", **kw)
    parser.add_argument("--json", action="store_true", help="机器可读 JSON 输出", **kw)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_portal_admin",
        description="FDE Portal 最小操作面 CLI（发布 / 邀请 / 证据可见性 / CR / 状态；本地操作）",
    )
    _add_global_options(parser, suppress_defaults=False)
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    # ---- release
    p_release = sub.add_parser(
        "release",
        help="发布：preview（只读预览 + publish_blockers）/ publish（显式发布；逾期复盘会阻塞）")
    _add_global_options(p_release, suppress_defaults=True)
    rel_sub = p_release.add_subparsers(dest="release_command", required=True, metavar="<action>")
    p = rel_sub.add_parser("preview", help="只读预览当前已发布版本、白名单候选与 publish_blockers")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_release_preview)
    p = rel_sub.add_parser("publish", help="显式发布当前白名单候选（写快照 + 更新指针）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--published-by", default="fde@local")
    p.set_defaults(func=_cmd_release_publish)

    # ---- invite
    p_invite = sub.add_parser("invite", help="客户邀请：issue（签发）/ list（列表）/ revoke（撤销）")
    _add_global_options(p_invite, suppress_defaults=True)
    inv_sub = p_invite.add_subparsers(dest="invite_command", required=True, metavar="<action>")
    p = inv_sub.add_parser("issue", help="签发客户邀请（输出 invite_url，raw token 不落盘）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--email", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--role", required=True, choices=("client_reviewer", "client_approver"))
    p.add_argument("--approval-role", default="", choices=("", "business", "risk"))
    p.add_argument("--created-by", default="fde@local")
    p.add_argument("--portal-base-url", default=DEFAULT_PORTAL_BASE_URL)
    p.add_argument("--ttl-hours", type=float, default=None)
    p.set_defaults(func=_cmd_invite_issue)
    p = inv_sub.add_parser("list", help="列出邀请元数据（绝无 token / token_hash）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_invite_list)
    p = inv_sub.add_parser("revoke", help="撤销邀请（连带撤销其会话）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("invite_id")
    p.add_argument("--actor-email", default="fde@local")
    p.add_argument("--reason", default="")
    p.set_defaults(func=_cmd_invite_revoke)

    # ---- evidence
    p_ev = sub.add_parser("evidence", help="证据：set-visibility（internal/client，不自动发布）")
    _add_global_options(p_ev, suppress_defaults=True)
    ev_sub = p_ev.add_subparsers(dest="evidence_command", required=True, metavar="<action>")
    p = ev_sub.add_parser("set-visibility", help="切换证据可见性（写审计；不自动发布）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("evidence_id")
    p.add_argument("--visibility", required=True, choices=("client", "internal"))
    p.add_argument("--actor-email", default="fde@local")
    p.set_defaults(func=_cmd_evidence_set_visibility)

    # ---- cr
    p_cr = sub.add_parser(
        "cr",
        help="Change Request：list / assess（FDE 评估）/ emergency-lead（Lead 首签）/ post-review（紧急复盘）")
    _add_global_options(p_cr, suppress_defaults=True)
    cr_sub = p_cr.add_subparsers(dest="cr_command", required=True, metavar="<action>")
    p = cr_sub.add_parser("list", help="列出该 engagement 的 CR")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_cr_list)
    p = cr_sub.add_parser(
        "assess",
        help="FDE 影响评估（actor_role 固定 fde）；standard 需 --catalog-ref 与 --catalog-version")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("cr_id")
    p.add_argument("--risk-tier", required=True, choices=("standard", "normal", "high", "emergency"))
    p.add_argument("--impact-analysis", required=True)
    p.add_argument("--catalog-ref", default="", help="standard 档：标准预授权目录条目 id")
    p.add_argument("--catalog-version", default="", help="standard 档：标准预授权目录 version")
    p.add_argument("--actor-email", default="fde@local")
    p.set_defaults(func=_cmd_cr_assess)
    p = cr_sub.add_parser("emergency-lead", help="紧急 CR 的 FDE Lead 首签（actor_role 固定 fde_lead）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("cr_id")
    p.add_argument("--decision", default="approved", choices=("approved", "rejected"))
    p.add_argument("--comment", default="")
    p.add_argument("--actor-email", default="fde-lead@local")
    p.set_defaults(func=_cmd_cr_emergency_lead)
    p = cr_sub.add_parser(
        "post-review",
        help="登记已批准紧急 CR 的 24h 复盘结论（--evidence-ref 至少一个、可重复；不可重复登记）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("cr_id")
    p.add_argument("--summary", required=True, help="复盘结论摘要")
    p.add_argument("--evidence-ref", action="append", required=True, dest="evidence_ref",
                   help="复盘证据引用（至少一个；可重复传多次）")
    p.add_argument("--actor-email", default="fde@local")
    p.add_argument("--actor-role", default="fde", choices=("fde", "fde_lead"))
    p.set_defaults(func=_cmd_cr_post_review)
    p = cr_sub.add_parser(
        "draft-for-client",
        help="FDE 代客起草并评估 CR 交客户老板独立审批（v4.4 D-048 双主体留痕）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--on-behalf-of", required=True, help="被代表的客户邮箱")
    p.add_argument("--title", required=True)
    p.add_argument("--description", required=True)
    p.add_argument("--risk-tier", default="normal", choices=("standard", "normal", "high", "emergency"))
    p.add_argument("--impact-analysis", required=True)
    p.add_argument("--rationale", default="")
    p.add_argument("--expected-date", default="")
    p.add_argument("--ac", action="append", default=[])
    p.add_argument("--catalog-ref", default="")
    p.add_argument("--catalog-version", default="")
    p.add_argument("--actor-email", default="fde@local")
    p.add_argument("--actor-role", default="fde", choices=("fde", "fde_lead"))
    p.set_defaults(func=_cmd_cr_draft_for_client)

    # ---- go-live-code（无公网 SMTP 离线双签核验码）
    p_glc = sub.add_parser("go-live-code", help="离线 Go-Live 双签核验码：issue（绑定快照与步骤的一次性核验码）")
    _add_global_options(p_glc, suppress_defaults=True)
    glc_sub = p_glc.add_subparsers(dest="glc_command", required=True, metavar="<action>")
    p = glc_sub.add_parser("issue", help="为当前已发布快照签发绑定式离线 Go-Live 核验码（raw code 仅显示一次）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--email", required=True)
    p.add_argument("--step", required=True, choices=("business", "risk"))
    p.add_argument("--snapshot-sha256", default="")
    p.add_argument("--issued-by", default="fde@local")
    p.add_argument("--ttl-minutes", type=int, default=120)
    p.set_defaults(func=_cmd_go_live_code_issue)

    # ---- account（显式客户账号撤销，无视过期邀请清理）
    p_acc = sub.add_parser("account", help="客户自助续登账号治理：revoke（显式撤销账号与活跃会话）")
    _add_global_options(p_acc, suppress_defaults=True)
    acc_sub = p_acc.add_subparsers(dest="account_command", required=True, metavar="<action>")
    p = acc_sub.add_parser("revoke", help="显式撤销客户自助续登账号及该邮箱全部活跃会话")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--email", required=True)
    p.add_argument("--actor-email", default="fde@local")
    p.add_argument("--reason", default="")
    p.set_defaults(func=_cmd_account_revoke)

    # ---- status
    p = sub.add_parser("status", help="查看已发布 sha + readiness（只读）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：成功 exit 0；参数/内核错误 → stderr 简洁错误 + 非 0（不泄露 traceback）。"""
    _force_utf8_streams()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse 的 --help / 参数错误
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR

    if not hasattr(args, "data_dir") or args.data_dir is None:
        args.data_dir = str(REPO_ROOT / "var")
    if not hasattr(args, "json"):
        args.json = False

    data_dir = Path(args.data_dir)
    if not data_dir.is_dir():
        _err(f"数据目录不存在：{data_dir}")
        return EXIT_ERROR

    try:
        return int(args.func(args))
    except PortalError as exc:
        _err(f"{getattr(exc, 'code', 'error')}: {exc}")
        return EXIT_ERROR
    except (ValueError, KeyError, TypeError, OSError) as exc:
        _err(str(exc))
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
