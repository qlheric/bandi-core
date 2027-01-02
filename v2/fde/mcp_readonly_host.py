"""策略收口只读 MCP & 工具执行宿主（v2.5.0 · 统一挂载 Rust 边缘加速 / 只读 SQLite / Git / Docling）。

安全边界（纯 Python 标准库 + `edge_bridge` + `docling_bridge`，严格 fail-closed）：
1. **默认全只读、零写能力**：仅暴露 4 类只读工具（`edge_pii_csv_scan`、`readonly_sqlite_inspect`、
   `readonly_git_inspect`、`readonly_docling_parse`），无任何写文件、写 SQL、删除或任意 Shell 入口；
2. **工作区路径囚禁 + 敏感文件硬拒**：复刻并复用 `local_readonly_tools` 路径安全规则，拒绝 `..`、
   绝对路径、符号链接逃逸及 `.env` / `*.key` / `*.pem` / `console.token` 等凭据文件；
3. **项目密级与插件策略实时钳制**：
   - 自动读取 `engagement.data_level`（L2/L3 严禁外发公网）与 `plugin_mount.load_active_mount`；
   - 若已挂载插件在 `effective_forbidden_actions` 中声明禁用某只读工具或能力，立即 fail-closed 拦截；
4. **每次调用自动产出规范 `ToolReceipt v1.0` 预览信封**：含 `command_digest`、`input_sha256`、
   `artifact_sha256`、`verdict` 与 `pii_scrubbed=True`，零明文 PII/密钥外泄。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from typing import Any, Mapping

from . import docling_bridge
from . import edge_bridge
from . import external_receipts
from . import local_readonly_tools
from . import otel_genai_metrics
from . import plugin_mount
from . import security_primitives
from . import store
from . import wasm_sandbox

MCP_HOST_SCHEMA_VERSION = "bandi-mcp-readonly-host/1.0"
DEFAULT_MAX_SQL_ROWS = 100
HARD_MAX_SQL_ROWS = 500
MAX_GIT_OUTPUT_BYTES = 16 * 1024

_SQL_COMMENT_LINE_RE = re.compile(r"--[^\n]*")
_SQL_COMMENT_BLOCK_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_SQL_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SQL_ALLOWED_STARTS: frozenset[str] = frozenset({"select", "with", "explain"})
_SQL_FORBIDDEN_TOKENS: frozenset[str] = frozenset(
    {
        "insert",
        "update",
        "delete",
        "drop",
        "alter",
        "create",
        "attach",
        "detach",
        "replace",
        "vacuum",
        "reindex",
        "pragma",
        "grant",
        "revoke",
        "truncate",
        "load_extension",
    }
)
_SQLITE_ALLOWED_EXTS: frozenset[str] = frozenset({".db", ".sqlite", ".sqlite3"})

BUILTIN_TOOL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "tool_id": "edge_pii_csv_scan",
        "title": "边缘高速 PII / CSV 预检（Rust / Python）",
        "description": "只读流式扫描目录/文本的 PII、密钥、宿主机路径或 CSV 空值/重复主键（优先 Rust bandi-edge）。",
        "readonly": True,
        "supports_l3_airgap": True,
        "input_schema": {
            "mode": "pii | csv | auto（默认 auto）",
            "rel_path": "工作区相对路径（默认 '.'）",
            "max_rows": "CSV 最大扫描行数（1-500000，默认 50000）",
        },
    },
    {
        "tool_id": "readonly_sqlite_inspect",
        "title": "只读 SQLite 体检与受控查询",
        "description": "以 ?mode=ro 与 PRAGMA query_only=ON 打开隔离库，拦截一切写/DDL SQL，结果自动脱敏且有行数上限。",
        "readonly": True,
        "supports_l3_airgap": True,
        "input_schema": {
            "rel_path": "工作区相对 .db/.sqlite/.sqlite3 路径",
            "action": "schema | query（默认 schema）",
            "sql": "仅允许单条 SELECT/WITH/EXPLAIN 只读查询",
            "max_rows": "返回行数上限（1-500，默认 100）",
        },
    },
    {
        "tool_id": "readonly_git_inspect",
        "title": "只读 Git 状态与变更概览",
        "description": "白名单执行 git status / log / diff --stat，零写仓库风险，输出自动脱敏。",
        "readonly": True,
        "supports_l3_airgap": True,
        "input_schema": {
            "action": "status | log | diff_stat（默认 status）",
            "limit": "log 条数（1-50，默认 10）",
        },
    },
    {
        "tool_id": "readonly_docling_parse",
        "title": "客户办公文档只读解析（Docling MIT / 标准库回退）",
        "description": "只读解析 DOCX/XLSX/PPTX/PDF/MD/CSV 为脱敏 Markdown 预览与 SHA-256 证据分块。",
        "readonly": True,
        "supports_l3_airgap": True,
        "input_schema": {
            "rel_path": "工作区相对文档路径",
        },
    },
    {
        "tool_id": "wasm_sandbox_exec",
        "title": "Rust 零导入燃料计量 WASM 微工具沙箱（v3.0）",
        "description": "在 bandi-edge v2.0.0 零文件系统/零网络/有界内存（≤4MiB）/指令燃料计量 WASM 沙箱中执行工作区内 .wasm 微工具。",
        "readonly": True,
        "supports_l3_airgap": True,
        "input_schema": {
            "rel_path": "工作区相对 .wasm 路径",
            "func": "导出函数名（必填）",
            "int_args": "可选整数参数列表（如 [19, 23]）",
            "fuel_limit": "指令燃料上限（1-2000000，默认 200000）",
        },
    },
)

BUILTIN_TOOL_IDS: frozenset[str] = frozenset(t["tool_id"] for t in BUILTIN_TOOL_CATALOG)


class McpReadonlyError(ValueError):
    """只读 MCP 宿主校验、策略钳制或执行失败。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_engagement_and_mount(data_dir: Path, engagement_id: str) -> tuple[Any, dict[str, Any] | None]:
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise McpReadonlyError("invalid", str(exc)) from exc
    eng = store.load_engagement(Path(data_dir), eid)
    if eng is None:
        raise McpReadonlyError("not_found", f"Engagement 不存在：{eid}")
    try:
        mount = plugin_mount.load_active_mount(Path(data_dir), eid)
    except plugin_mount.PluginMountError as exc:
        raise McpReadonlyError("corrupt_mount", f"已挂载插件快照损坏，fail-closed 拒绝工具调用：{exc}") from exc
    return eng, mount


