"""Template Catalog 版本化文件存储（TASK-116，纯标准库）。

把纯契约 ``v2/fde/template_catalog.py`` 落成可用的**不可变版本文件存储**：

- 存储根：``<data_dir>/fde/template-catalog/``（全局模板目录，无需 engagement_id）；
- 布局：``<root>/templates/<sha256(template_id)>/<sha256(version)>.json``
  （路径段只由 sha256 十六进制组成，任何 template_id / version 字符串都不会穿越目录）；
- 文件内容：输入合法 JSON 的稳定序列化（``sort_keys=True``、``ensure_ascii=False``、
  ``indent=2``、末尾换行）；**原样保存输入字段**（含顶层未知键），不增删字段、不改 level；
- 不可变版本：同版本同内容幂等（不重写，mtime 不变）；同版本不同内容
  ``version_conflict``；已有文件损坏 ``corrupt``；**绝不覆盖既有文件**；
- 原子写：同目录临时文件 + ``os.replace``；
- 并发：模块级可重入 ``threading.RLock`` + 跨进程文件锁 ``<root>/.template-catalog.lock``
  （Windows ``msvcrt`` / 其它平台 ``fcntl``，与 ``v2/fde/events.py`` 同一写法）；
- 读路径（``get_template`` / ``list_templates``）不创建目录、不写文件、不修复损坏文件；
- 不自动认证 / 不改 level / 不写事件账；``eligible`` 只是 ``evaluate_template`` 的只读结果。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterator

if os.name == "nt":  # 跨进程锁：标准库实现（Windows msvcrt / 其它平台 fcntl），不引入新依赖
    import msvcrt
else:
    import fcntl

from .template_catalog import (
    TemplateCatalogError,
    evaluate_template,
    validate_template,
)

__all__ = [
    "TemplateStoreError",
    "check_template",
    "save_template",
    "get_template",
    "list_templates",
    "STORE_SCHEMA",
    "store_root",
]

#: 存储根相对 data_dir 的固定子路径
STORE_SCHEMA = "fde/template-catalog"
_TEMPLATES_DIRNAME = "templates"
_LOCK_FILENAME = ".template-catalog.lock"
_TMP_PREFIX = ".tmp-"

#: 错误码
ERR_INVALID = "invalid"
ERR_NOT_FOUND = "not_found"
ERR_VERSION_CONFLICT = "version_conflict"
ERR_CORRUPT = "corrupt"
ERR_IO = "io_error"


class TemplateStoreError(Exception):
    """Template Catalog 存储错误。

    - ``code`` ∈ ``invalid`` / ``not_found`` / ``version_conflict`` / ``corrupt`` / ``io_error``；
    - 消息只含错误码、字段路径、安全相对路径；**不回显模板正文或敏感数据**。
    """

    def __init__(self, message: str = "error", code: str = ERR_INVALID) -> None:
        super().__init__(message)
        self.code = code


# ================================================================ 路径与序列化

def store_root(data_dir: Path) -> Path:
    """存储根：``<data_dir>/fde/template-catalog``（不创建目录）。"""
    return Path(data_dir) / "fde" / "template-catalog"


def _templates_root(data_dir: Path) -> Path:
    return store_root(data_dir) / _TEMPLATES_DIRNAME


def _require_id_str(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TemplateStoreError(f"{path}: 必须是非空字符串", ERR_INVALID)
    return value


def _token(value: str) -> str:
    """把任意字符串映射为安全文件名段：UTF-8 字节的 sha256 十六进制（64 位）。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _template_path(data_dir: Path, template_id: str, version: str) -> Path:
    """版本文件路径（只由十六进制哈希组成，不可能路径穿越）。"""
    return _templates_root(data_dir) / _token(template_id) / f"{_token(version)}.json"


