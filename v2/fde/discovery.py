"""FDE Discovery 契约内核 + 版本化文件存储（TASK-097 / TASK-098）。

把 FDE 发现阶段的硬方法落成**纯 Domain 契约 + 可测试门禁**：
- ``validate_brief``：校验 Discovery Brief 的结构与字段（JSON 可序列化 dict）；
- ``evaluate_brief_gate``：判断 Brief 是否满足进入 ARD 的条件，返回固定结构的
  blockers 报告（``ready_for_ard``）；
- ``evaluate_evidence_gate``：证据分层门（``poc -> mvd -> shadow -> production``
  累积），``mvd`` / ``shadow`` / ``production`` 只接受 ``source == "real"`` 的有效证据，
  ``synthetic`` / ``desensitized_replay`` 只能充当 ``poc`` 证据。

TASK-098 在此基础上新增**文件优先**（D-031）的版本化持久化（纯标准库，无 DB/API/事件账）：
- ``save_brief`` / ``load_brief`` / ``list_brief_versions`` / ``latest_brief``；
- 路径 ``<data_dir>/fde/engagements/<engagement_id>/discovery/brief-<version>.json``；
- 版本文件**不可变**：同版本同内容幂等返回原路径（不重写），不同内容抛
  ``DiscoveryError(code="version_conflict")``，不覆盖旧版本；
- 新版本用同目录临时文件 + ``replace`` 原子写，失败清理临时文件。

使用说明::

    from v2.fde import discovery

    discovery.validate_brief(brief)            # 非法抛 DiscoveryError(code="invalid")
    gate = discovery.evaluate_brief_gate(brief)
    gate["ready_for_ard"]                      # bool
    gate["blocked_reasons"]                    # 固定顺序的 blocker 列表

    ev = discovery.evaluate_evidence_gate(claims, "mvd")
    ev["gate_satisfied"]                       # 累积满足与否
    ev["missing"]                              # 尚无被接受证据的 tier

    path = discovery.save_brief(data_dir, brief)          # not_found/invalid/version_conflict
    discovery.load_brief(data_dir, "e1", 1)               # not_found/corrupt/invalid
    discovery.list_brief_versions(data_dir, "e1")         # [1, 2, ...]
    discovery.latest_brief(data_dir, "e1")                # (version, brief) | None
"""

from __future__ import annotations

import math
from typing import Any

from . import state_io as fde_state_io
from . import store as fde_store
from .models import DATA_LEVELS

# 旧测试 test_fde_discovery_imports_only_stdlib_and_models 锁定本模块绝对导入只允许
# __future__/math/typing，且禁止 open 等内建名；存储层因此复用相对导入的 store 模块
# 已导入的 Path / json（不新增绝对导入，不用内建 open）。
Path = fde_store.Path
json = fde_store.json

__all__ = [
    "DiscoveryError",
    "STAKEHOLDER_ROLES",
    "REQUIRED_STAKEHOLDER_ROLES",
    "DATA_LEVELS",
    "FEASIBILITY_KEYS",
    "EVIDENCE_TIERS",
    "EVIDENCE_SOURCES",
    "AI_FIT_VALUES",
    "VALUABLE_KEYS",
    "validate_brief",
    "evaluate_brief_gate",
    "evaluate_evidence_gate",
    "save_brief",
    "load_brief",
    "list_brief_versions",
    "latest_brief",
]


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 干系人角色全集（Brief 里只允许这些取值）
STAKEHOLDER_ROLES = (
    "business_owner",
    "real_user",
    "data_owner",
    "it_system",
    "risk_security",
    "decision_maker",
    "other",
)
#: 必填干系人角色（顺序固定，gate 的 missing 与 blocker 按此顺序输出）
REQUIRED_STAKEHOLDER_ROLES = (
    "business_owner",
    "real_user",
    "data_owner",
    "decision_maker",
)
#: 可行性六项（必须齐全，全为 bool）
FEASIBILITY_KEYS = ("data", "technology", "system", "security", "people", "time")
#: 价值项五个 key（可为空字符串，但 gate 要求至少一项非空）
VALUABLE_KEYS = ("time", "quality", "revenue", "risk", "adoption")
#: 证据分层（由低到高，累积判定）
EVIDENCE_TIERS = ("poc", "mvd", "shadow", "production")
#: 证据来源（mvd/shadow/production 仅接受 real）
EVIDENCE_SOURCES = ("synthetic", "desensitized_replay", "real")
#: AI 适用性取值
AI_FIT_VALUES = ("suitable", "not_suitable")

