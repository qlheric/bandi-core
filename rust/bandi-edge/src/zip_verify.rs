//! Standalone offline ZIP verifier for Bandi FDE handover bundles (`fde-handover-bundle-v1`)
//! and ALCOA+ compliance packs (`fde-compliance-pack-v1`). Zero external crates.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

use crate::inflate::inflate_raw;
use crate::json_util::{json_bool, json_str, json_u64, parse_json, JsonValue};
use crate::pii_scan::{contains_abs_path, contains_email};
use crate::sha256::{crc32, sha256_hex};

const BUNDLE_SCHEMA_VERSION: &str = "fde-handover-bundle-v1";
const COMPLIANCE_PACK_SCHEMA_VERSION: &str = "fde-compliance-pack-v1";
const MANIFEST_FILENAME: &str = "bundle-manifest.json";
const MAX_BUNDLE_FILES: usize = 64;
const MAX_BUNDLE_UNCOMPRESSED_BYTES: usize = 50 * 1024 * 1024;
const ZERO_HASH: &str = "0000000000000000000000000000000000000000000000000000000000000000";

#[derive(Debug)]
pub struct VerifyFailure {
    pub code: &'static str,
    pub message: String,
}

impl VerifyFailure {
    fn new(code: &'static str, msg: impl Into<String>) -> Self {
        Self {
            code,
            message: msg.into(),
        }
    }
}

struct ZipEntryMeta {
    name: String,
    compression_method: u16,
    crc32: u32,
    compressed_size: usize,
    uncompressed_size: usize,
    local_header_offset: usize,
}

fn read_u16_le(data: &[u8], off: usize) -> Result<u16, VerifyFailure> {
    if off + 2 > data.len() {
        return Err(VerifyFailure::new("corrupt", "ZIP 截断（u16 越界）"));
    }
    Ok(u16::from_le_bytes([data[off], data[off + 1]]))
}

fn read_u32_le(data: &[u8], off: usize) -> Result<u32, VerifyFailure> {
    if off + 4 > data.len() {
        return Err(VerifyFailure::new("corrupt", "ZIP 截断（u32 越界）"));
    }
    Ok(u32::from_le_bytes([
        data[off],
        data[off + 1],
        data[off + 2],
        data[off + 3],
    ]))
}

fn is_safe_id(s: &str) -> bool {
    if s.is_empty() || s.len() > 128 || s.contains("..") {
        return false;
    }
    let bytes = s.as_bytes();
    if !bytes[0].is_ascii_alphanumeric() {
        return false;
    }
    bytes
        .iter()
        .all(|&b| b.is_ascii_alphanumeric() || b == b'.' || b == b'_' || b == b'-')
}

fn check_safe_member_name(name: &str) -> Result<(), VerifyFailure> {
    if name.is_empty()
        || name.len() > 128
        || name.starts_with('/')
        || name.starts_with('\\')
        || name.contains('\\')
    {
        return Err(VerifyFailure::new(
            "unsafe_archive",
            format!("归档成员路径非法：{}", name),
        ));
    }
    for seg in name.split('/') {
        if seg == ".." || seg.is_empty() {
            return Err(VerifyFailure::new(
                "unsafe_archive",
                format!("归档成员路径非法：{}", name),
            ));
        }
    }
    let bytes = name.as_bytes();
    if !bytes[0].is_ascii_alphanumeric()
        || !bytes
            .iter()
            .all(|&b| b.is_ascii_alphanumeric() || b == b'.' || b == b'_' || b == b'/' || b == b'-')
    {
        return Err(VerifyFailure::new(
            "unsafe_archive",
            format!("归档成员路径非法：{}", name),
        ));
    }
    Ok(())
}

