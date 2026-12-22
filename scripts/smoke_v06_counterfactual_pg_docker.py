#!/usr/bin/env python
"""真机隔离 PG16 Docker 容器多表 JOIN 分析与反事实 EXPLAIN 对比联调脚本（v0.6 / D-026 / D-028）。

安全与诚实红线：
1. 仅使用隔离端口 `56433`（首步先验证 `5432`/`55432` 被硬拒绝 `forbidden_port`）；
2. 在独立临时 `postgres:16-alpine` 容器内创建关联表 `customers`（10k 行）与 `orders`（150k 行），
   先用只读角色 `ro_sampler` 采集真实多表 `JOIN` 的 `EXPLAIN (FORMAT JSON)`；
3. 经 `pg_readonly_intake.parse_pg_explain_plan` 与 `index_advisor.analyze_case` 自动从父节点 `Hash Join` /
   `Nested Loop` 识别 `orders` 的多表 JOIN 候选索引；
4. 仅在**临时沙箱容器内**创建该候选索引 + `ANALYZE`，再次由 `ro_sampler` 采集反事实 `EXPLAIN (FORMAT JSON)`，
   喂给 `v2.fde.counterfactual_pg.evaluate_counterfactual_delta` 量化成本降幅与 `Seq Scan → Index Scan` 切换；
5. 断言 `source == "counterfactual"`、`improved == True`、`cost_reduction_pct > 50`、`l3_acceptance is False`、
   `dba_reviewed is False`，并在 `finally` 强制销毁临时容器，零残留。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import counterfactual_pg, index_advisor, pg_readonly_intake  # noqa: E402

ISOLATED_PORT = 56433
IMAGE = "postgres:16-alpine"


def _docker_bin() -> str:
    win_docker = r"C:\Program Files\Docker\Docker\resources\bin"
    if os.name == "nt" and Path(win_docker).is_dir() and win_docker not in os.environ.get("PATH", ""):
        os.environ["PATH"] = win_docker + os.pathsep + os.environ.get("PATH", "")
    found = shutil.which("docker")
    if not found:
        raise RuntimeError("未找到 docker CLI")
    return found


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and cp.returncode != 0:
        raise RuntimeError(f"命令失败 ({cp.returncode}): {' '.join(cmd)}\nSTDOUT: {cp.stdout}\nSTDERR: {cp.stderr}")
    return cp


def _psql(docker: str, container: str, user: str, sql: str) -> str:
    cp = _run(
        [docker, "exec", container, "psql", "-U", user, "-d", "cfdemo", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-c", sql]
    )
    return cp.stdout.strip()


def main() -> int:
    # 1. 端口红线验证（5432/55432 必拒，56433 放行）
    for forbidden in (5432, 55432):
        try:
            counterfactual_pg.validate_counterfactual_target("127.0.0.1", forbidden)
            raise AssertionError(f"端口 {forbidden} 未被拦截")
        except counterfactual_pg.CounterfactualError as exc:
            assert exc.code == "forbidden_port"
    target = counterfactual_pg.validate_counterfactual_target("127.0.0.1", ISOLATED_PORT)
    assert target["sandbox_only"] is True

    docker = _docker_bin()
    container = f"bandi-v06-cf-pg-{uuid.uuid4().hex[:8]}"
    try:
        _run(
            [
                docker,
                "run",
                "-d",
                "--name",
                container,
                "-e",
                "POSTGRES_USER=pgadmin",
                "-e",
                "POSTGRES_PASSWORD=ephemeral_cf_only",
                "-e",
                "POSTGRES_DB=cfdemo",
                "-p",
                f"127.0.0.1:{ISOLATED_PORT}:5432",
                IMAGE,
            ]
        )
        deadline = time.time() + 45
        ready = False
        while time.time() < deadline:
            # 显式测 TCP 127.0.0.1，避开 postgres:16-alpine initdb 阶段的临时 unix socket 重启窗口
            cp = _run([docker, "exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "pgadmin", "-d", "cfdemo"], check=False)
            if cp.returncode == 0:
                ready = True
                break
            time.sleep(1)
        if not ready:
            raise RuntimeError("反事实 PG 容器启动超时")

        # 2. 构建两张关联表（customers 10k 行 + orders 150k 行，orders 上无 customer_id/status 索引）
        setup_sql = """
        CREATE TABLE customers (
            id BIGSERIAL PRIMARY KEY,
            region_code TEXT NOT NULL,
            tier TEXT NOT NULL
        );
        CREATE TABLE orders (
            id BIGSERIAL PRIMARY KEY,
            customer_id BIGINT NOT NULL,
            status TEXT NOT NULL,
            amount_cents INT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        INSERT INTO customers (region_code, tier)
        SELECT 'R_' || (g % 200), CASE WHEN g % 50 = 0 THEN 'VIP' ELSE 'STD' END
        FROM generate_series(1, 10000) AS g;

        INSERT INTO orders (customer_id, status, amount_cents, created_at)
        SELECT (g % 10000) + 1,
               CASE WHEN g % 20 = 0 THEN 'OPEN' ELSE 'CLOSED' END,
               (g % 5000) + 100,
               NOW() - ((g % 180) || ' days')::INTERVAL
        FROM generate_series(1, 150000) AS g;
        ANALYZE customers;
        ANALYZE orders;

        CREATE ROLE ro_sampler LOGIN PASSWORD 'ro_cf_only';
        GRANT CONNECT ON DATABASE cfdemo TO ro_sampler;
        GRANT USAGE ON SCHEMA public TO ro_sampler;
        GRANT SELECT ON TABLE customers, orders TO ro_sampler;
        """
        _psql(docker, container, "pgadmin", setup_sql)

        join_sql = (
            "SELECT o.id, o.amount_cents, c.region_code "
            "FROM customers c "
            "JOIN orders o ON o.customer_id = c.id "
            "WHERE c.region_code = 'R_42' AND o.status = 'OPEN' "
            "ORDER BY o.created_at DESC LIMIT 20"
        )
        baseline_explain = json.loads(_psql(docker, container, "ro_sampler", f"EXPLAIN (FORMAT JSON) {join_sql};"))

        tables_meta: dict[str, Any] = {
            "customers": {
                "row_estimate": 10000,
                "columns": ["id", "region_code", "tier"],
                "indexes": [{"name": "customers_pkey", "columns": ["id"]}],
            },
            "orders": {
                "row_estimate": 150000,
                "columns": ["id", "customer_id", "status", "amount_cents", "created_at"],
                "indexes": [{"name": "orders_pkey", "columns": ["id"]}],
            },
        }
        plan_nodes = pg_readonly_intake.parse_pg_explain_plan(baseline_explain, tables_meta)
        orders_nodes = [n for n in plan_nodes if n.get("table") == "orders"]
        assert orders_nodes, f"未解析到 orders 扫描节点：{plan_nodes}"
        assert "customer_id" in orders_nodes[0]["join_columns"], f"父节点 JOIN 列未下推：{orders_nodes}"

        adv = index_advisor.analyze_case(
            {
                "case_id": "cf-join-01",
                "source": "counterfactual",
                "statement_type": "select",
                "sql": pg_readonly_intake.sanitize_sql_literals(join_sql),
                "tables": tables_meta,
                "plan": plan_nodes,
                "ground_truth": {"expected_action": "recommend", "expected_recommendations": []},
            }
        )
        assert adv["verdict"] == "recommended", f"预期多表 JOIN 命中建议，实际：{adv}"
        rec = adv["recommendations"][0]
        assert rec["table"] == "orders"
        assert rec["columns"][0] == "customer_id", f"JOIN 列应排在复合索引最左：{rec}"

        # 3. 仅在临时沙箱容器内应用候选索引并重跑 EXPLAIN（绝不碰生产库）
        cols_sql = ", ".join(rec["columns"])
        _psql(docker, container, "pgadmin", f"CREATE INDEX idx_cf_orders ON orders ({cols_sql}); ANALYZE orders;")
        indexed_explain = json.loads(_psql(docker, container, "ro_sampler", f"EXPLAIN (FORMAT JSON) {join_sql};"))

        delta = counterfactual_pg.evaluate_counterfactual_delta(
            baseline_explain,
            indexed_explain,
            table=rec["table"],
            columns=rec["columns"],
            query_id="cf-join-01",
        )
        assert delta["source"] == "counterfactual"
        assert delta["improved"] is True, f"反事实未显示改善：{delta}"
        assert delta["plan_switched_to_index"] is True, f"未切换至索引扫描：{delta}"
        assert delta["cost_reduction_pct"] > 50.0, f"成本降幅偏低：{delta}"
        assert delta["l3_acceptance"] is False
        assert delta["dba_reviewed"] is False

        print(json.dumps({"status": "PASS", "isolated_port": ISOLATED_PORT, "recommendation": rec, "counterfactual_delta": delta}, ensure_ascii=False, indent=2))
        return 0
    finally:
        subprocess.run([docker, "rm", "-f", container], capture_output=True, check=False)


if __name__ == "__main__":
    raise SystemExit(main())
