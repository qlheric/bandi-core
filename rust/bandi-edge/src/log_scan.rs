//! Constant-memory streaming line-by-line PII / secret / PEM / host-path log scanner.
//! Zero external crates; never echoes raw sensitive values.

use std::collections::BTreeMap;
use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::Path;

use crate::json_util::{json_bool, json_str, json_u64, JsonValue};
use crate::pii_scan::{
    contains_abs_path, contains_cn_id, contains_cn_phone, contains_email, contains_secret_token,
};

const DEFAULT_MAX_LINES: usize = 50_000;
const MAX_SAMPLE_LINE_NUMBERS: usize = 50;
const MAX_LINE_BYTES: usize = 64 * 1024;

const SENSITIVE_KEYWORDS: &[&str] = &[
    "password=",
    "secret=",
    "token=",
    "authorization:",
    "postgresql://",
    "postgres://",
];

/// Read one line with strict memory bound (`max_bytes`), safely accepting non-UTF-8 bytes
/// and discarding any remainder past `max_bytes` until `\n` or EOF.
fn read_bounded_line_bytes<R: BufRead>(
    reader: &mut R,
    out: &mut Vec<u8>,
    max_bytes: usize,
) -> std::io::Result<usize> {
    out.clear();
    let mut total_read: usize = 0;
    loop {
        let avail = reader.fill_buf()?;
        if avail.is_empty() {
            return Ok(total_read);
        }
        if let Some(pos) = avail.iter().position(|&b| b == b'\n') {
            let take_end = pos + 1;
            let room = max_bytes.saturating_sub(out.len());
            if room > 0 {
                let copy_len = take_end.min(room);
                out.extend_from_slice(&avail[..copy_len]);
            }
            total_read += take_end;
            reader.consume(take_end);
            return Ok(total_read);
        }
        let avail_len = avail.len();
        let room = max_bytes.saturating_sub(out.len());
        if room > 0 {
            let copy_len = avail_len.min(room);
            out.extend_from_slice(&avail[..copy_len]);
        }
        total_read += avail_len;
        reader.consume(avail_len);
    }
}

pub fn run_scan_log_command(path: &Path, max_lines: Option<usize>) -> Result<JsonValue, String> {
    if !path.is_file() {
        return Err("目标日志文件不存在".to_string());
    }
    let cap = max_lines.unwrap_or(DEFAULT_MAX_LINES).clamp(1, 500_000);
    let file = File::open(path).map_err(|e| format!("无法打开日志文件：{}", e))?;
    let mut reader = BufReader::with_capacity(64 * 1024, file);
    let mut raw_buf: Vec<u8> = Vec::with_capacity(4096);

    let mut lines_scanned: usize = 0;
    let mut truncated = false;
    let mut in_pem = false;
    let mut sensitive_lines: usize = 0;
    let mut counts: BTreeMap<&'static str, usize> = BTreeMap::new();
    let mut flagged_line_numbers: Vec<JsonValue> = Vec::new();

    loop {
        let n = read_bounded_line_bytes(&mut reader, &mut raw_buf, MAX_LINE_BYTES)
            .map_err(|e| format!("读取日志流失败：{}", e))?;
        if n == 0 {
            break;
        }
        if lines_scanned >= cap {
            truncated = true;
            break;
        }
        lines_scanned += 1;
        let decoded = String::from_utf8_lossy(&raw_buf);
        let line = decoded.trim_end_matches(&['\r', '\n'][..]);
        let lower = line.to_ascii_lowercase();
        let mut hit = false;

        if lower.contains("-----begin") {
            in_pem = true;
            *counts.entry("pem_block").or_insert(0) += 1;
            hit = true;
            if lower.contains("-----end") {
                in_pem = false;
            }
        } else if in_pem {
            *counts.entry("pem_block").or_insert(0) += 1;
            hit = true;
            if lower.contains("-----end") {
                in_pem = false;
            }
        }

        if contains_email(line) {
            *counts.entry("email").or_insert(0) += 1;
            hit = true;
        }
        if contains_cn_phone(line) {
            *counts.entry("cn_mobile").or_insert(0) += 1;
            hit = true;
        }
        if contains_cn_id(line) {
            *counts.entry("cn_id").or_insert(0) += 1;
            hit = true;
        }
        if contains_secret_token(line) || SENSITIVE_KEYWORDS.iter().any(|kw| lower.contains(kw)) {
            *counts.entry("secret_or_dsn").or_insert(0) += 1;
            hit = true;
        }
        if contains_abs_path(line) {
            *counts.entry("abs_path").or_insert(0) += 1;
            hit = true;
        }

        if hit {
            sensitive_lines += 1;
            if flagged_line_numbers.len() < MAX_SAMPLE_LINE_NUMBERS {
                flagged_line_numbers.push(json_u64(lines_scanned as u64));
            }
        }
    }

    let mut counts_obj = BTreeMap::new();
    for (k, v) in counts {
        counts_obj.insert(k.to_string(), json_u64(v as u64));
    }

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("clean".to_string(), json_bool(sensitive_lines == 0));
    out.insert("lines_scanned".to_string(), json_u64(lines_scanned as u64));
    out.insert("sensitive_lines".to_string(), json_u64(sensitive_lines as u64));
    out.insert("truncated".to_string(), json_bool(truncated));
    out.insert("counts".to_string(), JsonValue::Object(counts_obj));
    out.insert(
        "sample_line_numbers".to_string(),
        JsonValue::Array(flagged_line_numbers),
    );
    Ok(JsonValue::Object(out))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;
    use std::fs;
    use std::process;

    #[test]
    fn scan_log_detects_pii_and_pem_without_echoing_values() {
        let base = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_logscan_test_{}", process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();

        let log_file = base.join("server.log");
        let pem_b = ["-----BEGIN ", "PRIVATE KEY-----"].concat();
        let pem_e = ["-----END ", "PRIVATE KEY-----"].concat();
        fs::write(
            &log_file,
            format!(
                "INFO boot ok\nWARN contact bob@pharma.example tel 13912345678\n{}\nMIIE_BODY\n{}\nINFO done\n",
                pem_b, pem_e
            ),
        )
        .unwrap();

        let res = run_scan_log_command(&log_file, Some(100)).unwrap();
        let js = res.to_canonical_json();
        assert!(js.contains("\"ok\":true"));
        assert!(js.contains("\"clean\":false"));
        assert!(js.contains("\"sensitive_lines\":4"));
        assert!(!js.contains("bob@pharma.example"));
        assert!(!js.contains("13912345678"));
        assert!(!js.contains("MIIE_BODY"));

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn scan_log_handles_invalid_utf8_and_overlong_line_bounded() {
        let base = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_logscan_bin_{}", process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();

        let log_file = base.join("mixed.log");
        let mut bytes: Vec<u8> = b"INFO binary \xff\xfe\xfd email carol@pharma.example\n".to_vec();
        bytes.extend(std::iter::repeat(b'A').take(200 * 1024));
        bytes.push(b'\n');
        bytes.extend_from_slice(b"INFO tail clean\n");
        fs::write(&log_file, &bytes).unwrap();

        let res = run_scan_log_command(&log_file, Some(100)).unwrap();
        let js = res.to_canonical_json();
        assert!(js.contains("\"ok\":true"));
        assert!(js.contains("\"lines_scanned\":3"));
        assert!(js.contains("\"sensitive_lines\":1"));
        assert!(!js.contains("carol@pharma.example"));

        let _ = fs::remove_dir_all(&base);
    }
}
