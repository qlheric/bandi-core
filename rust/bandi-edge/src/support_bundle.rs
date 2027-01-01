//! Zero-dependency sanitized support bundle generator (`bandi-edge support-bundle`).
//!
//! Produces a valid STORE ZIP archive (IEEE CRC-32 + SHA-256 manifest, zero external crates,
//! `#![forbid(unsafe_code)]`) containing:
//! - `doctor-report.json` (fresh host/air-gap diagnostics)
//! - sanitized tails of safe diagnostic logs (`*.log`, `*.jsonl`, max 32 KiB/file, max 24 files)
//! - `support-manifest.json` (per-file SHA-256 + canonical `bundle_sha256`)
//!
//! Hard privacy boundaries:
//! - NEVER includes `.env`, `token`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.sqlite*`, `*.db`,
//!   `*.zip`, `raw/`, `uploads/`, `sessions/`, `invites/`, `otp/`;
//! - Scrubs every text line containing PII/secrets/host paths BEFORE writing into ZIP.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crate::doctor::run_doctor;
use crate::json_util::{json_bool, json_str, json_u64, JsonValue};
use crate::pii_scan::{contains_abs_path, contains_cn_id, contains_cn_phone, contains_email, contains_secret_token};
use crate::sha256::{crc32, hmac_sha256_hex, sha256_hex};

const MAX_LOG_FILES: usize = 24;
const MAX_TAIL_BYTES: usize = 32 * 1024;
const SKIP_DIR_NAMES: &[&str] = &[
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    "raw",
    "uploads",
    "sessions",
    "invites",
    "otp",
    ".sessions",
    ".locks",
    "engagements",
    "portal",
    "external-receipts",
    "eval-runs",
    "eval_runs",
    "context-ledger",
    "ac-runs",
    "snapshots",
    "approvals",
    "change-requests",
];
const FORBIDDEN_FILENAMES: &[&str] = &[
    ".env",
    "token",
    "id_rsa",
    "id_ed25519",
    "events.jsonl",
    "audit.jsonl",
    "deletion-ledger.jsonl",
    "index.jsonl",
];
const FORBIDDEN_EXTS: &[&str] = &[".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db", ".zip"];

fn is_allowed_log_file(path: &Path) -> bool {
    let fname = match path.file_name().and_then(|s| s.to_str()) {
        Some(n) => n.to_ascii_lowercase(),
        None => return false,
    };
    if FORBIDDEN_FILENAMES.contains(&fname.as_str()) {
        return false;
    }
    if FORBIDDEN_EXTS.iter().any(|ext| fname.ends_with(ext)) {
        return false;
    }
    fname.ends_with(".log") || fname.ends_with(".jsonl")
}

fn looks_like_pem_base64_body(line: &str) -> bool {
    let s = line.trim();
    if s.len() < 48 || s.len() > 256 {
        return false;
    }
    let mut has_upper = false;
    let mut has_lower = false;
    let mut has_digit_or_sym = false;
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' => has_upper = true,
            b'a'..=b'z' => has_lower = true,
            b'0'..=b'9' | b'+' | b'/' | b'=' => has_digit_or_sym = true,
            _ => return false,
        }
    }
    has_upper && has_lower && has_digit_or_sym
}

/// Read at most the last `max_bytes` of a file using bounded Seek (never loads huge logs into RAM),
/// dropping any truncated leading partial line when truncated.
fn read_bounded_tail(fpath: &Path, max_bytes: usize) -> std::io::Result<Vec<u8>> {
    let mut f = File::open(fpath)?;
    let file_len = f.metadata()?.len();
    let mut buf = Vec::new();
    if file_len > max_bytes as u64 {
        f.seek(SeekFrom::End(-(max_bytes as i64)))?;
        f.take(max_bytes as u64).read_to_end(&mut buf)?;
        match buf.iter().position(|&b| b == b'\n') {
            Some(idx) => Ok(buf[idx + 1..].to_vec()),
            None => Ok(Vec::new()),
        }
    } else {
        f.take(max_bytes as u64).read_to_end(&mut buf)?;
        Ok(buf)
    }
}

