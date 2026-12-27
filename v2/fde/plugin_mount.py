"""受控 Agent Plugin 信任注册、单入口原子挂载与物理工具钳制内核（v2.2 · Slot 2）。

架构边界与安全硬门（纯 Python 标准库，零跨仓路径依赖，严格 fail-closed）：
1. **命名与旧五岗位能力包彻底隔离**：
   - `v2/fde/capability_packs.py` 维持固定 5 治理岗位与原 `capability_pack.pack_sha256` 语义零改动；
   - 本模块管理外置可插拔 Agent Plugin（`plugin_id` 严禁冒号 `:`，仅允许 `^[a-z0-9][a-z0-9._-]{1,63}$`，
     如 `disc.fde-core`、`vert.pharma-gxp`），且不污染 `SolutionManifest.extensions[]`，
     彻底杜绝旧 UI 编辑 `SolutionManifest` 时抹除插件绑定。
2. **内核四眼信任白名单（`<data_dir>/fde/trusted-plugins.json`）**：
   - 任何插件进入生产挂载前须经双人四眼签认（`reviewed_by != actor`，NFKC 规范化防绕过）登记
     不可变 `(plugin_id, version, content_sha256, package_sha256, allowed_data_levels, requires_local_only,
     declared_tools, negative_controls)`；
   - `--allow-untrusted-dev` 仅允许用于 `L1` 开发演练项目，强标 `trust_tier="untrusted_dev"` 且阻断 `release_ready`。
3. **单入口不可变快照 + 原子生效指针（防双文件半态）**：
   - 在 `store._fde_lock_path` 单锁内，先写不可变原始字节快照 `<engagement_dir>/plugins/snapshots/<sha>.json`，
     再原子更新 `<engagement_dir>/plugins/active-mount.json`，最后写入 `events.jsonl` 交付物签认事件；
   - `active-mount.json` 存在而快照缺失或任意 1 字节被篡改（按原始字节重算 SHA-256），立即 fail-closed 抛 `corrupt`，
     绝不退化为无包放行；无 `active-mount.json` 的既有项目返回 `None` 保持 100% 向后兼容。
4. **单调只紧不松 + 三档体积 + 落盘前全键值 PII/密钥/重复键硬拒**：
   - `requires_local_only` 一旦为 True，后续重挂不可静默切回 False（撤除须独立四眼 `unmount_plugins`）；
   - 单 Rubric 正文 ≤ 3,072 B（≤ 150 行），单插件 ≤ 12,288 B，整快照 ≤ 16,384 B，最多 8 插件；
   - 拒绝重复 JSON 键、`NaN`/`Infinity`、围栏逃逸标签及任何键/值中的明文 PII、密钥与宿主机绝对路径。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata

from . import capability_packs, events as fde_events, local_readonly_tools, security_primitives, state_io, store
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock

PLUGIN_MOUNT_SCHEMA_VERSION = "bandi-plugin-mount/1.0"
PLUGIN_SNAPSHOT_SCHEMA_VERSION = "bandi-plugin-snapshot/1.0"
TRUSTED_PLUGINS_SCHEMA_VERSION = "bandi-trusted-plugins/1.0"

VALID_PLUGIN_KINDS: tuple[str, ...] = ("discipline", "vertical")
VALID_DATA_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")
VALID_RUBRIC_STATUSES: tuple[str, ...] = ("candidate", "verified")
VALID_TARGET_ROLES: frozenset[str] = frozenset(
    {"all", "fde_lead", "discovery_ard", "builder", "independent_reviewer", "ops_handover"}
)

MAX_MOUNTED_PLUGINS = 8
MAX_RUBRIC_LINES = 150
MAX_SINGLE_RUBRIC_BYTES = 3_072
MAX_RUBRIC_FRONTMATTER_BYTES = 1_024
MAX_SINGLE_PLUGIN_RUBRICS_BYTES = 12_288
MAX_TOTAL_RUBRICS_BYTES = 16_384
MAX_SNAPSHOT_BYTES = 512 * 1024
MAX_SCAN_DEPTH = 24

_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_TOOL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SEMVER_RE = re.compile(r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_WIN_RESERVED_NAMES: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
)

# 硬化脱敏与安全扫描正则（统一委托自 v2.fde.security_primitives，消除四处正则漂移）
_EMAIL_RE = security_primitives.EMAIL_RE
_CN_PHONE_RE = security_primitives.CN_PHONE_RE
_CN_ID_RE = security_primitives.CN_ID_RE
_ABS_PATH_ANYWHERE_RE = security_primitives.ABS_PATH_ANYWHERE_RE
_SECRET_PATTERN_RE = security_primitives.SECRET_PATTERN_RE
_FENCE_TAG_RE = security_primitives.FENCE_TAG_RE
_HASH_FIELD_NAMES = security_primitives.HASH_FIELD_NAMES


class PluginMountError(ValueError):
    """Agent Plugin 信任登记、原子挂载、只读读取或工具钳制错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 300) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise PluginMountError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise PluginMountError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise PluginMountError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def validate_plugin_id(value: Any, label: str = "plugin_id") -> str:
    text = _clean_str(value, label, required=True, max_len=64)
    if ":" in text or "/" in text or "\\" in text or ".." in text:
        raise PluginMountError("invalid_plugin_id", f"{label} 禁止包含冒号、路径分隔符或 '..'")
    if not _PLUGIN_ID_RE.match(text):
        raise PluginMountError("invalid_plugin_id", f"{label} 必须符合 ^[a-z0-9][a-z0-9._-]{{1,63}}$（如 disc.fde-core）")
    if text.split(".", 1)[0].lower() in _WIN_RESERVED_NAMES:
        raise PluginMountError("invalid_plugin_id", f"{label} 不可使用 Windows 保留设备名")
    return text


def validate_semver(value: Any, label: str = "version") -> str:
    text = _clean_str(value, label, required=True, max_len=40)
    if not _SEMVER_RE.match(text):
        raise PluginMountError("invalid", f"{label} 必须是严格 SemVer（无前导零，如 0.1.0）")
    return text


def validate_sha256(value: Any, label: str) -> str:
    text = _clean_str(value, label, required=True, max_len=64).lower()
    if not _SHA256_RE.match(text):
        raise PluginMountError("invalid", f"{label} 必须是 64 位小写十六进制 SHA-256")
    return text


def _normalize_identity(raw: str) -> str:
    return security_primitives.normalize_identity(raw)


def _same_actor_identity(actor: str, reviewer: str) -> bool:
    return security_primitives.same_actor_identity(actor, reviewer)


def parse_strict_json_bytes(raw_bytes: bytes, *, max_bytes: int = MAX_SNAPSHOT_BYTES, label: str = "json") -> dict[str, Any]:
    """严格解析 JSON 原始字节：限制大小、拒绝重复键、拒绝 NaN/Infinity。"""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise PluginMountError("invalid", f"{label} 必须是字节串")
    if not raw_bytes or len(raw_bytes) > max_bytes:
        raise PluginMountError("invalid", f"{label} 字节数非法或超过上限 {max_bytes}")

    def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj:
                raise PluginMountError("duplicate_json_key", f"{label} 包含重复 JSON 键：{k!r}")
            obj[k] = v
        return obj

    def _reject_non_finite(token: str) -> Any:
        raise PluginMountError("invalid", f"{label} 禁止非有限数值常量：{token}")

    try:
        parsed = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_non_finite,
        )
    except PluginMountError:
        raise
    except (UnicodeDecodeError, ValueError) as exc:
        raise PluginMountError("invalid", f"{label} JSON 解析失败：{exc}") from exc
    if not isinstance(parsed, dict):
        raise PluginMountError("invalid", f"{label} 顶层必须是 JSON 对象")
    return parsed


