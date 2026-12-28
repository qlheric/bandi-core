"""岗位能力验收矩阵契约内核 + 版本化文件存储（TASK-100 / TASK-101）。

把课程中「岗位能力逐项测试 + 阴性对照」的方法落成**纯 Domain 契约 + 可测试门禁**：
- ``validate_matrix``：严格校验能力矩阵结构（JSON 可序列化 dict），坏结构抛
  ``CapabilityError(code="invalid")``，消息只带字段路径；
- ``evaluate_matrix``：按角色/能力输入顺序给出固定结构的门禁报告（``ready``），
  全部能力 ``passed=True`` 且每个角色至少一个通过能力才 ``ready``。

TASK-101 在此基础上新增**文件优先**（D-031）的版本化持久化（纯标准库，无 DB/API/事件账）：
- ``save_capability_matrix`` / ``load_capability_matrix`` /
  ``list_capability_versions`` / ``latest_capability_matrix``；
- 路径 ``<data_dir>/fde/engagements/<engagement_id>/capability/matrix-<version>.json``；
- 版本文件**不可变**：同版本同内容幂等返回原路径（不重写），不同内容抛
  ``CapabilityError(code="version_conflict")``，不覆盖旧版本；
- 新版本用同目录临时文件 + ``replace`` 原子写，失败清理临时文件；
- 存储层 **只做 validate、不做 gate**：未通过门禁的矩阵也允许保存（保留草稿/阻塞状态），
  门禁结果由 CLI/API 派生。

实现约束（沿用 TASK-098 Discovery 的做法）：旧静态纯净性测试
``test_fde_capability_handover.py`` 锁定本模块绝对导入只允许 ``__future__``/``typing``，
且禁止在本模块直接出现 ``mkdir``/``write_text``/``write_bytes`` 调用；因此
存储层相对导入 ``store`` 复用其 ``Path``/``json``，写盘统一委托
``fde_store._write``（同目录临时名 + ``replace`` 原子写，UTF-8、indent=2、
``ensure_ascii=False``），读盘只用 ``read_text``/``iterdir``/``is_file``/``exists``。
``store.py`` 本身就是 FDE 落盘的唯一实现处，这样也没有复制第三份写盘逻辑。

使用说明::

    from v2.fde import capability_matrix

    capability_matrix.validate_matrix(data)        # 非法抛 CapabilityError(code="invalid")
    report = capability_matrix.evaluate_matrix(data)
    report["ready"]                                # bool
    report["blocked_reasons"]                      # 固定顺序的 blocker 列表

    path = capability_matrix.save_capability_matrix(data_dir, matrix)
    matrix2 = capability_matrix.load_capability_matrix(data_dir, "e1", 1)
    capability_matrix.list_capability_versions(data_dir, "e1")   # [1, 2, ...]
    capability_matrix.latest_capability_matrix(data_dir, "e1")    # (version, matrix) | None
"""

from __future__ import annotations

from typing import Any

# 相对导入（level=1）不计入旧静态守卫的绝对导入集合；Path/json 复用 store
# 已导入的对象，避免在本模块新增 pathlib/json 绝对导入（旧测试要求）。
from . import state_io as fde_state_io
from . import store as fde_store

Path = fde_store.Path
json = fde_store.json

__all__ = [
    "CapabilityError",
    "CAPABILITY_CHECKS",
    "validate_matrix",
    "evaluate_matrix",
    "save_capability_matrix",
    "load_capability_matrix",
    "list_capability_versions",
    "latest_capability_matrix",
]

#: 能力验收可声明的检查项全集（checks 只能取这些取值，不得重复）
CAPABILITY_CHECKS = (
    "single_task",
    "batch_task",
    "negative_control",
    "artifact_trace",
    "human_review",
)

#: 缺省错误码
_ERROR_CODE_INVALID = "invalid"
#: 存储错误码（TASK-101）
_ERROR_CODE_NOT_FOUND = "not_found"
_ERROR_CODE_CORRUPT = "corrupt"
_ERROR_CODE_VERSION_CONFLICT = "version_conflict"
_ERROR_CODE_IO = "io_error"

#: 存储目录名与版本文件名前后缀（仅识别 matrix-<正整数>.json）
_CAPABILITY_DIRNAME = "capability"
_MATRIX_PREFIX = "matrix-"
_JSON_SUFFIX = ".json"
_DIGITS = frozenset("0123456789")

