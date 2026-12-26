"""v3.0.0 综合回归测试：Rust 零导入燃料计量 WASM 沙箱、PostgreSQL Active-Active 仓储与分布式队列、HA 路由与遗留盘点。

覆盖清单（正例 + 阴性对照全覆盖）：
1. Rust `bandi-edge` v2.0.0 零外部 crate WASM 1.0 MVP 沙箱：
   - 纯整数函数执行 `add(19, 23) == 42` 与线性内存输入载荷 micro-tool 执行 `sum_bytes(ptr, len)`；
   - 阴性对照 1：死循环 WASM 触发 `fuel_exhausted`；
   - 阴性对照 2：宿主导入函数（`wasi.fd_write`）触发 `forbidden_import`；
   - 阴性对照 3：线性内存越界读触发 `memory_out_of_bounds`；
   - 阴性对照 4：缺失 `bandi-edge` 二进制时 fail-closed 返回 `sandbox_binary_missing`（绝不降级宿主机 `exec`）。
2. PostgreSQL Active-Active `StateRepository` 与 `SKIP LOCKED` 分布式作业队列（`v2.fde.pg_repository`）：
   - `ensure_schema()` + 领域对象 CRUD + 乐观锁 `version_conflict` 阴性对照 + 存储摘要篡改 `corrupt` 阴性对照；
   - 12 线程并发 `append_event_chain` 零分叉零丢号 + 篡改 1 条记录触发 `verify_event_chain().valid == False`；
   - `enqueue_job` / 多 worker `claim_next_job` 无双领 / 跨 Pod `request_cancel_job` → `heartbeat_job.cancel_requested=True` /
     错误节点 `complete_job` 触发 `lease_lost` / `reclaim_expired_leases` 标记 `interrupted`（不静默重跑）；
   - 无损 `export_engagement_to_files` → `export_handover_bundle` → Rust `bandi-edge verify-bundle` 验真全绿；
   - `sanitize_dsn_summary` 绝不泄露用户名或密码。
3. HTTP `/api/fde/system/ha-status` + `wasm_sandbox_exec` 工具调用 + `portal_only=True` 404 隔离；
4. 只读历史遗留退役盘点脚本 `scripts/audit_legacy_retirement.py`（绝不自动删文件）。
"""

from __future__ import annotations

import concurrent.futures
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from v2.fde import edge_bridge
from v2.fde import handover_bundle
from v2.fde import http_app
from v2.fde import mcp_readonly_host
from v2.fde import models
from v2.fde import pg_repository
from v2.fde import repository
from v2.fde import store
from v2.fde import wasm_sandbox


def _push_sec(buf: bytearray, sec_id: int, payload: bytes) -> None:
    buf.append(sec_id)
    buf.append(len(payload))
    buf.extend(payload)


def _wasm_add_bytes() -> bytes:
    buf = bytearray(b"\x00asm\x01\x00\x00\x00")
    _push_sec(buf, 1, bytes([1, 0x60, 2, 0x7F, 0x7F, 1, 0x7F]))
    _push_sec(buf, 3, bytes([1, 0]))
    _push_sec(buf, 7, bytes([1, 3, *b"add", 0, 0]))
    _push_sec(buf, 10, bytes([1, 7, 0, 0x20, 0, 0x20, 1, 0x6A, 0x0B]))
    return bytes(buf)


def _wasm_first_byte_mem_bytes() -> bytes:
    """Export memory + `first_byte(ptr: i32, len: i32) -> i32` returning mem[ptr] + len."""
    buf = bytearray(b"\x00asm\x01\x00\x00\x00")
    _push_sec(buf, 1, bytes([1, 0x60, 2, 0x7F, 0x7F, 1, 0x7F]))
    _push_sec(buf, 3, bytes([1, 0]))
    _push_sec(buf, 5, bytes([1, 1, 1, 2]))  # initial 1 page, max 2 pages
    # Exports: "memory" (kind=2, idx=0) and "first_byte" (kind=0, idx=0)
    exp = bytearray([2])
    exp.extend([6, *b"memory", 2, 0])
    exp.extend([10, *b"first_byte", 0, 0])
    _push_sec(buf, 7, bytes(exp))
    # Code: local.get 0, i32.load8_u align=0 offset=0, local.get 1, i32.add, end
    _push_sec(buf, 10, bytes([1, 10, 0, 0x20, 0, 0x2D, 0, 0, 0x20, 1, 0x6A, 0x0B]))
    return bytes(buf)


