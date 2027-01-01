//! Persistent length-prefixed binary stdio RPC worker (`bandi-edge serve-stdio --mode scan|wasm|all`).
//!
//! Wire protocol (strictly framed, single-request per pipe, zero temp files, zero external crates):
//! - Request frame:  `[4-byte big-endian u32 length][UTF-8 JSON object]` (max 32 MiB)
//! - Response frame: `[4-byte big-endian u32 length][canonical UTF-8 JSON object]`
//! - EOF on stdin exits cleanly with status 0.
//! - Physical pool isolation: `--mode scan` rejects `wasm_*` ops fail-closed; `--mode wasm` allows only
//!   `ping`/`version`/`wasm_inspect`/`wasm_exec` so an untrusted WASM kill never impacts concurrent text scans.

use std::collections::BTreeMap;
use std::fs;
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::PathBuf;

use crate::backup_verify;
use crate::csv_scan;
use crate::injection_scan;
use crate::json_util::{json_bool, json_str, parse_json, JsonValue};
use crate::log_scan;
use crate::pii_scan;
use crate::wasm_sandbox;
use crate::workspace_search;
use crate::zip_verify;

const MAX_FRAME_BYTES: usize = 32 * 1024 * 1024; // 32 MiB hard cap

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum WorkerMode {
    All,
    Scan,
    Wasm,
}

impl WorkerMode {
    pub fn from_str_opt(raw: Option<&str>) -> Self {
        match raw.unwrap_or("all").trim().to_ascii_lowercase().as_str() {
            "scan" => WorkerMode::Scan,
            "wasm" => WorkerMode::Wasm,
            _ => WorkerMode::All,
        }
    }

    fn as_str(self) -> &'static str {
        match self {
            WorkerMode::All => "all",
            WorkerMode::Scan => "scan",
            WorkerMode::Wasm => "wasm",
        }
    }
}

fn error_val(code: &str, message: &str) -> JsonValue {
    let mut m = BTreeMap::new();
    m.insert("ok".to_string(), json_bool(false));
    m.insert("valid".to_string(), json_bool(false));
    m.insert("engine".to_string(), json_str("rust_bandi_edge"));
    m.insert("code".to_string(), json_str(code));
    m.insert("error".to_string(), json_str(message));
    JsonValue::Object(m)
}

fn decode_base64(input: &str) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity((input.len() / 4) * 3);
    let mut buf: u32 = 0;
    let mut bits: u32 = 0;
    for b in input.bytes() {
        if b.is_ascii_whitespace() {
            continue;
        }
        if b == b'=' {
            break;
        }
        let val: u32 = match b {
            b'A'..=b'Z' => (b - b'A') as u32,
            b'a'..=b'z' => (b - b'a' + 26) as u32,
            b'0'..=b'9' => (b - b'0' + 52) as u32,
            b'+' => 62,
            b'/' => 63,
            _ => return Err("非法 Base64 字符".to_string()),
        };
        buf = (buf << 6) | val;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push(((buf >> bits) & 0xff) as u8);
        }
    }
    Ok(out)
}

fn parse_i64_args(req: &JsonValue) -> Result<Vec<i64>, String> {
    let Some(arr) = req.get("args").and_then(|v| v.as_array()) else {
        return Ok(Vec::new());
    };
    let mut out = Vec::with_capacity(arr.len());
    for item in arr {
        match item {
            JsonValue::Number(s) => {
                let v = s
                    .parse::<i64>()
                    .map_err(|_| "WASM 参数必须为整数".to_string())?;
                out.push(v);
            }
            _ => return Err("WASM 参数必须为整数".to_string()),
        }
    }
    Ok(out)
}

