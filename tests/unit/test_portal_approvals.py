"""Client Portal 封存快照 / AC 单签 / Go-Live 串行双签 / 邮箱 OTP 测试（TASK-063 判据 1/4/5/6）。

注意：断言 raw OTP 不落盘时只比较“命中的文件路径列表”，避免失败回显把 code 打到输出里。
TASK-069：OTP 绑定（快照, 步骤, 邮箱）；批准只接受客户提交的当前快照 SHA；损坏快照不被覆盖。
TASK-071：“当前” = FDE 显式发布的版本（_seal = seal_snapshot = publish_release）；批准从不发布 / 封存。
TASK-076：OTP 加盐 / 同邮箱 60s 冷却 + 1h 10 次 / 新申请作废旧挑战；AC 幂等只认最新决定（改票追加）。
同邮箱多次申请 OTP 时用 NOW + 61s 递增注入时间，绝不真等。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import approvals, auth, otp, snapshots  # noqa: E402
from v2.portal.approvals import ApprovalError  # noqa: E402
from v2.portal.models import InviteError  # noqa: E402
from v2.portal.otp import OtpError  # noqa: E402
from v2.portal.snapshots import SnapshotError, SnapshotStale  # noqa: E402

NOW = datetime(2026, 12, 15, 1, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"
BIZ = "biz@client.com"
RISK = "risk@client.com"

# OTP 单元测试用的固定绑定快照（只需格式合法）
SHA_A = "a" * 64
SHA_B = "b" * 64
BIND = {"snapshot_sha256": SHA_A, "step": "business"}


# ---------------------------------------------------------------- 夹具 / 工具

def _ard(version: int = 1, statement: str = "首屏 < 2s", status: str = "locked") -> fde_models.ARD:
    return fde_models.ARD(
        engagement_id="e1", version=version, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", statement, "压测"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        status=status,
    )


def _ev(evidence_id: str, *, visibility: str = "client", invalidated_by: str = "",
        sha: str = "a" * 64) -> fde_models.Evidence:
    return fde_models.Evidence(
        evidence_id=evidence_id, engagement_id="e1", ac_ids=("AC-1",), kind="report",
        ref=f"reports/{evidence_id}.md", sha256=sha, invalidated_by=invalidated_by,
        visibility=visibility,
    )


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点", stage="prove",
    ))
    fde_store.save_ard(tmp_path, _ard())
    fde_store.save_evidence(tmp_path, _ev("ev-client"))
    fde_store.save_evidence(tmp_path, _ev("ev-internal", visibility="internal"))
    fde_store.save_evidence(tmp_path, _ev("ev-void", invalidated_by="ev-client"))
    fde_store.save_packet(tmp_path, fde_models.GoLivePacket(
        engagement_id="e1", status="ready", evidence_ids=("ev-client", "ev-internal", "ev-void"),
    ))
    return tmp_path


def _seal(data_dir: Path) -> str:
    """TASK-071：seal_snapshot 即显式发布（更新发布指针）。"""
    return snapshots.seal_snapshot(data_dir, "e1", now=NOW).sha256


def _pointer_bytes(data_dir: Path) -> bytes:
    path = snapshots.release_pointer_path(data_dir, "e1")
    return path.read_bytes() if path.exists() else b""


def _snapshot_names(data_dir: Path) -> list[str]:
    folder = snapshots.snapshots_dir(data_dir, "e1")
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


def _go_live(data_dir: Path, sha: str, *, email: str, step: str, decision: str = "approved",
             comment: str = "", with_otp: bool = True, code: str | None = None,
             now: datetime = NOW):
    cid, raw = "", ""
    if with_otp:
        issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=email,
                                               snapshot_sha256=sha, step=step, now=now)
        cid, raw = issued.challenge_id, (issued.code if code is None else code)
    return approvals.approve_go_live(
        data_dir, engagement_id="e1", actor_email=email, actor_role=APPROVER,
        approval_role=step, snapshot_sha256=sha, decision=decision, comment=comment,
        otp_challenge_id=cid, otp_code=raw, now=now,
    )


def _wrong(code: str) -> str:
    """生成一个必然错误的 6 位码。"""
    return f"{(int(code) + 1) % 10 ** 6:06d}"


def _files_containing(root: Path, needle: str) -> list[str]:
    raw = needle.encode("utf-8")
    return [str(p) for p in root.rglob("*") if p.is_file() and raw in p.read_bytes()]


def _actions(data_dir: Path) -> list[str]:
    return [row["action"] for row in auth.read_audit(data_dir)]


def _otp_files(data_dir: Path) -> list[Path]:
    return sorted(otp.otp_dir(data_dir, "e1").glob("*.json"))


# ---------------------------------------------------------------- A. Evidence.visibility

def test_evidence_visibility_default_and_validation() -> None:
    ev = fde_models.Evidence(evidence_id="x", engagement_id="e1", ac_ids=("AC-1",), kind="k", ref="r")
    assert ev.visibility == "internal"
    assert ev.as_dict()["visibility"] == "internal"
    with pytest.raises(ValueError):
        fde_models.Evidence(evidence_id="x", engagement_id="e1", ac_ids=("AC-1",), kind="k",
                            ref="r", visibility="public")


def test_evidence_legacy_file_without_visibility_loads_as_internal(tmp_path: Path) -> None:
    path = fde_store.engagement_dir(tmp_path, "e1") / "evidence" / "old.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"evidence_id": "old", "engagement_id": "e1", "ac_ids": ["AC-1"],
                                "kind": "k", "ref": "r"}), encoding="utf-8")
    assert fde_store.load_evidence(tmp_path, "e1", "old").visibility == "internal"


# ---------------------------------------------------------------- B. approval_role

def test_invite_approval_role_inherited_by_session(data_dir: Path) -> None:
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=BIZ, name="B", role=APPROVER,
                               created_by="fde@corp.com", approval_role="business", now=NOW)
    assert issued.invite.approval_role == "business"
    red = auth.redeem_invite(data_dir, issued.token, now=NOW)
    assert red.session.approval_role == "business"
    assert auth.authenticate_session(data_dir, red.session_token, now=NOW).approval_role == "business"


def test_invite_approval_role_default_and_invalid(data_dir: Path) -> None:
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=BIZ, name="B", role=APPROVER,
                               created_by="fde@corp.com", now=NOW)
    assert issued.invite.approval_role == ""
    with pytest.raises(InviteError) as exc:
        auth.issue_invite(data_dir, engagement_id="e1", email=BIZ, name="B", role=APPROVER,
                          created_by="fde@corp.com", approval_role="ceo", now=NOW)
    assert exc.value.code == "approval_role_invalid"


def test_redeem_rejects_tampered_approval_role(data_dir: Path) -> None:
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=BIZ, name="B", role=APPROVER,
                               created_by="fde@corp.com", now=NOW)
    path = auth.store.invites_dir(data_dir) / f"{issued.invite.invite_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["approval_role"] = "ceo"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(InviteError) as exc:
        auth.redeem_invite(data_dir, issued.token, now=NOW)
    assert exc.value.code == "approval_role_invalid"
    assert json.loads(path.read_text(encoding="utf-8"))["used_at"] == ""  # 未被标记已使用


def test_legacy_invite_without_approval_role_redeems(data_dir: Path) -> None:
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=BIZ, name="B", role=APPROVER,
                               created_by="fde@corp.com", now=NOW)
    path = auth.store.invites_dir(data_dir) / f"{issued.invite.invite_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["approval_role"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert auth.redeem_invite(data_dir, issued.token, now=NOW).session.approval_role == ""


# ---------------------------------------------------------------- C. 快照（判据 4）

def test_snapshot_same_content_same_sha_and_idempotent_file(data_dir: Path) -> None:
    a = snapshots.seal_snapshot(data_dir, "e1", now=NOW)
    b = snapshots.seal_snapshot(data_dir, "e1", now=NOW + timedelta(hours=1))
    assert a.sha256 == b.sha256 == a.snapshot_id
    assert len(a.sha256) == 64
    assert b.captured_at == a.captured_at  # 不覆盖已封存文件
    files = list(snapshots.snapshots_dir(data_dir, "e1").glob("*.json"))
    assert [p.name for p in files] == [f"{a.sha256}.json"]
    assert snapshots.current_snapshot_sha(data_dir, "e1") == a.sha256


def test_snapshot_sha_is_sha256_of_canonical_json(data_dir: Path) -> None:
    import hashlib
    snap = snapshots.seal_snapshot(data_dir, "e1", now=NOW)
    expect = hashlib.sha256(snapshots.canonical_json(snap.payload).encode("utf-8")).hexdigest()
    assert snap.sha256 == expect


def test_snapshot_changes_when_ard_or_evidence_changes(data_dir: Path) -> None:
    base = _seal(data_dir)
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    after_ard = _seal(data_dir)
    assert after_ard != base
    fde_store.save_evidence(data_dir, _ev("ev-client2", sha="b" * 64))
    after_ev = _seal(data_dir)
    assert after_ev != after_ard
    # 新增 internal 证据不影响客户快照
    fde_store.save_evidence(data_dir, _ev("ev-internal2", visibility="internal"))
    assert _seal(data_dir) == after_ev


def test_snapshot_volatile_fields_do_not_affect_sha(data_dir: Path) -> None:
    base = _seal(data_dir)
    ev = _ev("ev-client")
    fde_store.save_evidence(data_dir, fde_models.Evidence(**{**ev.as_dict(), "ac_ids": ("AC-1",),
                                                            "created_at": "2030-01-01T00:00:00+00:00"}))
    assert _seal(data_dir) == base


def test_snapshot_payload_visibility_filters(data_dir: Path) -> None:
    payload = snapshots.seal_snapshot(data_dir, "e1", now=NOW).payload
    assert set(payload) == {"engagement", "ard", "acceptance", "evidence", "packet"}
    assert set(payload["engagement"]) == {"tenant_id", "engagement_id", "customer", "title",
                                          "stage", "data_level"}
    assert [e["evidence_id"] for e in payload["evidence"]] == ["ev-client"]
    assert payload["packet"]["evidence_ids"] == ["ev-client"]
    assert payload["ard"]["version"] == 1 and payload["ard"]["status"] == "locked"
    assert [ac["ac_id"] for ac in payload["acceptance"]] == ["AC-1", "AC-2"]
    assert payload["evidence"][0]["sha256"] == "a" * 64
    # TASK-071：严格白名单（不依赖旧 raw 形状：evidence 不再带 visibility / engagement_id 等）
    assert set(payload["ard"]) == {"engagement_id", "version", "problem", "scope", "non_goals",
                                   "acceptance", "status"}
    assert all(set(ac) == {"ac_id", "statement", "verification"} for ac in payload["acceptance"])
    assert set(payload["evidence"][0]) == {"evidence_id", "ac_ids", "kind", "ref", "sha256"}
    assert set(payload["packet"]) == {"status", "evidence_ids"}
    text = snapshots.canonical_json(payload)
    assert "ev-internal" not in text and "ev-void" not in text
    assert "created_at" not in text and "visibility" not in text and "signoffs" not in text


def test_snapshot_without_packet_is_null(tmp_path: Path) -> None:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点"))
    payload = snapshots.build_snapshot_payload(tmp_path, "e1")
    assert payload["packet"] is None and payload["ard"] is None and payload["evidence"] == []


def test_load_snapshot_roundtrip_and_not_found(data_dir: Path) -> None:
    snap = snapshots.seal_snapshot(data_dir, "e1", now=NOW)
    loaded = snapshots.load_snapshot(data_dir, snap.sha256)
    assert loaded == snap
    with pytest.raises(SnapshotError) as exc:
        snapshots.load_snapshot(data_dir, "0" * 64)
    assert exc.value.code == "not_found"
    with pytest.raises(SnapshotError):
        snapshots.load_snapshot(data_dir, "../etc")


def test_load_snapshot_detects_tamper(data_dir: Path) -> None:
    snap = snapshots.seal_snapshot(data_dir, "e1", now=NOW)
    path = snapshots.snapshots_dir(data_dir, "e1") / f"{snap.sha256}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["payload"]["engagement"]["title"] = "篡改"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SnapshotError) as exc:
        snapshots.load_snapshot(data_dir, snap.sha256)
    assert exc.value.code == "corrupt"


@pytest.mark.parametrize("damage", [
    b"{not json",                                               # JSON 损坏
    b"",                                                        # 空文件
    b'{"captured_at": "x"}',                                    # 缺 payload
    b'{"payload": {"tampered": true}, "captured_at": "x"}',     # 哈希不符
    b"[1, 2, 3]",                                               # 非对象
])
def test_seal_snapshot_refuses_to_overwrite_corrupt_file(data_dir: Path, monkeypatch, damage: bytes) -> None:
    """TASK-069 §3.1-6：已封存文件被写坏后再次 seal → SnapshotError("corrupt")，文件字节不变、未发生覆盖写。
    修复前：_read_json 失败即走 _write_json 覆盖 → 红。"""
    snap = snapshots.seal_snapshot(data_dir, "e1", now=NOW)
    path = snapshots.snapshots_dir(data_dir, "e1") / f"{snap.sha256}.json"
    path.write_bytes(damage)
    writes: list[Path] = []
    real_write = snapshots.store._write_json

    def spy(p, payload):
        writes.append(Path(p))
        return real_write(p, payload)

    pointer_before = _pointer_bytes(data_dir)
    monkeypatch.setattr(snapshots.store, "_write_json", spy)
    with pytest.raises(SnapshotError) as exc:
        snapshots.seal_snapshot(data_dir, "e1", now=NOW + timedelta(hours=1))
    assert exc.value.code == "corrupt"
    assert path.read_bytes() == damage
    assert writes == []                                  # 快照与发布指针都没写
    assert _pointer_bytes(data_dir) == pointer_before
    # 批准流程同样 fail-closed：不覆盖、不写批准
    with pytest.raises(SnapshotError) as exc:
        approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                             actor_role=APPROVER, snapshot_sha256=snap.sha256, now=NOW)
    assert exc.value.code == "corrupt"
    assert path.read_bytes() == damage
    assert approvals.list_approvals(data_dir, "e1") == []


# ---------------------------------------------------------------- D. OTP

def test_otp_success_then_used(data_dir: Path) -> None:
    issued = otp.request_otp(data_dir, engagement_id="e1", email="  Biz@Client.COM ", now=NOW, **BIND)
    assert len(issued.code) == 6 and issued.code.isdigit()
    assert issued.code not in repr(issued)
    rec = otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                         email=BIZ, engagement_id="e1", now=NOW, **BIND)
    assert rec["email"] == BIZ and rec["consumed_at"] and rec["purpose"] == "go_live"
    assert rec["snapshot_sha256"] == SHA_A and rec["step"] == "business"
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code, now=NOW, **BIND)
    assert exc.value.code == "used"


def test_otp_expired(data_dir: Path) -> None:
    issued = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                       now=NOW + timedelta(minutes=10), **BIND)
    assert exc.value.code == "expired"


def test_otp_locks_after_five_failures(data_dir: Path) -> None:
    issued = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    for _ in range(5):
        with pytest.raises(OtpError) as exc:
            otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=_wrong(issued.code),
                           now=NOW, **BIND)
        assert exc.value.code == "invalid_code"
    with pytest.raises(OtpError) as exc:  # 即便正确也已锁定
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code, now=NOW, **BIND)
    assert exc.value.code == "locked"
    assert _actions(data_dir).count("otp_failed") == 5
    assert "otp_verified" not in _actions(data_dir)


def test_otp_mismatch_and_not_found(data_dir: Path) -> None:
    issued = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                       email=RISK, now=NOW, **BIND)
    assert exc.value.code == "mismatch"
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id="otp_nope", code="000000", now=NOW, **BIND)
    assert exc.value.code == "not_found"
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id="../../x", code="000000", now=NOW, **BIND)
    assert exc.value.code == "not_found"


def test_otp_binding_wrong_step_or_snapshot_is_mismatch_and_not_consumed(data_dir: Path) -> None:
    """TASK-069 §3.1-5：同一 challenge 用错 step / 错 snapshot 校验 → mismatch，不消费、不计失败次数；
    之后用正确绑定仍可通过。修复前：challenge 无绑定字段、verify_otp 不比对 → 错步骤/错快照照样通过 → 红。"""
    issued = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    rec = json.loads(_otp_files(data_dir)[0].read_text(encoding="utf-8"))
    assert rec["snapshot_sha256"] == SHA_A and rec["step"] == "business"
    for bad in ({"snapshot_sha256": SHA_A, "step": "risk"},
                {"snapshot_sha256": SHA_B, "step": "business"}):
        with pytest.raises(OtpError) as exc:
            otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                           engagement_id="e1", email=BIZ, now=NOW, **bad)
        assert exc.value.code == "mismatch"
    rec = json.loads(_otp_files(data_dir)[0].read_text(encoding="utf-8"))
    assert rec["consumed_at"] == "" and rec["failed_attempts"] == 0
    assert "otp_failed" not in _actions(data_dir)
    ok = otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                        engagement_id="e1", email=BIZ, now=NOW, **BIND)
    assert ok["consumed_at"]


def test_otp_binding_params_are_validated(data_dir: Path) -> None:
    """snapshot_sha256 必须 64 位小写 hex、step 必须 business/risk，否则 invalid；不落 OTP 文件。"""
    for bad in ({"snapshot_sha256": "", "step": "business"},
                {"snapshot_sha256": "A" * 64, "step": "business"},     # 大写不合法
                {"snapshot_sha256": "a" * 63, "step": "business"},
                {"snapshot_sha256": SHA_A, "step": "ceo"},
                {"snapshot_sha256": SHA_A, "step": ""}):
        with pytest.raises(OtpError) as exc:
            otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **bad)
        assert exc.value.code == "invalid"
        with pytest.raises(OtpError) as exc:
            otp.verify_otp(data_dir, challenge_id="otp_x", code="000000", now=NOW, **bad)
        assert exc.value.code == "invalid"
    assert _otp_files(data_dir) == []


def test_legacy_otp_without_binding_is_mismatch(data_dir: Path) -> None:
    """旧格式（无 snapshot_sha256 / step 字段）的 challenge 不能被新契约通过（mismatch，不消费）。"""
    issued = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    path = _otp_files(data_dir)[0]
    rec = json.loads(path.read_text(encoding="utf-8"))
    del rec["snapshot_sha256"], rec["step"]
    path.write_text(json.dumps(rec), encoding="utf-8")
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                       engagement_id="e1", email=BIZ, now=NOW, **BIND)
    assert exc.value.code == "mismatch"
    assert json.loads(path.read_text(encoding="utf-8"))["consumed_at"] == ""


# ---------------------------------------------------------------- E1. AC 单签

def test_approve_ac_and_idempotent(data_dir: Path) -> None:
    sha = _seal(data_dir)
    kw = dict(engagement_id="e1", ac_id="AC-1", actor_email="A@Client.com",
              actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    a = approvals.approve_ac(data_dir, **kw)
    b = approvals.approve_ac(data_dir, **kw)
    assert a == b and a.kind == "ac" and a.step == "ac" and a.email == "a@client.com"
    assert len(approvals.list_approvals(data_dir, "e1", kind="ac")) == 1
    assert _actions(data_dir).count("approval_recorded") == 1
    row = [r for r in auth.read_audit(data_dir) if r["action"] == "approval_recorded"][0]
    assert row["version"] == sha and row["object_type"] == "ac" and row["object_id"] == "AC-1"
    assert row["actor_role"] == APPROVER and row["result"] == "approved"


def test_approve_ac_guards(data_dir: Path) -> None:
    sha = _seal(data_dir)
    base = dict(engagement_id="e1", ac_id="AC-1", actor_email="a@client.com",
                actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    for patch, code in [({"actor_role": "client_reviewer"}, "forbidden"),
                        ({"actor_email": " "}, "invalid"),
                        ({"ac_id": "AC-404"}, "ac_not_found"),
                        ({"decision": "maybe"}, "decision_invalid")]:
        with pytest.raises(ApprovalError) as exc:
            approvals.approve_ac(data_dir, **{**base, **patch})
        assert exc.value.code == code
    with pytest.raises(SnapshotStale):
        approvals.approve_ac(data_dir, **{**base, "snapshot_sha256": "f" * 64})
    assert approvals.list_approvals(data_dir, "e1") == []


def test_require_current_rejects_before_seal(data_dir: Path) -> None:
    """TASK-069 §2.5-A4：不匹配 / 缺失 / 非字符串 / 大写的 SHA 一律拒绝：不写快照文件、不写批准。
    TASK-071：“当前” = 已发布版本 ⇒ 发布 A → 改内容 → 显式发布 B 之后，A 才算过期；
    拒绝时快照目录与发布指针逐字节不变。"""
    stale = _seal(data_dir)
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    fresh = _seal(data_dir)
    assert fresh != stale
    files_before, pointer_before = _snapshot_names(data_dir), _pointer_bytes(data_dir)
    for bad in (stale, "", None, 123, "F" * 64):
        with pytest.raises(SnapshotStale):
            approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                                 actor_role=APPROVER, snapshot_sha256=bad, now=NOW)
        with pytest.raises(SnapshotStale):
            approvals.approve_go_live(data_dir, engagement_id="e1", actor_email=BIZ,
                                      actor_role=APPROVER, approval_role="business",
                                      snapshot_sha256=bad, decision="rejected", comment="x", now=NOW)
    assert _snapshot_names(data_dir) == files_before
    assert _pointer_bytes(data_dir) == pointer_before
    assert approvals.list_approvals(data_dir, "e1") == []


def test_unpublished_engagement_rejects_every_approval(data_dir: Path) -> None:
    """TASK-071：从未发布 ⇒ 不存在“当前版本”。即便提交 live 内容现算的 SHA 也 409，
    且不写快照 / 指针 / 批准 / OTP。修复前：current_snapshot_sha 现场算 live ⇒ 带它即可批准 → 红。"""
    live_sha = snapshots._sha(snapshots.build_snapshot_payload(data_dir, "e1"))
    assert snapshots.current_snapshot_sha(data_dir, "e1") == ""
    assert snapshots.published_snapshot(data_dir, "e1") is None
    assert snapshots.latest_ac_ids(data_dir, "e1") == []
    for bad in (live_sha, "", "f" * 64):
        with pytest.raises(SnapshotStale):
            approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                                 actor_role=APPROVER, snapshot_sha256=bad, now=NOW)
        with pytest.raises(SnapshotStale):
            approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                          snapshot_sha256=bad, step="business", now=NOW)
    assert not snapshots.snapshots_dir(data_dir, "e1").exists()
    assert not snapshots.release_pointer_path(data_dir, "e1").exists()
    assert approvals.list_approvals(data_dir, "e1") == [] and _otp_files(data_dir) == []


def test_approve_ac_checks_snapshot_before_ac_id(data_dir: Path) -> None:
    """TASK-071：版本校验先于 ac_id 校验——缺失 / 过期 SHA + 不存在的 AC → snapshot_stale；
    版本有效但 AC 不存在 → ac_not_found。修复前：先查 ac_id ⇒ 报 ac_not_found → 红。"""
    sha = _seal(data_dir)
    for bad in ("", "f" * 64):
        with pytest.raises(SnapshotStale):
            approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-404", actor_email=BIZ,
                                 actor_role=APPROVER, snapshot_sha256=bad, now=NOW)
    with pytest.raises(ApprovalError) as exc:
        approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-404", actor_email=BIZ,
                             actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    assert exc.value.code == "ac_not_found"


def test_approvals_never_publish_or_touch_pointer(data_dir: Path, monkeypatch) -> None:
    """TASK-071：AC 批准 / OTP 申请 / Go-Live 双签全程不调用 publish_release / seal_snapshot，
    快照目录与发布指针逐字节不变，current_snapshot_sha 不变（批准不会自失效）。
    修复前：_require_current 每次 seal_snapshot ⇒ 被下方哨兵拦截抛错 → 红。"""
    sha = _seal(data_dir)
    files_before, pointer_before = _snapshot_names(data_dir), _pointer_bytes(data_dir)

    def forbidden(*_a, **_k):
        raise AssertionError("批准流程不得发布 / 封存")

    monkeypatch.setattr(snapshots, "publish_release", forbidden)
    monkeypatch.setattr(snapshots, "seal_snapshot", forbidden)
    monkeypatch.setattr(approvals, "seal_snapshot", forbidden, raising=False)
    approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                         actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    _go_live(data_dir, sha, email=BIZ, step="business")
    _go_live(data_dir, sha, email=RISK, step="risk")
    assert approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)["state"] == "approved"
    assert snapshots.current_snapshot_sha(data_dir, "e1") == sha
    assert _snapshot_names(data_dir) == files_before
    assert _pointer_bytes(data_dir) == pointer_before


# ---------------------------------------------------------------- E2. Go-Live 双签（判据 5）

def test_go_live_business_then_risk_approved(data_dir: Path) -> None:
    sha = _seal(data_dir)
    assert approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)["state"] \
        == "pending_business"
    biz = _go_live(data_dir, sha, email=BIZ, step="business")
    assert biz.otp_verified and biz.step == "business"
    assert approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)["state"] \
        == "pending_risk"
    _go_live(data_dir, sha, email=RISK, step="risk")
    st = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)
    assert st["state"] == "approved" and st["current"] is True
    assert st["approved_emails"] == [BIZ, RISK]
    assert st["business"]["email"] == BIZ and st["risk"]["email"] == RISK
    # 双签完成后不能再投（TASK-069 起申请 OTP 时即拦截）
    with pytest.raises(ApprovalError) as exc:
        _go_live(data_dir, sha, email="x@client.com", step="risk")
    assert exc.value.code == "already_approved"
    with pytest.raises(ApprovalError) as exc:   # 绕过 OTP 申请直接投票同样拦截
        _go_live(data_dir, sha, email="x@client.com", step="risk", decision="rejected",
                 comment="x", with_otp=False)
    assert exc.value.code == "already_approved"


def test_go_live_risk_first_is_wrong_step(data_dir: Path) -> None:
    sha = _seal(data_dir)
    with pytest.raises(ApprovalError) as exc:
        _go_live(data_dir, sha, email=RISK, step="risk")
    assert exc.value.code == "wrong_step"
    _go_live(data_dir, sha, email=BIZ, step="business")
    with pytest.raises(ApprovalError) as exc:  # business 已投，不能再投 business
        _go_live(data_dir, sha, email="b2@client.com", step="business")
    assert exc.value.code == "wrong_step"


def test_go_live_same_email_cannot_take_both_steps(data_dir: Path) -> None:
    sha = _seal(data_dir)
    _go_live(data_dir, sha, email=BIZ, step="business")
    with pytest.raises(ApprovalError) as exc:
        _go_live(data_dir, sha, email=BIZ.upper(), step="risk")
    assert exc.value.code == "same_email"
    assert approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)["state"] \
        == "pending_risk"


def test_go_live_without_or_wrong_otp_writes_nothing(data_dir: Path) -> None:
    sha = _seal(data_dir)
    with pytest.raises(OtpError):
        _go_live(data_dir, sha, email=BIZ, step="business", with_otp=False)
    issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                           snapshot_sha256=sha, step="business", now=NOW)
    with pytest.raises(OtpError) as exc:
        approvals.approve_go_live(
            data_dir, engagement_id="e1", actor_email=BIZ, actor_role=APPROVER,
            approval_role="business", snapshot_sha256=sha,
            otp_challenge_id=issued.challenge_id, otp_code=_wrong(issued.code), now=NOW)
    assert exc.value.code == "invalid_code"
    # 别人的 OTP 也不行（RISK 邮箱合法申请到的同快照 / 同步骤 OTP，BIZ 拿来用 → 邮箱不符）
    other = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=RISK,
                                          snapshot_sha256=sha, step="business", now=NOW)
    with pytest.raises(OtpError) as exc:
        approvals.approve_go_live(
            data_dir, engagement_id="e1", actor_email=BIZ, actor_role=APPROVER,
            approval_role="business", snapshot_sha256=sha,
            otp_challenge_id=other.challenge_id, otp_code=other.code, now=NOW)
    assert exc.value.code == "mismatch"
    assert approvals.list_approvals(data_dir, "e1") == []
    assert "approval_recorded" not in _actions(data_dir)


def test_go_live_otp_cannot_be_reused(data_dir: Path) -> None:
    sha = _seal(data_dir)
    issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                           snapshot_sha256=sha, step="business", now=NOW)
    kw = dict(engagement_id="e1", actor_email=BIZ, actor_role=APPROVER, approval_role="business",
              snapshot_sha256=sha, otp_challenge_id=issued.challenge_id, otp_code=issued.code, now=NOW)
    approvals.approve_go_live(data_dir, **kw)
    # 同快照同步骤再用 → used
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                       engagement_id="e1", email=BIZ, snapshot_sha256=sha, step="business", now=NOW)
    assert exc.value.code == "used"
    # 换个新快照 → 同一 OTP 再用必须失败（TASK-069：绑定快照不符，先报 mismatch）
    fde_store.save_evidence(data_dir, _ev("ev-new", sha="c" * 64))
    new_sha = _seal(data_dir)
    with pytest.raises(OtpError) as exc:
        approvals.approve_go_live(data_dir, **{**kw, "snapshot_sha256": new_sha})
    assert exc.value.code == "mismatch"
    assert len(approvals.list_approvals(data_dir, "e1", kind="go_live")) == 1


def test_request_go_live_otp_stale_snapshot_writes_nothing(data_dir: Path) -> None:
    """TASK-069 §3.1-5：过期 / 缺失 / 非法快照申请 OTP → SnapshotStale，不落 OTP 文件、不封存快照。
    修复前：request_go_live_otp 不收快照参数、无条件签发 → 红。
    TASK-071：A 只有在显式发布 B 之后才过期；拒绝时快照目录 / 指针不变。"""
    old = _seal(data_dir)
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    assert _seal(data_dir) != old
    files_before, pointer_before = _snapshot_names(data_dir), _pointer_bytes(data_dir)
    for bad in (old, "", "f" * 64, "not-a-sha"):
        with pytest.raises(SnapshotStale):
            approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                          snapshot_sha256=bad, step="business", now=NOW)
    assert _otp_files(data_dir) == []
    assert _snapshot_names(data_dir) == files_before
    assert _pointer_bytes(data_dir) == pointer_before
    assert "otp_issued" not in _actions(data_dir)


def test_request_go_live_otp_checks_turn(data_dir: Path) -> None:
    """申请 OTP 时就按该快照现状校验：wrong_step / invalid step / same_email / already_approved / already_rejected。"""
    sha = _seal(data_dir)
    with pytest.raises(ApprovalError) as exc:
        approvals.request_go_live_otp(data_dir, engagement_id="e1", email=RISK,
                                      snapshot_sha256=sha, step="risk", now=NOW)
    assert exc.value.code == "wrong_step"
    with pytest.raises(OtpError) as exc:
        approvals.request_go_live_otp(data_dir, engagement_id="e1", email=RISK,
                                      snapshot_sha256=sha, step="ceo", now=NOW)
    assert exc.value.code == "invalid"
    _go_live(data_dir, sha, email=BIZ, step="business")
    with pytest.raises(ApprovalError) as exc:
        approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ.upper(),
                                      snapshot_sha256=sha, step="risk", now=NOW)
    assert exc.value.code == "same_email"
    _go_live(data_dir, sha, email=RISK, step="risk")
    with pytest.raises(ApprovalError) as exc:
        approvals.request_go_live_otp(data_dir, engagement_id="e1", email="x@client.com",
                                      snapshot_sha256=sha, step="risk", now=NOW)
    assert exc.value.code == "already_approved"
    # 新快照上 business 先拒绝 → 再申请 risk OTP：already_rejected
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    new = _seal(data_dir)
    _go_live(data_dir, new, email=BIZ, step="business", decision="rejected", comment="不行", with_otp=False)
    with pytest.raises(ApprovalError) as exc:
        approvals.request_go_live_otp(data_dir, engagement_id="e1", email=RISK,
                                      snapshot_sha256=new, step="risk", now=NOW)
    assert exc.value.code == "already_rejected"


def test_go_live_otp_for_snapshot_a_cannot_be_used_on_b_or_risk(data_dir: Path) -> None:
    """TASK-069 §3.1-5：A 快照 / business 步骤的 OTP 不能用于 B 快照；business 步骤的 OTP 不能用于 risk 步骤。
    不消费、不计失败、不写批准。修复前：verify_otp 不比对快照/步骤，A 的 OTP 可在 B 上完成批准 → 红。"""
    a = _seal(data_dir)
    issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                           snapshot_sha256=a, step="business", now=NOW)
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    b = _seal(data_dir)               # TASK-071：显式发布 B 才成为当前
    assert b != a and snapshots.current_snapshot_sha(data_dir, "e1") == b
    with pytest.raises(OtpError) as exc:   # A 的 OTP 用到 B 上
        approvals.approve_go_live(
            data_dir, engagement_id="e1", actor_email=BIZ, actor_role=APPROVER,
            approval_role="business", snapshot_sha256=b,
            otp_challenge_id=issued.challenge_id, otp_code=issued.code, now=NOW)
    assert exc.value.code == "mismatch"
    # 同快照 B、同邮箱 RISK，但 OTP 绑定的是 business 步 → 不能给 risk 步用
    wrong_step = otp.request_otp(data_dir, engagement_id="e1", email=RISK, now=NOW,
                                 snapshot_sha256=b, step="business")
    # TASK-076：BIZ 第二次申请须过 60s 冷却（注入时间，不真等）
    _go_live(data_dir, b, email=BIZ, step="business", now=NOW + timedelta(seconds=61))
    with pytest.raises(OtpError) as exc:
        approvals.approve_go_live(
            data_dir, engagement_id="e1", actor_email=RISK, actor_role=APPROVER,
            approval_role="risk", snapshot_sha256=b,
            otp_challenge_id=wrong_step.challenge_id, otp_code=wrong_step.code, now=NOW)
    assert exc.value.code == "mismatch"
    for path in _otp_files(data_dir):
        rec = json.loads(path.read_text(encoding="utf-8"))
        if rec["challenge_id"] in (issued.challenge_id, wrong_step.challenge_id):
            assert rec["consumed_at"] == "" and rec["failed_attempts"] == 0
    st = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=b)
    assert st["state"] == "pending_risk" and st["risk"] is None
    assert approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=a)["business"] is None


def test_go_live_rejected_terminates(data_dir: Path) -> None:
    sha = _seal(data_dir)
    with pytest.raises(ApprovalError) as exc:  # 拒绝必须写原因
        _go_live(data_dir, sha, email=BIZ, step="business", decision="rejected", with_otp=False)
    assert exc.value.code == "comment_required"
    rec = _go_live(data_dir, sha, email=BIZ, step="business", decision="rejected",
                   comment="风险未闭环", with_otp=False)
    assert rec.decision == "rejected" and rec.otp_verified is False and rec.comment == "风险未闭环"
    st = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)
    assert st["state"] == "rejected" and st["approved_emails"] == []
    for step in ("business", "risk"):
        with pytest.raises(ApprovalError) as exc:
            _go_live(data_dir, sha, email=RISK, step=step)
        assert exc.value.code == "already_rejected"


def test_go_live_old_snapshot_outdated_and_history_kept(data_dir: Path) -> None:
    old = _seal(data_dir)
    _go_live(data_dir, old, email=BIZ, step="business")
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    new = _seal(data_dir)
    assert new != old
    st = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=old)
    assert st["state"] == "outdated" and st["current"] is False
    assert st["business"]["email"] == BIZ  # 历史可见
    # 旧快照不能继续投
    with pytest.raises(SnapshotStale):
        _go_live(data_dir, old, email=RISK, step="risk")
    # 新快照从 business 重新开始；旧记录保留
    assert approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=new)["state"] \
        == "pending_business"
    assert len(approvals.list_approvals(data_dir, "e1", kind="go_live")) == 1
    # 显式传 current_sha256 也生效
    assert approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=new,
                                    current_sha256=old)["state"] == "outdated"


def test_go_live_guards(data_dir: Path) -> None:
    sha = _seal(data_dir)
    base = dict(engagement_id="e1", actor_email=BIZ, actor_role=APPROVER, approval_role="business",
                snapshot_sha256=sha, now=NOW)
    for patch, code in [({"actor_role": "client_reviewer"}, "forbidden"),
                        ({"approval_role": ""}, "approval_role_invalid"),
                        ({"approval_role": "ceo"}, "approval_role_invalid"),
                        ({"decision": "ok"}, "decision_invalid")]:
        with pytest.raises(ApprovalError) as exc:
            approvals.approve_go_live(data_dir, **{**base, **patch})
        assert exc.value.code == code


def test_approval_records_are_append_only_files(data_dir: Path) -> None:
    sha = _seal(data_dir)
    _go_live(data_dir, sha, email=BIZ, step="business")
    _go_live(data_dir, sha, email=RISK, step="risk")
    files = sorted(approvals.approvals_dir(data_dir, "e1").glob("*.json"))
    assert len(files) == 2
    steps = [json.loads(p.read_text(encoding="utf-8"))["step"] for p in files]
    assert sorted(steps) == ["business", "risk"]


# ---------------------------------------------------------------- E3. approved_emails 顺序稳定（TASK-064）

@pytest.mark.parametrize("repeat", range(3))                       # 至少重复 3 次
@pytest.mark.parametrize("risk_id_sorts_first", [True, False])     # 两种 approval_id 字典序都覆盖
def test_go_live_approved_emails_follow_step_order(
    data_dir: Path, monkeypatch, risk_id_sorts_first: bool, repeat: int,
) -> None:
    """同一时刻（created_at 相同）落盘时，排序只剩 approval_id 的随机后缀决定。
    这里把 approval_id 固定成“risk 字典序更小 / 更大”两种情形，approved_emails 必须恒为 [BIZ, RISK]。"""
    ids = iter(["apr_z_business", "apr_a_risk"] if risk_id_sorts_first
               else ["apr_a_business", "apr_z_risk"])
    monkeypatch.setattr(approvals, "_new_approval_id", lambda ts: next(ids))
    sha = _seal(data_dir)
    _go_live(data_dir, sha, email=BIZ, step="business")
    _go_live(data_dir, sha, email=RISK, step="risk")
    st = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)
    assert st["state"] == "approved"
    assert st["approved_emails"] == [BIZ, RISK]


@pytest.mark.parametrize("repeat", range(3))
def test_go_live_approved_emails_ignore_file_creation_order_and_dedupe(
    data_dir: Path, repeat: int,
) -> None:
    """直接按“risk 先建文件、created_at 更早、id 更小”的反序落记录，并混入一条重复的 business 批准：
    approved_emails 仍按 business → risk 输出，且邮箱唯一。"""
    sha = _seal(data_dir)

    def rec(approval_id: str, step: str, email: str, created_at: str) -> approvals.ApprovalRecord:
        return approvals.ApprovalRecord(
            approval_id=approval_id, engagement_id="e1", kind="go_live", subject_id="go_live",
            snapshot_sha256=sha, step=step, email=email, role=APPROVER, decision="approved",
            comment="", otp_verified=True, created_at=created_at,
        )

    approvals._save(data_dir, rec("apr_0_risk", "risk", RISK, "2026-12-15T00:00:00+00:00"))
    approvals._save(data_dir, rec("apr_1_biz", "business", BIZ, "2026-12-15T00:00:01+00:00"))
    approvals._save(data_dir, rec("apr_2_biz_dup", "business", BIZ, "2026-12-15T00:00:02+00:00"))
    st = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)
    assert st["approved_emails"] == [BIZ, RISK]


# ---------------------------------------------------------------- 判据 6：OTP 不落盘

def test_raw_otp_never_written_to_disk_or_audit(data_dir: Path, monkeypatch) -> None:
    codes = iter(["918273", "564738"])
    monkeypatch.setattr(otp, "_generate_code", lambda: next(codes))
    sha = _seal(data_dir)
    _go_live(data_dir, sha, email=BIZ, step="business")
    _go_live(data_dir, sha, email=RISK, step="risk")
    for raw in ("918273", "564738"):
        assert _files_containing(data_dir, raw) == []
    for row in auth.read_audit(data_dir):
        assert "code" not in json.dumps(row["detail"])
    for path in data_dir.rglob("otp/*.json"):
        rec = json.loads(path.read_text(encoding="utf-8"))
        assert "code" not in rec and len(rec["code_hash"]) == 64
        assert rec["snapshot_sha256"] == sha and rec["step"] in ("business", "risk")
    acts = _actions(data_dir)
    assert acts.count("otp_issued") == 2 and acts.count("otp_verified") == 2
    assert acts.count("approval_recorded") == 2


# ---------------------------------------------------------------- F. TASK-076 OTP 硬化

def _otp_record(data_dir: Path, challenge_id: str) -> dict:
    return json.loads((otp.otp_dir(data_dir, "e1") / f"{challenge_id}.json").read_text(encoding="utf-8"))


def test_otp_code_hash_is_salted_per_challenge(data_dir: Path, monkeypatch) -> None:
    """同一个码两次签发（不同时刻）：code_hash 不同、都不等于无盐 hash_token(code)；记录带 32 位 hex salt；
    盘上 / 审计不含 raw code。修复前：code_hash = sha256(code) 无盐 ⇒ 两次相同且等于 hash_token → 红。"""
    fixed = "246813"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    first = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    second = otp.request_otp(data_dir, engagement_id="e1", email=BIZ,
                             now=NOW + timedelta(seconds=61), **BIND)
    r1, r2 = _otp_record(data_dir, first.challenge_id), _otp_record(data_dir, second.challenge_id)
    unsalted = auth.hash_token(fixed)
    for rec in (r1, r2):
        assert len(rec["salt"]) == 32 and all(ch in "0123456789abcdef" for ch in rec["salt"])
        assert len(rec["code_hash"]) == 64 and rec["code_hash"] != unsalted
        assert "code" not in rec and "superseded_at" in rec
    assert r1["salt"] != r2["salt"]
    assert r1["code_hash"] != r2["code_hash"]
    assert _files_containing(data_dir, fixed) == []
    assert [row["action"] for row in auth.read_audit(data_dir)
            if fixed in json.dumps(row, ensure_ascii=False)] == []
    ok = otp.verify_otp(data_dir, challenge_id=second.challenge_id, code=fixed, engagement_id="e1",
                        email=BIZ, now=NOW + timedelta(seconds=62), **BIND)
    assert ok["consumed_at"]


def test_otp_same_email_cooldown_60s(data_dir: Path) -> None:
    """同邮箱 < 60s 再申请 → rate_limited：不落新 challenge、不写审计；被拒请求不推后窗口（+60s 即可）；
    不同邮箱不共享冷却。修复前：无频控 ⇒ 第二次直接签发 → 红。"""
    otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    for dt in (0, 1, 59):
        with pytest.raises(OtpError) as exc:
            otp.request_otp(data_dir, engagement_id="e1", email=" BIZ@client.com ",
                            now=NOW + timedelta(seconds=dt), **BIND)
        assert exc.value.code == "rate_limited"
    assert len(_otp_files(data_dir)) == 1
    assert _actions(data_dir).count("otp_issued") == 1
    # 不同邮箱：不共享冷却
    otp.request_otp(data_dir, engagement_id="e1", email=RISK, now=NOW + timedelta(seconds=30), **BIND)
    # 恰好 60s：允许（失败请求没有推后窗口）
    otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW + timedelta(seconds=60), **BIND)
    assert len(_otp_files(data_dir)) == 3
    assert _actions(data_dir).count("otp_issued") == 3


def test_otp_hourly_limit_10_rolling_window(data_dir: Path) -> None:
    """滚动 1 小时内已签发 10 次 → 第 11 次 rate_limited；最早一次滑出窗口后恢复，随后又满。
    修复前：无频控 ⇒ 第 11 次签发成功 → 红。"""
    for i in range(10):
        otp.request_otp(data_dir, engagement_id="e1", email=BIZ,
                        now=NOW + timedelta(seconds=61 * i), **BIND)
    with pytest.raises(OtpError) as exc:
        otp.request_otp(data_dir, engagement_id="e1", email=BIZ,
                        now=NOW + timedelta(seconds=61 * 10), **BIND)
    assert exc.value.code == "rate_limited"
    with pytest.raises(OtpError) as exc:   # 窗口内最后时刻仍满
        otp.request_otp(data_dir, engagement_id="e1", email=BIZ,
                        now=NOW + timedelta(hours=1) - timedelta(seconds=1), **BIND)
    assert exc.value.code == "rate_limited"
    assert len(_otp_files(data_dir)) == 10
    # 第 1 次（NOW）滑出窗口 → 恢复
    otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW + timedelta(hours=1), **BIND)
    assert len(_otp_files(data_dir)) == 11
    with pytest.raises(OtpError) as exc:   # 冷却已过（60s），但窗口内又是 10 次（61s..549s 共 9 次 + 1h 那次）
        otp.request_otp(data_dir, engagement_id="e1", email=BIZ,
                        now=NOW + timedelta(hours=1, seconds=60), **BIND)
    assert exc.value.code == "rate_limited"
    # 另一个邮箱不受影响
    otp.request_otp(data_dir, engagement_id="e1", email=RISK, now=NOW + timedelta(seconds=610), **BIND)


def test_new_otp_request_supersedes_old_unconsumed(data_dir: Path) -> None:
    """新申请作废同 (engagement, email) 旧的未消费 challenge：旧码 → superseded（不消费、不计失败），
    新码成功；已消费记录保持 used，不被标作废。修复前：旧码照样通过 → 红。"""
    old = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    other = otp.request_otp(data_dir, engagement_id="e1", email=RISK, now=NOW, **BIND)
    new = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW + timedelta(seconds=61), **BIND)
    rec = _otp_record(data_dir, old.challenge_id)
    assert rec["superseded_at"] and rec["consumed_at"] == ""
    assert _otp_record(data_dir, other.challenge_id)["superseded_at"] == ""   # 他人不受影响
    for _ in range(2):
        with pytest.raises(OtpError) as exc:
            otp.verify_otp(data_dir, challenge_id=old.challenge_id, code=old.code, engagement_id="e1",
                           email=BIZ, now=NOW + timedelta(seconds=62), **BIND)
        assert exc.value.code == "superseded"
    rec = _otp_record(data_dir, old.challenge_id)
    assert rec["consumed_at"] == "" and rec["failed_attempts"] == 0
    assert "otp_failed" not in _actions(data_dir)
    assert _otp_record(data_dir, new.challenge_id)["superseded_at"] == ""
    otp.verify_otp(data_dir, challenge_id=new.challenge_id, code=new.code, engagement_id="e1",
                   email=BIZ, now=NOW + timedelta(seconds=63), **BIND)
    # 已消费的 new 在下一次申请后仍是 used（不被改成 superseded）
    otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW + timedelta(seconds=200), **BIND)
    assert _otp_record(data_dir, new.challenge_id)["superseded_at"] == ""
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id=new.challenge_id, code=new.code, engagement_id="e1",
                       email=BIZ, now=NOW + timedelta(seconds=201), **BIND)
    assert exc.value.code == "used"


def test_superseded_go_live_otp_cannot_approve(data_dir: Path) -> None:
    """Go-Live：同一人重新申请后，旧 OTP 不能再批准（superseded、不写批准），新 OTP 可以。"""
    sha = _seal(data_dir)
    old = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                        snapshot_sha256=sha, step="business", now=NOW)
    new = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                        snapshot_sha256=sha, step="business",
                                        now=NOW + timedelta(seconds=61))
    kw = dict(engagement_id="e1", actor_email=BIZ, actor_role=APPROVER, approval_role="business",
              snapshot_sha256=sha, now=NOW + timedelta(seconds=62))
    with pytest.raises(OtpError) as exc:
        approvals.approve_go_live(data_dir, otp_challenge_id=old.challenge_id, otp_code=old.code, **kw)
    assert exc.value.code == "superseded"
    assert approvals.list_approvals(data_dir, "e1") == []
    rec = approvals.approve_go_live(data_dir, otp_challenge_id=new.challenge_id, otp_code=new.code, **kw)
    assert rec.otp_verified and rec.step == "business"


def test_go_live_otp_business_errors_do_not_consume_rate_quota(data_dir: Path) -> None:
    """request_go_live_otp 的 wrong_step 等业务错误不写 challenge ⇒ 不占冷却；频控错误码 rate_limited。"""
    sha = _seal(data_dir)
    with pytest.raises(ApprovalError) as exc:
        approvals.request_go_live_otp(data_dir, engagement_id="e1", email=RISK,
                                      snapshot_sha256=sha, step="risk", now=NOW)
    assert exc.value.code == "wrong_step"
    assert _otp_files(data_dir) == []
    _go_live(data_dir, sha, email=BIZ, step="business", now=NOW)
    # RISK 1 秒后申请成功（前面 wrong_step 没有消耗冷却）
    approvals.request_go_live_otp(data_dir, engagement_id="e1", email=RISK,
                                  snapshot_sha256=sha, step="risk", now=NOW + timedelta(seconds=1))
    with pytest.raises(OtpError) as exc:
        approvals.request_go_live_otp(data_dir, engagement_id="e1", email=RISK,
                                      snapshot_sha256=sha, step="risk", now=NOW + timedelta(seconds=2))
    assert exc.value.code == "rate_limited"


def test_legacy_otp_without_salt_fails_closed(data_dir: Path) -> None:
    """旧格式（无 salt、code_hash = 无盐 sha256(code)）即便码正确也不通过：invalid，不消费、不计失败、不崩溃。"""
    issued = otp.request_otp(data_dir, engagement_id="e1", email=BIZ, now=NOW, **BIND)
    path = _otp_files(data_dir)[0]
    rec = json.loads(path.read_text(encoding="utf-8"))
    del rec["salt"], rec["superseded_at"]
    rec["code_hash"] = auth.hash_token(issued.code)   # 模拟 TASK-076 之前的无盐记录
    path.write_text(json.dumps(rec), encoding="utf-8")
    with pytest.raises(OtpError) as exc:
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                       engagement_id="e1", email=BIZ, now=NOW, **BIND)
    assert exc.value.code == "invalid"
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert rec["consumed_at"] == "" and rec["failed_attempts"] == 0
    assert "otp_verified" not in _actions(data_dir)


# ---------------------------------------------------------------- G. TASK-076 AC 幂等 / 改票

def _ac(data_dir: Path, sha: str, *, email: str = "a@client.com", decision: str = "approved",
        comment: str = "", now: datetime = NOW, ac_id: str = "AC-1") -> approvals.ApprovalRecord:
    if decision == "rejected" and not comment:
        comment = "需补充整改说明"
    return approvals.approve_ac(data_dir, engagement_id="e1", ac_id=ac_id, actor_email=email,
                                actor_role=APPROVER, snapshot_sha256=sha, decision=decision,
                                comment=comment, now=now)


def test_ac_approve_reject_approve_appends_and_latest_wins(data_dir: Path) -> None:
    """approve → reject → approve：第三次必须追加新记录（3 条记录 / 3 条审计，最终 approved）；
    之后同值重试幂等不新增。修复前：第三次命中历史里的第一条 approve 直接返回 ⇒ 只有 2 条、最终 rejected → 红。"""
    sha = _seal(data_dir)
    first = _ac(data_dir, sha, now=NOW)
    second = _ac(data_dir, sha, decision="rejected", now=NOW + timedelta(seconds=1))
    third = _ac(data_dir, sha, now=NOW + timedelta(seconds=2))
    assert second.approval_id != first.approval_id
    assert third.approval_id not in (first.approval_id, second.approval_id)
    assert third.decision == "approved" and third.created_at > second.created_at
    recs = approvals.list_approvals(data_dir, "e1", kind="ac", subject_id="AC-1")
    assert [r.decision for r in recs] == ["approved", "rejected", "approved"]
    assert recs[-1] == third
    assert _actions(data_dir).count("approval_recorded") == 3
    # 同值重试（与最新有效决定相同）→ 幂等返回最新记录，不新增记录 / 审计
    again = _ac(data_dir, sha, now=NOW + timedelta(seconds=3))
    assert again == third
    assert len(approvals.list_approvals(data_dir, "e1", kind="ac")) == 3
    assert _actions(data_dir).count("approval_recorded") == 3


def test_ac_same_email_reject_is_new_record(data_dir: Path) -> None:
    """同邮箱 approve 后 reject：改票追加新记录（历史不改），最新为 rejected；再 reject 幂等。"""
    sha = _seal(data_dir)
    first = _ac(data_dir, sha, now=NOW)
    flip = _ac(data_dir, sha, decision="rejected", now=NOW + timedelta(seconds=1))
    assert flip.approval_id != first.approval_id and flip.decision == "rejected"
    recs = approvals.list_approvals(data_dir, "e1", kind="ac")
    assert [r.decision for r in recs] == ["approved", "rejected"] and recs[0] == first
    assert _ac(data_dir, sha, decision="rejected", now=NOW + timedelta(seconds=2)) == flip
    assert len(approvals.list_approvals(data_dir, "e1", kind="ac")) == 2


def test_ac_other_approver_appends_and_other_ac_independent(data_dir: Path) -> None:
    """不同审批人同决定 → 追加（不复用别人的记录）；不同 AC 各自独立幂等。"""
    sha = _seal(data_dir)
    a = _ac(data_dir, sha, email="a@client.com", now=NOW)
    b = _ac(data_dir, sha, email="b@client.com", now=NOW + timedelta(seconds=1))
    assert b.approval_id != a.approval_id and b.email == "b@client.com"
    assert _ac(data_dir, sha, email="b@client.com", now=NOW + timedelta(seconds=2)) == b
    other = _ac(data_dir, sha, email="b@client.com", ac_id="AC-2", now=NOW + timedelta(seconds=3))
    assert other.subject_id == "AC-2"
    assert len(approvals.list_approvals(data_dir, "e1", kind="ac", subject_id="AC-1")) == 2
    assert len(approvals.list_approvals(data_dir, "e1", kind="ac", subject_id="AC-2")) == 1


def test_ac_old_snapshot_record_not_used_for_idempotency(data_dir: Path) -> None:
    """旧快照上的同值记录不参与当前版本幂等：发布 B 后同人同决定 → 追加 B 上的新记录。"""
    a = _seal(data_dir)
    old = _ac(data_dir, a, now=NOW)
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    b = _seal(data_dir)
    new = _ac(data_dir, b, now=NOW + timedelta(seconds=1))
    assert new.approval_id != old.approval_id and new.snapshot_sha256 == b
    assert [r.snapshot_sha256 for r in approvals.list_approvals(data_dir, "e1", kind="ac")] == [a, b]
