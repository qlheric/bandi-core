#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod review_pack;

use review_pack::{
    default_config_dir, load_and_verify_review_pack, load_saved_server_url, persist_server_url,
    sign_and_write_receipt, validate_online_portal_url, DesktopConfig, LoadedOfflinePack,
    SavedReceiptResult,
};
use serde_json::Value;
use std::path::PathBuf;
use std::sync::Mutex;
use tauri::{State, WebviewWindow};

struct DesktopAppState {
    exe_dir: PathBuf,
    config_dir: PathBuf,
    auto_pack_path: Mutex<String>,
    auto_receipt_out: Mutex<String>,
}

#[tauri::command]
fn get_desktop_config(state: State<'_, DesktopAppState>) -> DesktopConfig {
    let server_url = load_saved_server_url(&state.exe_dir, &state.config_dir);
    let auto_pack_path = state
        .auto_pack_path
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default();
    DesktopConfig {
        server_url,
        auto_pack_path,
    }
}

#[tauri::command]
fn save_server_url(server_url: String, state: State<'_, DesktopAppState>) -> Result<String, String> {
    persist_server_url(&state.config_dir, &server_url)
}

#[tauri::command]
fn navigate_to_online_portal(server_url: String, window: WebviewWindow) -> Result<(), String> {
    let clean = validate_online_portal_url(&server_url)?;
    let target = if clean.to_ascii_lowercase().contains("/portal") {
        clean
    } else {
        format!("{}/portal/", clean.trim_end_matches('/'))
    };
    let parsed = tauri::Url::parse(&target).map_err(|e| format!("无法解析在线验收地址: {e}"))?;
    window
        .navigate(parsed)
        .map_err(|e| format!("跳转在线验收页失败: {e}"))
}

#[tauri::command]
fn pick_and_open_review_pack() -> Result<Option<LoadedOfflinePack>, String> {
    let picked = rfd::FileDialog::new()
        .set_title("选择顾问发来的离线验收包（.bandi-review.zip）")
        .add_filter("班底离线验收包", &["zip"])
        .pick_file();
    match picked {
        Some(path) => load_and_verify_review_pack(&path).map(Some),
        None => Ok(None),
    }
}

#[tauri::command]
fn open_review_pack_path(pack_path: String) -> Result<LoadedOfflinePack, String> {
    load_and_verify_review_pack(&PathBuf::from(pack_path))
}

#[tauri::command]
fn save_offline_receipt(
    receipt_body: Value,
    state: State<'_, DesktopAppState>,
) -> Result<SavedReceiptResult, String> {
    let eid = receipt_body
        .get("engagement_id")
        .and_then(|v| v.as_str())
        .unwrap_or("engagement");
    let sha_prefix: String = receipt_body
        .get("snapshot_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("snapshot")
        .chars()
        .take(8)
        .collect();
    let default_name = format!("{eid}-{sha_prefix}.bandi-receipt.json");

    let forced_out = state
        .auto_receipt_out
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default();
    let out_path = if !forced_out.is_empty() {
        PathBuf::from(forced_out)
    } else {
        rfd::FileDialog::new()
            .set_title("保存验收确认回执（请将保存后的文件发回顾问）")
            .set_file_name(&default_name)
            .add_filter("班底验收回执", &["json"])
            .save_file()
            .ok_or_else(|| "已取消保存回执".to_string())?
    };
    sign_and_write_receipt(receipt_body, &out_path)
}

/// 支持非交互 CLI 验真与回执签发子模式（便于自动化验证与顾问离线核验），零干扰正常双击 GUI 启动。
fn try_run_cli_mode(args: &[String]) -> Option<i32> {
    if args.iter().any(|a| a == "--version" || a == "-V") {
        println!("bandi-portal {}", env!("CARGO_PKG_VERSION"));
        return Some(0);
    }
    if let Some(pos) = args.iter().position(|a| a == "--verify-pack") {
        let Some(target) = args.get(pos + 1) else {
            eprintln!("error: --verify-pack 缺少文件路径");
            return Some(2);
        };
        match load_and_verify_review_pack(&PathBuf::from(target)) {
            Ok(loaded) => {
                let out = serde_json::json!({
                    "ok": true,
                    "engagement_id": loaded.engagement_id,
                    "snapshot_sha256": loaded.snapshot_sha256,
                    "governance_tier_mode": loaded.governance_tier_mode,
                    "assets_count": loaded.assets_data_urls.len()
                });
                println!("{}", serde_json::to_string_pretty(&out).unwrap_or_default());
                return Some(0);
            }
            Err(err) => {
                eprintln!("{}", serde_json::json!({ "ok": false, "error": err }));
                return Some(2);
            }
        }
    }
    if let Some(pos) = args.iter().position(|a| a == "--sign-receipt") {
        let Some(input_path) = args.get(pos + 1) else {
            eprintln!("error: --sign-receipt 缺少输入 JSON 路径");
            return Some(2);
        };
        let out_path = args
            .iter()
            .position(|a| a == "--out")
            .and_then(|p| args.get(p + 1))
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from(input_path));
        let raw = match std::fs::read_to_string(input_path) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("error: 读取回执输入失败: {e}");
                return Some(2);
            }
        };
        let val: Value = match serde_json::from_str(&raw) {
            Ok(v) => v,
            Err(e) => {
                eprintln!("error: 解析回执输入 JSON 失败: {e}");
                return Some(2);
            }
        };
        match sign_and_write_receipt(val, &out_path) {
            Ok(saved) => {
                println!("{}", serde_json::to_string_pretty(&saved).unwrap_or_default());
                return Some(0);
            }
            Err(err) => {
                eprintln!("{}", serde_json::json!({ "ok": false, "error": err }));
                return Some(2);
            }
        }
    }
    None
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Some(code) = try_run_cli_mode(&args) {
        std::process::exit(code);
    }

    let mut auto_pack_path = String::new();
    let mut auto_receipt_out = String::new();
    let mut idx = 0;
    while idx < args.len() {
        if args[idx] == "--open-pack" && idx + 1 < args.len() {
            auto_pack_path = args[idx + 1].clone();
            idx += 2;
            continue;
        }
        if args[idx] == "--receipt-out" && idx + 1 < args.len() {
            auto_receipt_out = args[idx + 1].clone();
            idx += 2;
            continue;
        }
        if auto_pack_path.is_empty() && args[idx].to_ascii_lowercase().ends_with(".zip") {
            auto_pack_path = args[idx].clone();
        }
        idx += 1;
    }

    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));

    let state = DesktopAppState {
        exe_dir,
        config_dir: default_config_dir(),
        auto_pack_path: Mutex::new(auto_pack_path),
        auto_receipt_out: Mutex::new(auto_receipt_out),
    };

    tauri::Builder::default()
        .manage(state)
        .invoke_handler(tauri::generate_handler![
            get_desktop_config,
            save_server_url,
            navigate_to_online_portal,
            pick_and_open_review_pack,
            open_review_pack_path,
            save_offline_receipt
        ])
        .run(tauri::generate_context!())
        .expect("启动班底验收端桌面窗口失败");
}
