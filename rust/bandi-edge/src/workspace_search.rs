//! Multi-core zero-crate workspace code search, top-level symbol indexing & pruned D-031 fingerprint engine (v3.0.0).
//!
//! Guarantees:
//! - `#![forbid(unsafe_code)]`, 0 external crates (uses `std::thread::scope` for multi-core parallelism);
//! - Skips symlinks, blocked/build directories (`.git`, `node_modules`, `.venv`, `target`, `.ssh`, etc.),
//!   binary files (NUL byte in first 4 KiB), and oversized files (`> 512 KiB`);
//! - `run_hash_fingerprint` matches Python `v2.fde.index_cache.compute_source_fingerprint` bit-for-bit while
//!   pruning `ac-runs`/`context-ledger`/`eval-runs`/`worker-jobs`/`external-receipts/raw`/`plugins/snapshots`
//!   before descending and computing exact content SHA-256 across CPU cores.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use crate::json_util::{json_bool, json_str, json_u64, JsonValue};
use crate::sha256::{sha256_hex, Sha256};

const SEARCH_BLOCKED_DIRS: &[&str] = &[
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "target",
    ".pytest_cache",
    "dist",
    "build",
    ".next",
    ".docker",
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".bandi",
];

const MAX_SEARCH_FILE_BYTES: u64 = 512 * 1024;
const BINARY_SNIFF_BYTES: usize = 4096;

const SENSITIVE_EXACT_NAMES: &[&str] = &[
    ".env",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "console.token",
    "credentials",
    "credentials.json",
    "credentials.yaml",
    "credentials.yml",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secret.txt",
    "token.txt",
    "htpasswd",
    ".htpasswd",
];

const SENSITIVE_SUFFIXES: &[&str] = &[
    ".key",
    ".pem",
    ".p12",
    ".pfx",
    ".jks",
    ".kdbx",
    ".keystore",
    ".der",
    ".token",
];

const SENSITIVE_TOKENS: &[&str] = &[
    "secret",
    "secrets",
    "password",
    "passwd",
    "private_key",
    "private-key",
    "privatekey",
    "api_key",
    "api-key",
    "apikey",
    "credential",
    "credentials",
];

fn is_sensitive_filename(name: &str) -> bool {
    let low = name.to_ascii_lowercase();
    if SEARCH_BLOCKED_DIRS.contains(&low.as_str()) || SENSITIVE_EXACT_NAMES.contains(&low.as_str()) {
        return true;
    }
    if low.starts_with(".env.") || low.ends_with(".env") {
        return true;
    }
    if SENSITIVE_SUFFIXES.iter().any(|sfx| low.ends_with(sfx)) {
        return true;
    }
    for tok in low.split(|c: char| c == '.' || c == '_' || c == '-') {
        if SENSITIVE_TOKENS.contains(&tok) {
            return true;
        }
    }
    if low.contains("private_key") || low.contains("private-key") || low.contains("api_key") || low.contains("api-key") {
        return true;
    }
    false
}

const FP_SKIP_FIRST_SUBDIRS: &[&str] = &["ac-runs", "context-ledger", "eval-runs", "worker-jobs"];
const FP_SKIP_NESTED_PREFIXES: &[&str] = &["external-receipts/raw/", "plugins/snapshots/"];

fn worker_thread_count(work_len: usize) -> usize {
    if work_len < 16 {
        return 1;
    }
    let avail = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);
    avail.min(12).min((work_len + 7) / 8).max(1)
}

fn collect_workspace_files(root: &Path, max_files: usize) -> (Vec<(String, PathBuf)>, bool) {
    let mut files: Vec<(String, PathBuf)> = Vec::new();
    let mut stack: Vec<(String, PathBuf)> = vec![(String::new(), root.to_path_buf())];
    let mut truncated = false;

    while let Some((rel_prefix, dir)) = stack.pop() {
        let Ok(rd) = fs::read_dir(&dir) else {
            continue;
        };
        let mut subdirs: Vec<(String, PathBuf)> = Vec::new();
        let mut dir_files: Vec<(String, PathBuf)> = Vec::new();
        for entry in rd.flatten() {
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            if ft.is_symlink() {
                continue;
            }
            let name_os = entry.file_name();
            let Some(name) = name_os.to_str() else {
                continue;
            };
            let rel = if rel_prefix.is_empty() {
                name.to_string()
            } else {
                format!("{}/{}", rel_prefix, name)
            };
            if ft.is_dir() {
                let low_dir = name.to_ascii_lowercase();
                if SEARCH_BLOCKED_DIRS.contains(&low_dir.as_str()) {
                    continue;
                }
                subdirs.push((rel, entry.path()));
            } else if ft.is_file() {
                if is_sensitive_filename(name) {
                    continue;
                }
                dir_files.push((rel, entry.path()));
            }
        }
        dir_files.sort_by(|a, b| a.0.cmp(&b.0));
        for item in dir_files {
            if files.len() >= max_files {
                truncated = true;
                break;
            }
            files.push(item);
        }
        if truncated {
            break;
        }
        subdirs.sort_by(|a, b| b.0.cmp(&a.0)); // reverse for LIFO deterministic lexical order
        stack.extend(subdirs);
    }
    files.sort_by(|a, b| a.0.cmp(&b.0));
    (files, truncated)
}

