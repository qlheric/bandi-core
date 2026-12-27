#!/usr/bin/env node
/**
 * v3.4.0 双前端（fde-ui + fde-portal）真实 Chromium CDP 视觉、CLS、移动端防溢出与新工位闭环审计脚本。
 *
 * 零外部依赖，自启隔离临时 Uvicorn 服务、注入合成数据、跑真实 Chromium/Edge Headless CDP：
 * 1. fde-ui 桌面 (1440x900)：首屏 CLS、极简引导 ↔ 专家全量白话文案切换、进入「全局治理」OpsObservabilityPanel
 *    实测 4 个 Tab（HA 备份演练 / MCP 2026 审计台 / Rust Edge 诊断包导出 / 系统索引重建）、3s 静置零主区变更；
 * 2. fde-ui 移动端 (390x844)：零横向溢出 (scrollWidth <= clientWidth)、零 JS/Console 错误；
 * 3. fde-portal 桌面 (1440x900) + 移动端 (390x844)：一次性邀请兑换、零横向溢出、零外部网络请求、零 JS 错误。
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import net from "node:net";
import crypto from "node:crypto";

const REPO_ROOT = resolve(import.meta.dirname, "..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function findBrowser() {
  const candidates = [
    process.env.CHROME_PATH,
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p)) || "";
}

function freePort() {
  return new Promise((res, rej) => {
    const s = net.createServer();
    s.unref();
    s.on("error", rej);
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
  });
}

function killProc(proc) {
  if (!proc || !proc.pid) return;
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/PID", String(proc.pid), "/T", "/F"], { stdio: "ignore" });
  } else {
    try {
      proc.kill("SIGKILL");
    } catch (_e) {
      /* already exited */
    }
  }
}

async function waitUrl(url, timeoutMs = 25000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(url);
      if (r.ok) return true;
    } catch (_e) {
      /* booting */
    }
    await sleep(200);
  }
  throw new Error(`Timeout waiting for ${url}`);
}

async function openCdp(cdpPort, sockets) {
  const deadline = Date.now() + 15000;
  let targets = [];
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
      if (r.ok) {
        targets = await r.json();
        if (targets.some((t) => t.type === "page" && t.webSocketDebuggerUrl)) break;
      }
    } catch (_e) {
      /* booting */
    }
    await sleep(150);
  }
  const page = targets.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
  if (!page) throw new Error("No CDP page target found");

  return new Promise((resolvePromise, reject) => {
    const ws = new WebSocket(page.webSocketDebuggerUrl);
    sockets.push(ws);
    const conn = {
      ws,
      id: 0,
      pending: new Map(),
      jsErrors: [],
      consoleErrors: [],
      externalUrls: [],
    };
    conn.send = (method, params = {}) =>
      new Promise((res, rej) => {
        const id = ++conn.id;
        conn.pending.set(id, { res, rej });
        ws.send(JSON.stringify({ id, method, params }));
      });
    ws.addEventListener("message", (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (_e) {
        return;
      }
      if (msg.id && conn.pending.has(msg.id)) {
        const { res, rej } = conn.pending.get(msg.id);
        conn.pending.delete(msg.id);
        if (msg.error) rej(new Error(msg.error.message || "CDP error"));
        else res(msg.result);
        return;
      }
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params?.exceptionDetails || {};
        conn.jsErrors.push(String(d.exception?.description || d.text || "js_error"));
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params?.type === "error") {
        const txt = (msg.params.args || []).map((a) => String(a.value ?? a.description ?? "")).join(" ");
        conn.consoleErrors.push(txt);
      } else if (msg.method === "Network.requestWillBeSent") {
        const u = String(msg.params?.request?.url || "");
        if (
          u &&
          !u.startsWith("http://127.0.0.1:") &&
          !u.startsWith("http://localhost:") &&
          !u.startsWith("data:") &&
          !u.startsWith("blob:") &&
          !u.startsWith("about:")
        ) {
          conn.externalUrls.push(u);
        }
      }
    });
    ws.addEventListener("error", () => reject(new Error("CDP WS error")), { once: true });
    ws.addEventListener("open", () => resolvePromise(conn), { once: true });
  });
}

async function evalJs(conn, expression) {
  const out = await conn.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (out.exceptionDetails) {
    throw new Error(String(out.exceptionDetails.exception?.description || out.exceptionDetails.text || "eval_error"));
  }
  return out.result?.value;
}

