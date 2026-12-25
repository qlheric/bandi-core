"""TASK-103：FDE 内部工作台展示 Discovery / 能力矩阵 / 交接演练三块派生门禁（静态守护）。

只做源码级语义核对（不跑浏览器）：核对 types.ts 的 gates 类型与 TASK-102 的响应一致，
App.tsx 只认 ``ready === true && status === 'ready'`` 才 READY，null / blocked / corrupt
不得显示成通过且阻塞原因不隐藏。

参照 ``tests/unit/test_cr_policy_surface.py``：同样是静态读文件，不重复跑业务测试。
本文件读的是**去掉注释后的源码**，避免注释里写“禁止把 present 当 READY”反而被扫成违规。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

UI_SRC = REPO_ROOT / "fde-ui" / "src"
TYPES_TS = UI_SRC / "types.ts"
APP_TSX = UI_SRC / "App.tsx"
STYLES_CSS = UI_SRC / "styles.css"


def _strip_comments(text: str) -> str:
    """去掉 /* */ 块注释与行首/空白后的 // 行注释（注释里写“禁止 xxx”不算使用）。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def _types() -> str:
    return _strip_comments(TYPES_TS.read_text(encoding="utf-8"))


def _app() -> str:
    """去掉注释后的 FDE UI TSX 全量源码（含 App.tsx、components/、views/）。"""
    files = sorted(UI_SRC.rglob("*.tsx"))
    return "\n".join(_strip_comments(p.read_text(encoding="utf-8")) for p in files)


# ================================================================ A. types.ts

def test_types_declare_gate_status_and_three_blocks() -> None:
    """三状态 + 三块门禁类型，键名与 v2/fde/api.py 的 gates 响应一致。"""
    types = _types()
    assert "export type GateStatus = 'ready' | 'blocked' | 'corrupt'" in types
    for name in ("DiscoveryGate", "CapabilityGate", "HandoverGate", "Gates"):
        assert f"interface {name}" in types, name
    # 固定三键：discovery / capability / handover（块可为 null）
    gates_block = re.search(r"interface Gates \{(.*?)\n\}", types, re.S)
    assert gates_block, "Gates 接口缺失"
    body = gates_block.group(1)
    for key in ("discovery", "capability", "handover"):
        assert f"{key}:" in body, key
    assert body.count("| null") == 3


def test_types_common_fields_and_optional_counts() -> None:
    """共同字段（present / latest_version / status / ready / blocked_reasons）+ 各块可选计数。"""
    types = _types()
    base = re.search(r"interface GateSummary \{(.*?)\n\}", types, re.S)
    assert base, "GateSummary 公共字段接口缺失"
    base_body = base.group(1)
    for field in ("present: true", "latest_version: number | null", "status: GateStatus",
                  "ready: boolean", "blocked_reasons: string[]"):
        assert field in base_body, field
    # 三块必须继承公共字段，而不是各自重复（防止字段漂移）
    for name in ("DiscoveryGate", "CapabilityGate", "HandoverGate"):
        assert f"interface {name} extends GateSummary" in types, name
    # 各块专属字段（corrupt 时缺省 ⇒ 可选）
    expectations = {
        "DiscoveryGate": ("missing_required_roles?: string[]", "outcome_metrics_count?: number"),
        "CapabilityGate": ("role_count?: number", "capability_count?: number",
                           "passed_count?: number", "roles_without_passing?: string[]"),
        "HandoverGate": ("missing_actions?: string[]", "evidence_count?: number"),
    }
    for name, fields in expectations.items():
        block = re.search(rf"interface {name} extends GateSummary \{{(.*?)\n\}}", types, re.S)
        assert block, name
        for field in fields:
            assert field in block.group(1), (name, field)