fn read_file_bytes_into(path: &Path, buf: &mut Vec<u8>) -> bool {
    let Ok(mut fh) = File::open(path) else {
        return false;
    };
    let Ok(meta) = fh.metadata() else {
        return false;
    };
    if !meta.is_file() || meta.len() > MAX_SEARCH_FILE_BYTES {
        return false;
    }
    buf.clear();
    let len_hint = meta.len() as usize;
    if buf.capacity() < len_hint {
        buf.reserve(len_hint - buf.capacity());
    }
    if fh.read_to_end(buf).is_err() {
        return false;
    }
    let sniff_len = buf.len().min(BINARY_SNIFF_BYTES);
    if buf[..sniff_len].contains(&0) {
        return false;
    }
    true
}

fn read_text_file_bounded(path: &Path) -> Option<String> {
    let mut buf = Vec::new();
    if !read_file_bytes_into(path, &mut buf) {
        return None;
    }
    Some(String::from_utf8_lossy(&buf).into_owned())
}

/// Zero-allocation byte-level substring check (exact or ASCII case-insensitive).
fn bytes_contains_needle(haystack: &[u8], needle_lower: &[u8], case_sensitive: bool) -> bool {
    let nlen = needle_lower.len();
    if nlen == 0 || haystack.len() < nlen {
        return false;
    }
    let first = needle_lower[0];
    let last_start = haystack.len() - nlen;
    if case_sensitive {
        let mut i = 0usize;
        while i <= last_start {
            if haystack[i] == first && &haystack[i..i + nlen] == needle_lower {
                return true;
            }
            i += 1;
        }
        return false;
    }
    let first_upper = first.to_ascii_uppercase();
    let mut i = 0usize;
    while i <= last_start {
        let b = haystack[i];
        if b == first || b == first_upper {
            let mut matched = true;
            let mut j = 1usize;
            while j < nlen {
                if haystack[i + j].to_ascii_lowercase() != needle_lower[j] {
                    matched = false;
                    break;
                }
                j += 1;
            }
            if matched {
                return true;
            }
        }
        i += 1;
    }
    false
}

#[derive(Clone)]
struct SearchHit {
    path: String,
    line: u64,
    preview: String,
}

fn search_one_file(
    rel: &str,
    path: &Path,
    needle: &str,
    needle_bytes: &[u8],
    ascii_fast: bool,
    case_sensitive: bool,
    cap: usize,
    buf: &mut Vec<u8>,
) -> Vec<SearchHit> {
    if !read_file_bytes_into(path, buf) {
        return Vec::new();
    }
    // Whole-file zero-allocation prefilter skips 99%+ non-matching files without UTF-8 or per-line allocations!
    if ascii_fast && !bytes_contains_needle(buf, needle_bytes, case_sensitive) {
        return Vec::new();
    }
    let content = String::from_utf8_lossy(buf);
    let mut hits = Vec::new();
    for (idx, line) in content.split('\n').enumerate() {
        let matched = if ascii_fast {
            bytes_contains_needle(line.as_bytes(), needle_bytes, case_sensitive)
        } else if case_sensitive {
            line.contains(needle)
        } else {
            line.to_lowercase().contains(needle)
        };
        if matched {
            let trimmed = line.trim_end_matches('\r');
            let preview: String = trimmed.chars().take(240).collect();
            hits.push(SearchHit {
                path: rel.to_string(),
                line: (idx + 1) as u64,
                preview,
            });
            if hits.len() >= cap {
                break;
            }
        }
    }
    hits
}

