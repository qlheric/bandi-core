"""FDE 生产级领域写入内核（v0.2）：Engagement / Intake(D-003) / ARD / Evidence / GoLivePacket。

边界与纪律：
- 纯标准库，复用 ``v2.fde.store`` 的跨进程锁 + UUID 原子写（不新建第二套存储）；
- 不修改 ``models.Engagement`` 的既有字段集合：D-003 准入元数据独立落盘为
  ``<engagement_dir>/intake.json``，保证旧数据与既有测试 100% 向后兼容；
- FDE 侧 ``upsert_packet`` 只允许写 ``draft`` / ``ready``，禁止 FDE 自签 ``signed``
  （客户签认唯一权威仍在 Portal readiness，见 TASK-073）；
- 新录证据默认 ``visibility="internal"``，绝不自动对外公开或自动发布到客户 Portal。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from . import events as fde_events
from . import store
from .fs_lock import atomic_write_json, process_file_lock
from .models import (
    ARD,
    CSA_RISK_TIERS,
    DATA_LEVELS,
    EVIDENCE_VISIBILITIES,
    AcceptanceCriterion,
    Engagement,
    Evidence,
    GoLivePacket,
    ac_content_digest,
)

INTAKE_REQUIRED_FIELDS: tuple[str, ...] = (
    "nda_ref",
    "sow_ref",
    "client_dri",
    "compliance_path",
)


class FdeWriteError(ValueError):
    """FDE 写入校验或状态错误；``code`` 供 CLI 与 HTTP 路由稳定映射。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_safe_id(value: Any, label: str) -> str:
    try:
        return store.validate_safe_id(value, label)
    except ValueError as exc:
        raise FdeWriteError("invalid", str(exc)) from exc


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 2000) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise FdeWriteError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise FdeWriteError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise FdeWriteError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _intake_path(data_dir: Path, engagement_id: str) -> Path:
    return store.engagement_dir(data_dir, engagement_id) / "intake.json"


