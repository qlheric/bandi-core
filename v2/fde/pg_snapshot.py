"""PostgreSQL / SQLite-HA 逻辑快照导出、File→PG 无损迁移与真目标恢复内核（v3.5.0）。

从 `v2/fde/pg_repository.py` 抽离并加固，严守反证 1 三道安全硬锁：
1. **单向依赖与零破坏**：`pg_repository.py` 保持全部公开方法签名 100% 向后兼容；
2. **File → PG 16 域无损迁移（`migrate_file_to_ha_repository`）**：
   - 先在 `portal → fde` 统一锁序内做只读预检（验证所有 `events.jsonl` 哈希链、Portal 快照 SHA-256、JSON 合法性）；
   - 覆盖全部持久化热状态命名空间（engagement / ard / evidence / packet / intake / governance_tier /
     team_operators / worker_job + bandi_run_events / mcp_proposal / portal_snapshot /
     portal_release_pointer / portal_approval / portal_cr / portal_upload / trail_review / bandi_event_chain），
     刻意排除在线易失认证会话（`browser_auth` / `portal_session` / `portal_invite` / `portal_otp` / `mcp_session`）；
   - 目标库必须为空（`target_not_empty` fail-closed）；写入走单事务全成或全回滚，迁完在目标库上逐项目重验哈希链；
3. **真目标灾备恢复（`restore_backup_to_target`）**：
   - 写入目标前先在隔离沙箱完成 100% 备份包验真（Zip Slip/Bomb、成员 SHA-256、整包哈希、版本降级拦截、事件链验签）；
   - 目标库/目标目录非空一律 fail-closed 拒绝（绝不提供误删生产库的覆写开关）；
   - 单事务全量落库 + 恢复后在目标库重跑 `load_engagement` 与 `verify_events` 复核；同时支持将 v1 File-First 备份包直接恢复进全新 PG16 实例。
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import zipfile
from typing import Any, Callable, Mapping, Sequence

from v2.portal import snapshots as portal_snapshots
from v2.portal import store as portal_store

from . import airgap_ops
from . import blob_store as fde_blob_store
from . import events as fde_events
from . import state_io
from . import store as fde_store
from .fs_lock import process_file_lock
from .models import ARD, Evidence, GoLivePacket

_MIGRATE_EXCLUDED_NAMESPACES: frozenset[str] = frozenset(
    {
        "browser_auth",
        "portal_session",
        "portal_invite",
        "portal_otp",
        "mcp_session",
        "oidc_state",
    }
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_load_json_dict(path: Path, *, label: str) -> dict[str, Any]:
    from .pg_repository import HaStorageError

    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HaStorageError("corrupt", f"源文件损坏（{label}）：{exc}") from exc
    if not isinstance(parsed, dict):
        raise HaStorageError("corrupt", f"源文件非 JSON 对象：{label}")
    return parsed


# ==============================================================================
# 1. 原生快照导出与分批恢复（由 PostgresStateRepository 委托调用）
# ==============================================================================


def export_engagement_to_files(repo: Any, engagement_id: str, out_data_dir: Path) -> dict[str, Any]:
    """将关系型库内指定项目及事件哈希链无损导出至 File-First 目录，供离线归档验真。"""
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    eng = repo.load_engagement(eid)
    target_root = Path(out_data_dir)
    fde_store.save_engagement(target_root, eng)

    detail = repo.get_engagement_detail(eid)
    if isinstance(detail.get("ard"), dict):
        ard_data = dict(detail["ard"])
        ard_data["non_goals"] = tuple(ard_data.get("non_goals") or ())
        ard_data["assumptions"] = tuple(ard_data.get("assumptions") or ())
        from .models import AcceptanceCriterion

        ac_fields = set(AcceptanceCriterion.__dataclass_fields__)
        ard_data["acceptance"] = tuple(
            AcceptanceCriterion(**{k: v for k, v in row.items() if k in ac_fields})
            for row in ard_data.get("acceptance") or ()
            if isinstance(row, dict)
        )
        fde_store.save_ard(target_root, ARD(**ard_data))
    for ev_dict in detail.get("evidence") or []:
        if not isinstance(ev_dict, dict):
            continue
        ev_copy = dict(ev_dict)
        ev_copy["ac_ids"] = tuple(ev_copy.get("ac_ids") or ())
        fde_store.save_evidence(target_root, Evidence(**ev_copy))
    if isinstance(detail.get("packet"), dict):
        pk_copy = dict(detail["packet"])
        pk_copy["evidence_ids"] = tuple(pk_copy.get("evidence_ids") or ())
        pk_copy["signoffs"] = tuple(pk_copy.get("signoffs") or ())
        fde_store.save_packet(target_root, GoLivePacket(**pk_copy))

    chain = repo.load_event_chain(eid)
    if chain:
        log_path = fde_events.event_log_path(target_root, eid)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [_canonical_json(rec) for rec in chain]
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 同步导出评测、黄金回归用例与影子对比报告（精确原始字节保真）
    eng_out = fde_store.engagement_dir(target_root, eid)
    eval_docs_exported = 0
    for ns_name, rel_dir in (
        ("eval_run_doc", "eval-runs"),
        ("golden_eval_case", "eval-runs/golden-cases"),
        ("shadow_diff_report", "eval-runs/shadow-diffs"),
    ):
        for dkey, wrapper in repo.list_documents(ns_name, engagement_id=eid):
            raw_text = wrapper.get("_raw_utf8") if isinstance(wrapper, Mapping) else None
            if not isinstance(raw_text, str):
                continue
            stem = dkey.split(":", 1)[1] if ":" in dkey else dkey
            stem = fde_store.validate_safe_id(stem, f"{ns_name}.id")
            out_f = eng_out / rel_dir / f"{stem}.json"
            out_f.parent.mkdir(parents=True, exist_ok=True)
            out_f.write_bytes(raw_text.encode("utf-8"))
            eval_docs_exported += 1
    ev_idx_rows, _ = repo.read_run_events_after(eid, f"{state_io.STREAM_PREFIX}eval_runs_index:default", after_seq=0)
    if ev_idx_rows:
        idx_out = eng_out / "eval-runs" / "index.jsonl"
        idx_out.parent.mkdir(parents=True, exist_ok=True)
        idx_lines = [
            json.dumps(r.get("_item"), ensure_ascii=False, sort_keys=True)
            for r in ev_idx_rows
            if isinstance(r, Mapping) and isinstance(r.get("_item"), Mapping)
        ]
        if idx_lines:
            idx_out.write_text("\n".join(idx_lines) + "\n", encoding="utf-8")

    # 同步导出 v4.4 Change 2 持久化域（条款注册表、客户账号、离线码、里程碑与沙箱原型）
    import base64 as _b64

    cl_doc = repo.get_document("clause_registry", eid)
    if isinstance(cl_doc, Mapping):
        (eng_out / "clause-registry.json").write_text(
            json.dumps(dict(cl_doc), ensure_ascii=False, indent=2), encoding="utf-8"
        )
    # 同步导出 v4.4 Change 3 持久化域（代码出口策略与切服黑窗）
    for ns_l2, fname_l2 in (("egress_policy", "egress-policy.json"), ("cutover_windows", "cutover-windows.json")):
        l2_doc = repo.get_document(ns_l2, eid)
        if isinstance(l2_doc, Mapping):
            (eng_out / fname_l2).write_text(
                json.dumps(dict(l2_doc), ensure_ascii=False, indent=2), encoding="utf-8"
            )
    # 同步导出 v4.4 Change 4 持久化域（运行反馈三态流、人审三区隔离飞轮与切服前必答门禁卡）
    for ns_l3, rel_l3 in (
        ("human_review_zones", "feedback/human-review-zones.json"),
        ("pre_cutover_checklist", "pre-cutover-checklist.json"),
    ):
        l3_doc = repo.get_document(ns_l3, eid)
        if isinstance(l3_doc, Mapping):
            out_l3 = eng_out / rel_l3
            out_l3.parent.mkdir(parents=True, exist_ok=True)
            out_l3.write_text(json.dumps(dict(l3_doc), ensure_ascii=False, indent=2), encoding="utf-8")
    fb_rows, _ = repo.read_run_events_after(eid, f"{state_io.STREAM_PREFIX}runtime_feedback:default", after_seq=0)
    if fb_rows:
        fb_out = eng_out / "feedback" / "runtime-feedback.jsonl"
        fb_out.parent.mkdir(parents=True, exist_ok=True)
        fb_lines = [
            json.dumps(r.get("_item"), ensure_ascii=False, sort_keys=True)
            for r in fb_rows
            if isinstance(r, Mapping) and isinstance(r.get("_item"), Mapping)
        ]
        if fb_lines:
            fb_out.write_text("\n".join(fb_lines) + "\n", encoding="utf-8")
    for _dk, acc_doc in repo.list_documents("portal_account", engagement_id=eid, skip_corrupt=True):
        if isinstance(acc_doc, Mapping) and str(acc_doc.get("account_id") or "").strip():
            aid = fde_store.validate_safe_id(str(acc_doc["account_id"]), "account_id")
            acc_f = target_root / "fde" / "portal" / "accounts" / f"{aid}.json"
            acc_f.parent.mkdir(parents=True, exist_ok=True)
            acc_f.write_text(json.dumps(dict(acc_doc), ensure_ascii=False, indent=2), encoding="utf-8")
    for _dk, olc_doc in repo.list_documents("portal_offline_code", engagement_id=eid, skip_corrupt=True):
        if isinstance(olc_doc, Mapping) and str(olc_doc.get("code_id") or "").strip():
            cid = fde_store.validate_safe_id(str(olc_doc["code_id"]), "code_id")
            olc_f = eng_out / "portal" / "offline-codes" / f"{cid}.json"
            olc_f.parent.mkdir(parents=True, exist_ok=True)
            olc_f.write_text(json.dumps(dict(olc_doc), ensure_ascii=False, indent=2), encoding="utf-8")
    for _dk, ms_doc in repo.list_documents("portal_milestone", engagement_id=eid, skip_corrupt=True):
        if isinstance(ms_doc, Mapping) and str(ms_doc.get("milestone_id") or "").strip():
            mid = fde_store.validate_safe_id(str(ms_doc["milestone_id"]), "milestone_id")
            ms_f = eng_out / "portal" / "milestones" / f"{mid}.json"
            ms_f.parent.mkdir(parents=True, exist_ok=True)
            ms_f.write_text(json.dumps(dict(ms_doc), ensure_ascii=False, indent=2), encoding="utf-8")
    for dkey, pm_doc in repo.list_documents("portal_prototype_meta", engagement_id=eid, skip_corrupt=True):
        if isinstance(pm_doc, Mapping) and str(pm_doc.get("prototype_id") or "").strip():
            pid = fde_store.validate_safe_id(str(pm_doc["prototype_id"]), "prototype_id")
            p_dir_out = eng_out / "portal" / "prototypes"
            p_dir_out.mkdir(parents=True, exist_ok=True)
            (p_dir_out / f"{pid}.json").write_text(
                json.dumps(dict(pm_doc), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            pb_doc = repo.get_document("portal_prototype_blob", dkey)
            if isinstance(pb_doc, Mapping) and isinstance(pb_doc.get("html_b64"), str):
                (p_dir_out / f"{pid}.html").write_bytes(_b64.b64decode(pb_doc["html_b64"]))

    return {
        "ok": True,
        "engagement_id": eid,
        "events_exported": len(chain),
        "evidence_exported": len(detail.get("evidence") or []),
        "eval_docs_exported": eval_docs_exported,
    }


def export_logical_snapshot_stream(
    repo: Any,
    on_table_page: Callable[[str, list[dict[str, Any]]], None],
    *,
    page_size: int = 500,
) -> dict[str, Any]:
    """在单一只读一致快照事务内按主键游标分页流式导出 4 张 HA 核心表（恒定低内存）。"""
    from .pg_repository import (
        LOGICAL_BACKUP_EXCLUDED_NAMESPACES,
        LOGICAL_BACKUP_TABLES,
        SCHEMA_VERSION,
    )

    limit = max(50, min(2000, int(page_size)))
    counts: dict[str, int] = {t: 0 for t in LOGICAL_BACKUP_TABLES}
    conn = repo._acquire_conn()
    try:
        cur = conn.cursor()
        if repo.dialect == "postgres":
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            export_timeout_ms = max(repo._statement_timeout_ms, 60000)
            cur.execute(
                repo._sql("SELECT set_config('statement_timeout', ?, true)"),
                (f"{export_timeout_ms}ms",),
            )
        else:
            conn.execute("BEGIN")

        # 1) bandi_kv_documents（keyset 分页，跳过在线易失会话命名空间）
        last_ns = ""
        last_key = ""
        first_page = True
        while True:
            if first_page:
                cur.execute(
                    repo._sql(
                        "SELECT namespace, doc_key, engagement_id, version, payload_json, "
                        "sha256, updated_at, lookup_hash, expires_at "
                        "FROM bandi_kv_documents ORDER BY namespace, doc_key LIMIT ?"
                    ),
                    (limit,),
                )
                first_page = False
            else:
                cur.execute(
                    repo._sql(
                        "SELECT namespace, doc_key, engagement_id, version, payload_json, "
                        "sha256, updated_at, lookup_hash, expires_at "
                        "FROM bandi_kv_documents "
                        "WHERE (namespace > ?) OR (namespace = ? AND doc_key > ?) "
                        "ORDER BY namespace, doc_key LIMIT ?"
                    ),
                    (last_ns, last_ns, last_key, limit),
                )
            raw_rows = cur.fetchall()
            if not raw_rows:
                break
            page_items: list[dict[str, Any]] = []
            for row in raw_rows:
                ns = str(row[0])
                dk = str(row[1])
                last_ns, last_key = ns, dk
                if ns in LOGICAL_BACKUP_EXCLUDED_NAMESPACES:
                    continue
                page_items.append(
                    {
                        "namespace": ns,
                        "doc_key": dk,
                        "engagement_id": str(row[2] or ""),
                        "version": int(row[3] or 1),
                        "payload_json": str(row[4]),
                        "payload_sha256": str(row[5]),
                        "updated_at": str(row[6] or ""),
                        "lookup_hash": str(row[7] or ""),
                        "expires_at": str(row[8] or ""),
                    }
                )
            if page_items:
                counts["bandi_kv_documents"] += len(page_items)
                on_table_page("bandi_kv_documents", page_items)
            if len(raw_rows) < limit:
                break

        # 2) bandi_event_chain（按 engagement_id, sequence 严序导出，含完整规范记录供离线哈希链验真）
        last_eid = ""
        last_seq = -1
        first_page = True
        while True:
            if first_page:
                cur.execute(
                    repo._sql(
                        "SELECT engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                        "payload_json, prev_hash, hash "
                        "FROM bandi_event_chain ORDER BY engagement_id, sequence LIMIT ?"
                    ),
                    (limit,),
                )
                first_page = False
            else:
                cur.execute(
                    repo._sql(
                        "SELECT engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                        "payload_json, prev_hash, hash "
                        "FROM bandi_event_chain "
                        "WHERE (engagement_id > ?) OR (engagement_id = ? AND sequence > ?) "
                        "ORDER BY engagement_id, sequence LIMIT ?"
                    ),
                    (last_eid, last_eid, last_seq, limit),
                )
            raw_rows = cur.fetchall()
            if not raw_rows:
                break
            page_items = []
            for row in raw_rows:
                eid = str(row[0])
                seq = int(row[1])
                ev_id = str(row[2])
                ev_type = str(row[3])
                ev_actor = str(row[4])
                occurred_at = str(row[5])
                raw_ev_payload = str(row[6])
                prev_h = str(row[7])
                ev_h = str(row[8])
                last_eid, last_seq = eid, seq
                full_rec = {
                    "sequence": seq,
                    "event_id": ev_id,
                    "engagement_id": eid,
                    "event_type": ev_type,
                    "actor": ev_actor,
                    "occurred_at": occurred_at,
                    "payload": json.loads(raw_ev_payload),
                    "prev_hash": prev_h,
                    "hash": ev_h,
                }
                page_items.append(
                    {
                        "engagement_id": eid,
                        "seq": seq,
                        "event_id": ev_id,
                        "event_type": ev_type,
                        "actor": ev_actor,
                        "occurred_at": occurred_at,
                        "event_payload_json": raw_ev_payload,
                        "prev_hash": prev_h,
                        "event_hash": ev_h,
                        "payload_json": _canonical_json(full_rec),
                    }
                )
            counts["bandi_event_chain"] += len(page_items)
            on_table_page("bandi_event_chain", page_items)
            if len(raw_rows) < limit:
                break

        # 3) bandi_distributed_jobs（按 job_id 游标导出）
        last_jid = ""
        first_page = True
        while True:
            if first_page:
                cur.execute(
                    repo._sql(
                        "SELECT job_id, engagement_id, kind, job_phase, worker_id, lease_expires_at, "
                        "cancel_requested, payload_json, result_json, created_at, updated_at "
                        "FROM bandi_distributed_jobs ORDER BY job_id LIMIT ?"
                    ),
                    (limit,),
                )
                first_page = False
            else:
                cur.execute(
                    repo._sql(
                        "SELECT job_id, engagement_id, kind, job_phase, worker_id, lease_expires_at, "
                        "cancel_requested, payload_json, result_json, created_at, updated_at "
                        "FROM bandi_distributed_jobs WHERE job_id > ? ORDER BY job_id LIMIT ?"
                    ),
                    (last_jid, limit),
                )
            raw_rows = cur.fetchall()
            if not raw_rows:
                break
            page_items = []
            for row in raw_rows:
                jid = str(row[0])
                last_jid = jid
                page_items.append(
                    {
                        "job_id": jid,
                        "engagement_id": str(row[1] or ""),
                        "kind": str(row[2] or ""),
                        "job_phase": str(row[3] or ""),
                        "worker_id": str(row[4] or ""),
                        "lease_expires_at": str(row[5] or ""),
                        "cancel_requested": int(row[6] or 0),
                        "payload_json": str(row[7] or "{}"),
                        "result_json": str(row[8] or ""),
                        "created_at": str(row[9] or ""),
                        "updated_at": str(row[10] or ""),
                    }
                )
            counts["bandi_distributed_jobs"] += len(page_items)
            on_table_page("bandi_distributed_jobs", page_items)
            if len(raw_rows) < limit:
                break

        # 4) bandi_run_events（按 engagement_id, run_id, seq 游标导出）
        last_reid = ""
        last_rid = ""
        last_rseq = -1
        first_page = True
        while True:
            if first_page:
                cur.execute(
                    repo._sql(
                        "SELECT engagement_id, run_id, seq, payload_json, created_at "
                        "FROM bandi_run_events ORDER BY engagement_id, run_id, seq LIMIT ?"
                    ),
                    (limit,),
                )
                first_page = False
            else:
                cur.execute(
                    repo._sql(
                        "SELECT engagement_id, run_id, seq, payload_json, created_at "
                        "FROM bandi_run_events "
                        "WHERE (engagement_id > ?) OR (engagement_id = ? AND run_id > ?) "
                        "OR (engagement_id = ? AND run_id = ? AND seq > ?) "
                        "ORDER BY engagement_id, run_id, seq LIMIT ?"
                    ),
                    (last_reid, last_reid, last_rid, last_reid, last_rid, last_rseq, limit),
                )
            raw_rows = cur.fetchall()
            if not raw_rows:
                break
            page_items = []
            for row in raw_rows:
                reid = str(row[0])
                rid = str(row[1])
                rseq = int(row[2])
                last_reid, last_rid, last_rseq = reid, rid, rseq
                page_items.append(
                    {
                        "engagement_id": reid,
                        "run_id": rid,
                        "seq": rseq,
                        "payload_json": str(row[3] or "{}"),
                        "created_at": str(row[4] or ""),
                    }
                )
            counts["bandi_run_events"] += len(page_items)
            on_table_page("bandi_run_events", page_items)
            if len(raw_rows) < limit:
                break

        return {
            "dialect": repo.dialect,
            "schema_version": SCHEMA_VERSION,
            "table_counts": counts,
            "excluded_namespaces": sorted(LOGICAL_BACKUP_EXCLUDED_NAMESPACES),
        }
    finally:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        repo._release_conn(conn, rollback_if_pooled=False)


def restore_logical_snapshot_rows(
    repo: Any,
    table_name: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    conn: Any = None,
) -> int:
    """向隔离沙箱库或单事务目标库写入一页逻辑备份行（强校验表白名单与 payload_sha256）。"""
    from .pg_repository import (
        HaStorageError,
        LOGICAL_BACKUP_EXCLUDED_NAMESPACES,
        LOGICAL_BACKUP_TABLES,
    )

    if table_name not in LOGICAL_BACKUP_TABLES:
        raise HaStorageError("invalid_table", f"非法备份表名：{table_name}")
    if not rows:
        return 0
    owns_tx = conn is None
    tx_conn = repo._open_tx() if owns_tx else conn
    inserted = 0
    try:
        cur = tx_conn.cursor()
        if table_name == "bandi_kv_documents":
            for row in rows:
                ns = str(row.get("namespace") or "")
                dk = str(row.get("doc_key") or "")
                if not ns or not dk:
                    raise HaStorageError("corrupt", "bandi_kv_documents 缺少主键")
                if ns in LOGICAL_BACKUP_EXCLUDED_NAMESPACES:
                    continue
                payload_json = str(row.get("payload_json") or "")
                expected_sha = str(row.get("payload_sha256") or "")
                if _sha256_text(payload_json) != expected_sha:
                    raise HaStorageError("corrupt", f"逻辑备份行摘要校验失败：{ns}/{dk}")
                try:
                    json.loads(payload_json)
                except ValueError as exc:
                    raise HaStorageError("corrupt", f"逻辑备份 JSON 损坏：{ns}/{dk}") from exc
                raw_ver = row.get("version")
                if isinstance(raw_ver, bool):
                    raise HaStorageError("corrupt", f"bandi_kv_documents version 类型非法：{ns}/{dk}")
                cur.execute(
                    repo._sql(
                        "INSERT INTO bandi_kv_documents "
                        "(namespace, doc_key, engagement_id, version, payload_json, "
                        "sha256, updated_at, lookup_hash, expires_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        ns,
                        dk,
                        str(row.get("engagement_id") or ""),
                        int(raw_ver or 1),
                        payload_json,
                        expected_sha,
                        str(row.get("updated_at") or _now_iso()),
                        str(row.get("lookup_hash") or ""),
                        str(row.get("expires_at") or ""),
                    ),
                )
                inserted += 1
        elif table_name == "bandi_event_chain":
            heads: dict[str, tuple[int, str]] = {}
            for row in rows:
                eid = str(row.get("engagement_id") or "")
                raw_seq = row.get("seq")
                if isinstance(raw_seq, bool):
                    raise HaStorageError("corrupt", f"bandi_event_chain seq 类型非法：{eid}")
                seq = int(raw_seq or 0)
                prev_h = str(row.get("prev_hash") or "")
                ev_h = str(row.get("event_hash") or "")
                ev_id = str(row.get("event_id") or "")
                ev_type = str(row.get("event_type") or "")
                ev_actor = str(row.get("actor") or "")
                occurred_at = str(row.get("occurred_at") or _now_iso())
                ev_payload_json = str(row.get("event_payload_json") or "{}")
                if not eid or seq <= 0 or not ev_h or not ev_id:
                    raise HaStorageError("corrupt", f"bandi_event_chain 行非法：{eid}#{seq}")
                cur.execute(
                    repo._sql(
                        "INSERT INTO bandi_event_chain "
                        "(engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                        "payload_json, prev_hash, hash) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (eid, seq, ev_id, ev_type, ev_actor, occurred_at, ev_payload_json, prev_h, ev_h),
                )
                prev_head = heads.get(eid)
                if prev_head is None or seq > prev_head[0]:
                    heads[eid] = (seq, ev_h)
                inserted += 1
            for eid, (h_seq, h_hash) in heads.items():
                cur.execute(
                    repo._sql(
                        "INSERT INTO bandi_event_heads (engagement_id, last_sequence, last_hash) "
                        "VALUES (?, ?, ?) "
                        "ON CONFLICT (engagement_id) DO UPDATE SET "
                        "last_sequence = CASE WHEN excluded.last_sequence > bandi_event_heads.last_sequence "
                        "THEN excluded.last_sequence ELSE bandi_event_heads.last_sequence END, "
                        "last_hash = CASE WHEN excluded.last_sequence > bandi_event_heads.last_sequence "
                        "THEN excluded.last_hash ELSE bandi_event_heads.last_hash END"
                    ),
                    (eid, h_seq, h_hash),
                )
        elif table_name == "bandi_distributed_jobs":
            for row in rows:
                jid = str(row.get("job_id") or "")
                if not jid:
                    raise HaStorageError("corrupt", "bandi_distributed_jobs 缺少 job_id")
                cur.execute(
                    repo._sql(
                        "INSERT INTO bandi_distributed_jobs "
                        "(job_id, engagement_id, kind, job_phase, worker_id, lease_expires_at, "
                        "cancel_requested, payload_json, result_json, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        jid,
                        str(row.get("engagement_id") or ""),
                        str(row.get("kind") or row.get("task_id") or ""),
                        str(row.get("job_phase") or "queued"),
                        str(row.get("worker_id") or ""),
                        str(row.get("lease_expires_at") or ""),
                        int(row.get("cancel_requested") or 0),
                        str(row.get("payload_json") or "{}"),
                        str(row.get("result_json") or ""),
                        str(row.get("created_at") or _now_iso()),
                        str(row.get("updated_at") or _now_iso()),
                    ),
                )
                inserted += 1
        elif table_name == "bandi_run_events":
            for row in rows:
                eid = str(row.get("engagement_id") or "")
                rid = str(row.get("run_id") or "")
                raw_rseq = row.get("seq")
                if isinstance(raw_rseq, bool):
                    raise HaStorageError("corrupt", "bandi_run_events seq 类型非法")
                seq = int(raw_rseq or 0)
                if not eid or not rid or seq <= 0:
                    raise HaStorageError("corrupt", "bandi_run_events 行非法")
                cur.execute(
                    repo._sql(
                        "INSERT INTO bandi_run_events "
                        "(engagement_id, run_id, seq, payload_json, created_at) "
                        "VALUES (?, ?, ?, ?, ?)"
                    ),
                    (eid, rid, seq, str(row.get("payload_json") or "{}"), str(row.get("created_at") or _now_iso())),
                )
                inserted += 1
        if owns_tx:
            repo._close_tx(tx_conn, commit=True)
        return inserted
    except (TypeError, ValueError, OverflowError, sqlite3.IntegrityError) as exc:
        if owns_tx:
            repo._close_tx(tx_conn, commit=False)
        raise HaStorageError("corrupt", f"逻辑备份行数据非法：{exc}") from exc
    except Exception:
        if owns_tx:
            repo._close_tx(tx_conn, commit=False)
        raise


# ==============================================================================
# 2. 目标库空库硬锁 & File-First → HA 全量无损迁移（v3.5.0）
# ==============================================================================


def inspect_ha_table_counts(repo: Any, *, create_schema: bool = True) -> dict[str, int]:
    """查询 HA 目标库 5 张表当前行数（纯静态 SQL；create_schema=False 时零 DDL，适配 dry-run）。"""
    queries = (
        ("bandi_kv_documents", "SELECT COUNT(*) FROM bandi_kv_documents"),
        ("bandi_event_chain", "SELECT COUNT(*) FROM bandi_event_chain"),
        ("bandi_event_heads", "SELECT COUNT(*) FROM bandi_event_heads"),
        ("bandi_distributed_jobs", "SELECT COUNT(*) FROM bandi_distributed_jobs"),
        ("bandi_run_events", "SELECT COUNT(*) FROM bandi_run_events"),
    )
    if create_schema:
        repo.ensure_schema()
    conn = repo._open_read()
    try:
        cur = conn.cursor()
        existing_tables: set[str] | None = None
        if not create_schema:
            if str(repo.dialect) == "sqlite":
                cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                existing_tables = {str(r[0]) for r in cur.fetchall()}
            else:
                cur.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema()"
                )
                existing_tables = {str(r[0]) for r in cur.fetchall()}
        out: dict[str, int] = {}
        for tbl, sql in queries:
            if existing_tables is not None and tbl not in existing_tables:
                out[tbl] = 0
                continue
            cur.execute(repo._sql(sql))
            out[tbl] = int((cur.fetchone() or (0,))[0])
        return out
    finally:
        repo._close_read(conn)


def assert_ha_target_empty(repo: Any, *, create_schema: bool = True) -> dict[str, int]:
    """防误覆写生产库硬锁：目标 PG/SQLite-HA 任意核心表非空立即 fail-closed。"""
    from .pg_repository import HaStorageError

    counts = inspect_ha_table_counts(repo, create_schema=create_schema)
    non_empty = {k: v for k, v in counts.items() if v > 0}
    if non_empty:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(non_empty.items()))
        raise HaStorageError(
            "target_not_empty",
            f"目标 HA 数据库非空（{summary}），为防止覆写生产数据已硬拦截；请先准备全新空库。",
        )
    return counts


def _collect_file_first_migration_plan(source_root: Path) -> dict[str, Any]:
    """只读扫描并强校验 File-First 数据目录下的全部持久化热状态域，生成迁移计划。"""
    from .pg_repository import HaStorageError

    root = Path(source_root).resolve()
    fde_dir = root / "fde"
    if not fde_dir.is_dir():
        raise HaStorageError("not_found", f"源数据目录缺少 fde/ 子目录：{root}")

    kv_rows: list[dict[str, Any]] = []
    event_rows: list[dict[str, Any]] = []
    run_event_rows: list[dict[str, Any]] = []
    ns_counts: dict[str, int] = {}
    engagements: list[str] = []
    engagements_with_packet: list[str] = []
    cold_files: list[str] = []
    upload_blob_files: list[str] = []
    now_ts = _now_iso()

    def _add_kv(
        ns: str,
        doc_key: str,
        eid: str,
        payload: Mapping[str, Any],
        *,
        lookup_hash: str = "",
        expires_at: str = "",
    ) -> None:
        if ns in _MIGRATE_EXCLUDED_NAMESPACES:
            return
        p_json = _canonical_json(dict(payload))
        kv_rows.append(
            {
                "namespace": ns,
                "doc_key": doc_key,
                "engagement_id": eid,
                "version": 1,
                "payload_json": p_json,
                "payload_sha256": _sha256_text(p_json),
                "updated_at": now_ts,
                "lookup_hash": lookup_hash,
                "expires_at": expires_at,
            }
        )
        ns_counts[ns] = ns_counts.get(ns, 0) + 1

    # 1) 全局操作员注册表（team_operators）与 Portal 已激活客户账号（portal_account）
    op_file = fde_dir / "operators.json"
    if op_file.is_file():
        op_doc = _safe_load_json_dict(op_file, label="fde/operators.json")
        _add_kv("team_operators", "registry", "__team__", op_doc)
    acc_dir = fde_dir / "portal" / "accounts"
    if acc_dir.is_dir():
        for acc_f in sorted(acc_dir.glob("*.json")):
            acc_doc = _safe_load_json_dict(acc_f, label=f"fde/portal/accounts/{acc_f.name}")
            aid = str(acc_doc.get("account_id") or acc_f.stem)
            acc_eid = str(acc_doc.get("engagement_id") or "")
            if aid and acc_eid:
                _add_kv("portal_account", aid, acc_eid, acc_doc)

    # 2) 逐 Engagement 迁移全部持久化热状态
    eng_root = fde_dir / "engagements"
    if eng_root.is_dir():
        for eng_dir in sorted(eng_root.iterdir()):
            if not eng_dir.is_dir():
                continue
            eid = fde_store.validate_safe_id(eng_dir.name, "engagement_id")
            eng_file = eng_dir / "engagement.json"
            if not eng_file.is_file():
                raise HaStorageError("corrupt", f"项目目录缺少 engagement.json：{eid}")
            eng_doc = _safe_load_json_dict(eng_file, label=f"{eid}/engagement.json")
            if eng_doc.get("engagement_id") != eid:
                raise HaStorageError("corrupt", f"engagement_id 不一致：{eid}")
            _add_kv("engagement", eid, eid, eng_doc)
            engagements.append(eid)

            # ARD（ard-v*.json）
            for ard_file in sorted(eng_dir.glob("ard-v*.json")):
                ard_doc = _safe_load_json_dict(ard_file, label=f"{eid}/{ard_file.name}")
                ver = int(ard_doc.get("version") or 0)
                if ver <= 0:
                    raise HaStorageError("corrupt", f"ARD 版本非法：{eid}/{ard_file.name}")
                _add_kv("ard", f"{eid}:v{ver}", eid, ard_doc)

            # Evidence（evidence/*.json）
            ev_dir = eng_dir / "evidence"
            if ev_dir.is_dir():
                for ev_file in sorted(ev_dir.glob("*.json")):
                    ev_doc = _safe_load_json_dict(ev_file, label=f"{eid}/evidence/{ev_file.name}")
                    ev_id = str(ev_doc.get("evidence_id") or ev_file.stem)
                    fde_store.validate_safe_id(ev_id, "evidence_id")
                    _add_kv("evidence", f"{eid}:{ev_id}", eid, ev_doc)

            # GoLivePacket（实际文件名 go-live-packet.json）/ Intake / Governance Tier
            for fname, ns in (
                ("go-live-packet.json", "packet"),
                ("intake.json", "intake"),
                ("governance-tier.json", "governance_tier"),
            ):
                p = eng_dir / fname
                if p.is_file():
                    _add_kv(ns, eid, eid, _safe_load_json_dict(p, label=f"{eid}/{fname}"))
                    if ns == "packet":
                        engagements_with_packet.append(eid)

            # Events 哈希链（强制完整验签，损坏即阻断）
            ev_log = eng_dir / "events.jsonl"
            if ev_log.is_file():
                records: list[dict[str, Any]] = []
                for idx, raw_ln in enumerate(ev_log.read_text(encoding="utf-8").splitlines(), start=1):
                    text = raw_ln.strip()
                    if not text:
                        continue
                    try:
                        rec = json.loads(text)
                    except ValueError as exc:
                        raise HaStorageError("corrupt", f"{eid}/events.jsonl:{idx} JSON 损坏") from exc
                    if not isinstance(rec, dict):
                        raise HaStorageError("corrupt", f"{eid}/events.jsonl:{idx} 非对象")
                    records.append(rec)
                if records and not fde_events.verify_events(records, eid):
                    raise HaStorageError("corrupt", f"{eid}/events.jsonl 事件哈希链校验失败，拒绝迁移损坏账本")
                for rec in records:
                    event_rows.append(
                        {
                            "engagement_id": eid,
                            "seq": int(rec["sequence"]),
                            "event_id": str(rec["event_id"]),
                            "event_type": str(rec["event_type"]),
                            "actor": str(rec["actor"]),
                            "occurred_at": str(rec["occurred_at"]),
                            "event_payload_json": _canonical_json(rec.get("payload") or {}),
                            "prev_hash": str(rec["prev_hash"]),
                            "event_hash": str(rec["hash"]),
                            "payload_json": _canonical_json(rec),
                        }
                    )

            # Portal 快照 + 发布指针 + 审批 + 变更单 + 上传元数据
            p_dir = eng_dir / "portal"
            if p_dir.is_dir():
                snaps_dir = p_dir / "snapshots"
                if snaps_dir.is_dir():
                    for sf in sorted(snaps_dir.glob("*.json")):
                        sha = sf.stem.lower()
                        if not portal_snapshots.is_sha256_hex(sha):
                            raise HaStorageError("corrupt", f"非法快照文件名：{eid}/{sf.name}")
                        s_doc = _safe_load_json_dict(sf, label=f"{eid}/portal/snapshots/{sf.name}")
                        if not isinstance(s_doc.get("payload"), dict):
                            raise HaStorageError("corrupt", f"快照缺少 payload：{eid}/{sf.name}")
                        actual_sha = hashlib.sha256(
                            portal_snapshots.canonical_json(s_doc["payload"]).encode("utf-8")
                        ).hexdigest()
                        if actual_sha != sha:
                            raise HaStorageError("corrupt", f"快照 SHA-256 校验失败：{eid}/{sf.name}")
                        _add_kv("portal_snapshot", f"{eid}:{sha}", eid, s_doc, lookup_hash=sha)
                ptr_file = p_dir / portal_snapshots.RELEASE_POINTER
                if ptr_file.is_file():
                    ptr_doc = _safe_load_json_dict(ptr_file, label=f"{eid}/portal/{portal_snapshots.RELEASE_POINTER}")
                    _add_kv("portal_release_pointer", eid, eid, ptr_doc)
                apr_dir = p_dir / "approvals"
                if apr_dir.is_dir():
                    for af in sorted(apr_dir.glob("*.json")):
                        a_doc = _safe_load_json_dict(af, label=f"{eid}/portal/approvals/{af.name}")
                        aid = str(a_doc.get("approval_id") or af.stem)
                        _add_kv("portal_approval", f"{eid}:{aid}", eid, a_doc)
                cr_dir = p_dir / "change-requests"
                if cr_dir.is_dir():
                    for cf in sorted(cr_dir.glob("*.json")):
                        c_doc = _safe_load_json_dict(cf, label=f"{eid}/portal/change-requests/{cf.name}")
                        cid = str(c_doc.get("cr_id") or cf.stem)
                        _add_kv("portal_cr", f"{eid}:{cid}", eid, c_doc)
                up_dir = p_dir / "uploads"
                if up_dir.is_dir():
                    for uf in sorted(up_dir.glob("*.json")):
                        u_doc = _safe_load_json_dict(uf, label=f"{eid}/portal/uploads/{uf.name}")
                        uid = str(u_doc.get("upload_id") or uf.stem)
                        _add_kv("portal_upload", f"{eid}:{uid}", eid, u_doc)
                # v4.4 Change 2：离线核验码、分期里程碑与沙箱原型
                olc_dir = p_dir / "offline-codes"
                if olc_dir.is_dir():
                    for of in sorted(olc_dir.glob("*.json")):
                        o_doc = _safe_load_json_dict(of, label=f"{eid}/portal/offline-codes/{of.name}")
                        oid = str(o_doc.get("code_id") or of.stem)
                        _add_kv("portal_offline_code", oid, eid, o_doc)
                ms_dir = p_dir / "milestones"
                if ms_dir.is_dir():
                    for mf in sorted(ms_dir.glob("*.json")):
                        m_doc = _safe_load_json_dict(mf, label=f"{eid}/portal/milestones/{mf.name}")
                        mid = str(m_doc.get("milestone_id") or mf.stem)
                        _add_kv("portal_milestone", f"{eid}:{mid}", eid, m_doc)
                proto_dir = p_dir / "prototypes"
                if proto_dir.is_dir():
                    import base64 as _b64_mig

                    for pf in sorted(proto_dir.glob("*.json")):
                        p_doc = _safe_load_json_dict(pf, label=f"{eid}/portal/prototypes/{pf.name}")
                        pid = str(p_doc.get("prototype_id") or pf.stem)
                        html_f = proto_dir / f"{pid}.html"
                        if html_f.is_file():
                            raw_html_b = html_f.read_bytes()
                            actual_p_sha = hashlib.sha256(raw_html_b).hexdigest()
                            exp_p_sha = str(p_doc.get("sha256") or "").strip().lower()
                            if exp_p_sha and actual_p_sha != exp_p_sha:
                                raise HaStorageError("corrupt", f"原型 SHA-256 校验失败：{eid}/{pid}")
                            _add_kv(
                                "portal_prototype_blob",
                                f"{eid}:{pid}",
                                eid,
                                {"sha256": actual_p_sha, "html_b64": _b64_mig.b64encode(raw_html_b).decode("ascii")},
                            )
                        _add_kv("portal_prototype_meta", f"{eid}:{pid}", eid, p_doc)

            # Worker 异步作业 + 事件流
            ac_dir = eng_dir / "ac-runs"
            if ac_dir.is_dir():
                for jf in sorted(ac_dir.glob("*.job.json")):
                    j_doc = _safe_load_json_dict(jf, label=f"{eid}/ac-runs/{jf.name}")
                    rid = str(j_doc.get("run_id") or jf.name[: -len(".job.json")])
                    _add_kv("worker_job", f"{eid}:{rid}", eid, j_doc)
                for ef in sorted(ac_dir.glob("*.events.jsonl")):
                    rid = ef.name[: -len(".events.jsonl")]
                    for line_no, raw_ln in enumerate(ef.read_text(encoding="utf-8").splitlines(), start=1):
                        t = raw_ln.strip()
                        if not t:
                            continue
                        try:
                            ev_obj = json.loads(t)
                        except ValueError as exc:
                            raise HaStorageError("corrupt", f"{eid}/ac-runs/{ef.name}:{line_no} JSON 损坏") from exc
                        if not isinstance(ev_obj, dict):
                            raise HaStorageError("corrupt", f"{eid}/ac-runs/{ef.name}:{line_no} 非对象")
                        raw_seq = ev_obj.get("seq")
                        if isinstance(raw_seq, bool) or not isinstance(raw_seq, int) or raw_seq <= 0:
                            raise HaStorageError("corrupt", f"{eid}/ac-runs/{ef.name}:{line_no} seq 非法")
                        run_event_rows.append(
                            {
                                "engagement_id": eid,
                                "run_id": rid,
                                "seq": raw_seq,
                                "payload_json": _canonical_json(ev_obj),
                                "created_at": str(ev_obj.get("ts") or now_ts),
                            }
                        )

            # MCP 待审提案 + 周期留痕复核（trail-reviews）
            mp_dir = eng_dir / "mcp-proposals"
            if mp_dir.is_dir():
                for pf in sorted(mp_dir.glob("prop_*.json")):
                    p_doc = _safe_load_json_dict(pf, label=f"{eid}/mcp-proposals/{pf.name}")
                    pid = str(p_doc.get("proposal_id") or pf.stem)
                    _add_kv("mcp_proposal", pid, eid, p_doc)
            tr_dir = eng_dir / "trail-reviews"
            if tr_dir.is_dir():
                for tf in sorted(tr_dir.glob("rev_*.json")):
                    t_doc = _safe_load_json_dict(tf, label=f"{eid}/trail-reviews/{tf.name}")
                    tid = str(t_doc.get("review_id") or tf.stem)
                    _add_kv("trail_review", f"{eid}:{tid}", eid, t_doc)

            # v3.6.0 统一注册表驱动：迁移全部 18 个原本地盘持久化状态域（零漏域、零硬编码文件名漂移）
            def _add_raw_file(ns: str, dkey: str, raw_file: Path, label: str) -> None:
                try:
                    raw_bytes = raw_file.read_bytes()
                    raw_text = raw_bytes.decode("utf-8")
                    # 校验合法 JSON 结构
                    parsed = json.loads(raw_text)
                    if not isinstance(parsed, dict):
                        raise ValueError("JSON 顶层非对象")
                except (OSError, UnicodeDecodeError, ValueError) as exc:
                    raise HaStorageError("corrupt", f"源文件损坏（{label}）：{exc}") from exc
                _add_kv(
                    ns,
                    dkey,
                    eid,
                    {
                        "_raw_utf8": raw_text,
                        "_raw_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    },
                )

            def _add_jsonl_stream(ns: str, jfile: Path, label: str, *, scope_eid: str = "") -> None:
                if not jfile.is_file():
                    return
                s_eid = scope_eid or eid
                s_rid = f"{state_io.STREAM_PREFIX}{ns}:default"
                seq_num = 0
                for ln_no, raw_ln in enumerate(jfile.read_text(encoding="utf-8").splitlines(), start=1):
                    txt = raw_ln.strip()
                    if not txt:
                        continue
                    try:
                        obj = json.loads(txt)
                    except ValueError as exc:
                        raise HaStorageError("corrupt", f"{label}:{ln_no} JSON 损坏") from exc
                    if not isinstance(obj, dict):
                        raise HaStorageError("corrupt", f"{label}:{ln_no} 非对象")
                    seq_num += 1
                    run_event_rows.append(
                        {
                            "engagement_id": s_eid,
                            "run_id": s_rid,
                            "seq": seq_num,
                            "payload_json": _canonical_json({"_item": obj}),
                            "created_at": str(obj.get("recorded_at") or obj.get("created_at") or obj.get("ts") or now_ts),
                        }
                    )

            for spec in state_io.REGISTRY_MIGRATED_SPECS:
                if spec.scope != "engagement":
                    continue
                if spec.kind == "json_doc":
                    fp = eng_dir / spec.rel_path
                    if fp.is_file():
                        _add_kv(spec.namespace, eid, eid, _safe_load_json_dict(fp, label=f"{eid}/{spec.rel_path}"))
                elif spec.kind == "jsonl_stream":
                    _add_jsonl_stream(spec.namespace, eng_dir / spec.rel_path, f"{eid}/{spec.rel_path}")
                elif spec.kind == "raw_json_collection":
                    parent_rel, pattern = spec.rel_path.rsplit("/", 1)
                    col_dir = eng_dir / parent_rel
                    if col_dir.is_dir():
                        for cf in sorted(col_dir.glob(pattern)):
                            if not cf.is_file():
                                continue
                            if spec.domain_id == "discovery_brief":
                                stem_ver = cf.stem.removeprefix("brief-")
                                dkey = f"{eid}:v{stem_ver}"
                            elif spec.domain_id == "capability_matrix":
                                stem_ver = cf.stem.removeprefix("matrix-")
                                dkey = f"{eid}:v{stem_ver}"
                            elif spec.domain_id == "handover_drill":
                                stem_ver = cf.stem.removeprefix("drill-")
                                dkey = f"{eid}:v{stem_ver}"
                            else:
                                dkey = f"{eid}:{cf.stem}"
                            _add_raw_file(spec.namespace, dkey, cf, f"{eid}/{parent_rel}/{cf.name}")
                elif spec.kind == "keyed_json":
                    parent_rel, pattern = spec.rel_path.rsplit("/", 1)
                    col_dir = eng_dir / parent_rel
                    if col_dir.is_dir():
                        for cf in sorted(col_dir.glob(pattern)):
                            if not cf.is_file() or cf.name.endswith(".job.json"):
                                continue
                            _add_kv(
                                spec.namespace,
                                f"{eid}:{cf.stem}",
                                eid,
                                _safe_load_json_dict(cf, label=f"{eid}/{parent_rel}/{cf.name}"),
                            )
                elif spec.kind == "blob_backed":
                    parent_rel, pattern = spec.rel_path.rsplit("/", 1)
                    b_dir = eng_dir / parent_rel
                    if b_dir.is_dir():
                        for bf in sorted(b_dir.glob(pattern)):
                            if bf.is_file():
                                rel_b = bf.relative_to(root).as_posix()
                                cold_files.append(rel_b)
                                upload_blob_files.append(rel_b)
            # AC run 根目录下的 Markdown/文本候选产物同样归入 Blob 迁移清单
            if ac_dir.is_dir():
                for af in sorted(ac_dir.glob("acrun_*.*")):
                    if af.is_file() and not af.name.endswith((".json", ".jsonl")):
                        rel_a = af.relative_to(root).as_posix()
                        cold_files.append(rel_a)
                        upload_blob_files.append(rel_a)

    # 迁移历史 MCP 只读调用流水（fde/.mcp-invocations.jsonl → bandi_run_events("__mcp__", "invocations")）
    mcp_inv_log = fde_dir / ".mcp-invocations.jsonl"
    if mcp_inv_log.is_file():
        mcp_seq = 0
        for line_no, raw_ln in enumerate(mcp_inv_log.read_text(encoding="utf-8").splitlines(), start=1):
            t = raw_ln.strip()
            if not t:
                continue
            try:
                inv_obj = json.loads(t)
            except ValueError as exc:
                raise HaStorageError("corrupt", f"fde/.mcp-invocations.jsonl:{line_no} JSON 损坏") from exc
            if not isinstance(inv_obj, dict):
                raise HaStorageError("corrupt", f"fde/.mcp-invocations.jsonl:{line_no} 非对象")
            mcp_seq += 1
            run_event_rows.append(
                {
                    "engagement_id": "__mcp__",
                    "run_id": "invocations",
                    "seq": mcp_seq,
                    "payload_json": _canonical_json(inv_obj),
                    "created_at": str(inv_obj.get("ts") or now_ts),
                }
            )

    # v3.6.0 全局注册表域迁移（trusted-plugins / agent-cards / deletion-ledger / template-catalog）
    for spec in state_io.REGISTRY_MIGRATED_SPECS:
        if spec.scope != "global":
            continue
        if spec.kind == "json_doc":
            gf = fde_dir / spec.rel_path
            if gf.is_file():
                _add_kv(
                    spec.namespace,
                    "registry",
                    state_io.GLOBAL_SCOPE_EID,
                    _safe_load_json_dict(gf, label=f"fde/{spec.rel_path}"),
                )
        elif spec.kind == "jsonl_stream":
            gf = fde_dir / spec.rel_path
            if gf.is_file():
                g_seq = 0
                s_rid = f"{state_io.STREAM_PREFIX}{spec.namespace}:default"
                for ln_no, raw_ln in enumerate(gf.read_text(encoding="utf-8").splitlines(), start=1):
                    txt = raw_ln.strip()
                    if not txt:
                        continue
                    try:
                        obj = json.loads(txt)
                    except ValueError as exc:
                        raise HaStorageError("corrupt", f"fde/{spec.rel_path}:{ln_no} JSON 损坏") from exc
                    if not isinstance(obj, dict):
                        raise HaStorageError("corrupt", f"fde/{spec.rel_path}:{ln_no} 非对象")
                    g_seq += 1
                    run_event_rows.append(
                        {
                            "engagement_id": state_io.GLOBAL_SCOPE_EID,
                            "run_id": s_rid,
                            "seq": g_seq,
                            "payload_json": _canonical_json({"_item": obj}),
                            "created_at": str(obj.get("deleted_at") or obj.get("ts") or now_ts),
                        }
                    )
        elif spec.kind == "raw_json_collection":
            if spec.domain_id == "template_catalog_entry":
                t_root = fde_dir / "template-catalog" / "templates"
                if t_root.is_dir():
                    for tid_dir in sorted(p for p in t_root.iterdir() if p.is_dir()):
                        for tf in sorted(tid_dir.glob("*.json")):
                            if not tf.is_file():
                                continue
                            raw_b = tf.read_bytes()
                            raw_t = raw_b.decode("utf-8")
                            parsed_t = json.loads(raw_t)
                            if not isinstance(parsed_t, dict):
                                raise HaStorageError("corrupt", f"模板文件非对象：{tf.name}")
                            _add_kv(
                                spec.namespace,
                                f"{tid_dir.name}:{tf.stem}",
                                state_io.GLOBAL_SCOPE_EID,
                                {
                                    "_raw_utf8": raw_t,
                                    "_raw_sha256": hashlib.sha256(raw_b).hexdigest(),
                                },
                            )
            elif spec.domain_id == "template_promotion_review":
                r_root = fde_dir / "template-catalog" / "reviews"
                if r_root.is_dir():
                    for rf in sorted(r_root.glob("*.json")):
                        if not rf.is_file():
                            continue
                        raw_b = rf.read_bytes()
                        raw_t = raw_b.decode("utf-8")
                        parsed_r = json.loads(raw_t)
                        if not isinstance(parsed_r, dict):
                            raise HaStorageError("corrupt", f"模板复核文件非对象：{rf.name}")
                        _add_kv(
                            spec.namespace,
                            rf.stem,
                            state_io.GLOBAL_SCOPE_EID,
                            {
                                "_raw_utf8": raw_t,
                                "_raw_sha256": hashlib.sha256(raw_b).hexdigest(),
                            },
                        )

    # 收集仍需同步至对象存储/冷目录的二进制大文件与未刷盘 Portal outbox
    for global_dir in (
        fde_dir / "portal" / "audit-outbox",
        fde_dir / "blobs" / "portal_uploads",
        fde_dir / "blobs" / "external_receipts_raw",
        fde_dir / "blobs" / "ac_run_artifacts",
    ):
        if global_dir.is_dir():
            for f in sorted(global_dir.rglob("*")):
                if f.is_file():
                    rel_f = f.relative_to(root).as_posix()
                    cold_files.append(rel_f)
                    if rel_f.startswith("fde/blobs/"):
                        upload_blob_files.append(rel_f)
    portal_uploads_dir = fde_dir / "portal" / "uploads"
    if portal_uploads_dir.is_dir():
        for f in sorted(portal_uploads_dir.glob("*.bin")):
            if f.is_file():
                rel_f = f.relative_to(root).as_posix()
                cold_files.append(rel_f)
                upload_blob_files.append(rel_f)
    portal_trail_log = fde_dir / "portal" / "audit.jsonl"
    if portal_trail_log.is_file():
        cold_files.append(portal_trail_log.relative_to(root).as_posix())

    cold_files = sorted(set(cold_files))
    upload_blob_files = sorted(set(upload_blob_files))

    return {
        "engagements": engagements,
        "engagements_with_packet": engagements_with_packet,
        "kv_rows": kv_rows,
        "event_rows": event_rows,
        "run_event_rows": run_event_rows,
        "ns_counts": dict(sorted(ns_counts.items())),
        "cold_files": cold_files,
        "upload_blob_files": upload_blob_files,
        "cold_files_noted": len(cold_files),
    }


def _stage_cold_files_to_dir(source_root: Path, rel_paths: list[str], target_dir: Path) -> int:
    """将源目录中的重型大对象与上传字节同步至空目标目录，并自动镜像至 HA BlobStore 命名空间路径。"""
    target_resolved = target_dir.resolve()
    target_resolved.mkdir(parents=True, exist_ok=True)
    copied = 0
    for rel in rel_paths:
        src = (source_root / rel).resolve()
        if not src.is_file() or not src.is_relative_to(source_root):
            continue
        dst = (target_resolved / rel).resolve()
        if not dst.is_relative_to(target_resolved):
            raise ValueError(f"冷产物路径越界：{rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
        # 将 File-First 上传字节与重型原始回执/AC 产物镜像至 HA 本地 BlobStore 规范路径
        blob_rel = ""
        if rel.startswith("fde/portal/uploads/") and rel.endswith(".bin"):
            blob_rel = f"fde/blobs/portal_uploads/{src.name}"
        elif rel.startswith("fde/engagements/"):
            parts = rel.split("/")
            if len(parts) == 6 and parts[3] == "external-receipts" and parts[4] == "raw":
                blob_rel = f"fde/blobs/external_receipts_raw/{parts[2]}/{parts[5]}"
            elif len(parts) >= 5 and parts[3] == "ac-runs":
                tail = "/".join(parts[4:])
                if not tail.endswith((".json", ".jsonl")):
                    blob_rel = f"fde/blobs/ac_run_artifacts/{parts[2]}/{tail}"
        if blob_rel:
            blob_dst = (target_resolved / blob_rel).resolve()
            if blob_dst.is_relative_to(target_resolved) and not blob_dst.exists():
                blob_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, blob_dst)
    return copied


def _stage_blobs_to_active_s3(source_root: Path, rel_paths: list[str], *, env: Mapping[str, str] | None = None) -> int:
    """当环境已启用 BANDI_BLOB_BACKEND=s3 时，将重型大文件直接搬迁至 S3/MinIO 对象存储。"""
    blob_info = fde_blob_store.blob_store_status(source_root, env=env)
    if blob_info.get("backend") != "s3" or not blob_info.get("ready"):
        return 0
    store_obj = fde_blob_store.resolve_blob_store(source_root, env=env)
    uploaded = 0
    for rel in rel_paths:
        src = (source_root / rel).resolve()
        if not src.is_file() or not src.is_relative_to(source_root):
            continue
        ns = ""
        bkey = ""
        if rel.startswith("fde/portal/uploads/") and rel.endswith(".bin"):
            ns, bkey = "portal_uploads", src.name
        elif rel.startswith("fde/blobs/"):
            rest = rel[len("fde/blobs/") :]
            if "/" in rest:
                ns, bkey = rest.split("/", 1)
        elif rel.startswith("fde/engagements/"):
            parts = rel.split("/")
            if len(parts) == 6 and parts[3] == "external-receipts" and parts[4] == "raw":
                ns, bkey = "external_receipts_raw", f"{parts[2]}/{parts[5]}"
            elif len(parts) >= 5 and parts[3] == "ac-runs":
                tail = "/".join(parts[4:])
                if not tail.endswith((".json", ".jsonl")):
                    ns, bkey = "ac_run_artifacts", f"{parts[2]}/{tail}"
        if ns and bkey:
            store_obj.put_file(ns, bkey, src)
            uploaded += 1
    return uploaded


def migrate_file_to_ha_repository(
    source_data_dir: Path,
    target_repo: Any,
    *,
    target_data_dir: Path | None = None,
    dry_run: bool = False,
    verify: bool = True,
) -> dict[str, Any]:
    """将 File-First 数据目录全量无损迁移至全新空的 PostgreSQL / SQLite-HA 仓储。

    遵循 `portal.lock → .fde.lock` 统一锁序防死锁；dry-run 零 DDL；
    真实迁移先校验空库/空冷目录、预写冷产物与上传字节、单事务入库并在提交前完成行数核对。
    """
    from .pg_repository import HaStorageError

    root = Path(source_data_dir).resolve()
    lock_path = root / "fde" / ".fde.lock"
    with portal_store.portal_process_lock(root), process_file_lock(lock_path):
        plan = _collect_file_first_migration_plan(root)

    # 校验目标库必须为空（dry-run 下零 DDL 只读查询）
    assert_ha_target_empty(target_repo, create_schema=not dry_run)

    target_dir_resolved: Path | None = None
    if target_data_dir is not None:
        target_dir_resolved = Path(target_data_dir).resolve()
        if target_dir_resolved.exists() and any(target_dir_resolved.iterdir()):
            raise HaStorageError(
                "target_not_empty",
                f"目标冷产物目录非空（{target_dir_resolved}），为防止覆写现有文件已硬拦截",
            )

    cold_files: list[str] = list(plan["cold_files"])
    upload_blobs: list[str] = list(plan["upload_blob_files"])
    cold_warning = ""
    if target_dir_resolved is None and cold_files:
        cold_warning = (
            f"源目录含 {len(cold_files)} 个本地冷产物/上传字节（其中上传字节 {len(upload_blobs)} 个），"
            "未指定 target_data_dir，请通过 --target-data-dir 或外部对象存储同步，避免附件/冷资产缺失。"
        )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "source_data_dir": str(root),
            "target_dialect": str(target_repo.dialect),
            "migrated_engagements": plan["engagements"],
            "migrated_counts_by_namespace": plan["ns_counts"],
            "kv_rows": len(plan["kv_rows"]),
            "events_migrated": len(plan["event_rows"]),
            "run_events_migrated": len(plan["run_event_rows"]),
            "cold_files_noted": len(cold_files),
            "cold_files_copied": 0,
            "cold_files_skipped_count": len(cold_files) if target_dir_resolved is None else 0,
            "cold_files_skipped_sample": cold_files[:20] if target_dir_resolved is None else [],
            "cold_files_warning": cold_warning,
            "post_verify_passed": False,
        }

    # 先拷贝冷产物/上传字节（确保磁盘满/权限错时不会污染已提交数据库）；若启用 S3 则同时直推对象存储
    cold_copied = 0
    s3_blobs_uploaded = 0
    created_target_dir = False
    if target_dir_resolved is not None and cold_files:
        created_target_dir = not target_dir_resolved.exists()
        try:
            cold_copied = _stage_cold_files_to_dir(root, cold_files, target_dir_resolved)
        except Exception:
            if created_target_dir:
                shutil.rmtree(target_dir_resolved, ignore_errors=True)
            raise
    if upload_blobs:
        s3_blobs_uploaded = _stage_blobs_to_active_s3(root, upload_blobs)

    # 单事务全量写入 + 提交前行数核对：任何失败完整回滚并清理已写冷目录
    conn = target_repo._open_tx()
    try:
        kv_written = 0
        for idx in range(0, len(plan["kv_rows"]), 200):
            kv_written += restore_logical_snapshot_rows(
                target_repo, "bandi_kv_documents", plan["kv_rows"][idx : idx + 200], conn=conn
            )
        ev_written = 0
        for idx in range(0, len(plan["event_rows"]), 200):
            ev_written += restore_logical_snapshot_rows(
                target_repo, "bandi_event_chain", plan["event_rows"][idx : idx + 200], conn=conn
            )
        re_written = 0
        for idx in range(0, len(plan["run_event_rows"]), 200):
            re_written += restore_logical_snapshot_rows(
                target_repo, "bandi_run_events", plan["run_event_rows"][idx : idx + 200], conn=conn
            )
        if kv_written != len(plan["kv_rows"]) or ev_written != len(plan["event_rows"]) or re_written != len(plan["run_event_rows"]):
            raise HaStorageError("corrupt", "事务提交前写入行数与迁移计划不一致")
        target_repo._close_tx(conn, commit=True)
    except Exception:
        target_repo._close_tx(conn, commit=False)
        if target_dir_resolved is not None and cold_copied > 0:
            if created_target_dir:
                shutil.rmtree(target_dir_resolved, ignore_errors=True)
            else:
                for child in list(target_dir_resolved.iterdir()):
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
        raise

    post_verify_passed = False
    if verify:
        after_counts = inspect_ha_table_counts(target_repo)
        if (
            after_counts["bandi_kv_documents"] != kv_written
            or after_counts["bandi_event_chain"] != ev_written
            or after_counts["bandi_run_events"] != re_written
        ):
            raise HaStorageError("corrupt", "迁后目标库行数对账不一致")
        packet_eids = set(plan["engagements_with_packet"])
        for eid in plan["engagements"]:
            eng = target_repo.load_engagement(eid)
            if eng.engagement_id != eid:
                raise HaStorageError("corrupt", f"迁后项目读取不匹配：{eid}")
            if eid in packet_eids:
                pkt = target_repo.load_packet(eid)
                if pkt.engagement_id != eid:
                    raise HaStorageError("corrupt", f"迁后 GoLivePacket 校验失败：{eid}")
            chain = target_repo.load_event_chain(eid)
            if chain and not fde_events.verify_events(chain, eid):
                raise HaStorageError("corrupt", f"迁后事件链复核失败：{eid}")
        post_verify_passed = True

    return {
        "ok": True,
        "dry_run": False,
        "source_data_dir": str(root),
        "target_dialect": str(target_repo.dialect),
        "migrated_engagements": plan["engagements"],
        "migrated_counts_by_namespace": plan["ns_counts"],
        "kv_rows": kv_written,
        "events_migrated": ev_written,
        "run_events_migrated": re_written,
        "cold_files_noted": len(cold_files),
        "cold_files_copied": cold_copied,
        "s3_blobs_uploaded": s3_blobs_uploaded,
        "cold_files_skipped_count": len(cold_files) if target_dir_resolved is None else 0,
        "cold_files_skipped_sample": cold_files[:20] if target_dir_resolved is None else [],
        "cold_files_warning": cold_warning,
        "post_verify_passed": post_verify_passed,
    }


# ==============================================================================
# 3. 备份包真目标恢复（支持 v2→PG/SQLite-HA、v1→PG/SQLite-HA、v1→File Dir）
# ==============================================================================


def restore_backup_to_target(
    backup_zip: Path,
    *,
    target_repo: Any = None,
    target_data_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """将已验真的备份包真正恢复至全新空目标（PostgreSQL / SQLite-HA 或空数据目录）。

    三道安全护栏：
    1. 写入目标前，先在隔离临时沙箱完整跑通 `airgap_ops.verify_and_restore_drill`（强制 File 隔离验签）；
    2. 目标库/目标目录非空一律 fail-closed 拒写（dry-run 零 DDL）；
    3. 冷产物与上传字节先安全解压再提交单一 ACID 事务，任何错误原子回滚并清理目录，确保可重试。
    """
    from .pg_repository import HaStorageError, LOGICAL_BACKUP_TABLES

    if target_repo is None and target_data_dir is None:
        raise airgap_ops.AirgapOpsError("invalid", "必须至少指定 target_repo 或 target_data_dir")

    zp = Path(backup_zip).resolve()
    if not zp.is_file():
        raise airgap_ops.AirgapOpsError("not_found", f"备份包不存在：{zp}")

    # 护栏 1：写入目标前先做完整隔离沙箱验真
    pre_dir = Path(tempfile.mkdtemp(prefix="bandi-restore-precheck-"))
    try:
        sandbox_root = pre_dir / "sandbox"
        drill = airgap_ops.verify_and_restore_drill(zp, sandbox_root)
        if not drill.get("drill_passed"):
            raise airgap_ops.AirgapOpsError(
                "corrupt",
                f"备份包前置验真失败（{len(drill.get('corrupt_items') or [])} 项异常），已阻止恢复至目标库",
            )
        fmt_ver = int(drill.get("format_version") or 1)

        # 护栏 2：检查目标库与目标目录非空硬锁（dry-run 零 DDL）
        if target_repo is not None:
            assert_ha_target_empty(target_repo, create_schema=not dry_run)
        target_dir_resolved: Path | None = None
        if target_data_dir is not None:
            target_dir_resolved = Path(target_data_dir).resolve()
            if target_dir_resolved.exists() and any(target_dir_resolved.iterdir()):
                raise airgap_ops.AirgapOpsError(
                    "target_not_empty",
                    f"目标恢复目录非空（{target_dir_resolved}），为防止覆写现有数据已硬拦截",
                )

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "backup_zip": str(zp),
                "format_version": fmt_ver,
                "bundle_sha256": str(drill.get("bundle_sha256") or ""),
                "restored_engagements": list(drill.get("restored_engagements") or []),
                "table_counts": dict(drill.get("table_counts") or {}),
                "target_dialect": str(target_repo.dialect) if target_repo is not None else "file",
                "post_verify_passed": False,
            }

        # 分支 A：v1 File-First 备份恢复至 HA 目标库（无缝升级路径，冷产物前置落盘防半提交）
        if fmt_ver == 1 and target_repo is not None:
            mig = migrate_file_to_ha_repository(
                sandbox_root,
                target_repo,
                target_data_dir=target_dir_resolved,
                dry_run=False,
                verify=True,
            )
            return {
                "ok": True,
                "dry_run": False,
                "backup_zip": str(zp),
                "format_version": 1,
                "bundle_sha256": str(drill.get("bundle_sha256") or ""),
                "target_dialect": str(target_repo.dialect),
                "restored_engagements": mig["migrated_engagements"],
                "table_counts": {
                    "bandi_kv_documents": mig["kv_rows"],
                    "bandi_event_chain": mig["events_migrated"],
                    "bandi_distributed_jobs": 0,
                    "bandi_run_events": mig["run_events_migrated"],
                },
                "cold_files_restored": int(mig.get("cold_files_copied") or 0),
                "unrestored_cold_files_count": int(mig.get("cold_files_skipped_count") or 0),
                "cold_files_warning": str(mig.get("cold_files_warning") or ""),
                "post_verify_passed": bool(mig["post_verify_passed"]),
            }

        # 分支 B：v1 File-First 备份恢复至空本地目录
        if fmt_ver == 1 and target_dir_resolved is not None:
            target_dir_resolved.mkdir(parents=True, exist_ok=True)
            shutil.copytree(sandbox_root, target_dir_resolved, dirs_exist_ok=True)
            return {
                "ok": True,
                "dry_run": False,
                "backup_zip": str(zp),
                "format_version": 1,
                "bundle_sha256": str(drill.get("bundle_sha256") or ""),
                "target_dialect": "file",
                "restored_engagements": list(drill.get("restored_engagements") or []),
                "table_counts": {},
                "cold_files_restored": sum(1 for p in target_dir_resolved.rglob("*") if p.is_file()),
                "unrestored_cold_files_count": 0,
                "cold_files_warning": "",
                "post_verify_passed": True,
            }

        # 分支 C：v2 HA 逻辑备份恢复至真实空 PostgreSQL / SQLite-HA 库（先解压冷产物与上传字节，再单 ACID 事务提交）
        if target_repo is None:
            raise airgap_ops.AirgapOpsError(
                "invalid",
                "v2 HA 逻辑备份恢复需要指定 target_repo（PostgreSQL DSN 或 SQLite-HA 路径）",
            )

        _ALLOWED_RESTORE_BLOB_PREFIXES = (
            "fde/blobs/portal_uploads/",
            "fde/blobs/external_receipts_raw/",
            "fde/blobs/ac_run_artifacts/",
        )
        restored_counts: dict[str, int] = {t: 0 for t in LOGICAL_BACKUP_TABLES}
        cold_files_restored = 0
        blobs_restored_to_s3 = 0
        cold_members: list[tuple[str, zipfile.ZipInfo]] = []
        created_target_dir = target_dir_resolved is not None and not target_dir_resolved.exists()
        with zipfile.ZipFile(zp, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = airgap_ops._validate_zip_member_name(info.filename)
                if (
                    rel == airgap_ops.BACKUP_MANIFEST
                    or rel.startswith("ha_logical/")
                    or rel.startswith(("fde/.sessions/", "fde/.index/", "fde/backups/"))
                ):
                    continue
                if rel.startswith("fde/blobs/") and not rel.startswith(_ALLOWED_RESTORE_BLOB_PREFIXES):
                    continue
                cold_members.append((rel, info))

            # 若目标环境已开启 S3/MinIO BlobStore，先将备份中的全部 fde/blobs/<ns>/<key> 还原到活动 S3 桶
            s3_probe_root = target_dir_resolved if target_dir_resolved is not None else zp.parent
            s3_status = fde_blob_store.blob_store_status(s3_probe_root)
            if s3_status.get("backend") == "s3" and s3_status.get("ready") and cold_members:
                s3_store = fde_blob_store.resolve_blob_store(s3_probe_root)
                for rel, info in cold_members:
                    if not rel.startswith("fde/blobs/"):
                        continue
                    rest_path = rel[len("fde/blobs/") :]
                    if "/" not in rest_path:
                        continue
                    b_ns, b_key = rest_path.split("/", 1)
                    raw_blob = airgap_ops._read_zip_member_bounded(zf, info, airgap_ops.MAX_ARCHIVE_BYTES)
                    s3_store.put_bytes(b_ns, b_key, raw_blob)
                    blobs_restored_to_s3 += 1

            # 先解压冷产物与本地上传/重型载荷字节（解压失败时数据库尚未提交，保持空库可重试）
            if target_dir_resolved is not None and cold_members:
                try:
                    target_dir_resolved.mkdir(parents=True, exist_ok=True)
                    for rel, info in cold_members:
                        dest = (target_dir_resolved / rel).resolve()
                        if not dest.is_relative_to(target_dir_resolved) or dest == target_dir_resolved:
                            raise airgap_ops.AirgapOpsError("unsafe_archive", f"冷产物恢复路径越界：{rel}")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        raw_cold = airgap_ops._read_zip_member_bounded(zf, info, airgap_ops.MAX_ARCHIVE_BYTES)
                        dest.write_bytes(raw_cold)
                        cold_files_restored += 1
                except Exception:
                    if created_target_dir:
                        shutil.rmtree(target_dir_resolved, ignore_errors=True)
                    else:
                        for child in list(target_dir_resolved.iterdir()):
                            if child.is_dir():
                                shutil.rmtree(child, ignore_errors=True)
                            else:
                                child.unlink(missing_ok=True)
                    raise

            conn = target_repo._open_tx()
            try:
                for tbl in LOGICAL_BACKUP_TABLES:
                    rel = f"ha_logical/{tbl}.jsonl"
                    batch: list[dict[str, Any]] = []
                    with zf.open(rel, "r") as fh:
                        for raw_line in airgap_ops._iter_bounded_lines(fh):
                            text = raw_line.decode("utf-8", errors="replace").strip()
                            if not text:
                                continue
                            batch.append(json.loads(text))
                            if len(batch) >= 200:
                                restored_counts[tbl] += restore_logical_snapshot_rows(
                                    target_repo, tbl, batch, conn=conn
                                )
                                batch.clear()
                    if batch:
                        restored_counts[tbl] += restore_logical_snapshot_rows(
                            target_repo, tbl, batch, conn=conn
                        )
                target_repo._close_tx(conn, commit=True)
            except Exception:
                target_repo._close_tx(conn, commit=False)
                if target_dir_resolved is not None and cold_files_restored > 0:
                    if created_target_dir:
                        shutil.rmtree(target_dir_resolved, ignore_errors=True)
                    else:
                        for child in list(target_dir_resolved.iterdir()):
                            if child.is_dir():
                                shutil.rmtree(child, ignore_errors=True)
                            else:
                                child.unlink(missing_ok=True)
                raise

        # 护栏 3：恢复后直接在真实目标库上重跑对账与逐项目哈希链验证
        live_counts = inspect_ha_table_counts(target_repo)
        for tbl in LOGICAL_BACKUP_TABLES:
            if live_counts[tbl] != restored_counts[tbl]:
                raise HaStorageError("corrupt", f"恢复后表行数不符：{tbl} expected={restored_counts[tbl]} got={live_counts[tbl]}")
        restored_engagements = list(drill.get("restored_engagements") or [])
        for eid in restored_engagements:
            eng = target_repo.load_engagement(eid)
            if eng.engagement_id != eid:
                raise HaStorageError("corrupt", f"恢复后项目校验失败：{eid}")
            chain = target_repo.load_event_chain(eid)
            if chain and not fde_events.verify_events(chain, eid):
                raise HaStorageError("corrupt", f"恢复后事件哈希链校验失败：{eid}")

        unrestored_cold = (
            [
                rel
                for rel, _ in cold_members
                if not (blobs_restored_to_s3 > 0 and rel.startswith("fde/blobs/"))
            ]
            if target_dir_resolved is None
            else []
        )
        cold_warning = (
            f"备份包包含 {len(unrestored_cold)} 个冷产物/上传字节文件，因未提供 --target-data-dir 未落盘恢复。"
            if unrestored_cold
            else ""
        )

        return {
            "ok": True,
            "dry_run": False,
            "backup_zip": str(zp),
            "format_version": fmt_ver,
            "schema_version": str(drill.get("schema_version") or airgap_ops.HA_LOGICAL_BACKUP_SCHEMA),
            "bundle_sha256": str(drill.get("bundle_sha256") or ""),
            "target_dialect": str(target_repo.dialect),
            "restored_engagements": restored_engagements,
            "table_counts": restored_counts,
            "cold_files_restored": cold_files_restored,
            "blobs_restored_to_s3": blobs_restored_to_s3,
            "unrestored_cold_files_count": len(unrestored_cold),
            "unrestored_cold_files_sample": unrestored_cold[:20],
            "cold_files_warning": cold_warning,
            "post_verify_passed": True,
        }
    finally:
        shutil.rmtree(pre_dir, ignore_errors=True)


__all__ = [
    "assert_ha_target_empty",
    "export_engagement_to_files",
    "export_logical_snapshot_stream",
    "inspect_ha_table_counts",
    "migrate_file_to_ha_repository",
    "restore_backup_to_target",
    "restore_logical_snapshot_rows",
]