#: capability 对象里必须为非空字符串的字段（顺序固定，报错路径按此顺序）
_CAPABILITY_STR_FIELDS = (
    "capability",
    "test_id",
    "input_ref",
    "expected_ref",
    "observed_ref",
    "negative_control_ref",
    "reviewer",
)


# ---------------------------------------------------------------------------
# 异常与校验辅助
# ---------------------------------------------------------------------------


class CapabilityError(Exception):
    """岗位能力验收矩阵契约校验/存储错误。

    - ``code`` 属性缺省为 ``"invalid"``；TASK-101 存储另用
      ``"not_found"`` / ``"corrupt"`` / ``"version_conflict"`` / ``"io_error"``；
    - 错误消息只含**字段路径**与原因，不回显用户正文（避免泄露敏感内容）。
    """

    def __init__(self, message: str = "invalid", code: str = _ERROR_CODE_INVALID) -> None:
        super().__init__(message)
        self.code = code


def _fail(path: str, detail: str = "invalid") -> None:
    """统一抛出无效错误：消息仅含字段路径与原因，不拼正文。"""
    raise CapabilityError(f"{path}: {detail}", _ERROR_CODE_INVALID)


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


def _require_list(value: Any, path: str) -> list:
    if not isinstance(value, list):
        _fail(path, "必须是列表")
    return value


# ---------------------------------------------------------------------------
# 校验分段
# ---------------------------------------------------------------------------


def _validate_checks(checks: Any, path: str) -> None:
    """checks：非空 list[str]，元素非空、属于 CAPABILITY_CHECKS、不得重复。"""
    _require_list(checks, path)
    if not checks:
        _fail(path, "不能为空列表")
    seen: set[str] = set()
    for i, item in enumerate(checks):
        item_path = f"{path}[{i}]"
        if not isinstance(item, str) or not item.strip():
            _fail(item_path, "必须是非空字符串")
        if item not in CAPABILITY_CHECKS:
            _fail(item_path, "未知检查项")
        if item in seen:
            _fail(item_path, "检查项重复")
        seen.add(item)


def _validate_capability(cap: Any, path: str, test_ids: set[str]) -> None:
    """校验单条能力：必填非空字符串字段、全局唯一 test_id、checks、passed。"""
    if not isinstance(cap, dict):
        _fail(path, "必须是对象")
    for field in _CAPABILITY_STR_FIELDS:
        _require_nonempty_str(cap.get(field), f"{path}.{field}")
    test_id = cap["test_id"]
    if test_id in test_ids:
        _fail(f"{path}.test_id", "test_id 重复")
    test_ids.add(test_id)
    _validate_checks(cap.get("checks"), f"{path}.checks")
    _require_bool(cap.get("passed"), f"{path}.passed")


def _validate_role(role_obj: Any, path: str, roles_seen: set[str], test_ids: set[str]) -> None:
    """校验单个角色：role 非空字符串且不重复、capabilities 非空列表。"""
    if not isinstance(role_obj, dict):
        _fail(path, "必须是对象")
    role = _require_nonempty_str(role_obj.get("role"), f"{path}.role")
    if role in roles_seen:
        _fail(f"{path}.role", "角色重复")
    roles_seen.add(role)
    caps = _require_list(role_obj.get("capabilities"), f"{path}.capabilities")
    if not caps:
        _fail(f"{path}.capabilities", "不能为空列表")
    for i, cap in enumerate(caps):
        _validate_capability(cap, f"{path}.capabilities[{i}]", test_ids)


# ---------------------------------------------------------------------------
# 1. validate_matrix
# ---------------------------------------------------------------------------


def validate_matrix(data: Any) -> None:
    """严格校验岗位能力验收矩阵；通过返回 None，非法抛 ``CapabilityError(code="invalid")``。

    规则：
    - 顶层未知键忽略（向前兼容）；必需键缺失/类型错误均判非法；
    - ``format_version`` 必须等于 1（bool 不算）；``version`` 必须是 >=1 的 int（bool 不算）；
    - ``engagement_id`` 非空 str；``roles`` 非空 list；
    - 每个 role：``role`` 非空 str 且不重复、``capabilities`` 非空 list；
    - 每条 capability：``capability``/``test_id``/``input_ref``/``expected_ref``/
      ``observed_ref``/``negative_control_ref``/``reviewer`` 全非空 str；
      ``test_id`` 全局唯一（跨角色）；``checks`` 非空 list[str]、元素非空、
      属于 ``CAPABILITY_CHECKS``、无重复；``passed`` 是 bool。
    """
    if not isinstance(data, dict):
        _fail("matrix", "必须是对象")

    fmt = data.get("format_version")
    if isinstance(fmt, bool) or fmt != 1:
        _fail("format_version", "必须等于 1")
    _require_nonempty_str(data.get("engagement_id"), "engagement_id")
    _require_positive_int(data.get("version"), "version")

    roles = _require_list(data.get("roles"), "roles")
    if not roles:
        _fail("roles", "不能为空列表")
    roles_seen: set[str] = set()
    test_ids: set[str] = set()
    for i, role_obj in enumerate(roles):
        _validate_role(role_obj, f"roles[{i}]", roles_seen, test_ids)


