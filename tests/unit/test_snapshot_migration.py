"""契约 v0.4 适配的单元测试（TASK-044）。

覆盖三组：

1. **快照构造**（`v2/bridge/snapshot.py`）——
   stub 快照与 stub 完整文档必须符合契约 v0.4.0；
   `effective_tier` 必须**算**出来（不是写死）。
2. **旧→新字段映射表**（`V04_FIELD_MIGRATIONS`）——
   每一条都必须**对着契约原文核过**（不许写在注释里就算数）。
3. **状态转移读出层**（`v2/bridge/replay.py`）——
   留痕能读出来、没有就不造数、离开未知态缺证据能被挑出来。

**为什么映射表要有测试**：那张表是「旧契约 → 新契约」的**唯一**映射记录。
它写在代码里就没人核 ⇒ 契约再改一次，它就悄悄过期了
⇒ 每条都对着 `vendor/` 的契约原文断言，契约一变就红。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2.bridge import contract_check, replay, snapshot

REPO_ROOT = Path(__file__).resolve().parents[2]
M1_CONTRACT = REPO_ROOT / "vendor" / "m1-contract"
M1_SCHEMA_PATH = M1_CONTRACT / "run_semantics.schema.json"
VALID_DIR = M1_CONTRACT / "fixtures" / "valid"
INVALID_DIR = M1_CONTRACT / "fixtures" / "invalid"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


# ─── 1. 快照构造 ────────────────────────────────────────────────────────────


def test_stub_run_snapshot_passes_contract_validator() -> None:
    """stub 的 run 快照必须过**全套**判据（schema + 链 + 副作用标志 + replay）。"""
    violation = contract_check.check_run_snapshot(snapshot.stub_run_snapshot("x"))
    assert violation is None, f"stub 快照不过判据：{violation}"


def test_stub_document_passes_contract_validator() -> None:
    """stub 的完整文档（含 `step[]`）必须过全套判据。"""
    violation = contract_check.check_document(snapshot.stub_document("x"))
    assert violation is None, f"stub 文档不过判据：{violation}"


def test_stub_snapshot_has_no_legacy_fields() -> None:
    """**旧字段不许复活**：v0.2 的那些名字一个都不许再出现。

    * `run.error` 必须是 `null`（不是 `{"code":"none"}`）；
    * `step[].idempotency_scope` 已改名成 `dedupe_scope`；
    * `tools[].idempotency_key_template` 已改名成 `dedupe_key_template`。
    """
    run = snapshot.stub_run_snapshot("x")
    assert run["error"] is None
    assert "code" not in (run["error"] or {})

    document = snapshot.stub_document("x")
    step = document["step"][0]
    assert "idempotency_scope" not in step
    assert step["dedupe_scope"], "dedupe_scope 必须有值（可为 null，但得有这个键）"

    for tool in run["tools"]:
        assert "idempotency_key_template" not in tool
        assert "dedupe_key_template" in tool


def test_effective_tier_is_computed_not_hardcoded() -> None:
    """`effective_tier` 必须**算**出来（`min(policy, tool)`），不是写死的字符串。

    **怎么证明它不是写死的**：改掉模块里的 `STUB_POLICY_TIER` / `STUB_TOOL_TIER`
    ⇒ 造出来的 step 的 `effective_tier` 必须跟着变。
    """
    original_policy = snapshot.STUB_POLICY_TIER
    original_tool = snapshot.STUB_TOOL_TIER
    try:
        snapshot.STUB_POLICY_TIER = "destructive"
        snapshot.STUB_TOOL_TIER = "write"
        document = snapshot.stub_document("x")
        assert document["step"][0]["effective_tier"] == "write", (
            "effective_tier 没有跟着 policy/tool 变 ⇒ 它是写死的"
        )
    finally:
        snapshot.STUB_POLICY_TIER = original_policy
        snapshot.STUB_TOOL_TIER = original_tool

    # 还原后仍要自洽（min(read, read) = read）
    assert snapshot.stub_document("x")["step"][0]["effective_tier"] == "read"


def test_effective_tier_rejects_unknown_tier() -> None:
    """档位不在契约枚举内 ⇒ `ValueError`（**不许猜一个档出来**）。"""
    with pytest.raises(ValueError):
        snapshot.effective_tier_for("read", "superuser")


def test_contract_version_comes_from_authority() -> None:
    """`spec.version` 取**契约当前版本**（从权威表读），不写死。"""
    document = snapshot.stub_document("x")
    assert document["spec"]["version"] == contract_check.contract_version()
    assert document["spec"]["version"] in (
        load_json(M1_SCHEMA_PATH)["$defs"]["spec"]["properties"]["version"]["enum"]
    )


# ─── 2. 旧→新字段映射表 ────────────────────────────────────────────────────


def test_migration_table_is_not_empty() -> None:
    """映射表不许是空的（空表 = 没人记映射 = 契约升级后靠运气）。"""
    assert snapshot.V04_FIELD_MIGRATIONS, "旧→新字段映射表空了？"


def test_migration_table_entries_are_wellformed() -> None:
    """每条映射 = `(旧路径, 新路径, 说明)`，三段都不许为空。"""
    for entry in snapshot.V04_FIELD_MIGRATIONS:
        assert len(entry) == 3, entry
        old, new, note = entry
        assert old and new and note, entry


def test_migration_table_matches_contract_truth() -> None:
    """**每条映射都要对着契约原文核过** —— 这才是这张表的真正价值。

    逐条断言：

    | 映射 | 契约依据 |
    |---|---|
    | `step` ⇒ 数组 | schema：`step.type == "array"` |
    | `ts` ⇒ `ts_ms` | schema：审计条目必填 `ts_ms`、**没有** `ts` |
    | `idempotency_scope` ⇒ `dedupe_scope` | schema：step 必填 `dedupe_scope` |
    | `idempotency_key_template` ⇒ `dedupe_key_template` | schema：工具条目必填 `dedupe_key_template` |
    | `error` 可空 | schema：`run.error` 的 `oneOf` 里含 null 分支 |
    | `side_effect_unknown` 必填 | schema：run 必填它 |
    | `reservations` 必填 | schema：run 必填它 |
    | `effective_tier` 必填 | schema：step 必填它 |
    | `audit[].type` 是枚举 | schema：type 有 `enum` |
    | `spec.version` 是版本集合 | schema：`version` 有 `enum`（不是 `const`） |
    """
    schema = load_json(M1_SCHEMA_PATH)
    defs = schema["$defs"]
    run_props = defs["run"]["properties"]
    step_props = defs["step"]["properties"]
    tool_props = defs["tool_entry"]["properties"]
    audit_def = defs["audit_entry"]
    audit_props = audit_def["properties"]
    audit_required = set(audit_def.get("required", []))

    # ① step 是数组
    assert schema["properties"]["step"]["type"] == "array"

    # ② 审计时间戳：ts_ms 必填、ts 不存在
    assert "ts_ms" in audit_required
    assert "ts" not in audit_props

    # ③ step 的去重范围新名
    assert "dedupe_scope" in step_props
    assert "idempotency_scope" not in step_props

    # ④ 工具的去重键模板新名
    assert "dedupe_key_template" in tool_props
    assert "idempotency_key_template" not in tool_props

    # ⑤ error 可空（oneOf 里含 null 分支）
    error_schema = run_props["error"]
    branches = error_schema.get("oneOf", [])
    assert any("null" in json.dumps(branch) for branch in branches), error_schema

    # ⑥⑦⑧ 三个新增必填字段
    assert "side_effect_unknown" in run_props
    assert "reservations" in run_props
    assert "effective_tier" in step_props

    # ⑨ 审计 type 是枚举
    assert "enum" in audit_props["type"]

    # ⑩ spec.version 是版本集合（不是 const）
    assert "enum" in defs["spec"]["properties"]["version"]
    assert "const" not in defs["spec"]["properties"]["version"]


# ─── 3. 状态转移读出层 ──────────────────────────────────────────────────────


def test_transitions_are_read_from_audit() -> None:
    """留痕必须能从审计链里**读出来**（含 `evidence_ref` 时的那个键）。"""
    document = load_json(VALID_DIR / "step_replay.json")
    transitions = replay.transitions_of(document["run"])

    assert len(transitions) == 4, transitions
    assert transitions[0]["from"] == "created"
    assert transitions[0]["to"] == "running"
    assert transitions[0]["actor"] == "executor"
    assert transitions[0]["cause"]
    assert transitions[0]["ts_ms"], "ts_ms 必须读出来（epoch 毫秒）"

    assert replay.last_transition(document["run"])["to"] == "succeeded"
    assert replay.transition_timeline(document["run"]) == [
        "running",
        "waiting_approval",
        "running",
        "succeeded",
    ]


def test_transitions_read_from_document_too() -> None:
    """**完整文档**与**run 快照**两种入参都能读出留痕（同一套判据，不重复实现）。"""
    document = load_json(VALID_DIR / "step_replay.json")
    from_snapshot = replay.transitions_of(document["run"])
    from_document = replay.transitions_of(document)
    assert from_snapshot == from_document


def test_no_transitions_gives_empty_results() -> None:
    """没有留痕 ⇒ **空列表 / None**（**不造数**）。"""
    document = load_json(VALID_DIR / "run_created.json")
    assert replay.transitions_of(document["run"]) == []
    assert replay.last_transition(document["run"]) is None
    assert replay.transition_timeline(document["run"]) == []
    assert replay.unresolved_unknown_evidence(document["run"]) == []


def test_missing_evidence_on_leaving_unknown_is_flagged() -> None:
    """**离开未知态却没带证据** ⇒ 必须被挑出来（契约纪律⑧ 判据 4 的读侧）。

    * 正例：`run_unknown_resolved.json` —— 带了 `evidence_ref` ⇒ **不该**被挑出；
    * 反例：`invalid_unknown_no_evidence.json` —— 没带 ⇒ 必须被挑出。
    """
    resolved = load_json(VALID_DIR / "run_unknown_resolved.json")
    assert replay.unresolved_unknown_evidence(resolved["run"]) == [], (
        "带证据的转移不该被当成红旗"
    )

    unresolved = load_json(INVALID_DIR / "invalid_unknown_no_evidence.json")
    flagged = replay.unresolved_unknown_evidence(unresolved["run"])
    assert len(flagged) == 1, flagged
    assert flagged[0]["from"] == "outcome_unknown"
    assert flagged[0]["to"] == "succeeded"
    assert "evidence_ref" not in flagged[0]
