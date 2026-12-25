#!/usr/bin/env node
/**
 * TASK-104：FDE 工作台门禁展示真实浏览器 E2E（零依赖 CDP，Node 22 自带 WebSocket + Chrome/Edge）。
 *
 * 用法（由 tests/e2e/test_fde_gates_browser.py 编排调用）：
 *   node scripts/fde_gates_e2e.mjs --base-url http://127.0.0.1:<port> [--timeout-ms 60000]
 *
 * 输入从 **stdin** 读 JSON（只留在内存 / 浏览器 localStorage，不落盘、不打印、不进命令行参数）：
 *   {
 *     "token": "<内部读操作 token，可空>",
 *     "ready_id": "e-ready", "blocked_id": "e-blocked",
 *     "corrupt_id": "e-corrupt", "none_id": "e-none",
 *     "ready_title": "...", "blocked_title": "...", "corrupt_title": "...", "none_title": "...",
 *     "blocked_markers": ["stakeholder_missing:real_user", "..."],   // 必须出现在 blocked 门禁区的阻塞原因
 *     "handover_missing_actions": ["troubleshoot", "restore", "train"],
 *     "next_action": {"ready": "...", "blocked": "...", "corrupt": "...", "none": "..."}
 *   }
 *   token 非空时，通过 CDP Page.addScriptToEvaluateOnNewDocument 在页面加载前写入
 *   localStorage['bandi.console.token']（与 TASK-083 / fde-ui/src/api.ts 一致）。
 *
 * 场景：
 *   1) 打开 ${base}/fde/ 列表：四类 engagement 都在；blocked/corrupt 行出现「门禁未过：…」，
 *      ready/none 行不出现；
 *   2) ready：GATE / SHADOW 面板三行均 READY（v1，gate-item--ready），HANDOVER 面板
 *      「交接恢复演练（READY）」为 is-ok；
 *   3) blocked：三行均 BLOCKED（阻塞原因与缺失动作可见），HANDOVER 项非 is-ok，其它概述面板正常；
 *   4) corrupt：三行均 CORRUPT（门禁文件损坏 / gate_file_corrupt），非 is-ok，不白屏/无 JS 异常；
 *   5) none：三行均 未开始（未生成），绝不 READY，HANDOVER 项非 is-ok；
 *   6) 汇总 JS exception / unhandled rejection / console error（network 级日志单列：
 *      /favicon.ico 404 为浏览器默认请求，记 expected；其余记 unexpected）。
 *
 * 输出：最后一行是单行 JSON summary（只含 id / 布尔 / 文本摘要，绝不含 token / storage 值）。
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
const OVERALL_TIMEOUT_MS = Number(opt("--timeout-ms", "60000"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 与 fde-ui/src/api.ts 共用的内部 token 存储键（TASK-083：不新建 key、不打印 token）。 */
const TOKEN_KEY = "bandi.console.token";
const GATE_LABELS = ["Discovery", "岗位能力", "交接演练"];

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
const hasClass = (cls, name) => String(cls || "").split(/\s+/).includes(name);

// ---------------------------------------------------------------- 清理状态（幂等）

let proc = null;
let profile = "";
const profilesToRemove = [];
const openSockets = [];
let cleanupDone = false;