fn is_sha256_hex(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn parse_zip_directory(data: &[u8]) -> Result<Vec<ZipEntryMeta>, VerifyFailure> {
    if data.len() < 22 {
        return Err(VerifyFailure::new("corrupt", "不是合法 ZIP 文件（长度不足）"));
    }
    // Find EOCD signature 0x06054b50 from end (max comment 65535 bytes)
    let search_start = data.len().saturating_sub(22 + 65535);
    let mut eocd_pos: Option<usize> = None;
    let mut pos = data.len() - 22;
    loop {
        if data[pos..pos + 4] == [0x50, 0x4b, 0x05, 0x06] {
            let comment_len = read_u16_le(data, pos + 20)? as usize;
            if pos + 22 + comment_len == data.len() {
                eocd_pos = Some(pos);
                break;
            }
        }
        if pos == search_start {
            break;
        }
        pos -= 1;
    }
    let eocd = eocd_pos.ok_or_else(|| VerifyFailure::new("corrupt", "未找到 ZIP EOCD 记录"))?;
    let total_entries = read_u16_le(data, eocd + 10)? as usize;
    let cd_size = read_u32_le(data, eocd + 12)? as usize;
    let cd_offset = read_u32_le(data, eocd + 16)? as usize;
    if total_entries == 0 || total_entries > MAX_BUNDLE_FILES {
        return Err(VerifyFailure::new("unsafe_archive", "归档成员数量越界"));
    }
    if cd_offset.saturating_add(cd_size) > data.len() {
        return Err(VerifyFailure::new("corrupt", "ZIP 中央目录越界"));
    }

    let mut entries = Vec::with_capacity(total_entries);
    let mut seen = BTreeSet::new();
    let mut total_uncompressed: usize = 0;
    let mut cur = cd_offset;
    for _ in 0..total_entries {
        if cur + 46 > cd_offset + cd_size || data[cur..cur + 4] != [0x50, 0x4b, 0x01, 0x02] {
            return Err(VerifyFailure::new("corrupt", "ZIP 中央目录项头非法"));
        }
        let method = read_u16_le(data, cur + 10)?;
        let expected_crc = read_u32_le(data, cur + 16)?;
        let comp_size = read_u32_le(data, cur + 20)? as usize;
        let uncomp_size = read_u32_le(data, cur + 24)? as usize;
        let name_len = read_u16_le(data, cur + 28)? as usize;
        let extra_len = read_u16_le(data, cur + 30)? as usize;
        let comment_len = read_u16_le(data, cur + 32)? as usize;
        let local_off = read_u32_le(data, cur + 42)? as usize;

        let name_start = cur + 46;
        let name_end = name_start + name_len;
        if name_end + extra_len + comment_len > cd_offset + cd_size {
            return Err(VerifyFailure::new("corrupt", "ZIP 中央目录项截断"));
        }
        let name = std::str::from_utf8(&data[name_start..name_end])
            .map_err(|_| VerifyFailure::new("unsafe_archive", "归档成员名不是合法 UTF-8"))?
            .to_string();
        check_safe_member_name(&name)?;
        if !seen.insert(name.clone()) {
            return Err(VerifyFailure::new("corrupt", format!("存在重复成员：{}", name)));
        }
        total_uncompressed = total_uncompressed.saturating_add(uncomp_size);
        if total_uncompressed > MAX_BUNDLE_UNCOMPRESSED_BYTES {
            return Err(VerifyFailure::new(
                "unsafe_archive",
                "归档解压体积超过 50 MiB 安全上限",
            ));
        }

        entries.push(ZipEntryMeta {
            name,
            compression_method: method,
            crc32: expected_crc,
            compressed_size: comp_size,
            uncompressed_size: uncomp_size,
            local_header_offset: local_off,
        });
        cur = name_end + extra_len + comment_len;
    }
    Ok(entries)
}

fn extract_entry(data: &[u8], meta: &ZipEntryMeta, remaining_cap: usize) -> Result<Vec<u8>, VerifyFailure> {
    let off = meta.local_header_offset;
    if off + 30 > data.len() || data[off..off + 4] != [0x50, 0x4b, 0x03, 0x04] {
        return Err(VerifyFailure::new("corrupt", "ZIP 本地文件头非法"));
    }
    let name_len = read_u16_le(data, off + 26)? as usize;
    let extra_len = read_u16_le(data, off + 28)? as usize;
    let payload_start = off + 30 + name_len + extra_len;
    let payload_end = payload_start.saturating_add(meta.compressed_size);
    if payload_end > data.len() {
        return Err(VerifyFailure::new("corrupt", "ZIP 成员数据截断"));
    }
    let comp_slice = &data[payload_start..payload_end];
    let cap = remaining_cap.min(MAX_BUNDLE_UNCOMPRESSED_BYTES);
    let raw = match meta.compression_method {
        0 => {
            if comp_slice.len() > cap {
                return Err(VerifyFailure::new("unsafe_archive", "成员体积超过安全上限"));
            }
            comp_slice.to_vec()
        }
        8 => inflate_raw(comp_slice, cap).map_err(|e| {
            if e.contains("safety cap") {
                VerifyFailure::new("unsafe_archive", "解压体积超过安全上限（疑似 Zip Bomb）")
            } else {
                VerifyFailure::new("corrupt", format!("DEFLATE 解压失败：{}", e))
            }
        })?,
        m => {
            return Err(VerifyFailure::new(
                "corrupt",
                format!("不支持的 ZIP 压缩算法：{}", m),
            ));
        }
    };
    if raw.len() != meta.uncompressed_size {
        return Err(VerifyFailure::new(
            "integrity_error",
            format!("成员 {} 解压长度与 ZIP 头不符", meta.name),
        ));
    }
    if crc32(&raw) != meta.crc32 {
        return Err(VerifyFailure::new(
            "integrity_error",
            format!("成员 {} CRC-32 校验失败", meta.name),
        ));
    }
    Ok(raw)
}

fn verify_events_jsonl(text: &str, expected_eid: &str) -> Result<usize, VerifyFailure> {
    let mut prev_hash = ZERO_HASH.to_string();
    let mut count = 0usize;
    for (idx, line) in text.lines().enumerate() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        count += 1;
        let val = parse_json(trimmed).map_err(|_| {
            VerifyFailure::new(
                "integrity_error",
                format!("events.jsonl 第 {} 行 JSON 解析失败", idx + 1),
            )
        })?;
        let obj = val
            .as_object()
            .ok_or_else(|| VerifyFailure::new("integrity_error", "events.jsonl 记录必须是对象"))?;
        let seq = obj
            .get("sequence")
            .and_then(|v| v.as_u64())
            .ok_or_else(|| VerifyFailure::new("integrity_error", "events.jsonl 缺少 sequence"))?;
        if seq as usize != count {
            return Err(VerifyFailure::new("integrity_error", "events.jsonl 序号不连续"));
        }
        let eid = obj
            .get("engagement_id")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        if eid != expected_eid {
            return Err(VerifyFailure::new(
                "integrity_error",
                "events.jsonl engagement_id 不匹配",
            ));
        }
        let rec_prev = obj.get("prev_hash").and_then(|v| v.as_str()).unwrap_or("");
        let rec_hash = obj.get("hash").and_then(|v| v.as_str()).unwrap_or("");
        if rec_prev != prev_hash || !is_sha256_hex(rec_hash) {
            return Err(VerifyFailure::new(
                "integrity_error",
                "events.jsonl 哈希链 prev_hash 断裂",
            ));
        }
        let mut without_hash = obj.clone();
        without_hash.remove("hash");
        let canonical = JsonValue::Object(without_hash).to_canonical_json();
        let computed = sha256_hex(canonical.as_bytes());
        if computed != rec_hash {
            return Err(VerifyFailure::new(
                "integrity_error",
                "events.jsonl 事件哈希校验失败（疑似篡改）",
            ));
        }
        prev_hash = rec_hash.to_string();
    }
    Ok(count)
}

fn html_violates_offline_baseline(html: &str) -> bool {
    let lower = html.to_ascii_lowercase();
    if lower.contains("<script")
        || lower.contains("http://")
        || lower.contains("https://")
        || lower.contains("javascript:")
    {
        return true;
    }
    // Check inline event handlers (on<letters>=) and protocol-relative src/href/action=//
    let bytes = lower.as_bytes();
    for i in 0..bytes.len() {
        if i + 3 < bytes.len() && &bytes[i..i + 2] == b"on" {
            let prev_boundary = i == 0 || !bytes[i - 1].is_ascii_alphanumeric();
            if prev_boundary {
                let mut j = i + 2;
                while j < bytes.len() && bytes[j].is_ascii_alphabetic() {
                    j += 1;
                }
                if j > i + 2 {
                    while j < bytes.len() && bytes[j].is_ascii_whitespace() {
                        j += 1;
                    }
                    if j < bytes.len() && bytes[j] == b'=' {
                        return true;
                    }
                }
            }
        }
        for attr in [b"src".as_slice(), b"href".as_slice(), b"action".as_slice()] {
            if bytes[i..].starts_with(attr) {
                let mut j = i + attr.len();
                while j < bytes.len() && bytes[j].is_ascii_whitespace() {
                    j += 1;
                }
                if j < bytes.len() && bytes[j] == b'=' {
                    j += 1;
                    while j < bytes.len()
                        && (bytes[j].is_ascii_whitespace() || bytes[j] == b'"' || bytes[j] == b'\'')
                    {
                        j += 1;
                    }
                    if j + 1 < bytes.len() && &bytes[j..j + 2] == b"//" {
                        return true;
                    }
                }
            }
        }
    }
    false
}

