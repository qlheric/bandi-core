use base64::engine::general_purpose::STANDARD as BASE64_STD;
use base64::Engine;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

pub const OFFLINE_PACK_SCHEMA: &str = "bandi-review-pack/1.0";
pub const OFFLINE_RECEIPT_SCHEMA: &str = "bandi-review-receipt/1.0";
const MAX_PACK_BYTES: u64 = 100 * 1024 * 1024;
const MAX_ASSET_BYTES: usize = 16 * 1024 * 1024;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DesktopConfig {
    pub server_url: String,
    pub auto_pack_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LoadedOfflinePack {
    pub pack_path: String,
    pub engagement_id: String,
    pub snapshot_sha256: String,
    pub governance_tier_mode: String,
    pub portal_view: Value,
    pub attestation: Option<Value>,
    pub assets_data_urls: HashMap<String, String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SavedReceiptResult {
    pub saved_path: String,
    pub receipt_sha256: String,
    pub filename: String,
}

#[derive(Debug, Deserialize)]
struct ManifestFileEntry {
    path: String,
    sha256: String,
    bytes: usize,
    mime_type: Option<String>,
}

fn sha256_hex(data: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(data);
    hex::encode(hasher.finalize())
}

fn is_sha256_hex(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// 递归排序对象键并输出与 Python `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
/// 逐字节一致的规范 JSON 字符串。
pub fn canonical_json_string(value: &Value) -> Result<String, String> {
    fn sort_value(v: &Value) -> Value {
        match v {
            Value::Object(map) => {
                let mut sorted: BTreeMap<String, Value> = BTreeMap::new();
                for (k, val) in map {
                    sorted.insert(k.clone(), sort_value(val));
                }
                let mut out = Map::new();
                for (k, val) in sorted {
                    out.insert(k, val);
                }
                Value::Object(out)
            }
            Value::Array(arr) => Value::Array(arr.iter().map(sort_value).collect()),
            _ => v.clone(),
        }
    }
    let normalized = sort_value(value);
    serde_json::to_string(&normalized).map_err(|e| format!("规范化 JSON 序列化失败: {e}"))
}

pub fn compute_json_body_sha256(obj: &Map<String, Value>, omit_key: &str) -> Result<String, String> {
    let mut body = Map::new();
    for (k, v) in obj {
        if k != omit_key {
            body.insert(k.clone(), v.clone());
        }
    }
    let canonical = canonical_json_string(&Value::Object(body))?;
    Ok(sha256_hex(canonical.as_bytes()))
}

fn is_safe_zip_member(name: &str) -> bool {
    if name.is_empty() || name.starts_with('/') || name.starts_with('\\') || name.contains('\0') {
        return false;
    }
    !name
        .split(['/', '\\'])
        .any(|seg| seg == ".." || seg == ".")
}

fn safe_image_mime(path: &str, declared: Option<&str>) -> Option<&'static str> {
    let low = path.to_ascii_lowercase();
    if low.ends_with(".svg") || low.ends_with(".html") || low.ends_with(".htm") {
        return None;
    }
    let ext_mime = if low.ends_with(".png") {
        Some("image/png")
    } else if low.ends_with(".jpg") || low.ends_with(".jpeg") {
        Some("image/jpeg")
    } else if low.ends_with(".webp") {
        Some("image/webp")
    } else {
        None
    };
    if let Some(m) = ext_mime {
        if let Some(decl) = declared {
            if !decl.to_ascii_lowercase().starts_with("image/") || decl.to_ascii_lowercase().contains("svg") {
                return None;
            }
        }
        return Some(m);
    }
    None
}

fn has_xss_prefix(bytes: &[u8]) -> bool {
    let take = bytes.len().min(128);
    let trimmed = String::from_utf8_lossy(&bytes[..take]).trim_start().to_ascii_lowercase();
    trimmed.starts_with("<svg")
        || trimmed.starts_with("<?xml")
        || trimmed.starts_with("<html")
        || trimmed.starts_with("<!doctype")
        || trimmed.starts_with("<script")
}

/// 打开并严格验真 `.bandi-review.zip` 离线验收包：
/// 1. 拒绝路径穿越、未登记夹带文件与大小超限；
/// 2. 校验 `manifest.json` 协议版本与 `manifest_body_sha256`；
/// 3. 逐文件校验字节长度与 64 位 SHA-256（修改 1 字节即拒开）；
/// 4. 校验 `portal-view.json` 与清单快照哈希及项目编号完全一致，并将白名单成品图编码为 Data URL。
pub fn load_and_verify_review_pack(path: &Path) -> Result<LoadedOfflinePack, String> {
    let meta = fs::metadata(path).map_err(|e| format!("无法读取验收包文件: {e}"))?;
    if !meta.is_file() || meta.len() == 0 || meta.len() > MAX_PACK_BYTES {
        return Err("验收包文件为空或超出安全大小上限（100 MB）".to_string());
    }
    let file = fs::File::open(path).map_err(|e| format!("打开验收包失败: {e}"))?;
    let mut archive = zip::ZipArchive::new(file).map_err(|_| "该文件不是有效的 .bandi-review.zip 归档".to_string())?;

    let mut all_names: Vec<String> = Vec::with_capacity(archive.len());
    for i in 0..archive.len() {
        let entry = archive.by_index(i).map_err(|_| "读取验收包目录失败".to_string())?;
        let nm = entry.name().to_string();
        if !is_safe_zip_member(&nm) {
            return Err(format!("验收包包含非法路径条目，已拒绝打开：{nm}"));
        }
        all_names.push(nm);
    }

    let read_entry_bytes = |arch: &mut zip::ZipArchive<fs::File>, name: &str| -> Result<Vec<u8>, String> {
        let mut entry = arch
            .by_name(name)
            .map_err(|_| format!("验收包缺少必要文件：{name}"))?;
        if entry.size() as usize > MAX_ASSET_BYTES {
            return Err(format!("验收包内文件 {name} 超出安全大小上限"));
        }
        let mut buf = Vec::with_capacity(entry.size() as usize);
        entry
            .read_to_end(&mut buf)
            .map_err(|e| format!("读取验收包内 {name} 失败: {e}"))?;
        Ok(buf)
    };

    let manifest_bytes = read_entry_bytes(&mut archive, "manifest.json")?;
    let manifest_val: Value =
        serde_json::from_slice(&manifest_bytes).map_err(|_| "manifest.json 不是合法 JSON".to_string())?;
    let manifest_obj = manifest_val
        .as_object()
        .ok_or_else(|| "manifest.json 顶层必须是 JSON 对象".to_string())?;

    let schema = manifest_obj
        .get("schema_version")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if schema != OFFLINE_PACK_SCHEMA {
        return Err(format!("不支持的离线验收包版本：{schema}"));
    }
    let claimed_body_sha = manifest_obj
        .get("manifest_body_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let computed_body_sha = compute_json_body_sha256(manifest_obj, "manifest_body_sha256")?;
    if !is_sha256_hex(&claimed_body_sha) || claimed_body_sha != computed_body_sha {
        return Err("验收包清单防篡改摘要校验失败，文件可能已被修改".to_string());
    }

    let engagement_id = manifest_obj
        .get("engagement_id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    let snapshot_sha256 = manifest_obj
        .get("snapshot_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    let governance_tier_mode = manifest_obj
        .get("governance_tier_mode")
        .and_then(|v| v.as_str())
        .unwrap_or("enterprise_strict")
        .to_string();
    if engagement_id.is_empty() || !is_sha256_hex(&snapshot_sha256) {
        return Err("验收包清单缺少合法的项目编号或快照指纹".to_string());
    }

    let files_val = manifest_obj
        .get("files")
        .ok_or_else(|| "验收包清单缺少 files 字段".to_string())?;
    let files: Vec<ManifestFileEntry> =
        serde_json::from_value(files_val.clone()).map_err(|_| "验收包文件清单格式不合法".to_string())?;
    if files.is_empty() {
        return Err("验收包文件清单为空".to_string());
    }

    let mut listed: HashSet<String> = HashSet::new();
    let mut verified_contents: HashMap<String, Vec<u8>> = HashMap::new();
    let mut assets_data_urls: HashMap<String, String> = HashMap::new();

    for entry in &files {
        if !is_safe_zip_member(&entry.path) || !is_sha256_hex(&entry.sha256.to_ascii_lowercase()) {
            return Err(format!("验收包清单条目非法：{}", entry.path));
        }
        let data = read_entry_bytes(&mut archive, &entry.path)?;
        if data.len() != entry.bytes || sha256_hex(&data) != entry.sha256.to_ascii_lowercase() {
            return Err(format!("验收包文件校验失败（疑似被篡改）：{}", entry.path));
        }
        listed.insert(entry.path.clone());
        if entry.path.starts_with("assets/") {
            if let Some(mime) = safe_image_mime(&entry.path, entry.mime_type.as_deref()) {
                if has_xss_prefix(&data) {
                    return Err(format!("检测到不安全伪装图片内容，已拒绝加载：{}", entry.path));
                }
                let encoded = BASE64_STD.encode(&data);
                assets_data_urls.insert(entry.path.clone(), format!("data:{mime};base64,{encoded}"));
            }
        } else {
            verified_contents.insert(entry.path.clone(), data);
        }
    }

    for nm in &all_names {
        if nm != "manifest.json" && !listed.contains(nm) {
            return Err(format!("验收包包含未登记夹带文件，已拒绝打开：{nm}"));
        }
    }

    let view_bytes = verified_contents
        .get("portal-view.json")
        .ok_or_else(|| "验收包缺少 portal-view.json".to_string())?;
    let portal_view: Value =
        serde_json::from_slice(view_bytes).map_err(|_| "portal-view.json 解析失败".to_string())?;
    let view_sha = portal_view
        .get("snapshot_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let view_eid = portal_view
        .get("engagement")
        .and_then(|e| e.get("engagement_id"))
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if view_sha != snapshot_sha256 || view_eid != engagement_id {
        return Err("portal-view.json 与清单项目编号或快照指纹不一致".to_string());
    }

    let attestation: Option<Value> = verified_contents
        .get("attestation.json")
        .and_then(|b| serde_json::from_slice(b).ok());

    Ok(LoadedOfflinePack {
        pack_path: path.to_string_lossy().to_string(),
        engagement_id,
        snapshot_sha256,
        governance_tier_mode,
        portal_view,
        attestation,
        assets_data_urls,
    })
}

/// 为离线验收决定计算规范 JSON SHA-256 防篡改摘要并原子写入 `.bandi-receipt.json`。
pub fn sign_and_write_receipt(receipt_body: Value, out_path: &Path) -> Result<SavedReceiptResult, String> {
    let mut obj = receipt_body
        .as_object()
        .cloned()
        .ok_or_else(|| "回执内容必须是 JSON 对象".to_string())?;
    let schema = obj
        .get("schema_version")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if schema != OFFLINE_RECEIPT_SCHEMA {
        return Err(format!("不支持的回执协议版本：{schema}"));
    }
    let snap_sha = obj
        .get("snapshot_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !is_sha256_hex(&snap_sha) {
        return Err("回执缺少合法的 64 位 snapshot_sha256".to_string());
    }
    let email = obj
        .get("signer_email")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    if email.is_empty() || !email.contains('@') {
        return Err("回执缺少有效的签署人邮箱".to_string());
    }

    obj.remove("receipt_sha256");
    let receipt_sha = compute_json_body_sha256(&obj, "receipt_sha256")?;
    obj.insert("receipt_sha256".to_string(), Value::String(receipt_sha.clone()));

    let pretty = serde_json::to_string_pretty(&Value::Object(obj))
        .map_err(|e| format!("序列化回执失败: {e}"))?;
    if let Some(parent) = out_path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("创建目标目录失败: {e}"))?;
    }
    let tmp_path = out_path.with_extension("json.tmp");
    fs::write(&tmp_path, pretty.as_bytes()).map_err(|e| format!("写入临时回执文件失败: {e}"))?;
    fs::rename(&tmp_path, out_path).or_else(|_| {
        fs::write(out_path, pretty.as_bytes()).map_err(|e| format!("保存回执文件失败: {e}"))?;
        let _ = fs::remove_file(&tmp_path);
        Ok::<(), String>(())
    })?;

    let filename = out_path
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| "receipt.bandi-receipt.json".to_string());
    Ok(SavedReceiptResult {
        saved_path: out_path.to_string_lossy().to_string(),
        receipt_sha256: receipt_sha,
        filename,
    })
}

/// 校验在线验收服务地址：仅允许 https://（或本机开发 127.0.0.1/localhost），
/// 严禁明文凭据或内部 `/fde/` 路径。
pub fn validate_online_portal_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("请输入顾问提供的在线验收网址".to_string());
    }
    if trimmed.contains('@') || trimmed.contains('\r') || trimmed.contains('\n') {
        return Err("网址格式非法或包含凭据信息，已拒绝连接".to_string());
    }
    let low = trimmed.to_ascii_lowercase();
    let is_https = low.starts_with("https://");
    let is_local_http = low.starts_with("http://127.0.0.1") || low.starts_with("http://localhost");
    if !is_https && !is_local_http {
        return Err("出于安全要求，远程在线验收仅支持 https:// 加密地址（本机调试仅允许 127.0.0.1/localhost）".to_string());
    }
    if low.contains("/fde/") || low.ends_with("/fde") || low.contains("/api/fde") {
        return Err("该客户端仅支持打开客户验收门户（/portal/），禁止访问内部工作台路径".to_string());
    }
    Ok(trimmed.to_string())
}

/// 仅保存服务端基址（剥离 ?token=... 与查询参数，绝不把一次性令牌或密码写入本地配置文件）。
pub fn sanitize_url_for_storage(raw: &str) -> Result<String, String> {
    let valid = validate_online_portal_url(raw)?;
    let no_query = valid.split('?').next().unwrap_or(&valid);
    let no_hash = no_query.split('#').next().unwrap_or(no_query);
    Ok(no_hash.trim_end_matches('/').to_string())
}

pub fn load_saved_server_url(exe_dir: &Path, config_dir: &Path) -> String {
    // 1. 优先读取同目录顾问预置的 portal-target.json
    let sidecar = exe_dir.join("portal-target.json");
    if let Ok(raw) = fs::read_to_string(&sidecar) {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            if let Some(u) = val.get("portal_url").or_else(|| val.get("server_url")).and_then(|v| v.as_str()) {
                if let Ok(clean) = sanitize_url_for_storage(u) {
                    return clean;
                }
            }
        }
    }
    // 2. 否则读取用户本机记住的最近一次服务基址
    let user_cfg = config_dir.join("desktop-config.json");
    if let Ok(raw) = fs::read_to_string(&user_cfg) {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            if let Some(u) = val.get("server_url").and_then(|v| v.as_str()) {
                if let Ok(clean) = sanitize_url_for_storage(u) {
                    return clean;
                }
            }
        }
    }
    String::new()
}