def scan_string_for_pii_or_secret(text: str, *, field_name: str = "") -> list[str]:
    """检测单个字符串中的密钥、邮箱、手机号（含中文紧贴）、身份证号或宿主机绝对路径。"""
    return security_primitives.scan_string_for_pii_or_secret(text, field_name=field_name)


def scan_payload_for_pii_or_secret(
    payload: Any,
    *,
    allow_email_fields: frozenset[str] = frozenset(),
    max_depth: int = MAX_SCAN_DEPTH,
) -> list[dict[str, str]]:
    """递归扫描任意 JSON 结构的全部键名与字符串值，返回脱敏命中列表（绝不回显敏感原文）。"""
    try:
        return security_primitives.scan_payload_for_pii_or_secret(
            payload, allow_email_fields=allow_email_fields, max_depth=max_depth
        )
    except ValueError as exc:
        raise PluginMountError("invalid", str(exc)) from exc


def scrub_text_pii_and_paths(text: str) -> str:
    """对只读模型输出等自由文本执行硬化脱敏，剥离密钥、邮箱、手机号、身份证与宿主机路径。"""
    norm = unicodedata.normalize("NFKC", str(text or ""))
    out = _SECRET_PATTERN_RE.sub("[SECRET_REDACTED]", norm)
    out = _ABS_PATH_ANYWHERE_RE.sub("[PATH_REDACTED]", out)
    out = _EMAIL_RE.sub("[EMAIL_REDACTED]", out)
    out = _CN_PHONE_RE.sub("[PHONE_REDACTED]", out)
    out = _CN_ID_RE.sub("[ID_REDACTED]", out)
    return out