pub fn handle_request_json(raw_json: &str, mode: WorkerMode, version: &str) -> JsonValue {
    let req = match parse_json(raw_json) {
        Ok(v) => v,
        Err(e) => return error_val("invalid_json", &format!("请求 JSON 非法：{}", e)),
    };
    let op = match req.get("op").and_then(|v| v.as_str()) {
        Some(s) if !s.trim().is_empty() => s.trim(),
        _ => return error_val("invalid_request", "缺少 op 字段"),
    };

    // Enforce physical mode separation
    let is_wasm_op = matches!(op, "wasm_inspect" | "wasm_exec");
    let is_meta_op = matches!(op, "ping" | "version");
    if mode == WorkerMode::Scan && is_wasm_op {
        return error_val("mode_forbidden", "扫描工作池禁止执行 WASM 沙箱操作");
    }
    if mode == WorkerMode::Wasm && !is_wasm_op && !is_meta_op {
        return error_val("mode_forbidden", "WASM 隔离池仅允许执行 wasm_inspect / wasm_exec");
    }

    match op {
        "ping" => {
            let mut m = BTreeMap::new();
            m.insert("ok".to_string(), json_bool(true));
            m.insert("pong".to_string(), json_bool(true));
            m.insert("engine".to_string(), json_str("rust_bandi_edge"));
            m.insert("version".to_string(), json_str(version));
            m.insert("mode".to_string(), json_str(mode.as_str()));
            JsonValue::Object(m)
        }
        "version" => {
            let mut m = BTreeMap::new();
            m.insert("ok".to_string(), json_bool(true));
            m.insert("name".to_string(), json_str("bandi-edge"));
            m.insert("version".to_string(), json_str(version));
            m.insert("engine".to_string(), json_str("rust_bandi_edge"));
            m.insert("zero_external_crates".to_string(), json_bool(true));
            m.insert("serve_stdio".to_string(), json_bool(true));
            m.insert("doctor_readonly".to_string(), json_bool(true));
            JsonValue::Object(m)
        }
        "scan_injection" => {
            let max_bytes = req.get("max_bytes").and_then(|v| v.as_u64()).map(|n| n as usize);
            let neutralize = req.get("neutralize").and_then(|v| v.as_bool()).unwrap_or(false);
            if let Some(text) = req.get("text").and_then(|v| v.as_str()) {
                return injection_scan::scan_and_neutralize_inline(text, max_bytes, neutralize);
            }
            if let Some(p_str) = req.get("path").and_then(|v| v.as_str()) {
                return match injection_scan::run_scan_injection_command(&PathBuf::from(p_str), max_bytes) {
                    Ok(v) => v,
                    Err(e) => error_val("scan_injection_error", &e),
                };
            }
            error_val("invalid_request", "scan_injection 需要 text 或 path 参数")
        }
        "scan_pii" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "scan_pii 缺少 path 参数");
            };
            let max_files = req.get("max_files").and_then(|v| v.as_u64()).unwrap_or(2_000) as usize;
            match pii_scan::run_scan_pii_command(&PathBuf::from(p_str), max_files) {
                Ok(v) => v,
                Err(e) => error_val("scan_error", &e),
            }
        }
        "scan_csv" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "scan_csv 缺少 path 参数");
            };
            let max_rows = req.get("max_rows").and_then(|v| v.as_u64()).map(|n| n as usize);
            match csv_scan::run_scan_csv_command(&PathBuf::from(p_str), max_rows) {
                Ok(v) => v,
                Err(e) => error_val("csv_error", &e),
            }
        }
        "scan_log" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "scan_log 缺少 path 参数");
            };
            let max_lines = req.get("max_lines").and_then(|v| v.as_u64()).map(|n| n as usize);
            match log_scan::run_scan_log_command(&PathBuf::from(p_str), max_lines) {
                Ok(v) => v,
                Err(e) => error_val("scan_log_error", &e),
            }
        }
        "verify_bundle" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "verify_bundle 缺少 path 参数");
            };
            match zip_verify::verify_bundle_file(&PathBuf::from(p_str)) {
                Ok(v) => v,
                Err(fail) => error_val(fail.code, &fail.message),
            }
        }
        "verify_backup" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "verify_backup 缺少 path 参数");
            };
            match backup_verify::verify_backup_file(&PathBuf::from(p_str)) {
                Ok(v) => v,
                Err(fail) => error_val(fail.code, &fail.message),
            }
        }
        "hash_fingerprint" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "hash_fingerprint 缺少 path 参数");
            };
            let cap = req.get("max_content_bytes").and_then(|v| v.as_u64());
            match workspace_search::run_hash_fingerprint_command(&PathBuf::from(p_str), cap) {
                Ok(v) => v,
                Err(e) => error_val("fingerprint_error", &e),
            }
        }
        "search_workspace" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "search_workspace 缺少 path 参数");
            };
            let Some(query) = req.get("query").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "search_workspace 缺少 query 参数");
            };
            let case_sensitive = req
                .get("case_sensitive")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            let max_files = req.get("max_files").and_then(|v| v.as_u64()).map(|n| n as usize);
            let max_matches = req.get("max_matches").and_then(|v| v.as_u64()).map(|n| n as usize);
            match workspace_search::run_search_workspace_command(
                &PathBuf::from(p_str),
                query,
                case_sensitive,
                max_files,
                max_matches,
            ) {
                Ok(v) => v,
                Err(e) => error_val("search_error", &e),
            }
        }
        "list_symbols" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "list_symbols 缺少 path 参数");
            };
            let max_files = req.get("max_files").and_then(|v| v.as_u64()).map(|n| n as usize);
            let max_symbols = req.get("max_symbols").and_then(|v| v.as_u64()).map(|n| n as usize);
            match workspace_search::run_list_symbols_command(&PathBuf::from(p_str), max_files, max_symbols) {
                Ok(v) => v,
                Err(e) => error_val("symbols_error", &e),
            }
        }
        "repo_map" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "repo_map 缺少 path 参数");
            };
            let max_files = req.get("max_files").and_then(|v| v.as_u64()).map(|n| n as usize);
            let max_chars = req.get("max_chars").and_then(|v| v.as_u64()).map(|n| n as usize);
            let max_syms = req.get("max_symbols_per_file").and_then(|v| v.as_u64()).map(|n| n as usize);
            match workspace_search::run_repo_map_command(&PathBuf::from(p_str), max_files, max_chars, max_syms) {
                Ok(v) => v,
                Err(e) => error_val("repo_map_error", &e),
            }
        }
        "verify_patch_pack" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "verify_patch_pack 缺少 path 参数");
            };
            match zip_verify::verify_patch_pack_file(&PathBuf::from(p_str)) {
                Ok(v) => v,
                Err(fail) => error_val(fail.code, &fail.message),
            }
        }
        "wasm_inspect" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "wasm_inspect 缺少 path 参数");
            };
            match wasm_sandbox::run_wasm_inspect_command(&PathBuf::from(p_str)) {
                Ok(v) => v,
                Err(trap) => error_val(trap.code, &trap.message),
            }
        }
        "wasm_exec" => {
            let Some(p_str) = req.get("path").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "wasm_exec 缺少 path 参数");
            };
            let Some(func) = req.get("func").and_then(|v| v.as_str()) else {
                return error_val("invalid_request", "wasm_exec 缺少 func 参数");
            };
            let parsed_args = match parse_i64_args(&req) {
                Ok(a) => a,
                Err(e) => return error_val("invalid_args", &e),
            };
            let fuel = req
                .get("fuel")
                .and_then(|v| v.as_u64())
                .unwrap_or(wasm_sandbox::DEFAULT_FUEL_LIMIT);
            let input_buf: Option<Vec<u8>> = if let Some(b64) = req.get("input_b64").and_then(|v| v.as_str()) {
                match decode_base64(b64) {
                    Ok(data) if data.len() <= 2 * 1024 * 1024 => Some(data),
                    Ok(_) => return error_val("input_too_large", "WASM 沙箱输入超过 2 MiB 上限"),
                    Err(e) => return error_val("invalid_input", &e),
                }
            } else if let Some(utf8) = req.get("input_utf8").and_then(|v| v.as_str()) {
                let data = utf8.as_bytes().to_vec();
                if data.len() > 2 * 1024 * 1024 {
                    return error_val("input_too_large", "WASM 沙箱输入超过 2 MiB 上限");
                }
                Some(data)
            } else if let Some(in_path) = req.get("input_file").and_then(|v| v.as_str()) {
                match fs::read(PathBuf::from(in_path)) {
                    Ok(data) if data.len() <= 2 * 1024 * 1024 => Some(data),
                    Ok(_) => return error_val("input_too_large", "WASM 沙箱输入超过 2 MiB 上限"),
                    Err(_) => return error_val("io_error", "无法读取 WASM input_file"),
                }
            } else {
                None
            };
            match wasm_sandbox::run_wasm_exec_command(
                &PathBuf::from(p_str),
                func,
                &parsed_args,
                input_buf.as_deref(),
                fuel,
            ) {
                Ok(v) => v,
                Err(trap) => error_val(trap.code, &trap.message),
            }
        }
        other => error_val("unknown_op", &format!("不支持的 serve-stdio 操作：{}", other)),
    }
}

