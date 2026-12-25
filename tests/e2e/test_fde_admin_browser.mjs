#!/usr/bin/env node
/**
 * TASK-114：FDE 重型管理台（Release 预览/发布、客户邀请、证据可见性）真实浏览器 E2E。
 * 零依赖 CDP（Node 22 自带 WebSocket + Chrome/Edge），由 tests/e2e/test_fde_admin_browser.py 编排。
 *
 * 用法：
 *   node tests/e2e/test_fde_admin_browser.mjs --base-url http://127.0.0.1:<port> [--timeout-ms 90000]
 *
 * 输入从 stdin 读 JSON（只在内存 / 浏览器 localStorage，不落盘、不打印、不进命令行参数）：
 *   { "token": "<内部 console token>", "engagement_id": "e-admin",
 *     "email": "client-admin@example.com", "name": "客户管理",
 *     "expect_base": "http://127.0.0.1:18087" }
 *
 * 场景（真实构建页面 fde-ui/dist + 真 ConsoleApp）：
 *   1) 打开 #/<id>/admin：页面标题 ADMIN、rail 激活「管理」、三块面板（RELEASE/INVITATIONS/EVIDENCE VISIBILITY）；
 *      初始预览：尚未发布、有变化、发布按钮可用、无 blocker、提示「预览只读」；
 *      证据行：ev-client=client、ev-int=internal、ev-dead 已失效且按钮禁用；提示「需到 Release 显式发布」。
 *   2) 把 ev-int 设为 client：成功提示；候选 sha 变化；已发布仍是「尚未发布」（不自动发布）。
 *   3) 点击「发布到客户 Portal」+ confirm：成功提示「已发布：sha=」；预览显示已发布 sha、变化=否。
 *   4) 发布后把 ev-client 设为 internal：提示「需到 Release 显式发布」；候选变化=是，但已发布 sha 不变（不自动发布）。
 *   5) 再次显式发布：已发布 sha 变化、变化=否。
 *   6) 签发邀请（client_approver + business）：一次性链接出现在只读 textarea（前缀 expect_base/portal/?token=）；
 *      提示「只显示一次」「不要写入仓库/日志/聊天」；链接 / raw token 不落 localStorage/sessionStorage/cookie/URL/console，
 *      且未触发任何含该 token 的 storage 写入；列表出现该 email「未使用」行。
 *   7) 点「刷新列表」→ 一次性链接消失（只在内存显示一次）；刷新页面（reload）后仍不出现。
 *   8) 点「撤销」+ confirm → 该行变「已撤销」，撤销按钮禁用。
 *   9) URL 不含 console token / raw invite token；无 JS exception / unhandled rejection / console error；
 *      非预期 network 日志 0（/favicon.ico 404 记 expected）。
 *
 * 输出：最后一行单行 JSON summary（只含布尔/计数/sha256（raw token 的摘要）/文本摘要，绝不含 raw token / console token）。
 * 退出码：0 通过；1 启动/输入错误；2 断言失败或浏览器 JS/console 错误；4 总体超时。
 */
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import net from "node:net";

// ---------------------------------------------------------------- 参数 / 工具

