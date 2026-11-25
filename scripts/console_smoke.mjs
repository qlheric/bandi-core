#!/usr/bin/env node
/**
 * 控制台浏览器冒烟（零依赖，Chrome CDP）。
 *
 * 用法：
 *   node scripts/console_smoke.mjs
 *   node scripts/console_smoke.mjs --shots-dir var/console-smoke
 *   CHROME_PATH="C:\...\chrome.exe" node scripts/console_smoke.mjs
 *
 * 退出码：0 = 通过；1 = 启动/连接失败；2 = 断言或 JS 异常。
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, rmSync, writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const argv = process.argv.slice(2);
const opt = (name, fallback = "") => {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : fallback;
};
const BASE = opt("--base-url", "http://127.0.0.1:18086/");
const SHOTS = opt("--shots-dir", "");
const PORT = Number(opt("--port", String(9400 + Math.floor(Math.random() * 400))));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const chromeCandidates = [
  process.env.CHROME_PATH,
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
].filter(Boolean);
const chrome = chromeCandidates.find((p) => existsSync(p));
if (!chrome) {
  console.error("找不到 Chrome/Edge；请设 CHROME_PATH 指向浏览器可执行文件。");
  process.exit(1);
}

const profile = mkdtempSync(join(tmpdir(), "bandi-console-smoke-"));
const debug = `http://127.0.0.1:${PORT}`;
let proc = null;
let ws = null;
let nextId = 0;
const pending = new Map();
const jsErrors = [];
let loaded = false;

async function waitJson(path, timeoutMs = 12000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(debug + path);
      if (res.ok) return await res.json();
    } catch (_) {}
    await sleep(250);
  }
  throw new Error(`CDP ${path} 未就绪`);
}

async function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const out = await send("Runtime.evaluate", {
    expression, returnByValue: true, awaitPromise: true,
  });
  if (out.exceptionDetails) {
    throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text || "evaluate failed");
  }
  return out.result?.value;
}

async function screenshot(name) {
  if (!SHOTS) return;
  const out = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  writeFileSync(join(SHOTS, `${name}.png`), Buffer.from(out.data, "base64"));
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function main() {
  if (SHOTS) mkdirSync(SHOTS, { recursive: true });
  proc = spawn(chrome, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    `--user-data-dir=${profile}`, `--remote-debugging-port=${PORT}`, "about:blank",
  ], { stdio: "ignore", windowsHide: true });
  const target = (await waitJson("/json/list")).find((t) => t.type === "page");
  if (!target) throw new Error("没有可用的浏览器 page target");

  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(event.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error)));
      else resolve(msg.result);
    }
    if (msg.method === "Page.loadEventFired") loaded = true;
    if (msg.method === "Runtime.exceptionThrown") {
      const d = msg.params.exceptionDetails || {};
      jsErrors.push(String(d.exception?.description || d.text || "exception"));
    }
  });

  await send("Page.enable");
  await send("Runtime.enable");
  await send("Log.enable");
  await send("Emulation.setDeviceMetricsOverride", {
    width: 1440, height: 1100, deviceScaleFactor: 1, mobile: false,
  });
  await send("Page.addScriptToEvaluateOnNewDocument", {
    source: `window.__smokeErrors = [];
      window.addEventListener("unhandledrejection", (e) => window.__smokeErrors.push(String(e.reason && (e.reason.stack || e.reason) || "rejection")));
      window.addEventListener("error", (e) => window.__smokeErrors.push(String(e.error && (e.error.stack || e.error) || e.message || "error")));`,
  });
  await send("Page.navigate", { url: BASE });
  for (let i = 0; i < 40 && !loaded; i += 1) await sleep(200);
  await sleep(2000);

  const initial = await evaluate(`(() => ({
    title: document.title,
    tabs: document.querySelectorAll(".tab").length,
    active: document.querySelector(".pane.is-active")?.id || null,
    board: Boolean(document.querySelector("#board")),
    taskButton: Boolean(document.querySelector("#btn-task-new")),
    modules: [...document.scripts].map((s) => s.src).filter(Boolean)
  }))()`);
  assert(initial.title.includes("班底控制台"), "页面标题不对");
  assert(initial.tabs >= 8, "页签数量不足");
  assert(initial.board && initial.taskButton, "核心控件缺失");
  assert(initial.modules.some((s) => s.includes("/console.js")), "console.js 未加载");
  await screenshot("01-cockpit");

  await evaluate(`document.querySelector('[data-tab="board"]')?.click()`);
  await sleep(2200);
  const board = await evaluate(`(() => ({
    active: document.querySelector(".pane.is-active")?.id || null,
    html: (document.querySelector("#board")?.innerHTML || "").length,
    note: document.querySelector("#board-note")?.textContent || "",
    busy: document.querySelector("#board")?.getAttribute("aria-busy"),
    errors: window.__smokeErrors || []
  }))()`);
  assert(board.active === "pane-board", "没有切到业务页");
  assert(board.html > 100, "业务看板没有渲染内容");
  assert(board.busy === "false", "业务看板仍在 busy");
  await screenshot("02-board");

  await evaluate(`document.querySelector(".bcard")?.click()`);
  await sleep(600);
  const taskDrawer = await evaluate(`(() => ({
    open: document.querySelector("#drawer")?.classList.contains("is-open") || false,
    title: document.querySelector("#drawer-title")?.textContent || "",
    text: (document.querySelector("#drawer-body")?.innerText || "").slice(0, 500)
  }))()`);
  assert(taskDrawer.open && taskDrawer.text.includes("当前状态"), "任务详情抽屉没有内容");
  await screenshot("03-task-detail");
  await evaluate(`document.querySelector("#drawer-close")?.click()`);
  await sleep(200);

  await evaluate(`document.querySelector("#btn-task-new")?.click()`);
  await sleep(350);
  const drawer = await evaluate(`(() => ({
    open: document.querySelector("#drawer")?.classList.contains("is-open") || false,
    title: document.querySelector("#drawer-title")?.textContent || "",
    form: Boolean(document.querySelector("#task-form"))
  }))()`);
  assert(drawer.open && drawer.form, "任务创建抽屉没有打开");
  await screenshot("03b-task-create");
  await evaluate(`document.querySelector("#drawer-close")?.click()`);
  await sleep(200);

  await evaluate(`document.querySelector('[data-tab="theater"]')?.click()`);
  await sleep(2200);
  const theater = await evaluate(`(() => ({
    active: document.querySelector(".pane.is-active")?.id || null,
    canvas: Boolean(document.querySelector("#theater-canvas canvas")),
    fallback: document.querySelector("#theater-fallback")?.hidden === false,
    fallbackText: document.querySelector("#theater-fallback")?.textContent || ""
  }))()`);
  assert(theater.active === "pane-theater", "没有切到全局页");
  assert(theater.canvas, "3D canvas 未出现");
  await screenshot("04-theater");

  const errors = [...jsErrors, ...((await evaluate(`window.__smokeErrors || []`)) || [])];
  console.log(JSON.stringify({ initial, board, taskDrawer, drawer, theater, errors }, null, 2));
  if (errors.length) process.exitCode = 2;
}

try {
  await main();
} catch (error) {
  console.error(error.stack || String(error));
  process.exitCode = 3;
} finally {
  try { ws?.close(); } catch (_) {}
  if (proc?.pid) {
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(proc.pid), "/T", "/F"], { stdio: "ignore" });
    } else {
      try { proc.kill("SIGKILL"); } catch (_) {}
    }
  }
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
}
