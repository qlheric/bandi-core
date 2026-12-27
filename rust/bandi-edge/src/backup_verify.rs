//! Offline zero-crate verifier for Bandi FDE data backups:
//! - File-First v1 (`format_version = 1`)
//! - HA Logical Snapshot v2 (`format_version = 2`, `schema_version = "bandi_ha_logical_backup/2.0"`)
//!
//! Verifies ZIP safety (Zip Slip / Zip Bomb / duplicate entries / CRC-32),
//! exact manifest membership, per-file SHA-256, canonical `bundle_sha256`,
//! and for v2: `bandi_kv_documents` `payload_sha256` and `bandi_event_chain` hash-chain linkage.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

use crate::inflate::inflate_raw;
use crate::json_util::{json_bool, json_str, json_u64, parse_json, JsonValue};
use crate::sha256::{crc32, sha256_hex};

const BACKUP_MANIFEST: &str = "backup-manifest.json";
const HA_LOGICAL_SCHEMA: &str = "bandi_ha_logical_backup/2.0";
const MAX_BACKUP_ENTRIES: usize = 5_000;
const MAX_BACKUP_UNCOMPRESSED_BYTES: usize = 200 * 1024 * 1024;
const ZERO_HASH: &str = "0000000000000000000000000000000000000000000000000000000000000000";

const REQUIRED_HA_TABLES: &[&str] = &[
    "ha_logical/bandi_kv_documents.jsonl",
    "ha_logical/bandi_event_chain.jsonl",
    "ha_logical/bandi_distributed_jobs.jsonl",
    "ha_logical/bandi_run_events.jsonl",
];

#[derive(Debug)]
pub struct BackupVerifyFailure {
    pub code: &'static str,
    pub message: String,
}

impl BackupVerifyFailure {
    fn new(code: &'static str, msg: impl Into<String>) -> Self {
        Self {
            code,
            message: msg.into(),
        }
    }
}

struct EntryMeta {
    name: String,
    method: u16,
    crc: u32,
    comp_size: usize,
    uncomp_size: usize,
    local_offset: usize,
}

fn read_u16(data: &[u8], off: usize) -> Result<u16, BackupVerifyFailure> {
    if off + 2 > data.len() {
        return Err(BackupVerifyFailure::new("corrupt", "ZIP 截断（u16 越界）"));
    }
    Ok(u16::from_le_bytes([data[off], data[off + 1]]))
}

fn read_u32(data: &[u8], off: usize) -> Result<u32, BackupVerifyFailure> {
    if off + 4 > data.len() {
        return Err(BackupVerifyFailure::new("corrupt", "ZIP 截断（u32 越界）"));
    }
    Ok(u32::from_le_bytes([
        data[off],
        data[off + 1],
        data[off + 2],
        data[off + 3],
    ]))
}

fn check_member_path(name: &str) -> Result<(), BackupVerifyFailure> {
    if name.is_empty()
        || name.len() > 260
        || name.starts_with('/')
        || name.starts_with('\\')
        || name.contains('\\')
    {
        return Err(BackupVerifyFailure::new(
            "unsafe_archive",
            format!("归档成员路径非法：{}", name),
        ));
    }
    for seg in name.split('/') {
        if seg == ".." || seg.is_empty() {
            return Err(BackupVerifyFailure::new(
                "unsafe_archive",
                format!("归档成员路径越界：{}", name),
            ));
        }
    }
    Ok(())
}