def test_summary_and_detail_both_carry_gates() -> None:
    types = _types()
    for name in ("EngagementSummary", "EngagementDetail"):
        block = re.search(rf"interface {name} \{{(.*?)\n\}}", types, re.S)
        assert block, name
        assert "gates: Gates" in block.group(1), name
    # 旧字段保留（不得为了接门禁删 readiness / lifecycle）
    summary = re.search(r"interface EngagementSummary \{(.*?)\n\}", types, re.S).group(1)
    for kept in ("readiness: Readiness", "lifecycle: LifecycleProjection",
                 "next_action: string", "packet_status:"):
        assert kept in summary, kept


# ================================================================ B. App.tsx

def test_app_reads_all_three_gates() -> None:
    app = _app()
    for access in ("gates.discovery", "gates.capability", "gates.handover"):
        assert access in app, access
    # 旧响应没有 gates 时容错为三块 null，不崩
    assert "detail.gates ?? EMPTY_GATES" in app
    assert "const EMPTY_GATES: Gates = { discovery: null, capability: null, handover: null }" in app


def test_app_ready_requires_ready_flag_and_status() -> None:
    """唯一 READY 口径：status === 'ready' 且 ready === true；两者缺一不可。"""
    app = _app()
    assert "if (gate.status === 'ready' && gate.ready === true) return 'ready'" in app
    # 反向口径：blocked / corrupt 必须各有分支，且 corrupt 绝不落到 ready
    assert "if (gate.status === 'corrupt') return 'corrupt'" in app
    assert "return 'blocked'" in app
    # 只有明确 ready 才 is-ok（blocked / corrupt / none 各有别的类）
    assert "if (phase === 'ready') return 'is-ok'" in app
    assert "if (phase === 'corrupt') return 'is-corrupt'" in app
    assert "if (phase === 'blocked') return 'is-blocked'" in app


def test_app_null_gate_is_not_started_not_ready() -> None:
    app = _app()
    assert "if (!gate) return 'none'" in app
    assert "none: '未开始'" in app
    # 交接演练 null 时明确写“未开始 / 未生成”，而不是 READY
    assert "交接恢复演练（{GATE_PHASE_TEXT[handoverPhase]}）" in app
    assert "未开始 / 未生成" in app


def test_app_blocked_and_corrupt_show_reasons_never_hidden() -> None:
    app = _app()
    assert "blocked: '受阻'" in app and "corrupt: '损坏'" in app
    assert "data-gate-phase={phase}" in app
    # 阻塞原因必须渲染出来（不能只留一个状态字）
    assert "gate?.blocked_reasons.join('、')" in app
    assert "门禁文件损坏（" in app
    # corrupt 的中文说明
    assert "门禁文件损坏" in app
    # 三块门禁都通过 GateRow 渲染（不只 Discovery）
    assert app.count("<GateRow ") == 3
    for label in ('label="Discovery"', 'label="岗位能力"', 'label="交接演练"'):
        assert label in app, label


def test_app_never_treats_present_or_version_as_ready() -> None:
    """关键反向语义：present / latest_version 只能做展示，不能决定 READY。"""
    app = _app()
    # 门禁判定的 ready 分支里不得出现 present / latest_version
    phase_fn = re.search(r"function gatePhase\(.*?\n\}", app, re.S)
    assert phase_fn, "gatePhase 缺失"
    body = phase_fn.group(0)
    assert "present" not in body
    assert "latest_version" not in body
    # 不出现“有文件就算通过”或“有版本号就 is-ok”的写法
    for forbidden in ("gate.present", "gate?.present", "present ? 'is-ok'",
                      "latest_version ? 'is-ok'", "latest_version > 0 ? 'OK'"):
        assert forbidden not in app, forbidden
    # 版本号只用于展示，且渲染处必须在 ready 守卫内（向上 3 行内出现 'ready'）
    lines = app.splitlines()
    hits = [(i, ln) for i, ln in enumerate(lines) if "latest_version" in ln
            and "latest_version:" not in ln]
    assert hits, "应展示 v<latest_version>"
    for index, line in hits:
        window = "\n".join(lines[max(0, index - 3): index + 1])
        assert "'ready'" in window, (index + 1, line)