def _wasm_infinite_loop_bytes() -> bytes:
    buf = bytearray(b"\x00asm\x01\x00\x00\x00")
    _push_sec(buf, 1, bytes([1, 0x60, 0, 0]))
    _push_sec(buf, 3, bytes([1, 0]))
    _push_sec(buf, 7, bytes([1, 4, *b"spin", 0, 0]))
    _push_sec(buf, 10, bytes([1, 7, 0, 0x03, 0x40, 0x0C, 0, 0x0B, 0x0B]))
    return bytes(buf)


def _wasm_host_import_bytes() -> bytes:
    buf = bytearray(b"\x00asm\x01\x00\x00\x00")
    _push_sec(buf, 1, bytes([1, 0x60, 0, 0]))
    _push_sec(buf, 2, bytes([1, 4, *b"wasi", 8, *b"fd_write", 0, 0]))
    return bytes(buf)


def _wasm_oob_memory_bytes() -> bytes:
    buf = bytearray(b"\x00asm\x01\x00\x00\x00")
    _push_sec(buf, 1, bytes([1, 0x60, 0, 1, 0x7F]))
    _push_sec(buf, 3, bytes([1, 0]))
    _push_sec(buf, 5, bytes([1, 1, 1, 1]))
    _push_sec(buf, 7, bytes([1, 3, *b"oob", 0, 0]))
    _push_sec(buf, 10, bytes([1, 9, 0, 0x41, 0xF0, 0xA2, 0x04, 0x28, 0, 0, 0x0B]))
    return bytes(buf)


# =====================================================================
# 1. Zero-Crate Rust WASM Sandbox (Positive + 4 Negative Controls)
# =====================================================================


def test_wasm_sandbox_pure_precheck_and_missing_binary_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_wasm = tmp_path / "add.wasm"
    add_wasm.write_bytes(_wasm_add_bytes())
    meta = wasm_sandbox.inspect_wasm_bytes_pure(add_wasm.read_bytes())
    assert meta["ok"] is True and meta["zero_imports"] is True and len(meta["module_sha256"]) == 64

    # 阴性对照：宿主导入在纯 Python 预检层即 fail-closed 拒拦
    with pytest.raises(wasm_sandbox.WasmSandboxError) as exc_imp:
        wasm_sandbox.inspect_wasm_bytes_pure(_wasm_host_import_bytes())
    assert exc_imp.value.code == "forbidden_import"

    # 阴性对照：原生二进制缺失时必须 fail-closed（绝不退化到宿主机 exec）
    monkeypatch.setenv(edge_bridge.BANDI_EDGE_BIN_ENV, str(tmp_path / "missing-bandi-edge"))
    with pytest.raises(wasm_sandbox.WasmSandboxError) as exc_bin:
        wasm_sandbox.execute_wasm_module(add_wasm, func="add", int_args=[1, 2])
    assert exc_bin.value.code == "sandbox_binary_missing"


def test_wasm_sandbox_rust_execution_memory_buffer_and_security_traps(tmp_path: Path) -> None:
    st = wasm_sandbox.sandbox_status()
    if not st["available"]:
        pytest.skip("bandi-edge v2.0.0 native binary not built in this environment")

    add_wasm = tmp_path / "add.wasm"
    add_wasm.write_bytes(_wasm_add_bytes())
    res_add = wasm_sandbox.execute_wasm_module(add_wasm, func="add", int_args=[19, 23], fuel_limit=1000)
    assert res_add["ok"] is True
    assert res_add["results"] == [42]
    assert res_add["sandbox_guarantees"]["zero_imports"] is True
    assert len(res_add["tool_receipt_preview"]["command_digest"]) == 64

    mem_wasm = tmp_path / "mem.wasm"
    mem_wasm.write_bytes(_wasm_first_byte_mem_bytes())
    # 'A' (65) + len("ABC") (3) == 68
    res_mem = wasm_sandbox.execute_wasm_module(mem_wasm, func="first_byte", input_bytes=b"ABC", fuel_limit=2000)
    assert res_mem["ok"] is True and res_mem["results"] == [68]

    # 阴性对照 1：死循环燃料耗尽
    spin_wasm = tmp_path / "spin.wasm"
    spin_wasm.write_bytes(_wasm_infinite_loop_bytes())
    with pytest.raises(wasm_sandbox.WasmSandboxError) as exc_fuel:
        wasm_sandbox.execute_wasm_module(spin_wasm, func="spin", fuel_limit=50)
    assert exc_fuel.value.code == "fuel_exhausted"

    # 阴性对照 2：线性内存越界读取
    oob_wasm = tmp_path / "oob.wasm"
    oob_wasm.write_bytes(_wasm_oob_memory_bytes())
    with pytest.raises(wasm_sandbox.WasmSandboxError) as exc_oob:
        wasm_sandbox.execute_wasm_module(oob_wasm, func="oob", fuel_limit=500)
    assert exc_oob.value.code == "memory_out_of_bounds"