const argv = process.argv.slice(2);
const opt = (name, fallback = "") => {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : fallback;
};
const BASE_ARG = opt("--base-url", "").replace(/\/+$/, "");
const OVERALL_TIMEOUT_MS = Number(opt("--timeout-ms", "90000"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 与 fde-ui/src/api.ts 共用的内部 token 存储键（TASK-083：不新建 key、不打印 token）。 */
const TOKEN_KEY = "bandi.console.token";

let currentStep = "init";
const step = (name) => { currentStep = name; };

class StartError extends Error {}

/** 需要在任何输出里抹掉的敏感串（console token、raw invite token 及其 URL 编码形态）。 */
let SECRETS = [];
const redact = (text) => {
  let out = String(text ?? "");
  for (const s of SECRETS) if (s) out = out.split(s).join("[redacted]");
  return out;
};

const assertTrue = (cond, msg) => { if (!cond) throw new Error(msg); };
const textOf = (v) => Array.isArray(v) ? v.join(" ") : String(v ?? "");

// ---------------------------------------------------------------- 清理状态（幂等）

let proc = null;
let profile = "";
const profilesToRemove = [];
const openSockets = [];
let cleanupDone = false;

/** 杀 Chrome 进程树（Windows 用 taskkill /T /F）；等进程真正退出再 resolve。 */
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

/** 异步清理：杀浏览器并等退出 → 删临时 profile。 */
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
  const raw = await readStdin();
  let cfg;
  try {
    cfg = JSON.parse(raw);
  } catch (_) {
    throw new StartError("stdin 不是合法 JSON");
  }
  if (!cfg || typeof cfg !== "object" || Array.isArray(cfg)) throw new StartError("stdin JSON 必须是对象");
  const base = BASE_ARG || (typeof cfg.base_url === "string" ? cfg.base_url.replace(/\/+$/, "") : "");
  if (!base) throw new StartError("缺少 --base-url（或 stdin base_url）");
  const token = typeof cfg.token === "string" ? cfg.token : "";
  SECRETS = [token, token ? encodeURIComponent(token) : ""].filter(Boolean);
  const out = { base, token };
  for (const key of ["engagement_id", "email", "name", "expect_base"]) {
    if (typeof cfg[key] !== "string" || !cfg[key].trim()) throw new StartError(`stdin 缺少字段：${key}`);
    out[key] = cfg[key].trim();
  }
  return out;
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
      lastErr = String((err && err.message) || err);
    }
    await sleep(200);
  }
  throw new StartError(`CDP 未就绪：${redact(lastErr)}`);
}

async function launchBrowser(chrome) {
  const port = await freePort();
  profile = mkdtempSync(join(tmpdir(), "bandi-fde-admin-e2e-"));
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
      errors: [], consoleErrors: [], networkLogs: [], expectedNetworkLogs: [],
      dialogs: [], acceptConfirm: false,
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
      if (msg.method === "Page.javascriptDialogOpening") {
        const type = String(msg.params.type || "");
        // 管理页只有 window.confirm 需要接受；其它（如 401 window.prompt）一律取消避免卡死。
        const accept = type === "confirm" && conn.acceptConfirm === true;
        conn.dialogs.push({ type, accept, message: redact(String(msg.params.message || "")).slice(0, 120) });
        conn.send("Page.handleJavaScriptDialog", { accept }).catch(() => {});
      } else if (msg.method === "Runtime.exceptionThrown") {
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
            if (url.includes("/favicon.ico")) conn.expectedNetworkLogs.push(text);
            else conn.networkLogs.push(text);
          } else {
            conn.errors.push(text);
          }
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
    // 页面加载前写入内部 token（只进浏览器 localStorage，不落盘、不打印）。
    await conn.send("Page.addScriptToEvaluateOnNewDocument", {
      source: `try { window.localStorage.setItem(${JSON.stringify(TOKEN_KEY)}, ${JSON.stringify(token)}); } catch (e) {}`,
    });
  }
  await conn.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `window.__e2eErrors = [];
      window.__e2eStorageWrites = [];
      window.addEventListener("unhandledrejection", (e) => window.__e2eErrors.push(String(e.reason && (e.reason.stack || e.reason) || "rejection")));
      window.addEventListener("error", (e) => window.__e2eErrors.push(String(e.error && (e.error.stack || e.error) || e.message || "error")));
      try {
        const __origSet = Storage.prototype.setItem;
        Storage.prototype.setItem = function (k, v) {
          try { window.__e2eStorageWrites.push(String(k) + "=" + String(v)); } catch (e) {}
          return __origSet.apply(this, arguments);
        };
      } catch (e) {}`,
  });
}

// ---------------------------------------------------------------- 页面状态读取

