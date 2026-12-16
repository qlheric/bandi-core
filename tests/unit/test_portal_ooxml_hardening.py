"""TASK-085：OOXML 宏/ActiveX/zip-bomb 加固与孤儿 Engagement 校验测试。

覆盖：
- 合法小 .docx/.xlsx/.pptx 仍 clean；
- XLM 宏表 / 对话框表 / ActiveX / vbaProject.bin（大小写、反斜杠变体）→ macro_not_allowed；
- [Content_Types].xml 含 macroEnabled / vbaProject / activeX（大小写变体）→ macro_not_allowed；
- 条目数 5001、单条声明 >64MB、总声明 >200MB → invalid_content（真实触发，不改常量）；
- 高压缩比炸弹（2MB 全零）→ invalid_content；伪造 header 声明大小也会被流式计数抓出；
- 加密条目 / 危险路径 / 重复条目名 → invalid_content；
- 正常较大但低压缩文档仍通过；失败不落任何隔离区文件/审计；
- 孤儿 upload / 孤儿 CR → not_found，无目录/文件/审计；seed 后正常。
"""
from __future__ import annotations

import io
import random
import struct
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth  # noqa: E402
from v2.portal import change_requests as crm  # noqa: E402
from v2.portal import uploads as upm  # noqa: E402
from v2.portal.change_requests import ChangeRequestError  # noqa: E402
from v2.portal.uploads import UploadError  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)
EID = "e1"
EMAIL = "rev@client.com"
DOCX_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
XLSX_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
PPTX_CT = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"


# ---------------------------------------------------------------- 夹具

def _seed(tmp_path: Path, eid: str = EID) -> None:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer="客户A", title="试点", stage="prove"))


@pytest.fixture(autouse=True)
def _seed_e1(tmp_path: Path) -> None:
    _seed(tmp_path, EID)


# ---------------------------------------------------------------- 工具

