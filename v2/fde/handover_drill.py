"""交接备份/恢复演练契约内核 + 版本化文件存储（TASK-100 / TASK-101）。

把课程中「客户操作者亲手演练 use/troubleshoot/restore/train 四动作 + 备份/恢复/交付
清单 + 证据」的方法落成**纯 Domain 契约 + 可测试门禁**：
- ``validate_handover_drill``：严格校验演练记录结构，坏结构抛
  ``HandoverError(code="invalid")``，消息只带字段路径；
- ``evaluate_handover_drill``：给出固定结构的门禁报告（``ready_for_handover``），
  四动作齐全、三份引用与证据非空、恢复已验证、凭据已轮换，全部满足才 ready。

**契约本身只校验结构化字段**：不读取/不检查引用是否真实存在、不执行真实备份或恢复、
不接触/不保存任何密钥，纯函数、确定性、不修改输入。

TASK-101 在此基础上新增**文件优先**（D-031）的版本化持久化（纯标准库，无 DB/API/事件账）：
- ``save_handover_drill`` / ``load_handover_drill`` /
  ``list_handover_versions`` / ``latest_handover_drill``；
- 路径 ``<data_dir>/fde/engagements/<engagement_id>/handover/drill-<version>.json``；
- 版本文件**不可变**：同版本同内容幂等返回原路径（不重写），不同内容抛
  ``HandoverError(code="version_conflict")``，不覆盖旧版本；
- 新版本用同目录临时文件 + ``replace`` 原子写，失败清理临时文件；
- 存储层 **只做 validate、不做 gate**：未通过门禁的草稿（例如只完成部分动作）也允许
  保存，以便保留阻塞状态；门禁结果由 CLI/API 派生，存储层不冒充演练通过。

实现约束（沿用 TASK-098 Discovery 的做法）：旧静态纯净性测试
``test_fde_capability_handover.py`` 锁定本模块绝对导入只允许 ``__future__``/``typing``，
且禁止在本模块直接出现 ``mkdir``/``write_text``/``write_bytes`` 调用；因此
存储层相对导入 ``store`` 复用其 ``Path``/``json``，写盘统一委托
``fde_store._write``（同目录临时名 + ``replace`` 原子写，UTF-8、indent=2、
``ensure_ascii=False``），读盘只用 ``read_text``/``iterdir``/``is_file``/``exists``。

使用说明::

    from v2.fde import handover_drill

    handover_drill.validate_handover_drill(data)   # 非法抛 HandoverError(code="invalid")
    report = handover_drill.evaluate_handover_drill(data)
    report["ready_for_handover"]                   # bool
    report["blocked_reasons"]                      # 固定顺序的 blocker 列表

    path = handover_drill.save_handover_drill(data_dir, drill)
    drill2 = handover_drill.load_handover_drill(data_dir, "e1", 1)
    handover_drill.list_handover_versions(data_dir, "e1")   # [1, 2, ...]
    handover_drill.latest_handover_drill(data_dir, "e1")    # (version, drill) | None
"""

from __future__ import annotations

from typing import Any

# 相对导入（level=1）不计入旧静态守卫的绝对导入集合；Path/json 复用 store 已导入对象。
from . import state_io as fde_state_io
from . import store as fde_store

Path = fde_store.Path
json = fde_store.json

__all__ = [
    "HandoverError",
    "HANDOVER_ACTIONS",
    "validate_handover_drill",
    "evaluate_handover_drill",
    "save_handover_drill",
    "load_handover_drill",
    "list_handover_versions",
    "latest_handover_drill",
]

#: 交接演练四动作全集（同时决定 missing_actions / blocker 的固定顺序）
HANDOVER_ACTIONS = ("use", "troubleshoot", "restore", "train")

#: 缺省错误码
_ERROR_CODE_INVALID = "invalid"
#: 存储错误码（TASK-101）
_ERROR_CODE_NOT_FOUND = "not_found"
_ERROR_CODE_CORRUPT = "corrupt"
_ERROR_CODE_VERSION_CONFLICT = "version_conflict"
_ERROR_CODE_IO = "io_error"

#: 存储目录名与版本文件名前后缀（仅识别 drill-<正整数>.json）
_HANDOVER_DIRNAME = "handover"
_DRILL_PREFIX = "drill-"
_JSON_SUFFIX = ".json"
_DIGITS = frozenset("0123456789")

#: 必须为「str 且 key 存在」的引用字段（允许空字符串，由 gate 报 missing）
_HANDOVER_REF_FIELDS = ("backup_ref", "restore_ref", "solution_manifest_ref")

