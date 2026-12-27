#!/usr/bin/env node
/**
 * v3.5.0 双前端（fde-ui + fde-portal）+ 离线 Showcase 真机 Chromium CDP 审计脚本。
 *
 * 硬门禁：
 * 1. fde-ui 桌面 (1440x900)：
 *    - firstPaintCls <= 0.02
 *    - guided ↔ expert 业务白话无缝切换
 *    - AttentionInboxView 展示 MCP 待审提案
 *    - GlobalGovernanceView 5 大 Tab（HA 灾备 / MCP 四眼批准 / Part 11 周期留痕复核 & A2A 名片 / Edge 诊断包 / 系统索引）全通
 *    - postNavCls < 0.05（消除 v3.4.0 的 0.2575 抖动）
 *    - 2s 静置 idleMutations === 0，overflowPx === 0
 * 2. fde-ui 移动端 (390x844)：overflowPx === 0
 * 3. fde-portal 桌面 + 移动端 (390x844)：cls <= 0.05，hasLocalStorage === 0，overflowPx === 0
 * 4. docs/showcase/{index,architecture}.html：v3.5.0 渲染、零外链、零 JS/Console 错误
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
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
          !u.startsWith("file://") &&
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

  const tmpRoot = mkdtempSync(join(tmpdir(), "bandi-v35-cdp-"));
  const dataDir = join(tmpRoot, "data");
  const profileDir = join(tmpRoot, "chrome-profile");
  const token = `v35-cdp-${crypto.randomBytes(12).toString("hex")}`;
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

    const eid = "eng-v35-cdp";
    await mustPost("/api/fde/engagements", {
      tenant_id: "t-v35-cdp",
      engagement_id: eid,
      customer: "v3.5 视觉验收客户",
      title: "零抖动审批与 Part 11 留痕复核验收",
      data_level: "L2",
    });
    await mustPost(`/api/fde/engagements/${eid}/ards`, {
      problem: "验证 v3.5 双端零抖动交互、四眼提案审批与 Part 11 周期留痕复核",
      scope: "前后端全闭环",
      non_goals: ["不连外网"],
      acceptance: [
        {
          ac_id: "AC-1",
          statement: "GlobalGovernanceView postNavCls < 0.05 且 390px 零横向溢出",
          verification: "cdp_v35_audit",
          owner: "fde-ux",
          csa_risk_tier: "direct_gxp_high",
        },
      ],
    });
    await mustPost(`/api/fde/engagements/${eid}/ards/1/lock`, {});
    await mustPost(`/api/fde/engagements/${eid}/evidence`, {
      evidence_id: "ev-v35-cdp-01",
      ac_ids: ["AC-1"],
      kind: "eval_report",
      ref: "reports/v35-cdp.json",
      sha256: "b".repeat(64),
    });
    await mustPost(`/api/fde/engagements/${eid}/evidence/ev-v35-cdp-01/visibility`, {
      visibility: "client",
      actor_email: "fde@v35.example",
    });
    await mustPost(`/api/fde/engagements/${eid}/portal/publish`, { published_by: "fde@v35.example" });
    const invRes = await mustPost(`/api/fde/engagements/${eid}/invites`, {
      email: "client@v35.example",
      name: "陈验收",
      role: "client_approver",
    });
    const portalInviteToken =
      invRes.token ||
      invRes.raw_token ||
      (invRes.invite_url ? new URL(invRes.invite_url).searchParams.get("token") : "");
    if (!portalInviteToken) throw new Error(`Missing invite token: ${JSON.stringify(invRes)}`);

    // 签发一名普通 fde 操作员用来发起 MCP 提案，以便浏览器用主控台 fde_lead 身份满足四眼 SoD 实时批准！
    const opAuthor = await mustPost("/api/fde/operators", {
      operator_id: "op-cdp-author",
      email: "author@v35.example",
      name: "提案发起人",
      role: "fde",
    });
    const propRes = await mustPost(
      "/mcp",
      {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: {
          name: "bandi_propose_delivery_action",
          arguments: { engagement_id: eid, action_type: "request_go_live_review", summary: "v3.5 CDP 四眼待审提案" },
        },
      },
      {
        "X-Console-Token": opAuthor.token,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "bandi_propose_delivery_action",
      }
    );
    const proposalPayload = JSON.parse(propRes.result.content[0].text);
    const proposalId = proposalPayload.proposal_id || proposalPayload.proposal?.proposal_id;
    if (!proposalId) throw new Error(`Missing proposal_id: ${JSON.stringify(proposalPayload)}`);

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

    // 1) 登录 fde-ui（HttpOnly Cookie 会话，零 localStorage）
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

    // 校验业务白话切换
    const guidedSub = await evalJs(conn, `document.querySelector('.page-head p')?.textContent?.trim() || ''`);
    await evalJs(conn, `document.querySelector('[data-testid="topbar-uimode-btn"]').click()`);
    await sleep(200);
    const expertSub = await evalJs(conn, `document.querySelector('.page-head p')?.textContent?.trim() || ''`);
    const uiModeSwitched = guidedSub !== expertSub && guidedSub.includes("3 分钟开箱");
    await evalJs(conn, `document.querySelector('[data-testid="topbar-uimode-btn"]').click()`);

    // 校验 Inbox 收件箱可见待审 MCP 提案
    await evalJs(conn, `document.querySelector('[data-testid="nav-inbox"]').click()`);
    await waitForSelector(conn, `[data-testid="inbox-mcp-${proposalId}"]`);
    const inboxHasProposal = await evalJs(
      conn,
      `Boolean(document.querySelector('[data-testid="inbox-mcp-${proposalId}"]'))`
    );

    // 切换到「全局治理」，重置 CLS 计数器并开始实测导航后与 5 大 Tab 交互期间的 postNavCls！
    await evalJs(conn, `window.__bandiCls = 0; window.__bandiClsEntries = [];`);
    await evalJs(conn, `document.querySelector('[data-testid="nav-governance"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-observability-panel"]');
    await sleep(350);

    // Tab 1: HA 备份演练
    await evalJs(conn, `document.querySelector('[data-testid="ops-run-backup-btn"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-backup-result"]');
    const backupText = await evalJs(conn, `document.querySelector('[data-testid="ops-backup-result"]').textContent`);

    // Tab 2: MCP 四眼批准提案
    await evalJs(conn, `document.querySelector('[data-testid="ops-tab-mcp"]').click()`);
    await waitForSelector(conn, `[data-testid="ops-mcp-approve-${proposalId}"]`);
    await evalJs(conn, `document.querySelector('[data-testid="ops-mcp-approve-${proposalId}"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-mcp-decide-msg"]');
    const mcpDecideText = await evalJs(conn, `document.querySelector('[data-testid="ops-mcp-decide-msg"]').textContent`);

    // Tab 3: Part 11 周期留痕复核签署 & A2A 只读名片
    await evalJs(conn, `document.querySelector('[data-testid="ops-tab-trail"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-trail-note-input"]');
    await waitForSelector(conn, '[data-testid="ops-a2a-card"]');
    const a2aText = await evalJs(conn, `document.querySelector('[data-testid="ops-a2a-card"]').textContent`);
    await evalJs(
      conn,
      `(() => {
        const inp = document.querySelector('[data-testid="ops-trail-note-input"]');
        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
        setter.call(inp, 'v3.5 CDP 自动化周期留痕核对通过');
        inp.dispatchEvent(new Event('input', { bubbles: true }));
      })()`
    );
    await sleep(100);
    await evalJs(conn, `document.querySelector('[data-testid="ops-trail-submit-btn"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-trail-result"]');
    const trailText = await evalJs(conn, `document.querySelector('[data-testid="ops-trail-result"]').textContent`);

    // Tab 4: Rust Edge 诊断包导出
    await evalJs(conn, `document.querySelector('[data-testid="ops-tab-edge"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-export-support-bundle-btn"]');
    await evalJs(conn, `document.querySelector('[data-testid="ops-export-support-bundle-btn"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-support-bundle-result"]');
    const sbText = await evalJs(conn, `document.querySelector('[data-testid="ops-support-bundle-result"]').textContent`);

    // Tab 5: 系统索引重建
    await evalJs(conn, `document.querySelector('[data-testid="ops-tab-index"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-rebuild-index-btn"]');
    await evalJs(conn, `document.querySelector('[data-testid="ops-rebuild-index-btn"]').click()`);
    await waitForSelector(conn, '[data-testid="ops-index-status"]');

    // 2s 静置零突变检查 + postNavCls & 溢出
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
            firstPaintCls: 0,
            postNavCls: Number((window.__bandiCls || 0).toFixed(4)),
            postNavSources: window.__bandiClsEntries.slice(0, 8),
            idleMutations: muts,
            overflowPx: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
          });
        }, 2000);
      })`
    );
    uiDesktopMetrics.firstPaintCls = firstPaintCls;
    uiDesktopMetrics.firstPaintSources = firstPaintSources;

    // 2) fde-ui 移动端 (390x844)
    await conn.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await sleep(300);
    const uiMobileOverflow = await evalJs(
      conn,
      `Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)`
    );

    // 3) fde-portal 桌面 + 移动端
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

    // 4) 离线 Showcase index.html + architecture.html 验真（v3.5.0、零外链、零横向溢出）
    await conn.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    const showcaseIdxUrl = pathToFileURL(join(REPO_ROOT, "docs", "showcase", "index.html")).href;
    await conn.send("Page.navigate", { url: showcaseIdxUrl });
    await waitForSelector(conn, ".brand__ver");
    await sleep(300);
    const showcaseIndex = await evalJs(
      conn,
      `({
        version: document.querySelector('.brand__ver')?.textContent?.trim() || '',
        overflowPx: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
        staticExternalLinks: Array.from(document.querySelectorAll('a[href],link[href],script[src],img[src]'))
          .map((el) => el.getAttribute('href') || el.getAttribute('src') || '')
          .filter((u) => /^https?:\\/\\//i.test(u)),
      })`
    );

    const showcaseArchUrl = pathToFileURL(join(REPO_ROOT, "docs", "showcase", "architecture.html")).href;
    await conn.send("Page.navigate", { url: showcaseArchUrl });
    await waitForSelector(conn, ".title-tag");
    await sleep(300);
    const showcaseArch = await evalJs(
      conn,
      `({
        title: document.querySelector('.title-tag')?.textContent?.trim() || '',
        overflowPx: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
        staticExternalLinks: Array.from(document.querySelectorAll('a[href],link[href],script[src],img[src]'))
          .map((el) => el.getAttribute('href') || el.getAttribute('src') || '')
          .filter((u) => /^https?:\\/\\//i.test(u)),
      })`
    );

    const summary = {
      ok:
        uiModeSwitched &&
        inboxHasProposal &&
        backupText.includes("恢复演练通过") &&
        mcpDecideText.includes("approved") &&
        mcpDecideText.includes("mutated_delivery_state=false") &&
        trailText.includes("已签认留痕复核") &&
        trailText.includes("regulatory_certification=false") &&
        a2aText.includes("a2a") &&
        sbText.includes("已导出") &&
        uiDesktopMetrics.firstPaintCls <= 0.02 &&
        uiDesktopMetrics.postNavCls < 0.05 &&
        uiDesktopMetrics.idleMutations === 0 &&
        uiDesktopMetrics.overflowPx === 0 &&
        uiMobileOverflow === 0 &&
        portalDesktop.cls <= 0.05 &&
        portalDesktop.overflowPx === 0 &&
        portalDesktop.hasLocalStorage === 0 &&
        portalMobileOverflow === 0 &&
        showcaseIndex.version === "v3.5.0" &&
        showcaseIndex.overflowPx === 0 &&
        showcaseIndex.staticExternalLinks.length === 0 &&
        showcaseArch.title.includes("v3.5.0") &&
        showcaseArch.overflowPx === 0 &&
        showcaseArch.staticExternalLinks.length === 0 &&
        conn.jsErrors.length === 0 &&
        conn.consoleErrors.length === 0 &&
        conn.externalUrls.length === 0,
      fde_ui: {
        plain_language_toggle_ok: uiModeSwitched,
        inbox_mcp_proposal_visible: inboxHasProposal,
        ops_backup_drill_ok: backupText.includes("恢复演练通过"),
        ops_mcp_four_eyes_approve_ok: mcpDecideText.includes("approved"),
        ops_part11_trail_review_ok: trailText.includes("已签认留痕复核"),
        ops_a2a_card_visible: a2aText.includes("a2a"),
        ops_edge_support_bundle_ok: sbText.includes("已导出"),
        desktop: uiDesktopMetrics,
        mobile_390_overflow_px: uiMobileOverflow,
      },
      fde_portal: {
        desktop: portalDesktop,
        mobile_390_overflow_px: portalMobileOverflow,
      },
      showcase: {
        index: showcaseIndex,
        architecture: showcaseArch,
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
