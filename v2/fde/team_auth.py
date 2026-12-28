"""多 FDE 团队命名操作员身份与角色鉴权内核（v0.3 / D-012 / D-013）。

设计边界：
- 面向 5–20 人 FDE/交付团队，在 100% 兼容既有单 Console 主 token 的前提下，提供命名个人令牌：
  - 存储：`<data_dir>/fde/operators.json`（只存 `token_hash = sha256(raw_token)`，绝不落盘明文 token）；
  - 并发：复用 `v2.fde.fs_lock` 跨进程锁与 UUID 原子写；
- 内部角色（D-012）：
  - `tenant_admin`：全量读写 + 紧急变更首签 + 成员管理；
  - `fde_lead`：全量读写 + 紧急变更首签（`/emergency-lead`）；
  - `fde`：常规交付读写，**禁止**越权审批紧急变更 `/emergency-lead`（403 `forbidden`）；
  - `reviewer` / `auditor`：严格只读，**禁止**任何内部写操作（403 `forbidden`）；
- 向后兼容：原有主 `X-Console-Token` 映射为 `ActorContext(operator_id="console-token", email="fde@local", role="fde_lead", auth_kind="master_token")`，不破坏任何既有单测或脚本。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .fs_lock import atomic_write_json, process_file_lock

INTERNAL_ROLES: tuple[str, ...] = (
    "fde",
    "fde_lead",
    "reviewer",
    "tenant_admin",
    "auditor",
)
WRITE_ALLOWED_ROLES: frozenset[str] = frozenset({"fde", "fde_lead", "tenant_admin"})
EMERGENCY_LEAD_ROLES: frozenset[str] = frozenset({"fde_lead", "tenant_admin"})
LEAD_MANAGEABLE_ROLES: frozenset[str] = frozenset({"fde", "reviewer", "auditor"})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")


class TeamAuthError(ValueError):
    """团队身份管理错误；``code`` 供 CLI 与 HTTP 路由稳定映射。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


@dataclass(frozen=True)
class ActorContext:
    """已鉴权的内部操作员上下文（不含明文 token）。"""

    operator_id: str
    email: str
    role: str
    auth_kind: str  # "master_token" | "operator_token"
    engagement_scopes: tuple[str, ...] = ()

    @property
    def can_write(self) -> bool:
        return self.role in WRITE_ALLOWED_ROLES

    @property
    def can_emergency_lead(self) -> bool:
        return self.role in EMERGENCY_LEAD_ROLES

    @property
    def actor_label(self) -> str:
        if self.auth_kind == "master_token":
            return "console-token"
        return f"op:{self.operator_id}"

    def allows_engagement(self, engagement_id: str) -> bool:
        """D-012：空范围表示全项目授权（向后兼容）；非空范围则严格白名单放行。"""
        if not self.engagement_scopes:
            return True
        return str(engagement_id or "").strip() in self.engagement_scopes


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def operators_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "operators.json"


def _operators_lock_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / ".fde.lock"


_OP_INDEX_LOCK = threading.Lock()
# norm_abs_path -> (mtime_ns, size, {token_hash: ActorContext})
_FILE_OP_INDEX_CACHE: dict[str, tuple[int, int, dict[str, ActorContext]]] = {}
# id(repo) -> (version, {token_hash: ActorContext})
_HA_OP_INDEX_CACHE: dict[int, tuple[int, dict[str, ActorContext]]] = {}


def clear_operator_cache(data_dir: Path | None = None) -> None:
    """清空进程内操作员 token_hash -> ActorContext O(1) 索引缓存。"""
    with _OP_INDEX_LOCK:
        if data_dir is None:
            _FILE_OP_INDEX_CACHE.clear()
            _HA_OP_INDEX_CACHE.clear()
        else:
            key = os.path.normcase(os.path.abspath(operators_path(Path(data_dir))))
            _FILE_OP_INDEX_CACHE.pop(key, None)


