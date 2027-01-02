"""Client Portal 发布版本 / 封存快照（TASK-063 起；TASK-071 改为“FDE 显式发布 + 严格白名单”）。

快照 = 某一次“客户发布版本”的规范化 JSON 的 sha256；审批都锚定在**已发布**快照哈希上。

使用说明（TASK-071）：
    snap = publish_release(data_dir, "e1", published_by="fde@corp.com")   # FDE 显式发布当前候选内容
    cur = published_snapshot(data_dir, "e1")      # 客户当前版本（无发布 → None；损坏 → SnapshotError("corrupt")）
    sha = current_snapshot_sha(data_dir, "e1")    # 已发布 sha；无发布 → ""（不再现场从 live 数据算）
    ids = latest_ac_ids(data_dir, "e1")           # 已发布版本里的 AC id；无发布 → []
    shell = unpublished_payload(data_dir, "e1")   # 无发布时的客户安全壳（只含 engagement 基本字段）
    again = load_snapshot(data_dir, snap.snapshot_id)
    seal_snapshot(...)                            # 向后兼容入口 = publish_release

客户字段白名单（build_snapshot_payload 组装候选发布 payload；任何对象都不透传 raw dict）：
    engagement : ENGAGEMENT_FIELDS
    ard        : 只取版本号最大的 status == "locked" 的 ARD；键恰好 ARD_FIELDS（无 assumptions / created_at）
    acceptance : 每项恰好 AC_FIELDS（无 owner）
    evidence   : visibility == client 且未作废；每项恰好 EVIDENCE_FIELDS
    packet     : status ∈ ("ready","signed") 才出现；键恰好 PACKET_FIELDS（无 signoffs / 备注）

文件：
    <data_dir>/fde/engagements/<id>/portal/snapshots/<sha256>.json
        内容 {"payload": ..., "captured_at": ...}；已存在则不覆盖（不可变）。
        TASK-069：已存在但损坏 → SnapshotError("corrupt")，绝不覆盖。
    <data_dir>/fde/engagements/<id>/portal/current-release.json
        当前发布指针 {"snapshot_sha256", "published_at", "published_by"}；不参与快照 payload / hash。
        同 sha 重复发布不刷新指针；新 sha 才更新（原子写）。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _now
from .models import PortalError

# 不参与哈希的易变字段（任何层级的同名键都剔除；白名单本身已不含这些键，这里只是兜底）
VOLATILE_KEYS: frozenset[str] = frozenset({
    "created_at", "captured_at", "used_at", "updated_at", "last_seen_at", "ts",
})

# ---------------------------------------------------------------- 客户字段白名单（TASK-071）
# engagement 只暴露这些字段给客户
ENGAGEMENT_FIELDS: tuple[str, ...] = (
    "tenant_id", "engagement_id", "customer", "title", "stage", "data_level",
)
# ARD：只有 locked 版本进客户版本；绝不含 assumptions / created_at / 任何扩展字段
ARD_FIELDS: tuple[str, ...] = (
    "engagement_id", "version", "problem", "scope", "non_goals", "acceptance", "status",
)
# AC：排除 owner（可能是内部人员）
AC_FIELDS: tuple[str, ...] = ("ac_id", "statement", "verification")
# 证据：排除 visibility / engagement_id / created_at / invalidated_by / 内部扩展字段
EVIDENCE_FIELDS: tuple[str, ...] = ("evidence_id", "ac_ids", "kind", "ref", "sha256")
# Go-Live 包：排除 signoffs / 备注 / handover_notes / created_at / 扩展字段
PACKET_FIELDS: tuple[str, ...] = ("status", "evidence_ids")
# 只有这些状态的 packet 视为“可给客户看”；draft / 未知状态 = 未发布
CLIENT_PACKET_STATUSES: tuple[str, ...] = ("ready", "signed")

#: 发布指针文件名（位于 <engagement>/portal/ 下）
RELEASE_POINTER = "current-release.json"
#: published_by 只作元数据，截断到合理长度
PUBLISHED_BY_MAX = 200

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def is_sha256_hex(value: Any) -> bool:
    """是否为 64 位小写 hex 字符串（快照 SHA 的唯一合法形态）。"""
    return isinstance(value, str) and bool(_SHA_RE.match(value))


class SnapshotError(PortalError):
    """快照错误：not_found / corrupt / engagement_missing。"""


class SnapshotStale(SnapshotError):
    """提交的快照哈希不是当前已发布快照（客户看到的版本已变化或尚未发布）。"""

    def __init__(self, message: str = "") -> None:
        super().__init__("snapshot_stale", message or "快照已过期，请刷新后重新审阅")


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str          # 完整 sha256 hex
    sha256: str               # 同 snapshot_id
    payload: dict             # 规范化后的客户可见内容（白名单）
    captured_at: str          # UTC ISO；不参与哈希


# ---------------------------------------------------------------- 工具

def canonical_json(payload: dict) -> str:
    """规范化 JSON：键排序、无空白、保留中文。"""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha(payload: dict) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _strip_volatile(value: Any) -> Any:
    """递归去掉易变字段，list/tuple 统一成 list。（保密不依赖它：白名单自身完备）"""
    if isinstance(value, dict):
        return {str(k): _strip_volatile(v) for k, v in value.items() if str(k) not in VOLATILE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_strip_volatile(v) for v in value]
    return value


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _safe_root(data_dir: Path, engagement_id: str) -> Path:
    """engagement 目录（路径安全校验走 fde_store.engagement_dir）；非法 id → engagement_missing。"""
    try:
        return fde_store.engagement_dir(data_dir, engagement_id)
    except ValueError as exc:
        raise SnapshotError("engagement_missing", "engagement_id 非法") from exc


def snapshots_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "snapshots"


def release_pointer_path(data_dir: Path, engagement_id: str) -> Path:
    """当前发布指针文件路径：<engagement>/portal/current-release.json。"""
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / RELEASE_POINTER


def _text(value: Any) -> str:
    """标量转字符串；None → ""；dict/list 等非标量一律丢弃为 ""（不透传结构）。"""
    if value is None or isinstance(value, (dict, list, tuple)):
        return ""
    return str(value)


def _str_list(value: Any) -> list[str]:
    """统一成字符串 list：单个字符串 → [s]；list/tuple → 逐项转字符串（跳过非标量）。"""
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v is not None and not isinstance(v, (dict, list, tuple))]
    return []


# ---------------------------------------------------------------- 白名单投影（TASK-071）

def _engagement_view(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: raw.get(k) for k in ENGAGEMENT_FIELDS}


def _ac_view(row: dict[str, Any]) -> dict[str, str]:
    return {"ac_id": _text(row.get("ac_id")), "statement": _text(row.get("statement")),
            "verification": _text(row.get("verification"))}


def _acceptance_view(raw_ard: dict[str, Any]) -> list[dict[str, str]]:
    rows = raw_ard.get("acceptance")
    if not isinstance(rows, (list, tuple)):
        return []
    return [_ac_view(row) for row in rows if isinstance(row, dict)]


def _ard_view(raw_ard: dict[str, Any], fallback_version: int) -> dict[str, Any]:
    """ARD 只输出 ARD_FIELDS 七个键；version 取文件内容（非法则回退到文件名里的版本号）。"""
    version = raw_ard.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        version = fallback_version
    return {
        "engagement_id": _text(raw_ard.get("engagement_id")),
        "version": version,
        "problem": _text(raw_ard.get("problem")),
        "scope": _text(raw_ard.get("scope")),
        "non_goals": _str_list(raw_ard.get("non_goals")),
        "acceptance": _acceptance_view(raw_ard),
        "status": "locked",
    }


def _evidence_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "evidence_id": _text(row.get("evidence_id")),
        "ac_ids": _str_list(row.get("ac_ids")),
        "kind": _text(row.get("kind")),
        "ref": _text(row.get("ref")),
        "sha256": _text(row.get("sha256")),
    }


def _packet_view(raw: dict[str, Any] | None, visible_ids: list[str]) -> dict[str, Any] | None:
    """packet 只在 ready / signed 时出现；evidence_ids 只留客户可见证据（保持原序、去重）。"""
    if raw is None:
        return None
    status = raw.get("status")
    if status not in CLIENT_PACKET_STATUSES:
        return None
    allowed = set(visible_ids)
    ids: list[str] = []
    for eid in _str_list(raw.get("evidence_ids")):
        if eid in allowed and eid not in ids:
            ids.append(eid)
    return {"status": str(status), "evidence_ids": ids}


def _ard_files(root: Path) -> list[tuple[int, Path]]:
    """ard-v<N>.json 文件按版本号降序。"""
    found: list[tuple[int, Path]] = []
    for path in root.glob("ard-v*.json"):
        try:
            version = int(path.stem.split("-v", 1)[1])
        except (IndexError, ValueError):
            continue
        found.append((version, path))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _latest_locked_ard(data_dir: Path, root: Path, engagement_id: str) -> tuple[int, dict[str, Any]] | None:
    """版本号最大的 status == "locked" 的 ARD；draft / superseded / 未知状态一律跳过。"""
    repo = store._ha_repo(data_dir)
    if repo is not None:
        best: tuple[int, dict[str, Any]] | None = None
        for key, raw in repo.list_documents("ard", engagement_id=engagement_id):
            if not isinstance(raw, dict) or raw.get("status") != "locked":
                continue
            try:
                ver = int(raw.get("version") or str(key).rsplit(":", 1)[-1].lstrip("v"))
            except (TypeError, ValueError):
                continue
            if best is None or ver > best[0]:
                best = (ver, raw)
        return best
    for version, path in _ard_files(root):
        raw = _read_json(path)
        if raw is not None and raw.get("status") == "locked":
            return version, raw
    return None


def _client_evidence(data_dir: Path, root: Path, engagement_id: str) -> list[dict[str, Any]]:
    """只取 visibility == client 且未作废的证据（白名单投影）；旧数据缺 visibility 视为 internal。"""
    items: list[dict[str, Any]] = []
    repo = store._ha_repo(data_dir)
    if repo is not None:
        for _key, row in repo.list_documents("evidence", engagement_id=engagement_id):
            if not isinstance(row, dict):
                continue
            if str(row.get("visibility") or "internal") != "client":
                continue
            if row.get("invalidated_by"):
                continue
            items.append(_evidence_view(row))
        items.sort(key=lambda r: r["evidence_id"])
        return items
    for path in sorted((root / "evidence").glob("*.json")):
        row = _read_json(path)
        if not row:
            continue
        if str(row.get("visibility") or "internal") != "client":
            continue
        if row.get("invalidated_by"):
            continue
        items.append(_evidence_view(row))
    items.sort(key=lambda r: r["evidence_id"])
    return items


def _load_engagement(data_dir: Path, root: Path, engagement_id: str) -> dict[str, Any]:
    repo = store._ha_repo(data_dir)
    if repo is not None:
        engagement = repo.get_document("engagement", engagement_id)
        if not isinstance(engagement, dict):
            raise SnapshotError("engagement_missing", f"engagement 不存在：{engagement_id}")
        return engagement
    engagement = _read_json(root / "engagement.json")
    if engagement is None:
        raise SnapshotError("engagement_missing", f"engagement 不存在：{engagement_id}")
    return engagement


def _load_packet_raw(data_dir: Path, root: Path, engagement_id: str) -> dict[str, Any] | None:
    repo = store._ha_repo(data_dir)
    if repo is not None:
        raw = repo.get_document("packet", engagement_id)
        return raw if isinstance(raw, dict) else None
    return _read_json(root / "go-live-packet.json")


# ---------------------------------------------------------------- 公开 API：组装

def build_snapshot_payload(data_dir: Path, engagement_id: str) -> dict:
    """从 live FDE 数据组装**候选发布** payload（严格白名单）；engagement 不存在抛 SnapshotError。

    注意：这是给 publish_release 用的；客户视图绝不能直接调用它（未发布内容不外泄）。
    """
    root = _safe_root(data_dir, engagement_id)
    engagement = _load_engagement(data_dir, root, engagement_id)

    locked = _latest_locked_ard(data_dir, root, engagement_id)
    ard = _ard_view(locked[1], locked[0]) if locked else None
    acceptance = list(ard["acceptance"]) if ard else []     # 与 ard.acceptance 同源
    evidence = _client_evidence(data_dir, root, engagement_id)
    packet = _packet_view(_load_packet_raw(data_dir, root, engagement_id),
                          [row["evidence_id"] for row in evidence])

    payload = {
        "engagement": _engagement_view(engagement),
        "ard": ard,
        "acceptance": acceptance,
        "evidence": evidence,
        "packet": packet,
    }
    return _strip_volatile(payload)


def unpublished_payload(data_dir: Path, engagement_id: str) -> dict:
    """无发布时的客户安全壳：只有 whitelisted engagement 基本字段，其余全空。engagement 不存在抛错。"""
    root = _safe_root(data_dir, engagement_id)
    engagement = _load_engagement(data_dir, root, engagement_id)
    return {
        "engagement": _engagement_view(engagement),
        "ard": None,
        "acceptance": [],
        "evidence": [],
        "packet": None,
    }


# ---------------------------------------------------------------- 公开 API：发布 / 读取

def _store_snapshot(
    data_dir: Path,
    engagement_id: str,
    path: Path,
    sha: str,
    payload: dict,
    now: datetime | None,
) -> Snapshot:
    """写不可变快照文件（或 HA 仓储文档）；已存在且合法 → 复用原 captured_at；已存在但损坏 → corrupt，绝不覆盖。
    调用方须持有 store.LOCK。"""
    repo = store._ha_repo(data_dir)
    if repo is not None:
        from v2.fde import pg_repository as fde_pg_repo

        doc_key = f"{engagement_id}:{sha}"
        existing = repo.get_document("portal_snapshot", doc_key)
        if existing is not None:
            if not isinstance(existing.get("payload"), dict) or _sha(existing["payload"]) != sha:
                raise SnapshotError("corrupt", f"已封存快照文件损坏，拒绝覆盖：{sha}")
            return Snapshot(sha, sha, existing["payload"], str(existing.get("captured_at") or ""))
        captured_at = _iso(_now(now))
        try:
            repo.put_document(
                "portal_snapshot",
                doc_key,
                engagement_id,
                {"payload": payload, "captured_at": captured_at},
                expected_version=0,
                lookup_hash=sha,
            )
            return Snapshot(sha, sha, payload, captured_at)
        except fde_pg_repo.HaStorageError as exc:
            if exc.code != "version_conflict":
                raise
            reread = repo.get_document("portal_snapshot", doc_key)
            if reread is None or not isinstance(reread.get("payload"), dict) or _sha(reread["payload"]) != sha:
                raise SnapshotError("corrupt", f"已封存快照文件损坏，拒绝覆盖：{sha}") from None
            return Snapshot(sha, sha, reread["payload"], str(reread.get("captured_at") or ""))
    if path.exists():
        existing = _read_json(path)   # 读失败 / 坏 JSON / 非对象 → None
        if existing is None or not isinstance(existing.get("payload"), dict) \
                or _sha(existing["payload"]) != sha:
            raise SnapshotError("corrupt", f"已封存快照文件损坏，拒绝覆盖：{sha}")
        return Snapshot(sha, sha, existing["payload"], str(existing.get("captured_at") or ""))
    captured_at = _iso(_now(now))
    store._write_json(path, {"payload": payload, "captured_at": captured_at})  # 原子写
    return Snapshot(sha, sha, payload, captured_at)


def _read_pointer(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """读发布指针：不存在 → None；存在但格式坏 → SnapshotError("corrupt")。"""
    repo = store._ha_repo(data_dir)
    if repo is not None:
        data = repo.get_document("portal_release_pointer", engagement_id)
        if data is None:
            return None
        if not isinstance(data, dict) or not is_sha256_hex(data.get("snapshot_sha256")):
            raise SnapshotError("corrupt", "发布指针损坏")
        return data
    path = release_pointer_path(data_dir, engagement_id)
    if not path.exists():
        return None
    data = _read_json(path)
    if data is None or not is_sha256_hex(data.get("snapshot_sha256")):
        raise SnapshotError("corrupt", "发布指针损坏")
    return data


def publish_release(
    data_dir: Path,
    engagement_id: str,
    *,
    published_by: str = "",
    expected_candidate_sha256: str = "",
    now: datetime | None = None,
) -> Snapshot:
    """FDE 显式发布：按白名单组装当前候选内容 → 写不可变快照 → 原子更新当前发布指针。

    - engagement 不存在 → SnapshotError("engagement_missing")，不写快照、不写指针；
    - 若传入 expected_candidate_sha256 且与最新候选哈希不一致 → SnapshotStale（防预览到发布 TOCTOU）；
    - 同 sha 快照已存在且合法 → 复用原 captured_at；已存在但损坏 → corrupt，不覆盖、不写指针；
    - 指针已指向同 sha → 保留旧 published_at / published_by，不刷新；新 sha 才更新指针。
    """
    clean_expected = str(expected_candidate_sha256 or "").strip().lower()
    if clean_expected and not is_sha256_hex(clean_expected):
        raise SnapshotStale()
    with store.portal_process_lock(data_dir):
        payload = build_snapshot_payload(data_dir, engagement_id)
        # TASK-087：紧急变更复盘逾期闸——有逾期未复盘者拒绝发布（不写快照/不更新指针）
        from . import change_requests as portal_change_requests   # 函数内 import 避免循环依赖
        post_review = portal_change_requests.emergency_post_review_state(
            data_dir, engagement_id, now=now)
        overdue_ids = list(post_review.get("overdue") or [])
        if overdue_ids:
            raise SnapshotError(
                "emergency_post_review_overdue",
                f"存在逾期未复盘的紧急变更：{', '.join(overdue_ids)}；登记复盘后方可发布下一版本",
            )
        sha = _sha(payload)
        if clean_expected and sha != clean_expected:
            raise SnapshotStale()
        snap = _store_snapshot(
            data_dir,
            engagement_id,
            snapshots_dir(data_dir, engagement_id) / f"{sha}.json",
            sha,
            payload,
            now,
        )
        repo = store._ha_repo(data_dir)
        if repo is not None:
            from v2.fde import pg_repository as fde_pg_repo

            for _attempt in range(3):
                ptr_doc, ptr_ver = repo.get_document_with_version("portal_release_pointer", engagement_id)
                cur_sha = (
                    str(ptr_doc.get("snapshot_sha256") or "")
                    if isinstance(ptr_doc, dict) and is_sha256_hex(ptr_doc.get("snapshot_sha256"))
                    else ""
                )
                if cur_sha == sha:
                    break
                ptr_payload = {
                    "snapshot_sha256": sha,
                    "published_at": _iso(_now(now)),
                    "published_by": str(published_by or "")[:PUBLISHED_BY_MAX],
                }
                try:
                    repo.put_document(
                        "portal_release_pointer",
                        engagement_id,
                        engagement_id,
                        ptr_payload,
                        expected_version=ptr_ver,
                    )
                    break
                except fde_pg_repo.HaStorageError as exc:
                    if exc.code == "version_conflict" and _attempt < 2:
                        continue
                    raise SnapshotError("corrupt", "并发发布指针更新冲突，请重试") from None
        else:
            try:
                pointer = _read_pointer(data_dir, engagement_id)
            except SnapshotError:
                pointer = None     # 指针是可变元数据：显式发布时坏指针直接重写
            if pointer is None or pointer.get("snapshot_sha256") != sha:
                ptr_payload = {
                    "snapshot_sha256": sha,
                    "published_at": _iso(_now(now)),
                    "published_by": str(published_by or "")[:PUBLISHED_BY_MAX],
                }
                store._write_json(release_pointer_path(data_dir, engagement_id), ptr_payload)
                from v2.fde import event_broker as fde_event_broker

                fde_event_broker.publish_portal_update(data_dir, engagement_id, kind="portal_release_pointer")
    return snap


def seal_snapshot(
    data_dir: Path,
    engagement_id: str,
    *,
    now: datetime | None = None,
    published_by: str = "",
) -> Snapshot:
    """向后兼容入口：等价于 publish_release（即显式发布，会更新发布指针）。"""
    return publish_release(data_dir, engagement_id, published_by=published_by, now=now)


def published_snapshot(data_dir: Path, engagement_id: str) -> Snapshot | None:
    """客户当前版本：读发布指针并校验对应快照文件哈希。

    无指针 → None；指针坏 / 快照文件缺失 / 损坏 / 哈希不符 → SnapshotError("corrupt")
    （绝不默默回退 live 数据）。
    """
    _safe_root(data_dir, engagement_id)               # 路径安全校验
    pointer = _read_pointer(data_dir, engagement_id)
    if pointer is None:
        return None
    sha = str(pointer["snapshot_sha256"])
    repo = store._ha_repo(data_dir)
    if repo is not None:
        data = repo.get_document("portal_snapshot", f"{engagement_id}:{sha}")
    else:
        data = _read_json(snapshots_dir(data_dir, engagement_id) / f"{sha}.json")
    if data is None or not isinstance(data.get("payload"), dict):
        raise SnapshotError("corrupt", f"已发布快照缺失或损坏：{sha}")
    if _sha(data["payload"]) != sha:
        raise SnapshotError("corrupt", f"已发布快照内容与哈希不符：{sha}")
    return Snapshot(sha, sha, data["payload"], str(data.get("captured_at") or ""))


def current_snapshot_sha(data_dir: Path, engagement_id: str) -> str:
    """已发布指针的 sha；无发布返回 ""（不再现场从 live 数据算）。"""
    snap = published_snapshot(data_dir, engagement_id)
    return snap.sha256 if snap else ""


def ac_ids_of(payload: dict) -> list[str]:
    """从（已发布）payload 的 acceptance 取 AC id 列表。"""
    rows = payload.get("acceptance") if isinstance(payload, dict) else None
    return [str(row.get("ac_id") or "") for row in rows or [] if isinstance(row, dict)]


def ac_content_fingerprint(payload: dict, ac_id: str) -> str:
    """单条 AC 在已发布快照中的确定性指纹（D-043）：
    锚定 ARD 契约基线（version/problem/scope/non_goals）+ 该 AC 条文与验证方式 + 关联客户可见证据集合。
    - 同版 ARD 仅重修其他 AC 的证据时，未变动 AC 的指纹逐字节不变，保留客户已批准/未解决驳回状态；
    - 一旦 ARD 升版或该 AC 条文/验证方式/关联证据任一变化，指纹必变并触发 `outdated` 重审。"""
    if not isinstance(payload, dict) or not ac_id:
        return ""
    ard = payload.get("ard") if isinstance(payload.get("ard"), dict) else {}
    ac_row = None
    for row in payload.get("acceptance") or []:
        if isinstance(row, dict) and str(row.get("ac_id") or "") == ac_id:
            ac_row = {
                "ac_id": str(row.get("ac_id") or ""),
                "statement": str(row.get("statement") or ""),
                "verification": str(row.get("verification") or ""),
            }
            break
    if ac_row is None:
        return ""
    linked_evidence: list[dict[str, Any]] = []
    for ev in payload.get("evidence") or []:
        if not isinstance(ev, dict):
            continue
        ev_acs = [str(x) for x in (ev.get("ac_ids") or []) if x]
        if ac_id in ev_acs:
            linked_evidence.append({
                "evidence_id": str(ev.get("evidence_id") or ""),
                "kind": str(ev.get("kind") or ""),
                "ref": str(ev.get("ref") or ""),
                "sha256": str(ev.get("sha256") or ""),
            })
    linked_evidence.sort(key=lambda item: (item["evidence_id"], item["sha256"]))
    basis = {
        "ard_version": ard.get("version"),
        "ard_problem": str(ard.get("problem") or ""),
        "ard_scope": str(ard.get("scope") or ""),
        "ard_non_goals": list(ard.get("non_goals") or []),
        "ac": ac_row,
        "evidence": linked_evidence,
    }
    return _sha(basis)


def load_snapshot_for_engagement(data_dir: Path, engagement_id: str, snapshot_id: str) -> Snapshot | None:
    """按 (engagement_id, sha) 快速只读加载本项目的历史已封存快照；缺失或损坏返回 None。"""
    sid = str(snapshot_id or "").strip().lower()
    if not _SHA_RE.match(sid):
        return None
    try:
        _safe_root(data_dir, engagement_id)
    except SnapshotError:
        return None
    repo = store._ha_repo(data_dir)
    if repo is not None:
        data = repo.get_document("portal_snapshot", f"{engagement_id}:{sid}")
    else:
        data = _read_json(snapshots_dir(data_dir, engagement_id) / f"{sid}.json")
    if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
        return None
    if _sha(data["payload"]) != sid:
        return None
    return Snapshot(sid, sid, data["payload"], str(data.get("captured_at") or ""))


def latest_ac_ids(data_dir: Path, engagement_id: str) -> list[str]:
    """已发布快照里的 AC id 列表；无发布 → []。供 approvals / 视图使用。"""
    snap = published_snapshot(data_dir, engagement_id)
    return ac_ids_of(snap.payload) if snap else []


def load_snapshot(data_dir: Path, snapshot_id: str) -> Snapshot:
    """按 sha 读取已封存快照（跨 engagement 查找）；不存在 not_found，哈希不符 corrupt。"""
    sid = str(snapshot_id or "").strip().lower()
    if not _SHA_RE.match(sid):
        raise SnapshotError("not_found", "快照不存在")
    repo = store._ha_repo(data_dir)
    if repo is not None:
        indexed = repo.find_document_by_lookup_hash("portal_snapshot", sid)
        if indexed is not None:
            data = indexed[1]
            if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
                raise SnapshotError("corrupt", f"快照文件损坏：{sid}")
            if _sha(data["payload"]) != sid:
                raise SnapshotError("corrupt", f"快照内容与哈希不符：{sid}")
            return Snapshot(sid, sid, data["payload"], str(data.get("captured_at") or ""))
        suffix = f":{sid}"
        for key, data in repo.list_documents("portal_snapshot"):
            if str(key).endswith(suffix):
                if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
                    raise SnapshotError("corrupt", f"快照文件损坏：{sid}")
                if _sha(data["payload"]) != sid:
                    raise SnapshotError("corrupt", f"快照内容与哈希不符：{sid}")
                return Snapshot(sid, sid, data["payload"], str(data.get("captured_at") or ""))
        raise SnapshotError("not_found", "快照不存在")
    root = Path(data_dir) / "fde" / "engagements"
    for path in sorted(root.glob(f"*/portal/snapshots/{sid}.json")):
        data = _read_json(path)
        if data is None or not isinstance(data.get("payload"), dict):
            raise SnapshotError("corrupt", f"快照文件损坏：{sid}")
        if _sha(data["payload"]) != sid:
            raise SnapshotError("corrupt", f"快照内容与哈希不符：{sid}")
        return Snapshot(sid, sid, data["payload"], str(data.get("captured_at") or ""))
    raise SnapshotError("not_found", "快照不存在")


__all__ = [
    "VOLATILE_KEYS",
    "ENGAGEMENT_FIELDS",
    "ARD_FIELDS",
    "AC_FIELDS",
    "EVIDENCE_FIELDS",
    "PACKET_FIELDS",
    "CLIENT_PACKET_STATUSES",
    "RELEASE_POINTER",
    "SnapshotError",
    "SnapshotStale",
    "Snapshot",
    "canonical_json",
    "is_sha256_hex",
    "build_snapshot_payload",
    "unpublished_payload",
    "publish_release",
    "published_snapshot",
    "current_snapshot_sha",
    "seal_snapshot",
    "load_snapshot",
    "latest_ac_ids",
    "ac_ids_of",
    "ac_content_fingerprint",
    "load_snapshot_for_engagement",
    "snapshots_dir",
    "release_pointer_path",
]