pub fn run_search_workspace_command(
    root: &Path,
    query: &str,
    case_sensitive: bool,
    max_files: Option<usize>,
    max_matches: Option<usize>,
) -> Result<JsonValue, String> {
    if !root.is_dir() {
        return Err("工作区目录不存在".to_string());
    }
    let clean_query = query.trim();
    if clean_query.is_empty() {
        return Err("检索关键词不能为空".to_string());
    }
    let file_cap = max_files.unwrap_or(50_000).clamp(1, 200_000);
    let match_cap = max_matches.unwrap_or(200).clamp(1, 5_000);
    let (files, files_truncated) = collect_workspace_files(root, file_cap);
    let files_scanned = files.len();

    let needle = if case_sensitive {
        clean_query.to_string()
    } else {
        clean_query.to_lowercase()
    };
    let ascii_fast = needle.is_ascii();
    let needle_bytes = needle.as_bytes();

    let threads = worker_thread_count(files.len());
    let mut all_hits: Vec<SearchHit> = if threads <= 1 {
        let mut acc = Vec::new();
        let mut buf = Vec::with_capacity(16 * 1024);
        for (rel, path) in &files {
            if acc.len() >= match_cap {
                break;
            }
            let rem = match_cap - acc.len();
            acc.extend(search_one_file(
                rel,
                path,
                &needle,
                needle_bytes,
                ascii_fast,
                case_sensitive,
                rem,
                &mut buf,
            ));
        }
        acc
    } else {
        let chunk_size = files.len().div_ceil(threads.max(1)).max(1);
        let per_thread_results: Vec<Vec<SearchHit>> = std::thread::scope(|scope| {
            let mut handles = Vec::new();
            for chunk in files.chunks(chunk_size) {
                let needle_ref = &needle;
                handles.push(scope.spawn(move || {
                    let mut local = Vec::new();
                    let mut buf = Vec::with_capacity(16 * 1024);
                    for (rel, path) in chunk {
                        if local.len() >= match_cap {
                            break;
                        }
                        let rem = match_cap - local.len();
                        local.extend(search_one_file(
                            rel,
                            path,
                            needle_ref,
                            needle_bytes,
                            ascii_fast,
                            case_sensitive,
                            rem,
                            &mut buf,
                        ));
                    }
                    local
                }));
            }
            handles
                .into_iter()
                .map(|h| h.join().unwrap_or_default())
                .collect()
        });
        let mut merged = Vec::new();
        for part in per_thread_results {
            merged.extend(part);
        }
        merged
    };

    all_hits.sort_by(|a, b| a.path.cmp(&b.path).then_with(|| a.line.cmp(&b.line)));
    let matches_truncated = all_hits.len() > match_cap;
    if matches_truncated {
        all_hits.truncate(match_cap);
    }

    let matches_json: Vec<JsonValue> = all_hits
        .into_iter()
        .map(|h| {
            let mut obj = BTreeMap::new();
            obj.insert("path".to_string(), json_str(h.path));
            obj.insert("line".to_string(), json_u64(h.line));
            obj.insert("preview".to_string(), json_str(h.preview));
            JsonValue::Object(obj)
        })
        .collect();

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("files_scanned".to_string(), json_u64(files_scanned as u64));
    out.insert("match_count".to_string(), json_u64(matches_json.len() as u64));
    out.insert("truncated".to_string(), json_bool(files_truncated || matches_truncated));
    out.insert("matches".to_string(), JsonValue::Array(matches_json));
    Ok(JsonValue::Object(out))
}

#[derive(Clone)]
struct SymbolHit {
    path: String,
    line: u64,
    kind: String,
    name: String,
}

fn extract_ident(rest: &str) -> Option<String> {
    let trimmed = rest.trim_start();
    let ident: String = trimmed
        .chars()
        .take_while(|c| c.is_ascii_alphanumeric() || *c == '_')
        .collect();
    if ident.is_empty() {
        None
    } else {
        Some(ident)
    }
}

fn extract_symbols_one_file(rel: &str, path: &Path, cap: usize) -> Vec<SymbolHit> {
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    if !matches!(ext.as_str(), "py" | "ts" | "tsx" | "js" | "jsx" | "rs" | "go") {
        return Vec::new();
    }
    let Some(content) = read_text_file_bounded(path) else {
        return Vec::new();
    };
    let mut hits = Vec::new();
    for (idx, raw_line) in content.split('\n').enumerate() {
        let line = raw_line.trim_end_matches('\r');
        // Top-level symbols only (no leading indentation)
        if line.starts_with(' ') || line.starts_with('\t') || line.is_empty() {
            continue;
        }
        let parsed: Option<(&str, &str)> = match ext.as_str() {
            "py" => {
                if let Some(r) = line.strip_prefix("def ") {
                    Some(("function", r))
                } else if let Some(r) = line.strip_prefix("async def ") {
                    Some(("async_function", r))
                } else if let Some(r) = line.strip_prefix("class ") {
                    Some(("class", r))
                } else {
                    None
                }
            }
            "ts" | "tsx" | "js" | "jsx" => {
                if let Some(r) = line.strip_prefix("export async function ") {
                    Some(("async_function", r))
                } else if let Some(r) = line.strip_prefix("export function ") {
                    Some(("function", r))
                } else if let Some(r) = line.strip_prefix("export class ") {
                    Some(("class", r))
                } else if let Some(r) = line.strip_prefix("export interface ") {
                    Some(("interface", r))
                } else if let Some(r) = line.strip_prefix("export type ") {
                    Some(("type", r))
                } else if let Some(r) = line.strip_prefix("function ") {
                    Some(("function", r))
                } else {
                    None
                }
            }
            "rs" => {
                if let Some(r) = line.strip_prefix("pub fn ").or_else(|| line.strip_prefix("pub async fn ")) {
                    Some(("pub_fn", r))
                } else if let Some(r) = line.strip_prefix("pub struct ") {
                    Some(("pub_struct", r))
                } else if let Some(r) = line.strip_prefix("pub enum ") {
                    Some(("pub_enum", r))
                } else if let Some(r) = line.strip_prefix("pub trait ") {
                    Some(("pub_trait", r))
                } else if let Some(r) = line.strip_prefix("fn ") {
                    Some(("fn", r))
                } else {
                    None
                }
            }
            "go" => {
                if let Some(r) = line.strip_prefix("func ") {
                    Some(("func", r))
                } else if let Some(r) = line.strip_prefix("type ") {
                    Some(("type", r))
                } else {
                    None
                }
            }
            _ => None,
        };
        if let Some((kind, rest)) = parsed {
            if let Some(name) = extract_ident(rest) {
                hits.push(SymbolHit {
                    path: rel.to_string(),
                    line: (idx + 1) as u64,
                    kind: kind.to_string(),
                    name,
                });
                if hits.len() >= cap {
                    break;
                }
            }
        }
    }
    hits
}