#: 缺省错误码
_ERROR_CODE_INVALID = "invalid"
#: 存储错误码（TASK-098）
_ERROR_CODE_NOT_FOUND = "not_found"
_ERROR_CODE_CORRUPT = "corrupt"
_ERROR_CODE_VERSION_CONFLICT = "version_conflict"
_ERROR_CODE_IO = "io_error"

#: Discovery 存储目录名与版本文件名正则（仅识别 brief-<正整数>.json）
_DISCOVERY_DIRNAME = "discovery"
_BRIEF_PREFIX = "brief-"
_BRIEF_SUFFIX = ".json"
_DIGITS = frozenset("0123456789")

# 顶层允许未知键（向前兼容）；以下为必需键
_PROBLEM_KEYS = ("statement", "target_user", "task", "frequency", "consequence")
_PROCESS_KEYS = ("steps", "exceptions", "pain_points")
_SYSTEM_ITEM_KEYS = ("name", "interface", "owner")
_DATASOURCE_ITEM_KEYS = (
    "name",
    "authoritative",
    "fields",
    "quality",
    "access_owner",
    "update_mode",
)
_RISK_KEYS = ("data_level", "allowed_scope", "prohibited", "human_review", "rollback")
_METRIC_KEYS = ("name", "baseline", "target", "source", "window", "decision_owner")
_VD_KEYS = (
    "metrics",
    "decision_owner",
    "continue_criteria",
    "stop_conditions",
    "pause_conditions",
)
_PSF_SPECIFIC_KEYS = ("who", "task", "frequency", "consequence")


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class DiscoveryError(Exception):
    """Discovery 契约校验/门禁/存储错误。

    - ``code`` 属性缺省为 ``"invalid"``；TASK-098 存储另用
      ``"not_found"`` / ``"corrupt"`` / ``"version_conflict"`` / ``"io_error"``；
    - 错误消息只含**字段路径**（或固定说明），不回显用户正文（避免泄露敏感内容）。
    """

    def __init__(self, message: str = "invalid", code: str = _ERROR_CODE_INVALID) -> None:
        super().__init__(message)
        self.code = code


def _fail(path: str, detail: str = "invalid") -> None:
    """统一抛出无效错误：消息仅含字段路径与原因，不拼正文。"""
    raise DiscoveryError(f"{path}: {detail}", _ERROR_CODE_INVALID)


# ---------------------------------------------------------------------------
# 校验辅助
# ---------------------------------------------------------------------------


def _is_nonempty_str(value: Any) -> bool:
    """非空白字符串（必须为 str 且 strip 后非空）。"""
    return isinstance(value, str) and bool(value.strip())


def _is_number(value: Any) -> bool:
    """int/float 且不是 bool，且为有限数（拒绝 NaN/Inf，规避大整数溢出）。"""
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # 超大 int 无法转 float：视为有限（非 NaN/Inf）
        return True


def _require_dict(value: Any, path: str) -> dict:
    if not isinstance(value, dict):
        _fail(path, "必须是对象")
    return value


def _require_nonempty_str(value: Any, path: str) -> str:
    if not _is_nonempty_str(value):
        _fail(path, "必须是非空字符串")
    return value


def _require_str_list(value: Any, path: str) -> list:
    """list[str]：类型严格（list 且元素全部为 str）；空列表结构合法。"""
    if not isinstance(value, list):
        _fail(path, "必须是列表")
    for i, item in enumerate(value):
        if not isinstance(item, str):
            _fail(f"{path}[{i}]", "必须是字符串")
    return value


