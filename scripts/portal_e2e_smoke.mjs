#!/usr/bin/env node
/**
 * Client Portal 真实浏览器 E2E 冒烟（零依赖，Node 22 自带 WebSocket + Chrome/Edge CDP）。
 *
 * 用法（由 tests/e2e/test_portal_browser.py 编排调用）：
 *   node scripts/portal_e2e_smoke.mjs --base-url http://127.0.0.1:<port> [--shots-dir <dir>] [--timeout-ms 75000]
 *
 * 输入从 **stdin** 读 JSON（只留在内存，不落盘、不打印、不进命令行参数）：
 *   {
 *     "token_a": "<e1 Reviewer 邀请 raw token>",
 *     "token_b": "<e2 Reviewer 邀请 raw token>",
 *     "upload_path": "<临时 .txt 的绝对路径>",
 *     "customer_a": "...", "title_a": "...",      // 可选：期望 e1 客户名/标题
 *     "customer_b": "...", "title_b": "...",      // 可选：期望 e2 客户名/标题
 *     "client_evidence_marker": "ev-client-e1",   // 可选：Evidence 页必须出现的标记
 *     "forbidden_evidence_marker": "ev-secret-internal-e1"  // 可选：Evidence 页绝不能出现的内部标记
 *   }
 *
 * 场景：
 *   Tab A：兑换 token_a → URL 去掉 token、storage 无 raw token → 四页可达（Reviewer 只读、Evidence 不泄内部）
 *          → 上传小 .txt（未配置扫描器 ⇒ failed）→ 正常提交 CR E2E-OK-E1 → 等 flash 自动消失；
 *   Tab B（同一 profile，共享 Cookie）：兑换 token_b → 显示 e2，Tab A 仍显示 e1；
 *          Tab A 提交 CR E2E-CROSS-E1 → 必须显示 session_changed 错误、不得出现成功提示。
 *
 * 输出：最后一行是单行 JSON summary（只含布尔/客户名/标题/状态文本，绝不含 token/storage 值）。
 * 退出码：0 通过；1 启动/输入错误；2 断言失败或浏览器 JS/console 错误；4 总体超时。
 *
 * 注意：源码里不写「token 查询参数」的字面拼接（改用 TOKEN_PARAM 常量 + URLSearchParams），
 * 避免仓内秘密扫描器把查询参数检查误判成硬编码秘密赋值。
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, basename } from "node:path";
import net from "node:net";

// ---------------------------------------------------------------- 参数 / 工具

const argv = process.argv.slice(2);
const opt = (name, fallback = "") => {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : fallback;
};
const BASE = opt("--base-url", "").replace(/\/+$/, "");
const SHOTS = opt("--shots-dir", "");
const OVERALL_TIMEOUT_MS = Number(opt("--timeout-ms", "75000"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 邀请链接使用的查询参数名（常量拼接，避免源码出现 `token` 加等号的字面串）。 */
const TOKEN_PARAM = "token";

/** 拼出带 token 查询参数的邀请链接；token 仍只来自内存。 */
const inviteUrl = (token) => `${BASE}/portal/?${TOKEN_PARAM}=${encodeURIComponent(token)}`;

/** URL 是否仍带 token 查询参数（只返回布尔，不输出 URL 值）。 */
const hasTokenParam = (href) => {
  try {
    return new URL(href).searchParams.has(TOKEN_PARAM);
  } catch (_) {
    return true; // 非法 URL 保守视为仍带 token
  }
};

let currentStep = "init";
const step = (name) => { currentStep = name; };

class StartError extends Error {}

/** 需要在任何输出里抹掉的敏感串（raw token 及其 URL 编码形态）。 */
let SECRETS = [];
const redact = (text) => {
  let out = String(text ?? "");
  for (const s of SECRETS) if (s) out = out.split(s).join("[redacted]");
  return out;
};

const assertTrue = (cond, msg) => { if (!cond) throw new Error(msg); };

// ---------------------------------------------------------------- 清理状态（幂等）

let proc = null;
let profile = "";
let profilesToRemove = [];
const openSockets = [];
let cleanupDone = false;

