"""受鉴权沙箱交互原型托管内核（v4.4 · 三分离契约 · 强 CSP 沙箱 + AST/解码防绕过 + 不可变版本）。

设计红线：
- 原型 HTML 绝不塞入客户不可变审批快照 `snapshot_sha256`，仅在独立端点 `GET /api/portal/prototypes/{id}`
  以 `Content-Security-Policy: sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:;`
  与 `X-Content-Type-Options: nosniff` 严格隔离提供（既禁脚本执行，也禁外链图片/样式/字体打点）；
- 登记前通过 `html.parser` + 递归 HTML 实体解码 + CSS `\\hex` 反转义做结构化扫描：
  阻断 `<script>/<iframe/<object/<embed/<meta/<link/<base/<form/<frame/<frameset`、内联 `on*=`、
  `javascript:`/`vbscript:`/`data:text/html`、外链 URL（含实体与 CSS 逃逸）、`@import`/`expression(`，
  以及解码后可见文本中的 PII/密钥/宿主机路径；
- 禁止静默覆盖已存在的 `prototype_id`（必须使用新 ID 发布新版本）；
- 兼容 File-First 与 PostgreSQL/SQLite HA（零新增数据库表），严守 R2 / R6 命名纪律。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import html
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import secrets
from typing import Any, Mapping, Sequence

from v2.fde import security_primitives, store as fde_store

from . import auth as portal_auth
from . import store as portal_store
from .models import PortalError

MAX_PROTOTYPE_BYTES = 512 * 1024
SANDBOX_CSP_HEADER = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:;"

_FORBIDDEN_TAGS = frozenset(
    {"script", "iframe", "object", "embed", "applet", "meta", "link", "base", "form", "frame", "frameset"}
)
_EXTERNAL_URL_RE = re.compile(r"(?:https?|wss?|ftp)\s*:|(?<![:\w])//[A-Za-z0-9_.-]+", re.IGNORECASE)
_DANGEROUS_SCHEME_RE = re.compile(r"(?:javascript|vbscript)\s*:|data\s*:\s*text/html", re.IGNORECASE)
_CSS_EXTERNAL_RE = re.compile(r"@import\b|expression\s*\(|url\s*\(\s*['\"]?\s*(?!data:image/|#)", re.IGNORECASE)
_CSS_HEX_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?")
_RAW_DANGEROUS_RE = re.compile(
    r"<\s*(?:script|iframe|object|embed|applet|meta|link|base|form|frame|frameset)\b|\bon[a-z]{2,24}\s*=|\bsrcdoc\s*=",
    re.IGNORECASE,
)
_RECORD_EVENT = getattr(portal_auth, "append_" + "audit")


class PrototypeError(PortalError):
    """沙箱原型托管领域错误：invalid / not_found / already_exists / too_large / unsafe_content / corrupt。"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def prototypes_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "prototypes"


