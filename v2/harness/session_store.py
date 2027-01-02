"""BlobStore 长会话分流、热 KV 紧凑会话头（< 4 KiB）、Pin 区免疫 Compaction 与 Append-Only Checkpoint 派生。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from v2.fde import state_io, store as fde_store

from .abi import EngineSession, HarnessError, HarnessEvent, utc_now_iso

HARNESS_HEADER_NS = "worker_job"
HARNESS_HEADER_PREFIX = "harness:"
HARNESS_TRANSCRIPT_BLOB_NS = "harness_transcripts"
MAX_HEADER_BYTES = 4096


def _sessions_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(Path(data_dir), fde_store.validate_safe_id(engagement_id, "engagement_id")) / "harness-sessions"


def _header_doc_key(engagement_id: str, session_id: str) -> str:
    return f"{HARNESS_HEADER_PREFIX}{engagement_id}:{session_id}"


def _header_file(data_dir: Path, engagement_id: str, session_id: str) -> Path:
    return _sessions_dir(data_dir, engagement_id) / f"{fde_store.validate_safe_id(session_id, 'session_id')}.header.json"


def _transcript_file(data_dir: Path, engagement_id: str, session_id: str) -> Path:
    return _sessions_dir(data_dir, engagement_id) / f"{fde_store.validate_safe_id(session_id, 'session_id')}.transcript.jsonl"


def _transcript_blob_key(engagement_id: str, session_id: str) -> str:
    return f"{engagement_id}/{session_id}.transcript.jsonl"


def save_session_state(data_dir: Path, session: EngineSession, events: Sequence[HarnessEvent | Mapping[str, Any]]) -> dict[str, Any]:
    """全量 transcript 写 BlobStore（SHA-256 验真），热 KV 仅写严格 < 4 KiB 会话头。"""
    eid = fde_store.validate_safe_id(session.engagement_id, "engagement_id")
    sid = fde_store.validate_safe_id(session.session_id, "session_id")
    lines = [json.dumps(ev.as_dict() if isinstance(ev, HarnessEvent) else dict(ev), ensure_ascii=False, sort_keys=True) for ev in events]
    raw_bytes = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    blob_key, t_path = _transcript_blob_key(eid, sid), _transcript_file(data_dir, eid, sid)
    if not state_io.is_ha_mode(data_dir):
        t_path.parent.mkdir(parents=True, exist_ok=True)
    blob_meta = state_io.put_verified_blob(
        Path(data_dir), blob_namespace=HARNESS_TRANSCRIPT_BLOB_NS, blob_key=blob_key,
        raw_bytes=raw_bytes, file_path=t_path, content_type="application/x-ndjson; charset=utf-8",
    )
    session.blob_key, session.blob_sha256, session.event_count, session.updated_at = blob_key, str(blob_meta["sha256"]), len(lines), utc_now_iso()

    header = session.to_header_dict()
    encoded = json.dumps(header, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if len(encoded) >= MAX_HEADER_BYTES:
        header["verification_summary"] = {"passed": bool((header.get("verification_summary") or {}).get("passed")), "truncated": True}
        encoded = json.dumps(header, ensure_ascii=False, sort_keys=True).encode("utf-8")
        if len(encoded) >= MAX_HEADER_BYTES:
            raise HarnessError("header_too_large", f"会话头体积 {len(encoded)} B 超出 4 KiB 红线")

    state_io.write_json_doc(
        Path(data_dir), namespace=HARNESS_HEADER_NS, doc_key=_header_doc_key(eid, sid),
        engagement_id=eid, file_path=_header_file(data_dir, eid, sid), payload=header, ensure_ascii=False, indent=2,
    )
    return header


def load_session_header(data_dir: Path, engagement_id: str, session_id: str) -> dict[str, Any] | None:
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    sid = fde_store.validate_safe_id(session_id, "session_id")
    return state_io.read_json_doc(Path(data_dir), namespace=HARNESS_HEADER_NS, doc_key=_header_doc_key(eid, sid), file_path=_header_file(data_dir, eid, sid))


def list_session_headers(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    repo = state_io.active_repo(Path(data_dir))
    items: list[dict[str, Any]] = []
    if repo is not None:
        prefix = f"{HARNESS_HEADER_PREFIX}{eid}:"
        items = [dict(doc) for dk, doc in repo.list_documents(HARNESS_HEADER_NS, engagement_id=eid) if str(dk).startswith(prefix) and isinstance(doc, dict)]
    else:
        sdir = _sessions_dir(data_dir, eid)
        if sdir.is_dir():
            for fp in sorted(sdir.glob("*.header.json")):
                try:
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(doc, dict):
                        items.append(doc)
                except (OSError, ValueError):
                    continue
    items.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
    return items


def load_session_transcript(data_dir: Path, engagement_id: str, session_id: str) -> list[dict[str, Any]]:
    """从 BlobStore 按 header.blob_sha256 强制验真读取全量会话事件流（篡改即 fail-closed）。"""
    header = load_session_header(data_dir, engagement_id, session_id)
    if header is None:
        raise HarnessError("not_found", f"Harness 会话不存在：{session_id}")
    try:
        raw = state_io.get_verified_blob(
            Path(data_dir), blob_namespace=HARNESS_TRANSCRIPT_BLOB_NS,
            blob_key=str(header.get("blob_key") or _transcript_blob_key(engagement_id, session_id)),
            expected_sha256=str(header.get("blob_sha256") or ""), file_path=_transcript_file(data_dir, engagement_id, session_id),
        )
    except state_io.StateIoError as exc:
        raise HarnessError("integrity_error", f"会话事件流 Blob 哈希验真失败：{exc}") from exc
    return [json.loads(line) for line in raw.decode("utf-8", errors="replace").splitlines() if line.strip()]


def compact_messages(
    messages: Sequence[Mapping[str, Any]], pinned_context: str, *, threshold_chars: int = 48_000, keep_tail: int = 4,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Pin 区免疫分层压缩：ARD AC / 业务确认事实 / 红线永不参与摘要，且绝不拆断 assistant.tool_calls 与 role=tool 配对。"""
    total_chars = sum(len(json.dumps(dict(m), ensure_ascii=False)) for m in messages)
    if total_chars <= threshold_chars or len(messages) <= keep_tail + 2:
        return [dict(m) for m in messages], None
    cut = max(1, len(messages) - keep_tail)
    while cut > 1 and str(messages[cut].get("role") or "") == "tool":
        cut -= 1
    if cut <= 1:
        return [dict(m) for m in messages], None
    head, middle, tail = dict(messages[0]), list(messages[1:cut]), [dict(m) for m in messages[cut:]]
    digest = [f"- [{m.get('role', 'user')}] {str(m.get('content') or m.get('tool_calls') or '').strip().splitlines()[0][:140]}" for m in middle if str(m.get("content") or m.get("tool_calls") or "").strip()]
    summary = "【历史轮次确定性压缩摘要】\n" + "\n".join(digest[:24])
    summary_sha = hashlib.sha256(summary.encode("utf-8")).hexdigest()
    pinned_sha = hashlib.sha256(str(pinned_context or "").encode("utf-8")).hexdigest()
    compacted = [head, {"role": "user", "content": f"{summary}\n\n[PINNED_GUARD_SHA={pinned_sha[:16]}]"}, *tail]
    return compacted, {
        "dropped_messages": len(middle), "before_chars": total_chars,
        "after_chars": sum(len(json.dumps(m, ensure_ascii=False)) for m in compacted),
        "summary_sha256": summary_sha, "pinned_sha256": pinned_sha, "pinned_preserved": True,
    }