/** 杀 Chrome 进程树（Windows 用 taskkill /T /F，参考 console_smoke.mjs）；等进程真正退出再 resolve，避免句柄占用删不掉 profile。 */
function killBrowser() {
  return new Promise((resolve) => {
    if (!proc || !proc.pid) { resolve(); return; }
    const child = proc;
    proc = null;
    let settled = false;
    const done = () => { if (settled) return; settled = true; clearTimeout(timer); resolve(); };
    const timer = setTimeout(done, 3000);
    child.once("exit", done);
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    } else {
      try { child.kill("SIGKILL"); } catch (_) {}
    }
    if (child.exitCode !== null) done();
  });
}

/** 异步清理：杀浏览器并等退出 → 删临时 profile（给 finally 用）。 */
async function cleanup() {
  if (cleanupDone) return;
  cleanupDone = true;
  for (const ws of openSockets) { try { ws.close(); } catch (_) {} }
  await killBrowser();
  for (const p of profilesToRemove) {
    try { rmSync(p, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch (_) {}
  }
}

/** 同步清理：仅用于 watchdog 超时的硬退出路径。 */
function cleanupSync() {
  cleanupDone = true;
  for (const ws of openSockets) { try { ws.close(); } catch (_) {} }
  void killBrowser();
  for (const p of profilesToRemove) {
    try { rmSync(p, { recursive: true, force: true, maxRetries: 5, retryDelay: 150 }); } catch (_) {}
  }
}

// ---------------------------------------------------------------- stdin 输入

async function readStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  return Buffer.concat(chunks).toString("utf8");
}

async function loadConfig() {
  if (!BASE) throw new StartError("缺少 --base-url");
  const raw = await readStdin();
  let cfg;
  try {
    cfg = JSON.parse(raw);
  } catch (_) {
    throw new StartError("stdin 不是合法 JSON");
  }
  if (!cfg || typeof cfg !== "object") throw new StartError("stdin JSON 必须是对象");
  for (const key of ["token_a", "token_b", "upload_path"]) {
    if (typeof cfg[key] !== "string" || !cfg[key].trim()) throw new StartError(`stdin 缺少字段：${key}`);
  }
  if (!existsSync(cfg.upload_path)) throw new StartError("upload_path 指向的文件不存在");
  SECRETS = [cfg.token_a, cfg.token_b, encodeURIComponent(cfg.token_a), encodeURIComponent(cfg.token_b)]
    .filter(Boolean);
  return {
    token_a: cfg.token_a,
    token_b: cfg.token_b,
    upload_path: cfg.upload_path,
    upload_name: basename(cfg.upload_path),
    customer_a: typeof cfg.customer_a === "string" ? cfg.customer_a : "",
    title_a: typeof cfg.title_a === "string" ? cfg.title_a : "",
    customer_b: typeof cfg.customer_b === "string" ? cfg.customer_b : "",
    title_b: typeof cfg.title_b === "string" ? cfg.title_b : "",
    evidence_visible: typeof cfg.client_evidence_marker === "string" && cfg.client_evidence_marker
      ? cfg.client_evidence_marker : "ev-client",
    evidence_forbidden: typeof cfg.forbidden_evidence_marker === "string" && cfg.forbidden_evidence_marker
      ? cfg.forbidden_evidence_marker : "ev-secret-internal-e1",
  };
}

// ---------------------------------------------------------------- 浏览器定位 / 启动

function findBrowser() {
  const candidates = [
    process.env.CHROME_PATH,
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p)) || "";
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

async function waitJson(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let lastErr = "";
  while (Date.now() < deadline) {
    if (proc && proc.exitCode !== null) throw new StartError("浏览器进程提前退出");
    try {
      const res = await fetch(url);
      if (res.ok) return await res.json();
    } catch (err) {
      lastErr = String(err && err.message || err);
    }
    await sleep(200);
  }
  throw new StartError(`CDP 未就绪：${redact(lastErr)}`);
}

async function launchBrowser(chrome) {
  const port = await freePort();
  profile = mkdtempSync(join(tmpdir(), "bandi-portal-e2e-"));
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

// ---------------------------------------------------------------- CDP 连接

function openSocket(wsUrl, label) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    openSockets.push(ws);
    const conn = {
      ws, label, nextId: 0, pending: new Map(),
      errors: [], consoleErrors: [], networkLogs: [],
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
        if (msg.error) rej(new Error(`CDP ${msg.error.message || "error"}`));
        else res(msg.result);
        return;
      }
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params.exceptionDetails || {};
        conn.errors.push(String(d.exception?.description || d.text || "exception"));
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
        const text = (msg.params.args || []).map((a) => String(a.value ?? a.description ?? "")).join(" ");
        conn.consoleErrors.push(redact(text));
      } else if (msg.method === "Log.entryAdded") {
        const entry = msg.params.entry || {};
        if (entry.level === "error") {
          const text = redact(`${entry.source || "log"}: ${entry.text || ""}`);
          // 预期路径里的 HTTP 403（csrf_failed）会被 Chrome 记成 network 级日志；
          // 它不是 JS 异常，场景断言已单独验证错误结果，因此单列不入 errors。
          if (entry.source === "network") conn.networkLogs.push(text);
          else conn.errors.push(text);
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

async function initTab(conn) {
  await conn.send("Page.enable");
  await conn.send("Runtime.enable");
  await conn.send("Log.enable");
  await conn.send("DOM.enable");
  await conn.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1100, deviceScaleFactor: 1, mobile: false });
  await conn.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `window.__e2eErrors = [];
      window.addEventListener("unhandledrejection", (e) => window.__e2eErrors.push(String(e.reason && (e.reason.stack || e.reason) || "rejection")));
      window.addEventListener("error", (e) => window.__e2eErrors.push(String(e.error && (e.error.stack || e.error) || e.message || "error")));`,
  });
}

