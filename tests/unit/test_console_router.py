"""控制台的**自动路由表**（TASK-060 / T20d）的测试。

## 用例清单（判据 §4.1 逐条对齐）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | 路由表**正好 5 条**（`code` / `review` / `long` / `fast` / `default`） | 判据 1 |
| 2 | 每条链路的**第一项**与任务卡一致 | 判据 1 / 2 |
| 3 | `code` 链 = Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro | 判据 1 |
| 4 | `review` 链 = **仅** Codex CLI（candidate 不进自动路由，TASK-072） | 判据 1 |
| 5 | `long` 链 = Kimi K3.1 Pro → Opus 5.5 | 判据 1 |
| 6 | `fast` 链 = DeepSeek Flash → Fable 5.2 | 判据 1 / 2 |
| 7 | `default` 链 = DeepSeek Flash（**只有一项** ⇒ 不回退） | 判据 1 |
| 8 | **回退上限**：最多 2 次、总尝试 ≤ 3 | 判据 3 |
| 9 | 链路里的执行器串**都在精选白名单里**（⇒ 第一项派得出去） | 判据 1 |
| 10 | `list_routes()` 返回**副本**（改不动常量表） | 口径 |
| 11 | `routing_payload()` 的形状（`routes` / `kinds` / 上限） | 判据 1 |
| 12 | `normalize_kind` 大小写/空白**不敏感** | 口径 |
| 13 | `next_in_chain` 给出**下一项**；末项 ⇒ 空串 | 判据 3 |
| 14 | `chain_display` 拼成**一行**（`→` 分隔） | 前端口径 |
| 15 | `route_of` 查不到 ⇒ `None`（**不猜**） | 口径 |
| 16 | 路由表**不联网**（不 import 适配器） | 口径 |

## 测试纪律

* **不真跑任何 CLI** —— 本模块**只读常量**（没有执行器）；
* **不用 mock** —— 全部直接断言**写死的常量**（写死的东西就该直接看）。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agent_adapters as agent_adapters_mod  # noqa: E402
from v2.console import registry as registry_mod  # noqa: E402
from v2.console import router as router_mod  # noqa: E402


# ══════════════════════════ 1. 路由表的基本形状 ══════════════════════════


def test_kind_menu_order_puts_default_first() -> None:
    """下拉**第一项是「自动（默认）」**（任务卡 §2 点名的顺序）。"""
    assert router_mod.KIND_MENU_ORDER[0] == "default"
    assert set(router_mod.KIND_MENU_ORDER) == set(router_mod.KINDS)


def test_routing_table_has_exactly_five_rules() -> None:
    """判据 1：路由表**正好 5 条**（不多不少）。"""
    routes = router_mod.list_routes()
    assert len(routes) == 5, routes
    kinds = [item["kind"] for item in routes]
    assert kinds == ["code", "review", "long", "fast", "default"], kinds


def test_every_route_has_kind_label_note_and_chain() -> None:
    """每条路由都要有 kind / label / note / 链��（**字段齐 ⇒ 前端画得出来**）。"""
    for route in router_mod.list_routes():
        assert route["kind"], route
        assert route["label"], route
        assert route["note"], route
        assert route["chain"], route
        assert len(route["steps"]) == len(route["chain"]), route


def test_code_chain_starts_with_opus_and_has_three_steps() -> None:
    """判据 1：`code` = Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro。"""
    assert router_mod.chain_of("code") == (
        "claude:claude-opus-5-5",
        "claude:claude-fable-5-2",
        "kimi:moonshot-cn/kimi-k3.1-pro",
    )


def test_review_chain_is_cross_family() -> None:
    """判据 1：`review` 不得与 code 同源；TASK-072 起**仅**已验证的 Codex 只读评审。"""
    assert router_mod.chain_of("review") == ("agent:codex-cli",)


def test_candidate_agent_is_not_in_any_auto_route() -> None:
    """TASK-072：candidate（Antigravity，verified=False）不得出现在任何自动路由 / 回退链。

    * 它仍留在 agenthub（可显式只读评测），只是**不自动路由**。
    * 阴性对照：把 `agent:antigravity` 加回任一条 `steps` ⇒ 本用例变红。
    """
    from v2.console import agenthub as agenthub_mod

    card = agenthub_mod.get_agent("antigravity")
    assert card is not None, "candidate 卡片不许被删出 agenthub"
    assert card["verified"] is False
    unverified = {
        f"agent:{item['id']}" for item in agenthub_mod.list_agents() if not item["verified"]
    }
    assert "agent:antigravity" in unverified
    for route in router_mod.list_routes():
        assert "agent:antigravity" not in route["chain"], route
        assert not (set(route["chain"]) & unverified), route


def test_long_chain_is_kimi_then_opus() -> None:
    """判据 1：`long` = Kimi K3.1 Pro → Opus 5.5（1M 上下文）。"""
    assert router_mod.chain_of("long") == (
        "kimi:moonshot-cn/kimi-k3.1-pro",
        "claude:claude-opus-5-5",
    )


def test_fast_chain_is_deepseek_then_fable() -> None:
    """判据 1 / 2：`fast` = DeepSeek Flash → Fable 5.2（**第一项是 deepseek-flash**）。"""
    assert router_mod.chain_of("fast") == (
        "deepseek:deepseek-flash",
        "claude:claude-fable-5-2",
    )
    assert router_mod.chain_of("fast")[0] == "deepseek:deepseek-flash"


def test_default_chain_is_deepseek_flash_only() -> None:
    """判据 1：`default` = DeepSeek Flash（**只有一项** ⇒ 没有下一项 ⇒ 不回退）。"""
    assert router_mod.chain_of("default") == ("deepseek:deepseek-flash",)


# ══════════════════════════ 2. 回退上限 ══════════════════════════


def test_fallback_limit_is_two_and_total_attempts_three() -> None:
    """判据 3：**最多回退 2 次**、总尝试 ≤ **3**（不许无限重试）。"""
    assert router_mod.MAX_FALLBACKS == 2
    assert router_mod.MAX_ATTEMPTS == 3
    assert router_mod.MAX_ATTEMPTS == router_mod.MAX_FALLBACKS + 1


# ══════════════════════════ 3. 链路命中精选白名单 ══════════════════════════


def test_every_chain_step_is_in_the_curated_whitelist() -> None:
    """**路由表里的每一项都必须派得出去**（命中精选 6 档）。

    * 否则路由链的第一项会被 `jobs.parse_executor` 拒掉（400）
      ⇒ 「自动路由」等于「自动失败」；
    * 这条是**阴性对照**：删掉白名单里任一项 ⇒ 本用例变红。
    """
    allowed = registry_mod.list_available_models()
    agent_ids = {item["id"] for item in agent_adapters_mod.list_adapters()}
    for route in router_mod.list_routes():
        for executor in route["chain"]:
            kind, _, model = str(executor).partition(":")
            if kind == "agent":
                assert model in agent_ids, (
                    f"{route['kind']} 的 {executor}：Agent 适配器不存在"
                )
                continue
            assert kind in allowed, f"{route['kind']} 的 {executor}：执行器不在白名单里"
            assert model in allowed[kind], (
                f"{route['kind']} 的 {executor}：模型不在精选白名单里"
            )


def test_first_step_of_each_chain_passes_executor_parser() -> None:
    """**每条链的第一项都过得了 `jobs.parse_executor`**（⇒ 派活得出去）。

    * 阴性对照：把路由表第一项改成白名单外的模型 ⇒ 本用例变红。
    """
    from v2.console import jobs as jobs_mod

    allowed = registry_mod.list_available_models()
    for route in router_mod.list_routes():
        first = route["chain"][0]
        kind, profile = jobs_mod.parse_executor(first, allowed_models=allowed)
        assert f"{kind}:{profile}" == first


# ══════════════════════════ 4. 读表的口径 ══════════════════════════


def test_list_routes_returns_a_copy() -> None:
    """`list_routes()` 返回**副本**（调用方改不动那张常量表）。"""
    routes = router_mod.list_routes()
    routes[0]["chain"].append("claude:被改坏了")
    routes[0]["kind"] = "被改坏了"
    fresh = router_mod.list_routes()
    assert fresh[0]["kind"] == "code"
    assert "claude:被改坏了" not in fresh[0]["chain"]


def test_routing_payload_shape() -> None:
    """判据 1：`routing_payload()` 的形状（`routes` / `kinds` / 上限）。"""
    payload = router_mod.routing_payload()
    assert set(payload) >= {"routes", "kinds", "max_attempts", "max_fallbacks"}
    assert payload["max_attempts"] == 3
    assert payload["max_fallbacks"] == 2
    assert len(payload["routes"]) == 5
    # **下拉的顺序** = 任务卡 §2 点名的「自动（默认）/ 代码 / 审查 / 长文 / 快速」
    # ⇒ 第一项是「自动（默认）」⇒ 页面首屏默认选中它。
    assert [item["kind"] for item in payload["kinds"]] == [
        "default",
        "code",
        "review",
        "long",
        "fast",
    ]
    assert all(item["label"] for item in payload["kinds"])


def test_normalize_kind_is_case_and_space_insensitive() -> None:
    """`normalize_kind` 大小写 / 首尾空白**不敏感**（` Code ` ⇒ `code`）。"""
    assert router_mod.normalize_kind(" Code ") == "code"
    assert router_mod.normalize_kind("FAST") == "fast"
    assert router_mod.normalize_kind("") == ""
    assert router_mod.normalize_kind(None) == ""


def test_next_in_chain_returns_the_following_step() -> None:
    """判据 3：`next_in_chain` 给出**下一项**。"""
    assert (
        router_mod.next_in_chain("code", "claude:claude-opus-5-5")
        == "claude:claude-fable-5-2"
    )
    assert (
        router_mod.next_in_chain("code", "claude:claude-fable-5-2")
        == "kimi:moonshot-cn/kimi-k3.1-pro"
    )


def test_next_in_chain_is_empty_at_the_end_of_the_chain() -> None:
    """判据 3：链的**末项没有下一项** ⇒ 空串（**不越界**）。"""
    assert router_mod.next_in_chain("code", "kimi:moonshot-cn/kimi-k3.1-pro") == ""
    assert router_mod.next_in_chain("default", "deepseek:deepseek-flash") == ""
    assert router_mod.next_in_chain("review", "agent:codex-cli") == ""


def test_next_in_chain_is_empty_for_unknown_input() -> None:
    """**不认识的就给空串**（**不瞎猜下一项**）。"""
    assert router_mod.next_in_chain("code", "worker:headless") == ""
    assert router_mod.next_in_chain("没有这个类型", "claude:claude-opus-5-5") == ""


def test_chain_display_joins_labels_with_arrow() -> None:
    """`chain_display` 拼成**一行**（`→` 分隔 —— 前端直接显示）。"""
    assert router_mod.chain_display("code") == "Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro"
    assert router_mod.chain_display("fast") == "DeepSeek Flash → Fable 5.2"
    assert router_mod.chain_display("没有这个类型") == ""


def test_route_of_returns_none_for_unknown_kind() -> None:
    """`route_of` 查不到 ⇒ `None`（**不猜**）。"""
    assert router_mod.route_of("code") is not None
    assert router_mod.route_of("没有这个类型") is None
    assert router_mod.chain_of("没有这个类型") == ()


def test_step_label_falls_back_to_the_raw_executor() -> None:
    """`step_label` 查不到 ⇒ 原样返回执行器串（**不编一个名字**）。"""
    assert router_mod.step_label("claude:claude-opus-5-5") == "Opus 5.5"
    assert router_mod.step_label("worker:headless") == "worker:headless"


def test_describe_returns_the_summary_of_a_kind() -> None:
    """`describe` 给出摘要（kind / label / chain / display）。"""
    summary = router_mod.describe("fast")
    assert summary["kind"] == "fast"
    assert summary["chain"][0] == "deepseek:deepseek-flash"
    assert "DeepSeek Flash" in summary["display"]
    assert router_mod.describe("没有这个类型") == {}


# ══════════════════════════ 5. 依赖口径 ══════════════════════════


def test_router_module_does_not_import_the_heavy_adapters() -> None:
    """路由表**不联网、不依赖适配器**（⇒ 读表极快、极确定）。

    * 阴性对照：把 `executors_adapters` 加进 router 的 import ⇒ 本用例变红。
    """
    source = (REPO_ROOT / "v2" / "console" / "router.py").read_text(encoding="utf-8")
    assert "executors_adapters" not in source
    assert "import requests" not in source
    assert "urllib" not in source
