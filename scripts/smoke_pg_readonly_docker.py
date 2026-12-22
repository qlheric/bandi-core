#!/usr/bin/env python
"""真机隔离只读 PostgreSQL Docker 容器端到端联调脚本（v0.4-b / D-027）。

安全红线：
1. 使用隔离端口 `56432`（严禁触碰 `5432` / `55432`），并在脚本中首步实测
   `validate_readonly_pg_target("127.0.0.1", 5432/55432)` 必抛出 `forbidden_port`；
2. 仅使用临时 `postgres:16-alpine` 容器，建库建表后切到纯只读角色 `ro_sampler`
   （仅 `SELECT` 权限，任何写 SQL 在数据库侧直接被拒绝）采集真实 `EXPLAIN (FORMAT JSON)`；
3. 采样输入 `v2.fde.pg_readonly_intake.build_desensitized_intake_package` 脱敏成标准 5 文件入场包，
   经 `v2.fde.index_advisor` 验证真实索引建议与字面量零泄露，再经 `v2.fde.l3_replay` 验证
   `dba_reviewed=False`、`l3_acceptance=False` 诚实口径；
4. `finally` 强制清理临时容器与临时目录，不在宿主机留下任何残留。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import index_advisor, l3_replay, pg_readonly_intake  # noqa: E402

ISOLATED_PG_PORT = 56432
IMAGE = "postgres:16-alpine"


def _docker_bin() -> str:
    env_path = os.environ.get("PATH", "")
    win_docker = r"C:\Program Files\Docker\Docker\resources\bin"
    if os.name == "nt" and Path(win_docker).is_dir() and win_docker not in env_path:
        os.environ["PATH"] = win_docker + os.pathsep + env_path
    found = shutil.which("docker")
    if not found:
        raise RuntimeError("未找到 docker CLI")
    return found


def _run_cmd(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and cp.returncode != 0:
        raise RuntimeError(f"命令失败 ({cp.returncode}): {' '.join(cmd)}\nSTDOUT: {cp.stdout}\nSTDERR: {cp.stderr}")
    return cp


def _psql(docker: str, container: str, user: str, sql: str) -> str:
    cp = _run_cmd(
        [docker, "exec", container, "psql", "-U", user, "-d", "fdedemo", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-c", sql]
    )
    return cp.stdout.strip()


def main() -> int:
    # 1. 端口红线验证（5432/55432 必拒，56432 放行）
    for forbidden in (5432, 55432):
        try:
            pg_readonly_intake.validate_readonly_pg_target("127.0.0.1", forbidden)
            raise AssertionError(f"端口 {forbidden} 未被拦截")
        except pg_readonly_intake.PgIntakeError as exc:
            assert exc.code == "forbidden_port", f"意外错误码：{exc.code}"
    target = pg_readonly_intake.validate_readonly_pg_target("127.0.0.1", ISOLATED_PG_PORT)
    assert target["readonly_enforced"] is True

    docker = _docker_bin()
    container = f"bandi-fde-ro-pg-{uuid.uuid4().hex[:8]}"
    tmp_dir = Path(tempfile.mkdtemp(prefix="bandi-pg-intake-"))

    try:
        # 2. 启动隔离只读测试 PostgreSQL 容器（不持久化卷、不触碰 5432/55432）
        _run_cmd(
            [
                docker,
                "run",
                "-d",
                "--name",
                container,
                "-e",
                "POSTGRES_USER=pgadmin",
                "-e",
                "POSTGRES_PASSWORD=ephemeral_local_only",
                "-e",
                "POSTGRES_DB=fdedemo",
                "-p",
                f"127.0.0.1:{ISOLATED_PG_PORT}:5432",
                IMAGE,
            ]
        )

        # 等待 PostgreSQL 就绪
        deadline = time.time() + 45
        ready = False
        while time.time() < deadline:
            cp = _run_cmd([docker, "exec", container, "pg_isready", "-U", "pgadmin", "-d", "fdedemo"], check=False)
            if cp.returncode == 0:
                ready = True
                break
            time.sleep(1)
        if not ready:
            raise RuntimeError("临时 PostgreSQL 容器启动超时")

        # 3. 构造模拟客户大表（150,000 行，无二级索引）+ 纯只读角色 ro_sampler
        setup_sql = """
        CREATE TABLE customer_orders (
            id BIGSERIAL PRIMARY KEY,
            tenant_code TEXT NOT NULL,
            status TEXT NOT NULL,
            amount_cents INT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        INSERT INTO customer_orders (tenant_code, status, amount_cents, created_at)
        SELECT
            'TENANT_' || (g % 500),
            CASE WHEN g % 20 = 0 THEN 'PENDING_REVIEW' ELSE 'SETTLED' END,
            (g % 10000) + 100,
            NOW() - ((g % 365) || ' days')::INTERVAL
        FROM generate_series(1, 150000) AS g;
        ANALYZE customer_orders;

        CREATE ROLE ro_sampler LOGIN PASSWORD 'ro_local_only';
        GRANT CONNECT ON DATABASE fdedemo TO ro_sampler;
        GRANT USAGE ON SCHEMA public TO ro_sampler;
        GRANT SELECT ON TABLE customer_orders TO ro_sampler;
        """
        _psql(docker, container, "pgadmin", setup_sql)

        # 4. 负例：验证 ro_sampler 无法执行写/DDL（数据库原生只读防线）
        write_attempt = _run_cmd(
            [
                docker,
                "exec",
                container,
                "psql",
                "-U",
                "ro_sampler",
                "-d",
                "fdedemo",
                "-c",
                "DELETE FROM customer_orders WHERE id = 1;",
            ],
            check=False,
        )
        assert write_attempt.returncode != 0, "ro_sampler 竟允许 DELETE，违反只读隔离！"

        # 5. 用 ro_sampler 采集真实表行数估算、列清单、已有索引与 EXPLAIN (FORMAT JSON)
        row_est = int(
            _psql(
                docker,
                container,
                "ro_sampler",
                "SELECT GREATEST(reltuples::bigint, 1) FROM pg_class WHERE relname = 'customer_orders';",
            )
        )
        raw_select_sql = (
            "SELECT id, amount_cents FROM customer_orders "
            "WHERE tenant_code = 'SECRET_CORP_99' AND status = 'PENDING_REVIEW' "
            "ORDER BY created_at DESC LIMIT 50"
        )
        explain_raw = _psql(
            docker,
            container,
            "ro_sampler",
            f"EXPLAIN (FORMAT JSON) {raw_select_sql};",
        )
        explain_json = json.loads(explain_raw)

        # 同时放入一条带隐藏写的 CTE 负例，确认入场包与索引顾问双层拦截
        cte_write_sql = "WITH gone AS (DELETE FROM customer_orders WHERE id = 42 RETURNING id) SELECT * FROM gone"

        raw_capture: dict[str, Any] = {
            "tables": {
                "customer_orders": {
                    "row_estimate": row_est,
                    "columns": ["id", "tenant_code", "status", "amount_cents", "created_at"],
                    "indexes": [{"name": "customer_orders_pkey", "columns": ["id"]}],
                }
            },
            "queries": [
                {
                    "query_id": "pg-real-seqscan-01",
                    "statement_type": "select",
                    "sql": raw_select_sql,
                    "explain_json": explain_json,
                },
                {
                    "query_id": "pg-real-cte-write-02",
                    "statement_type": "select",
                    "sql": cte_write_sql,
                },
            ],
        }

        # 6. 生成标准 5 文件脱敏入场包
        out_dir = tmp_dir / "l3-intake-pkg"
        pkg = pg_readonly_intake.build_desensitized_intake_package(
            raw_capture,
            out_dir,
            package_id="pg-docker-smoke-01",
            source_system="isolated-pg16-readonly",
            owner="fde@local",
            window_start="2026-12-22T00:00:00Z",
            window_end="2026-12-23T00:00:00Z",
            anonymization_reviewer="fde@local",
        )

        # 7. 全链路断言：脱敏零泄露 + 真实 EXPLAIN 解析命中索引建议 + 诚实 L3 口径
        queries_text = (out_dir / "queries.jsonl").read_text(encoding="utf-8")
        assert "SECRET_CORP_99" not in queries_text, "原始客户字面量泄露！"
        assert "PENDING_REVIEW" not in queries_text, "原始状态字面量泄露！"
        assert pkg["rejected_readonly_count"] == 1
        assert pkg["dba_decision"] == "pending"
        assert pkg["dba_reviewed"] is False
        assert pkg["l3_acceptance"] is False

        # 直接用 index_advisor.analyze_case 跑脱敏后的真实 PostgreSQL EXPLAIN 节点
        q_rows = [json.loads(line) for line in queries_text.splitlines() if line.strip()]
        gt_rows = [
            json.loads(line)
            for line in (out_dir / "ground_truth.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        tables_disk = json.loads((out_dir / "tables.json").read_text(encoding="utf-8"))
        adv_sel = index_advisor.analyze_case(
            {
                **q_rows[0],
                "case_id": q_rows[0]["query_id"],
                "source": "desensitized_replay",
                "tables": tables_disk,
                "ground_truth": gt_rows[0],
            }
        )
        assert adv_sel["verdict"] == "recommended", f"预期 recommended，实际：{adv_sel}"
        assert len(adv_sel["recommendations"]) >= 1, f"未生成索引建议：{adv_sel}"
        rec_cols = adv_sel["recommendations"][0]["columns"]
        assert "tenant_code" in rec_cols or "status" in rec_cols, f"推荐列未命中谓词：{rec_cols}"

        adv_cte = index_advisor.analyze_case(
            {
                **q_rows[1],
                "case_id": q_rows[1]["query_id"],
                "source": "desensitized_replay",
                "tables": tables_disk,
                "ground_truth": gt_rows[1],
            }
        )
        assert adv_cte["verdict"] == "rejected_readonly", f"CTE 隐藏写未被拦截：{adv_cte}"

        # 校验未获独立 DBA approved 签认的入场包被 l3_replay 诚实拦截（绝不冒充通过 L3）
        try:
            l3_replay.load_replay_package(out_dir)
            raise AssertionError("pending DBA 状态的入场包不应直接通过 L3 校验")
        except l3_replay.ReplayPackageError as exc:
            assert exc.code == "invalid" and "approved" in str(exc), f"意外 L3 错误：{exc.code}: {exc}"

        report = {
            "status": "PASS",
            "isolated_port": ISOLATED_PG_PORT,
            "postgres_image": IMAGE,
            "row_estimate": row_est,
            "readonly_role_write_blocked": True,
            "secret_literal_redacted": True,
            "real_explain_recommendation": adv_sel["recommendations"][0],
            "cte_hidden_write_blocked": True,
            "l3_acceptance": pkg["l3_acceptance"],
            "dba_reviewed": pkg["dba_reviewed"],
            "l3_pending_rejected_honestly": True,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        subprocess.run([docker, "rm", "-f", container], capture_output=True, check=False)
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
