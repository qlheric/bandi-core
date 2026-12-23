"""v0.6 全面单测与 HTTP/CLI 集成测试：
1. D-022 / D-024 五岗位 AI 员工能力包路由 + candidate→verified→active 评测晋级门禁 + L2/L3 禁云端 + 跨模型家族回避
2. D-026 多表 JOIN EXPLAIN 计划树别名下推与内外表角色标注 + index_advisor 内表扫描推荐证据
3. D-028 隔离沙箱反事实 EXPLAIN 成本与计划切换量化对比（含 5432/55432 端口红线与 l3_acceptance=False 诚实口径）
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from v2.console import server as console_server
from v2.fde import agent_routing, counterfactual_pg, index_advisor, pg_readonly_intake, team_auth

REPO_ROOT = Path(__file__).resolve().parents[2]
FDE_CLI = REPO_ROOT / "scripts" / "fde.py"


def _http_call(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "X-Console-Token": token},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


# ---------------------------------------------------------------- 1. D-022 / D-024 五岗位路由与评测晋级


def test_agent_lifecycle_promotion_cross_family_and_data_level_guards(tmp_path: Path) -> None:
    # 1) 默认员工卡中 antigravity-candidate 是 candidate，绝不会进入生产路由
    route_rev = agent_routing.select_agent_for_role(
        tmp_path, role="independent_reviewer", data_level="L1", builder_model_family="anthropic",
    )
    assert route_rev["selected"]["agent_id"] != "antigravity-candidate"
    assert route_rev["selected"]["model_family"] != "anthropic"
    assert any(
        e["agent_id"] == "antigravity-candidate" and e["reason"] == "status_not_active:candidate"
        for e in route_rev["excluded"]
    )

    # 2) L2/L3 严禁路由到任何 cloud 模型，仅路由到 local 本地隔离员工
    route_l3_build = agent_routing.select_agent_for_role(tmp_path, role="builder", data_level="L3")
    assert route_l3_build["selected"]["deployment"] == "local"
    assert route_l3_build["selected"]["agent_id"] == "local-qwen-airgap"

    route_l3_rev = agent_routing.select_agent_for_role(
        tmp_path,
        role="independent_reviewer",
        data_level="L3",
        builder_model_family=route_l3_build["selected"]["model_family"],
    )
    assert route_l3_rev["selected"]["deployment"] == "local"
    assert route_l3_rev["selected"]["model_family"] != route_l3_build["selected"]["model_family"]

    # 3) 跨家族硬红线：即使人工 pin 同家族也必须被拒绝
    with pytest.raises(agent_routing.AgentRoutingError) as exc_same:
        agent_routing.select_agent_for_role(
            tmp_path,
            role="independent_reviewer",
            data_level="L1",
            builder_model_family="openai",
            pinned_agent_id="codex-cli",
        )
    assert exc_same.value.code == "same_family_review_forbidden"

    # 4) 云端模型禁止声明 L2/L3（D-007）
    with pytest.raises(agent_routing.AgentRoutingError) as exc_cloud:
        agent_routing.register_agent_card(
            tmp_path,
            agent_id="bad-cloud",
            display_name="非法云端L3",
            model_family="evil",
            deployment="cloud",
            max_data_level="L3",
            capabilities=["builder"],
        )
    assert exc_cloud.value.code == "cloud_data_level_forbidden"

    # 5) candidate 严禁直跳 active；必须先给 pass_rate >= 0.85 的评测记录晋级 verified，再审批 active
    with pytest.raises(agent_routing.AgentRoutingError) as exc_skip:
        agent_routing.transition_agent_status(
            tmp_path, "antigravity-candidate", target_status="active", actor="lead@local",
        )
    assert exc_skip.value.code == "invalid_transition"

    with pytest.raises(agent_routing.AgentRoutingError) as exc_low:
        agent_routing.transition_agent_status(
            tmp_path,
            "antigravity-candidate",
            target_status="verified",
            actor="lead@local",
            eval_suite_ref="tests/eval.py",
            pass_rate=0.60,
            reviewed_by="codex@local",
        )
    assert exc_low.value.code == "eval_evidence_required"

    verified = agent_routing.transition_agent_status(
        tmp_path,
        "antigravity-candidate",
        target_status="verified",
        actor="lead@local",
        eval_suite_ref="tests/unit/test_fde_v06_agent_routing_and_counterfactual.py",
        eval_artifact_sha256="a" * 64,
        pass_rate=0.95,
        reviewed_by="codex@local",
        reason="跨家族评审基准达标",
    )
    assert verified["status"] == "verified"
    assert len(verified["eval_records"]) == 1
    assert verified["eval_records"][0]["eval_artifact_sha256"] == "a" * 64

    active = agent_routing.transition_agent_status(
        tmp_path, "antigravity-candidate", target_status="active", actor="lead@local", reason="FDE Lead 审批激活",
    )
    assert active["status"] == "active"

    # 激活后可被 pin 为独立评审员（与 anthropic/openai 跨家族）
    pinned = agent_routing.select_agent_for_role(
        tmp_path,
        role="independent_reviewer",
        data_level="L1",
        builder_model_family="anthropic",
        pinned_agent_id="antigravity-candidate",
    )
    assert pinned["selected"]["agent_id"] == "antigravity-candidate"
    assert pinned["selection_mode"] == "pinned"

    # 损坏 agent-cards.json → fail-closed
    agent_routing.agent_cards_path(tmp_path).write_text("{corrupt", encoding="utf-8")
    assert agent_routing.list_agent_cards(tmp_path)["status"] == "corrupt"


def test_agent_routing_http_and_cli_integration(tmp_path: Path) -> None:
    fde_op = team_auth.create_operator(
        tmp_path, operator_id="fde-r1", email="fde@local", name="普通FDE", role="fde",
    )
    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    master = app.get_token()
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        st_l, lst = _http_call(base, "GET", "/api/fde/agents", token=fde_op["token"])
        assert st_l == 200 and len(lst["agents"]) >= 5

        # 普通 fde 禁止注册/跃迁员工卡（403）
        st_deny, err_deny = _http_call(
            base,
            "POST",
            "/api/fde/agents/antigravity-candidate/transition",
            token=fde_op["token"],
            body={"target_status": "verified", "eval_suite_ref": "x", "pass_rate": 0.9},
        )
        assert st_deny == 403 and err_deny["error"]["code"] == "forbidden"

        # 主令牌可注册并路由试算
        st_reg, reg = _http_call(
            base,
            "POST",
            "/api/fde/agents",
            token=master,
            body={
                "agent_id": "local-ops-bot",
                "display_name": "本地运维交付助手",
                "model_family": "local_ops",
                "deployment": "local",
                "max_data_level": "L3",
                "capabilities": ["ops_handover"],
                "cost_tier": "low",
            },
        )
        assert st_reg == 201 and reg["agent"]["status"] == "candidate"

        st_rt, rt = _http_call(
            base,
            "POST",
            "/api/fde/agents/route",
            token=fde_op["token"],
            body={"role": "independent_reviewer", "data_level": "L2", "builder_model_family": "local_qwen"},
        )
        assert st_rt == 200 and rt["routing"]["selected"]["agent_id"] == "local-deepseek-reviewer"
    finally:
        httpd.shutdown()
        httpd.server_close()

    # CLI 端到端冒烟
    cp = subprocess.run(
        [sys.executable, str(FDE_CLI), "--data-dir", str(tmp_path), "--json", "agent-route", "--role", "builder", "--data-level", "L3"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert cp.returncode == 0, cp.stderr
    assert json.loads(cp.stdout)["routing"]["selected"]["deployment"] == "local"


# ---------------------------------------------------------------- 2. D-026 多表 JOIN 与 D-028 反事实 EXPLAIN


def test_multitable_join_pushdown_and_counterfactual_delta() -> None:
    # 模拟真实 PostgreSQL Hash Join EXPLAIN (FORMAT JSON)：Hash Cond 挂在父节点而非叶子 Seq Scan
    baseline_explain = [
        {
            "Plan": {
                "Node Type": "Limit",
                "Total Cost": 6850.5,
                "Plans": [
                    {
                        "Node Type": "Sort",
                        "Sort Key": ["o.created_at DESC"],
                        "Total Cost": 6850.0,
                        "Plans": [
                            {
                                "Node Type": "Hash Join",
                                "Hash Cond": "(o.customer_id = c.id)",
                                "Total Cost": 6800.0,
                                "Plans": [
                                    {
                                        "Node Type": "Seq Scan",
                                        "Parent Relationship": "Outer",
                                        "Relation Name": "orders",
                                        "Alias": "o",
                                        "Plan Rows": 7500,
                                        "Filter": "(status = 'OPEN'::text)",
                                    },
                                    {
                                        "Node Type": "Hash",
                                        "Parent Relationship": "Inner",
                                        "Plans": [
                                            {
                                                "Node Type": "Index Scan",
                                                "Parent Relationship": "Outer",
                                                "Relation Name": "customers",
                                                "Alias": "c",
                                                "Index Cond": "(id = 42)",
                                                "Plan Rows": 1,
                                            }
                                        ],
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        }
    ]
    tables = {
        "customers": {"row_estimate": 10000, "columns": ["id", "region_code"], "indexes": [{"name": "pk", "columns": ["id"]}]},
        "orders": {
            "row_estimate": 150000,
            "columns": ["id", "customer_id", "status", "created_at"],
            "indexes": [{"name": "orders_pkey", "columns": ["id"]}],
        },
    }

    plan_nodes = pg_readonly_intake.parse_pg_explain_plan(baseline_explain, tables)
    orders_node = next(n for n in plan_nodes if n["table"] == "orders")
    assert orders_node["join_columns"] == ["customer_id"]
    assert orders_node["filter_columns"] == ["status"]
    assert orders_node["order_columns"] == ["created_at"]
    assert orders_node["join_strategy"] == "hash_join"
    assert orders_node["join_role"] == "outer"

    adv = index_advisor.analyze_case(
        {
            "case_id": "join-unit-1",
            "source": "counterfactual",
            "statement_type": "select",
            "sql": "SELECT o.id FROM customers c JOIN orders o ON o.customer_id = c.id WHERE c.id = <NUM> AND o.status = '<STR>' ORDER BY o.created_at DESC",
            "tables": tables,
            "plan": plan_nodes,
            "ground_truth": {"expected_action": "recommend", "expected_recommendations": []},
        }
    )
    assert adv["verdict"] == "recommended"
    rec = adv["recommendations"][0]
    assert rec["table"] == "orders"
    assert rec["columns"] == ["customer_id", "status", "created_at"]
    assert rec["evidence"]["join_strategy"] == "hash_join"

    # 反事实加索引后的 EXPLAIN（切换为 Index Scan，成本大幅下降）
    indexed_explain = [
        {
            "Plan": {
                "Node Type": "Limit",
                "Total Cost": 42.5,
                "Plans": [
                    {
                        "Node Type": "Nested Loop",
                        "Total Cost": 42.0,
                        "Plans": [
                            {
                                "Node Type": "Index Scan",
                                "Relation Name": "customers",
                                "Alias": "c",
                                "Plan Rows": 1,
                            },
                            {
                                "Node Type": "Index Scan",
                                "Relation Name": "orders",
                                "Alias": "o",
                                "Plan Rows": 5,
                            },
                        ],
                    }
                ],
            }
        }
    ]
    delta = counterfactual_pg.evaluate_counterfactual_delta(
        baseline_explain,
        indexed_explain,
        table="orders",
        columns=rec["columns"],
        query_id="join-unit-1",
    )
    assert delta["source"] == "counterfactual"
    assert delta["improved"] is True
    assert delta["plan_switched_to_index"] is True
    assert delta["cost_reduction_pct"] > 99.0
    assert delta["l3_acceptance"] is False
    assert delta["dba_reviewed"] is False

    # 端口红线阴性对照
    with pytest.raises(counterfactual_pg.CounterfactualError) as exc_port:
        counterfactual_pg.validate_counterfactual_target("127.0.0.1", 5432)
    assert exc_port.value.code == "forbidden_port"