def _canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _fde_root_lock(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / ".fde.lock"


def trusted_plugins_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "trusted-plugins.json"


def _ensure_safe_subpath(eng_dir: Path, *parts: str) -> Path:
    """逐级校验非符号链接与路径包含关系（防 Windows junction/symlink 逃逸）。"""
    base = eng_dir.resolve()
    cur = base
    for part in parts:
        nxt = cur / part
        if nxt.exists() and nxt.is_symlink():
            raise PluginMountError("unsafe_path", f"检测到符号链接逃逸路径：{part}")
        cur = nxt
    resolved = cur.resolve()
    if not resolved.is_relative_to(base):
        raise PluginMountError("unsafe_path", "插件目录路径越界")
    return resolved


def plugins_dir(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    return _ensure_safe_subpath(eng_dir, "plugins")


def active_mount_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    return _ensure_safe_subpath(eng_dir, "plugins", "active-mount.json")


def mount_history_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    return _ensure_safe_subpath(eng_dir, "plugins", "mount-policy-state.json")


def snapshot_file_path(data_dir: Path, engagement_id: str, bundle_sha256: str) -> Path:
    sha = validate_sha256(bundle_sha256, "bundle_sha256")
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    return _ensure_safe_subpath(eng_dir, "plugins", "snapshots", f"{sha}.json")


def _normalize_data_levels(raw: Any, label: str) -> list[str]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise PluginMountError("invalid", f"{label} 必须是非空密级列表（禁止空列表 fail-open）")
    seen: list[str] = []
    for item in raw:
        lv = _clean_str(item, label, required=True, max_len=8).upper()
        if lv not in VALID_DATA_LEVELS:
            raise PluginMountError("invalid", f"{label} 含非法密级：{lv!r}")
        if lv not in seen:
            seen.append(lv)
    order = {lv: i for i, lv in enumerate(VALID_DATA_LEVELS)}
    seen.sort(key=lambda x: order[x])
    return seen


def _normalize_local_tools(raw: Any, label: str) -> list[str]:
    if raw is None:
        return sorted(local_readonly_tools.ALLOWED_TOOL_NAMES)
    if not isinstance(raw, (list, tuple)) or not raw:
        raise PluginMountError("invalid", f"{label} 若声明则必须是非空列表")
    out: list[str] = []
    for item in raw:
        name = _clean_str(item, label, required=True, max_len=64)
        if name not in local_readonly_tools.ALLOWED_TOOL_NAMES:
            raise PluginMountError(
                "invalid",
                f"{label} 含非内置只读工具名：{name!r}，允许 {sorted(local_readonly_tools.ALLOWED_TOOL_NAMES)}",
            )
        if name not in out:
            out.append(name)
    out.sort()
    return out


def _normalize_declared_tools(raw: Any, label: str) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise PluginMountError("invalid", f"{label} 必须是列表")
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise PluginMountError("invalid", f"{label}[{idx}] 必须是对象")
        tid = _clean_str(item.get("tool_id"), f"{label}[{idx}].tool_id", required=True, max_len=64)
        if not _TOOL_ID_RE.match(tid):
            raise PluginMountError("invalid", f"{label}[{idx}].tool_id 格式非法：{tid!r}")
        tver = validate_semver(item.get("tool_version"), f"{label}[{idx}].tool_version")
        if not isinstance(item.get("readonly"), bool):
            raise PluginMountError("invalid", f"{label}[{idx}].readonly 必须是布尔值")
        key = (tid, tver)
        if key in seen:
            raise PluginMountError("invalid", f"{label} 存在重复工具声明：{tid}@{tver}")
        seen.add(key)
        out.append({"tool_id": tid, "tool_version": tver, "readonly": bool(item["readonly"])})
    out.sort(key=lambda r: (r["tool_id"], r["tool_version"]))
    return out


def _normalize_negative_controls(raw: Any, label: str) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise PluginMountError("invalid", f"{label} 必须是列表")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise PluginMountError("invalid", f"{label}[{idx}] 必须是对象")
        cid = _clean_str(item.get("control_id"), f"{label}[{idx}].control_id", required=True, max_len=80)
        if not _TOOL_ID_RE.match(cid):
            raise PluginMountError("invalid", f"{label}[{idx}].control_id 格式非法")
        if cid in seen:
            raise PluginMountError("invalid", f"{label} 存在重复 control_id：{cid}")
        seen.add(cid)
        fsha = validate_sha256(item.get("fixture_sha256"), f"{label}[{idx}].fixture_sha256")
        exp = _clean_str(item.get("expected_failure_code"), f"{label}[{idx}].expected_failure_code", required=True, max_len=80)
        out.append({"control_id": cid, "fixture_sha256": fsha, "expected_failure_code": exp})
    out.sort(key=lambda r: r["control_id"])
    return out


def _normalize_str_set(raw: Any, label: str, *, max_items: int = 64, max_len: int = 120) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise PluginMountError("invalid", f"{label} 必须是列表")
    if len(raw) > max_items:
        raise PluginMountError("invalid", f"{label} 超过条目上限 {max_items}")
    out: list[str] = []
    for item in raw:
        s = _clean_str(item, label, required=True, max_len=max_len)
        if s not in out:
            out.append(s)
    out.sort()
    return out


def _normalize_redlines(raw: Any, label: str) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise PluginMountError("invalid", f"{label} 必须是列表")
    if len(raw) > 64:
        raise PluginMountError("invalid", f"{label} 超过 64 条上限")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise PluginMountError("invalid", f"{label}[{idx}] 必须是对象")
        code = _clean_str(item.get("code"), f"{label}[{idx}].code", required=True, max_len=80)
        if not _TOOL_ID_RE.match(code):
            raise PluginMountError("invalid", f"{label}[{idx}].code 格式非法")
        if code in seen:
            raise PluginMountError("invalid", f"{label} 存在重复红线 code：{code}")
        seen.add(code)
        sev = _clean_str(item.get("severity") or "critical", f"{label}[{idx}].severity", required=True, max_len=24).lower()
        if sev not in ("critical", "high", "medium"):
            raise PluginMountError("invalid", f"{label}[{idx}].severity 必须是 critical|high|medium")
        summary = _clean_str(item.get("summary"), f"{label}[{idx}].summary", required=True, max_len=240)
        out.append({"code": code, "severity": sev, "summary": summary})
    out.sort(key=lambda r: r["code"])
    return out


def _normalize_rubrics(
    raw: Any,
    label: str,
    *,
    allow_candidate: bool,
) -> tuple[list[dict[str, Any]], int]:
    if raw is None:
        return [], 0
    if not isinstance(raw, (list, tuple)):
        raise PluginMountError("invalid", f"{label} 必须是列表")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    plugin_bytes = 0
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise PluginMountError("invalid", f"{label}[{idx}] 必须是对象")
        rid = _clean_str(item.get("rubric_id"), f"{label}[{idx}].rubric_id", required=True, max_len=80)
        if not _TOOL_ID_RE.match(rid):
            raise PluginMountError("invalid", f"{label}[{idx}].rubric_id 格式非法")
        if rid in seen:
            raise PluginMountError("invalid", f"{label} 存在重复 rubric_id：{rid}")
        seen.add(rid)
        title = _clean_str(item.get("title") or rid, f"{label}[{idx}].title", required=True, max_len=160)
        status = _clean_str(item.get("status") or "candidate", f"{label}[{idx}].status", required=True, max_len=16).lower()
        if status not in VALID_RUBRIC_STATUSES:
            raise PluginMountError("invalid", f"{label}[{idx}].status 必须是 {VALID_RUBRIC_STATUSES}")
        if status != "verified" and not allow_candidate:
            raise PluginMountError(
                "candidate_rubric_forbidden",
                f"生产挂载拒绝未达标候选 Rubric：{rid}（status={status}）",
            )
        raw_roles = item.get("target_roles") or ["independent_reviewer"]
        if not isinstance(raw_roles, (list, tuple)) or not raw_roles:
            raise PluginMountError("invalid", f"{label}[{idx}].target_roles 必须是非空列表")
        target_roles: list[str] = []
        for r in raw_roles:
            rs = _clean_str(r, f"{label}[{idx}].target_roles", required=True, max_len=32)
            if rs not in VALID_TARGET_ROLES:
                raise PluginMountError("invalid", f"{label}[{idx}].target_roles 含未知角色：{rs}")
            if rs not in target_roles:
                target_roles.append(rs)
        target_roles.sort()

        body = item.get("body")
        if not isinstance(body, str) or not body.strip():
            raise PluginMountError("invalid", f"{label}[{idx}].body 必须是非空字符串")
        body_clean = body.replace("\r\n", "\n").strip()
        if _FENCE_TAG_RE.search(body_clean):
            raise PluginMountError("forbidden_control_tag", f"{label}[{idx}].body 禁止包含围栏控制标签")
        lines = body_clean.splitlines()
        if len(lines) > MAX_RUBRIC_LINES:
            raise PluginMountError(
                "rubric_too_large",
                f"Rubric {rid} 行数（{len(lines)}）超过上限 {MAX_RUBRIC_LINES}",
            )
        body_bytes = len(body_clean.encode("utf-8"))
        if body_bytes > MAX_SINGLE_RUBRIC_BYTES:
            raise PluginMountError(
                "rubric_too_large",
                f"Rubric {rid} 字节数（{body_bytes}）超过单文件上限 {MAX_SINGLE_RUBRIC_BYTES}",
            )
        plugin_bytes += body_bytes
        if plugin_bytes > MAX_SINGLE_PLUGIN_RUBRICS_BYTES:
            raise PluginMountError(
                "rubric_too_large",
                f"{label} 单插件 Rubric 总字节（{plugin_bytes}）超过上限 {MAX_SINGLE_PLUGIN_RUBRICS_BYTES}",
            )
        body_sha = hashlib.sha256(body_clean.encode("utf-8")).hexdigest()
        declared_sha = _clean_str(item.get("body_sha256") or "", f"{label}[{idx}].body_sha256", max_len=64).lower()
        if declared_sha and declared_sha != body_sha:
            raise PluginMountError("rubric_sha_mismatch", f"Rubric {rid} 的 body_sha256 与正文不匹配")
        out.append(
            {
                "rubric_id": rid,
                "title": title,
                "status": status,
                "target_roles": target_roles,
                "body": body_clean,
                "body_bytes": body_bytes,
                "body_sha256": body_sha,
            }
        )
    out.sort(key=lambda r: r["rubric_id"])
    return out, plugin_bytes


# ---------------------------------------------------------------------------
# 1. 内核四眼信任白名单（<data_dir>/fde/trusted-plugins.json）
# ---------------------------------------------------------------------------
def _trusted_entry_core(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "plugin_id": entry["plugin_id"],
        "version": entry["version"],
        "plugin_kind": entry["plugin_kind"],
        "content_sha256": entry["content_sha256"],
        "package_sha256": entry["package_sha256"],
        "allowed_data_levels": list(entry["allowed_data_levels"]),
        "requires_local_only": bool(entry["requires_local_only"]),
        "allowed_local_tools": list(entry["allowed_local_tools"]),
        "declared_tools": list(entry["declared_tools"]),
        "negative_controls": list(entry["negative_controls"]),
        "eval_attestation_sha256": str(entry.get("eval_attestation_sha256") or ""),
    }


def _read_trusted_plugins_unlocked(data_dir: Path) -> list[dict[str, Any]]:
    path = trusted_plugins_path(Path(data_dir))
    if state_io.is_ha_mode(Path(data_dir)):
        try:
            doc = state_io.read_json_doc(
                Path(data_dir),
                namespace="trusted_plugins",
                doc_key="registry",
                file_path=path,
            )
        except state_io.StateIoError as exc:
            raise PluginMountError("corrupt", f"trusted-plugins.json 损坏：{exc}") from exc
        if doc is None:
            return []
    else:
        if not path.is_file():
            return []
        doc = parse_strict_json_bytes(path.read_bytes(), max_bytes=MAX_SNAPSHOT_BYTES, label="trusted-plugins.json")
    if doc.get("schema_version") != TRUSTED_PLUGINS_SCHEMA_VERSION or not isinstance(doc.get("plugins"), list):
        raise PluginMountError("corrupt", "trusted-plugins.json 结构损坏")
    return [dict(item) for item in doc["plugins"] if isinstance(item, Mapping)]


def list_trusted_plugins(data_dir: Path) -> list[dict[str, Any]]:
    return _read_trusted_plugins_unlocked(Path(data_dir))


def get_trusted_plugin(data_dir: Path, plugin_id: str, version: str) -> dict[str, Any] | None:
    pid = validate_plugin_id(plugin_id)
    ver = validate_semver(version)
    for item in _read_trusted_plugins_unlocked(Path(data_dir)):
        if item.get("plugin_id") == pid and item.get("version") == ver:
            return item
    return None


def register_trusted_plugin(
    data_dir: Path,
    manifest: Mapping[str, Any],
    *,
    actor: str,
    reviewed_by: str,
    note: str = "",
) -> dict[str, Any]:
    """四眼签认不可变登记已批准 Agent Plugin 至内核信任白名单（严禁自审与静默覆盖）。"""
    clean_actor = _clean_str(actor, "actor", required=True, max_len=160)
    clean_reviewer = _clean_str(reviewed_by, "reviewed_by", required=True, max_len=160)
    if _same_actor_identity(clean_actor, clean_reviewer):
        raise PluginMountError("self_approval_forbidden", "D-022 四眼硬门：登记信任插件时 reviewed_by 不可与 actor 相同")
    clean_note = _clean_str(note, "note", max_len=400)

    if not isinstance(manifest, Mapping):
        raise PluginMountError("invalid", "manifest 必须是 JSON 对象")
    pii_hits = scan_payload_for_pii_or_secret(manifest)
    if pii_hits:
        raise PluginMountError("pii_or_secret_blocked", f"插件信任登记清单含敏感信息或宿主机路径：{pii_hits[0]['kind']}")
    if clean_note and scan_string_for_pii_or_secret(clean_note):
        raise PluginMountError("pii_or_secret_blocked", "note 含敏感信息或宿主机路径")

    pid = validate_plugin_id(manifest.get("plugin_id"))
    ver = validate_semver(manifest.get("version"))
    kind = _clean_str(manifest.get("plugin_kind"), "plugin_kind", required=True, max_len=24).lower()
    if kind not in VALID_PLUGIN_KINDS:
        raise PluginMountError("invalid", f"plugin_kind 必须是 {VALID_PLUGIN_KINDS}")
    content_sha = validate_sha256(manifest.get("content_sha256"), "content_sha256")
    package_sha = validate_sha256(manifest.get("package_sha256"), "package_sha256")
    levels = _normalize_data_levels(manifest.get("allowed_data_levels"), "allowed_data_levels")
    if not isinstance(manifest.get("requires_local_only"), bool):
        raise PluginMountError("invalid", "requires_local_only 必须是布尔值")
    local_tools = _normalize_local_tools(manifest.get("allowed_local_tools"), "allowed_local_tools")
    declared_tools = _normalize_declared_tools(manifest.get("declared_tools"), "declared_tools")
    neg_controls = _normalize_negative_controls(manifest.get("negative_controls"), "negative_controls")
    eval_att = _clean_str(manifest.get("eval_attestation_sha256") or "", "eval_attestation_sha256", max_len=64).lower()
    if eval_att and not _SHA256_RE.match(eval_att):
        raise PluginMountError("invalid", "eval_attestation_sha256 必须是 64 位小写 hex")

    entry = {
        "plugin_id": pid,
        "version": ver,
        "plugin_kind": kind,
        "content_sha256": content_sha,
        "package_sha256": package_sha,
        "allowed_data_levels": levels,
        "requires_local_only": bool(manifest["requires_local_only"]),
        "allowed_local_tools": local_tools,
        "declared_tools": declared_tools,
        "negative_controls": neg_controls,
        "eval_attestation_sha256": eval_att,
        "approved_by": clean_actor,
        "reviewed_by": clean_reviewer,
        "approved_at": _now_iso(),
        "note": clean_note,
    }
    entry["trust_record_sha256"] = hashlib.sha256(_canonical_bytes(_trusted_entry_core(entry))).hexdigest()

    root = Path(data_dir)
    with process_file_lock(_fde_root_lock(root)):
        rows = _read_trusted_plugins_unlocked(root)
        for existing in rows:
            if existing.get("plugin_id") == pid and existing.get("version") == ver:
                if _trusted_entry_core(existing) == _trusted_entry_core(entry):
                    return existing
                raise PluginMountError(
                    "version_conflict",
                    f"信任插件 {pid}@{ver} 已存在且核心字段不同，禁止静默覆盖（请升 SemVer）",
                )
        rows.append(entry)
        rows.sort(key=lambda r: (str(r.get("plugin_id") or ""), str(r.get("version") or "")))
        doc = {
            "schema_version": TRUSTED_PLUGINS_SCHEMA_VERSION,
            "updated_at": _now_iso(),
            "plugins": rows,
        }
        state_io.write_json_doc(
            root,
            namespace="trusted_plugins",
            doc_key="registry",
            engagement_id=state_io.GLOBAL_SCOPE_EID,
            file_path=trusted_plugins_path(root),
            payload=doc,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    return entry


# ---------------------------------------------------------------------------
# 2. 单入口原子挂载 / 卸载 / 只读完整性校验
# ---------------------------------------------------------------------------
def _compute_effective_policy(plugins: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not plugins:
        raise PluginMountError("invalid", "至少需要挂载 1 个插件")
    allowed_levels: set[str] | None = None
    allowed_local_tools: set[str] | None = None
    requires_local_only = False
    forbidden_actions: set[str] = set()
    redlines_by_code: dict[str, dict[str, str]] = {}

    for p in plugins:
        lv_set = set(p["allowed_data_levels"])
        allowed_levels = lv_set if allowed_levels is None else (allowed_levels & lv_set)
        lt_set = set(p["allowed_local_tools"])
        allowed_local_tools = lt_set if allowed_local_tools is None else (allowed_local_tools & lt_set)
        if bool(p["requires_local_only"]):
            requires_local_only = True
        for act in p.get("forbidden_actions") or []:
            forbidden_actions.add(str(act))
        for rl in p.get("redlines") or []:
            code = str(rl["code"])
            if code in redlines_by_code and redlines_by_code[code] != rl:
                raise PluginMountError("redline_conflict", f"多插件叠加存在红线定义冲突：{code}")
            redlines_by_code[code] = dict(rl)

    order = {lv: i for i, lv in enumerate(VALID_DATA_LEVELS)}
    eff_levels = sorted(allowed_levels or set(), key=lambda x: order[x])
    if not eff_levels:
        raise PluginMountError("plugin_data_level_incompatible", "多插件允许密级交集为空，fail-closed 拒绝挂载")
    eff_local_tools = sorted(allowed_local_tools or set())
    if not eff_local_tools:
        raise PluginMountError("plugin_tools_incompatible", "多插件本地只读工具交集为空，fail-closed 拒绝挂载")

    return {
        "effective_allowed_data_levels": eff_levels,
        "effective_requires_local_only": requires_local_only,
        "effective_allowed_local_tools": eff_local_tools,
        "effective_forbidden_actions": sorted(forbidden_actions),
        "effective_redlines": [redlines_by_code[k] for k in sorted(redlines_by_code)],
    }


def _read_policy_state_unlocked(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    path = mount_history_path(data_dir, engagement_id)
    if state_io.is_ha_mode(Path(data_dir)):
        try:
            doc = state_io.read_json_doc(
                Path(data_dir),
                namespace="plugin_policy_state",
                doc_key=engagement_id,
                file_path=path,
            )
        except state_io.StateIoError as exc:
            raise PluginMountError("corrupt", f"mount-policy-state.json 损坏：{exc}") from exc
        if doc is None:
            return {"locked_local_only": False, "history_count": 0}
    else:
        if not path.is_file():
            return {"locked_local_only": False, "history_count": 0}
        doc = parse_strict_json_bytes(path.read_bytes(), max_bytes=64 * 1024, label="mount-policy-state.json")
    return {
        "locked_local_only": bool(doc.get("locked_local_only", False)),
        "history_count": int(doc.get("history_count") or 0),
    }


def mount_plugins(
    data_dir: Path,
    engagement_id: str,
    bundle_payload: Mapping[str, Any] | bytes,
    *,
    actor: str,
    allow_untrusted_dev: bool = False,
) -> dict[str, Any]:
    """内核单入口原子挂载插件集合：信任校验 + 落盘前 PII 硬拒 + 不可变快照 + 原子生效指针 + 事件记账。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    clean_actor = _clean_str(actor, "actor", required=True, max_len=160)
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    eng_file = eng_dir / "engagement.json"
    if not store.engagement_exists(Path(data_dir), eid):
        raise PluginMountError("not_found", f"Engagement 不存在：{eid}")

    if isinstance(bundle_payload, (bytes, bytearray)):
        raw_doc = parse_strict_json_bytes(bytes(bundle_payload), max_bytes=MAX_SNAPSHOT_BYTES, label="plugin_bundle")
    elif isinstance(bundle_payload, Mapping):
        # 重新序列化再严格解析一次，拦截 NaN/Infinity
        try:
            encoded = json.dumps(bundle_payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise PluginMountError("invalid", f"plugin_bundle 不可序列化为严格 JSON：{exc}") from exc
        raw_doc = parse_strict_json_bytes(encoded, max_bytes=MAX_SNAPSHOT_BYTES, label="plugin_bundle")
    else:
        raise PluginMountError("invalid", "bundle_payload 必须是 JSON 对象或字节串")

    pii_hits = scan_payload_for_pii_or_secret(raw_doc)
    if pii_hits:
        raise PluginMountError(
            "pii_or_secret_blocked",
            f"挂载包快照在落盘前检出敏感信息或宿主机路径（{pii_hits[0]['kind']} @ {pii_hits[0]['path']}）",
        )

    raw_plugins = raw_doc.get("plugins")
    if not isinstance(raw_plugins, list) or not raw_plugins:
        raise PluginMountError("invalid", "bundle.plugins 必须是非空列表")
    if len(raw_plugins) > MAX_MOUNTED_PLUGINS:
        raise PluginMountError("invalid", f"单项目最多挂载 {MAX_MOUNTED_PLUGINS} 个插件")

    root = Path(data_dir)
    with process_file_lock(store._fde_lock_path(eng_file)):
        engagement = store.load_engagement(root, eid)
        eng_level = str(engagement.data_level or "L3").strip().upper()
        if eng_level not in VALID_DATA_LEVELS:
            raise PluginMountError("data_level_blocked", f"项目密级非法：{eng_level!r}")
        if allow_untrusted_dev and eng_level != "L1":
            raise PluginMountError(
                "untrusted_dev_l1_only",
                f"D-007 硬红线：--allow-untrusted-dev 仅允许用于 L1 开发演练项目，拒绝 {eng_level}",
            )

        trusted_rows = _read_trusted_plugins_unlocked(root)
        trusted_map = {(r["plugin_id"], r["version"]): r for r in trusted_rows}

        normalized_plugins: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        total_rubric_bytes = 0
        all_trusted = True

        for idx, raw_p in enumerate(raw_plugins):
            if not isinstance(raw_p, Mapping):
                raise PluginMountError("invalid", f"plugins[{idx}] 必须是对象")
            pid = validate_plugin_id(raw_p.get("plugin_id"), f"plugins[{idx}].plugin_id")
            if pid in seen_ids:
                raise PluginMountError("invalid", f"重复挂载同一 plugin_id：{pid}")
            seen_ids.add(pid)
            ver = validate_semver(raw_p.get("version"), f"plugins[{idx}].version")
            kind = _clean_str(raw_p.get("plugin_kind"), f"plugins[{idx}].plugin_kind", required=True, max_len=24).lower()
            if kind not in VALID_PLUGIN_KINDS:
                raise PluginMountError("invalid", f"plugins[{idx}].plugin_kind 必须是 {VALID_PLUGIN_KINDS}")
            content_sha = validate_sha256(raw_p.get("content_sha256"), f"plugins[{idx}].content_sha256")
            package_sha = validate_sha256(raw_p.get("package_sha256"), f"plugins[{idx}].package_sha256")
            levels = _normalize_data_levels(raw_p.get("allowed_data_levels"), f"plugins[{idx}].allowed_data_levels")
            if not isinstance(raw_p.get("requires_local_only"), bool):
                raise PluginMountError("invalid", f"plugins[{idx}].requires_local_only 必须是布尔值")
            req_local = bool(raw_p["requires_local_only"])
            local_tools = _normalize_local_tools(raw_p.get("allowed_local_tools"), f"plugins[{idx}].allowed_local_tools")
            declared_tools = _normalize_declared_tools(raw_p.get("declared_tools"), f"plugins[{idx}].declared_tools")
            neg_controls = _normalize_negative_controls(raw_p.get("negative_controls"), f"plugins[{idx}].negative_controls")
            forbidden = _normalize_str_set(raw_p.get("forbidden_actions"), f"plugins[{idx}].forbidden_actions")
            redlines = _normalize_redlines(raw_p.get("redlines"), f"plugins[{idx}].redlines")

            trusted = trusted_map.get((pid, ver))
            if trusted is None:
                if not allow_untrusted_dev:
                    raise PluginMountError(
                        "plugin_not_trusted",
                        f"插件 {pid}@{ver} 未在内核 trusted-plugins.json 完成四眼信任登记，拒绝挂载",
                    )
                all_trusted = False
                trust_record_sha = ""
            else:
                # 严防外部 bundle 篡改治理边界（必须与内核信任表逐项一致）
                if (
                    trusted["plugin_kind"] != kind
                    or trusted["content_sha256"] != content_sha
                    or trusted["package_sha256"] != package_sha
                    or list(trusted["allowed_data_levels"]) != levels
                    or bool(trusted["requires_local_only"]) != req_local
                    or list(trusted["allowed_local_tools"]) != local_tools
                    or list(trusted["declared_tools"]) != declared_tools
                    or list(trusted["negative_controls"]) != neg_controls
                ):
                    raise PluginMountError(
                        "plugin_trust_mismatch",
                        f"插件 {pid}@{ver} 的治理边界/哈希与内核 trusted-plugins.json 不一致，疑似被篡改",
                    )
                trust_record_sha = str(trusted.get("trust_record_sha256") or "")

            rubrics, p_rubric_bytes = _normalize_rubrics(
                raw_p.get("rubrics"),
                f"plugins[{idx}].rubrics",
                allow_candidate=bool(allow_untrusted_dev),
            )
            total_rubric_bytes += p_rubric_bytes
            if total_rubric_bytes > MAX_TOTAL_RUBRICS_BYTES:
                raise PluginMountError(
                    "rubric_too_large",
                    f"整项目合并 Rubric 字节数（{total_rubric_bytes}）超过上限 {MAX_TOTAL_RUBRICS_BYTES}",
                )

            normalized_plugins.append(
                {
                    "plugin_id": pid,
                    "version": ver,
                    "plugin_kind": kind,
                    "content_sha256": content_sha,
                    "package_sha256": package_sha,
                    "trust_record_sha256": trust_record_sha,
                    "allowed_data_levels": levels,
                    "requires_local_only": req_local,
                    "allowed_local_tools": local_tools,
                    "declared_tools": declared_tools,
                    "negative_controls": neg_controls,
                    "forbidden_actions": forbidden,
                    "redlines": redlines,
                    "rubrics": rubrics,
                    "rubrics_bytes": p_rubric_bytes,
                }
            )

        normalized_plugins.sort(key=lambda p: p["plugin_id"])
        effective = _compute_effective_policy(normalized_plugins)
        if eng_level not in effective["effective_allowed_data_levels"]:
            raise PluginMountError(
                "plugin_data_level_incompatible",
                f"项目权威密级 {eng_level} 不在所挂插件允许交集 {effective['effective_allowed_data_levels']} 内",
            )

        # 单调只紧不松：已锁 requires_local_only 的项目禁止被重挂静默放宽
        pol_state = _read_policy_state_unlocked(root, eid)
        if pol_state["locked_local_only"] and not effective["effective_requires_local_only"]:
            raise PluginMountError(
                "local_only_downgrade_forbidden",
                "单调门禁：本项目已锁定 requires_local_only=True，禁止经重挂静默放宽（须经独立四眼 plugins-unmount）",
            )

        trust_tier = "trusted" if all_trusted else "untrusted_dev"
        mounted_at = _now_iso()
        snapshot_doc = {
            "schema_version": PLUGIN_SNAPSHOT_SCHEMA_VERSION,
            "engagement_id": eid,
            "engagement_data_level": eng_level,
            "trust_tier": trust_tier,
            "mounted_at": mounted_at,
            "mounted_by": clean_actor,
            "total_rubric_bytes": total_rubric_bytes,
            **effective,
            "plugins": normalized_plugins,
        }
        snapshot_bytes = _canonical_bytes(snapshot_doc)
        bundle_sha = hashlib.sha256(snapshot_bytes).hexdigest()

        snap_path = snapshot_file_path(root, eid, bundle_sha)
        snap_key = f"{eid}:{bundle_sha}"
        try:
            existing_snap = state_io.read_raw_bytes_doc(
                root,
                namespace="plugin_snapshot",
                doc_key=snap_key,
                file_path=snap_path,
            )
        except state_io.StateIoError as exc:
            raise PluginMountError("corrupt", f"既有不可变快照 {bundle_sha[:12]} 校验损坏：{exc}") from exc
        if existing_snap is not None:
            if hashlib.sha256(existing_snap).hexdigest() != bundle_sha:
                raise PluginMountError("corrupt", f"既有不可变快照 {bundle_sha[:12]} 校验损坏")
        else:
            state_io.write_raw_bytes_doc(
                root,
                namespace="plugin_snapshot",
                doc_key=snap_key,
                engagement_id=eid,
                file_path=snap_path,
                raw_bytes=snapshot_bytes,
            )

        pointer_doc = {
            "schema_version": PLUGIN_MOUNT_SCHEMA_VERSION,
            "engagement_id": eid,
            "active_bundle_sha256": bundle_sha,
            "trust_tier": trust_tier,
            "mounted_at": mounted_at,
            "mounted_by": clean_actor,
            "effective_allowed_data_levels": effective["effective_allowed_data_levels"],
            "effective_requires_local_only": effective["effective_requires_local_only"],
            "effective_allowed_local_tools": effective["effective_allowed_local_tools"],
            "plugins": [
                {
                    "plugin_id": p["plugin_id"],
                    "version": p["version"],
                    "plugin_kind": p["plugin_kind"],
                    "content_sha256": p["content_sha256"],
                    "package_sha256": p["package_sha256"],
                }
                for p in normalized_plugins
            ],
        }
        ptr_path = active_mount_path(root, eid)
        state_path = mount_history_path(root, eid)
        ha_active = state_io.is_ha_mode(root)
        prev_ptr_doc, prev_ptr_ver = (
            state_io.read_json_doc_with_version(root, namespace="plugin_active_mount", doc_key=eid, file_path=ptr_path)
            if ha_active
            else (None, 0)
        )
        prev_state_doc, prev_state_ver = (
            state_io.read_json_doc_with_version(root, namespace="plugin_policy_state", doc_key=eid, file_path=state_path)
            if ha_active
            else (None, 0)
        )
        prev_ptr_bytes = ptr_path.read_bytes() if (not ha_active and ptr_path.is_file()) else None
        prev_state_bytes = state_path.read_bytes() if (not ha_active and state_path.is_file()) else None

        new_state = {
            "locked_local_only": bool(pol_state["locked_local_only"] or effective["effective_requires_local_only"]),
            "history_count": pol_state["history_count"] + 1,
            "last_bundle_sha256": bundle_sha,
            "updated_at": mounted_at,
        }

        try:
            state_io.write_json_doc(
                root,
                namespace="plugin_active_mount",
                doc_key=eid,
                engagement_id=eid,
                file_path=ptr_path,
                payload=pointer_doc,
                expected_version=prev_ptr_ver if ha_active else None,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            state_io.write_json_doc(
                root,
                namespace="plugin_policy_state",
                doc_key=eid,
                engagement_id=eid,
                file_path=state_path,
                payload=new_state,
                expected_version=prev_state_ver if ha_active else None,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        except state_io.StateIoError as exc:
            if exc.code == "version_conflict":
                raise PluginMountError("version_conflict", f"插件挂载并发版本冲突，请重试：{exc}") from exc
            raise PluginMountError(exc.code, f"插件挂载写入失败：{exc}") from exc

        try:
            fde_events.append_event(
                root,
                eid,
                "signoff.recorded",
                {
                    "scope": "deliverable",
                    "target": f"plugin_mount:{bundle_sha[:12]}",
                    "decision": "approved",
                    "actor_email": clean_actor,
                    "comment": (
                        f"[PLUGIN-MOUNT:{trust_tier}] plugins={','.join(p['plugin_id'] + '@' + p['version'] for p in normalized_plugins)} "
                        f"local_only={effective['effective_requires_local_only']}"
                    )[:500],
                    "evidence_ref": f"plugins/snapshots/{bundle_sha}.json#sha256:{bundle_sha}",
                },
                actor=clean_actor,
            )
        except (fde_events.EventLogError, OSError) as exc:
            # 事件账写入失败则回滚指针与策略状态，严防双文件脱节
            if ha_active:
                if prev_ptr_doc is not None:
                    state_io.write_json_doc(root, namespace="plugin_active_mount", doc_key=eid, engagement_id=eid, file_path=ptr_path, payload=prev_ptr_doc)
                else:
                    state_io.delete_json_doc(root, namespace="plugin_active_mount", doc_key=eid, file_path=ptr_path)
                if prev_state_doc is not None:
                    state_io.write_json_doc(root, namespace="plugin_policy_state", doc_key=eid, engagement_id=eid, file_path=state_path, payload=prev_state_doc)
                else:
                    state_io.delete_json_doc(root, namespace="plugin_policy_state", doc_key=eid, file_path=state_path)
            else:
                if prev_ptr_bytes is not None:
                    atomic_write_text(ptr_path, prev_ptr_bytes.decode("utf-8"))
                else:
                    ptr_path.unlink(missing_ok=True)
                if prev_state_bytes is not None:
                    atomic_write_text(state_path, prev_state_bytes.decode("utf-8"))
                else:
                    state_path.unlink(missing_ok=True)
            raise PluginMountError("event_log_corrupt", f"插件挂载事件账写入失败并已回滚：{exc}") from exc

    return {
        "active_bundle_sha256": bundle_sha,
        "pointer": pointer_doc,
        "snapshot": snapshot_doc,
    }


def unmount_plugins(
    data_dir: Path,
    engagement_id: str,
    *,
    actor: str,
    reviewed_by: str,
    reason: str = "",
) -> dict[str, Any]:
    """受控四眼卸载当前插件指针（保留历史不可变快照用于合规审计追溯，同时允许显式解除 local_only 锁）。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    clean_actor = _clean_str(actor, "actor", required=True, max_len=160)
    clean_reviewer = _clean_str(reviewed_by, "reviewed_by", required=True, max_len=160)
    if _same_actor_identity(clean_actor, clean_reviewer):
        raise PluginMountError("self_approval_forbidden", "D-022 四眼硬门：卸载插件须由独立复核人签认（reviewed_by != actor）")
    clean_reason = _clean_str(reason, "reason", max_len=300)
    if clean_reason and scan_string_for_pii_or_secret(clean_reason):
        raise PluginMountError("pii_or_secret_blocked", "卸载理由含敏感信息或宿主机路径")

    root = Path(data_dir)
    eng_file = store.engagement_dir(root, eid) / "engagement.json"
    if not store.engagement_exists(root, eid):
        raise PluginMountError("not_found", f"Engagement 不存在：{eid}")

    with process_file_lock(store._fde_lock_path(eng_file)):
        ptr_path = active_mount_path(root, eid)
        if state_io.is_ha_mode(root):
            try:
                ptr_doc = state_io.read_json_doc(root, namespace="plugin_active_mount", doc_key=eid, file_path=ptr_path)
            except state_io.StateIoError as exc:
                raise PluginMountError("corrupt", f"active-mount.json 损坏：{exc}") from exc
            if ptr_doc is None:
                raise PluginMountError("not_found", f"Engagement {eid} 当前未挂载任何插件")
        else:
            if not ptr_path.is_file():
                raise PluginMountError("not_found", f"Engagement {eid} 当前未挂载任何插件")
            ptr_doc = parse_strict_json_bytes(ptr_path.read_bytes(), max_bytes=64 * 1024, label="active-mount.json")
        prev_sha = str(ptr_doc.get("active_bundle_sha256") or "")
        pol_state = _read_policy_state_unlocked(root, eid)
        state_path = mount_history_path(root, eid)
        ha_active = state_io.is_ha_mode(root)
        _, state_ver = (
            state_io.read_json_doc_with_version(root, namespace="plugin_policy_state", doc_key=eid, file_path=state_path)
            if ha_active
            else (None, 0)
        )

        fde_events.append_event(
            root,
            eid,
            "signoff.recorded",
            {
                "scope": "deliverable",
                "target": f"plugin_unmount:{prev_sha[:12] or 'active'}",
                "decision": "approved",
                "actor_email": clean_reviewer,
                "comment": f"[PLUGIN-UNMOUNT] actor={clean_actor} reviewer={clean_reviewer} reason={clean_reason or 'controlled_unmount'}"[:500],
                "evidence_ref": f"plugins/snapshots/{prev_sha}.json#sha256:{prev_sha}" if _SHA256_RE.match(prev_sha) else "",
            },
            actor=clean_reviewer,
        )
        state_io.delete_json_doc(root, namespace="plugin_active_mount", doc_key=eid, file_path=ptr_path)
        try:
            state_io.write_json_doc(
                root,
                namespace="plugin_policy_state",
                doc_key=eid,
                engagement_id=eid,
                file_path=state_path,
                payload={
                    "locked_local_only": False,
                    "history_count": pol_state["history_count"] + 1,
                    "last_unmounted_bundle_sha256": prev_sha,
                    "unmounted_by": clean_actor,
                    "reviewed_by": clean_reviewer,
                    "updated_at": _now_iso(),
                },
                expected_version=state_ver if ha_active else None,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        except state_io.StateIoError as exc:
            if exc.code == "version_conflict":
                raise PluginMountError("version_conflict", f"插件卸载并发版本冲突，请重试：{exc}") from exc
            raise PluginMountError(exc.code, f"插件卸载状态写入失败：{exc}") from exc
    return {
        "engagement_id": eid,
        "unmounted_bundle_sha256": prev_sha,
        "actor": clean_actor,
        "reviewed_by": clean_reviewer,
    }


def load_active_mount(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """只读加载并按原始字节重算 SHA-256 验真当前生效挂载快照（无指针返回 None，指针存在但损坏必抛 corrupt）。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    root = Path(data_dir)
    ptr_path = active_mount_path(root, eid)
    if state_io.is_ha_mode(root):
        try:
            ptr = state_io.read_json_doc(root, namespace="plugin_active_mount", doc_key=eid, file_path=ptr_path)
        except state_io.StateIoError as exc:
            raise PluginMountError("corrupt", f"active-mount.json 损坏：{exc}") from exc
        if ptr is None:
            return None
    else:
        if not ptr_path.is_file():
            return None
        try:
            ptr = parse_strict_json_bytes(ptr_path.read_bytes(), max_bytes=64 * 1024, label="active-mount.json")
        except (PluginMountError, OSError) as exc:
            raise PluginMountError("corrupt", f"active-mount.json 损坏：{exc}") from exc
    if ptr.get("schema_version") != PLUGIN_MOUNT_SCHEMA_VERSION or ptr.get("engagement_id") != eid:
        raise PluginMountError("corrupt", "active-mount.json 元数据损坏或 engagement_id 不匹配")
    bundle_sha = str(ptr.get("active_bundle_sha256") or "").strip().lower()
    if not _SHA256_RE.match(bundle_sha):
        raise PluginMountError("corrupt", "active-mount.json 缺少合法 active_bundle_sha256")

    snap_path = snapshot_file_path(root, eid, bundle_sha)
    try:
        raw_bytes = state_io.read_raw_bytes_doc(
            root,
            namespace="plugin_snapshot",
            doc_key=f"{eid}:{bundle_sha}",
            file_path=snap_path,
        )
    except state_io.StateIoError as exc:
        raise PluginMountError("corrupt", f"插件挂载快照读取或校验失败：{exc}") from exc
    if raw_bytes is None:
        raise PluginMountError("corrupt", f"生效指针指向的不可变快照缺失：{bundle_sha[:12]}")
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != bundle_sha:
        raise PluginMountError("corrupt", f"插件挂载快照原始字节已被篡改（预期 {bundle_sha[:12]} 实际 {actual_sha[:12]}）")

    snap = parse_strict_json_bytes(raw_bytes, max_bytes=MAX_SNAPSHOT_BYTES, label="plugin_snapshot")
    if snap.get("schema_version") != PLUGIN_SNAPSHOT_SCHEMA_VERSION or snap.get("engagement_id") != eid:
        raise PluginMountError("corrupt", "插件挂载快照结构或 engagement_id 非法")

    plugins = snap.get("plugins")
    if not isinstance(plugins, list) or not plugins:
        raise PluginMountError("corrupt", "插件挂载快照 plugins 为空")
    recomputed = _compute_effective_policy(plugins)
    for k, v in recomputed.items():
        if snap.get(k) != v:
            raise PluginMountError("corrupt", f"插件挂载快照合并字段 {k} 与重算结果不一致")
    if ptr.get("effective_requires_local_only") != recomputed["effective_requires_local_only"]:
        raise PluginMountError("corrupt", "active-mount 指针与快照 requires_local_only 不一致")
    if ptr.get("effective_allowed_data_levels") != recomputed["effective_allowed_data_levels"]:
        raise PluginMountError("corrupt", "active-mount 指针与快照 allowed_data_levels 不一致")
    if ptr.get("trust_tier") != snap.get("trust_tier"):
        raise PluginMountError("corrupt", "active-mount 指针与快照 trust_tier 不一致")

    return {
        "active_bundle_sha256": bundle_sha,
        "pointer": ptr,
        "snapshot": snap,
    }


def summarize_plugin_mount(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读投影摘要（损坏时 fail-closed 返回 status='corrupt'，绝不拖垮列表页）。"""
    try:
        loaded = load_active_mount(Path(data_dir), engagement_id)
    except (PluginMountError, ValueError, OSError) as exc:
        return {
            "status": "corrupt",
            "error": str(exc),
            "active_bundle_sha256": "",
            "trust_tier": "",
            "requires_local_only": True,
            "allowed_data_levels": [],
            "allowed_local_tools": [],
            "plugins": [],
            "redlines_count": 0,
            "rubrics_count": 0,
        }
    if loaded is None:
        return {
            "status": "none",
            "active_bundle_sha256": "",
            "trust_tier": "",
            "requires_local_only": False,
            "allowed_data_levels": list(VALID_DATA_LEVELS),
            "allowed_local_tools": sorted(local_readonly_tools.ALLOWED_TOOL_NAMES),
            "plugins": [],
            "redlines_count": 0,
            "rubrics_count": 0,
        }
    snap = loaded["snapshot"]
    plugins = snap.get("plugins") or []
    return {
        "status": "active",
        "active_bundle_sha256": loaded["active_bundle_sha256"],
        "trust_tier": str(snap.get("trust_tier") or ""),
        "mounted_at": str(snap.get("mounted_at") or ""),
        "mounted_by": str(snap.get("mounted_by") or ""),
        "requires_local_only": bool(snap.get("effective_requires_local_only")),
        "allowed_data_levels": list(snap.get("effective_allowed_data_levels") or []),
        "allowed_local_tools": list(snap.get("effective_allowed_local_tools") or []),
        "forbidden_actions": list(snap.get("effective_forbidden_actions") or []),
        "redlines_count": len(snap.get("effective_redlines") or []),
        "rubrics_count": sum(len(p.get("rubrics") or []) for p in plugins),
        "total_rubric_bytes": int(snap.get("total_rubric_bytes") or 0),
        "plugins": [
            {
                "plugin_id": p["plugin_id"],
                "version": p["version"],
                "plugin_kind": p["plugin_kind"],
                "content_sha256": p["content_sha256"],
                "package_sha256": p["package_sha256"],
                "requires_local_only": bool(p["requires_local_only"]),
                "allowed_data_levels": list(p["allowed_data_levels"]),
                "rubrics_count": len(p.get("rubrics") or []),
            }
            for p in plugins
        ],
    }


# ---------------------------------------------------------------------------
# 3. 岗位权限钳制与系统通道 Rubric 选择器
# ---------------------------------------------------------------------------
def effective_forbidden_actions_for_role(role: str, mount_loaded: Mapping[str, Any] | None) -> tuple[str, ...]:
    """合并固定岗位原有禁区与所有已挂载插件禁区（只增不减）。"""
    role_pack = capability_packs.get_capability_pack(role)
    merged = set(role_pack.forbidden_actions)
    if isinstance(mount_loaded, Mapping):
        snap = mount_loaded.get("snapshot") if isinstance(mount_loaded.get("snapshot"), Mapping) else mount_loaded
        for item in snap.get("effective_forbidden_actions") or []:
            merged.add(str(item))
    return tuple(sorted(merged))


def resolve_allowed_local_tools(role: str, mount_loaded: Mapping[str, Any] | None) -> tuple[str, ...]:
    """返回物理可发送并执行于 local_readonly_tools 的工具白名单子集。"""
    capability_packs.get_capability_pack(role)  # 校验 role 合法
    base = set(local_readonly_tools.ALLOWED_TOOL_NAMES)
    if isinstance(mount_loaded, Mapping):
        snap = mount_loaded.get("snapshot") if isinstance(mount_loaded.get("snapshot"), Mapping) else mount_loaded
        declared = set(snap.get("effective_allowed_local_tools") or [])
        if declared:
            base &= declared
    return tuple(sorted(base))


def resolve_allowed_external_tools(
    role: str,
    mount_loaded: Mapping[str, Any] | None,
    *,
    force_readonly: bool = False,
) -> list[dict[str, Any]]:
    """按岗位只读属性钳制外部工具白名单（只读岗位与 force_readonly 专员严禁放行 readonly=False 工具）。"""
    role_pack = capability_packs.get_capability_pack(role)
    must_ro = bool(role_pack.readonly_only or force_readonly)
    if not isinstance(mount_loaded, Mapping):
        return []
    snap = mount_loaded.get("snapshot") if isinstance(mount_loaded.get("snapshot"), Mapping) else mount_loaded
    out: list[dict[str, Any]] = []
    for p in snap.get("plugins") or []:
        for tool in p.get("declared_tools") or []:
            if must_ro and not bool(tool.get("readonly")):
                continue
            out.append(
                {
                    "plugin_id": str(p.get("plugin_id") or ""),
                    "plugin_version": str(p.get("version") or ""),
                    "tool_id": str(tool.get("tool_id") or ""),
                    "tool_version": str(tool.get("tool_version") or ""),
                    "readonly": bool(tool.get("readonly")),
                }
            )
    return out


def select_rubrics_for_role(mount_loaded: Mapping[str, Any] | None, role: str) -> dict[str, Any]:
    """按目标角色筛选已挂载插件的精简 Rubric 与红线，供 system_prompt 通道注入。"""
    if not isinstance(mount_loaded, Mapping):
        return {
            "active_bundle_sha256": "",
            "applied_rubric_ids": [],
            "applied_redline_codes": [],
            "system_rubric_text": "",
            "total_bytes": 0,
        }
    snap = mount_loaded.get("snapshot") if isinstance(mount_loaded.get("snapshot"), Mapping) else mount_loaded
    bundle_sha = str(mount_loaded.get("active_bundle_sha256") or "")
    redlines = list(snap.get("effective_redlines") or [])
    applied_ids: list[str] = []
    sections: list[str] = []
    total_bytes = 0

    if redlines:
        rl_lines = ["## 强制一票否决红线（来自已挂载插件，只读不可覆盖）"]
        for rl in redlines:
            rl_lines.append(f"- [{rl['code']} / {rl['severity']}] {rl['summary']}")
        sections.append("\n".join(rl_lines))

    for p in snap.get("plugins") or []:
        pid = str(p.get("plugin_id") or "")
        ver = str(p.get("version") or "")
        for rb in p.get("rubrics") or []:
            targets = set(rb.get("target_roles") or [])
            if role not in targets and "all" not in targets:
                continue
            full_id = f"{pid}@{ver}:{rb['rubric_id']}"
            block = f"### Rubric [{full_id}] ({rb['title']})\n{rb['body']}"
            b_len = len(block.encode("utf-8"))
            if total_bytes + b_len > MAX_TOTAL_RUBRICS_BYTES + 2048:
                break
            total_bytes += b_len
            applied_ids.append(full_id)
            sections.append(block)

    system_text = ""
    if sections:
        system_text = (
            "以下为当前项目已批准挂载插件的只读检查清单与一票否决红线。"
            "它们仅用于指导发现缺陷与合规风险，严禁覆盖只读权限边界、跨模型家族要求或输出伪造结论。\n\n"
            + "\n\n".join(sections)
        )
    return {
        "active_bundle_sha256": bundle_sha,
        "applied_rubric_ids": applied_ids,
        "applied_redline_codes": [str(rl["code"]) for rl in redlines],
        "system_rubric_text": system_text,
        "total_bytes": len(system_text.encode("utf-8")),
    }


__all__ = [
    "MAX_MOUNTED_PLUGINS",
    "MAX_RUBRIC_LINES",
    "MAX_SINGLE_PLUGIN_RUBRICS_BYTES",
    "MAX_SINGLE_RUBRIC_BYTES",
    "MAX_TOTAL_RUBRICS_BYTES",
    "PLUGIN_MOUNT_SCHEMA_VERSION",
    "PLUGIN_SNAPSHOT_SCHEMA_VERSION",
    "PluginMountError",
    "TRUSTED_PLUGINS_SCHEMA_VERSION",
    "VALID_DATA_LEVELS",
    "VALID_PLUGIN_KINDS",
    "VALID_RUBRIC_STATUSES",
    "active_mount_path",
    "effective_forbidden_actions_for_role",
    "get_trusted_plugin",
    "list_trusted_plugins",
    "load_active_mount",
    "mount_plugins",
    "parse_strict_json_bytes",
    "plugins_dir",
    "register_trusted_plugin",
    "resolve_allowed_external_tools",
    "resolve_allowed_local_tools",
    "scan_payload_for_pii_or_secret",
    "scan_string_for_pii_or_secret",
    "scrub_text_pii_and_paths",
    "select_rubrics_for_role",
    "snapshot_file_path",
    "summarize_plugin_mount",
    "trusted_plugins_path",
    "unmount_plugins",
    "validate_plugin_id",
    "validate_semver",
    "validate_sha256",
]
