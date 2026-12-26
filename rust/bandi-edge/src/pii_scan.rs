//! Streaming CJK-safe PII/secret/host-path scanner & streaming SHA-256 digester.
//! NEVER echoes raw PII or secret values into JSON output.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};

use crate::json_util::{json_bool, json_str, json_u64, JsonValue};
use crate::sha256::{sha256_hex, Sha256};

const SKIP_DIRS: &[&str] = &[
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "target",
    ".pytest_cache",
    "dist",
    "build",
];
const MAX_FINDINGS: usize = 200;
const MAX_FILE_SCAN_BYTES: u64 = 32 * 1024 * 1024; // 32 MiB per text file

pub fn contains_email(text: &str) -> bool {
    let bytes = text.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if b == b'@' && i > 0 && i + 4 < bytes.len() {
            // Check local part backwards
            let mut l = i;
            while l > 0 && is_email_char(bytes[l - 1]) {
                l -= 1;
            }
            if l == i {
                continue;
            }
            // Check domain part forwards with at least one dot and >=2 alpha TLD
            let mut r = i + 1;
            let mut last_dot: Option<usize> = None;
            while r < bytes.len() && is_email_char(bytes[r]) {
                if bytes[r] == b'.' {
                    last_dot = Some(r);
                }
                r += 1;
            }
            if let Some(dot) = last_dot {
                let tld_len = r - dot - 1;
                if dot > i + 1
                    && tld_len >= 2
                    && bytes[dot + 1..r].iter().all(|c| c.is_ascii_alphabetic())
                {
                    return true;
                }
            }
        }
    }
    false
}

fn is_email_char(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-' | b'+' | b'%')
}

/// CJK-safe mainland China mobile phone detector: `(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}(?!\d)`.
pub fn contains_cn_phone(text: &str) -> bool {
    let bytes = text.as_bytes();
    let len = bytes.len();
    for i in 0..len {
        if bytes[i] != b'1' {
            continue;
        }
        // Left boundary: must not be preceded by an ASCII digit (unless part of +86 / 86 separator)
        if i > 0 && bytes[i - 1].is_ascii_digit() {
            // Allow exact `86` prefix right before `1` ONLY if preceded by non-digit (e.g. +86138...)
            let is_86_prefix = i >= 2
                && bytes[i - 2] == b'8'
                && bytes[i - 1] == b'6'
                && (i == 2 || !bytes[i - 3].is_ascii_digit());
            if !is_86_prefix {
                continue;
            }
        }
        if i + 10 >= len {
            continue;
        }
        if !(b'3'..=b'9').contains(&bytes[i + 1]) || !bytes[i + 2].is_ascii_digit() {
            continue;
        }
        let mut p = i + 3;
        if p < len && (bytes[p] == b' ' || bytes[p] == b'-') {
            p += 1;
        }
        if p + 4 > len || !bytes[p..p + 4].iter().all(|b| b.is_ascii_digit()) {
            continue;
        }
        p += 4;
        if p < len && (bytes[p] == b' ' || bytes[p] == b'-') {
            p += 1;
        }
        if p + 4 > len || !bytes[p..p + 4].iter().all(|b| b.is_ascii_digit()) {
            continue;
        }
        p += 4;
        if p < len && bytes[p].is_ascii_digit() {
            continue;
        }
        return true;
    }
    false
}

/// 18-char CN national ID detector: `(?<!\d)\d{17}[\dXx](?!\d)`.
pub fn contains_cn_id(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.len() < 18 {
        return false;
    }
    for i in 0..=bytes.len() - 18 {
        if i > 0 && bytes[i - 1].is_ascii_digit() {
            continue;
        }
        if !bytes[i..i + 17].iter().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let last = bytes[i + 17];
        if !(last.is_ascii_digit() || last == b'X' || last == b'x') {
            continue;
        }
        if i + 18 < bytes.len() && bytes[i + 18].is_ascii_digit() {
            continue;
        }
        return true;
    }
    false
}

