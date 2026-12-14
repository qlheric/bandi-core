"""Client Portal 客户上传隔离区（TASK-066）：白名单 / 限额 / 随机存储名 / 扫描状态 / 未 clean 不可读。

使用说明：
    def my_scanner(blob_path: Path) -> str | UploadScanResult:
        ...                                   # 例如调 ClamAV；返回 "clean" / "rejected" / UploadScanResult
    up = receive_upload(data_dir, engagement_id="e1", uploader_email="rev@c.com",
                        filename="需求.pdf", content=raw_bytes, content_type="application/pdf",
                        scanner=my_scanner)
    if up.status == "clean":
        data = read_upload_bytes(data_dir, "e1", up.upload_id)   # 只有 clean 才能读出字节

状态机：
    received ──scanner is None──▶ failed（scanner_detail="scanner_unavailable"，fail-closed）
    received ──▶ scanning ──scanner→"clean"──────▶ clean（唯一可读状态）
                          ──scanner→"rejected"───▶ rejected
                          ──scanner 抛异常/未知值─▶ failed

存储（不按原始文件名/扩展名落盘，字节在 webroot 之外）：
    元数据：<data_dir>/fde/engagements/<id>/portal/uploads/<upload_id>.json
    字节  ：<data_dir>/fde/portal/uploads/<upload_id>.bin

安全要点：
- 扩展名白名单（小写），压缩包 / 可执行 / 宏格式 / SVG 一律不在白名单 → type_not_allowed。
- OOXML（docx/xlsx/pptx）只在内存里读 zip 目录（不解压到磁盘、不执行），含 vbaProject.bin → macro_not_allowed。
- 其它类型若文件头像可执行 / 压缩包（MZ / ELF / #! / PK）→ invalid_content；pdf/png/jpg 额外做魔数校验。
- 审计只记元数据（大小、扩展名、sha256、清洗后文件名），绝不写入文件字节。
"""

from __future__ import annotations

import hashlib
import io
import os
import secrets
import unicodedata
import uuid
import zipfile
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _now, append_audit
from .models import PortalError

# ---------------------------------------------------------------- 常量

ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {".pdf", ".png", ".jpg", ".jpeg", ".docx", ".xlsx", ".csv", ".txt", ".pptx"}
)
OOXML_EXTENSIONS: frozenset[str] = frozenset({".docx", ".xlsx", ".pptx"})
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_FILENAME_LEN = 200
# OOXML 解压后总大小上限（只读 zip 目录里的声明值做判断，防 zip 炸弹；不真正解压）
MAX_OOXML_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_SCANNER_DETAIL_LEN = 200
MAX_CONTENT_TYPE_LEN = 100

STATUSES: tuple[str, ...] = ("received", "scanning", "clean", "rejected", "failed")
SCANNER_UNAVAILABLE = "scanner_unavailable"
OBJECT_TYPE = "upload"
UPLOADER_ROLE = "client"

# 明显可执行 / 压缩包的文件头（非 OOXML 类型出现即拒绝）
_EXEC_MAGICS: tuple[bytes, ...] = (b"MZ", b"\x7fELF", b"#!", b"PK")
# 部分类型的正向魔数校验
_TYPE_MAGICS: dict[str, tuple[bytes, ...]] = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
}
# Windows 文件名非法字符：仅用于展示名清洗（展示名永远不参与路径拼接）
_DISPLAY_UNSAFE = set('<>:"|?*')


class UploadError(PortalError):
    """上传错误码：invalid / type_not_allowed / macro_not_allowed / too_large / empty /
    invalid_content / not_found / not_clean / corrupt。"""


@dataclass(frozen=True)
class UploadScanResult:
    """扫描器可返回字符串或本对象；最终统一成 status "clean" | "rejected"（其它值按 failed 处理）。"""

    status: str
    detail: str = ""