def _forbidden_actions_from_mount(mount: Mapping[str, Any] | None) -> set[str]:
    if not isinstance(mount, Mapping):
        return set()
    snap = mount.get("snapshot") if isinstance(mount.get("snapshot"), Mapping) else mount
    return {str(x).strip() for x in (snap.get("effective_forbidden_actions") or []) if str(x).strip()}


def _is_sensitive_path(rel_path: Path) -> bool:
    for part in rel_path.parts:
        low = part.lower()
        if low in local_readonly_tools._BLOCKED_DIR_NAMES:
            return True
    name = rel_path.name
    low_name = name.lower()
    if low_name in local_readonly_tools._SENSITIVE_EXACT_NAMES or low_name.startswith(".env."):
        return True
    if any(low_name.endswith(sfx) for sfx in local_readonly_tools._SENSITIVE_SUFFIXES):
        return True
    if local_readonly_tools._SENSITIVE_NAME_RE.search(name):
        return True
    return False


def _resolve_jailed_target(
    workspace_root: Path,
    raw_rel: str,
    *,
    allow_root_dir: bool = False,
) -> tuple[Path, str]:
    """将相对路径囚禁于 workspace_root 内，严禁穿越、符号链接逃逸或读取凭据文件。"""
    root = Path(workspace_root).resolve()
    if not root.is_dir():
        raise McpReadonlyError("invalid_workspace", "目标只读工作区不存在")
    rel_text = str(raw_rel or "").strip().replace("\\", "/")
    if rel_text in ("", "."):
        if allow_root_dir:
            return root, "."
        raise McpReadonlyError("invalid", "rel_path 不能为空")
    if (
        rel_text.startswith("/")
        or local_readonly_tools._WINDOWS_DRIVE_RE.match(rel_text)
        or ".." in rel_text.split("/")
    ):
        raise McpReadonlyError("unsafe_path", "严禁绝对路径或路径穿越 '..'")

    rel_obj = Path(rel_text)
    if _is_sensitive_path(rel_obj):
        raise McpReadonlyError("sensitive_path_blocked", "命中敏感凭据或受保护目录，拒绝只读访问")

    candidate = root / rel_obj
    # 逐段检查符号链接逃逸
    cur = root
    for seg in rel_obj.parts:
        cur = cur / seg
        if cur.is_symlink():
            raise McpReadonlyError("unsafe_path", "拒绝跟随工作区内符号链接")
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise McpReadonlyError("unsafe_path", "解析后的路径逃逸只读工作区边界") from exc
    if not resolved.exists():
        raise McpReadonlyError("not_found", f"工作区内目标不存在：{rel_text}")
    return resolved, rel_obj.as_posix()


