"""交付证据环境真伪元数据标签与项目级诚实缺口汇总契约（v4.4 · D-076 / D-079）。

设计边界：
- 所有枚举强校验 fail-closed，非法值一律拒绝；
- `verified_by_runner` 严格由服务端调用点客观派生，外部入参自填值一律忽略，防“人工自述冒充运行器实证”；
- `unverified_gaps` 经 `security_primitives.scrub_text_pii_and_secrets` 脱敏后再落盘；
- 严守 R2 / R6 命名纪律，零数据库新表。
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from . import security_primitives

FIDELITY_SCHEMA_VERSION = "1.0"
DATA_SCALES: tuple[str, ...] = ("unknown", "synthetic_demo", "partial_sample", "full_prod_mirror")
SURFACES: tuple[str, ...] = ("unknown", "unit", "api", "cold_browser", "real_schedule")
TIME_REGIMES: tuple[str, ...] = ("unknown", "intraday", "post_market", "cross_regime", "n_a")
VERIFICATION_SOURCES: tuple[str, ...] = ("self_declared", "bandi_docker_runner", "external_probe_receipt")
MAX_UNVERIFIED_GAPS = 20
MAX_GAP_LEN = 240
_GAP_DEDUP_NORM_RE = re.compile(r"[\s.,;:!?()\[\]{}\"'`~，。；：！？（）【】《》“”‘’、·\-_/\\]+")

# 补充脱敏含空格的 Windows 路径、~/ 家目录及额外常见 Unix 根前缀（与 security_primitives 叠加生效）
_EXTRA_ABS_PATH_RE = re.compile(
    r'(?:(?<![A-Za-z0-9_])[A-Za-z]:\\(?:[^\\/:*?"<>|\r\n]+\\)+[^\s\\/:*?"<>|\r\n]+'
    r'|(?<![A-Za-z0-9_./])~/[^\s"\'<>|]{1,180}'
    r'|(?<![A-Za-z0-9_./])/(?:data|workspace|app|proc|sys|run|lib|usr|bin|sbin)/[^\s"\'<>|]{1,180})',
    re.IGNORECASE,
)

_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "data_scale",
        "surface",
        "time_regime",
        "dep_lock_verified",
        "verified_by_runner",
        "verification_source",
        "unverified_gaps",
    }
)


def _normalize_gap_key(text: str) -> str:
    """B-016：对未验证缺口文本做标点/空白归一化去重键，避免仅标点差异重复堆叠。"""
    return _GAP_DEDUP_NORM_RE.sub("", str(text or "").strip().lower())


def _clean_enum(raw: Any, field_name: str, allowed: tuple[str, ...], default: str = "unknown") -> str:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        raise ValueError(f"fidelity.{field_name} 必须是字符串")
    val = raw.strip().lower()
    if val not in allowed:
        raise ValueError(f"fidelity.{field_name} 非法：{raw!r}（允许：{', '.join(allowed)}）")
    return val


def _clean_bool(raw: Any, field_name: str, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    raise ValueError(f"fidelity.{field_name} 必须是布尔值")


def _clean_gaps(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (str, bytes, bytearray)) or not isinstance(raw, Sequence):
        raise ValueError("fidelity.unverified_gaps 必须是字符串列表")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            raise ValueError(f"fidelity.unverified_gaps[{idx}] 必须是字符串")
        pre_scrubbed = _EXTRA_ABS_PATH_RE.sub("[REDACTED]", item.strip())
        cleaned = security_primitives.scrub_text_pii_and_secrets(pre_scrubbed, max_len=MAX_GAP_LEN)
        norm_key = _normalize_gap_key(cleaned)
        if not cleaned or not norm_key or norm_key in seen:
            continue
        seen.add(norm_key)
        out.append(cleaned)
        if len(out) >= MAX_UNVERIFIED_GAPS:
            break
    return out


def normalize_fidelity(
    raw: Mapping[str, Any] | None,
    *,
    verified_by_runner: bool = False,
    verification_source: str = "",
) -> dict[str, Any]:
    """校验并规范化单条证据的 `fidelity` 元数据；强制由服务端参数覆盖 `verified_by_runner` 与 `verification_source`。"""
    if raw is None:
        if not verified_by_runner:
            return {}
        data: Mapping[str, Any] = {}
    else:
        if not isinstance(raw, Mapping):
            raise ValueError("fidelity 必须是对象")
        if not raw and not verified_by_runner:
            return {}
        unknown_keys = sorted(str(k) for k in raw.keys() if str(k) not in _ALLOWED_KEYS)
        if unknown_keys:
            raise ValueError(f"fidelity 包含未定义字段：{', '.join(unknown_keys)}")
        data = raw

    runner_ok = bool(verified_by_runner)
    clean_src = str(verification_source or "").strip().lower()
    if clean_src and clean_src not in VERIFICATION_SOURCES:
        raise ValueError(f"fidelity.verification_source 非法：{verification_source!r}")
    if not runner_ok:
        effective_source = "self_declared"
    else:
        effective_source = clean_src if clean_src in ("bandi_docker_runner", "external_probe_receipt") else "bandi_docker_runner"

    return {
        "data_scale": _clean_enum(data.get("data_scale"), "data_scale", DATA_SCALES),
        "surface": _clean_enum(data.get("surface"), "surface", SURFACES),
        "time_regime": _clean_enum(data.get("time_regime"), "time_regime", TIME_REGIMES),
        "dep_lock_verified": _clean_bool(data.get("dep_lock_verified"), "dep_lock_verified", default=False),
        # 强制忽略外部自填值，仅由服务端调用点决定运行器可信度与三态溯源标识
        "verified_by_runner": runner_ok,
        "verification_source": effective_source,
        "unverified_gaps": _clean_gaps(data.get("unverified_gaps")),
    }


def validate_stored_fidelity(raw: Any) -> dict[str, Any]:
    """校验内存/新建对象中的 `fidelity`（允许空 dict 表示旧历史无标签证据）。"""
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("fidelity 必须是对象")
    # 构造 Evidence 时保留其已由服务端核定好的 verified_by_runner 与 verification_source
    runner_flag = _clean_bool(raw.get("verified_by_runner"), "verified_by_runner", default=False)
    stored_src = str(raw.get("verification_source") or "").strip().lower()
    if stored_src and stored_src not in VERIFICATION_SOURCES:
        raise ValueError(f"fidelity.verification_source 非法：{stored_src!r}")
    return normalize_fidelity(raw, verified_by_runner=runner_flag, verification_source=stored_src)


def load_fidelity_compat(raw: Any) -> dict[str, Any]:
    """历史证据向后兼容加载器：旧文件无该键或空对象时安全返回 `{}`，不阻断老项目读取。"""
    if not isinstance(raw, Mapping) or not raw:
        return {}
    try:
        raw_runner = raw.get("verified_by_runner", False)
        runner_flag = raw_runner if isinstance(raw_runner, bool) else False
        raw_src = str(raw.get("verification_source") or "").strip().lower()
        clean_src = raw_src if raw_src in VERIFICATION_SOURCES else ""
        return normalize_fidelity(
            {k: v for k, v in raw.items() if str(k) in _ALLOWED_KEYS},
            verified_by_runner=runner_flag,
            verification_source=clean_src,
        )
    except ValueError:
        return {}


def summarize_fidelity_gaps(evidence_items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """对有效且未过期的证据集合计算诚实环境真伪缺口汇总（只读派生）。

    防跨证据拼图漂绿规则（v4.4 三方会审加固）：
    - 生产级真伪维度（`has_full_prod_mirror` / `has_cold_browser` / `has_dep_lock_verified`）仅在
      **同一条证据**同时具备 `verified_by_runner=True` 时记为已实证满足；
    - 人工自述（`verified_by_runner=False`）的高规格声明仅透明记录于 `self_declared_dimensions`，
      绝不抵消 `missing_dimensions` 或关闭 `honesty_banner_required`；
    - `has_cold_browser` 要求在同一条运行器实证证据上同时非 `unknown`/`synthetic_demo`，防止演示小库
      单跑冒充真实生产冷开验收。
    """
    valid_items = [
        item
        for item in evidence_items
        if isinstance(item, Mapping)
        and not item.get("invalidated_by")
        and not item.get("stale_after_ard_revision")
    ]
    valid_count = len(valid_items)
    tagged_count = 0
    runner_verified_count = 0
    demo_only_ids: list[str] = []
    explicit_gaps: list[str] = []
    seen_gaps: set[str] = set()

    has_full_scale = False
    has_cold_browser = False
    has_dep_lock = False
    has_runner_verified = False
    observed_scales: set[str] = set()
    observed_surfaces: set[str] = set()
    observed_regimes: set[str] = set()
    self_declared_dims: set[str] = set()
    verification_sources: set[str] = set()

    for item in valid_items:
        ev_id = str(item.get("evidence_id") or "")
        fid = load_fidelity_compat(item.get("fidelity"))
        if fid:
            tagged_count += 1
        scale = str(fid.get("data_scale") or "unknown")
        surface = str(fid.get("surface") or "unknown")
        regime = str(fid.get("time_regime") or "unknown")
        dep_lock = bool(fid.get("dep_lock_verified", False))
        runner_ok = bool(fid.get("verified_by_runner", False))
        v_src = str(fid.get("verification_source") or ("bandi_docker_runner" if runner_ok else "self_declared"))
        if fid:
            verification_sources.add(v_src)

        if scale != "unknown":
            observed_scales.add(scale)
        if surface != "unknown":
            observed_surfaces.add(surface)
        if regime != "unknown":
            observed_regimes.add(regime)

        if scale in ("unknown", "synthetic_demo") and ev_id:
            demo_only_ids.append(ev_id)

        if runner_ok:
            has_runner_verified = True
            runner_verified_count += 1
            if scale == "full_prod_mirror":
                has_full_scale = True
            if surface == "cold_browser" and scale not in ("unknown", "synthetic_demo"):
                has_cold_browser = True
            if dep_lock:
                has_dep_lock = True
        else:
            if scale == "full_prod_mirror":
                self_declared_dims.add("full_prod_mirror")
            if surface == "cold_browser":
                self_declared_dims.add("cold_browser")
            if dep_lock:
                self_declared_dims.add("dep_lock_verified")

        for gap in fid.get("unverified_gaps") or []:
            g = str(gap).strip()
            g_key = _normalize_gap_key(g)
            if g and g_key and g_key not in seen_gaps:
                seen_gaps.add(g_key)
                explicit_gaps.append(g)

    self_declared_only = valid_count > 0 and not has_runner_verified
    missing_dimensions: list[str] = []
    if valid_count == 0:
        missing_dimensions.append("no_valid_evidence")
    else:
        if not has_full_scale:
            missing_dimensions.append("missing_full_scale")
        if not has_cold_browser:
            missing_dimensions.append("missing_cold_browser")
        if not has_dep_lock:
            missing_dimensions.append("missing_dep_lock")
        if self_declared_only:
            missing_dimensions.append("self_declared_only")

    return {
        "schema_version": FIDELITY_SCHEMA_VERSION,
        "valid_evidence_count": valid_count,
        "tagged_evidence_count": tagged_count,
        "runner_verified_count": runner_verified_count,
        "self_declared_only": self_declared_only,
        "has_full_prod_mirror": has_full_scale,
        "has_cold_browser": has_cold_browser,
        "has_dep_lock_verified": has_dep_lock,
        "observed_data_scales": sorted(observed_scales),
        "observed_surfaces": sorted(observed_surfaces),
        "observed_time_regimes": sorted(observed_regimes),
        "self_declared_dimensions": sorted(self_declared_dims),
        "verification_sources": sorted(verification_sources),
        "demo_only_evidence_ids": demo_only_ids,
        "explicit_unverified_gaps": explicit_gaps,
        "missing_dimensions": missing_dimensions,
        "honesty_banner_required": bool(missing_dimensions or explicit_gaps),
    }


def derive_fidelity_from_gate_report(gate_report: Mapping[str, Any]) -> dict[str, Any]:
    """根据 `gate-branch` 或非代码试点评测运行器报告客观派生 `fidelity` 元数据（绝不凭空标绿）。"""
    hooks = gate_report.get("hooks") if isinstance(gate_report.get("hooks"), Mapping) else {}
    tier1 = gate_report.get("tier1_report") if isinstance(gate_report.get("tier1_report"), Mapping) else {}
    noncode = gate_report.get("noncode_eval") if isinstance(gate_report.get("noncode_eval"), Mapping) else {}

    def _hook_state(name: str) -> str:
        entry = hooks.get(name)
        return str(entry.get("status") or "skipped_undeclared") if isinstance(entry, Mapping) else "skipped_undeclared"

    build_st = _hook_state("build_dist")
    dep_st = _hook_state("dep_lock_check")
    browser_st = _hook_state("cold_browser_smoke")
    scale_st = _hook_state("full_scale_smoke")

    # 仅实际通过受验容器测试或非代码确定性评测门禁时方可置 verified_by_runner=True，
    # 严禁纯静态文件检查钩子将未跑动态测试的结果粉饰为运行器已验证。
    runner_executed = bool(
        (tier1.get("executed") and tier1.get("passed"))
        or (noncode.get("executed") and noncode.get("release_gate_passed"))
    )

    if scale_st == "passed":
        data_scale = "full_prod_mirror"
    elif noncode.get("data_scale") in DATA_SCALES:
        data_scale = str(noncode["data_scale"])
    else:
        data_scale = "unknown"

    if browser_st == "passed":
        surface = "cold_browser"
    elif noncode.get("surface") in SURFACES:
        surface = str(noncode["surface"])
    elif tier1.get("executed") and tier1.get("passed"):
        surface = "unit"
    else:
        surface = "unknown"

    dep_lock_ok = dep_st == "passed"
    gaps: list[str] = []
    if build_st != "passed":
        gaps.append(f"build_dist:{build_st}")
    if dep_st != "passed":
        gaps.append(f"dep_lock_check:{dep_st}")
    if browser_st != "passed":
        gaps.append(f"cold_browser_smoke:{browser_st}")
    if scale_st != "passed":
        gaps.append(f"full_scale_smoke:{scale_st}")
    if noncode.get("executed") and not noncode.get("release_gate_passed"):
        if int(noncode.get("redline_violations") or 0) > 0:
            gaps.append("noncode_eval:redline_blocked")
        else:
            gaps.append("noncode_eval:failed")
    if not (tier1.get("executed") and tier1.get("passed")) and not noncode.get("executed"):
        gaps.append("container_tests:not_passed")

    has_external_probe = any(
        _hook_state(name) == "passed"
        for name in ("full_scale_smoke", "cold_browser_smoke")
    ) or (
        build_st == "passed"
        and isinstance(hooks.get("build_dist"), Mapping)
        and bool((hooks.get("build_dist") or {}).get("receipt_sha256"))
    )
    v_source = (
        ("external_probe_receipt" if has_external_probe else "bandi_docker_runner")
        if runner_executed
        else "self_declared"
    )

    return normalize_fidelity(
        {
            "data_scale": data_scale,
            "surface": surface,
            "time_regime": "n_a" if noncode.get("executed") else "unknown",
            "dep_lock_verified": dep_lock_ok,
            "unverified_gaps": gaps,
        },
        verified_by_runner=runner_executed,
        verification_source=v_source,
    )


__all__ = [
    "FIDELITY_SCHEMA_VERSION",
    "DATA_SCALES",
    "SURFACES",
    "TIME_REGIMES",
    "VERIFICATION_SOURCES",
    "MAX_UNVERIFIED_GAPS",
    "MAX_GAP_LEN",
    "normalize_fidelity",
    "validate_stored_fidelity",
    "load_fidelity_compat",
    "summarize_fidelity_gaps",
    "derive_fidelity_from_gate_report",
]
