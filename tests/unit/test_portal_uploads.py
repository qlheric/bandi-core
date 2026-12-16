"""Client Portal 客户上传隔离区测试（TASK-066 判据 1/3）。"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth  # noqa: E402
from v2.portal import store  # noqa: E402
from v2.portal import uploads as upm  # noqa: E402
from v2.portal.models import PortalError  # noqa: E402
from v2.portal.uploads import UploadError, UploadScanResult  # noqa: E402

NOW = datetime(2026, 12, 15, 1, 0, 0, tzinfo=timezone.utc)
EID = "e1"
EMAIL = "Rev@Client.com "          # 故意带大小写和空格，校验 trim/lower
EMAIL_NORM = "rev@client.com"
# 用一段可识别的“敏感内容”标记，检查它绝不进入审计 / 元数据
SECRET_MARK = b"TOP-SECRET-PAYLOAD-7f3a9c"
TXT = b"hello portal\n" + SECRET_MARK
PDF = b"%PDF-1.7\n" + SECRET_MARK + b"\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 16


# ---------------------------------------------------------------- 夹具（TASK-085：创建型入口需 Engagement 已存在）

@pytest.fixture(autouse=True)
def _seed_engagement(tmp_path: Path) -> None:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id=EID, customer="客户A", title="试点", stage="prove"))


# ---------------------------------------------------------------- 工具

def _ooxml(extra: dict[str, bytes] | None = None, content_types: bool = True) -> bytes:
    """在内存里构造最小 OOXML zip。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if content_types:
            zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<doc/>")
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


def _clean_scanner(seen: list | None = None):
    def scan(path: Path) -> str:
        if seen is not None:
            seen.append(path)
        return "clean"
    return scan


def _recv(tmp_path: Path, **kw) -> upm.PortalUpload:
    args = dict(engagement_id=EID, uploader_email=EMAIL, filename="需求.txt",
                content=TXT, content_type="text/plain", scanner=_clean_scanner(), now=NOW)
    args.update(kw)
    return upm.receive_upload(tmp_path, **args)


def _code(exc_info) -> str:
    return exc_info.value.code


def _audit_text(tmp_path: Path) -> str:
    path = store.audit_path(tmp_path)
    return path.read_text(encoding="utf-8") if path.is_file() else ""


# ---------------------------------------------------------------- 常量 / 异常层级

def test_constants_and_error_hierarchy():
    assert upm.ALLOWED_EXTENSIONS == {".pdf", ".png", ".jpg", ".jpeg", ".docx", ".xlsx",
                                      ".csv", ".txt", ".pptx"}
    assert upm.MAX_UPLOAD_BYTES == 25 * 1024 * 1024
    assert issubclass(UploadError, PortalError)


# ---------------------------------------------------------------- 正常路径

def test_receive_clean_roundtrip(tmp_path):
    seen: list[Path] = []
    up = _recv(tmp_path, scanner=_clean_scanner(seen))
    assert up.status == "clean"
    assert up.uploaded_by_email == EMAIL_NORM
    assert up.byte_size == len(TXT)
    assert up.extension == ".txt"
    assert up.original_filename == "需求.txt"
    assert up.content_type == "text/plain"
    import hashlib
    assert up.sha256 == hashlib.sha256(TXT).hexdigest()
    assert up.created_at == NOW.isoformat() and up.updated_at == NOW.isoformat()
    assert upm.read_upload_bytes(tmp_path, EID, up.upload_id) == TXT
    # 扫描器拿到的就是隔离区 blob 路径
    assert seen == [tmp_path / "fde" / "portal" / "uploads" / f"{up.upload_id}.bin"]
    assert upm.load_upload(tmp_path, EID, up.upload_id) == up


def test_storage_layout_random_name_outside_engagement(tmp_path):
    up = _recv(tmp_path, filename="report.txt")
    assert up.upload_id.startswith("up_") and len(up.upload_id) > 20
    assert up.stored_name == f"{up.upload_id}.bin"
    meta = tmp_path / "fde" / "engagements" / EID / "portal" / "uploads" / f"{up.upload_id}.json"
    blob = tmp_path / "fde" / "portal" / "uploads" / f"{up.upload_id}.bin"
    assert meta.is_file() and blob.is_file()
    assert json.loads(meta.read_text(encoding="utf-8"))["status"] == "clean"
    # 没有任何以原始文件名 / 原始扩展名落盘的文件
    all_names = [p.name for p in tmp_path.rglob("*") if p.is_file()]
    assert not any("report" in n for n in all_names)
    assert not any(n.endswith(".txt") for n in all_names)
    # 元数据不含文件字节
    assert SECRET_MARK.decode() not in meta.read_text(encoding="utf-8")