pub fn run_list_symbols_command(
    root: &Path,
    max_files: Option<usize>,
    max_symbols: Option<usize>,
) -> Result<JsonValue, String> {
    if !root.is_dir() {
        return Err("工作区目录不存在".to_string());
    }
    let file_cap = max_files.unwrap_or(20_000).clamp(1, 100_000);
    let sym_cap = max_symbols.unwrap_or(2_000).clamp(1, 20_000);
    let (files, files_truncated) = collect_workspace_files(root, file_cap);
    let files_scanned = files.len();

    let threads = worker_thread_count(files.len());
    let mut all_syms: Vec<SymbolHit> = if threads <= 1 {
        let mut acc = Vec::new();
        for (rel, path) in &files {
            if acc.len() >= sym_cap {
                break;
            }
            acc.extend(extract_symbols_one_file(rel, path, sym_cap - acc.len()));
        }
        acc
    } else {
        let chunk_size = files.len().div_ceil(threads.max(1)).max(1);
        let parts: Vec<Vec<SymbolHit>> = std::thread::scope(|scope| {
            let mut handles = Vec::new();
            for chunk in files.chunks(chunk_size) {
                handles.push(scope.spawn(move || {
                    let mut local = Vec::new();
                    for (rel, path) in chunk {
                        if local.len() >= sym_cap {
                            break;
                        }
                        local.extend(extract_symbols_one_file(rel, path, sym_cap - local.len()));
                    }
                    local
                }));
            }
            handles.into_iter().map(|h| h.join().unwrap_or_default()).collect()
        });
        let mut merged = Vec::new();
        for p in parts {
            merged.extend(p);
        }
        merged
    };

    all_syms.sort_by(|a, b| a.path.cmp(&b.path).then_with(|| a.line.cmp(&b.line)));
    let syms_truncated = all_syms.len() > sym_cap;
    if syms_truncated {
        all_syms.truncate(sym_cap);
    }

    let syms_json: Vec<JsonValue> = all_syms
        .into_iter()
        .map(|s| {
            let mut obj = BTreeMap::new();
            obj.insert("path".to_string(), json_str(s.path));
            obj.insert("line".to_string(), json_u64(s.line));
            obj.insert("kind".to_string(), json_str(s.kind));
            obj.insert("name".to_string(), json_str(s.name));
            JsonValue::Object(obj)
        })
        .collect();

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("files_scanned".to_string(), json_u64(files_scanned as u64));
    out.insert("symbol_count".to_string(), json_u64(syms_json.len() as u64));
    out.insert("truncated".to_string(), json_bool(files_truncated || syms_truncated));
    out.insert("symbols".to_string(), JsonValue::Array(syms_json));
    Ok(JsonValue::Object(out))
}

#[derive(Clone)]
struct FileRepoInfo {
    path: String,
    symbols: Vec<String>,
    imports: Vec<String>,
}

fn extract_quoted_spec(s: &str) -> Option<String> {
    let bytes = s.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if b == b'"' || b == b'\'' {
            let quote = b;
            let rest = &s[i + 1..];
            if let Some(end) = rest.find(quote as char) {
                let spec = rest[..end].trim();
                if !spec.is_empty() {
                    return Some(spec.to_string());
                }
            }
            break;
        }
    }
    None
}

fn push_import_tokens(spec: &str, out: &mut Vec<String>) {
    let cleaned = spec
        .trim()
        .trim_start_matches("./")
        .trim_start_matches("../")
        .trim_end_matches(".py")
        .trim_end_matches(".ts")
        .trim_end_matches(".tsx")
        .trim_end_matches(".js")
        .trim_end_matches(".jsx")
        .trim_end_matches(".mjs")
        .trim_end_matches(".cjs")
        .trim_end_matches(".rs")
        .trim_end_matches(".go");
    if cleaned.is_empty() {
        return;
    }
    let normalized = cleaned.replace("::", "/").replace('.', "/");
    let lower = normalized.to_ascii_lowercase();
    if !lower.is_empty() && !out.contains(&lower) {
        out.push(lower.clone());
    }
    if let Some(last) = lower.rsplit('/').next() {
        if last.len() >= 2 && last != "index" && last != "mod" && last != "__init__" {
            let leaf = last.to_string();
            if !out.contains(&leaf) {
                out.push(leaf);
            }
        }
    }
}

