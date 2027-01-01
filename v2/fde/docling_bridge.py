"""可选 MIT Docling Sidecar 桥接与零依赖纯标准库办公文档解析器（v2.5.0）。

设计边界（零 PyTorch/ML 侵入主仓 `pyproject.toml`，严格 fail-closed）：
1. **优先对接可选本地 MIT Docling 服务（`BANDI_DOCLING_URL`）**：
   - 当配置 `BANDI_DOCLING_URL` 时，针对 L2/L3 项目强制校验目标必须为回环/RFC1918 私网地址
     （`security_primitives.is_loopback_or_private_url`），企图外发至公网云端服务立即 fail-closed 报错；
   - 通过 `security_primitives.build_enterprise_opener` 发起超时受控请求，自动遵守 `BANDI_CA_BUNDLE` 与代理隔离；
2. **零依赖纯标准库离线回退解析（`parser_backend="stdlib_fallback"`）**：
   - 原生支持 `.md` / `.txt` / `.csv` / `.json` / `.docx`（`word/document.xml`） / `.xlsx`（`sharedStrings` + `sheet*.xml`）
     / `.pptx`（`ppt/slides/slide*.xml`） / `.pdf`（头部版本、页数估算与可读文本摘要）；
   - OOXML ZIP 解压强制防 Zip Bomb（单文件解压上限 25 MiB、成员数上限 256）与安全 XML 解析；
3. **落盘前全量 PII/密钥/宿主机路径脱敏**：
   - 所有提取的 Markdown 预览与分块摘要均经过 `security_primitives.scrub_text_pii_and_secrets` 清洗；
   - 明确标注 `parser_backend`（`"docling_mit"` 或 `"stdlib_fallback"`），绝不伪装成 ML OCR 精度。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Mapping

from . import edge_bridge, egress_guard, security_primitives

DOCLING_URL_ENV = "BANDI_DOCLING_URL"
MAX_DOC_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MiB raw input cap
MAX_OOXML_UNCOMPRESSED_BYTES = 25 * 1024 * 1024  # 25 MiB anti-Zip-Bomb cap
MAX_OOXML_MEMBERS = 256
MAX_PREVIEW_CHARS = 8000
MAX_CHUNKS = 32
CHUNK_TARGET_CHARS = 800

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".md", ".txt", ".csv", ".json", ".docx", ".xlsx", ".pptx", ".pdf"}
)

_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page\b")
_PDF_TEXT_LITERAL_RE = re.compile(rb"\(([^()\\]{3,160})\)")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._\-\u4e00-\u9fff ]{1,160}$")


class DoclingBridgeError(ValueError):
    """文档解析、安全边界校验或外部 Docling 桥接错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def docling_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """返回 Docling Sidecar 探测配置状态（绝不泄露凭据或完整内网敏感路径）。"""
    environ = os.environ if env is None else env
    raw_url = str(environ.get(DOCLING_URL_ENV, "") or "").strip()
    configured = bool(raw_url)
    is_private = security_primitives.is_loopback_or_private_url(raw_url) if configured else False
    return {
        "sidecar_configured": configured,
        "sidecar_private_network": is_private,
        "fallback_available": True,
        "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        "license_target": "Docling (MIT) optional sidecar + Python stdlib fallback",
    }