def validate_readonly_sql(sql: str) -> str:
    """严格校验只读 SQL：拒绝多语句、写操作、DDL、ATTACH 与 PRAGMA。"""
    raw = str(sql or "").strip()
    if not raw:
        raise McpReadonlyError("invalid", "sql 不能为空")
    if len(raw) > 4000:
        raise McpReadonlyError("invalid", "sql 长度超过 4000 字符上限")
    stripped = _SQL_COMMENT_BLOCK_RE.sub(" ", raw)
    stripped = _SQL_COMMENT_LINE_RE.sub(" ", stripped).strip()
    # 允许末尾单个分号，拒绝多语句
    if stripped.endswith(";"):
        stripped = stripped[:-1].strip()
    if ";" in stripped:
        raise McpReadonlyError("readonly_sql_violation", "禁止多语句 SQL 执行")
    tokens = [t.lower() for t in _SQL_WORD_RE.findall(stripped)]
    if not tokens:
        raise McpReadonlyError("invalid", "sql 不含有效语句")
    if tokens[0] not in _SQL_ALLOWED_STARTS:
        raise McpReadonlyError(
            "readonly_sql_violation",
            f"只读模式仅允许 SELECT / WITH / EXPLAIN，拒绝语句：{tokens[0].upper()}",
        )
    for tok in tokens:
        if tok in _SQL_FORBIDDEN_TOKENS:
            raise McpReadonlyError(
                "readonly_sql_violation",
                f"检测到禁止的写/DDL/管理关键字：{tok.upper()}，严格拦截",
            )
    return stripped