fn analyze_file_for_repo_map(rel: &str, path: &Path, max_syms: usize) -> Option<FileRepoInfo> {
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    if !matches!(ext.as_str(), "py" | "ts" | "tsx" | "js" | "jsx" | "mjs" | "cjs" | "rs" | "go") {
        return None;
    }
    let content = read_text_file_bounded(path)?;
    let mut symbols: Vec<String> = Vec::new();
    let mut imports: Vec<String> = Vec::new();

    for raw_line in content.split('\n') {
        let line = raw_line.trim_end_matches('\r');
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') || trimmed.starts_with("//") {
            continue;
        }
        // 1) Extract import / dependency tokens (for deterministic in-degree ranking)
        match ext.as_str() {
            "py" => {
                if let Some(rest) = trimmed.strip_prefix("from ") {
                    if let Some(mod_part) = rest.split_whitespace().next() {
                        let m = mod_part.trim_start_matches('.');
                        if !m.is_empty() {
                            push_import_tokens(m, &mut imports);
                        } else if let Some(idx) = rest.find(" import ") {
                            for item in rest[idx + 8..].split(',') {
                                if let Some(tok) = item.trim().split_whitespace().next() {
                                    push_import_tokens(tok, &mut imports);
                                }
                            }
                        }
                    }
                } else if let Some(rest) = trimmed.strip_prefix("import ") {
                    for item in rest.split(',') {
                        if let Some(tok) = item.trim().split_whitespace().next() {
                            push_import_tokens(tok, &mut imports);
                        }
                    }
                }
            }
            "ts" | "tsx" | "js" | "jsx" | "mjs" | "cjs" => {
                if let Some(idx) = trimmed.find(" from ") {
                    if let Some(spec) = extract_quoted_spec(&trimmed[idx + 6..]) {
                        push_import_tokens(&spec, &mut imports);
                    }
                } else if let Some(idx) = trimmed.find("require(") {
                    if let Some(spec) = extract_quoted_spec(&trimmed[idx + 8..]) {
                        push_import_tokens(&spec, &mut imports);
                    }
                } else if trimmed.starts_with("import ") {
                    if let Some(spec) = extract_quoted_spec(&trimmed[7..]) {
                        push_import_tokens(&spec, &mut imports);
                    }
                }
            }
            "rs" => {
                if let Some(rest) = trimmed.strip_prefix("use crate::").or_else(|| trimmed.strip_prefix("use super::")) {
                    let head = rest.trim_end_matches(';').split('{').next().unwrap_or("");
                    push_import_tokens(head.trim_end_matches("::"), &mut imports);
                } else if let Some(rest) = trimmed.strip_prefix("mod ") {
                    if let Some(tok) = extract_ident(rest) {
                        push_import_tokens(&tok, &mut imports);
                    }
                }
            }
            "go" => {
                if trimmed.starts_with("import ") || trimmed.starts_with('"') {
                    if let Some(spec) = extract_quoted_spec(trimmed) {
                        push_import_tokens(&spec, &mut imports);
                    }
                }
            }
            _ => {}
        }

        // 2) Extract top-level symbols (no leading indentation)
        if symbols.len() >= max_syms || line.starts_with(' ') || line.starts_with('\t') {
            continue;
        }
        let parsed: Option<(&str, &str)> = match ext.as_str() {
            "py" => {
                if let Some(r) = line.strip_prefix("def ") {
                    Some(("def", r))
                } else if let Some(r) = line.strip_prefix("async def ") {
                    Some(("async def", r))
                } else if let Some(r) = line.strip_prefix("class ") {
                    Some(("class", r))
                } else {
                    None
                }
            }
            "ts" | "tsx" | "js" | "jsx" | "mjs" | "cjs" => {
                if let Some(r) = line.strip_prefix("export async function ") {
                    Some(("fn", r))
                } else if let Some(r) = line.strip_prefix("export function ") {
                    Some(("fn", r))
                } else if let Some(r) = line.strip_prefix("export class ") {
                    Some(("class", r))
                } else if let Some(r) = line.strip_prefix("export interface ") {
                    Some(("interface", r))
                } else if let Some(r) = line.strip_prefix("export type ") {
                    Some(("type", r))
                } else if let Some(r) = line.strip_prefix("function ") {
                    Some(("fn", r))
                } else {
                    None
                }
            }
            "rs" => {
                if let Some(r) = line.strip_prefix("pub fn ").or_else(|| line.strip_prefix("pub async fn ")) {
                    Some(("pub fn", r))
                } else if let Some(r) = line.strip_prefix("pub struct ") {
                    Some(("struct", r))
                } else if let Some(r) = line.strip_prefix("pub enum ") {
                    Some(("enum", r))
                } else if let Some(r) = line.strip_prefix("pub trait ") {
                    Some(("trait", r))
                } else if let Some(r) = line.strip_prefix("fn ") {
                    Some(("fn", r))
                } else {
                    None
                }
            }
            "go" => {
                if let Some(r) = line.strip_prefix("func ") {
                    Some(("func", r))
                } else if let Some(r) = line.strip_prefix("type ") {
                    Some(("type", r))
                } else {
                    None
                }
            }
            _ => None,
        };
        if let Some((kind, rest)) = parsed {
            if let Some(name) = extract_ident(rest) {
                let label = format!("{} {}", kind, name);
                if !symbols.contains(&label) {
                    symbols.push(label);
                }
            }
        }
    }

    Some(FileRepoInfo {
        path: rel.to_string(),
        symbols,
        imports,
    })
}