def _build_token_index(rows: Sequence[Mapping[str, Any]]) -> dict[str, ActorContext]:
    index: dict[str, ActorContext] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("revoked_at") or "").strip():
            continue
        stored_hash = str(row.get("token_hash") or "").strip()
        role = str(row.get("role") or "")
        if not stored_hash or role not in INTERNAL_ROLES:
            continue
        raw_scopes = row.get("engagement_scopes")
        scopes = tuple(
            str(s).strip()
            for s in (raw_scopes if isinstance(raw_scopes, list) else [])
            if isinstance(s, str) and s.strip()
        )
        index[stored_hash] = ActorContext(
            operator_id=str(row.get("operator_id") or ""),
            email=str(row.get("email") or "fde@local"),
            role=role,
            auth_kind="operator_token",
            engagement_scopes=scopes,
        )
    return index


def _get_operator_token_index(data_dir: Path) -> dict[str, ActorContext]:
    repo = _ha_repo(data_dir)
    if repo is not None:
        doc, ver = repo.get_document_with_version("team_operators", "registry")
        if doc is None or not isinstance(doc, dict):
            return {}
        rkey = id(repo)
        with _OP_INDEX_LOCK:
            hit = _HA_OP_INDEX_CACHE.get(rkey)
            if hit is not None and hit[0] == ver:
                return hit[1]
        rows = doc.get("operators")
        idx = _build_token_index(rows if isinstance(rows, list) else [])
        with _OP_INDEX_LOCK:
            if len(_HA_OP_INDEX_CACHE) >= 32:
                _HA_OP_INDEX_CACHE.clear()
            _HA_OP_INDEX_CACHE[rkey] = (ver, idx)
        return idx

    path = operators_path(Path(data_dir))
    if not path.is_file():
        return {}
    try:
        st = path.stat()
        mtime_ns = int(st.st_mtime_ns)
        size = int(st.st_size)
    except OSError:
        return {}
    ckey = os.path.normcase(os.path.abspath(path))
    with _OP_INDEX_LOCK:
        hit_f = _FILE_OP_INDEX_CACHE.get(ckey)
        if hit_f is not None and hit_f[0] == mtime_ns and hit_f[1] == size:
            return hit_f[2]
    rows = _read_operators_raw(data_dir)
    idx = _build_token_index(rows)
    with _OP_INDEX_LOCK:
        if len(_FILE_OP_INDEX_CACHE) >= 64:
            _FILE_OP_INDEX_CACHE.clear()
        _FILE_OP_INDEX_CACHE[ckey] = (mtime_ns, size, idx)
    return idx


def _ha_repo(data_dir: Path) -> Any:
    from . import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir))


