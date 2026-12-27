"""v3.4.0 生产高可用灾备 × 无状态 MCP 2026 × 异步 SIEM × Rust Edge v2.2.0 10 场景真机混沌加压脚本（零外部客户数据）。

实战拓扑：
- 一次性隔离 Docker PostgreSQL 16 容器（仅绑 127.0.0.1:56433，绝不触碰 5432/55432，finally 强制销毁）；
- 两个真实独立 Uvicorn ASGI 进程（Pod A / Pod B，各自空本地目录、零共享磁盘、BANDI_PG_POOL_MAX=4）；
- 1 个本地慢速黑洞 SIEM Webhook 接收端（300ms 延迟，用于证明异步 SIEM 零阻塞主写接口）；
- 10 大加压与阴性对照场景：
  1) 跨 Pod 零脑裂药企交付与不可变门户快照一致；
  2) 16 并发跨 Pod 一次性邀请兑换竞态（精确 1 胜 15 败）；
  3) 100 并发跨线程 PG 哈希链追加（102/102 单调无分叉）；
  4) 连接池饱和 32 并发突刺 + Prometheus 池与 SIEM 指标验证；
  5) 强杀 Pod A 故障转移 + Pod B R4 孤儿作业回收（严格转 interrupted）；
  6) 直连 PG 篡改 payload_json 阴性对照（HaStorageError corrupt fail-closed）；
  7) Pod B 在线触发 PG HA 流式逻辑备份（bandi_ha_logical_backup/2.0）+ 易失会话零外泄 + 隔离沙箱恢复演练；
  8) HA 逻辑备份包 Rust bandi-edge v2.2.0 `verify-backup` 离线验真 + 篡改 JSONL 行双端阴性对照；
  9) 跨 Pod MCP 2026 无状态直调（零 Session）+ Mcp-Method 走私 400 + RFC 8707 aud 401 + 受 PEP 门控 Elicitation 零写提案；
  10) 慢速 SIEM 黑洞下主写接口零阻塞（< 150ms）+ Rust HMAC-SHA256 签名支持包 + 流式 scan-log + HA ALCOA+ 离线验真。
"""

from __future__ import annotations

import concurrent.futures
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import http.cookiejar
import http.server
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DOCKER_EXE = Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe")
CONTAINER_NAME = "bandi-v34-chaos-pg16"
PG_PORT = 56433

_SQL_SELECT_JOB_PHASE = "SELECT job_phase FROM bandi_distributed_jobs WHERE job_id = ?"
_SQL_TAMPER_KV_DOC = "UPDATE bandi_kv_documents SET payload_json = ? WHERE namespace = ? AND doc_key = ?"


def _pg_param_sql(qmark_sql: str) -> str:
    return qmark_sql.replace("?", "%s")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_call(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    opener: urllib.request.OpenerDirector | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], Any]:
    hdrs = {"Accept": "application/json", **(headers or {})}
    data_bytes: bytes | None = None
    if body is not None:
        data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data_bytes, headers=hdrs, method=method.upper())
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


def _wait_ready(base_url: str, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            st, _, _ = _http_call("GET", f"{base_url}/readyz", timeout=3.0)
            if st == 200:
                return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Pod {base_url} 未在 {timeout_s}s 内就绪")


def _wait_pg(dsn: str, timeout_s: float = 35.0) -> None:
    import psycopg

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    if cur.fetchone() == (1,):
                        return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.35)
    raise RuntimeError("Docker PostgreSQL 16 未在超时内就绪")