fn parse_directory(data: &[u8]) -> Result<Vec<EntryMeta>, BackupVerifyFailure> {
    if data.len() < 22 {
        return Err(BackupVerifyFailure::new("corrupt", "非有效 ZIP 文件"));
    }
    let search_start = data.len().saturating_sub(22 + 65535);
    let mut eocd: Option<usize> = None;
    let mut pos = data.len() - 22;
    loop {
        if data[pos..pos + 4] == [0x50, 0x4b, 0x05, 0x06] {
            let comment_len = read_u16(data, pos + 20)? as usize;
            if pos + 22 + comment_len == data.len() {
                eocd = Some(pos);
                break;
            }
        }
        if pos == search_start {
            break;
        }
        pos -= 1;
    }
    let eocd_pos = eocd.ok_or_else(|| BackupVerifyFailure::new("corrupt", "缺少 ZIP EOCD"))?;
    let total = read_u16(data, eocd_pos + 10)? as usize;
    let cd_size = read_u32(data, eocd_pos + 12)? as usize;
    let cd_offset = read_u32(data, eocd_pos + 16)? as usize;
    if total == 0 || total > MAX_BACKUP_ENTRIES {
        return Err(BackupVerifyFailure::new("unsafe_archive", "备份归档条目数越界"));
    }
    if cd_offset.saturating_add(cd_size) > data.len() {
        return Err(BackupVerifyFailure::new("corrupt", "ZIP 中央目录越界"));
    }

    let mut out = Vec::with_capacity(total);
    let mut seen = BTreeSet::new();
    let mut total_uncomp: usize = 0;
    let mut cur = cd_offset;
    for _ in 0..total {
        if cur + 46 > cd_offset + cd_size || data[cur..cur + 4] != [0x50, 0x4b, 0x01, 0x02] {
            return Err(BackupVerifyFailure::new("corrupt", "ZIP 中央目录头非法"));
        }
        let method = read_u16(data, cur + 10)?;
        let crc = read_u32(data, cur + 16)?;
        let comp = read_u32(data, cur + 20)? as usize;
        let uncomp = read_u32(data, cur + 24)? as usize;
        let nlen = read_u16(data, cur + 28)? as usize;
        let elen = read_u16(data, cur + 30)? as usize;
        let clen = read_u16(data, cur + 32)? as usize;
        let loff = read_u32(data, cur + 42)? as usize;
        let nstart = cur + 46;
        let nend = nstart + nlen;
        if nend + elen + clen > cd_offset + cd_size {
            return Err(BackupVerifyFailure::new("corrupt", "ZIP 中央目录截断"));
        }
        let name = std::str::from_utf8(&data[nstart..nend])
            .map_err(|_| BackupVerifyFailure::new("unsafe_archive", "成员名非法 UTF-8"))?
            .to_string();
        if name.ends_with('/') {
            cur = nend + elen + clen;
            continue;
        }
        check_member_path(&name)?;
        if !seen.insert(name.clone()) {
            return Err(BackupVerifyFailure::new("unsafe_archive", format!("重复成员：{}", name)));
        }
        total_uncomp = total_uncomp.saturating_add(uncomp);
        if total_uncomp > MAX_BACKUP_UNCOMPRESSED_BYTES {
            return Err(BackupVerifyFailure::new("unsafe_archive", "解压体积超过 200 MiB 安全上限"));
        }
        out.push(EntryMeta {
            name,
            method,
            crc,
            comp_size: comp,
            uncomp_size: uncomp,
            local_offset: loff,
        });
        cur = nend + elen + clen;
    }
    Ok(out)
}

fn extract_member(data: &[u8], meta: &EntryMeta, cap: usize) -> Result<Vec<u8>, BackupVerifyFailure> {
    let off = meta.local_offset;
    if off + 30 > data.len() || data[off..off + 4] != [0x50, 0x4b, 0x03, 0x04] {
        return Err(BackupVerifyFailure::new("corrupt", "ZIP 本地文件头非法"));
    }
    let nlen = read_u16(data, off + 26)? as usize;
    let elen = read_u16(data, off + 28)? as usize;
    let start = off + 30 + nlen + elen;
    let end = start.saturating_add(meta.comp_size);
    if end > data.len() {
        return Err(BackupVerifyFailure::new("corrupt", "ZIP 成员数据截断"));
    }
    let comp = &data[start..end];
    let raw = match meta.method {
        0 => {
            if comp.len() > cap {
                return Err(BackupVerifyFailure::new("unsafe_archive", "成员体积超限"));
            }
            comp.to_vec()
        }
        8 => inflate_raw(comp, cap).map_err(|e| {
            if e.contains("safety cap") {
                BackupVerifyFailure::new("unsafe_archive", "疑似 Zip Bomb")
            } else {
                BackupVerifyFailure::new("corrupt", format!("DEFLATE 解压失败：{}", e))
            }
        })?,
        m => return Err(BackupVerifyFailure::new("corrupt", format!("不支持的压缩方式：{}", m))),
    };
    if raw.len() != meta.uncomp_size {
        return Err(BackupVerifyFailure::new("integrity_error", format!("成员长度不符：{}", meta.name)));
    }
    if crc32(&raw) != meta.crc {
        return Err(BackupVerifyFailure::new("integrity_error", format!("成员 CRC-32 失败：{}", meta.name)));
    }
    Ok(raw)
}