def _read_operators_raw(data_dir: Path) -> list[dict[str, Any]]:
    repo = _ha_repo(data_dir)
    if repo is not None:
        doc = repo.get_document("team_operators", "registry")
        rows = doc.get("operators") if isinstance(doc, dict) else None
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    path = operators_path(Path(data_dir))
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = raw.get("operators") if isinstance(raw, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _normalize_scopes(raw: Sequence[str] | None) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise TeamAuthError("invalid", "engagement_scopes 必须是字符串列表")
    cleaned: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            raise TeamAuthError("invalid", f"engagement_scopes[{idx}] 必须是字符串")
        eid = item.strip()
        if not eid:
            continue
        if not _SAFE_ID_RE.match(eid) or ".." in eid:
            raise TeamAuthError("invalid", f"engagement_scopes[{idx}] 格式非法：{eid}")
        if eid not in seen:
            seen.add(eid)
            cleaned.append(eid)
    return cleaned


def _public_operator(row: dict[str, Any]) -> dict[str, Any]:
    """脱敏操作员元数据（绝不返回 token_hash 或明文 token）。"""
    raw_scopes = row.get("engagement_scopes")
    scopes = [str(s) for s in raw_scopes if isinstance(s, str) and s.strip()] if isinstance(raw_scopes, list) else []
    return {
        "operator_id": str(row.get("operator_id") or ""),
        "email": str(row.get("email") or ""),
        "name": str(row.get("name") or ""),
        "role": str(row.get("role") or ""),
        "engagement_scopes": scopes,
        "created_at": str(row.get("created_at") or ""),
        "revoked_at": str(row.get("revoked_at") or ""),
    }


def create_operator(
    data_dir: Path,
    *,
    operator_id: str,
    email: str,
    name: str,
    role: str,
    engagement_scopes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """创建命名操作员并签发一次性 raw_token（磁盘只存 SHA-256 哈希）。"""
    oid = str(operator_id or "").strip()
    if not oid or not _SAFE_ID_RE.match(oid) or ".." in oid:
        raise TeamAuthError("invalid", "operator_id 必须是合法标识")
    clean_email = str(email or "").strip().lower()
    if not clean_email or len(clean_email) > 200 or not _EMAIL_RE.match(clean_email):
        raise TeamAuthError("invalid", "email 格式非法")
    clean_name = str(name or "").strip()
    if not clean_name or len(clean_name) > 120:
        raise TeamAuthError("invalid", "name 不能为空且不超过 120 字符")
    clean_role = str(role or "").strip()
    if clean_role not in INTERNAL_ROLES:
        raise TeamAuthError("invalid", f"role 必须是 {INTERNAL_ROLES}")
    clean_scopes = _normalize_scopes(engagement_scopes)

    raw_token = "op_" + secrets.token_urlsafe(32)
    token_hash = _sha256_hex(raw_token)
    repo = _ha_repo(data_dir)
    if repo is not None:
        from .pg_repository import HaStorageError

        for _attempt in range(8):
            doc, ver = repo.get_document_with_version("team_operators", "registry")
            rows = list(doc.get("operators") or []) if isinstance(doc, dict) else []
            rows = [r for r in rows if isinstance(r, dict)]
            if any(str(r.get("operator_id") or "") == oid for r in rows):
                raise TeamAuthError("already_exists", f"操作员已存在：{oid}")
            record = {
                "operator_id": oid,
                "email": clean_email,
                "name": clean_name,
                "role": clean_role,
                "engagement_scopes": clean_scopes,
                "token_hash": token_hash,
                "created_at": _now_iso(),
                "revoked_at": "",
            }
            rows.append(record)
            try:
                repo.put_document(
                    "team_operators",
                    "registry",
                    "__team__",
                    {"version": 1, "operators": rows},
                    expected_version=ver,
                )
                return {"operator": _public_operator(record), "token": raw_token}
            except HaStorageError as exc:
                if exc.code != "version_conflict":
                    raise
        raise TeamAuthError("conflict", "操作员注册并发冲突，请重试")

    path = operators_path(Path(data_dir))

    with process_file_lock(_operators_lock_path(data_dir)):
        rows = _read_operators_raw(data_dir)
        if any(str(r.get("operator_id") or "") == oid for r in rows):
            raise TeamAuthError("already_exists", f"操作员已存在：{oid}")
        record = {
            "operator_id": oid,
            "email": clean_email,
            "name": clean_name,
            "role": clean_role,
            "engagement_scopes": clean_scopes,
            "token_hash": token_hash,
            "created_at": _now_iso(),
            "revoked_at": "",
        }
        rows.append(record)
        atomic_write_json(path, {"version": 1, "operators": rows}, ensure_ascii=False, indent=2)
    clear_operator_cache(data_dir)

    return {"operator": _public_operator(record), "token": raw_token}


def get_operator(data_dir: Path, operator_id: str) -> dict[str, Any] | None:
    """按 operator_id 返回脱敏操作员元数据（不存在返回 None）。"""
    oid = str(operator_id or "").strip()
    if not oid:
        return None
    for row in _read_operators_raw(data_dir):
        if str(row.get("operator_id") or "") == oid:
            return _public_operator(row)
    return None


def validate_operator_management(
    actor: ActorContext,
    *,
    target_role: str,
    target_scopes: Sequence[str] | None = None,
    action: str = "create",
) -> list[str]:
    """v0.7 P0-1 硬门：严防 fde_lead 越权创建/撤销 tenant_admin 或突破自身 engagement_scopes。

    规则：
    1. 仅无 scope 限制的 `master_token` 或 `tenant_admin` 可管理 `tenant_admin`/`fde_lead` 或签发空 scope（全范围）操作员；
    2. `fde_lead` 仅可管理 `{fde, reviewer, auditor}`；
    3. 若调用者自身绑定了非空 `engagement_scopes`，目标操作员也必须绑定非空 `engagement_scopes`，
       且必须是调用者 scope 的子集（禁止通过建新号逃逸到其他客户项目）。
    """
    if not actor.can_emergency_lead:
        raise TeamAuthError("forbidden", "仅 fde_lead / tenant_admin 可管理团队操作员")

    clean_target_role = str(target_role or "").strip()
    if clean_target_role not in INTERNAL_ROLES:
        raise TeamAuthError("invalid", f"role 必须是 {INTERNAL_ROLES}")
    clean_scopes = _normalize_scopes(target_scopes)

    is_unscoped_admin = (
        (actor.auth_kind == "master_token" or actor.role == "tenant_admin")
        and not actor.engagement_scopes
    )
    if not is_unscoped_admin:
        if clean_target_role not in LEAD_MANAGEABLE_ROLES:
            raise TeamAuthError(
                "forbidden",
                f"当前身份无权{action}高权限角色 {clean_target_role}（仅全局 tenant_admin 或主令牌可操作）",
            )
        if actor.engagement_scopes:
            allowed_set = set(actor.engagement_scopes)
            if not clean_scopes or not set(clean_scopes).issubset(allowed_set):
                raise TeamAuthError(
                    "engagement_scope_forbidden",
                    "受项目范围限制的操作员禁止创建/管理空范围或越出自身授权子集的成员",
                )
    return clean_scopes


def list_operators(data_dir: Path) -> list[dict[str, Any]]:
    """列出操作员脱敏元数据（绝不含 token_hash）。"""
    return [_public_operator(row) for row in _read_operators_raw(data_dir)]


def revoke_operator(data_dir: Path, operator_id: str) -> dict[str, Any]:
    """撤销命名操作员令牌（撤销后立即拒绝鉴权）。"""
    oid = str(operator_id or "").strip()
    if not oid or not _SAFE_ID_RE.match(oid):
        raise TeamAuthError("invalid", "operator_id 非法")
    repo = _ha_repo(data_dir)
    if repo is not None:
        from .pg_repository import HaStorageError

        for _attempt in range(8):
            doc, ver = repo.get_document_with_version("team_operators", "registry")
            rows = list(doc.get("operators") or []) if isinstance(doc, dict) else []
            rows = [r for r in rows if isinstance(r, dict)]
            target: dict[str, Any] | None = None
            for row in rows:
                if str(row.get("operator_id") or "") == oid:
                    target = row
                    break
            if target is None:
                raise TeamAuthError("not_found", f"操作员不存在：{oid}")
            if target.get("revoked_at"):
                return _public_operator(target)
            target["revoked_at"] = _now_iso()
            try:
                repo.put_document(
                    "team_operators",
                    "registry",
                    "__team__",
                    {"version": 1, "operators": rows},
                    expected_version=ver,
                )
                return _public_operator(target)
            except HaStorageError as exc:
                if exc.code != "version_conflict":
                    raise
        raise TeamAuthError("conflict", "操作员撤销并发冲突，请重试")

    path = operators_path(Path(data_dir))
    with process_file_lock(_operators_lock_path(data_dir)):
        rows = _read_operators_raw(data_dir)
        target: dict[str, Any] | None = None
        for row in rows:
            if str(row.get("operator_id") or "") == oid:
                target = row
                break
        if target is None:
            raise TeamAuthError("not_found", f"操作员不存在：{oid}")
        if not target.get("revoked_at"):
            target["revoked_at"] = _now_iso()
            atomic_write_json(path, {"version": 1, "operators": rows}, ensure_ascii=False, indent=2)
            clear_operator_cache(data_dir)
    return _public_operator(target)


def resolve_console_actor(
    data_dir: Path,
    provided_token: str,
    master_token: str,
) -> ActorContext | None:
    """常量时间 O(1) 校验 `X-Console-Token`：优先比对主 token，其次查未撤销操作员哈希索引。"""
    cand = str(provided_token or "").strip()
    if not cand:
        return None
    if master_token and hmac.compare_digest(cand, master_token):
        return ActorContext(
            operator_id="console-token",
            email="fde@local",
            role="fde_lead",
            auth_kind="master_token",
        )
    cand_hash = _sha256_hex(cand)
    token_index = _get_operator_token_index(data_dir)
    actor = token_index.get(cand_hash)
    if actor is None:
        return None
    return actor


__all__ = [
    "INTERNAL_ROLES",
    "WRITE_ALLOWED_ROLES",
    "EMERGENCY_LEAD_ROLES",
    "LEAD_MANAGEABLE_ROLES",
    "TeamAuthError",
    "ActorContext",
    "clear_operator_cache",
    "operators_path",
    "create_operator",
    "get_operator",
    "validate_operator_management",
    "list_operators",
    "revoke_operator",
    "resolve_console_actor",
]