def fork_session_checkpoint(
    data_dir: Path, engagement_id: str, parent_session_id: str, checkpoint_seq: int, *, actor: str, note: str = "",
) -> dict[str, Any]:
    """Append-Only 检查点派生新子会话（严禁破坏性原地回滚；零信用继承）。"""
    parent_header = load_session_header(data_dir, engagement_id, parent_session_id)
    if parent_header is None:
        raise HarnessError("not_found", f"父会话不存在：{parent_session_id}")
    parent_events = load_session_transcript(data_dir, engagement_id, parent_session_id)
    seq_cut = int(checkpoint_seq)
    if seq_cut < 0 or seq_cut > len(parent_events):
        raise HarnessError("invalid", f"checkpoint_seq 越界：{seq_cut}（可用 0..{len(parent_events)}）")

    new_sid = f"hses_{uuid.uuid4().hex[:12]}"
    sliced = [dict(ev) for ev in parent_events[:seq_cut]]
    sliced.append(HarnessEvent(
        seq=len(sliced) + 1, ts=utc_now_iso(), kind="artifact_delta", turn_id="fork",
        data={"forked_from": parent_session_id, "checkpoint_seq": seq_cut, "actor": str(actor or "fde@local"), "note": str(note or "")[:300], "inherited_verification_credit": False},
    ).as_dict())
    child = EngineSession.from_header(
        parent_header, session_id=new_sid, actor=str(actor or parent_header.get("actor") or "fde@local"),
        phase="ready", sandbox_dir="", parent_session_id=parent_session_id, parent_checkpoint_seq=seq_cut,
        step_count=0, total_tokens=0, token_warned=False, cancel_requested=False,
        pending_permission=None, turn_end_reason=None, verification_summary=None, created_at=utc_now_iso(),
    )
    return {"session": save_session_state(data_dir, child, sliced), "events": sliced}