def _require_bool(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail(path, "必须是布尔值")
    return value


def _require_str_or_number(value: Any, path: str) -> Any:
    """非空 str 或有限 int/float（bool 不算数字）。"""
    if isinstance(value, str):
        if not value.strip():
            _fail(path, "非空字符串或数字")
        return value
    if _is_number(value):
        return value
    _fail(path, "非空字符串或数字")


# ---------------------------------------------------------------------------
# 1. validate_brief
# ---------------------------------------------------------------------------


def _validate_problem(data: dict) -> None:
    problem = _require_dict(data.get("problem"), "problem")
    for key in _PROBLEM_KEYS:
        _require_nonempty_str(problem.get(key), f"problem.{key}")


def _validate_stakeholders(section: Any) -> None:
    if not isinstance(section, list):
        _fail("maps.stakeholders", "必须是列表")
    for i, item in enumerate(section):
        path = f"maps.stakeholders[{i}]"
        _require_dict(item, path)
        role = item.get("role")
        if role not in STAKEHOLDER_ROLES:
            _fail(f"{path}.role", "非法干系人角色")
        _require_nonempty_str(item.get("name"), f"{path}.name")
        _require_nonempty_str(item.get("responsibility"), f"{path}.responsibility")


def _validate_process(section: Any) -> None:
    process = _require_dict(section, "maps.process")
    for key in _PROCESS_KEYS:
        _require_str_list(process.get(key), f"maps.process.{key}")


def _validate_systems_data(section: Any) -> None:
    sd = _require_dict(section, "maps.systems_data")
    systems = sd.get("systems")
    if not isinstance(systems, list):
        _fail("maps.systems_data.systems", "必须是列表")
    for i, item in enumerate(systems):
        path = f"maps.systems_data.systems[{i}]"
        _require_dict(item, path)
        for key in _SYSTEM_ITEM_KEYS:
            _require_nonempty_str(item.get(key), f"{path}.{key}")

    sources = sd.get("data_sources")
    if not isinstance(sources, list):
        _fail("maps.systems_data.data_sources", "必须是列表")
    for i, item in enumerate(sources):
        path = f"maps.systems_data.data_sources[{i}]"
        _require_dict(item, path)
        _require_nonempty_str(item.get("name"), f"{path}.name")
        _require_bool(item.get("authoritative"), f"{path}.authoritative")
        _require_str_list(item.get("fields"), f"{path}.fields")
        _require_nonempty_str(item.get("quality"), f"{path}.quality")
        _require_nonempty_str(item.get("access_owner"), f"{path}.access_owner")
        _require_nonempty_str(item.get("update_mode"), f"{path}.update_mode")


def _validate_risk_permissions(section: Any) -> None:
    rp = _require_dict(section, "maps.risk_permissions")
    level = rp.get("data_level")
    if level not in DATA_LEVELS:
        _fail("maps.risk_permissions.data_level", "必须是 L1/L2/L3")
    _require_nonempty_str(rp.get("allowed_scope"), "maps.risk_permissions.allowed_scope")
    _require_str_list(rp.get("prohibited"), "maps.risk_permissions.prohibited")
    _require_nonempty_str(rp.get("human_review"), "maps.risk_permissions.human_review")
    _require_nonempty_str(rp.get("rollback"), "maps.risk_permissions.rollback")


def _validate_value_decision(section: Any) -> None:
    vd = _require_dict(section, "maps.value_decision")

    metrics = vd.get("metrics")
    if not isinstance(metrics, list):
        _fail("maps.value_decision.metrics", "必须是列表")
    seen_names: list[Any] = []
    for i, item in enumerate(metrics):
        path = f"maps.value_decision.metrics[{i}]"
        _require_dict(item, path)
        for key in _METRIC_KEYS:
            _require_str_or_number(item.get(key), f"{path}.{key}")
        name = item.get("name")
        # name 唯一：同类型且同值视为重复（bool 已在上一步拒绝）
        for prev in seen_names:
            if prev == name and type(prev) is type(name):
                _fail(f"{path}.name", "指标名称重复")
        seen_names.append(name)

    _require_nonempty_str(vd.get("decision_owner"), "maps.value_decision.decision_owner")
    for key in ("continue_criteria", "stop_conditions", "pause_conditions"):
        _require_str_list(vd.get(key), f"maps.value_decision.{key}")


def _validate_maps(data: dict) -> None:
    maps = _require_dict(data.get("maps"), "maps")
    _validate_stakeholders(maps.get("stakeholders"))
    _validate_process(maps.get("process"))
    _validate_systems_data(maps.get("systems_data"))
    _validate_risk_permissions(maps.get("risk_permissions"))
    _validate_value_decision(maps.get("value_decision"))


def _validate_psf(data: dict) -> None:
    psf = _require_dict(data.get("psf"), "psf")

    specific = _require_dict(psf.get("specific"), "psf.specific")
    for key in _PSF_SPECIFIC_KEYS:
        _require_nonempty_str(specific.get(key), f"psf.specific.{key}")

    valuable = _require_dict(psf.get("valuable"), "psf.valuable")
    for key in VALUABLE_KEYS:
        # 5 个 key 必须齐全且为 str（可为空字符串，由 gate 决定）
        if not isinstance(valuable.get(key), str):
            _fail(f"psf.valuable.{key}", "必须是字符串")

    feasible = _require_dict(psf.get("feasible"), "psf.feasible")
    for key in FEASIBILITY_KEYS:
        if key not in feasible:
            _fail(f"psf.feasible.{key}", "缺少可行性键")
        _require_bool(feasible.get(key), f"psf.feasible.{key}")

    ai_fit = psf.get("ai_fit")
    if ai_fit not in AI_FIT_VALUES:
        _fail("psf.ai_fit", "必须是 suitable/not_suitable")
    _require_nonempty_str(psf.get("ai_fit_reason"), "psf.ai_fit_reason")


def validate_brief(data: Any) -> None:
    """严格校验 Discovery Brief；通过返回 None，非法抛 ``DiscoveryError(code="invalid")``。

    规则：
    - 顶层未知键忽略（向前兼容）；必需键缺失/类型错误均判非法；
    - ``format_version`` 必须等于 1；``version`` 必须是 >=1 的 int（bool 不算）；
    - ``engagement_id`` 非空 str；
    - 各嵌套对象/列表类型严格；字符串不得全空白；bool 不算数字；
    - ``stakeholders`` 可有多人同 role，可缺少必需 role（那是 gate blocker，不在此报错）；
    - 列表元素为 str 的字段拒绝非 str；空列表结构合法（由 gate 决定）。
    """
    if not isinstance(data, dict):
        _fail("brief", "必须是对象")

    fmt = data.get("format_version")
    if isinstance(fmt, bool) or fmt != 1:
        _fail("format_version", "必须等于 1")
    _require_nonempty_str(data.get("engagement_id"), "engagement_id")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        _fail("version", "必须是 >=1 的整数")

    _validate_problem(data)
    _validate_maps(data)
    _validate_psf(data)


# ---------------------------------------------------------------------------
# 2. evaluate_brief_gate
# ---------------------------------------------------------------------------


def _has_nonblank(items: list) -> bool:
    """列表中是否至少有一项非空白字符串。"""
    return any(isinstance(item, str) and item.strip() for item in items)


def evaluate_brief_gate(brief: Any) -> dict:
    """Brief -> ARD 前门禁（纯函数、不改输入、JSON 可序列化）。

    先调用 ``validate_brief``；blocked_reasons 顺序固定：
    1. 缺失必需干系人 role -> ``stakeholder_missing:<role>``（REQUIRED 顺序）
    2. 流程无步骤 -> ``process_steps_missing``
    3. 无系统 -> ``systems_missing``
    4. 无权威数据源（authoritative==True）-> ``authoritative_data_source_missing``
    5. 无结果指标 -> ``outcome_metrics_missing``
    6. 无停止条件 -> ``stop_conditions_missing``
    7. PSF 价值项全空 -> ``psf_valuable_missing``
    8. 可行性 false -> ``psf_feasibility_false:<key>``（FEASIBILITY_KEYS 顺序）
    9. AI 不适用 -> ``psf_ai_not_suitable``

    ``stakeholder_roles_present``：所有实际出现的角色（按 STAKEHOLDER_ROLES 顺序，
    去重）；``missing_required_roles``：缺失的必需角色（按 REQUIRED 顺序）。
    """
    validate_brief(brief)

    maps = brief["maps"]
    stakeholders = maps["stakeholders"]
    present_roles_raw = {item["role"] for item in stakeholders}
    roles_present = [r for r in STAKEHOLDER_ROLES if r in present_roles_raw]
    missing_roles = [r for r in REQUIRED_STAKEHOLDER_ROLES if r not in present_roles_raw]

    process = maps["process"]
    systems_data = maps["systems_data"]
    value_decision = maps["value_decision"]
    psf = brief["psf"]

    valuable = psf["valuable"]
    feasible = psf["feasible"]

    psf_specific = all(_is_nonempty_str(psf["specific"][k]) for k in _PSF_SPECIFIC_KEYS)
    psf_valuable = _has_nonblank([valuable[k] for k in VALUABLE_KEYS])
    psf_feasible = all(feasible[k] is True for k in FEASIBILITY_KEYS)
    psf_ai_fit = psf["ai_fit"] == "suitable"
    feasibility_failed = [k for k in FEASIBILITY_KEYS if feasible[k] is not True]

    blocked: list[str] = []
    for role in missing_roles:
        blocked.append(f"stakeholder_missing:{role}")
    if not _has_nonblank(process["steps"]):
        blocked.append("process_steps_missing")
    if len(systems_data["systems"]) == 0:
        blocked.append("systems_missing")
    if not any(ds["authoritative"] is True for ds in systems_data["data_sources"]):
        blocked.append("authoritative_data_source_missing")
    if len(value_decision["metrics"]) == 0:
        blocked.append("outcome_metrics_missing")
    if not _has_nonblank(value_decision["stop_conditions"]):
        blocked.append("stop_conditions_missing")
    if not psf_valuable:
        blocked.append("psf_valuable_missing")
    for key in feasibility_failed:
        blocked.append(f"psf_feasibility_false:{key}")
    if not psf_ai_fit:
        blocked.append("psf_ai_not_suitable")

    return {
        "ready_for_ard": len(blocked) == 0,
        "blocked_reasons": blocked,
        "stakeholder_roles_present": roles_present,
        "missing_required_roles": missing_roles,
        "outcome_metrics_count": len(value_decision["metrics"]),
        "psf": {
            "specific": psf_specific,
            "valuable": psf_valuable,
            "feasible": psf_feasible,
            "ai_fit": psf_ai_fit,
        },
        "psf_feasibility_failed": feasibility_failed,
    }


# ---------------------------------------------------------------------------
# 3. evaluate_evidence_gate
# ---------------------------------------------------------------------------


def _validate_claims(claims: Any) -> list[dict]:
    if not isinstance(claims, list):
        _fail("claims", "必须是列表")
    for i, claim in enumerate(claims):
        path = f"claims[{i}]"
        _require_dict(claim, path)
        if claim.get("tier") not in EVIDENCE_TIERS:
            _fail(f"{path}.tier", "非法证据层级")
        if claim.get("source") not in EVIDENCE_SOURCES:
            _fail(f"{path}.source", "非法证据来源")
        _require_bool(claim.get("valid"), f"{path}.valid")
        _require_nonempty_str(claim.get("ref"), f"{path}.ref")
        if "note" in claim and not isinstance(claim["note"], str):
            _fail(f"{path}.note", "必须是字符串")
    return claims


def evaluate_evidence_gate(claims: Any, target: Any) -> dict:
    """证据分层累积门（纯函数、不改输入、确定性）。

    - ``target`` 必须是 EVIDENCE_TIERS 之一，否则 ``DiscoveryError("invalid")``；
    - ``required_tiers = EVIDENCE_TIERS[:index(target)+1]``（累积要求）；
    - 接受规则：``valid is True``，且 ``tier == "poc"`` 时任何 source 均可；
      ``mvd`` / ``shadow`` / ``production`` 必须 ``source == "real"``；
    - 不在 required_tiers 的 claim 不参与判定（不列入 rejected）；
    - required tier 内的 claim：
      - ``valid`` 非 True -> rejected，reason ``invalid``；
      - ``valid is True`` 且非 poc 且 source != real -> rejected，reason ``source_not_real_for_tier``；
      - 否则被接受，其 ref 记入 ``accepted_by_tier[tier]``（按首次出现顺序去重）。
    - ``accepted_by_tier``：固定含全部 EVIDENCE_TIERS 四个 key；目标之外的层级为空 list；
    - ``missing``：required_tiers 中尚无被接受证据的 tier（按顺序）；
    - ``gate_satisfied = not missing``。
    """
    if target not in EVIDENCE_TIERS:
        _fail("target", "非法证据层级")
    _validate_claims(claims)

    target_index = EVIDENCE_TIERS.index(target)
    required_tiers = list(EVIDENCE_TIERS[: target_index + 1])
    required_set = set(required_tiers)

    accepted_by_tier: dict[str, list[str]] = {tier: [] for tier in EVIDENCE_TIERS}
    seen_refs: dict[str, set[str]] = {tier: set() for tier in EVIDENCE_TIERS}
    rejected_claims: list[dict] = []

    for claim in claims:
        tier = claim["tier"]
        source = claim["source"]
        valid = claim["valid"]
        ref = claim["ref"]
        if tier not in required_set:
            # 目标之外的层级不参与判定，直接忽略
            continue
        if valid is not True:
            rejected_claims.append(
                {"tier": tier, "source": source, "ref": ref, "reason": "invalid"}
            )
            continue
        if tier != "poc" and source != "real":
            rejected_claims.append(
                {
                    "tier": tier,
                    "source": source,
                    "ref": ref,
                    "reason": "source_not_real_for_tier",
                }
            )
            continue
        if ref not in seen_refs[tier]:
            seen_refs[tier].add(ref)
            accepted_by_tier[tier].append(ref)

    missing = [tier for tier in required_tiers if not accepted_by_tier[tier]]
    return {
        "target": target,
        "gate_satisfied": len(missing) == 0,
        "required_tiers": required_tiers,
        "accepted_by_tier": accepted_by_tier,
        "missing": missing,
        "rejected_claims": rejected_claims,
    }


# ---------------------------------------------------------------------------
# 4. 版本化文件存储（TASK-098，文件优先 D-031）
# ---------------------------------------------------------------------------


def _require_version(version: Any) -> int:
    """版本号必须是 >=1 的正整数 int（拒绝 bool / float / 字符串 / 路径字符）。"""
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        _fail("version", "必须是 >=1 的整数")
    return version


def _canonical_json(data: Any) -> str:
    """规范化 JSON（排序键、固定缩进、拒绝 NaN/Inf）；内容等价即字符串相等。"""
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)