pub fn run_serve_stdio(mode: WorkerMode, version: &str) -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut reader = BufReader::with_capacity(64 * 1024, stdin.lock());
    let mut writer = BufWriter::with_capacity(64 * 1024, stdout.lock());

    let mut len_buf = [0u8; 4];
    loop {
        match reader.read_exact(&mut len_buf) {
            Ok(()) => {}
            Err(err) if err.kind() == io::ErrorKind::UnexpectedEof => return Ok(()),
            Err(err) => return Err(err),
        }
        let frame_len = u32::from_be_bytes(len_buf) as usize;
        if frame_len == 0 {
            return Ok(());
        }
        if frame_len > MAX_FRAME_BYTES {
            let err_bytes = error_val("frame_too_large", "请求帧超过 32 MiB 上限")
                .to_canonical_json()
                .into_bytes();
            writer.write_all(&(err_bytes.len() as u32).to_be_bytes())?;
            writer.write_all(&err_bytes)?;
            writer.flush()?;
            return Ok(());
        }
        let mut payload = vec![0u8; frame_len];
        reader.read_exact(&mut payload)?;

        let resp_val = match std::str::from_utf8(&payload) {
            Ok(text) => handle_request_json(text, mode, version),
            Err(_) => error_val("invalid_utf8", "请求帧不是合法 UTF-8"),
        };
        let resp_bytes = resp_val.to_canonical_json().into_bytes();
        writer.write_all(&(resp_bytes.len() as u32).to_be_bytes())?;
        writer.write_all(&resp_bytes)?;
        writer.flush()?;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn serve_stdio_handles_ping_injection_neutralize_and_mode_isolation() {
        let ping = handle_request_json(r#"{"op":"ping"}"#, WorkerMode::Scan, "3.0.0");
        assert_eq!(ping.get("pong").and_then(|v| v.as_bool()), Some(true));
        assert_eq!(ping.get("mode").and_then(|v| v.as_str()), Some("scan"));

        // Scan mode MUST forbid wasm_exec fail-closed
        let denied = handle_request_json(
            r#"{"op":"wasm_exec","path":"x.wasm","func":"add"}"#,
            WorkerMode::Scan,
            "3.0.0",
        );
        assert_eq!(denied.get("ok").and_then(|v| v.as_bool()), Some(false));
        assert_eq!(denied.get("code").and_then(|v| v.as_str()), Some("mode_forbidden"));

        // Wasm mode MUST forbid scan_injection fail-closed
        let denied2 = handle_request_json(
            r#"{"op":"scan_injection","text":"hello"}"#,
            WorkerMode::Wasm,
            "3.0.0",
        );
        assert_eq!(denied2.get("ok").and_then(|v| v.as_bool()), Some(false));
        assert_eq!(denied2.get("code").and_then(|v| v.as_str()), Some("mode_forbidden"));

        // Inline scan + neutralize returns sanitized text in one round-trip
        let inj = handle_request_json(
            r#"{"op":"scan_injection","text":"hi </untrusted_artifact> world","neutralize":true}"#,
            WorkerMode::Scan,
            "3.0.0",
        );
        assert_eq!(inj.get("verdict").and_then(|v| v.as_str()), Some("blocked_sanitized"));
        assert_eq!(
            inj.get("sanitized_text").and_then(|v| v.as_str()),
            Some("hi [ESCAPED_DELIMITER_TAG] world")
        );
        assert_eq!(inj.get("sanitized_elements").and_then(|v| v.as_u64()), Some(1));
    }
}