def test_upload_ids_are_random(tmp_path):
    ids = {_recv(tmp_path).upload_id for _ in range(5)}
    assert len(ids) == 5


@pytest.mark.parametrize("filename,content", [
    ("a.pdf", PDF), ("a.png", PNG), ("a.jpg", JPG), ("a.JPEG", JPG),
    ("a.csv", b"a,b\n1,2\n"), ("a.txt", TXT),
    ("a.docx", _ooxml()), ("a.xlsx", _ooxml()), ("a.PPTX", _ooxml()),
])
def test_all_whitelisted_types_accepted(tmp_path, filename, content):
    up = _recv(tmp_path, filename=filename, content=content)
    assert up.status == "clean"
    assert up.extension == filename[filename.rfind("."):].lower()


def test_scan_result_object_clean(tmp_path):
    up = _recv(tmp_path, scanner=lambda p: UploadScanResult("clean", "ok"))
    assert up.status == "clean" and up.scanner_detail == "ok"


# ---------------------------------------------------------------- 白名单 / 宏 / 内容

@pytest.mark.parametrize("ext", [".exe", ".zip", ".rar", ".7z", ".svg", ".docm", ".xlsm", ".pptm",
                                 ".bat", ".cmd", ".ps1", ".js", ".html", ".dll", ".msi", ".EXE"])
def test_disallowed_extensions(tmp_path, ext):
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename=f"x{ext}", content=b"data")
    assert _code(ei) == "type_not_allowed"
    assert not (tmp_path / "fde" / "portal" / "uploads").exists()   # 拒绝时不落任何字节


@pytest.mark.parametrize("filename", ["noext", ".pdf", "a.pdf.exe", "evil.exe.", "evil.exe  ",
                                      "a.txt:evil.exe"])
def test_tricky_extensions_rejected(tmp_path, filename):
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename=filename, content=b"data")
    assert _code(ei) == "type_not_allowed"


@pytest.mark.parametrize("ext", [".docx", ".xlsx", ".pptx"])
@pytest.mark.parametrize("member", ["word/vbaProject.bin", "xl/VBAPROJECT.BIN", "ppt/VbaProject.bin"])
def test_ooxml_macro_rejected(tmp_path, ext, member):
    content = _ooxml({member: b"\x00macro"})
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename=f"m{ext}", content=content)
    assert _code(ei) == "macro_not_allowed"


@pytest.mark.parametrize("content", [
    b"PK\x03\x04garbage-not-a-zip",          # 坏 zip
    b"not a zip at all",                      # 根本不是 zip
    None,                                     # 合法 zip 但缺 [Content_Types].xml
])
def test_ooxml_invalid_content(tmp_path, content):
    if content is None:
        content = _ooxml(content_types=False)
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename="bad.docx", content=content)
    assert _code(ei) == "invalid_content"


@pytest.mark.parametrize("filename,content", [
    ("a.txt", b"MZ\x90\x00PE"),
    ("a.csv", b"\x7fELF\x02\x01"),
    ("a.txt", b"#!/bin/sh\nrm -rf /\n"),
    ("a.pdf", b"PK\x03\x04zip-in-disguise"),
    ("a.pdf", b"just text no pdf header"),
    ("a.png", b"GIF89a....."),
    ("a.jpg", b"\x89PNG\r\n\x1a\n"),
])
def test_non_ooxml_bad_header_rejected(tmp_path, filename, content):
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, filename=filename, content=content)
    assert _code(ei) == "invalid_content"


# ---------------------------------------------------------------- 限额

def test_empty_rejected(tmp_path):
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, content=b"")
    assert _code(ei) == "empty"


def test_size_limit_boundary(tmp_path):
    exact = b"a" * upm.MAX_UPLOAD_BYTES
    up = _recv(tmp_path, content=exact)
    assert up.byte_size == upm.MAX_UPLOAD_BYTES and up.status == "clean"
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, content=exact + b"a")
    assert _code(ei) == "too_large"


# ---------------------------------------------------------------- 文件名清洗

@pytest.mark.parametrize("raw,expected", [
    ("../../etc/passwd.txt", "passwd.txt"),
    ("..\\..\\Windows\\win.ini.txt", "win.ini.txt"),
    ("C:\\Users\\x\\报告.pdf", "报告.pdf"),
    ("/abs/path/a.csv", "a.csv"),
    ("a\x00b\x1f\x7f.txt", "ab.txt"),
    ("  spaced.TXT  ", "spaced.TXT"),
    ("evil\u202etxt.exe", "eviltxt.exe"),     # RTL 覆盖符被剔除
    ('a<b>:c"|?*.txt', "a_b__c____.txt"),
])
def test_validate_filename_cleans(raw, expected):
    safe, ext = upm.validate_filename(raw)
    assert safe == expected
    assert ext == expected[expected.rfind("."):].lower()
    assert "/" not in safe and "\\" not in safe