async function waitForSelector(conn, selector, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const found = await evalJs(conn, `Boolean(document.querySelector(${JSON.stringify(selector)}))`);
    if (found) return;
    await sleep(120);
  }
  throw new Error(`Selector not found: ${selector}`);
}

async function main() {
  const browserPath = findBrowser();
  if (!browserPath) {
    console.error("No Chromium/Edge binary found");
    process.exit(2);
  }

  const tmpRoot = mkdtempSync(join(tmpdir(), "bandi-v34-cdp-"));
  const dataDir = join(tmpRoot, "data");
  const profileDir = join(tmpRoot, "chrome-profile");
  const token = `v34-cdp-${crypto.randomBytes(12).toString("hex")}`;
  const serverPort = await freePort();
  const cdpPort = await freePort();
  const baseUrl = `http://127.0.0.1:${serverPort}`;

  const pyExe = join(REPO_ROOT, ".venv", "Scripts", "python.exe");
  const pythonBin = existsSync(pyExe) ? pyExe : "python";
  const serverEnv = {
    ...process.env,
    BANDI_CONSOLE_TOKEN: token,
    BANDI_STORAGE_BACKEND: "file",
    PORTAL_COOKIE_SECURE: "0",
    PYTHONUTF8: "1",
  };
  delete serverEnv.HTTP_PROXY;
  delete serverEnv.HTTPS_PROXY;
  delete serverEnv.ALL_PROXY;

  const serverProc = spawn(
    pythonBin,
    [join(REPO_ROOT, "scripts", "fde_server.py"), "--host", "127.0.0.1", "--port", String(serverPort), "--data-dir", dataDir, "--no-open"],
    { cwd: REPO_ROOT, env: serverEnv, stdio: "ignore" }
  );

  let browserProc = null;
  const sockets = [];
  try {
    await waitUrl(`${baseUrl}/readyz`);

    // 注入合成交付项目 + 锁定 ARD + 证据 + 发布门户快照 + 一次性客户邀请 + MCP 提案留痕
    const hdrs = { "Content-Type": "application/json", "X-Console-Token": token };
    const mustPost = async (path, payload, extraHdrs = {}) => {
      const resp = await fetch(`${baseUrl}${path}`, {
        method: "POST",
        headers: { ...hdrs, ...extraHdrs },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(`Seed POST ${path} failed (${resp.status}): ${JSON.stringify(data)}`);
      return data;
    };
    const eid = "eng-v34-cdp";
    await mustPost("/api/fde/engagements", {
      tenant_id: "t-cdp",
      engagement_id: eid,
      customer: "视觉验收合成客户",
      title: "v3.4 零黑话双端体验验收",
      data_level: "L2",
    });
    await mustPost(`/api/fde/engagements/${eid}/ards`, {
      problem: "验证双前端动效与响应式防溢出",
      scope: "前端全链路接线",
      non_goals: ["不连外网"],
      acceptance: [
        {
          ac_id: "AC-1",
          statement: "主端与客户门户零横向溢出且交互流畅",
          verification: "cdp_visual_audit",
          owner: "fde-ux",
          csa_risk_tier: "direct_gxp_high",
        },
      ],
    });
    await mustPost(`/api/fde/engagements/${eid}/ards/1/lock`, {});
    await mustPost(`/api/fde/engagements/${eid}/evidence`, {
      evidence_id: "ev-cdp-01",
      ac_ids: ["AC-1"],
      kind: "eval_report",
      ref: "reports/cdp-eval.json",
      sha256: "a".repeat(64),
    });
    await mustPost(`/api/fde/engagements/${eid}/evidence/ev-cdp-01/visibility`, {
      visibility: "client",
      actor_email: "fde@cdp.example",
    });
    await mustPost(`/api/fde/engagements/${eid}/portal/publish`, { published_by: "fde@cdp.example" });
    const invRes = await mustPost(`/api/fde/engagements/${eid}/invites`, {
      email: "client@cdp.example",
      name: "王验收",
      role: "client_approver",
    });
    const portalInviteToken =
      invRes.token ||
      invRes.raw_token ||
      (invRes.invite_url ? new URL(invRes.invite_url).searchParams.get("token") : "");
    if (!portalInviteToken) throw new Error(`Missing invite token: ${JSON.stringify(invRes)}`);

    // 触发 1 条受控 MCP 2026 Elicitation 提案让审计台有真实数据
    await mustPost(
      "/mcp",
      {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: {
          name: "bandi_propose_delivery_action",
          arguments: { engagement_id: eid, action_type: "request_go_live_review", summary: "CDP 审计台测试提案" },
        },
      },
      { "Mcp-Method": "tools/call", "Mcp-Name": "bandi_propose_delivery_action" }
    );

    browserProc = spawn(
      browserPath,
      [
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        `--remote-debugging-port=${cdpPort}`,
        `--user-data-dir=${profileDir}`,
        "--window-size=1440,900",
        "about:blank",
      ],
      { stdio: "ignore" }
    );

    const conn = await openCdp(cdpPort, sockets);
    await conn.send("Page.enable");
    await conn.send("Runtime.enable");
    await conn.send("Network.enable");

    // 注入 CLS 观察器（记录首屏 CLS 与每个偏移元素以便精准定位）
    await conn.send("Page.addScriptToEvaluateOnNewDocument", {
      source: `
        window.__bandiCls = 0;
        window.__bandiClsEntries = [];
        try {
          new PerformanceObserver((list) => {
            for (const entry of list.getEntries()) {
              if (!entry.hadRecentInput) {
                window.__bandiCls += entry.value;
                const nodes = (entry.sources || []).map((s) => s.node ? (s.node.className || s.node.tagName) : '').filter(Boolean);
                window.__bandiClsEntries.push({ v: Number(entry.value.toFixed(4)), nodes });
              }
            }
          }).observe({ type: 'layout-shift', buffered: true });
        } catch (_e) {}
      `,
    });

    // 1) 登录 fde-ui（通过 HttpOnly Cookie 会话接口，不在 localStorage 存明文）
    await conn.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await conn.send("Page.navigate", { url: `${baseUrl}/` });
    await waitForSelector(conn, '[data-testid="topbar-uimode-btn"]');
    const loginOk = await evalJs(
      conn,
      `fetch('/api/fde/auth/session-login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: ${JSON.stringify(token)} })
      }).then(r => r.ok)`
    );
    if (!loginOk) throw new Error("fde-ui session-login failed");

    await conn.send("Page.reload", { ignoreCache: true });
    await waitForSelector(conn, '[data-testid="topbar-uimode-btn"]');
    await sleep(600);
    const firstPaintCls = await evalJs(conn, `Number((window.__bandiCls || 0).toFixed(4))`);
    const firstPaintSources = await evalJs(conn, `window.__bandiClsEntries.slice()`);
    // 重置计数以隔离交互操作前后的偏移（注：JS .click() 在 Chromium 中不置 hadRecentInput=true）
    await evalJs(conn, `window.__bandiCls = 0; window.__bandiClsEntries = [];`);

    const guidedSub = await evalJs(conn, `document.querySelector('.page-head p')?.textContent?.trim() || ''`);
    // 切换到专家全量，验证白话/专家副标题真实切换
    await evalJs(conn, `document.querySelector('[data-testid="topbar-uimode-btn"]').click()`);
    await sleep(250);
    const expertSub = await evalJs(conn, `document.querySelector('.page-head p')?.textContent?.trim() || ''`);
    const uiModeSwitched = guidedSub !== expertSub && guidedSub.includes("3 分钟开箱");

    // 切回极简引导并进入「全局治理」实测 OpsObservabilityPanel 4 个 Tab
    await evalJs(conn, `document.querySelector('[data-testid="topbar-uimode-btn"]').click()`);
    await evalJs(conn, `document.querySelector('[data-testid="nav-governance"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-observability-panel"]');

    // Tab 1: 一键备份 + 沙箱恢复演练
    await evalJs(conn, `document.querySelector('[data-testid="ops-run-backup-btn"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-backup-result"]');
    const backupText = await evalJs(conn, `document.querySelector('[data-testid="ops-backup-result"]').textContent`);

    // Tab 2: MCP 2026 审计台
    await evalJs(conn, `document.querySelector('[data-testid="ops-tab-mcp"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-pane-mcp"]');
    await sleep(400);
    const mcpPaneText = await evalJs(conn, `document.querySelector('[data-testid="ops-pane-mcp"]').textContent`);

    // Tab 3: Edge 支持包导出
    await evalJs(conn, `document.querySelector('[data-testid="ops-tab-edge"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-export-support-bundle-btn"]');
    await evalJs(conn, `document.querySelector('[data-testid="ops-export-support-bundle-btn"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-support-bundle-result"]');
    const sbText = await evalJs(conn, `document.querySelector('[data-testid="ops-support-bundle-result"]').textContent`);

    // Tab 4: 系统索引维护
    await evalJs(conn, `document.querySelector('[data-testid="ops-tab-index"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-rebuild-index-btn"]');
    await evalJs(conn, `document.querySelector('[data-testid="ops-rebuild-index-btn"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-index-status"]');

    // 2s 静置零主区 DOM 突变检查 + 桌面 CLS & 溢出
    const uiDesktopMetrics = await evalJs(
      conn,
      `new Promise((resolve) => {
        let muts = 0;
        const target = document.querySelector('main') || document.body;
        const obs = new MutationObserver((list) => { muts += list.length; });
        obs.observe(target, { childList: true, subtree: true, attributes: true });
        setTimeout(() => {
          obs.disconnect();
          resolve({
            firstPaintCls: ${"0"},
            postNavCls: Number((window.__bandiCls || 0).toFixed(4)),
            postNavSources: window.__bandiClsEntries.slice(0, 6),
            idleMutations: muts,
            overflowPx: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
          });
        }, 2000);
      })`
    );

    uiDesktopMetrics.firstPaintCls = firstPaintCls;
    uiDesktopMetrics.firstPaintSources = firstPaintSources;

    // 2) fde-ui 窄屏移动端 (390x844) 溢出检查
    await conn.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await sleep(300);
    const uiMobileOverflow = await evalJs(
      conn,
      `Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)`
    );

    // 3) fde-portal 桌面 (1440x900) + 移动端 (390x844)
    await conn.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await conn.send("Page.navigate", { url: `${baseUrl}/portal/?token=${encodeURIComponent(portalInviteToken)}` });
    await waitForSelector(conn, ".rail");
    await sleep(500);
    const portalDesktop = await evalJs(
      conn,
      `({
        cls: Number((window.__bandiCls || 0).toFixed(4)),
        overflowPx: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
        hasLocalStorage: Object.keys(window.localStorage).length,
      })`
    );

    await conn.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await sleep(300);
    const portalMobileOverflow = await evalJs(
      conn,
      `Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)`
    );

    const summary = {
      ok:
        uiModeSwitched &&
        backupText.includes("恢复演练通过") &&
        mcpPaneText.includes("CDP 审计台测试提案") &&
        sbText.includes("已导出") &&
        uiDesktopMetrics.firstPaintCls <= 0.02 &&
        uiDesktopMetrics.idleMutations === 0 &&
        uiDesktopMetrics.overflowPx === 0 &&
        uiMobileOverflow === 0 &&
        portalDesktop.cls <= 0.05 &&
        portalDesktop.overflowPx === 0 &&
        portalDesktop.hasLocalStorage === 0 &&
        portalMobileOverflow === 0 &&
        conn.jsErrors.length === 0 &&
        conn.consoleErrors.length === 0 &&
        conn.externalUrls.length === 0,
      fde_ui: {
        plain_language_toggle_ok: uiModeSwitched,
        ops_backup_drill_ok: backupText.includes("恢复演练通过"),
        ops_mcp2026_proposal_visible: mcpPaneText.includes("CDP 审计台测试提案"),
        ops_edge_support_bundle_ok: sbText.includes("已导出"),
        desktop: uiDesktopMetrics,
        mobile_390_overflow_px: uiMobileOverflow,
      },
      fde_portal: {
        desktop: portalDesktop,
        mobile_390_overflow_px: portalMobileOverflow,
      },
      js_errors: conn.jsErrors,
      console_errors: conn.consoleErrors,
      external_urls: conn.externalUrls,
    };

    console.log(JSON.stringify(summary, null, 2));
    if (!summary.ok) process.exit(2);
  } finally {
    for (const s of sockets) {
      try {
        s.close();
      } catch (_e) {
        /* ignore */
      }
    }
    killProc(browserProc);
    killProc(serverProc);
    try {
      rmSync(tmpRoot, { recursive: true, force: true, maxRetries: 6, retryDelay: 200 });
    } catch (_e) {
      /* ignore */
    }
  }
}

main().catch((err) => {
  console.error(err?.stack || String(err));
  process.exit(1);
});
