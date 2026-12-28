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
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import tempfile
import threading
import unicodedata
import uuid
import zipfile
from pathlib import Path
from typing import Any, Iterator

if os.name == "nt":  # 跨进程锁：标准库实现（Windows msvcrt / 其它平台 fcntl），不引入新依赖
    import msvcrt
else:
    import fcntl

from . import state_io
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
    "export_template_pack",
    "import_template_pack",
    "TEMPLATE_PACK_SCHEMA",
    "STORE_SCHEMA",
    "store_root",
]

TEMPLATE_PACK_SCHEMA = "fde-template-pack-v1"
_PACK_MANIFEST = "pack-manifest.json"
_MAX_PACK_FILES = 512
_MAX_PACK_BYTES = 20 * 1024 * 1024
_SAFE_PACK_MEMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,160}$")
_SHA256_PACK_RE = re.compile(r"^[0-9a-f]{64}$")
# 与 security_primitives 保持一致的 NFKC 强 PII 与宿主机绝对路径拦截规则（有界量词防 ReDoS）
_PII_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}")
_PII_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_PII_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_PII_HOST_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|/(?:Users|home|etc|var|opt|root)/)", re.IGNORECASE)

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


def _read_existing_bytes(raw_bytes: bytes, rel: str) -> dict:
    """从精确原始字节校验既有版本；损坏（坏 UTF-8/坏 JSON/非对象/不合契约）→ corrupt。"""
    try:
        raw = raw_bytes.decode("utf-8")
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


def _read_existing(path: Path, rel: str) -> dict:
    """读取并校验既有版本文件；损坏（坏 JSON/非对象/不合契约）→ corrupt。"""
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise TemplateStoreError(f"{rel}: 文件不可读（{type(exc).__name__}）", ERR_IO) from exc
    return _read_existing_bytes(raw_bytes, rel)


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
    tid_tok = _token(template_id)
    ver_tok = _token(version)
    doc_key = f"{tid_tok}:{ver_tok}"
    rel = f"{tid_tok[:12]}/{ver_tok[:12]}.json"

    with _store_lock(store_root(Path(data_dir))):
        if state_io.is_ha_mode(Path(data_dir)):
            try:
                existing_bytes = state_io.read_raw_bytes_doc(
                    Path(data_dir),
                    namespace="template_catalog_entry",
                    doc_key=doc_key,
                    file_path=path,
                )
            except state_io.StateIoError as exc:
                raise TemplateStoreError(f"{rel}: 既有模板校验失败（{exc}）", ERR_CORRUPT) from exc
            if existing_bytes is not None:
                existing = _read_existing_bytes(existing_bytes, rel)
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
                try:
                    state_io.write_raw_bytes_doc(
                        Path(data_dir),
                        namespace="template_catalog_entry",
                        doc_key=doc_key,
                        engagement_id=state_io.GLOBAL_SCOPE_EID,
                        file_path=path,
                        raw_bytes=new_bytes,
                        expected_version=0,
                    )
                except state_io.StateIoError as exc:
                    if exc.code == "version_conflict":
                        raise TemplateStoreError(
                            f"模板 {template_id}@{version} 并发写入冲突（version_conflict，未覆盖不可变版本）",
                            ERR_VERSION_CONFLICT,
                        ) from exc
                    raise TemplateStoreError(f"{STORE_SCHEMA}: 写入失败（{exc}）", ERR_IO) from exc
                idempotent = False
        elif path.exists():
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
    tid_tok = _token(tid)
    ver_tok = _token(ver)
    rel = f"{tid_tok[:12]}/{ver_tok[:12]}.json"
    if state_io.is_ha_mode(Path(data_dir)):
        try:
            raw_bytes = state_io.read_raw_bytes_doc(
                Path(data_dir),
                namespace="template_catalog_entry",
                doc_key=f"{tid_tok}:{ver_tok}",
                file_path=path,
            )
        except state_io.StateIoError as exc:
            raise TemplateStoreError(f"{rel}: 存储校验失败（{exc}）", ERR_CORRUPT) from exc
        if raw_bytes is None:
            raise TemplateStoreError(f"模板 {tid}@{ver} 不存在（not_found）", ERR_NOT_FOUND)
        payload = _read_existing_bytes(raw_bytes, rel)
    else:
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
    if state_io.is_ha_mode(Path(data_dir)):
        try:
            raw_rows = state_io.list_raw_bytes_docs(
                Path(data_dir),
                namespace="template_catalog_entry",
                engagement_id=state_io.GLOBAL_SCOPE_EID,
                skip_corrupt=False,
            )
        except state_io.StateIoError as exc:
            raise TemplateStoreError(f"{STORE_SCHEMA}: 模板目录存储损坏（{exc}）", ERR_CORRUPT) from exc
        items: list[dict] = []
        for dkey, raw_bytes, _meta in raw_rows:
            rel = dkey[:25]
            payload = _read_existing_bytes(raw_bytes, rel)
            expected_key = f"{_token(payload['template_id'])}:{_token(payload['version'])}"
            if dkey != expected_key:
                raise TemplateStoreError(f"{rel}: 内容与存储键不匹配", ERR_CORRUPT)
            entry = _entry(payload, _template_path(Path(data_dir), payload["template_id"], payload["version"]))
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

    templates_root = _templates_root(Path(data_dir))
    if not templates_root.is_dir():
        return []

    items = []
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