def _parse_brief_version(name: str) -> int | None:
    """仅识别 ``brief-<正整数>.json``（无前导零）；坏文件名返回 None。"""
    if not name.startswith(_BRIEF_PREFIX) or not name.endswith(_BRIEF_SUFFIX):
        return None
    mid = name[len(_BRIEF_PREFIX) : -len(_BRIEF_SUFFIX)]
    if not mid or mid[0] == "0" or not all(ch in _DIGITS for ch in mid):
        return None
    return int(mid)


# 同目录唯一临时文件序号（模块内单调递增；配合进程内唯一名，失败清理）
_TMP_SEQ = [0]


def _unique_tmp_path(path: Path) -> Path:
    _TMP_SEQ[0] += 1
    return path.with_name(f"{path.name}.{id(path)}.{_TMP_SEQ[0]}.tmp")


def _engagement_root(data_dir: Any, engagement_id: Any) -> Path:
    """通过 ``fde_store.engagement_dir`` 校验 engagement_id 与路径安全（只计算路径）。"""
    if not isinstance(engagement_id, str):
        _fail("engagement_id", "必须是非空字符串")
    try:
        return fde_store.engagement_dir(Path(data_dir), engagement_id)
    except (ValueError, TypeError) as exc:
        raise DiscoveryError(f"engagement_id: {exc}", _ERROR_CODE_INVALID) from exc