const ADMIN_STATE = `(() => {
  const text = (el) => (el ? String(el.textContent || "").trim() : "");
  const collect = (scope, sel) => (scope ? [...scope.querySelectorAll(sel)].map((el) => text(el)) : []);
  const panels = [...document.querySelectorAll("section.panel")];
  const panel = (t) => panels.find((p) => text(p.querySelector("h2")) === t) || null;
  const rel = panel("RELEASE");
  const inv = panel("INVITATIONS");
  const evp = panel("EVIDENCE VISIBILITY");
  const kv = {};
  if (rel) {
    for (const li of rel.querySelectorAll(".packet-list li")) {
      kv[text(li.querySelector("span"))] = text(li.querySelector("b"));
    }
  }
  const onceBox = inv ? inv.querySelector(".admin-once") : null;
  const ta = onceBox ? onceBox.querySelector("textarea") : null;
  const pubBtn = rel ? rel.querySelector(".admin-actions button") : null;
  const railActive = document.querySelector(".rail__item.is-active b");
  return {
    loading: !!document.querySelector(".loading"),
    fault: text(document.querySelector(".fault")),
    hasAdminGrid: !!document.querySelector(".admin-grid"),
    pageTitle: text(document.querySelector(".page-head h1")),
    pageSub: text(document.querySelector(".page-head p")),
    railActive: text(railActive),
    engMeta: text(document.querySelector(".eng-head__meta")),
    railFoot: text(document.querySelector(".rail__foot")),
    tabs: [...document.querySelectorAll(".eng-head__tabs button")].map((b) => text(b)),
    panels: panels.map((p) => text(p.querySelector("h2"))),
    hint: rel ? text(rel.querySelector(".admin-hint")) : "",
    release: {
      kv,
      ok: collect(rel, ".admin-ok"),
      err: collect(rel, ".admin-error"),
      blockers: collect(rel, ".admin-blockers li"),
      publishDisabled: pubBtn ? !!pubBtn.disabled : null,
      publishText: pubBtn ? text(pubBtn) : "",
    },
    invites: {
      ok: collect(inv, ".admin-ok"),
      err: collect(inv, ".admin-error"),
      once: onceBox ? {
        url: ta ? String(ta.value || "") : "",
        readOnly: ta ? !!ta.readOnly : false,
        text: text(onceBox),
      } : null,
      rows: inv ? [...inv.querySelectorAll(".admin-row")].map((r) => {
        const b = r.querySelector("button");
        return {
          email: text(r.querySelector(".admin-row__main b")),
          main: text(r.querySelector(".admin-row__main")),
          id: text(r.querySelector("code")),
          state: text(r.querySelector(".admin-row__main small")),
          revokeDisabled: b ? !!b.disabled : null,
          revokeText: b ? text(b) : "",
        };
      }) : [],
    },
    evidence: {
      ok: collect(evp, ".admin-ok"),
      err: collect(evp, ".admin-error"),
      hint: evp ? text(evp.querySelector(".admin-hint")) : "",
      rows: evp ? [...evp.querySelectorAll(".admin-row")].map((r) => ({
        main: text(r.querySelector(".admin-row__main b")),
        small: text(r.querySelector(".admin-row__main small")),
        buttons: [...r.querySelectorAll("button")].map((b) => ({
          text: text(b), disabled: !!b.disabled, active: String(b.className || "").includes("is-active"),
        })),
      })) : [],
    },
  };
})()`;

