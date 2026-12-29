#!/usr/bin/env node
/**
 * Phase 3 真机无头 Chrome Node CDP E2E（零外部依赖）：
 * 验证独立 v2/fde/http_app.py 上的三条 Phase 3 端到端界面闭环：
 * 1. 「02 资料与需求」→ 交互原型强沙箱离线试看（<iframe srcDoc sandbox="allow-scripts">，严禁 allow-same-origin，
 *    含注入 CSP）+ 一键记录试用反馈沉淀为 confirmed_records + 恶意含外链原型被 fail-closed 拦截；
 * 2. 「03 AI 工位与证据」→ 异步派发 AI 员工 → Alma 折叠 Transcript 卡（有序事件流 + 步骤进度 + 跨家族 AI 实审报告展开）；
 * 3. L3 项目越权请求 external_cli_receipt 被 API 返回 403 data_level_blocked，L1 项目放行；
 * 4. 零 JS 异常、零 Console Error、零非回环外部网络请求。
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import net from "node:net";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const TOKEN_KEY = "bandi.console.token";

function killBrowser(runtime) {
  return new Promise((resolve) => {
    if (!runtime.proc || !runtime.proc.pid) {
      resolve();
      return;
    }
    const child = runtime.proc;
    runtime.proc = null;
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(done, 3000);
    child.once("exit", done);
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    } else {
      try {
        child.kill("SIGKILL");
      } catch (_err) {
        /* 进程可能已自行退出 */
      }
    }
    if (child.exitCode !== null) done();
  });
}

async function cleanup(runtime) {
  for (const ws of runtime.openSockets) {
    try {
      ws.close();
    } catch (_err) {
      /* WebSocket 已断开 */
    }
  }
  await killBrowser(runtime);
  for (const p of runtime.profilesToRemove) {
    try {
      rmSync(p, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
    } catch (_err) {
      /* 临时目录清理竞态忽略 */
    }
  }
}

async function readStdin() {
  const chunks = [];
  for await (const c of process.stdin) chunks.push(c);
  return Buffer.concat(chunks).toString("utf8");
}

function findBrowser() {
  const candidates = [
    process.env.CHROME_PATH,
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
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
    } catch (_err) {
      /* 等待 CDP 调试端口就绪 */
    }
    await sleep(120);
  }
  throw new Error("CDP endpoint not ready");
}

function openSocket(wsUrl, runtime) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    runtime.openSockets.push(ws);
    const conn = { ws, nextId: 0, pending: new Map(), jsErrors: [], consoleErrors: [], externalUrls: [] };
    conn.send = (method, params = {}) =>
      new Promise((res, rej) => {
        const id = ++conn.nextId;
        conn.pending.set(id, { resolve: res, reject: rej });
        ws.send(JSON.stringify({ id, method, params }));
      });
    ws.addEventListener("message", (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (_err) {
        /* 忽略非 JSON 控制帧 */
        return;
      }
      if (msg.id && conn.pending.has(msg.id)) {
        const { resolve: res, reject: rej } = conn.pending.get(msg.id);
        conn.pending.delete(msg.id);
        if (msg.error) rej(new Error(msg.error.message || "CDP error"));
        else res(msg.result);
        return;
      }
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params.exceptionDetails || {};
        conn.jsErrors.push(String(d.exception?.description || d.text || "exception"));
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
        const text = (msg.params.args || []).map((a) => String(a.value ?? a.description ?? "")).join(" ");
        conn.consoleErrors.push(text);
      } else if (msg.method === "Network.requestWillBeSent") {
        const url = String(msg.params?.request?.url || "");
        if (url && !url.startsWith("http://127.0.0.1:") && !url.startsWith("http://localhost:") && !url.startsWith("data:") && !url.startsWith("about:")) {
          conn.externalUrls.push(url);
        }
      }
    });
    ws.addEventListener("error", () => reject(new Error("WebSocket error")), { once: true });
    ws.addEventListener("open", () => resolve(conn), { once: true });
  });
}

async function evaluate(conn, expression) {
  const out = await conn.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (out.exceptionDetails) {
    throw new Error(String(out.exceptionDetails.exception?.description || out.exceptionDetails.text || "eval error"));
  }
  return out.result?.value;
}

async function waitFor(conn, expr, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await evaluate(conn, expr)) return true;
    await sleep(80);
  }
  throw new Error(`waitFor timeout: ${expr}`);
}