/// Multi-core zero-crate Repo-Map skeleton generator ranked by incoming import references (in-degree).
pub fn run_repo_map_command(
    root: &Path,
    max_files: Option<usize>,
    max_chars: Option<usize>,
    max_symbols_per_file: Option<usize>,
) -> Result<JsonValue, String> {
    if !root.is_dir() {
        return Err("工作区目录不存在".to_string());
    }
    let file_cap = max_files.unwrap_or(10_000).clamp(1, 100_000);
    let char_cap = max_chars.unwrap_or(6_000).clamp(512, 24_000);
    let syms_per_file = max_symbols_per_file.unwrap_or(12).clamp(2, 40);
    let (files, files_truncated) = collect_workspace_files(root, file_cap);
    let files_scanned = files.len();

    let threads = worker_thread_count(files.len());
    let mut infos: Vec<FileRepoInfo> = if threads <= 1 {
        files
            .iter()
            .filter_map(|(rel, p)| analyze_file_for_repo_map(rel, p, syms_per_file))
            .collect()
    } else {
        let chunk_size = files.len().div_ceil(threads.max(1)).max(1);
        let parts: Vec<Vec<FileRepoInfo>> = std::thread::scope(|scope| {
            let mut handles = Vec::new();
            for chunk in files.chunks(chunk_size) {
                handles.push(scope.spawn(move || {
                    chunk
                        .iter()
                        .filter_map(|(rel, p)| analyze_file_for_repo_map(rel, p, syms_per_file))
                        .collect::<Vec<_>>()
                }));
            }
            handles.into_iter().map(|h| h.join().unwrap_or_default()).collect()
        });
        parts.into_iter().flatten().collect()
    };

    infos.sort_by(|a, b| a.path.cmp(&b.path));

    // Build stem/module -> file indices lookup for deterministic in-degree computation
    let mut key_to_indices: BTreeMap<String, Vec<usize>> = BTreeMap::new();
    for (idx, info) in infos.iter().enumerate() {
        let lower_rel = info.path.to_ascii_lowercase();
        let no_ext = match lower_rel.rfind('.') {
            Some(pos) => &lower_rel[..pos],
            None => lower_rel.as_str(),
        };
        key_to_indices.entry(no_ext.to_string()).or_default().push(idx);
        if let Some(stem) = no_ext.rsplit('/').next() {
            if stem.len() >= 2 && stem != "index" && stem != "mod" && stem != "__init__" {
                key_to_indices.entry(stem.to_string()).or_default().push(idx);
            }
        }
    }

    let mut in_degree: Vec<usize> = vec![0; infos.len()];
    let mut edge_count: usize = 0;
    for (src_idx, info) in infos.iter().enumerate() {
        let mut counted_targets: Vec<usize> = Vec::new();
        for imp in &info.imports {
            if let Some(targets) = key_to_indices.get(imp) {
                // Avoid noisy collisions on generic names shared by >3 files
                if targets.len() <= 3 {
                    for &tgt_idx in targets {
                        if tgt_idx != src_idx && !counted_targets.contains(&tgt_idx) {
                            counted_targets.push(tgt_idx);
                            in_degree[tgt_idx] += 1;
                            edge_count += 1;
                        }
                    }
                }
            }
        }
    }

    let mut order: Vec<usize> = (0..infos.len()).collect();
    order.sort_by(|&a, &b| {
        in_degree[b]
            .cmp(&in_degree[a])
            .then_with(|| infos[b].symbols.len().cmp(&infos[a].symbols.len()))
            .then_with(|| infos[a].path.cmp(&infos[b].path))
    });

    let mut lines: Vec<String> = Vec::new();
    let header = format!(
        "# Repo-Map (source_files={} edges={})",
        infos.len(),
        edge_count
    );
    let mut used_chars = header.chars().count() + 1;
    lines.push(header);

    let mut included_files = 0usize;
    let mut text_truncated = false;
    let mut ranked_json: Vec<JsonValue> = Vec::new();

    for &idx in &order {
        let info = &infos[idx];
        let deg = in_degree[idx];
        let sym_str = if info.symbols.is_empty() {
            "(no top-level symbols)".to_string()
        } else {
            info.symbols.join(", ")
        };
        let row = format!("{} [in={}] :: {}", info.path, deg, sym_str);
        let row_chars = row.chars().count();
        if used_chars + row_chars + 1 > char_cap {
            text_truncated = true;
            break;
        }
        used_chars += row_chars + 1;
        lines.push(row);
        included_files += 1;
        if ranked_json.len() < 30 {
            let mut fobj = BTreeMap::new();
            fobj.insert("path".to_string(), json_str(&info.path));
            fobj.insert("in_degree".to_string(), json_u64(deg as u64));
            fobj.insert("symbol_count".to_string(), json_u64(info.symbols.len() as u64));
            fobj.insert(
                "symbols".to_string(),
                JsonValue::Array(info.symbols.iter().map(|s| json_str(s)).collect()),
            );
            ranked_json.push(JsonValue::Object(fobj));
        }
    }

    let repo_map_text = lines.join("\n");
    let repo_map_sha256 = sha256_hex(repo_map_text.as_bytes());

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("files_scanned".to_string(), json_u64(files_scanned as u64));
    out.insert("source_files".to_string(), json_u64(infos.len() as u64));
    out.insert("included_files".to_string(), json_u64(included_files as u64));
    out.insert("edge_count".to_string(), json_u64(edge_count as u64));
    out.insert("truncated".to_string(), json_bool(files_truncated || text_truncated));
    out.insert("repo_map_sha256".to_string(), json_str(&repo_map_sha256));
    out.insert("repo_map_text".to_string(), json_str(&repo_map_text));
    out.insert("ranked_files".to_string(), JsonValue::Array(ranked_json));
    Ok(JsonValue::Object(out))
}

