"""V2 契约一致性测试（T0）。

口径：

* `vendor/` 里的契约是**只读真源**，本文件只验证它、不改它。
* 每个"必须被拒"的用例都是**阴性对照**（negative control）：
  如果它没被拒，说明校验链坏了 —— 阳性通过再多也证明不了什么。

本文件覆盖六组：

1. M1 `run_semantics.schema.json`：**valid 目录全部必须过**，
   **invalid 目录全部必须被拒**（**动态枚举** —— 不硬编码条数与期望路径）。
2. autoloop `$defs/event`：`examples/recipes/feedback/event.json` 必须过；
   **删掉 `id` 必须被拒**（阴性对照）。
3. V2 自带 stub：`M1Client.get_run()` 的快照必须仍然符合契约 `$defs/run`，
   否则 T2 换真 HTTP 时会拿一份"形状就不对"的假数据当基准。
4. `v2.bridge.mapping` 的状态映射表必须整体落在契约枚举内（契约改了要立刻红）。
5. 点将台 `dispatch.schema.json`：V2 三键已**收编进契约**（2026-11-04）——
   正样本必须过；坏类型 / 坏 pattern 必须被拒（否则「收编」只是写在文档里）。
6. **契约判据（v0.4 / TASK-044）**：链校验（纪律⑤）、转移表一致（④）、
   权限档裁决（⑥）、副作用标志（⑦）、状态转移重放（⑧）——
   每条都有一个**专门的负例 fixture**，路径必须**精确命中**。

**为什么 invalid 的期望路径是「动态枚举」**（TASK-044 的核心改动）：
契约 v0.4 把 invalid 从 9 条加到 **12 条**（新增 3 条 replay 负例），
再加 1 条 `tier_privilege_escalation` 走纪律⑥ ⇒ **硬编码 5 条**会在契约升级时
静默漂移（多一条、少一条都察觉不到）。现在改成：
**读 `vendor/m1-contract/fixtures/invalid/*.json` 全部枚举**，
期望路径从每份 fixture 的 `$comment` 里**解析**出来（那儿注释就是契约文档 §4.2 的转述）
⇒ 契约加了负例 ⇒ 断言自动跟着多一条，**不许漏检**。

跑法::

    .\\.venv\\Scripts\\python.exe -m pytest tests/conformance -q
    .\\.venv\\Scripts\\python.exe -m pytest tests/conformance -q -k autoloop
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
VENDOR = REPO_ROOT / "vendor"

M1_CONTRACT = VENDOR / "m1-contract"
M1_SCHEMA_PATH = M1_CONTRACT / "run_semantics.schema.json"
M1_VALID_FIXTURES = sorted((M1_CONTRACT / "fixtures" / "valid").glob("*.json"))
M1_INVALID_FIXTURES = sorted((M1_CONTRACT / "fixtures" / "invalid").glob("*.json"))

#: 交接件 §4.4 判据 4 点名的三个负样本 —— 丢了任何一个都说明契约被换过。
NAMED_NEGATIVE_SAMPLES = ("enum_out_of_range", "extra_property", "float_amount")

#: 从 fixture 的 `$comment` 里抠出**期望拒绝路径**（RFC 6901）。
#:
#: **为什么从注释里读**：契约文档 `CONFORMANCE.md` §4.2 的表格是权威，
#: 而每份 fixture 的 `$comment` 是那张表格的**逐条转述**。
#: 读它 ⇒ **判据跟着契约走**，不用在本文件里抄第二份表。
#:
#: **只认「路径」二字**（契约里两种措辞都出现：「期望拒绝路径 /…」、
#: 「…判红，路径 /…」）⇒ 匹配「拒绝路径」会漏掉后者。
#:
#: **路径字符集是收紧的**（只收 RFC 6901 里真会出现的字符）：
#: 否则后面的中文说明会被一起吞进路径
#: （「/step/0/effective_tier越权或写错…」⇒ 路径对不上）。
EXPECTED_PATH_RE = re.compile(r"路径\s*(/[A-Za-z0-9_~\-./]+)")

AUTOLOOP_CONTRACT = VENDOR / "autoloop-contract"
AUTOLOOP_SCHEMA_PATH = AUTOLOOP_CONTRACT / "schema.json"
AUTOLOOP_FEEDBACK_EVENT = AUTOLOOP_CONTRACT / "examples" / "recipes" / "feedback" / "event.json"


def load_json(path: Path):
    """读 JSON。点将台/autoloop 的文件可能带 BOM ⇒ 一律 `utf-8-sig`（交接件 §4.5 第一条坑）。"""
    return json.loads(path.read_text(encoding="utf-8-sig"))


def format_errors(errors) -> str:
    lines = []
    for err in errors[:10]:
        where = "/".join(str(p) for p in err.path) or "<root>"
        lines.append(f"  - /{where}: {err.message}")
    if len(errors) > 10:
        lines.append(f"  ...（共 {len(errors)} 条，已截断到前 10 条）")
    return "\n".join(lines)


@lru_cache(maxsize=None)
def def_validator(schema_path: Path, def_name: str) -> Draft202012Validator:
    """把 `$defs/<def_name>` 单独拎出来当一个 schema 用。

    autoloop 的 `schema.json` 根节点只有 `$id` + `$defs`（没有顶层 `$ref`/`type`），
    直接拿整个文档去校验等于什么都不验 —— 必须显式 ref 到要验的那个 def。
    """
    schema = load_json(schema_path)
    sub_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": f"#/$defs/{def_name}",
    }
    Draft202012Validator.check_schema(sub_schema)
    return Draft202012Validator(sub_schema)


# ─── 1. M1 run 语义契约 ──────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def m1_validator() -> Draft202012Validator:
    return Draft202012Validator(load_json(M1_SCHEMA_PATH))


def test_m1_named_negative_samples_present() -> None:
    """判据点名的 3 个负样本必须在库里 —— 缺了说明 vendor 被换/被删。"""
    present = {path.stem for path in M1_INVALID_FIXTURES}
    missing = sorted(set(NAMED_NEGATIVE_SAMPLES) - present)
    assert not missing, f"vendor 里缺判据点名的负样本：{missing}"


def test_m1_invalid_fixtures_are_not_hardcoded() -> None:
    """**动态枚举的自检**：invalid 目录里每份 fixture 都得能解析出期望拒绝路径。

    **为什么要有这条**：期望路径改成「从 `$comment` 解析」以后，
    万一哪天契约换了措辞（不再写「路径 …」），解析会**解析不出来**
    ⇒ 这条用例立刻红 ⇒ 不会退化成「没解析出来就跳过」（那等于假绿）。
    """
    unreadable: list[str] = []
    for path in M1_INVALID_FIXTURES:
        comment = load_json(path).get("$comment", "")
        if not EXPECTED_PATH_RE.search(str(comment)):
            unreadable.append(path.stem)
    assert not unreadable, (
        f"这些负样本的 $comment 里读不出期望拒绝路径：{unreadable}"
        "（契约改了措辞？—— 请同步改本文件的正则，**不许**因此跳过断言）"
    )


@pytest.mark.parametrize("path", M1_VALID_FIXTURES, ids=lambda p: p.stem)
def test_m1_valid_fixture_accepted(m1_validator: Draft202012Validator, path: Path) -> None:
    errors = list(m1_validator.iter_errors(load_json(path)))
    assert not errors, f"{path.name} 本应通过契约，却被拒：\n{format_errors(errors)}"


@pytest.mark.parametrize("path", M1_INVALID_FIXTURES, ids=lambda p: p.stem)
def test_m1_invalid_fixture_rejected(m1_validator: Draft202012Validator, path: Path) -> None:
    """负样本必须被拒。**通过 = 校验链坏了**（阳性用例再多也救不回来）。

    **判据 = 全套判据**（schema + 纪律④⑤⑥⑦⑧），不只看 schema ——
    v0.4 里有 5 条负样本的 **schema 完全合法**（`invalid_audit_chain` /
    `invalid_illegal_edge` / `invalid_replay_gap` / `invalid_unknown_no_evidence` /
    `tier_privilege_escalation`）
    ⇒ 只能靠链校验 / 权限档裁决 / 状态转移重放被拒。
    """
    from v2.bridge import contract_check

    violation = contract_check.check_document(load_json(path))
    assert violation is not None, (
        f"{path.name} 本应被拒，却通过了 —— 契约校验失效（假绿）"
    )


@pytest.mark.parametrize("path", M1_INVALID_FIXTURES, ids=lambda p: p.stem)
def test_m1_invalid_fixture_rejected_at_expected_path(path: Path) -> None:
    """**被拒还不够** —— 拒绝路径必须**精确命中**契约写死的那一条。

    这是跨语言 conformance 的核心断言（`CONFORMANCE.md` §4.2）：
    两端必须报**同一条路径**，不是「都拒了」就算过。

    期望路径从 fixture 的 `$comment` 里**解析**（动态枚举）
    ⇒ 契约加了负例，这条断言自动跟着多一条。
    """
    from v2.bridge import contract_check

    document = load_json(path)
    match = EXPECTED_PATH_RE.search(str(document.get("$comment", "")))
    assert match is not None, (
        f"{path.name} 的 $comment 里读不出期望拒绝路径"
        "（契约改了措辞？请同步改本文件的正则）"
    )
    expected = match.group(1)

    violation = contract_check.check_document(document)
    assert violation is not None, f"{path.name} 本应被拒，却通过了（假绿）"
    assert violation.path == expected, (
        f"{path.name} 的拒绝路径不对：\n"
        f"  期望：{expected}\n"
        f"  实际：{violation.path}（{violation.criterion}：{violation.reason}）"
    )


# ─── 2. autoloop event（协议 ④）─────────────────────────────────────────────


def test_autoloop_feedback_event_accepted() -> None:
    """autoloop 官方 conformance 用例：feedback 事件必须过 `$defs/event`。"""
    validator = def_validator(AUTOLOOP_SCHEMA_PATH, "event")
    errors = list(validator.iter_errors(load_json(AUTOLOOP_FEEDBACK_EVENT)))
    assert not errors, f"autoloop feedback 事件应通过 $defs/event，却被拒：\n{format_errors(errors)}"


def test_autoloop_feedback_event_missing_id_rejected() -> None:
    """阴性对照：删掉必填 `id` 必须被拒（否则上面的阳性通过毫无意义）。"""
    event = load_json(AUTOLOOP_FEEDBACK_EVENT)
    assert "id" in event, "用例本身变了：feedback/event.json 里没有 id 字段"
    del event["id"]
    errors = list(def_validator(AUTOLOOP_SCHEMA_PATH, "event").iter_errors(event))
    assert errors, "删掉 id 仍通过 —— $defs/event 的 required 失效（假绿）"


# ─── 3. V2 自带 stub 必须仍符合契约 ─────────────────────────────────────────


def test_stub_run_snapshot_conforms_to_contract() -> None:
    """stub 不是"随便返回个 dict"，它必须仍是一份合法的 `$defs/run` 快照。"""
    from v2.bridge.client import M1Client

    client = M1Client()
    assert client.is_stub, "T0 阶段 M1Client 必须是 stub"
    snapshot = client.get_run("stub-check")
    assert isinstance(snapshot, dict)
    assert snapshot["run_id"] == "stub-check"
    assert snapshot["idempotency_key"].startswith("stub-")
    errors = list(def_validator(M1_SCHEMA_PATH, "run").iter_errors(snapshot))
    assert not errors, f"stub 快照不符合契约 $defs/run：\n{format_errors(errors)}"


def test_stub_run_snapshot_conforms_to_v04_shape() -> None:
    """**v0.4 专项**：stub 快照必须带上 v0.4 新增的三个必填字段，且值合法。

    * `error` —— 无错时**整个字段为 null**（不再用 `code="none"` 哨兵）；
    * `side_effect_unknown` —— `status=created` ⇒ 必为 `false`；
    * `reservations` —— 必须是**数组**（可空，但**不能缺**）。

    **为什么单列一条**：这三条是 v0.3/v0.4 引入的**必填**字段，
    schema 校验能兜住形状，但**兜不住值对不对**
    （如 `side_effect_unknown` 写反了 ⇒ schema 照样过 ⇒ 只能靠纪律⑦ 判）。
    """
    from v2.bridge.client import M1Client

    snapshot = M1Client().get_run("stub-v04-check")
    assert snapshot["error"] is None, "v0.3 起：无错时 error 整个字段为 null"
    assert snapshot["side_effect_unknown"] is False, (
        "status=created ⇒ side_effect_unknown 必须是 false"
    )
    assert isinstance(snapshot["reservations"], list), "reservations 必须是数组"
    assert snapshot["reservations"] == [], "stub 没有预留 ⇒ 留空数组（不编条目）"


def test_stub_document_conforms_to_contract() -> None:
    """stub 的**完整文档**（`spec` + `run` + `step[]`）必须符合契约。

    **为什么单列一条**：run 快照（`$defs/run`）里**没有** `step` 数组
    ⇒ 「`step` 是数组」「`effective_tier` = `min(policy, tool)`」
    这两条**在 run 快照上无从校验** ⇒ 得有一份带 `step` 的文档才能验。
    """
    from v2.bridge import contract_check
    from v2.bridge.snapshot import stub_document

    document = stub_document("stub-doc-check")
    violation = contract_check.check_document(document)
    assert violation is None, f"stub 完整文档不符合契约：{violation}"
    assert isinstance(document["step"], list), "step 必须是数组（v0.3 起）"
    assert "idempotency_scope" not in document["step"][0], (
        "v0.3 起去重范围叫 dedupe_scope（旧名 idempotency_scope 已删）"
    )


# ─── 4. mapping 表必须落在契约枚举内 ────────────────────────────────────────


def test_mapping_tables_stay_within_contract_enums() -> None:
    from v2.bridge import mapping

    run_status = mapping.contract_enums()["run.status"]
    dispatch_status = mapping.contract_enums()["dispatch.status"]

    assert set(mapping.DISPATCH_TO_RUN_STATUS) == set(dispatch_status), (
        "DISPATCH_TO_RUN_STATUS 没覆盖契约 dispatch.status 全集（或多了不存在的状态）"
    )
    assert set(mapping.DISPATCH_TO_RUN_STATUS.values()) <= set(run_status), (
        "DISPATCH_TO_RUN_STATUS 有值不在契约 run.status 内"
    )
    assert set(mapping.RUN_TO_DISPATCH_STATUS) == set(run_status), (
        "RUN_TO_DISPATCH_STATUS 没覆盖契约 run.status 全集（或多了不存在的状态）"
    )
    assert set(mapping.RUN_TO_DISPATCH_STATUS.values()) <= set(dispatch_status), (
        "RUN_TO_DISPATCH_STATUS 有值不在契约 dispatch.status 内"
    )


def test_mapping_exposes_v04_enums() -> None:
    """**v0.4 专项**：mapping 必须把契约 v0.4 的新枚举**读出来**（不是抄在代码里）。

    * `run.audit[].type` —— v0.4 起是枚举，且**必须含 `state_transition`**；
    * `run.policy.capability_tier` / `step[].effective_tier` —— 权限档三值；
    * `run.reservations[].state` —— 预留状态四值。
    """
    from v2.bridge import mapping

    enums = mapping.contract_enums()
    assert "state_transition" in enums["run.audit.type"], (
        "v0.4 新增的 state_transition 审计类型没读到（契约被回退了？）"
    )
    assert enums["run.policy.capability_tier"] == frozenset(
        {"read", "write", "destructive"}
    )
    assert enums["step.effective_tier"] == frozenset({"read", "write", "destructive"})
    assert enums["run.reservation.state"] == frozenset(
        {"held", "settled", "released", "expired"}
    )


def test_idempotency_key_is_stable_and_not_random() -> None:
    """幂等键必须可复现：同样输入两次必须同一个键（掺随机数就永远幂等不了）。"""
    from v2.bridge.mapping import idempotency_key_for

    assert idempotency_key_for("dispatch-0001") == idempotency_key_for("dispatch-0001")
    assert idempotency_key_for("dispatch-0001", "run-abc") == "djt:run-abc"


# ─── 5. 点将台 dispatch 契约：V2 三键已收编（2026-11-04）─────────────────────

DISPATCH_SCHEMA_PATH = VENDOR / "djt-contract" / "dispatch.schema.json"

#: 一张合法派单的 frontmatter（pending ⇒ 契约要求必须有 due）
DISPATCH_SAMPLE = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "window": "2026-11-04 21:00 ~ 2026-11-05 12:00",
    "dedup_key": "run-import-20261104",
    "group_key": "import-batch",
    "m1_run_id": "run_created_003",
}


@lru_cache(maxsize=1)
def dispatch_validator() -> Draft202012Validator:
    return Draft202012Validator(load_json(DISPATCH_SCHEMA_PATH))


def test_dispatch_contract_declares_v2_extension_keys() -> None:
    """三键必须是**契约自己声明的可选字段**，不再靠 `additionalProperties` 放行。"""
    from v2.bridge.mapping import EXTENSION_KEYS

    schema = load_json(DISPATCH_SCHEMA_PATH)
    declared = set(schema["properties"])
    missing = sorted(set(EXTENSION_KEYS) - declared)
    assert not missing, f"契约未声明扩展键：{missing}（点将台契约被回退了？）"
    required = set(schema.get("required", []))
    assert set(EXTENSION_KEYS).isdisjoint(required), "三键必须是**可选**字段，不能进 required"


def test_dispatch_with_extension_keys_accepted() -> None:
    errors = list(dispatch_validator().iter_errors(dict(DISPATCH_SAMPLE)))
    assert not errors, f"带三键的派单本应合法，却被拒：\n{format_errors(errors)}"


def test_dispatch_bad_extension_key_rejected() -> None:
    """阴性对照：三键的契约约束必须真的生效（不然「收编」只是一句文档话术）。"""
    bad_type = dict(DISPATCH_SAMPLE, dedup_key=123)
    assert list(dispatch_validator().iter_errors(bad_type)), (
        "dedup_key 传整数竟通过 —— 契约的 type: string 失效"
    )

    bad_pattern = dict(DISPATCH_SAMPLE, m1_run_id="run 001")
    assert list(dispatch_validator().iter_errors(bad_pattern)), (
        "m1_run_id 含空格竟通过 —— 契约的 pattern 失效"
    )


# ─── 6. 契约判据：链 / 转移表 / 权限档 / 副作用标志 / 重放 ───────────────────


def test_audit_chain_tamper_is_detected_at_hash_path() -> None:
    """**纪律⑤（阴性对照）**：篡改一条审计条目的 `hash` ⇒ 必被拒，路径 `/run/audit/<i>/hash`。

    **为什么还要单列**：上两条动态枚举的用例已经覆盖了这条负例 ——
    但它们是「**枚举**出来的」，如果哪天契约改了这张表，这条独立断言
    还能证明「链校验真的在跑」（而不是「枚举里恰好有这条」）。
    """
    from v2.bridge import contract_check

    document = load_json(
        M1_CONTRACT / "fixtures" / "invalid" / "invalid_audit_chain.json"
    )
    violation = contract_check.check_document(document)
    assert violation is not None, "篡改 hash 的审计链竟通过了（链校验没在跑）"
    assert violation.path == "/run/audit/1/hash", violation.path
    assert violation.criterion == "chain", violation.criterion


def test_replay_rejects_illegal_edge_and_gap_and_missing_evidence() -> None:
    """**纪律⑧（阴性对照）**：三条 replay 负例必须分别命中各自写死的路径。

    | fixture | 期望路径 | 触发的判据 |
    |---|---|---|
    | `invalid_illegal_edge` | `/run/audit/2/payload` | 判据 3（边非法） |
    | `invalid_replay_gap` | `/run/audit/1/payload/from` | 判据 2（链式断裂） |
    | `invalid_unknown_no_evidence` | `/run/audit/2/payload/evidence_ref` | 判据 4（缺证据） |
    """
    from v2.bridge import contract_check

    cases = {
        "invalid_illegal_edge": "/run/audit/2/payload",
        "invalid_replay_gap": "/run/audit/1/payload/from",
        "invalid_unknown_no_evidence": "/run/audit/2/payload/evidence_ref",
    }
    for stem, expected in cases.items():
        document = load_json(M1_CONTRACT / "fixtures" / "invalid" / f"{stem}.json")
        violation = contract_check.check_document(document)
        assert violation is not None, f"{stem} 本应被拒，却通过了"
        assert violation.path == expected, (
            f"{stem} 的拒绝路径不对：期望 {expected}，实际 {violation.path}"
        )
        assert violation.criterion == "replay", (
            f"{stem} 应由 replay 判据拒绝，实际是 {violation.criterion}"
        )


def test_replay_accepts_valid_transition_sequences() -> None:
    """**纪律⑧（阳性对照）**：契约自带的两份 replay 样例必须能重放成功。

    * `step_replay.json` —— `created→running→waiting_approval→running→succeeded`；
    * `run_unknown_resolved.json` —— 离开 `outcome_unknown` **带** `evidence_ref`。

    **为什么必须做阳性对照**：只有负例的话，「把所有东西都拒了」也能全绿。
    """
    from v2.bridge import contract_check

    for stem in ("step_replay", "run_unknown_resolved"):
        document = load_json(M1_CONTRACT / "fixtures" / "valid" / f"{stem}.json")
        violation = contract_check.check_document(document)
        assert violation is None, f"{stem} 本应通过，却被拒：{violation}"


def test_state_transitions_are_readable_for_console_and_report() -> None:
    """**bridge 接入点**：状态转移留痕必须能被**读出来**（供控制台 / 日报用）。

    * 有留痕 ⇒ 读出 `from` / `to` / `actor` / `cause`（缺 `evidence_ref` 就**不带这个键**）；
    * 没有留痕 ⇒ **空列表**（**不造数**）。
    """
    from v2.bridge import contract_check

    document = load_json(M1_CONTRACT / "fixtures" / "valid" / "step_replay.json")
    transitions = contract_check.state_transitions_in(document)
    assert len(transitions) == 4, transitions
    assert transitions[0]["from"] == "created", transitions[0]
    assert transitions[0]["to"] == "running", transitions[0]
    assert transitions[0]["actor"] == "executor", transitions[0]
    assert transitions[0]["cause"], "cause 必须是非空的人话原因"
    assert "evidence_ref" not in transitions[0], (
        "没有证据时**不该**凭空多一个 evidence_ref 键"
    )

    # 没有留痕的文档 ⇒ 空列表（不造数）
    plain = load_json(M1_CONTRACT / "fixtures" / "valid" / "run_created.json")
    assert contract_check.state_transitions_in(plain) == []


def test_effective_tier_is_min_of_policy_and_tool() -> None:
    """**纪律⑥**：权限档裁决 = `min(policy.capability_tier, tool.tier)`。

    * `read` < `write` < `destructive`；
    * 越权（policy=read 而 tool=destructive 却写 destructive）⇒ 必被拒。
    """
    from v2.bridge import contract_check

    assert contract_check.min_tier("read", "destructive") == "read"
    assert contract_check.min_tier("destructive", "write") == "write"
    assert contract_check.min_tier("write", "write") == "write"

    document = load_json(
        M1_CONTRACT / "fixtures" / "invalid" / "tier_privilege_escalation.json"
    )
    violation = contract_check.check_document(document)
    assert violation is not None, "越权的 effective_tier 竟通过了"
    assert violation.path == "/step/0/effective_tier", violation.path
    assert violation.criterion == "effective_tier", violation.criterion


def test_side_effect_unknown_matches_status() -> None:
    """**纪律⑦**：`status=outcome_unknown` ⇔ `side_effect_unknown=true`。

    **阳性对照**用契约自带的 `run_outcome_unknown.json`（true / true）；
    **阴性对照**把 `side_effect_unknown` 改成 `false` ⇒ 必被拒。
    """
    from v2.bridge import contract_check

    good = load_json(
        M1_CONTRACT / "fixtures" / "valid" / "run_outcome_unknown.json"
    )
    assert contract_check.check_document(good) is None, (
        f"契约自带的 outcome_unknown 样例竟被拒：{contract_check.check_document(good)}"
    )

    bad = load_json(M1_CONTRACT / "fixtures" / "valid" / "run_outcome_unknown.json")
    bad["run"]["side_effect_unknown"] = False
    violation = contract_check.check_document(bad)
    assert violation is not None, "标志与状态不一致竟通过了（纪律⑦ 没在跑）"
    assert violation.path == "/run/side_effect_unknown", violation.path
    assert violation.criterion == "side_effect_unknown", violation.criterion


def test_embedded_transition_table_must_match_authority() -> None:
    """**纪律④**：文档内嵌的 `x-status-transitions` 必须与**权威表**逐状态逐目标相等。

    **为什么这条重要**：fixture 内嵌表只是「场景样例」，
    权威在 `vendor/m1-contract/status-transitions.json`
    ⇒ 两者漂移 ⇒ 说明有一份样例在骗人。
    """
    from v2.bridge import contract_check

    document = load_json(M1_CONTRACT / "fixtures" / "valid" / "run_created.json")
    assert contract_check.check_embedded_transitions(document) is None

    drifted = load_json(M1_CONTRACT / "fixtures" / "valid" / "run_created.json")
    drifted["x-status-transitions"]["succeeded"] = ["running"]
    violation = contract_check.check_embedded_transitions(drifted)
    assert violation is not None, "内嵌表漂移竟没被发现（纪律④ 没在跑）"
    assert violation.path == "/x-status-transitions/succeeded", violation.path


def test_contract_version_is_read_from_authority() -> None:
    """契约版本**从权威表读**，不写死（契约升版时自动跟上）。"""
    from v2.bridge import contract_check

    version = contract_check.contract_version()
    schema = load_json(M1_SCHEMA_PATH)
    assert version in schema["$defs"]["spec"]["properties"]["version"]["enum"], (
        f"权威表的版本 {version!r} 不在 schema 的版本集合里（两处漂移了）"
    )
    assert version in schema["title"], (
        f"权威表的版本 {version!r} 不在 schema.title 里（版本四处一致的纪律破了）"
    )
