"""项目级持久化代码与数据出口策略及统一出口拦截守卫（v4.4 Change 3 · Layer 2）。

设计边界（纯 Python 标准库，严格 fail-closed，严守 R1 / R2 / R6 纪律）：
1. **独立侧挂 `egress-policy.json`**：绝不改动 `engagement.json` 7 字段契约与 Portal 快照 SHA-256，
   经 `state_io` 双模读写接入 `PERSISTENT_STATE_REGISTRY`（零新增 PG 表）；
2. **默认 `strict_local_only` 且绝不虚构 ZDR 承诺**：未配置或损坏时一律 fail-closed 落为
   `strict_local_only`，所有输出恒定携带 `zdr_claim_forbidden=True` 与留存免责声明；
3. **只紧不松统一合并**：综合项目权威 `data_level`、已挂载插件 `requires_local_only`、持久化
   `code_egress_policy` 与环境禁令开关 `BANDI_STRICT_CLOUD_DATA_LEVEL`，统一拦截主动出站通道
   与显式受控的外部回执入口。
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, Mapping
import urllib.parse
import warnings

from . import events as fde_events
from . import plugin_mount
from . import security_primitives
from . import state_io
from . import store
from .fs_lock import process_file_lock

SCHEMA_VERSION = "1.0"
EGRESS_POLICY_FILENAME = "egress-policy.json"
ALLOW_APPROVED_CLOUD_L1_ENV = "BANDI_ALLOW_APPROVED_CLOUD_L1"
REQUIRE_LOCAL_ONLY_STRICT_ENV = "BANDI_REQUIRE_LOCAL_ONLY_STRICT"
#: 已弃用双义环境变量（保留 1 版兼容解析并输出弃用告警；请改用 ALLOW_APPROVED_CLOUD_L1_ENV）。
STRICT_CLOUD_DATA_LEVEL_ENV = "BANDI_STRICT_CLOUD_DATA_LEVEL"

EGRESS_POLICIES: tuple[str, ...] = (
    "strict_local_only",
    "sanitized_clone_allowed",
    "approved_cloud_l1_only",
)
EGRESS_CHANNELS: tuple[str, ...] = (
    "code_payload",
    "external_llm",
    "docling_remote",
    "workspace_export",
    "external_cli_receipt",
    "webhook_notification",
)
EGRESS_ADMIN_ROLES: frozenset[str] = frozenset({"fde_lead", "tenant_admin"})

ZDR_RETENTION_DISCLAIMER = (
    "班底无法技术自证第三方云端模型或外部服务的零数据留存（ZDR）；"
    "任何非严格本地策略均须经项目负责人显式授权并自担合规边界。"
)

_DENY_ENV_VALUES: frozenset[str] = frozenset(
    {"0", "FALSE", "OFF", "NO", "NONE", "DENY", "DENY_ALL", "LOCAL_ONLY", "L0"}
)
_ALLOW_ENV_VALUES: frozenset[str] = frozenset({"L1", "1", "TRUE", "YES", "ON", "STRICT"})
_VALID_DATA_LEVELS: frozenset[str] = frozenset({"L1", "L2", "L3"})


class EgressGuardError(ValueError):
    """出口策略配置、权限校验或统一出口拦截阻断错误。"""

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
        raise EgressGuardError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise EgressGuardError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise EgressGuardError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def egress_policy_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / EGRESS_POLICY_FILENAME


def _lock_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store._fde_lock_path(store.engagement_dir(Path(data_dir), eid) / "engagement.json")


def _default_policy_view(eid: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "default",
        "configured": False,
        "engagement_id": eid,
        "code_egress_policy": "strict_local_only",
        "zdr_claim_forbidden": True,
        "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
        "updated_at": "",
        "updated_by": "",
        "note": "",
    }


def _corrupt_policy_view(eid: str, error_text: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "corrupt",
        "configured": True,
        "engagement_id": eid,
        "code_egress_policy": "strict_local_only",
        "zdr_claim_forbidden": True,
        "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
        "updated_at": "",
        "updated_by": "",
        "note": "",
        "error": error_text,
    }


def load_egress_policy(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读加载项目出口策略：未配置默认 strict_local_only，损坏或非法枚举 fail-closed 锁死。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise EgressGuardError("invalid", str(exc)) from exc
    path = egress_policy_path(Path(data_dir), eid)
    try:
        doc = state_io.read_json_doc(
            Path(data_dir),
            namespace="egress_policy",
            doc_key=eid,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        return _corrupt_policy_view(eid, f"egress-policy.json 读取或解析损坏：{type(exc).__name__}")
    if doc is None:
        return _default_policy_view(eid)
    if not isinstance(doc, Mapping):
        return _corrupt_policy_view(eid, "egress-policy.json 结构非法")
    policy = str(doc.get("code_egress_policy") or "").strip().lower()
    if policy not in EGRESS_POLICIES:
        return _corrupt_policy_view(eid, f"egress-policy.json 包含非法策略枚举：{policy!r}")
    return {
        "schema_version": str(doc.get("schema_version") or SCHEMA_VERSION),
        "status": "valid",
        "configured": True,
        "engagement_id": eid,
        "code_egress_policy": policy,
        "zdr_claim_forbidden": True,
        "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
        "updated_at": str(doc.get("updated_at") or ""),
        "updated_by": str(doc.get("updated_by") or ""),
        "note": str(doc.get("note") or ""),
    }


def save_egress_policy(
    data_dir: Path,
    engagement_id: str,
    *,
    code_egress_policy: str,
    actor: str,
    actor_role: str = "",
    note: str = "",
    expected_version: int | None = None,
) -> dict[str, Any]:
    """原子保存项目侧挂出口策略（强制 fde_lead/tenant_admin 角色、HA 乐观锁 CAS、密级只紧不松并记事件账）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise EgressGuardError("invalid", str(exc)) from exc
    if not store.engagement_exists(Path(data_dir), eid):
        raise EgressGuardError("not_found", f"Engagement 不存在：{eid}")

    clean_role = _clean_str(actor_role, "actor_role", required=False, max_len=40).lower()
    if clean_role not in EGRESS_ADMIN_ROLES:
        raise EgressGuardError(
            "forbidden",
            f"仅 {sorted(EGRESS_ADMIN_ROLES)} 可修改代码出口策略，当前角色：{clean_role or '<missing>'}",
        )

    policy = _clean_str(code_egress_policy, "code_egress_policy", required=True, max_len=48).lower()
    if policy not in EGRESS_POLICIES:
        raise EgressGuardError("invalid", f"code_egress_policy 必须是 {EGRESS_POLICIES}")
    clean_actor = _clean_str(actor, "actor", required=True, max_len=160)
    clean_note = security_primitives.scrub_text_pii_and_secrets(
        _clean_str(note, "note", required=False, max_len=300),
        max_len=300,
    )

    try:
        engagement = store.load_engagement(Path(data_dir), eid)
    except (OSError, ValueError, TypeError) as exc:
        raise EgressGuardError("corrupt", f"无法读取 Engagement 密级：{eid}") from exc
    eng_level = str(getattr(engagement, "data_level", "") or "").strip().upper()
    if eng_level not in _VALID_DATA_LEVELS:
        eng_level = "L3"

    plugin_local_only = False
    try:
        mount = plugin_mount.load_active_mount(Path(data_dir), eid)
        if mount is not None:
            plugin_local_only = bool((mount.get("snapshot") or {}).get("effective_requires_local_only", False))
    except plugin_mount.PluginMountError as exc:
        raise EgressGuardError(exc.code, str(exc)) from exc

    if policy != "strict_local_only" and (eng_level in ("L2", "L3") or plugin_local_only):
        raise EgressGuardError(
            "data_level_blocked",
            f"只紧不松红线：项目密级 {eng_level}（plugin_local_only={plugin_local_only}）严禁放宽出口策略至 {policy}",
        )

    payload = {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "code_egress_policy": policy,
        "zdr_claim_forbidden": True,
        "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
        "updated_at": _now_iso(),
        "updated_by": clean_actor,
        "note": clean_note,
    }
    with process_file_lock(_lock_path(Path(data_dir), eid)):
        fp = egress_policy_path(Path(data_dir), eid)
        ha_on = state_io.is_ha_mode(Path(data_dir))
        if ha_on:
            _cur_doc, cur_ver = state_io.read_json_doc_with_version(
                Path(data_dir),
                namespace="egress_policy",
                doc_key=eid,
                file_path=fp,
            )
            cas_ver = cur_ver if expected_version is None else int(expected_version)
        else:
            cas_ver = None
        try:
            state_io.write_json_doc(
                Path(data_dir),
                namespace="egress_policy",
                doc_key=eid,
                engagement_id=eid,
                file_path=fp,
                payload=payload,
                expected_version=cas_ver,
            )
        except state_io.StateIoError as exc:
            if exc.code == "version_conflict":
                raise EgressGuardError("version_conflict", "出口策略并发修改冲突，请刷新后重试") from None
            raise EgressGuardError("corrupt", f"保存出口策略失败：{exc}") from None
    # 复用封闭 6 类合法事件中的 signoff.recorded (scope="deliverable") 落主哈希链
    fde_events.append_event(
        Path(data_dir),
        eid,
        "signoff.recorded",
        {
            "scope": "deliverable",
            "target": "egress_policy",
            "decision": "approved",
            "actor_email": clean_actor,
            "comment": f"code_egress_policy={policy}" + (f" | {clean_note[:120]}" if clean_note else ""),
        },
        actor=clean_actor,
    )
    return {**payload, "status": "valid", "configured": True}


