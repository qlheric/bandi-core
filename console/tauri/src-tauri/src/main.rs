// 班底 · 本地控制台（Tauri 只读壳）
//
// 设计：窗口直接打开本机控制台 http://127.0.0.1:18086（由 `python scripts/console.py` 提供），
// 所以这个壳**不含业务逻辑**：不读账本、不连飞书、不持有凭据，只是一个独立窗口。
// 控制台没起时窗口会显示连接失败，按 README 先起服务即可。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("bandi-console: tauri runtime failed");
}
