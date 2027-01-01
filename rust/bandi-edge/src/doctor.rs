//! Zero-dependency host & air-gap preflight doctor (`bandi-edge doctor`).
//!
//! Orthogonal to Python `v2/fde/preflight.py`: checks OS/host/air-gap readiness
//! BEFORE Python or containers start (no business rule duplication, zero external crates,
//! `#![forbid(unsafe_code)]`, NEVER echoes secret values or raw DSNs).
//! 默认严格只读零写入体检（`probe_write=false`）：仅检查目录存在、可读、权限元数据与敏感文件，
//! 绝不落盘任何 `.tmp` 文件也不改变目录 `mtime`；仅在显式传 `--probe-write` 时执行临时写删探针。

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::net::TcpListener;
use std::path::Path;
use std::process;

use crate::json_util::{json_bool, json_str, json_u64, JsonValue};

const PROXY_ENV_VARS: &[&str] = &[
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
];

const FORBIDDEN_DATA_FILES: &[&str] = &[".env", "id_rsa", "id_ed25519"];

#[derive(Clone, Debug)]
pub struct DoctorCheck {
    pub name: &'static str,
    pub status: &'static str, // "pass" | "warn" | "fail"
    pub detail: String,
    pub remediation: String,
}

impl DoctorCheck {
    fn to_json(&self) -> JsonValue {
        let mut m = BTreeMap::new();
        m.insert("name".to_string(), json_str(self.name));
        m.insert("status".to_string(), json_str(self.status));
        m.insert("detail".to_string(), json_str(&self.detail));
        m.insert("remediation".to_string(), json_str(&self.remediation));
        JsonValue::Object(m)
    }
}

pub struct DoctorReport {
    pub ok: bool,
    pub airgap_mode: bool,
    pub probe_write: bool,
    pub passed: usize,
    pub warned: usize,
    pub failed: usize,
    pub checks: Vec<DoctorCheck>,
}

impl DoctorReport {
    pub fn to_json(&self, version: &str) -> JsonValue {
        let mut m = BTreeMap::new();
        m.insert("ok".to_string(), json_bool(self.ok));
        m.insert("schema_version".to_string(), json_str("bandi-edge-doctor/1.0"));
        m.insert("engine".to_string(), json_str("rust_bandi_edge"));
        m.insert("version".to_string(), json_str(version));
        m.insert("zero_external_crates".to_string(), json_bool(true));
        m.insert("airgap_mode".to_string(), json_bool(self.airgap_mode));
        m.insert("read_only_probe".to_string(), json_bool(!self.probe_write));
        m.insert("passed".to_string(), json_u64(self.passed as u64));
        m.insert("warned".to_string(), json_u64(self.warned as u64));
        m.insert("failed".to_string(), json_u64(self.failed as u64));
        m.insert(
            "checks".to_string(),
            JsonValue::Array(self.checks.iter().map(DoctorCheck::to_json).collect()),
        );
        JsonValue::Object(m)
    }

    pub fn format_text(&self, version: &str, use_color: bool) -> String {
        let (green, yellow, red, reset) = if use_color {
            ("\x1b[32m", "\x1b[33m", "\x1b[31m", "\x1b[0m")
        } else {
            ("", "", "", "")
        };
        let mut lines = Vec::new();
        lines.push(format!(
            "Bandi Edge Doctor v{} (zero-crate Rust, airgap={}, read_only={})",
            version, self.airgap_mode, !self.probe_write
        ));
        lines.push("------------------------------------------------------------".to_string());
        for c in &self.checks {
            let (tag, col) = match c.status {
                "pass" => ("PASS", green),
                "warn" => ("WARN", yellow),
                _ => ("FAIL", red),
            };
            lines.push(format!("  [{}] {}: {}", format!("{}{}{}", col, tag, reset), c.name, c.detail));
            if !c.remediation.is_empty() {
                lines.push(format!("         -> Action: {}", c.remediation));
            }
        }
        lines.push("------------------------------------------------------------".to_string());
        lines.push(format!(
            "Summary: {} passed, {} warned, {} failed (ok={})",
            self.passed, self.warned, self.failed, self.ok
        ));
        lines.join("\n")
    }
}