pub fn persist_server_url(config_dir: &Path, raw_url: &str) -> Result<String, String> {
    let clean = sanitize_url_for_storage(raw_url)?;
    fs::create_dir_all(config_dir).map_err(|e| format!("创建配置目录失败: {e}"))?;
    let cfg_path = config_dir.join("desktop-config.json");
    let mut obj = Map::new();
    obj.insert("server_url".to_string(), Value::String(clean.clone()));
    let body = serde_json::to_string_pretty(&Value::Object(obj)).map_err(|e| format!("序列化配置失败: {e}"))?;
    fs::write(&cfg_path, body.as_bytes()).map_err(|e| format!("保存配置失败: {e}"))?;
    Ok(clean)
}

pub fn default_config_dir() -> PathBuf {
    if let Ok(appdata) = std::env::var("APPDATA") {
        if !appdata.trim().is_empty() {
            return PathBuf::from(appdata).join("BandiPortalDesktop");
        }
    }
    std::env::temp_dir().join("BandiPortalDesktop")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::io::Write;
    use zip::write::SimpleFileOptions;

    fn make_valid_pack(path: &Path) -> String {
        let sha = "a".repeat(64);
        let png: [u8; 12] = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x00];
        let view_json = serde_json::to_vec_pretty(&json!({
            "snapshot_sha256": sha,
            "engagement": { "engagement_id": "eng-manju-studio", "customer": "漫剧工作室", "title": "重构" },
            "acceptance": [{ "ac_id": "AC-01", "statement": "防崩落盘", "verification": "pytest" }],
            "evidence": [],
            "evidence_previews": { "ev-1": { "evidence_id": "ev-1", "preview_kind": "image", "preview_url": "assets/ev-1.png", "offline_asset_path": "assets/ev-1.png" } },
            "approvals": { "ac_statuses": {}, "go_live": { "snapshot_sha256": sha, "current": true, "state": "pending_business", "business": null, "risk": null, "approved_by": [] } },
            "change_requests": [],
            "uploads": [],
            "smtp_ready": false,
            "governance_tier_mode": "solo_fast",
            "solo_signoff_allowed": true
        }))
        .unwrap();
        let att_json = serde_json::to_vec_pretty(&json!({ "schema_version": "1.0", "engagement_id": "eng-manju-studio" })).unwrap();

        let mut manifest_map = Map::new();
        manifest_map.insert("schema_version".into(), json!(OFFLINE_PACK_SCHEMA));
        manifest_map.insert("engagement_id".into(), json!("eng-manju-studio"));
        manifest_map.insert("snapshot_sha256".into(), json!(sha));
        manifest_map.insert("governance_tier_mode".into(), json!("solo_fast"));
        manifest_map.insert("exported_at".into(), json!("2027-01-02T00:00:00+00:00"));
        manifest_map.insert(
            "files".into(),
            json!([
                { "path": "portal-view.json", "sha256": sha256_hex(&view_json), "bytes": view_json.len(), "mime_type": "application/json" },
                { "path": "attestation.json", "sha256": sha256_hex(&att_json), "bytes": att_json.len(), "mime_type": "application/json" },
                { "path": "assets/ev-1.png", "sha256": sha256_hex(&png), "bytes": png.len(), "mime_type": "image/png" }
            ]),
        );
        let body_sha = compute_json_body_sha256(&manifest_map, "manifest_body_sha256").unwrap();
        manifest_map.insert("manifest_body_sha256".into(), json!(body_sha));
        let manifest_bytes = serde_json::to_vec_pretty(&Value::Object(manifest_map)).unwrap();

        let f = fs::File::create(path).unwrap();
        let mut zw = zip::ZipWriter::new(f);
        let opts = SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);
        zw.start_file("manifest.json", opts).unwrap();
        zw.write_all(&manifest_bytes).unwrap();
        zw.start_file("portal-view.json", opts).unwrap();
        zw.write_all(&view_json).unwrap();
        zw.start_file("attestation.json", opts).unwrap();
        zw.write_all(&att_json).unwrap();
        zw.start_file("assets/ev-1.png", opts).unwrap();
        zw.write_all(&png).unwrap();
        zw.finish().unwrap();
        sha
    }

    #[test]
    fn test_valid_pack_loads_and_one_byte_tamper_fails_closed() {
        let dir = std::env::temp_dir().join("bandi_portal_desktop_test_1");
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let zip_path = dir.join("ok.bandi-review.zip");
        let sha = make_valid_pack(&zip_path);

        let loaded = load_and_verify_review_pack(&zip_path).expect("valid pack should verify");
        assert_eq!(loaded.engagement_id, "eng-manju-studio");
        assert_eq!(loaded.snapshot_sha256, sha);
        assert!(loaded.assets_data_urls.get("assets/ev-1.png").unwrap().starts_with("data:image/png;base64,"));

        // 篡改 assets/ev-1.png 1 字节 -> fail-closed
        let tampered_path = dir.join("tampered.bandi-review.zip");
        {
            let fin = fs::File::open(&zip_path).unwrap();
            let mut zin = zip::ZipArchive::new(fin).unwrap();
            let fout = fs::File::create(&tampered_path).unwrap();
            let mut zout = zip::ZipWriter::new(fout);
            let opts = SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);
            for i in 0..zin.len() {
                let mut e = zin.by_index(i).unwrap();
                let mut data = Vec::new();
                e.read_to_end(&mut data).unwrap();
                if e.name() == "assets/ev-1.png" {
                    data[0] ^= 0x01;
                }
                zout.start_file(e.name(), opts).unwrap();
                zout.write_all(&data).unwrap();
            }
            zout.finish().unwrap();
        }
        let err = load_and_verify_review_pack(&tampered_path).expect_err("tampered pack must fail");
        assert!(err.contains("校验失败"), "unexpected error: {err}");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_sign_receipt_and_url_security_guard() {
        let dir = std::env::temp_dir().join("bandi_portal_desktop_test_2");
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let rcpt_path = dir.join("boss.bandi-receipt.json");
        let sha = "b".repeat(64);
        let body = json!({
            "schema_version": OFFLINE_RECEIPT_SCHEMA,
            "engagement_id": "eng-manju-studio",
            "snapshot_sha256": sha,
            "signer_email": "boss@manju.local",
            "signer_name": "漫剧老板",
            "governance_tier_mode": "solo_fast",
            "ac_decisions": [{ "ac_id": "AC-01", "decision": "approved", "comment": "认可", "signature_meaning": "approval" }],
            "final_signoff": { "decision": "approved", "comment": "终验完成", "signature_meaning": "approval" },
            "honesty_gaps_acknowledged": true,
            "signed_at": "2027-01-02T08:00:00+00:00"
        });
        let saved = sign_and_write_receipt(body, &rcpt_path).expect("receipt should save");
        assert!(is_sha256_hex(&saved.receipt_sha256));
        let disk: Value = serde_json::from_str(&fs::read_to_string(&rcpt_path).unwrap()).unwrap();
        assert_eq!(disk["receipt_sha256"].as_str().unwrap(), saved.receipt_sha256);

        // URL 安全检查：拒内部 /fde/、拒明文 http 外网、剥离 token 存盘
        assert!(validate_online_portal_url("https://review.example.com/fde/").is_err());
        assert!(validate_online_portal_url("http://evil.example.com/portal/").is_err());
        assert_eq!(
            sanitize_url_for_storage("https://review.example.com/portal/?token=secret123").unwrap(),
            "https://review.example.com/portal"
        );
        let _ = fs::remove_dir_all(&dir);
    }
}