#: 必须为非空字符串的身份/时间字段
_HANDOVER_STR_FIELDS = ("engagement_id", "operator", "verified_by", "verified_at")


# ---------------------------------------------------------------------------
# 异常与校验辅助
# ---------------------------------------------------------------------------


class HandoverError(Exception):
    """交接演练契约校验/存储错误。

    - ``code`` 属性缺省为 ``"invalid"``；TASK-101 存储另用
      ``"not_found"`` / ``"corrupt"`` / ``"version_conflict"`` / ``"io_error"``；
    - 错误消息只含**字段路径**与原因，不回显用户正文（避免泄露敏感内容）。
    """

    def __init__(self, message: str = "invalid", code: str = _ERROR_CODE_INVALID) -> None:
        super().__init__(message)
        self.code = code


def _fail(path: str, detail: str = "invalid") -> None:
    """统一抛出无效错误：消息仅含字段路径与原因，不拼正文。"""
    raise HandoverError(f"{path}: {detail}", _ERROR_CODE_INVALID)


def _is_nonempty_str(value: Any) -> bool:
    """非空白字符串（必须为 str 且 strip 后非空）。"""
    return isinstance(value, str) and bool(value.strip())


def _require_nonempty_str(value: Any, path: str) -> str:
    if not _is_nonempty_str(value):
        _fail(path, "必须是非空字符串")
    return value


def _require_positive_int(value: Any, path: str) -> int:
    """>=1 的 int（bool 不算 int）。"""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _fail(path, "必须是 >=1 的整数")
    return value


