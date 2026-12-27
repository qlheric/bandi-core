"""v3.6.0 Phase 1 单元测试：统一声明式持久化状态层（state_io）、pg_schema 向后兼容回导与注册表迁移。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import pytest

from v2.fde import (
    pg_repository as fde_pg_repo,
    pg_schema,
    pg_snapshot,
    repository as fde_repo,
    state_io,
    writer as fde_writer,
)


def test_pg_schema_reexports_are_100_percent_backwards_compatible() -> None:
    """pg_repository.py 拆出 pg_schema.py 后所有既有常量与异常符号 100% 保持同对象引用。"""
    for sym in (
        "STORAGE_BACKEND_ENV",
        "POSTGRES_DSN_ENV",
        "SCHEMA_VERSION",
        "LOGICAL_BACKUP_TABLES",
        "LOGICAL_BACKUP_EXCLUDED_NAMESPACES",
        "POSTGRES_DDL_STATEMENTS",
        "HaStorageError",
        "sanitize_dsn_summary",
    ):
        assert getattr(fde_pg_repo, sym) is getattr(pg_schema, sym)


def test_persistent_state_registry_uniqueness_and_coverage_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """注册表 domain_id / namespace 唯一且 ha_domain_coverage_report 如实汇报零共享盘就绪态。"""
    domain_ids = [s.domain_id for s in state_io.PERSISTENT_STATE_REGISTRY]
    namespaces = [s.namespace for s in state_io.PERSISTENT_STATE_REGISTRY]
    assert len(domain_ids) == len(set(domain_ids)) >= 33
    assert len(namespaces) == len(set(namespaces))

    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "file")
    monkeypatch.delenv("BANDI_BLOB_BACKEND", raising=False)
    rep_file = state_io.ha_domain_coverage_report(tmp_path)
    assert rep_file["coverage_percent"] == 100.0
    assert rep_file["remaining_local_only_domains"] == []
    assert rep_file["zero_shared_disk_ready"] is False
    assert set(rep_file["blob_offloaded_domains"]) >= {
        "portal_upload",
        "external_receipts_raw",
        "ac_run_artifacts",
    }

    rep_ha = state_io.ha_domain_coverage_report(
        tmp_path,
        env={
            "BANDI_STORAGE_BACKEND": "postgres",
            "BANDI_BLOB_BACKEND": "s3",
            "BANDI_S3_ENDPOINT": "http://127.0.0.1:9000",
            "BANDI_S3_BUCKET": "bandi-ha-blobs",
        },
    )
    assert rep_ha["zero_shared_disk_ready"] is True
    assert rep_ha["total_persistent_domains"] == rep_ha["ha_wired_domains"]


def test_state_io_dual_mode_json_raw_stream_and_blob_tamper_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在 File-First 与 SQLite-HA 双模式下验证 JSON/原始字节/JSONL 并发追加与 Blob 篡改 fail-closed。"""
    # 1) File-First 模式
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    dd_file = tmp_path / "file_mode"
    dd_file.mkdir()
    doc_path = dd_file / "fde" / "engagements" / "e1" / "solution-manifest.json"
    state_io.write_json_doc(
        dd_file,
        namespace="solution_manifest",
        doc_key="e1",
        engagement_id="e1",
        file_path=doc_path,
        payload={"engagement_id": "e1", "version": 1},
    )
    assert doc_path.is_file()
    assert state_io.read_json_doc(dd_file, namespace="solution_manifest", doc_key="e1", file_path=doc_path) == {
        "engagement_id": "e1",
        "version": 1,
    }

    # Blob 完整性篡改阴性对照（File-First）
    raw_file = dd_file / "fde" / "engagements" / "e1" / "external-receipts" / "raw" / "sample.json"
    raw_bytes = b'{"hello":"world"}\n'
    meta = state_io.put_verified_blob(
        dd_file,
        blob_namespace="external_receipts_raw",
        blob_key="e1/sample.json",
        raw_bytes=raw_bytes,
        file_path=raw_file,
    )
    assert state_io.get_verified_blob(
        dd_file,
        blob_namespace="external_receipts_raw",
        blob_key="e1/sample.json",
        expected_sha256=meta["sha256"],
        file_path=raw_file,
    ) == raw_bytes
    raw_file.write_bytes(b'{"hello":"tampered"}\n')
    with pytest.raises(state_io.StateIoError) as exc_tamper:
        state_io.get_verified_blob(
            dd_file,
            blob_namespace="external_receipts_raw",
            blob_key="e1/sample.json",
            expected_sha256=meta["sha256"],
            file_path=raw_file,
        )
    assert exc_tamper.value.code == "corrupt"

    # 2) SQLite-HA 模式：两个完全隔离空目录共享同一 HA 库，验证跨 Pod 漫游与并发 JSONL 追加
    ha_db = tmp_path / "shared_ha.sqlite3"
    pod_a = tmp_path / "pod_a_empty"
    pod_b = tmp_path / "pod_b_empty"
    pod_a.mkdir()
    pod_b.mkdir()
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(ha_db))
    fde_repo.reset_active_repository_cache()

    try:
        # Pod A 写入 JSON + 原始字节快照 + JSONL 流
        state_io.write_json_doc(
            pod_a,
            namespace="solution_manifest",
            doc_key="e-ha",
            engagement_id="e-ha",
            file_path=pod_a / "unused.json",
            payload={"engagement_id": "e-ha", "solution_name": "ZeroDisk"},
        )
        assert not (pod_a / "unused.json").exists()

        snap_bytes = b'{"bundle":"immutable","v":1}\n'
        snap_sha = state_io.write_raw_bytes_doc(
            pod_a,
            namespace="plugin_snapshot",
            doc_key=f"e-ha:{hashlib.sha256(snap_bytes).hexdigest()}",
            engagement_id="e-ha",
            file_path=pod_a / "unused_snap.json",
            raw_bytes=snap_bytes,
        )
        assert snap_sha == hashlib.sha256(snap_bytes).hexdigest()

        # 多线程并发追加 JSONL 流（检验 0 主键冲突、0 丢行）
        errors: list[Exception] = []

        def _worker(idx: int) -> None:
            try:
                state_io.append_jsonl_record(
                    pod_a if idx % 2 == 0 else pod_b,
                    namespace="poc_shadow_runs",
                    file_path=pod_a / "unused.jsonl",
                    record={"run_idx": idx, "seq": 999},
                    engagement_id="e-ha",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []

        # Pod B（完全不同的空目录）读取验证 100% 一致
        loaded = state_io.read_json_doc(
            pod_b,
            namespace="solution_manifest",
            doc_key="e-ha",
            file_path=pod_b / "unused.json",
        )
        assert loaded == {"engagement_id": "e-ha", "solution_name": "ZeroDisk"}
        loaded_raw = state_io.read_raw_bytes_doc(
            pod_b,
            namespace="plugin_snapshot",
            doc_key=f"e-ha:{snap_sha}",
            file_path=pod_b / "unused_snap.json",
        )
        assert loaded_raw == snap_bytes
        existed, rows = state_io.read_jsonl_records(
            pod_b,
            namespace="poc_shadow_runs",
            file_path=pod_b / "unused.jsonl",
            engagement_id="e-ha",
        )
        assert existed is True
        assert sorted(r["run_idx"] for r in rows) == list(range(12))
        assert all(r["seq"] == 999 for r in rows)
    finally:
        fde_repo.reset_active_repository_cache()


def test_migrate_file_to_ha_covers_registry_domains_and_raw_blobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 pg_snapshot.migrate_file_to_ha_repository 动态迁移新注册的 JSON/JSONL/原始字节域与重型 raw Blob。"""
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    src = tmp_path / "src_reg"
    src.mkdir()
    eid = "e-reg-mig"
    fde_writer.create_engagement(
        src,
        tenant_id="t-reg",
        engagement_id=eid,
        customer="注册表迁移验证客户",
        title="全量零共享盘迁移",
        data_level="L2",
    )
    eng_dir = src / "fde" / "engagements" / eid
    (eng_dir / "solution-manifest.json").write_text(
        json.dumps({"engagement_id": eid, "solution_name": "RxSuite"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (eng_dir / "shadow-runs.jsonl").write_text(
        json.dumps({"run_id": "sr-1", "passed": True}) + "\n",
        encoding="utf-8",
    )
    (src / "fde" / "agent-cards.json").write_text(
        json.dumps({"schema_version": "1.0", "cards": [{"agent_id": "a1"}]}),
        encoding="utf-8",
    )
    raw_dir = eng_dir / "external-receipts" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_payload = b'{"receipt_type":"DataQualityReceipt","verdict":"PASS"}\n'
    raw_sha = hashlib.sha256(raw_payload).hexdigest()
    (raw_dir / f"{raw_sha}.json").write_bytes(raw_payload)

    ha_db = tmp_path / "reg_mig.sqlite3"
    target_blobs = tmp_path / "target_blobs"
    repo = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    try:
        res = pg_snapshot.migrate_file_to_ha_repository(
            src,
            repo,
            target_data_dir=target_blobs,
            dry_run=False,
            verify=True,
        )
        assert res["ok"] is True and res["post_verify_passed"] is True
        assert res["migrated_counts_by_namespace"]["solution_manifest"] == 1
        assert res["migrated_counts_by_namespace"]["agent_cards"] == 1
        assert repo.get_document("solution_manifest", eid)["solution_name"] == "RxSuite"
        assert repo.get_document("agent_cards", "registry")["cards"][0]["agent_id"] == "a1"
        stream_rows, _ = repo.read_run_events_after(eid, "stream:poc_shadow_runs:default", after_seq=0)
        assert len(stream_rows) == 1 and stream_rows[0]["_item"]["run_id"] == "sr-1"
        staged_blob = target_blobs / "fde" / "blobs" / "external_receipts_raw" / eid / f"{raw_sha}.json"
        assert staged_blob.read_bytes() == raw_payload
    finally:
        repo.close()