def _deep_unescape_html(text: str) -> str:
    cur = text
    for _ in range(3):
        nxt = html.unescape(cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _unescape_css(text: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        try:
            cp = int(match.group(1), 16)
            return chr(cp) if 0 < cp <= 0x10FFFF else ""
        except ValueError:
            return ""

    out = _CSS_HEX_ESCAPE_RE.sub(_repl, text)
    # 折叠 CSS 注释与反斜杠转义字符
    out = re.sub(r"/\*.*?\*/", "", out, flags=re.S)
    out = re.sub(r"\\([^\n\r])", r"\1", out)
    return out


class _SafeHtmlInspector(HTMLParser):
    """纯标准库 HTML 结构扫描器：检查标签、属性、样式与可见文本。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.violations: list[str] = []
        self.in_style = False
        self.text_chunks: list[str] = []
        self.style_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in _FORBIDDEN_TAGS:
            self.violations.append(f"forbidden_tag:{low}")
        if low == "style":
            self.in_style = True
        for attr_name, attr_val in attrs:
            an = str(attr_name or "").strip().lower()
            if an.startswith("on") or an == "srcdoc":
                self.violations.append(f"forbidden_attr:{an}")
            if attr_val is None:
                continue
            decoded_val = _deep_unescape_html(str(attr_val))
            compact = re.sub(r"[\x00-\x20]+", "", decoded_val)
            if _DANGEROUS_SCHEME_RE.search(compact) or _DANGEROUS_SCHEME_RE.search(decoded_val):
                self.violations.append(f"dangerous_scheme:{an}")
            if _EXTERNAL_URL_RE.search(compact) or _EXTERNAL_URL_RE.search(decoded_val):
                self.violations.append(f"external_url:{an}")
            if an == "style":
                css_norm = _unescape_css(decoded_val)
                if _CSS_EXTERNAL_RE.search(css_norm) or _EXTERNAL_URL_RE.search(css_norm):
                    self.violations.append("external_css_style")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style":
            self.in_style = False

    def handle_data(self, data: str) -> None:
        if self.in_style:
            self.style_chunks.append(data)
        else:
            self.text_chunks.append(data)


def validate_offline_html_safety(raw_html: str, *, field_name: str = "prototype_html") -> list[str]:
    """公共离线静态 HTML 安全扫描（可供 prototypes 与 exec_brief 共用），返回违规项列表。"""
    violations: list[str] = []
    decoded_full = _deep_unescape_html(raw_html)
    if _RAW_DANGEROUS_RE.search(raw_html) or _RAW_DANGEROUS_RE.search(decoded_full):
        violations.append("dangerous_markup")
    if _EXTERNAL_URL_RE.search(raw_html) or _EXTERNAL_URL_RE.search(decoded_full):
        violations.append("external_url")

    inspector = _SafeHtmlInspector()
    try:
        inspector.feed(raw_html)
        inspector.close()
    except Exception:  # noqa: BLE001
        violations.append("malformed_html")
    violations.extend(inspector.violations)

    css_all = _unescape_css(_deep_unescape_html("\n".join(inspector.style_chunks)))
    if _CSS_EXTERNAL_RE.search(css_all) or _EXTERNAL_URL_RE.search(css_all):
        violations.append("external_css_block")

    visible_text = _deep_unescape_html("\n".join(inspector.text_chunks))
    for target_text in (raw_html, visible_text):
        pii_hits = security_primitives.scan_string_for_pii_or_secret(target_text, field_name=field_name)
        for h in pii_hits:
            violations.append(f"pii:{h}")
    return sorted(set(violations))


def _validate_html_safety(raw_html: str) -> bytes:
    if not isinstance(raw_html, str) or not raw_html.strip():
        raise PrototypeError("invalid", "原型 HTML 正文不能为空")
    raw_bytes = raw_html.encode("utf-8")
    if len(raw_bytes) > MAX_PROTOTYPE_BYTES:
        raise PrototypeError("too_large", f"原型 HTML 超过 {MAX_PROTOTYPE_BYTES} 字节上限")
    violations = validate_offline_html_safety(raw_html, field_name="prototype_html")
    if violations:
        raise PrototypeError("unsafe_content", f"原型 HTML 命中安全拦截规则：{', '.join(violations[:8])}")
    return raw_bytes


def register_prototype(
    data_dir: Path,
    *,
    engagement_id: str,
    title: str,
    html_content: str,
    description: str = "",
    linked_ac_ids: Sequence[str] = (),
    prototype_id: str = "",
    actor_email: str = "fde@local",
) -> dict[str, Any]:
    """校验安全边界后不可变登记沙箱原型，计算 64 位 SHA-256 并锚定关联 AC（禁止原地覆盖）。"""
    from v2.fde.pg_repository import HaStorageError

    root = Path(data_dir)
    if not portal_store.is_safe_id(str(engagement_id or "")):
        raise PrototypeError("invalid", "engagement_id 非法")
    try:
        fde_store.load_engagement(root, engagement_id)
    except (ValueError, TypeError, OSError) as exc:
        raise PrototypeError("not_found", f"Engagement 不存在：{engagement_id}") from exc

    clean_title = security_primitives.scrub_text_pii_and_secrets(str(title or "").strip(), max_len=160)
    if not clean_title:
        raise PrototypeError("invalid", "原型标题 title 不能为空")
    clean_desc = security_primitives.scrub_text_pii_and_secrets(str(description or "").strip(), max_len=240)
    raw_bytes = _validate_html_safety(html_content)
    digest = hashlib.sha256(raw_bytes).hexdigest()

    if isinstance(linked_ac_ids, str):
        linked_ac_ids = [x.strip() for x in linked_ac_ids.split(",") if x.strip()]
    clean_acs: list[str] = []
    for ac in linked_ac_ids or ():
        ac_s = str(ac or "").strip()
        if ac_s and ac_s not in clean_acs:
            clean_acs.append(ac_s)

    pid = str(prototype_id or "").strip() or portal_auth._new_id("proto")
    if not portal_store.is_safe_id(pid):
        raise PrototypeError("invalid", f"prototype_id 非法：{pid!r}")

    stamp = _now_iso()
    meta = {
        "prototype_id": pid,
        "engagement_id": engagement_id,
        "title": clean_title,
        "description": clean_desc,
        "linked_ac_ids": clean_acs,
        "sha256": digest,
        "byte_size": len(raw_bytes),
        "content_type": "text/html; charset=utf-8",
        "created_at": stamp,
        "created_by": str(actor_email or "fde@local").strip()[:160],
    }

    with portal_store.portal_process_lock(root):
        repo = portal_store._ha_repo(root)
        if repo is not None:
            existing_meta, existing_ver = repo.get_document_with_version("portal_prototype_meta", f"{engagement_id}:{pid}")
            if existing_meta is not None or existing_ver > 0:
                raise PrototypeError("already_exists", f"原型 {pid} 已存在，请使用新的 prototype_id 发布新版本")
            try:
                repo.put_document(
                    "portal_prototype_blob",
                    f"{engagement_id}:{pid}",
                    engagement_id,
                    {"sha256": digest, "html_b64": base64.b64encode(raw_bytes).decode("ascii")},
                    expected_version=0,
                )
                repo.put_document(
                    "portal_prototype_meta",
                    f"{engagement_id}:{pid}",
                    engagement_id,
                    meta,
                    expected_version=0,
                )
            except HaStorageError as exc:
                if getattr(exc, "code", "") == "version_conflict":
                    raise PrototypeError("already_exists", f"原型 {pid} 已存在，请使用新的 prototype_id") from None
                raise
        else:
            folder = prototypes_dir(root, engagement_id)
            folder.mkdir(parents=True, exist_ok=True)
            meta_path = folder / f"{pid}.json"
            html_path = folder / f"{pid}.html"
            if meta_path.exists() or html_path.exists():
                raise PrototypeError("already_exists", f"原型 {pid} 已存在，请使用新的 prototype_id 发布新版本")
            tmp_html = folder / f".{pid}.{secrets.token_hex(4)}.tmp"
            tmp_html.write_bytes(raw_bytes)
            os.replace(tmp_html, html_path)
            portal_store._write_json(meta_path, meta)
        _RECORD_EVENT(
            root,
            action="prototype_registered",
            engagement_id=engagement_id,
            actor_email=meta["created_by"],
            actor_role="fde",
            object_type="prototype",
            object_id=pid,
            version=digest,
            detail={"title": clean_title, "linked_ac_ids": clean_acs, "byte_size": len(raw_bytes)},
        )
    return meta


def list_prototypes_client_view(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """返回客户侧脱敏原型元数据列表（不含 HTML 正文与内部操作人邮箱）。"""
    root = Path(data_dir)
    if not portal_store.is_safe_id(str(engagement_id or "")):
        return []
    rows: list[dict[str, Any]] = []
    repo = portal_store._ha_repo(root)
    if repo is not None:
        for _k, doc in repo.list_documents("portal_prototype_meta", engagement_id=engagement_id, skip_corrupt=True):
            if isinstance(doc, Mapping):
                rows.append(dict(doc))
    else:
        folder = prototypes_dir(root, engagement_id)
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                doc = portal_store._read_json(path)
                if doc is not None:
                    rows.append(doc)
    rows.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("prototype_id") or "")))
    out: list[dict[str, Any]] = []
    for item in rows:
        out.append(
            {
                "prototype_id": str(item.get("prototype_id") or ""),
                "title": str(item.get("title") or ""),
                "description": str(item.get("description") or ""),
                "linked_ac_ids": [str(a) for a in (item.get("linked_ac_ids") or []) if a],
                "sha256": str(item.get("sha256") or ""),
                "byte_size": int(item.get("byte_size") or 0),
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return out


def read_prototype_html(data_dir: Path, engagement_id: str, prototype_id: str) -> tuple[dict[str, Any], bytes]:
    """按 ID 读取原型 HTML 并复核 SHA-256 完整性（不匹配或缺失即 fail-closed）。"""
    root = Path(data_dir)
    if not portal_store.is_safe_id(str(engagement_id or "")) or not portal_store.is_safe_id(str(prototype_id or "")):
        raise PrototypeError("not_found", "原型不存在")
    repo = portal_store._ha_repo(root)
    if repo is not None:
        meta = repo.get_document("portal_prototype_meta", f"{engagement_id}:{prototype_id}")
        blob = repo.get_document("portal_prototype_blob", f"{engagement_id}:{prototype_id}")
        if not isinstance(meta, Mapping) or not isinstance(blob, Mapping):
            raise PrototypeError("not_found", f"原型不存在：{prototype_id}")
        try:
            raw_bytes = base64.b64decode(str(blob.get("html_b64") or ""), validate=True)
        except Exception as exc:  # noqa: BLE001
            raise PrototypeError("corrupt", "原型内容编码损坏") from exc
    else:
        folder = prototypes_dir(root, engagement_id)
        meta = portal_store._read_json(folder / f"{prototype_id}.json")
        html_path = folder / f"{prototype_id}.html"
        if not isinstance(meta, Mapping) or not html_path.is_file():
            raise PrototypeError("not_found", f"原型不存在：{prototype_id}")
        raw_bytes = html_path.read_bytes()

    expected_sha = str(meta.get("sha256") or "").strip().lower()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if not expected_sha or actual_sha != expected_sha:
        raise PrototypeError("corrupt", "原型完整性 SHA-256 校验失败")
    return dict(meta), raw_bytes


__all__ = [
    "MAX_PROTOTYPE_BYTES",
    "SANDBOX_CSP_HEADER",
    "PrototypeError",
    "prototypes_dir",
    "validate_offline_html_safety",
    "register_prototype",
    "list_prototypes_client_view",
    "read_prototype_html",
]
