"""严格只读零抄表仓库摄取引擎（v2.0.0 · 复用 local_readonly_tools 安全囚禁边界）。

安全与人机边界（fail-closed）：
1. **绝对只读目标仓库**：永不写入、修改或删除目标目录任何文件；
2. **复用唯一密钥/敏感目录黑名单**：直接调用 ``local_readonly_tools`` 的目录屏蔽集
   （``.git`` / ``node_modules`` / ``.venv`` / ``.ssh`` 等）与敏感文件规则
   （``.env*`` / ``*.key`` / ``*.pem`` / ``*secret*`` / ``*password*`` / ``credentials*`` / ``console.token``），
   并拒绝任何指向工作区外的符号链接逃逸；
3. **Human-in-the-Loop**：
   - ``apply=False`` 纯预览，零落盘；
   - ``apply=True`` 仅将去重后的 ``raw_sources``、``assumptions``、``open_questions`` 与
     ``read_only`` 级别 ``system_interfaces`` 候选写入 ``context-ledger.json``，
     **绝不自动创建/锁定 ARD，绝不自动通过 Evidence**。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from . import context_ledger, edge_bridge, local_readonly_tools, store, writer as fde_writer

MAX_SCAN_FILES = 600
MAX_DOC_BYTES = 256 * 1024
MAX_RECEIPT_JSON_BYTES = 2 * 1024 * 1024
MAX_TOTAL_JSON_BYTES = 16 * 1024 * 1024
MAX_EXCERPT_CHARS = 360

_DOC_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".txt", ".rst"})
_OPEN_QUESTION_RE = re.compile(r"(?:待确认|TBD|TODO|OPEN QUESTION|[?？]$)", re.IGNORECASE)
_AC_LINE_RE = re.compile(r"^(?:[-*]\s*(?:\[[ xX]\]\s*)?)?(AC-[A-Za-z0-9._-]{1,24})\s*[:：\-—]\s*(.+)$")
_SCENARIO_HEADING_RE = re.compile(r"^#{3,4}\s+Scenario\s*[:：]\s*(.+)$", re.IGNORECASE)
_INTERFACE_HINT_RE = re.compile(
    r"(?:openapi|swagger|mcp|routes?|endpoints?|api[_-]?spec|graphql|schema\.json)",
    re.IGNORECASE,
)


class RepoIntakeError(ValueError):
    """只读仓库摄取校验或安全边界错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _is_blocked_dir(name: str) -> bool:
    low = name.strip().lower()
    # 精确匹配屏蔽目录（不再用 startswith(".git") 误伤 .github）
    return low in local_readonly_tools._BLOCKED_DIR_NAMES


def _is_sensitive_file(path: Path) -> bool:
    name = path.name
    low = name.lower()
    if low in local_readonly_tools._SENSITIVE_EXACT_NAMES:
        return True
    if low == ".env" or low.startswith(".env."):
        # 仅允许明显的模板示例（如 .env.example / .env.sample / .env.template）
        if not any(low.endswith(safe) for safe in (".example", ".sample", ".template")):
            return True
    if any(low.endswith(sfx) for sfx in local_readonly_tools._SENSITIVE_SUFFIXES):
        return True
    if local_readonly_tools._SENSITIVE_NAME_RE.search(name):
        return True
    # 拒绝数据库导出/二进制大库文件
    if low.endswith((".db", ".sqlite", ".sqlite3", ".dump", ".bak", ".sql.gz")):
        return True
    return False