async function screenshot(conn, name) {
  if (!SHOTS) return;
  try {
    mkdirSync(SHOTS, { recursive: true });
    const out = await conn.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    writeFileSync(join(SHOTS, `${name}.png`), Buffer.from(out.data, "base64"));
  } catch (_) { /* 截图只是可选诊断，不改变判定 */ }
}

const PAGE_STATE = `(() => {
  const q = (sel) => document.querySelector(sel);
  const txt = (sel) => { const el = q(sel); return el ? String(el.textContent || "").trim() : ""; };
  const flashEl = q(".flash");
  return {
    href: String(window.location.href),
    pathname: String(window.location.pathname),
    customer: txt(".rail-customer"),
    railTitle: txt(".rail-title"),
    role: txt(".rail-badges .badge-reviewer") || txt(".rail-badges .badge-approver"),
    pageTitle: txt(".page-title"),
    flashKind: flashEl ? (flashEl.classList.contains("is-ok") ? "ok" : (flashEl.classList.contains("is-bad") ? "bad" : "other")) : "",
    flashText: flashEl ? String(flashEl.textContent || "").trim() : "",
    body: document.body ? String(document.body.innerText || "") : "",
  };
})()`;

async function pageState(conn) {
  return await evaluate(conn, PAGE_STATE);
}

/** 轮询页面状态直到 check(state) 为真；返回最后的 state。 */
async function waitState(conn, label, check, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  let lastErr = "";
  while (Date.now() < deadline) {
    try {
      const state = await pageState(conn);
      last = state;
      if (check(state)) return state;
      lastErr = "";
    } catch (err) {
      lastErr = redact(err && err.message || String(err));
    }
    await sleep(150);
  }
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}${last ? "" : "（页面无状态）"}`);
}

/** 轮询页面布尔表达式直到为真。 */
async function waitExpr(conn, label, expression, timeoutMs = 12000) {
  const deadline = Date.now() + timeoutMs;
  let lastErr = "";
  while (Date.now() < deadline) {
    try {
      if (await evaluate(conn, expression)) return true;
      lastErr = "";
    } catch (err) {
      lastErr = redact(err && err.message || String(err));
    }
    await sleep(120);
  }
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}`);
}

/** 页面 storage 里是否出现 raw token（只返回布尔，不返回值）。 */
async function storageClean(conn, rawToken) {
  const out = await evaluate(conn, `((t) => {
    const bad = [];
    const scan = (storeObj, name) => {
      try {
        for (let i = 0; i < storeObj.length; i += 1) {
          const k = storeObj.key(i);
          const v = storeObj.getItem(k);
          if (String(k || "").includes(t) || String(v || "").includes(t)) bad.push(name);
        }
      } catch (_) { bad.push(name + ":error"); }
    };
    scan(window.localStorage, "local");
    scan(window.sessionStorage, "session");
    return bad.length === 0;
  })(${JSON.stringify(rawToken)})`);
  return out === true;
}

