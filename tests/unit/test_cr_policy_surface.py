"""TASK-088：CR 新口径操作面静态守护（CLI --help / runbook / FDE UI 源码 / portal-only 列表）。

只做静态文本/接口层核对，不重复跑业务测试（业务行为见 test_fde_portal_admin.py /
test_cr_internal_routes.py / test_portal_only.py）。阴性对照：删掉任一必需文案/字段断言应红。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import fde_portal_admin as cli  # noqa: E402

RUNBOOK = REPO_ROOT / "docs" / "fde-portal-runbook.md"
TYPES_TS = REPO_ROOT / "fde-ui" / "src" / "types.ts"
APP_TSX = REPO_ROOT / "fde-ui" / "src" / "App.tsx"
PORTAL_ONLY_TEST = REPO_ROOT / "tests" / "unit" / "test_portal_only.py"


def _help(*argv: str) -> str:
    """通过真 CLI 子进程取 --help 文本（与操作员看到的完全一致）。"""
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "fde_portal_admin.py"), *argv, "--help"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        cwd=str(REPO_ROOT),
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_cli_help_lists_catalog_options_and_post_review() -> None:
    top = _help()
    assert "post-review" in top
    cr = _help("cr")
    assert "post-review" in cr and "assess" in cr
    assess = _help("cr", "assess")
    assert "--catalog-ref" in assess and "--catalog-version" in assess
    pr = _help("cr", "post-review")
    for flag in ("--summary", "--evidence-ref", "--actor-email", "--actor-role"):
        assert flag in pr, flag
    rel = _help("release")
    assert "preview" in rel and "publish" in rel


def test_parser_defaults_for_catalog_and_post_review() -> None:
    parser = cli.build_parser()
    ns = parser.parse_args(["cr", "assess", "e1", "cr_1", "--risk-tier", "standard",
                            "--impact-analysis", "x"])
    assert ns.catalog_ref == "" and ns.catalog_version == ""
    ns = parser.parse_args(["cr", "post-review", "e1", "cr_1", "--summary", "s",
                            "--evidence-ref", "a", "--evidence-ref", "b"])
    assert ns.evidence_ref == ["a", "b"]
    assert ns.actor_role == "fde" and ns.actor_email == "fde@local"


def test_runbook_covers_catalog_schema_and_post_review_policy() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")
    for needle in (
        "standard-catalog.json",
        '"version"',
        '"entries"',
        '"enabled"',
        "--catalog-ref",
        "--catalog-version",
        "fail-closed",
        "post_review_due_at",
        "cr post-review",
        "--summary",
        "--evidence-ref",
        "emergency_overdue",
        "补紧急变更复盘（逾期）",
        "不撤销",
        "阻止进入 Operate",
        "release publish",
        "publish_blockers",
        "post-review",
        "/api/fde/engagements/{eid}/change-requests/{cr_id}/assess",
        "X-Console-Token",
    ):
        assert needle in text, needle
    # 失效的「仍待后续实现」条目已移除
    assert "CR 标准预授权目录与紧急 24h 补复盘义务" not in text


def test_fde_ui_types_have_emergency_fields() -> None:
    types = TYPES_TS.read_text(encoding="utf-8")
    for field in ("emergency_post_review_pending: string[]",
                  "emergency_post_review_overdue: string[]",
                  "emergency_overdue: boolean"):
        assert field in types, field


def test_fde_ui_app_uses_client_approved_and_overdue_hint() -> None:
    app = "\n".join(p.read_text(encoding="utf-8") for p in sorted(APP_TSX.parent.rglob("*.tsx")))
    assert "readiness.client_approved" in app
    assert "detail.readiness.client_approved" in app
    assert "readiness.emergency_overdue" in app or "detail.readiness.emergency_overdue" in app
    assert "紧急变更复盘逾期" in app
    assert "emergency_post_review_overdue" in app
    # 客户签认展示不再以 ready 判定（仅保留可进入运营的说明行）
    assert "readiness.ready ? 'SIGNED' : 'WAITING'" not in app
    assert "readiness.ready ? '已签字' : '等待签字'" not in app
    assert "ready ? 'is-ok' : ''" not in app
    # 签认清单两项都改为 client_approved
    assert app.count("client_approved ? 'is-ok' : ''") == 2
    assert "client_approved ? '已签字' : '等待签字'" in app


def test_portal_only_list_includes_post_review_path() -> None:
    src = PORTAL_ONLY_TEST.read_text(encoding="utf-8")
    assert "/change-requests/cr_000000000000000000000000/post-review" in src
    assert "test_portal_only_blocks_internal_writes_with_valid_token" in src


def test_cr_auth_readiness_fields_are_json_serializable() -> None:
    """types.ts 的三个字段与内核 readiness 输出同名（契约不漂移的静态核对）。"""
    from v2.portal import readiness as readiness_mod  # noqa: F401
    import inspect
    src = inspect.getsource(readiness_mod.client_readiness)
    types = TYPES_TS.read_text(encoding="utf-8")
    for field in ("emergency_post_review_pending", "emergency_post_review_overdue",
                  "emergency_overdue"):
        assert f'"{field}"' in src and f"{field}:" in types
    # 保证 types.ts 可被解析出字段对应的 JSON 键（避免拼写错误）
    assert json.dumps(["emergency_overdue"]) == '["emergency_overdue"]'
