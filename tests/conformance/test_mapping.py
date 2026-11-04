"""V2 契约一致性测试（T0）。

口径：

* `vendor/` 里的契约是**只读真源**，本文件只验证它、不改它。
* 每个"必须被拒"的用例都是**阴性对照**（negative control）：
  如果它没被拒，说明校验链坏了 —— 阳性通过再多也证明不了什么。

本文件覆盖四组：

1. M1 `run_semantics.schema.json`：9 个正样本必须过，5 个负样本必须被拒
   （其中点名 3 个：`enum_out_of_range` / `extra_property` / `float_amount`）。
2. autoloop `$defs/event`：`examples/recipes/feedback/event.json` 必须过；
   **删掉 `id` 必须被拒**（阴性对照）。
3. V2 自带 stub：`M1Client.get_run()` 的快照必须仍然符合契约 `$defs/run`，
   否则 T2 换真 HTTP 时会拿一份"形状就不对"的假数据当基准。
4. `v2.bridge.mapping` 的状态映射表必须整体落在契约枚举内（契约改了要立刻红）。
5. 点将台 `dispatch.schema.json`：V2 三键已**收编进契约**（2026-11-04）——
   正样本必须过；坏类型 / 坏 pattern 必须被拒（否则「收编」只是写在文档里）。

跑法::

    .\\.venv\\Scripts\\python.exe -m pytest tests/conformance -q
    .\\.venv\\Scripts\\python.exe -m pytest tests/conformance -q -k autoloop
"""

from __future__ import annotations

import json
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


@pytest.mark.parametrize("path", M1_VALID_FIXTURES, ids=lambda p: p.stem)
def test_m1_valid_fixture_accepted(m1_validator: Draft202012Validator, path: Path) -> None:
    errors = list(m1_validator.iter_errors(load_json(path)))
    assert not errors, f"{path.name} 本应通过契约，却被拒：\n{format_errors(errors)}"


@pytest.mark.parametrize("path", M1_INVALID_FIXTURES, ids=lambda p: p.stem)
def test_m1_invalid_fixture_rejected(m1_validator: Draft202012Validator, path: Path) -> None:
    """负样本必须被拒。**通过 = 校验链坏了**（阳性用例再多也救不回来）。"""
    errors = list(m1_validator.iter_errors(load_json(path)))
    assert errors, f"{path.name} 本应被拒，却通过了 —— 契约校验失效（假绿）"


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