/// Unanchored host absolute path detector (Windows drive, UNC, POSIX system roots).
pub fn contains_abs_path(text: &str) -> bool {
    let bytes = text.as_bytes();
    let len = bytes.len();
    // 1. Windows drive path e.g. C:\ or G:/
    for i in 0..len.saturating_sub(3) {
        if bytes[i].is_ascii_alphabetic()
            && bytes[i + 1] == b':'
            && (bytes[i + 2] == b'\\' || bytes[i + 2] == b'/')
            && !bytes[i + 3].is_ascii_whitespace()
            && (i == 0 || !(bytes[i - 1].is_ascii_alphanumeric() || bytes[i - 1] == b'_'))
        {
            return true;
        }
    }
    // 2. UNC path \\host\share
    for i in 0..len.saturating_sub(4) {
        if bytes[i] == b'\\' && bytes[i + 1] == b'\\' && bytes[i + 2].is_ascii_alphanumeric() {
            let mut j = i + 2;
            while j < len
                && (bytes[j].is_ascii_alphanumeric()
                    || bytes[j] == b'.'
                    || bytes[j] == b'-'
                    || bytes[j] == b'_')
            {
                j += 1;
            }
            if j + 1 < len && bytes[j] == b'\\' && !bytes[j + 1].is_ascii_whitespace() {
                return true;
            }
        }
    }
    // 3. POSIX roots
    let lower = text.to_ascii_lowercase();
    for root in [
        "/users/", "/home/", "/etc/", "/var/", "/opt/", "/root/", "/tmp/", "/mnt/", "/srv/",
    ] {
        let mut start = 0usize;
        while let Some(rel) = lower[start..].find(root) {
            let abs = start + rel;
            let left_ok = abs == 0
                || !(lower.as_bytes()[abs - 1].is_ascii_alphanumeric()
                    || matches!(lower.as_bytes()[abs - 1], b'_' | b'.' | b'/'));
            if left_ok && abs + root.len() < lower.len() {
                return true;
            }
            start = abs + root.len();
        }
    }
    false
}

/// Secret token detector matching Bandi security_primitives.SECRET_PATTERN_RE.
pub fn contains_secret_token(text: &str) -> bool {
    let lower = text.to_ascii_lowercase();
    if lower.contains("begin private key")
        || lower.contains("begin rsa private key")
        || lower.contains("begin ec private key")
        || lower.contains("begin dsa private key")
        || lower.contains("begin openssh private key")
    {
        return true;
    }
    let bytes = text.as_bytes();
    let lower_bytes = lower.as_bytes();
    let check_prefix = |prefix: &[u8], min_tail: usize, pred: fn(u8) -> bool| -> bool {
        let mut start = 0usize;
        let plen = prefix.len();
        while start + plen + min_tail <= bytes.len() {
            if lower_bytes[start..].starts_with(prefix) {
                let tail = &bytes[start + plen..];
                let count = tail.iter().take_while(|&&b| pred(b)).count();
                if count >= min_tail {
                    return true;
                }
            }
            start += 1;
        }
        false
    };
    let is_token = |b: u8| b.is_ascii_alphanumeric() || b == b'_' || b == b'-';
    let is_alnum = |b: u8| b.is_ascii_alphanumeric();
    let is_alnum_u = |b: u8| b.is_ascii_alphanumeric() || b == b'_';
    let is_upper_num = |b: u8| b.is_ascii_uppercase() || b.is_ascii_digit();

    check_prefix(b"sk-", 16, is_token)
        || check_prefix(b"ghp_", 16, is_alnum)
        || check_prefix(b"github_pat_", 20, is_alnum_u)
        || check_prefix(b"akia", 16, is_upper_num)
        || check_prefix(b"xoxb-", 10, |b| b.is_ascii_alphanumeric() || b == b'-')
        || check_prefix(b"xoxp-", 10, |b| b.is_ascii_alphanumeric() || b == b'-')
        || check_prefix(b"xoxa-", 10, |b| b.is_ascii_alphanumeric() || b == b'-')
        || check_prefix(b"aiza", 20, is_token)
}