def _zip(entries: list[tuple[str, bytes]], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def _docx(extra: dict[str, bytes] | None = None, ct: str = DOCX_CT, ext: str = ".docx",
          compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    """最小合法 OOXML（带真实 OpenXML 内容类型；不触发任何宏/ActiveX 标记）。"""
    entries: list[tuple[str, bytes]] = [
        ("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Override PartName="/word/document.xml" ContentType="{ct}"/>'
            '</Types>'
        ).encode("utf-8")),
        ("_rels/.rels", b'<?xml version="1.0"?><Relationships/>'),
        ("word/document.xml", b'<?xml version="1.0"?><w:document><w:body/></w:document>'),
    ]
    for name, data in (extra or {}).items():
        entries.append((name, data))
    return _zip(entries, compress=compress)


def _recv(tmp_path: Path, *, filename: str = "a.docx", content: bytes, **kw):
    args = dict(engagement_id=EID, uploader_email=EMAIL, filename=filename,
                content=content, content_type="application/octet-stream",
                scanner=lambda p: "clean", now=NOW)
    args.update(kw)
    return upm.receive_upload(tmp_path, **args)


def _code(exc_info) -> str:
    return exc_info.value.code


def _assert_no_upload_files(tmp_path: Path) -> None:
    """拒绝时：隔离区无任何 blob/meta 文件、无审计。"""
    blob_dir = tmp_path / "fde" / "portal" / "uploads"
    assert not blob_dir.exists() or not any(p.is_file() for p in blob_dir.rglob("*"))
    meta_dir = tmp_path / "fde" / "engagements" / EID / "portal" / "uploads"
    assert not meta_dir.exists() or not any(p.is_file() for p in meta_dir.rglob("*"))
    assert auth.read_audit(tmp_path) == []


def _patch_central_flag(data: bytes, flag: int = 0x1) -> bytes:
    """把中央目录第一条记录的 general purpose bit flag 置位（模拟加密条目）。"""
    cd = data.find(b"PK\x01\x02")
    assert cd >= 0
    raw = bytearray(data)
    cur = struct.unpack_from("<H", raw, cd + 8)[0]
    struct.pack_into("<H", raw, cd + 8, cur | flag)
    return bytes(raw)


def _patch_declared_file_size(data: bytes, new_size: int) -> bytes:
    """把中央目录里记录声明的 file_size/uncompressed_size 改成很小的值（伪造 header）。"""
    raw = bytearray(data)
    pos = 0
    while True:
        cd = raw.find(b"PK\x01\x02", pos)
        if cd < 0:
            break
        struct.pack_into("<I", raw, cd + 24, new_size)   # uncompressed size
        pos = cd + 4
    return bytes(raw)


# ---------------------------------------------------------------- 合法 OOXML 仍通过

@pytest.mark.parametrize("ext,ct", [
    (".docx", DOCX_CT), (".xlsx", XLSX_CT), (".pptx", PPTX_CT),
])
def test_valid_ooxml_still_clean(tmp_path: Path, ext: str, ct: str) -> None:
    content = _docx(ct=ct, ext=ext)
    up = _recv(tmp_path, filename=f"report{ext}", content=content)
    assert up.status == "clean"
    assert up.extension == ext


def test_valid_larger_low_compression_doc_passes(tmp_path: Path) -> None:
    """正常较大（>1MB）但低压缩的文档：解压总量 >1MB 且比例受控 → 仍 accepted。"""
    rng = random.Random(0)
    blob = rng.randbytes(1_500_000)          # 不可压缩随机字节
    content = _docx({"word/media/picture.bin": blob})
    assert len(content) >= len(blob) - 4096
    up = _recv(tmp_path, filename="big.docx", content=content)
    assert up.status == "clean"


def test_small_valid_doc_with_tiny_ratio_edge_passes(tmp_path: Path) -> None:
    """小文档即使压缩比很高（总量小、≤1MB 阈值）也不误伤。"""
    content = _docx({"word/media/pad.bin": b"\x00" * 4096})
    up = _recv(tmp_path, filename="small.docx", content=content)
    assert up.status == "clean"


# ---------------------------------------------------------------- 宏 / ActiveX 路径

@pytest.mark.parametrize("member", [
    "xl/macrosheets/sheet1.xml",
    "xl/dialogsheets/sheet1.xml",
    "xl/activeX/activeX1.xml",
    "word/activeX/control1.xml",
    "xl/macrosheets/sheet1.xml".upper(),
    "xl\\macrosheets\\sheet1.xml",
    "XL\\MACROSHEETS\\SHEET1.XML",
    "word\\activeX\\activeX1.xml",
    "xl/VbaProject.bin",
    "xl/vbaproject.bin",
    "word\\vbaProject.BIN",
])
def test_ooxml_macro_activex_paths_rejected(tmp_path: Path, member: str) -> None:
    content = _docx({member: b"<xml/>"})
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="m.xlsx", content=content)
    assert _code(ei) == "macro_not_allowed"
    _assert_no_upload_files(tmp_path)


# ---------------------------------------------------------------- [Content_Types].xml 宏标记

@pytest.mark.parametrize("content_type", [
    "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    "application/vnd.ms-excel.sheet.MACROENABLED.main+xml",
    "application/vnd.ms-office.vbaProject",
    "application/vnd.ms-office.VBAPROJECT",
    "application/vnd.ms-office.activeX+xml",
    "application/vnd.ms-office.ACTIVEX+xml",
])
def test_ooxml_content_types_macro_markers_rejected(tmp_path: Path, content_type: str) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Override PartName="/word/document.xml" ContentType="{content_type}"/>'
            '</Types>'
        ))
        zf.writestr("word/document.xml", b"<doc/>")
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="ct.docx", content=buf.getvalue())
    assert _code(ei) == "macro_not_allowed"
    _assert_no_upload_files(tmp_path)


def test_content_types_utf16_macro_marker_rejected(tmp_path: Path) -> None:
    xml = ('<Types><Override ContentType="application/vnd.ms-excel.sheet.macroEnabled.main+xml"/>'
           '</Types>').encode("utf-16")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", xml)
        zf.writestr("word/document.xml", b"<doc/>")
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="ct16.docx", content=buf.getvalue())
    assert _code(ei) == "macro_not_allowed"


# ---------------------------------------------------------------- 结构限制（真实触发，不改常量）

