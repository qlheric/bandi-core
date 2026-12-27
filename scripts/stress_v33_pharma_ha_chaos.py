"""v3.3.0 药企 GxP/CSA 多进程高可用混沌加压实战脚本（零外部客户数据）。

实战拓扑：
- 一次性隔离 Docker PostgreSQL 16 容器（仅绑 127.0.0.1:56433，绝不触碰 5432/55432，finally 强制销毁）；
- 两个真实独立 Uvicorn ASGI 进程（Pod A / Pod B，各自空本地目录、零共享磁盘、BANDI_PG_POOL_MAX=4）；
- 8 大加压与阴性对照场景：
  1) 跨 Pod 零脑裂药企 GxP/CSA 交付（立项/CSA 分级 ARD/证据/不可变发布快照跨 Pod 实时一致）；
  2) 16 并发跨 Pod 一次性邀请兑换竞态（必须精确 1 胜 15 败，0 双兑）；
  3) Part 11 §11.50 AC 电子签认并发幂等 + 非法含义 400 阴性对照 + 8 并发 OTP 竞态（精确 1 胜 7 败）+ Go-Live 双签；
  4) 100 并发跨线程 PostgreSQL 哈希链追加（pg_advisory_xact_lock 64 位锁，0 分叉 / 0 丢事件 / 严序单调）；
  5) 连接池饱和突刺（max_size=4 承受 32 并发 HTTP + RFC 9728 + MCP Streamable HTTP + Prometheus 池指标验证）；
  6) 强杀 Pod A（SIGKILL/kill）故障转移 + Pod B R4 孤儿作业回收（严格转 interrupted，绝不自动重试）；
  7) 直连 PostgreSQL 篡改 payload_json 阴性对照（必须触发 HaStorageError("corrupt") fail-closed）；
  8) HA 态 ALCOA+ 合规证据包导出 + Rust bandi-edge v2.1.0 离线验真 + doctor + support-bundle 脱敏验证。
"""

from __future__ import annotations

import concurrent.futures
from datetime import datetime, timedelta, timezone
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import zipfile

def _pg_param_sql(qmark_sql: str) -> str:
    """将标准 `?` 占位符转换为 psycopg 参数化占位符（值严格走 tuple 参数，绝不拼 SQL）。"""
    return qmark_sql.replace("?", "%s")


_SQL_SELECT_JOB_PHASE = (
    "SELECT job_phase FROM bandi_distributed_jobs WHERE job_id = ?"
)
_SQL_TAMPER_KV_DOC = (
    "UPDATE bandi_kv_documents SET payload_json = ? "
    "WHERE namespace = ? AND doc_key = ?"
)

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DOCKER_EXE = Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe")
PG_PORT = 56433
CONTAINER_NAME = "bandi-v33-chaos-pg16"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_call(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    opener: urllib.request.OpenerDirector | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], Any]:
    hdrs = {"Accept": "application/json"}
    data: bytes | None = None
    if json_body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    op = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except ValueError:
                parsed = raw
            return int(resp.status), resp_hdrs, parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        resp_hdrs = {k.lower(): v for k, v in exc.headers.items()}
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except ValueError:
            parsed = raw
        return int(exc.code), resp_hdrs, parsed


def _wait_pg_ready(dsn: str, timeout_s: float = 45.0) -> None:
    import psycopg

    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    if cur.fetchone() == (1,):
                        return
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
        time.sleep(0.5)
    raise RuntimeError(f"PostgreSQL 16 未在 {timeout_s}s 内就绪：{last_err}")


