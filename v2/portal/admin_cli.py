"""可安装版 FDE Portal 管理 CLI（v4.5.1 从 scripts/fde_portal_admin.py 收口进 v2 包）。

说明：
- 随 `v2*` wheel 自动打包，纯 `pip/uv` 安装环境无源码仓 `scripts/` 目录亦可直接通过
  `bandi release / invite / evidence / cr / go-live-code / account / portal-status` 调用；
- `scripts/fde_portal_admin.py` 保留 100% 向后兼容薄入口壳。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import urllib.parse
from pathlib import Path
from typing import Sequence

from v2.portal import admin
from v2.portal.models import PortalError
from v2.portal.snapshots import SnapshotError, SnapshotStale

DEFAULT_PORTAL_BASE_URL = "http://127.0.0.1:18087"
EXIT_OK = 0
EXIT_ERROR = 2


def _default_data_dir() -> Path:
    env_dir = str(os.environ.get("BANDI_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "pyproject.toml").is_file():
        return repo_root / "var"
    return Path.cwd() / "var"


def _force_utf8_streams() -> None:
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
            setattr(
                sys,
                name,
                io.TextIOWrapper(buffer, encoding="utf-8", errors="replace", line_buffering=True),
            )
        except (ValueError, OSError):  # pragma: no cover
            continue


def _emit_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _err(message: str) -> None:
    print(f"错误：{message}", file=sys.stderr)


def _build_invite_url(base_url: str, raw_token: str) -> str:
    """拼邀请链接：<base>/portal/?token=<raw>；剥离末尾重复 /portal 防双路径拼接。"""
    base = (base_url or DEFAULT_PORTAL_BASE_URL).strip().rstrip("/")
    while base.lower().endswith("/portal"):
        base = base[:-7].rstrip("/")
    query = urllib.parse.urlencode({"token": raw_token})
    return f"{base}/portal/?{query}"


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
        print(
            f"  captured_at: {pub['captured_at']}  published_at: {pub['published_at'] or '-'}"
            f"  published_by: {pub['published_by'] or '-'}"
        )
    print(f"候选 sha: {result['candidate_sha256']}")
    print(f"是否有变化: {'是' if result['changed'] else '否'}")
    cand = result["candidate"] or {}
    ard = cand.get("ard") or {}
    print("候选摘要（白名单字段计数）:")
    print(
        f"  ARD 版本: {ard.get('version', '-')}  AC 数: {len(cand.get('acceptance') or [])}"
        f"  证据数: {len(cand.get('evidence') or [])}"
    )
    packet = cand.get("packet")
    print(f"  packet: {packet.get('status') if isinstance(packet, dict) else '-'}")
    blockers = result.get("publish_blockers") or []
    if blockers:
        print("发布阻塞项（必须先补复盘后才能 release publish）:")
        for item in blockers:
            print(f"  - {item}")
    else:
        print("发布阻塞项: 无")
    return EXIT_OK


def _cmd_release_publish(args: argparse.Namespace) -> int:
    expected_sha = str(getattr(args, "expected_candidate_sha256", "") or "").strip().lower()
    try:
        snap = admin.publish_release(
            Path(args.data_dir),
            args.engagement_id,
            published_by=args.published_by,
            expected_candidate_sha256=expected_sha,
        )
    except SnapshotStale:
        _err("snapshot_stale: 预览后的候选快照已发生变化，请重新 preview 核对后再发布")
        return EXIT_ERROR
    except SnapshotError as exc:
        if exc.code == "emergency_post_review_overdue":
            _err(f"{exc.code}: {exc}")
            return EXIT_ERROR
        raise
    result = {
        "snapshot_sha256": snap.sha256,
        "captured_at": snap.captured_at,
        "published_by": args.published_by,
    }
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
        _emit_json({**meta, "invite_url": invite_url})
        return EXIT_OK
    print(
        f"已签发邀请: {meta['invite_id']}  role={meta['role']}"
        f"  approval_role={meta['approval_role'] or '-'}"
    )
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
        print(
            f"  {row['invite_id']}  {row['email']}  role={row['role']}"
            f"  approval_role={row['approval_role'] or '-'}  {state}"
            f"  过期: {row['expires_at']}"
        )
    return EXIT_OK


def _cmd_account_revoke(args: argparse.Namespace) -> int:
    revoked = admin.revoke_portal_account(
        Path(args.data_dir),
        engagement_id=args.engagement_id,
        email=args.email,
        actor_email=args.actor_email,
        reason=args.reason,
    )
    payload = {
        "ok": True,
        "engagement_id": args.engagement_id,
        "email": args.email,
        "revoked": bool(revoked),
    }
    if args.json:
        _emit_json(payload)
        return EXIT_OK
    print(f"已处理账号撤销 {args.engagement_id} / {args.email}（revoked={revoked}）")
    return EXIT_OK


def _cmd_invite_revoke(args: argparse.Namespace) -> int:
    inv = admin.revoke_client_invite(
        Path(args.data_dir),
        args.invite_id,
        actor_email=args.actor_email,
        reason=args.reason,
    )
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
        extra = ""
        if cr.get("risk_tier") == "emergency" and cr.get("post_review_due_at"):
            reviewed = "已复盘" if (cr.get("post_review") or {}).get("reviewed_at") else "未复盘"
            extra = f"  post_review_due_at={cr['post_review_due_at']}  {reviewed}"
        print(
            f"  {cr['cr_id']}  status={cr['status']}  risk_tier={cr['risk_tier'] or '-'}"
            f"  title={cr['title']}{extra}"
        )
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
        print(
            f"  预授权目录: catalog_ref={data['catalog_ref']}"
            f"  catalog_version={data['catalog_version']}"
        )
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
    print(
        f"CR {data['cr_id']} 紧急变更复盘已登记: status={data['status']}"
        f"  reviewed_by={pr.get('reviewed_by', '-')}  reviewed_at={pr.get('reviewed_at', '-')}"
        f"  引用数={len(refs)}"
    )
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


def _cmd_export_review_pack(args: argparse.Namespace) -> int:
    from v2.portal import offline_review_pack as orp_mod

    out_path = Path(args.out).resolve() if str(getattr(args, "out", "") or "").strip() else None
    res = orp_mod.export_offline_review_pack(
        Path(args.data_dir),
        args.engagement_id,
        out_path=out_path,
        exported_by=str(getattr(args, "exported_by", "fde@local") or "fde@local"),
    )
    if out_path is None:
        default_out = Path.cwd() / str(res["filename"])
        default_out.write_bytes(bytes(res["zip_bytes"]))
        res["saved_path"] = str(default_out.resolve())
    public_res = {k: v for k, v in res.items() if k != "zip_bytes"}
    if args.json:
        _emit_json(public_res)
        return EXIT_OK
    print(f"已导出离线验收包：{public_res['saved_path']}")
    print(
        f"  engagement={public_res['engagement_id']} snapshot={public_res['snapshot_sha256'][:12]}…"
        f" files={public_res['file_count']} assets={public_res['asset_count']} sha256={public_res['zip_sha256'][:16]}…"
    )
    return EXIT_OK


def _cmd_import_receipt(args: argparse.Namespace) -> int:
    from v2.portal import offline_review_pack as orp_mod

    receipt_path = Path(args.receipt).resolve()
    if not receipt_path.is_file():
        _err(f"回执文件不存在：{receipt_path}")
        return EXIT_ERROR
    res = orp_mod.import_offline_review_receipt(
        Path(args.data_dir),
        args.engagement_id,
        receipt_path,
        imported_by=str(getattr(args, "imported_by", "fde@local") or "fde@local"),
    )
    if args.json:
        _emit_json(res)
        return EXIT_OK
    print(
        f"已原子入账客户离线签收回执：{res['engagement_id']}（签署人 {res['signer_name']} <{res['signer_email']}>，"
        f"AC {res['ac_imported_count']} 条，终验={'已记录' if res['final_signoff_recorded'] else '未含'}，"
        f"readiness.ready={res['readiness'].get('ready')}）"
    )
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
    print(
        f"readiness: published={r.get('published')} ready={r.get('ready')}"
        f" go_live={r.get('go_live_state')} AC {r.get('ac_approved')}/{r.get('ac_total')}"
        f"（pending={r.get('ac_pending')} rejected={r.get('ac_rejected')}"
        f" outdated={r.get('ac_outdated')}）"
    )
    if r.get("emergency_overdue"):
        print("紧急变更复盘逾期: " + ", ".join(r.get("emergency_post_review_overdue") or []))
    return EXIT_OK


def _add_global_options(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    kw = {"default": argparse.SUPPRESS} if suppress_defaults else {}
    parser.add_argument("--data-dir", help="数据目录（缺省 <工作区>/var，与 Console 一致）", **kw)
    parser.add_argument("--json", action="store_true", help="机器可读 JSON 输出", **kw)


def build_parser(*, prog: str = "fde_portal_admin") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="FDE 客户门户管理 CLI（发布 / 邀请 / 证据可见性 / 变更单 / 状态）",
    )
    _add_global_options(parser, suppress_defaults=False)
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    p_release = sub.add_parser("release", help="发布：preview（只读预览）/ publish（显式发布快照）")
    _add_global_options(p_release, suppress_defaults=True)
    rel_sub = p_release.add_subparsers(dest="release_command", required=True, metavar="<action>")
    p = rel_sub.add_parser("preview", help="只读预览当前已发布版本、白名单候选与发布阻塞项")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_release_preview)
    p = rel_sub.add_parser("publish", help="显式发布当前白名单候选（写不可变快照并更新指针）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--published-by", default="fde@local")
    p.add_argument("--expected-candidate-sha256", default="", help="可选锁定预览时的候选快照 SHA-256 防版本漂移")
    p.set_defaults(func=_cmd_release_publish)

    p_invite = sub.add_parser("invite", help="客户邀请：issue（签发）/ list（列表）/ revoke（撤销）")
    _add_global_options(p_invite, suppress_defaults=True)
    inv_sub = p_invite.add_subparsers(dest="invite_command", required=True, metavar="<action>")
    p = inv_sub.add_parser("issue", help="签发客户邀请（输出一次性邀请链接，token 原文不落盘）")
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
    p = inv_sub.add_parser("list", help="列出邀请元数据（不含任何令牌）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_invite_list)
    p = inv_sub.add_parser("revoke", help="撤销邀请并级联失效其活跃会话")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("invite_id")
    p.add_argument("--actor-email", default="fde@local")
    p.add_argument("--reason", default="")
    p.set_defaults(func=_cmd_invite_revoke)

    p_ev = sub.add_parser("evidence", help="证据：set-visibility（切换 internal/client 可见性）")
    _add_global_options(p_ev, suppress_defaults=True)
    ev_sub = p_ev.add_subparsers(dest="evidence_command", required=True, metavar="<action>")
    p = ev_sub.add_parser("set-visibility", help="切换证据可见性（仅更新状态，需发布快照后对外生效）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("evidence_id")
    p.add_argument("--visibility", required=True, choices=("client", "internal"))
    p.add_argument("--actor-email", default="fde@local")
    p.set_defaults(func=_cmd_evidence_set_visibility)

    p_cr = sub.add_parser("cr", help="变更单：list / assess / emergency-lead / post-review / draft-for-client")
    _add_global_options(p_cr, suppress_defaults=True)
    cr_sub = p_cr.add_subparsers(dest="cr_command", required=True, metavar="<action>")
    p = cr_sub.add_parser("list", help="列出该项目全部变更单")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_cr_list)
    p = cr_sub.add_parser("assess", help="FDE 风险分级与影响评估")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("cr_id")
    p.add_argument("--risk-tier", required=True, choices=("standard", "normal", "high", "emergency"))
    p.add_argument("--impact-analysis", required=True)
    p.add_argument("--catalog-ref", default="", help="standard 档：标准预授权目录条目 ID")
    p.add_argument("--catalog-version", default="", help="standard 档：标准预授权目录版本")
    p.add_argument("--actor-email", default="fde@local")
    p.set_defaults(func=_cmd_cr_assess)
    p = cr_sub.add_parser("emergency-lead", help="紧急变更 FDE Lead 首签")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("cr_id")
    p.add_argument("--decision", default="approved", choices=("approved", "rejected"))
    p.add_argument("--comment", default="")
    p.add_argument("--actor-email", default="fde-lead@local")
    p.set_defaults(func=_cmd_cr_emergency_lead)
    p = cr_sub.add_parser("post-review", help="登记已批准紧急变更的 24 小时复盘结论")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("cr_id")
    p.add_argument("--summary", required=True, help="复盘结论摘要")
    p.add_argument("--evidence-ref", action="append", required=True, dest="evidence_ref", help="复盘证据引用（可重复）")
    p.add_argument("--actor-email", default="fde@local")
    p.add_argument("--actor-role", default="fde", choices=("fde", "fde_lead"))
    p.set_defaults(func=_cmd_cr_post_review)
    p = cr_sub.add_parser("draft-for-client", help="FDE 代客起草并评估变更单交客户审批人独立审批")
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

    p_glc = sub.add_parser("go-live-code", help="离线上线双签核验码：issue")
    _add_global_options(p_glc, suppress_defaults=True)
    glc_sub = p_glc.add_subparsers(dest="glc_command", required=True, metavar="<action>")
    p = glc_sub.add_parser("issue", help="为当前已发布快照签发绑定式离线核验码")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--email", required=True)
    p.add_argument("--step", required=True, choices=("business", "risk"))
    p.add_argument("--snapshot-sha256", default="")
    p.add_argument("--issued-by", default="fde@local")
    p.add_argument("--ttl-minutes", type=int, default=120)
    p.set_defaults(func=_cmd_go_live_code_issue)

    p_acc = sub.add_parser("account", help="客户自助续登账号治理：revoke")
    _add_global_options(p_acc, suppress_defaults=True)
    acc_sub = p_acc.add_subparsers(dest="account_command", required=True, metavar="<action>")
    p = acc_sub.add_parser("revoke", help="撤销客户自助续登账号及该邮箱全部活跃会话")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--email", required=True)
    p.add_argument("--actor-email", default="fde@local")
    p.add_argument("--reason", default="")
    p.set_defaults(func=_cmd_account_revoke)

    p = sub.add_parser("export-review-pack", help="导出零公网离线验收包（.bandi-review.zip）供双击桌面端验货")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--out", default="", help="输出 .bandi-review.zip 路径（默认当前目录）")
    p.add_argument("--exported-by", default="fde@local")
    p.set_defaults(func=_cmd_export_review_pack)

    p = sub.add_parser("import-receipt", help="校验并原子入账客户离线签收回执（.bandi-receipt.json）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.add_argument("--receipt", required=True, help="客户发回的 .bandi-receipt.json 文件路径")
    p.add_argument("--imported-by", default="fde@local")
    p.set_defaults(func=_cmd_import_receipt)

    p = sub.add_parser("status", help="查看已发布快照指纹与客户签收就绪度（只读）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("engagement_id")
    p.set_defaults(func=_cmd_status)

    return parser


def main(argv: Sequence[str] | None = None, *, prog: str = "fde_portal_admin") -> int:
    """CLI 入口：成功 exit 0；参数/内核错误 → stderr 简洁错误 + 非 0。"""
    _force_utf8_streams()
    parser = build_parser(prog=prog)
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR

    if not hasattr(args, "data_dir") or args.data_dir is None:
        args.data_dir = str(_default_data_dir())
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


__all__ = [
    "DEFAULT_PORTAL_BASE_URL",
    "EXIT_OK",
    "EXIT_ERROR",
    "_build_invite_url",
    "build_parser",
    "main",
]