pub fn verify_bundle_file(zip_path: &Path) -> Result<JsonValue, VerifyFailure> {
    if !zip_path.is_file() {
        return Err(VerifyFailure::new("not_found", "归档包文件不存在"));
    }
    let meta_fs = fs::metadata(zip_path)
        .map_err(|_| VerifyFailure::new("corrupt", "无法读取归档包元数据"))?;
    if meta_fs.len() as usize > MAX_BUNDLE_UNCOMPRESSED_BYTES + 1024 * 1024 {
        return Err(VerifyFailure::new("unsafe_archive", "归档包体积超过安全上限"));
    }
    let data =
        fs::read(zip_path).map_err(|_| VerifyFailure::new("corrupt", "读取归档包文件失败"))?;
    let dir_entries = parse_zip_directory(&data)?;

    let mut members: BTreeMap<String, Vec<u8>> = BTreeMap::new();
    let mut remaining_cap = MAX_BUNDLE_UNCOMPRESSED_BYTES;
    for entry in &dir_entries {
        let raw = extract_entry(&data, entry, remaining_cap)?;
        remaining_cap = remaining_cap.saturating_sub(raw.len());
        members.insert(entry.name.clone(), raw);
    }

    let manifest_raw = members
        .get(MANIFEST_FILENAME)
        .ok_or_else(|| VerifyFailure::new("corrupt", "缺少 bundle-manifest.json"))?;
    let manifest_text = std::str::from_utf8(manifest_raw)
        .map_err(|_| VerifyFailure::new("corrupt", "bundle-manifest.json 不是合法 UTF-8"))?;
    let manifest = parse_json(manifest_text)
        .map_err(|_| VerifyFailure::new("corrupt", "bundle-manifest.json JSON 解析失败"))?;
    if manifest.as_object().is_none() {
        return Err(VerifyFailure::new("corrupt", "bundle-manifest.json 必须是对象"));
    }

    let schema_version = manifest
        .get("schema_version")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let is_compliance = match schema_version {
        BUNDLE_SCHEMA_VERSION => false,
        COMPLIANCE_PACK_SCHEMA_VERSION => true,
        _ => return Err(VerifyFailure::new("corrupt", "schema_version 不受支持")),
    };

    let eid = manifest
        .get("engagement_id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    if !is_safe_id(eid) {
        return Err(VerifyFailure::new("corrupt", "manifest engagement_id 非法"));
    }

    let files_arr = manifest
        .get("files")
        .and_then(|v| v.as_array())
        .ok_or_else(|| VerifyFailure::new("corrupt", "manifest files 必须是非空列表"))?;
    if files_arr.is_empty() {
        return Err(VerifyFailure::new("corrupt", "manifest files 必须是非空列表"));
    }

    struct FileDecl {
        path: String,
        sha256: String,
        bytes: usize,
    }
    let mut decls: Vec<FileDecl> = Vec::with_capacity(files_arr.len());
    let mut declared_names: BTreeSet<String> = BTreeSet::new();
    for entry in files_arr {
        let path = entry.get("path").and_then(|v| v.as_str()).unwrap_or("");
        check_safe_member_name(path)?;
        if path == MANIFEST_FILENAME || !declared_names.insert(path.to_string()) {
            return Err(VerifyFailure::new(
                "corrupt",
                format!("files 路径非法或重复：{}", path),
            ));
        }
        let sha = entry.get("sha256").and_then(|v| v.as_str()).unwrap_or("");
        let bytes = entry
            .get("bytes")
            .and_then(|v| v.as_u64())
            .ok_or_else(|| VerifyFailure::new("corrupt", "files 条目字节数非法"))?;
        if !is_sha256_hex(sha) {
            return Err(VerifyFailure::new("corrupt", "files 条目 SHA-256 非法"));
        }
        decls.push(FileDecl {
            path: path.to_string(),
            sha256: sha.to_string(),
            bytes: bytes as usize,
        });
    }

    let actual_names: BTreeSet<String> = members
        .keys()
        .filter(|k| k.as_str() != MANIFEST_FILENAME)
        .cloned()
        .collect();
    if actual_names != declared_names {
        return Err(VerifyFailure::new(
            "integrity_error",
            "归档成员集合与 bundle-manifest.json 不一致",
        ));
    }

    // Recompute canonical bundle_sha256
    decls.sort_by(|a, b| a.path.cmp(&b.path));
    let canonical_entries: Vec<JsonValue> = decls
        .iter()
        .map(|d| {
            let mut m = BTreeMap::new();
            m.insert("bytes".to_string(), json_u64(d.bytes as u64));
            m.insert("path".to_string(), json_str(&d.path));
            m.insert("sha256".to_string(), json_str(&d.sha256));
            JsonValue::Object(m)
        })
        .collect();
    let computed_bundle_sha =
        sha256_hex(JsonValue::Array(canonical_entries).to_canonical_json().as_bytes());
    let expected_bundle_sha = manifest
        .get("bundle_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if expected_bundle_sha != computed_bundle_sha {
        return Err(VerifyFailure::new(
            "integrity_error",
            "bundle_sha256 整包摘要校验失败",
        ));
    }

    let mut events_verified = false;
    let mut html_sha = String::new();
    let mut verified_l3 = false;
    let mut verified_dba = false;
    let mut claimed_l3_event_id = String::new();
    // (review_id, event_id, seq_from, seq_to, event_head_hash, signature_meaning)
    let mut claimed_trail_reviews: Vec<(String, String, u64, u64, String, String)> = Vec::new();
    let mut observed_event_ids: BTreeSet<String> = BTreeSet::new();
    // event_id -> (event_type, sequence, hash, Option<payload_target>, Option<payload_meaning>)
    let mut observed_events_by_id: BTreeMap<String, (String, u64, String, Option<String>, Option<String>)> =
        BTreeMap::new();
    let mut observed_hash_by_seq: BTreeMap<u64, String> = BTreeMap::new();

    let declared_audience = manifest
        .get("audience")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    if is_compliance {
        if declared_audience != "client" && declared_audience != "internal_review" {
            return Err(VerifyFailure::new("corrupt", "合规包 audience 非法"));
        }
        if !declared_names.contains("compliance-evidence.json")
            || !declared_names.contains("compliance-report.html")
        {
            return Err(VerifyFailure::new(
                "corrupt",
                "合规证据包缺少必填成员 compliance-evidence.json 或 compliance-report.html",
            ));
        }
        if declared_audience == "client" && declared_names.contains("events.jsonl") {
            return Err(VerifyFailure::new(
                "integrity_error",
                "client 受众合规证据包严禁包含原始内部 events.jsonl",
            ));
        }
    }

    for decl in &decls {
        let raw = members
            .get(&decl.path)
            .ok_or_else(|| VerifyFailure::new("integrity_error", "归档成员缺失"))?;
        if raw.len() != decl.bytes || sha256_hex(raw) != decl.sha256 {
            return Err(VerifyFailure::new(
                "integrity_error",
                format!("成员 {} 哈希或长度不匹配", decl.path),
            ));
        }

        if decl.path == "events.jsonl" {
            let text = std::str::from_utf8(raw).map_err(|_| {
                VerifyFailure::new("integrity_error", "events.jsonl 不是合法 UTF-8")
            })?;
            let cnt = verify_events_jsonl(text, eid)?;
            for line in text.lines() {
                if let Ok(v) = parse_json(line.trim()) {
                    let seq_n = v.get("sequence").and_then(|x| x.as_u64()).unwrap_or(0);
                    let rec_h = v.get("hash").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    let ev_type = v.get("event_type").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    if seq_n > 0 && !rec_h.is_empty() {
                        observed_hash_by_seq.insert(seq_n, rec_h.clone());
                    }
                    if let Some(ev_id) = v.get("event_id").and_then(|x| x.as_str()) {
                        if !ev_id.is_empty() {
                            observed_event_ids.insert(ev_id.to_string());
                            let pl_target = v
                                .get("payload")
                                .and_then(|p| p.get("target"))
                                .and_then(|x| x.as_str())
                                .map(|s| s.to_string());
                            let pl_meaning = v
                                .get("payload")
                                .and_then(|p| p.get("signature_meaning"))
                                .and_then(|x| x.as_str())
                                .map(|s| s.to_string());
                            observed_events_by_id.insert(
                                ev_id.to_string(),
                                (ev_type, seq_n, rec_h, pl_target, pl_meaning),
                            );
                        }
                    }
                }
            }
            events_verified = cnt > 0;
        } else if is_compliance && decl.path == "compliance-report.html" {
            let text = std::str::from_utf8(raw).map_err(|_| {
                VerifyFailure::new("integrity_error", "compliance-report.html 不是合法 UTF-8")
            })?;
            if html_violates_offline_baseline(text) {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    "compliance-report.html 违反零外链/零脚本安全基线",
                ));
            }
            html_sha = decl.sha256.clone();
            if manifest.get("html_sha256").and_then(|v| v.as_str()).unwrap_or("") != html_sha {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    "manifest.html_sha256 不匹配",
                ));
            }
        } else if is_compliance && decl.path == "compliance-evidence.json" {
            let text = std::str::from_utf8(raw).map_err(|_| {
                VerifyFailure::new("integrity_error", "compliance-evidence.json 不是合法 UTF-8")
            })?;
            let ev_doc = parse_json(text).map_err(|_| {
                VerifyFailure::new("integrity_error", "compliance-evidence.json JSON 解析失败")
            })?;
            if ev_doc.get("schema_version").and_then(|v| v.as_str())
                != Some(COMPLIANCE_PACK_SCHEMA_VERSION)
                || ev_doc.get("audience").and_then(|v| v.as_str()) != Some(declared_audience.as_str())
                || ev_doc.get("regulatory_certification").and_then(|v| v.as_bool()) != Some(false)
            {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    "compliance-evidence.json 违反诚实合规或结构边界",
                ));
            }
            let raw_l3 = ev_doc
                .get("l3_acceptance")
                .and_then(|v| v.as_bool())
                .ok_or_else(|| VerifyFailure::new("integrity_error", "l3_acceptance 非布尔值"))?;
            let raw_dba = ev_doc
                .get("dba_reviewed")
                .and_then(|v| v.as_bool())
                .ok_or_else(|| VerifyFailure::new("integrity_error", "dba_reviewed 非布尔值"))?;
            if raw_l3 {
                let sig = ev_doc.get("l3_signoff").ok_or_else(|| {
                    VerifyFailure::new("integrity_error", "声称 l3_acceptance=true 但缺少 l3_signoff")
                })?;
                let track = sig.get("review_track").and_then(|v| v.as_str()).unwrap_or("");
                if track != "db_replay" && track != "domain_replay" {
                    return Err(VerifyFailure::new("integrity_error", "l3_signoff.review_track 非法"));
                }
                if track == "domain_replay" && raw_dba {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "domain_replay 不得声称 dba_reviewed=true",
                    ));
                }
                if track == "db_replay"
                    && (!raw_dba
                        || sig.get("reviewer_role").and_then(|v| v.as_str())
                            != Some("independent_dba"))
                {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "db_replay 必须由 independent_dba 签认",
                    ));
                }
                if sig.get("sanitization_verified").and_then(|v| v.as_bool()) != Some(true) {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "l3_signoff.sanitization_verified 必须为 true",
                    ));
                }
                let ev_sha = sig
                    .get("replay_evidence_sha256")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                let ds_sha = sig
                    .get("replay_dataset_sha256")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                if !is_sha256_hex(ev_sha) || !is_sha256_hex(ds_sha) {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "l3_signoff 缺少合法 64 位 SHA-256",
                    ));
                }
                claimed_l3_event_id = sig
                    .get("event_id")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                if claimed_l3_event_id.is_empty() {
                    return Err(VerifyFailure::new("integrity_error", "l3_signoff 缺少 event_id"));
                }
                if manifest.get("l3_acceptance").and_then(|v| v.as_bool()) != Some(true)
                    || manifest.get("dba_reviewed").and_then(|v| v.as_bool()) != Some(raw_dba)
                {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "manifest 与 compliance-evidence.json 的 L3 声明不一致",
                    ));
                }
            } else if raw_dba
                || manifest.get("l3_acceptance").and_then(|v| v.as_bool()) != Some(false)
                || manifest.get("dba_reviewed").and_then(|v| v.as_bool()) != Some(false)
            {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    "l3_acceptance=false 与 dba_reviewed/manifest 声明冲突",
                ));
            }
            verified_l3 = raw_l3;
            verified_dba = raw_dba;
            // 校验嵌套诚实合规边界（防止仅篡改嵌套块内的 regulatory_certification）
            for nested_key in ["eu_ai_act_annex_iv_crosswalk", "part11_technical_controls"] {
                if let Some(nested_val) = ev_doc.get(nested_key) {
                    if nested_val.get("regulatory_certification").and_then(|v| v.as_bool()) != Some(false) {
                        return Err(VerifyFailure::new(
                            "integrity_error",
                            format!("{}.regulatory_certification 违反诚实声明边界", nested_key),
                        ));
                    }
                }
            }
            // v3.5.0：离线严格核验 21 CFR Part 11 周期性留痕复核签认范围、链头哈希与 event_id 锚定
            if let Some(tr_val) = ev_doc.get("part11_trail_reviews") {
                let tr_arr = tr_val.as_array().ok_or_else(|| {
                    VerifyFailure::new("integrity_error", "part11_trail_reviews 必须是数组")
                })?;
                let mut seen_tr_eids: BTreeSet<String> = BTreeSet::new();
                for item in tr_arr {
                    let review_id = item
                        .get("review_id")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .trim();
                    let head_h = item
                        .get("event_head_hash")
                        .and_then(|v| v.as_str())
                        .unwrap_or("");
                    let seq_from = item
                        .get("event_seq_from")
                        .and_then(|v| v.as_u64())
                        .ok_or_else(|| {
                            VerifyFailure::new("integrity_error", "part11_trail_reviews event_seq_from 非法或缺失")
                        })?;
                    let seq_to = item
                        .get("event_seq_to")
                        .and_then(|v| v.as_u64())
                        .ok_or_else(|| {
                            VerifyFailure::new("integrity_error", "part11_trail_reviews event_seq_to 非法或缺失")
                        })?;
                    let meaning = item
                        .get("signature_meaning")
                        .and_then(|v| v.as_str())
                        .unwrap_or("");
                    let tr_ev_id = item
                        .get("event_id")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .trim();
                    if review_id.is_empty()
                        || !is_sha256_hex(head_h)
                        || seq_from < 1
                        || seq_to < seq_from
                        || (meaning != "review" && meaning != "qa_release")
                        || tr_ev_id.is_empty()
                        || !seen_tr_eids.insert(tr_ev_id.to_string())
                    {
                        return Err(VerifyFailure::new(
                            "integrity_error",
                            "part11_trail_reviews 条目缺少合法 review_id、链头哈希、序号范围、签认含义或唯一 event_id",
                        ));
                    }
                    claimed_trail_reviews.push((
                        review_id.to_string(),
                        tr_ev_id.to_string(),
                        seq_from,
                        seq_to,
                        head_h.to_string(),
                        meaning.to_string(),
                    ));
                }
            }
            if declared_audience == "client" {
                if ev_doc.get("include_internal").and_then(|v| v.as_bool()) != Some(false) {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "client 合规包不得设置 include_internal=true",
                    ));
                }
                if contains_email(text) || contains_abs_path(text) {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "client 合规包 compliance-evidence.json 检出明文邮箱或宿主机绝对路径",
                    ));
                }
            }
        } else if is_compliance && decl.path == "events-summary.json" {
            let text = std::str::from_utf8(raw).map_err(|_| {
                VerifyFailure::new("integrity_error", "events-summary.json 不是合法 UTF-8")
            })?;
            let es = parse_json(text).map_err(|_| {
                VerifyFailure::new("integrity_error", "events-summary.json JSON 解析失败")
            })?;
            if es.get("engagement_id").and_then(|v| v.as_str()) != Some(eid) {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    "events-summary.json engagement_id 不匹配",
                ));
            }
            let timeline = es
                .get("timeline")
                .and_then(|v| v.as_array())
                .ok_or_else(|| VerifyFailure::new("integrity_error", "events-summary.json 缺少 timeline"))?;
            let mut prev_h = ZERO_HASH.to_string();
            for (idx, node) in timeline.iter().enumerate() {
                if node.get("sequence").and_then(|v| v.as_u64()) != Some((idx + 1) as u64) {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "events-summary.json 序号不连续",
                    ));
                }
                let np = node.get("prev_hash").and_then(|v| v.as_str()).unwrap_or("");
                let nh = node.get("hash").and_then(|v| v.as_str()).unwrap_or("");
                if np != prev_h || !is_sha256_hex(nh) {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "events-summary.json 哈希链断裂",
                    ));
                }
                prev_h = nh.to_string();
                let seq_u = (idx + 1) as u64;
                observed_hash_by_seq.insert(seq_u, prev_h.clone());
                if let Some(ev_id) = node.get("event_id").and_then(|v| v.as_str()) {
                    if !ev_id.is_empty() {
                        observed_event_ids.insert(ev_id.to_string());
                        let ev_type = node
                            .get("event_type")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        observed_events_by_id.insert(
                            ev_id.to_string(),
                            (ev_type, seq_u, prev_h.clone(), None, None),
                        );
                    }
                }
            }
            if !timeline.is_empty() {
                let first_h = timeline[0].get("hash").and_then(|v| v.as_str()).unwrap_or("");
                if es.get("head_hash").and_then(|v| v.as_str()).unwrap_or("") != first_h
                    || es.get("tail_hash").and_then(|v| v.as_str()).unwrap_or("") != prev_h
                {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "events-summary.json 首尾哈希不匹配",
                    ));
                }
            }
            events_verified = !timeline.is_empty();
        }
    }

    if is_compliance && verified_l3 && !observed_event_ids.contains(&claimed_l3_event_id) {
        return Err(VerifyFailure::new(
            "integrity_error",
            "l3_signoff.event_id 未在归档事件哈希链中命中",
        ));
    }
    if is_compliance && !claimed_trail_reviews.is_empty() {
        for (review_id, tr_ev_id, _seq_from, seq_to, head_h, meaning) in &claimed_trail_reviews {
            let Some((ev_type, ev_seq, _ev_h, pl_target, pl_meaning)) = observed_events_by_id.get(tr_ev_id) else {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    format!("part11_trail_reviews event_id 未在归档事件哈希链中命中：{}", tr_ev_id),
                ));
            };
            if ev_type != "signoff.recorded" {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    format!("part11_trail_reviews event_id 非签认事件类型：{}", tr_ev_id),
                ));
            }
            if *ev_seq <= *seq_to {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    format!("part11_trail_reviews 签认事件序号早于复核上限：{}", tr_ev_id),
                ));
            }
            if observed_hash_by_seq.get(seq_to).map(|s| s.as_str()) != Some(head_h.as_str()) {
                return Err(VerifyFailure::new(
                    "integrity_error",
                    format!("part11_trail_reviews event_head_hash 与事件链 seq={} 哈希不匹配", seq_to),
                ));
            }
            if let Some(target_s) = pl_target {
                let expected_target = format!("trail-review:{}", review_id);
                if target_s != &expected_target {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        format!("part11_trail_reviews 签认事件 target 不匹配：{}", review_id),
                    ));
                }
                if pl_meaning.as_deref() != Some(meaning.as_str()) {
                    return Err(VerifyFailure::new(
                        "integrity_error",
                        "part11_trail_reviews signature_meaning 与事件链不匹配",
                    ));
                }
            }
        }
    }

    let mut res = BTreeMap::new();
    res.insert("ok".to_string(), json_bool(true));
    res.insert("valid".to_string(), json_bool(true));
    res.insert("engine".to_string(), json_str("rust_bandi_edge"));
    res.insert("schema_version".to_string(), json_str(schema_version));
    res.insert("engagement_id".to_string(), json_str(eid));
    res.insert(
        "exported_at".to_string(),
        json_str(
            manifest
                .get("exported_at")
                .and_then(|v| v.as_str())
                .unwrap_or(""),
        ),
    );
    res.insert("file_count".to_string(), json_u64(decls.len() as u64));
    res.insert("bundle_sha256".to_string(), json_str(&computed_bundle_sha));
    res.insert("events_verified".to_string(), json_bool(events_verified));
    if is_compliance {
        res.insert(
            "compliance_profile".to_string(),
            json_str(
                manifest
                    .get("compliance_profile")
                    .and_then(|v| v.as_str())
                    .unwrap_or(""),
            ),
        );
        res.insert("audience".to_string(), json_str(&declared_audience));
        res.insert("html_sha256".to_string(), json_str(&html_sha));
        res.insert("regulatory_certification".to_string(), json_bool(false));
        res.insert("l3_acceptance".to_string(), json_bool(verified_l3));
        res.insert("dba_reviewed".to_string(), json_bool(verified_dba));
    }
    Ok(JsonValue::Object(res))
}