fn is_fp_list_projection_dir(rel_dir_posix: &str) -> bool {
    let mut parts = rel_dir_posix.split('/');
    let _eid = match parts.next() {
        Some(v) if !v.is_empty() => v,
        _ => return true,
    };
    let Some(first_sub) = parts.next() else {
        return true;
    };
    if FP_SKIP_FIRST_SUBDIRS.contains(&first_sub) {
        return false;
    }
    let rest: Vec<&str> = std::iter::once(first_sub).chain(parts).collect();
    let sub_prefix = format!("{}/", rest.join("/"));
    for skip in FP_SKIP_NESTED_PREFIXES {
        if sub_prefix.starts_with(skip) {
            return false;
        }
    }
    true
}

fn collect_fingerprint_files(eng_root: &Path) -> Vec<(String, PathBuf)> {
    let mut out: Vec<(String, PathBuf)> = Vec::new();
    let mut stack: Vec<(String, PathBuf)> = vec![(String::new(), eng_root.to_path_buf())];
    while let Some((rel_prefix, dir)) = stack.pop() {
        let Ok(rd) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in rd.flatten() {
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            let name_os = entry.file_name();
            let Some(name) = name_os.to_str() else {
                continue;
            };
            let rel = if rel_prefix.is_empty() {
                name.to_string()
            } else {
                format!("{}/{}", rel_prefix, name)
            };
            if ft.is_dir() {
                if !is_fp_list_projection_dir(&rel) {
                    continue;
                }
                stack.push((rel, entry.path()));
            } else if ft.is_file() {
                let lower = name.to_ascii_lowercase();
                if lower.ends_with(".lock") || lower.ends_with(".tmp") {
                    continue;
                }
                // Check file-level nested prefix too
                if let Some((_eid, sub)) = rel.split_once('/') {
                    let mut skip = false;
                    for p in FP_SKIP_NESTED_PREFIXES {
                        if sub.starts_with(p) {
                            skip = true;
                            break;
                        }
                    }
                    if skip {
                        continue;
                    }
                }
                out.push((rel, entry.path()));
            }
        }
    }
    out.sort_by(|a, b| a.0.cmp(&b.0));
    out
}

fn fingerprint_entry_line(rel: &str, path: &Path, max_content_bytes: u64) -> Option<Vec<u8>> {
    let meta = fs::metadata(path).ok()?;
    let size = meta.len();
    let mtime_ns = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let mut line = Vec::with_capacity(rel.len() + 80);
    line.extend_from_slice(rel.as_bytes());
    line.push(0);
    line.extend_from_slice(format!("{}:", size).as_bytes());
    if size <= max_content_bytes {
        match fs::read(path) {
            Ok(raw) => {
                let digest = sha256_hex(&raw);
                line.extend_from_slice(digest.as_bytes());
            }
            Err(_) => {
                line.extend_from_slice(format!("mtime:{}", mtime_ns).as_bytes());
            }
        }
    } else {
        line.extend_from_slice(format!("mtime:{}", mtime_ns).as_bytes());
    }
    line.push(b'\n');
    Some(line)
}