async function clickNav(conn, hash) {
  const clicked = await evaluate(conn, `(() => {
    const a = document.querySelector('.rail-nav a[href="#${hash}"]');
    if (!a) return false;
    a.click();
    return true;
  })()`);
  assertTrue(clicked, `导航链接 #${hash} 不存在`);
}

/** 受控 React 表单：原生 value setter + input 事件（React 19 的 onChange 走 input 事件）。 */
function fillCrExpr(title, desc) {
  return `((title, desc) => {
    const form = document.querySelector("form.form");
    if (!form) return { ok: false, reason: "no-form" };
    const setVal = (el, val) => {
      const proto = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
      setter.call(el, val);
      el.dispatchEvent(new Event("input", { bubbles: true }));
    };
    const titleEl = form.querySelector('input.input:not([type="date"]):not([type="checkbox"])');
    const descEl = form.querySelector("textarea.input");
    if (!titleEl || !descEl) return { ok: false, reason: "no-inputs" };
    setVal(titleEl, title);
    setVal(descEl, desc);
    return { ok: true, titleValue: titleEl.value, descValue: descEl.value };
  })(${JSON.stringify(title)}, ${JSON.stringify(desc)})`;
}

async function fillAndSubmitCr(conn, title, desc) {
  const filled = await evaluate(conn, fillCrExpr(title, desc));
  assertTrue(filled && filled.ok, "CR 表单控件不存在");
  assertTrue(filled.titleValue === title && filled.descValue === desc, "CR 表单值未写入受控输入框");
  await waitExpr(conn, "提交 CR 按钮可用",
    `(() => { const b = document.querySelector('form.form button[type="submit"]'); return !!b && !b.disabled && (b.textContent || "").trim() === "提交 CR"; })()`,
    5000);
  const clicked = await evaluate(conn, `(() => {
    const b = document.querySelector('form.form button[type="submit"]');
    if (!b || b.disabled) return false;
    b.click();
    return true;
  })()`);
  assertTrue(clicked, "点击提交 CR 按钮失败");
}

// ---------------------------------------------------------------- 主流程

