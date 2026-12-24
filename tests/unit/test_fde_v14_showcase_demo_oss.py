"""v1.4.0 离线交互展示页、可探索架构图、一键零外部数据 Demo 沙箱与开源治理包测试。"""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from scripts import demo_v14_sandbox
from scripts import fde as fde_cli
from v2.fde import handover_bundle, handover_report, shadow_dogfood

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_demo_sandbox_prepare_cli_verification_and_fail_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    sandbox = tmp_path / "demo-sandbox"
    summary_file = tmp_path / "out" / "demo-summary.json"

    rc = fde_cli.main([
        "--json",
        "demo-prepare",
        "--sandbox",
        str(sandbox),
        "--summary-out",
        str(summary_file),
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    demo = out["demo"]
    local_paths = out["local_paths"]

    assert demo["schema_version"] == "fde-demo-sandbox-v1"
    assert demo["passed"] is True
    assert demo["steps_passed"] == demo["steps_total"] == 15
    assert demo["zero_external_customer_data"] is True
    assert demo["l3_acceptance"] is False
    assert demo["dba_reviewed"] is False
    assert demo["l3_real_acceptance_count"] == 0

    # 独立复验沙箱内产物
    html_path = Path(local_paths["html_report"])
    zip_path = Path(local_paths["handover_bundle"])
    assert html_path.is_file() and zip_path.is_file()
    hv = handover_report.verify_handover_report_html(html_path.read_text(encoding="utf-8"))
    assert hv["verified"] is True
    assert len(demo["verification"]["html_report_sha256"]) == 64
    assert demo["verification"]["html_report_sha256"] == hv["report_sha256"]
    assert handover_bundle.verify_handover_bundle(zip_path)["valid"] is True

    # 导出的脱敏摘要文件严禁泄露宿主机绝对路径或个人邮箱
    summary_raw = summary_file.read_text(encoding="utf-8")
    assert str(tmp_path) not in summary_raw
    assert str(REPO_ROOT) not in summary_raw
    assert not re.search(r"[A-Za-z]:\\", summary_raw)
    assert "@" not in summary_raw

    # 阴性对照：重复写入非空沙箱必须 fail-closed
    with pytest.raises(shadow_dogfood.DogfoodError) as ei:
        demo_v14_sandbox.prepare_demo_sandbox(REPO_ROOT, sandbox)
    assert ei.value.code == "sandbox_not_empty"


def test_offline_showcase_and_architecture_zero_external_links_and_honesty() -> None:
    pages = [
        REPO_ROOT / "docs" / "showcase" / "index.html",
        REPO_ROOT / "docs" / "showcase" / "architecture.html",
    ]
    for page in pages:
        assert page.is_file(), f"缺少展示页：{page}"
        html = page.read_text(encoding="utf-8")
        # 严格零外链（无外部 CDN / Google Fonts / 外部脚本 / 外部图片）
        assert not re.search(r'(?i)(src|href)\s*=\s*["\']\s*https?://', html), f"发现外部资源引用：{page}"
        assert not re.search(r"(?i)@import\s+url\s*\(\s*['\"]?https?://", html), f"发现外部样式导入：{page}"
        assert "fonts.googleapis.com" not in html.lower()
        assert "cdn.jsdelivr.net" not in html.lower()
        # 禁止泄露本机路径或真实邮箱
        assert not re.search(r"[A-Za-z]:\\", html)
        assert "38628" not in html
        # 必须显式保持诚实边界声明
        assert "l3_acceptance=false" in html
        assert "dba_reviewed=false" in html
        # 响应式防溢出与无斜体标题基线
        assert "overflow-x: clip" in html
        assert "font-style: normal" in html
        # 锁定 CSS token 体系
        assert ":root {" in html

    # index.html 必须包含策略仿真器、15 步自举账本、5 分钟 Demo 命令与指向架构图的相对链接
    index_html = pages[0].read_text(encoding="utf-8")
    assert 'id="simLevel"' in index_html
    assert 'id="dogfoodList"' in index_html
    assert "fde.py demo-prepare" in index_html
    assert 'href="architecture.html"' in index_html
    assert 'href="../../SECURITY.md"' in index_html
    assert 'href="../../CONTRIBUTING.md"' in index_html

    # architecture.html 必须包含缩放、分层高亮与 SVG 导出控件
    arch_html = pages[1].read_text(encoding="utf-8")
    assert 'id="archSvg"' in arch_html
    assert 'id="exportSvgBtn"' in arch_html
    assert 'data-layer="portal"' in arch_html
    assert 'href="index.html"' in arch_html


def test_oss_governance_and_demo_playbook_completeness() -> None:
    security_md = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    contributing_md = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    playbook_md = (REPO_ROOT / "docs" / "showcase" / "demo-playbook.md").read_text(encoding="utf-8")

    # SECURITY.md 覆盖双面隔离、密级闸、SSRF、凭据零落仓与漏洞披露
    assert "BANDI_STRICT_CLOUD_DATA_LEVEL=1" in security_md
    assert "169.254.0.0/16" in security_md
    assert "l3_acceptance=false" in security_md
    assert "Security Advisories" in security_md

    # CONTRIBUTING.md 覆盖 OpenSpec SDD、R1-R6 红线与门禁命令
    assert "OPENSPEC_TELEMETRY=0" in contributing_md
    assert "verify.py --level policy" in contributing_md
    assert "check_supply_chain.py" in contributing_md
    assert "dev_gate.py" in contributing_md

    # demo-playbook.md 覆盖一键沙箱、离线报告验真、双面隔离与清理步骤
    assert "fde.py demo-prepare" in playbook_md
    assert "handover-report-verify" in playbook_md
    assert "--portal-only" in playbook_md
    assert "l3_acceptance=false" in playbook_md