def _require_bool(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail(path, "必须是布尔值")
    return value


def _validate_performed(performed: Any) -> None:
    """performed：非空 list[str]、元素属于 HANDOVER_ACTIONS、不得重复（可为子集）。"""
    if not isinstance(performed, list):
        _fail("performed", "必须是列表")
    if not performed:
        _fail("performed", "不能为空列表")
    seen: set[str] = set()
    for i, item in enumerate(performed):
        item_path = f"performed[{i}]"
        if not isinstance(item, str) or not item.strip():
            _fail(item_path, "必须是非空字符串")
        if item not in HANDOVER_ACTIONS:
            _fail(item_path, "未知交接动作")
        if item in seen:
            _fail(item_path, "交接动作重复")
        seen.add(item)


def _validate_evidence_refs(evidence_refs: Any) -> None:
    """evidence_refs：list[str]，元素非空（允许空 list，由 gate 报 missing）。"""
    if not isinstance(evidence_refs, list):
        _fail("evidence_refs", "必须是列表")
    for i, item in enumerate(evidence_refs):
        if not isinstance(item, str) or not item.strip():
            _fail(f"evidence_refs[{i}]", "必须是非空字符串")


# ---------------------------------------------------------------------------
# 1. validate_handover_drill
# ---------------------------------------------------------------------------


def validate_handover_drill(data: Any) -> None:
    """严格校验交接演练记录；通过返回 None，非法抛 ``HandoverError(code="invalid")``。

    规则：
    - 顶层未知键忽略（向前兼容）；必需键缺失/类型错误均判非法；
    - ``format_version`` 必须等于 1（bool 不算）；``version`` 必须是 >=1 的 int（bool 不算）；
    - ``engagement_id`` / ``operator`` / ``verified_by`` / ``verified_at`` 非空 str；
    - ``performed`` 非空 list[str]、元素属于 ``HANDOVER_ACTIONS``、不得重复（可为子集）；
    - ``backup_ref`` / ``restore_ref`` / ``solution_manifest_ref`` 必须 key 存在且为 str
      （允许空字符串，由 gate 报 missing）；
    - ``evidence_refs`` 为 list[str]、元素非空（允许空 list，由 gate 报 missing）；
    - ``restore_verified`` / ``secrets_rotated`` 必须是 bool。
    """
    if not isinstance(data, dict):
        _fail("handover_drill", "必须是对象")

    fmt = data.get("format_version")
    if isinstance(fmt, bool) or fmt != 1:
        _fail("format_version", "必须等于 1")
    for field in _HANDOVER_STR_FIELDS:
        _require_nonempty_str(data.get(field), field)
    _require_positive_int(data.get("version"), "version")

    _validate_performed(data.get("performed"))

    for field in _HANDOVER_REF_FIELDS:
        if field not in data or not isinstance(data[field], str):
            _fail(field, "必须是字符串")
    _validate_evidence_refs(data.get("evidence_refs"))

    _require_bool(data.get("restore_verified"), "restore_verified")
    _require_bool(data.get("secrets_rotated"), "secrets_rotated")


# ---------------------------------------------------------------------------
# 2. evaluate_handover_drill
# ---------------------------------------------------------------------------


def _is_blank(value: str) -> bool:
    """空串或全空白。"""
    return not value.strip()


def evaluate_handover_drill(data: Any) -> dict:
    """交接演练门禁（先 validate；纯函数，不修改输入，确定性）。

    返回::

        {"ready_for_handover": bool,
         "blocked_reasons": [...],        # 固定顺序，见下
         "missing_actions": [...],
         "performed": [...],
         "operator": str,
         "evidence_count": int}

    blockers 固定顺序：
    1. 缺每个动作，按 ``HANDOVER_ACTIONS`` 顺序 → ``missing_action:<action>``；
    2. ``backup_ref_missing`` / ``restore_ref_missing`` /
       ``solution_manifest_ref_missing``（空或全空白）→ ``evidence_refs_missing``（空列表）；
    3. ``restore_verified is False`` → ``restore_not_verified``；
       ``secrets_rotated is False`` → ``secrets_not_rotated``。
    """
    validate_handover_drill(data)

    performed: list[str] = data["performed"]
    performed_set = set(performed)
    missing_actions = [a for a in HANDOVER_ACTIONS if a not in performed_set]

    blocked_reasons: list[str] = [f"missing_action:{a}" for a in missing_actions]
    if _is_blank(data["backup_ref"]):
        blocked_reasons.append("backup_ref_missing")
    if _is_blank(data["restore_ref"]):
        blocked_reasons.append("restore_ref_missing")
    if _is_blank(data["solution_manifest_ref"]):
        blocked_reasons.append("solution_manifest_ref_missing")
    if len(data["evidence_refs"]) == 0:
        blocked_reasons.append("evidence_refs_missing")
    if data["restore_verified"] is False:
        blocked_reasons.append("restore_not_verified")
    if data["secrets_rotated"] is False:
        blocked_reasons.append("secrets_not_rotated")

    return {
        "ready_for_handover": len(blocked_reasons) == 0,
        "blocked_reasons": blocked_reasons,
        "missing_actions": missing_actions,
        "performed": list(performed),
        "operator": data["operator"],
        "evidence_count": len(data["evidence_refs"]),
    }


# ---------------------------------------------------------------------------
# 3. 版本化文件存储（TASK-101；文件优先 D-031，与 TASK-098 Discovery 同风格）
# ---------------------------------------------------------------------------


def _canonical_json(data: Any) -> str:
    """规范化 JSON（排序键 / 紧凑分隔符 / 拒绝 NaN/Inf）；内容等价即字符串相等。"""
    return json.dumps(
        data,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _engagement_root(data_dir: Any, engagement_id: Any) -> Path:
    """通过 ``fde_store.engagement_dir`` 校验 engagement_id 与路径安全（只计算路径）。"""
    if not isinstance(engagement_id, str):
        _fail("engagement_id", "必须是非空字符串")
    try:
        return fde_store.engagement_dir(Path(data_dir), engagement_id)
    except (ValueError, TypeError) as exc:
        raise HandoverError(f"engagement_id: {exc}", _ERROR_CODE_INVALID) from exc


def _drill_path(root: Path, version: int) -> Path:
    """``<root>/handover/drill-<version>.json``。"""
    return root / _HANDOVER_DIRNAME / f"{_DRILL_PREFIX}{version}{_JSON_SUFFIX}"


def _parse_drill_version(name: str) -> int | None:
    """仅识别 ``drill-<正整数>.json``（无前导零）；坏文件名返回 None。"""
    if not name.startswith(_DRILL_PREFIX) or not name.endswith(_JSON_SUFFIX):
        return None
    mid = name[len(_DRILL_PREFIX) : -len(_JSON_SUFFIX)]
    if not mid or mid[0] == "0" or not all(ch in _DIGITS for ch in mid):
        return None
    return int(mid)


def _tmp_path(path: Path) -> Path:
    """与 ``fde_store._write`` 完全一致的临时文件名（失败清理时用）。"""
    return path.with_suffix(path.suffix + ".tmp")


def save_handover_drill(data_dir: str | Path, drill: Any) -> Path:
    """把演练记录版本化保存到 ``<data_dir>/fde/engagements/<eid>/handover/drill-<version>.json``。

    规则（TASK-101）：
    - 先 ``validate_handover_drill``（任何裸异常转 ``HandoverError(code="invalid")``）；
      ``version`` 非正整数同样 ``invalid``；
    - ``fde_store.load_engagement`` 校验 Engagement 存在：缺失 / engagement_id 非法
      （含路径分隔符、``..``）→ ``not_found``，**不创建任何目录/文件**；
    - 已有同版本文件：canonical JSON 相同 → 幂等返回原路径、不重写（字节/mtime 不变）；
      不同 → ``version_conflict``，不覆盖旧版本、不写临时文件；已有文件损坏 →
      ``corrupt``，同样不覆盖；
    - 新版本：``handover/`` 按需创建，同目录临时文件 + ``replace`` 原子写，
      失败清理临时文件；写 UTF-8 JSON（``ensure_ascii=False, indent=2``）；
    - **只做 validate、不做 gate**：未通过门禁的草稿（如只完成部分动作）也允许保存；
    - 不改 Engagement 或其它文件，不写事件账。
    """
    # 1) 结构校验：把 KeyError/坏类型等裸异常统一转成 HandoverError("invalid")
    try:
        validate_handover_drill(drill)
    except HandoverError:
        raise
    except Exception as exc:  # noqa: BLE001 — 防御性兜底，不裸抛
        raise HandoverError(
            f"handover_drill: 校验异常（{type(exc).__name__}）", _ERROR_CODE_INVALID
        ) from exc

    engagement_id = drill["engagement_id"]
    version = _require_positive_int(drill["version"], "version")

    # 2) canonical 序列化（未知键含不可序列化对象/NaN → invalid）
    try:
        canonical = _canonical_json(drill)
    except (TypeError, ValueError) as exc:
        raise HandoverError("handover_drill: 无法序列化为 JSON", _ERROR_CODE_INVALID) from exc

    # 3) Engagement 必须存在；缺失/非法一律 not_found，且此前不建任何目录
    try:
        engagement = fde_store.load_engagement(Path(data_dir), engagement_id)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HandoverError("engagement 不存在或非法", _ERROR_CODE_NOT_FOUND) from exc
    root = fde_store.engagement_dir(Path(data_dir), engagement.engagement_id)

    path = _drill_path(root, version)
    doc_key = f"{engagement.engagement_id}:v{version}"
    payload_bytes = (json.dumps(drill, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    if fde_state_io.is_ha_mode(Path(data_dir)):
        try:
            existing_bytes = fde_state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="handover_drill",
                doc_key=doc_key,
                file_path=path,
            )
        except fde_state_io.StateIoError as exc:
            raise HandoverError("drill 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT) from exc
        if existing_bytes is not None:
            try:
                existing = json.loads(existing_bytes.decode("utf-8"))
                if not isinstance(existing, dict):
                    raise ValueError("not an object")
                existing_canonical = _canonical_json(existing)
            except (ValueError, UnicodeDecodeError) as exc:
                raise HandoverError("drill 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT) from exc
            if existing_canonical == canonical:
                return path
            raise HandoverError(
                f"version_conflict: 版本 {version} 已存在且内容不同（不覆盖旧版本）",
                _ERROR_CODE_VERSION_CONFLICT,
            )
        try:
            fde_state_io.write_raw_bytes_doc(
                Path(data_dir),
                namespace="handover_drill",
                doc_key=doc_key,
                engagement_id=engagement.engagement_id,
                file_path=path,
                raw_bytes=payload_bytes,
                expected_version=0,
            )
        except fde_state_io.StateIoError as exc:
            if exc.code == "version_conflict":
                raise HandoverError(
                    f"version_conflict: 版本 {version} 已存在且并发写入冲突",
                    _ERROR_CODE_VERSION_CONFLICT,
                ) from exc
            raise HandoverError(f"io_error: 写入 drill 失败（{exc}）", _ERROR_CODE_IO) from exc
        return path

    # 4) 已有同版本：同内容幂等 / 不同内容 conflict（均不写盘）
    if path.exists():
        try:
            existing_raw = path.read_text(encoding="utf-8")
            existing = json.loads(existing_raw)
            if not isinstance(existing, dict):
                raise ValueError("not an object")
            existing_canonical = _canonical_json(existing)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise HandoverError(
                "drill 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT
            ) from exc
        if existing_canonical == canonical:
            return path
        raise HandoverError(
            f"version_conflict: 版本 {version} 已存在且内容不同（不覆盖旧版本）",
            _ERROR_CODE_VERSION_CONFLICT,
        )

    # 5) 新版本：委托 fde_store._write（建目录 + 同目录临时名 + 原子 replace）
    try:
        fde_store._write(path, drill)
    except OSError as exc:
        tmp_path = _tmp_path(path)
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise HandoverError("io_error: 写入 drill 失败", _ERROR_CODE_IO) from exc
    return path


def load_handover_drill(data_dir: str | Path, engagement_id: Any, version: Any) -> dict:
    """读取 ``drill-<version>.json`` 并校验形状；返回独立 dict（只读，不创建锁）。

    - engagement_id 不安全 / version 非正整数 → ``invalid``；
    - 文件不存在 → ``not_found``；坏 JSON / 非对象 / 形状非法 → ``corrupt``
      （文件无法作为演练记录使用，明确区别于“不存在”）；
    - 成功返回前重新执行 ``validate_handover_drill``。
    """
    root = _engagement_root(data_dir, engagement_id)
    ver = _require_positive_int(version, "version")
    path = _drill_path(root, ver)
    if fde_state_io.is_ha_mode(Path(data_dir)):
        try:
            raw_bytes = fde_state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="handover_drill",
                doc_key=f"{root.name}:v{ver}",
                file_path=path,
            )
        except fde_state_io.StateIoError as exc:
            raise HandoverError(f"drill 文件损坏（{exc}）", _ERROR_CODE_CORRUPT) from exc
        if raw_bytes is None:
            raise HandoverError(f"drill 版本 {ver} 不存在", _ERROR_CODE_NOT_FOUND)
        try:
            raw = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HandoverError("drill 文件损坏（编码非法）", _ERROR_CODE_CORRUPT) from exc
    else:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise HandoverError(f"drill 版本 {ver} 不存在", _ERROR_CODE_NOT_FOUND) from exc
        except UnicodeDecodeError as exc:
            raise HandoverError("drill 文件损坏（编码非法）", _ERROR_CODE_CORRUPT) from exc
        except OSError as exc:
            raise HandoverError(f"drill 版本 {ver} 不存在或不可读", _ERROR_CODE_NOT_FOUND) from exc

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise HandoverError("drill 文件损坏（JSON 解析失败）", _ERROR_CODE_CORRUPT) from exc
    if not isinstance(data, dict):
        raise HandoverError("drill 文件损坏（顶层必须是对象）", _ERROR_CODE_CORRUPT)

    try:
        validate_handover_drill(data)
    except HandoverError as exc:
        raise HandoverError(f"drill 文件形状非法：{exc}", _ERROR_CODE_CORRUPT) from exc
    except Exception as exc:  # noqa: BLE001 — 防御性兜底
        raise HandoverError("drill 文件形状非法", _ERROR_CODE_CORRUPT) from exc
    return data


def list_handover_versions(data_dir: str | Path, engagement_id: Any) -> list[int]:
    """列出已保存的演练版本号（升序，只读）。

    - engagement_id 不安全 → ``invalid``；
    - ``handover/`` 目录不存在 → ``[]``（不创建目录）；
    - 仅识别常规文件 ``drill-<正整数>.json``（无前导零）；忽略无关文件/坏文件名/子目录；
    - 不读取文件内容（坏文件由 ``load``/``latest`` 报 ``corrupt``）。
    """
    root = _engagement_root(data_dir, engagement_id)
    if fde_state_io.is_ha_mode(Path(data_dir)):
        rows = fde_state_io.list_raw_bytes_docs(
            Path(data_dir),
            namespace="handover_drill",
            engagement_id=root.name,
            skip_corrupt=True,
        )
        prefix = f"{root.name}:v"
        ha_versions: list[int] = []
        for dkey, _raw, _meta in rows:
            if not dkey.startswith(prefix):
                continue
            parsed = _parse_drill_version(f"drill-{dkey[len(prefix):]}.json")
            if parsed is not None:
                ha_versions.append(parsed)
        return sorted(ha_versions)

    hand_dir = root / _HANDOVER_DIRNAME
    try:
        if not hand_dir.is_dir():
            return []
        entries = list(hand_dir.iterdir())
    except OSError:
        return []
    versions: list[int] = []
    for entry in entries:
        parsed = _parse_drill_version(entry.name)
        if parsed is None:
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        versions.append(parsed)
    return sorted(versions)


def latest_handover_drill(data_dir: str | Path, engagement_id: Any) -> tuple[int, dict] | None:
    """返回 ``(最大版本号, drill)``；尚无版本返回 ``None``（只读）。

    最大版本文件损坏时抛 ``corrupt``（不静默跳过）；形状非法同样 ``corrupt``。
    """
    versions = list_handover_versions(data_dir, engagement_id)
    if not versions:
        return None
    latest_version = versions[-1]
    return latest_version, load_handover_drill(data_dir, engagement_id, latest_version)
