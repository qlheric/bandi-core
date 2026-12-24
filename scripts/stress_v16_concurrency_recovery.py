"""v1.6.0 运行稳态压测套件：100 项目规模 + 跨线程锁序并发 + R4 中断恢复守卫。

全程在独立临时沙箱运行，零外部客户数据，退出自动清理临时目录。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.bridge import mapping as bridge_mapping  # noqa: E402
from v2.bridge import replay as bridge_replay  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import events as fde_events  # noqa: E402
from v2.fde import index_cache as fde_index  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import admin as portal_admin  # noqa: E402
from v2.portal import auth as portal_auth  # noqa: E402


def _bench_scale_and_index(base_dir: Path, engagement_count: int) -> dict[str, Any]:
    dd = base_dir / "scale"
    dd.mkdir(parents=True, exist_ok=True)
    levels = ("L1", "L2", "L3")

    t_seed0 = time.perf_counter()
    for i in range(engagement_count):
        eid = f"e-scale-{i:03d}"
        fde_writer.create_engagement(
            dd,
            tenant_id=f"t-{i % 5}",
            engagement_id=eid,
            customer=f"压测合成客户-{i:03d}",
            title=f"规模压测项目 {i:03d}",
            data_level=levels[i % 3],
        )
    seed_ms = round((time.perf_counter() - t_seed0) * 1000, 2)

    # 直读文件真源基准
    t_file0 = time.perf_counter()
    direct_rows = fde_api.list_engagements(dd)
    file_read_ms = round((time.perf_counter() - t_file0) * 1000, 2)

    # 重建 D-031 SQLite 只读索引后查询
    t_idx_build0 = time.perf_counter()
    rebuild = fde_index.rebuild_index(dd)
    idx_build_ms = round((time.perf_counter() - t_idx_build0) * 1000, 2)

    t_idx0 = time.perf_counter()
    indexed_rows = fde_api.list_engagements(dd)
    idx_read_ms = round((time.perf_counter() - t_idx0) * 1000, 2)

    verify_res = fde_index.verify_index_parity(dd)

    direct_pairs = [(r["engagement_id"], r["data_level"], r["stage"]) for r in direct_rows]
    indexed_pairs = [(r["engagement_id"], r["data_level"], r["stage"]) for r in indexed_rows]
    parity = (
        len(direct_rows) == engagement_count
        and direct_pairs == indexed_pairs
        and bool(verify_res.get("parity_ok"))
        and bool(verify_res.get("index_hit"))
    )

    return {
        "ok": parity,
        "engagement_count": engagement_count,
        "seed_ms": seed_ms,
        "file_read_ms": file_read_ms,
        "index_build_ms": idx_build_ms,
        "index_read_ms": idx_read_ms,
        "index_rows": int(rebuild.get("engagement_count") or 0),
        "in_sync": bool(verify_res.get("parity_ok")),
    }


def _bench_concurrency_and_lock_order(base_dir: Path, workers: int, writes_per_worker: int) -> dict[str, Any]:
    dd = base_dir / "concurrency"
    dd.mkdir(parents=True, exist_ok=True)
    eid = "e-conc-001"
    fde_writer.create_engagement(
        dd,
        tenant_id="t-conc",
        engagement_id=eid,
        customer="并发压测合成样本",
        title="事件账与 Portal 锁序压测",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        dd,
        eid,
        nda_ref="NDA-CONC",
        sow_ref="SOW-CONC",
        client_dri="dri@conc.local",
        compliance_path="offline",
    )
    ard = fde_writer.create_ard(
        dd,
        eid,
        problem="并发压力测试",
        scope="并发写入事件链与发布快照",
        non_goals=["不连接外部系统"],
        acceptance=[{"ac_id": "AC-1", "statement": "链不断裂", "verification": "verify_chain"}],
    )
    fde_writer.lock_ard(dd, eid, version=ard.version)
    portal_admin.publish_release(dd, eid, published_by="fde@local")

    errors: list[str] = []

    def _worker(wid: int) -> int:
        done = 0
        for step in range(writes_per_worker):
            fde_events.append_event(
                dd,
                eid,
                "evidence.recorded",
                {
                    "evidence_id": f"ev-w{wid}-s{step}",
                    "ac_ids": ["AC-1"],
                    "kind": "verification",
                    "ref": f"stress/w{wid}-s{step}.json",
                },
                actor=f"worker-{wid}@local",
            )
            if step % 2 == 0:
                portal_admin.publish_release(dd, eid, published_by=f"fde-{wid}@local")
            else:
                portal_auth.issue_invite(
                    dd,
                    engagement_id=eid,
                    email=f"rev-{wid}-{step}@client.local",
                    name=f"Rev {wid}",
                    role="client_reviewer",
                    created_by="fde@local",
                )
            done += 1
        return done

    t0 = time.perf_counter()
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_worker, w) for w in range(workers)]
        for fut in as_completed(futs):
            try:
                completed += fut.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{type(exc).__name__}: {exc}")
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

    ev_rows = fde_events.load_events(dd, eid)
    chain_ok = fde_events.verify_events(ev_rows, eid)
    expected_min = workers * writes_per_worker
    ok = (
        len(errors) == 0
        and completed == expected_min
        and bool(chain_ok)
        and len(ev_rows) >= expected_min
    )
    return {
        "ok": ok,
        "workers": workers,
        "operations_completed": completed,
        "errors": errors,
        "elapsed_ms": elapsed_ms,
        "events_count": len(ev_rows),
        "chain_ok": bool(chain_ok),
    }


def _verify_r4_outcome_unknown_recovery_guard() -> dict[str, Any]:
    """验证 R4 红线：中断失联导致的 outcome_unknown 映射为 acknowledged 且禁止无证据越权转移。"""
    mapped_dispatch_state = bridge_mapping.RUN_TO_DISPATCH_STATUS.get("outcome_unknown")
    mapping_ok = mapped_dispatch_state == "acknowledged"

    # 阴性对照：无 evidence_ref 试图离开 outcome_unknown 必须被读侧红旗检出
    bad_doc = {
        "run": {
            "status": "completed",
            "audit": [
                {
                    "seq": 1,
                    "ts_ms": 1735084800000,
                    "type": "state_transition",
                    "payload": {
                        "from": "outcome_unknown",
                        "to": "completed",
                        "actor": "auto-retry",
                        "cause": "attempt_without_evidence",
                    },
                }
            ],
        }
    }
    flagged_bad = bridge_replay.unresolved_unknown_evidence(bad_doc)
    blocked_without_evidence = len(flagged_bad) == 1

    # 正例对照：带外部对账 evidence_ref 才允许离开 outcome_unknown
    good_doc = {
        "run": {
            "status": "completed",
            "audit": [
                {
                    "seq": 1,
                    "ts_ms": 1735084800000,
                    "type": "state_transition",
                    "payload": {
                        "from": "outcome_unknown",
                        "to": "completed",
                        "actor": "fde-lead",
                        "cause": "reconciled_by_operator",
                        "evidence_ref": "reconcile/receipt-001.json",
                    },
                }
            ],
        }
    }
    flagged_good = bridge_replay.unresolved_unknown_evidence(good_doc)
    allowed_with_evidence = len(flagged_good) == 0

    ok = mapping_ok and blocked_without_evidence and allowed_with_evidence
    return {
        "ok": ok,
        "mapped_dispatch_status": mapped_dispatch_state,
        "blocked_without_evidence": blocked_without_evidence,
        "allowed_with_evidence": allowed_with_evidence,
    }


def run_stress_suite(
    *,
    engagements: int = 100,
    workers: int = 6,
    writes_per_worker: int = 5,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="bandi-v16-stress-") as td:
        root = Path(td)
        scale = _bench_scale_and_index(root, engagements)
        conc = _bench_concurrency_and_lock_order(root, workers, writes_per_worker)
        r4 = _verify_r4_outcome_unknown_recovery_guard()
        passed = bool(scale["ok"] and conc["ok"] and r4["ok"])
        return {
            "schema_version": "fde-v16-stress-v1",
            "passed": passed,
            "zero_external_customer_data": True,
            "scale_index_parity": scale,
            "concurrency_lock_order": conc,
            "r4_recovery_guard": r4,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v1.6.0 100 项目规模、并发锁序与 R4 恢复压测套件")
    parser.add_argument("--engagements", type=int, default=100)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--writes-per-worker", type=int, default=5)
    args = parser.parse_args(argv)
    report = run_stress_suite(
        engagements=max(10, args.engagements),
        workers=max(2, args.workers),
        writes_per_worker=max(2, args.writes_per_worker),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