/// Line-level fail-closed sanitizer with multi-line PEM private-key block state machine:
/// any PEM block (BEGIN..END), orphan END after 32 KiB tail truncation, standalone base64 key line,
/// or line containing email, CN phone, CN ID, secret token, or host absolute path is replaced.
pub fn sanitize_diagnostic_text(raw: &str) -> (String, usize) {
    let mut out: Vec<&str> = Vec::new();
    let mut redacted_lines = 0usize;
    let mut in_pem_block = false;
    for line in raw.lines() {
        let lower = line.to_ascii_lowercase();
        if lower.contains("-----begin") {
            in_pem_block = true;
            out.push("[REDACTED_SENSITIVE_LINE]");
            redacted_lines += 1;
            if lower.contains("-----end") {
                in_pem_block = false;
            }
            continue;
        }
        if in_pem_block {
            out.push("[REDACTED_SENSITIVE_LINE]");
            redacted_lines += 1;
            if lower.contains("-----end") {
                in_pem_block = false;
            }
            continue;
        }
        if lower.contains("-----end") {
            // Orphan -----END means -----BEGIN fell before the 32 KiB tail window:
            // retroactively scrub every prior line in this tail buffer so zero PEM body leaks.
            for prev in &mut out {
                if *prev != "[REDACTED_SENSITIVE_LINE]" {
                    *prev = "[REDACTED_SENSITIVE_LINE]";
                    redacted_lines += 1;
                }
            }
            out.push("[REDACTED_SENSITIVE_LINE]");
            redacted_lines += 1;
            continue;
        }
        let has_sensitive_kw = lower.contains("password")
            || lower.contains("secret")
            || lower.contains("token=")
            || lower.contains("authorization:")
            || lower.contains("postgresql://")
            || lower.contains("postgres://");
        if has_sensitive_kw
            || looks_like_pem_base64_body(line)
            || contains_email(line)
            || contains_cn_phone(line)
            || contains_cn_id(line)
            || contains_secret_token(line)
            || contains_abs_path(line)
        {
            out.push("[REDACTED_SENSITIVE_LINE]");
            redacted_lines += 1;
        } else {
            out.push(line);
        }
    }
    (out.join("\n"), redacted_lines)
}

