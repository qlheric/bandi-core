"""v1.7.0 专项测试：本地受控只读工具循环、深度双只读加速器与多渠道脱敏通知。"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import index_advisor  # noqa: E402
from v2.fde import local_executor  # noqa: E402
from v2.fde import local_readonly_tools  # noqa: E402
from v2.fde import sla_triage_accelerator  # noqa: E402
from v2.portal import notifier  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self._buf = io.BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


def _local_env() -> dict[str, str]:
    return {
        local_executor.LOCAL_LLM_BASE_URL_ENV: "http://127.0.0.1:8000/v1",
        local_executor.LOCAL_LLM_MODEL_ENV: "qwen2.5-coder-32b-airgap",
    }


def _seed_workspace(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "src").mkdir()
    (ws / "src" / "service.py").write_text(
        "def compute_sla():\n    # latency threshold 250ms\n    return 250\n",
        encoding="utf-8",
    )
    (ws / "config.json").write_text(
        json.dumps({"service": "orders", "slo_ms": 250, "readonly": True}),
        encoding="utf-8",
    )
    # 敏感文件（必须被工具沙箱屏蔽，绝不可被列出或读取）
    (ws / ".env").write_text("SECRET_DB_PASS=super-top-secret-value\n", encoding="utf-8")
    (ws / "prod.key").write_text("PRIVATE-KEY-MATERIAL\n", encoding="utf-8")
    (ws / "secrets.json").write_text('{"api_key":"never-leak"}', encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE-WORKSPACE-SECRET\n", encoding="utf-8")
    return ws, outside


# ---------------------------------------------------------------------------
# 1. 本地模型受控只读工具循环与沙箱安全红线
# ---------------------------------------------------------------------------
def test_v17_local_readonly_tool_loop_multiturn_and_evidence(tmp_path: Path) -> None:
    ws, _outside = _seed_workspace(tmp_path)
    seen_requests: list[dict[str, Any]] = []

    turns = [
        {
            "model": "qwen2.5-coder-32b-airgap",
            "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "list_files", "arguments": '{"glob_pattern":"*"}'},
                            }
                        ],
                    }
                }
            ],
        },
        {
            "model": "qwen2.5-coder-32b-airgap",
            "usage": {"prompt_tokens": 220, "completion_tokens": 40, "total_tokens": 260},
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_2",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":"src/service.py","start_line":1,"max_lines":20}',
                                },
                            },
                            {
                                "id": "call_3",
                                "type": "function",
                                "function": {
                                    "name": "search_text",
                                    "arguments": '{"query":"latency threshold"}',
                                },
                            },
                            {
                                "id": "call_4",
                                "type": "function",
                                "function": {
                                    "name": "check_json_file",
                                    "arguments": '{"path":"config.json"}',
                                },
                            },
                        ],
                    }
                }
            ],
        },
        {
            "model": "qwen2.5-coder-32b-airgap",
            "usage": {"prompt_tokens": 310, "completion_tokens": 80, "total_tokens": 390},
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "只读核查完成：src/service.py 与 config.json 的 SLO 均为 250ms。",
                    }
                }
            ],
        },
    ]

    def _opener(req: Any, timeout: float = 10.0) -> _FakeHTTPResponse:
        body = json.loads(req.data.decode("utf-8"))
        seen_requests.append(body)
        return _FakeHTTPResponse(turns[len(seen_requests) - 1])

    res = local_executor.run_local_readonly_tool_loop(
        "检查工作区内的 SLA 阈值配置",
        workspace=ws,
        executor_or_profile="worker:local-qwen-airgap",
        max_steps=6,
        env=_local_env(),
        opener=_opener,
    )

    assert res["success"] is True
    assert res["local_isolated"] is True
    assert res["readonly_only"] is True
    assert res["steps_used"] == 3
    assert res["tool_calls_count"] == 4
    assert len(res["output_sha256"]) == 64
    assert res["usage"]["total_tokens"] == 800
    assert res["artifacts"] == [".bandi/local-worker-output.md"]

    # 确认 list_files 绝未暴露 .env / prod.key / secrets.json
    second_turn_messages = seen_requests[1]["messages"]
    tool_msg_1 = json.loads(second_turn_messages[-1]["content"])
    assert tool_msg_1["ok"] is True
    assert "src/service.py" in tool_msg_1["files"]
    assert "config.json" in tool_msg_1["files"]
    assert ".env" not in tool_msg_1["files"]
    assert "prod.key" not in tool_msg_1["files"]
    assert "secrets.json" not in tool_msg_1["files"]

    # 确认隔离输出文件包含只读工具轨迹与 SHA-256，绝不含 .env 内容
    out_md = (ws / ".bandi" / "local-worker-output.md").read_text(encoding="utf-8")
    assert res["output_sha256"] in out_md
    assert "Readonly Tool Trace" in out_md
    assert "super-top-secret-value" not in out_md


def test_v17_local_readonly_tools_block_escape_secrets_write_and_step_limit(tmp_path: Path) -> None:
    ws, _outside = _seed_workspace(tmp_path)

    # 1) 路径穿越、绝对路径、Windows 盘符与敏感文件必须全部被沙箱拦截
    for bad_path, expected_code in (
        ("../outside.txt", "path_escape"),
        ("/etc/passwd", "path_escape"),
        ("C:\\Windows\\win.ini", "path_escape"),
        (".env", "sensitive_file_blocked"),
        ("prod.key", "sensitive_file_blocked"),
        ("secrets.json", "sensitive_file_blocked"),
    ):
        res = local_readonly_tools.execute_readonly_tool(ws, "read_file", {"path": bad_path})
        assert res["ok"] is False
        assert res["error_code"] == expected_code
        assert "super-top-secret-value" not in json.dumps(res)
        assert "OUTSIDE-WORKSPACE-SECRET" not in json.dumps(res)

    # 2) 非白名单写/命令工具直接 fail-closed 拦截
    def _write_tool_opener(_req: Any, timeout: float = 10.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_bad",
                                    "type": "function",
                                    "function": {"name": "run_shell", "arguments": '{"cmd":"rm -rf /"}'},
                                }
                            ],
                        }
                    }
                ]
            }
        )

    with pytest.raises(local_executor.LocalExecutorError) as exc_write:
        local_executor.run_local_readonly_tool_loop(
            "尝试调用非法工具",
            workspace=ws,
            env=_local_env(),
            opener=_write_tool_opener,
        )
    assert exc_write.value.code == "tool_not_allowed"

    # 通过 make_local_worker 启用只读工具模式时，异常被收敛为结构化失败且 reason_kind=tool_not_allowed
    worker = local_executor.make_local_worker(
        "worker:local-qwen-airgap",
        cwd=ws,
        enable_readonly_tools=True,
        env=_local_env(),
        opener=_write_tool_opener,
    )
    w_res = worker("尝试调用非法工具")
    assert w_res["success"] is False
    assert w_res["reason_kind"] == "tool_not_allowed"

    # 3) max_steps 步数熔断
    def _infinite_tool_opener(_req: Any, timeout: float = 10.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "usage": {"total_tokens": 50},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_loop",
                                    "type": "function",
                                    "function": {"name": "list_files", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ],
            }
        )

    with pytest.raises(local_executor.LocalExecutorError) as exc_steps:
        local_executor.run_local_readonly_tool_loop(
            "永远不收敛",
            workspace=ws,
            max_steps=2,
            env=_local_env(),
            opener=_infinite_tool_opener,
        )
    assert exc_steps.value.code == "step_limit_exceeded"

    # 4) token 上限熔断
    def _huge_token_opener(_req: Any, timeout: float = 10.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            {
                "usage": {"prompt_tokens": 400, "completion_tokens": 200, "total_tokens": 600},
                "choices": [{"message": {"role": "assistant", "content": "done"}}],
            }
        )

    with pytest.raises(local_executor.LocalExecutorError) as exc_tok:
        local_executor.run_local_readonly_tool_loop(
            "超限 token",
            workspace=ws,
            max_total_tokens=300,
            env=_local_env(),
            opener=_huge_token_opener,
        )
    assert exc_tok.value.code == "token_limit_exceeded"


# ---------------------------------------------------------------------------
# 2. 深度索引顾问：pg_stat_statements CSV/JSON、脱敏、写放大与存储上限排序
# ---------------------------------------------------------------------------
def test_v17_index_advisor_pg_stat_statements_ranking_redaction_and_cli(tmp_path: Path) -> None:
    csv_text = (
        "query,calls,total_exec_time_ms,shared_blks_read,shared_blks_hit,table_rows,existing_index_count,write_ratio\n"
        "\"SELECT * FROM orders WHERE tenant_id = 'alice@corp.com' AND status = 'paid' ORDER BY created_at DESC\",5000,120000,9000,1000,2000000,2,0.05\n"
        "\"SELECT * FROM events WHERE user_ip = '10.9.8.7' AND event_type = 'click'\",5000,120000,9000,1000,6000000,8,0.55\n"
        "\"DELETE FROM orders WHERE order_id = 999\",100,45000,100,100,2000000,2,0.1\n"
        "\"WITH cte AS (SELECT 1) UPDATE events SET flag = 1 WHERE id = 42\",10,9000,10,10,6000000,8,0.5\n"
    )
    schema = {
        "orders": {
            "row_estimate": 2_000_000,
            "columns": ["order_id", "tenant_id", "status", "created_at"],
            "indexes": [{"name": "pk_orders", "columns": ["order_id"]}],
        },
        "events": {
            "row_estimate": 6_000_000,
            "columns": ["id", "user_ip", "event_type", "flag"],
            "indexes": [{"name": f"idx_e_{i}", "columns": [f"c{i}"]} for i in range(8)],
        },
    }

    report = index_advisor.analyze_pg_stat_statements(
        csv_text,
        tables_schema=schema,
        max_storage_mb=150.0,
        top_n=10,
    )

    assert report["readonly_only"] is True
    assert report["l3_acceptance"] is False
    assert report["dba_reviewed"] is False
    assert report["summary"]["rejected_readonly_count"] == 2
    assert report["summary"]["recommendation_count"] == 2
    assert report["summary"]["total_redactions"] >= 4

    # 同样 120s 耗时，读多写少且索引少的 orders 应排在高写放大 events 之前
    recs = report["recommendations"]
    assert recs[0]["table"] == "orders"
    assert recs[0]["columns"] == ["tenant_id", "status", "created_at"]
    assert recs[0]["write_amplification_warning"] is False
    assert recs[0]["within_storage_limit"] is True

    assert recs[1]["table"] == "events"
    assert recs[1]["write_amplification_warning"] is True
    assert recs[1]["priority_score"] < recs[0]["priority_score"]
    # events 6M 行估算约 229MB，超出 150MB 剩余存储上限
    assert recs[1]["within_storage_limit"] is False

    # 严禁在输出中泄露明文邮箱或 IP
    dumped = json.dumps(report, ensure_ascii=False)
    assert "alice@corp.com" not in dumped
    assert "10.9.8.7" not in dumped

    # CLI 集成验证
    csv_path = tmp_path / "pg_stat.csv"
    schema_path = tmp_path / "schema.json"
    csv_path.write_text(csv_text, encoding="utf-8")
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "fde.py"),
            "--json",
            "index-stat-analyze",
            "--input",
            str(csv_path),
            "--schema",
            str(schema_path),
            "--max-storage-mb",
            "150",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_out = json.loads(proc.stdout)["index_stat_analysis"]
    assert cli_out["readonly_only"] is True
    assert cli_out["l3_acceptance"] is False
    assert cli_out["recommendations"][0]["table"] == "orders"


# ---------------------------------------------------------------------------
# 3. 深度 SLA 排障加速器：Nginx/Envoy/KV/JSONL 自动去 PII 日志流解析与 CLI
# ---------------------------------------------------------------------------
def test_v17_sla_triage_access_log_streams_redaction_and_cli(tmp_path: Path) -> None:
    baseline_logs = "\n".join(
        [
            '192.168.10.22 - ops@customer.com [25/Dec/2026:10:00:01 +0000] "GET /api/v1/orders/1001?token=secret123 HTTP/1.1" 200 512 rt=0.120 svc=order-api',
            'service=order-api endpoint=/api/v1/orders/1002?user=bob@corp.com status=200 latency_ms=115',
            json.dumps(
                {
                    "service": "order-api",
                    "endpoint": "/api/v1/orders/550e8400-e29b-41d4-a716-446655440000",
                    "status_code": 200,
                    "latency_ms": 130,
                }
            ),
        ]
    )
    current_logs = "\n".join(
        [
            '192.168.10.99 - vip@customer.com [25/Dec/2026:11:00:01 +0000] "GET /api/v1/orders/987654?token=Bearer_xyz HTTP/1.1" 504 0 rt=1.850 svc=order-api err=UPSTREAM_TIMEOUT',
            'service=order-api endpoint=/api/v1/orders/987655 status=503 latency_ms=1620 error_code=UPSTREAM_TIMEOUT client_ip=10.1.2.3 email=leaked@example.com',
            json.dumps(
                {
                    "service": "order-api",
                    "endpoint": "/api/v1/orders/111222?secret=abc",
                    "status": 502,
                    "request_time_s": 1.45,
                    "err_code": "UPSTREAM_TIMEOUT",
                }
            ),
            "unparseable-noise-line",
        ]
    )

    report = sla_triage_accelerator.analyze_sla_log_streams(
        baseline_log_text=baseline_logs,
        current_log_text=current_logs,
        latency_slo_ms=1000.0,
    )

    assert report["readonly_only"] is True
    assert report["l3_acceptance"] is False
    assert report["dba_reviewed"] is False
    assert report["severity"] == "critical"
    assert report["latency_drift_detected"] is True
    assert report["error_spike_detected"] is True
    assert set(report["ingestion"]["baseline"]["formats_detected"]) == {"access_log", "jsonl", "kv"}
    assert report["ingestion"]["current"]["parsed_lines"] == 3
    assert report["ingestion"]["current"]["skipped_lines"] == 1
    assert report["ingestion"]["current"]["redacted_pii_hits"] >= 3

    # 所有 3 条当前故障都应泛化合并到同一个 /api/v1/orders/:id 聚类下
    assert len(report["failure_clusters"]) == 1
    cluster = report["failure_clusters"][0]
    assert cluster["endpoint"] == "/api/v1/orders/:id"
    assert cluster["signature"] == "UPSTREAM_TIMEOUT"
    assert cluster["hits"] == 3

    dumped = json.dumps(report, ensure_ascii=False)
    for forbidden in ("192.168.10.99", "vip@customer.com", "leaked@example.com", "secret123", "Bearer_xyz", "987654"):
        assert forbidden not in dumped

    # CLI 集成验证
    base_file = tmp_path / "base.log"
    curr_file = tmp_path / "curr.log"
    base_file.write_text(baseline_logs, encoding="utf-8")
    curr_file.write_text(current_logs, encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "fde.py"),
            "--json",
            "sla-triage",
            "--baseline-log",
            str(base_file),
            "--current-log",
            str(curr_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_rep = json.loads(proc.stdout)["sla_triage"]
    assert cli_rep["severity"] == "critical"
    assert cli_rep["failure_clusters"][0]["endpoint"] == "/api/v1/orders/:id"


# ---------------------------------------------------------------------------
# 4. 多渠道脱敏通知适配器（飞书/企微/钉钉/通用 Webhook + SSRF + Fail-Open）
# ---------------------------------------------------------------------------
def test_v17_multichannel_notifier_payloads_ssrf_and_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifier, "NOTIFY_SENDER", None)

    captured: list[tuple[str, dict[str, Any]]] = []

    def _fake_opener(req: Any, timeout: float = 3.0) -> _FakeHTTPResponse:
        captured.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        return _FakeHTTPResponse({"ok": True}, status=200)

    env_all = {
        notifier.FEISHU_WEBHOOK_ENV: "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
        notifier.WECOM_WEBHOOK_ENV: "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo",
        notifier.DINGTALK_WEBHOOK_ENV: "https://oapi.dingtalk.com/robot/send?access_token=demo",
        notifier.GENERIC_WEBHOOK_ENV: "http://127.0.0.1:19999/webhook",
    }

    event = notifier.build_sanitized_event(
        engagement_id="eng-v17",
        action="go_live_business",
        object_id="apr_01_alice@corp.com",
        result="approved Bearer supersecret12345",
        actor_role="business",
    )
    # 二次脱敏擦除邮箱与 Bearer 令牌
    assert "alice@corp.com" not in event["object_id"]
    assert "supersecret12345" not in event["result"]

    rep = notifier.dispatch_desensitized_notification(event, env=env_all, opener=_fake_opener)
    assert rep["delivered"] is True
    assert rep["channels_attempted"] == ["feishu", "wecom", "dingtalk", "generic"]
    assert rep["channels_succeeded"] == ["feishu", "wecom", "dingtalk", "generic"]
    assert rep["channels_failed"] == []

    # 校验各通道协议体形状
    by_url = dict(captured)
    assert by_url[env_all[notifier.FEISHU_WEBHOOK_ENV]]["msg_type"] == "text"
    assert by_url[env_all[notifier.WECOM_WEBHOOK_ENV]]["msgtype"] == "text"
    assert by_url[env_all[notifier.DINGTALK_WEBHOOK_ENV]]["msgtype"] == "text"
    generic_body = by_url[env_all[notifier.GENERIC_WEBHOOK_ENV]]
    assert generic_body["schema_version"] == "bandi-desensitized-alert-v1"
    assert generic_body["event"]["engagement_id"] == "eng-v17"

    # SSRF / 元数据 IP / 非安全公网 HTTP / 内嵌凭据全部拒绝，不发起任何拨号
    dialed: list[str] = []

    def _never_dial(req: Any, timeout: float = 3.0) -> _FakeHTTPResponse:
        dialed.append(req.full_url)
        return _FakeHTTPResponse({}, status=200)

    env_ssrf = {
        notifier.FEISHU_WEBHOOK_ENV: "http://169.254.169.254/latest/meta-data/",
        notifier.WECOM_WEBHOOK_ENV: "http://[::ffff:169.254.169.254]/hook",
        notifier.DINGTALK_WEBHOOK_ENV: "http://hooks.example.com/plaintext",
        notifier.GENERIC_WEBHOOK_ENV: "https://user:pass@metadata.google.internal/hook",
    }
    ssrf_rep = notifier.dispatch_desensitized_notification(event, env=env_ssrf, opener=_never_dial)
    assert ssrf_rep["delivered"] is False
    assert ssrf_rep["channels_attempted"] == []
    assert set(ssrf_rep["channels_skipped_invalid"]) == {"feishu", "wecom", "dingtalk", "generic"}
    assert dialed == []

    # 单渠道异常时其余渠道仍可成功送达（严格 fail-open）
    def _partial_fail_opener(req: Any, timeout: float = 3.0) -> _FakeHTTPResponse:
        if "feishu" in req.full_url:
            raise OSError("feishu timeout")
        return _FakeHTTPResponse({"ok": True}, status=200)

    ok_ops = notifier.notify_ops_alert(
        engagement_id="eng-v17",
        category="sla_drift",
        object_id="patrol_01",
        severity="critical",
        summary_code="p95_breach",
        env={
            notifier.FEISHU_WEBHOOK_ENV: "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
            notifier.WECOM_WEBHOOK_ENV: "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo",
        },
        opener=_partial_fail_opener,
    )
    assert ok_ops is True

    # 全部渠道异常也不得抛异常
    def _all_fail_opener(_req: Any, timeout: float = 3.0) -> _FakeHTTPResponse:
        raise OSError("network down")

    assert (
        notifier.notify_ops_alert(
            engagement_id="eng-v17",
            category="approval_overdue",
            object_id="apr_99",
            severity="warn",
            summary_code="overdue_24h",
            env={notifier.WECOM_WEBHOOK_ENV: "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo"},
            opener=_all_fail_opener,
        )
        is False
    )
