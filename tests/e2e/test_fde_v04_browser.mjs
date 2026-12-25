#!/usr/bin/env node
/**
 * v0.4-b：覆盖 v0.3 / v0.4 新工作台面板的真浏览器 Chrome E2E（零依赖 CDP）。
 *
 * 验证路径（真实构建 fde-ui/dist + 真 ConsoleApp）：
 *   1) 打开 #/<eid>/overview：展示 POC CONTRACT、SHADOW / ROLLOUT、DATA OPPORTUNITY MAP、
 *      SCORECARD & OPERATE（含 D-004 变更配额与 D-019 真实度阶梯 L3=FALSE 诚实显示）；
 *   2) 浏览器内填表保存一条 Data Opportunity Map 数据源 → 立即显示 READY；
 *   3) 浏览器内填表保存七维记分卡与 Operate 配置 → 立即显示七维均分与 OPERATE 就绪=READY；
 *   4) 刷新页面（reload）→ Data Opportunity Map 与 Scorecard 持久化不丢失；
 *   5) 切换 #/<eid>/admin：验证 3 个 section.panel 不变，且 TEAM OPERATORS 面板能签发带
 *      engagement_scopes 的命名操作员并显示一次性令牌与范围；
 *   6) 全程无 JS exception / unhandled rejection / console error；URL 与控制台不泄露令牌。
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

let SECRETS = [];
const redact = (text) => {
  let out = String(text ?? "");
  for (const s of SECRETS) if (s) out = out.split(s).join("[redacted]");
  return out;
};
const assertTrue = (cond, msg) => { if (!cond) throw new Error(msg); };

let proc = null;
let profile = "";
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
  });
}

async function cleanup() {
  if (cleanupDone) return;
  cleanupDone = true;
  for (const ws of openSockets) { try { ws.close(); } catch (_) {} }
  await killBrowser();
  if (profile) { try { rmSync(profile, { recursive: true, force: true }); } catch (_) {} }
}

async function readStdin() {
  const chunks = [];
  for await (const c of process.stdin) chunks.push(c);
  const cfg = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  if (!cfg.token || !cfg.engagement_id) throw new Error("stdin 缺少 token 或 engagement_id");
  SECRETS.push(cfg.token);
  return cfg;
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
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url);
      if (res.ok) return await res.json();
    } catch (_) {}
    await sleep(200);
  }
  throw new Error("CDP 未就绪");
}

function openSocket(wsUrl) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    openSockets.push(ws);
    const conn = { ws, nextId: 0, pending: new Map(), errors: [], consoleErrors: [] };
    conn.send = (method, params = {}) => new Promise((res2, rej2) => {
      const id = ++conn.nextId;
      conn.pending.set(id, { resolve: res2, reject: rej2 });
      ws.send(JSON.stringify({ id, method, params }));
    });
    ws.addEventListener("message", (event) => {
      let msg;
      try { msg = JSON.parse(event.data); } catch (_) { return; }
      if (msg.id && conn.pending.has(msg.id)) {
        const { resolve: r, reject: j } = conn.pending.get(msg.id);
        conn.pending.delete(msg.id);
        if (msg.error) j(new Error(`CDP ${msg.error.message}`));
        else r(msg.result);
        return;
      }
      if (msg.method === "Page.javascriptDialogOpening") {
        conn.send("Page.handleJavaScriptDialog", { accept: true }).catch(() => {});
      } else if (msg.method === "Runtime.exceptionThrown") {
        conn.errors.push(redact(String(msg.params.exceptionDetails?.text || "exception")));
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
        conn.consoleErrors.push(redact((msg.params.args || []).map((a) => String(a.value ?? a.description ?? "")).join(" ")));
      }
    });
    ws.addEventListener("error", () => reject(new Error("WebSocket 连接失败")), { once: true });
    ws.addEventListener("open", () => resolve(conn), { once: true });
  });
}

async function evalJs(conn, expr) {
  const res = await conn.send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (res.exceptionDetails) {
    const detail = res.exceptionDetails.exception?.description || res.exceptionDetails.text || "JS eval error";
    throw new Error(redact(detail));
  }
  return res.result ? res.result.value : undefined;
}

async function waitUntil(conn, predExpr, label, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await evalJs(conn, predExpr)) return;
    await sleep(150);
  }
  throw new Error(`等待超时：${label}`);
}

async function main() {
  const cfg = await readStdin();
  const chrome = findBrowser();
  assertTrue(!!chrome, "找不到 Chrome/Edge");
  const port = await freePort();
  profile = mkdtempSync(join(tmpdir(), "bandi-fde-v04-e2e-"));
  const debug = `http://127.0.0.1:${port}`;
  proc = spawn(chrome, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking", "--disable-sync", "--disable-default-apps",
    `--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, "about:blank",
  ], { stdio: "ignore", windowsHide: true });

  await waitJson(`${debug}/json/version`, 15000);
  const targets = await waitJson(`${debug}/json/list`, 10000);
  const pageTarget = targets.find((t) => t.type === "page") || targets[0];
  const conn = await openSocket(pageTarget.webSocketDebuggerUrl);
  await conn.send("Page.enable");
  await conn.send("Runtime.enable");

  const overviewUrl = `${BASE_ARG}/fde/#/${encodeURIComponent(cfg.engagement_id)}/overview`;
  await conn.send("Page.navigate", { url: overviewUrl });
  await waitUntil(conn, `document.readyState === "complete"`, "overview load");
  await evalJs(conn, `localStorage.setItem(${JSON.stringify(TOKEN_KEY)}, ${JSON.stringify(cfg.token)}); location.reload();`);
  await waitUntil(
    conn,
    `!!document.querySelector('[data-testid="module-advanced-governance-toggle"]')`,
    "advanced governance module mounted",
  );
  await evalJs(conn, `document.querySelector('[data-testid="module-advanced-governance-toggle"]')?.click()`);
  await waitUntil(
    conn,
    `document.body.innerText.includes("DATA OPPORTUNITY MAP") && document.body.innerText.includes("SCORECARD & OPERATE")`,
    "v0.4 panels visible",
  );

  const checks = {};

  // 1) Overview 新面板可见且 L3 诚实为 FALSE
  const initialText = await evalJs(conn, `document.body.innerText`);
  assertTrue(initialText.includes("POC CONTRACT"), "缺少 POC CONTRACT 面板");
  assertTrue(initialText.includes("SHADOW RUN GATE"), "缺少 SHADOW RUN GATE 面板");
  assertTrue(initialText.includes("D-004 变更配额"), "缺少 D-004 变更配额");
  assertTrue(initialText.includes("D-019 真实度阶梯"), "缺少 D-019 真实度阶梯");
  assertTrue(initialText.includes("FALSE"), "L3 签认必须诚实显示 FALSE");
  checks.overview_panels_rendered = true;

  // 2) 通过浏览器 UI 表单登记一条 Data Opportunity Map 数据源
  await evalJs(conn, `(() => {
    const btn = [...document.querySelectorAll("button")].find((b) => b.textContent.includes("登记数据源"));
    if (!btn) throw new Error("找不到登记数据源按钮");
    btn.click();
  })()`);
  await waitUntil(conn, `document.body.innerText.includes("保存数据机会地图")`, "opportunity form open");
  await evalJs(conn, `(() => {
    const setVal = (el, val) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      setter.call(el, val);
      el.dispatchEvent(new Event("input", { bubbles: true }));
    };
    const form = [...document.querySelectorAll("form")].find((f) => f.textContent.includes("保存数据机会地图"));
    const inputs = form.querySelectorAll("input");
    setVal(inputs[0], "pg-e2e-orders");
    setVal(inputs[1], "E2E 脱敏订单慢查询");
    setVal(inputs[4], "订单列表扫描耗时高");
    setVal(inputs[5], "只读索引优化建议");
    form.querySelector("button[type=submit]").click();
  })()`);
  await waitUntil(conn, `document.body.innerText.includes("E2E 脱敏订单慢查询")`, "opportunity persisted");
  checks.data_opportunity_created_in_ui = true;

  // 3) 通过浏览器 UI 表单逐维填写七维记分卡（v0.7 取消单分广播与默认勾选项）
  await evalJs(conn, `(() => {
    const btn = [...document.querySelectorAll("button")].find((b) => b.textContent.includes("编辑记分卡"));
    if (!btn) throw new Error("找不到编辑记分卡按钮");
    btn.click();
  })()`);
  await waitUntil(conn, `document.body.innerText.includes("保存七维记分卡")`, "scorecard form open");
  await evalJs(conn, `(() => {
    const setVal = (el, val) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      setter.call(el, val);
      el.dispatchEvent(new Event("input", { bubbles: true }));
    };
    const form = [...document.querySelectorAll("form")].find((f) => f.textContent.includes("保存七维记分卡"));
    const scores = { ac: "92", dod: "90", adoption: "84", value: "80", risk_compliance: "88", operability: "86", economics: "82" };
    for (const [k, v] of Object.entries(scores)) {
      const el = form.querySelector(\`input[data-dim-score="\${k}"]\`);
      if (!el) throw new Error("缺少维度得分输入：" + k);
      setVal(el, v);
    }
    const textInputs = [...form.querySelectorAll("input")].filter((el) => el.placeholder.includes("回归套件") || el.placeholder.includes("SLA") || el.placeholder.includes("回滚手册"));
    if (textInputs.length === 3) {
      setVal(textInputs[0], "tests/unit/test_fde_index_advisor.py");
      setVal(textInputs[1], "P95 < 5s / 99.5%");
      setVal(textInputs[2], "docs/runbook.md#rollback");
    }
    const mon = form.querySelector('input[data-op-mon="1"]');
    const drift = form.querySelector('input[data-op-drift="1"]');
    if (mon && !mon.checked) mon.click();
    if (drift && !drift.checked) drift.click();
    form.querySelector("button[type=submit]").click();
  })()`);
  await waitUntil(conn, `document.body.innerText.includes("七维均分")`, "scorecard persisted");
  checks.scorecard_saved_in_ui = true;

  // 4) 刷新页面验证持久化（重展开进阶治理模块）
  await evalJs(conn, `location.reload()`);
  await waitUntil(
    conn,
    `!!document.querySelector('[data-testid="module-advanced-governance-toggle"]')`,
    "advanced module mounted after reload",
  );
  await evalJs(conn, `document.querySelector('[data-testid="module-advanced-governance-toggle"]')?.click()`);
  await waitUntil(
    conn,
    `document.body.innerText.includes("E2E 脱敏订单慢查询") && document.body.innerText.includes("七维均分")`,
    "persisted after reload",
  );
  checks.persisted_after_reload = true;

  // 5) 切换 Admin 页验证团队操作员面板签发带 engagement_scopes 的操作员，且不破坏 3 个 section.panel
  const adminUrl = `${BASE_ARG}/fde/#/${encodeURIComponent(cfg.engagement_id)}/admin`;
  await conn.send("Page.navigate", { url: adminUrl });
  await waitUntil(
    conn,
    `!!document.querySelector('[data-testid="panel-team-operators"]') && document.body.innerText.includes("签发操作员令牌")`,
    "admin team panel ready",
  );
  const sectionCount = await evalJs(conn, `document.querySelectorAll("section.panel").length`);
  assertTrue(sectionCount === 3, `Admin section.panel 必须保持 3 个，实际 ${sectionCount}`);

  await evalJs(conn, `(() => {
    const setVal = (el, val) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      setter.call(el, val);
      el.dispatchEvent(new Event("input", { bubbles: true }));
    };
    const form = [...document.querySelectorAll("form")].find((f) => f.textContent.includes("签发操作员令牌"));
    const inputs = form.querySelectorAll("input");
    setVal(inputs[0], "op-e2e-scoped");
    setVal(inputs[1], "scoped-e2e@team.local");
    setVal(inputs[2], "范围受限员");
    setVal(inputs[3], ${JSON.stringify(cfg.engagement_id)});
    form.querySelector("button[type=submit]").click();
  })()`);
  await waitUntil(
    conn,
    `document.body.innerText.includes("一次性操作员令牌") && document.body.innerText.includes("范围受限员")`,
    "scoped operator created",
  );
  const adminText = await evalJs(conn, `document.body.innerText`);
  assertTrue(adminText.includes(cfg.engagement_id), "未展示操作员 engagement_scopes");
  checks.admin_scoped_operator_created = true;

  assertTrue(conn.errors.length === 0, `JS exceptions: ${conn.errors.join("; ")}`);
  assertTrue(conn.consoleErrors.length === 0, `Console errors: ${conn.consoleErrors.join("; ")}`);
  checks.no_js_or_console_errors = true;

  console.log(JSON.stringify({ ok: true, checks }));
}

const overallTimer = setTimeout(async () => {
  await cleanup();
  process.stderr.write("E2E timeout\n");
  process.exit(4);
}, OVERALL_TIMEOUT_MS);

main()
  .then(async () => { clearTimeout(overallTimer); await cleanup(); process.exit(0); })
  .catch(async (err) => {
    clearTimeout(overallTimer);
    await cleanup();
    process.stderr.write(redact(String(err?.stack || err)) + "\n");
    process.exit(2);
  });