fn collect_safe_logs(root: &Path, dir: &Path, out: &mut Vec<(String, PathBuf)>) {
    if out.len() >= MAX_LOG_FILES {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    paths.sort();
    for p in paths {
        if out.len() >= MAX_LOG_FILES {
            break;
        }
        if p.is_symlink() {
            continue;
        }
        if p.is_dir() {
            let dname = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
            if SKIP_DIR_NAMES.contains(&dname) {
                continue;
            }
            collect_safe_logs(root, &p, out);
        } else if p.is_file() && is_allowed_log_file(&p) {
            if let Ok(rel) = p.strip_prefix(root) {
                let rel_posix = rel.to_string_lossy().replace('\\', "/");
                out.push((format!("logs/{}", rel_posix), p));
            }
        }
    }
}

/// Write a standard STORE (method 0) ZIP archive using pure safe Rust and IEEE CRC-32.
fn write_store_zip(out_path: &Path, entries: &BTreeMap<String, Vec<u8>>) -> Result<(), String> {
    if let Some(parent) = out_path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|e| format!("无法创建输出目录：{}", e))?;
        }
    }
    let mut buf: Vec<u8> = Vec::new();
    let mut central_dir: Vec<u8> = Vec::new();
    let mut entry_count: u16 = 0;

    for (name, data) in entries {
        let name_bytes = name.as_bytes();
        if name_bytes.len() > u16::MAX as usize || data.len() > u32::MAX as usize {
            return Err(format!("ZIP 条目超出大小限制：{}", name));
        }
        let local_offset = buf.len() as u32;
        let checksum = crc32(data);
        let size_u32 = data.len() as u32;
        let name_len_u16 = name_bytes.len() as u16;

        // Local file header (30 bytes + filename + data)
        buf.extend_from_slice(&0x04034b50u32.to_le_bytes()); // signature
        buf.extend_from_slice(&20u16.to_le_bytes());         // version needed (2.0)
        buf.extend_from_slice(&0x0800u16.to_le_bytes());     // UTF-8 filename flag
        buf.extend_from_slice(&0u16.to_le_bytes());          // method = STORE (0)
        buf.extend_from_slice(&0u16.to_le_bytes());          // mod time
        buf.extend_from_slice(&0u16.to_le_bytes());          // mod date
        buf.extend_from_slice(&checksum.to_le_bytes());      // CRC-32
        buf.extend_from_slice(&size_u32.to_le_bytes());      // compressed size
        buf.extend_from_slice(&size_u32.to_le_bytes());      // uncompressed size
        buf.extend_from_slice(&name_len_u16.to_le_bytes());  // filename len
        buf.extend_from_slice(&0u16.to_le_bytes());          // extra len
        buf.extend_from_slice(name_bytes);
        buf.extend_from_slice(data);

        // Central directory header (46 bytes + filename)
        central_dir.extend_from_slice(&0x02014b50u32.to_le_bytes()); // signature
        central_dir.extend_from_slice(&20u16.to_le_bytes());         // version made by
        central_dir.extend_from_slice(&20u16.to_le_bytes());         // version needed
        central_dir.extend_from_slice(&0x0800u16.to_le_bytes());     // UTF-8 flag
        central_dir.extend_from_slice(&0u16.to_le_bytes());          // method = STORE
        central_dir.extend_from_slice(&0u16.to_le_bytes());          // mod time
        central_dir.extend_from_slice(&0u16.to_le_bytes());          // mod date
        central_dir.extend_from_slice(&checksum.to_le_bytes());
        central_dir.extend_from_slice(&size_u32.to_le_bytes());
        central_dir.extend_from_slice(&size_u32.to_le_bytes());
        central_dir.extend_from_slice(&name_len_u16.to_le_bytes());
        central_dir.extend_from_slice(&0u16.to_le_bytes());          // extra len
        central_dir.extend_from_slice(&0u16.to_le_bytes());          // comment len
        central_dir.extend_from_slice(&0u16.to_le_bytes());          // disk number
        central_dir.extend_from_slice(&0u16.to_le_bytes());          // internal attrs
        central_dir.extend_from_slice(&0u32.to_le_bytes());          // external attrs
        central_dir.extend_from_slice(&local_offset.to_le_bytes());  // local header offset
        central_dir.extend_from_slice(name_bytes);

        entry_count = entry_count.checked_add(1).ok_or_else(|| "ZIP 条目数溢出".to_string())?;
    }

    let cd_offset = buf.len() as u32;
    let cd_size = central_dir.len() as u32;
    buf.extend_from_slice(&central_dir);

    // End of central directory record (22 bytes)
    buf.extend_from_slice(&0x06054b50u32.to_le_bytes()); // EOCD signature
    buf.extend_from_slice(&0u16.to_le_bytes());          // disk number
    buf.extend_from_slice(&0u16.to_le_bytes());          // start disk
    buf.extend_from_slice(&entry_count.to_le_bytes());   // entries on disk
    buf.extend_from_slice(&entry_count.to_le_bytes());   // total entries
    buf.extend_from_slice(&cd_size.to_le_bytes());       // CD size
    buf.extend_from_slice(&cd_offset.to_le_bytes());     // CD offset
    buf.extend_from_slice(&0u16.to_le_bytes());          // comment len

    let mut f = File::create(out_path).map_err(|e| format!("无法写入支持包 ZIP：{}", e))?;
    f.write_all(&buf).map_err(|e| format!("写入支持包 ZIP 失败：{}", e))?;
    Ok(())
}

