#!/usr/bin/env node
/**
 * TASK-117：FDE 管理台 TEMPLATES 面板（Template Catalog 只读）真实浏览器 E2E。
 * 零依赖 CDP（Node 自带 WebSocket + Chrome/Edge），由 tests/e2e/test_fde_templates_browser.py 编排。
 *
 * 用法：node tests/e2e/test_fde_templates_browser.mjs --base-url http://127.0.0.1:<port> [--timeout-ms 90000]
 * stdin JSON：{ "token": "<内部 console token>", "engagement_id": "e-tpl" }
 *
 * 场景：打开 #/<id>/admin → TEMPLATES 面板加载 3 个模板；无写/认证按钮；过滤 level=accelerator；
 * 过滤 eligible_only=1（只剩 2 个 eligible）；查看被阻塞 certified 的详情（JSON + blockers）；
 * URL 无 token；无 JS/console 错误；非预期 network 日志 0。
 * 输出：最后一行单行 JSON summary（只含布尔/计数/文本摘要，绝不含 raw token）。
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import net from "node:net";

const argv = process.argv.slice(2);
const opt = (name, fallback = "") => {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : fallback;
};
const BASE_ARG = opt("--base-url", "").replace(/\/+$/, "");
const OVERALL_TIMEOUT_MS = Number(opt("--timeout-ms", "90000"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const TOKEN_KEY = "bandi.console.token";

let currentStep = "init";
const step = (name) => { currentStep = name; };
class StartError extends Error {}

let SECRETS = [];
const redact = (text) => {
  let out = String(text ?? "");
  for (const s of SECRETS) if (s) out = out.split(s).join("[redacted]");
  return out;
};
const assertTrue = (cond, msg) => { if (!cond) throw new Error(msg); };
const textOf = (v) => (Array.isArray(v) ? v.join(" ") : String(v ?? ""));

let proc = null;
let profile = "";
const profilesToRemove = [];
const openSockets = [];
let cleanupDone = false;

function killBrowser() {
  return new Promise((resolve) => {
    if (!proc || !proc.pid) { resolve(); return; }
    const child = proc;
    proc = null;
    let settled = false;
    const done = () => { if (settled) return; settled = true; clearTimeout(timer); resolve(); };
    const timer = setTimeout(done, 3000);
    child.once("exit", done);
    if (process.platform === "win32") spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    else { try { child.kill("SIGKILL"); } catch (_) {} }
    if (child.exitCode !== null) done();
  });
}

async function cleanup() {
  if (cleanupDone) return;
  cleanupDone = true;
  for (const ws of openSockets) { try { ws.close(); } catch (_) {} }
  await killBrowser();
  for (const p of profilesToRemove) { try { rmSync(p, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch (_) {} }
}

async function readStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  return Buffer.concat(chunks).toString("utf8");
}

async function loadConfig() {
  const raw = await readStdin();
  let cfg;
  try { cfg = JSON.parse(raw); } catch (_) { throw new StartError("stdin 不是合法 JSON"); }
  if (!cfg || typeof cfg !== "object" || Array.isArray(cfg)) throw new StartError("stdin JSON 必须是对象");
  const base = BASE_ARG || (typeof cfg.base_url === "string" ? cfg.base_url.replace(/\/+$/, "") : "");
  if (!base) throw new StartError("缺少 --base-url");
  const token = typeof cfg.token === "string" ? cfg.token : "";
  SECRETS = [token, token ? encodeURIComponent(token) : ""].filter(Boolean);
  if (typeof cfg.engagement_id !== "string" || !cfg.engagement_id.trim()) throw new StartError("stdin 缺少 engagement_id");
  return { base, token, engagement_id: cfg.engagement_id.trim() };
}

function findBrowser() {
  const candidates = [
    process.env.CHROME_PATH,
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p)) || "";
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => { const { port } = srv.address(); srv.close(() => resolve(port)); });
  });
}

async function waitJson(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let lastErr = "";
  while (Date.now() < deadline) {
    if (proc && proc.exitCode !== null) throw new StartError("浏览器进程提前退出");
    try { const res = await fetch(url); if (res.ok) return await res.json(); } catch (err) { lastErr = String((err && err.message) || err); }
    await sleep(200);
  }
  throw new StartError(`CDP 未就绪：${redact(lastErr)}`);
}

async function launchBrowser(chrome) {
  const port = await freePort();
  profile = mkdtempSync(join(tmpdir(), "bandi-fde-tpl-e2e-"));
  profilesToRemove.push(profile);
  const debug = `http://127.0.0.1:${port}`;
  proc = spawn(chrome, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking", "--disable-sync", "--disable-default-apps",
    `--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, "about:blank",
  ], { stdio: "ignore", windowsHide: true });
  const version = await waitJson(`${debug}/json/version`, 15000);
  return { debug, version };
}

function openSocket(wsUrl, label) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    openSockets.push(ws);
    const conn = {
      ws, label, nextId: 0, pending: new Map(),
      errors: [], consoleErrors: [], networkLogs: [], expectedNetworkLogs: [],
    };
    conn.send = (method, params = {}) => new Promise((resolve2, reject2) => {
      const id = ++conn.nextId;
      conn.pending.set(id, { resolve: resolve2, reject: reject2 });
      ws.send(JSON.stringify({ id, method, params }));
    });
    ws.addEventListener("message", (event) => {
      let msg;
      try { msg = JSON.parse(event.data); } catch (_) { return; }
      if (msg.id && conn.pending.has(msg.id)) {
        const { resolve: res, reject: rej } = conn.pending.get(msg.id);
        conn.pending.delete(msg.id);
        if (msg.error) rej(new Error(`CDP ${msg.error.message || "error"}`)); else res(msg.result);
        return;
      }
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params.exceptionDetails || {};
        conn.errors.push(redact(String(d.exception?.description || d.text || "exception")));
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
        const text = (msg.params.args || []).map((a) => String(a.value ?? a.description ?? "")).join(" ");
        conn.consoleErrors.push(redact(text));
      } else if (msg.method === "Log.entryAdded") {
        const entry = msg.params.entry || {};
        if (entry.level === "error") {
          const url = String(entry.url || "");
          const text = redact(`${entry.source || "log"}: ${entry.text || ""}${url ? ` [${url}]` : ""}`);
          if (entry.source === "network") {
            if (url.includes("/favicon.ico")) conn.expectedNetworkLogs.push(text); else conn.networkLogs.push(text);
          } else conn.errors.push(text);
        }
      }
    });
    ws.addEventListener("error", () => reject(new StartError(`WebSocket 连接失败（${label}）`)), { once: true });
    ws.addEventListener("open", () => resolve(conn), { once: true });
  });
}

async function evaluate(conn, expression) {
  const out = await conn.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (out.exceptionDetails) {
    const d = out.exceptionDetails;
    throw new Error(redact(d.exception?.description || d.text || "页面脚本执行失败"));
  }
  return out.result?.value;
}

async function initTab(conn, token) {
  await conn.send("Page.enable");
  await conn.send("Runtime.enable");
  await conn.send("Log.enable");
  await conn.send("DOM.enable");
  await conn.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1100, deviceScaleFactor: 1, mobile: false });
  if (token) {
    await conn.send("Page.addScriptToEvaluateOnNewDocument", {
      source: `try { window.localStorage.setItem(${JSON.stringify(TOKEN_KEY)}, ${JSON.stringify(token)}); } catch (e) {}`,
    });
  }
  await conn.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `window.__e2eErrors = [];
      window.addEventListener("unhandledrejection", (e) => window.__e2eErrors.push(String(e.reason && (e.reason.stack || e.reason) || "rejection")));
      window.addEventListener("error", (e) => window.__e2eErrors.push(String(e.error && (e.error.stack || e.error) || e.message || "error")));`,
  });
}

const TPL_STATE = `(() => {
  const text = (el) => (el ? String(el.textContent || "").trim() : "");
  const collect = (scope, sel) => (scope ? [...scope.querySelectorAll(sel)].map((el) => text(el)) : []);
  const panel = document.querySelector(".panel.admin-tpl");
  const rows = panel ? [...panel.querySelectorAll(".admin-table .admin-row")] : [];
  const detail = panel ? panel.querySelector(".admin-tpl__detail") : null;
  return {
    loading: !!document.querySelector(".loading"),
    fault: text(document.querySelector(".fault")),
    pageTitle: text(document.querySelector(".page-head h1")),
    railActive: text(document.querySelector(".rail__item.is-active b")),
    hasPanel: !!panel,
    hint: panel ? text(panel.querySelector(".admin-hint")) : "",
    err: collect(panel, ".admin-error"),
    note: panel ? text(panel.querySelector(".note")) : "",
    busy: panel ? [...panel.querySelectorAll("button")].some((b) => b.disabled && text(b).includes("读取中")) : false,
    filterValues: panel ? [...panel.querySelectorAll(".admin-tpl__filters select")].map((s) => s.value) : [],
    rows: rows.map((r) => ({
      id: text(r.querySelector("code")),
      title: text(r.querySelector(".admin-row__main b")),
      small: [...r.querySelectorAll(".admin-row__main small")].map((x) => text(x)).join(" | "),
      badge: text(r.querySelector(".admin-tpl__badge")),
      btnText: text(r.querySelector("button")),
      selected: String(r.className || "").includes("is-selected"),
    })),
    buttons: panel ? [...panel.querySelectorAll("button")].map((b) => text(b)) : [],
    detail: detail ? { text: text(detail), json: text(detail.querySelector("pre")), blockers: collect(detail, ".admin-blockers li") } : null,
  };
})()`;

async function waitTpl(conn, label, check, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  let last = null, lastErr = "";
  while (Date.now() < deadline) {
    try {
      const state = await evaluate(conn, TPL_STATE);
      last = state;
      if (check(state)) return state;
      lastErr = "";
    } catch (err) { lastErr = redact((err && err.message) || String(err)); }
    await sleep(120);
  }
  const detail = last ? `（loading=${last.loading} rows=${(last.rows || []).length} err=${JSON.stringify(last.err || [])}）` : "（无状态）";
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}${detail}`);
}

const clickFilter = (conn, labelText, value) => evaluate(conn, `(() => {
  const labels = [...document.querySelectorAll(".panel.admin-tpl .admin-tpl__filters label")];
  const l = labels.find((x) => textIn(x.querySelector("span")) === ${JSON.stringify(labelText)});
  function textIn(el) { return el ? String(el.textContent || "").trim() : ""; }
  if (!l) return "no-label";
  const sel = l.querySelector("select");
  if (!sel) return "no-select";
  const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set;
  setter.call(sel, ${JSON.stringify(value)});
  sel.dispatchEvent(new Event("change", { bubbles: true }));
  return "set";
})()`);

const clickButton = (conn, label) => evaluate(conn, `(() => {
  const panel = document.querySelector(".panel.admin-tpl");
  if (!panel) return "no-panel";
  const b = [...panel.querySelectorAll("button")].find((x) => String(x.textContent || "").trim() === ${JSON.stringify(label)});
  if (!b) return "no-button";
  if (b.disabled) return "disabled";
  b.click();
  return "clicked";
})()`);

const clickRowDetail = (conn, id) => evaluate(conn, `(() => {
  const rows = [...document.querySelectorAll(".panel.admin-tpl .admin-table .admin-row")];
  const row = rows.find((r) => { const c = r.querySelector("code"); return c && String(c.textContent || "").trim() === ${JSON.stringify(id)}; });
  if (!row) return "no-row";
  const b = row.querySelector("button");
  if (!b) return "no-button";
  if (b.disabled) return "disabled";
  b.click();
  return "clicked";
})()`);

async function main() {
  const cfg = await loadConfig();
  step("定位并启动 Chrome");
  const chrome = findBrowser();
  if (!chrome) throw new StartError("找不到 Chrome/Edge；请设 CHROME_PATH");
  const { debug, version } = await launchBrowser(chrome);
  const summary = {
    ok: false, browser: String(version.Browser || "").replace(/\/.*$/, ""), checks: {},
    errors: [], unexpected_network_log_count: 0, unexpected_network_logs: [], expected_network_log_count: 0,
  };
  step("连接页面 target");
  const targets = await waitJson(`${debug}/json/list`, 8000);
  const first = targets.find((t) => t.type === "page");
  if (!first) throw new StartError("没有可用的浏览器 page target");
  const conn = await openSocket(first.webSocketDebuggerUrl, "page");
  await initTab(conn, cfg.token);

  const adminUrl = `${cfg.base}/fde/#/${encodeURIComponent(cfg.engagement_id)}/admin`;
  step("打开管理页并等待 TEMPLATES 面板加载");
  await conn.send("Page.navigate", { url: adminUrl });
  // 先等 3 个模板加载完毕（面板/过滤在同一页）
  let s = await waitTpl(conn, "TEMPLATES 面板加载 3 个模板", (x) => x.pageTitle === "ADMIN" && x.hasPanel && x.rows.length === 3 && !x.busy);
  assertTrue(s.railActive === "管理", `rail 激活项应为「管理」，实际「${s.railActive}」`);
  assertTrue(s.hint.includes("仅内部 Console"), "TEMPLATES 面板缺仅内部 Console 文案");
  assertTrue(s.hint.includes("不等于人工认证 / 对外承诺"), "TEMPLATES 面板缺 eligible 语义说明");
  assertTrue(s.hint.includes("scripts/fde_templates.py save"), "TEMPLATES 面板缺 CLI 保存提示");
  assertTrue(s.err.length === 0, `初始不应有模板错误：${JSON.stringify(s.err)}`);
  const byId = Object.fromEntries(s.rows.map((r) => [r.id, r]));
  assertTrue(byId["tpl-pattern@1.0.0"] && byId["tpl-accelerator@1.1.0"] && byId["tpl-cert-blocked@2.0.0"],
    `模板列表缺行：${JSON.stringify(Object.keys(byId))}`);
  assertTrue(byId["tpl-pattern@1.0.0"].badge.includes("eligible=true"), "pattern 应 eligible=true");
  assertTrue(byId["tpl-cert-blocked@2.0.0"].badge.includes("eligible=false"), "不合格 certified 必须显示 eligible=false");
  assertTrue(byId["tpl-cert-blocked@2.0.0"].small.includes("blocked_reasons"), "阻塞行应展示 blocked_reasons");
  assertTrue(!/已认证|合格/.test(byId["tpl-cert-blocked@2.0.0"].badge), "eligible=false 不得显示为已认证/合格");
  summary.checks.tpl_panel_loads = true;

  step("断言 TEMPLATES 面板无写/认证/升级按钮");
  const bannedButtons = s.buttons.filter((t) => /保存|认证|升级|发布|签发|撤销/i.test(t));
  assertTrue(bannedButtons.length === 0, `出现禁止的写按钮：${JSON.stringify(bannedButtons)}`);
  summary.checks.tpl_no_write_buttons = true;

  step("过滤 level=accelerator");
  assertTrue(await clickFilter(conn, "LEVEL", "accelerator") === "set", "设置 LEVEL 过滤失败");
  assertTrue(await clickButton(conn, "应用过滤") === "clicked", "点击应用过滤失败");
  s = await waitTpl(conn, "LEVEL=accelerator 过滤结果", (x) => !x.busy && x.rows.length === 1 && x.rows[0].id === "tpl-accelerator@1.1.0");
  assertTrue(s.err.length === 0, `过滤后不应有错误：${JSON.stringify(s.err)}`);
  summary.checks.tpl_filter_level = true;

  step("过滤 eligible_only=1（level 重置为全部）");
  assertTrue(await clickFilter(conn, "LEVEL", "") === "set", "重置 LEVEL 失败");
  assertTrue(await clickFilter(conn, "ELIGIBLE_ONLY", "1") === "set", "设置 ELIGIBLE_ONLY 失败");
  assertTrue(await clickButton(conn, "应用过滤") === "clicked", "点击应用过滤失败");
  s = await waitTpl(conn, "eligible_only=1 过滤结果", (x) => !x.busy && x.rows.length === 2 && x.rows.every((r) => r.badge.includes("eligible=true")));
  assertTrue(!s.rows.some((r) => r.id === "tpl-cert-blocked@2.0.0"), "不合格 certified 不应出现在 eligible_only=1 结果中");
  summary.checks.tpl_filter_eligible_only = true;

  step("查看被阻塞 certified 模板详情（先重置过滤）");
  assertTrue(await clickFilter(conn, "ELIGIBLE_ONLY", "0") === "set", "重置 ELIGIBLE_ONLY 失败");
  assertTrue(await clickButton(conn, "应用过滤") === "clicked", "点击应用过滤失败");
  s = await waitTpl(conn, "全部模板恢复", (x) => !x.busy && x.rows.length === 3);
  assertTrue(await clickRowDetail(conn, "tpl-cert-blocked@2.0.0") === "clicked", "点击查看详情失败");
  s = await waitTpl(conn, "模板详情加载", (x) => x.detail !== null && !x.busy && x.detail.json.includes("tpl-cert-blocked"));
  assertTrue(s.err.length === 0, `详情不应有错误：${JSON.stringify(s.err)}`);
  assertTrue(s.detail.blockers.length >= 1, `详情应展示 blockers：${JSON.stringify(s.detail.blockers)}`);
  assertTrue(s.detail.json.includes("\"level\": \"certified_solution\""), "详情 JSON 应含 level=certified_solution");
  assertTrue(s.detail.json.includes("\"template_id\": \"tpl-cert-blocked\""), "详情 JSON 应含 template_id");
  assertTrue(s.detail.text.includes("blocked_reasons"), "详情应展示 blocked_reasons 摘要");
  assertTrue(s.detail.text.includes("limitations"), "详情应展示 limitations 摘要");
  summary.checks.tpl_detail_view = true;

  step("断言 URL 不含 console token");
  const urlClean = await evaluate(conn, `((t) => !String(window.location.href).includes(t))(${JSON.stringify(cfg.token)})`);
  assertTrue(urlClean === true, "URL 中出现 console token（契约违约）");
  summary.checks.token_absent_from_url = true;

  step("汇总 JS 异常 / console error");
  const pageErrs = (await evaluate(conn, "window.__e2eErrors || []")) || [];
  const allErrors = [conn.errors, conn.consoleErrors, pageErrs].flat().map((e) => redact(String(e))).filter(Boolean);
  summary.errors = allErrors.slice(0, 20);
  summary.unexpected_network_log_count = conn.networkLogs.length;
  summary.unexpected_network_logs = conn.networkLogs.slice(0, 5).map((t) => redact(String(t)).slice(0, 200));
  summary.expected_network_log_count = conn.expectedNetworkLogs.length;
  summary.checks.no_js_or_console_errors = allErrors.length === 0;
  if (allErrors.length) throw new Error(`浏览器出现 JS/console 错误：${String(allErrors[0]).slice(0, 200)}`);

  summary.ok = Object.values(summary.checks).every(Boolean);
  assertTrue(summary.ok, "存在未通过的检查项");
  const serialized = JSON.stringify(summary);
  for (const secret of SECRETS) {
    if (secret && serialized.includes(secret)) throw new Error("summary 含敏感值（已隐藏，不输出）");
  }
  console.log(serialized);
}

const watchdog = setTimeout(() => {
  console.error(`[fde-tpl-e2e] 总体超时（${OVERALL_TIMEOUT_MS}ms，步骤：${redact(currentStep)}）`);
  cleanupDone = true;
  for (const ws of openSockets) { try { ws.close(); } catch (_) {} }
  void killBrowser();
  for (const p of profilesToRemove) { try { rmSync(p, { recursive: true, force: true, maxRetries: 5, retryDelay: 150 }); } catch (_) {} }
  process.exit(4);
}, Math.max(5000, OVERALL_TIMEOUT_MS));

try {
  await main();
} catch (error) {
  const msg = redact(error && error.message ? error.message : String(error));
  console.error(`[fde-tpl-e2e] 失败（步骤：${redact(currentStep)}）：${msg}`);
  process.exitCode = error instanceof StartError ? 1 : 2;
} finally {
  clearTimeout(watchdog);
  await cleanup();
}