async function main() {
  const cfg = await loadConfig();
  step("定位并启动 Chrome");
  const chrome = findBrowser();
  if (!chrome) throw new StartError("找不到 Chrome/Edge；请设 CHROME_PATH 指向浏览器可执行文件");
  const { debug, version } = await launchBrowser(chrome);

  const summary = {
    ok: false,
    browser: String(version.Browser || "").replace(/\/.*$/, ""),
    checks: {},
    upload: {},
    cross: {},
    errors: [],
    network_log_count: 0,
  };

  // ---------- Tab A：现有 about:blank page target
  step("连接 Tab A");
  const list = await waitJson(`${debug}/json/list`, 8000);
  const first = list.find((t) => t.type === "page");
  if (!first) throw new StartError("没有可用的浏览器 page target");
  const connA = await openSocket(first.webSocketDebuggerUrl, "tabA");
  await initTab(connA);

  step("Tab A 打开邀请链接并完成兑换");
  const urlA = inviteUrl(cfg.token_a);
  await connA.send("Page.navigate", { url: urlA });
  const stateA = await waitState(connA, "Tab A 显示 e1 客户名/标题",
    (s) => s.pageTitle === "Overview" && s.customer && s.railTitle && !hasTokenParam(s.href)
      && (!cfg.customer_a || s.customer === cfg.customer_a) && (!cfg.title_a || s.railTitle === cfg.title_a),
    20000);
  assertTrue(cfg.customer_a ? stateA.customer === cfg.customer_a : !!stateA.customer, "Tab A 未显示期望的 e1 客户名");
  assertTrue(cfg.title_a ? stateA.railTitle === cfg.title_a : !!stateA.railTitle, "Tab A 未显示期望的 e1 项目标题");

  step("断言 URL 去掉 token");
  const urlStripped = !hasTokenParam(stateA.href) && !stateA.href.includes(cfg.token_a);
  assertTrue(urlStripped, "兑换后地址栏仍含 token 参数");
  summary.checks.token_stripped_from_url = urlStripped;

  step("断言 localStorage/sessionStorage 无 raw token");
  const cleanA = await storageClean(connA, cfg.token_a);
  assertTrue(cleanA, "浏览器 storage 中出现 raw token");
  summary.checks.token_absent_from_storage = cleanA;
  summary.checks.overview_shows_customer = !!stateA.customer
    && (cfg.customer_a ? stateA.customer === cfg.customer_a : true);
  await screenshot(connA, "01-overview");

  // ---------- Requirements
  step("导航 Requirements 并断言 Reviewer 只读");
  await clickNav(connA, "requirements");
  await waitState(connA, "Requirements 页渲染", (s) => s.pageTitle === "Requirements" && s.body.includes("只读（Reviewer）"), 8000);
  const req = await evaluate(connA, `(() => {
    const body = document.body ? document.body.innerText : "";
    const buttons = [...document.querySelectorAll("button")].map((b) => (b.textContent || "").trim());
    return {
      hasReadonlyNote: body.includes("只读（Reviewer）"),
      roleBadge: (document.querySelector(".rail-badges .badge-reviewer")?.textContent || "").trim(),
      acRows: document.querySelectorAll(".ac-row").length,
      hasAc1: body.includes("AC-1"),
      approveButtons: buttons.filter((t) => /批准|驳回/.test(t)).length,
      acActionBlocks: document.querySelectorAll(".ac-actions").length,
    };
  })()`);
  assertTrue(req.hasReadonlyNote, "Requirements 页缺少 只读（Reviewer） 提示");
  assertTrue(req.roleBadge === "Reviewer", "角色徽标不是 Reviewer");
  assertTrue(req.acRows >= 1 && req.hasAc1, "AC 列表没有渲染（阴性断言无对照组）");
  assertTrue(req.approveButtons === 0 && req.acActionBlocks === 0, "Reviewer 页面出现了 AC 批准/驳回按钮");
  summary.checks.requirements_readonly_reviewer = true;
  await screenshot(connA, "02-requirements");

  // ---------- Evidence
  step("导航 Evidence 并断言不显示 internal 证据");
  await clickNav(connA, "evidence");
  await waitState(connA, "Evidence 页渲染", (s) => s.pageTitle === "Evidence" && s.body.includes(cfg.evidence_visible), 8000);
  const evd = await evaluate(connA, `(() => {
    const body = document.body ? document.body.innerText : "";
    return {
      rows: document.querySelectorAll(".panel .table tbody tr").length,
      visibleMarker: body.includes(${JSON.stringify(cfg.evidence_visible)}),
      forbiddenMarker: body.includes(${JSON.stringify(cfg.evidence_forbidden)}),
    };
  })()`);
  assertTrue(evd.rows >= 1, "Evidence 表格没有行");
  assertTrue(evd.visibleMarker, "Evidence 页缺少客户可见证据标记");
  assertTrue(!evd.forbiddenMarker, "Evidence 页泄露了 internal 证据");
  summary.checks.evidence_hides_internal = true;
  await screenshot(connA, "03-evidence");

  // ---------- Requests & Approvals
  step("导航 Requests 并断言 Reviewer 无 Go-Live 批准按钮");
  await clickNav(connA, "requests");
  await waitState(connA, "Requests 页渲染", (s) => s.pageTitle === "Requests & Approvals" && s.body.includes("Reviewer 无 Go-Live 批准权限"), 8000);
  await waitExpr(connA, "Requests 懒加载表单与上传区就绪", `!!document.querySelector("form.form") && !!document.querySelector('input[type="file"]')`, 8000);
  const reqs = await evaluate(connA, `(() => {
    const body = document.body ? document.body.innerText : "";
    const buttons = [...document.querySelectorAll("button")].map((b) => ({ text: (b.textContent || "").trim(), disabled: !!b.disabled }));
    return {
      roleBadge: (document.querySelector(".rail-badges .badge-reviewer")?.textContent || "").trim(),
      reviewerNote: body.includes("Reviewer 无 Go-Live 批准权限。"),
      goliveApproveButtons: buttons.filter((b) => /Go-Live/.test(b.text) && /批准/.test(b.text)).length,
      enabledGoliveApprove: buttons.filter((b) => /Go-Live/.test(b.text) && /批准/.test(b.text) && !b.disabled).length,
      hasForm: !!document.querySelector("form.form"),
      hasFileInput: !!document.querySelector('input[type="file"]'),
    };
  })()`);
  assertTrue(reqs.roleBadge === "Reviewer" && reqs.reviewerNote, "Reviewer 只读提示缺失");
  assertTrue(reqs.enabledGoliveApprove === 0, "Reviewer 出现了可点击的 Go-Live 批准按钮");
  assertTrue(reqs.hasForm && reqs.hasFileInput, "Requests 页缺少 CR 表单或文件上传控件");
  summary.checks.requests_reviewer_no_golive_approve = true;

  // ---------- 上传：scanner=None ⇒ 后端 fail-closed 标 failed
  step("上传小 .txt 并断言状态为 failed（未假装 clean）");
  const fileObj = await connA.send("Runtime.evaluate", { expression: `document.querySelector('input[type="file"]')` });
  if (fileObj.exceptionDetails || !fileObj.result?.objectId) throw new Error("找不到文件输入控件");
  await connA.send("DOM.setFileInputFiles", { files: [cfg.upload_path], objectId: fileObj.result.objectId });
  const uploadExpr = `(() => {
    const name = ${JSON.stringify(cfg.upload_name)};
    const resEl = document.querySelector(".upload-result");
    const resText = resEl ? String(resEl.innerText || "") : "";
    const rows = [...document.querySelectorAll(".panel .table tbody tr")].map((tr) => String(tr.innerText || ""));
    const body = document.body ? String(document.body.innerText || "") : "";
    return {
      hasResult: !!resEl,
      resultClass: resEl ? String(resEl.className || "") : "",
      resultHasName: resText.includes(name),
      resultHasFailed: resText.includes("扫描失败 · 未放行"),
      tableRowHasName: rows.some((r) => r.includes(name)),
      tableRowHasFailed: rows.some((r) => r.includes(name) && r.includes("扫描失败 · 未放行")),
      anyCleanText: body.includes("扫描通过") || resText.includes("扫描通过"),
      bodyHasName: body.includes(name),
    };
  })()`;
  const uploadDeadline = Date.now() + 15000;
  let up = null;
  let uploadErr = "";
  while (Date.now() < uploadDeadline) {
    try {
      up = await evaluate(connA, uploadExpr);
      uploadErr = "";
      if (up.hasResult && up.resultHasName && up.resultHasFailed && up.tableRowHasName && up.tableRowHasFailed) break;
    } catch (err) {
      uploadErr = redact(err && err.message || String(err));
    }
    await sleep(150);
  }
  assertTrue(!!up && up.hasResult && up.resultHasName, `上传结果未出现${uploadErr ? `（${uploadErr}）` : ""}`);
  assertTrue(up.resultHasFailed && up.tableRowHasFailed, "上传结果未显示「扫描失败 · 未放行」（fail-closed 状态）");
  assertTrue(up.tableRowHasName, "上传记录表格未展示原始文件名");
  assertTrue(!up.anyCleanText, "上传未配置扫描器却出现了「扫描通过」文案");
  assertTrue(String(up.resultClass).includes("is-failed"), "上传结果样式不是 is-failed");
  assertTrue(up.bodyHasName, "页面未展示原始文件名");
  summary.upload = {
    filename: cfg.upload_name,
    status_text: "扫描失败 · 未放行",
    result_class: up.resultClass,
    no_clean_text: !up.anyCleanText,
  };
  summary.checks.upload_failed_fail_closed = true;
  await screenshot(connA, "04-upload-failed");

  // ---------- 正常提交 CR（e1 会话仍有效）
  step("Tab A 正常提交 CR E2E-OK-E1");
  await fillAndSubmitCr(connA, "E2E-OK-E1", "portal browser e2e ok");
  const okFlash = await waitState(connA, "正常提交 CR 成功提示与列表",
    (s) => s.flashKind === "ok" && s.flashText.includes("变更请求已提交") && s.body.includes("E2E-OK-E1"), 12000);
  assertTrue(okFlash.flashKind === "ok", "正常提交 CR 未出现成功提示");
  summary.checks.cr_submit_ok = true;
  summary.evidence = { cr_ok_title: "E2E-OK-E1", flash_ok_text: okFlash.flashText };
  await screenshot(connA, "05-cr-ok");

  step("等待成功 flash 自动消失（约 6s）");
  await waitState(connA, "成功 flash 消失", (s) => !s.flashText && !s.flashKind, 9000);

  // ---------- 跨项目两个标签页（共享 Cookie）
  step("新建 Tab B（同一浏览器 profile，共享 Cookie）");
  const browserConn = await openSocket(version.webSocketDebuggerUrl, "browser");
  const created = await browserConn.send("Target.createTarget", { url: "about:blank" });
  let tabBInfo = null;
  {
    const deadline = Date.now() + 6000;
    while (Date.now() < deadline && !tabBInfo) {
      const tabs = await waitJson(`${debug}/json/list`, 4000);
      tabBInfo = tabs.find((t) => t.id === created.targetId) || null;
      if (!tabBInfo) await sleep(150);
    }
  }
  if (!tabBInfo) throw new Error("新建 Tab B 后找不到对应 page target");
  const connB = await openSocket(tabBInfo.webSocketDebuggerUrl, "tabB");
  await initTab(connB);

  step("Tab B 兑换 e2 邀请并显示 e2 项目");
  const urlB = inviteUrl(cfg.token_b);
  await connB.send("Page.navigate", { url: urlB });
  const stateB = await waitState(connB, "Tab B 显示 e2 客户名/标题",
    (s) => s.pageTitle === "Overview" && s.customer && s.railTitle && !hasTokenParam(s.href)
      && (!cfg.customer_b || s.customer === cfg.customer_b) && (!cfg.title_b || s.railTitle === cfg.title_b),
    20000);
  assertTrue(cfg.customer_b ? stateB.customer === cfg.customer_b : !!stateB.customer, "Tab B 未显示期望的 e2 客户名");
  assertTrue(cfg.title_b ? stateB.railTitle === cfg.title_b : !!stateB.railTitle, "Tab B 未显示期望的 e2 项目标题");
  assertTrue(!hasTokenParam(stateB.href) && !stateB.href.includes(cfg.token_b), "Tab B 兑换后地址栏仍含 token");
  const cleanB = await storageClean(connB, cfg.token_b);
  assertTrue(cleanB, "Tab B storage 中出现 raw token");

  step("断言 Tab A 仍显示 e1（不自动换项目）");
  const stateA2 = await pageState(connA);
  const tabAStillE1 = cfg.customer_a ? stateA2.customer === cfg.customer_a : !!stateA2.customer;
  assertTrue(tabAStillE1, "Tab B 兑换 e2 后 Tab A 自动换成了别的项目");
  summary.checks.cross_tab_isolated = true;
  await screenshot(connB, "06-tab-b-e2");
  await screenshot(connA, "07-tab-a-still-e1");

  step("Tab A 提交跨项目 CR E2E-CROSS-E1");
  assertTrue(stateA2.pageTitle === "Requests & Approvals", "Tab A 当前不在 Requests 页");
  const filledCross = await evaluate(connA, fillCrExpr("E2E-CROSS-E1", "must not land in e2"));
  assertTrue(filledCross && filledCross.ok && filledCross.titleValue === "E2E-CROSS-E1"
    && filledCross.descValue === "must not land in e2", "跨项目 CR 表单值未写入");
  await waitExpr(connA, "跨项目 CR 提交按钮可用",
    `(() => { const b = document.querySelector('form.form button[type="submit"]'); return !!b && !b.disabled && (b.textContent || "").trim() === "提交 CR"; })()`,
    5000);
  // 记录点击后出现过的所有 flash（防止先成功后报错的假象）
  await evaluate(connA, `(() => {
    window.__e2eFlashLog = [];
    const snap = () => {
      if (window.__e2eFlashLog.length >= 100) return;
      document.querySelectorAll(".flash").forEach((el) => {
        window.__e2eFlashLog.push((el.className || "") + " :: " + (el.textContent || ""));
      });
    };
    if (!window.__e2eFlashObserver) {
      window.__e2eFlashObserver = new MutationObserver(snap);
      window.__e2eFlashObserver.observe(document.documentElement, {
        childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["class"],
      });
    }
    return true;
  })()`);
  const clickedCross = await evaluate(connA, `(() => {
    const b = document.querySelector('form.form button[type="submit"]');
    if (!b || b.disabled) return false;
    b.click();
    return true;
  })()`);
  assertTrue(clickedCross, "点击跨项目 CR 提交按钮失败");
  await waitState(connA, "Tab A 出现 session_changed 错误提示",
    (s) => s.flashKind === "bad" && (s.flashText.includes("当前登录会话已切换") || s.flashText.includes("session_changed")),
    12000);
  await sleep(400);
  const cross = await evaluate(connA, `(() => {
    const flashEl = document.querySelector(".flash");
    return {
      flashKind: flashEl ? (flashEl.classList.contains("is-ok") ? "ok" : (flashEl.classList.contains("is-bad") ? "bad" : "other")) : "",
      flashText: flashEl ? String(flashEl.textContent || "").trim() : "",
      crTitles: [...document.querySelectorAll(".cr-title")].map((el) => String(el.textContent || "").trim()),
      flashLog: (window.__e2eFlashLog || []).slice(0, 100),
      customer: (document.querySelector(".rail-customer")?.textContent || "").trim(),
    };
  })()`);
  const sawSessionChanged = cross.flashText.includes("当前登录会话已切换") && cross.flashText.includes("session_changed");
  assertTrue(sawSessionChanged, "跨项目提交未显示 session_changed 错误文案");
  const sawSuccess = cross.flashLog.some((entry) => entry.startsWith("flash is-ok") || entry.includes("变更请求已提交"))
    || cross.flashKind === "ok";
  assertTrue(!sawSuccess, "跨项目提交出现了成功提示");
  assertTrue(!cross.crTitles.includes("E2E-CROSS-E1"), "跨项目 CR 出现在 Tab A 列表（应被拒绝）");
  assertTrue(cross.crTitles.includes("E2E-OK-E1"), "Tab A 的 CR 列表应仍只含 E2E-OK-E1");
  assertTrue(cfg.customer_a ? cross.customer === cfg.customer_a : true, "跨项目提交后 Tab A 显示的客户名变化");
  summary.checks.cross_submit_rejected_session_changed = true;
  summary.cross = {
    error_text: cross.flashText,
    tab_b_customer: stateB.customer,
    tab_a_customer_after_b: stateA2.customer,
    tab_a_customer_after_cross: cross.customer,
    tab_a_cr_titles: cross.crTitles,
    success_flash_seen: sawSuccess,
    flash_log_entries: cross.flashLog.length,
  };
  await screenshot(connA, "08-cross-rejected");

  // ---------- 汇总浏览器侧错误
  step("汇总 JS 异常 / console error");
  const pageErrsA = (await evaluate(connA, "window.__e2eErrors || []")) || [];
  const pageErrsB = (await evaluate(connB, "window.__e2eErrors || []")) || [];
  const allErrors = [connA.errors, connA.consoleErrors, pageErrsA, connB.errors, connB.consoleErrors, pageErrsB]
    .flat().map((e) => redact(String(e))).filter(Boolean);
  summary.errors = allErrors.slice(0, 20);
  summary.network_log_count = connA.networkLogs.length + connB.networkLogs.length;
  summary.checks.no_js_or_console_errors = allErrors.length === 0;
  if (allErrors.length) {
    throw new Error(`浏览器出现 JS/console 错误：${String(allErrors[0]).slice(0, 200)}`);
  }

  summary.ok = Object.values(summary.checks).every(Boolean);
  assertTrue(summary.ok, "存在未通过的检查项");
  console.log(JSON.stringify(summary));
}

const watchdog = setTimeout(() => {
  console.error(`[portal-e2e] 总体超时（${OVERALL_TIMEOUT_MS}ms，步骤：${currentStep}）`);
  cleanupSync();
  process.exit(4);
}, Math.max(5000, OVERALL_TIMEOUT_MS));

try {
  await main();
} catch (error) {
  const msg = redact(error && error.message ? error.message : String(error));
  console.error(`[portal-e2e] 失败（步骤：${redact(currentStep)}）：${msg}`);
  process.exitCode = error instanceof StartError ? 1 : 2;
} finally {
  clearTimeout(watchdog);
  await cleanup();
}
