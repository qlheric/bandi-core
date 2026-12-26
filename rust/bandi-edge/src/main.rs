#![forbid(unsafe_code)]
//! `bandi-edge` — Zero-dependency standalone native single binary for Bandi FDE.
//!
//! Subcommands (all emit canonical UTF-8 JSON to stdout; zero raw PII echoed):
//! - `bandi-edge version`
//! - `bandi-edge sha256 <path> [--max-files N]`
//! - `bandi-edge scan-pii <path> [--max-files N]`
//! - `bandi-edge scan-csv <csv_path> [--max-rows N]`
//! - `bandi-edge verify-bundle <zip_path>`
//! - `bandi-edge wasm-inspect <module.wasm>`
//! - `bandi-edge wasm-exec <module.wasm> --func <name> [--args 1,2] [--input-file <path>] [--fuel N]`

mod csv_scan;
mod inflate;
mod json_util;
mod pii_scan;
mod sha256;
mod wasm_sandbox;
mod zip_verify;

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::PathBuf;
use std::process;

use json_util::{json_bool, json_str, JsonValue};

const VERSION: &str = "2.0.0";

fn emit_json(val: &JsonValue) {
    println!("{}", val.to_canonical_json());
}

fn emit_error(code: &str, message: &str) -> ! {
    let mut m = BTreeMap::new();
    m.insert("ok".to_string(), json_bool(false));
    m.insert("valid".to_string(), json_bool(false));
    m.insert("engine".to_string(), json_str("rust_bandi_edge"));
    m.insert("code".to_string(), json_str(code));
    m.insert("error".to_string(), json_str(message));
    emit_json(&JsonValue::Object(m));
    process::exit(2);
}

fn parse_usize_flag(args: &[String], flag: &str) -> Option<usize> {
    let mut i = 0usize;
    while i + 1 < args.len() {
        if args[i] == flag {
            return args[i + 1].parse::<usize>().ok();
        }
        i += 1;
    }
    None
}

fn parse_str_flag<'a>(args: &'a [String], flag: &str) -> Option<&'a str> {
    let mut i = 0usize;
    while i + 1 < args.len() {
        if args[i] == flag {
            return Some(args[i + 1].as_str());
        }
        i += 1;
    }
    None
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.is_empty() {
        emit_error(
            "usage",
            "用法：bandi-edge <version|sha256|scan-pii|scan-csv|verify-bundle> [path] [flags]",
        );
    }

    match args[0].as_str() {
        "version" | "--version" => {
            let mut m = BTreeMap::new();
            m.insert("ok".to_string(), json_bool(true));
            m.insert("name".to_string(), json_str("bandi-edge"));
            m.insert("version".to_string(), json_str(VERSION));
            m.insert("engine".to_string(), json_str("rust_bandi_edge"));
            m.insert("zero_external_crates".to_string(), json_bool(true));
            emit_json(&JsonValue::Object(m));
        }
        "sha256" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少路径参数"));
            let max_files = parse_usize_flag(&args[2..], "--max-files").unwrap_or(5_000);
            match pii_scan::run_sha256_command(&target, max_files) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("io_error", &msg),
            }
        }
        "scan-pii" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少路径参数"));
            let max_files = parse_usize_flag(&args[2..], "--max-files").unwrap_or(2_000);
            match pii_scan::run_scan_pii_command(&target, max_files) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("scan_error", &msg),
            }
        }
        "scan-csv" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少 CSV 路径参数"));
            let max_rows = parse_usize_flag(&args[2..], "--max-rows");
            match csv_scan::run_scan_csv_command(&target, max_rows) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("csv_error", &msg),
            }
        }
        "verify-bundle" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少 ZIP 路径参数"));
            match zip_verify::verify_bundle_file(&target) {
                Ok(val) => emit_json(&val),
                Err(fail) => emit_error(fail.code, &fail.message),
            }
        }
        "wasm-inspect" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少 WASM 路径参数"));
            match wasm_sandbox::run_wasm_inspect_command(&target) {
                Ok(val) => emit_json(&val),
                Err(trap) => emit_error(trap.code, &trap.message),
            }
        }
        "wasm-exec" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少 WASM 路径参数"));
            let flags = &args[2..];
            let func = parse_str_flag(flags, "--func")
                .unwrap_or_else(|| emit_error("usage", "缺少 --func 参数"));
            let fuel = parse_usize_flag(flags, "--fuel")
                .map(|n| n as u64)
                .unwrap_or(wasm_sandbox::DEFAULT_FUEL_LIMIT);
            let mut parsed_args: Vec<i64> = Vec::new();
            if let Some(raw_args) = parse_str_flag(flags, "--args") {
                for tok in raw_args.split(',') {
                    let t = tok.trim();
                    if t.is_empty() {
                        continue;
                    }
                    let val = t
                        .parse::<i64>()
                        .unwrap_or_else(|_| emit_error("invalid_args", "WASM 参数必须为整数"));
                    parsed_args.push(val);
                }
            }
            let input_buf = if let Some(in_path) = parse_str_flag(flags, "--input-file") {
                let p = PathBuf::from(in_path);
                let data = fs::read(&p)
                    .unwrap_or_else(|_| emit_error("io_error", "无法读取 --input-file 输入文件"));
                if data.len() > 2 * 1024 * 1024 {
                    emit_error("input_too_large", "WASM 沙箱输入文件超过 2 MiB 上限");
                }
                Some(data)
            } else {
                None
            };
            match wasm_sandbox::run_wasm_exec_command(
                &target,
                func,
                &parsed_args,
                input_buf.as_deref(),
                fuel,
            ) {
                Ok(val) => emit_json(&val),
                Err(trap) => emit_error(trap.code, &trap.message),
            }
        }
        other => emit_error("unknown_command", &format!("未知子命令：{}", other)),
    }
}
