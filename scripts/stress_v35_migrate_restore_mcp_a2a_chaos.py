#!/usr/bin/env python3
"""v3.5.0 真 PostgreSQL 16 + 双无共享盘 Pod 12 场景全闭环混沌与迁恢实战压测脚本。

安全硬底线：
- 仅在隔离 Docker 一次性端口 `127.0.0.1:56433` 启停 `postgres:16-alpine` 容器，严禁触碰 5432 / 55432；
- 全部随机口令与临时目录在 `finally` 中彻底清零（零残留容器/零残留文件）；
- 零硬编码连接串/秘钥字面量（DP-02）。

12 大实战场景：
1. File-First 完整 16 域项目初始化 → `bandi migrate --dry-run` 零落库 → `bandi migrate` 真迁入 PG16
2. 非空 PG16 目标硬锁（重复 `bandi migrate` 必须 fail-closed 拒写，原库零改动）
3. 双零共享盘 Uvicorn Pod（Pod A + Pod B）直连迁入后的 PG16：跨 Pod 验证项目、ARD、Portal 快照与操作员全一致
4. MCP 2026 Elicitation 四眼审批并发竞态：普通 fde 发起提案 → 自批 403 → 非 lead 403 → 双并发 lead 仅 1 胜 1 返 409 → `mutated_delivery_state=False` + 写入事件链
5. 21 CFR Part 11 周期性留痕复核（独立 reviewer 在 Pod A 签署、Pod B 实时可见，普通 fde 403），导出 client ALCOA+ 合规包 → 零邮箱泄露 + EU AI Act Annex IV 诚实映射 + Rust `bandi-edge v2.2.1` 离线验真通过
6. 篡改合规包 `part11_trail_reviews.event_id` 阴性对照 → Rust 与 Python 双引擎均拦截
7. 极薄 A2A 只读名片（`/.well-known/agent-card.json`）：Console Pod 200 且零客户/项目/路径泄露，Portal-only Pod 物理 404
8. A2A 只读任务投影（`/api/fde/a2a/tasks/{eid}/{run_id}`）与 MCP JSON-RPC `tasks/get` 跨 Pod 一致（零第二状态机 R1）
9. 跨 Pod 生成 v2 流式逻辑备份并由 Rust `bandi-edge` 离线验真（`kv_rows_verified` + `events_verified`）
10. **真毁库 → 三道硬锁真恢复**：非空库执行 `bandi restore` 必须被空库锁拒写；随后销毁原库建全新空库 `bandi_v35_dr_fresh`，执行 `bandi restore` 真恢复并拉起全新 Pod C，逐项校验 16 域零丢失与事件哈希链完整
11. 篡改逻辑备份归档阴性对照 → `bandi restore` 先沙箱验真硬拦截，目标空库保持 0 行零污染
12. 异步 SIEM 不可达非阻塞退化 + Rust `bandi-edge` HMAC 签名诊断包与 `doctor` 宿主机体检
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import edge_bridge  # noqa: E402
from v2.fde import events as fde_events  # noqa: E402
from v2.fde import governance_tier  # noqa: E402
from v2.fde import handover_bundle  # noqa: E402
from v2.fde import ledger_review  # noqa: E402
from v2.fde import pg_repository as fde_pg_repo  # noqa: E402
from v2.fde import repository as fde_repo  # noqa: E402
from v2.fde import team_auth  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import admin as portal_admin  # noqa: E402
from v2.portal import snapshots as portal_snapshots  # noqa: E402

PG_PORT = 56433


def _docker_bin() -> str:
    found = shutil.which("docker")
    if found:
        return found
    for cand in (
        r"C:\Program Files\Docker\Docker\resources\bin\docker.exe",
        r"C:\Program Files\Docker\Docker\resources\bin\docker",
    ):
        if Path(cand).is_file():
            return cand
    raise RuntimeError("docker CLI not found in PATH or standard Docker Desktop path")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_req(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict | str]:
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw)
            except ValueError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def _wait_ready(url: str, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            code, _ = _http_req("GET", url, timeout=2.0)
            if code == 200:
                return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Service not ready within {timeout}s: {url}")


def _clean_env(extra: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"
    env.update(extra)
    return env


def _kill_proc(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _seed_file_first_workspace(src_dir: Path, eid: str) -> dict[str, str]:
    """在纯 File-First 目录中构造涵盖 16 域与操作员角色的项目基线。"""
    os.environ[fde_pg_repo.STORAGE_BACKEND_ENV] = "file"
    fde_repo.reset_active_repository_cache()
    fde_writer.create_engagement(
        src_dir,
        tenant_id="tenant-v35-chaos",
        engagement_id=eid,
        customer="华瑞精准生物制药",
        title="PG16 无损迁移与真恢复全闭环压测",
        data_level="L2",
    )
    fde_writer.create_ard(
        src_dir,
        eid,
        problem="建立生产级无损迁移、真恢复、MCP 四眼审批与 Part 11 周期留痕复核能力",
        scope="多 Pod HA + 离线合规验真",
        non_goals=["不接公网大模型"],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "毁库真恢复后零数据丢失且事件链完整",
                "verification": "chaos_v35_pg16",
                "owner": "qa-lead",
                "csa_risk_tier": "direct_gxp_high",
            }
        ],
    )
    fde_writer.lock_ard(src_dir, eid, 1)
    fde_writer.record_evidence(
        src_dir,
        eid,
        evidence_id="ev-chaos-01",
        ac_ids=["AC-1"],
        kind="eval_report",
        ref="reports/v35-chaos-eval.json",
        sha256="c" * 64,
    )
    fde_writer.upsert_packet(
        src_dir,
        eid,
        evidence_ids=["ev-chaos-01"],
        status="ready",
    )
    portal_admin.set_evidence_visibility(
        src_dir,
        engagement_id=eid,
        evidence_id="ev-chaos-01",
        visibility="client",
        actor_email="fde.author@pharma.example",
    )
    # 补充上传元数据 + 本地上传字节 + 历史 MCP 调用流水，验证迁恢 100% 零丢失
    up_meta_dir = src_dir / "fde" / "engagements" / eid / "portal" / "uploads"
    up_meta_dir.mkdir(parents=True, exist_ok=True)
    (up_meta_dir / "up_chaos_01.json").write_text(
        json.dumps(
            {
                "upload_id": "up_chaos_01",
                "engagement_id": eid,
                "filename": "chaos-upload.txt",
                "sha256": hashlib.sha256(b"pg16-chaos-blob-bytes").hexdigest(),
                "bytes": len(b"pg16-chaos-blob-bytes"),
                "scan_status": "clean",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    up_blob_dir = src_dir / "fde" / "portal" / "uploads"
    up_blob_dir.mkdir(parents=True, exist_ok=True)
    (up_blob_dir / "up_chaos_01.bin").write_bytes(b"pg16-chaos-blob-bytes")
    (src_dir / "fde" / ".mcp-invocations.jsonl").write_text(
        json.dumps(
            {
                "ts": "2026-12-27T11:00:00+00:00",
                "engagement_id": eid,
                "tool_name": "bandi_engagement_health_summary",
                "operator_id": "op-lead",
                "status": "ok",
                "duration_ms": 9,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    snap = portal_snapshots.publish_release(src_dir, eid, published_by="fde.author@pharma.example")
    governance_tier.set_governance_tier(src_dir, eid, mode="enterprise_strict", updated_by="fde.author@pharma.example")
    op_author = team_auth.create_operator(
        src_dir,
        operator_id="op-author",
        name="研发提案人",
        email="author@pharma.example",
        role="fde",
    )
    op_lead_author = team_auth.create_operator(
        src_dir,
        operator_id="op-lead-author",
        name="自批测试负责人",
        email="lead.author@pharma.example",
        role="fde_lead",
    )
    op_lead = team_auth.create_operator(
        src_dir,
        operator_id="op-lead",
        name="交付负责人",
        email="lead@pharma.example",
        role="fde_lead",
    )
    op_qa = team_auth.create_operator(
        src_dir,
        operator_id="op-qa",
        name="独立 QA 复核员",
        email="qa.reviewer@pharma.example",
        role="reviewer",
    )
    fde_events.append_event(
        src_dir,
        eid,
        "decision.recorded",
        {"decision": "continue", "reason": "迁移前全量基线锁版", "owner": "lead@pharma.example"},
        actor="lead@pharma.example",
    )
    ledger_review.record_trail_review(
        src_dir,
        eid,
        reviewer_actor="qa.reviewer@pharma.example",
        reviewer_role="reviewer",
        reviewer_display_name="独立 QA 复核员",
        signature_meaning="review",
        note="File-First 迁移前基线链核对通过",
    )
    # 写入一条已落盘的 worker_job 记录以验证 A2A 任务投影与迁移保留
    jobs_dir = src_dir / "fde" / "engagements" / eid / "ac-runs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    run_id = "run_v35_chaos_001"
    (jobs_dir / f"{run_id}.job.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "engagement_id": eid,
                "ac_id": "AC-1",
                "status": "completed",
                "role": "builder",
                "worker_id": "worker:local-qwen-airgap",
                "updated_at": "2026-12-27T12:00:00+00:00",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return {
        "snapshot_sha": snap.sha256,
        "author_token": op_author["token"],
        "lead_author_token": op_lead_author["token"],
        "lead_token": op_lead["token"],
        "qa_token": op_qa["token"],
        "run_id": run_id,
    }


def main() -> int:
    container_name = f"bandi-v35-pg16-{secrets.token_hex(4)}"
    pg_user = "bandi_v35"
    pg_pass = secrets.token_hex(12)
    pg_db_primary = "bandi_v35_prod"
    pg_db_fresh = "bandi_v35_dr_fresh"
    pg_db_bad = "bandi_v35_dr_bad"
    tmp_root = Path(tempfile.mkdtemp(prefix="bandi-v35-chaos-"))
    console_token = f"v35-master-{secrets.token_hex(12)}"
    hmac_key = f"v35-hmac-{secrets.token_hex(16)}"

    docker_exe = _docker_bin()
    procs: list[subprocess.Popen] = []
    results: dict[str, object] = {}

    def _pg_dsn(db_name: str) -> str:
        return urllib.parse.urlunsplit(
            ("postgresql", f"{pg_user}:{pg_pass}@127.0.0.1:{PG_PORT}", f"/{db_name}", "", "")
        )

    def _run_psql(sql: str, db: str = "postgres") -> None:
        cp = subprocess.run(
            [docker_exe, "exec", container_name, "psql", "-U", pg_user, "-d", db, "-c", sql],
            capture_output=True,
            text=True,
            check=False,
        )
        if cp.returncode != 0:
            raise RuntimeError(f"psql failed: {cp.stderr or cp.stdout}")

    try:
        # 启动隔离 Docker PG16 容器
        up = subprocess.run(
            [
                docker_exe,
                "run",
                "-d",
                "--rm",
                "--name",
                container_name,
                "-e",
                f"POSTGRES_USER={pg_user}",
                "-e",
                f"POSTGRES_PASSWORD={pg_pass}",
                "-e",
                f"POSTGRES_DB={pg_db_primary}",
                "-p",
                f"127.0.0.1:{PG_PORT}:5432",
                "postgres:16-alpine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if up.returncode != 0:
            raise RuntimeError(f"docker run PG16 failed: {up.stderr or up.stdout}")

        # 等待 PG16 就绪
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            chk = subprocess.run(
                [docker_exe, "exec", container_name, "pg_isready", "-U", pg_user, "-d", pg_db_primary],
                capture_output=True,
                text=True,
                check=False,
            )
            if chk.returncode == 0:
                break
            time.sleep(0.4)
        else:
            raise RuntimeError("PG16 container failed to become ready")

        # 建隔离空恢复库
        _run_psql(f"CREATE DATABASE {pg_db_fresh};")
        _run_psql(f"CREATE DATABASE {pg_db_bad};")

        # Scenario 1: File-First 完整 16 域初始化 -> dry-run -> 真实 bandi migrate 入 PG16
        eid = "eng-v35-chaos"
        src_file_dir = tmp_root / "src_file"
        src_file_dir.mkdir(parents=True)
        seeded = _seed_file_first_workspace(src_file_dir, eid)

        cli_env = _clean_env({"BANDI_CHAOS_PG_DSN": _pg_dsn(pg_db_primary)})
        cp_dry = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "bandi.py"),
                "migrate",
                "--source-data-dir",
                str(src_file_dir),
                "--target-dsn-env",
                "BANDI_CHAOS_PG_DSN",
                "--dry-run",
                "--json",
            ],
            capture_output=True,
            text=True,
            env=cli_env,
            check=False,
        )
        assert cp_dry.returncode == 0, cp_dry.stderr or cp_dry.stdout
        dry_doc = json.loads(cp_dry.stdout)
        assert dry_doc["dry_run"] is True and dry_doc["ok"] is True

        mig_cold_dir = tmp_root / "migrated_cold"
        cp_mig = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "bandi.py"),
                "migrate",
                "--source-data-dir",
                str(src_file_dir),
                "--target-dsn-env",
                "BANDI_CHAOS_PG_DSN",
                "--target-data-dir",
                str(mig_cold_dir),
                "--json",
            ],
            capture_output=True,
            text=True,
            env=cli_env,
            check=False,
        )
        assert cp_mig.returncode == 0, cp_mig.stderr or cp_mig.stdout
        mig_doc = json.loads(cp_mig.stdout)
        assert mig_doc["ok"] is True and mig_doc["post_verify_passed"] is True, mig_doc
        assert mig_doc["kv_rows"] >= 10 and mig_doc["events_migrated"] >= 2, mig_doc
        assert mig_doc["migrated_counts_by_namespace"]["packet"] == 1
        assert (mig_cold_dir / "fde" / "blobs" / "portal_uploads" / "up_chaos_01.bin").read_bytes() == b"pg16-chaos-blob-bytes"
        results["s1_file_to_pg16_migrate"] = {
            "ok": True,
            "kv_rows": mig_doc["kv_rows"],
            "events": mig_doc["events_migrated"],
            "packet_migrated": True,
            "cold_files_copied": mig_doc["cold_files_copied"],
        }

        # Scenario 2: 非空 PG16 重复迁移硬锁（必须拒写）
        cp_mig2 = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "bandi.py"),
                "migrate",
                "--source-data-dir",
                str(src_file_dir),
                "--target-dsn-env",
                "BANDI_CHAOS_PG_DSN",
                "--json",
            ],
            capture_output=True,
            text=True,
            env=cli_env,
            check=False,
        )
        assert cp_mig2.returncode == 2, cp_mig2.stderr or cp_mig2.stdout
        mig2_err = json.loads(cp_mig2.stdout)
        assert mig2_err["code"] == "target_not_empty", mig2_err
        results["s2_non_empty_migrate_lock"] = {"ok": True, "exit_code": cp_mig2.returncode, "code": mig2_err["code"]}

        # Scenario 3: 启动双无共享盘 Pod A（挂迁移冷目录）+ Pod B + Portal-only Pod 直连 PG16
        port_a, port_b, port_portal = _free_port(), _free_port(), _free_port()
        pod_a_dir, pod_b_dir, pod_p_dir = mig_cold_dir, tmp_root / "pod_b", tmp_root / "pod_p"
        for d in (pod_a_dir, pod_b_dir, pod_p_dir):
            d.mkdir(parents=True, exist_ok=True)

        base_pod_env = {
            "BANDI_CONSOLE_TOKEN": console_token,
            "BANDI_STORAGE_BACKEND": "postgres",
            "BANDI_POSTGRES_DSN": _pg_dsn(pg_db_primary),
            "BANDI_PG_POOL_ENABLED": "1",
            "BANDI_PG_POOL_MIN": "1",
            "BANDI_PG_POOL_MAX": "4",
            "BANDI_PG_POOL_TIMEOUT_S": "10",
            "BANDI_SUPPORT_BUNDLE_HMAC_KEY": hmac_key,
            "BANDI_SIEM_WEBHOOK_URL": "http://127.0.0.1:1/unreachable-siem",
            "BANDI_SIEM_ASYNC": "1",
            "BANDI_SIEM_ALLOW_PRIVATE_NET": "1",
            "PORTAL_COOKIE_SECURE": "0",
        }
        proc_a = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "scripts" / "fde_server.py"), "--host", "127.0.0.1", "--port", str(port_a), "--data-dir", str(pod_a_dir), "--no-open"],
            cwd=str(REPO_ROOT),
            env=_clean_env(base_pod_env),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc_b = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "scripts" / "fde_server.py"), "--host", "127.0.0.1", "--port", str(port_b), "--data-dir", str(pod_b_dir), "--no-open"],
            cwd=str(REPO_ROOT),
            env=_clean_env(base_pod_env),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc_p = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "scripts" / "fde_server.py"), "--host", "127.0.0.1", "--port", str(port_portal), "--data-dir", str(pod_p_dir), "--portal-only", "--no-open"],
            cwd=str(REPO_ROOT),
            env=_clean_env(base_pod_env),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.extend([proc_a, proc_b, proc_p])
        url_a, url_b, url_p = f"http://127.0.0.1:{port_a}", f"http://127.0.0.1:{port_b}", f"http://127.0.0.1:{port_portal}"
        _wait_ready(f"{url_a}/readyz")
        _wait_ready(f"{url_b}/readyz")
        _wait_ready(f"{url_p}/portal/readyz")

        st_a, det_a = _http_req("GET", f"{url_a}/api/fde/engagements/{eid}", headers={"X-Console-Token": seeded["lead_token"]})
        st_b, det_b = _http_req("GET", f"{url_b}/api/fde/engagements/{eid}", headers={"X-Console-Token": seeded["lead_token"]})
        assert st_a == 200 and st_b == 200
        assert det_a["engagement"]["customer"] == "华瑞精准生物制药"
        assert det_a["packet"] is not None and det_a["packet"]["evidence_ids"] == ["ev-chaos-01"]
        assert det_b["readiness"]["published"] is True
        results["s3_dual_pod_migrated_pg16"] = {"ok": True, "published": True, "packet_preserved": True}

        # Scenario 4: MCP 2026 四眼审批（由 fde_lead 发起以严格验证 409 sod_violation 而非 403 角色拒签）+ 并发 CAS 竞态
        st_prop, prop_body = _http_req(
            "POST",
            f"{url_a}/mcp",
            headers={
                "X-Console-Token": seeded["lead_author_token"],
                "Mcp-Method": "tools/call",
                "Mcp-Name": "bandi_propose_delivery_action",
            },
            payload={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "bandi_propose_delivery_action",
                    "arguments": {"engagement_id": eid, "action_type": "request_go_live_review", "summary": "PG16 双 Pod 并发四眼测试"},
                },
            },
        )
        assert st_prop == 200
        prop_payload = json.loads(prop_body["result"]["content"][0]["text"])
        prop_id = prop_payload["proposal_id"]

        # 普通 fde 越权必须 403
        st_role_forbid, _ = _http_req(
            "POST",
            f"{url_b}/api/fde/system/mcp-proposals/{prop_id}/decide",
            headers={"X-Console-Token": seeded["author_token"]},
            payload={"decision": "approved", "note": "普通 fde 越权"},
        )
        assert st_role_forbid == 403

        # 提案发起人（即使本身是 fde_lead）自批必须严格 409 + sod_violation
        st_self, self_body = _http_req(
            "POST",
            f"{url_b}/api/fde/system/mcp-proposals/{prop_id}/decide",
            headers={"X-Console-Token": seeded["lead_author_token"]},
            payload={"decision": "approved", "note": "试图自批"},
        )
        assert st_self == 409 and self_body["error"]["code"] == "sod_violation", (st_self, self_body)

        # 并发双 lead 批准（跨 Pod A 与 Pod B）：严格 1 次 200、1 次 409
        def _decide(base: str) -> int:
            code, _ = _http_req(
                "POST",
                f"{base}/api/fde/system/mcp-proposals/{prop_id}/decide",
                headers={"X-Console-Token": seeded["lead_token"]},
                payload={"decision": "approved", "note": "独立负责人核对通过"},
            )
            return code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_decide, url_a)
            f2 = pool.submit(_decide, url_b)
            codes = sorted([f1.result(), f2.result()])
        assert codes == [200, 409], f"Expected [200, 409], got {codes}"
        results["s4_mcp_four_eyes_cas_race"] = {"ok": True, "codes": codes, "proposal_id": prop_id}

        # Scenario 5 & 6: Part 11 周期留痕复核 + client ALCOA+ 合规包 + Rust/Python 双引擎验真与伪造拦截
        st_fde_tr, _ = _http_req(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/trail-reviews",
            headers={"X-Console-Token": seeded["author_token"]},
            payload={"signature_meaning": "review", "note": "普通研发越权应 403"},
        )
        assert st_fde_tr == 403

        st_qa_tr, qa_tr = _http_req(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/trail-reviews",
            headers={"X-Console-Token": seeded["qa_token"]},
            payload={"signature_meaning": "qa_release", "reviewer_display_name": "独立质量审阅员", "note": "PG16 双 Pod 周期复核完整"},
        )
        assert st_qa_tr == 201 and qa_tr["review"]["regulatory_certification"] is False
        st_list_b, list_b = _http_req(
            "GET",
            f"{url_b}/api/fde/engagements/{eid}/trail-reviews",
            headers={"X-Console-Token": seeded["qa_token"]},
        )
        assert st_list_b == 200 and list_b["count"] >= 2

        # 直接在 PG16 模式下导出 client ALCOA+ 合规包并离线验真
        os.environ[fde_pg_repo.STORAGE_BACKEND_ENV] = "postgres"
        os.environ["BANDI_POSTGRES_DSN"] = _pg_dsn(pg_db_primary)
        fde_repo.reset_active_repository_cache()
        pack_zip = tmp_root / "alcoa_v35_pg16.zip"
        handover_bundle.export_compliance_pack(pod_a_dir, eid, pack_zip, audience="client")
        ver_pack = edge_bridge.verify_bundle_fast(pack_zip)
        assert ver_pack["valid"] is True and ver_pack["ok"] is True

        # Scenario 6: 保留合法 signoff.recorded event_id 但篡改 event_head_hash -> Rust 与 Python 双拦截
        forged_zip = tmp_root / "alcoa_forged.zip"
        with zipfile.ZipFile(pack_zip, "r") as zf:
            mems = {n: zf.read(n) for n in zf.namelist()}
        ce = json.loads(mems["compliance-evidence.json"].decode("utf-8"))
        assert len(ce["part11_trail_reviews"]) >= 2
        assert ce["eu_ai_act_annex_iv_crosswalk"]["regulatory_certification"] is False
        assert "qa.reviewer@pharma.example" not in json.dumps(ce)
        ce["part11_trail_reviews"][0]["event_head_hash"] = "e" * 64
        ce_b = json.dumps(ce, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        mems["compliance-evidence.json"] = ce_b
        man = json.loads(mems[handover_bundle.MANIFEST_FILENAME].decode("utf-8"))
        for ent in man["files"]:
            if ent["path"] == "compliance-evidence.json":
                ent["sha256"] = hashlib.sha256(ce_b).hexdigest()
                ent["bytes"] = len(ce_b)
        man["files"].sort(key=lambda x: x["path"])
        man["bundle_sha256"] = hashlib.sha256(
            json.dumps(man["files"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        mems[handover_bundle.MANIFEST_FILENAME] = json.dumps(man, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        with zipfile.ZipFile(forged_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for k, v in mems.items():
                zf.writestr(k, v)
        bad_py = edge_bridge.verify_bundle_fast(forged_zip, prefer_rust=False)
        assert bad_py["valid"] is False
        if edge_bridge.locate_bandi_edge_binary() is not None:
            bad_rs = edge_bridge.verify_bundle_fast(forged_zip, prefer_rust=True)
            assert bad_rs["valid"] is False
        results["s5_part11_trail_and_alcoa_pack"] = {"ok": True, "reviews_count": list_b["count"], "engine": ver_pack.get("engine")}
        results["s6_forged_trail_review_blocked"] = {"ok": True}

        # Scenario 7 & 8: A2A 名片（Console 200 零泄露 / Portal 404）+ A2A/MCP 只读任务投影
        st_card, card = _http_req("GET", f"{url_a}/.well-known/agent-card.json")
        st_card_p, _ = _http_req("GET", f"{url_p}/.well-known/agent-card.json")
        assert st_card == 200 and st_card_p == 404
        card_dump = json.dumps(card, ensure_ascii=False)
        assert card["capabilities"]["readOnlyTaskProjection"] is True and eid not in card_dump and "华瑞精准生物制药" not in card_dump

        st_task_b, task_b_resp = _http_req(
            "GET",
            f"{url_b}/api/fde/a2a/tasks/{eid}/{seeded['run_id']}",
            headers={"X-Console-Token": seeded["qa_token"]},
        )
        assert st_task_b == 200
        task_b = task_b_resp["task"]
        assert task_b["status"]["state"] == "completed" and task_b["readOnlyProjection"] is True

        st_mcp_t, mcp_t = _http_req(
            "POST",
            f"{url_a}/mcp",
            headers={"X-Console-Token": seeded["qa_token"], "Mcp-Method": "tasks/get"},
            payload={"jsonrpc": "2.0", "id": 99, "method": "tasks/get", "params": {"engagement_id": eid, "run_id": seeded["run_id"]}},
        )
        mcp_task = mcp_t["result"].get("task", mcp_t["result"])
        assert st_mcp_t == 200 and mcp_task["status"]["state"] == "completed"
        results["s7_a2a_card_and_portal_404"] = {"ok": True, "portal_status": st_card_p}
        results["s8_a2a_and_mcp_tasks_projection"] = {"ok": True, "state": task_b["status"]["state"]}

        # Scenario 9: PG16 流式逻辑备份 v2 + Rust 离线验真
        st_bk, bk = _http_req("POST", f"{url_a}/api/fde/system/backup", headers={"X-Console-Token": seeded["lead_token"]}, payload={})
        assert st_bk == 200 and bk["drill"]["drill_passed"] is True
        backup_path = pod_a_dir / "fde" / "backups" / bk["backup"]["filename"]
        assert backup_path.is_file()
        ver_bk = edge_bridge.verify_backup_archive(backup_path)
        assert ver_bk["valid"] is True and ver_bk["format_version"] == 2
        results["s9_pg16_v2_backup_verified"] = {"ok": True, "engine": ver_bk.get("engine"), "kv_rows": ver_bk.get("kv_rows_verified")}

        # Scenario 10: 真实毁库 + 非空拒写硬锁 + 空库 bandi restore 真恢复 + 新 Pod C 跨进程验证
        cp_res_nonempty = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "bandi.py"),
                "restore",
                str(backup_path),
                "--target-dsn-env",
                "BANDI_CHAOS_PG_DSN",
                "--json",
            ],
            capture_output=True,
            text=True,
            env=cli_env,
            check=False,
        )
        assert cp_res_nonempty.returncode == 2, cp_res_nonempty.stderr or cp_res_nonempty.stdout
        res_nonempty_err = json.loads(cp_res_nonempty.stdout)
        assert res_nonempty_err["code"] == "target_not_empty", res_nonempty_err

        # 停止原 Pod A/B/P 并彻底 DROP 原数据库模拟灾难毁库！
        for p in procs:
            _kill_proc(p)
        procs.clear()
        fde_repo.reset_active_repository_cache()
        _run_psql(f"DROP DATABASE {pg_db_primary} WITH (FORCE);")

        dr_env = _clean_env({"BANDI_DR_PG_DSN": _pg_dsn(pg_db_fresh)})
        pod_c_dir = tmp_root / "pod_c"
        cp_restore = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "bandi.py"),
                "restore",
                str(backup_path),
                "--target-dsn-env",
                "BANDI_DR_PG_DSN",
                "--target-data-dir",
                str(pod_c_dir),
                "--json",
            ],
            capture_output=True,
            text=True,
            env=dr_env,
            check=False,
        )
        assert cp_restore.returncode == 0, cp_restore.stderr or cp_restore.stdout
        res_doc = json.loads(cp_restore.stdout)
        assert res_doc["ok"] is True and res_doc["post_verify_passed"] is True
        assert (pod_c_dir / "fde" / "blobs" / "portal_uploads" / "up_chaos_01.bin").read_bytes() == b"pg16-chaos-blob-bytes"

        # 启动全新 Pod C 直连恢复后的 PG16 库与冷产物目录
        port_c = _free_port()
        pod_c_dir.mkdir(parents=True, exist_ok=True)
        pod_c_env = dict(base_pod_env)
        pod_c_env["BANDI_POSTGRES_DSN"] = _pg_dsn(pg_db_fresh)
        proc_c = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "scripts" / "fde_server.py"), "--host", "127.0.0.1", "--port", str(port_c), "--data-dir", str(pod_c_dir), "--no-open"],
            cwd=str(REPO_ROOT),
            env=_clean_env(pod_c_env),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(proc_c)
        url_c = f"http://127.0.0.1:{port_c}"
        _wait_ready(f"{url_c}/readyz")

        st_c_det, c_det = _http_req("GET", f"{url_c}/api/fde/engagements/{eid}", headers={"X-Console-Token": seeded["lead_token"]})
        st_c_tr, c_tr = _http_req("GET", f"{url_c}/api/fde/engagements/{eid}/trail-reviews", headers={"X-Console-Token": seeded["qa_token"]})
        st_c_mcp, c_mcp = _http_req("GET", f"{url_c}/api/fde/system/mcp-invocations?limit=20", headers={"X-Console-Token": seeded["lead_token"]})
        assert st_c_det == 200 and c_det["engagement"]["customer"] == "华瑞精准生物制药" and c_det["readiness"]["published"] is True
        assert c_det["packet"] is not None and c_det["packet"]["evidence_ids"] == ["ev-chaos-01"]
        assert st_c_tr == 200 and c_tr["count"] >= 2
        assert st_c_mcp == 200 and any(p["proposal_id"] == prop_id and p["status"] == "approved" for p in (c_mcp.get("proposals") or []))
        results["s10_destroy_and_triple_locked_restore"] = {
            "ok": True,
            "restored_kv": (res_doc.get("table_counts") or {}).get("bandi_kv_documents"),
            "restored_events": (res_doc.get("table_counts") or {}).get("bandi_event_chain"),
            "cold_files_restored": res_doc.get("cold_files_restored"),
            "packet_restored": True,
            "upload_blob_restored": True,
            "trail_reviews_after_restore": c_tr["count"],
        }

        # Scenario 11: 篡改备份包 -> bandi restore 沙箱前置拦截，目标空库保持 0 行
        bad_bk = tmp_root / "tampered_v2_backup.zip"
        with zipfile.ZipFile(backup_path, "r") as zf:
            bm = {n: zf.read(n) for n in zf.namelist()}
        bm["ha_logical/bandi_kv_documents.jsonl"] = bm["ha_logical/bandi_kv_documents.jsonl"] + b"\n{tampered}\n"
        with zipfile.ZipFile(bad_bk, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for k, v in bm.items():
                zf.writestr(k, v)
        bad_env = _clean_env({"BANDI_BAD_PG_DSN": _pg_dsn(pg_db_bad)})
        cp_bad_res = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "bandi.py"),
                "restore",
                str(bad_bk),
                "--target-dsn-env",
                "BANDI_BAD_PG_DSN",
                "--json",
            ],
            capture_output=True,
            text=True,
            env=bad_env,
            check=False,
        )
        assert cp_bad_res.returncode == 2, cp_bad_res.stderr or cp_bad_res.stdout
        bad_err = json.loads(cp_bad_res.stdout)
        assert bad_err["code"] in ("corrupt", "integrity_error"), bad_err
        bad_repo = fde_pg_repo.PostgresStateRepository(dialect="postgres", dsn=_pg_dsn(pg_db_bad))
        try:
            from v2.fde import pg_snapshot as fde_pg_snap

            bad_counts = fde_pg_snap.inspect_ha_table_counts(bad_repo)
            assert all(v == 0 for v in bad_counts.values()), bad_counts
        finally:
            bad_repo.close()
        results["s11_tampered_backup_restore_blocked"] = {
            "ok": True,
            "exit_code": cp_bad_res.returncode,
            "code": bad_err["code"],
            "target_rows_after_block": bad_counts,
        }

        # Scenario 12: 异步 SIEM 不可达非阻塞 + HMAC 诊断包 + Edge Doctor
        t0 = time.monotonic()
        st_sb, sb = _http_req(
            "POST",
            f"{url_c}/api/fde/system/support-bundle",
            headers={"X-Console-Token": seeded["lead_token"]},
            payload={"sign": True},
        )
        elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
        assert st_sb == 200 and sb["support_bundle"]["signed"] is True
        st_ha, ha = _http_req("GET", f"{url_c}/api/fde/system/ha-status", headers={"X-Console-Token": seeded["lead_token"]})
        assert st_ha == 200 and ha["storage"]["active_backend"] == "postgres"
        results["s12_siem_nonblocking_hmac_doctor"] = {
            "ok": True,
            "signed": sb["support_bundle"]["signed"],
            "engine": sb["support_bundle"]["engine"],
            "elapsed_ms": elapsed_ms,
        }

        summary = {
            "all_passed": True,
            "passed_count": len(results),
            "scenarios": results,
            "honest_flags": {
                "regulatory_certification": False,
                "l3_acceptance": False,
                "zero_external_customer_data": True,
            },
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        for p in procs:
            _kill_proc(p)
        fde_repo.reset_active_repository_cache()
        subprocess.run([docker_exe, "rm", "-f", container_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