/** 杀 Chrome 进程树（Windows 用 taskkill /T /F，参考 portal_e2e_smoke.mjs）；等进程真正退出再 resolve。 */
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
  for (const key of ["ready_id", "blocked_id", "corrupt_id", "none_id"]) {
    if (typeof cfg[key] !== "string" || !cfg[key].trim()) throw new StartError(`stdin 缺少字段：${key}`);
    out[key] = cfg[key].trim();
  }
  for (const key of ["ready_title", "blocked_title", "corrupt_title", "none_title"]) {
    out[key] = typeof cfg[key] === "string" ? cfg[key].trim() : "";
  }
  out.blocked_markers = Array.isArray(cfg.blocked_markers)
    ? cfg.blocked_markers.filter((x) => typeof x === "string" && x)
    : [];
  out.handover_missing_actions = Array.isArray(cfg.handover_missing_actions)
    ? cfg.handover_missing_actions.filter((x) => typeof x === "string" && x)
    : [];
  out.next_action = (cfg.next_action && typeof cfg.next_action === "object" && !Array.isArray(cfg.next_action))
    ? cfg.next_action
    : {};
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
  profile = mkdtempSync(join(tmpdir(), "bandi-fde-gates-e2e-"));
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
        // 401 时 UI 会 window.prompt：headless 里直接取消，避免页面卡死（正常路径不会弹）。
        conn.send("Page.handleJavaScriptDialog", { accept: false }).catch(() => {});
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
          // network 级失败单列：/favicon.ico 404 是浏览器默认请求（预期），其余记为非预期。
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
      window.addEventListener("unhandledrejection", (e) => window.__e2eErrors.push(String(e.reason && (e.reason.stack || e.reason) || "rejection")));
      window.addEventListener("error", (e) => window.__e2eErrors.push(String(e.error && (e.error.stack || e.error) || e.message || "error")));`,
  });
}

// ---------------------------------------------------------------- 页面状态读取

const LIST_STATE = `(() => {
  const text = (el) => (el ? String(el.textContent || "").trim() : "");
  const rows = [...document.querySelectorAll(".rows .row")].map((el) => {
    const hint = el.querySelector(".row__gates");
    return {
      title: text(el.querySelector(".row__identity b")),
      customer: text(el.querySelector(".row__identity small")),
      next: text(el.querySelector(".row__next")),
      hint: hint ? text(hint) : "",
    };
  });
  return {
    loading: !!document.querySelector(".loading"),
    fault: text(document.querySelector(".fault")),
    rows,
  };
})()`;

const OVERVIEW_STATE = `(() => {
  const text = (el) => (el ? String(el.textContent || "").trim() : "");
  const panels = [...document.querySelectorAll("section.panel")];
  const gatePanel = document.querySelector('[data-testid="module-gates"]');
  const handoverPanel = document.querySelector('[data-testid="module-handover"]');
  const gateList = gatePanel ? gatePanel.querySelector(".gate-list") : null;
  const rows = gateList ? [...gateList.querySelectorAll(".gate-item")].map((el) => ({
    label: text(el.querySelector(".gate-item__head > span")),
    status: text(el.querySelector(".gate-item__head b")),
    phase: String(el.getAttribute("data-gate-phase") || ""),
    version: text(el.querySelector(".gate-item__head small")),
    reasons: text(el.querySelector(".gate-item__reasons")),
    metrics: text(el.querySelector(".gate-item__metrics")),
    cls: String(el.className || ""),
  })) : [];
  const handoverLi = handoverPanel
    ? [...handoverPanel.querySelectorAll(".checklist li")].find((li) => text(li).includes("交接恢复演练")) || null
    : null;
  const cls = handoverLi ? String(handoverLi.className || "") : "";
  const clsList = cls.split(/\\s+/).filter(Boolean);
  return {
    loading: !!document.querySelector(".loading"),
    fault: text(document.querySelector(".fault")),
    engMeta: text(document.querySelector(".eng-head__meta")),
    commandH2: text(document.querySelector('[data-testid="next-action-headline"]')),
    panelTestIds: panels.map((p) => p.getAttribute("data-testid") || ""),
    panelTitles: panels.map((p) => text(p.querySelector("h2"))),
    acCount: document.querySelectorAll(".ac-list .ac").length,
    evidenceCount: document.querySelectorAll(".evidence-mini > div").length,
    gateListText: gateList ? String(gateList.innerText || "") : "",
    gateRows: rows,
    handoverCollapsed: handoverPanel ? handoverPanel.classList.contains("is-collapsed") : false,
    handover: handoverLi ? {
      text: text(handoverLi),
      cls,
      is_ok: clsList.includes("is-ok"),
      is_blocked: clsList.includes("is-blocked"),
      is_corrupt: clsList.includes("is-corrupt"),
    } : null,
  };
})()`;

/** 轮询页面状态直到 check(state) 为真；返回最后的 state。 */
async function waitState(conn, label, expression, check, timeoutMs = 15000) {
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
    ? `（当前 loading=${last.loading} fault=${last.fault ? "有" : "无"} 行数=${(last.rows || last.gateRows || []).length}）`
    : "（页面无状态）";
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr}）` : ""}${detail}`);
}

/** 切到某 Engagement 的 Overview，等新详情加载完成（非 loading、无 fault、meta 含 id、门禁行 3 条）。 */
async function openOverview(conn, id, expandAll = false) {
  await evaluate(conn, `(() => { window.location.hash = ${JSON.stringify(`#/${encodeURIComponent(id)}/overview`)}; return true; })()`);
  let st = await waitState(
    conn, `Overview(${id}) 加载完成`, OVERVIEW_STATE,
    (s) => !s.loading && !s.fault && s.engMeta.includes(id) && s.panelTestIds.includes("module-gates"),
    15000,
  );
  if (expandAll || st.gateRows.length < 3 || st.handoverCollapsed) {
    await evaluate(conn, `(() => {
      const btn = document.querySelector('[data-testid="overview-expand-all-btn"]');
      if (btn && btn.textContent && btn.textContent.includes("展开全部")) btn.click();
    })()`);
    st = await waitState(
      conn, `Overview(${id}) 全部模块展开`, OVERVIEW_STATE,
      (s) => !s.loading && !s.fault && s.engMeta.includes(id) && s.gateRows.length === 3 && !!s.handover,
      15000,
    );
  }
  return st;
}

/** 校验 GATE / SHADOW 门禁区恰有固定三行、标签顺序固定；返回按标签索引的 map。 */
function indexGateRows(state, label) {
  assertTrue(state.gateRows.length === 3, `${label}: GATE / SHADOW 应有 3 条门禁行，实际 ${state.gateRows.length}`);
  const labels = state.gateRows.map((r) => r.label);
  assertTrue(JSON.stringify(labels) === JSON.stringify(GATE_LABELS), `${label}: 门禁行标签不符：${JSON.stringify(labels)}`);
  const out = {};
  for (const row of state.gateRows) out[row.label] = row;
  return out;
}

function viewSummary(state) {
  return {
    gate_rows: state.gateRows.map((r) => ({
      label: r.label,
      status: r.status,
      version: r.version,
      cls: r.cls,
      reasons: r.reasons.slice(0, 260),
      metrics: r.metrics.slice(0, 140),
    })),
    handover: state.handover ? {
      text: state.handover.text.slice(0, 200),
      cls: state.handover.cls,
      is_ok: state.handover.is_ok,
      is_blocked: state.handover.is_blocked,
      is_corrupt: state.handover.is_corrupt,
    } : null,
    next_action: state.commandH2.slice(0, 120),
    panels: state.panelTitles,
    ac_count: state.acCount,
    evidence_count: state.evidenceCount,
  };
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
    list: {},
    views: {},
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

  // ---------- 1) 列表页
  step("打开 /fde/ 列表并等待加载完成");
  await conn.send("Page.navigate", { url: `${cfg.base}/fde/` });
  const listState = await waitState(
    conn, "项目列表加载完成", LIST_STATE,
    (s) => !s.loading && !s.fault && s.rows.length === 4,
    20000,
  );

  step("断言列表页四类 engagement 与「门禁未过」提示");
  const rows = listState.rows;
  const rowOf = (id, title) => rows.find((r) => (title ? r.title === title : r.title.includes(id)));
  const rowReady = rowOf(cfg.ready_id, cfg.ready_title);
  const rowBlocked = rowOf(cfg.blocked_id, cfg.blocked_title);
  const rowCorrupt = rowOf(cfg.corrupt_id, cfg.corrupt_title);
  const rowNone = rowOf(cfg.none_id, cfg.none_title);
  for (const [name, row] of [["ready", rowReady], ["blocked", rowBlocked], ["corrupt", rowCorrupt], ["none", rowNone]]) {
    assertTrue(!!row, `列表页缺少 ${name} 项目行`);
  }
  summary.list = {
    row_titles: rows.map((r) => r.title),
    gate_hints: {
      ready: rowReady.hint, blocked: rowBlocked.hint,
      corrupt: rowCorrupt.hint, none: rowNone.hint,
    },
  };
  const expectedHint = "门禁未过：Discovery / 岗位能力 / 交接演练";
  assertTrue(rowBlocked.hint === expectedHint, `列表 blocked 行门禁提示不符：「${rowBlocked.hint}」`);
  assertTrue(rowCorrupt.hint === expectedHint, `列表 corrupt 行门禁提示不符：「${rowCorrupt.hint}」`);
  assertTrue(!rowReady.hint && !rowReady.next.includes("门禁未过"), "列表 ready 行不应显示「门禁未过」");
  assertTrue(!rowNone.hint && !rowNone.next.includes("门禁未过"), "列表 none 行不应显示「门禁未过」");
  if (cfg.next_action.blocked) {
    assertTrue(rowBlocked.next.includes(cfg.next_action.blocked), `列表 blocked 行 next_action 不符：「${rowBlocked.next}」`);
  }
  if (cfg.next_action.corrupt) {
    assertTrue(rowCorrupt.next.includes(cfg.next_action.corrupt), `列表 corrupt 行 next_action 不符：「${rowCorrupt.next}」`);
  }
  summary.checks.list_four_engagements = true;
  summary.checks.list_blocked_corrupt_show_gate_hint = true;
  summary.checks.list_ready_none_no_gate_hint = true;

  // ---------- 2) ready
  step("打开 ready 的 Overview 并断言三门禁已通过");
  const ready = await openOverview(conn, cfg.ready_id, true);
  const readyRows = indexGateRows(ready, "ready");
  for (const label of GATE_LABELS) {
    const row = readyRows[label];
    assertTrue(row.phase === "ready" && row.status === "已通过", `ready: ${label} 应显示已通过，实际 ${row.status}`);
    assertTrue(hasClass(row.cls, "gate-item--ready"), `ready: ${label} 缺 gate-item--ready 类（${row.cls}）`);
    assertTrue(row.version === "v1", `ready: ${label} 应显示 v1，实际「${row.version}」`);
  }
  assertTrue(!/受阻|损坏|未开始/.test(ready.gateListText), "ready: 门禁区不应出现 受阻/损坏/未开始");
  assertTrue((ready.gateListText.match(/已通过/g) || []).length === 3, "ready: 三门禁状态应恰有 3 个 已通过");
  assertTrue(!!ready.handover, "ready: 交接准备模块缺「交接恢复演练」项");
  assertTrue(ready.handover.text.includes("交接恢复演练（已通过）"), `ready: 交接演练文案不符：「${ready.handover.text}」`);
  assertTrue(ready.handover.is_ok && !ready.handover.is_blocked && !ready.handover.is_corrupt, `ready: 交接演练应为 is-ok（cls=${ready.handover.cls}）`);
  assertTrue(
    ready.commandH2 === "补齐剩余验收证据（当前验收覆盖 50%）",
    `ready: 下一步投影标题应精确匹配验收缺口：「${ready.commandH2}」`,
  );
  summary.checks.ready_all_gates_ready = true;
  summary.checks.ready_handover_is_ok = true;

  // ---------- 3) blocked
  step("打开 blocked 的 Overview 并断言受阻 + 阻塞原因 + 缺失动作");
  const blocked = await openOverview(conn, cfg.blocked_id, true);
  const blockedRows = indexGateRows(blocked, "blocked");
  for (const label of GATE_LABELS) {
    const row = blockedRows[label];
    assertTrue(row.phase === "blocked" && row.status === "受阻", `blocked: ${label} 应显示受阻，实际 ${row.status}`);
    assertTrue(hasClass(row.cls, "gate-item--blocked"), `blocked: ${label} 缺 gate-item--blocked 类（${row.cls}）`);
    assertTrue(!hasClass(row.cls, "gate-item--ready"), `blocked: ${label} 不应带 gate-item--ready`);
  }
  assertTrue(!/已通过|损坏|未开始/.test(blocked.gateListText), "blocked: 门禁区不应出现 已通过/损坏/未开始");
  assertTrue(cfg.blocked_markers.length > 0, "blocked: stdin 未提供 blocked_markers");
  for (const marker of cfg.blocked_markers) {
    assertTrue(blocked.gateListText.includes(marker), `blocked: 门禁区缺少阻塞原因 ${marker}`);
  }
  for (const action of cfg.handover_missing_actions) {
    assertTrue(blockedRows["交接演练"].reasons.includes(`missing_action:${action}`), `blocked: 交接演练行缺 missing_action:${action}`);
  }
  assertTrue(!!blocked.handover, "blocked: 交接准备模块缺「交接恢复演练」项");
  assertTrue(blocked.handover.text.includes("交接恢复演练（受阻）"), `blocked: 交接演练文案不符：「${blocked.handover.text}」`);
  if (cfg.handover_missing_actions.length) {
    assertTrue(blocked.handover.text.includes(`缺动作 ${cfg.handover_missing_actions.join("、")}`), `blocked: 交接准备未显示缺失动作：「${blocked.handover.text}」`);
  }
  assertTrue(blocked.handover.is_blocked && !blocked.handover.is_ok, `blocked: 交接演练应为 is-blocked 且非 is-ok（cls=${blocked.handover.cls}）`);
  assertTrue(
    blocked.commandH2 === "补齐剩余验收证据（当前验收覆盖 50%）",
    `blocked: 下一步投影标题应精确匹配验收缺口：「${blocked.commandH2}」`,
  );
  assertTrue(blocked.acCount >= 1 && blocked.evidenceCount >= 1, "blocked: 概述其它模块未正常显示（验收标准 / 近期证据）");
  assertTrue(blocked.panelTestIds.includes("module-acceptance") && blocked.panelTestIds.includes("module-evidence-mini"), "blocked: 概述模块不完整");
  summary.checks.blocked_all_blocked_with_reasons = true;
  summary.checks.blocked_handover_not_ok = true;
  summary.checks.blocked_overview_intact = true;

  // ---------- 4) corrupt
  step("打开 corrupt 的 Overview 并断言损坏 + 门禁文件损坏");
  const corrupt = await openOverview(conn, cfg.corrupt_id, true);
  const corruptRows = indexGateRows(corrupt, "corrupt");
  for (const label of GATE_LABELS) {
    const row = corruptRows[label];
    assertTrue(row.phase === "corrupt" && row.status === "损坏", `corrupt: ${label} 应显示损坏，实际 ${row.status}`);
    assertTrue(hasClass(row.cls, "gate-item--corrupt"), `corrupt: ${label} 缺 gate-item--corrupt 类（${row.cls}）`);
    assertTrue(!hasClass(row.cls, "gate-item--ready"), `corrupt: ${label} 不应带 gate-item--ready`);
    assertTrue(row.reasons.includes("门禁文件损坏") && row.reasons.includes("gate_file_corrupt"), `corrupt: ${label} 未显示损坏原因：「${row.reasons}」`);
  }
  assertTrue(!/已通过|受阻|未开始/.test(corrupt.gateListText), "corrupt: 门禁区不应出现 已通过/受阻/未开始");
  assertTrue(!!corrupt.handover, "corrupt: 交接准备模块缺「交接恢复演练」项");
  assertTrue(corrupt.handover.text.includes("交接恢复演练（损坏）") && corrupt.handover.text.includes("门禁文件损坏"), `corrupt: 交接演练文案不符：「${corrupt.handover.text}」`);
  assertTrue(corrupt.handover.is_corrupt && !corrupt.handover.is_ok, `corrupt: 交接演练应为 is-corrupt 且非 is-ok（cls=${corrupt.handover.cls}）`);
  assertTrue(!corrupt.fault, "corrupt: Overview 出现连接错误");
  assertTrue(
    corrupt.commandH2 === "补齐剩余验收证据（当前验收覆盖 50%）",
    `corrupt: 下一步投影标题应精确匹配验收缺口：「${corrupt.commandH2}」`,
  );
  assertTrue(corrupt.acCount >= 1 && corrupt.panelTestIds.includes("module-gates") && corrupt.panelTestIds.includes("module-handover"), "corrupt: 页面疑似白屏 / 模块缺失");
  summary.checks.corrupt_all_corrupt_no_ready = true;
  summary.checks.corrupt_handover_not_ok = true;
  summary.checks.corrupt_not_blank = true;

  // ---------- 5) none
  step("打开 none 的 Overview 并断言未开始 / 未生成，绝不通过");
  const none = await openOverview(conn, cfg.none_id, true);
  const noneRows = indexGateRows(none, "none");
  for (const label of GATE_LABELS) {
    const row = noneRows[label];
    assertTrue(row.phase === "none" && row.status === "未开始", `none: ${label} 应显示未开始，实际 ${row.status}`);
    assertTrue(hasClass(row.cls, "gate-item--none"), `none: ${label} 缺 gate-item--none 类（${row.cls}）`);
    assertTrue(row.reasons.includes("未生成") && row.reasons.includes("未开始"), `none: ${label} 未显示未开始/未生成：「${row.reasons}」`);
    assertTrue(row.version === "", `none: ${label} 不应显示版本号（「${row.version}」）`);
  }
  assertTrue(!/已通过|受阻|损坏/.test(none.gateListText), "none: 门禁区不应出现 已通过/受阻/损坏");
  assertTrue(!!none.handover, "none: 交接准备模块缺「交接恢复演练」项");
  assertTrue(none.handover.text.includes("交接恢复演练（未开始）") && none.handover.text.includes("未开始 / 未生成"), `none: 交接演练文案不符：「${none.handover.text}」`);
  assertTrue(!none.handover.is_ok && !none.handover.is_blocked && !none.handover.is_corrupt, `none: 交接演练不应带状态类（cls=${none.handover.cls}）`);
  assertTrue(
    none.commandH2 === "补齐剩余验收证据（当前验收覆盖 50%）",
    `none: 下一步投影标题应精确匹配验收缺口：「${none.commandH2}」`,
  );
  summary.checks.none_not_started_no_ready = true;
  summary.checks.none_handover_not_ok = true;

  summary.views = {
    ready: viewSummary(ready), blocked: viewSummary(blocked),
    corrupt: viewSummary(corrupt), none: viewSummary(none),
  };

  // ---------- 6) token 不进 URL / JS 与 console 错误汇总
  if (cfg.token) {
    step("断言 URL 不含 token");
    const urlClean = await evaluate(conn, `((t) => !String(window.location.href).includes(t))(${JSON.stringify(cfg.token)})`);
    assertTrue(urlClean === true, "URL 中出现 token（契约违约）");
  }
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
  // 防御：summary 任何位置都不得含 raw token（若含则报错但不打印内容）。
  if (cfg.token && JSON.stringify(summary).includes(cfg.token)) {
    throw new Error("summary 含敏感值（已隐藏，不输出）");
  }
  console.log(JSON.stringify(summary));
}

const watchdog = setTimeout(() => {
  console.error(`[fde-gates-e2e] 总体超时（${OVERALL_TIMEOUT_MS}ms，步骤：${redact(currentStep)}）`);
  cleanupSync();
  process.exit(4);
}, Math.max(5000, OVERALL_TIMEOUT_MS));

try {
  await main();
} catch (error) {
  const msg = redact(error && error.message ? error.message : String(error));
  console.error(`[fde-gates-e2e] 失败（步骤：${redact(currentStep)}）：${msg}`);
  process.exitCode = error instanceof StartError ? 1 : 2;
} finally {
  clearTimeout(watchdog);
  await cleanup();
}