def _env_blocks_cloud(env: Mapping[str, str] | None) -> tuple[bool, str]:
    environ = os.environ if env is None else env
    # 优先读取无歧义单义开关 BANDI_ALLOW_APPROVED_CLOUD_L1
    raw_allow = environ.get(ALLOW_APPROVED_CLOUD_L1_ENV)
    if raw_allow is not None and str(raw_allow).strip():
        norm = str(raw_allow).strip().upper()
        if norm in _DENY_ENV_VALUES:
            return True, f"环境开关 {ALLOW_APPROVED_CLOUD_L1_ENV}={norm} 已全局关闭非本地出站通道"
        if norm in _ALLOW_ENV_VALUES:
            return False, ""
        return True, f"环境开关 {ALLOW_APPROVED_CLOUD_L1_ENV}={norm} 非法，fail-closed 阻断非本地出站"

    # 未配置新开关时，仅对显式配置的旧双义变量保留 1 版兼容并告警（不再与 policy.py 反向打架）
    raw_legacy = environ.get(STRICT_CLOUD_DATA_LEVEL_ENV)
    if raw_legacy is not None and str(raw_legacy).strip():
        warnings.warn(
            f"{STRICT_CLOUD_DATA_LEVEL_ENV} 已弃用（跨模块语义歧义），请改用 "
            f"{ALLOW_APPROVED_CLOUD_L1_ENV} 与 {REQUIRE_LOCAL_ONLY_STRICT_ENV}",
            DeprecationWarning,
            stacklevel=3,
        )
        raw = str(raw_legacy).strip().upper()
        if raw in _DENY_ENV_VALUES:
            return True, f"兼容环境开关 {STRICT_CLOUD_DATA_LEVEL_ENV}={raw} 已关闭所有非本地出站通道"
        if raw not in _ALLOW_ENV_VALUES:
            return True, f"兼容环境开关 {STRICT_CLOUD_DATA_LEVEL_ENV}={raw} 非法，fail-closed 阻断非本地出站"
    return False, ""


