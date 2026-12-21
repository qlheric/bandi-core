#!/usr/bin/env node
/**
 * Portal Go-Live OTP 前端入口真实浏览器 E2E（TASK-113；零依赖，Node 22 WebSocket + Chrome CDP）。
 *
 * 用法（由 tests/e2e/test_portal_otp_browser.py 编排调用）：
 *   node tests/e2e/test_portal_otp_browser.mjs --base-url http://127.0.0.1:<port> [--timeout-ms 60000]
 *
 * stdin 按行协议（**OTP 验证码只经 stdin 进入，绝不打印 / 不进命令行参数 / 不落盘**）：
 *   - 第 1 行：JSON { "invite_token": "<业务批准人的邀请 raw token>" }
 *   - 之后：脚本输出 `NEED_CODE` 后，编排方把假 SMTP 邮件里的 6 位验证码作为一行写入 stdin
 *
 * 流程：兑换邀请 → 进 Requests 页 → 断言初始态（发送按钮可点、批准禁用、输入框 6 位数字属性、
 * 不显示“通道未配置”）→ 点「发送邮箱验证码」→ 等成功提示 → NEED_CODE 握手 → 输入验证码
 * （含非数字过滤/截断阴性对照）→ 点「以业务批准人身份批准 Go-Live」→ 断言进入等待风险批准 →
 * 断言 code 不进 storage/URL/cookie/DOM 文本 → 断言无 JS/console 错误。
 *
 * 安全约定：raw token / OTP 只存在内存；所有输出经 redact() 脱敏，summary 不含 code/token。
 * 退出码：0 通过；1 启动/输入错误；2 断言失败或页面 JS/console 错误；4 超时。
 */
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import net from "node:net";

const argv = process.argv.slice(2);
const opt = (name, fallback = "") => {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : fallback;
};
const BASE = opt("--base-url", "").replace(/\/+$/, "");
const OVERALL_TIMEOUT_MS = Number(opt("--timeout-ms", "60000"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const TOKEN_PARAM = "token";
const inviteUrl = (token) => `${BASE}/portal/?${TOKEN_PARAM}=${encodeURIComponent(token)}`;
const hasTokenParam = (href) => {
  try { return new URL(href).searchParams.has(TOKEN_PARAM); } catch (_) { return true; }
};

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

// ---------------------------------------------------------------- 清理 / 浏览器

let proc = null;
let profile = "";
let cleanupDone = false;
const openSockets = [];

function killBrowser() {
  return new Promise((resolve) => {
    if (!proc || !proc.pid) { resolve(); return; }
    const child = proc;
    proc = null;
    let done = false;
    const finish = () => { if (!done) { done = true; resolve(); } };
    child.once("exit", finish);
    try {
      if (process.platform === "win32") {
        const tk = spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore", windowsHide: true });
        tk.on("exit", () => setTimeout(finish, 200));
      } else {
        try { child.kill("SIGKILL"); } catch (_) {}
      }
    } catch (_) { finish(); }
    setTimeout(finish, 3000);
  });
}

async function cleanup() {
  if (cleanupDone) return;
  cleanupDone = true;
  for (const ws of openSockets) { try { ws.close(); } catch (_) {} }
  await killBrowser();
  if (profile) { try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 150 }); } catch (_) {} }
}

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
    } catch (err) { lastErr = String((err && err.message) || err); }
    await sleep(200);
  }
  throw new StartError(`CDP 未就绪：${redact(lastErr)}`);
}