def list_readonly_tools(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """列出当前项目在密级与已挂载插件策略钳制下的只读工具目录与运行时状态。"""
    eng, mount = _load_engagement_and_mount(data_dir, engagement_id)
    forbidden = _forbidden_actions_from_mount(mount)
    edge = edge_bridge.edge_status()
    docling = docling_bridge.docling_status()

    items: list[dict[str, Any]] = []
    for meta in BUILTIN_TOOL_CATALOG:
        tid = meta["tool_id"]
        blocked_by_policy = (tid in forbidden) or ("mcp_readonly_tools" in forbidden)
        items.append(
            {
                **meta,
                "enabled": not blocked_by_policy,
                "blocked_reason": "blocked_by_mounted_plugin_policy" if blocked_by_policy else "",
            }
        )
    return {
        "schema_version": MCP_HOST_SCHEMA_VERSION,
        "engagement_id": eng.engagement_id,
        "data_level": eng.data_level,
        "edge_engine": edge,
        "docling_bridge": docling,
        "tools": items,
    }


def _exec_sqlite_inspect(
    db_path: Path,
    *,
    action: str,
    sql: str,
    max_rows: int,
) -> dict[str, Any]:
    if not db_path.is_file() or db_path.suffix.lower() not in _SQLITE_ALLOWED_EXTS:
        raise McpReadonlyError("invalid", "目标文件必须是已存在的 .db / .sqlite / .sqlite3 文件")
    limit = max(1, min(int(max_rows), HARD_MAX_SQL_ROWS))
    uri = db_path.as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise McpReadonlyError("sqlite_open_failed", f"只读打开 SQLite 失败：{type(exc).__name__}") from exc
    try:
        conn.execute("PRAGMA query_only = ON")
        if action == "schema":
            cur = conn.execute(
                "SELECT name, type FROM sqlite_master "
                "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                "ORDER BY type, name LIMIT 100"
            )
            objects: list[dict[str, Any]] = []
            for name, obj_type in cur.fetchall():
                safe_ident = '"' + str(name).replace('"', '""') + '"'
                count_stmt = " ".join(("SELECT COUNT(*) FROM", safe_ident))
                try:
                    cnt_row = conn.execute(count_stmt).fetchone()
                    row_count = int(cnt_row[0]) if cnt_row else 0
                except sqlite3.Error:
                    row_count = -1
                objects.append({"name": str(name), "type": str(obj_type), "row_count": row_count})
            return {
                "action": "schema",
                "object_count": len(objects),
                "objects": objects,
                "readonly_enforced": True,
                "pii_scrubbed": True,
            }
        if action == "query":
            clean_sql = validate_readonly_sql(sql)
            try:
                cur = conn.execute(clean_sql)
                fetched = cur.fetchmany(limit + 1)
            except sqlite3.Error as exc:
                raise McpReadonlyError("sqlite_query_error", f"只读查询执行失败：{type(exc).__name__}") from exc
            sampled_only = len(fetched) > limit
            rows_raw = fetched[:limit]
            columns = [str(col[0]) for col in (cur.description or [])]
            scrubbed_rows: list[list[Any]] = []
            for row in rows_raw:
                clean_row: list[Any] = []
                for cell in row:
                    if isinstance(cell, str):
                        clean_row.append(security_primitives.scrub_text_pii_and_secrets(cell, max_len=240))
                    elif isinstance(cell, (bytes, bytearray)):
                        clean_row.append(f"<bytes:{len(cell)}>")
                    else:
                        clean_row.append(cell)
                scrubbed_rows.append(clean_row)
            return {
                "action": "query",
                "columns": columns,
                "row_count": len(scrubbed_rows),
                "max_rows": limit,
                "sampled_only": sampled_only,
                "rows": scrubbed_rows,
                "readonly_enforced": True,
                "pii_scrubbed": True,
            }
        raise McpReadonlyError("invalid", "readonly_sqlite_inspect action 必须是 schema 或 query")
    finally:
        conn.close()


def _exec_git_inspect(workspace_root: Path, *, action: str, limit: int) -> dict[str, Any]:
    clean_limit = max(1, min(int(limit), 50))
    if action == "status":
        cmd = ["git", "status", "--short", "--branch"]
    elif action == "log":
        cmd = ["git", "log", f"-n{clean_limit}", "--oneline", "--no-decorate"]
    elif action == "diff_stat":
        cmd = ["git", "diff", "--stat"]
    else:
        raise McpReadonlyError("invalid", "readonly_git_inspect action 必须是 status | log | diff_stat")
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(workspace_root),
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise McpReadonlyError("git_unavailable", f"只读 git 执行失败：{type(exc).__name__}") from exc
    raw_bytes = (completed.stdout or b"")[:MAX_GIT_OUTPUT_BYTES]
    text = raw_bytes.decode("utf-8", errors="replace")
    scrubbed = security_primitives.scrub_text_pii_and_secrets(text, max_len=MAX_GIT_OUTPUT_BYTES)
    lines = [ln for ln in scrubbed.splitlines() if ln.strip()]
    return {
        "action": action,
        "line_count": len(lines),
        "lines": lines[:200],
        "truncated": len(completed.stdout or b"") > MAX_GIT_OUTPUT_BYTES,
        "pii_scrubbed": True,
    }


def _build_tool_receipt_envelope(
    *,
    tool_id: str,
    action: str,
    args_redacted: list[str],
    input_sha256: str,
    output_payload: Mapping[str, Any],
    verdict: str,
) -> dict[str, Any]:
    cmd_spec = {"tool_id": tool_id, "action": action, "args_redacted": args_redacted[:32]}
    norm_spec, cmd_digest = external_receipts.compute_tool_command_digest(cmd_spec)
    out_bytes = json.dumps(output_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    artifact_sha = hashlib.sha256(out_bytes).hexdigest()
    return {
        "schema_version": external_receipts.TOOL_RECEIPT_SCHEMA,
        "tool_id": tool_id,
        "tool_version": "1.0.0",
        "plugin_id": "bandi.mcp-readonly",
        "plugin_version": "2.5.0",
        "input_sha256": input_sha256,
        "artifact_sha256": artifact_sha,
        "command_spec": norm_spec,
        "command_digest": cmd_digest,
        "verdict": verdict,
        "pii_scrubbed": True,
        "generated_at": _now_iso(),
    }


def run_readonly_tool(
    data_dir: Path,
    engagement_id: str,
    tool_id: str,
    args: Mapping[str, Any] | None = None,
    *,
    workspace_root: Path,
    actor: str = "fde@local",
    record_metric: bool = True,
) -> dict[str, Any]:
    """执行策略收口的只读工具并返回脱敏结果 + 规范 ToolReceipt 预览信封。"""
    eng, mount = _load_engagement_and_mount(data_dir, engagement_id)
    clean_tool_id = str(tool_id or "").strip()
    if clean_tool_id not in BUILTIN_TOOL_IDS:
        raise McpReadonlyError("tool_not_allowed", f"未知或禁止的工具：{clean_tool_id}")

    forbidden = _forbidden_actions_from_mount(mount)
    if clean_tool_id in forbidden or "mcp_readonly_tools" in forbidden:
        raise McpReadonlyError(
            "policy_clamped",
            f"当前项目已挂载插件策略禁止调用只读工具：{clean_tool_id}",
        )

    params: Mapping[str, Any] = args if isinstance(args, Mapping) else {}
    ws_root = Path(workspace_root).resolve()
    if not ws_root.is_dir():
        raise McpReadonlyError("invalid_workspace", "只读工作区目录不存在")

    verdict = "PASS"
    action_label = "run"
    args_redacted: list[str] = []
    input_sha = hashlib.sha256(
        json.dumps({"tool_id": clean_tool_id, "eid": eng.engagement_id}, sort_keys=True).encode("utf-8")
    ).hexdigest()

    if clean_tool_id == "edge_pii_csv_scan":
        rel_arg = str(params.get("rel_path") or ".")
        target, safe_rel = _resolve_jailed_target(ws_root, rel_arg, allow_root_dir=True)
        mode = str(params.get("mode") or "auto").strip().lower()
        if mode == "auto":
            mode = "csv" if (target.is_file() and target.suffix.lower() == ".csv") else "pii"
        if mode == "csv":
            max_rows = int(params.get("max_rows") or 50_000)
            result = edge_bridge.scan_csv_fast(target, max_rows=max_rows)
            input_sha = str(result.get("sha256") or input_sha)
            if result.get("pii_counts_by_kind") or int(result.get("malformed_rows") or 0) > 0:
                verdict = "WARN"
            action_label = "scan_csv"
            args_redacted = [f"rel_path={safe_rel}", f"max_rows={max_rows}"]
        elif mode == "pii":
            max_files = int(params.get("max_files") or 2000)
            result = edge_bridge.scan_pii_fast(target, max_files=max_files)
            if int(result.get("total_findings") or 0) > 0:
                verdict = "WARN"
            action_label = "scan_pii"
            args_redacted = [f"rel_path={safe_rel}", f"max_files={max_files}"]
        else:
            raise McpReadonlyError("invalid", "edge_pii_csv_scan mode 必须是 auto | pii | csv")
    elif clean_tool_id == "readonly_sqlite_inspect":
        rel_arg = str(params.get("rel_path") or "")
        db_target, safe_rel = _resolve_jailed_target(ws_root, rel_arg, allow_root_dir=False)
        action_label = str(params.get("action") or "schema").strip().lower()
        sql_text = str(params.get("sql") or "")
        max_rows = int(params.get("max_rows") or DEFAULT_MAX_SQL_ROWS)
        input_sha = hashlib.sha256(
            f"{safe_rel}:{action_label}:{sql_text}".encode("utf-8")
        ).hexdigest()
        result = _exec_sqlite_inspect(db_target, action=action_label, sql=sql_text, max_rows=max_rows)
        args_redacted = [f"rel_path={safe_rel}", f"action={action_label}", f"max_rows={max_rows}"]
    elif clean_tool_id == "readonly_git_inspect":
        action_label = str(params.get("action") or "status").strip().lower()
        limit = int(params.get("limit") or 10)
        result = _exec_git_inspect(ws_root, action=action_label, limit=limit)
        args_redacted = [f"action={action_label}", f"limit={limit}"]
    elif clean_tool_id == "readonly_docling_parse":
        rel_arg = str(params.get("rel_path") or "")
        doc_target, safe_rel = _resolve_jailed_target(ws_root, rel_arg, allow_root_dir=False)
        try:
            result = docling_bridge.parse_document_readonly(
                doc_target,
                data_level=eng.data_level,
                data_dir=Path(data_dir),
                engagement_id=eng.engagement_id,
            )
        except docling_bridge.DoclingBridgeError as exc:
            raise McpReadonlyError(exc.code, str(exc)) from exc
        input_sha = str(result.get("source_sha256") or input_sha)
        if result.get("pii_detected_kinds"):
            verdict = "WARN"
        action_label = "parse_document"
        args_redacted = [f"rel_path={safe_rel}", f"backend={result.get('parser_backend')}"]
    elif clean_tool_id == "wasm_sandbox_exec":
        rel_arg = str(params.get("rel_path") or "")
        wasm_target, safe_rel = _resolve_jailed_target(ws_root, rel_arg, allow_root_dir=False)
        if wasm_target.suffix.lower() != ".wasm":
            raise McpReadonlyError("invalid", "wasm_sandbox_exec 仅允许执行 .wasm 文件")
        func_name = str(params.get("func") or "").strip()
        raw_int_args = params.get("int_args") or []
        if not isinstance(raw_int_args, list) or len(raw_int_args) > 16:
            raise McpReadonlyError("invalid", "int_args 必须是长度 ≤ 16 的整数列表")
        try:
            int_args = [int(v) for v in raw_int_args]
            fuel_limit = int(params.get("fuel_limit") or wasm_sandbox.DEFAULT_FUEL_LIMIT)
        except (TypeError, ValueError) as exc:
            raise McpReadonlyError("invalid", "int_args 与 fuel_limit 必须是整数") from exc
        input_text = params.get("input_text")
        in_bytes = str(input_text).encode("utf-8") if isinstance(input_text, str) and input_text else None
        try:
            wasm_out = wasm_sandbox.execute_wasm_module(
                wasm_target,
                func=func_name,
                int_args=int_args,
                input_bytes=in_bytes,
                fuel_limit=fuel_limit,
            )
        except wasm_sandbox.WasmSandboxError as exc:
            raise McpReadonlyError(exc.code, str(exc)) from exc
        result = {k: v for k, v in wasm_out.items() if k != "tool_receipt_preview"}
        input_sha = str(wasm_out.get("module_sha256") or input_sha)
        action_label = f"wasm:{func_name}"
        args_redacted = [f"rel_path={safe_rel}", f"func={func_name}", f"fuel={fuel_limit}"]
    else:
        raise McpReadonlyError("tool_not_allowed", f"不支持的工具：{clean_tool_id}")

    receipt_envelope = _build_tool_receipt_envelope(
        tool_id=clean_tool_id,
        action=action_label,
        args_redacted=args_redacted,
        input_sha256=input_sha,
        output_payload=result,
        verdict=verdict,
    )
    if record_metric:
        otel_genai_metrics.METRICS.record_mcp_tool(
            tool_name=clean_tool_id,
            status="ok",
            duration_s=0.0,
            transport="http_rest",
        )
    return {
        "ok": True,
        "engagement_id": eng.engagement_id,
        "data_level": eng.data_level,
        "tool_id": clean_tool_id,
        "actor": str(actor or "fde@local"),
        "verdict": verdict,
        "result": result,
        "tool_receipt_preview": receipt_envelope,
    }


__all__ = [
    "BUILTIN_TOOL_CATALOG",
    "BUILTIN_TOOL_IDS",
    "MCP_HOST_SCHEMA_VERSION",
    "McpReadonlyError",
    "list_readonly_tools",
    "run_readonly_tool",
    "validate_readonly_sql",
]