const PATCH_PACK_SCHEMA_VERSION: &str = "bandi-patch-handoff-pack/1.0";
const PATCH_PACK_MANIFEST: &str = "patch-manifest.json";
const PATCH_PACK_REQUIRED: &[&str] = &[
    "patch.diff",
    "tier0-tier1-proof.json",
    "sod-approval-anchor.json",
    "apply-safe.sh",
    "apply-safe.ps1",
    "patch-manifest.json",
];

fn norm_identity_rust(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for ch in raw.chars() {
        let folded = if ('\u{FF01}'..='\u{FF5E}').contains(&ch) {
            char::from_u32(ch as u32 - 0xFEE0).unwrap_or(ch)
        } else if ch == '\u{3000}' {
            ' '
        } else {
            ch
        };
        if folded.is_whitespace() {
            continue;
        }
        for lc in folded.to_lowercase() {
            out.push(lc);
        }
    }
    out
}

fn same_identity_rust(a: &str, b: &str) -> bool {
    let na = norm_identity_rust(a);
    let nb = norm_identity_rust(b);
    if na.is_empty() || nb.is_empty() {
        return true;
    }
    if na == nb {
        return true;
    }
    let a_has = na.contains('@');
    let b_has = nb.contains('@');
    if a_has != b_has {
        let la = na.split('@').next().unwrap_or("");
        let lb = nb.split('@').next().unwrap_or("");
        if la == lb {
            return true;
        }
    }
    false
}

