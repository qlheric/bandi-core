#!/usr/bin/env node
/**
 * TASK-115：FDE 管理台第二片（Change Request 面板）真实浏览器 E2E。
 * 零依赖 CDP（Node 自带 WebSocket + Chrome/Edge），由 tests/e2e/test_fde_cr_admin_browser.py 编排。
 *
 * 用法：
 *   node tests/e2e/test_fde_cr_admin_browser.mjs --base-url http://127.0.0.1:<port> [--timeout-ms 90000]
 *
 * 输入从 stdin 读 JSON（只在内存 / 浏览器 localStorage，不落盘、不打印、不进命令行参数）：
 *   { "token": "<内部 console token>", "engagement_id": "e-cr",
 *     "cr_assess": "<title>", "cr_lead": "<title>", "cr_review": "<title>" }
 *
 * 场景（真实构建页面 fde-ui/dist + 真 ConsoleApp）：
 *   1) 打开 #/<id>/admin：CHANGE REQUESTS 面板加载（3 行），提示含「FDE 评估不自动批准客户 CR」；
 *   2) 选中 cr_assess 行 → FDE 评估 high + impact → 成功提示 status=pending_approval，行状态更新；
 *   3) 选中 cr_lead 行 → FDE 评估 emergency → 出现「紧急 Lead 首签」op → 选择 approved + comment
 *      + confirm 接受 → 成功提示含「FDE Lead 首签已记录」，行签批步骤 fde_lead:approved，首签按钮禁用；
 *   4) 选中 cr_review 行（已批准 + 带 24h 复盘期限的 emergency）→ 紧急复盘登记（SUMMARY +
 *      EVIDENCE_REFS 两行）→ 成功提示含「复盘已登记」，行显示已复盘，登记按钮禁用；
 *   5) URL 不含 console token；无 JS exception / unhandled rejection / console error；
 *      非预期 network 日志 0（/favicon.ico 404 记 expected）。
 *
 * 输出：最后一行单行 JSON summary（只含布尔/计数/文本摘要，绝不含 raw token）。
 * 退出码：0 通过；1 启动/输入错误；2 断言失败或浏览器 JS/console 错误；4 总体超时。
 */
import { spawn, spawnSync } from "node:child_process";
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

/** 与 fde-ui/src/api.ts 共用的内部 token 存储键（不新建 key、不打印 token）。 */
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

// ---------------------------------------------------------------- 清理状态（幂等）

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
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    } else {
      try { child.kill("SIGKILL"); } catch (_) {}
    }
    if (child.exitCode !== null) done();
  });
}

