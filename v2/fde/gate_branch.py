"""容器化断网非 root 分支门禁、声明式项目钩子与切服黑窗内核（v4.4 Change 3 · 三方红队加固版）。

安全边界（纯 Python 标准库，严守 R1 / R2 / R6 纪律，零扩大 R6_ALLOWED）：
1. **不可变 Commit SHA 锁定与防 Git RCE**：复用 `patch_git_apply` 的安全 Git 参数、隔离环境与
   `.git/config` 高危项扫描；默认拒绝脏工作树；通过 `git archive` 导出无 `.git` 洁净只读快照并
   与 `git ls-tree -r -z` 逐文件核对，彻底免疫 `.gitattributes export-ignore` 隐藏既有测试；
2. **`merge-base` 既有测试冻结 + 受控四眼升级**：允许新增回归测试文件（解除多轮 TDD 死锁），
   无条件阻断 `conftest.py`/`.gitattributes`/`sitecustomize.py`/`pytest.py` 等劫持文件及一切
   新增/修改的测试运行器配置；既有测试升级许可强制带密码学摘要 `approval_sha256`（绑定项目时
   强制回查 `events.jsonl` 真实四眼签认事件与过期时间防伪造/重放）；
3. **防自证的声明式 `.bandi/verify.json` 钩子**：权威钩子配置从 `merge-base` 锁定读取（候选篡改或
   删空钩子即阻断 `verify_config_tampered`）；外部探针回执与依赖实测快照严禁从候选快照读取，
   强制来自调用方受信 `receipts_dir` 且强制校验必填 64 位 `receipt_sha256`；支持 `uv.lock`/
   `poetry.lock`/`package-lock.json`/`requirements*.txt` 并禁止 0 包空通过；
4. **持久化切服黑窗 `cutover-windows.json`**：侧挂接入 `PERSISTENT_STATE_REGISTRY`（100% HA + 乐观锁 CAS），
   变更强制 `fde_lead`/`tenant_admin` 角色；`merge`/`cutover`/`deploy` 强制要求绑定黑窗上下文与容器测试。
"""

from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta, timezone, tzinfo
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import events as fde_events
from . import evidence_fidelity
from . import patch_docker_runner
from . import patch_filter
from . import patch_git_apply
from . import patch_tier0_ast
from . import security_primitives
from . import state_io
from . import store
from .fs_lock import process_file_lock

CUTOVER_SCHEMA_VERSION = "1.0"
CUTOVER_WINDOWS_FILENAME = "cutover-windows.json"
GATE_REPORT_SCHEMA_VERSION = "bandi-gate-branch/1.0"
VERIFY_CONFIG_RELPATH = ".bandi/verify.json"

GATE_ACTIONS: tuple[str, ...] = ("verify", "merge", "cutover", "deploy")
RELEASE_ACTIONS: frozenset[str] = frozenset({"merge", "cutover", "deploy"})
WINDOW_KINDS: tuple[str, ...] = ("recurring_weekly", "absolute_iso")
CUTOVER_ADMIN_ROLES: frozenset[str] = frozenset({"fde_lead", "tenant_admin"})
HOOK_STATES: tuple[str, ...] = ("passed", "failed", "skipped_undeclared", "skipped_not_executed")

_FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_FIXED_OFFSET_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")
_HIJACK_BASENAMES: frozenset[str] = frozenset(
    {
        "sitecustomize.py",
        "usercustomize.py",
        "pytest.py",
        "unittest.py",
        "_pytest.py",
        "nose.py",
        "build.rs",
        "conftest.py",
        ".gitattributes",
    }
)
_FALLBACK_TZ_OFFSETS: Mapping[str, int] = {
    "UTC": 0,
    "Etc/UTC": 0,
    "GMT": 0,
    "Asia/Shanghai": 8 * 60,
    "Asia/Chongqing": 8 * 60,
    "Asia/Hong_Kong": 8 * 60,
    "Asia/Singapore": 8 * 60,
    "Asia/Taipei": 8 * 60,
    "Asia/Tokyo": 9 * 60,
    "Asia/Seoul": 9 * 60,
    "Asia/Kolkata": 5 * 60 + 30,
    "Europe/London": 0,
    "America/New_York": -5 * 60,
    "America/Los_Angeles": -8 * 60,
}


class GateBranchError(ValueError):
    """分支门禁、测试冻结、声明式钩子或切服黑窗校验错误。"""

    def __init__(self, code: str, message: str, *, exit_code: int = 2) -> None:
        self.code = str(code)
        self.exit_code = int(exit_code)
        super().__init__(message)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat(timespec="seconds")


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 240) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise GateBranchError("invalid", f"{label} 必须是字符串", exit_code=1)
    if required and not text:
        raise GateBranchError("invalid", f"{label} 不能为空", exit_code=1)
    if len(text) > max_len:
        raise GateBranchError("invalid", f"{label} 超过长度上限 {max_len}", exit_code=1)
    return text


def _is_safe_archive_relpath(rel_posix: str) -> bool:
    """校验归档相对路径无穿越、无控制字符、无盘符，支持合法点文件与安全 Unicode 文件名。"""
    clean = str(rel_posix or "").replace("\\", "/")
    if not clean or clean.startswith("/") or ":" in clean or any(ord(ch) < 32 for ch in clean):
        return False
    parts = clean.split("/")
    if any(not p or p in (".", "..") for p in parts):
        return False
    return True


def _is_sensitive_archive_relpath(rel_posix: str) -> bool:
    """判断归档内普通文件是否为敏感凭据/数据库/密钥（放行合法点文件如 .github/* 与 Unicode 源码）。"""
    clean = str(rel_posix or "").replace("\\", "/")
    if not _is_safe_archive_relpath(clean):
        return True
    parts = clean.split("/")
    for seg in parts[:-1]:
        if patch_filter.is_blocked_dir_name(seg):
            return True
    leaf = parts[-1]
    low = leaf.lower()
    if low in patch_filter.local_readonly_tools._SENSITIVE_EXACT_NAMES or low in patch_filter._EXTRA_BLOCKED_EXACT:
        return True
    if low == ".env" or low.startswith(".env."):
        if not any(low.endswith(sfx) for sfx in (".example", ".sample", ".template")):
            return True
    if any(low.endswith(sfx) for sfx in patch_filter.local_readonly_tools._SENSITIVE_SUFFIXES):
        return True
    if any(low.endswith(sfx) for sfx in patch_filter._EXTRA_BLOCKED_SUFFIXES):
        return True
    if patch_filter.local_readonly_tools._SENSITIVE_NAME_RE.search(leaf):
        return True
    return False


def _resolve_timezone(tz_name: str) -> tzinfo:
    clean = _clean_str(tz_name or "Asia/Shanghai", "timezone", required=True, max_len=64)
    if clean.upper() in ("UTC", "Z"):
        return timezone.utc
    m_off = _FIXED_OFFSET_RE.match(clean)
    if m_off:
        sign = 1 if m_off.group(1) == "+" else -1
        hh, mm = int(m_off.group(2)), int(m_off.group(3))
        if hh > 14 or mm > 59:
            raise GateBranchError("invalid_timezone", f"时区偏移非法：{clean!r}")
        return timezone(timedelta(minutes=sign * (hh * 60 + mm)))
    try:
        return ZoneInfo(clean)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        if clean in _FALLBACK_TZ_OFFSETS:
            return timezone(timedelta(minutes=_FALLBACK_TZ_OFFSETS[clean]))
        raise GateBranchError("invalid_timezone", f"无法识别或宿主机不支持的时区：{clean!r}") from None


def _parse_hhmm(raw: str, label: str) -> tuple[int, int]:
    text = _clean_str(raw, label, required=True, max_len=8)
    m = _HHMM_RE.match(text)
    if not m:
        raise GateBranchError("invalid", f"{label} 必须为 HH:MM（00:00–23:59）：{raw!r}", exit_code=1)
    return int(m.group(1)), int(m.group(2))


def _parse_iso_dt(raw: str, label: str, default_tz: tzinfo) -> datetime:
    text = _clean_str(raw, label, required=True, max_len=64)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise GateBranchError("invalid", f"{label} 不是合法 ISO-8601 时间：{raw!r}", exit_code=1) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


# ---------------------------------------------------------------------------
# 1. 持久化切服黑窗（cutover-windows.json，PERSISTENT_STATE_REGISTRY 域 61 + HA CAS）
# ---------------------------------------------------------------------------
def cutover_windows_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / CUTOVER_WINDOWS_FILENAME


def _lock_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store._fde_lock_path(store.engagement_dir(Path(data_dir), eid) / "engagement.json")


def normalize_cutover_window(raw: Mapping[str, Any]) -> dict[str, Any]:
    """校验并规范化单条切服黑窗规格（支持周周期含跨午夜与绝对 ISO 窗口）。"""
    if not isinstance(raw, Mapping):
        raise GateBranchError("invalid", "cutover window 条目必须是对象", exit_code=1)
    wid = store.validate_safe_id(str(raw.get("window_id") or ""), "window_id")
    label = security_primitives.scrub_text_pii_and_secrets(
        _clean_str(raw.get("label"), "label", required=True, max_len=160),
        max_len=160,
    )
    kind = _clean_str(raw.get("kind") or "recurring_weekly", "kind", required=True, max_len=32).lower()
    if kind not in WINDOW_KINDS:
        raise GateBranchError("invalid", f"window.kind 必须是 {WINDOW_KINDS}", exit_code=1)
    tz_name = _clean_str(raw.get("timezone") or "Asia/Shanghai", "timezone", required=True, max_len=64)
    tz_obj = _resolve_timezone(tz_name)

    raw_actions = raw.get("blocked_actions")
    if raw_actions is None:
        actions = ["merge", "cutover", "deploy"]
    else:
        if isinstance(raw_actions, (str, bytes)) or not isinstance(raw_actions, Sequence):
            raise GateBranchError("invalid", "blocked_actions 必须是字符串列表", exit_code=1)
        actions = []
        for item in raw_actions:
            act = str(item or "").strip().lower()
            if act not in GATE_ACTIONS:
                raise GateBranchError("invalid", f"未知 blocked_action：{act!r}", exit_code=1)
            if act not in actions:
                actions.append(act)
        if not actions:
            raise GateBranchError("invalid", "blocked_actions 不能为空", exit_code=1)

    base: dict[str, Any] = {
        "window_id": wid,
        "label": label,
        "kind": kind,
        "timezone": tz_name,
        "blocked_actions": actions,
    }
    if kind == "recurring_weekly":
        raw_days = raw.get("weekdays")
        if raw_days is None:
            weekdays = [0, 1, 2, 3, 4, 5, 6]
        else:
            if not isinstance(raw_days, Sequence) or isinstance(raw_days, (str, bytes)):
                raise GateBranchError("invalid", "weekdays 必须是 0..6 整数列表", exit_code=1)
            weekdays = []
            for d in raw_days:
                if isinstance(d, bool) or not isinstance(d, int) or d < 0 or d > 6:
                    raise GateBranchError("invalid", f"weekdays 元素必须为 0..6 整数：{d!r}", exit_code=1)
                if d not in weekdays:
                    weekdays.append(d)
            if not weekdays:
                raise GateBranchError("invalid", "weekdays 不能为空", exit_code=1)
        sh, sm = _parse_hhmm(str(raw.get("start_hhmm") or ""), "start_hhmm")
        eh, em = _parse_hhmm(str(raw.get("end_hhmm") or ""), "end_hhmm")
        if (sh, sm) == (eh, em):
            raise GateBranchError("invalid", "start_hhmm 与 end_hhmm 不能相同", exit_code=1)
        base["weekdays"] = sorted(weekdays)
        base["start_hhmm"] = f"{sh:02d}:{sm:02d}"
        base["end_hhmm"] = f"{eh:02d}:{em:02d}"
    else:
        dt_start = _parse_iso_dt(str(raw.get("start_iso") or ""), "start_iso", tz_obj)
        dt_end = _parse_iso_dt(str(raw.get("end_iso") or ""), "end_iso", tz_obj)
        if dt_end <= dt_start:
            raise GateBranchError("invalid", "absolute_iso 窗口要求 end_iso 晚于 start_iso", exit_code=1)
        base["start_iso"] = dt_start.isoformat()
        base["end_iso"] = dt_end.isoformat()
    return base