def _is_sensitive_relpath(rel_posix: str) -> bool:
    """对解析后的真实相对路径逐段复检（拦截仓内符号链接 docs/leak.md -> ../.env 或 .git/...）。"""
    parts = [p for p in Path(rel_posix).parts if p not in ("", ".")]
    if not parts:
        return True
    for seg in parts[:-1]:
        if _is_blocked_dir(seg):
            return True
    return _is_sensitive_file(Path(parts[-1]))


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _extract_doc_signals(rel_path: str, text: str) -> tuple[str, list[dict[str, str]], list[str]]:
    lines = [line.rstrip() for line in text.splitlines()]
    non_empty = [line.strip() for line in lines if line.strip()]
    excerpt = "\n".join(non_empty[:6])[:MAX_EXCERPT_CHARS]

    ac_drafts: list[dict[str, str]] = []
    questions: list[str] = []
    seen_ac: set[str] = set()
    seen_q: set[str] = set()

    for line in lines[:400]:
        stripped = line.strip()
        if not stripped:
            continue
        m_ac = _AC_LINE_RE.match(stripped)
        if m_ac:
            ac_id = m_ac.group(1).strip()
            stmt = m_ac.group(2).strip()
            if ac_id not in seen_ac and stmt:
                seen_ac.add(ac_id)
                ac_drafts.append(
                    {
                        "ac_id": ac_id,
                        "statement": stmt[:240],
                        "verification": f"核对来源文档 {rel_path} 并补充可执行断言",
                        "source_ref": rel_path,
                    }
                )
            continue
        m_sc = _SCENARIO_HEADING_RE.match(stripped)
        if m_sc:
            title = m_sc.group(1).strip()
            key = f"SPEC:{title[:60]}"
            if key not in seen_ac and len(ac_drafts) < 12:
                seen_ac.add(key)
                ac_drafts.append(
                    {
                        "ac_id": f"AC-{len(ac_drafts) + 1}",
                        "statement": title[:240],
                        "verification": f"按 {rel_path} Scenario 场景运行确定性验证",
                        "source_ref": rel_path,
                    }
                )
            continue
        if (
            len(questions) < 6
            and 6 <= len(stripped) <= 220
            and not stripped.startswith(("```", "|", "http://", "https://"))
            and _OPEN_QUESTION_RE.search(stripped)
        ):
            clean_q = stripped.lstrip("-*#> ").strip()
            if clean_q and clean_q not in seen_q:
                seen_q.add(clean_q)
                questions.append(f"[{rel_path}] {clean_q[:200]}")

    return excerpt, ac_drafts, questions


def _parse_junit_xml(rel_path: str, raw: bytes) -> dict[str, Any] | None:
    try:
        # 全量字节（覆盖 UTF-8 及 UTF-16 LE/BE）拒绝 DOCTYPE/ENTITY，防前导注释或编码绕过（Claude/DSH P2）
        low_raw = raw.lower()
        if b"<!doctype" in low_raw or b"<!entity" in low_raw:
            return None
        for enc in ("utf-8", "utf-16-le", "utf-16-be"):
            try:
                decoded = raw.decode(enc, errors="ignore").upper()
            except UnicodeError:
                continue
            if "<!DOCTYPE" in decoded or "<!ENTITY" in decoded:
                return None
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError):
        return None

    suites = [root] if root.tag.endswith("testsuite") else list(root.iter("testsuite"))
    if not suites:
        return None
    total = failures = errors = skipped = 0
    for suite in suites:
        try:
            total += int(suite.attrib.get("tests") or 0)
            failures += int(suite.attrib.get("failures") or 0)
            errors += int(suite.attrib.get("errors") or 0)
            skipped += int(suite.attrib.get("skipped") or 0)
        except ValueError:
            continue
    if total <= 0:
        return None
    passed = max(0, total - failures - errors - skipped)
    return {
        "kind": "eval",
        "ref": rel_path,
        "sha256": _sha256_bytes(raw),
        "summary": f"JUnit 报告：total={total}, passed={passed}, failed={failures + errors}, skipped={skipped}",
        "total": total,
        "passed": passed,
        "failed": failures + errors,
    }