def test_entry_count_over_limit_rejected(tmp_path: Path) -> None:
    """条目数 5001 > MAX_OOXML_ENTRIES(5000) → invalid_content（真实触发）。"""
    entries: list[tuple[str, bytes]] = [
        ("[Content_Types].xml", b"<Types/>"),
        ("word/document.xml", b"<doc/>"),
    ]
    entries += [(f"word/pad/{i}.xml", b"<x/>") for i in range(upm.MAX_OOXML_ENTRIES - 1)]
    assert len(entries) == upm.MAX_OOXML_ENTRIES + 1
    content = _zip(entries)
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="many.docx", content=content)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


def test_single_entry_declared_over_limit_rejected(tmp_path: Path) -> None:
    """单条声明 >64MB → invalid_content（真实写入 64MiB+ 全零条目；压缩后很小）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", b"<Types/>")
        zf.writestr("word/document.xml", b"<doc/>")
        with zf.open("word/media/big.bin", "w") as fh:
            chunk = b"\x00" * (1024 * 1024)
            for _ in range(65):          # 65MiB > 64MiB 上限
                fh.write(chunk)
    content = buf.getvalue()
    assert len(content) < upm.MAX_UPLOAD_BYTES
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="big.docx", content=content)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


def test_total_declared_over_limit_rejected(tmp_path: Path) -> None:
    """总声明 >200MB（4×56MB 全零条目）→ invalid_content（真实触发）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", b"<Types/>")
        zf.writestr("word/document.xml", b"<doc/>")
        chunk = b"\x00" * (1024 * 1024)
        for idx in range(4):
            with zf.open(f"word/media/part{idx}.bin", "w") as fh:
                for _ in range(56):      # 4 × 56MiB = 224MiB > 200MiB
                    fh.write(chunk)
    content = buf.getvalue()
    assert len(content) < upm.MAX_UPLOAD_BYTES
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="total.docx", content=content)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


# ---------------------------------------------------------------- zip bomb / 伪造 header

def test_high_compression_ratio_bomb_rejected(tmp_path: Path) -> None:
    """2MB 全零压成 zip（上传字节远小于解压量）→ invalid_content（流式解压实际计数触发）。"""
    content = _docx({"word/media/zeros.bin": b"\x00" * (2 * 1024 * 1024)})
    assert len(content) < 50 * 1024               # 压缩后远小于 2MB
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="bomb.docx", content=content)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


def test_forged_header_small_declared_size_still_caught(tmp_path: Path) -> None:
    """伪造 zip 头声明 file_size 很小（4096），流式解压仍实际读到 2MB 并拦下。"""
    content = _docx({"word/media/zeros.bin": b"\x00" * (2 * 1024 * 1024)})
    forged = _patch_declared_file_size(content, 4096)
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="forged.docx", content=forged)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


def test_forged_header_declared_mismatch_rejected(tmp_path: Path) -> None:
    """伪造 header 把声明改小但比例不高（随机字节 1.5MB 声明 4096）→ 声明与实际不符拒。"""
    rng = random.Random(1)
    content = _docx({"word/media/random.bin": rng.randbytes(1_500_000)})
    forged = _patch_declared_file_size(content, 4096)
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="forged2.docx", content=forged)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


def test_corrupt_deflate_stream_becomes_invalid_content(tmp_path: Path) -> None:
    """压缩流被破坏 → BadZipFile/zlib.error 等一律转 invalid_content，不逃成 500。"""
    content = bytearray(_docx({"word/media/data.bin": b"A" * 100000}))
    # 破坏 word/media/data.bin 的压缩数据区（定位其条目名后的压缩字节）
    idx = bytes(content).find(b"word/media/data.bin")
    assert idx > 0
    # 在条目名之后写入非法 deflate 字节
    for off in range(idx + len("word/media/data.bin"), min(len(content), idx + 300)):
        content[off] = 0xFF
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="corrupt.docx", content=bytes(content))
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


# ---------------------------------------------------------------- 加密 / 危险路径 / 重复条目

def test_encrypted_entry_rejected(tmp_path: Path) -> None:
    content = _patch_central_flag(_docx(), 0x1)
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="enc.docx", content=content)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