# ================================================================ v1.9.0 框架无关知识资产包导入导出


def _now_pack_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_pack_slug(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(raw or "").strip()).strip("-")
    return (cleaned or "tpl")[:64]


def _anonymize_import_actor(raw_actor: str) -> str:
    """脱敏导入操作员标识（若为邮箱则仅保留哈希摘要，防再导出/再导入触发 PII 拦截）。"""
    clean = unicodedata.normalize("NFKC", str(raw_actor or "local-operator")).strip()
    if not clean:
        return "local-operator"
    if "@" in clean or _PII_EMAIL_RE.search(clean):
        digest = hashlib.sha256(clean.lower().encode("utf-8")).hexdigest()[:12]
        return f"op-{digest}"
    return _safe_pack_slug(clean)


def _check_pack_pii(obj: Any, path: str = "template") -> None:
    """NFKC 归一化递归拦截外部知识资产包键名与键值中的明显 PII（邮箱、+86/横杠/全角手机号、身份证、宿主机路径）。"""
    if isinstance(obj, str):
        norm = unicodedata.normalize("NFKC", obj)
        if (
            _PII_EMAIL_RE.search(norm)
            or _PII_PHONE_RE.search(norm)
            or _PII_IDCARD_RE.search(norm)
            or _PII_HOST_PATH_RE.search(norm)
        ):
            raise TemplateStoreError(f"{path}: 检测到疑似明文 PII 或宿主机路径，拒绝导入", ERR_INVALID)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                _check_pack_pii(k, f"{path}.<key>")
            _check_pack_pii(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _check_pack_pii(item, f"{path}[{idx}]")


def _render_template_markdown(payload: dict[str, Any]) -> str:
    """生成人类可读、Git 友好的 Markdown 知识资产审阅页（机器真相以同名 .json 为准，零第三方 YAML 依赖）。"""
    fb = payload.get("product_feedback") if isinstance(payload.get("product_feedback"), dict) else {}
    lims = payload.get("limitations") if isinstance(payload.get("limitations"), list) else []
    lines = [
        "---",
        f"template_id: {payload['template_id']}",
        f"version: {payload['version']}",
        f"level: {payload['level']}",
        f"owner: {payload['owner']}",
        "framework_binding: none",
        "---",
        "",
        f"# {payload['name']}",
        "",
        f"- **Template ID**: `{payload['template_id']}`",
        f"- **Version**: `{payload['version']}`",
        f"- **Level**: `{payload['level']}`",
        f"- **Measured At**: `{payload['measured_at']}`",
        f"- **Evaluation Ref**: `{payload['evaluation_ref']}`",
        "",
        "## Limitations",
    ]
    for item in lims:
        lines.append(f"- {item}")
    lines.extend(["", "## Product Feedback"])
    for key in ("knowledge_refs", "component_refs", "lesson_refs"):
        vals = fb.get(key) if isinstance(fb.get(key), list) else []
        lines.append(f"- **{key}**: {', '.join(str(v) for v in vals) if vals else '—'}")
    lines.append("")
    return "\n".join(lines)


def _compute_pack_sha(entries: list[dict[str, Any]]) -> str:
    ordered = sorted(entries, key=lambda x: str(x["path"]))
    blob = json.dumps(ordered, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def export_template_pack(
    data_dir: Path,
    out_zip: Path,
    *,
    template_id: str = "",
) -> dict[str, Any]:
    """将只读模板库导出为框架无关、气隙可迁移的知识资产包（JSON+JSONL 机器真相 + Markdown 审阅页 + SHA-256）。"""
    entries = list_templates(Path(data_dir))
    if template_id:
        entries = [e for e in entries if e["template_id"] == template_id]
    if not entries:
        raise TemplateStoreError("模板库中无可导出的模板版本（not_found）", ERR_NOT_FOUND)

    members: dict[str, bytes] = {}
    reuse_lines: list[str] = []
    exported_ids: list[str] = []

    for ent in entries:
        payload = get_template(Path(data_dir), ent["template_id"], ent["version"])
        slug = f"{_safe_pack_slug(payload['template_id'])}@{_safe_pack_slug(payload['version'])}"
        json_rel = f"templates/{slug}.json"
        md_rel = f"templates/{slug}.md"
        members[json_rel] = _canonical_bytes(payload)
        members[md_rel] = _render_template_markdown(payload).encode("utf-8")
        exported_ids.append(f"{payload['template_id']}@{payload['version']}")
        for ev in payload.get("reuse_evidence") or []:
            if isinstance(ev, dict):
                reuse_lines.append(
                    json.dumps(
                        {
                            "template_id": payload["template_id"],
                            "version": payload["version"],
                            "customer_ref": str(ev.get("customer_ref") or ""),
                            "success": bool(ev.get("success", False)),
                            "evidence_ref": str(ev.get("evidence_ref") or ""),
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )

    members["reuse-evidence.jsonl"] = ("\n".join(reuse_lines) + ("\n" if reuse_lines else "")).encode("utf-8")
    file_entries = [
        {
            "path": name,
            "sha256": hashlib.sha256(members[name]).hexdigest(),
            "bytes": len(members[name]),
        }
        for name in sorted(members)
    ]
    pack_sha = _compute_pack_sha(file_entries)
    exported_at = _now_pack_iso()
    manifest = {
        "schema_version": TEMPLATE_PACK_SCHEMA,
        "framework_binding": "none",
        "exported_at": exported_at,
        "template_count": len(entries),
        "templates": exported_ids,
        "file_count": len(file_entries),
        "files": file_entries,
        "pack_sha256": pack_sha,
    }
    manifest_bytes = _canonical_bytes(manifest)

    target = Path(out_zip)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(members):
                zf.writestr(name, members[name])
            zf.writestr(_PACK_MANIFEST, manifest_bytes)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "schema_version": TEMPLATE_PACK_SCHEMA,
        "framework_binding": "none",
        "exported_at": exported_at,
        "template_count": len(entries),
        "templates": exported_ids,
        "file_count": len(file_entries),
        "pack_sha256": pack_sha,
        "filename": target.name,
        "bytes": target.stat().st_size,
    }


def import_template_pack(
    data_dir: Path,
    zip_path: Path,
    *,
    imported_by: str = "fde@local",
) -> dict[str, Any]:
    """全量预校验并防伪造导入框架无关知识资产包（强制降级 level='pattern'，外部复用证据不计入本地晋升）。"""
    path = Path(zip_path)
    if not path.is_file():
        raise TemplateStoreError("模板资产包不存在（not_found）", ERR_NOT_FOUND)
    try:
        zf_ctx = zipfile.ZipFile(path, mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise TemplateStoreError("模板资产包不是合法 ZIP 文件", ERR_CORRUPT) from exc

    parsed_templates: list[dict[str, Any]] = []
    with zf_ctx as zf:
        infos = zf.infolist()
        if not infos or len(infos) > _MAX_PACK_FILES:
            raise TemplateStoreError("模板资产包成员数量越界", ERR_INVALID)
        total_header_bytes = 0
        seen: set[str] = set()
        for info in infos:
            name = info.filename
            if (
                not name
                or name.startswith(("/", "\\"))
                or "\\" in name
                or ".." in name.split("/")
                or not _SAFE_PACK_MEMBER_RE.match(name)
            ):
                raise TemplateStoreError(f"模板资产包成员路径非法：{name}", ERR_INVALID)
            if name in seen:
                raise TemplateStoreError(f"模板资产包存在重复成员：{name}", ERR_CORRUPT)
            seen.add(name)
            total_header_bytes += int(info.file_size)
            if total_header_bytes > _MAX_PACK_BYTES:
                raise TemplateStoreError("模板资产包解压体积超过安全上限", ERR_INVALID)

        if _PACK_MANIFEST not in seen:
            raise TemplateStoreError(f"模板资产包缺少 {_PACK_MANIFEST}", ERR_CORRUPT)

        # 按实际解压字节数流式限流读取，防伪造 ZIP 头 file_size 的压缩炸弹
        actual_total_bytes = 0

        def _read_bounded(member_name: str) -> bytes:
            nonlocal actual_total_bytes
            remaining = _MAX_PACK_BYTES - actual_total_bytes
            if remaining < 0:
                raise TemplateStoreError("模板资产包实际解压体积超过安全上限", ERR_INVALID)
            with zf.open(member_name, "r") as stream:
                chunk = stream.read(remaining + 1)
            if len(chunk) > remaining:
                raise TemplateStoreError("模板资产包实际解压体积超过安全上限", ERR_INVALID)
            actual_total_bytes += len(chunk)
            return chunk

        try:
            manifest = json.loads(_read_bounded(_PACK_MANIFEST).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, OSError) as exc:
            raise TemplateStoreError(f"{_PACK_MANIFEST} 解析失败", ERR_CORRUPT) from exc
        if not isinstance(manifest, dict) or manifest.get("schema_version") != TEMPLATE_PACK_SCHEMA:
            raise TemplateStoreError("模板资产包 schema_version 不受支持", ERR_CORRUPT)

        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise TemplateStoreError("manifest.files 必须是非空列表", ERR_CORRUPT)

        declared: set[str] = set()
        norm_entries: list[dict[str, Any]] = []
        for idx, ent in enumerate(files):
            if not isinstance(ent, dict):
                raise TemplateStoreError(f"manifest.files[{idx}] 非法", ERR_CORRUPT)
            rel = str(ent.get("path") or "")
            sha = str(ent.get("sha256") or "")
            sz = ent.get("bytes")
            if rel in declared or rel == _PACK_MANIFEST or not _SHA256_PACK_RE.match(sha) or not isinstance(sz, int):
                raise TemplateStoreError(f"manifest.files[{idx}] 路径/哈希非法", ERR_CORRUPT)
            declared.add(rel)
            norm_entries.append({"path": rel, "sha256": sha, "bytes": sz})

        if (seen - {_PACK_MANIFEST}) != declared:
            raise TemplateStoreError("模板资产包实际成员与清单不一致", ERR_CORRUPT)
        pack_sha = _compute_pack_sha(norm_entries)
        if str(manifest.get("pack_sha256") or "") != pack_sha:
            raise TemplateStoreError("模板资产包 pack_sha256 校验失败", ERR_CORRUPT)

        pack_exported_at = str(manifest.get("exported_at") or "")[:40]
        actor_ref = _anonymize_import_actor(imported_by)

        # 第一阶段：全量内存哈希核验 + 先剥离外部 reuse_evidence 与降级 pattern + NFKC 强 PII/路径扫描 + 契约预检
        for ent in norm_entries:
            raw = _read_bounded(ent["path"])
            if len(raw) != ent["bytes"] or hashlib.sha256(raw).hexdigest() != ent["sha256"]:
                raise TemplateStoreError(f"成员 {ent['path']} 字节哈希不匹配", ERR_CORRUPT)
            if ent["path"].startswith("templates/") and ent["path"].endswith(".json"):
                try:
                    obj = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise TemplateStoreError(f"{ent['path']} JSON 非法", ERR_CORRUPT) from exc
                if not isinstance(obj, dict):
                    raise TemplateStoreError(f"{ent['path']} 顶层必须是对象", ERR_INVALID)
                # P0-6 防伪造升格：先强制降级为 pattern 并清空外部复用证据（避免正常导出包的 verified_by 邮箱误杀），再扫最终落盘对象
                claimed_level = str(obj.get("level") or "pattern")
                ext_reuse_cnt = len(obj.get("reuse_evidence") or []) if isinstance(obj.get("reuse_evidence"), list) else 0
                sanitized = dict(obj)
                sanitized["level"] = "pattern"
                sanitized["reuse_evidence"] = []
                # 使用包内确定性 exported_at 与脱敏 actor_ref，保证同包重复导入可正确命中幂等 already_present
                sanitized["imported_provenance"] = {
                    "source_pack_sha256": pack_sha,
                    "claimed_level": claimed_level,
                    "downgraded_to_pattern": claimed_level != "pattern",
                    "external_reuse_count_excluded": ext_reuse_cnt,
                    "imported_by_ref": actor_ref,
                    "source_exported_at": pack_exported_at,
                }
                _check_pack_pii(sanitized, ent["path"])
                check_template(sanitized)
                parsed_templates.append(sanitized)

    if not parsed_templates:
        raise TemplateStoreError("模板资产包不含任何可导入模板 JSON", ERR_INVALID)

    # 第二阶段：在单把目录锁内先全量预检冲突（包内重复 + 本地/HA 已有版本），全过后再原子落盘并在异常时回滚本次新建项
    root = store_root(Path(data_dir))
    ha_active = state_io.is_ha_mode(Path(data_dir))
    imported_results: list[dict[str, Any]] = []
    with _store_lock(root):
        planned: list[tuple[dict[str, Any], Path, str, bytes, bool]] = []
        seen_in_pack: dict[tuple[str, str], bytes] = {}
        for tpl in parsed_templates:
            tid = tpl["template_id"]
            ver = tpl["version"]
            new_bytes = _canonical_bytes(tpl)
            key = (tid, ver)
            if key in seen_in_pack:
                if seen_in_pack[key] != new_bytes:
                    raise TemplateStoreError(
                        f"模板资产包内存在冲突的重复版本：{tid}@{ver}",
                        ERR_VERSION_CONFLICT,
                    )
                continue
            seen_in_pack[key] = new_bytes

            dest = _template_path(Path(data_dir), tid, ver)
            doc_key = f"{_token(tid)}:{_token(ver)}"
            rel = f"{_token(tid)[:12]}/{_token(ver)[:12]}.json"
            if ha_active:
                try:
                    existing_bytes = state_io.read_raw_bytes_doc(
                        Path(data_dir),
                        namespace="template_catalog_entry",
                        doc_key=doc_key,
                        file_path=dest,
                    )
                except state_io.StateIoError as exc:
                    raise TemplateStoreError(f"{rel}: 既有模板校验失败（{exc}）", ERR_CORRUPT) from exc
                if existing_bytes is not None:
                    existing = _read_existing_bytes(existing_bytes, rel)
                    if existing.get("template_id") != tid or existing.get("version") != ver:
                        raise TemplateStoreError(f"{rel}: 内容与路径不匹配", ERR_CORRUPT)
                    if _canonical_bytes(existing) == new_bytes:
                        planned.append((tpl, dest, doc_key, new_bytes, True))
                    else:
                        raise TemplateStoreError(
                            f"模板 {tid}@{ver} 已存在且内容不同（version_conflict，整包拒绝未落盘）",
                            ERR_VERSION_CONFLICT,
                        )
                else:
                    planned.append((tpl, dest, doc_key, new_bytes, False))
            elif dest.exists():
                existing = _read_existing(dest, rel)
                if existing.get("template_id") != tid or existing.get("version") != ver:
                    raise TemplateStoreError(f"{rel}: 内容与路径不匹配", ERR_CORRUPT)
                if _canonical_bytes(existing) == new_bytes:
                    planned.append((tpl, dest, doc_key, new_bytes, True))
                else:
                    raise TemplateStoreError(
                        f"模板 {tid}@{ver} 已存在且内容不同（version_conflict，整包拒绝未落盘）",
                        ERR_VERSION_CONFLICT,
                    )
            else:
                planned.append((tpl, dest, doc_key, new_bytes, False))

        created_paths: list[Path] = []
        created_doc_keys: list[tuple[str, Path]] = []
        try:
            for tpl, dest, doc_key, new_bytes, already_exists in planned:
                if not already_exists:
                    if ha_active:
                        try:
                            state_io.write_raw_bytes_doc(
                                Path(data_dir),
                                namespace="template_catalog_entry",
                                doc_key=doc_key,
                                engagement_id=state_io.GLOBAL_SCOPE_EID,
                                file_path=dest,
                                raw_bytes=new_bytes,
                                expected_version=0,
                            )
                        except state_io.StateIoError as exc:
                            if exc.code == "version_conflict":
                                raise TemplateStoreError(
                                    f"模板 {tpl['template_id']}@{tpl['version']} 并发导入冲突（version_conflict，已回滚）",
                                    ERR_VERSION_CONFLICT,
                                ) from exc
                            raise TemplateStoreError(f"HA 写入模板失败：{exc}", ERR_IO) from exc
                        created_doc_keys.append((doc_key, dest))
                    else:
                        _atomic_write(dest, new_bytes)
                        created_paths.append(dest)
                imported_results.append(
                    {
                        "template_id": tpl["template_id"],
                        "version": tpl["version"],
                        "level": tpl["level"],
                        "downgraded_from": tpl["imported_provenance"]["claimed_level"],
                        "external_reuse_excluded": tpl["imported_provenance"]["external_reuse_count_excluded"],
                        "already_present": already_exists,
                    }
                )
        except Exception:
            for dk, p in created_doc_keys:
                try:
                    state_io.delete_json_doc(
                        Path(data_dir),
                        namespace="template_catalog_entry",
                        doc_key=dk,
                        file_path=p,
                    )
                except state_io.StateIoError:
                    pass
            for p in created_paths:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    return {
        "schema_version": TEMPLATE_PACK_SCHEMA,
        "pack_sha256": pack_sha,
        "imported_count": len(imported_results),
        "templates": imported_results,
    }