def load_cutover_windows(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读加载项目切服黑窗配置；文件或条目损坏时返回 status='corrupt' 供 fail-closed 阻断。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GateBranchError("invalid", str(exc), exit_code=1) from exc
    path = cutover_windows_path(Path(data_dir), eid)
    try:
        doc = state_io.read_json_doc(
            Path(data_dir),
            namespace="cutover_windows",
            doc_key=eid,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        return {
            "schema_version": CUTOVER_SCHEMA_VERSION,
            "status": "corrupt",
            "configured": True,
            "engagement_id": eid,
            "windows": [],
            "error": f"cutover-windows.json 损坏：{type(exc).__name__}",
        }
    if doc is None:
        return {
            "schema_version": CUTOVER_SCHEMA_VERSION,
            "status": "default",
            "configured": False,
            "engagement_id": eid,
            "windows": [],
            "updated_at": "",
            "updated_by": "",
        }
    if not isinstance(doc, Mapping) or not isinstance(doc.get("windows"), list):
        return {
            "schema_version": CUTOVER_SCHEMA_VERSION,
            "status": "corrupt",
            "configured": True,
            "engagement_id": eid,
            "windows": [],
            "error": "cutover-windows.json 结构非法",
        }
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        for row in doc["windows"]:
            norm = normalize_cutover_window(row)
            if norm["window_id"] in seen:
                raise GateBranchError("corrupt", f"重复 window_id：{norm['window_id']}")
            seen.add(norm["window_id"])
            validated.append(norm)
    except (GateBranchError, ValueError) as exc:
        return {
            "schema_version": CUTOVER_SCHEMA_VERSION,
            "status": "corrupt",
            "configured": True,
            "engagement_id": eid,
            "windows": [],
            "error": f"cutover-windows.json 包含非法窗口：{exc}",
        }
    return {
        "schema_version": str(doc.get("schema_version") or CUTOVER_SCHEMA_VERSION),
        "status": "valid",
        "configured": True,
        "engagement_id": eid,
        "windows": validated,
        "updated_at": str(doc.get("updated_at") or ""),
        "updated_by": str(doc.get("updated_by") or ""),
    }


def save_cutover_windows(
    data_dir: Path,
    engagement_id: str,
    windows: Sequence[Mapping[str, Any]],
    *,
    actor: str,
    actor_role: str = "",
    expected_version: int | None = None,
) -> dict[str, Any]:
    """原子保存项目切服黑窗列表（强制角色校验 + HA 乐观锁 CAS）并记入事件账。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GateBranchError("invalid", str(exc), exit_code=1) from exc
    if not store.engagement_exists(Path(data_dir), eid):
        raise GateBranchError("not_found", f"Engagement 不存在：{eid}", exit_code=1)
    role = _clean_str(actor_role, "actor_role", required=False, max_len=40).lower()
    if role not in CUTOVER_ADMIN_ROLES:
        raise GateBranchError(
            "forbidden",
            f"仅 {sorted(CUTOVER_ADMIN_ROLES)} 可修改切服黑窗配置，当前角色：{role or '<missing>'}",
            exit_code=1,
        )
    clean_actor = _clean_str(actor, "actor", required=True, max_len=160)
    if isinstance(windows, (str, bytes)) or not isinstance(windows, Sequence):
        raise GateBranchError("invalid", "windows 必须是数组", exit_code=1)
    if len(windows) > 64:
        raise GateBranchError("invalid", "切服黑窗条数超过上限 64", exit_code=1)

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in windows:
        norm = normalize_cutover_window(row)
        if norm["window_id"] in seen:
            raise GateBranchError("invalid", f"重复 window_id：{norm['window_id']}", exit_code=1)
        seen.add(norm["window_id"])
        normalized.append(norm)

    payload = {
        "schema_version": CUTOVER_SCHEMA_VERSION,
        "engagement_id": eid,
        "windows": normalized,
        "updated_at": _now_iso(),
        "updated_by": clean_actor,
    }
    with process_file_lock(_lock_path(Path(data_dir), eid)):
        fp = cutover_windows_path(Path(data_dir), eid)
        ha_on = state_io.is_ha_mode(Path(data_dir))
        if ha_on:
            _cur, cur_ver = state_io.read_json_doc_with_version(
                Path(data_dir),
                namespace="cutover_windows",
                doc_key=eid,
                file_path=fp,
            )
            cas_ver = cur_ver if expected_version is None else int(expected_version)
        else:
            cas_ver = None
        try:
            state_io.write_json_doc(
                Path(data_dir),
                namespace="cutover_windows",
                doc_key=eid,
                engagement_id=eid,
                file_path=fp,
                payload=payload,
                expected_version=cas_ver,
            )
        except state_io.StateIoError as exc:
            if exc.code == "version_conflict":
                raise GateBranchError("version_conflict", "切服黑窗并发修改冲突，请刷新后重试", exit_code=2) from None
            raise GateBranchError("corrupt", f"保存切服黑窗失败：{exc}", exit_code=1) from None
    fde_events.append_event(
        Path(data_dir),
        eid,
        "signoff.recorded",
        {
            "scope": "deliverable",
            "target": "cutover_windows",
            "decision": "approved",
            "actor_email": clean_actor,
            "comment": f"updated {len(normalized)} cutover windows",
        },
        actor=clean_actor,
    )
    return {**payload, "status": "valid", "configured": True}


def evaluate_cutover_windows(
    windows_doc_or_list: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    action: str = "cutover",
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """评估指定动作与时刻是否落入活跃黑窗；配置损坏或时区非法时一律 fail-closed 阻断。"""
    clean_action = _clean_str(action or "cutover", "action", required=True, max_len=24).lower()
    if clean_action not in GATE_ACTIONS:
        raise GateBranchError("invalid", f"action 必须是 {GATE_ACTIONS}", exit_code=1)

    if now is None:
        eval_dt = _now_utc()
    elif isinstance(now, datetime):
        eval_dt = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    else:
        eval_dt = _parse_iso_dt(str(now), "now", timezone.utc)

    if isinstance(windows_doc_or_list, Mapping):
        if windows_doc_or_list.get("status") == "corrupt":
            return {
                "allowed": False,
                "blocked": True,
                "code": "cutover_windows_corrupt",
                "action": clean_action,
                "evaluated_at": eval_dt.isoformat(timespec="seconds"),
                "checked_count": 0,
                "matched_windows": [],
                "reason": str(windows_doc_or_list.get("error") or "cutover-windows.json 已损坏（fail-closed）"),
            }
        raw_list = windows_doc_or_list.get("windows") or []
    else:
        raw_list = list(windows_doc_or_list)

    matched: list[dict[str, Any]] = []
    checked = 0
    for row in raw_list:
        try:
            win = normalize_cutover_window(row)
            tz_obj = _resolve_timezone(win["timezone"])
        except (GateBranchError, ValueError) as exc:
            return {
                "allowed": False,
                "blocked": True,
                "code": "cutover_windows_corrupt",
                "action": clean_action,
                "evaluated_at": eval_dt.isoformat(timespec="seconds"),
                "checked_count": checked,
                "matched_windows": [],
                "reason": f"黑窗配置非法（fail-closed）：{exc}",
            }
        checked += 1
        if clean_action not in win["blocked_actions"]:
            continue

        local_dt = eval_dt.astimezone(tz_obj)
        hit = False
        release_hint = ""
        if win["kind"] == "recurring_weekly":
            sh, sm = _parse_hhmm(win["start_hhmm"], "start_hhmm")
            eh, em = _parse_hhmm(win["end_hhmm"], "end_hhmm")
            start_t = dt_time(sh, sm)
            end_t = dt_time(eh, em)
            cur_t = dt_time(local_dt.hour, local_dt.minute, local_dt.second)
            weekdays = set(win["weekdays"])
            if start_t < end_t:
                if local_dt.weekday() in weekdays and start_t <= cur_t < end_t:
                    hit = True
                    release_hint = f"{local_dt.date().isoformat()}T{win['end_hhmm']} ({win['timezone']})"
            else:
                prev_wd = (local_dt.weekday() - 1) % 7
                if (local_dt.weekday() in weekdays and cur_t >= start_t) or (
                    prev_wd in weekdays and cur_t < end_t
                ):
                    hit = True
                    next_day = local_dt.date() if cur_t < end_t else (local_dt.date() + timedelta(days=1))
                    release_hint = f"{next_day.isoformat()}T{win['end_hhmm']} ({win['timezone']})"
        else:
            dt_start = _parse_iso_dt(win["start_iso"], "start_iso", tz_obj)
            dt_end = _parse_iso_dt(win["end_iso"], "end_iso", tz_obj)
            if dt_start <= eval_dt < dt_end:
                hit = True
                release_hint = dt_end.astimezone(tz_obj).isoformat(timespec="seconds")

        if hit:
            matched.append(
                {
                    "window_id": win["window_id"],
                    "label": win["label"],
                    "timezone": win["timezone"],
                    "release_hint": release_hint,
                }
            )

    if matched:
        labels = ", ".join(f"{m['label']}（放行参考 {m['release_hint']}）" for m in matched)
        return {
            "allowed": False,
            "blocked": True,
            "code": "cutover_window_blocked",
            "action": clean_action,
            "evaluated_at": eval_dt.isoformat(timespec="seconds"),
            "checked_count": checked,
            "matched_windows": matched,
            "reason": f"当前时刻落入切服黑窗，禁止执行 {clean_action}：{labels}",
        }
    return {
        "allowed": True,
        "blocked": False,
        "code": "",
        "action": clean_action,
        "evaluated_at": eval_dt.isoformat(timespec="seconds"),
        "checked_count": checked,
        "matched_windows": [],
        "reason": "",
    }


# ---------------------------------------------------------------------------
# 2. 不可变 Git 树完整性导出 + merge-base 既有测试冻结与受验四眼升级许可
# ---------------------------------------------------------------------------
def _git_ls_tree_regular_files(
    repo_root: Path,
    commit_sha: str,
    *,
    git_env: Mapping[str, str],
) -> set[str]:
    """列出指定不可变 commit 树中的所有普通文件（mode 100644/100755），用于拦截 export-ignore 隐藏测试。"""
    git_bin = shutil.which("git")
    if not git_bin:
        raise GateBranchError("git_unavailable", "宿主机未找到 git 可执行文件", exit_code=1)
    cmd = [git_bin, *patch_git_apply._SAFE_GIT_ARGS, "ls-tree", "-r", "-z", "--full-tree", commit_sha]
    try:
        raw = subprocess.check_output(cmd, cwd=str(repo_root), env=dict(git_env), stderr=subprocess.STDOUT, timeout=30.0)
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired) as exc:
        raise GateBranchError("git_error", f"git ls-tree {commit_sha} 失败：{type(exc).__name__}", exit_code=1) from None
    files: set[str] = set()
    for entry in raw.split(b"\x00"):
        if not entry or b"\t" not in entry:
            continue
        meta_b, path_b = entry.split(b"\t", 1)
        meta = meta_b.decode("ascii", errors="replace").split()
        if not meta:
            continue
        mode = meta[0]
        if mode in ("100644", "100755"):
            files.add(path_b.decode("utf-8", errors="replace").replace("\\", "/"))
    return files


def _git_read_commit_file_text(
    repo_root: Path,
    commit_sha: str,
    rel_posix: str,
    *,
    git_env: Mapping[str, str],
) -> str | None:
    """只读读取指定 commit 中某文件 UTF-8 文本（不存在返回 None）。"""
    git_bin = shutil.which("git")
    if not git_bin:
        return None
    cmd = [git_bin, *patch_git_apply._SAFE_GIT_ARGS, "cat-file", "-p", f"{commit_sha}:{rel_posix}"]
    try:
        raw = subprocess.check_output(cmd, cwd=str(repo_root), env=dict(git_env), stderr=subprocess.STDOUT, timeout=20.0)
    except subprocess.CalledProcessError:
        return None
    except (OSError, subprocess.TimeoutExpired):
        return None
    return raw.decode("utf-8", errors="replace")


def _git_archive_extract_clean(
    repo_root: Path,
    head_sha: str,
    dest_dir: Path,
    *,
    git_env: Mapping[str, str],
) -> dict[str, Any]:
    """用 `git archive --format=tar <head_sha>` 解包无 `.git` 快照，并核对 `git ls-tree` 防 export-ignore 隐藏测试。"""
    git_bin = shutil.which("git")
    if not git_bin:
        raise GateBranchError("git_unavailable", "宿主机未找到 git 可执行文件", exit_code=1)
    expected_tree_files = _git_ls_tree_regular_files(repo_root, head_sha, git_env=git_env)
    cmd = [git_bin, *patch_git_apply._SAFE_GIT_ARGS, "archive", "--format=tar", head_sha]
    try:
        tar_bytes = subprocess.check_output(
            cmd,
            cwd=str(repo_root),
            env=dict(git_env),
            stderr=subprocess.STDOUT,
            timeout=60.0,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.output or b"").decode("utf-8", errors="replace").strip()[:240]
        raise GateBranchError("git_error", f"git archive {head_sha} 失败：{detail}", exit_code=1) from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateBranchError("git_error", f"git archive 执行失败：{type(exc).__name__}", exit_code=1) from None

    dst_root = Path(dest_dir).resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    extracted_paths: set[str] = set()
    skipped_sensitive_paths: set[str] = set()
    extracted_bytes = 0
    skipped_symlinks = 0

    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
        for member in tf.getmembers():
            raw_name = member.name.replace("\\", "/")
            while raw_name.startswith("./"):
                raw_name = raw_name[2:]
            if not raw_name or raw_name.startswith("/") or ".." in raw_name.split("/"):
                raise GateBranchError("unsafe_archive", f"git archive 包含越界路径：{member.name!r}")
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                skipped_symlinks += 1
                continue
            if member.isdir() or not member.isreg():
                continue
            if raw_name != VERIFY_CONFIG_RELPATH and _is_sensitive_archive_relpath(raw_name):
                skipped_sensitive_paths.add(raw_name)
                continue
            target = (dst_root / raw_name).resolve()
            if not target.is_relative_to(dst_root):
                raise GateBranchError("unsafe_archive", f"解包路径越界：{raw_name}")
            src_fh = tf.extractfile(member)
            if src_fh is None:
                continue
            data = src_fh.read()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            extracted_paths.add(raw_name)
            extracted_bytes += len(data)

    # 防 .gitattributes export-ignore 静默省略既有测试或验证配置
    expected_non_sensitive = {
        p for p in expected_tree_files if p == VERIFY_CONFIG_RELPATH or not _is_sensitive_archive_relpath(p)
    }
    omitted = sorted(expected_non_sensitive - extracted_paths - skipped_sensitive_paths)
    if omitted:
        raise GateBranchError(
            "archive_file_omitted",
            f"git archive 省略了树内非敏感文件（疑似 .gitattributes export-ignore 隐藏文件）：{', '.join(omitted[:10])}",
            exit_code=2,
        )

    return {
        "extracted_files": len(extracted_paths),
        "extracted_bytes": extracted_bytes,
        "skipped_sensitive": len(skipped_sensitive_paths),
        "skipped_symlinks": skipped_symlinks,
    }


def _parse_name_status_lines(raw_output: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for raw_line in raw_output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        code = parts[0].strip()
        if code.startswith(("R", "C")) and len(parts) >= 3:
            entries.append({"status": code[0], "old_path": parts[1].replace("\\", "/"), "path": parts[2].replace("\\", "/")})
        else:
            entries.append({"status": code[0], "old_path": parts[1].replace("\\", "/"), "path": parts[1].replace("\\", "/")})
    return entries


def _is_hijack_path(rel_posix: str) -> bool:
    clean = str(rel_posix or "").replace("\\", "/")
    parts = [p.lower() for p in clean.split("/") if p]
    if not parts:
        return False
    if parts[-1] in _HIJACK_BASENAMES:
        return True
    if parts[0] in patch_tier0_ast._HARNESS_HIJACK_DIRS:
        return True
    return False


def _is_test_runner_config_path(rel_posix: str) -> bool:
    leaf = Path(str(rel_posix or "").replace("\\", "/")).name.lower()
    return leaf in patch_tier0_ast._TEST_RUNNER_CONFIG_NAMES


def compute_test_upgrade_approval_sha(payload: Mapping[str, Any]) -> str:
    """计算四眼测试升级许可的规范化 SHA-256 摘要。"""
    core = {
        "merge_base_sha": str(payload.get("merge_base_sha") or "").strip().lower(),
        "head_sha": str(payload.get("head_sha") or "").strip().lower(),
        "author_actor": str(payload.get("author_actor") or "").strip(),
        "reviewer_actor": str(payload.get("reviewer_actor") or "").strip(),
        "reason": str(payload.get("reason") or "").strip(),
        "approved_paths": sorted(str(p).strip().replace("\\", "/") for p in (payload.get("approved_paths") or [])),
        "expires_at": str(payload.get("expires_at") or "").strip(),
        "approval_event_id": str(payload.get("approval_event_id") or "").strip(),
    }
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def issue_test_upgrade_approval(
    data_dir: Path,
    engagement_id: str,
    *,
    merge_base_sha: str,
    head_sha: str,
    author_actor: str,
    reviewer_actor: str,
    reviewer_role: str = "fde_lead",
    reason: str,
    approved_paths: Sequence[str],
    expires_at: str = "",
) -> dict[str, Any]:
    """在项目事件账签发绑定精确 SHA、满足独立四眼且带防篡改摘要的既有测试升级许可。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    if not store.engagement_exists(Path(data_dir), eid):
        raise GateBranchError("not_found", f"Engagement 不存在：{eid}", exit_code=1)
    clean_role = _clean_str(reviewer_role, "reviewer_role", required=True, max_len=40).lower()
    if clean_role not in ("fde_lead", "tenant_admin", "reviewer"):
        raise GateBranchError("forbidden", f"角色 {clean_role} 无权签发测试升级许可", exit_code=1)
    mb = _clean_str(merge_base_sha, "merge_base_sha", required=True, max_len=40).lower()
    hd = _clean_str(head_sha, "head_sha", required=True, max_len=40).lower()
    if not (_FULL_SHA_RE.match(mb) and _FULL_SHA_RE.match(hd)):
        raise GateBranchError("invalid", "merge_base_sha 与 head_sha 必须是 40 位十六进制 SHA", exit_code=1)
    author = _clean_str(author_actor, "author_actor", required=True, max_len=160)
    reviewer = _clean_str(reviewer_actor, "reviewer_actor", required=True, max_len=160)
    if security_primitives.same_actor_identity(author, reviewer):
        raise GateBranchError("self_approval_forbidden", "四眼原则：reviewer_actor 不能与 author_actor 相同")
    clean_reason = security_primitives.scrub_text_pii_and_secrets(_clean_str(reason, "reason", required=True, max_len=300), max_len=300)
    paths: list[str] = []
    for p in approved_paths:
        cp = str(p or "").strip().replace("\\", "/")
        if not _is_safe_archive_relpath(cp):
            raise GateBranchError("invalid_test_upgrade", f"approved_paths 含非法路径：{p!r}", exit_code=1)
        if _is_hijack_path(cp):
            raise GateBranchError("test_hijack_blocked", f"严禁为高危劫持文件颁发升级许可：{cp}")
        if cp not in paths:
            paths.append(cp)
    if not paths:
        raise GateBranchError("invalid_test_upgrade", "approved_paths 不能为空", exit_code=1)
    clean_exp = ""
    if expires_at:
        clean_exp = _parse_iso_dt(expires_at, "expires_at", timezone.utc).isoformat()

    evt = fde_events.append_event(
        Path(data_dir),
        eid,
        "signoff.recorded",
        {
            "scope": "deliverable",
            "target": f"test_upgrade:{hd[:12]}",
            "decision": "approved",
            "actor_email": reviewer,
            "comment": f"mb={mb[:12]} paths={','.join(sorted(paths))[:120]} | {clean_reason[:80]}",
        },
        actor=reviewer,
    )
    approval: dict[str, Any] = {
        "merge_base_sha": mb,
        "head_sha": hd,
        "author_actor": author,
        "reviewer_actor": reviewer,
        "reason": clean_reason,
        "approved_paths": sorted(paths),
        "expires_at": clean_exp,
        "approval_event_id": str(evt["event_id"]),
    }
    approval["approval_sha256"] = compute_test_upgrade_approval_sha(approval)
    return approval


def _validate_test_upgrade_approval(
    approval: Mapping[str, Any],
    *,
    merge_base_sha: str,
    head_sha: str,
    data_dir: Path | None = None,
    engagement_id: str = "",
    eval_now: datetime | None = None,
) -> dict[str, Any]:
    """校验绑定精确 SHA、四眼分离、未过期、完整摘要且（绑定项目时）经事件账实证的测试升级许可。"""
    if not isinstance(approval, Mapping):
        raise GateBranchError("invalid_test_upgrade", "approved_test_upgrade 必须是 JSON 对象")
    a_mb = str(approval.get("merge_base_sha") or "").strip().lower()
    a_hd = str(approval.get("head_sha") or "").strip().lower()
    if a_mb != merge_base_sha or a_hd != head_sha:
        raise GateBranchError(
            "test_upgrade_sha_mismatch",
            f"测试升级许可 SHA 不匹配（期望 merge_base={merge_base_sha[:12]}, head={head_sha[:12]}）",
        )
    author = _clean_str(approval.get("author_actor"), "author_actor", required=True, max_len=160)
    reviewer = _clean_str(approval.get("reviewer_actor"), "reviewer_actor", required=True, max_len=160)
    if security_primitives.same_actor_identity(author, reviewer):
        raise GateBranchError("self_approval_forbidden", "测试升级许可违反四眼原则：reviewer_actor 不能与 author_actor 相同")
    reason = security_primitives.scrub_text_pii_and_secrets(
        _clean_str(approval.get("reason"), "reason", required=True, max_len=300),
        max_len=300,
    )
    raw_paths = approval.get("approved_paths")
    if isinstance(raw_paths, (str, bytes)) or not isinstance(raw_paths, Sequence) or not raw_paths:
        raise GateBranchError("invalid_test_upgrade", "approved_paths 必须是非空相对路径数组")
    paths: list[str] = []
    for p in raw_paths:
        clean_p = str(p or "").strip().replace("\\", "/")
        if not _is_safe_archive_relpath(clean_p):
            raise GateBranchError("invalid_test_upgrade", f"approved_paths 含非法路径：{p!r}")
        if _is_hijack_path(clean_p):
            raise GateBranchError("test_hijack_blocked", f"严禁为测试劫持文件颁发升级许可：{clean_p}")
        if clean_p not in paths:
            paths.append(clean_p)

    exp_str = str(approval.get("expires_at") or "").strip()
    if exp_str:
        exp_dt = _parse_iso_dt(exp_str, "expires_at", timezone.utc)
        now_dt = eval_now if eval_now is not None else _now_utc()
        if now_dt > exp_dt:
            raise GateBranchError("test_upgrade_expired", "测试升级许可已过期，请由独立复核人重新签发")

    declared_sha = str(approval.get("approval_sha256") or "").strip().lower()
    if not _SHA256_RE.match(declared_sha):
        raise GateBranchError("unverified_test_upgrade", "测试升级许可缺少合法 64 位 approval_sha256 摘要")
    expected_sha = compute_test_upgrade_approval_sha(approval)
    if declared_sha != expected_sha:
        raise GateBranchError("unverified_test_upgrade", "测试升级许可 approval_sha256 校验失败（疑似篡改）")

    event_id = str(approval.get("approval_event_id") or "").strip()
    if data_dir is not None and engagement_id:
        if not event_id:
            raise GateBranchError("unverified_test_upgrade", "绑定项目时测试升级许可必须包含经事件账签认的 approval_event_id")
        evts = fde_events.load_events(Path(data_dir), engagement_id)
        expected_target = f"test_upgrade:{head_sha[:12]}"
        matched_evt = next(
            (
                e
                for e in evts
                if str(e.get("event_id") or "") == event_id
                and str(e.get("event_type") or "") == "signoff.recorded"
                and isinstance(e.get("payload"), Mapping)
                and e["payload"].get("scope") == "deliverable"
                and e["payload"].get("target") == expected_target
                and e["payload"].get("decision") == "approved"
                and security_primitives.same_actor_identity(str(e["payload"].get("actor_email") or ""), reviewer)
            ),
            None,
        )
        if matched_evt is None:
            raise GateBranchError("unverified_test_upgrade", f"事件账中未找到复核人 {reviewer} 签认的测试升级事件 {event_id}")

    return {
        "merge_base_sha": merge_base_sha,
        "head_sha": head_sha,
        "author_actor": author,
        "reviewer_actor": reviewer,
        "reason": reason,
        "approved_paths": sorted(paths),
        "expires_at": exp_str,
        "approval_event_id": event_id,
        "approval_sha256": declared_sha,
    }


def evaluate_test_freeze(
    diff_entries: Sequence[Mapping[str, str]],
    *,
    merge_base_sha: str,
    head_sha: str,
    approved_test_upgrade: Mapping[str, Any] | None = None,
    data_dir: Path | None = None,
    engagement_id: str = "",
    eval_now: datetime | None = None,
) -> dict[str, Any]:
    """判定 merge-base 既有测试冻结规则：允许新增回归测试，严拒劫持文件、新增运行器配置与未授权既有测试变更。"""
    added_tests: list[str] = []
    modified_base_tests: list[str] = []
    hijack_files: list[str] = []

    for row in diff_entries:
        st = str(row.get("status") or "").upper()
        old_p = str(row.get("old_path") or "")
        new_p = str(row.get("path") or "")
        for p in (old_p, new_p):
            if p and _is_hijack_path(p) and p not in hijack_files:
                hijack_files.append(p)
        if st == "A":
            if _is_test_runner_config_path(new_p):
                if new_p not in modified_base_tests:
                    modified_base_tests.append(new_p)
            elif patch_tier0_ast.is_test_file_relpath(new_p):
                added_tests.append(new_p)
        else:
            if patch_tier0_ast.is_test_file_relpath(old_p) or patch_tier0_ast.is_test_file_relpath(new_p):
                target = old_p if patch_tier0_ast.is_test_file_relpath(old_p) else new_p
                if target not in modified_base_tests:
                    modified_base_tests.append(target)

    if hijack_files:
        return {
            "passed": False,
            "code": "test_hijack_blocked",
            "added_test_files": sorted(added_tests),
            "modified_base_test_files": sorted(modified_base_tests),
            "unapproved_base_test_files": sorted(hijack_files),
            "approved_test_upgrades": [],
            "reason": f"检测到高危测试劫持/配置篡改文件：{', '.join(sorted(hijack_files))}",
        }

    if not modified_base_tests:
        return {
            "passed": True,
            "code": "",
            "added_test_files": sorted(added_tests),
            "modified_base_test_files": [],
            "unapproved_base_test_files": [],
            "approved_test_upgrades": [],
            "reason": "",
        }

    if approved_test_upgrade is None:
        return {
            "passed": False,
            "code": "frozen_base_test_modified",
            "added_test_files": sorted(added_tests),
            "modified_base_test_files": sorted(modified_base_tests),
            "unapproved_base_test_files": sorted(modified_base_tests),
            "approved_test_upgrades": [],
            "reason": f"merge-base 既有测试或运行器配置已冻结，未经独立四眼升级许可禁止变更：{', '.join(sorted(modified_base_tests))}",
        }

    validated = _validate_test_upgrade_approval(
        approved_test_upgrade,
        merge_base_sha=merge_base_sha,
        head_sha=head_sha,
        data_dir=data_dir,
        engagement_id=engagement_id,
        eval_now=eval_now,
    )
    allowed_set = set(validated["approved_paths"])
    unapproved = sorted(p for p in modified_base_tests if p not in allowed_set)
    if unapproved:
        return {
            "passed": False,
            "code": "frozen_base_test_modified",
            "added_test_files": sorted(added_tests),
            "modified_base_test_files": sorted(modified_base_tests),
            "unapproved_base_test_files": unapproved,
            "approved_test_upgrades": [validated],
            "reason": f"以下既有测试或运行器配置不在四眼升级许可清单内：{', '.join(unapproved)}",
        }
    return {
        "passed": True,
        "code": "",
        "added_test_files": sorted(added_tests),
        "modified_base_test_files": sorted(modified_base_tests),
        "unapproved_base_test_files": [],
        "approved_test_upgrades": [validated],
        "reason": "",
    }


# ---------------------------------------------------------------------------
# 3. 声明式 `.bandi/verify.json` 钩子核验（防候选自证、零宿主机 shell 注入）
# ---------------------------------------------------------------------------
def _safe_snapshot_file(root: Path, rel: str, label: str) -> Path:
    clean = str(rel or "").strip().replace("\\", "/")
    if not _is_safe_archive_relpath(clean):
        raise GateBranchError("invalid_verify_config", f"{label} 包含非法相对路径：{rel!r}", exit_code=1)
    cand = root / clean
    if cand.exists() and patch_filter.is_reparse_or_symlink(cand):
        raise GateBranchError("invalid_verify_config", f"{label} 不允许为符号链接：{rel!r}", exit_code=1)
    resolved = cand.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise GateBranchError("invalid_verify_config", f"{label} 路径越界：{rel!r}", exit_code=1)
    return resolved


def _require_str_list(raw: Any, label: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise GateBranchError("invalid_verify_config", f"{label} 必须是字符串数组", exit_code=1)
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise GateBranchError("invalid_verify_config", f"{label} 元素必须是非空字符串", exit_code=1)
        out.append(item.strip().replace("\\", "/"))
    return out


def _compute_dirs_tree_sha256(root: Path, rel_dirs: Sequence[str]) -> str:
    h = hashlib.sha256()
    for rel_d in sorted(rel_dirs):
        dpath = _safe_snapshot_file(root, rel_d.rstrip("/"), "source_dir")
        if not dpath.is_dir():
            continue
        for fp in sorted(p for p in dpath.rglob("*") if p.is_file() and not patch_filter.is_reparse_or_symlink(p)):
            rel_f = fp.relative_to(root.resolve()).as_posix()
            raw_b = fp.read_bytes()
            norm_b = raw_b.replace(b"\r\n", b"\n") if b"\x00" not in raw_b[:4096] else raw_b
            h.update(rel_f.encode("utf-8") + b"\x00" + hashlib.sha256(norm_b).digest() + b"\n")
    return h.hexdigest()


def _parse_requirements_lock(text: str) -> tuple[dict[str, str], list[str]]:
    pins: dict[str, str] = {}
    unpinned: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        if "==" in line:
            pkg, ver = line.split("==", 1)
            pkg_norm = re.sub(r"[-_.]+", "-", pkg.split("[", 1)[0].strip().lower())
            ver_clean = ver.split(";", 1)[0].strip().split()[0]
            if pkg_norm and ver_clean:
                pins[pkg_norm] = ver_clean
        else:
            unpinned.append(line[:80])
    return pins, unpinned


def _parse_uv_or_poetry_lock(text: str) -> dict[str, str]:
    parsed = tomllib.loads(text)
    pkgs = parsed.get("package")
    if not isinstance(pkgs, list):
        return {}
    pins: dict[str, str] = {}
    for row in pkgs:
        if isinstance(row, Mapping) and row.get("name") and row.get("version"):
            name = re.sub(r"[-_.]+", "-", str(row["name"]).strip().lower())
            ver = str(row["version"]).strip()
            if name and ver:
                pins[name] = ver
    return pins


def _parse_package_lock(text: str) -> dict[str, str]:
    parsed = json.loads(text)
    if not isinstance(parsed, Mapping):
        raise ValueError("package-lock.json 必须是对象")
    pins: dict[str, str] = {}
    packages = parsed.get("packages")
    if isinstance(packages, Mapping):
        for k, meta in packages.items():
            if not k or not isinstance(meta, Mapping):
                continue
            name = k.split("node_modules/")[-1].strip().lower()
            ver = str(meta.get("version") or "").strip()
            if name and ver:
                pins[name] = ver
    deps = parsed.get("dependencies")
    if isinstance(deps, Mapping):
        for k, meta in deps.items():
            if isinstance(meta, Mapping) and meta.get("version"):
                pins[str(k).strip().lower()] = str(meta["version"]).strip()
    return pins


def _parse_observed_versions(raw_obj: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw_obj, Mapping):
        for k, v in raw_obj.items():
            pkg = re.sub(r"[-_.]+", "-", str(k).strip().lower())
            if pkg and isinstance(v, str) and v.strip():
                out[pkg] = v.strip()
        return out
    if isinstance(raw_obj, list):
        for item in raw_obj:
            if isinstance(item, Mapping) and item.get("name") and item.get("version"):
                pkg = re.sub(r"[-_.]+", "-", str(item["name"]).strip().lower())
                out[pkg] = str(item["version"]).strip()
        return out
    raise ValueError("observed_packages_file 必须是对象或 pip list JSON 数组")


def _load_trusted_receipt_json(
    receipt_rel: str,
    *,
    receipts_dir: Path | None,
    head_sha: str = "",
    require_head_sha: bool = False,
) -> tuple[dict[str, Any] | None, str]:
    """严禁从候选分支快照读取回执：仅允许外部受信 receipts_dir 且强制必填 64 位 receipt_sha256。"""
    if receipts_dir is None:
        return None, "未提供外部受信 receipts_dir（禁止从候选分支快照自证读取回执）"
    try:
        fp = _safe_snapshot_file(Path(receipts_dir), receipt_rel, "receipt_path")
    except GateBranchError as exc:
        return None, str(exc)
    if not fp.is_file():
        return None, f"受信 receipts_dir 中未找到回执文件：{receipt_rel}"
    try:
        parsed = json.loads(fp.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, f"回执 JSON 损坏：{type(exc).__name__}"
    if not isinstance(parsed, dict):
        return None, "回执内容必须是 JSON 对象"
    declared_sha = str(parsed.get("receipt_sha256") or "").strip().lower()
    if not _SHA256_RE.match(declared_sha):
        return None, "回执缺少必填的 64 位小写 receipt_sha256（拒绝未签名自证回执）"
    core = {k: v for k, v in parsed.items() if k != "receipt_sha256"}
    actual_sha = hashlib.sha256(
        json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if declared_sha != actual_sha:
        return None, "回执 receipt_sha256 校验失败（疑似篡改）"
    bound_head = str(parsed.get("head_sha") or "").strip().lower()
    clean_head = str(head_sha or "").strip().lower()
    if require_head_sha:
        if not _FULL_SHA_RE.match(bound_head):
            return None, "回执缺少必填的 40 位小写 head_sha（拒绝未绑定提交的回执）"
        if clean_head and bound_head != clean_head:
            return None, f"回执绑定 head_sha ({bound_head[:12]}) 与当前候选提交 ({clean_head[:12]}) 不匹配"
    elif bound_head and clean_head and bound_head != clean_head:
        return None, f"回执绑定 head_sha ({bound_head[:12]}) 与当前候选提交 ({clean_head[:12]}) 不匹配"

    # B-015 防伪增强：若回执声明了原始产物路径或产物摘要，必须双项齐备且磁盘实测 SHA-256 一致
    art_rel = str(parsed.get("artifact_path") or "").strip()
    art_sha = str(parsed.get("artifact_sha256") or "").strip().lower()
    if art_rel or art_sha:
        if not art_rel or not _SHA256_RE.match(art_sha):
            return None, "回执声明产物绑定时必须同时提供合法 artifact_path 与 64 位 artifact_sha256"
        try:
            art_fp = _safe_snapshot_file(Path(receipts_dir), art_rel, "artifact_path")
        except GateBranchError as exc:
            return None, str(exc)
        if not art_fp.is_file():
            return None, f"回执引用的原始产物文件不存在：{art_rel}"
        actual_art_sha = hashlib.sha256(art_fp.read_bytes()).hexdigest()
        if actual_art_sha != art_sha:
            return None, f"回执引用的原始产物 {art_rel} SHA-256 校验失败（疑似篡改）"
    return parsed, ""


def evaluate_verify_hooks(
    snapshot_root: Path,
    *,
    changed_paths: Sequence[str] = (),
    verify_config: Mapping[str, Any] | None = None,
    receipts_dir: Path | None = None,
    live_workspace: Path | None = None,
    head_sha: str = "",
    require_head_sha: bool = False,
) -> dict[str, Any]:
    """执行 `.bandi/verify.json` 声明式钩子检查（强类型、零自证、零宿主机 shell 注入）。"""
    cfg = verify_config
    if cfg is None:
        cfg_file = Path(snapshot_root) / VERIFY_CONFIG_RELPATH
        if cfg_file.is_file() and not patch_filter.is_reparse_or_symlink(cfg_file):
            try:
                parsed = json.loads(cfg_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise GateBranchError("invalid_verify_config", f".bandi/verify.json 损坏：{exc}", exit_code=1) from None
            if not isinstance(parsed, Mapping):
                raise GateBranchError("invalid_verify_config", ".bandi/verify.json 必须是 JSON 对象", exit_code=1)
            cfg = parsed
        else:
            cfg = {}

    allowed_top = {"schema_version", "runner", "docker_image", "test_targets", "container_tmp_env", "hooks"}
    unknown_top = sorted(str(k) for k in cfg.keys() if str(k) not in allowed_top)
    if unknown_top:
        raise GateBranchError("invalid_verify_config", f".bandi/verify.json 包含未允许字段：{', '.join(unknown_top)}", exit_code=1)

    raw_tmp_env = cfg.get("container_tmp_env")
    validated_tmp_env = dict(
        patch_docker_runner.validate_container_tmp_env(
            raw_tmp_env,
            error_cls=lambda code, msg: GateBranchError("invalid_verify_config", f"{code}: {msg}", exit_code=1),
        )
    )

    hooks_cfg = cfg.get("hooks") if isinstance(cfg.get("hooks"), Mapping) else {}
    allowed_hooks = {"build_dist", "dep_lock_check", "cold_browser_smoke", "full_scale_smoke"}
    unknown_hooks = sorted(str(k) for k in hooks_cfg.keys() if str(k) not in allowed_hooks)
    if unknown_hooks:
        raise GateBranchError("invalid_verify_config", f".bandi/verify.json hooks 包含未允许项：{', '.join(unknown_hooks)}", exit_code=1)

    changed_set = {str(p).replace("\\", "/") for p in changed_paths}
    results: dict[str, dict[str, Any]] = {}

    # 1) build_dist（D-074 + B-009：支持快照内产物检查或外部受信 receipts_dir 构建回执核验）
    bd = hooks_cfg.get("build_dist")
    if bd is None:
        results["build_dist"] = {"status": "skipped_undeclared", "detail": "项目未声明 build_dist 钩子"}
    elif not isinstance(bd, Mapping):
        raise GateBranchError("invalid_verify_config", "hooks.build_dist 必须是对象", exit_code=1)
    else:
        unknown_bd = sorted(
            str(k)
            for k in bd.keys()
            if str(k) not in {"source_dirs", "dist_dir", "required_files", "source_tree_sha256_file", "receipt_path"}
        )
        if unknown_bd:
            raise GateBranchError("invalid_verify_config", f"build_dist 含未知字段：{', '.join(unknown_bd)}", exit_code=1)
        source_dirs = [s.rstrip("/") for s in _require_str_list(bd.get("source_dirs"), "build_dist.source_dirs")]
        bd_receipt_rel = str(bd.get("receipt_path") or "").strip()
        if bd_receipt_rel:
            rec, err = _load_trusted_receipt_json(
                bd_receipt_rel,
                receipts_dir=receipts_dir,
                head_sha=head_sha,
                require_head_sha=require_head_sha,
            )
            if rec is None:
                results["build_dist"] = {"status": "failed", "detail": err}
            else:
                st_ok = str(rec.get("status") or "").lower() == "passed"
                dist_sha = str(rec.get("dist_sha256") or "").strip().lower()
                rec_src_sha = str(rec.get("source_tree_sha256") or "").strip().lower()
                actual_src_sha = _compute_dirs_tree_sha256(snapshot_root, source_dirs) if source_dirs else ""
                src_match = (not source_dirs) or (bool(_SHA256_RE.match(rec_src_sha)) and rec_src_sha == actual_src_sha)
                if not (st_ok and _SHA256_RE.match(dist_sha) and src_match):
                    results["build_dist"] = {
                        "status": "failed",
                        "detail": (
                            "外部构建回执校验未通过（需 status=passed、64 位 dist_sha256 且 source_tree_sha256 与当前快照源码一致）"
                        ),
                    }
                else:
                    bound_h = str(rec.get("head_sha") or "").strip().lower()
                    results["build_dist"] = {
                        "status": "passed",
                        "mode": "external_receipt",
                        "dist_sha256": dist_sha,
                        "source_tree_sha256": actual_src_sha,
                        "receipt_sha256": str(rec.get("receipt_sha256") or ""),
                        "head_sha_bound": bool(_FULL_SHA_RE.match(bound_h) and (not head_sha or bound_h == head_sha)),
                        "detail": f"外部受信构建回执通过（dist_sha256={dist_sha[:12]}）",
                    }
        else:
            dist_dir_rel = str(bd.get("dist_dir") or "").strip().replace("\\", "/").rstrip("/")
            req_files = _require_str_list(bd.get("required_files"), "build_dist.required_files")
            sha_manifest_rel = str(bd.get("source_tree_sha256_file") or "").strip()
            if not dist_dir_rel:
                raise GateBranchError("invalid_verify_config", "build_dist 需要 dist_dir 或 receipt_path", exit_code=1)
            dist_path = _safe_snapshot_file(snapshot_root, dist_dir_rel, "build_dist.dist_dir")
            missing_files: list[str] = []
            if not dist_path.is_dir():
                missing_files.append(dist_dir_rel)
            else:
                for rf in req_files:
                    fp = _safe_snapshot_file(snapshot_root, rf, "build_dist.required_files")
                    if not fp.is_file() or fp.stat().st_size == 0:
                        missing_files.append(rf)
            stale_reason = ""
            if not missing_files and source_dirs:
                src_changed = any(any(p == sd or p.startswith(sd + "/") for sd in source_dirs) for p in changed_set)
                dist_changed = any(p == dist_dir_rel or p.startswith(dist_dir_rel + "/") for p in changed_set)
                if src_changed and not dist_changed:
                    stale_reason = f"本分支改动了源码目录 {source_dirs}，但未同步更新构建产物目录 {dist_dir_rel}"
                elif sha_manifest_rel:
                    mf_fp = _safe_snapshot_file(snapshot_root, sha_manifest_rel, "build_dist.source_tree_sha256_file")
                    if not mf_fp.is_file():
                        stale_reason = f"缺失构建源码摘要文件：{sha_manifest_rel}"
                    else:
                        try:
                            mf_doc = json.loads(mf_fp.read_text(encoding="utf-8"))
                            recorded_sha = str((mf_doc or {}).get("source_tree_sha256") or "").strip().lower()
                        except (OSError, ValueError):
                            recorded_sha = ""
                        actual_sha = _compute_dirs_tree_sha256(snapshot_root, source_dirs)
                        if not recorded_sha or recorded_sha != actual_sha:
                            stale_reason = "构建产物内记录的 source_tree_sha256 与当前源码树摘要不一致（疑似未重新构建）"
                elif live_workspace is not None:
                    live_dist = _safe_snapshot_file(live_workspace, dist_dir_rel, "live_dist")
                    if live_dist.is_dir():
                        dist_mtimes = [p.stat().st_mtime for p in live_dist.rglob("*") if p.is_file()]
                        src_mtimes: list[float] = []
                        for sd in source_dirs:
                            live_sd = _safe_snapshot_file(live_workspace, sd, "live_source_dir")
                            if live_sd.is_dir():
                                src_mtimes.extend(p.stat().st_mtime for p in live_sd.rglob("*") if p.is_file())
                        if dist_mtimes and src_mtimes and max(src_mtimes) > max(dist_mtimes) + 1e-6:
                            stale_reason = f"源码文件修改时间晚于 {dist_dir_rel} 构建产物（疑似运行旧包）"
            if missing_files or stale_reason:
                results["build_dist"] = {
                    "status": "failed",
                    "missing_files": missing_files,
                    "detail": stale_reason or f"缺失或为空的构建产物：{', '.join(missing_files)}",
                }
            else:
                results["build_dist"] = {"status": "passed", "detail": f"{dist_dir_rel} 存在且新鲜度校验通过"}

    # 2) dep_lock_check（D-071：支持 uv.lock/poetry.lock/package-lock.json/requirements*.txt，禁止 0 包空通过与候选自证）
    dl = hooks_cfg.get("dep_lock_check")
    if dl is None:
        results["dep_lock_check"] = {"status": "skipped_undeclared", "detail": "项目未声明 dep_lock_check 钩子"}
    elif not isinstance(dl, Mapping):
        raise GateBranchError("invalid_verify_config", "hooks.dep_lock_check 必须是对象", exit_code=1)
    else:
        lock_rel = str(dl.get("lock_file") or "").strip()
        obs_rel = str(dl.get("observed_packages_file") or "").strip()
        if not lock_rel or not obs_rel:
            results["dep_lock_check"] = {"status": "failed", "detail": "dep_lock_check 已声明但缺少 lock_file 或 observed_packages_file"}
        elif receipts_dir is None:
            results["dep_lock_check"] = {"status": "failed", "detail": "dep_lock_check 要求通过外部受信 receipts_dir 提供实装依赖快照（禁止候选分支自证）"}
        else:
            lock_fp = _safe_snapshot_file(snapshot_root, lock_rel, "dep_lock_check.lock_file")
            obs_fp = _safe_snapshot_file(Path(receipts_dir), obs_rel, "dep_lock_check.observed_packages_file")
            if not lock_fp.is_file():
                results["dep_lock_check"] = {"status": "failed", "detail": f"锁文件不存在：{lock_rel}"}
            elif not obs_fp.is_file():
                results["dep_lock_check"] = {"status": "failed", "detail": f"受信 receipts_dir 中不存在依赖版本实测文件：{obs_rel}"}
            else:
                try:
                    lock_text = lock_fp.read_text(encoding="utf-8")
                    low_lock = lock_rel.lower()
                    unpinned_lines: list[str] = []
                    if low_lock.endswith(".json"):
                        expected = _parse_package_lock(lock_text)
                    elif low_lock.endswith(("uv.lock", "poetry.lock", ".toml")):
                        expected = _parse_uv_or_poetry_lock(lock_text)
                    else:
                        expected, unpinned_lines = _parse_requirements_lock(lock_text)
                    observed = _parse_observed_versions(json.loads(obs_fp.read_text(encoding="utf-8")))
                except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
                    results["dep_lock_check"] = {"status": "failed", "detail": f"解析依赖清单失败：{exc}"}
                else:
                    if unpinned_lines:
                        results["dep_lock_check"] = {
                            "status": "failed",
                            "unpinned": unpinned_lines[:20],
                            "detail": f"锁文件包含未精确锁定（非 ==）的浮动依赖：{', '.join(unpinned_lines[:5])}",
                        }
                    elif not expected:
                        results["dep_lock_check"] = {
                            "status": "failed",
                            "checked_packages": 0,
                            "detail": f"锁文件 {lock_rel} 解析出 0 项精确版本（禁止空锁定假通过）",
                        }
                    else:
                        mismatches: list[dict[str, str]] = []
                        for pkg, exp_ver in sorted(expected.items()):
                            got_ver = observed.get(pkg)
                            if got_ver != exp_ver:
                                mismatches.append({"package": pkg, "locked": exp_ver, "observed": got_ver or "<missing>"})
                        if mismatches:
                            results["dep_lock_check"] = {
                                "status": "failed",
                                "mismatches": mismatches[:50],
                                "detail": f"检测到 {len(mismatches)} 项依赖版本漂移",
                            }
                        else:
                            results["dep_lock_check"] = {
                                "status": "passed",
                                "checked_packages": len(expected),
                                "detail": f"{len(expected)} 项锁定依赖版本 100% 一致",
                            }

    # 3) cold_browser_smoke（D-070：受信 receipts_dir + 必填 receipt_sha256 + url_path + 非负首屏耗时）
    cb = hooks_cfg.get("cold_browser_smoke")
    if cb is None:
        results["cold_browser_smoke"] = {"status": "skipped_undeclared", "detail": "项目未声明 cold_browser_smoke 钩子"}
    elif not isinstance(cb, Mapping):
        raise GateBranchError("invalid_verify_config", "hooks.cold_browser_smoke 必须是对象", exit_code=1)
    else:
        max_ms = float(cb.get("max_ms") or 3000.0)
        receipt_rel = str(cb.get("receipt_path") or "").strip()
        if not receipt_rel:
            results["cold_browser_smoke"] = {"status": "failed", "detail": "cold_browser_smoke 已声明但缺少 receipt_path"}
        else:
            rec, err = _load_trusted_receipt_json(
                receipt_rel,
                receipts_dir=receipts_dir,
                head_sha=head_sha,
                require_head_sha=require_head_sha,
            )
            if rec is None:
                results["cold_browser_smoke"] = {"status": "failed", "detail": err}
            else:
                ms = rec.get("first_screen_ms")
                url_path = rec.get("url_path")
                cache_ok = rec.get("cache_cleared") is True
                st_ok = str(rec.get("status") or "").lower() == "passed"
                ms_valid = (
                    not isinstance(ms, bool)
                    and isinstance(ms, (int, float))
                    and math.isfinite(float(ms))
                    and 0.0 <= float(ms) <= max_ms
                )
                url_valid = isinstance(url_path, str) and bool(url_path.strip())
                if not (st_ok and cache_ok and ms_valid and url_valid):
                    results["cold_browser_smoke"] = {
                        "status": "failed",
                        "first_screen_ms": ms,
                        "max_ms": max_ms,
                        "detail": (
                            f"冷开首屏未达标（first_screen_ms={ms}, max_ms={max_ms}, "
                            f"url_path={url_path!r}, cache_cleared={cache_ok}, status={rec.get('status')}）"
                        ),
                    }
                else:
                    bound_h = str(rec.get("head_sha") or "").strip().lower()
                    results["cold_browser_smoke"] = {
                        "status": "passed",
                        "first_screen_ms": float(ms),
                        "max_ms": max_ms,
                        "url_path": url_path.strip(),
                        "receipt_sha256": str(rec.get("receipt_sha256") or ""),
                        "head_sha_bound": bool(_FULL_SHA_RE.match(bound_h) and (not head_sha or bound_h == head_sha)),
                        "detail": f"清缓存冷开首屏 {float(ms):.1f}ms <= {max_ms:.1f}ms",
                    }

    # 4) full_scale_smoke（D-069：受信 receipts_dir + 必填 receipt_sha256 + 严格非负整数 failed_checks == 0）
    fs = hooks_cfg.get("full_scale_smoke")
    if fs is None:
        results["full_scale_smoke"] = {"status": "skipped_undeclared", "detail": "项目未声明 full_scale_smoke 钩子"}
    elif not isinstance(fs, Mapping):
        raise GateBranchError("invalid_verify_config", "hooks.full_scale_smoke 必须是对象", exit_code=1)
    else:
        min_mb = float(fs.get("min_dataset_mb") or 0.0)
        receipt_rel = str(fs.get("receipt_path") or "").strip()
        if not receipt_rel:
            results["full_scale_smoke"] = {"status": "failed", "detail": "full_scale_smoke 已声明但缺少 receipt_path"}
        else:
            rec, err = _load_trusted_receipt_json(
                receipt_rel,
                receipts_dir=receipts_dir,
                head_sha=head_sha,
                require_head_sha=require_head_sha,
            )
            if rec is None:
                results["full_scale_smoke"] = {"status": "failed", "detail": err}
            else:
                scale = str(rec.get("data_scale") or "").strip().lower()
                ds_mb = rec.get("dataset_mb")
                failed_cnt = rec.get("failed_checks")
                st_ok = str(rec.get("status") or "").lower() == "passed"
                ds_valid = (
                    not isinstance(ds_mb, bool)
                    and isinstance(ds_mb, (int, float))
                    and math.isfinite(float(ds_mb))
                    and float(ds_mb) >= min_mb
                )
                failed_valid = not isinstance(failed_cnt, bool) and isinstance(failed_cnt, int) and failed_cnt == 0
                if not (st_ok and scale == "full_prod_mirror" and ds_valid and failed_valid):
                    results["full_scale_smoke"] = {
                        "status": "failed",
                        "data_scale": scale,
                        "dataset_mb": ds_mb,
                        "min_dataset_mb": min_mb,
                        "detail": f"全量镜像冒烟未达标（scale={scale}, dataset_mb={ds_mb} < {min_mb}, failed_checks={failed_cnt!r}）",
                    }
                else:
                    bound_h = str(rec.get("head_sha") or "").strip().lower()
                    results["full_scale_smoke"] = {
                        "status": "passed",
                        "data_scale": scale,
                        "dataset_mb": float(ds_mb),
                        "receipt_sha256": str(rec.get("receipt_sha256") or ""),
                        "head_sha_bound": bool(_FULL_SHA_RE.match(bound_h) and (not head_sha or bound_h == head_sha)),
                        "detail": f"全量镜像冒烟通过（{float(ds_mb):.1f} MB）",
                    }

    failed_hooks = sorted(k for k, v in results.items() if v.get("status") == "failed")
    return {
        "hooks": results,
        "failed_hooks": failed_hooks,
        "all_declared_passed": len(failed_hooks) == 0,
        "config_defaults": {
            "runner": str(cfg.get("runner") or ""),
            "docker_image": str(cfg.get("docker_image") or ""),
            "test_targets": list(cfg.get("test_targets") or []),
            "container_tmp_env": validated_tmp_env,
        },
    }


# ---------------------------------------------------------------------------
# 4. 端到端分支门禁编排 run_gate_branch
# ---------------------------------------------------------------------------
def _extract_added_lines_from_git_diff(diff_text: str) -> dict[str, list[tuple[int, str]]]:
    by_file: dict[str, list[tuple[int, str]]] = {}
    cur_file = ""
    new_lineno = 0
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            cur_file = line[6:].strip().replace("\\", "/")
            by_file.setdefault(cur_file, [])
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            new_lineno = int(m.group(1)) if m else 0
            continue
        if not cur_file:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            by_file[cur_file].append((new_lineno, line[1:]))
            new_lineno += 1
        elif not line.startswith("-") and not line.startswith("\\"):
            new_lineno += 1
    return by_file


def run_gate_branch(
    repo_dir: Path,
    *,
    base_ref: str,
    head_ref: str = "HEAD",
    require_sha: bool = False,
    allow_dirty_worktree: bool = False,
    action: str = "verify",
    now: datetime | str | None = None,
    engagement_id: str = "",
    data_dir: Path | None = None,
    cutover_windows_override: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
    approved_test_upgrade: Mapping[str, Any] | None = None,
    verify_config_override: Mapping[str, Any] | None = None,
    receipts_dir: Path | None = None,
    run_docker: bool = True,
    docker_runner: str = "",
    docker_test_targets: Sequence[str] = (),
    docker_timeout_s: float = patch_docker_runner.DEFAULT_DOCKER_TIMEOUT_S,
    docker_verifier: Callable[..., dict[str, Any]] | None = None,
    require_receipt_head_sha: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """执行不可变 SHA 容器化断网非 root 分支门禁，返回结构化回执与客观 evidence_fidelity 映射。"""
    repo_root = Path(repo_dir).resolve()
    if not repo_root.is_dir():
        raise GateBranchError("not_found", f"目标 Git 仓库目录不存在：{repo_dir}", exit_code=1)

    clean_action = _clean_str(action or "verify", "action", required=True, max_len=24).lower()
    if clean_action not in GATE_ACTIONS:
        raise GateBranchError("invalid", f"action 必须是 {GATE_ACTIONS}", exit_code=1)

    raw_base = _clean_str(base_ref, "base_ref", required=True, max_len=128)
    raw_head = _clean_str(head_ref or "HEAD", "head_ref", required=True, max_len=128)
    if require_sha:
        if not _FULL_SHA_RE.match(raw_base.lower()) or not _FULL_SHA_RE.match(raw_head.lower()):
            raise GateBranchError(
                "mutable_ref_forbidden",
                "已启用 --require-sha：base_ref 与 head_ref 必须是不可变 40 位十六进制 Commit SHA",
                exit_code=2,
            )

    # 1) 切服黑窗门禁：merge/cutover/deploy 强制绑定项目黑窗或显式覆盖，严禁空上下文静默放行
    if clean_action in RELEASE_ACTIONS and cutover_windows_override is None and not (engagement_id and data_dir is not None):
        raise GateBranchError(
            "cutover_context_required",
            f"执行 {clean_action} 门禁必须绑定 --engagement/--data-dir 或显式传入 --cutover-windows",
            exit_code=2,
        )

    if cutover_windows_override is not None:
        cutover_eval = evaluate_cutover_windows(cutover_windows_override, action=clean_action, now=now)
    elif engagement_id and data_dir is not None:
        cw_doc = load_cutover_windows(Path(data_dir), engagement_id)
        cutover_eval = evaluate_cutover_windows(cw_doc, action=clean_action, now=now)
    else:
        cutover_eval = evaluate_cutover_windows([], action=clean_action, now=now)

    if cutover_eval["blocked"]:
        return {
            "schema_version": GATE_REPORT_SCHEMA_VERSION,
            "passed": False,
            "blocked_code": cutover_eval["code"],
            "reason": cutover_eval["reason"],
            "action": clean_action,
            "cutover_window_report": cutover_eval,
            "fidelity": evidence_fidelity.derive_fidelity_from_gate_report({}),
        }

    eval_dt = (
        _now_utc()
        if now is None
        else (now if isinstance(now, datetime) else _parse_iso_dt(str(now), "now", timezone.utc))
    )

    # 2) 隔离 Git 环境 + .git/config 防 RCE 扫描 + 工作树干净度 + 不可变 40 位 SHA 锁
    tmp_root = Path(tempfile.mkdtemp(prefix="bandi-gate-branch-"))
    try:
        empty_cfg = tmp_root / "empty.gitconfig"
        empty_cfg.write_text("", encoding="utf-8")
        git_env = patch_git_apply._build_isolated_git_env(empty_cfg, optional_locks=False)

        try:
            ok_top, _ = patch_git_apply._git_run(repo_root, ["rev-parse", "--is-inside-work-tree"], env=git_env, check=False)
            if not ok_top:
                raise GateBranchError("not_a_git_repo", "目标路径不是合法 Git 仓库", exit_code=1)
            patch_git_apply._assert_safe_repo_git_config(repo_root, git_env)
        except patch_git_apply.PatchGitApplyError as exc:
            raise GateBranchError(exc.code, str(exc), exit_code=2) from None

        if not allow_dirty_worktree:
            ok_st, porcelain = patch_git_apply._git_run(repo_root, ["status", "--porcelain"], env=git_env, check=False)
            if not ok_st:
                raise GateBranchError("git_error", "无法检查 Git 工作树状态", exit_code=1)
            if porcelain.strip():
                has_untracked = any(ln.startswith("?? ") for ln in porcelain.splitlines())
                _, staged_out = patch_git_apply._git_run(
                    repo_root, ["diff", "--no-ext-diff", "--cached", "--name-only"], env=git_env, check=False
                )
                _, wt_diff_out = patch_git_apply._git_run(
                    repo_root, ["diff", "--no-ext-diff", "--ignore-cr-at-eol", "--unified=0"], env=git_env, check=False
                )
                if has_untracked or staged_out.strip() or wt_diff_out.strip():
                    raise GateBranchError(
                        "dirty_worktree",
                        "目标仓库存在未提交改动（dirty worktree），请先提交或清理后再执行分支门禁",
                        exit_code=2,
                    )

        try:
            _, base_sha_out = patch_git_apply._git_run(repo_root, ["rev-parse", "--verify", f"{raw_base}^{{commit}}"], env=git_env)
            _, head_sha_out = patch_git_apply._git_run(repo_root, ["rev-parse", "--verify", f"{raw_head}^{{commit}}"], env=git_env)
            base_sha = base_sha_out.strip().lower()
            head_sha = head_sha_out.strip().lower()
            _, mb_out = patch_git_apply._git_run(repo_root, ["merge-base", base_sha, head_sha], env=git_env)
            merge_base_sha = mb_out.strip().lower()
        except patch_git_apply.PatchGitApplyError as exc:
            raise GateBranchError("invalid_commit", str(exc), exit_code=2) from None

        if not (_FULL_SHA_RE.match(base_sha) and _FULL_SHA_RE.match(head_sha) and _FULL_SHA_RE.match(merge_base_sha)):
            raise GateBranchError("invalid_commit", "无法锁定不可变 40 位 Commit SHA", exit_code=2)

        # 3) 差异分析与 merge-base 既有测试冻结判定
        _, ns_out = patch_git_apply._git_run(
            repo_root,
            ["diff", "--no-ext-diff", "--name-status", "--find-renames", merge_base_sha, head_sha],
            env=git_env,
        )
        diff_entries = _parse_name_status_lines(ns_out)
        changed_paths = sorted({e["path"] for e in diff_entries if e.get("path")})
        freeze_report = evaluate_test_freeze(
            diff_entries,
            merge_base_sha=merge_base_sha,
            head_sha=head_sha,
            approved_test_upgrade=approved_test_upgrade,
            data_dir=Path(data_dir) if data_dir is not None else None,
            engagement_id=engagement_id,
            eval_now=eval_dt,
        )

        # 4) 从不可变 head_sha 导出无 .git 洁净只读快照并核对 git ls-tree 防 export-ignore 隐藏文件
        snapshot_dir = tmp_root / "snapshot"
        archive_meta = _git_archive_extract_clean(repo_root, head_sha, snapshot_dir, git_env=git_env)

        # 5) 锁定权威 `.bandi/verify.json`：若 merge-base 已声明而候选分支修改或删除，直接 fail-closed 阻断
        base_verify_text = _git_read_commit_file_text(repo_root, merge_base_sha, VERIFY_CONFIG_RELPATH, git_env=git_env)
        head_verify_text = _git_read_commit_file_text(repo_root, head_sha, VERIFY_CONFIG_RELPATH, git_env=git_env)
        verify_tampered = (
            verify_config_override is None
            and base_verify_text is not None
            and head_verify_text != base_verify_text
        )
        effective_verify_cfg: Mapping[str, Any] | None = verify_config_override
        if effective_verify_cfg is None and base_verify_text is not None:
            try:
                parsed_base_cfg = json.loads(base_verify_text)
            except ValueError as exc:
                raise GateBranchError("invalid_verify_config", f"merge-base .bandi/verify.json 损坏：{exc}", exit_code=1) from None
            if not isinstance(parsed_base_cfg, Mapping):
                raise GateBranchError("invalid_verify_config", "merge-base .bandi/verify.json 必须是 JSON 对象", exit_code=1)
            effective_verify_cfg = parsed_base_cfg

        # 6) Tier-0 静态红线检查
        _, udiff_out = patch_git_apply._git_run(
            repo_root,
            ["diff", "--no-ext-diff", "--unified=0", merge_base_sha, head_sha],
            env=git_env,
        )
        added_lines = _extract_added_lines_from_git_diff(udiff_out)
        non_deleted = [e["path"] for e in diff_entries if e.get("status") != "D" and e.get("path")]

        def _branch_relpath_checker(rel_posix: str) -> tuple[bool, str]:
            clean = str(rel_posix or "").strip().replace("\\", "/")
            if clean == VERIFY_CONFIG_RELPATH:
                return False, ""
            if not _is_safe_archive_relpath(clean):
                return True, "unsafe_path"
            return (_is_sensitive_archive_relpath(clean), "sensitive_path_blocked")

        tier0_report = patch_tier0_ast.verify_patch_tier0(
            snapshot_dir,
            changed_files=non_deleted,
            added_lines_by_file=added_lines,
            allow_test_file_edits=True,
            relpath_checker=_branch_relpath_checker,
        )

        # 7) 声明式 `.bandi/verify.json` 钩子检查
        hooks_eval = evaluate_verify_hooks(
            snapshot_dir,
            changed_paths=changed_paths,
            verify_config=effective_verify_cfg,
            receipts_dir=receipts_dir,
            live_workspace=repo_root if not allow_dirty_worktree else None,
            head_sha=head_sha,
            require_head_sha=bool(require_sha or require_receipt_head_sha),
        )

        # 8) 断网非 root 容器测试执行（merge/cutover/deploy 严禁跳过容器测试）
        tier1_report: dict[str, Any]
        eff_runner = (docker_runner or hooks_eval["config_defaults"]["runner"] or "pytest").strip().lower()
        eff_targets = list(docker_test_targets or hooks_eval["config_defaults"]["test_targets"] or ())
        if not run_docker:
            tier1_report = {
                "schema_version": "bandi-patch-tier1/1.1",
                "verification_tier": "tier1_docker_isolated",
                "status": "skipped_by_caller",
                "executed": False,
                "passed": False,
                "reason": "调用方未开启容器测试执行",
            }
        elif verify_tampered:
            tier1_report = {
                "schema_version": "bandi-patch-tier1/1.1",
                "verification_tier": "tier1_docker_isolated",
                "status": "skipped_verify_config_tampered",
                "executed": False,
                "passed": False,
                "reason": "候选分支修改或删除了 merge-base 锁定的 .bandi/verify.json，已阻断",
            }
        elif not freeze_report["passed"]:
            tier1_report = {
                "schema_version": "bandi-patch-tier1/1.1",
                "verification_tier": "tier1_docker_isolated",
                "status": "skipped_test_freeze_failed",
                "executed": False,
                "passed": False,
                "reason": freeze_report["reason"],
            }
        elif not tier0_report["passed"]:
            tier1_report = {
                "schema_version": "bandi-patch-tier1/1.1",
                "verification_tier": "tier1_docker_isolated",
                "status": "skipped_tier0_failed",
                "executed": False,
                "passed": False,
                "reason": "Tier-0 静态红线未通过，已阻断进入容器测试",
            }
        else:
            verifier_fn = docker_verifier or patch_docker_runner.verify_patch_tier1_docker
            run_env = dict(os.environ if env is None else env)
            run_env.setdefault(patch_docker_runner.DOCKER_VERIFIER_ENV, "1")
            if hooks_eval["config_defaults"]["docker_image"] and not run_env.get(patch_docker_runner.DOCKER_IMAGE_ENV):
                run_env[patch_docker_runner.DOCKER_IMAGE_ENV] = hooks_eval["config_defaults"]["docker_image"]
            eff_tmp_env = dict(hooks_eval["config_defaults"].get("container_tmp_env") or {})
            verifier_kwargs: dict[str, Any] = {
                "runner": eff_runner,
                "test_targets": eff_targets,
                "timeout_s": docker_timeout_s,
                "original_workspace": repo_root,
                "env": run_env,
            }
            if eff_tmp_env:
                verifier_kwargs["extra_tmp_env"] = eff_tmp_env
            tier1_report = verifier_fn(
                snapshot_dir,
                **verifier_kwargs,
            )

        container_required_missing = (not run_docker) and (clean_action in RELEASE_ACTIONS)
        tier1_ok = (not run_docker and not container_required_missing) or bool(tier1_report.get("passed"))
        overall_passed = (
            (not verify_tampered)
            and bool(freeze_report["passed"])
            and bool(tier0_report["passed"])
            and bool(hooks_eval["all_declared_passed"])
            and tier1_ok
        )
        blocked_code = ""
        reason = ""
        if verify_tampered:
            blocked_code = "verify_config_tampered"
            reason = "候选分支修改或删除了 merge-base 锁定的 .bandi/verify.json，已 fail-closed 阻断"
        elif not freeze_report["passed"]:
            blocked_code = str(freeze_report["code"] or "frozen_base_test_modified")
            reason = str(freeze_report["reason"])
        elif not tier0_report["passed"]:
            blocked_code = "tier0_failed"
            reason = "Tier-0 静态红线校验未通过"
        elif not hooks_eval["all_declared_passed"]:
            blocked_code = "verify_hook_failed"
            reason = f"声明式验证钩子失败：{', '.join(hooks_eval['failed_hooks'])}"
        elif container_required_missing:
            blocked_code = "container_tests_required"
            reason = f"执行 {clean_action} 门禁严禁跳过断网非 root 容器测试（禁止 --no-docker）"
        elif run_docker and not tier1_ok:
            blocked_code = f"tier1_{tier1_report.get('status') or 'failed'}"
            reason = str(tier1_report.get("reason") or "断网非 root 容器测试未通过")

        report: dict[str, Any] = {
            "schema_version": GATE_REPORT_SCHEMA_VERSION,
            "passed": overall_passed,
            "blocked_code": blocked_code,
            "reason": reason,
            "action": clean_action,
            "container_tests_skipped": not run_docker,
            "commits": {
                "base_sha": base_sha,
                "head_sha": head_sha,
                "merge_base_sha": merge_base_sha,
            },
            "changed_files_count": len(changed_paths),
            "changed_files": changed_paths[:200],
            "archive_meta": archive_meta,
            "cutover_window_report": cutover_eval,
            "test_freeze_report": freeze_report,
            "tier0_report": tier0_report,
            "tier1_report": tier1_report,
            "hooks": hooks_eval["hooks"],
            "failed_hooks": hooks_eval["failed_hooks"],
            "approved_test_upgrades": freeze_report["approved_test_upgrades"],
        }
        report["fidelity"] = evidence_fidelity.derive_fidelity_from_gate_report(report)
        return report
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def record_gate_branch_evidence(
    data_dir: Path,
    engagement_id: str,
    gate_report: Mapping[str, Any],
    *,
    ac_ids: Sequence[str],
    evidence_id: str = "",
    visibility: str = "internal",
    actor: str = "fde-cli@local",
    ref: str = "",
) -> dict[str, Any]:
    """B-015：将通过验真的 gate-branch 报告由服务端客观派生 `_runner_verified=True` 落盘为 Evidence。"""
    from . import writer as fde_writer

    if not isinstance(gate_report, Mapping) or gate_report.get("passed") is not True:
        raise GateBranchError("gate_not_passed", "仅允许将 passed=true 的 gate-branch 报告落盘为受验 Evidence", exit_code=2)
    commits = gate_report.get("commits") if isinstance(gate_report.get("commits"), Mapping) else {}
    head_sha = str(commits.get("head_sha") or "").strip().lower()
    if not _FULL_SHA_RE.match(head_sha):
        raise GateBranchError("invalid_commit", "gate-branch 报告缺少合法 40 位 head_sha", exit_code=2)

    fid = evidence_fidelity.derive_fidelity_from_gate_report(gate_report)
    if not fid.get("verified_by_runner"):
        raise GateBranchError(
            "runner_not_verified",
            "gate-branch 报告未实际通过隔离容器测试，拒绝落盘 verified_by_runner=true 证据",
            exit_code=2,
        )

    hooks = gate_report.get("hooks") if isinstance(gate_report.get("hooks"), Mapping) else {}
    for hk_name in ("cold_browser_smoke", "full_scale_smoke", "build_dist"):
        hk = hooks.get(hk_name)
        if not isinstance(hk, Mapping) or hk.get("status") != "passed":
            continue
        is_receipt_backed = hk_name in ("cold_browser_smoke", "full_scale_smoke") or hk.get("mode") == "external_receipt"
        if is_receipt_backed:
            if not hk.get("head_sha_bound") or not _SHA256_RE.match(str(hk.get("receipt_sha256") or "")):
                raise GateBranchError(
                    "receipt_head_sha_required",
                    f"外部受信回执 {hk_name} 缺少匹配当前提交的 40 位 head_sha 或有效 64 位 receipt_sha256，拒绝落盘 Evidence",
                    exit_code=2,
                )

    clean_ac_ids = [str(x or "").strip() for x in ac_ids if str(x or "").strip()]
    if not clean_ac_ids:
        raise GateBranchError("invalid", "落盘 gate-branch 证据必须至少指定 1 个 --ac", exit_code=1)

    canonical_bytes = json.dumps(gate_report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    report_sha = hashlib.sha256(canonical_bytes).hexdigest()
    ev_id = str(evidence_id or "").strip() or f"ev-gate-{head_sha[:10]}-{report_sha[:6]}"
    ev_ref = str(ref or "").strip() or f"gate-branch:{head_sha[:12]}:{str(gate_report.get('action') or 'verify')}"
    v_src = str(fid.get("verification_source") or "bandi_docker_runner")

    try:
        ev = fde_writer.record_evidence(
            Path(data_dir),
            engagement_id,
            evidence_id=ev_id,
            ac_ids=clean_ac_ids,
            kind="gate_branch_verification",
            ref=ev_ref,
            sha256=report_sha,
            visibility=visibility,
            actor=actor,
            fidelity=fid,
            _runner_verified=True,
            _verification_source=v_src,
        )
    except (fde_writer.FdeWriteError, ValueError) as exc:
        code = str(getattr(exc, "code", "evidence_record_failed") or "evidence_record_failed")
        raise GateBranchError(code, str(exc), exit_code=2) from None
    return ev.as_dict()


__all__ = [
    "CUTOVER_SCHEMA_VERSION",
    "CUTOVER_WINDOWS_FILENAME",
    "GATE_REPORT_SCHEMA_VERSION",
    "VERIFY_CONFIG_RELPATH",
    "GATE_ACTIONS",
    "RELEASE_ACTIONS",
    "WINDOW_KINDS",
    "CUTOVER_ADMIN_ROLES",
    "HOOK_STATES",
    "GateBranchError",
    "cutover_windows_path",
    "normalize_cutover_window",
    "load_cutover_windows",
    "save_cutover_windows",
    "evaluate_cutover_windows",
    "compute_test_upgrade_approval_sha",
    "issue_test_upgrade_approval",
    "evaluate_test_freeze",
    "evaluate_verify_hooks",
    "run_gate_branch",
    "record_gate_branch_evidence",
]