async function launchBrowser(chrome) {
  const port = await freePort();
  profile = mkdtempSync(join(tmpdir(), "bandi-otp-e2e-"));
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
    const conn = { ws, label, nextId: 0, pending: new Map(), errors: [], consoleErrors: [], networkLogs: [] };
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
        conn.errors.push(redact(String(d.exception?.description || d.text || "exception")));
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
        const text = (msg.params.args || []).map((a) => String(a.value ?? a.description ?? "")).join(" ");
        conn.consoleErrors.push(redact(text));
      } else if (msg.method === "Log.entryAdded") {
        const entry = msg.params.entry || {};
        if (entry.level === "error") {
          const text = redact(`${entry.source || "log"}: ${entry.text || ""}`);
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
    throw new Error(redact(out.exceptionDetails.exception?.description || out.exceptionDetails.text || "页面脚本执行失败"));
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

async function waitExpr(conn, label, expression, timeoutMs = 12000) {
  const deadline = Date.now() + timeoutMs;
  let lastErr = "";
  while (Date.now() < deadline) {
    try {
      if (await evaluate(conn, expression)) return true;
      lastErr = "";
    } catch (err) { lastErr = redact((err && err.message) || String(err)); }
    await sleep(120);
  }
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}`);
}

async function pageState(conn) {
  return await evaluate(conn, `(() => {
    const q = (sel) => document.querySelector(sel);
    const txt = (sel) => { const el = q(sel); return el ? String(el.textContent || "").trim() : ""; };
    return {
      href: String(window.location.href),
      pageTitle: txt(".page-title"),
      customer: txt(".rail-customer"),
      body: document.body ? String(document.body.innerText || "") : "",
    };
  })()`);
}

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
    } catch (err) { lastErr = redact((err && err.message) || String(err)); }
    await sleep(150);
  }
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}${last ? "" : "（页面无状态）"}`);
}

// ---------------------------------------------------------------- stdin 按行输入

const lineQueue = [];
const lineWaiters = [];
let stdinBuf = "";
let firstLineSettled = false;
let resolveFirstLine = null;
const firstLinePromise = new Promise((res) => { resolveFirstLine = res; });
function onStdinLine(line) {
  if (!firstLineSettled) {
    firstLineSettled = true;
    resolveFirstLine(line);
    return;
  }
  const w = lineWaiters.shift();
  if (w) w(line); else lineQueue.push(line);
}
process.stdin.on("data", (chunk) => {
  stdinBuf += chunk.toString("utf8");
  let idx;
  while ((idx = stdinBuf.indexOf("\n")) >= 0) {
    const line = stdinBuf.slice(0, idx).replace(/\r$/, "");
    stdinBuf = stdinBuf.slice(idx + 1);
    onStdinLine(line);
  }
});
async function nextStdinLine(timeoutMs) {
  if (lineQueue.length) return lineQueue.shift();
  return await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("等待编排方 OTP 验证码超时")), timeoutMs);
    lineWaiters.push((line) => { clearTimeout(timer); resolve(line); });
  });
}
function parseConfig(line) {
  let cfg;
  try { cfg = JSON.parse(line); } catch (_) { throw new StartError("stdin 第 1 行不是合法 JSON"); }
  if (!cfg || typeof cfg.invite_token !== "string" || !cfg.invite_token.trim()) {
    throw new StartError("stdin 缺少字段：invite_token");
  }
  SECRETS = [cfg.invite_token, encodeURIComponent(cfg.invite_token)].filter(Boolean);
  return { invite_token: cfg.invite_token };
}

// ---------------------------------------------------------------- 主流程