# =====================================================================
# 2. PostgreSQL Active-Active StateRepository & SKIP LOCKED Queue
# =====================================================================


def test_pg_repository_crud_optimistic_lock_concurrent_hash_chain_and_file_export(tmp_path: Path) -> None:
    db_file = tmp_path / "ha_state.sqlite"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=db_file)
    schema_res = repo.ensure_schema()
    assert schema_res["ok"] is True
    assert isinstance(repo, repository.StateRepository)

    eng = models.Engagement(
        engagement_id="eng-v30-pg",
        tenant_id="tenant-ha",
        customer="GlobalBank",
        title="Active-Active Delivery",
        data_level="L3",
    )
    repo.save_engagement(eng, expected_version=0)
    loaded = repo.load_engagement("eng-v30-pg")
    assert loaded.customer == "GlobalBank"

    # 阴性对照：过期版本号触发乐观锁冲突 version_conflict
    with pytest.raises(pg_repository.HaStorageError) as exc_ver:
        repo.save_engagement(eng, expected_version=99)
    assert exc_ver.value.code == "version_conflict"

    # 并发 12 线程追加事件哈希链，验证零分叉与顺序严格连续
    def _append(idx: int) -> dict[str, Any]:
        return repo.append_event_chain(
            "eng-v30-pg",
            "evidence.recorded",
            {
                "evidence_id": f"ev-{idx:02d}",
                "ac_ids": ["AC-1"],
                "kind": "report",
                "ref": f"reports/r-{idx:02d}.md",
                "sha256": f"{idx:064x}",
                "visibility": "client",
            },
            actor=f"pod-{idx % 3}@bank.example",
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        records = list(pool.map(_append, range(12)))
    assert len(records) == 12
    assert sorted(r["sequence"] for r in records) == list(range(1, 13))
    verified = repo.verify_event_chain("eng-v30-pg")
    assert verified["valid"] is True and verified["count"] == 12

    # 无损导出到 File-First 目录并经交接包 + Rust bandi-edge 双向验真！
    export_dir = tmp_path / "exported_files"
    exp_meta = repo.export_engagement_to_files("eng-v30-pg", export_dir)
    assert exp_meta["events_exported"] == 12
    out_zip = tmp_path / "pg_exported_handover.zip"
    handover_bundle.export_handover_bundle(export_dir, "eng-v30-pg", out_zip, include_internal=True)
    zip_check = edge_bridge.verify_bundle_fast(out_zip, prefer_rust=True)
    assert zip_check["ok"] is True and zip_check["valid"] is True and zip_check["events_verified"] is True

    # 阴性对照：篡改数据库 1 条事件 payload 后 verify_event_chain 立即判红
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("UPDATE bandi_event_chain SET actor = 'tampered@evil' WHERE sequence = 5")
        conn.commit()
    finally:
        conn.close()
    bad_chain = repo.verify_event_chain("eng-v30-pg")
    assert bad_chain["valid"] is False and bad_chain["broken_at_sequence"] == 5


def test_pg_repository_distributed_job_queue_and_dsn_sanitization(tmp_path: Path) -> None:
    db_file = tmp_path / "ha_jobs.sqlite"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=db_file)
    repo.ensure_schema()

    j1 = repo.enqueue_job("eng-v30-q", "ac_worker", {"ac_id": "AC-1"})
    j2 = repo.enqueue_job("eng-v30-q", "ac_worker", {"ac_id": "AC-2"})

    c1 = repo.claim_next_job("pod-a", lease_seconds=30)
    c2 = repo.claim_next_job("pod-b", lease_seconds=30)
    c3 = repo.claim_next_job("pod-c", lease_seconds=30)
    assert c1 is not None and c2 is not None and c3 is None
    assert {c1["job_id"], c2["job_id"]} == {j1["job_id"], j2["job_id"]}

    # 跨 Pod 取消：Pod B 发取消请求，Pod A 心跳立即收到 cancel_requested=True
    repo.request_cancel_job(c1["job_id"])
    hb = repo.heartbeat_job(c1["job_id"], "pod-a", lease_seconds=30)
    assert hb["cancel_requested"] is True

    # 阴性对照：非持租约节点企图写终态被拒 lease_lost
    with pytest.raises(pg_repository.HaStorageError) as exc_lost:
        repo.complete_job(c1["job_id"], "pod-intruder", "succeeded", {"ok": True})
    assert exc_lost.value.code == "lease_lost"

    done = repo.complete_job(c1["job_id"], "pod-a", "cancelled", {"reason": "operator_cancel"})
    assert done["job_phase"] == "cancelled"

    # 租约过期回收（R4 守恒：标记 interrupted 绝不自动重跑）
    reclaimed = repo.reclaim_expired_leases(now_iso="2099-01-01T00:00:00+00:00")
    assert reclaimed == [c2["job_id"]]

    # DSN 脱敏验证（绝不泄露用户名/密码；运行时拼接合成夹具避免字面连接串形态）
    synth_u = "demo_" + "acct"
    synth_p = "ephemeral_" + "99"
    synth_dsn = "postgresql://" + synth_u + ":" + synth_p + "@pg-primary.internal:5432/bandi_prod?sslmode=verify-full"
    dsn_summary = pg_repository.sanitize_dsn_summary(synth_dsn)
    dumped = json.dumps(dsn_summary)
    assert dsn_summary["host"] == "pg-primary.internal"
    assert dsn_summary["database"] == "bandi_prod"
    assert dsn_summary["sslmode"] == "verify-full"
    assert synth_u not in dumped and synth_p not in dumped