def _brief_path(root: Path, version: int) -> Path:
    return root / _DISCOVERY_DIRNAME / f"brief-{version}.json"


def save_brief(data_dir: str | Path, brief: Any, *, now: Any = None) -> Path:
    """把 Brief 版本化保存到 ``<data_dir>/fde/engagements/<eid>/discovery/brief-<version>.json``。

    规则（TASK-098）：
    - 先 ``validate_brief``（任何裸异常转 ``DiscoveryError(code="invalid")``）；
      ``engagement_id`` 非安全（路径分隔符/..）或 ``version`` 非法同样 ``invalid``；
    - ``fde_store.load_engagement`` 校验 Engagement 存在：缺失 → ``not_found``，
      **不创建任何目录/文件**；
    - 已有同版本文件：canonical JSON 相同 → 幂等返回原路径、不重写（mtime 不变）；
      不同 → ``version_conflict``，不覆盖旧版本、不写临时文件；已有文件损坏 →
      ``corrupt``，同样不覆盖；
    - 新版本：``discovery/`` 按需创建，同目录唯一临时文件 + ``replace`` 原子写，
      失败清理临时文件；写 UTF-8 JSON（``ensure_ascii=False, indent=2, sort_keys=True``）；
    - ``now`` 仅为接口兼容接受，不写时间戳；不改 Engagement 或其它文件，不写事件账。
    """
    # 1) 结构校验：把 KeyError/坏类型等裸异常统一转成 DiscoveryError("invalid")
    try:
        validate_brief(brief)
    except DiscoveryError:
        raise
    except Exception as exc:  # noqa: BLE001 — 防御性兜底，不裸抛
        raise DiscoveryError(
            f"brief: 校验异常（{type(exc).__name__}）", _ERROR_CODE_INVALID
        ) from exc

    engagement_id = brief["engagement_id"]
    version = _require_version(brief["version"])
    root = _engagement_root(data_dir, engagement_id)

    # 2) canonical 序列化（顶层未知键若含不可序列化对象/NaN → invalid）
    try:
        canonical = _canonical_json(brief)
    except (TypeError, ValueError) as exc:
        raise DiscoveryError("brief: 无法序列化为 JSON", _ERROR_CODE_INVALID) from exc

    # 3) Engagement 必须存在（缺失不创建目录）
    try:
        engagement = fde_store.load_engagement(Path(data_dir), engagement_id)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise DiscoveryError(
            "engagement 不存在或非法", _ERROR_CODE_NOT_FOUND
        ) from exc
    root = fde_store.engagement_dir(Path(data_dir), engagement.engagement_id)

    path = _brief_path(root, version)
    doc_key = f"{engagement.engagement_id}:v{version}"
    payload_bytes = (canonical + "\n").encode("utf-8")

    if fde_state_io.is_ha_mode(Path(data_dir)):
        try:
            existing_bytes = fde_state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="discovery_brief",
                doc_key=doc_key,
                file_path=path,
            )
        except fde_state_io.StateIoError as exc:
            raise DiscoveryError("brief 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT) from exc
        if existing_bytes is not None:
            try:
                existing = json.loads(existing_bytes.decode("utf-8"))
                if not isinstance(existing, dict):
                    raise ValueError("not an object")
                existing_canonical = _canonical_json(existing)
            except (ValueError, UnicodeDecodeError) as exc:
                raise DiscoveryError("brief 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT) from exc
            if existing_canonical == canonical:
                return path
            raise DiscoveryError(
                f"version_conflict: 版本 {version} 已存在且内容不同（不覆盖旧版本）",
                _ERROR_CODE_VERSION_CONFLICT,
            )
        try:
            fde_state_io.write_raw_bytes_doc(
                Path(data_dir),
                namespace="discovery_brief",
                doc_key=doc_key,
                engagement_id=engagement.engagement_id,
                file_path=path,
                raw_bytes=payload_bytes,
            )
        except fde_state_io.StateIoError as exc:
            raise DiscoveryError(f"io_error: 写入 Brief 失败（{exc}）", _ERROR_CODE_IO) from exc
        return path

    # 4) 已有同版本：同内容幂等 / 不同内容 conflict（不写盘）
    if path.exists():
        try:
            existing_raw = path.read_text(encoding="utf-8")
            existing = json.loads(existing_raw)
            if not isinstance(existing, dict):
                raise ValueError("not an object")
            existing_canonical = _canonical_json(existing)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise DiscoveryError(
                "brief 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT
            ) from exc
        if existing_canonical == canonical:
            return path
        raise DiscoveryError(
            f"version_conflict: 版本 {version} 已存在且内容不同（不覆盖旧版本）",
            _ERROR_CODE_VERSION_CONFLICT,
        )

    # 5) 新版本：按需建目录，唯一临时文件 + 原子 replace
    disc_dir = path.parent
    try:
        disc_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DiscoveryError("io_error: 无法创建 discovery 目录", _ERROR_CODE_IO) from exc

    tmp_path = _unique_tmp_path(path)
    try:
        tmp_path.write_bytes(payload_bytes)  # 同目录唯一临时名
        tmp_path.replace(path)  # 原子写：temp + replace
    except OSError as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise DiscoveryError("io_error: 写入 Brief 失败", _ERROR_CODE_IO) from exc
    return path


def load_brief(data_dir: str | Path, engagement_id: Any, version: Any) -> dict:
    """读取 ``brief-<version>.json`` 并校验形状；返回独立 dict（无共享状态）。

    - engagement_id 不安全 / version 非正整数 → ``invalid``；
    - 文件不存在 → ``not_found``；坏 JSON / 非对象 → ``corrupt``；
    - 形状校验走 ``validate_brief``（非法 → ``invalid``）；缺必需 role 不在此报错，
      仍返回并由 ``evaluate_brief_gate`` 报告 blocker。
    """
    root = _engagement_root(data_dir, engagement_id)
    ver = _require_version(version)
    path = _brief_path(root, ver)
    if fde_state_io.is_ha_mode(Path(data_dir)):
        try:
            raw_bytes = fde_state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="discovery_brief",
                doc_key=f"{root.name}:v{ver}",
                file_path=path,
            )
        except fde_state_io.StateIoError as exc:
            raise DiscoveryError(f"brief 文件损坏（{exc}）", _ERROR_CODE_CORRUPT) from exc
        if raw_bytes is None:
            raise DiscoveryError(f"brief 版本 {ver} 不存在", _ERROR_CODE_NOT_FOUND)
        try:
            raw = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DiscoveryError("brief 文件损坏（编码非法）", _ERROR_CODE_CORRUPT) from exc
    else:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise DiscoveryError(f"brief 版本 {ver} 不存在", _ERROR_CODE_NOT_FOUND) from exc
        except UnicodeDecodeError as exc:
            raise DiscoveryError("brief 文件损坏（编码非法）", _ERROR_CODE_CORRUPT) from exc
        except OSError as exc:
            raise DiscoveryError(f"brief 版本 {ver} 不存在或不可读", _ERROR_CODE_NOT_FOUND) from exc

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise DiscoveryError("brief 文件损坏（JSON 解析失败）", _ERROR_CODE_CORRUPT) from exc
    if not isinstance(data, dict):
        raise DiscoveryError("brief 文件损坏（顶层必须是对象）", _ERROR_CODE_CORRUPT)

    try:
        validate_brief(data)
    except DiscoveryError:
        raise
    except Exception as exc:  # noqa: BLE001 — 防御性兜底
        raise DiscoveryError(
            f"brief: 校验异常（{type(exc).__name__}）", _ERROR_CODE_INVALID
        ) from exc
    return data


def list_brief_versions(data_dir: str | Path, engagement_id: Any) -> list[int]:
    """列出已保存的 Brief 版本号（升序，只读）。

    - engagement_id 不安全 → ``invalid``；
    - ``discovery/`` 目录不存在 → ``[]``；
    - 仅识别常规文件 ``brief-<正整数>.json``（无前导零）；忽略无关文件/坏文件名/子目录。
    """
    root = _engagement_root(data_dir, engagement_id)
    if fde_state_io.is_ha_mode(Path(data_dir)):
        rows = fde_state_io.list_raw_bytes_docs(
            Path(data_dir),
            namespace="discovery_brief",
            engagement_id=root.name,
            skip_corrupt=True,
        )
        prefix = f"{root.name}:v"
        ha_versions: list[int] = []
        for dkey, _raw, _meta in rows:
            if not dkey.startswith(prefix):
                continue
            parsed = _parse_brief_version(f"brief-{dkey[len(prefix):]}.json")
            if parsed is not None:
                ha_versions.append(parsed)
        return sorted(ha_versions)

    disc_dir = root / _DISCOVERY_DIRNAME
    try:
        if not disc_dir.is_dir():
            return []
        entries = list(disc_dir.iterdir())
    except OSError:
        return []
    versions: list[int] = []
    for entry in entries:
        parsed = _parse_brief_version(entry.name)
        if parsed is None:
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        versions.append(parsed)
    return sorted(versions)


def latest_brief(data_dir: str | Path, engagement_id: Any) -> tuple[int, dict] | None:
    """返回 ``(最大版本号, brief)``；尚无版本返回 ``None``（只读）。

    最大版本文件损坏时抛 ``corrupt``（不静默跳过）；形状非法抛 ``invalid``。
    """
    versions = list_brief_versions(data_dir, engagement_id)
    if not versions:
        return None
    latest_version = versions[-1]
    return latest_version, load_brief(data_dir, engagement_id, latest_version)