fn is_safe_diff_relpath(p: &str) -> bool {
    if p.is_empty()
        || p.len() > 240
        || p.starts_with('/')
        || p.starts_with('\\')
        || p.contains('\\')
        || p.contains(':')
        || p.chars().any(|c| (c as u32) < 32)
    {
        return false;
    }
    p.split('/').all(|seg| !seg.is_empty() && seg != "." && seg != "..")
}

fn extract_unified_diff_paths_rust(diff_text: &str) -> Result<BTreeSet<String>, VerifyFailure> {
    if diff_text.trim().is_empty() {
        return Err(VerifyFailure::new("diff_path_mismatch", "patch.diff 内容为空"));
    }
    let lines: Vec<&str> = diff_text.lines().collect();
    let mut paths: BTreeSet<String> = BTreeSet::new();
    let mut i = 0usize;
    let mut in_hunk = false;
    while i < lines.len() {
        let ln = lines[i];
        if ln.starts_with("@@ ") {
            in_hunk = true;
            i += 1;
            continue;
        }
        if in_hunk && (ln.is_empty() || ln.starts_with(' ') || ln.starts_with('+') || ln.starts_with('-') || ln.starts_with('\\')) {
            if !(ln.starts_with("--- ") && i + 1 < lines.len() && lines[i + 1].starts_with("+++ ")) {
                i += 1;
                continue;
            }
            in_hunk = false;
        }
        if ln.starts_with("GIT binary patch")
            || ln.starts_with("Binary files ")
            || ln.starts_with("rename from ")
            || ln.starts_with("rename to ")
            || ln.starts_with("copy from ")
            || ln.starts_with("copy to ")
            || ln.starts_with("new file mode 120")
            || ln.starts_with("old mode 120")
            || ln.starts_with("new mode 120")
            || ln.starts_with("deleted file mode 120")
        {
            return Err(VerifyFailure::new("diff_path_mismatch", "补丁包含不受支持的高危头"));
        }
        if ln.starts_with("index ") {
            let idx_parts: Vec<&str> = ln.split_whitespace().collect();
            if idx_parts.len() >= 3 && idx_parts[idx_parts.len() - 1].starts_with("120") {
                return Err(VerifyFailure::new("diff_path_mismatch", "补丁包含符号链接目标改写（index 120000）"));
            }
        }
        if let Some(rest) = ln.strip_prefix("diff --git ") {
            in_hunk = false;
            let parts: Vec<&str> = rest.trim().split(' ').collect();
            if parts.len() != 2 || !parts[0].starts_with("a/") || !parts[1].starts_with("b/") {
                return Err(VerifyFailure::new("diff_path_mismatch", "diff --git 头格式非法"));
            }
            let pa = &parts[0][2..];
            let pb = &parts[1][2..];
            if !is_safe_diff_relpath(pa) || !is_safe_diff_relpath(pb) {
                return Err(VerifyFailure::new("diff_path_mismatch", "diff --git 包含非法路径"));
            }
            paths.insert(pa.to_string());
            paths.insert(pb.to_string());
            i += 1;
            continue;
        }
        if ln.starts_with("--- ") && i + 1 < lines.len() && lines[i + 1].starts_with("+++ ") {
            in_hunk = false;
            let raw_old = ln[4..].split('\t').next().unwrap_or("").trim();
            let raw_new = lines[i + 1][4..].split('\t').next().unwrap_or("").trim();
            if raw_old.starts_with('"') || raw_new.starts_with('"') {
                return Err(VerifyFailure::new("diff_path_mismatch", "补丁头包含引号转义路径"));
            }
            if raw_old != "/dev/null" {
                let rel_o = raw_old.strip_prefix("a/").unwrap_or(raw_old);
                if !is_safe_diff_relpath(rel_o) {
                    return Err(VerifyFailure::new("diff_path_mismatch", "补丁旧文件路径非法"));
                }
                paths.insert(rel_o.to_string());
            }
            if raw_new != "/dev/null" {
                let rel_n = raw_new.strip_prefix("b/").unwrap_or(raw_new);
                if !is_safe_diff_relpath(rel_n) {
                    return Err(VerifyFailure::new("diff_path_mismatch", "补丁新文件路径非法"));
                }
                paths.insert(rel_n.to_string());
            }
            if raw_old == "/dev/null" && raw_new == "/dev/null" {
                return Err(VerifyFailure::new("diff_path_mismatch", "补丁头双侧均为 /dev/null"));
            }
            i += 2;
            continue;
        }
        i += 1;
    }
    if paths.is_empty() {
        return Err(VerifyFailure::new("diff_path_mismatch", "patch.diff 未解析出任何合法目标文件头"));
    }
    Ok(paths)
}