async function cleanup() {
  if (cleanupDone) return;
  cleanupDone = true;
  for (const ws of openSockets) { try { ws.close(); } catch (_) {} }
  await killBrowser();
  for (const p of profilesToRemove) {
    try { rmSync(p, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch (_) {}
  }
}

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
  for (const key of ["engagement_id", "cr_assess", "cr_lead", "cr_review"]) {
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
  profile = mkdtempSync(join(tmpdir(), "bandi-fde-cr-e2e-"));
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
        const accept = type === "confirm" && conn.acceptConfirm === true;
        conn.dialogs.push({ type, accept, message: redact(String(msg.params.message || "")).slice(0, 160) });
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

// ---------------------------------------------------------------- 页面状态读取

const CR_STATE = `(() => {
  const text = (el) => (el ? String(el.textContent || "").trim() : "");
  const collect = (scope, sel) => (scope ? [...scope.querySelectorAll(sel)].map((el) => text(el)) : []);
  const crPanel = document.querySelector(".panel.admin-cr");
  const ops = crPanel ? crPanel.querySelectorAll(".admin-cr__op") : [];
  const opByTitle = (t) => [...ops].find((x) => text(x.querySelector("strong")).includes(t)) || null;
  const assessOp = opByTitle("FDE 评估");
  const leadOp = opByTitle("紧急 Lead 首签");
  const reviewOp = opByTitle("紧急复盘登记");
  const btn = (scope) => (scope ? scope.querySelector("button[type=submit]") : null);
  const railActive = document.querySelector(".rail__item.is-active b");
  return {
    loading: !!document.querySelector(".loading"),
    fault: text(document.querySelector(".fault")),
    pageTitle: text(document.querySelector(".page-head h1")),
    railActive: text(railActive),
    hasCrPanel: !!crPanel,
    hint: crPanel ? text(crPanel.querySelector(".admin-hint")) : "",
    crErr: collect(crPanel, ".admin-error"),
    rows: crPanel ? [...crPanel.querySelectorAll(".admin-table .admin-row")].map((r) => ({
      title: text(r.querySelector(".admin-row__main b")),
      small: [...r.querySelectorAll(".admin-row__main small")].map((x) => text(x)).join(" | "),
      id: text(r.querySelector("code")),
      selected: String(r.className || "").includes("is-selected"),
      btnText: text(r.querySelector("button")),
    })) : [],
    selectedHint: crPanel ? text(crPanel.querySelector(".admin-cr__ops > .admin-hint")) : "",
    assess: assessOp ? {
      present: true,
      ok: collect(assessOp, ".admin-ok"),
      err: collect(assessOp, ".admin-error"),
      submitDisabled: btn(assessOp) ? !!btn(assessOp).disabled : null,
      submitText: btn(assessOp) ? text(btn(assessOp)) : "",
      hasCatalog: [...assessOp.querySelectorAll("label > span")].map((s) => text(s)).includes("CATALOG_REF"),
    } : { present: false },
    lead: leadOp ? {
      present: true,
      ok: collect(leadOp, ".admin-ok"),
      err: collect(leadOp, ".admin-error"),
      submitDisabled: btn(leadOp) ? !!btn(leadOp).disabled : null,
      hint: text(leadOp.querySelector(".admin-hint")),
      hasIdentitySelect: [...leadOp.querySelectorAll("select")].some((s) => /client/i.test(text(s))),
    } : { present: false },
    review: reviewOp ? {
      present: true,
      ok: collect(reviewOp, ".admin-ok"),
      err: collect(reviewOp, ".admin-error"),
      submitDisabled: btn(reviewOp) ? !!btn(reviewOp).disabled : null,
      hint: text(reviewOp.querySelector(".admin-hint")),
    } : { present: false },
  };
})()`;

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
    ? `（loading=${last.loading} fault=${last.fault ? "有" : "无"} rows=${(last.rows || []).length}）`
    : "（页面无状态）";
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}${detail}`);
}

const waitCr = (conn, id, extra, timeoutMs = 20000) => waitState(
  conn, `CR Admin(${id}) 加载完成`, CR_STATE,
  (s) => !s.loading && !s.fault && s.pageTitle === "ADMIN" && s.hasCrPanel
    && s.rows.length >= 3 && s.assess.present && (extra ? extra(s) : true),
  timeoutMs,
);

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
      conn.dialogs.push({ type: "confirm", accept: true, message: redact(`${res.title} ${res.desc}`).slice(0, 160) });
      return res;
    }
    await sleep(80);
  }
  throw new Error(`等待原生 <dialog> 确认弹窗超时：${label}`);
}

async function selectRow(conn, title) {
  return await evaluate(conn, `(() => {
    const rows = [...document.querySelectorAll(".panel.admin-cr .admin-table .admin-row")];
    const row = rows.find((r) => { const b = r.querySelector(".admin-row__main b"); return b && String(b.textContent || "").trim() === ${JSON.stringify(title)}; });
    if (!row) return "no-row";
    const b = row.querySelector("button");
    if (!b) return "no-button";
    if (b.disabled) return "disabled";
    b.click();
    return "clicked";
  })()`);
}

async function submitOp(conn, opTitle, values) {
  return await evaluate(conn, `(() => {
    const ops = [...document.querySelectorAll(".panel.admin-cr .admin-cr__op")];
    const op = ops.find((x) => { const s = x.querySelector("strong"); return s && String(s.textContent || "").includes(${JSON.stringify(opTitle)}); });
    if (!op) return "no-op";
    const setVal = (el, value) => {
      if (!el) return false;
      const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype
        : el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
      setter.call(el, value);
      el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
      return true;
    };
    const labels = [...op.querySelectorAll(".admin-form label")];
    const field = (name) => {
      const l = labels.find((x) => x.querySelector("span") && String(x.querySelector("span").textContent || "").trim() === name);
      return l ? l.querySelector("input, select, textarea") : null;
    };
    const values = ${JSON.stringify(values)};
    for (const [k, v] of Object.entries(values)) {
      if (!setVal(field(k), v)) return "no-field:" + k;
    }
    const b = op.querySelector("button[type=submit]");
    if (!b) return "no-button";
    if (b.disabled) return "disabled";
    b.click();
    return "clicked";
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

  // ---------- 1) 加载 CR 面板
  step("打开管理页并等待 CHANGE REQUESTS 面板加载");
  await conn.send("Page.navigate", { url: adminUrl });
  let s = await waitCr(conn, cfg.engagement_id);
  assertTrue(s.railActive === "管理", `rail 激活项应为「管理」，实际「${s.railActive}」`);
  assertTrue(s.hint.includes("FDE 评估不自动批准客户 CR"), `CR 面板缺权限文案：「${s.hint}」`);
  assertTrue(s.hint.includes("FDE Lead 首签仅对 emergency 档"), "CR 面板缺 Lead 首签仅 emergency 文案");
  assertTrue(s.hint.includes("不替代客户审批"), "CR 面板缺复盘不替代客户审批文案");
  assertTrue(s.hint.includes("仅内部 Console"), "CR 面板缺仅内部 Console 文案");
  assertTrue(s.crErr.length === 0, `初始不应有 CR 错误：${JSON.stringify(s.crErr)}`);
  for (const t of [cfg.cr_assess, cfg.cr_lead, cfg.cr_review]) {
    assertTrue(s.rows.some((r) => r.title === t), `CR 列表缺行：${t}`);
  }
  summary.checks.cr_panel_loads = true;

  // ---------- 2) FDE 评估：high
  step("选中 cr_assess 行并提交 FDE 评估（high）");
  assertTrue(await selectRow(conn, cfg.cr_assess) === "clicked", "选择 cr_assess 行失败");
  s = await waitCr(conn, cfg.engagement_id, (x) => x.selectedHint.includes(cfg.cr_assess));
  assertTrue(s.assess.submitDisabled === false, "requested 状态的 CR 评估按钮应可用");
  const r1 = await submitOp(conn, "FDE 评估", {
    RISK_TIER: "high",
    IMPACT_ANALYSIS: "E2E 评估：影响 AC-1，+1 人日",
  });
  assertTrue(r1 === "clicked", `提交 FDE 评估失败：${r1}`);
  s = await waitCr(conn, cfg.engagement_id, (x) => textOf(x.assess.ok).includes("评估已记录")
    && x.rows.some((r) => r.title === cfg.cr_assess && r.small.includes("pending_approval")
      && r.small.includes("high")));
  assertTrue(textOf(s.assess.ok).includes("FDE 评估不自动批准客户 CR"), "评估成功提示缺语义文案");
  const assessRow = s.rows.find((r) => r.title === cfg.cr_assess);
  assertTrue(assessRow.small.includes("评估人 fde@local"), `评估行缺评估人：${assessRow.small}`);
  assertTrue(s.assess.submitDisabled === true, "已评估后评估按钮应禁用");
  summary.checks.assess_high_ok = true;

  // ---------- 3) 紧急 CR：评估 emergency + Lead 首签
  step("选中 cr_lead 行、评估 emergency、记录 FDE Lead 首签");
  assertTrue(await selectRow(conn, cfg.cr_lead) === "clicked", "选择 cr_lead 行失败");
  s = await waitCr(conn, cfg.engagement_id, (x) => x.selectedHint.includes(cfg.cr_lead));
  assertTrue(s.lead.present === false, "未评估为 emergency 前不应显示 Lead 首签");
  const r2 = await submitOp(conn, "FDE 评估", {
    RISK_TIER: "emergency",
    IMPACT_ANALYSIS: "E2E 紧急热修",
  });
  assertTrue(r2 === "clicked", `提交 emergency 评估失败：${r2}`);
  s = await waitCr(conn, cfg.engagement_id, (x) => x.lead.present === true
    && x.rows.some((r) => r.title === cfg.cr_lead && r.small.includes("emergency")
      && r.small.includes("pending_approval")));
  assertTrue(s.lead.hint.includes("actor_role=fde_lead"), "Lead 首签提示缺固定 actor_role 文案");
  assertTrue(s.lead.hint.includes("不允许选择客户身份"), "Lead 首签提示缺不允许选择客户身份文案");
  assertTrue(s.lead.hasIdentitySelect === false, "Lead 首签不得出现 client 身份选项");
  assertTrue(s.lead.submitDisabled === false, "待批准且未首签时首签按钮应可用");
  conn.acceptConfirm = true;
  const r3 = await submitOp(conn, "紧急 Lead 首签", { DECISION: "approved", COMMENT: "E2E 同意热修" });
  assertTrue(r3 === "clicked", `提交 Lead 首签失败：${r3}`);
  await acceptNativeConfirmModal(conn, "紧急 Lead 首签确认");
  s = await waitCr(conn, cfg.engagement_id, (x) => textOf(x.lead.ok).includes("FDE Lead 首签已记录")
    && x.rows.some((r) => r.title === cfg.cr_lead && r.small.includes("fde_lead:approved")));
  assertTrue(textOf(s.lead.ok).includes("后续步骤由客户在 Portal 自行决定"), "首签成功提示缺客户决定说明");
  assertTrue(s.lead.submitDisabled === true, "首签后按钮应禁用");
  const leadDialog = conn.dialogs.find((d) => d.type === "confirm" && d.accept && d.message.includes("FDE Lead"));
  assertTrue(!!leadDialog, `缺少 FDE Lead 身份确认框：${JSON.stringify(conn.dialogs)}`);
  assertTrue(leadDialog.message.includes("不代表客户"), "确认框缺不代表客户文案");
  summary.checks.emergency_lead_ok = true;

  // ---------- 4) 紧急复盘登记
  step("选中 cr_review 行并登记紧急复盘");
  assertTrue(await selectRow(conn, cfg.cr_review) === "clicked", "选择 cr_review 行失败");
  s = await waitCr(conn, cfg.engagement_id, (x) => x.selectedHint.includes(cfg.cr_review)
    && x.review.present === true);
  assertTrue(s.rows.find((r) => r.title === cfg.cr_review).small.includes("未复盘"),
    "批准后的 emergency 行应显示未复盘");
  assertTrue(s.review.submitDisabled === false, "可复盘时登记按钮应可用");
  const r4 = await submitOp(conn, "紧急复盘登记", {
    SUMMARY: "E2E 复盘结论：已回滚并验证",
    EVIDENCE_REFS: "incident-e2e-1,\npostmortem-e2e-2",
  });
  assertTrue(r4 === "clicked", `提交紧急复盘登记失败：${r4}`);
  s = await waitCr(conn, cfg.engagement_id, (x) => textOf(x.review.ok).includes("复盘已登记")
    && x.rows.some((r) => r.title === cfg.cr_review && r.small.includes("已复盘")
      && r.small.includes("incident-e2e-1") && r.small.includes("postmortem-e2e-2")));
  assertTrue(s.review.submitDisabled === true, "已登记复盘后按钮应禁用");
  summary.checks.post_review_ok = true;

  summary.dialog_count = conn.dialogs.length;
  summary.dialogs = conn.dialogs.map((d) => ({ type: d.type, accept: d.accept }));

  // ---------- 5) URL / 错误汇总
  step("断言 URL 不含 console token");
  const urlClean = await evaluate(conn, `((t) => !String(window.location.href).includes(t))(${JSON.stringify(cfg.token)})`);
  assertTrue(urlClean === true, "URL 中出现 console token（契约违约）");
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
  const serialized = JSON.stringify(summary);
  for (const secret of SECRETS) {
    if (secret && serialized.includes(secret)) throw new Error("summary 含敏感值（已隐藏，不输出）");
  }
  console.log(serialized);
}

const watchdog = setTimeout(() => {
  console.error(`[fde-cr-e2e] 总体超时（${OVERALL_TIMEOUT_MS}ms，步骤：${redact(currentStep)}）`);
  cleanupSync();
  process.exit(4);
}, Math.max(5000, OVERALL_TIMEOUT_MS));

try {
  await main();
} catch (error) {
  const msg = redact(error && error.message ? error.message : String(error));
  console.error(`[fde-cr-e2e] 失败（步骤：${redact(currentStep)}）：${msg}`);
  process.exitCode = error instanceof StartError ? 1 : 2;
} finally {
  clearTimeout(watchdog);
  await cleanup();
}