@pytest.mark.parametrize("bad_name", ["../evil.xml", "/abs/evil.xml", "word/../evil.xml",
                                      "C:/evil.xml", "word\\..\\evil.xml"])
def test_dangerous_entry_path_rejected(tmp_path: Path, bad_name: str) -> None:
    content = _docx({bad_name: b"<x/>"})
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="path.docx", content=content)
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


def test_duplicate_entry_name_rejected(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", b"<Types/>")
        zf.writestr("word/document.xml", b"<doc1/>")
        zf.writestr("word/document.xml", b"<doc2/>")
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="dup.docx", content=buf.getvalue())
    assert _code(ei) == "invalid_content"
    _assert_no_upload_files(tmp_path)


# ---------------------------------------------------------------- 孤儿 Engagement

def test_orphan_upload_not_found_and_no_side_effects(tmp_path: Path) -> None:
    ghost = "ghost"
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="a.txt", content=b"hello", engagement_id=ghost)
    assert _code(ei) == "not_found"
    assert not (tmp_path / "fde" / "engagements" / ghost).exists()
    blob_dir = tmp_path / "fde" / "portal" / "uploads"
    assert not blob_dir.exists() or not any(p.is_file() for p in blob_dir.rglob("*"))
    assert auth.read_audit(tmp_path) == []
    # seed 后正常
    _seed(tmp_path, ghost)
    up = _recv(tmp_path, filename="a.txt", content=b"hello", engagement_id=ghost)
    assert up.status == "clean" and up.engagement_id == ghost


def test_orphan_upload_corrupt_engagement_json_not_found(tmp_path: Path) -> None:
    """engagement.json 损坏/字段非法也按 not_found，不逃成 500，且不落任何文件。"""
    ghost = "ghost"
    ghost_dir = tmp_path / "fde" / "engagements" / ghost
    ghost_dir.mkdir(parents=True)
    (ghost_dir / "engagement.json").write_text("{bad json", encoding="utf-8")
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="a.txt", content=b"hello", engagement_id=ghost)
    assert _code(ei) == "not_found"
    assert not (ghost_dir / "portal").exists()
    blob_dir = tmp_path / "fde" / "portal" / "uploads"
    assert not blob_dir.exists() or not any(p.is_file() for p in blob_dir.rglob("*"))
    assert auth.read_audit(tmp_path) == []


def test_orphan_cr_not_found_and_no_side_effects(tmp_path: Path) -> None:
    ghost = "ghost"
    with pytest.raises(ChangeRequestError) as ei:
        crm.submit_change_request(
            tmp_path, engagement_id=ghost, actor_email=EMAIL, actor_role="client_reviewer",
            title="t", description="d", now=NOW)
    assert _code(ei) == "not_found"
    assert not (tmp_path / "fde" / "engagements" / ghost).exists()
    assert auth.read_audit(tmp_path) == []
    # seed 后正常
    _seed(tmp_path, ghost)
    cr = crm.submit_change_request(
        tmp_path, engagement_id=ghost, actor_email=EMAIL, actor_role="client_reviewer",
        title="t", description="d", now=NOW)
    assert cr.status == "requested" and cr.engagement_id == ghost
    assert (tmp_path / "fde" / "engagements" / ghost / "portal" / "change-requests"
            / f"{cr.cr_id}.json").is_file()


def test_orphan_cr_corrupt_engagement_json_not_found(tmp_path: Path) -> None:
    ghost = "ghost"
    ghost_dir = tmp_path / "fde" / "engagements" / ghost
    ghost_dir.mkdir(parents=True)
    (ghost_dir / "engagement.json").write_text("{}", encoding="utf-8")   # 缺必填字段 → 非法
    with pytest.raises(ChangeRequestError) as ei:
        crm.submit_change_request(
            tmp_path, engagement_id=ghost, actor_email=EMAIL, actor_role="client_reviewer",
            title="t", description="d", now=NOW)
    assert _code(ei) == "not_found"
    assert not (ghost_dir / "portal").exists()
    assert auth.read_audit(tmp_path) == []