def _detect_external_receipt(rel_path: str, raw: bytes) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    sv = str(parsed.get("schema_version") or "").strip()
    tool = str(parsed.get("tool") or parsed.get("producer") or "").strip().lower()
    if sv == "1.0" and (
        "zhclean" in tool
        or ("quality_gate" in parsed and "input_sha256" in parsed)
        or str(parsed.get("receipt_type") or "").lower() == "data_quality"
    ):
        return {
            "receipt_kind": "data_quality",
            "ref": rel_path,
            "sha256": _sha256_bytes(raw),
            "bytes_size": len(raw),
            "summary": f"检测到 DataQualityReceipt v1.0 候选（{rel_path}，可一键走外部回执验真导入）",
        }
    if sv == "1.0" and (
        "zh-agent-bench" in tool
        or ("benchmark_id" in parsed and "scores" in parsed)
        or ("agent_id" in parsed and "task_results" in parsed)
        or str(parsed.get("receipt_type") or "").lower() == "vendor_eval"
    ):
        return {
            "receipt_kind": "vendor_eval",
            "ref": rel_path,
            "sha256": _sha256_bytes(raw),
            "bytes_size": len(raw),
            "summary": f"检测到 VendorEvalReceipt v1.0 候选（{rel_path}，可一键走外部回执验真导入）",
        }
    return None


def _is_priority_doc(rel_posix: str, name_low: str) -> bool:
    if name_low.startswith(("readme", "prd", "ard", "spec", "changelog", "architecture", "design")):
        return True
    parts_low = [p.lower() for p in Path(rel_posix).parts]
    if "openspec" in parts_low and name_low in ("spec.md", "proposal.md", "design.md"):
        return True
    # 兼容标准 SDD 文档布局：docs/PRD.md、docs/specs/F001-*/{spec,plan,tasks}.md、docs/architecture/、docs/verification/
    if parts_low and parts_low[0] == "docs" and len(parts_low) <= 4:
        return True
    return False