@dataclass(frozen=True)
class PortalUpload:
    upload_id: str
    engagement_id: str
    uploaded_by_email: str
    original_filename: str          # 清洗后的展示名，绝不用于路径
    stored_name: str                # 恒为 upload_id + ".bin"
    byte_size: int
    extension: str
    content_type: str
    status: str
    scanner_detail: str
    sha256: str
    created_at: str
    updated_at: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PortalUpload":
        names = {f.name for f in fields(cls)}
        picked = {k: v for k, v in data.items() if k in names}   # 忽略多余键（向前兼容）
        return cls(**picked)


# ---------------------------------------------------------------- 路径

def uploads_meta_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "uploads"


def uploads_blob_dir(data_dir: Path) -> Path:
    return store.portal_root(data_dir) / "uploads"


def _meta_path(data_dir: Path, engagement_id: str, upload_id: str) -> Path:
    return uploads_meta_dir(data_dir, engagement_id) / f"{upload_id}.json"


def _blob_path(data_dir: Path, upload_id: str) -> Path:
    return uploads_blob_dir(data_dir) / f"{upload_id}.bin"


def _new_upload_id() -> str:
    """up_ + 128-bit 随机十六进制。"""
    return f"up_{secrets.token_hex(16)}"


def _check_engagement(engagement_id: str) -> str:
    eid = str(engagement_id or "").strip()
    if not store.is_safe_id(eid):
        raise UploadError("invalid", "engagement_id 非法")
    return eid


def _clean_email(email: str) -> str:
    value = str(email or "").strip().lower()
    if not value or "@" not in value:
        raise UploadError("invalid", "uploader_email 不能为空")
    return value