pub fn scan_line_kinds(line: &str) -> Vec<&'static str> {
    let mut hits = Vec::new();
    if contains_secret_token(line) {
        hits.push("secret_token");
    }
    if contains_email(line) {
        hits.push("email");
    }
    if contains_cn_phone(line) {
        hits.push("cn_phone");
    }
    if contains_cn_id(line) {
        hits.push("cn_id");
    }
    if contains_abs_path(line) {
        hits.push("abs_path");
    }
    hits
}

pub fn hash_file_streaming(path: &Path) -> Result<(String, u64), String> {
    let mut file = File::open(path).map_err(|e| format!("无法打开文件：{}", e))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    let mut total: u64 = 0;
    loop {
        let n = file.read(&mut buf).map_err(|e| format!("读取失败：{}", e))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
        total += n as u64;
    }
    Ok((hasher.finalize_hex(), total))
}

fn collect_files(root: &Path, max_files: usize) -> Result<Vec<PathBuf>, String> {
    if root.is_file() {
        return Ok(vec![root.to_path_buf()]);
    }
    if !root.is_dir() {
        return Err("目标路径不存在".to_string());
    }
    let mut out = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let mut entries: Vec<PathBuf> = fs::read_dir(&dir)
            .map_err(|e| format!("无法遍历目录：{}", e))?
            .filter_map(|e| e.ok().map(|x| x.path()))
            .collect();
        entries.sort();
        for p in entries {
            if out.len() >= max_files {
                break;
            }
            let meta = match fs::symlink_metadata(&p) {
                Ok(m) => m,
                Err(_) => continue,
            };
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                let name = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
                if !SKIP_DIRS.contains(&name) {
                    stack.push(p);
                }
            } else if meta.is_file() {
                out.push(p);
            }
        }
    }
    out.sort();
    Ok(out)
}

pub fn run_sha256_command(target: &Path, max_files: usize) -> Result<JsonValue, String> {
    if target.is_file() {
        let (digest, bytes) = hash_file_streaming(target)?;
        let mut map = BTreeMap::new();
        map.insert("ok".to_string(), json_bool(true));
        map.insert("engine".to_string(), json_str("rust_bandi_edge"));
        map.insert("kind".to_string(), json_str("file"));
        map.insert("bytes".to_string(), json_u64(bytes));
        map.insert("sha256".to_string(), json_str(digest));
        return Ok(JsonValue::Object(map));
    }
    let files = collect_files(target, max_files)?;
    let mut entries = Vec::with_capacity(files.len());
    let mut total_bytes: u64 = 0;
    for f in &files {
        let rel = f
            .strip_prefix(target)
            .unwrap_or(f)
            .to_string_lossy()
            .replace('\\', "/");
        let (digest, bytes) = hash_file_streaming(f)?;
        total_bytes = total_bytes.saturating_add(bytes);
        let mut m = BTreeMap::new();
        m.insert("bytes".to_string(), json_u64(bytes));
        m.insert("path".to_string(), json_str(rel));
        m.insert("sha256".to_string(), json_str(digest));
        entries.push(JsonValue::Object(m));
    }
    let dir_digest = sha256_hex(JsonValue::Array(entries.clone()).to_canonical_json().as_bytes());
    let mut map = BTreeMap::new();
    map.insert("ok".to_string(), json_bool(true));
    map.insert("engine".to_string(), json_str("rust_bandi_edge"));
    map.insert("kind".to_string(), json_str("directory"));
    map.insert("file_count".to_string(), json_u64(entries.len() as u64));
    map.insert("total_bytes".to_string(), json_u64(total_bytes));
    map.insert("bundle_sha256".to_string(), json_str(dir_digest));
    map.insert("files".to_string(), JsonValue::Array(entries));
    Ok(JsonValue::Object(map))
}

