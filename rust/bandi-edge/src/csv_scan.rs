//! High-speed streaming RFC 4180 CSV preflight scanner with SHA-256, null stats,
//! primary-key duplicate detection, PII counters (zero raw PII echoed), and honest `sampled_only`.

use std::collections::{BTreeMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::Path;

use crate::json_util::{json_bool, json_str, json_u64, JsonValue};
use crate::pii_scan::{hash_file_streaming, scan_line_kinds};

const DEFAULT_MAX_ROWS: usize = 50_000;
const MAX_TRACKED_KEYS: usize = 100_000;

fn parse_csv_row(line: &str) -> Vec<String> {
    let mut fields = Vec::new();
    let mut cur = String::new();
    let mut in_quotes = false;
    let chars: Vec<char> = line.chars().collect();
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        if in_quotes {
            if ch == '"' {
                if i + 1 < chars.len() && chars[i + 1] == '"' {
                    cur.push('"');
                    i += 2;
                    continue;
                }
                in_quotes = false;
            } else {
                cur.push(ch);
            }
        } else if ch == '"' && cur.is_empty() {
            in_quotes = true;
        } else if ch == ',' {
            fields.push(std::mem::take(&mut cur));
        } else {
            cur.push(ch);
        }
        i += 1;
    }
    fields.push(cur);
    fields
}

pub fn run_scan_csv_command(path: &Path, max_rows: Option<usize>) -> Result<JsonValue, String> {
    if !path.is_file() {
        return Err("CSV 文件不存在".to_string());
    }
    let limit = max_rows.unwrap_or(DEFAULT_MAX_ROWS).clamp(1, 500_000);
    let (file_sha256, file_bytes) = hash_file_streaming(path)?;

    let file = File::open(path).map_err(|e| format!("无法打开 CSV：{}", e))?;
    let reader = BufReader::new(file);
    let mut lines_iter = reader.lines();

    let header_line = match lines_iter.next() {
        Some(Ok(l)) => l.trim_start_matches('\u{feff}').to_string(),
        Some(Err(e)) => return Err(format!("读取 CSV 表头失败：{}", e)),
        None => return Err("CSV 文件为空".to_string()),
    };
    let headers: Vec<String> = parse_csv_row(&header_line)
        .into_iter()
        .map(|s| s.trim().to_string())
        .collect();
    let col_count = headers.len();
    if col_count == 0 {
        return Err("CSV 缺少表头列".to_string());
    }

    let mut null_counts: Vec<u64> = vec![0; col_count];
    let mut rows_scanned: usize = 0;
    let mut malformed_rows: u64 = 0;
    let mut duplicate_first_col: u64 = 0;
    let mut seen_keys: HashSet<String> = HashSet::new();
    let mut pii_counts: BTreeMap<String, u64> = BTreeMap::new();
    let mut sampled_only = false;

    for line_res in lines_iter {
        let line = match line_res {
            Ok(l) => l,
            Err(_) => {
                malformed_rows += 1;
                continue;
            }
        };
        if line.trim().is_empty() {
            continue;
        }
        if rows_scanned >= limit {
            sampled_only = true;
            break;
        }
        rows_scanned += 1;

        for kind in scan_line_kinds(&line) {
            *pii_counts.entry(kind.to_string()).or_insert(0) += 1;
        }

        let cols = parse_csv_row(&line);
        if cols.len() != col_count {
            malformed_rows += 1;
        }
        for idx in 0..col_count {
            let val = cols.get(idx).map(|s| s.trim()).unwrap_or("");
            if val.is_empty()
                || val.eq_ignore_ascii_case("null")
                || val.eq_ignore_ascii_case("na")
                || val.eq_ignore_ascii_case("n/a")
            {
                null_counts[idx] += 1;
            }
        }
        if let Some(first_val) = cols.first().map(|s| s.trim()) {
            if !first_val.is_empty() && seen_keys.len() < MAX_TRACKED_KEYS {
                if !seen_keys.insert(first_val.to_string()) {
                    duplicate_first_col += 1;
                }
            }
        }
    }

    let mut null_map = BTreeMap::new();
    for (idx, h) in headers.iter().enumerate() {
        let safe_col = if h.is_empty() {
            format!("col_{}", idx)
        } else {
            h.clone()
        };
        null_map.insert(safe_col, json_u64(null_counts[idx]));
    }
    let pii_obj = pii_counts
        .into_iter()
        .map(|(k, v)| (k, json_u64(v)))
        .collect::<BTreeMap<_, _>>();

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge"));
    out.insert("bytes".to_string(), json_u64(file_bytes));
    out.insert("sha256".to_string(), json_str(file_sha256));
    out.insert("column_count".to_string(), json_u64(col_count as u64));
    out.insert(
        "columns".to_string(),
        JsonValue::Array(headers.into_iter().map(json_str).collect()),
    );
    out.insert("rows_scanned".to_string(), json_u64(rows_scanned as u64));
    out.insert("max_rows".to_string(), json_u64(limit as u64));
    out.insert("sampled_only".to_string(), json_bool(sampled_only));
    out.insert("malformed_rows".to_string(), json_u64(malformed_rows));
    out.insert(
        "duplicate_first_col_count".to_string(),
        json_u64(duplicate_first_col),
    );
    out.insert("null_counts".to_string(), JsonValue::Object(null_map));
    out.insert("pii_counts_by_kind".to_string(), JsonValue::Object(pii_obj));
    Ok(JsonValue::Object(out))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_quoted_csv_fields() {
        let row = parse_csv_row("id,\"a,b\",\"c\"\"d\",");
        assert_eq!(row, vec!["id", "a,b", "c\"d", ""]);
    }
}
