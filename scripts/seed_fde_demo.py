"""Seed synthetic FDE demo engagements for the read-only workspace.

Not customer data. Safe to re-run (idempotent per engagement id).
"""
from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models, store


def main(data_dir: Path) -> None:
    examples = [
        {
            "e": models.Engagement(
                tenant_id="demo", engagement_id="gov-doc-review",
                customer="某市政数局", title="政务材料完整性预检", stage="design",
                data_level="L2",
            ),
            "ard": models.ARD(
                engagement_id="gov-doc-review", version=2,
                problem="窗口人员逐件核对材料，漏项返工多。",
                scope="对申报材料做只读完整性检查，输出缺项和引用依据。",
                non_goals=("不自动审批", "不写回业务系统"),
                acceptance=(
                    models.AcceptanceCriterion("AC-1", "识别申报材料缺项", "业务专家抽 20 件复核"),
                    models.AcceptanceCriterion("AC-2", "每条缺项给出原文依据", "点击证据可定位到材料页"),
                    models.AcceptanceCriterion("AC-3", "无权限材料不出现在结果", "越权用例 100% 拒绝"),
                ),
                assumptions=(
                    {"text": "客户可提供脱敏样本", "owner": "客户 DRI", "validate_by": "2026-12-20"},
                ),
                status="locked",
            ),
            "evidence": (
                models.Evidence("ev-1", "gov-doc-review", ("AC-1",), "eval", "eval/run-04.json", "a" * 64),
                models.Evidence("ev-2", "gov-doc-review", ("AC-2",), "review", "review/dri-notes.md", "b" * 64),
            ),
            "packet": models.GoLivePacket("gov-doc-review", status="ready", evidence_ids=("ev-1", "ev-2")),
        },
        {
            "e": models.Engagement(
                tenant_id="demo", engagement_id="bank-index",
                customer="某城商行", title="核心报表慢查询优化", stage="prove",
                data_level="L2",
            ),
            "ard": models.ARD(
                engagement_id="bank-index", version=3,
                problem="月末报表查询超时，人工等待长。",
                scope="只读分析 schema/慢查询/执行计划，给出索引建议和验证脚本。",
                non_goals=("不执行 DDL", "不连接生产写库"),
                acceptance=(
                    models.AcceptanceCriterion("AC-1", "复现 Top 20 慢查询", "在隔离库回放并记录耗时"),
                    models.AcceptanceCriterion("AC-2", "每条索引建议有执行计划依据", "DBA 逐条复核"),
                ),
                assumptions=(
                    {"text": "可提供只读执行计划", "owner": "DBA", "validate_by": "2026-12-18"},
                ),
                status="locked",
            ),
            "evidence": (
                models.Evidence("ev-1", "bank-index", ("AC-1",), "eval", "eval/slow-20.json", "c" * 64),
                models.Evidence("ev-2", "bank-index", ("AC-2",), "explain", "explain/q1.txt", "d" * 64),
            ),
            "packet": models.GoLivePacket("bank-index", status="ready", evidence_ids=("ev-1", "ev-2")),
        },
        {
            "e": models.Engagement(
                tenant_id="demo", engagement_id="manufacturing-kb",
                customer="某装备制造集团", title="设备手册知识问答", stage="discovery",
                data_level="L1",
            ),
            "ard": None,
            "evidence": (),
            "packet": None,
        },
    ]
    for item in examples:
        store.save_engagement(data_dir, item["e"])
        if item["ard"] is not None:
            store.save_ard(data_dir, item["ard"])
        for ev in item["evidence"]:
            store.save_evidence(data_dir, ev)
        if item["packet"] is not None:
            store.save_packet(data_dir, item["packet"])
    print(f"seeded {len(examples)} synthetic engagements under {data_dir}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "var")
