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
//! - `bandi-edge doctor [--data-dir <path>] [--ports 18086,18087] [--airgap] [--probe-write] [--format json|text] [--no-color]`（默认零写入只读体检；显式 `--probe-write` 执行写探针）
//! - `bandi-edge support-bundle --data-dir <path> --out <zip_path> [--ports 18086,18087] [--airgap] [--hmac-key-env <ENV>]`
//! - `bandi-edge verify-backup <zip_path>`
//! - `bandi-edge scan-log <log_path> [--max-lines N]`
//! - `bandi-edge scan-injection <file_path> [--max-bytes N]`

mod backup_verify;
mod csv_scan;
mod doctor;
mod inflate;
mod injection_scan;
mod json_util;
mod log_scan;
mod pii_scan;
mod serve_stdio;
mod sha256;
mod support_bundle;
mod wasm_sandbox;
mod workspace_search;
mod zip_verify;

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::PathBuf;
use std::process;

use json_util::{json_bool, json_str, JsonValue};

const VERSION: &str = "3.1.0";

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

fn has_flag(args: &[String], flag: &str) -> bool {
    args.iter().any(|a| a == flag)
}

fn parse_ports_flag(args: &[String]) -> Vec<u16> {
    let mut out = Vec::new();
    if let Some(raw) = parse_str_flag(args, "--ports") {
        for tok in raw.split(',') {
            let t = tok.trim();
            if let Ok(p) = t.parse::<u16>() {
                if p > 0 {
                    out.push(p);
                }
            }
        }
    }
    out
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.is_empty() {
        emit_error(
            "usage",
            "用法：bandi-edge <version|sha256|scan-pii|scan-csv|scan-log|scan-injection|verify-bundle|verify-backup|wasm-inspect|wasm-exec|doctor(轻探针体检)|support-bundle> [args]",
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
            m.insert("doctor_readonly".to_string(), json_bool(true));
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
        "doctor" => {
            let flags = &args[1..];
            let data_dir = parse_str_flag(flags, "--data-dir").map(PathBuf::from);
            let ports = parse_ports_flag(flags);
            let airgap = has_flag(flags, "--airgap");
            let probe_write = has_flag(flags, "--probe-write");
            let fmt = parse_str_flag(flags, "--format").unwrap_or("json");
            let no_color = has_flag(flags, "--no-color") || env::var("NO_COLOR").is_ok();
            let report = doctor::run_doctor(data_dir.as_deref(), &ports, airgap, probe_write, VERSION);
            if fmt.eq_ignore_ascii_case("text") {
                println!("{}", report.format_text(VERSION, !no_color));
            } else {
                emit_json(&report.to_json(VERSION));
            }
            if !report.ok {
                process::exit(2);
            }
        }
        "support-bundle" => {
            let flags = &args[1..];
            let data_dir = parse_str_flag(flags, "--data-dir")
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少 --data-dir 参数"));
            let out_zip = parse_str_flag(flags, "--out")
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少 --out 参数"));
            let ports = parse_ports_flag(flags);
            let airgap = has_flag(flags, "--airgap");
            let hmac_key = parse_str_flag(flags, "--hmac-key-env").and_then(|env_name| {
                let clean = env_name.trim();
                if clean.is_empty() {
                    None
                } else {
                    env::var(clean).ok().filter(|v| !v.is_empty()).map(|v| v.into_bytes())
                }
            });
            match support_bundle::run_support_bundle(
                &data_dir,
                &out_zip,
                &ports,
                airgap,
                VERSION,
                hmac_key.as_deref(),
            ) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("support_bundle_error", &msg),
            }
        }
        "verify-backup" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少备份 ZIP 路径参数"));
            match backup_verify::verify_backup_file(&target) {
                Ok(val) => emit_json(&val),
                Err(fail) => emit_error(fail.code, &fail.message),
            }
        }
        "scan-log" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少日志文件路径参数"));
            let max_lines = parse_usize_flag(&args[2..], "--max-lines");
            match log_scan::run_scan_log_command(&target, max_lines) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("scan_log_error", &msg),
            }
        }
        "scan-injection" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少扫描文件路径参数"));
            let max_bytes = parse_usize_flag(&args[2..], "--max-bytes");
            match injection_scan::run_scan_injection_command(&target, max_bytes) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("scan_injection_error", &msg),
            }
        }
        "search-workspace" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少工作区路径参数"));
            let flags = &args[2..];
            let query = parse_str_flag(flags, "--query")
                .unwrap_or_else(|| emit_error("usage", "缺少 --query 参数"));
            let case_sensitive = has_flag(flags, "--case-sensitive");
            let max_files = parse_usize_flag(flags, "--max-files");
            let max_matches = parse_usize_flag(flags, "--max-matches");
            match workspace_search::run_search_workspace_command(
                &target,
                query,
                case_sensitive,
                max_files,
                max_matches,
            ) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("search_error", &msg),
            }
        }
        "list-symbols" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少工作区路径参数"));
            let flags = &args[2..];
            let max_files = parse_usize_flag(flags, "--max-files");
            let max_symbols = parse_usize_flag(flags, "--max-symbols");
            match workspace_search::run_list_symbols_command(&target, max_files, max_symbols) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("symbols_error", &msg),
            }
        }
        "repo-map" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少工作区路径参数"));
            let flags = &args[2..];
            let max_files = parse_usize_flag(flags, "--max-files");
            let max_chars = parse_usize_flag(flags, "--max-chars");
            let max_syms = parse_usize_flag(flags, "--max-symbols-per-file");
            match workspace_search::run_repo_map_command(&target, max_files, max_chars, max_syms) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("repo_map_error", &msg),
            }
        }
        "verify-patch-pack" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少补丁交接包 ZIP 路径参数"));
            match zip_verify::verify_patch_pack_file(&target) {
                Ok(val) => emit_json(&val),
                Err(fail) => emit_error(fail.code, &fail.message),
            }
        }
        "hash-fingerprint" => {
            let target = args
                .get(1)
                .map(PathBuf::from)
                .unwrap_or_else(|| emit_error("usage", "缺少 engagements 目录参数"));
            let cap = parse_usize_flag(&args[2..], "--max-content-bytes").map(|n| n as u64);
            match workspace_search::run_hash_fingerprint_command(&target, cap) {
                Ok(val) => emit_json(&val),
                Err(msg) => emit_error("fingerprint_error", &msg),
            }
        }
        "serve-stdio" => {
            let mode = serve_stdio::WorkerMode::from_str_opt(parse_str_flag(&args[1..], "--mode"));
            if let Err(err) = serve_stdio::run_serve_stdio(mode, VERSION) {
                emit_error("serve_stdio_error", &format!("常驻管道异常退出：{}", err));
            }
        }
        other => emit_error("unknown_command", &format!("未知子命令：{}", other)),
    }
}