fn verify_ha_kv_jsonl(text: &str) -> Result<(usize, BTreeSet<String>), BackupVerifyFailure> {
    let mut rows = 0usize;
    let mut engagements = BTreeSet::new();
    for (idx, line) in text.lines().enumerate() {
        let t = line.trim();
        if t.is_empty() {
            continue;
        }
        rows += 1;
        let val = parse_json(t)
            .map_err(|_| BackupVerifyFailure::new("corrupt", format!("kv JSONL 第 {} 行损坏", idx + 1)))?;
        let obj = val
            .as_object()
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "kv 行非 JSON 对象"))?;
        let payload_json = obj
            .get("payload_json")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "kv 行缺少 payload_json"))?;
        let expected_sha = obj
            .get("payload_sha256")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "kv 行缺少 payload_sha256"))?;
        if sha256_hex(payload_json.as_bytes()) != expected_sha {
            return Err(BackupVerifyFailure::new(
                "integrity_error",
                format!("bandi_kv_documents 第 {} 行 payload_sha256 校验失败（疑似篡改）", idx + 1),
            ));
        }
        parse_json(payload_json)
            .map_err(|_| BackupVerifyFailure::new("corrupt", format!("kv 第 {} 行载荷 JSON 损坏", idx + 1)))?;
        if obj.get("namespace").and_then(|v| v.as_str()) == Some("engagement") {
            if let Some(eid) = obj.get("engagement_id").and_then(|v| v.as_str()) {
                if !eid.is_empty() {
                    engagements.insert(eid.to_string());
                }
            }
        }
    }
    Ok((rows, engagements))
}