def _clean_filename(raw_name: str) -> tuple[str, str]:
    base = Path(str(raw_name or "").replace("\\", "/")).name.strip()
    if not base or ".." in base or not _SAFE_FILENAME_RE.match(base):
        raise DoclingBridgeError("invalid", "文档文件名非法或包含不安全字符")
    ext = Path(base).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise DoclingBridgeError(
            "unsupported_format",
            f"不支持的文档格式：{ext or '(无后缀)'}；当前支持 {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )
    return base, ext


def _read_ooxml_safe_members(raw_bytes: bytes) -> dict[str, bytes]:
    """防 Zip Bomb 读取 OOXML（DOCX/XLSX/PPTX）内部 XML 成员。"""
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise DoclingBridgeError("corrupt_document", "办公文档不是合法 OOXML ZIP 结构") from exc
    members: dict[str, bytes] = {}
    total_uncompressed = 0
    with zf_ctx as zf:
        infos = zf.infolist()
        if len(infos) > MAX_OOXML_MEMBERS:
            raise DoclingBridgeError("unsafe_archive", "办公文档成员数量超过安全上限")
        for info in infos:
            name = info.filename
            if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
                raise DoclingBridgeError("unsafe_archive", "办公文档包含不安全成员路径")
            if not name.lower().endswith(".xml"):
                continue
            total_uncompressed += int(info.file_size)
            if total_uncompressed > MAX_OOXML_UNCOMPRESSED_BYTES:
                raise DoclingBridgeError("unsafe_archive", "办公文档解压体积超过 25 MiB 安全上限")
            data = zf.read(info.filename)
            if len(data) > MAX_OOXML_UNCOMPRESSED_BYTES:
                raise DoclingBridgeError("unsafe_archive", "办公文档单成员解压超限")
            members[name] = data
    return members


def _parse_xml_text_safe(xml_bytes: bytes) -> ET.Element:
    """防 XXE/DTD 炸弹：拒绝包含 <!DOCTYPE / <!ENTITY 的 XML 载荷。"""
    head = xml_bytes[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise DoclingBridgeError("unsafe_xml", "文档 XML 包含禁止的 DOCTYPE/ENTITY 声明")
    try:
        return ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise DoclingBridgeError("corrupt_document", "文档内部 XML 解析失败") from exc


def _extract_docx_markdown(raw_bytes: bytes) -> tuple[str, int]:
    members = _read_ooxml_safe_members(raw_bytes)
    doc_xml = members.get("word/document.xml")
    if doc_xml is None:
        raise DoclingBridgeError("corrupt_document", "DOCX 缺少 word/document.xml")
    root = _parse_xml_text_safe(doc_xml)
    paragraphs: list[str] = []
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "p":
            texts = [
                t.text for t in elem.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text
            ]
            line = "".join(texts).strip()
            if line:
                paragraphs.append(line)
    return "\n\n".join(paragraphs), max(1, len(paragraphs))


def _extract_xlsx_markdown(raw_bytes: bytes) -> tuple[str, int]:
    members = _read_ooxml_safe_members(raw_bytes)
    shared: list[str] = []
    if "xl/sharedStrings.xml" in members:
        ss_root = _parse_xml_text_safe(members["xl/sharedStrings.xml"])
        for si in ss_root.iter():
            if si.tag.rsplit("}", 1)[-1] == "si":
                parts = [
                    t.text for t in si.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text
                ]
                shared.append("".join(parts))
    sheet_names = sorted(
        n for n in members if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
    )
    if not sheet_names:
        raise DoclingBridgeError("corrupt_document", "XLSX 缺少工作表 XML")
    blocks: list[str] = []
    for idx, sname in enumerate(sheet_names[:8], start=1):
        s_root = _parse_xml_text_safe(members[sname])
        rows_md: list[str] = [f"## Sheet {idx} ({Path(sname).stem})"]
        row_count = 0
        for row in s_root.iter():
            if row.tag.rsplit("}", 1)[-1] != "row":
                continue
            row_count += 1
            if row_count > 100:
                rows_md.append("*(已截断至前 100 行预览)*")
                break
            cells: list[str] = []
            for c in row:
                if c.tag.rsplit("}", 1)[-1] != "c":
                    continue
                ctype = c.attrib.get("t", "")
                val_text = ""
                for child in c:
                    ctag = child.tag.rsplit("}", 1)[-1]
                    if ctag == "v" and child.text is not None:
                        if ctype == "s":
                            try:
                                val_text = shared[int(child.text)]
                            except (ValueError, IndexError):
                                val_text = child.text
                        else:
                            val_text = child.text
                    elif ctag == "is":
                        val_text = "".join(
                            t.text for t in child.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text
                        )
                cells.append(val_text.replace("|", "\\|").strip())
            if any(cells):
                rows_md.append("| " + " | ".join(cells) + " |")
        blocks.append("\n".join(rows_md))
    return "\n\n".join(blocks), len(sheet_names)


def _extract_pptx_markdown(raw_bytes: bytes) -> tuple[str, int]:
    members = _read_ooxml_safe_members(raw_bytes)
    slides = sorted(
        n for n in members if n.startswith("ppt/slides/slide") and n.endswith(".xml")
    )
    if not slides:
        raise DoclingBridgeError("corrupt_document", "PPTX 缺少幻灯片 XML")
    blocks: list[str] = []
    for idx, sname in enumerate(slides[:50], start=1):
        s_root = _parse_xml_text_safe(members[sname])
        lines = [
            t.text.strip()
            for t in s_root.iter()
            if t.tag.rsplit("}", 1)[-1] == "t" and t.text and t.text.strip()
        ]
        if lines:
            blocks.append(f"## Slide {idx}\n" + "\n".join(lines))
    return "\n\n".join(blocks), len(slides)


def _extract_pdf_fallback(raw_bytes: bytes) -> tuple[str, int]:
    if not raw_bytes.startswith(b"%PDF-"):
        raise DoclingBridgeError("corrupt_document", "PDF 文件头非法（非 %PDF- 签名）")
    pages = len(_PDF_PAGE_RE.findall(raw_bytes)) or 1
    snippets: list[str] = []
    for m in _PDF_TEXT_LITERAL_RE.finditer(raw_bytes[:512 * 1024]):
        try:
            piece = m.group(1).decode("utf-8", errors="ignore").strip()
        except Exception:
            piece = ""
        printable = "".join(ch for ch in piece if ch.isprintable())
        if len(printable) >= 3:
            snippets.append(printable)
        if len(snippets) >= 60:
            break
    header_line = raw_bytes[:16].decode("ascii", errors="ignore").splitlines()[0]
    body = "\n".join(snippets) if snippets else "(扫描件或压缩流 PDF，建议启动本地 MIT Docling sidecar 进行高精度版面与表格提取)"
    return f"# PDF 离线预检摘要 ({header_line}, 估算页数={pages})\n\n{body}", pages


def _chunk_markdown(clean_md: str) -> list[dict[str, Any]]:
    """按标题/段落切分为稳定 SHA-256 证据分块。"""
    chunks: list[dict[str, Any]] = []
    current_heading = "Document"
    buf: list[str] = []
    buf_len = 0

    def _flush() -> None:
        nonlocal buf, buf_len
        text = "\n".join(buf).strip()
        if not text:
            buf = []
            buf_len = 0
            return
        idx = len(chunks) + 1
        chunks.append(
            {
                "chunk_id": f"chk_{idx:03d}",
                "heading": current_heading[:120],
                "chars": len(text),
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "excerpt": text[:CHUNK_TARGET_CHARS],
            }
        )
        buf = []
        buf_len = 0

    for line in clean_md.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            if buf:
                _flush()
            current_heading = stripped.lstrip("#").strip() or "Section"
        buf.append(line)
        buf_len += len(line) + 1
        if buf_len >= CHUNK_TARGET_CHARS:
            _flush()
            if len(chunks) >= MAX_CHUNKS:
                break
    if buf and len(chunks) < MAX_CHUNKS:
        _flush()
    return chunks


def _try_docling_sidecar(
    raw_bytes: bytes,
    filename: str,
    *,
    data_level: str,
    data_dir: Path | None = None,
    engagement_id: str = "",
    env: Mapping[str, str] | None = None,
    timeout_s: float = 20.0,
) -> tuple[str, int] | None:
    """若配置 `BANDI_DOCLING_URL` 则调用可选本地 MIT Docling 服务；统一经出口守卫 fail-closed 拦截公网外发。"""
    environ = os.environ if env is None else env
    raw_url = str(environ.get(DOCLING_URL_ENV, "") or "").strip()
    if not raw_url:
        return None
    level = str(data_level or "L2").strip().upper()
    try:
        egress_guard.enforce_egress(
            Path(data_dir) if data_dir is not None else None,
            engagement_id,
            channel="docling_remote",
            target_url=raw_url,
            data_level=level,
            env=environ,
        )
    except egress_guard.EgressGuardError as exc:
        raise DoclingBridgeError(exc.code, str(exc)) from None
    opener = security_primitives.build_enterprise_opener(target_url=raw_url, env=environ)
    endpoint = raw_url.rstrip("/")
    if not endpoint.endswith("/v1/convert/file"):
        endpoint = f"{endpoint}/v1/convert/file"
    payload = json.dumps(
        {
            "filename": filename,
            "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
            "to_formats": ["md"],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with opener(req, timeout=timeout_s) as resp:
            resp_bytes = resp.read(2 * 1024 * 1024)
    except (urllib.error.URLError, OSError, TimeoutError):
        return None
    try:
        parsed = json.loads(resp_bytes.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    md = ""
    if isinstance(parsed.get("markdown"), str):
        md = parsed["markdown"]
    elif isinstance(parsed.get("document"), dict) and isinstance(
        parsed["document"].get("md_content"), str
    ):
        md = parsed["document"]["md_content"]
    if not md.strip():
        return None
    sections = int(parsed.get("sections_count") or max(1, md.count("\n#") + 1))
    return md, sections


def parse_document_bytes(
    raw_bytes: bytes,
    filename: str,
    *,
    data_level: str = "L2",
    prefer_sidecar: bool = True,
    data_dir: Path | None = None,
    engagement_id: str = "",
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """只读解析办公/文本/PDF 文档并全量脱敏 PII 与密钥，输出结构化 Markdown 预览与分块摘要。"""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise DoclingBridgeError("invalid", "文档内容必须是字节流")
    data = bytes(raw_bytes)
    if not data:
        raise DoclingBridgeError("invalid", "文档内容不能为空")
    if len(data) > MAX_DOC_UPLOAD_BYTES:
        raise DoclingBridgeError("payload_too_large", "文档体积超过 20 MiB 上限")

    clean_name, ext = _clean_filename(filename)
    source_sha = hashlib.sha256(data).hexdigest()

    parser_backend = "stdlib_fallback"
    raw_md = ""
    sections_count = 1
    if prefer_sidecar:
        sidecar_res = _try_docling_sidecar(
            data,
            clean_name,
            data_level=data_level,
            data_dir=data_dir,
            engagement_id=engagement_id,
            env=env,
        )
        if sidecar_res is not None:
            raw_md, sections_count = sidecar_res
            parser_backend = "docling_mit"

    if parser_backend != "docling_mit":
        if ext in (".md", ".txt", ".csv"):
            raw_md = data.decode("utf-8", errors="replace")
            sections_count = max(1, raw_md.count("\n#") + 1)
        elif ext == ".json":
            try:
                parsed = json.loads(data.decode("utf-8"))
                raw_md = "```json\n" + json.dumps(parsed, ensure_ascii=False, indent=2)[:MAX_PREVIEW_CHARS] + "\n```"
            except (UnicodeDecodeError, ValueError) as exc:
                raise DoclingBridgeError("corrupt_document", "JSON 文档格式非法") from exc
            sections_count = 1
        elif ext == ".docx":
            raw_md, sections_count = _extract_docx_markdown(data)
        elif ext == ".xlsx":
            raw_md, sections_count = _extract_xlsx_markdown(data)
        elif ext == ".pptx":
            raw_md, sections_count = _extract_pptx_markdown(data)
        elif ext == ".pdf":
            raw_md, sections_count = _extract_pdf_fallback(data)

    # 先扫描原始文本统计 PII 命中类型，再做全量脱敏与执行层间接提示注入中和（绝不输出任何原文 PII）
    pii_kinds = security_primitives.scan_string_for_pii_or_secret(raw_md)
    scrubbed_md = security_primitives.scrub_text_pii_and_secrets(raw_md, max_len=MAX_PREVIEW_CHARS)
    inj_res = edge_bridge.scan_and_neutralize_text(scrubbed_md, source="docling")
    guarded_md = str(inj_res["text"])
    chunks = _chunk_markdown(guarded_md)
    output_sha = hashlib.sha256(guarded_md.encode("utf-8")).hexdigest()

    return {
        "ok": True,
        "parser_backend": parser_backend,
        "filename": clean_name,
        "extension": ext,
        "bytes": len(data),
        "source_sha256": source_sha,
        "output_sha256": output_sha,
        "sections_count": sections_count,
        "chunks_count": len(chunks),
        "chunks": chunks,
        "markdown_preview": guarded_md,
        "pii_scrubbed": True,
        "pii_detected_kinds": sorted(set(pii_kinds)),
        "injection_guard": inj_res["injection_guard"],
    }


def parse_document_readonly(
    file_path: Path,
    *,
    data_level: str = "L2",
    prefer_sidecar: bool = True,
    data_dir: Path | None = None,
    engagement_id: str = "",
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """从本地只读文件路径解析文档。"""
    p = Path(file_path)
    if not p.is_file():
        raise DoclingBridgeError("not_found", "目标文档文件不存在")
    if p.stat().st_size > MAX_DOC_UPLOAD_BYTES:
        raise DoclingBridgeError("payload_too_large", "文档体积超过 20 MiB 上限")
    return parse_document_bytes(
        p.read_bytes(),
        p.name,
        data_level=data_level,
        prefer_sidecar=prefer_sidecar,
        data_dir=data_dir,
        engagement_id=engagement_id,
        env=env,
    )


__all__ = [
    "DOCLING_URL_ENV",
    "MAX_DOC_UPLOAD_BYTES",
    "SUPPORTED_EXTENSIONS",
    "DoclingBridgeError",
    "docling_status",
    "parse_document_bytes",
    "parse_document_readonly",
]