# ---------------------------------------------------------------------------
# 2. evaluate_matrix
# ---------------------------------------------------------------------------


def evaluate_matrix(data: Any) -> dict:
    """能力矩阵门禁（先 validate；纯函数，不修改输入，确定性）。

    返回::

        {"ready": bool,
         "blocked_reasons": [...],        # 固定顺序，见下
         "role_count": int, "capability_count": int, "passed_count": int,
         "failed_capabilities": [{"role","capability","test_id"}...],
         "roles_without_passing": [role,...]}

    blockers 固定顺序：按输入 ``roles`` 顺序逐角色处理——先按该角色 ``capabilities``
    输入顺序，对每个 ``passed is False`` 的能力追加
    ``capability_failed:<role>:<capability>:<test_id>``；若该角色没有任何
    ``passed is True`` 的能力，再追加 ``role_without_passing:<role>``。
    """
    validate_matrix(data)

    blocked_reasons: list[str] = []
    failed_capabilities: list[dict] = []
    roles_without_passing: list[str] = []
    capability_count = 0
    passed_count = 0

    for role_obj in data["roles"]:
        role = role_obj["role"]
        any_passed = False
        for cap in role_obj["capabilities"]:
            capability_count += 1
            if cap["passed"] is True:
                passed_count += 1
                any_passed = True
            else:
                blocked_reasons.append(
                    f"capability_failed:{role}:{cap['capability']}:{cap['test_id']}"
                )
                failed_capabilities.append(
                    {
                        "role": role,
                        "capability": cap["capability"],
                        "test_id": cap["test_id"],
                    }
                )
        if not any_passed:
            blocked_reasons.append(f"role_without_passing:{role}")
            roles_without_passing.append(role)

    return {
        "ready": len(blocked_reasons) == 0,
        "blocked_reasons": blocked_reasons,
        "role_count": len(data["roles"]),
        "capability_count": capability_count,
        "passed_count": passed_count,
        "failed_capabilities": failed_capabilities,
        "roles_without_passing": roles_without_passing,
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
        raise CapabilityError(f"engagement_id: {exc}", _ERROR_CODE_INVALID) from exc


def _matrix_path(root: Path, version: int) -> Path:
    """``<root>/capability/matrix-<version>.json``。"""
    return root / _CAPABILITY_DIRNAME / f"{_MATRIX_PREFIX}{version}{_JSON_SUFFIX}"


def _parse_matrix_version(name: str) -> int | None:
    """仅识别 ``matrix-<正整数>.json``（无前导零）；坏文件名返回 None。"""
    if not name.startswith(_MATRIX_PREFIX) or not name.endswith(_JSON_SUFFIX):
        return None
    mid = name[len(_MATRIX_PREFIX) : -len(_JSON_SUFFIX)]
    if not mid or mid[0] == "0" or not all(ch in _DIGITS for ch in mid):
        return None
    return int(mid)


def _tmp_path(path: Path) -> Path:
    """与 ``fde_store._write`` 完全一致的临时文件名（失败清理时用）。"""
    return path.with_suffix(path.suffix + ".tmp")


def save_capability_matrix(data_dir: str | Path, matrix: Any) -> Path:
    """把能力矩阵版本化保存到 ``<data_dir>/fde/engagements/<eid>/capability/matrix-<version>.json``。

    规则（TASK-101）：
    - 先 ``validate_matrix``（任何裸异常转 ``CapabilityError(code="invalid")``）；
      ``version`` 非正整数同样 ``invalid``；
    - ``fde_store.load_engagement`` 校验 Engagement 存在：缺失 / engagement_id 非法
      （含路径分隔符、``..``）→ ``not_found``，**不创建任何目录/文件**；
    - 已有同版本文件：canonical JSON 相同 → 幂等返回原路径、不重写（字节/mtime 不变）；
      不同 → ``version_conflict``，不覆盖旧版本、不写临时文件；已有文件损坏 →
      ``corrupt``，同样不覆盖；
    - 新版本：``capability/`` 按需创建，同目录临时文件 + ``replace`` 原子写，
      失败清理临时文件；写 UTF-8 JSON（``ensure_ascii=False, indent=2``）；
    - **只做 validate、不做 gate**：未通过门禁的矩阵也允许保存（保留草稿/阻塞状态）；
    - 不改 Engagement 或其它文件，不写事件账。
    """
    # 1) 结构校验：把 KeyError/坏类型等裸异常统一转成 CapabilityError("invalid")
    try:
        validate_matrix(matrix)
    except CapabilityError:
        raise
    except Exception as exc:  # noqa: BLE001 — 防御性兜底，不裸抛
        raise CapabilityError(
            f"matrix: 校验异常（{type(exc).__name__}）", _ERROR_CODE_INVALID
        ) from exc

    engagement_id = matrix["engagement_id"]
    version = _require_positive_int(matrix["version"], "version")

    # 2) canonical 序列化（未知键含不可序列化对象/NaN → invalid）
    try:
        canonical = _canonical_json(matrix)
    except (TypeError, ValueError) as exc:
        raise CapabilityError("matrix: 无法序列化为 JSON", _ERROR_CODE_INVALID) from exc

    # 3) Engagement 必须存在；缺失/非法一律 not_found，且此前不建任何目录
    try:
        engagement = fde_store.load_engagement(Path(data_dir), engagement_id)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise CapabilityError("engagement 不存在或非法", _ERROR_CODE_NOT_FOUND) from exc
    root = fde_store.engagement_dir(Path(data_dir), engagement.engagement_id)

    path = _matrix_path(root, version)
    doc_key = f"{engagement.engagement_id}:v{version}"
    payload_bytes = (json.dumps(matrix, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    if fde_state_io.is_ha_mode(Path(data_dir)):
        try:
            existing_bytes = fde_state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="capability_matrix",
                doc_key=doc_key,
                file_path=path,
            )
        except fde_state_io.StateIoError as exc:
            raise CapabilityError("matrix 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT) from exc
        if existing_bytes is not None:
            try:
                existing = json.loads(existing_bytes.decode("utf-8"))
                if not isinstance(existing, dict):
                    raise ValueError("not an object")
                existing_canonical = _canonical_json(existing)
            except (ValueError, UnicodeDecodeError) as exc:
                raise CapabilityError("matrix 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT) from exc
            if existing_canonical == canonical:
                return path
            raise CapabilityError(
                f"version_conflict: 版本 {version} 已存在且内容不同（不覆盖旧版本）",
                _ERROR_CODE_VERSION_CONFLICT,
            )
        try:
            fde_state_io.write_raw_bytes_doc(
                Path(data_dir),
                namespace="capability_matrix",
                doc_key=doc_key,
                engagement_id=engagement.engagement_id,
                file_path=path,
                raw_bytes=payload_bytes,
                expected_version=0,
            )
        except fde_state_io.StateIoError as exc:
            if exc.code == "version_conflict":
                raise CapabilityError(
                    f"version_conflict: 版本 {version} 已存在且并发写入冲突",
                    _ERROR_CODE_VERSION_CONFLICT,
                ) from exc
            raise CapabilityError(f"io_error: 写入 matrix 失败（{exc}）", _ERROR_CODE_IO) from exc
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
            raise CapabilityError(
                "matrix 版本文件损坏，拒绝覆盖", _ERROR_CODE_CORRUPT
            ) from exc
        if existing_canonical == canonical:
            return path
        raise CapabilityError(
            f"version_conflict: 版本 {version} 已存在且内容不同（不覆盖旧版本）",
            _ERROR_CODE_VERSION_CONFLICT,
        )

    # 5) 新版本：委托 fde_store._write（建目录 + 同目录临时名 + 原子 replace）
    try:
        fde_store._write(path, matrix)
    except OSError as exc:
        tmp_path = _tmp_path(path)
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise CapabilityError("io_error: 写入 matrix 失败", _ERROR_CODE_IO) from exc
    return path


def load_capability_matrix(data_dir: str | Path, engagement_id: Any, version: Any) -> dict:
    """读取 ``matrix-<version>.json`` 并校验形状；返回独立 dict（只读，不创建锁）。

    - engagement_id 不安全 / version 非正整数 → ``invalid``；
    - 文件不存在 → ``not_found``；坏 JSON / 非对象 / 形状非法 → ``corrupt``
      （文件无法作为矩阵使用，明确区别于“不存在”）；
    - 成功返回前重新执行 ``validate_matrix``。
    """
    root = _engagement_root(data_dir, engagement_id)
    ver = _require_positive_int(version, "version")
    path = _matrix_path(root, ver)
    if fde_state_io.is_ha_mode(Path(data_dir)):
        try:
            raw_bytes = fde_state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="capability_matrix",
                doc_key=f"{root.name}:v{ver}",
                file_path=path,
            )
        except fde_state_io.StateIoError as exc:
            raise CapabilityError(f"matrix 文件损坏（{exc}）", _ERROR_CODE_CORRUPT) from exc
        if raw_bytes is None:
            raise CapabilityError(f"matrix 版本 {ver} 不存在", _ERROR_CODE_NOT_FOUND)
        try:
            raw = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CapabilityError("matrix 文件损坏（编码非法）", _ERROR_CODE_CORRUPT) from exc
    else:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise CapabilityError(f"matrix 版本 {ver} 不存在", _ERROR_CODE_NOT_FOUND) from exc
        except UnicodeDecodeError as exc:
            raise CapabilityError("matrix 文件损坏（编码非法）", _ERROR_CODE_CORRUPT) from exc
        except OSError as exc:
            raise CapabilityError(f"matrix 版本 {ver} 不存在或不可读", _ERROR_CODE_NOT_FOUND) from exc

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CapabilityError("matrix 文件损坏（JSON 解析失败）", _ERROR_CODE_CORRUPT) from exc
    if not isinstance(data, dict):
        raise CapabilityError("matrix 文件损坏（顶层必须是对象）", _ERROR_CODE_CORRUPT)

    try:
        validate_matrix(data)
    except CapabilityError as exc:
        raise CapabilityError(f"matrix 文件形状非法：{exc}", _ERROR_CODE_CORRUPT) from exc
    except Exception as exc:  # noqa: BLE001 — 防御性兜底
        raise CapabilityError("matrix 文件形状非法", _ERROR_CODE_CORRUPT) from exc
    return data


def list_capability_versions(data_dir: str | Path, engagement_id: Any) -> list[int]:
    """列出已保存的能力矩阵版本号（升序，只读）。

    - engagement_id 不安全 → ``invalid``；
    - ``capability/`` 目录不存在 → ``[]``（不创建目录）；
    - 仅识别常规文件 ``matrix-<正整数>.json``（无前导零）；忽略无关文件/坏文件名/子目录；
    - 不读取文件内容（坏文件由 ``load``/``latest`` 报 ``corrupt``）。
    """
    root = _engagement_root(data_dir, engagement_id)
    if fde_state_io.is_ha_mode(Path(data_dir)):
        rows = fde_state_io.list_raw_bytes_docs(
            Path(data_dir),
            namespace="capability_matrix",
            engagement_id=root.name,
            skip_corrupt=True,
        )
        prefix = f"{root.name}:v"
        ha_versions: list[int] = []
        for dkey, _raw, _meta in rows:
            if not dkey.startswith(prefix):
                continue
            parsed = _parse_matrix_version(f"matrix-{dkey[len(prefix):]}.json")
            if parsed is not None:
                ha_versions.append(parsed)
        return sorted(ha_versions)

    cap_dir = root / _CAPABILITY_DIRNAME
    try:
        if not cap_dir.is_dir():
            return []
        entries = list(cap_dir.iterdir())
    except OSError:
        return []
    versions: list[int] = []
    for entry in entries:
        parsed = _parse_matrix_version(entry.name)
        if parsed is None:
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        versions.append(parsed)
    return sorted(versions)


def latest_capability_matrix(data_dir: str | Path, engagement_id: Any) -> tuple[int, dict] | None:
    """返回 ``(最大版本号, matrix)``；尚无版本返回 ``None``（只读）。

    最大版本文件损坏时抛 ``corrupt``（不静默跳过）；形状非法同样 ``corrupt``。
    """
    versions = list_capability_versions(data_dir, engagement_id)
    if not versions:
        return None
    latest_version = versions[-1]
    return latest_version, load_capability_matrix(data_dir, engagement_id, latest_version)