/// Bit-for-bit compatible with `v2.fde.index_cache.compute_source_fingerprint(data_dir)` (multi-core + pruned).
pub fn run_hash_fingerprint_command(
    eng_root: &Path,
    max_content_bytes: Option<u64>,
) -> Result<JsonValue, String> {
    let cap = max_content_bytes.unwrap_or(32 * 1024);
    if !eng_root.is_dir() {
        let mut out = BTreeMap::new();
        out.insert("ok".to_string(), json_bool(true));
        out.insert("engine".to_string(), json_str("rust_bandi_edge"));
        out.insert("fingerprint".to_string(), json_str(sha256_hex(b"empty-engagements-v1")));
        out.insert("files_hashed".to_string(), json_u64(0));
        return Ok(JsonValue::Object(out));
    }

    let files = collect_fingerprint_files(eng_root);
    let threads = worker_thread_count(files.len());

    let encoded_lines: Vec<Option<Vec<u8>>> = if threads <= 1 {
        files
            .iter()
            .map(|(rel, path)| fingerprint_entry_line(rel, path, cap))
            .collect()
    } else {
        let chunk_size = files.len().div_ceil(threads.max(1)).max(1);
        let parts: Vec<Vec<Option<Vec<u8>>>> = std::thread::scope(|scope| {
            let mut handles = Vec::new();
            for chunk in files.chunks(chunk_size) {
                handles.push(scope.spawn(move || {
                    chunk
                        .iter()
                        .map(|(rel, path)| fingerprint_entry_line(rel, path, cap))
                        .collect::<Vec<_>>()
                }));
            }
            handles.into_iter().map(|h| h.join().unwrap_or_default()).collect()
        });
        parts.into_iter().flatten().collect()
    };

    let mut hasher = Sha256::new();
    hasher.update(b"bandi-fde-engagements-fp-v1\n");
    let mut hashed_count: u64 = 0;
    for item in encoded_lines.into_iter().flatten() {
        hasher.update(&item);
        hashed_count += 1;
    }

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("fingerprint".to_string(), json_str(hasher.finalize_hex()));
    out.insert("files_hashed".to_string(), json_u64(hashed_count));
    Ok(JsonValue::Object(out))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn search_workspace_and_list_symbols_and_fingerprint_work() {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::current_dir()
            .unwrap_or_else(|_| std::env::temp_dir())
            .join("target")
            .join(format!("bandi-ws-test-{}-{}", std::process::id(), nonce));
        let eng = dir.join("e1");
        let ac_runs = eng.join("ac-runs");
        fs::create_dir_all(&ac_runs).unwrap();
        fs::write(eng.join("engagement.json"), r#"{"engagement_id":"e1","data_level":"L2"}"#).unwrap();
        fs::write(ac_runs.join("noise.json"), r#"{"ignored":true}"#).unwrap();
        fs::write(dir.join("sample.py"), "def hello_world():\n    return 'BandiFDE'\n").unwrap();

        let search_res = run_search_workspace_command(&dir, "bandifde", false, Some(1000), Some(50)).unwrap();
        assert_eq!(search_res.get("match_count").and_then(|v| v.as_u64()), Some(1));

        let sym_res = run_list_symbols_command(&dir, Some(1000), Some(100)).unwrap();
        assert_eq!(sym_res.get("symbol_count").and_then(|v| v.as_u64()), Some(1));

        let fp1 = run_hash_fingerprint_command(&dir, Some(32 * 1024)).unwrap();
        // Modifying ac-runs noise must NOT change fingerprint
        fs::write(ac_runs.join("noise.json"), r#"{"ignored":false,"more":123}"#).unwrap();
        let fp2 = run_hash_fingerprint_command(&dir, Some(32 * 1024)).unwrap();
        assert_eq!(fp1.get("fingerprint"), fp2.get("fingerprint"));

        // Same-byte-length external edit to engagement.json MUST change fingerprint (D-031!)
        fs::write(eng.join("engagement.json"), r#"{"engagement_id":"e1","data_level":"L3"}"#).unwrap();
        let fp3 = run_hash_fingerprint_command(&dir, Some(32 * 1024)).unwrap();
        assert_ne!(fp1.get("fingerprint"), fp3.get("fingerprint"));

        // Repo-Map ranks core imported module ahead of leaf caller and excludes .env
        fs::write(dir.join("core_models.py"), "class LedgerRow:\n    pass\n").unwrap();
        fs::write(dir.join("caller_a.py"), "from core_models import LedgerRow\ndef run_a():\n    return LedgerRow()\n").unwrap();
        fs::write(dir.join("caller_b.py"), "import core_models\ndef run_b():\n    return core_models\n").unwrap();
        fs::write(dir.join(".env"), "API_KEY=secret123456\n").unwrap();
        let rmap = run_repo_map_command(&dir, Some(1000), Some(4000), Some(8)).unwrap();
        assert_eq!(rmap.get("ok").and_then(|v| v.as_bool()), Some(true));
        let map_txt = rmap.get("repo_map_text").and_then(|v| v.as_str()).unwrap_or("");
        assert!(map_txt.contains("core_models.py [in=2]"), "map={}", map_txt);
        assert!(!map_txt.contains(".env"), "must not leak .env");
        let ranked = rmap.get("ranked_files").and_then(|v| v.as_array()).unwrap();
        assert_eq!(ranked[0].get("path").and_then(|v| v.as_str()), Some("core_models.py"));

        let _ = fs::remove_dir_all(&dir);
    }
}