def _wait_pod_ready(
    base_url: str,
    *,
    proc: subprocess.Popen[bytes] | None = None,
    log_path: Path | None = None,
    timeout_s: float = 30.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            log_tail = ""
            if log_path is not None and log_path.is_file():
                log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise RuntimeError(f"Pod {base_url} 启动即退出 (rc={proc.returncode})：\n{log_tail}")
        try:
            st, _h, body = _http_call("GET", f"{base_url}/readyz", timeout=3.0)
            if st == 200:
                return
            last = f"HTTP {st} {body}"
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(0.3)
    log_tail = ""
    if log_path is not None and log_path.is_file():
        log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
    raise RuntimeError(f"Pod {base_url} 未就绪：{last}\n{log_tail}")


def _start_pod(
    *,
    port: int,
    data_dir: Path,
    dsn: str,
    console_token: str,
    log_path: Path,
) -> subprocess.Popen[bytes]:
    env = dict(os.environ)
    for proxy_key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(proxy_key, None)
    env["BANDI_STORAGE_BACKEND"] = "postgres"
    env["BANDI_POSTGRES_DSN"] = dsn
    env["BANDI_PG_POOL_MIN"] = "1"
    env["BANDI_PG_POOL_MAX"] = "4"
    env["BANDI_PG_POOL_TIMEOUT_S"] = "8"
    env["BANDI_CONSOLE_TOKEN"] = console_token
    env["BANDI_ALLOW_MULTI_REPLICA"] = "1"
    env["PYTHONUTF8"] = "1"
    cmd = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "fde_server.py"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--data-dir",
        str(data_dir),
        "--no-open",
        "--allow-multi-replica",
    ]
    log_fh = log_path.open("wb")
    proc = subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
    )
    proc._bandi_log_fh = log_fh  # type: ignore[attr-defined]
    return proc