fn check_airgap_proxy(airgap_mode: bool) -> DoctorCheck {
    let mut active_names: Vec<&str> = Vec::new();
    for &var_name in PROXY_ENV_VARS {
        if let Ok(val) = env::var(var_name) {
            if !val.trim().is_empty() {
                active_names.push(var_name);
            }
        }
    }
    if active_names.is_empty() {
        return DoctorCheck {
            name: "airgap_proxy_egress",
            status: "pass",
            detail: "未检测到 HTTP(S)_PROXY / ALL_PROXY 隐式代理环境变量".to_string(),
            remediation: String::new(),
        };
    }
    let joined = active_names.join(", ");
    if airgap_mode {
        DoctorCheck {
            name: "airgap_proxy_egress",
            status: "fail",
            detail: format!("气隙模式下检测到潜在外连代理变量（仅列变量名）：{}", joined),
            remediation: "气隙内网启动前请清空代理环境变量（unset HTTP_PROXY HTTPS_PROXY ALL_PROXY）".to_string(),
        }
    } else {
        DoctorCheck {
            name: "airgap_proxy_egress",
            status: "warn",
            detail: format!("检测到系统代理变量（仅列变量名）：{}", joined),
            remediation: "如部署于离线/气隙内网请清空代理变量并加 --airgap 复核".to_string(),
        }
    }
}

fn check_ports(ports: &[u16]) -> DoctorCheck {
    if ports.is_empty() {
        return DoctorCheck {
            name: "ports_availability",
            status: "pass",
            detail: "未指定探测端口（跳过监听占用检查）".to_string(),
            remediation: String::new(),
        };
    }
    let mut busy: Vec<String> = Vec::new();
    let mut free: Vec<String> = Vec::new();
    for &port in ports {
        if port == 18080 || port == 18085 {
            busy.push(format!("{}(reserved_m1)", port));
            continue;
        }
        match TcpListener::bind(("127.0.0.1", port)) {
            Ok(listener) => {
                drop(listener);
                free.push(port.to_string());
            }
            Err(_) => {
                busy.push(port.to_string());
            }
        }
    }
    if busy.is_empty() {
        DoctorCheck {
            name: "ports_availability",
            status: "pass",
            detail: format!("全部目标回环端口可用：{}", free.join(", ")),
            remediation: String::new(),
        }
    } else {
        DoctorCheck {
            name: "ports_availability",
            status: "warn",
            detail: format!("以下端口已被占用或保留：{}（可用：{}）", busy.join(", "), free.join(", ")),
            remediation: "确认目标服务是否已在运行，或通过 --port 改用空闲端口（禁占 18080/18085）".to_string(),
        }
    }
}

fn io_kind_detail(err: &std::io::Error) -> String {
    match err.raw_os_error() {
        Some(code) => format!("io::ErrorKind={:?}(os_error={})", err.kind(), code),
        None => format!("io::ErrorKind={:?}", err.kind()),
    }
}

fn probe_data_dir_write(dir: &Path) -> Result<String, std::io::Error> {
    use std::io::Write;

    let pid = process::id();
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let mut last_err: Option<std::io::Error> = None;
    for attempt in 0..8u32 {
        let probe_name = format!(".bandi-doctor-probe-{}-{}-{}.tmp", pid, nanos, attempt);
        let probe_path = dir.join(&probe_name);
        match fs::OpenOptions::new().write(true).create_new(true).open(&probe_path) {
            Ok(mut file) => {
                if let Err(err) = file.write_all(b"ok").and_then(|_| file.sync_all()) {
                    let _ = fs::remove_file(&probe_path);
                    return Err(err);
                }
                drop(file);
                let read_back = fs::read(&probe_path);
                let remove_res = fs::remove_file(&probe_path);
                return match (read_back, remove_res) {
                    (Ok(bytes), Ok(())) if bytes == b"ok" => Ok(probe_name),
                    (Ok(_), Ok(())) => Err(std::io::Error::new(
                        std::io::ErrorKind::InvalidData,
                        "probe read-back mismatch",
                    )),
                    (Err(err), _) => Err(err),
                    (_, Err(rm_err)) => Err(rm_err),
                };
            }
            Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => {
                last_err = Some(err);
                continue;
            }
            Err(err) => return Err(err),
        }
    }
    Err(last_err.unwrap_or_else(|| {
        std::io::Error::new(std::io::ErrorKind::AlreadyExists, "probe name collision")
    }))
}

