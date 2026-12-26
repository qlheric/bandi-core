#![forbid(unsafe_code)]
//! `bandi-edge` — Zero-dependency standalone native single binary for Bandi FDE.
//!
//! Subcommands (all emit canonical UTF-8 JSON to stdout; zero raw PII echoed):
//! - `bandi-edge version`
//! - `bandi-edge sha256 <path> [--max-files N]`
//! - `bandi-edge scan-pii <path> [--max-files N]`
//! - `bandi-edge scan-csv <csv_path> [--max-rows N]`
//! - `bandi-edge verify-bundle <zip_path>`

mod csv_scan;
mod inflate;
mod json_util;
mod pii_scan;
mod sha256;
mod zip_verify;

use std::collections::BTreeMap;
use std::env;
use std::path::PathBuf;
use std::process;

use json_util::{json_bool, json_str, JsonValue};

const VERSION: &str = "1.0.0";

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
        other => emit_error("unknown_command", &format!("未知子命令：{}", other)),
    }
}