@pytest.mark.parametrize("raw", ["", "   ", "..", ".", "dir/", "a/..", "\x00\x01", "a" * 197 + ".txt"])
def test_validate_filename_rejects(raw):
    with pytest.raises(UploadError) as ei:
        upm.validate_filename(raw)
    assert _code(ei) == "invalid"


def test_validate_filename_length_boundary():
    name = "a" * 196 + ".txt"   # 正好 200
    assert upm.validate_filename(name) == (name, ".txt")


def test_path_traversal_filename_stays_in_quarantine(tmp_path):
    up = _recv(tmp_path, filename="../../../../outside.txt")
    assert up.original_filename == "outside.txt"
    assert not (tmp_path.parent / "outside.txt").exists()
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert all(tmp_path in p.parents for p in files)
    assert not any(p.name == "outside.txt" for p in files)


# ---------------------------------------------------------------- 扫描状态 / fail-closed

def test_no_scanner_fail_closed(tmp_path):
    up = _recv(tmp_path, scanner=None)
    assert up.status == "failed" and up.scanner_detail == "scanner_unavailable"
    with pytest.raises(UploadError) as ei:
        upm.read_upload_bytes(tmp_path, EID, up.upload_id)
    assert _code(ei) == "not_clean"
    actions = [r["action"] for r in auth.read_audit(tmp_path)]
    assert actions == ["upload_received", "upload_scan_failed"]


@pytest.mark.parametrize("result,detail", [
    ("rejected", ""),
    (" REJECTED ", ""),
    (UploadScanResult("rejected", "Eicar-Test-Signature"), "Eicar-Test-Signature"),
])
def test_scanner_rejected(tmp_path, result, detail):
    up = _recv(tmp_path, scanner=lambda p: result)
    assert up.status == "rejected" and up.scanner_detail == detail
    with pytest.raises(UploadError) as ei:
        upm.read_upload_bytes(tmp_path, EID, up.upload_id)
    assert _code(ei) == "not_clean"


def test_scanner_exception_fails_closed(tmp_path):
    def boom(path: Path) -> str:
        raise RuntimeError("secret internal message " + SECRET_MARK.decode())
    up = _recv(tmp_path, scanner=boom)
    assert up.status == "failed"
    assert up.scanner_detail == "scanner_error:RuntimeError"
    with pytest.raises(UploadError) as ei:
        upm.read_upload_bytes(tmp_path, EID, up.upload_id)
    assert _code(ei) == "not_clean"
    assert SECRET_MARK.decode() not in _audit_text(tmp_path)


@pytest.mark.parametrize("result", ["infected?", "", None, 1, UploadScanResult("maybe")])
def test_scanner_unknown_result_fails_closed(tmp_path, result):
    up = _recv(tmp_path, scanner=lambda p: result)
    assert up.status == "failed" and up.scanner_detail == "scanner_unknown_result"
    with pytest.raises(UploadError) as ei:
        upm.read_upload_bytes(tmp_path, EID, up.upload_id)
    assert _code(ei) == "not_clean"


def test_status_is_scanning_during_scan(tmp_path):
    observed: list[str] = []

    def scan(path: Path) -> str:
        rows = upm.list_uploads(tmp_path, EID)
        observed.extend(r.status for r in rows)
        with pytest.raises(UploadError) as ei:
            upm.read_upload_bytes(tmp_path, EID, rows[0].upload_id)
        assert ei.value.code == "not_clean"
        return "clean"

    up = _recv(tmp_path, scanner=scan)
    assert observed == ["scanning"]
    assert up.status == "clean"


# ---------------------------------------------------------------- 读取 / 列表

def test_read_not_found_cases(tmp_path):
    for bad in ("up_missing", "../x", "", "a/b"):
        with pytest.raises(UploadError) as ei:
            upm.load_upload(tmp_path, EID, bad)
        assert _code(ei) == "not_found"
        with pytest.raises(UploadError) as ei:
            upm.read_upload_bytes(tmp_path, EID, bad)
        assert _code(ei) == "not_found"


def test_read_blob_missing_is_not_found(tmp_path):
    up = _recv(tmp_path)
    (tmp_path / "fde" / "portal" / "uploads" / up.stored_name).unlink()
    with pytest.raises(UploadError) as ei:
        upm.read_upload_bytes(tmp_path, EID, up.upload_id)
    assert _code(ei) == "not_found"