def load_intake(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读加载 D-003 准入元数据（HA 感知；不存在返回空结构，不建文件）。"""
    default = {
        "nda_ref": "",
        "sow_ref": "",
        "client_dri": "",
        "compliance_path": "",
        "activated_at": "",
        "activated_by": "",
    }
    repo = store._ha_repo(Path(data_dir))
    if repo is not None:
        raw = repo.get_document("intake", engagement_id)
        if not isinstance(raw, dict):
            return default
        return {k: str(raw.get(k) or "") for k in default}
    path = _intake_path(Path(data_dir), engagement_id)
    if not path.is_file():
        return default
    try:
        raw = store._read(path)
    except ValueError:
        return default
    return {k: str(raw.get(k) or "") for k in default}


def _save_intake(data_dir: Path, engagement_id: str, payload: dict[str, Any]) -> Path:
    repo = store._ha_repo(Path(data_dir))
    if repo is not None:
        repo.put_document("intake", engagement_id, engagement_id, dict(payload))
        return Path(f"pg://intake/{engagement_id}")
    path = _intake_path(Path(data_dir), engagement_id)
    with process_file_lock(store._fde_lock_path(path)):
        atomic_write_json(path, payload, ensure_ascii=False, indent=2)
    return path


def _check_event_log_healthy(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """写前检查（HA 感知）：若事件账存在且损坏，拒绝写入（fail-closed，不覆盖坏账）。"""
    if fde_events._ha_repo(Path(data_dir)) is not None:
        try:
            return fde_events.load_events(Path(data_dir), engagement_id)
        except (fde_events.EventLogError, OSError, ValueError) as exc:
            raise FdeWriteError("event_log_corrupt", "事件账已损坏，拒绝写入以防覆盖现场") from exc
    path = fde_events.event_log_path(Path(data_dir), engagement_id)
    if not path.is_file():
        return []
    try:
        return fde_events.load_events(Path(data_dir), engagement_id)
    except (fde_events.EventLogError, OSError, ValueError) as exc:
        raise FdeWriteError("event_log_corrupt", "事件账已损坏，拒绝写入以防覆盖现场") from exc


def _sync_phase1_event(data_dir: Path, engagement_id: str, actor: str) -> None:
    """D-002 / D-039：激活进入 discovery（phase1）时，向事件账追加 phase1 签认。"""
    records = _check_event_log_healthy(data_dir, engagement_id)
    proj = fde_events.project_events(engagement_id, records)
    if proj["internal_phase"]["key"] != "phase0":
        return
    try:
        fde_events.append_event(
            Path(data_dir),
            engagement_id,
            "signoff.recorded",
            {
                "scope": "phase",
                "target": "phase1",
                "decision": "approved",
                "actor_email": actor,
                "comment": "D-003 intake activated",
            },
            actor=actor,
        )
    except fde_events.EventLogError as exc:
        raise FdeWriteError("event_log_corrupt", f"事件账写入失败：{exc.code}") from exc


def _sync_evidence_recorded_event(data_dir: Path, ev: Evidence, actor: str = "fde@local") -> None:
    """D-039 / v0.7 P1-4：新录证据必须同步追加 evidence.recorded（已统一 ID 规则，绝不静默跳过）。"""
    records = _check_event_log_healthy(data_dir, ev.engagement_id)
    proj = fde_events.project_events(ev.engagement_id, records)
    if ev.evidence_id in proj["evidence"]:
        return
    payload: dict[str, Any] = {
        "evidence_id": ev.evidence_id,
        "ac_ids": list(ev.ac_ids),
        "kind": ev.kind,
        "ref": ev.ref,
        "visibility": ev.visibility,
    }
    if ev.sha256:
        payload["sha256"] = ev.sha256
    try:
        fde_events.append_event(
            Path(data_dir),
            ev.engagement_id,
            "evidence.recorded",
            payload,
            actor=actor,
        )
    except fde_events.EventLogError as exc:
        raise FdeWriteError("event_log_corrupt", f"事件账写入失败：{exc.code}") from exc


def _sync_evidence_invalidated_event(
    data_dir: Path,
    ev: Evidence,
    *,
    reason: str,
) -> None:
    """D-039 / v0.7 P1-4：作废证据同步追加 evidence.invalidated（HA 感知；未进事件账的历史证据安全跳过）。"""
    records = _check_event_log_healthy(data_dir, ev.engagement_id)
    if not records:
        return
    proj = fde_events.project_events(ev.engagement_id, records)
    entry = proj["evidence"].get(ev.evidence_id)
    if entry is None or not entry.get("valid"):
        return
    try:
        fde_events.append_event(
            Path(data_dir),
            ev.engagement_id,
            "evidence.invalidated",
            {
                "evidence_id": ev.evidence_id,
                "reason": reason,
                "invalidated_by": ev.invalidated_by,
            },
            actor=ev.invalidated_by,
        )
    except fde_events.EventLogError as exc:
        raise FdeWriteError("event_log_corrupt", f"事件账写入失败：{exc.code}") from exc


def _require_engagement(data_dir: Path, engagement_id: str) -> Engagement:
    eid = _check_safe_id(engagement_id, "engagement_id")
    try:
        return store.load_engagement(Path(data_dir), eid)
    except ValueError as exc:
        raise FdeWriteError("not_found", f"Engagement 不存在：{eid}") from exc


def _list_ard_versions(data_dir: Path, engagement_id: str) -> list[int]:
    repo = store._ha_repo(Path(data_dir))
    if repo is not None:
        versions_ha: list[int] = []
        for _key, doc in repo.list_documents("ard", engagement_id=engagement_id):
            ver = int(doc.get("version") or 0)
            if ver >= 1:
                versions_ha.append(ver)
        versions_ha.sort()
        return versions_ha
    root = store.engagement_dir(Path(data_dir), engagement_id)
    versions: list[int] = []
    if not root.is_dir():
        return versions
    for path in root.glob("ard-v*.json"):
        try:
            ver = int(path.stem.split("-v", 1)[1])
        except (IndexError, ValueError):
            continue
        if ver >= 1:
            versions.append(ver)
    versions.sort()
    return versions


# ================================================================ Engagement / D-003


def create_engagement(
    data_dir: Path,
    *,
    tenant_id: str,
    engagement_id: str,
    customer: str,
    title: str,
    data_level: str = "L3",
    nda_ref: str = "",
    sow_ref: str = "",
    client_dri: str = "",
    compliance_path: str = "",
) -> dict[str, Any]:
    """创建 Draft 态 Engagement（默认 L3 fail-closed）；已存在则拒绝。"""
    tid = _check_safe_id(tenant_id, "tenant_id")
    eid = _check_safe_id(engagement_id, "engagement_id")
    cust = _clean_str(customer, "customer", required=True, max_len=200)
    clean_title = _clean_str(title, "title", required=True, max_len=200)
    level = _clean_str(data_level or "L3", "data_level", required=True, max_len=10).upper()
    if level not in DATA_LEVELS:
        raise FdeWriteError("invalid", f"data_level 必须是 {DATA_LEVELS}")

    intake = {
        "nda_ref": _clean_str(nda_ref, "nda_ref", max_len=300),
        "sow_ref": _clean_str(sow_ref, "sow_ref", max_len=300),
        "client_dri": _clean_str(client_dri, "client_dri", max_len=200),
        "compliance_path": _clean_str(compliance_path, "compliance_path", max_len=300),
        "activated_at": "",
        "activated_by": "",
    }

    target = store.engagement_dir(Path(data_dir), eid) / "engagement.json"
    with process_file_lock(store._fde_lock_path(target)):
        if store.engagement_exists(Path(data_dir), eid):
            raise FdeWriteError("already_exists", f"Engagement 已存在：{eid}")
        eng = Engagement(
            tenant_id=tid,
            engagement_id=eid,
            customer=cust,
            title=clean_title,
            stage="draft",
            data_level=level,
        )
        from . import pg_repository as fde_pg_repo

        try:
            store.save_engagement(Path(data_dir), eng, expected_version=0)
        except fde_pg_repo.HaStorageError as exc:
            if exc.code == "version_conflict":
                raise FdeWriteError("already_exists", f"Engagement 已存在：{eid}") from None
            raise
        if any(intake[k] for k in INTAKE_REQUIRED_FIELDS):
            _save_intake(Path(data_dir), eid, intake)
    return {"engagement": eng.as_dict(), "intake": intake}


def activate_engagement(
    data_dir: Path,
    engagement_id: str,
    *,
    nda_ref: str = "",
    sow_ref: str = "",
    client_dri: str = "",
    compliance_path: str = "",
    actor: str = "fde@local",
) -> dict[str, Any]:
    """D-003 准入硬门：补齐 NDA/SOW/客户 DRI/安全合规路径后，从 draft 激活进入 discovery。"""
    eid = _check_safe_id(engagement_id, "engagement_id")
    actor_clean = _clean_str(actor or "fde@local", "actor", required=True, max_len=200)
    target = store.engagement_dir(Path(data_dir), eid) / "engagement.json"
    intake_file = _intake_path(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(target)):
        _check_event_log_healthy(data_dir, eid)
        eng = _require_engagement(data_dir, eid)
        if eng.stage != "draft":
            raise FdeWriteError("invalid_state", f"当前 stage={eng.stage}，仅 draft 可激活")
        repo = store._ha_repo(Path(data_dir))
        prev_intake_exists = (repo.get_document("intake", eid) is not None) if repo is not None else intake_file.is_file()
        prev_intake = load_intake(data_dir, eid)
        intake = dict(prev_intake)
        updates = {
            "nda_ref": _clean_str(nda_ref, "nda_ref", max_len=300),
            "sow_ref": _clean_str(sow_ref, "sow_ref", max_len=300),
            "client_dri": _clean_str(client_dri, "client_dri", max_len=200),
            "compliance_path": _clean_str(compliance_path, "compliance_path", max_len=300),
        }
        for k, v in updates.items():
            if v:
                intake[k] = v
        missing = [k for k in INTAKE_REQUIRED_FIELDS if not intake[k]]
        if missing:
            raise FdeWriteError(
                "intake_incomplete",
                f"D-003 准入缺项，禁止激活：{', '.join(missing)}",
            )
        intake["activated_at"] = _now_iso()
        intake["activated_by"] = actor_clean
        updated = Engagement(
            tenant_id=eng.tenant_id,
            engagement_id=eng.engagement_id,
            customer=eng.customer,
            title=eng.title,
            stage="discovery",
            data_level=eng.data_level,
            created_at=eng.created_at,
        )
        store.save_engagement(Path(data_dir), updated)
        _save_intake(Path(data_dir), eid, intake)
        # v0.7 P1-5：同一把锁内追加事件账，失败则立即回滚 engagement 与 intake，杜绝双写分裂
        try:
            _sync_phase1_event(data_dir, eid, actor_clean)
        except Exception:
            store.save_engagement(Path(data_dir), eng)
            if prev_intake_exists:
                _save_intake(Path(data_dir), eid, prev_intake)
            else:
                if repo is not None:
                    repo.delete_document("intake", eid)
                else:
                    intake_file.unlink(missing_ok=True)
            raise
    return {"engagement": updated.as_dict(), "intake": intake}


# ================================================================ ARD


def create_ard(
    data_dir: Path,
    engagement_id: str,
    *,
    problem: str,
    scope: str,
    non_goals: Sequence[str],
    acceptance: Sequence[dict[str, Any]],
    assumptions: Sequence[dict[str, Any]] = (),
) -> ARD:
    """新建下一个版本号的 draft ARD（自动递增版本，校验非目标与 AC）。"""
    eid = _check_safe_id(engagement_id, "engagement_id")
    clean_problem = _clean_str(problem, "problem", required=True, max_len=4000)
    clean_scope = _clean_str(scope, "scope", required=True, max_len=4000)
    if not isinstance(non_goals, (list, tuple)) or not non_goals:
        raise FdeWriteError("invalid", "non_goals 至少需要 1 条非空非目标")
    clean_non_goals = tuple(
        _clean_str(item, f"non_goals[{i}]", required=True, max_len=500)
        for i, item in enumerate(non_goals)
    )
    if not isinstance(acceptance, (list, tuple)) or not acceptance:
        raise FdeWriteError("invalid", "acceptance 至少需要 1 条 AC")
    acs: list[AcceptanceCriterion] = []
    seen_ac: set[str] = set()
    for i, row in enumerate(acceptance):
        if not isinstance(row, dict):
            raise FdeWriteError("invalid", f"acceptance[{i}] 必须是对象")
        ac_id = _check_safe_id(row.get("ac_id"), f"acceptance[{i}].ac_id")
        if ac_id in seen_ac:
            raise FdeWriteError("invalid", f"重复 AC id：{ac_id}")
        seen_ac.add(ac_id)
        stmt = _clean_str(row.get("statement"), f"acceptance[{i}].statement", required=True)
        ver = _clean_str(row.get("verification"), f"acceptance[{i}].verification", required=True)
        owner = _clean_str(row.get("owner", ""), f"acceptance[{i}].owner", max_len=200)
        csa_tier = _clean_str(row.get("csa_risk_tier", ""), f"acceptance[{i}].csa_risk_tier", max_len=32).lower()
        if csa_tier not in CSA_RISK_TIERS:
            raise FdeWriteError("invalid", f"acceptance[{i}].csa_risk_tier 必须是 {CSA_RISK_TIERS} 之一")
        acs.append(
            AcceptanceCriterion(
                ac_id=ac_id,
                statement=stmt,
                verification=ver,
                owner=owner,
                csa_risk_tier=csa_tier,
            )
        )

    clean_assumptions: list[dict[str, Any]] = []
    if assumptions:
        if not isinstance(assumptions, (list, tuple)):
            raise FdeWriteError("invalid", "assumptions 必须是列表")
        for i, row in enumerate(assumptions):
            if not isinstance(row, dict):
                raise FdeWriteError("invalid", f"assumptions[{i}] 必须是对象")
            text = _clean_str(row.get("text"), f"assumptions[{i}].text", required=True, max_len=1000)
            owner = _clean_str(row.get("owner"), f"assumptions[{i}].owner", required=True, max_len=200)
            val_by = _clean_str(row.get("validate_by"), f"assumptions[{i}].validate_by", required=True, max_len=100)
            clean_assumptions.append({"text": text, "owner": owner, "validate_by": val_by})

    root = store.engagement_dir(Path(data_dir), eid)
    from . import pg_repository as fde_pg_repo

    with process_file_lock(store._fde_lock_path(root / "engagement.json")):
        _require_engagement(data_dir, eid)
        for _attempt in range(5):
            versions = _list_ard_versions(data_dir, eid)
            next_ver = (versions[-1] + 1) if versions else 1
            ard = ARD(
                engagement_id=eid,
                version=next_ver,
                problem=clean_problem,
                scope=clean_scope,
                non_goals=clean_non_goals,
                acceptance=tuple(acs),
                assumptions=tuple(clean_assumptions),
                status="draft",
            )
            try:
                store.save_ard(Path(data_dir), ard, expected_version=0)
                return ard
            except fde_pg_repo.HaStorageError as exc:
                if exc.code == "version_conflict" and _attempt < 4:
                    continue
                raise FdeWriteError("conflict", f"并发创建 ARD v{next_ver} 冲突，请重试") from None
    raise FdeWriteError("conflict", "并发创建 ARD 冲突，请重试")


def lock_ard(data_dir: Path, engagement_id: str, version: int | None = None) -> ARD:
    """锁定指定（或最新）ARD 版本，同时把旧的 locked 版本置为 superseded。"""
    eid = _check_safe_id(engagement_id, "engagement_id")
    root = store.engagement_dir(Path(data_dir), eid)
    with process_file_lock(store._fde_lock_path(root / "engagement.json")):
        _require_engagement(data_dir, eid)
        versions = _list_ard_versions(data_dir, eid)
        if not versions:
            raise FdeWriteError("not_found", f"Engagement 尚无 ARD：{eid}")
        target_ver = versions[-1] if version is None else int(version)
        if target_ver not in versions:
            raise FdeWriteError("not_found", f"ARD v{target_ver} 不存在")
        target = store.load_ard(Path(data_dir), eid, target_ver)
        if target.status == "superseded":
            raise FdeWriteError("invalid_state", f"ARD v{target_ver} 已 superseded，不可锁定")
        if target.status == "locked":
            return target
        for ver in versions:
            if ver == target_ver:
                continue
            other = store.load_ard(Path(data_dir), eid, ver)
            if other.status == "locked":
                store.save_ard(
                    Path(data_dir),
                    ARD(
                        engagement_id=other.engagement_id,
                        version=other.version,
                        problem=other.problem,
                        scope=other.scope,
                        non_goals=other.non_goals,
                        acceptance=other.acceptance,
                        assumptions=other.assumptions,
                        status="superseded",
                        created_at=other.created_at,
                    ),
                )
        locked = ARD(
            engagement_id=target.engagement_id,
            version=target.version,
            problem=target.problem,
            scope=target.scope,
            non_goals=target.non_goals,
            acceptance=target.acceptance,
            assumptions=target.assumptions,
            status="locked",
            created_at=target.created_at,
        )
        store.save_ard(Path(data_dir), locked)
    return locked


# ================================================================ Evidence


def record_evidence(
    data_dir: Path,
    engagement_id: str,
    *,
    evidence_id: str,
    ac_ids: Sequence[str],
    kind: str,
    ref: str,
    sha256: str = "",
    visibility: str = "internal",
    actor: str = "fde@local",
    fidelity: Mapping[str, Any] | None = None,
    _runner_verified: bool = False,
    _verification_source: str = "",
) -> Evidence:
    """登记新证据（默认 internal；拒绝重复 ID；若已有 ARD 则校验 AC 存在并锚定 AC 内容摘要）。"""
    eid = _check_safe_id(engagement_id, "engagement_id")
    ev_id = _check_safe_id(evidence_id, "evidence_id")
    clean_kind = _clean_str(kind, "kind", required=True, max_len=80)
    clean_ref = _clean_str(ref, "ref", required=True, max_len=500)
    clean_sha = _clean_str(sha256, "sha256", max_len=128)
    actor_clean = _clean_str(actor or "fde@local", "actor", required=True, max_len=200)
    vis = _clean_str(visibility or "internal", "visibility", required=True, max_len=20)
    if vis not in EVIDENCE_VISIBILITIES:
        raise FdeWriteError("invalid", f"visibility 必须是 {EVIDENCE_VISIBILITIES}")
    if not isinstance(ac_ids, (list, tuple)) or not ac_ids:
        raise FdeWriteError("invalid", "ac_ids 至少关联 1 条 AC")
    from .evidence_fidelity import normalize_fidelity

    try:
        clean_fidelity = normalize_fidelity(
            fidelity,
            verified_by_runner=bool(_runner_verified),
            verification_source=str(_verification_source or ""),
        )
    except ValueError as exc:
        raise FdeWriteError("invalid", str(exc)) from exc
    clean_ac_ids: list[str] = []
    for i, item in enumerate(ac_ids):
        ac_id = _check_safe_id(item, f"ac_ids[{i}]")
        if ac_id not in clean_ac_ids:
            clean_ac_ids.append(ac_id)

    ev_path = store.engagement_dir(Path(data_dir), eid) / "evidence" / f"{ev_id}.json"
    with process_file_lock(store._fde_lock_path(ev_path)):
        _check_event_log_healthy(data_dir, eid)
        _require_engagement(data_dir, eid)
        repo = store._ha_repo(Path(data_dir))
        ev_exists = (repo.get_document("evidence", f"{eid}:{ev_id}") is not None) if repo is not None else ev_path.exists()
        if ev_exists:
            raise FdeWriteError("already_exists", f"Evidence 已存在：{ev_id}")
        versions = _list_ard_versions(data_dir, eid)
        ard_ver = 0
        ac_digests: dict[str, str] = {}
        if versions:
            latest_ard = store.load_ard(Path(data_dir), eid, versions[-1])
            ard_ver = latest_ard.version
            by_id = {ac.ac_id: ac for ac in latest_ard.acceptance}
            unknown = [a for a in clean_ac_ids if a not in by_id]
            if unknown:
                raise FdeWriteError("invalid", f"AC 不在最新 ARD 中：{', '.join(unknown)}")
            ac_digests = {a: ac_content_digest(by_id[a]) for a in clean_ac_ids}
        ev = Evidence(
            evidence_id=ev_id,
            engagement_id=eid,
            ac_ids=tuple(clean_ac_ids),
            kind=clean_kind,
            ref=clean_ref,
            sha256=clean_sha,
            visibility=vis,
            ard_version=ard_ver,
            ac_digests=ac_digests,
            fidelity=clean_fidelity,
        )
        from . import pg_repository as fde_pg_repo

        try:
            store.save_evidence(Path(data_dir), ev, expected_version=0)
        except fde_pg_repo.HaStorageError as exc:
            if exc.code == "version_conflict":
                raise FdeWriteError("already_exists", f"Evidence 已存在：{ev_id}") from None
            raise
        # v0.7 P1-5：锁内同步事件账，若追加失败立即回滚新写证据文件
        try:
            _sync_evidence_recorded_event(data_dir, ev, actor=actor_clean)
        except Exception:
            if repo is not None:
                repo.delete_document("evidence", f"{eid}:{ev_id}")
            else:
                ev_path.unlink(missing_ok=True)
            raise
    return ev


def invalidate_evidence(
    data_dir: Path,
    engagement_id: str,
    evidence_id: str,
    *,
    invalidated_by: str,
    reason: str = "invalidated",
) -> Evidence:
    """作废既有证据（D-039：只标记 invalidated_by，不删除文件，并同步事件账）。"""
    eid = _check_safe_id(engagement_id, "engagement_id")
    ev_id = _check_safe_id(evidence_id, "evidence_id")
    actor = _clean_str(invalidated_by, "invalidated_by", required=True, max_len=200)
    clean_reason = _clean_str(reason or "invalidated", "reason", required=True, max_len=500)
    ev_path = store.engagement_dir(Path(data_dir), eid) / "evidence" / f"{ev_id}.json"
    with process_file_lock(store._fde_lock_path(ev_path)):
        _check_event_log_healthy(data_dir, eid)
        _require_engagement(data_dir, eid)
        try:
            ev = store.load_evidence(Path(data_dir), eid, ev_id)
        except ValueError as exc:
            raise FdeWriteError("not_found", f"Evidence 不存在：{ev_id}") from exc
        if ev.invalidated_by:
            raise FdeWriteError("invalid_state", f"Evidence 已作废：{ev_id}")
        updated = Evidence(
            evidence_id=ev.evidence_id,
            engagement_id=ev.engagement_id,
            ac_ids=ev.ac_ids,
            kind=ev.kind,
            ref=ev.ref,
            sha256=ev.sha256,
            invalidated_by=actor,
            created_at=ev.created_at,
            visibility=ev.visibility,
            ard_version=ev.ard_version,
            ac_digests=dict(ev.ac_digests),
            fidelity=dict(ev.fidelity),
        )
        store.save_evidence(Path(data_dir), updated)
        # v0.7 P1-5：锁内同步事件账，若追加失败立即回滚原证据状态
        try:
            _sync_evidence_invalidated_event(data_dir, updated, reason=clean_reason)
        except Exception:
            store.save_evidence(Path(data_dir), ev)
            raise
    return updated


# ================================================================ GoLivePacket


def upsert_packet(
    data_dir: Path,
    engagement_id: str,
    *,
    evidence_ids: Sequence[str],
    status: str = "ready",
) -> GoLivePacket:
    """组装/更新 GoLivePacket（仅允许 draft/ready；禁止 FDE 自签 signed）。"""
    eid = _check_safe_id(engagement_id, "engagement_id")
    clean_status = _clean_str(status or "ready", "status", required=True, max_len=20)
    if clean_status not in ("draft", "ready"):
        raise FdeWriteError(
            "invalid",
            "FDE 侧 GoLivePacket 只允许 draft 或 ready（客户签认唯一权威在 Portal）",
        )
    if not isinstance(evidence_ids, (list, tuple)):
        raise FdeWriteError("invalid", "evidence_ids 必须是列表")
    clean_ids: list[str] = []
    for i, item in enumerate(evidence_ids):
        ev_id = _check_safe_id(item, f"evidence_ids[{i}]")
        if ev_id not in clean_ids:
            clean_ids.append(ev_id)
    if clean_status == "ready" and not clean_ids:
        raise FdeWriteError("invalid", "ready 态 GoLivePacket 至少需要 1 条有效证据")

    pkt_path = store.engagement_dir(Path(data_dir), eid) / "go-live-packet.json"
    with process_file_lock(store._fde_lock_path(pkt_path)):
        _require_engagement(data_dir, eid)
        latest_digests: dict[str, str] = {}
        versions = _list_ard_versions(data_dir, eid)
        if versions:
            latest_ard = store.load_ard(Path(data_dir), eid, versions[-1])
            latest_digests = {ac.ac_id: ac_content_digest(ac) for ac in latest_ard.acceptance}
        for ev_id in clean_ids:
            try:
                ev = store.load_evidence(Path(data_dir), eid, ev_id)
            except ValueError as exc:
                raise FdeWriteError("invalid", f"引用的 Evidence 不存在：{ev_id}") from exc
            if not ev.valid:
                raise FdeWriteError("invalid", f"引用的 Evidence 已作废：{ev_id}")
            if clean_status == "ready" and ev.ac_digests and latest_digests:
                stale = [
                    ac for ac in ev.ac_ids
                    if ac in ev.ac_digests and ac in latest_digests and ev.ac_digests[ac] != latest_digests[ac]
                ]
                if stale:
                    raise FdeWriteError(
                        "invalid",
                        f"引用的 Evidence 已因 ARD 修订过时（AC {', '.join(stale)}），需重新验证：{ev_id}",
                    )
        packet = GoLivePacket(
            engagement_id=eid,
            status=clean_status,
            evidence_ids=tuple(clean_ids),
            signoffs=(),
        )
        store.save_packet(Path(data_dir), packet)
    return packet


__all__ = [
    "INTAKE_REQUIRED_FIELDS",
    "FdeWriteError",
    "load_intake",
    "create_engagement",
    "activate_engagement",
    "create_ard",
    "lock_ard",
    "record_evidence",
    "invalidate_evidence",
    "upsert_packet",
]
