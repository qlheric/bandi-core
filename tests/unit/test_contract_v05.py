"""契约 **v0.5.0** 适配的单元测试（TASK-052）。

覆盖四组：

1. **工具注解一致性**（纪律⑨ / 契约 CONFORMANCE §3.8）——
   注解四键必填、与 `tier`/`side_effect` 的映射必须一致，
   拒绝路径必须钉死在 `/run/tools/<i>/annotations`。
2. **结果摘要**（契约 §3.9）—— `payload.result` 删除、改 `result_digest`
   （64 位小写 hex）；**格式检查由 schema 的 `pattern` 负责**（不是独立纪律）。
3. **快照构造**（`v2/bridge/snapshot.py`）——
   造出来的 tool entry 必带 `annotations`，且与 `tier`/`side_effect` **互逆**；
   造出来的 audit 载荷用 `result_digest`、**不再放 `result` 自由文本**。
4. **映射表**（`V05_FIELD_MIGRATIONS`）——
   每一条都对着契约原文核过（不许写在注释里就算数）。

**为什么每条都有阴性对照**：只写阳性断言的话，
「把所有东西都拒了」也能全绿 ⇒ 必须有一条**只改一个点、必须变红**的用例。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2.bridge import contract_check, mapping, snapshot

REPO_ROOT = Path(__file__).resolve().parents[2]
M1_CONTRACT = REPO_ROOT / "vendor" / "m1-contract"
M1_SCHEMA_PATH = M1_CONTRACT / "run_semantics.schema.json"
VALID_DIR = M1_CONTRACT / "fixtures" / "valid"
INVALID_DIR = M1_CONTRACT / "fixtures" / "invalid"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _valid_doc() -> dict:
    """契约自带的合法文档（`run_created.json`）——**深拷贝**，改它不污染 fixture。"""
    return json.loads(json.dumps(load_json(VALID_DIR / "run_created.json")))


# ─── 1. 工具注解一致性（纪律⑨）─────────────────────────────────────────────


def test_tool_annotations_mismatch_is_rejected_at_annotations_path() -> None:
    """**纪律⑨（阴性对照）**：注解与 `tier`/`side_effect` 不一致 ⇒ 必被拒。

    **路径必须是 `/run/tools/0/annotations`**（**不是** `/run/tools/0/tier`）：
    事实来源是**注解**，`tier`/`side_effect` 只是被推导出来的那一端。
    """
    document = load_json(INVALID_DIR / "invalid_tool_annotations_mismatch.json")
    violation = contract_check.check_document(document)
    assert violation is not None, "注解与 tier 冲突竟通过了（纪律⑨ 没在跑）"
    assert violation.path == "/run/tools/0/annotations", violation.path
    assert violation.criterion == "tool_annotations", violation.criterion


def test_tool_annotations_mismatch_is_rejected_in_run_snapshot_form() -> None:
    """**同一份负例的 run 快照形态**也要被拒（路径前缀变 `/`，判据不变）。"""
    document = load_json(INVALID_DIR / "invalid_tool_annotations_mismatch.json")
    violation = contract_check.check_run_snapshot(document["run"])
    assert violation is not None, "run 快照形态竟通过了（纪律⑨ 没在跑）"
    assert violation.path == "/tools/0/annotations", violation.path
    assert violation.criterion == "tool_annotations", violation.criterion


def test_read_only_hint_conflicts_with_destructive_tier() -> None:
    """**只改一个点就必红**：只读注解 + `tier=write` ⇒ 判红。

    用契约的合法文档当底 ⇒ 其它判据全过 ⇒ **变红只可能是纪律⑨**。
    """
    document = _valid_doc()
    document["run"]["tools"][0]["annotations"] = {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    }
    document["run"]["tools"][0]["tier"] = "write"
    document["run"]["tools"][0]["side_effect"] = "none"
    violation = contract_check.check_document(document)
    assert violation is not None, "只读注解配 write 档竟通过了"
    assert violation.path == "/run/tools/0/annotations", violation.path
    assert violation.criterion == "tool_annotations", violation.criterion


def test_idempotent_hint_conflicts_with_non_idempotent_side_effect() -> None:
    """**副作用那一半也要判**：`idempotentHint=true` ⇒ `side_effect` 必须是 `idempotent`。"""
    document = _valid_doc()
    # 第二个工具（write_file）在契约里就是 write + idempotent ⇒ 把它改成 non_idempotent。
    document["run"]["tools"][1]["side_effect"] = "non_idempotent"
    violation = contract_check.check_document(document)
    assert violation is not None, "idempotent 注解配 non_idempotent 竟通过了"
    assert violation.path == "/run/tools/1/annotations", violation.path
    assert violation.criterion == "tool_annotations", violation.criterion


def test_destructive_hint_requires_destructive_tier() -> None:
    """**破坏性注解 ⇒ `tier` 必须是 `destructive`**（不是 read / write）。"""
    document = _valid_doc()
    document["run"]["tools"][0]["annotations"] = {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    }
    violation = contract_check.check_document(document)
    assert violation is not None, "破坏性注解配 read 档竟通过了"
    assert violation.path == "/run/tools/0/annotations", violation.path
    assert violation.criterion == "tool_annotations", violation.criterion


def test_open_world_hint_is_free_and_not_part_of_the_mapping() -> None:
    """**`openWorldHint` 不入推导链** ⇒ 自由取值（改它不该判红）。

    **为什么重要**：契约 §3.8.2 明写它是 `outcome_unknown` 的**预测变量**，
    不是权限/副作用的函数 ⇒ 校验器若把它算进去就是**多判**（双端会分叉）。
    """
    document = _valid_doc()
    for tool in document["run"]["tools"]:
        tool["annotations"]["openWorldHint"] = False
    assert contract_check.check_document(document) is None, (
        "openWorldHint 自由取值不该判红（它不入推导链）"
    )

    document = _valid_doc()
    for tool in document["run"]["tools"]:
        tool["annotations"]["openWorldHint"] = True
    assert contract_check.check_document(document) is None, (
        "openWorldHint 自由取值不该判红（它不入推导链）"
    )


def test_missing_annotations_is_rejected_by_schema() -> None:
    """**阴性对照（形状层）**：删掉 `annotations` ⇒ 必被拒（schema 管形状）。

    **注意拒绝路径**是 `/run/tools/0/annotations`（required ⇒ 字段名路径），
    而**不是** `/run/tools/0` ⇒ 与契约 §3.8.3「形状问题交给 schema」一致。
    """
    document = _valid_doc()
    del document["run"]["tools"][0]["annotations"]
    violation = contract_check.check_document(document)
    assert violation is not None, "删掉 annotations 竟通过了（schema 的 required 失效）"
    assert violation.criterion == "schema", violation.criterion
    assert violation.path == "/run/tools/0/annotations", violation.path


def test_non_boolean_hint_is_rejected_by_schema() -> None:
    """**阴性对照（形状层）**：hint 传字符串 ⇒ 必被拒，且**不重复报纪律⑨**。

    契约 §3.8.3：「形状不对 ⇒ 不重复报错，交给 schema」
    ⇒ 否则同一处问题报两遍 ⇒ 两端输出分叉。
    """
    document = _valid_doc()
    document["run"]["tools"][0]["annotations"]["readOnlyHint"] = "yes"
    violation = contract_check.check_document(document)
    assert violation is not None, "hint 传字符串竟通过了"
    assert violation.criterion == "schema", (
        f"形状问题该由 schema 报，实际是 {violation.criterion}"
    )


def test_all_valid_fixtures_have_consistent_annotations() -> None:
    """**阳性对照**：契约自带的 valid fixture **逐条**过纪律⑨。

    **为什么必须做**：只有负例的话，「把所有工具都拒了」也能全绿。
    """
    checked = 0
    for path in sorted(VALID_DIR.glob("*.json")):
        document = load_json(path)
        violation = contract_check.check_document(document)
        assert violation is None, f"{path.name} 本应通过，却被拒：{violation}"
        for index, tool in enumerate(document["run"].get("tools") or []):
            annotations = tool["annotations"]
            assert mapping.tier_for_annotations(annotations) == tool["tier"], (
                f"{path.name} 的 tools/{index} 注解推出的 tier 与声明不符"
            )
            assert (
                mapping.side_effect_for_annotations(annotations) == tool["side_effect"]
            ), f"{path.name} 的 tools/{index} 注解推出的 side_effect 与声明不符"
            checked += 1
    assert checked >= 14, f"只核了 {checked} 条工具条目（fixture 数量不对？）"


# ─── 2. 结果摘要（契约 §3.9）────────────────────────────────────────────────


def test_result_digest_format_violation_is_rejected_at_digest_path() -> None:
    """**§3.9（阴性对照）**：`result_digest` 不是 64 位小写 hex ⇒ 必被拒。

    **路径必须钉死在 `/run/audit/0/payload/result_digest`**（契约 §4.2 写死）。

    **判据是 `schema`** —— 契约 §3.9.1 明写「格式非法 ⇒ **schema `pattern` 拒**」；
    它**不是**一条独立纪律 ⇒ `CHECK_ORDER` 里**不许**有它（多判一遍 ⇒ 双端分叉）。
    """
    document = load_json(INVALID_DIR / "invalid_result_digest_format.json")
    violation = contract_check.check_document(document)
    assert violation is not None, "result_digest 格式非法竟通过了"
    assert violation.path == "/run/audit/0/payload/result_digest", violation.path
    assert violation.criterion == "schema", (
        f"result_digest 格式由 schema 的 pattern 负责，实际是 {violation.criterion}"
    )
    # 独立判据（读侧用）也必须能挑出来，且路径一致。
    direct = contract_check.check_result_digest(document)
    assert direct is not None, "独立判据也没挑出 result_digest 格式问题"
    assert direct.path == "/run/audit/0/payload/result_digest", direct.path
    assert direct.criterion == "result_digest", direct.criterion


def test_result_digest_is_not_a_separate_criterion_in_check_order() -> None:
    """**不重复判**：`result_digest` **不在 `CHECK_ORDER` 里**。

    **为什么**：契约 §3.9.1 把格式检查交给 **schema 的 `pattern`**；
    若主链再判一遍，同一处问题会报两条 ⇒ 两端（Java / Python）输出分叉。
    """
    assert "result_digest" not in contract_check.CHECK_ORDER, (
        "result_digest 被当成独立纪律接进了主链 ⇒ 会与 schema 重复报错（双端分叉）"
    )
    assert "tool_annotations" in contract_check.CHECK_ORDER, (
        "纪律⑨ 必须接进主链（CONFORMANCE §3.8.4 写死了检查顺序）"
    )


def test_free_text_result_field_is_rejected() -> None:
    """**阴性对照**：v0.5 已删 `payload.result` ⇒ 自由文本回来必须判红。

    **主链**由 schema 拒（`additionalProperties` ⇒ 报**父路径**
    `/run/audit/0/payload`，契约 §2.2.1）；
    **独立判据** `check_result_digest` 报**语义路径**
    `/run/audit/0/payload/result_digest`（结果应该用摘要表达）。
    """
    document = load_json(VALID_DIR / "run_outcome_unknown.json")
    document["run"]["audit"][0]["payload"]["result"] = "工具返回的自由文本"

    violation = contract_check.check_document(document)
    assert violation is not None, "自由文本 result 竟通过了（v0.5 删了它）"
    assert violation.criterion == "schema", violation.criterion

    direct = contract_check.check_result_digest(document)
    assert direct is not None, "独立判据没挑出自由文本 result"
    assert direct.path == "/run/audit/0/payload/result_digest", direct.path
    assert direct.criterion == "result_digest", direct.criterion


def test_missing_result_digest_is_not_a_violation() -> None:
    """**不造数**：载荷里**没有** `result_digest` **不算错**。

    契约的 `audit_payload` 没有 `required` ⇒ 不是每条审计载荷都带工具结果
    ⇒ 校验器不许因为「没带」就判红。
    """
    document = _valid_doc()
    assert contract_check.check_document(document) is None, (
        "没带 result_digest 的合法文档竟被拒了（audit_payload 没有 required）"
    )
    assert contract_check.check_result_digest(document) is None, (
        "没带 result_digest 不算错（不猜、不编）"
    )


def test_result_digest_is_64_lowercase_hex() -> None:
    """**形状**：契约自带的样例里 `result_digest` 必须是 64 位小写 hex。"""
    document = load_json(VALID_DIR / "run_outcome_unknown.json")
    digest = document["run"]["audit"][0]["payload"]["result_digest"]
    assert len(digest) == 64, digest
    assert digest == digest.lower(), digest
    assert all(char in "0123456789abcdef" for char in digest), digest


def test_result_digest_uses_args_canonical_bytes() -> None:
    """**摘要口径**：与 `args_digest` **同一套 canonical**（契约 §3.9.2）。

    **怎么证明不是另写一套**：拿契约 README §3.1 的样例 A 实跑 ——
    canonical 串与 sha256 都要**逐字节**对上 README 里写的那个值。
    """
    args = load_json(VALID_DIR / "step_full.json")["step"][0]["args"]
    assert contract_check.canonical_args_json(args) == (
        '{"nested":{"a":1,"b":2},"query":"中文参数：控制面契约",'
        '"recursive":false,"tags":["契约","v0.1"],"top_k":5}'
    ), contract_check.canonical_args_json(args)
    assert (
        contract_check.args_digest(args)
        == "d45b61e0549b63d28f2579042d2bcb2275fae91fe45b603691b7af42072986fd"
    )
    # result_digest 与 args_digest 是**同一个实现**（契约 §3.9.2 明令「不另写一套」）
    assert contract_check.result_digest(args) == contract_check.args_digest(args)


def test_args_canonical_drops_null_keys_and_sorts_by_code_point() -> None:
    """**args canonical 的两条规矩**：null 键剔除 + 键按**码位序**（不是 UTF-16 码元序）。

    **为什么单列**：纪律⑤ 的 JCS 用 UTF-16 码元序，args canonical 用码位序
    ⇒ 两套口径**别混用**（契约 README §3 末尾点名过）。
    """
    canonical = contract_check.canonical_args_json(
        {"b": 1, "a": 2, "skip": None, "keep": 0}
    )
    assert canonical == '{"a":2,"b":1,"keep":0}', canonical
    # null 值的键剔除（未传 ≠ 传 null），但数组里的 null **保留**
    assert contract_check.canonical_args_json(["x", None]) == '["x",null]'


# ─── 3. 快照构造（v0.5）─────────────────────────────────────────────────────


def test_stub_snapshot_tool_entry_carries_four_hints() -> None:
    """**快照构造**：stub 的 tool entry 必须带**四键齐全**的 `annotations`。"""
    run = snapshot.stub_run_snapshot("x")
    tools = run["tools"]
    assert tools, "stub 快照里没有工具条目"
    annotations = tools[0]["annotations"]
    assert set(annotations) == {
        "readOnlyHint",
        "destructiveHint",
        "idempotentHint",
        "openWorldHint",
    }, annotations
    assert all(isinstance(value, bool) for value in annotations.values()), annotations


def test_stub_snapshot_annotations_are_inverse_of_tier_and_side_effect() -> None:
    """**互逆性**：快照反推出的注解，正推回去必须还是原来那两项。

    **为什么重要**：反推（造数据）与正推（校验）若不是同一套规则，
    V2 就会「自己造的数据自己判红」。
    """
    run = snapshot.stub_run_snapshot("x")
    for tool in run["tools"]:
        annotations = tool["annotations"]
        assert mapping.tier_for_annotations(annotations) == tool["tier"], tool
        assert mapping.side_effect_for_annotations(annotations) == tool["side_effect"], tool


def test_stub_snapshot_audit_payload_uses_result_digest_not_free_text() -> None:
    """**快照构造**：审计载荷用 `result_digest`，**不再放 `result` 自由文本**。"""
    run = snapshot.stub_run_snapshot("x")
    audit = run["audit"]
    assert audit, "stub 快照里没有审计条目"
    payload = audit[0]["payload"]
    assert "result" not in payload, payload
    assert "result_digest" in payload, payload
    assert len(payload["result_digest"]) == 64, payload


def test_stub_snapshot_passes_all_criteria() -> None:
    """**阳性对照**：stub 快照（含新字段）必须过**全套**判据。"""
    assert contract_check.check_run_snapshot(snapshot.stub_run_snapshot("x")) is None
    assert contract_check.check_document(snapshot.stub_document("x")) is None


def test_tool_entry_rejects_inconsistent_tier_and_side_effect() -> None:
    """**不猜**：不自洽的 `tier` + `side_effect` ⇒ `ValueError`。

    `read` 必然配 `none`（正向规则里 `readOnlyHint=true` ⇒ 两者同时定）⇒
    配 `idempotent` 就不自洽 ⇒ **不许凑一个能过的注解出来**。
    """
    with pytest.raises(ValueError):
        snapshot.tool_entry("t", "read", "idempotent")
    with pytest.raises(ValueError):
        snapshot.tool_entry("t", "superuser", "none")
    with pytest.raises(ValueError):
        snapshot.tool_entry("t", "read", "no_such_effect")


def test_snapshot_side_effect_follows_tier() -> None:
    """**改了档位，副作用声明必须跟着变**（否则造出来的快照自己判自己红）。

    **证明它不是写死的**：改 `STUB_TOOL_TIER` ⇒ tool entry 的 `side_effect`
    与注解都必须跟着变。
    """
    original_tier = snapshot.STUB_TOOL_TIER
    try:
        snapshot.STUB_TOOL_TIER = "write"
        tool = snapshot.stub_run_snapshot("x")["tools"][0]
        assert tool["tier"] == "write", tool
        assert tool["side_effect"] == mapping.side_effect_for_tier("write"), tool
        assert mapping.tier_for_annotations(tool["annotations"]) == "write", tool
        assert contract_check.check_run_snapshot(snapshot.stub_run_snapshot("x")) is None
    finally:
        snapshot.STUB_TOOL_TIER = original_tier


# ─── 4. v0.5 字段映射表 ─────────────────────────────────────────────────────


def test_v05_migration_table_is_not_empty_and_wellformed() -> None:
    """映射表不许是空的；每条 = `(旧路径, 新路径, 说明)`，三段都不许为空。"""
    assert snapshot.V05_FIELD_MIGRATIONS, "v0.5 旧→新字段映射表空了？"
    for entry in snapshot.V05_FIELD_MIGRATIONS:
        assert len(entry) == 3, entry
        old, new, note = entry
        assert old and new and note, entry


def test_v05_migration_table_matches_contract_truth() -> None:
    """**每条映射都要对着契约原文核过** —— 这才是这张表的真正价值。

    | 映射 | 契约依据 |
    |---|---|
    | `tools[].annotations` 必填 | schema：`tool_entry.required` 含 `annotations` |
    | `payload.result` 已删 | schema：`audit_payload.properties` **没有** `result` |
    | `payload.result_digest` 是 64 hex | schema：`audit_payload` 里它的 `pattern` |
    | 四键必填 | schema：`tool_annotations.required` 四键 |
    """
    schema = load_json(M1_SCHEMA_PATH)
    defs = schema["$defs"]
    tool_required = set(defs["tool_entry"]["required"])
    tool_props = defs["tool_entry"]["properties"]
    audit_props = defs["audit_payload"]["properties"]
    hint_required = set(defs["tool_annotations"]["required"])

    assert "annotations" in tool_required, "契约里 tool_entry 不再要求 annotations"
    assert "annotations" in tool_props, "契约里 tool_entry 没有 annotations 属性"
    assert "result" not in audit_props, "契约里 payload.result 又回来了（v0.5 删了它）"
    assert "result_digest" in audit_props, "契约里 payload 没有 result_digest"
    assert audit_props["result_digest"]["pattern"] == "^[0-9a-f]{64}$", (
        audit_props["result_digest"]
    )
    assert hint_required == {
        "readOnlyHint",
        "destructiveHint",
        "idempotentHint",
        "openWorldHint",
    }, hint_required


def test_annotation_hints_match_contract_required_keys() -> None:
    """**映射表不许变成第二真源**：hint 键名必须与契约原文**逐字相同**。"""
    schema = load_json(M1_SCHEMA_PATH)
    contract_hints = set(schema["$defs"]["tool_annotations"]["required"])
    assert set(mapping.ANNOTATION_HINTS) == contract_hints, (
        f"映射表的 hint 键名 {sorted(mapping.ANNOTATION_HINTS)} "
        f"与契约 {sorted(contract_hints)} 不一致"
    )
    assert mapping.contract_enums()["run.tool.annotations.hints"] == contract_hints