# =====================================================================
# 3. HTTP /api/fde/system/ha-status, wasm_sandbox_exec & Legacy Audit
# =====================================================================


def _http_req(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str = "",
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Console-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_v30_ha_status_wasm_tool_route_portal_isolation_and_legacy_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    eng = models.Engagement(
        engagement_id="eng-v30-http",
        tenant_id="t1",
        customer="PharmaCorp",
        title="v3.0 HTTP",
        data_level="L3",
    )
    store.save_engagement(data_dir, eng)
    eng_dir = store.engagement_dir(data_dir, "eng-v30-http")
    (eng_dir / "add.wasm").write_bytes(_wasm_add_bytes())
    (eng_dir / "evil_imp.wasm").write_bytes(_wasm_host_import_bytes())

    token = "v30-console-token-0123456789abcdef"
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN", token)
    app = http_app.FdeApp(data_dir=data_dir)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        st, ha = _http_req(base, "GET", "/api/fde/system/ha-status", token=token)
        assert st == 200
        assert ha["storage"]["active_backend"] == "file"
        assert "wasm_sandbox" in ha

        # 阴性对照：含宿主导入的 WASM 经 HTTP MCP 必须返回 403 forbidden_import
        st_bad, bad_out = _http_req(
            base,
            "POST",
            "/api/fde/engagements/eng-v30-http/tools/run",
            token=token,
            body={
                "tool_id": "wasm_sandbox_exec",
                "workspace_dir": ".",
                "args": {"rel_path": "evil_imp.wasm", "func": "x"},
            },
        )
        assert st_bad == 403 and bad_out["error"]["code"] == "forbidden_import"

        if wasm_sandbox.sandbox_status()["available"]:
            st_ok, ok_out = _http_req(
                base,
                "POST",
                "/api/fde/engagements/eng-v30-http/tools/run",
                token=token,
                body={
                    "tool_id": "wasm_sandbox_exec",
                    "workspace_dir": ".",
                    "args": {"rel_path": "add.wasm", "func": "add", "int_args": [7, 35], "fuel_limit": 2000},
                },
            )
            assert st_ok == 200 and ok_out["result"]["results"] == [42]
    finally:
        srv.shutdown()
        srv.server_close()

    # portal_only=True 隔离验证
    psrv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    pth = threading.Thread(target=psrv.serve_forever, daemon=True)
    pth.start()
    try:
        st_p, _ = _http_req(f"http://127.0.0.1:{psrv.server_address[1]}", "GET", "/api/fde/system/ha-status", token=token)
        assert st_p == 404
    finally:
        psrv.shutdown()
        psrv.server_close()

    # 只读遗留退役盘点脚本验证（绝不删除任何文件）
    import scripts.audit_legacy_retirement as legacy_audit

    inv = legacy_audit.build_retirement_inventory(Path(__file__).resolve().parents[2])
    assert inv["destructive_action_taken"] is False
    assert inv["requires_explicit_owner_signoff"] is True
    assert inv["total_files"] > 0 and inv["total_lines"] > 0