fn verify_ha_event_chain_jsonl(text: &str) -> Result<usize, BackupVerifyFailure> {
    let mut last_seq_by_eid: BTreeMap<String, u64> = BTreeMap::new();
    let mut last_hash_by_eid: BTreeMap<String, String> = BTreeMap::new();
    let mut count = 0usize;

    for (idx, line) in text.lines().enumerate() {
        let t = line.trim();
        if t.is_empty() {
            continue;
        }
        count += 1;
        let val = parse_json(t)
            .map_err(|_| BackupVerifyFailure::new("corrupt", format!("event_chain 第 {} 行损坏", idx + 1)))?;
        let obj = val
            .as_object()
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 行非 JSON 对象"))?;
        let eid = obj
            .get("engagement_id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let seq = obj
            .get("seq")
            .and_then(|v| v.as_u64())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 缺少合法整数 seq"))?;
        let prev_h = obj.get("prev_hash").and_then(|v| v.as_str()).unwrap_or("");
        let ev_h = obj.get("event_hash").and_then(|v| v.as_str()).unwrap_or("");
        let outer_ev_id = obj
            .get("event_id")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 缺少 event_id"))?;
        let outer_ev_type = obj
            .get("event_type")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 缺少 event_type"))?;
        let outer_actor = obj
            .get("actor")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 缺少 actor"))?;
        let outer_occurred_at = obj
            .get("occurred_at")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 缺少 occurred_at"))?;
        let ev_payload_str = obj
            .get("event_payload_json")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 缺少 event_payload_json"))?;
        let payload_str = obj
            .get("payload_json")
            .and_then(|v| v.as_str())
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 缺少 payload_json"))?;

        let expected_seq = last_seq_by_eid.get(&eid).copied().unwrap_or(0) + 1;
        let expected_prev = last_hash_by_eid
            .get(&eid)
            .map(String::as_str)
            .unwrap_or(ZERO_HASH);
        if seq != expected_seq || prev_h != expected_prev {
            return Err(BackupVerifyFailure::new(
                "integrity_error",
                format!("bandi_event_chain 项目 {} 哈希链断裂（seq={}）", eid, seq),
            ));
        }

        let rec_val = parse_json(payload_str)
            .map_err(|_| BackupVerifyFailure::new("corrupt", "event_chain 载荷 JSON 损坏"))?;
        let rec_obj = rec_val
            .as_object()
            .ok_or_else(|| BackupVerifyFailure::new("corrupt", "event_chain 载荷非对象"))?;
        let ev_payload_val = parse_json(ev_payload_str)
            .map_err(|_| BackupVerifyFailure::new("corrupt", "event_chain event_payload_json 损坏"))?;

        // 强校验外层列与规范 payload_json 载荷完全一致（拦截只改外层列或 event_payload_json 的绕过攻击）
        let rec_payload_canon = rec_obj
            .get("payload")
            .map(JsonValue::to_canonical_json)
            .unwrap_or_default();
        if rec_obj.get("sequence").and_then(|v| v.as_u64()) != Some(seq)
            || rec_obj.get("engagement_id").and_then(|v| v.as_str()) != Some(eid.as_str())
            || rec_obj.get("event_id").and_then(|v| v.as_str()) != Some(outer_ev_id)
            || rec_obj.get("event_type").and_then(|v| v.as_str()) != Some(outer_ev_type)
            || rec_obj.get("actor").and_then(|v| v.as_str()) != Some(outer_actor)
            || rec_obj.get("occurred_at").and_then(|v| v.as_str()) != Some(outer_occurred_at)
            || rec_obj.get("prev_hash").and_then(|v| v.as_str()) != Some(prev_h)
            || rec_obj.get("hash").and_then(|v| v.as_str()) != Some(ev_h)
            || rec_payload_canon != ev_payload_val.to_canonical_json()
        {
            return Err(BackupVerifyFailure::new(
                "integrity_error",
                format!("bandi_event_chain 项目 {} seq={} 外层列或 event_payload_json 与规范事件不一致", eid, seq),
            ));
        }
        let mut without_hash = rec_obj.clone();
        without_hash.remove("hash");
        let computed = sha256_hex(JsonValue::Object(without_hash).to_canonical_json().as_bytes());
        if computed != ev_h {
            return Err(BackupVerifyFailure::new(
                "integrity_error",
                format!("bandi_event_chain 项目 {} seq={} 事件摘要校验失败（疑似篡改）", eid, seq),
            ));
        }

        last_seq_by_eid.insert(eid.clone(), seq);
        last_hash_by_eid.insert(eid, ev_h.to_string());
    }
    Ok(count)
}

fn count_valid_jsonl_objects(text: &str, label: &str) -> Result<usize, BackupVerifyFailure> {
    let mut rows = 0usize;
    for (idx, line) in text.lines().enumerate() {
        let t = line.trim();
        if t.is_empty() {
            continue;
        }
        rows += 1;
        let val = parse_json(t)
            .map_err(|_| BackupVerifyFailure::new("corrupt", format!("{} 第 {} 行 JSON 损坏", label, idx + 1)))?;
        if val.as_object().is_none() {
            return Err(BackupVerifyFailure::new("corrupt", format!("{} 第 {} 行非对象", label, idx + 1)));
        }
    }
    Ok(rows)
}

pub fn verify_backup_file(path: &Path) -> Result<JsonValue, BackupVerifyFailure> {
    let data = fs::read(path)
        .map_err(|e| BackupVerifyFailure::new("not_found", format!("无法读取备份归档：{}", e)))?;
    let entries = parse_directory(&data)?;

    let mut remaining = MAX_BACKUP_UNCOMPRESSED_BYTES;
    let mut members: BTreeMap<String, Vec<u8>> = BTreeMap::new();
    for meta in &entries {
        let raw = extract_member(&data, meta, remaining)?;
        remaining = remaining.saturating_sub(raw.len());
        members.insert(meta.name.clone(), raw);
    }

    let manifest_bytes = members
        .remove(BACKUP_MANIFEST)
        .ok_or_else(|| BackupVerifyFailure::new("corrupt", "缺少 backup-manifest.json"))?;
    let manifest_str = std::str::from_utf8(&manifest_bytes)
        .map_err(|_| BackupVerifyFailure::new("corrupt", "backup-manifest.json 非 UTF-8"))?;
    let manifest_val = parse_json(manifest_str)
        .map_err(|_| BackupVerifyFailure::new("corrupt", "backup-manifest.json JSON 损坏"))?;
    let manifest_obj = manifest_val
        .as_object()
        .ok_or_else(|| BackupVerifyFailure::new("corrupt", "backup-manifest.json 非对象"))?;

    if manifest_obj.get("kind").and_then(|v| v.as_str()) != Some("bandi_fde_data_backup") {
        return Err(BackupVerifyFailure::new("corrupt", "清单 kind 非 bandi_fde_data_backup"));
    }
    let files_val = manifest_obj
        .get("files")
        .ok_or_else(|| BackupVerifyFailure::new("corrupt", "清单缺少 files"))?;
    let files_obj = files_val
        .as_object()
        .ok_or_else(|| BackupVerifyFailure::new("corrupt", "清单 files 非对象"))?;

    if files_obj.len() != members.len()
        || !files_obj.keys().all(|k| members.contains_key(k))
    {
        return Err(BackupVerifyFailure::new(
            "integrity_error",
            "备份归档成员集合与清单不一致",
        ));
    }

    for (rel, raw) in &members {
        let fmeta = files_obj
            .get(rel)
            .and_then(|v| v.as_object())
            .ok_or_else(|| BackupVerifyFailure::new("integrity_error", format!("元信息缺失：{}", rel)))?;
        let decl_sha = fmeta.get("sha256").and_then(|v| v.as_str()).unwrap_or("");
        let decl_bytes = fmeta.get("bytes").and_then(|v| v.as_u64()).unwrap_or(u64::MAX);
        if sha256_hex(raw) != decl_sha || raw.len() as u64 != decl_bytes {
            return Err(BackupVerifyFailure::new(
                "integrity_error",
                format!("备份成员哈希校验失败：{}", rel),
            ));
        }
    }

    let expected_bundle_sha = manifest_obj
        .get("bundle_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let computed_bundle_sha = sha256_hex(files_val.to_canonical_json().as_bytes());
    if computed_bundle_sha != expected_bundle_sha {
        return Err(BackupVerifyFailure::new(
            "integrity_error",
            "备份整包 bundle_sha256 校验失败",
        ));
    }

    let format_version = manifest_obj
        .get("format_version")
        .and_then(|v| v.as_u64())
        .ok_or_else(|| BackupVerifyFailure::new("corrupt", "备份清单缺少合法整数 format_version"))?;
    if format_version != 1 && format_version != 2 {
        return Err(BackupVerifyFailure::new(
            "corrupt",
            format!("不支持的备份清单 format_version：{}", format_version),
        ));
    }
    let has_ha_logical = members.keys().any(|k| k.starts_with("ha_logical/"));
    let schema_version = manifest_obj
        .get("schema_version")
        .and_then(|v| v.as_str())
        .unwrap_or(if format_version == 1 {
            "bandi_fde_file_backup/1.0"
        } else {
            ""
        });
    if has_ha_logical && !(format_version == 2 && schema_version == HA_LOGICAL_SCHEMA) {
        return Err(BackupVerifyFailure::new(
            "corrupt",
            "检测到 ha_logical/ 成员但清单版本/契约非 v2 HA 逻辑快照（拦截降级绕过）",
        ));
    }
    if format_version == 2 && schema_version != HA_LOGICAL_SCHEMA {
        return Err(BackupVerifyFailure::new(
            "corrupt",
            "format_version=2 缺少合法 HA 逻辑快照 schema_version",
        ));
    }
    let storage_backend = manifest_obj
        .get("storage_backend")
        .and_then(|v| v.as_str())
        .unwrap_or(if format_version == 2 { "postgres" } else { "file" });

    let mut kv_rows = 0usize;
    let mut events_verified = 0usize;
    let mut engagements_count = 0usize;

    if format_version == 2 {
        for req_tbl in REQUIRED_HA_TABLES {
            if !members.contains_key(*req_tbl) {
                return Err(BackupVerifyFailure::new(
                    "integrity_error",
                    format!("HA 逻辑备份缺少核心表导出：{}", req_tbl),
                ));
            }
        }
        let kv_text = std::str::from_utf8(members.get("ha_logical/bandi_kv_documents.jsonl").unwrap())
            .map_err(|_| BackupVerifyFailure::new("corrupt", "kv JSONL 非 UTF-8"))?;
        let (kv_n, engs) = verify_ha_kv_jsonl(kv_text)?;
        kv_rows = kv_n;
        engagements_count = engs.len();

        let ev_text = std::str::from_utf8(members.get("ha_logical/bandi_event_chain.jsonl").unwrap())
            .map_err(|_| BackupVerifyFailure::new("corrupt", "event_chain JSONL 非 UTF-8"))?;
        events_verified = verify_ha_event_chain_jsonl(ev_text)?;

        let jobs_text = std::str::from_utf8(members.get("ha_logical/bandi_distributed_jobs.jsonl").unwrap())
            .map_err(|_| BackupVerifyFailure::new("corrupt", "distributed_jobs JSONL 非 UTF-8"))?;
        let jobs_rows = count_valid_jsonl_objects(jobs_text, "bandi_distributed_jobs")?;

        let run_ev_text = std::str::from_utf8(members.get("ha_logical/bandi_run_events.jsonl").unwrap())
            .map_err(|_| BackupVerifyFailure::new("corrupt", "run_events JSONL 非 UTF-8"))?;
        let run_ev_rows = count_valid_jsonl_objects(run_ev_text, "bandi_run_events")?;

        // 若清单携带 table_counts，强校验四表行数完全一致
        if let Some(tc_val) = manifest_obj.get("table_counts") {
            let tc_obj = tc_val
                .as_object()
                .ok_or_else(|| BackupVerifyFailure::new("corrupt", "table_counts 非对象"))?;
            let actual_counts: [(&str, usize); 4] = [
                ("bandi_kv_documents", kv_rows),
                ("bandi_event_chain", events_verified),
                ("bandi_distributed_jobs", jobs_rows),
                ("bandi_run_events", run_ev_rows),
            ];
            for (tbl_name, actual_n) in actual_counts {
                let decl_n = tc_obj
                    .get(tbl_name)
                    .and_then(|v| v.as_u64())
                    .ok_or_else(|| BackupVerifyFailure::new("integrity_error", format!("table_counts 缺少 {}", tbl_name)))?;
                if decl_n != actual_n as u64 {
                    return Err(BackupVerifyFailure::new(
                        "integrity_error",
                        format!("table_counts.{} 不一致：声明 {} 实际 {}", tbl_name, decl_n, actual_n),
                    ));
                }
            }
        }
    }

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("valid".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("format_version".to_string(), json_u64(format_version));
    out.insert("schema_version".to_string(), json_str(schema_version));
    out.insert("storage_backend".to_string(), json_str(storage_backend));
    out.insert("file_count".to_string(), json_u64(members.len() as u64));
    out.insert("bundle_sha256".to_string(), json_str(expected_bundle_sha));
    out.insert("kv_rows_verified".to_string(), json_u64(kv_rows as u64));
    out.insert("events_verified".to_string(), json_u64(events_verified as u64));
    out.insert("engagements_verified".to_string(), json_u64(engagements_count as u64));
    Ok(JsonValue::Object(out))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;
    use std::io::Write;
    use std::process;

    fn make_store_zip(entries: &BTreeMap<String, Vec<u8>>) -> Vec<u8> {
        let mut buf = Vec::new();
        let mut cd = Vec::new();
        let mut count: u16 = 0;
        for (name, data) in entries {
            let off = buf.len() as u32;
            let crc = crc32(data);
            let sz = data.len() as u32;
            let nb = name.as_bytes();
            let nl = nb.len() as u16;
            buf.extend_from_slice(&0x04034b50u32.to_le_bytes());
            buf.extend_from_slice(&20u16.to_le_bytes());
            buf.extend_from_slice(&0x0800u16.to_le_bytes());
            buf.extend_from_slice(&0u16.to_le_bytes());
            buf.extend_from_slice(&0u16.to_le_bytes());
            buf.extend_from_slice(&0u16.to_le_bytes());
            buf.extend_from_slice(&crc.to_le_bytes());
            buf.extend_from_slice(&sz.to_le_bytes());
            buf.extend_from_slice(&sz.to_le_bytes());
            buf.extend_from_slice(&nl.to_le_bytes());
            buf.extend_from_slice(&0u16.to_le_bytes());
            buf.extend_from_slice(nb);
            buf.extend_from_slice(data);

            cd.extend_from_slice(&0x02014b50u32.to_le_bytes());
            cd.extend_from_slice(&20u16.to_le_bytes());
            cd.extend_from_slice(&20u16.to_le_bytes());
            cd.extend_from_slice(&0x0800u16.to_le_bytes());
            cd.extend_from_slice(&0u16.to_le_bytes());
            cd.extend_from_slice(&0u16.to_le_bytes());
            cd.extend_from_slice(&0u16.to_le_bytes());
            cd.extend_from_slice(&crc.to_le_bytes());
            cd.extend_from_slice(&sz.to_le_bytes());
            cd.extend_from_slice(&sz.to_le_bytes());
            cd.extend_from_slice(&nl.to_le_bytes());
            cd.extend_from_slice(&0u16.to_le_bytes());
            cd.extend_from_slice(&0u16.to_le_bytes());
            cd.extend_from_slice(&0u16.to_le_bytes());
            cd.extend_from_slice(&0u16.to_le_bytes());
            cd.extend_from_slice(&0u32.to_le_bytes());
            cd.extend_from_slice(&off.to_le_bytes());
            cd.extend_from_slice(nb);
            count += 1;
        }
        let cd_off = buf.len() as u32;
        let cd_sz = cd.len() as u32;
        buf.extend_from_slice(&cd);
        buf.extend_from_slice(&0x06054b50u32.to_le_bytes());
        buf.extend_from_slice(&0u16.to_le_bytes());
        buf.extend_from_slice(&0u16.to_le_bytes());
        buf.extend_from_slice(&count.to_le_bytes());
        buf.extend_from_slice(&count.to_le_bytes());
        buf.extend_from_slice(&cd_sz.to_le_bytes());
        buf.extend_from_slice(&cd_off.to_le_bytes());
        buf.extend_from_slice(&0u16.to_le_bytes());
        buf
    }

    #[test]
    fn verify_ha_logical_backup_ok_and_detects_tamper() {
        let base = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_bk_test_{}", process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();

        let eng_payload = "{\"engagement_id\":\"e1\",\"title\":\"Pharma\"}";
        let eng_sha = sha256_hex(eng_payload.as_bytes());
        let kv_line = format!(
            "{{\"doc_key\":\"e1\",\"engagement_id\":\"e1\",\"namespace\":\"engagement\",\"payload_json\":\"{{\\\"engagement_id\\\":\\\"e1\\\",\\\"title\\\":\\\"Pharma\\\"}}\",\"payload_sha256\":\"{}\",\"version\":1}}\n",
            eng_sha
        );

        let mut ev_inner = BTreeMap::new();
        ev_inner.insert("note".to_string(), json_str("created"));
        let ev_inner_json = JsonValue::Object(ev_inner.clone()).to_canonical_json();

        let mut ev_no_hash = BTreeMap::new();
        ev_no_hash.insert("actor".to_string(), json_str("lead@pharma.example"));
        ev_no_hash.insert("engagement_id".to_string(), json_str("e1"));
        ev_no_hash.insert("event_id".to_string(), json_str("evt_001"));
        ev_no_hash.insert("event_type".to_string(), json_str("engagement_created"));
        ev_no_hash.insert("occurred_at".to_string(), json_str("2026-12-27T00:00:00Z"));
        ev_no_hash.insert("payload".to_string(), JsonValue::Object(ev_inner));
        ev_no_hash.insert("prev_hash".to_string(), json_str(ZERO_HASH));
        ev_no_hash.insert("sequence".to_string(), json_u64(1));
        let ev_hash = sha256_hex(JsonValue::Object(ev_no_hash.clone()).to_canonical_json().as_bytes());
        let mut ev_with_hash = ev_no_hash;
        ev_with_hash.insert("hash".to_string(), json_str(&ev_hash));
        let ev_payload_json = JsonValue::Object(ev_with_hash).to_canonical_json();
        let mut ev_row = BTreeMap::new();
        ev_row.insert("actor".to_string(), json_str("lead@pharma.example"));
        ev_row.insert("engagement_id".to_string(), json_str("e1"));
        ev_row.insert("event_hash".to_string(), json_str(&ev_hash));
        ev_row.insert("event_id".to_string(), json_str("evt_001"));
        ev_row.insert("event_payload_json".to_string(), json_str(&ev_inner_json));
        ev_row.insert("event_type".to_string(), json_str("engagement_created"));
        ev_row.insert("occurred_at".to_string(), json_str("2026-12-27T00:00:00Z"));
        ev_row.insert("payload_json".to_string(), json_str(&ev_payload_json));
        ev_row.insert("prev_hash".to_string(), json_str(ZERO_HASH));
        ev_row.insert("seq".to_string(), json_u64(1));
        let ev_line = format!("{}\n", JsonValue::Object(ev_row.clone()).to_canonical_json());

        let mut members: BTreeMap<String, Vec<u8>> = BTreeMap::new();
        members.insert("ha_logical/bandi_kv_documents.jsonl".to_string(), kv_line.into_bytes());
        members.insert("ha_logical/bandi_event_chain.jsonl".to_string(), ev_line.into_bytes());
        members.insert("ha_logical/bandi_distributed_jobs.jsonl".to_string(), Vec::new());
        members.insert("ha_logical/bandi_run_events.jsonl".to_string(), Vec::new());

        let build_zip = |m_in: &BTreeMap<String, Vec<u8>>, fmt_val: JsonValue, tc_override: Option<u64>| -> Vec<u8> {
            let mut m = m_in.clone();
            m.remove(BACKUP_MANIFEST);
            let mut fm = BTreeMap::new();
            for (k, v) in &m {
                let mut f = BTreeMap::new();
                f.insert("bytes".to_string(), json_u64(v.len() as u64));
                f.insert("sha256".to_string(), json_str(&sha256_hex(v)));
                fm.insert(k.clone(), JsonValue::Object(f));
            }
            let bsha = sha256_hex(JsonValue::Object(fm.clone()).to_canonical_json().as_bytes());
            let mut tc = BTreeMap::new();
            tc.insert("bandi_kv_documents".to_string(), json_u64(tc_override.unwrap_or(1)));
            tc.insert("bandi_event_chain".to_string(), json_u64(1));
            tc.insert("bandi_distributed_jobs".to_string(), json_u64(0));
            tc.insert("bandi_run_events".to_string(), json_u64(0));
            let mut man = BTreeMap::new();
            man.insert("bundle_sha256".to_string(), json_str(&bsha));
            man.insert("files".to_string(), JsonValue::Object(fm));
            man.insert("format_version".to_string(), fmt_val);
            man.insert("kind".to_string(), json_str("bandi_fde_data_backup"));
            man.insert("schema_version".to_string(), json_str(HA_LOGICAL_SCHEMA));
            man.insert("storage_backend".to_string(), json_str("postgres"));
            man.insert("table_counts".to_string(), JsonValue::Object(tc));
            m.insert(
                BACKUP_MANIFEST.to_string(),
                JsonValue::Object(man).to_canonical_json().into_bytes(),
            );
            make_store_zip(&m)
        };

        let zip_ok = base.join("ok.zip");
        fs::File::create(&zip_ok).unwrap().write_all(&build_zip(&members, json_u64(2), None)).unwrap();
        let res = verify_backup_file(&zip_ok).unwrap();
        let js = res.to_canonical_json();
        assert!(js.contains("\"ok\":true"));
        assert!(js.contains("\"kv_rows_verified\":1"));
        assert!(js.contains("\"events_verified\":1"));

        // 1) Tamper kv payload_json while re-signing manifest -> must fail payload_sha256 check!
        let mut tampered_members = members.clone();
        let bad_kv = format!(
            "{{\"doc_key\":\"e1\",\"engagement_id\":\"e1\",\"namespace\":\"engagement\",\"payload_json\":\"{{\\\"engagement_id\\\":\\\"e1\\\",\\\"title\\\":\\\"HACKED\\\"}}\",\"payload_sha256\":\"{}\",\"version\":1}}\n",
            eng_sha
        );
        tampered_members.insert("ha_logical/bandi_kv_documents.jsonl".to_string(), bad_kv.into_bytes());
        let zip_bad = base.join("bad_kv.zip");
        fs::File::create(&zip_bad).unwrap().write_all(&build_zip(&tampered_members, json_u64(2), None)).unwrap();
        assert_eq!(verify_backup_file(&zip_bad).unwrap_err().code, "integrity_error");

        // 2) Downgrade format_version to 1 or float 2.0 on ha_logical backup -> MUST reject (corrupt)!
        let zip_down1 = base.join("downgrade_v1.zip");
        fs::File::create(&zip_down1).unwrap().write_all(&build_zip(&members, json_u64(1), None)).unwrap();
        assert_eq!(verify_backup_file(&zip_down1).unwrap_err().code, "corrupt");

        let zip_down_float = base.join("downgrade_float.zip");
        fs::File::create(&zip_down_float)
            .unwrap()
            .write_all(&build_zip(&members, JsonValue::Number("2.0".to_string()), None))
            .unwrap();
        assert_eq!(verify_backup_file(&zip_down_float).unwrap_err().code, "corrupt");

        // 3) Tamper outer event_payload_json while leaving payload_json intact -> MUST reject!
        let mut bad_ev_row = ev_row;
        bad_ev_row.insert("event_payload_json".to_string(), json_str("{\"note\":\"FORGED\"}"));
        let mut tampered_ev = members.clone();
        tampered_ev.insert(
            "ha_logical/bandi_event_chain.jsonl".to_string(),
            format!("{}\n", JsonValue::Object(bad_ev_row).to_canonical_json()).into_bytes(),
        );
        let zip_bad_ev = base.join("bad_ev_outer.zip");
        fs::File::create(&zip_bad_ev).unwrap().write_all(&build_zip(&tampered_ev, json_u64(2), None)).unwrap();
        assert_eq!(verify_backup_file(&zip_bad_ev).unwrap_err().code, "integrity_error");

        // 4) Forged table_counts -> MUST reject!
        let zip_bad_tc = base.join("bad_tc.zip");
        fs::File::create(&zip_bad_tc).unwrap().write_all(&build_zip(&members, json_u64(2), Some(99))).unwrap();
        assert_eq!(verify_backup_file(&zip_bad_tc).unwrap_err().code, "integrity_error");

        let _ = fs::remove_dir_all(&base);
    }
}