def _is_strictly_local_target_url(target_url: str) -> bool:
    raw = str(target_url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    return security_primitives.is_loopback_or_private_url(raw)


def _resolve_authoritative_level(
    data_dir: Path | None,
    engagement_id: str,
    explicit_level: str,
) -> tuple[str, bool]:
    """返回 (effective_data_level, plugin_requires_local_only)，任何损坏按 L3 fail-closed。"""
    rank = {"L1": 1, "L2": 2, "L3": 3}
    chosen = ""
    if explicit_level:
        up = str(explicit_level).strip().upper()
        chosen = up if up in _VALID_DATA_LEVELS else "L3"

    plugin_local = False
    if data_dir is not None and engagement_id:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        if store.engagement_exists(Path(data_dir), eid):
            try:
                eng = store.load_engagement(Path(data_dir), eid)
                disk_lv = str(getattr(eng, "data_level", "") or "").strip().upper()
                disk_lv = disk_lv if disk_lv in _VALID_DATA_LEVELS else "L3"
            except (OSError, ValueError, TypeError):
                disk_lv = "L3"
            if not chosen or rank[disk_lv] > rank[chosen]:
                chosen = disk_lv
            try:
                mount = plugin_mount.load_active_mount(Path(data_dir), eid)
                if mount is not None:
                    plugin_local = bool((mount.get("snapshot") or {}).get("effective_requires_local_only", False))
            except plugin_mount.PluginMountError:
                plugin_local = True
                chosen = "L3"

    return (chosen or "L3"), plugin_local


def enforce_egress(
    data_dir: Path | None,
    engagement_id: str = "",
    *,
    channel: str,
    target_url: str = "",
    data_level: str = "",
    require_local_only: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """统一出口拦截守卫：综合密级、插件锁、持久化策略与环境开关，对所有通道 fail-closed 裁决。"""
    clean_channel = _clean_str(channel, "channel", required=True, max_len=48).lower()
    if clean_channel not in EGRESS_CHANNELS:
        raise EgressGuardError("invalid", f"未知出口通道：{clean_channel!r}")

    eff_level, plugin_local = _resolve_authoritative_level(data_dir, engagement_id, data_level)
    local_locked = bool(require_local_only or plugin_local)

    if data_dir is not None and engagement_id:
        policy_doc = load_egress_policy(Path(data_dir), engagement_id)
    else:
        policy_doc = _default_policy_view(engagement_id or "unbound")

    if policy_doc.get("status") == "corrupt":
        raise EgressGuardError(
            "egress_policy_corrupt",
            f"出口策略文件损坏（fail-closed 阻断 {clean_channel}）：{policy_doc.get('error', '')}",
        )

    configured = bool(policy_doc.get("configured", False))
    declared_policy = str(policy_doc.get("code_egress_policy") or "strict_local_only")
    env_blocked, env_reason = _env_blocks_cloud(env)

    # 只紧不松计算最终生效策略
    if eff_level in ("L2", "L3") or local_locked or env_blocked:
        effective_policy = "strict_local_only"
    else:
        effective_policy = declared_policy

    # 本地回环/内网目标 URL（如本地 vLLM / 本地 MIT Docling sidecar）视为本地执行放行
    if target_url and clean_channel in ("external_llm", "docling_remote"):
        if _is_strictly_local_target_url(target_url):
            return {
                "allowed": True,
                "channel": clean_channel,
                "target_scope": "local",
                "effective_data_level": eff_level,
                "effective_policy": effective_policy,
                "policy_mode": "local_endpoint",
                "zdr_claim_forbidden": True,
                "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
            }

    if clean_channel == "webhook_notification":
        if env_blocked and target_url and not _is_strictly_local_target_url(target_url):
            raise EgressGuardError("egress_policy_blocked", env_reason)
        return {
            "allowed": True,
            "channel": clean_channel,
            "target_scope": "metadata_only",
            "effective_data_level": eff_level,
            "effective_policy": effective_policy,
            "policy_mode": "sanitized_metadata_only",
            "zdr_claim_forbidden": True,
            "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
        }

    # 主动外发通道：默认 strict_local_only 零例外阻断
    if clean_channel in ("code_payload", "external_llm", "docling_remote"):
        if eff_level != "L1" or local_locked:
            raise EgressGuardError(
                "data_level_blocked",
                f"出口守卫阻断 {clean_channel}：数据密级 {eff_level} / local_locked={local_locked} 禁止非本地出站",
            )
        if env_blocked:
            raise EgressGuardError("egress_policy_blocked", env_reason)
        if effective_policy != "approved_cloud_l1_only":
            raise EgressGuardError(
                "egress_policy_blocked",
                f"出口守卫阻断 {clean_channel}：当前生效出口策略为 {effective_policy}（需显式授权 approved_cloud_l1_only）",
            )
        return {
            "allowed": True,
            "channel": clean_channel,
            "target_scope": "approved_cloud_l1",
            "effective_data_level": eff_level,
            "effective_policy": effective_policy,
            "policy_mode": "explicit_policy",
            "zdr_claim_forbidden": True,
            "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
        }

    if clean_channel == "workspace_export":
        if eff_level != "L1" or local_locked:
            raise EgressGuardError(
                "data_level_blocked",
                f"出口守卫阻断 workspace_export：密级 {eff_level} / local_locked={local_locked} 禁止外发工作区克隆",
            )
        if env_blocked:
            raise EgressGuardError("egress_policy_blocked", env_reason)
        if effective_policy not in ("sanitized_clone_allowed", "approved_cloud_l1_only"):
            raise EgressGuardError(
                "egress_policy_blocked",
                f"出口守卫阻断 workspace_export：当前策略为 {effective_policy}（请先配置 sanitized_clone_allowed 或 approved_cloud_l1_only）",
            )
        return {
            "allowed": True,
            "channel": clean_channel,
            "target_scope": "sanitized_clone",
            "effective_data_level": eff_level,
            "effective_policy": effective_policy,
            "policy_mode": "explicit_policy",
            "zdr_claim_forbidden": True,
            "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
        }

    # external_cli_receipt（入站脱敏回执）：显式配置 strict_local_only 或 L2/L3/插件锁/环境禁令必拒；
    # 历史未配置 egress-policy.json 的 L1 项目按兼容模式放行入站脱敏回执并显式标注 policy_mode。
    if eff_level != "L1" or local_locked:
        raise EgressGuardError(
            "data_level_blocked",
            f"出口守卫阻断 external_cli_receipt：密级 {eff_level} / local_locked={local_locked} 仅允许本地执行器",
        )
    if env_blocked:
        raise EgressGuardError("egress_policy_blocked", env_reason)
    if configured and declared_policy == "strict_local_only":
        raise EgressGuardError(
            "egress_policy_blocked",
            "出口守卫阻断 external_cli_receipt：项目已显式配置 code_egress_policy=strict_local_only",
        )
    return {
        "allowed": True,
        "channel": clean_channel,
        "target_scope": "inbound_l1_receipt",
        "effective_data_level": eff_level,
        "effective_policy": declared_policy if configured else "strict_local_only",
        "policy_mode": "explicit_policy" if configured else "implicit_l1_receipt_compat",
        "zdr_claim_forbidden": True,
        "retention_disclaimer": ZDR_RETENTION_DISCLAIMER,
    }


__all__ = [
    "SCHEMA_VERSION",
    "EGRESS_POLICY_FILENAME",
    "ALLOW_APPROVED_CLOUD_L1_ENV",
    "REQUIRE_LOCAL_ONLY_STRICT_ENV",
    "STRICT_CLOUD_DATA_LEVEL_ENV",
    "EGRESS_POLICIES",
    "EGRESS_CHANNELS",
    "EGRESS_ADMIN_ROLES",
    "ZDR_RETENTION_DISCLAIMER",
    "EgressGuardError",
    "egress_policy_path",
    "load_egress_policy",
    "save_egress_policy",
    "enforce_egress",
]