def intake_repo(
    data_dir: Path,
    engagement_id: str,
    repo_path: str | Path,
    *,
    apply: bool = False,
    actor: str = "fde@local",
    max_files: int = MAX_SCAN_FILES,
) -> dict[str, Any]:
    """只读扫描目标本地代码库，产出上下文/ARD/证据/外部回执候选草稿（默认仅预览，不落盘）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise RepoIntakeError("invalid", str(exc)) from exc
    if not store.engagement_exists(Path(data_dir), eid):
        raise RepoIntakeError("not_found", f"Engagement 不存在：{eid}")

    raw_repo = str(repo_path or "").strip()
    if not raw_repo:
        raise RepoIntakeError("invalid", "repo_path 不能为空")
    target = Path(raw_repo)
    if not target.exists() or not target.is_dir():
        raise RepoIntakeError("not_found", f"目标仓库目录不存在或不是目录：{raw_repo}")
    root = target.resolve()
    cap = max(10, min(int(max_files or MAX_SCAN_FILES), 1200))

    scanned_files = 0
    skipped_sensitive = 0
    skipped_symlink = 0
    total_json_bytes = 0
    raw_sources_draft: list[dict[str, Any]] = []
    ard_ac_drafts: list[dict[str, str]] = []
    evidence_drafts: list[dict[str, Any]] = []
    external_receipt_candidates: list[dict[str, Any]] = []
    system_interface_candidates: list[dict[str, str]] = []
    open_questions_draft: list[str] = []

    seen_ac_ids: set[str] = set()
    seen_ac_stmts: set[str] = set()
    seen_questions: set[str] = set()
    seen_interfaces: set[str] = set()
    injection_stats: dict[str, Any] = {
        "scanned_docs": 0,
        "blocked_sanitized_docs": 0,
        "warn_docs": 0,
        "sanitized_elements": 0,
        "flagged_refs": [],
    }

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        # 原地裁剪敏感/依赖目录，并对每个子目录无条件 resolve() 防 Windows junction 逃逸（DSH P0-1）
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if _is_blocked_dir(d):
                skipped_sensitive += 1
                continue
            cand = Path(dirpath) / d
            try:
                resolved = cand.resolve()
                is_link_or_junction = cand.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(cand))
                if not resolved.is_relative_to(root):
                    skipped_symlink += 1
                    continue
                if is_link_or_junction:
                    rel_dir = resolved.relative_to(root).as_posix()
                    if any(_is_blocked_dir(seg) for seg in Path(rel_dir).parts):
                        skipped_sensitive += 1
                        continue
            except OSError:
                skipped_symlink += 1
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if scanned_files >= cap:
                break
            fpath = Path(dirpath) / fname
            try:
                resolved_file = fpath.resolve()
                if not resolved_file.is_relative_to(root):
                    skipped_symlink += 1
                    continue
                resolved_rel = resolved_file.relative_to(root).as_posix()
            except OSError:
                skipped_symlink += 1
                continue
            # Claude P0-2：对链接名与解析后真实路径双重复检敏感文件黑名单（拦截 docs/leak.md -> ../.env）
            if _is_sensitive_file(fpath) or _is_sensitive_file(resolved_file) or _is_sensitive_relpath(resolved_rel):
                skipped_sensitive += 1
                continue

            scanned_files += 1
            rel_posix = fpath.relative_to(root).as_posix()
            name_low = fname.lower()
            suffix_low = fpath.suffix.lower()

            try:
                st = resolved_file.stat()
            except OSError:
                continue
            size = int(st.st_size)

            # 1) 文档与 Spec 扫描
            if suffix_low in _DOC_EXTENSIONS and size <= MAX_DOC_BYTES and _is_priority_doc(rel_posix, name_low):
                try:
                    raw = resolved_file.read_bytes()
                    text = raw.decode("utf-8", errors="replace")
                except OSError:
                    continue
                inj_res = edge_bridge.scan_and_neutralize_text(text, source="repo_intake")
                inj_info = inj_res["injection_guard"]
                injection_stats["scanned_docs"] += 1
                injection_stats["sanitized_elements"] += int(inj_info.get("sanitized_elements") or 0)
                if inj_info.get("verdict") == "blocked_sanitized":
                    injection_stats["blocked_sanitized_docs"] += 1
                    if len(injection_stats["flagged_refs"]) < 20:
                        injection_stats["flagged_refs"].append({"ref": rel_posix, "verdict": "blocked_sanitized"})
                elif inj_info.get("verdict") == "warn":
                    injection_stats["warn_docs"] += 1
                    if len(injection_stats["flagged_refs"]) < 20:
                        injection_stats["flagged_refs"].append({"ref": rel_posix, "verdict": "warn"})
                excerpt, acs, qs = _extract_doc_signals(rel_posix, str(inj_res["text"]))
                kind = "spec" if ("openspec" in rel_posix.lower() or "spec" in name_low) else "repo_doc"
                if len(raw_sources_draft) < 40:
                    raw_sources_draft.append(
                        {
                            "kind": kind,
                            "title": fname,
                            "ref": rel_posix,
                            "sha256": _sha256_bytes(raw),
                            "bytes_size": len(raw),
                            "excerpt": excerpt,
                        }
                    )
                for ac in acs:
                    if len(ard_ac_drafts) >= 25:
                        break
                    stmt_norm = ac["statement"].strip().lower()
                    if stmt_norm in seen_ac_stmts:
                        continue
                    seen_ac_stmts.add(stmt_norm)
                    # DSH P1-5：跨多份 spec/PRD 全局去重编号，避免载入新建 ARD 时触发重复 AC id
                    cand_id = ac["ac_id"]
                    if cand_id in seen_ac_ids:
                        idx = len(seen_ac_ids) + 1
                        while f"AC-{idx}" in seen_ac_ids:
                            idx += 1
                        cand_id = f"AC-{idx}"
                    seen_ac_ids.add(cand_id)
                    ard_ac_drafts.append({**ac, "ac_id": cand_id})
                for q in qs:
                    if q not in seen_questions and len(open_questions_draft) < 20:
                        seen_questions.add(q)
                        open_questions_draft.append(q)
                if "test" in name_low and "report" in name_low and len(evidence_drafts) < 20:
                    evidence_drafts.append(
                        {
                            "kind": "report",
                            "ref": rel_posix,
                            "sha256": _sha256_bytes(raw),
                            "summary": f"测试/验证文档候选：{rel_posix}",
                        }
                    )
                continue

            # 2) JUnit XML 测试报告扫描
            if suffix_low == ".xml" and size <= MAX_DOC_BYTES and ("junit" in name_low or "pytest" in name_low or "test" in name_low):
                try:
                    raw = resolved_file.read_bytes()
                except OSError:
                    continue
                junit = _parse_junit_xml(rel_posix, raw)
                if junit and len(evidence_drafts) < 20:
                    evidence_drafts.append(junit)
                continue

            # 3) 外部只读回执候选（zhclean / zh-agent-bench）与接口描述文件（含总 JSON 字节上限防 DoS）
            if suffix_low == ".json" and size <= MAX_RECEIPT_JSON_BYTES:
                if _INTERFACE_HINT_RE.search(rel_posix) and rel_posix not in seen_interfaces and len(system_interface_candidates) < 15:
                    seen_interfaces.add(rel_posix)
                    proto = "mcp" if "mcp" in rel_posix.lower() else "rest"
                    system_interface_candidates.append(
                        {
                            "system_name": root.name,
                            "interface_ref": rel_posix,
                            "protocol": proto,
                            "access_mode": "read_only",
                            "notes": "仓库只读扫描发现接口定义文件（默认按 read_only 登记，写接口须人工补 approval_policy）",
                        }
                    )
                if total_json_bytes + size > MAX_TOTAL_JSON_BYTES:
                    continue
                try:
                    raw = resolved_file.read_bytes()
                except OSError:
                    continue
                total_json_bytes += len(raw)
                rec = _detect_external_receipt(rel_posix, raw)
                if rec and len(external_receipt_candidates) < 20:
                    external_receipt_candidates.append(rec)
                elif Path(rel_posix).parts and Path(rel_posix).parts[0].lower() == "evals" and len(raw_sources_draft) < 40:
                    raw_sources_draft.append(
                        {
                            "kind": "spec",
                            "title": fname,
                            "ref": rel_posix,
                            "sha256": _sha256_bytes(raw),
                            "bytes_size": len(raw),
                            "excerpt": f"Eval 评测套件候选：{rel_posix}（{len(raw)} 字节）",
                        }
                    )
                continue

            if suffix_low in (".yaml", ".yml") and _INTERFACE_HINT_RE.search(rel_posix):
                if rel_posix not in seen_interfaces and len(system_interface_candidates) < 15:
                    seen_interfaces.add(rel_posix)
                    proto = "mcp" if "mcp" in rel_posix.lower() else "rest"
                    system_interface_candidates.append(
                        {
                            "system_name": root.name,
                            "interface_ref": rel_posix,
                            "protocol": proto,
                            "access_mode": "read_only",
                            "notes": "仓库只读扫描发现接口契约（默认只读候选）",
                        }
                    )
        if scanned_files >= cap:
            break

    applied_summary = {
        "raw_sources_added": 0,
        "assumptions_added": 0,
        "open_questions_added": 0,
        "system_interfaces_added": 0,
    }
    if apply:
        for src in raw_sources_draft:
            res = context_ledger.add_raw_source(
                Path(data_dir),
                eid,
                kind=src["kind"],
                title=src["title"],
                ref=src["ref"],
                sha256=src["sha256"],
                bytes_size=src["bytes_size"],
                excerpt=src["excerpt"],
                actor=actor,
                dedupe=True,
            )
            if not res.get("idempotent"):
                applied_summary["raw_sources_added"] += 1
        for ac in ard_ac_drafts[:12]:
            res = context_ledger.add_assumption(
                Path(data_dir),
                eid,
                statement=f"候选验收标准 {ac['ac_id']}（来自 {ac['source_ref']}）：{ac['statement']}",
                verification_plan=ac["verification"],
                linked_ac_ids=[ac["ac_id"]],
                actor=actor,
                dedupe=True,
            )
            if not res.get("idempotent"):
                applied_summary["assumptions_added"] += 1
        for q in open_questions_draft[:12]:
            res = context_ledger.add_open_question(
                Path(data_dir),
                eid,
                question=q,
                owner="client_dri",
                severity="normal",
                actor=actor,
                dedupe=True,
            )
            if not res.get("idempotent"):
                applied_summary["open_questions_added"] += 1
        for ifc in system_interface_candidates[:10]:
            res = context_ledger.add_system_interface(
                Path(data_dir),
                eid,
                system_name=ifc["system_name"],
                interface_ref=ifc["interface_ref"],
                protocol=ifc["protocol"],
                access_mode="read_only",
                notes=ifc["notes"],
                actor=actor,
                dedupe=True,
            )
            if not res.get("idempotent"):
                applied_summary["system_interfaces_added"] += 1

    return {
        "engagement_id": eid,
        "repo_name": root.name,
        "read_only": True,
        "scanned_files_count": scanned_files,
        "skipped_sensitive_count": skipped_sensitive,
        "skipped_symlink_count": skipped_symlink,
        "raw_sources_draft": raw_sources_draft,
        "ard_ac_drafts": ard_ac_drafts,
        "evidence_drafts": evidence_drafts,
        "external_receipt_candidates": external_receipt_candidates,
        "system_interface_candidates": system_interface_candidates,
        "open_questions_draft": open_questions_draft,
        "injection_guard": injection_stats,
        "applied": bool(apply),
        "applied_summary": applied_summary,
    }


def archaeology_intake_and_ard_draft(
    data_dir: Path,
    engagement_id: str,
    repo_path: str | Path,
    *,
    apply: bool = True,
    generate_ard_draft: bool = False,
    actor: str = "fde@local",
    max_files: int = MAX_SCAN_FILES,
) -> dict[str, Any]:
    """闭环 ①：自动只读仓库考古 → 显式 structure_state / evidence_state 三态事实 + 带证据指针的 ARD 草案。

    Human-in-the-Loop 硬红线：
    - 目标工作区 100% 只读，复用敏感文件与符号链接/Junction 逃逸拦截；
    - 仅在 `generate_ard_draft=True` 时生成 `status="draft"` 草案，**绝不自动锁定 ARD**。
    """
    intake = intake_repo(
        Path(data_dir),
        engagement_id,
        repo_path,
        apply=apply,
        actor=actor,
        max_files=max_files,
    )
    eid = intake["engagement_id"]
    raw_sources = intake["raw_sources_draft"]
    ac_drafts = intake["ard_ac_drafts"]
    open_qs = intake["open_questions_draft"]
    ifcs = intake["system_interface_candidates"]
    ev_drafts = intake["evidence_drafts"]

    # 1) 双态判定：structure_state（结构完整度）vs evidence_state（证据确定态）
    if raw_sources and ac_drafts and (ifcs or ev_drafts):
        structure_state = "ready"
    elif raw_sources or ac_drafts or ifcs:
        structure_state = "partial"
    else:
        structure_state = "empty"

    if raw_sources and not open_qs and ac_drafts:
        evidence_state = "confirmed"
    elif raw_sources or ac_drafts:
        evidence_state = "inferred"
    else:
        evidence_state = "unverified"

    # 2) 为发现的来源文档提炼三态标注条目（confirmed / inferred / unverified）
    three_state_items: list[dict[str, Any]] = []
    confirmed_facts_added = 0
    for src in raw_sources[:12]:
        excerpt_one_line = " ".join(str(src.get("excerpt") or "").splitlines()[:2]).strip()[:220]
        statement = f"[只读考古:{src['ref']}] {excerpt_one_line or src['title']}"
        three_state_items.append(
            {
                "kind": "fact",
                "evidence_state": "confirmed",
                "statement": statement,
                "source_ref": src["ref"],
                "sha256": src["sha256"],
            }
        )
        if apply and excerpt_one_line:
            res = context_ledger.add_business_fact(
                Path(data_dir),
                eid,
                category="workflow" if src.get("kind") == "spec" else "business_rule",
                statement=statement,
                source_refs=[src["ref"]],
                linked_ac_ids=[a["ac_id"] for a in ac_drafts if a.get("source_ref") == src["ref"]][:4],
                actor=actor,
                dedupe=True,
            )
            if not res.get("idempotent"):
                confirmed_facts_added += 1

    for ac in ac_drafts[:12]:
        three_state_items.append(
            {
                "kind": "assumption",
                "evidence_state": "inferred",
                "statement": f"{ac['ac_id']}: {ac['statement']}",
                "source_ref": ac["source_ref"],
            }
        )
    for q in open_qs[:12]:
        three_state_items.append(
            {
                "kind": "open_question",
                "evidence_state": "unverified",
                "statement": q,
                "source_ref": "",
            }
        )

    # 3) 组装带证据来源指针的 ARD 草案（绝不自动锁版）
    eng = store.load_engagement(Path(data_dir), eid)
    source_refs = [s["ref"] for s in raw_sources[:6]]
    draft_acceptance = [
        {
            "ac_id": ac["ac_id"],
            "statement": ac["statement"],
            "verification": ac["verification"],
            "owner": "fde",
            "source_ref": ac["source_ref"],
        }
        for ac in ac_drafts[:12]
    ]
    if not draft_acceptance:
        draft_acceptance = [
            {
                "ac_id": "AC-1",
                "statement": f"针对 {intake['repo_name']} 核心交付路径补齐可量化验收断言与确定性验证证据",
                "verification": "人工核对只读考古来源后补充可执行评测脚本",
                "owner": "fde",
                "source_ref": source_refs[0] if source_refs else intake["repo_name"],
            }
        ]

    ard_draft_payload: dict[str, Any] = {
        "engagement_id": eid,
        "problem": (
            f"基于对只读仓库 {intake['repo_name']} 的自动考古（扫描 {intake['scanned_files_count']} 文件，"
            f"提取 {len(raw_sources)} 份原始资料与 {len(ifcs)} 个接口边界），围绕「{eng.title}」收敛可验证交付契约。"
        ),
        "scope": (
            f"覆盖来源文档：{', '.join(source_refs) if source_refs else intake['repo_name']}；"
            f"聚焦已识别接口与 {len(draft_acceptance)} 项候选验收标准。"
        ),
        "non_goals": [
            "不绕过审批对客户生产环境执行未授权写操作",
            "不跳过人类复核直接锁定 ARD 或对外签认",
        ],
        "assumptions": [
            {
                "text": f"候选来源 {s['ref']}（sha256={s['sha256'][:12]}）代表当前最新业务口径",
                "owner": "client_dri",
                "validate_by": "ARD 锁定前人工复核",
                "source_ref": s["ref"],
            }
            for s in raw_sources[:4]
        ],
        "acceptance": draft_acceptance,
        "structure_state": structure_state,
        "evidence_state": evidence_state,
        "requires_human_lock": True,
    }

    created_ard: dict[str, Any] | None = None
    if generate_ard_draft:
        try:
            ard_obj = fde_writer.create_ard(
                Path(data_dir),
                eid,
                problem=ard_draft_payload["problem"],
                scope=ard_draft_payload["scope"],
                non_goals=ard_draft_payload["non_goals"],
                assumptions=[
                    {
                        "text": a["text"],
                        "owner": a["owner"],
                        "validate_by": a["validate_by"],
                    }
                    for a in ard_draft_payload["assumptions"]
                ],
                acceptance=[
                    {
                        "ac_id": a["ac_id"],
                        "statement": a["statement"],
                        "verification": a["verification"],
                        "owner": a["owner"],
                    }
                    for a in draft_acceptance
                ],
            )
            created_ard = ard_obj.as_dict()
        except fde_writer.FdeWriteError as exc:
            raise RepoIntakeError(exc.code, str(exc)) from exc

    return {
        "engagement_id": eid,
        "repo_name": intake["repo_name"],
        "read_only": True,
        "structure_state": structure_state,
        "evidence_state": evidence_state,
        "scanned_files_count": intake["scanned_files_count"],
        "skipped_sensitive_count": intake["skipped_sensitive_count"],
        "skipped_symlink_count": intake["skipped_symlink_count"],
        "three_state_items": three_state_items,
        "confirmed_facts_added": confirmed_facts_added,
        "applied": bool(apply),
        "applied_summary": {
            **intake["applied_summary"],
            "confirmed_facts_added": confirmed_facts_added,
        },
        "ard_draft": ard_draft_payload,
        "created_ard": created_ard,
        "intake_result": intake,
    }


__all__ = [
    "MAX_SCAN_FILES",
    "RepoIntakeError",
    "intake_repo",
    "archaeology_intake_and_ard_draft",
]