/// Offline verifier for SoD-gated `bandi-patch-handoff-pack/1.0` ZIP archives (zero external crates).
pub fn verify_patch_pack_file(zip_path: &Path) -> Result<JsonValue, VerifyFailure> {
    if !zip_path.is_file() {
        return Err(VerifyFailure::new("not_found", "补丁交接包 ZIP 文件不存在"));
    }
    let data = fs::read(zip_path)
        .map_err(|_| VerifyFailure::new("io_error", "无法读取补丁交接包 ZIP 文件"))?;
    let metas = parse_zip_directory(&data)?;
    if metas.len() > 32 {
        return Err(VerifyFailure::new("unsafe_archive", "补丁交接包成员数超过上限"));
    }
    let mut entries: BTreeMap<String, Vec<u8>> = BTreeMap::new();
    let mut remaining = 16 * 1024 * 1024usize;
    for meta in &metas {
        let raw = extract_entry(&data, meta, remaining)?;
        remaining = remaining.saturating_sub(raw.len());
        entries.insert(meta.name.clone(), raw);
    }

    for req in PATCH_PACK_REQUIRED {
        if !entries.contains_key(*req) {
            return Err(VerifyFailure::new(
                "missing_member",
                format!("补丁交接包缺少必需成员：{}", req),
            ));
        }
    }

    let manifest_txt = std::str::from_utf8(entries.get(PATCH_PACK_MANIFEST).unwrap())
        .map_err(|_| VerifyFailure::new("invalid_json", "patch-manifest.json 不是合法 UTF-8"))?;
    let manifest = parse_json(manifest_txt)
        .map_err(|_| VerifyFailure::new("invalid_json", "patch-manifest.json JSON 解析失败"))?;
    let proof_txt = std::str::from_utf8(entries.get("tier0-tier1-proof.json").unwrap())
        .map_err(|_| VerifyFailure::new("invalid_json", "tier0-tier1-proof.json 不是合法 UTF-8"))?;
    let proof = parse_json(proof_txt)
        .map_err(|_| VerifyFailure::new("invalid_json", "tier0-tier1-proof.json JSON 解析失败"))?;
    let sod_txt = std::str::from_utf8(entries.get("sod-approval-anchor.json").unwrap())
        .map_err(|_| VerifyFailure::new("invalid_json", "sod-approval-anchor.json 不是合法 UTF-8"))?;
    let sod = parse_json(sod_txt)
        .map_err(|_| VerifyFailure::new("invalid_json", "sod-approval-anchor.json JSON 解析失败"))?;
    if manifest.as_object().is_none() || proof.as_object().is_none() || sod.as_object().is_none() {
        return Err(VerifyFailure::new("invalid_json", "交接包 JSON 顶层结构必须是对象"));
    }

    let schema = manifest
        .get("schema_version")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if schema != PATCH_PACK_SCHEMA_VERSION {
        return Err(VerifyFailure::new("invalid_schema", "未知的补丁交接包 schema_version"));
    }

    let files_obj = manifest
        .get("files")
        .and_then(|v| v.as_object())
        .ok_or_else(|| VerifyFailure::new("invalid_manifest", "patch-manifest.json 缺少 files 清单"))?;
    if files_obj.is_empty() {
        return Err(VerifyFailure::new("invalid_manifest", "files 清单不能为空"));
    }

    let mut expected_set: BTreeSet<String> = files_obj.keys().cloned().collect();
    expected_set.insert(PATCH_PACK_MANIFEST.to_string());
    let actual_set: BTreeSet<String> = entries.keys().cloned().collect();
    if actual_set != expected_set {
        return Err(VerifyFailure::new("unexpected_member", "补丁交接包成员列表与清单不一致"));
    }

    for (name, meta_val) in files_obj {
        let exp_sha = meta_val
            .get("sha256")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let exp_bytes = meta_val
            .get("bytes")
            .and_then(|v| v.as_u64())
            .unwrap_or(u64::MAX);
        if !is_sha256_hex(exp_sha) {
            return Err(VerifyFailure::new("invalid_manifest", format!("非法清单哈希：{}", name)));
        }
        let raw = entries
            .get(name)
            .ok_or_else(|| VerifyFailure::new("missing_member", format!("缺少清单成员：{}", name)))?;
        if raw.len() as u64 != exp_bytes || sha256_hex(raw) != exp_sha {
            return Err(VerifyFailure::new("hash_mismatch", format!("成员哈希校验失败：{}", name)));
        }
    }

    let patch_bytes = entries.get("patch.diff").unwrap();
    if patch_bytes.iter().all(|b| b.is_ascii_whitespace()) {
        return Err(VerifyFailure::new("patch_hash_mismatch", "patch.diff 内容为空"));
    }
    let patch_text = std::str::from_utf8(patch_bytes)
        .map_err(|_| VerifyFailure::new("invalid_json", "patch.diff 不是合法 UTF-8"))?;
    let diff_paths = extract_unified_diff_paths_rust(patch_text)?;

    let patch_sha = sha256_hex(patch_bytes);
    let manifest_patch_sha = manifest.get("patch_sha256").and_then(|v| v.as_str()).unwrap_or("");
    let proof_patch_sha = proof.get("patch_sha256").and_then(|v| v.as_str()).unwrap_or("");
    let sod_patch_sha = sod.get("patch_sha256").and_then(|v| v.as_str()).unwrap_or("");
    if patch_sha != manifest_patch_sha || patch_sha != proof_patch_sha || patch_sha != sod_patch_sha {
        return Err(VerifyFailure::new("anchor_mismatch", "patch.diff / manifest / proof / SoD 锚点哈希不一致"));
    }

    let changed_arr = manifest
        .get("changed_files")
        .and_then(|v| v.as_array())
        .ok_or_else(|| VerifyFailure::new("diff_path_mismatch", "manifest.changed_files 必须是非空数组"))?;
    if changed_arr.is_empty() {
        return Err(VerifyFailure::new("diff_path_mismatch", "manifest.changed_files 不能为空"));
    }
    let mut changed_set: BTreeSet<String> = BTreeSet::new();
    for item in changed_arr {
        let p = item
            .as_str()
            .ok_or_else(|| VerifyFailure::new("diff_path_mismatch", "manifest.changed_files 项必须是字符串"))?;
        if !is_safe_diff_relpath(p) {
            return Err(VerifyFailure::new("diff_path_mismatch", "manifest.changed_files 包含非法路径"));
        }
        changed_set.insert(p.to_string());
    }
    let fh_obj = manifest
        .get("file_hashes")
        .and_then(|v| v.as_object())
        .ok_or_else(|| VerifyFailure::new("diff_path_mismatch", "manifest.file_hashes 必须是非空对象"))?;
    if fh_obj.is_empty() {
        return Err(VerifyFailure::new("diff_path_mismatch", "manifest.file_hashes 不能为空"));
    }
    let fh_keys: BTreeSet<String> = fh_obj.keys().cloned().collect();
    if diff_paths != changed_set || diff_paths != fh_keys {
        return Err(VerifyFailure::new(
            "diff_path_mismatch",
            "patch.diff 改动路径集合与 manifest.changed_files / file_hashes 不一致",
        ));
    }
    for (rel, fh_val) in fh_obj {
        let fho = fh_val
            .as_object()
            .ok_or_else(|| VerifyFailure::new("invalid_manifest", format!("file_hashes[{}] 必须是对象", rel)))?;
        let bsha = fho.get("base_sha256").and_then(|v| v.as_str()).unwrap_or("");
        let asha = fho.get("expected_after_sha256").and_then(|v| v.as_str()).unwrap_or("");
        if (bsha.is_empty() && asha.is_empty())
            || (!bsha.is_empty() && !is_sha256_hex(bsha))
            || (!asha.is_empty() && !is_sha256_hex(asha))
        {
            return Err(VerifyFailure::new("invalid_manifest", format!("file_hashes[{}] 缺少合法 SHA-256", rel)));
        }
    }

    let tier0_passed = proof
        .get("tier0_report")
        .and_then(|v| v.get("passed"))
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    if !tier0_passed {
        return Err(VerifyFailure::new("tier0_failed", "补丁交接包 Tier-0 验真未通过"));
    }
    if let Some(t1) = proof.get("tier1_report").and_then(|v| v.as_object()) {
        let t1_status = t1.get("status").and_then(|v| v.as_str()).unwrap_or("");
        if t1.get("passed").and_then(|v| v.as_bool()) == Some(false) && !t1_status.eq_ignore_ascii_case("disabled") {
            return Err(VerifyFailure::new("tier1_failed", "补丁交接包 Tier-1 沙箱测试未通过"));
        }
    }

    let decision = sod.get("decision").and_then(|v| v.as_str()).unwrap_or("");
    if decision != "approved" {
        return Err(VerifyFailure::new("sod_not_approved", "补丁交接包缺少 approved 四眼签收锚点"));
    }
    let rev_by = sod.get("reviewed_by").and_then(|v| v.as_str()).unwrap_or("").trim();
    let disp_by = sod.get("dispatched_by").and_then(|v| v.as_str()).unwrap_or("").trim();
    let patch_author = sod
        .get("patch_author_actor")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    if rev_by.is_empty()
        || (!disp_by.is_empty() && same_identity_rust(rev_by, disp_by))
        || (!patch_author.is_empty() && same_identity_rust(rev_by, patch_author))
    {
        return Err(VerifyFailure::new(
            "sod_violation",
            "SoD 校验失败：签收人与构建人或补丁作者相同（含别名归一化）或缺失",
        ));
    }

    let changed_count = changed_set.len() as u64;
    let tier1_status = manifest
        .get("tier1_status")
        .and_then(|v| v.as_str())
        .unwrap_or("not_requested");

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("valid".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("schema_version".to_string(), json_str(PATCH_PACK_SCHEMA_VERSION));
    out.insert("patch_sha256".to_string(), json_str(&patch_sha));
    out.insert("files_verified".to_string(), json_u64(files_obj.len() as u64));
    out.insert("changed_files_count".to_string(), json_u64(changed_count));
    out.insert("sod_approved".to_string(), json_bool(true));
    out.insert("tier0_passed".to_string(), json_bool(true));
    out.insert("tier1_status".to_string(), json_str(tier1_status));
    Ok(JsonValue::Object(out))
}

#[cfg(test)]
mod patch_pack_tests {
    use super::*;

    fn crc32_ieee(data: &[u8]) -> u32 {
        let mut crc: u32 = 0xFFFF_FFFF;
        for &b in data {
            crc ^= b as u32;
            for _ in 0..8 {
                if (crc & 1) != 0 {
                    crc = (crc >> 1) ^ 0xEDB8_8320;
                } else {
                    crc >>= 1;
                }
            }
        }
        !crc
    }

    fn build_stored_zip(files: &[(&str, &[u8])]) -> Vec<u8> {
        let mut out: Vec<u8> = Vec::new();
        let mut central: Vec<u8> = Vec::new();
        for (name, data) in files {
            let offset = out.len() as u32;
            let crc = crc32_ieee(data);
            let nb = name.as_bytes();
            let sz = data.len() as u32;
            out.extend_from_slice(&0x0403_4b50u32.to_le_bytes());
            out.extend_from_slice(&20u16.to_le_bytes());
            out.extend_from_slice(&0u16.to_le_bytes());
            out.extend_from_slice(&0u16.to_le_bytes());
            out.extend_from_slice(&0u16.to_le_bytes());
            out.extend_from_slice(&0u16.to_le_bytes());
            out.extend_from_slice(&crc.to_le_bytes());
            out.extend_from_slice(&sz.to_le_bytes());
            out.extend_from_slice(&sz.to_le_bytes());
            out.extend_from_slice(&(nb.len() as u16).to_le_bytes());
            out.extend_from_slice(&0u16.to_le_bytes());
            out.extend_from_slice(nb);
            out.extend_from_slice(data);

            central.extend_from_slice(&0x0201_4b50u32.to_le_bytes());
            central.extend_from_slice(&20u16.to_le_bytes());
            central.extend_from_slice(&20u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&crc.to_le_bytes());
            central.extend_from_slice(&sz.to_le_bytes());
            central.extend_from_slice(&sz.to_le_bytes());
            central.extend_from_slice(&(nb.len() as u16).to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u32.to_le_bytes());
            central.extend_from_slice(&offset.to_le_bytes());
            central.extend_from_slice(nb);
        }
        let cd_offset = out.len() as u32;
        let cd_size = central.len() as u32;
        let count = files.len() as u16;
        out.extend_from_slice(&central);
        out.extend_from_slice(&0x0605_4b50u32.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&count.to_le_bytes());
        out.extend_from_slice(&count.to_le_bytes());
        out.extend_from_slice(&cd_size.to_le_bytes());
        out.extend_from_slice(&cd_offset.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out
    }

    fn make_pack(
        patch_diff: &[u8],
        reviewer: &str,
        tier1_passed: bool,
        corrupt_patch_after_manifest: bool,
        empty_changed_files: bool,
    ) -> Vec<u8> {
        let psha = sha256_hex(patch_diff);
        let base_h = sha256_hex(b"1\n");
        let after_h = sha256_hex(b"2\n");
        let proof = format!(
            "{{\"patch_sha256\":\"{}\",\"tier0_report\":{{\"passed\":true}},\"tier1_report\":{{\"passed\":{},\"status\":\"{}\"}}}}",
            psha,
            tier1_passed,
            if tier1_passed { "passed" } else { "failed" }
        );
        let sod = format!(
            "{{\"patch_sha256\":\"{}\",\"decision\":\"approved\",\"reviewed_by\":\"{}\",\"dispatched_by\":\"builder@local\"}}",
            psha, reviewer
        );
        let sh = b"#!/usr/bin/env sh\necho ok\n";
        let ps1 = b"Write-Output ok\n";
        let (cf_json, fh_json) = if empty_changed_files {
            ("[]".to_string(), "{}".to_string())
        } else {
            (
                "[\"a.py\"]".to_string(),
                format!("{{\"a.py\":{{\"base_sha256\":\"{}\",\"expected_after_sha256\":\"{}\"}}}}", base_h, after_h),
            )
        };
        let manifest = format!(
            "{{\"schema_version\":\"bandi-patch-handoff-pack/1.0\",\"patch_sha256\":\"{}\",\"changed_files\":{},\"file_hashes\":{},\"tier1_status\":\"passed\",\"files\":{{\"apply-safe.ps1\":{{\"bytes\":{},\"sha256\":\"{}\"}},\"apply-safe.sh\":{{\"bytes\":{},\"sha256\":\"{}\"}},\"patch.diff\":{{\"bytes\":{},\"sha256\":\"{}\"}},\"sod-approval-anchor.json\":{{\"bytes\":{},\"sha256\":\"{}\"}},\"tier0-tier1-proof.json\":{{\"bytes\":{},\"sha256\":\"{}\"}}}}}}",
            psha,
            cf_json,
            fh_json,
            ps1.len(), sha256_hex(ps1),
            sh.len(), sha256_hex(sh),
            patch_diff.len(), psha,
            sod.len(), sha256_hex(sod.as_bytes()),
            proof.len(), sha256_hex(proof.as_bytes()),
        );
        let actual_patch = if corrupt_patch_after_manifest { b"--- a/a.py\n+++ b/a.py\n-1\n+9\n".as_slice() } else { patch_diff };
        build_stored_zip(&[
            ("apply-safe.ps1", ps1),
            ("apply-safe.sh", sh),
            ("patch-manifest.json", manifest.as_bytes()),
            ("patch.diff", actual_patch),
            ("sod-approval-anchor.json", sod.as_bytes()),
            ("tier0-tier1-proof.json", proof.as_bytes()),
        ])
    }

    #[test]
    fn verify_patch_pack_valid_and_negative_controls() {
        let dir = std::env::current_dir()
            .unwrap_or_else(|_| std::env::temp_dir())
            .join("target")
            .join(format!("bandi_patch_pack_ut_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let diff = b"--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-1\n+2\n";

        let ok_zip = dir.join("ok.zip");
        fs::write(&ok_zip, make_pack(diff, "reviewer@local", true, false, false)).unwrap();
        let res = verify_patch_pack_file(&ok_zip).expect("valid pack must pass");
        assert_eq!(res.get("valid").and_then(|v| v.as_bool()), Some(true));
        assert_eq!(res.get("engine").and_then(|v| v.as_str()), Some("rust_bandi_edge"));

        let tamper_zip = dir.join("tamper.zip");
        fs::write(&tamper_zip, make_pack(diff, "reviewer@local", true, true, false)).unwrap();
        let err_tamper = verify_patch_pack_file(&tamper_zip).unwrap_err();
        assert_eq!(err_tamper.code, "hash_mismatch");

        let sod_zip = dir.join("sod.zip");
        fs::write(&sod_zip, make_pack(diff, "builder@local", true, false, false)).unwrap();
        assert_eq!(verify_patch_pack_file(&sod_zip).unwrap_err().code, "sod_violation");

        let sod_alias_zip = dir.join("sod_alias.zip");
        fs::write(&sod_alias_zip, make_pack(diff, "builder", true, false, false)).unwrap();
        assert_eq!(verify_patch_pack_file(&sod_alias_zip).unwrap_err().code, "sod_violation");

        let sod_fw_zip = dir.join("sod_fw.zip");
        fs::write(&sod_fw_zip, make_pack(diff, "\u{FF42}\u{FF55}\u{FF49}\u{FF4C}\u{FF44}\u{FF45}\u{FF52}@local", true, false, false)).unwrap();
        assert_eq!(verify_patch_pack_file(&sod_fw_zip).unwrap_err().code, "sod_violation");

        let empty_cf_zip = dir.join("empty_cf.zip");
        fs::write(&empty_cf_zip, make_pack(diff, "reviewer@local", true, false, true)).unwrap();
        assert_eq!(verify_patch_pack_file(&empty_cf_zip).unwrap_err().code, "diff_path_mismatch");

        let t1_zip = dir.join("t1fail.zip");
        fs::write(&t1_zip, make_pack(diff, "reviewer@local", false, false, false)).unwrap();
        assert_eq!(verify_patch_pack_file(&t1_zip).unwrap_err().code, "tier1_failed");

        let _ = fs::remove_dir_all(&dir);
    }
}