/** 轮询页面状态直到 check(state) 为真；返回最后的 state。 */
async function waitState(conn, label, expression, check, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  let lastErr = "";
  while (Date.now() < deadline) {
    try {
      const state = await evaluate(conn, expression);
      last = state;
      if (check(state)) return state;
      lastErr = "";
    } catch (err) {
      lastErr = redact((err && err.message) || String(err));
    }
    await sleep(120);
  }
  const detail = last
    ? `（loading=${last.loading} fault=${last.fault ? "有" : "无"} panels=${JSON.stringify(last.panels || [])}）`
    : "（页面无状态）";
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}${detail}`);
}

const waitAdmin = (conn, id, extra, timeoutMs = 20000) => waitState(
  conn, `Admin(${id}) 加载完成`, ADMIN_STATE,
  (s) => !s.loading && !s.fault && s.hasAdminGrid && s.pageTitle === "ADMIN"
    && s.engMeta.includes(id) && s.panels.length === 3 && "candidate_sha" in readyKv(s)
    && (extra ? extra(s) : true),
  timeoutMs,
);

const readyKv = (s) => {
  const kv = (s.release && s.release.kv) || {};
  return { ...kv, candidate_sha: kv["候选 sha"] || "", published_sha: kv["当前已发布 sha"] || "", changed: kv["是否有变化"] || "" };
};

async function clickInPanel(conn, panelTitle, label, mode = "exact") {
  return await evaluate(conn, `(() => {
    const panels = [...document.querySelectorAll("section.panel")];
    const p = panels.find((x) => { const h = x.querySelector("h2"); return h && String(h.textContent || "").trim() === ${JSON.stringify(panelTitle)}; });
    if (!p) return "no-panel";
    const btns = [...p.querySelectorAll("button")];
    const want = ${JSON.stringify(label)};
    const b = btns.find((x) => {
      const t = String(x.textContent || "").trim();
      return ${mode === "includes" ? "t.includes(want)" : "t === want"};
    });
    if (!b) return "no-button";
    if (b.disabled) return "disabled";
    b.click();
    return "clicked";
  })()`);
}

async function clickEvidenceButton(conn, evidenceId, label) {
  return await evaluate(conn, `(() => {
    const panels = [...document.querySelectorAll("section.panel")];
    const p = panels.find((x) => { const h = x.querySelector("h2"); return h && String(h.textContent || "").trim() === "EVIDENCE VISIBILITY"; });
    if (!p) return "no-panel";
    const row = [...p.querySelectorAll(".admin-row")].find((r) => String(r.textContent || "").includes(${JSON.stringify(evidenceId)}));
    if (!row) return "no-row";
    const b = [...row.querySelectorAll("button")].find((x) => String(x.textContent || "").trim() === ${JSON.stringify(label)});
    if (!b) return "no-button";
    if (b.disabled) return "disabled";
    b.click();
    return "clicked";
  })()`);
}

async function acceptNativeConfirmModal(conn, label, timeoutMs = 8000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const res = await evaluate(conn, `(() => {
      const dlg = [...document.querySelectorAll("dialog.auth-dialog[open]")].pop();
      if (!dlg) return null;
      const title = String(dlg.querySelector(".auth-dialog__title")?.textContent || "").trim();
      const desc = String(dlg.querySelector(".auth-dialog__desc")?.textContent || "").trim();
      const btn = dlg.querySelector('form button[type="submit"]');
      if (!btn || btn.disabled) return null;
      btn.click();
      return { title, desc };
    })()`);
    if (res) {
      conn.dialogs.push({ type: "dialog", accept: true, message: redact(`${res.title} ${res.desc}`).slice(0, 160) });
      return res;
    }
    await sleep(80);
  }
  throw new Error(`等待原生 <dialog> 确认弹窗超时：${label}`);
}

async function clickInviteRowButton(conn, email, label) {
  return await evaluate(conn, `(() => {
    const panels = [...document.querySelectorAll("section.panel")];
    const p = panels.find((x) => { const h = x.querySelector("h2"); return h && String(h.textContent || "").trim() === "INVITATIONS"; });
    if (!p) return "no-panel";
    const row = [...p.querySelectorAll(".admin-row")].find((r) => {
      const b = r.querySelector(".admin-row__main b");
      return b && String(b.textContent || "").trim() === ${JSON.stringify(email)};
    });
    if (!row) return "no-row";
    const b = [...row.querySelectorAll("button")].find((x) => String(x.textContent || "").trim() === ${JSON.stringify(label)});
    if (!b) return "no-button";
    if (b.disabled) return "disabled";
    b.click();
    return "clicked";
  })()`);
}

/** 读取存储 / cookie / URL / storage 写入记录里是否出现 raw token（含 URL 编码形态）。 */
async function storageLeaks(conn, raw) {
  return await evaluate(conn, `(() => {
    const raw = ${JSON.stringify(raw)};
    const enc = encodeURIComponent(raw);
    const hits = [];
    const has = (s) => String(s || "").includes(raw) || String(s || "").includes(enc);
    try { for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); const v = localStorage.getItem(k) || ""; if (has(k) || has(v)) hits.push("localStorage:" + (has(k) ? "key" : "value")); } } catch (e) {}
    try { for (let i = 0; i < sessionStorage.length; i++) { const k = sessionStorage.key(i); const v = sessionStorage.getItem(k) || ""; if (has(k) || has(v)) hits.push("sessionStorage:" + (has(k) ? "key" : "value")); } } catch (e) {}
    if (has(document.cookie)) hits.push("cookie");
    if (has(window.location.href)) hits.push("url");
    const writes = window.__e2eStorageWrites || [];
    if (writes.some((w) => has(w))) hits.push("storageWrite");
    return {
      hits,
      session_len: (() => { try { return sessionStorage.length; } catch (e) { return -1; } })(),
      local_keys: (() => { try { return [...Array(localStorage.length).keys()].map((i) => localStorage.key(i)); } catch (e) { return []; } })(),
      writes_count: writes.length,
    };
  })()`);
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
    dialog_count: 0,
    invite_token_sha256: "",
    errors: [],
    unexpected_network_log_count: 0,
    unexpected_network_logs: [],
    expected_network_log_count: 0,
  };

  step("连接页面 target");
  const targets = await waitJson(`${debug}/json/list`, 8000);
  const first = targets.find((t) => t.type === "page");
  if (!first) throw new StartError("没有可用的浏览器 page target");
  const conn = await openSocket(first.webSocketDebuggerUrl, "page");
  await initTab(conn, cfg.token);

  const adminUrl = `${cfg.base}/fde/#/${encodeURIComponent(cfg.engagement_id)}/admin`;

  // ---------- 1) 管理页加载（只读：不自动发布）
  step("打开管理页并等待预览/邀请/证据可见性加载完成");
  await conn.send("Page.navigate", { url: adminUrl });
  let s = await waitAdmin(conn, cfg.engagement_id, (x) => x.evidence.rows.length >= 3 && x.release.kv["候选 sha"]);
  assertTrue(s.railActive === "管理", `rail 激活项应为「管理」，实际「${s.railActive}」`);
  assertTrue(JSON.stringify(s.panels) === JSON.stringify(["RELEASE", "INVITATIONS", "EVIDENCE VISIBILITY"]),
    `面板顺序不符：${JSON.stringify(s.panels)}`);
  assertTrue(s.tabs.includes("管理"), `eng-head tabs 缺「管理」：${JSON.stringify(s.tabs)}`);
  assertTrue(s.railFoot.includes("TOKEN-GATED") && !s.railFoot.includes("READ-ONLY"),
    `rail 脚标应提示 TOKEN-GATED 且不再 READ-ONLY：「${s.railFoot}」`);
  summary.checks.admin_view_loads = true;

  let kv = readyKv(s);
  assertTrue(kv.published_sha === "（尚未发布）", `初始应显示尚未发布，实际「${kv.published_sha}」`);
  assertTrue(kv.changed.includes("是"), `初始「是否有变化」应为是，实际「${kv.changed}」`);
  assertTrue(s.release.publishDisabled === false, "初始发布按钮应可用");
  assertTrue(s.release.blockers.length === 0, `初始不应有 blocker：${JSON.stringify(s.release.blockers)}`);
  assertTrue(s.hint.includes("预览只读"), `RELEASE 缺「预览只读」提示：「${s.hint}」`);
  summary.checks.preview_initial_unpublished = true;

  const evRow = (state, id) => state.evidence.rows.find((r) => r.main.includes(id));
  const rowClient = evRow(s, "ev-client");
  const rowInt = evRow(s, "ev-int");
  const rowDead = evRow(s, "ev-dead");
  assertTrue(!!rowClient && rowClient.small.includes("可见性：client"), `ev-client 初始应为 client：${JSON.stringify(rowClient)}`);
  assertTrue(!!rowInt && rowInt.small.includes("可见性：internal"), `ev-int 初始应为 internal：${JSON.stringify(rowInt)}`);
  assertTrue(!!rowDead && rowDead.small.includes("已失效"), `ev-dead 应显示已失效：${JSON.stringify(rowDead)}`);
  assertTrue(rowDead.buttons.every((b) => b.disabled === true), "ev-dead 已失效，切换按钮应全部禁用");
  assertTrue(s.evidence.hint.includes("需到 Release 显式发布才会进入客户 Portal 当前版本"), "证据面板缺「需到 Release 显式发布」提示");
  assertTrue(s.evidence.hint.includes("本操作不会自动发布"), "证据面板缺「本操作不会自动发布」提示");
  summary.checks.evidence_rows_initial = true;
  summary.checks.evidence_hint_present = true;

  // ---------- 2) 证据可见性：internal → client（只改候选，不自动发布；Phase 0 需原生 <dialog> 二次确认）
  step("切换 ev-int 可见性为 client（不自动发布）");
  const candidateBefore = kv.candidate_sha;
  assertTrue(await clickEvidenceButton(conn, "ev-int", "设为 client") === "clicked", "点击 ev-int「设为 client」失败");
  await acceptNativeConfirmModal(conn, "ev-int 设为 client 确认");
  s = await waitState(conn, "ev-int 可见性改为 client", ADMIN_STATE, (x) => {
    const k = readyKv(x);
    const r = evRow(x, "ev-int");
    return textOf(x.evidence.ok).includes("可见性已改为 client")
      && r && r.small.includes("可见性：client")
      && k.candidate_sha && k.candidate_sha !== candidateBefore;
  }, 15000);
  kv = readyKv(s);
  assertTrue(kv.published_sha === "（尚未发布）", "切换可见性后不应自动发布（当前已发布应仍为尚未发布）");
  assertTrue(s.release.publishDisabled === false, "切换后发布按钮应仍可用");
  summary.checks.evidence_toggle_updates_candidate_only = true;

  // ---------- 3) 显式发布（原生 <dialog> 二次确认）
  step("点击「发布到客户 Portal」并接受原生确认弹窗");
  conn.acceptConfirm = true;
  assertTrue(await clickInPanel(conn, "RELEASE", "发布到客户 Portal") === "clicked", "点击发布按钮失败");
  await acceptNativeConfirmModal(conn, "第一次发布确认");
  s = await waitState(conn, "第一次发布成功", ADMIN_STATE, (x) => {
    const k = readyKv(x);
    return textOf(x.release.ok).includes("已发布：sha=") && k.published_sha && k.published_sha !== "（尚未发布）"
      && k.changed.includes("否");
  }, 15000);
  kv = readyKv(s);
  const firstPublished = kv.published_sha;
  assertTrue(firstPublished.endsWith("…") && firstPublished.length >= 13, `已发布 sha 展示格式不符：「${firstPublished}」`);
  summary.checks.publish_first_release = true;

  // ---------- 4) 发布后把 ev-client 设为 internal（不自动发布：已发布 sha 不变）
  step("发布后把 ev-client 设为 internal，断言不自动发布");
  const candidateBefore2 = kv.candidate_sha;
  assertTrue(await clickEvidenceButton(conn, "ev-client", "设为 internal") === "clicked", "点击 ev-client「设为 internal」失败");
  s = await waitState(conn, "ev-client 改为 internal（候选变、已发布不变）", ADMIN_STATE, (x) => {
    const k = readyKv(x);
    const r = evRow(x, "ev-client");
    return textOf(x.evidence.ok).includes("可见性已改为 internal")
      && r && r.small.includes("可见性：internal")
      && k.changed.includes("是") && k.candidate_sha !== candidateBefore2
      && k.published_sha === firstPublished;
  }, 15000);
  kv = readyKv(s);
  summary.checks.visibility_after_publish_not_auto_published = true;

  // ---------- 5) 再次显式发布
  step("再次显式发布，断言已发布 sha 变化");
  assertTrue(await clickInPanel(conn, "RELEASE", "发布到客户 Portal") === "clicked", "点击第二次发布按钮失败");
  await acceptNativeConfirmModal(conn, "第二次发布确认");
  s = await waitState(conn, "第二次发布成功", ADMIN_STATE, (x) => {
    const k = readyKv(x);
    return k.published_sha && k.published_sha !== firstPublished && k.changed.includes("否");
  }, 15000);
  kv = readyKv(s);
  const secondPublished = kv.published_sha;
  summary.checks.publish_second_release = true;

  // ---------- 6) 签发邀请：一次性链接只在内存
  step("填写邀请表单并签发（一次性链接）");
  const filled = await evaluate(conn, `(() => {
    const setVal = (el, value) => {
      if (!el) return false;
      const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
      setter.call(el, value);
      el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
      return true;
    };
    const labels = [...document.querySelectorAll(".admin-form label")];
    const field = (name) => {
      const l = labels.find((x) => x.querySelector("span") && String(x.querySelector("span").textContent || "").trim() === name);
      return l ? l.querySelector("input, select") : null;
    };
    const a = setVal(field("EMAIL"), ${JSON.stringify(cfg.email)});
    const b = setVal(field("NAME"), ${JSON.stringify(cfg.name)});
    const c = setVal(field("ROLE"), "client_approver");
    const d = setVal(field("APPROVAL_ROLE"), "business");
    const e = setVal(field("TTL_HOURS"), "24");
    return [a, b, c, d, e].every(Boolean);
  })()`);
  assertTrue(filled === true, "邀请表单字段未全部找到/填入");
  const submitClick = await evaluate(conn, `(() => {
    const b = document.querySelector(".admin-form button[type=submit]");
    if (!b) return "no-button";
    if (b.disabled) return "disabled";
    b.click();
    return "clicked";
  })()`);
  assertTrue(submitClick === "clicked", `点击「签发邀请」失败：${submitClick}`);
  s = await waitState(conn, "邀请签发成功并显示一次性链接", ADMIN_STATE, (x) => {
    const once = x.invites.once;
    return !!once && typeof once.url === "string" && once.url.startsWith(cfg.expect_base + "/portal/?token=")
      && x.invites.rows.some((r) => r.email === cfg.email);
  }, 15000);
  const once = s.invites.once;
  assertTrue(once.readOnly === true, "一次性链接 textarea 应为只读");
  assertTrue(once.text.includes("只显示一次") && once.text.includes("不要写入仓库/日志/聊天"),
    `一次性链接提示文案不符：「${once.text.slice(0, 160)}」`);
  const inviteUrl = new URL(once.url);
  const rawInvite = inviteUrl.searchParams.get("token") || "";
  assertTrue(rawInvite.length >= 16, "一次性链接缺 token 查询参数");
  SECRETS.push(rawInvite, encodeURIComponent(rawInvite));
  const rawInviteSha = createHash("sha256").update(rawInvite).digest("hex");
  summary.invite_token_sha256 = rawInviteSha;
  const issuedRow = s.invites.rows.find((r) => r.email === cfg.email);
  assertTrue(issuedRow.state.includes("未使用"), `签发后列表行应为未使用：「${issuedRow.state}」`);
  assertTrue(issuedRow.revokeDisabled === false, "未撤销邀请应可撤销");
  summary.checks.invite_issue_shows_one_time_link = true;

  step("断言邀请链接 / raw token 未进入 localStorage / sessionStorage / cookie / URL");
  const leaks1 = await storageLeaks(conn, rawInvite);
  assertTrue(leaks1.hits.length === 0, `一次性邀请链接被持久化：${JSON.stringify(leaks1.hits)}`);
  assertTrue(leaks1.session_len === 0, `sessionStorage 应为空，实际 ${leaks1.session_len}`);
  assertTrue(!leaks1.local_keys.some((k) => k !== TOKEN_KEY), `localStorage 只应有 console token 键，实际 ${JSON.stringify(leaks1.local_keys)}`);
  summary.checks.invite_link_not_persisted = true;

  // ---------- 7) 刷新列表 → 一次性链接清空；reload 后仍不出现
  step("点击「刷新列表」并断言一次性链接清空");
  assertTrue(await clickInPanel(conn, "INVITATIONS", "刷新列表") === "clicked", "点击「刷新列表」失败");
  s = await waitState(conn, "刷新列表后一次性链接清空", ADMIN_STATE,
    (x) => x.invites.once === null && x.invites.rows.some((r) => r.email === cfg.email), 15000);
  const leaks2 = await storageLeaks(conn, rawInvite);
  assertTrue(leaks2.hits.length === 0, `刷新后 storage 泄露：${JSON.stringify(leaks2.hits)}`);
  summary.checks.invite_link_cleared_on_refresh = true;

  step("刷新页面（reload）并断言一次性链接不再出现");
  await conn.send("Page.reload");
  s = await waitState(conn, "reload 后管理页加载完成", ADMIN_STATE,
    (x) => !x.loading && !x.fault && x.hasAdminGrid && x.pageTitle === "ADMIN"
      && x.panels.length === 3 && readyKv(x).candidate_sha && x.invites.rows.some((r) => r.email === cfg.email),
    20000);
  assertTrue(s.invites.once === null, "reload 后仍显示一次性邀请链接（应只在内存显示一次）");
  assertTrue(!JSON.stringify(s).includes(rawInvite), "reload 后页面状态仍含 raw invite token");
  const leaks3 = await storageLeaks(conn, rawInvite);
  assertTrue(leaks3.hits.length === 0, `reload 后 storage 泄露：${JSON.stringify(leaks3.hits)}`);
  assertTrue(readyKv(s).published_sha === secondPublished, "reload 后已发布 sha 应与第二次发布一致");
  const evAfterReload = evRow(s, "ev-client");
  assertTrue(!!evAfterReload && evAfterReload.small.includes("可见性：internal"), "reload 后 ev-client 应为 internal（已发布候选）");
  summary.checks.invite_link_gone_after_reload = true;

  // ---------- 8) 撤销邀请
  step("点击「撤销」并接受原生确认弹窗");
  conn.acceptConfirm = true;
  assertTrue(await clickInviteRowButton(conn, cfg.email, "撤销") === "clicked", "点击「撤销」失败");
  await acceptNativeConfirmModal(conn, "撤销邀请确认");
  s = await waitState(conn, "邀请撤销成功", ADMIN_STATE, (x) => {
    const r = x.invites.rows.find((row) => row.email === cfg.email);
    return r && r.state.includes("已撤销") && r.revokeDisabled === true;
  }, 15000);
  summary.checks.revoke_invite_marks_row_revoked = true;

  summary.dialog_count = conn.dialogs.length;
  summary.dialogs = conn.dialogs.map((d) => ({ type: d.type, accept: d.accept }));

  // ---------- 9) token 不进 URL / JS 与 console 错误汇总
  step("断言 URL 不含 console token / raw invite token");
  const urlClean = await evaluate(conn, `((t, r) => !String(window.location.href).includes(t) && !String(window.location.href).includes(r))(${JSON.stringify(cfg.token)}, ${JSON.stringify(rawInvite)})`);
  assertTrue(urlClean === true, "URL 中出现 token（契约违约）");
  summary.checks.token_absent_from_url = true;

  step("汇总 JS 异常 / unhandled rejection / console error");
  const pageErrs = (await evaluate(conn, "window.__e2eErrors || []")) || [];
  const allErrors = [conn.errors, conn.consoleErrors, pageErrs]
    .flat().map((e) => redact(String(e))).filter(Boolean);
  summary.errors = allErrors.slice(0, 20);
  summary.unexpected_network_log_count = conn.networkLogs.length;
  summary.unexpected_network_logs = conn.networkLogs.slice(0, 5).map((t) => redact(String(t)).slice(0, 200));
  summary.expected_network_log_count = conn.expectedNetworkLogs.length;
  summary.checks.no_js_or_console_errors = allErrors.length === 0;
  if (allErrors.length) {
    throw new Error(`浏览器出现 JS/console 错误：${String(allErrors[0]).slice(0, 200)}`);
  }

  summary.ok = Object.values(summary.checks).every(Boolean);
  assertTrue(summary.ok, "存在未通过的检查项");
  // 防御：summary 任何位置都不得含 raw token / console token（若含则报错但不打印内容）。
  const serialized = JSON.stringify(summary);
  for (const secret of SECRETS) {
    if (secret && serialized.includes(secret)) throw new Error("summary 含敏感值（已隐藏，不输出）");
  }
  console.log(serialized);
}

const watchdog = setTimeout(() => {
  console.error(`[fde-admin-e2e] 总体超时（${OVERALL_TIMEOUT_MS}ms，步骤：${redact(currentStep)}）`);
  cleanupSync();
  process.exit(4);
}, Math.max(5000, OVERALL_TIMEOUT_MS));

try {
  await main();
} catch (error) {
  const msg = redact(error && error.message ? error.message : String(error));
  console.error(`[fde-admin-e2e] 失败（步骤：${redact(currentStep)}）：${msg}`);
  process.exitCode = error instanceof StartError ? 1 : 2;
} finally {
  clearTimeout(watchdog);
  await cleanup();
}