pub fn run_support_bundle(
    data_dir: &Path,
    out_zip: &Path,
    ports: &[u16],
    airgap_mode: bool,
    version: &str,
    hmac_key: Option<&[u8]>,
) -> Result<JsonValue, String> {
    let report = run_doctor(Some(data_dir), ports, airgap_mode, false, version);
    let mut entries: BTreeMap<String, Vec<u8>> = BTreeMap::new();
    entries.insert(
        "doctor-report.json".to_string(),
        report.to_json(version).to_canonical_json().into_bytes(),
    );

    let mut logs: Vec<(String, PathBuf)> = Vec::new();
    if data_dir.is_dir() {
        collect_safe_logs(data_dir, data_dir, &mut logs);
    }
    let mut total_redacted_lines: usize = 0;
    for (zip_name, fpath) in &logs {
        let Ok(tail_bytes) = read_bounded_tail(fpath, MAX_TAIL_BYTES) else {
            continue;
        };
        let text = String::from_utf8_lossy(&tail_bytes);
        let (clean, redacted) = sanitize_diagnostic_text(&text);
        total_redacted_lines += redacted;
        entries.insert(zip_name.clone(), clean.into_bytes());
    }

    // Build support-manifest.json with per-file SHA-256 + canonical bundle_sha256
    let mut files_meta = BTreeMap::new();
    for (name, bytes) in &entries {
        let mut fm = BTreeMap::new();
        fm.insert("bytes".to_string(), json_u64(bytes.len() as u64));
        fm.insert("sha256".to_string(), json_str(&sha256_hex(bytes)));
        files_meta.insert(name.clone(), JsonValue::Object(fm));
    }
    let files_json_str = JsonValue::Object(files_meta.clone()).to_canonical_json();
    let bundle_sha = sha256_hex(files_json_str.as_bytes());

    let hmac_sig = hmac_key
        .filter(|k| !k.is_empty())
        .map(|k| hmac_sha256_hex(k, bundle_sha.as_bytes()));

    let mut manifest = BTreeMap::new();
    manifest.insert("schema_version".to_string(), json_str("bandi-support-bundle/1.0"));
    manifest.insert("engine".to_string(), json_str("rust_bandi_edge"));
    manifest.insert("version".to_string(), json_str(version));
    manifest.insert("doctor_ok".to_string(), json_bool(report.ok));
    manifest.insert("redacted_lines".to_string(), json_u64(total_redacted_lines as u64));
    manifest.insert("file_count".to_string(), json_u64(entries.len() as u64));
    manifest.insert("bundle_sha256".to_string(), json_str(&bundle_sha));
    manifest.insert("signed".to_string(), json_bool(hmac_sig.is_some()));
    if let Some(ref sig) = hmac_sig {
        manifest.insert("hmac_alg".to_string(), json_str("HMAC-SHA256"));
        manifest.insert("bundle_hmac_sha256".to_string(), json_str(sig));
    }
    manifest.insert("files".to_string(), JsonValue::Object(files_meta));

    entries.insert(
        "support-manifest.json".to_string(),
        JsonValue::Object(manifest).to_canonical_json().into_bytes(),
    );

    write_store_zip(out_zip, &entries)?;
    let zip_bytes = fs::metadata(out_zip).map(|m| m.len()).unwrap_or(0);

    let mut summary = BTreeMap::new();
    summary.insert("ok".to_string(), json_bool(true));
    summary.insert("schema_version".to_string(), json_str("bandi-support-bundle/1.0"));
    summary.insert("engine".to_string(), json_str("rust_bandi_edge"));
    summary.insert("doctor_ok".to_string(), json_bool(report.ok));
    summary.insert("file_count".to_string(), json_u64(entries.len() as u64));
    summary.insert("logs_collected".to_string(), json_u64(logs.len() as u64));
    summary.insert("redacted_lines".to_string(), json_u64(total_redacted_lines as u64));
    summary.insert("bundle_sha256".to_string(), json_str(&bundle_sha));
    summary.insert("signed".to_string(), json_bool(hmac_sig.is_some()));
    if let Some(ref sig) = hmac_sig {
        summary.insert("hmac_alg".to_string(), json_str("HMAC-SHA256"));
        summary.insert("bundle_hmac_sha256".to_string(), json_str(sig));
    }
    summary.insert("zip_bytes".to_string(), json_u64(zip_bytes));
    Ok(JsonValue::Object(summary))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;
    use std::process;

    #[test]
    fn test_support_bundle_scrubs_secrets_and_writes_valid_zip() {
        let base = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_sb_test_{}", process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        // Safe log with PII, synthetic secret, and multi-line PEM block mixed in (DP-02 clean)
        let synth_key = ["sk", "-", "1234567890abcdefghijklmnop"].concat();
        let pem_begin = ["-----BEGIN ", "PRIVATE KEY-----"].concat();
        let pem_end = ["-----END ", "PRIVATE KEY-----"].concat();
        fs::write(
            base.join("app.log"),
            format!(
                "INFO server started ok\nWARN user email alice@pharma.example phone 13812345678\nERROR bearer {}\n{}\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC\n{}\nINFO after pem ok\n",
                synth_key, pem_begin, pem_end
            ),
        )
        .unwrap();
        // Business event/audit ledgers must NEVER enter support bundle
        let eng_dir = base.join("fde").join("engagements").join("e1");
        fs::create_dir_all(&eng_dir).unwrap();
        fs::write(eng_dir.join("events.jsonl"), "{\"signer_display_name\":\"张三机密姓名\"}\n").unwrap();
        // Forbidden secret files must be completely excluded
        fs::write(base.join(".env"), "BANDI_CONSOLE_TOKEN=super-secret-value\n").unwrap();
        fs::write(base.join("token"), "raw-token-must-never-enter-zip\n").unwrap();

        let out_zip = base.join("support.zip");
        let hmac_secret = b"unit-test-hmac-signing-key";
        let res = run_support_bundle(&base, &out_zip, &[], false, "2.2.0", Some(hmac_secret)).unwrap();
        let raw_zip = fs::read(&out_zip).unwrap();
        let raw_str = String::from_utf8_lossy(&raw_zip);
        assert!(raw_str.starts_with("PK\x03\x04"));
        assert!(raw_str.contains("doctor-report.json"));
        assert!(raw_str.contains("support-manifest.json"));
        assert!(raw_str.contains("\"signed\":true"));
        assert!(raw_str.contains("\"hmac_alg\":\"HMAC-SHA256\""));
        assert!(!raw_str.contains("unit-test-hmac-signing-key"));
        assert!(raw_str.contains("[REDACTED_SENSITIVE_LINE]"));
        assert!(raw_str.contains("INFO after pem ok"));
        assert!(!raw_str.contains("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC"));
        assert!(!raw_str.contains("张三机密姓名"));
        assert!(!raw_str.contains("events.jsonl"));
        assert!(!raw_str.contains("alice@pharma.example"));
        assert!(!raw_str.contains("13812345678"));
        assert!(!raw_str.contains("super-secret-value"));
        assert!(!raw_str.contains("raw-token-must-never-enter-zip"));
        assert!(res.to_canonical_json().contains("\"ok\":true"));
        assert!(res.to_canonical_json().contains("\"signed\":true"));

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn test_support_bundle_redacts_mid_pem_across_32k_tail_boundary() {
        let base = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_sb_pem32k_{}", process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();

        let pem_begin = ["-----BEGIN ", "PRIVATE KEY-----"].concat();
        let pem_end = ["-----END ", "PRIVATE KEY-----"].concat();
        // Write > 40 KiB of PEM body lines so BEGIN falls before the 32 KiB tail window
        let mut content = format!("INFO preamble\n{}\n", pem_begin);
        for i in 0..700 {
            content.push_str(&format!("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj{:04}oIBAQC\n", i));
        }
        content.push_str(&format!("{}\nINFO safe_after_huge_pem\n", pem_end));
        fs::write(base.join("huge.log"), content).unwrap();

        let out_zip = base.join("support32k.zip");
        let res = run_support_bundle(&base, &out_zip, &[], false, "2.2.0", None).unwrap();
        let raw_zip = fs::read(&out_zip).unwrap();
        let raw_str = String::from_utf8_lossy(&raw_zip);
        assert!(res.to_canonical_json().contains("\"ok\":true"));
        assert!(raw_str.contains("INFO safe_after_huge_pem"));
        assert!(!raw_str.contains("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj"));
        let _ = fs::remove_dir_all(&base);
    }
}