def _stop_pod(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=8)
    except Exception:  # noqa: BLE001
        pass
    fh = getattr(proc, "_bandi_log_fh", None)
    if fh is not None:
        try:
            fh.close()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    if not DOCKER_EXE.is_file():
        print("FAIL: Docker binary not found")
        return 2

    docker_bin = str(DOCKER_EXE)
    pg_user = "bandi"
    pg_password = f"BandiChaos_{secrets.token_hex(12)}"
    console_token = f"bandi-chaos-tok-{secrets.token_hex(12)}"
    dsn = urllib.parse.urlunsplit(
        ("postgresql", f"{pg_user}:{pg_password}@127.0.0.1:{PG_PORT}", "/bandi_chaos", "", "")
    )

    work_root = REPO_ROOT / "rust" / "bandi-edge" / "target" / f".chaos_v33_{secrets.token_hex(4)}"
    pod_a_dir = work_root / "pod_a_data"
    pod_b_dir = work_root / "pod_b_data"
    pod_a_dir.mkdir(parents=True, exist_ok=True)
    pod_b_dir.mkdir(parents=True, exist_ok=True)

    proc_a: subprocess.Popen[bytes] | None = None
    proc_b: subprocess.Popen[bytes] | None = None
    report: dict[str, Any] = {
        "schema_version": "bandi-v33-chaos-report/1.0",
        "zero_external_customer_data": True,
        "regulatory_certification": False,
        "l3_acceptance": False,
        "scenarios": {},
    }

    try:
        # 0) 启动隔离 Docker PostgreSQL 16 (仅端口 56433)
        subprocess.run([docker_bin, "rm", "-f", CONTAINER_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run_pg = subprocess.run(
            [
                docker_bin,
                "run",
                "-d",
                "--name",
                CONTAINER_NAME,
                "-e",
                "POSTGRES_USER=bandi",
                "-e",
                f"POSTGRES_PASSWORD={pg_password}",
                "-e",
                "POSTGRES_DB=bandi_chaos",
                "-p",
                f"127.0.0.1:{PG_PORT}:5432",
                "postgres:16-alpine",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        _ = run_pg.stdout.strip()
        _wait_pg_ready(dsn, timeout_s=45.0)

        # 启动两个完全独立无共享磁盘的 Uvicorn ASGI Pod
        port_a = _free_port()
        port_b = _free_port()
        url_a = f"http://127.0.0.1:{port_a}"
        url_b = f"http://127.0.0.1:{port_b}"
        proc_a = _start_pod(port=port_a, data_dir=pod_a_dir, dsn=dsn, console_token=console_token, log_path=work_root / "pod_a.log")
        proc_b = _start_pod(port=port_b, data_dir=pod_b_dir, dsn=dsn, console_token=console_token, log_path=work_root / "pod_b.log")
        _wait_pod_ready(url_a, proc=proc_a, log_path=work_root / "pod_a.log")
        _wait_pod_ready(url_b, proc=proc_b, log_path=work_root / "pod_b.log")

        auth_hdrs = {"X-Console-Token": console_token}
        st_ha, _, ha_a = _http_call("GET", f"{url_a}/api/fde/system/ha-status", headers=auth_hdrs)
        assert st_ha == 200 and ha_a["storage"]["active_backend"] == "postgres"
        assert ha_a["storage"]["schema_version"] == "bandi-pg-ha/1.2"
        assert ha_a["storage"]["pg_pool"]["pooled"] is True

        # ------------------------------------------------------------------
        # Scenario 1: 跨 Pod 零脑裂药企 GxP/CSA 交付主链路
        # ------------------------------------------------------------------
        eid = "eng-pharma-chaos-v33"
        st, _, _ = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements",
            headers=auth_hdrs,
            json_body={
                "tenant_id": "tenant-pharma-sim",
                "engagement_id": eid,
                "customer": "模拟生物制药（零外部客户数据）",
                "title": "GxP 偏差 CAPA 只读分诊系统",
                "data_level": "L3",
                "nda_ref": "NDA-SIM-2026",
                "sow_ref": "SOW-SIM-2026",
                "client_dri": "qa.lead@pharma-sim.example",
                "compliance_path": "alcoa_plus",
            },
        )
        assert st == 201, f"create_engagement failed: {st}"

        # Pod B 上直接立 ARD（带 FDA CSA 风险分级）
        st, _, ard_resp = _http_call(
            "POST",
            f"{url_b}/api/fde/engagements/{eid}/ards",
            headers=auth_hdrs,
            json_body={
                "problem": "GxP 偏差归因与历史 CAPA 对照人工耗时",
                "scope": "仅只读 SOP 检索与草稿建议，人工复核确认",
                "non_goals": ["不自动写生产 QMS/MES"],
                "acceptance": [
                    {
                        "ac_id": "AC-1",
                        "statement": "核心偏差分级 100% 附带受控 SOP 章节引用",
                        "verification": "脱敏回放集脚本化验证 0 红线",
                        "owner": "qa_lead",
                        "csa_risk_tier": "direct_gxp_high",
                    },
                    {
                        "ac_id": "AC-2",
                        "statement": "脱敏证据包不含明文手机号或邮箱",
                        "verification": "bandi-edge 离线验真通过",
                        "owner": "fde_lead",
                        "csa_risk_tier": "support_low",
                    },
                ],
            },
        )
        assert st == 201, f"create_ard on Pod B failed: {st} {ard_resp}"

        # Pod A 锁版 ARD -> Pod B 登记客户可见证据 -> Pod A 显式发布快照
        st, _, _ = _http_call("POST", f"{url_a}/api/fde/engagements/{eid}/ards/1/lock", headers=auth_hdrs, json_body={})
        assert st == 200
        st, _, _ = _http_call(
            "POST",
            f"{url_b}/api/fde/engagements/{eid}/evidence",
            headers=auth_hdrs,
            json_body={
                "evidence_id": "ev-gxp-01",
                "ac_ids": ["AC-1", "AC-2"],
                "kind": "eval_report",
                "ref": "reports/pharma-csa-eval.json",
                "sha256": "b" * 64,
            },
        )
        assert st == 201
        st, _, _ = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/evidence/ev-gxp-01/visibility",
            headers=auth_hdrs,
            json_body={"visibility": "client", "actor_email": "fde@bandi.example"},
        )
        assert st == 200
        st, _, pub_resp = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/portal/publish",
            headers=auth_hdrs,
            json_body={"published_by": "fde@bandi.example"},
        )
        assert st == 200, f"publish failed: {st} {pub_resp}"
        snap_sha = pub_resp["snapshot_sha256"]

        # 验证 Pod B 与 Pod A 无共享磁盘却读到完全一致的快照与 CSA 风险分级
        assert not (pod_a_dir / "fde" / "engagements" / eid / "engagement.json").exists()
        assert not (pod_b_dir / "fde" / "engagements" / eid / "engagement.json").exists()
        st, _, det_b = _http_call("GET", f"{url_b}/api/fde/engagements/{eid}", headers=auth_hdrs)
        assert st == 200 and det_b["readiness"]["snapshot_sha256"] == snap_sha
        assert {a["ac_id"]: a.get("csa_risk_tier") for a in det_b["acceptance"]} == {
            "AC-1": "direct_gxp_high",
            "AC-2": "support_low",
        }
        report["scenarios"]["1_cross_pod_zero_split_brain"] = {"ok": True, "snapshot_sha256": snap_sha[:16]}

        # ------------------------------------------------------------------
        # Scenario 2: 16 并发跨 Pod 一次性邀请兑换竞态（必须精确 1 胜 15 败）
        # ------------------------------------------------------------------
        st, _, inv_biz = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/invites",
            headers=auth_hdrs,
            json_body={
                "email": "biz.qa@pharma-sim.example",
                "name": "陈质控总监",
                "role": "client_approver",
                "approval_role": "business",
                "created_by": "fde@bandi.example",
            },
        )
        assert st in (200, 201), f"issue invite failed: {st} {inv_biz}"
        raw_inv_token = inv_biz["invite_url"].split("token=", 1)[1]

        def _race_redeem(idx: int) -> tuple[int, http.cookiejar.CookieJar, dict[str, Any]]:
            jar = http.cookiejar.CookieJar()
            op = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPCookieProcessor(jar),
            )
            target = url_a if idx % 2 == 0 else url_b
            code, _h, body = _http_call("POST", f"{target}/api/portal/auth/redeem", json_body={"token": raw_inv_token}, opener=op)
            return code, jar, body if isinstance(body, dict) else {}

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            race_results = list(pool.map(_race_redeem, range(16)))
        winners = [r for r in race_results if r[0] == 200]
        losers = [r for r in race_results if r[0] != 200]
        assert len(winners) == 1, f"邀请竞态必须精确 1 胜，实际 winners={len(winners)} statuses={[r[0] for r in race_results]}"
        assert len(losers) == 15
        winner_jar = winners[0][1]
        winner_csrf = winners[0][2]["csrf_token"]
        portal_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(winner_jar),
        )
        report["scenarios"]["2_invite_redeem_16way_race"] = {
            "ok": True,
            "winners": len(winners),
            "losers": len(losers),
        }

        # ------------------------------------------------------------------
        # Scenario 3: Part 11 AC 电子签认（含非法含义 400 阴性对照 + 8 并发 OTP 竞态）
        # ------------------------------------------------------------------
        p_hdrs = {"X-Portal-CSRF": winner_csrf}
        # 阴性对照：非法 signature_meaning -> 400
        st_bad, _, bad_body = _http_call(
            "POST",
            f"{url_b}/api/portal/approvals/ac",
            headers=p_hdrs,
            json_body={
                "ac_id": "AC-1",
                "decision": "approved",
                "snapshot_sha256": snap_sha,
                "signature_meaning": "illegal_value",
            },
            opener=portal_opener,
        )
        assert st_bad == 400 and bad_body["error"]["code"] == "signature_meaning_invalid"

        # 跨 Pod 并发提交同一 AC-1 Part 11 签认（幂等且保留 signature_meaning）
        def _race_ac(idx: int) -> tuple[int, Any]:
            target = url_a if idx % 2 == 0 else url_b
            code, _, body = _http_call(
                "POST",
                f"{target}/api/portal/approvals/ac",
                headers=p_hdrs,
                json_body={
                    "ac_id": "AC-1",
                    "decision": "approved",
                    "snapshot_sha256": snap_sha,
                    "signature_meaning": "qa_release",
                    "signer_display_name": "陈质控总监",
                    "comment": "已确认 CSA 脚本化验证证据",
                },
                opener=portal_opener,
            )
            return code, body

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            ac_res = list(pool.map(_race_ac, range(6)))
        assert all(code == 200 for code, _ in ac_res), f"AC concurrent sign failed: {ac_res}"
        approval_ids = {b["approval"]["approval_id"] for _, b in ac_res}
        assert len(approval_ids) == 1, f"AC 并发幂等异常，产生多条审批：{approval_ids}"

        # 直接在共享 PG16 上验证 8 并发 OTP 消费竞态（精确 1 胜 7 败）
        os.environ["BANDI_STORAGE_BACKEND"] = "postgres"
        os.environ["BANDI_POSTGRES_DSN"] = dsn
        from v2.fde import repository as fde_repo
        from v2.portal import otp as portal_otp

        fde_repo.reset_active_repository_cache()
        issued_otp = portal_otp.request_otp(
            pod_a_dir,
            engagement_id=eid,
            email="biz.qa@pharma-sim.example",
            snapshot_sha256=snap_sha,
            step="business",
        )

        def _race_otp(_i: int) -> bool:
            try:
                portal_otp.verify_otp(
                    pod_b_dir,
                    engagement_id=eid,
                    challenge_id=issued_otp.challenge_id,
                    code=issued_otp.code,
                    email="biz.qa@pharma-sim.example",
                    snapshot_sha256=snap_sha,
                    step="business",
                )
                return True
            except portal_otp.OtpError:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            otp_wins = sum(1 for ok in pool.map(_race_otp, range(8)) if ok)
        assert otp_wins == 1, f"OTP 8 并发竞态必须精确 1 胜，实际 {otp_wins}"
        report["scenarios"]["3_part11_ac_and_otp_8way_race"] = {
            "ok": True,
            "invalid_meaning_status": st_bad,
            "ac_idempotent_approval_ids": len(approval_ids),
            "otp_race_winners": otp_wins,
        }

        # ------------------------------------------------------------------
        # Scenario 4: 100 并发哈希链追加（pg_advisory_xact_lock 64 位锁，0 分叉）
        # ------------------------------------------------------------------
        from v2.fde import events as fde_events

        before_events = fde_events.load_events(pod_a_dir, eid)
        base_count = len(before_events)

        def _append_one(i: int) -> int:
            rec = fde_events.append_event(
                pod_a_dir if i % 2 == 0 else pod_b_dir,
                eid,
                "adoption.recorded",
                {
                    "metric": f"gxp_triage_latency_p95_{i % 5}",
                    "baseline": 120,
                    "target": 30,
                    "observed": 25 + (i % 7),
                    "window": f"sim-batch-{i}",
                    "source": "chaos_pg16",
                    "decision_owner": "qa_lead",
                    "evidence_ref": f"sim:ev:{i}",
                },
                actor=f"chaos-worker-{i % 4}@bandi.example",
            )
            return int(rec["sequence"])

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            seqs = list(pool.map(_append_one, range(100)))
        assert len(set(seqs)) == 100
        all_events = fde_events.load_events(pod_b_dir, eid)
        assert len(all_events) == base_count + 100
        assert [int(e["sequence"]) for e in all_events] == list(range(1, base_count + 101))
        assert fde_events.verify_events(all_events, eid) is True
        report["scenarios"]["4_hash_chain_100_concurrent_events"] = {
            "ok": True,
            "base_events": base_count,
            "appended": 100,
            "total_verified": len(all_events),
        }

        # ------------------------------------------------------------------
        # Scenario 5: 连接池饱和突刺（max_size=4 承受 32 并发 HTTP + MCP + RFC 9728）
        # ------------------------------------------------------------------
        st_wk, _, wk_meta = _http_call("GET", f"{url_a}/.well-known/oauth-protected-resource")
        assert st_wk == 200 and wk_meta["resource"].endswith("/mcp")
        st_401, hdr_401, _ = _http_call(
            "POST", f"{url_b}/mcp", json_body={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        assert st_401 == 401 and "resource_metadata=" in hdr_401.get("www-authenticate", "")

        st_init, hdr_init, _ = _http_call(
            "POST",
            f"{url_a}/mcp",
            headers=auth_hdrs,
            json_body={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        )
        assert st_init == 200
        mcp_sid = hdr_init["mcp-session-id"]

        def _burst_call(i: int) -> int:
            target = url_a if i % 2 == 0 else url_b
            if i % 3 == 0:
                code, _, _ = _http_call(
                    "POST",
                    f"{target}/mcp",
                    headers={**auth_hdrs, "Mcp-Session-Id": mcp_sid},
                    json_body={
                        "jsonrpc": "2.0",
                        "id": 100 + i,
                        "method": "tools/call",
                        "params": {"name": "bandi_engagement_health_summary", "arguments": {"engagement_id": eid}},
                    },
                )
                return code
            code, _, _ = _http_call("GET", f"{target}/api/fde/engagements/{eid}", headers=auth_hdrs)
            return code

        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
            burst_codes = list(pool.map(_burst_call, range(32)))
        assert all(c == 200 for c in burst_codes), f"pool burst non-200: {burst_codes}"

        st_tr, _, trail_b = _http_call(
            "GET", f"{url_b}/api/fde/system/mcp-invocations?engagement_id={eid}", headers=auth_hdrs
        )
        assert st_tr == 200 and trail_b["capture_content"] == "NO_CONTENT" and trail_b["count"] >= 10

        st_met, _, metrics_txt = _http_call("GET", f"{url_b}/metrics", headers=auth_hdrs)
        assert st_met == 200 and "bandi_pg_pool_connections" in str(metrics_txt)
        report["scenarios"]["5_pool_saturation_32way_mcp_otel"] = {
            "ok": True,
            "burst_200_count": len(burst_codes),
            "mcp_invocations_recorded": trail_b["count"],
        }

        # ------------------------------------------------------------------
        # Scenario 6: 强杀 Pod A 故障转移 + Pod B R4 孤儿作业回收（仅转 interrupted，禁自动重试）
        # ------------------------------------------------------------------
        import psycopg

        repo = fde_repo.active_ha_repository(pod_b_dir)
        assert repo is not None
        job_id = "chaos_job_pod_a_crash"
        repo.enqueue_job(
            eid,
            "chaos_probe",
            {"ac_id": "AC-1", "kind": "chaos_probe"},
            job_id=job_id,
        )
        claimed = repo.claim_next_job("pod-a", lease_seconds=5)
        assert claimed is not None and claimed["job_id"] == job_id

        # 模拟 Pod A 进程意外硬杀（SIGKILL）
        _stop_pod(proc_a)
        proc_a = None

        # Pod B 存活并触发 R4 孤儿回收（严格 interrupted，绝不重排队自动重试）
        st_b, _, _ = _http_call("GET", f"{url_b}/readyz")
        assert st_b == 200
        reclaimed = repo.reclaim_expired_leases(
            now_iso=(datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(timespec="seconds")
        )
        assert job_id in reclaimed
        with psycopg.connect(dsn, autocommit=True) as chk_conn:
            with chk_conn.cursor() as cur:
                cur.execute(_pg_param_sql(_SQL_SELECT_JOB_PHASE), (job_id,))
                row_phase = cur.fetchone()
        assert row_phase is not None and row_phase[0] == "interrupted"
        report["scenarios"]["6_pod_a_kill_failover_and_r4_reclaim"] = {
            "ok": True,
            "pod_b_alive": True,
            "reclaimed_job_status": row_phase[0],
        }

        # ------------------------------------------------------------------
        # Scenario 7: 直连 PostgreSQL 篡改 payload_json 阴性对照（必须 fail-closed corrupt）
        # ------------------------------------------------------------------
        from v2.fde import pg_repository as pg_repo_mod

        repo.put_document("chaos_tamper_probe", "probe-1", eid, {"integrity": "intact"})
        assert repo.get_document("chaos_tamper_probe", "probe-1") == {"integrity": "intact"}
        with psycopg.connect(dsn, autocommit=True) as raw_conn:
            with raw_conn.cursor() as cur:
                cur.execute(
                    _pg_param_sql(_SQL_TAMPER_KV_DOC),
                    ('{"integrity":"TAMPERED_BY_ATTACKER"}', "chaos_tamper_probe", "probe-1"),
                )
        tamper_caught = False
        try:
            repo.get_document("chaos_tamper_probe", "probe-1")
        except pg_repo_mod.HaStorageError as exc:
            tamper_caught = exc.code == "corrupt"
        assert tamper_caught is True, "PG 行篡改阴性对照未触发 fail-closed corrupt！"
        repo.delete_document("chaos_tamper_probe", "probe-1")
        report["scenarios"]["7_pg_row_tamper_negative_control"] = {"ok": True, "corrupt_detected": True}

        # ------------------------------------------------------------------
        # Scenario 8: HA 态 ALCOA+ 合规包导出 + Rust bandi-edge 离线验真 + doctor + support-bundle
        # ------------------------------------------------------------------
        from v2.fde import edge_bridge, handover_bundle

        pack_zip = work_root / "pharma_chaos_compliance_pack.zip"
        exp = handover_bundle.export_compliance_pack(
            pod_b_dir, eid, pack_zip, profile="alcoa_plus", audience="client"
        )
        assert exp["regulatory_certification"] is False
        assert exp["l3_acceptance"] is False
        assert exp["events_count"] == base_count + 100

        py_verify = handover_bundle.verify_compliance_pack(pack_zip)
        assert py_verify["valid"] is True and py_verify["events_verified"] is True

        rust_verify = edge_bridge.verify_bundle_fast(pack_zip, prefer_rust=True, repo_root=REPO_ROOT)
        assert rust_verify.get("valid") is True and rust_verify.get("engine") == "rust_bandi_edge"

        with zipfile.ZipFile(pack_zip, "r") as zf:
            ev_doc = json.loads(zf.read("compliance-evidence.json").decode("utf-8"))
            assert ev_doc["part11_technical_controls"]["ready"] is True
            assert ev_doc["part11_technical_controls"]["signature_manifestations_count"] >= 1
            assert ev_doc["csa_risk_summary"]["by_tier"]["direct_gxp_high"] == 1
            assert ev_doc["csa_risk_summary"]["by_tier"]["support_low"] == 1

        sb_dir = work_root / "sb_probe"
        sb_dir.mkdir()
        (sb_dir / ".env").write_text("BANDI_CONSOLE_TOKEN=never-pack-this\n", encoding="utf-8")
        (sb_dir / "pod.log").write_text("INFO pod-b healthy\nWARN phone 13900001111\n", encoding="utf-8")
        sb_zip = work_root / "chaos_support_bundle.zip"
        doc_res = edge_bridge.run_edge_doctor(data_dir=pod_b_dir, ports=(), airgap=False, repo_root=REPO_ROOT)
        sb_res = edge_bridge.build_edge_support_bundle(sb_dir, sb_zip, prefer_rust=True, repo_root=REPO_ROOT)
        assert doc_res["ok"] is True and doc_res["engine"] == "rust_bandi_edge"
        assert sb_res["ok"] is True and sb_res["engine"] == "rust_bandi_edge"
        with zipfile.ZipFile(sb_zip, "r") as zf:
            sb_names = set(zf.namelist())
            assert not any(".env" in n for n in sb_names)
            sb_text = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in sb_names)
            assert "13900001111" not in sb_text and "never-pack-this" not in sb_text

        report["scenarios"]["8_ha_compliance_pack_and_rust_edge_offline"] = {
            "ok": True,
            "events_exported": exp["events_count"],
            "rust_verify_engine": rust_verify["engine"],
            "rust_doctor_engine": doc_res["engine"],
            "rust_support_bundle_engine": sb_res["engine"],
        }
        report["all_passed"] = True
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        _stop_pod(proc_a)
        _stop_pod(proc_b)
        try:
            from v2.fde import repository as fde_repo

            fde_repo.reset_active_repository_cache()
        except Exception:  # noqa: BLE001
            pass
        subprocess.run([docker_bin, "rm", "-f", CONTAINER_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(work_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