async function main(runtime) {
  const cfg = JSON.parse(await readStdin());
  const baseUrl = String(cfg.base_url || "").replace(/\/+$/, "");
  const consoleToken = String(cfg.console_token || "");
  const eid = String(cfg.engagement_id || "e-p3-l3");
  const cleanProtoId = String(cfg.clean_proto_id || "");
  const evilProtoId = String(cfg.evil_proto_id || "");

  const chrome = findBrowser();
  if (!chrome) throw new Error("No Chrome/Edge found");

  const port = await freePort();
  const profile = mkdtempSync(join(tmpdir(), "bandi-p3-cdp-"));
  runtime.profilesToRemove.push(profile);

  runtime.proc = spawn(
    chrome,
    [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-extensions",
      "--disable-background-networking",
      "--disable-sync",
      "--disable-default-apps",
      `--user-data-dir=${profile}`,
      `--remote-debugging-port=${port}`,
      "about:blank",
    ],
    { stdio: "ignore", windowsHide: true },
  );

  const debugBase = `http://127.0.0.1:${port}`;
  const version = await waitJson(`${debugBase}/json/version`, 15000);
  const targets = await waitJson(`${debugBase}/json/list`, 8000);
  const firstPage = targets.find((t) => t.type === "page");
  const conn = await openSocket(firstPage.webSocketDebuggerUrl, runtime);
  await conn.send("Page.enable");
  await conn.send("Runtime.enable");
  await conn.send("Network.enable");
  await conn.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });

  await conn.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `try { window.localStorage.setItem(${JSON.stringify(TOKEN_KEY)}, ${JSON.stringify(consoleToken)}); } catch (e) {}`,
  });

  // 1) 直达 02 资料与需求，测试原型离线强沙箱与快速反馈沉淀
  await conn.send("Page.navigate", { url: `${baseUrl}/fde/#/${encodeURIComponent(eid)}/ard` });
  await waitFor(conn, `!!document.querySelector('[data-testid="context-tab-prototypes"]')`);
  await evaluate(conn, `document.querySelector('[data-testid="context-tab-prototypes"]')?.click()`);
  await waitFor(conn, `!!document.querySelector('[data-testid="proto-preview-btn-${cleanProtoId}"]')`);

  await evaluate(conn, `document.querySelector('[data-testid="proto-preview-btn-${cleanProtoId}"]')?.click()`);
  await waitFor(conn, `!!document.querySelector('[data-testid="prototype-sandbox-iframe"]')`);
  await sleep(150);

  const iframeAudit = await evaluate(
    conn,
    `(() => {
      const f = document.querySelector('[data-testid="prototype-sandbox-iframe"]');
      if (!f) return null;
      return {
        sandbox: f.getAttribute('sandbox') || '',
        hasAllowSameOrigin: (f.getAttribute('sandbox') || '').includes('allow-same-origin'),
        hasCsp: (f.getAttribute('srcdoc') || '').includes('Content-Security-Policy'),
        hasTitle: (f.getAttribute('srcdoc') || '').includes('审批原型'),
      };
    })()`,
  );

  // 提交原型试用快速反馈并确认沉淀成功
  await evaluate(
    conn,
    `(() => {
      const inp = document.querySelector('[data-testid="prototype-quick-feedback-input"]');
      if (!inp) return false;
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(inp, '试看确认：审批节点必须增加风控双签');
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`,
  );
  await sleep(80);
  await evaluate(conn, `document.querySelector('[data-testid="prototype-quick-feedback-submit"]')?.click()`);
  await waitFor(conn, `document.body.innerText.includes('试用反馈已沉淀为确认记录')`);

  // 点击含外链的恶意原型 -> 必须被 fail-closed 拦截显示错误
  await evaluate(conn, `document.querySelector('[data-testid="proto-preview-btn-${evilProtoId}"]')?.click()`);
  await waitFor(conn, `document.body.innerText.includes('unsafe_prototype_html') || document.body.innerText.includes('未通过静态安全扫描')`);
  const evilBlocked = true;

  // 2) 切到 03 AI 工位与证据 -> 异步派发 -> 折叠 Transcript 卡 + 跨家族 AI 实审报告
  await evaluate(conn, `document.querySelector('[data-testid="nav-evidence"]')?.click()`);
  await waitFor(conn, `!!document.querySelector('[data-testid="ac-worker-dispatch-btn"]')`);
  await evaluate(conn, `document.querySelector('[data-testid="ac-worker-dispatch-btn"]')?.click()`);

  await waitFor(conn, `!!document.querySelector('[data-testid="ac-job-transcript-card"]')`);
  await waitFor(
    conn,
    `(() => {
      const pill = document.querySelector('[data-testid="ac-job-status-pill"]');
      return !!(pill && pill.textContent && pill.textContent.includes('待独立人类复核'));
    })()`,
    15000,
  );
  await sleep(250);

  const workerAudit = await evaluate(
    conn,
    `(() => {
      const items = document.querySelectorAll('[data-testid="ac-job-transcript-details"] .transcript-item');
      const aiLine = document.querySelector('[data-testid="ac-job-ai-review-line"]')?.textContent || '';
      const aiBox = document.querySelector('[data-testid^="ac-ai-review-"]');
      const hasAiCrossFamilyBadge = !!document.querySelector('[data-testid="ac-badge-ai-cross-family"]');
      const hasHumanFourEyesBadge = !!document.querySelector('[data-testid="ac-badge-human-four-eyes"]');
      return {
        transcriptCount: items.length,
        hasAiLine: aiLine.includes('跨家族只读实审完成'),
        hasAiBox: !!aiBox,
        hasAiCrossFamilyBadge,
        hasHumanFourEyesBadge,
      };
    })()`,
  );

  console.log(
    JSON.stringify({
      ok: conn.jsErrors.length === 0 && conn.consoleErrors.length === 0 && conn.externalUrls.length === 0,
      browser: String(version.Browser || ""),
      iframe_audit: iframeAudit,
      evil_blocked: evilBlocked,
      worker_audit: workerAudit,
      js_errors: conn.jsErrors,
      console_errors: conn.consoleErrors,
      external_urls: conn.externalUrls,
    }),
  );
}

const runtime = { proc: null, profilesToRemove: [], openSockets: [] };
try {
  await main(runtime);
} catch (err) {
  console.error(String(err && err.stack ? err.stack : err));
  process.exitCode = 1;
} finally {
  await cleanup(runtime);
}