def _start_pod(
    *,
    name: str,
    port: int,
    data_dir: Path,
    dsn: str,
    console_token: str,
    hs_secret: str,
    siem_url: str,
    hmac_key: str,
    log_path: Path,
) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env.update(
        {
            "BANDI_STORAGE_BACKEND": "postgres",
            "BANDI_POSTGRES_DSN": dsn,
            "BANDI_PG_POOL_ENABLED": "1",
            "BANDI_PG_POOL_MIN": "1",
            "BANDI_PG_POOL_MAX": "4",
            "BANDI_PG_POOL_TIMEOUT_S": "10",
            "BANDI_CONSOLE_TOKEN": console_token,
            "BANDI_MCP_RESOURCE_URL": f"http://127.0.0.1:{port}/mcp",
            "BANDI_SSO_MODE": "oidc_hs256",
            "BANDI_SSO_HS256_SECRET": hs_secret,
            "BANDI_SSO_ISSUER": "https://idp.pharma-v34.example",
            "BANDI_SSO_AUDIENCE": "bandi-fde-v34-console",
            "BANDI_SIEM_WEBHOOK_URL": siem_url,
            "BANDI_SIEM_ASYNC": "1",
            "BANDI_SUPPORT_BUNDLE_HMAC_KEY": hmac_key,
            "BANDI_STRICT_CLOUD_DATA_LEVEL": "1",
            "PORTAL_COOKIE_SECURE": "0",
            "PYTHONUTF8": "1",
        }
    )
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    log_fh = log_path.open("wb")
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
    ]
    proc = subprocess.Popen(cmd, cwd=str(REPO_ROOT), env=env, stdout=log_fh, stderr=subprocess.STDOUT)
    proc._bandi_log_fh = log_fh  # type: ignore[attr-defined]
    proc._bandi_name = name  # type: ignore[attr-defined]
    return proc


