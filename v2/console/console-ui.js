/* 纯 UI 辅助：无网络、无全局状态。由 console.js 以 ES module 引入。 */

function $(id) { return document.getElementById(id); }

function esc(value) {
  if (value === null || value === undefined) { return ""; }
  return String(value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function shortTime(ts) {
  if (!ts) { return "—"; }
  const text = String(ts).replace("T", " ");
  const m = text.match(/(\d{2}-\d{2})[ ]?(\d{2}:\d{2})/);
  return m ? (m[1] + " " + m[2]) : text.slice(0, 16);
}

function num(value) {
  if (typeof value !== "number" || !isFinite(value)) { return "—"; }
  return value.toLocaleString("zh-CN");
}

function bytes(size) {
  if (typeof size !== "number" || !isFinite(size)) { return "—"; }
  if (size < 1024) { return size + " B"; }
  if (size < 1024 * 1024) { return (size / 1024).toFixed(1) + " KB"; }
  return (size / 1024 / 1024).toFixed(1) + " MB";
}

function badge(state, label) {
  const key = state || "idle";
  return '<span class="badge" data-s="' + esc(key) + '">' + esc(label) + "</span>";
}

function drawerSkeleton() {
  return '<div class="drawer__skeleton" style="width:72%"></div>'
    + '<div class="drawer__skeleton" style="width:92%"></div>'
    + '<div class="drawer__skeleton" style="width:56%"></div>';
}

function kv(rows) {
  return '<div class="drawer__kv">' + rows.map(function (row) {
    return "<b>" + esc(row[0]) + "</b><span>" + esc(row[1] == null ? "—" : row[1]) + "</span>";
  }).join("") + "</div>";
}

function fmtAuditPayload(payload) {
  if (!payload || typeof payload !== "object") { return ""; }
  return Object.keys(payload).map(function (key) {
    const value = payload[key];
    const text = (value && typeof value === "object") ? JSON.stringify(value) : String(value);
    return key + "=" + text;
  }).join(" · ").slice(0, 220);
}

function fmtBudget(budget) {
  if (!budget || typeof budget !== "object") { return "—"; }
  const steps = (budget.used_steps == null ? "?" : budget.used_steps) + "/" + (budget.max_steps == null ? "?" : budget.max_steps);
  const tokens = (budget.used_tokens == null ? "?" : budget.used_tokens) + "/" + (budget.max_tokens == null ? "?" : budget.max_tokens);
  const cost = (budget.used_cost_usd == null ? "?" : budget.used_cost_usd) + "/" + (budget.max_cost_usd == null ? "?" : budget.max_cost_usd) + " " + (budget.currency || "");
  return "steps " + steps + " · tokens " + tokens + " · cost " + cost;
}

function firstRunTime(run, auditEntries) {
  if (run.created_at) { return run.created_at; }
  const first = (auditEntries || []).find(function (e) { return e && e.ts_ms; });
  return first ? new Date(first.ts_ms).toISOString() : "";
}

export { $, esc, shortTime, num, bytes, badge, drawerSkeleton, kv, fmtAuditPayload, fmtBudget, firstRunTime };