fn check_data_dir(data_dir: Option<&Path>, probe_write: bool) -> DoctorCheck {
    let Some(dir) = data_dir else {
        return DoctorCheck {
            name: "data_dir_rw",
            status: "pass",
            detail: "未指定 --data-dir（跳过目录体检）".to_string(),
            remediation: String::new(),
        };
    };
    let meta = match fs::metadata(dir) {
        Err(err) => {
            let (detail, remediation) = if err.kind() == std::io::ErrorKind::NotFound {
                (
                    format!("目标数据目录不存在或不可访问（{}）", io_kind_detail(&err)),
                    "请先创建并授权目标数据目录（非 root 容器需确保 bandi 用户可写）",
                )
            } else {
                (
                    format!("目标数据目录无法访问（{}）", io_kind_detail(&err)),
                    "检查 --data-dir / BANDI_DATA_DIR 路径拼写与目录访问权限",
                )
            };
            return DoctorCheck {
                name: "data_dir_rw",
                status: "fail",
                detail,
                remediation: remediation.to_string(),
            };
        }
        Ok(m) if !m.is_dir() => {
            return DoctorCheck {
                name: "data_dir_rw",
                status: "fail",
                detail: "目标数据路径不是目录".to_string(),
                remediation: "将 --data-dir / BANDI_DATA_DIR 指向合法目录".to_string(),
            };
        }
        Ok(m) => m,
    };

    if let Err(err) = fs::read_dir(dir) {
        return DoctorCheck {
            name: "data_dir_rw",
            status: "fail",
            detail: format!("数据目录不可读（{}）", io_kind_detail(&err)),
            remediation: "检查目录读取权限并确认当前用户可访问该目录".to_string(),
        };
    }

    if probe_write {
        if let Err(err) = probe_data_dir_write(dir) {
            return DoctorCheck {
                name: "data_dir_rw",
                status: "fail",
                detail: format!(
                    "数据目录不可写（无法完成写入/回读/删除临时探针文件，{}）",
                    io_kind_detail(&err)
                ),
                remediation: "检查目录权限/只读挂载设置与安全软件拦截，确保数据卷具有读写权限"
                    .to_string(),
            };
        }
    }

    let mut leaked: Vec<&str> = Vec::new();
    for &fname in FORBIDDEN_DATA_FILES {
        if dir.join(fname).exists() {
            leaked.push(fname);
        }
    }
    if !leaked.is_empty() {
        return DoctorCheck {
            name: "data_dir_rw",
            status: "warn",
            detail: format!(
                "数据目录{}正常，但根目录存在敏感文件：{}",
                if probe_write { "读写探针" } else { "只读体检" },
                leaked.join(", ")
            ),
            remediation: "将 .env / 私钥移出数据目录并交由 Secret File 或环境变量托管".to_string(),
        };
    }
    if !probe_write && meta.permissions().readonly() {
        return DoctorCheck {
            name: "data_dir_rw",
            status: "warn",
            detail: "数据目录只读体检通过，但目录元数据标记为只读（未执行写探针）".to_string(),
            remediation: "如用于可写运行态请解除只读属性，并可通过 --probe-write 执行写探针复核"
                .to_string(),
        };
    }
    DoctorCheck {
        name: "data_dir_rw",
        status: "pass",
        detail: if probe_write {
            "数据目录存在、读写探针通过且根目录无敏感凭据文件泄露".to_string()
        } else {
            "数据目录存在、只读零写入体检通过且根目录无敏感凭据文件泄露".to_string()
        },
        remediation: String::new(),
    }
}

fn check_storage_env_hygiene() -> DoctorCheck {
    let backend = env::var("BANDI_STORAGE_BACKEND")
        .unwrap_or_else(|_| "file".to_string())
        .trim()
        .to_ascii_lowercase();
    match backend.as_str() {
        "" | "file" => DoctorCheck {
            name: "storage_env_hygiene",
            status: "pass",
            detail: "存储后端为 file（零数据库单机默认模式）".to_string(),
            remediation: String::new(),
        },
        "postgres" => {
            let has_dsn = env::var("BANDI_POSTGRES_DSN")
                .map(|v| !v.trim().is_empty())
                .unwrap_or(false);
            if has_dsn {
                DoctorCheck {
                    name: "storage_env_hygiene",
                    status: "pass",
                    detail: "存储后端为 postgres 且已配置 BANDI_POSTGRES_DSN（已隐藏明文值）".to_string(),
                    remediation: String::new(),
                }
            } else {
                DoctorCheck {
                    name: "storage_env_hygiene",
                    status: "fail",
                    detail: "BANDI_STORAGE_BACKEND=postgres 但未设置 BANDI_POSTGRES_DSN".to_string(),
                    remediation: "注入 BANDI_POSTGRES_DSN 或切回 BANDI_STORAGE_BACKEND=file".to_string(),
                }
            }
        }
        "sqlite_ha" => DoctorCheck {
            name: "storage_env_hygiene",
            status: "pass",
            detail: "存储后端为 sqlite_ha（本地同构 HA 验证模式）".to_string(),
            remediation: String::new(),
        },
        other => DoctorCheck {
            name: "storage_env_hygiene",
            status: "fail",
            detail: format!("未知 BANDI_STORAGE_BACKEND 值：{}", other),
            remediation: "请将 BANDI_STORAGE_BACKEND 设为 file、postgres 或 sqlite_ha".to_string(),
        },
    }
}