def _canonical_bytes(payload: dict) -> bytes:
    """稳定规范化 JSON 字节：sort_keys + ensure_ascii=False + indent=2 + 末尾换行。"""
    try:
        text = json.dumps(
            payload, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        # 只报类型原因，不回显正文
        raise TemplateStoreError(f"template: 无法序列化为 JSON（{type(exc).__name__}）",
                                 ERR_INVALID) from exc
    return (text + "\n").encode("utf-8")


def _reject_constant(name: str) -> Any:
    raise ValueError(f"不支持的 JSON 常量：{name}")


def _loads_strict(text: str) -> Any:
    """严格 JSON 解析：拒绝 NaN / Infinity 等非标准常量。"""
    return json.loads(text, parse_constant=_reject_constant)


def _read_existing(path: Path, rel: str) -> dict:
    """读取并校验既有版本文件；损坏（坏 JSON/非对象/不合契约）→ corrupt。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise TemplateStoreError(f"{rel}: 文件不可读（{type(exc).__name__}）", ERR_IO) from exc
    except UnicodeDecodeError as exc:
        raise TemplateStoreError(f"{rel}: 不是合法 UTF-8", ERR_CORRUPT) from exc
    try:
        payload = _loads_strict(raw)
    except ValueError as exc:
        raise TemplateStoreError(f"{rel}: 不是合法 JSON", ERR_CORRUPT) from exc
    if not isinstance(payload, dict):
        raise TemplateStoreError(f"{rel}: 顶层必须是 JSON 对象", ERR_CORRUPT)
    try:
        validate_template(payload)
    except TemplateCatalogError as exc:
        raise TemplateStoreError(f"{rel}: 不符合模板契约（{exc}）", ERR_CORRUPT) from exc
    return payload


def _report(payload: dict) -> dict:
    """只读评估（validate 已通过时不会抛错）。"""
    try:
        return evaluate_template(payload)
    except TemplateCatalogError as exc:  # pragma: no cover - 防御：理论不可达
        raise TemplateStoreError(str(exc), ERR_INVALID) from exc


# ================================================================ 锁（线程 + 跨进程）

_LOCK = threading.RLock()
_PROCESS_LOCKS: dict[str, list[int]] = {}


def _os_lock(fd: int) -> None:
    """阻塞获取 fd 第 0 字节排它锁（Windows LK_LOCK 超时抛 OSError，循环重试）。"""
    if os.name == "nt":
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError:
                continue  # 另一进程仍持锁：继续等待（持锁进程退出时 OS 自动释放）
    fcntl.flock(fd, fcntl.LOCK_EX)


def _os_unlock(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _store_lock(root: Path) -> Iterator[None]:
    """跨进程互斥：先取进程内 _LOCK，再取 ``<root>/.template-catalog.lock`` 文件锁。"""
    lock_path = root / _LOCK_FILENAME
    key = os.path.normcase(os.path.abspath(lock_path))
    with _LOCK:
        held = _PROCESS_LOCKS.get(key)
        if held is not None:  # 同线程重入：只加深度
            held[0] += 1
            try:
                yield
            finally:
                held[0] -= 1
            return
        try:
            root.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise TemplateStoreError(
                f"{STORE_SCHEMA}: 无法创建存储根或锁文件（{type(exc).__name__}）", ERR_IO
            ) from exc
        try:
            _os_lock(fd)
            _PROCESS_LOCKS[key] = [1, fd]
            try:
                yield
            finally:
                _PROCESS_LOCKS.pop(key, None)
                _os_unlock(fd)
        finally:
            os.close(fd)


# ================================================================ 公共 API

def check_template(data: Any) -> dict:
    """只读校验 + 评估：返回 evaluate_template 报告；非法抛 ``TemplateStoreError(invalid)``。

    纯内存、不写盘；供 CLI ``check`` 与 TASK-117 复用。
    """
    try:
        validate_template(data)
        return evaluate_template(data)
    except TemplateCatalogError as exc:
        raise TemplateStoreError(str(exc), ERR_INVALID) from exc


def _atomic_write(path: Path, content: bytes) -> None:
    """同目录临时文件 + ``os.replace`` 原子落盘；失败清理临时文件。"""
    parent = path.parent
    tmp_path: str | None = None
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=_TMP_PREFIX, suffix=".part", dir=str(parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            # fdopen 失败或写入失败：交由外层清理临时文件
            raise
        os.replace(tmp_path, str(path))
        tmp_path = None
    except OSError as exc:
        raise TemplateStoreError(
            f"{STORE_SCHEMA}: 写入失败（{type(exc).__name__}）", ERR_IO
        ) from exc
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def save_template(data_dir: Path, data: dict) -> dict:
    """校验并保存一个模板版本（不可变、幂等、冲突不覆盖）。

    - 非法输入 → ``TemplateStoreError("invalid")``；
    - 同版本同内容（规范化 JSON 逻辑一致）→ 幂等：不重写（mtime 不变），``idempotent=True``；
    - 同版本不同内容 → ``version_conflict``，既有文件不变；
    - 既有文件损坏（坏 JSON / 非对象 / 不符合契约 / 内容与路径哈希不符）→ ``corrupt``，不覆盖；
    - 返回 ``{"template_id", "version", "path", "idempotent", ...evaluate_template 报告字段}``。
      不修改输入、不改 level。
    """
    report = check_template(data)
    template_id = data["template_id"]
    version = data["version"]
    path = _template_path(Path(data_dir), template_id, version)
    new_bytes = _canonical_bytes(data)
    rel = f"{_token(template_id)[:12]}/{_token(version)[:12]}.json"

    with _store_lock(store_root(Path(data_dir))):
        if path.exists():
            existing = _read_existing(path, rel)
            # 既有文件内容必须与路径哈希对应（防止手放错位文件）
            if existing.get("template_id") != template_id or existing.get("version") != version:
                raise TemplateStoreError(f"{rel}: 内容与路径不匹配", ERR_CORRUPT)
            if _canonical_bytes(existing) == new_bytes:
                idempotent = True
            else:
                raise TemplateStoreError(
                    f"模板 {template_id}@{version} 已存在且内容不同（version_conflict，未覆盖）",
                    ERR_VERSION_CONFLICT,
                )
        else:
            _atomic_write(path, new_bytes)
            idempotent = False

    return {
        "template_id": template_id,
        "version": version,
        "path": str(path),
        "idempotent": idempotent,
        **report,
    }


def get_template(data_dir: Path, template_id: str, version: str) -> dict:
    """读取一个已保存模板版本（返回保存的原始 JSON 对象；只读，不创建目录）。

    - 参数非法（非字符串/空）→ ``invalid``；不存在 → ``not_found``；
    - 文件损坏或内容与请求的 template_id/version 不匹配 → ``corrupt``（不修复不覆盖）。
    """
    tid = _require_id_str(template_id, "template_id")
    ver = _require_id_str(version, "version")
    path = _template_path(Path(data_dir), tid, ver)
    rel = f"{_token(tid)[:12]}/{_token(ver)[:12]}.json"
    if not path.exists():
        raise TemplateStoreError(f"模板 {tid}@{ver} 不存在（not_found）", ERR_NOT_FOUND)
    payload = _read_existing(path, rel)
    if payload.get("template_id") != tid or payload.get("version") != ver:
        raise TemplateStoreError(f"{rel}: 内容与请求的 template_id/version 不匹配", ERR_CORRUPT)
    return payload


def _entry(payload: dict, path: Path) -> dict:
    report = _report(payload)
    return {
        "template_id": payload["template_id"],
        "name": payload["name"],
        "level": payload["level"],
        "owner": payload["owner"],
        "version": payload["version"],
        "measured_at": payload["measured_at"],
        "eligible": report["eligible"],
        "blocked_reasons": report["blocked_reasons"],
        "successful_reuses": report["successful_reuses"],
        "distinct_customers": report["distinct_customers"],
        "required_successful_reuses": report["required_successful_reuses"],
        "required_distinct_customers": report["required_distinct_customers"],
        "feedback_ref_count": report["feedback_ref_count"],
        "path": str(path),
    }


def list_templates(
    data_dir: Path,
    *,
    level: str = "",
    owner: str = "",
    customer: str = "",
    eligible_only: bool = False,
) -> list[dict]:
    """枚举有效模板版本（只读；不创建目录；缺失存储根 → 空列表）。

    - 过滤：``level`` / ``owner`` 精确匹配；``customer`` 匹配成功复用证据
      （``success is True``）的 ``customer_ref``；``eligible_only`` 只留 eligible；
    - 排序：``(template_id, version)`` 稳定升序；
    - 遇到损坏/不合法文件：**抛 ``TemplateStoreError("corrupt")``**（含安全相对路径），
      不静默跳过、不修改文件；
    - 每条至少含 ``template_id, name, level, owner, version, measured_at, eligible,
      blocked_reasons, successful_reuses, distinct_customers, path`` 等字段。
    """
    templates_root = _templates_root(Path(data_dir))
    if not templates_root.is_dir():
        return []

    items: list[dict] = []
    try:
        id_dirs = sorted(p for p in templates_root.iterdir() if p.is_dir())
    except OSError as exc:
        raise TemplateStoreError(
            f"{STORE_SCHEMA}: 无法读取目录（{type(exc).__name__}）", ERR_IO
        ) from exc
    for id_dir in id_dirs:
        try:
            files = sorted(p for p in id_dir.iterdir() if p.is_file() and p.suffix == ".json")
        except OSError as exc:
            raise TemplateStoreError(
                f"{STORE_SCHEMA}: 无法读取目录（{type(exc).__name__}）", ERR_IO
            ) from exc
        for path in files:
            rel = f"{id_dir.name[:12]}/{path.name[:12]}"
            payload = _read_existing(path, rel)
            expected = _template_path(Path(data_dir), payload["template_id"], payload["version"])
            if (os.path.normcase(os.path.abspath(str(expected)))
                    != os.path.normcase(os.path.abspath(str(path)))):
                raise TemplateStoreError(f"{rel}: 内容与文件路径不匹配", ERR_CORRUPT)
            entry = _entry(payload, path)
            if level and entry["level"] != level:
                continue
            if owner and entry["owner"] != owner:
                continue
            if customer and customer not in entry["distinct_customers"]:
                continue
            if eligible_only and not entry["eligible"]:
                continue
            items.append(entry)

    items.sort(key=lambda e: (e["template_id"], e["version"]))
    return items
