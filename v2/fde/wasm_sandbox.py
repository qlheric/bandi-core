"""受控 WebAssembly 沙箱执行桥（v3.0.0 · 委托零外部 crate 原生 Rust `bandi-edge` v2.0.0）。

安全边界（严格 fail-closed，绝不降级到宿主机 Python `exec()` / `importlib`）：
1. **零宿主导入、零文件系统、零网络、燃料计量**：委托 `bandi-edge wasm-exec` 在独立进程、有界线性内存
   （`<= 4 MiB`）与确定性指令燃料（默认 `200_000`，硬上限 `2_000_000`）内执行 `.wasm` 微工具；
2. **绝不假沙箱**：若宿主机未构建 `bandi-edge` 二进制，`execute_wasm_module` 明确返回 fail-closed
   错误 `sandbox_binary_missing`，绝不偷偷在宿主机 Python 进程内执行未信任代码；
3. **仅解析 stdout JSON 契约**（R6 洁净），并自动生成规范 `ToolReceipt v1.0` 摘要。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any, Sequence

from . import edge_bridge
from . import external_receipts
from . import otel_genai_metrics

MAX_WASM_BYTES = 2 * 1024 * 1024
DEFAULT_FUEL_LIMIT = 200_000
MAX_FUEL_LIMIT = 2_000_000
WASM_EXEC_TIMEOUT_S = 15.0


class WasmSandboxError(ValueError):
    """WASM 沙箱校验、燃料耗尽、越界或执行失败。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _edge_major_version(ver: str) -> int:
    head = str(ver or "").strip().split(".", 1)[0]
    try:
        return int(head)
    except ValueError:
        return 0


def sandbox_status(repo_root: Path | None = None) -> dict[str, Any]:
    """返回 Rust WASM 沙箱运行时状态（兼容 bandi-edge v2.x / v3.x+）。"""
    edge = edge_bridge.edge_status(repo_root=repo_root)
    ver = str(edge.get("version") or "")
    wasm_ready = bool(edge.get("available")) and _edge_major_version(ver) >= 2
    return {
        "available": wasm_ready,
        "engine": "rust_bandi_edge_wasm" if wasm_ready else "unavailable",
        "bandi_edge_version": ver,
        "serve_stdio_pool": bool(edge.get("serve_stdio", False)),
        "guarantees": {
            "zero_imports": True,
            "zero_fs": True,
            "zero_network": True,
            "fuel_metered": True,
            "max_memory_mib": 4,
            "max_fuel_instructions": MAX_FUEL_LIMIT,
        },
    }


def inspect_wasm_bytes_pure(raw_bytes: bytes) -> dict[str, Any]:
    """纯 Python 静态预检 `.wasm` 文件头、SHA-256 与零导入声明（不执行任何指令）。"""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise WasmSandboxError("invalid_wasm", "WASM 内容必须是字节流")
    data = bytes(raw_bytes)
    if len(data) > MAX_WASM_BYTES:
        raise WasmSandboxError("module_too_large", "WASM 模块超过 2 MiB 上限")
    if len(data) < 8 or data[:4] != b"\x00asm" or data[4:8] != b"\x01\x00\x00\x00":
        raise WasmSandboxError("invalid_wasm", "非法 WASM 魔数或版本号")
    pos = 8
    has_imports = False
    while pos < len(data):
        sec_id = data[pos]
        pos += 1
        # Decode unsigned LEB128 section length
        sec_len = 0
        shift = 0
        while pos < len(data):
            b = data[pos]
            pos += 1
            sec_len |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift > 35:
                raise WasmSandboxError("invalid_wasm", "WASM 段长度编码异常")
        if pos + sec_len > len(data):
            raise WasmSandboxError("invalid_wasm", "WASM 段截断")
        if sec_id == 2 and sec_len > 0 and data[pos] != 0:
            has_imports = True
        pos += sec_len
    if has_imports:
        raise WasmSandboxError("forbidden_import", "WASM 模块声明了禁止的宿主导入函数")
    return {
        "ok": True,
        "module_sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "zero_imports": True,
    }


def _invoke_edge(binary: Path, args: list[str]) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [str(binary), *args],
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=WASM_EXEC_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise WasmSandboxError("timeout", "WASM 沙箱子进程执行超时") from exc
    except OSError as exc:
        raise WasmSandboxError("sandbox_exec_error", f"拉起 WASM 沙箱失败：{type(exc).__name__}") from exc
    raw = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    if not raw:
        raise WasmSandboxError("sandbox_empty_output", "WASM 沙箱未返回 JSON 结果")
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise WasmSandboxError("sandbox_bad_json", "WASM 沙箱返回非法 JSON") from exc
    if not isinstance(parsed, dict):
        raise WasmSandboxError("sandbox_bad_json", "WASM 沙箱输出必须是对象")
    return parsed