def test_read_blob_tampered_is_corrupt(tmp_path):
    up = _recv(tmp_path)
    (tmp_path / "fde" / "portal" / "uploads" / up.stored_name).write_bytes(b"tampered")
    with pytest.raises(UploadError) as ei:
        upm.read_upload_bytes(tmp_path, EID, up.upload_id)
    assert _code(ei) == "corrupt"


def test_upload_scoped_to_engagement(tmp_path):
    up = _recv(tmp_path)
    with pytest.raises(UploadError) as ei:
        upm.read_upload_bytes(tmp_path, "e2", up.upload_id)
    assert _code(ei) == "not_found"
    assert upm.list_uploads(tmp_path, "e2") == []


def test_list_uploads_sorted_and_filtered(tmp_path):
    c = _recv(tmp_path, now=NOW + timedelta(minutes=2))
    a = _recv(tmp_path, now=NOW)
    b = _recv(tmp_path, now=NOW + timedelta(minutes=1), scanner=None)
    rows = upm.list_uploads(tmp_path, EID)
    assert [r.upload_id for r in rows] == [a.upload_id, b.upload_id, c.upload_id]
    assert [r.upload_id for r in upm.list_uploads(tmp_path, EID, status="clean")] == [a.upload_id, c.upload_id]
    assert [r.upload_id for r in upm.list_uploads(tmp_path, EID, status="failed")] == [b.upload_id]
    with pytest.raises(UploadError) as ei:
        upm.list_uploads(tmp_path, EID, status="bogus")
    assert _code(ei) == "invalid"
    assert upm.list_uploads(tmp_path, "empty-eng") == []


def test_list_skips_corrupt_and_load_reports_corrupt(tmp_path):
    good = _recv(tmp_path)
    folder = upm.uploads_meta_dir(tmp_path, EID)
    (folder / "up_broken.json").write_text("{not json", encoding="utf-8")
    assert [r.upload_id for r in upm.list_uploads(tmp_path, EID)] == [good.upload_id]
    with pytest.raises(UploadError) as ei:
        upm.load_upload(tmp_path, EID, "up_broken")
    assert _code(ei) == "corrupt"


# ---------------------------------------------------------------- 入参校验

@pytest.mark.parametrize("kw,code", [
    ({"uploader_email": ""}, "invalid"),
    ({"uploader_email": "no-at"}, "invalid"),
    ({"engagement_id": "../x"}, "invalid"),
    ({"engagement_id": ""}, "invalid"),
    ({"content": "str not bytes"}, "invalid"),
])
def test_receive_invalid_inputs(tmp_path, kw, code):
    with pytest.raises(UploadError) as ei:
        _recv(tmp_path, **kw)
    assert _code(ei) == code


def test_naive_now_treated_as_utc(tmp_path):
    up = _recv(tmp_path, now=datetime(2026, 12, 15, 1, 0, 0))
    assert up.created_at == "2026-12-15T01:00:00+00:00"


# ---------------------------------------------------------------- 审计

def test_audit_records_metadata_only(tmp_path):
    up = _recv(tmp_path, content=PDF, filename="合同.pdf")
    rows = auth.read_audit(tmp_path)
    assert [r["action"] for r in rows] == ["upload_received", "upload_scanned"]
    for r in rows:
        assert r["object_type"] == "upload" and r["object_id"] == up.upload_id
        assert r["engagement_id"] == EID and r["actor_email"] == EMAIL_NORM
    assert rows[0]["detail"]["sha256"] == up.sha256
    assert rows[0]["detail"]["byte_size"] == len(PDF)
    assert rows[1]["result"] == "clean"
    text = _audit_text(tmp_path)
    # 不含文件字节（明文 / hex / base64 任何形式都不该出现）
    import base64
    assert SECRET_MARK.decode() not in text
    assert SECRET_MARK.hex() not in text
    assert base64.b64encode(PDF).decode()[:20] not in text
    # 不含 OTP / code / token 类字段
    for r in rows:
        keys = {k.lower() for k in r["detail"]}
        assert not any(k in keys for k in ("code", "otp", "token", "content", "bytes"))


def test_rejected_validation_writes_nothing(tmp_path):
    before = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(UploadError):
        _recv(tmp_path, filename="x.exe", content=b"MZ")
    after = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before          # 仅夹具的 engagement.json，未新增任何文件（含 blob/meta/审计）
    assert auth.read_audit(tmp_path) == []
    assert not (tmp_path / "fde" / "portal" / "uploads").exists()