def test_app_handover_panel_marks_drill_gate() -> None:
    """交接准备模块：交接恢复演练按同一语义标注，并保留原有签字/overdue 警告。"""
    app = _app()
    handover_panel = re.search(r'<WorkspaceModule[^>]*id="module-handover".*?</WorkspaceModule>', app, re.S)
    assert handover_panel, "交接准备模块（module-handover）缺失"
    block = handover_panel.group(0)
    assert "交接恢复演练" in block
    assert "gateItemClass(gates.handover)" in block
    assert "missing_actions" in block
    assert "evidence_count" in block
    # 旧内容保留
    assert "GoLivePacket" in block
    assert "客户 owner 签字" in block
    assert "紧急变更复盘逾期" in app
    assert "detail.readiness.emergency_overdue" in app


def test_app_list_shows_pending_gates_without_layout_change() -> None:
    """列表页补充“门禁未过”提示；只列已存在且未通过的，不刷屏、不改栅格。"""
    app = _app()
    assert "pendingGateLabels(item.gates)" in app
    assert "门禁未过：" in app
    # 未开始不列出（next_action 已由 API 提示补齐）
    pending = re.search(r"function pendingGateLabels\(.*?\n\}", app, re.S)
    assert pending
    body = pending.group(0)
    assert "phase === 'blocked' || phase === 'corrupt'" in body
    # 列表行仍只有原来五个子节点（未加列）
    row = re.search(r"<button\s+className=\{`row .*?</button>", app, re.S)
    assert row, "列表行缺失"
    assert row.group(0).count("row__next") == 1


def test_app_gate_metrics_are_counts_only() -> None:
    """可选计数只做补充展示，不在 corrupt 时显示（避免用缺省字段推断状态）。"""
    app = _app()
    for needle in ("passed_count", "capability_count", "roles_without_passing",
                   "missing_required_roles", "outcome_metrics_count",
                   "missing_actions", "evidence_count"):
        assert needle in app, needle
    metrics = re.search(r"function gateMetrics\(.*?\n\}", app, re.S)
    assert metrics
    assert metrics.group(0).count("if (!gate || gate.status === 'corrupt') return []") == 3


def test_styles_have_gate_phase_classes() -> None:
    """新增门禁样式：四态各有类，且只有 ready 用绿色变量。"""
    css = STYLES_CSS.read_text(encoding="utf-8")
    for cls in (".gate-item--ready", ".gate-item--blocked", ".gate-item--corrupt",
                ".gate-item--none", ".row__gates", ".checklist li.is-blocked",
                ".checklist li.is-corrupt"):
        assert cls in css, cls
    ready_rule = re.search(r"\.gate-item--ready \{[^}]*\}", css)
    assert ready_rule and "var(--green)" in ready_rule.group(0)
    # 旧的全局 checklist is-ok 仍在（其它面板继续用）
    assert ".checklist li.is-ok::before" in css


# ================================================================ C. 契约不漂移

def test_gate_type_fields_match_backend_keys() -> None:
    """types.ts 的字段名必须与后端 gates 摘要的 JSON 键逐一对得上（防拼写漂移）。"""
    from v2.fde import api

    corrupt = api._corrupt_gate()
    assert set(corrupt) == {"present", "latest_version", "status", "ready", "blocked_reasons"}
    assert corrupt["status"] == "corrupt" and corrupt["ready"] is False

    types = _types()
    for key in corrupt:
        assert f"{key}:" in types, key

    # 三块专属计数字段名必须出现在对应类型里（后端只在 ready/blocked 时给）
    import inspect
    src = inspect.getsource(api)
    for key in ("missing_required_roles", "outcome_metrics_count", "role_count",
                "capability_count", "passed_count", "roles_without_passing",
                "missing_actions", "evidence_count"):
        assert f'"{key}"' in src, key
        assert f"{key}?:" in types, key