def execute_wasm_module(
    wasm_path: Path,
    *,
    func: str,
    int_args: Sequence[int] = (),
    input_bytes: bytes | None = None,
    fuel_limit: int = DEFAULT_FUEL_LIMIT,
    expected_sha256: str = "",
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """在零外部 crate 原生 Rust WASM 沙箱中执行微工具模块并产出规范 ToolReceipt 预览。"""
    p = Path(wasm_path)
    if not p.is_file():
        raise WasmSandboxError("not_found", "WASM 模块文件不存在")
    raw = p.read_bytes()
    precheck = inspect_wasm_bytes_pure(raw)
    if expected_sha256 and precheck["module_sha256"] != expected_sha256.strip().lower():
        raise WasmSandboxError("sha256_mismatch", "WASM 模块 SHA-256 与预期指纹不匹配")

    clean_func = str(func or "").strip()
    if not clean_func or len(clean_func) > 128:
        raise WasmSandboxError("invalid", "func 名称非法")
    capped_fuel = max(1, min(int(fuel_limit), MAX_FUEL_LIMIT))

    binary = edge_bridge.locate_bandi_edge_binary(repo_root=repo_root)
    if binary is None:
        raise WasmSandboxError(
            "sandbox_binary_missing",
            "未找到 bandi-edge v2.0.0 原生二进制；安全策略禁止回退到宿主机 Python 进程执行",
        )

    started = time.monotonic()
    out: dict[str, Any] | None = None
    if input_bytes is not None and len(input_bytes) > MAX_WASM_BYTES:
        raise WasmSandboxError("input_too_large", "输入载荷超过 2 MiB 上限")

    try:
        out = edge_bridge.wasm_exec_via_pool(
            binary=binary,
            wasm_path=p,
            func=clean_func,
            int_args=int_args,
            input_bytes=input_bytes,
            fuel_limit=capped_fuel,
            timeout_s=WASM_EXEC_TIMEOUT_S,
        )
    except TimeoutError as exc:
        raise WasmSandboxError("timeout", "WASM 沙箱隔离进程执行超时并已强制回收") from exc

    if out is None:
        cmd_args = ["wasm-exec", str(p), "--func", clean_func, "--fuel", str(capped_fuel)]
        if int_args:
            cmd_args.extend(["--args", ",".join(str(int(a)) for a in int_args)])
        tmp_input_path: Path | None = None
        try:
            if input_bytes is not None:
                with tempfile.NamedTemporaryFile(prefix="bandi-wasm-in-", delete=False) as tf:
                    tf.write(input_bytes)
                    tmp_input_path = Path(tf.name)
                cmd_args.extend(["--input-file", str(tmp_input_path)])
            out = _invoke_edge(binary, cmd_args)
        finally:
            if tmp_input_path is not None:
                tmp_input_path.unlink(missing_ok=True)
    elapsed = time.monotonic() - started

    if out.get("ok") is not True:
        code = str(out.get("code") or "wasm_trap")
        st = "blocked" if code in ("forbidden_import", "fuel_exhausted", "memory_out_of_bounds") else "error"
        otel_genai_metrics.METRICS.record_wasm_execution(
            status=st, fuel_consumed=int(out.get("fuel_consumed") or 0), duration_s=elapsed
        )
        raise WasmSandboxError(
            code,
            str(out.get("error") or "WASM 沙箱执行触发保护性中止"),
        )
    otel_genai_metrics.METRICS.record_wasm_execution(
        status="ok", fuel_consumed=int(out.get("fuel_consumed") or 0), duration_s=elapsed
    )

    cmd_spec, cmd_digest = external_receipts.compute_tool_command_digest(
        {
            "tool_id": "wasm_sandbox_exec",
            "action": clean_func,
            "args_redacted": [f"sha={precheck['module_sha256'][:16]}", f"fuel={capped_fuel}"],
        }
    )
    art_bytes = json.dumps(out, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        **out,
        "tool_receipt_preview": {
            "schema_version": external_receipts.TOOL_RECEIPT_SCHEMA,
            "tool_id": "wasm_sandbox_exec",
            "tool_version": "2.0.0",
            "plugin_id": "bandi.edge-wasm",
            "plugin_version": "3.0.0",
            "input_sha256": precheck["module_sha256"],
            "artifact_sha256": hashlib.sha256(art_bytes).hexdigest(),
            "command_spec": cmd_spec,
            "command_digest": cmd_digest,
            "verdict": "PASS",
            "pii_scrubbed": True,
        },
    }


__all__ = [
    "DEFAULT_FUEL_LIMIT",
    "MAX_FUEL_LIMIT",
    "MAX_WASM_BYTES",
    "WasmSandboxError",
    "execute_wasm_module",
    "inspect_wasm_bytes_pure",
    "sandbox_status",
]