pub fn run_doctor(
    data_dir: Option<&Path>,
    ports: &[u16],
    airgap_mode: bool,
    probe_write: bool,
    version: &str,
) -> DoctorReport {
    let checks = vec![
        DoctorCheck {
            name: "binary_self_check",
            status: "pass",
            detail: format!("bandi-edge v{} 原生安全 Rust 就绪（0 外部 crate，forbid unsafe）", version),
            remediation: String::new(),
        },
        check_airgap_proxy(airgap_mode),
        check_ports(ports),
        check_data_dir(data_dir, probe_write),
        check_storage_env_hygiene(),
    ];
    let passed = checks.iter().filter(|c| c.status == "pass").count();
    let warned = checks.iter().filter(|c| c.status == "warn").count();
    let failed = checks.iter().filter(|c| c.status == "fail").count();
    DoctorReport {
        ok: failed == 0,
        airgap_mode,
        probe_write,
        passed,
        warned,
        failed,
        checks,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;

    #[test]
    fn test_doctor_default_readonly_zero_write_and_mtime_preserved() {
        let dir = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_doctor_ro_{}", process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let mtime_before = fs::metadata(&dir).unwrap().modified().ok();
        let report = run_doctor(Some(&dir), &[], false, false, "3.1.0");
        let mtime_after = fs::metadata(&dir).unwrap().modified().ok();
        let leftover = fs::read_dir(&dir).map(|it| it.count()).unwrap_or(0);
        let _ = fs::remove_dir_all(&dir);
        assert!(report.ok);
        assert!(!report.probe_write);
        assert_eq!(mtime_before, mtime_after, "默认只读体检绝不可改变目录 mtime");
        assert_eq!(leftover, 0, "默认只读体检绝不可遗留任何文件");
        assert!(report.checks.iter().any(|c| c.name == "data_dir_rw" && c.status == "pass"));
    }

    #[test]
    fn test_doctor_pass_on_writable_temp_dir_with_probe_write() {
        let dir = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_doctor_test_{}", process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let report = run_doctor(Some(&dir), &[], false, true, "3.1.0");
        let leftover = fs::read_dir(&dir).map(|it| it.count()).unwrap_or(0);
        let _ = fs::remove_dir_all(&dir);
        assert!(report.probe_write);
        assert!(report.checks.iter().any(|c| c.name == "data_dir_rw" && c.status == "pass"));
        assert!(report.checks.iter().any(|c| c.name == "binary_self_check" && c.status == "pass"));
        assert_eq!(leftover, 0, "doctor 写探针文件必须清理干净，不得残留");
    }

    #[test]
    fn test_doctor_fails_on_missing_data_dir() {
        let missing = env::temp_dir().join("bandi_doctor_definitely_missing_dir_987654321");
        let report = run_doctor(Some(&missing), &[18085], false, false, "3.1.0");
        assert!(!report.ok);
        let dd = report
            .checks
            .iter()
            .find(|c| c.name == "data_dir_rw")
            .expect("data_dir_rw check missing");
        assert_eq!(dd.status, "fail");
        assert!(
            dd.detail.contains("io::ErrorKind=NotFound"),
            "缺失目录必须暴露具体 io::ErrorKind，实际 detail={}",
            dd.detail
        );
        assert!(report.checks.iter().any(|c| c.name == "ports_availability" && c.status == "warn"));
    }

    #[test]
    fn test_doctor_fails_when_data_dir_is_a_file() {
        let dir = env::current_dir()
            .unwrap_or_else(|_| env::temp_dir())
            .join("target")
            .join(format!("bandi_doctor_not_dir_{}", process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let file_path = dir.join("not-a-dir.txt");
        fs::write(&file_path, b"x").unwrap();
        let report = run_doctor(Some(&file_path), &[], false, false, "3.1.0");
        let _ = fs::remove_dir_all(&dir);
        let dd = report
            .checks
            .iter()
            .find(|c| c.name == "data_dir_rw")
            .expect("data_dir_rw check missing");
        assert_eq!(dd.status, "fail");
        assert!(dd.detail.contains("不是目录"), "实际 detail={}", dd.detail);
    }
}