def _write_bytes_atomic(path: Path, content: bytes) -> None:
    """原子写字节：同目录临时文件 + os.replace。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _save(data_dir: Path, up: PortalUpload) -> None:
    store._write_json(_meta_path(data_dir, up.engagement_id, up.upload_id), up.as_dict())


# ---------------------------------------------------------------- 文件名 / 内容校验

def validate_filename(filename: str) -> tuple[str, str]:
    """返回 (safe_basename, lower_ext)。

    - 只取最后一段（同时按 / 与 \\ 切分），去掉控制字符、Windows 非法字符、首尾空白与结尾的点；
    - 清洗后为空 / "." / ".." / 超过 200 字符 → UploadError("invalid")；
    - 无扩展名时 lower_ext 为 ""（由调用方按 type_not_allowed 处理）。
    """
    raw = str(filename or "")
    last = raw.replace("\\", "/").split("/")[-1]
    chars: list[str] = []
    for ch in last:
        if unicodedata.category(ch) in ("Cc", "Cf"):   # 控制字符 / 格式字符（含 RTL 覆盖符）直接丢弃
            continue
        chars.append("_" if ch in _DISPLAY_UNSAFE else ch)
    safe = "".join(chars).strip().rstrip(". ").strip()
    if not safe or safe in (".", ".."):
        raise UploadError("invalid", "文件名为空或非法")
    if len(safe) > MAX_FILENAME_LEN:
        raise UploadError("invalid", f"文件名超过 {MAX_FILENAME_LEN} 字符")
    _stem, ext = os.path.splitext(safe)
    return safe, ext.lower()


def _check_ooxml(content: bytes) -> None:
    """只在内存读取 zip 目录：非法 zip / 缺 [Content_Types].xml / 疑似炸弹 → invalid_content；含宏 → macro_not_allowed。"""
    if not content.startswith(b"PK"):
        raise UploadError("invalid_content", "OOXML 文件不是 zip 结构")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError, EOFError) as exc:
        raise UploadError("invalid_content", "OOXML 文件损坏") from exc
    names_lower = [info.filename.replace("\\", "/").lower() for info in infos]
    if any(name.rsplit("/", 1)[-1] == "vbaproject.bin" for name in names_lower):
        raise UploadError("macro_not_allowed", "文档包含宏（vbaProject.bin）")
    if "[content_types].xml" not in names_lower:
        raise UploadError("invalid_content", "OOXML 缺少 [Content_Types].xml")
    if sum(max(info.file_size, 0) for info in infos) > MAX_OOXML_UNCOMPRESSED_BYTES:
        raise UploadError("invalid_content", "OOXML 解压后体积异常")


def _check_content(content: bytes, ext: str) -> None:
    if ext in OOXML_EXTENSIONS:
        _check_ooxml(content)
        return
    if any(content.startswith(magic) for magic in _EXEC_MAGICS):
        raise UploadError("invalid_content", "文件头像可执行文件或压缩包")
    if ext == ".pdf" and b"%PDF-" not in content[:1024]:
        raise UploadError("invalid_content", "不是有效的 PDF")
    magics = _TYPE_MAGICS.get(ext)
    if magics and not any(content.startswith(m) for m in magics):
        raise UploadError("invalid_content", f"文件内容与扩展名 {ext} 不符")


# ---------------------------------------------------------------- 扫描结果归一

def _normalize_scan(result: Any) -> tuple[str, str]:
    """把扫描器返回值归一为 (status, detail)：clean / rejected；其它一律 failed（fail-closed）。"""
    if isinstance(result, UploadScanResult):
        status, detail = str(result.status or "").strip().lower(), str(result.detail or "")
    elif isinstance(result, str):
        status, detail = result.strip().lower(), ""
    else:
        return "failed", "scanner_unknown_result"
    if status in ("clean", "rejected"):
        return status, detail[:MAX_SCANNER_DETAIL_LEN]
    return "failed", "scanner_unknown_result"


def _audit(data_dir: Path, *, action: str, up: PortalUpload, result: str, detail: dict, ts: datetime) -> None:
    append_audit(
        data_dir, action=action, engagement_id=up.engagement_id,
        actor_email=up.uploaded_by_email, actor_role=UPLOADER_ROLE,
        object_type=OBJECT_TYPE, object_id=up.upload_id, result=result,
        detail=detail, now=ts,
    )


# ---------------------------------------------------------------- 接收

def receive_upload(
    data_dir: Path,
    *,
    engagement_id: str,
    uploader_email: str,
    filename: str,
    content: bytes,
    content_type: str = "",
    scanner: Callable[[Path], "str | UploadScanResult"] | None = None,
    now: datetime | None = None,
) -> PortalUpload:
    """校验 → 落隔离区（随机 .bin）→ 扫描 → 返回最终元数据。只有 clean 才能被 read_upload_bytes 读出。"""
    ts = _now(now)
    email = _clean_email(uploader_email)
    eid = _check_engagement(engagement_id)
    safe_name, ext = validate_filename(filename)
    if ext not in ALLOWED_EXTENSIONS:
        raise UploadError("type_not_allowed", f"不允许的文件类型：{ext or '(无扩展名)'}")
    if not isinstance(content, (bytes, bytearray, memoryview)):
        raise UploadError("invalid", "content 必须是 bytes")
    content = bytes(content)
    if not content:
        raise UploadError("empty", "文件为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise UploadError("too_large", f"文件超过 {MAX_UPLOAD_BYTES} 字节上限")
    _check_content(content, ext)

    digest = hashlib.sha256(content).hexdigest()
    ctype = str(content_type or "").strip()[:MAX_CONTENT_TYPE_LEN]

    # 1) 落盘 + received（持锁，保证 id 不碰撞、元数据原子）
    with store.LOCK:
        upload_id = _new_upload_id()
        while _meta_path(data_dir, eid, upload_id).exists() or _blob_path(data_dir, upload_id).exists():
            upload_id = _new_upload_id()
        stamp = _iso(ts)
        blob = _blob_path(data_dir, upload_id)
        _write_bytes_atomic(blob, content)
        up = PortalUpload(
            upload_id=upload_id, engagement_id=eid, uploaded_by_email=email,
            original_filename=safe_name, stored_name=f"{upload_id}.bin", byte_size=len(content),
            extension=ext, content_type=ctype, status="received", scanner_detail="",
            sha256=digest, created_at=stamp, updated_at=stamp,
        )
        _save(data_dir, up)
        _audit(data_dir, action="upload_received", up=up, result="received",
               detail={"original_filename": safe_name, "extension": ext,
                       "byte_size": len(content), "sha256": digest}, ts=ts)

        # 2a) 无扫描器：fail-closed
        if scanner is None:
            up = replace(up, status="failed", scanner_detail=SCANNER_UNAVAILABLE)
            _save(data_dir, up)
            _audit(data_dir, action="upload_scan_failed", up=up, result="failed",
                   detail={"scanner_detail": SCANNER_UNAVAILABLE}, ts=ts)
            return up

        up = replace(up, status="scanning")
        _save(data_dir, up)

    # 2b) 扫描（不持锁，扫描器可能较慢）；异常一律 failed，不把异常消息写进元数据/审计
    try:
        status, detail = _normalize_scan(scanner(blob))
    except Exception as exc:   # noqa: BLE001 —— 扫描器任何异常都 fail-closed
        status, detail = "failed", f"scanner_error:{type(exc).__name__}"[:MAX_SCANNER_DETAIL_LEN]

    with store.LOCK:
        up = replace(up, status=status, scanner_detail=detail, updated_at=_iso(ts))
        _save(data_dir, up)
        _audit(data_dir, action="upload_scanned", up=up, result=status,
               detail={"scanner_detail": detail, "sha256": digest}, ts=ts)
    return up


# ---------------------------------------------------------------- 读取

def load_upload(data_dir: Path, engagement_id: str, upload_id: str) -> PortalUpload:
    """按 id 读元数据；不存在（含非法 id）→ not_found，文件损坏 → corrupt。"""
    eid = _check_engagement(engagement_id)
    if not store.is_safe_id(str(upload_id or "")):
        raise UploadError("not_found", f"上传不存在：{upload_id}")
    path = _meta_path(data_dir, eid, upload_id)
    if not path.is_file():
        raise UploadError("not_found", f"上传不存在：{upload_id}")
    data = store._read_json(path)
    if data is None:
        raise UploadError("corrupt", f"上传元数据损坏：{upload_id}")
    try:
        return PortalUpload.from_dict(data)
    except TypeError as exc:
        raise UploadError("corrupt", f"上传元数据字段缺失：{upload_id}") from exc


def read_upload_bytes(data_dir: Path, engagement_id: str, upload_id: str) -> bytes:
    """仅 status == clean 才返回字节；否则 not_clean；文件缺失 not_found；sha256 不符 corrupt。"""
    up = load_upload(data_dir, engagement_id, upload_id)
    if up.status != "clean":
        raise UploadError("not_clean", f"文件未通过扫描（{up.status}），不可读取")
    blob = _blob_path(data_dir, up.upload_id)
    if not blob.is_file():
        raise UploadError("not_found", f"文件字节缺失：{upload_id}")
    data = blob.read_bytes()
    if hashlib.sha256(data).hexdigest() != up.sha256:
        raise UploadError("corrupt", f"文件校验和不符：{upload_id}")
    return data


def list_uploads(data_dir: Path, engagement_id: str, status: str | None = None) -> list[PortalUpload]:
    """列出该 engagement 的上传，按 (created_at, upload_id) 稳定排序；坏文件跳过；可按 status 过滤。"""
    eid = _check_engagement(engagement_id)
    if status is not None and status not in STATUSES:
        raise UploadError("invalid", f"status 必须是 {STATUSES} 之一")
    folder = uploads_meta_dir(data_dir, eid)
    rows: list[PortalUpload] = []
    if folder.is_dir():
        for path in folder.glob("*.json"):
            data = store._read_json(path)
            if data is None:
                continue
            try:
                up = PortalUpload.from_dict(data)
            except TypeError:
                continue
            if status is not None and up.status != status:
                continue
            rows.append(up)
    rows.sort(key=lambda u: (u.created_at, u.upload_id))
    return rows


__all__ = [
    "ALLOWED_EXTENSIONS",
    "MAX_UPLOAD_BYTES",
    "MAX_FILENAME_LEN",
    "STATUSES",
    "UploadError",
    "UploadScanResult",
    "PortalUpload",
    "uploads_meta_dir",
    "uploads_blob_dir",
    "validate_filename",
    "receive_upload",
    "load_upload",
    "read_upload_bytes",
    "list_uploads",
]