async function main() {
  if (!BASE) throw new StartError("缺少 --base-url");
  const cfg = parseConfig(await firstLinePromise);

  step("启动 Chrome");
  const chrome = findBrowser();
  if (!chrome) throw new StartError("找不到 Chrome/Edge；请设 CHROME_PATH");
  const { debug, version } = await launchBrowser(chrome);
  const summary = {
    ok: false,
    browser: String(version.Browser || "").replace(/\/.*$/, ""),
    checks: {},
    errors: [],
    network_log_count: 0,
  };

  step("连接 page target 并打开邀请链接");
  const list = await waitJson(`${debug}/json/list`, 8000);
  const first = list.find((t) => t.type === "page");
  if (!first) throw new StartError("没有可用的浏览器 page target");
  const conn = await openSocket(first.webSocketDebuggerUrl, "otp-tab");
  await initTab(conn);
  await conn.send("Page.navigate", { url: inviteUrl(cfg.invite_token) });
  const overview = await waitState(conn, "Portal 首屏 Overview",
    (s) => s.pageTitle === "Overview" && s.customer && !hasTokenParam(s.href), 20000);
  assertTrue(!hasTokenParam(overview.href), "兑换后地址栏仍含 token 参数");

  step("导航 Requests 页并检查 OTP 入口初始态");
  await evaluate(conn, `(() => { const a = document.querySelector('.rail-nav a[href="#requests"]'); if (a) a.click(); return !!a; })()`);
  await waitState(conn, "Requests 页渲染", (s) => s.pageTitle === "Requests & Approvals" && s.body.includes("Go-Live 批准"), 8000);
  const initial = await evaluate(conn, `(() => {
    const btns = [...document.querySelectorAll("button")].map((b) => ({ text: (b.textContent || "").trim(), disabled: !!b.disabled }));
    const send = btns.find((b) => b.text === "发送邮箱验证码");
    const approve = btns.find((b) => /Go-Live/.test(b.text) && /批准/.test(b.text));
    const input = document.querySelector('.gl-action input.input');
    return {
      hasSend: !!send, sendDisabled: send ? send.disabled : null,
      hasApprove: !!approve, approveDisabled: approve ? approve.disabled : null,
      hasInput: !!input,
      inputType: input ? input.getAttribute("type") : "",
      inputMode: input ? input.getAttribute("inputmode") : "",
      autoComplete: input ? input.getAttribute("autocomplete") : "",
      maxLength: input ? input.getAttribute("maxlength") : "",
      notConfiguredShown: document.body.innerText.includes("OTP 通道未配置"),
    };
  })()`);
  assertTrue(initial.hasSend && initial.sendDisabled === false, "缺少可点击的「发送邮箱验证码」按钮");
  assertTrue(initial.hasApprove && initial.approveDisabled === true, "未发送验证码前批准按钮应为禁用");
  assertTrue(initial.hasInput, "缺少 OTP 输入框");
  assertTrue(initial.inputType === "password", "OTP 输入框应为 password 类型（不明文展示/不进 DOM 文本）");
  assertTrue(initial.inputMode === "numeric", "OTP 输入框应 inputMode=numeric");
  assertTrue(initial.autoComplete === "one-time-code", "OTP 输入框应 autoComplete=one-time-code");
  assertTrue(initial.maxLength === "6", "OTP 输入框应 maxLength=6");
  assertTrue(initial.notConfiguredShown === false, "smtp_ready=true 时不应显示 OTP 通道未配置");
  summary.checks.initial_state = true;

  step("点击发送邮箱验证码");
  const clicked = await evaluate(conn, `(() => {
    const b = [...document.querySelectorAll("button")].find((x) => (x.textContent || "").trim() === "发送邮箱验证码");
    if (!b || b.disabled) return false; b.click(); return true;
  })()`);
  assertTrue(clicked, "点击「发送邮箱验证码」失败");
  await waitState(conn, "验证码已发送提示", (s) => s.body.includes("验证码已发送，请查收邮箱（10 分钟内有效）"), 12000);
  summary.checks.otp_send_ok = true;

  step("向编排方请求邮件中的验证码（只经 stdin，不打印）");
  process.stdout.write("NEED_CODE\n");
  const code = String(await nextStdinLine(20000)).trim();
  assertTrue(/^[0-9]{6}$/.test(code), "编排方传入的验证码不是 6 位数字");
  SECRETS.push(code);

  step("输入验证码（含非数字过滤阴性对照）并断言批准按钮启用");
  const typed = await evaluate(conn, `(async (code) => {
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    const el = document.querySelector('.gl-action input.input');
    if (!el) return { ok: false };
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
    const fire = async (v) => { setter.call(el, v); el.dispatchEvent(new Event("input", { bubbles: true })); await wait(60); return el.value; };
    const filtered = await fire("12ab34");      // 非数字应被过滤 → 只剩 4 位 "1234"
    const truncated = await fire("1234567");     // 超长应截断 → 6 位 "123456"
    const finalValue = await fire(code);
    return { ok: true, filtered, truncated, finalOk: finalValue === code };
  })(${JSON.stringify(code)})`);
  assertTrue(typed && typed.ok, "找不到 OTP 输入框");
  assertTrue(typed.filtered === "1234" && typed.truncated === "123456" && typed.finalOk, "OTP 输入过滤/截断不符合 6 位数字限制");
  await waitExpr(conn, "批准按钮启用（6 位验证码）", `(() => {
    const b = [...document.querySelectorAll("button")].find((x) => /Go-Live/.test((x.textContent || "").trim()) && /批准/.test((x.textContent || "").trim()));
    return !!b && !b.disabled;
  })()`, 5000);
  summary.checks.input_filter_and_enable = true;

  step("点击批准并断言 Go-Live 进入等待风险批准");
  const approved = await evaluate(conn, `(() => {
    const b = [...document.querySelectorAll("button")].find((x) => /Go-Live/.test((x.textContent || "").trim()) && /批准/.test((x.textContent || "").trim()));
    if (!b || b.disabled) return false; b.click(); return true;
  })()`);
  assertTrue(approved, "点击 Go-Live 批准按钮失败");
  await waitState(conn, "Go-Live 状态变为等待风险批准",
    (s) => s.body.includes("等待风险批准") && s.body.includes("当前不是你的批准步骤"), 15000);
  summary.checks.approve_ok = true;

  step("安全断言：验证码不进 storage / URL / cookie / DOM 文本，输入框已清空");
  const after = await evaluate(conn, `((code) => {
    const bad = [];
    const scan = (storeObj, name) => {
      try {
        for (let i = 0; i < storeObj.length; i += 1) {
          const k = storeObj.key(i);
          const v = storeObj.getItem(k);
          if (String(k || "").includes(code) || String(v || "").includes(code)) bad.push(name);
        }
      } catch (_) { bad.push(name + ":error"); }
    };
    scan(window.localStorage, "local");
    scan(window.sessionStorage, "session");
    const domText = document.body ? String(document.body.innerText || "") : "";
    const input = document.querySelector('.gl-action input.input');
    return {
      storageHasCode: bad.length > 0,
      urlHasCode: String(window.location.href).includes(code),
      cookieHasCode: String(document.cookie || "").includes(code),
      domTextHasCode: domText.includes(code),
      inputGoneOrCleared: !input || input.value === "",
    };
  })(${JSON.stringify(code)})`);
  assertTrue(after.storageHasCode === false, "验证码出现在 localStorage/sessionStorage");
  assertTrue(after.urlHasCode === false, "验证码出现在 URL");
  assertTrue(after.cookieHasCode === false, "验证码出现在 document.cookie");
  assertTrue(after.domTextHasCode === false, "验证码出现在页面可见文本");
  summary.checks.code_not_persisted_or_visible = true;

  step("收尾：检查 JS / console 错误");
  const pageErrors = await evaluate(conn, "window.__e2eErrors || []");
  const errors = [...conn.errors, ...conn.consoleErrors, ...(pageErrors || []).map((e) => redact(e))];
  summary.errors = errors;
  summary.network_log_count = conn.networkLogs.length;
  assertTrue(errors.length === 0, `页面出现 JS/console 错误：${JSON.stringify(errors)}`);
  // 注：Chrome 对 favicon 等自动资源请求的 404 会记入 network 日志，属预期噪声，
  // 与 scripts/portal_e2e_smoke.mjs 同口径只计数、不当作 JS/console 错误；业务请求失败由断言路径拦截。
  summary.checks.no_js_or_console_errors = true;
  summary.ok = true;
  process.stdout.write(JSON.stringify(summary) + "\n");
}

const watchdog = setTimeout(() => {
  process.stderr.write(`总体超时（>${OVERALL_TIMEOUT_MS}ms）当前步骤：${currentStep}\n`);
  cleanup().finally(() => process.exit(4));
}, OVERALL_TIMEOUT_MS);

main().then(async () => {
  clearTimeout(watchdog);
  await cleanup();
  process.exit(0);
}).catch(async (err) => {
  clearTimeout(watchdog);
  const msg = redact((err && err.message) || String(err));
  process.stderr.write(`E2E 失败（步骤：${currentStep}）：${msg}\n`);
  await cleanup();
  process.exit(err instanceof StartError ? 1 : 2);
});