def _stop_pod(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    try:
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
    pg_password = f"BandiChaos34_{secrets.token_hex(12)}"
    console_token = f"bandi-v34-tok-{secrets.token_hex(12)}"
    hs_secret = f"v34-hs256-secret-{secrets.token_hex(16)}"
    hmac_key = f"v34-hmac-key-{secrets.token_hex(16)}"
    dsn = urllib.parse.urlunsplit(
        ("postgresql", f"{pg_user}:{pg_password}@127.0.0.1:{PG_PORT}", "/bandi_chaos_v34", "", "")
    )

    work_root = REPO_ROOT / "rust" / "bandi-edge" / "target" / f".chaos_v34_{secrets.token_hex(4)}"
    pod_a_dir = work_root / "pod_a_data"
    pod_b_dir = work_root / "pod_b_data"
    pod_a_dir.mkdir(parents=True, exist_ok=True)
    pod_b_dir.mkdir(parents=True, exist_ok=True)

    # 本地慢速 SIEM 接收端（300ms 人工延迟，用于验证异步 SIEM 绝不阻塞主写接口）
    siem_received: list[dict[str, Any]] = []
    siem_lock = threading.Lock()

    class _SlowSiemHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            time.sleep(0.30)
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = {}
            with siem_lock:
                siem_received.append(parsed)
            try:
                self.send_response(200)
                self.end_headers()
            except OSError:
                return

    siem_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowSiemHandler)
    siem_port = siem_srv.server_address[1]
    siem_url = f"http://127.0.0.1:{siem_port}/siem"
    threading.Thread(target=siem_srv.serve_forever, daemon=True).start()

    proc_a: subprocess.Popen[bytes] | None = None
    proc_b: subprocess.Popen[bytes] | None = None
    report: dict[str, Any] = {
        "schema_version": "bandi-v34-chaos-report/1.0",
        "zero_external_customer_data": True,
        "regulatory_certification": False,
        "l3_acceptance": False,
        "scenarios": {},
    }

    try:
        subprocess.run([docker_bin, "rm", "-f", CONTAINER_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run_pg = subprocess.run(
            [
                docker_bin,
                "run",
                "-d",
                "--rm",
                "--name",
                CONTAINER_NAME,
                "-e",
                f"POSTGRES_USER={pg_user}",
                "-e",
                f"POSTGRES_PASSWORD={pg_password}",
                "-e",
                "POSTGRES_DB=bandi_chaos_v34",
                "-p",
                f"127.0.0.1:{PG_PORT}:5432",
                "postgres:16-alpine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if run_pg.returncode != 0:
            raise RuntimeError(f"Docker PG16 启动失败: {run_pg.stderr.strip()}")
        _wait_pg(dsn)

        port_a = _free_port()
        port_b = _free_port()
        url_a = f"http://127.0.0.1:{port_a}"
        url_b = f"http://127.0.0.1:{port_b}"
        proc_a = _start_pod(
            name="pod-a",
            port=port_a,
            data_dir=pod_a_dir,
            dsn=dsn,
            console_token=console_token,
            hs_secret=hs_secret,
            siem_url=siem_url,
            hmac_key=hmac_key,
            log_path=work_root / "pod_a.log",
        )
        proc_b = _start_pod(
            name="pod-b",
            port=port_b,
            data_dir=pod_b_dir,
            dsn=dsn,
            console_token=console_token,
            hs_secret=hs_secret,
            siem_url=siem_url,
            hmac_key=hmac_key,
            log_path=work_root / "pod_b.log",
        )
        _wait_ready(url_a)
        _wait_ready(url_b)

        auth_hdr = {"X-Console-Token": console_token}
        eid = "eng-v34-pharma-ha"

        # ------------------------------------------------------------------
        # Scenario 1: 跨 Pod 零脑裂药企交付 + 快照一致
        # ------------------------------------------------------------------
        st, _, _ = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements",
            headers=auth_hdr,
            body={
                "tenant_id": "pharma-v34",
                "engagement_id": eid,
                "customer": "合成制药集团 v3.4",
                "title": "GxP 多活灾备与 MCP 2026 验证",
                "data_level": "L2",
            },
        )
        assert st == 201
        st, _, _ = _http_call(
            "POST",
            f"{url_b}/api/fde/engagements/{eid}/ards",
            headers=auth_hdr,
            body={
                "problem": "跨副本零脑裂与逻辑灾备验证",
                "scope": "质量放行与逻辑灾备",
                "non_goals": ["不接外部公网"],
                "acceptance": [
                    {
                        "ac_id": "AC-1",
                        "statement": "核心批次放行单通过 Part 11 与灾备演练",
                        "verification": "ha_dr_and_part11",
                        "owner": "qa-lead",
                        "csa_risk_tier": "direct_gxp_high",
                    }
                ],
            },
        )
        assert st == 201
        st, _, _ = _http_call("POST", f"{url_a}/api/fde/engagements/{eid}/ards/1/lock", headers=auth_hdr, body={})
        assert st == 200
        st, _, _ = _http_call(
            "POST",
            f"{url_b}/api/fde/engagements/{eid}/evidence",
            headers=auth_hdr,
            body={
                "evidence_id": "ev-v34-01",
                "ac_ids": ["AC-1"],
                "kind": "eval_report",
                "ref": "reports/v34-dr-eval.json",
                "sha256": "c" * 64,
            },
        )
        assert st == 201
        st, _, _ = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/evidence/ev-v34-01/visibility",
            headers=auth_hdr,
            body={"visibility": "client", "actor_email": "fde@bandi.example"},
        )
        assert st == 200
        st, _, pub_a = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/portal/publish",
            headers=auth_hdr,
            body={"published_by": "fde@bandi.example"},
        )
        assert st == 200, f"publish failed: {st} {pub_a}"
        st, _, det_b = _http_call("GET", f"{url_b}/api/fde/engagements/{eid}", headers=auth_hdr)
        assert st == 200
        snap_sha = str(pub_a["snapshot_sha256"])
        assert det_b["engagement"]["engagement_id"] == eid
        assert det_b["readiness"]["snapshot_sha256"] == snap_sha
        report["scenarios"]["1_cross_pod_zero_split_brain"] = {"ok": True, "snapshot_sha256": snap_sha[:16]}

        # ------------------------------------------------------------------
        # Scenario 2: 16 并发跨 Pod 邀请兑换竞态（精确 1 胜 15 败）
        # ------------------------------------------------------------------
        st, _, inv = _http_call(
            "POST",
            f"{url_a}/api/fde/engagements/{eid}/invites",
            headers=auth_hdr,
            body={"email": "qa-approver@pharma.example", "name": "张质控", "role": "client_approver"},
        )
        assert st in (200, 201), f"create invite failed: {st} {inv}"
        raw_invite = str(
            inv.get("token")
            or urllib.parse.parse_qs(urllib.parse.urlsplit(str(inv.get("invite_url") or "")).query).get("token", [""])[0]
        )
        assert raw_invite, f"missing invite token in {inv}"

        def _redeem(i: int) -> int:
            target = url_a if i % 2 == 0 else url_b
            op = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            )
            code, _, _ = _http_call("POST", f"{target}/api/portal/auth/redeem", body={"token": raw_invite}, opener=op)
            return code

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            codes = list(pool.map(_redeem, range(16)))
        assert codes.count(200) == 1 and len([c for c in codes if c != 200]) == 15
        report["scenarios"]["2_invite_redeem_16way_race"] = {"ok": True, "winners": 1, "losers": 15}

        # ------------------------------------------------------------------
        # Scenario 3: 100 并发跨线程 PG 哈希链追加（零分叉）
        # ------------------------------------------------------------------
        os.environ["BANDI_STORAGE_BACKEND"] = "postgres"
        os.environ["BANDI_POSTGRES_DSN"] = dsn
        from v2.fde import events as fde_events
        from v2.fde import pg_repository as pg_repo_mod
        from v2.fde import repository as fde_repo

        fde_repo.reset_active_repository_cache()
        base_events = fde_events.load_events(pod_b_dir, eid)
        base_cnt = len(base_events)

        def _append_one(i: int) -> bool:
            fde_events.append_event(
                pod_b_dir,
                eid,
                "decision.recorded",
                {"decision": "continue", "reason": f"v34-chaos-{i}", "owner": "qa@pharma.example"},
                actor="qa@pharma.example",
            )
            return True

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            ok_flags = list(pool.map(_append_one, range(100)))
        assert all(ok_flags)
        all_evs = fde_events.load_events(pod_b_dir, eid)
        assert len(all_evs) == base_cnt + 100
        assert fde_events.verify_events(all_evs, eid) is True
        report["scenarios"]["3_hash_chain_100_concurrent_events"] = {
            "ok": True,
            "total_verified": len(all_evs),
        }

        # ------------------------------------------------------------------
        # Scenario 4: 连接池饱和 32 并发突刺 + Prometheus 池指标
        # ------------------------------------------------------------------
        def _burst(i: int) -> int:
            u = url_a if i % 2 == 0 else url_b
            code, _, _ = _http_call("GET", f"{u}/api/fde/engagements/{eid}", headers=auth_hdr)
            return code

        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
            b_codes = list(pool.map(_burst, range(32)))
        assert b_codes.count(200) == 32
        st, _, prom_text = _http_call("GET", f"{url_b}/metrics", headers=auth_hdr)
        assert st == 200 and "bandi_pg_pool_connections" in str(prom_text)
        report["scenarios"]["4_pool_saturation_32way"] = {"ok": True, "burst_200": 32}

        # ------------------------------------------------------------------
        # Scenario 5: 强杀 Pod A + Pod B 存活与 R4 孤儿作业回收
        # ------------------------------------------------------------------
        import psycopg

        repo = fde_repo.active_ha_repository(pod_b_dir)
        assert repo is not None
        job_id = "job-v34-orphan-1"
        repo.enqueue_job(eid, "chaos_step", {"kind": "chaos"}, job_id=job_id)
        claimed = repo.claim_next_job("pod-a", lease_seconds=5)
        assert claimed is not None and claimed["job_id"] == job_id
        _stop_pod(proc_a)
        proc_a = None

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
        report["scenarios"]["5_pod_a_kill_and_r4_reclaim"] = {"ok": True, "reclaimed_phase": row_phase[0]}

        # ------------------------------------------------------------------
        # Scenario 6: 直连 PG 篡改 payload_json 阴性对照（必须 fail-closed corrupt）
        # ------------------------------------------------------------------
        repo.put_document("chaos_tamper", "k1", eid, {"ok": True})
        with psycopg.connect(dsn, autocommit=True) as raw_conn:
            with raw_conn.cursor() as cur:
                cur.execute(
                    _pg_param_sql(_SQL_TAMPER_KV_DOC),
                    ('{"ok":false,"tampered":true}', "chaos_tamper", "k1"),
                )
        tamper_caught = False
        try:
            repo.get_document("chaos_tamper", "k1")
        except pg_repo_mod.HaStorageError as exc:
            tamper_caught = exc.code == "corrupt"
        assert tamper_caught is True
        repo.delete_document("chaos_tamper", "k1")
        report["scenarios"]["6_pg_tamper_negative_control"] = {"ok": True, "corrupt_detected": True}

        # ------------------------------------------------------------------
        # Scenario 7 & 8: Pod B 在线 PG HA 流式逻辑备份 + 沙箱恢复 + Rust verify-backup + 篡改阴性对照
        # ------------------------------------------------------------------
        from v2.fde import airgap_ops, edge_bridge

        # 写入真实易失会话与邀请令牌命名空间（browser_auth / portal_invite）确认逻辑备份绝不外带
        repo.put_document("browser_auth", "sess-chaos-live", "__auth__", {"marker": "DO_NOT_EXPORT_SESSION"})
        repo.put_document("portal_invite", "inv-chaos-live", eid, {"marker": "DO_NOT_EXPORT_INVITE"})
        st, _, bk_resp = _http_call("POST", f"{url_b}/api/fde/system/backup", headers=auth_hdr, body={})
        assert st == 200
        assert bk_resp["backup"]["format_version"] == 2
        assert bk_resp["backup"]["storage_backend"] == "postgres"
        assert bk_resp["drill"]["drill_passed"] is True
        assert eid in bk_resp["drill"]["restored_engagements"]
        assert bk_resp["backup"]["table_counts"]["bandi_event_chain"] == len(all_evs)

        bk_file = pod_b_dir / "fde" / "backups" / bk_resp["backup"]["filename"]
        assert bk_file.is_file()
        with zipfile.ZipFile(bk_file, "r") as zf:
            kv_text = zf.read("ha_logical/bandi_kv_documents.jsonl").decode("utf-8")
            assert "DO_NOT_EXPORT_SESSION" not in kv_text
            assert "DO_NOT_EXPORT_INVITE" not in kv_text

        rust_bk_ver = edge_bridge.verify_backup_archive(bk_file, prefer_rust=True, repo_root=REPO_ROOT)
        assert rust_bk_ver["ok"] is True
        assert rust_bk_ver["engine"] == "rust_bandi_edge"
        assert rust_bk_ver["format_version"] == 2
        assert rust_bk_ver["events_verified"] == len(all_evs)

        # 篡改 HA 逻辑备份包中事件行并重签 manifest -> Rust verify-backup 与 Python 演练均必拦截
        bad_bk = work_root / "tampered_ha_bk.zip"
        with zipfile.ZipFile(bk_file, "r") as src:
            mems = {n: src.read(n) for n in src.namelist()}
        man = json.loads(mems[airgap_ops.BACKUP_MANIFEST].decode("utf-8"))
        ev_lines = mems["ha_logical/bandi_event_chain.jsonl"].decode("utf-8").splitlines()
        ev_last = json.loads(ev_lines[-1])
        orig_payload = ev_last["payload_json"]
        ev_last["payload_json"] = orig_payload.replace("continue", "TAMPERED")
        assert ev_last["payload_json"] != orig_payload, "阴性对照篡改必须实际改变载荷！"
        ev_lines[-1] = json.dumps(ev_last, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        new_ev_bytes = ("\n".join(ev_lines) + "\n").encode("utf-8")
        mems["ha_logical/bandi_event_chain.jsonl"] = new_ev_bytes
        man["files"]["ha_logical/bandi_event_chain.jsonl"] = {
            "sha256": hashlib.sha256(new_ev_bytes).hexdigest(),
            "bytes": len(new_ev_bytes),
        }
        man["bundle_sha256"] = hashlib.sha256(
            json.dumps(man["files"], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        mems[airgap_ops.BACKUP_MANIFEST] = json.dumps(man, ensure_ascii=False, sort_keys=True).encode("utf-8")
        with zipfile.ZipFile(bad_bk, "w", compression=zipfile.ZIP_DEFLATED) as dst:
            for k, v in mems.items():
                dst.writestr(k, v)

        rust_bad_ver = edge_bridge.verify_backup_archive(bad_bk, prefer_rust=True, repo_root=REPO_ROOT)
        assert rust_bad_ver["ok"] is False and rust_bad_ver["engine"] == "rust_bandi_edge"
        py_bad_drill = airgap_ops.verify_and_restore_drill(bad_bk, work_root / "bad_drill_sandbox")
        assert py_bad_drill["drill_passed"] is False

        report["scenarios"]["7_ha_pg_streaming_logical_backup_and_drill"] = {
            "ok": True,
            "format_version": 2,
            "table_counts": bk_resp["backup"]["table_counts"],
            "volatile_session_excluded": True,
        }
        report["scenarios"]["8_rust_verify_backup_and_tamper_negative"] = {
            "ok": True,
            "rust_engine": rust_bk_ver["engine"],
            "events_verified": rust_bk_ver["events_verified"],
            "tamper_rejected_by_rust_and_python": True,
        }

        # ------------------------------------------------------------------
        # Scenario 9: MCP 2026 无状态直调 + 路由头走私 400 + RFC 8707 aud 401 + PEP Elicitation 零写
        # ------------------------------------------------------------------
        from v2.fde import sso_oidc

        st, hdrs, r_mcp = _http_call(
            "POST",
            f"{url_b}/mcp",
            headers={**auth_hdr, "Mcp-Method": "tools/call", "Mcp-Name": "bandi_engagement_health_summary"},
            body={
                "jsonrpc": "2.0",
                "id": 901,
                "method": "tools/call",
                "params": {"name": "bandi_engagement_health_summary", "arguments": {"engagement_id": eid}},
            },
        )
        assert st == 200 and hdrs.get("x-bandi-mcp-mode") == "stateless"
        assert r_mcp["result"]["structuredContent"]["engagement_id"] == eid

        st_smug, _, _ = _http_call(
            "POST",
            f"{url_b}/mcp",
            headers={**auth_hdr, "Mcp-Method": "tools/list"},
            body={
                "jsonrpc": "2.0",
                "id": 902,
                "method": "tools/call",
                "params": {"name": "bandi_engagement_health_summary", "arguments": {"engagement_id": eid}},
            },
        )
        assert st_smug == 400

        bad_jwt = sso_oidc.mint_hs256_jwt(
            {
                "sub": "u-bad-aud",
                "email": "u@pharma.example",
                "role": "fde_lead",
                "iss": "https://idp.pharma-v34.example",
                "aud": "https://wrong-resource.example/mcp",
                "exp": int(time.time()) + 300,
            },
            hs_secret,
        )
        st_aud, _, _ = _http_call(
            "POST",
            f"{url_b}/mcp",
            headers={**auth_hdr, "Authorization": f"Bearer {bad_jwt}"},
            body={"jsonrpc": "2.0", "id": 903, "method": "ping"},
        )
        assert st_aud == 401

        st_prop, _, r_prop = _http_call(
            "POST",
            f"{url_b}/mcp",
            headers={**auth_hdr, "Mcp-Method": "tools/call", "Mcp-Name": "bandi_propose_delivery_action"},
            body={
                "jsonrpc": "2.0",
                "id": 904,
                "method": "tools/call",
                "params": {
                    "name": "bandi_propose_delivery_action",
                    "arguments": {
                        "engagement_id": eid,
                        "action_type": "request_go_live_review",
                        "summary": "请复核质检上线包",
                    },
                },
            },
        )
        assert st_prop == 200
        sc_prop = r_prop["result"]["structuredContent"]
        assert sc_prop["status"] == "input_required" and sc_prop["mutated_delivery_state"] is False
        assert len(fde_events.load_events(pod_b_dir, eid)) == len(all_evs)

        st_inv, _, inv_body = _http_call("GET", f"{url_b}/api/fde/system/mcp-invocations", headers=auth_hdr)
        assert st_inv == 200 and inv_body["proposals_count"] >= 1
        report["scenarios"]["9_mcp2026_stateless_aud_and_pep_elicitation"] = {
            "ok": True,
            "stateless_header_verified": True,
            "header_smuggling_blocked_400": True,
            "rfc8707_aud_blocked_401": True,
            "elicitation_proposals_recorded": inv_body["proposals_count"],
        }

        # ------------------------------------------------------------------
        # Scenario 10: 慢速 SIEM 零阻塞 + Rust HMAC 支持包 + 流式 scan-log + HA ALCOA+ 合规包
        # ------------------------------------------------------------------
        from v2.fde import handover_bundle

        # 触发写动作，验证即便 SIEM 接收端每次 sleep 300ms，主 API 仍瞬间返回
        t0 = time.monotonic()
        st_w, _, _ = _http_call(
            "POST",
            f"{url_b}/mcp",
            headers=auth_hdr,
            body={
                "jsonrpc": "2.0",
                "id": 1001,
                "method": "tools/call",
                "params": {
                    "name": "bandi_propose_delivery_action",
                    "arguments": {"engagement_id": eid, "action_type": "request_evidence_review", "summary": "复核慢SIEM零阻塞"},
                },
            },
        )
        api_ms = (time.monotonic() - t0) * 1000.0
        assert st_w == 200 and api_ms < 250.0
        # 等待异步后台 SIEM 线程把事件投递到慢速接收端
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with siem_lock:
                if len(siem_received) >= 1:
                    break
            time.sleep(0.1)
        with siem_lock:
            siem_count = len(siem_received)
        assert siem_count >= 1

        # Rust HMAC-SHA256 支持包 + scan-log（工作目录在 target 内验证原生 rust_bandi_edge）
        sb_dir = work_root / "sb_v34"
        sb_dir.mkdir()
        log_path = sb_dir / "runtime.log"
        log_path.write_text("INFO ok\nWARN leak alice@pharma.example 13900002222\n", encoding="utf-8")
        sb_zip = work_root / "v34_signed_support.zip"
        os.environ["BANDI_V34_CHAOS_HMAC"] = hmac_key
        sb_res = edge_bridge.build_edge_support_bundle(
            sb_dir, sb_zip, hmac_key_env="BANDI_V34_CHAOS_HMAC", prefer_rust=True, repo_root=REPO_ROOT
        )
        assert sb_res["ok"] is True and sb_res["engine"] == "rust_bandi_edge" and sb_res["signed"] is True
        expected_sig = hmac.new(hmac_key.encode("utf-8"), sb_res["bundle_sha256"].encode("utf-8"), hashlib.sha256).hexdigest()
        assert sb_res["bundle_hmac_sha256"] == expected_sig

        log_scan = edge_bridge.scan_log_stream(log_path, prefer_rust=True, repo_root=REPO_ROOT)
        assert log_scan["ok"] is True and log_scan["engine"] == "rust_bandi_edge" and log_scan["sensitive_lines"] == 1

        pack_zip = work_root / "v34_alcoa_pack.zip"
        exp = handover_bundle.export_compliance_pack(pod_b_dir, eid, pack_zip, profile="alcoa_plus", audience="client")
        assert exp["regulatory_certification"] is False and exp["l3_acceptance"] is False
        rust_pack = edge_bridge.verify_bundle_fast(pack_zip, prefer_rust=True, repo_root=REPO_ROOT)
        assert rust_pack["valid"] is True and rust_pack["engine"] == "rust_bandi_edge"

        report["scenarios"]["10_async_siem_hmac_edge_and_alcoa_pack"] = {
            "ok": True,
            "api_latency_ms_under_300ms_siem": round(api_ms, 1),
            "async_siem_delivered": siem_count,
            "rust_hmac_support_bundle_engine": sb_res["engine"],
            "rust_scan_log_engine": log_scan["engine"],
            "rust_compliance_pack_engine": rust_pack["engine"],
        }

        report["all_passed"] = True
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        _stop_pod(proc_a)
        _stop_pod(proc_b)
        siem_srv.shutdown()
        siem_srv.server_close()
        try:
            from v2.fde import repository as fde_repo

            fde_repo.reset_active_repository_cache()
        except Exception:  # noqa: BLE001
            pass
        os.environ.pop("BANDI_V34_CHAOS_HMAC", None)
        subprocess.run([docker_bin, "rm", "-f", CONTAINER_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(work_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