pub fn run_scan_pii_command(target: &Path, max_files: usize) -> Result<JsonValue, String> {
    let files = collect_files(target, max_files)?;
    let base_dir = if target.is_dir() {
        target
    } else {
        target.parent().unwrap_or(target)
    };
    let mut counts: BTreeMap<String, u64> = BTreeMap::new();
    let mut findings: Vec<JsonValue> = Vec::new();
    let mut total_findings: u64 = 0;
    let mut files_scanned: u64 = 0;
    let mut skipped_binary_or_large: u64 = 0;
    let mut truncated = false;

    for f in &files {
        let meta = match fs::metadata(f) {
            Ok(m) => m,
            Err(_) => continue,
        };
        if meta.len() > MAX_FILE_SCAN_BYTES {
            skipped_binary_or_large += 1;
            continue;
        }
        let mut probe_file = match File::open(f) {
            Ok(file) => file,
            Err(_) => continue,
        };
        let mut head = [0u8; 4096];
        let head_n = probe_file.read(&mut head).unwrap_or(0);
        if head[..head_n].contains(&0u8) {
            skipped_binary_or_large += 1;
            continue;
        }
        drop(probe_file);

        let file = match File::open(f) {
            Ok(file) => file,
            Err(_) => continue,
        };
        let rel = f
            .strip_prefix(base_dir)
            .unwrap_or(f)
            .to_string_lossy()
            .replace('\\', "/");
        files_scanned += 1;
        let reader = BufReader::new(file);
        for (line_idx, line_res) in reader.lines().enumerate() {
            let line = match line_res {
                Ok(l) => l,
                Err(_) => break,
            };
            for kind in scan_line_kinds(&line) {
                total_findings += 1;
                *counts.entry(kind.to_string()).or_insert(0) += 1;
                if findings.len() < MAX_FINDINGS {
                    let mut item = BTreeMap::new();
                    item.insert("kind".to_string(), json_str(kind));
                    item.insert("line".to_string(), json_u64((line_idx + 1) as u64));
                    item.insert("rel_path".to_string(), json_str(&rel));
                    findings.push(JsonValue::Object(item));
                } else {
                    truncated = true;
                }
            }
        }
    }

    let counts_obj = counts
        .into_iter()
        .map(|(k, v)| (k, json_u64(v)))
        .collect::<BTreeMap<_, _>>();
    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("files_scanned".to_string(), json_u64(files_scanned));
    out.insert(
        "skipped_binary_or_large".to_string(),
        json_u64(skipped_binary_or_large),
    );
    out.insert("total_findings".to_string(), json_u64(total_findings));
    out.insert("counts_by_kind".to_string(), JsonValue::Object(counts_obj));
    out.insert("findings".to_string(), JsonValue::Array(findings));
    out.insert("truncated".to_string(), json_bool(truncated));
    Ok(JsonValue::Object(out))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_cjk_adjacent_cn_phone() {
        assert!(contains_cn_phone("客户联系电话13800138000请查收"));
        assert!(contains_cn_phone("+86-139 1234 5678"));
        assert!(!contains_cn_phone("订单号123456789012345"));
    }

    #[test]
    fn detects_abs_paths_and_emails() {
        assert!(contains_email("contact alice@corp.example for info"));
        assert!(contains_abs_path("path=C:\\Users\\alice\\secret.txt"));
        assert!(contains_abs_path("see /Users/alice/config.yaml"));
        assert!(!contains_abs_path("relative/reports/ev-1.md"));
    }

    #[test]
    fn detects_synthetic_secret_without_false_positive_on_sha256() {
        let synthetic = format!("{}{}", "sk-", "AbCdEfGh1234567890XYZ");
        assert!(contains_secret_token(&synthetic));
        assert!(!contains_secret_token(
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        ));
    }
}
