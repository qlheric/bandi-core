#!/usr/bin/env node
/**
 * Phase 2 双前端（fde-ui + fde-portal）统一动效与性能 Node CDP 量化验证脚本（零外部依赖）。
 *
 * 量化门禁覆盖：
 * 1. fde-ui：首屏加载、开关右抽屉（含 1:1 指针拖拽关闭）、Ctrl+K 命令面板、进项目、
 *    动态模块展开/收起、四工位切换与共享滑块、返回列表零闪白、5s 静置零重渲染/零主区 DOM 变更、
 *    CDP prefers-reduced-motion: reduce 降级实测 + 恢复阳性对照；
 * 2. fde-portal：邀请兑换（URL 清除 token）、四页切换与共享滑块、原生 <dialog> 二次确认开关、
 *    5s 静置零主区 DOM 变更、CDP prefers-reduced-motion: reduce 降级实测 + 恢复阳性对照；
 * 3. 双端 CLS、动画帧主线程耗时 P95、rAF 帧间隔分布、零外部非回环网络请求、零 JS/Console 错误。
 *
 * 安全约定：内部控制台 token 与门户邀请 token 仅经 stdin 传入内存，绝不打印或写入文件。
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
        /* 进程可能已先自行退出，清理阶段不中断收尾 */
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
      /* WebSocket 可能已关闭，清理阶段静默跳过 */
    }
  }
  await killBrowser(runtime);
  for (const p of runtime.profilesToRemove) {
    try {
      rmSync(p, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
    } catch (_err) {
      /* Windows 下 Chrome 释放临时 profile 锁偶有延迟，忽略残留清理异常 */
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
      /* CDP 调试端口冷启动未就绪时正常重连退避 */
    }
    await sleep(120);
  }
  throw new Error("CDP endpoint not ready");
}

function openSocket(wsUrl, runtime) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    runtime.openSockets.push(ws);
    const conn = {
      ws,
      nextId: 0,
      pending: new Map(),
      jsErrors: [],
      consoleErrors: [],
      externalUrls: [],
    };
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
        /* 非 JSON 协议帧忽略，避免打断消息泵 */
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
      } else if (msg.method === "Runtime.consoleAPICalled") {
        if (msg.params.type === "error") {
          const text = (msg.params.args || []).map((a) => String(a.value ?? a.description ?? "")).join(" ");
          conn.consoleErrors.push(text);
        }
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
  const out = await conn.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (out.exceptionDetails) {
    throw new Error(String(out.exceptionDetails.exception?.description || out.exceptionDetails.text || "eval error"));
  }
  return out.result?.value;
}

async function waitFor(conn, expr, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await evaluate(conn, expr)) return true;
    await sleep(60);
  }
  throw new Error(`waitFor timeout: ${expr}`);
}

async function realClick(conn, selector) {
  const pt = await evaluate(
    conn,
    `(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      el.scrollIntoView({ block: "center", inline: "nearest" });
      const r = el.getBoundingClientRect();
      return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
    })()`,
  );
  if (!pt) throw new Error(`realClick target not found: ${selector}`);
  await conn.send("Input.dispatchMouseEvent", { type: "mousePressed", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
  await conn.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
}

function buildProbeScript({ injectConsoleToken = "" } = {}) {
  const tokenLine = injectConsoleToken
    ? `try { window.localStorage.setItem(${JSON.stringify(TOKEN_KEY)}, ${JSON.stringify(injectConsoleToken)}); } catch (e) {}`
    : "";
  return `
    ${tokenLine}
    window.__shifts = [];
    window.__loadingCount = 0;
    window.__raf = { active: false, lastTs: 0, workMs: [], deltasMs: [] };
    window.__idle = {
      active: false,
      appRerenders: 0,
      nonClockFnRenders: 0,
      clockTextMutations: 0,
      mainDomMutations: 0,
    };

    try {
      const po = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          const srcs = (entry.sources || []).slice(0, 3).map((s) => {
            const n = s.node;
            if (!n) return "unknown";
            const tag = n.tagName || "";
            const cls = typeof n.className === "string" ? n.className.split(/\s+/).slice(0, 2).join(".") : "";
            return tag + "." + cls;
          });
          window.__shifts.push({
            value: Number(entry.value.toFixed(6)),
            hadRecentInput: !!entry.hadRecentInput,
            step: window.__step || "init",
            sources: srcs,
          });
        }
      });
      po.observe({ type: "layout-shift", buffered: true });
    } catch (e) {}

    window.__startFrameProbe = () => {
      window.__raf = { active: true, lastTs: 0, workMs: [], deltasMs: [] };
      const ch = new MessageChannel();
      let frameStart = 0;
      ch.port1.onmessage = () => {
        if (frameStart > 0) {
          window.__raf.workMs.push(performance.now() - frameStart);
          frameStart = 0;
        }
      };
      const step = (ts) => {
        if (!window.__raf.active) return;
        if (window.__raf.lastTs > 0) {
          window.__raf.deltasMs.push(ts - window.__raf.lastTs);
        }
        window.__raf.lastTs = ts;
        frameStart = performance.now();
        ch.port2.postMessage(null);
        requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    };
    window.__stopFrameProbe = () => {
      window.__raf.active = false;
    };

    function isClockBadgeFiber(fiber) {
      if (!fiber || !fiber.child) return false;
      const c = fiber.child;
      return !!(c.tag === 5 && !c.sibling && c.memoizedProps && String(c.memoizedProps.className || "").includes("topbar__clock"));
    }

    window.__prevCommitFibers = new WeakSet();
    window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
      supportsFiber: true,
      renderers: new Map(),
      checkDCE() {},
      inject(renderer) { const id = 1; this.renderers.set(id, renderer); return id; },
      onCommitFiberRoot(id, root) {
        try {
          if (!root || !root.current) return;
          let topApp = null;
          let nonClockCount = 0;
          const prevSet = window.__prevCommitFibers;
          const nextSet = new WeakSet();
          const stack = [root.current];
          while (stack.length) {
            const f = stack.pop();
            if (!f) continue;
            nextSet.add(f);
            if (f.sibling) stack.push(f.sibling);
            if (f.child) stack.push(f.child);
            if (f.tag === 0 || f.tag === 14 || f.tag === 15) {
              if (!topApp) topApp = f;
              const actuallyRendered = !prevSet.has(f) && (f.flags & 1) !== 0;
              if (actuallyRendered && !isClockBadgeFiber(f)) {
                nonClockCount += 1;
              }
            }
          }
          window.__prevCommitFibers = nextSet;
          const appWorked = !!(topApp && !prevSet.has(topApp) && (topApp.flags & 1) !== 0);
          if (window.__idle.active) {
            if (appWorked) window.__idle.appRerenders += 1;
            window.__idle.nonClockFnRenders += nonClockCount;
          }
        } catch (e) {}
      },
      onCommitFiberUnmount() {},
    };

    document.addEventListener("DOMContentLoaded", () => {
      const mo = new MutationObserver((mutations) => {
        for (const m of mutations) {
          for (const n of m.addedNodes || []) {
            if (n && n.nodeType === 1 && (n.classList?.contains("loading") || n.querySelector?.(".loading"))) {
              window.__loadingCount += 1;
            }
          }
          if (window.__idle.active) {
            const target = m.target && m.target.nodeType === 3 ? m.target.parentElement : m.target;
            if (target && target.closest && target.closest(".topbar__clock")) {
              window.__idle.clockTextMutations += 1;
            } else if (target && target.closest && target.closest(".main")) {
              window.__idle.mainDomMutations += 1;
            }
          }
        }
      });
      mo.observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: true });
    });
  `;
}

function summarizeFrames(workMs, deltasMs) {
  const percentile = (arr, p) => {
    if (!arr.length) return 0;
    const sorted = [...arr].sort((a, b) => a - b);
    const idx = Math.min(sorted.length - 1, Math.floor((sorted.length - 1) * p));
    return Number(sorted[idx].toFixed(3));
  };
  return {
    samples: workMs.length,
    work_p50_ms: percentile(workMs, 0.5),
    work_p95_ms: percentile(workMs, 0.95),
    work_max_ms: workMs.length ? Number(Math.max(...workMs).toFixed(3)) : 0,
    raf_delta_p50_ms: percentile(deltasMs, 0.5),
    raf_delta_p95_ms: percentile(deltasMs, 0.95),
    jank_frames_over_50ms: deltasMs.filter((d) => d > 50).length,
  };
}

async function parseDurationSec(conn, selector) {
  return evaluate(
    conn,
    `(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return -1;
      const raw = getComputedStyle(el).transitionDuration || '0s';
      const first = raw.split(',')[0].trim();
      if (first.endsWith('ms')) return parseFloat(first) / 1000;
      if (first.endsWith('s')) return parseFloat(first);
      return 0;
    })()`,
  );
}

async function runFdeUiChecks(conn, baseUrl, consoleToken, engagementId, idleMs) {
  await conn.send("Page.addScriptToEvaluateOnNewDocument", {
    source: buildProbeScript({ injectConsoleToken: consoleToken }),
  });
  await conn.send("Page.navigate", { url: `${baseUrl}/fde/#/` });
  await waitFor(conn, `document.querySelectorAll('.rows .row').length >= 1`);
  await sleep(500);

  // 开启帧采样覆盖全套核心动效动作
  await evaluate(conn, `window.__startFrameProbe()`);

  // 1) 打开右抽屉并用真实 Pointer 拖拽向右滑动关闭
  await evaluate(conn, `window.__step = "open_sheet"`);
  await realClick(conn, '[data-testid="open-create-engagement-btn"]');
  await waitFor(conn, `!!document.querySelector('[data-testid="sheet-create-engagement"]')`);
  await sleep(260);

  const railBox = await evaluate(
    conn,
    `(() => {
      const el = document.querySelector('[data-testid="sheet-create-engagement-drag-rail"]');
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
    })()`,
  );
  let dragClosed = false;
  if (railBox) {
    await conn.send("Input.dispatchMouseEvent", { type: "mousePressed", x: railBox.x, y: railBox.y, button: "left", clickCount: 1 });
    for (const dx of [30, 75, 130, 180]) {
      await conn.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: railBox.x + dx, y: railBox.y, button: "left", buttons: 1 });
      await sleep(16);
    }
    await conn.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: railBox.x + 180, y: railBox.y, button: "left", clickCount: 1 });
    await waitFor(conn, `!document.querySelector('[data-testid="sheet-create-engagement"]')`, 5000);
    dragClosed = true;
  }

  // 2) 打开 Ctrl+K 命令面板并按 Escape 关闭
  await evaluate(conn, `window.__step = "palette"`);
  await realClick(conn, '[data-testid="topbar-cmd-btn"]');
  await waitFor(conn, `!!document.querySelector('[data-testid="command-palette"]')`);
  await sleep(220);
  await conn.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await conn.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await waitFor(conn, `!document.querySelector('[data-testid="command-palette"]')`, 5000);
  const paletteClosed = true;

  // 3) 进入项目 -> 折叠/展开动态模块 -> 切换工位（验证共享滑块与 Progress scaleX）
  await evaluate(conn, `window.__step = "open_project"`);
  await realClick(conn, `[data-testid="project-row-${engagementId}"]`);
  await waitFor(conn, `!!document.querySelector('[data-testid="next-action-bar"]')`);
  await sleep(260);

  const hasVerticalSlider = await evaluate(conn, `!!document.querySelector('.rail__nav .sliding-indicator--v')`);
  await evaluate(conn, `window.__step = "toggle_module"`);
  await realClick(conn, '[data-testid="module-gates-toggle"]');
  await sleep(220);
  await realClick(conn, '[data-testid="module-gates-toggle"]');
  await sleep(220);

  for (const navId of ["nav-ard", "nav-evidence", "nav-admin", "nav-overview"]) {
    await evaluate(conn, `window.__step = "switch_${navId}"`);
    await realClick(conn, `[data-testid="${navId}"]`);
    await sleep(220);
  }

  // 4) 返回全部项目列表（检查零闪白与 Progress scaleX）
  await evaluate(conn, `window.__step = "back_to_list"`);
  await realClick(conn, '.page-head .ghost-btn');
  await waitFor(conn, `document.querySelectorAll('.rows .row').length >= 1`);
  await sleep(260);
  const progressUsesScaleX = await evaluate(
    conn,
    `(() => {
      const span = document.querySelector('.progress__bar span');
      return !!(span && String(span.style.transform || '').includes('scaleX('));
    })()`,
  );

  await evaluate(conn, `window.__stopFrameProbe()`);

  // 5) 静置 5 秒：主区零 DOM 变更、零非时钟重渲染、时钟阳性对照正常跳动
  await evaluate(conn, `(() => {
    window.__idle = { active: true, appRerenders: 0, nonClockFnRenders: 0, clockTextMutations: 0, mainDomMutations: 0 };
  })()`);
  await sleep(idleMs);
  await evaluate(conn, `window.__idle.active = false`);

  // 6) CDP Emulation prefers-reduced-motion: reduce 实测 + 恢复阳性对照
  await conn.send("Emulation.setEmulatedMedia", {
    features: [{ name: "prefers-reduced-motion", value: "reduce" }],
  });
  await sleep(80);
  const rmMatches = await evaluate(conn, `window.matchMedia('(prefers-reduced-motion: reduce)').matches`);
  const rmDurationSec = await parseDurationSec(conn, ".topbar__theme");

  await conn.send("Emulation.setEmulatedMedia", { features: [] });
  await sleep(80);
  const normalMatches = await evaluate(conn, `window.matchMedia('(prefers-reduced-motion: reduce)').matches`);
  const normalDurationSec = await parseDurationSec(conn, ".topbar__theme");

  const data = await evaluate(
    conn,
    `(() => {
      const cls = window.__shifts.filter((s) => !s.hadRecentInput).reduce((a, s) => a + s.value, 0);
      return {
        cls: Number(cls.toFixed(6)),
        shifts: window.__shifts.filter((s) => !s.hadRecentInput && s.value > 0.0001),
        loading_appearances: window.__loadingCount,
        idle: window.__idle,
        workMs: window.__raf.workMs,
        deltasMs: window.__raf.deltasMs,
      };
    })()`,
  );

  return {
    cls: data.cls,
    shifts: data.shifts,
    loading_appearances: data.loading_appearances,
    drag_sheet_closed: dragClosed,
    palette_closed: paletteClosed,
    has_vertical_slider: hasVerticalSlider,
    progress_uses_scalex: progressUsesScaleX,
    idle: data.idle,
    frames: summarizeFrames(data.workMs, data.deltasMs),
    reduced_motion: {
      emulated_matches: rmMatches,
      emulated_transition_s: rmDurationSec,
      restored_matches: normalMatches,
      restored_transition_s: normalDurationSec,
    },
  };
}

async function runPortalChecks(conn, baseUrl, inviteToken, idleMs) {
  await conn.send("Page.addScriptToEvaluateOnNewDocument", {
    source: buildProbeScript({}),
  });
  await conn.send("Page.navigate", { url: `${baseUrl}/portal/?token=${encodeURIComponent(inviteToken)}` });
  await waitFor(conn, `document.querySelectorAll('.metric-value').length >= 4`);
  await sleep(450);

  const urlCleanAfterRedeem = await evaluate(conn, `!window.location.search.includes('token=')`);
  const hasPortalSlider = await evaluate(conn, `!!document.querySelector('.rail-nav .sliding-indicator')`);

  await evaluate(conn, `window.__startFrameProbe()`);

  // 切到需求与验收页 -> 打开原生 <dialog> 审批确认弹窗 -> 取消关闭
  await realClick(conn, 'a[href="#requirements"]');
  await waitFor(conn, `document.querySelectorAll('.ac-row .btn-ok').length >= 1`);
  await sleep(220);

  await realClick(conn, '.ac-row .btn-ok');
  await waitFor(conn, `!!document.querySelector('dialog.portal-dialog[open]')`);
  await sleep(260);
  const dialogOpacity = await evaluate(
    conn,
    `Number(getComputedStyle(document.querySelector('dialog.portal-dialog[open]')).opacity || '0')`,
  );
  await realClick(conn, 'dialog.portal-dialog[open] .portal-dialog-actions .btn-ghost');
  await waitFor(conn, `!document.querySelector('dialog.portal-dialog[open]')`, 5000);

  for (const href of ["#evidence", "#requests", "#overview"]) {
    await realClick(conn, `a[href="${href}"]`);
    await sleep(220);
  }

  await evaluate(conn, `window.__stopFrameProbe()`);

  // 静置 5 秒检查零重渲染与零主区 DOM 变更
  await evaluate(conn, `(() => {
    window.__idle = { active: true, appRerenders: 0, nonClockFnRenders: 0, clockTextMutations: 0, mainDomMutations: 0 };
  })()`);
  await sleep(idleMs);
  await evaluate(conn, `window.__idle.active = false`);

  // CDP Emulation prefers-reduced-motion: reduce 实测 + 恢复阳性对照
  await conn.send("Emulation.setEmulatedMedia", {
    features: [{ name: "prefers-reduced-motion", value: "reduce" }],
  });
  await sleep(80);
  const rmMatches = await evaluate(conn, `window.matchMedia('(prefers-reduced-motion: reduce)').matches`);
  const rmDurationSec = await parseDurationSec(conn, ".btn");

  await conn.send("Emulation.setEmulatedMedia", { features: [] });
  await sleep(80);
  const normalMatches = await evaluate(conn, `window.matchMedia('(prefers-reduced-motion: reduce)').matches`);
  const normalDurationSec = await parseDurationSec(conn, ".btn");

  const data = await evaluate(
    conn,
    `(() => {
      const cls = window.__shifts.filter((s) => !s.hadRecentInput).reduce((a, s) => a + s.value, 0);
      return {
        cls: Number(cls.toFixed(6)),
        idle: window.__idle,
        workMs: window.__raf.workMs,
        deltasMs: window.__raf.deltasMs,
      };
    })()`,
  );

  return {
    cls: data.cls,
    url_clean_after_redeem: urlCleanAfterRedeem,
    has_portal_slider: hasPortalSlider,
    dialog_open_opacity: dialogOpacity,
    idle: data.idle,
    frames: summarizeFrames(data.workMs, data.deltasMs),
    reduced_motion: {
      emulated_matches: rmMatches,
      emulated_transition_s: rmDurationSec,
      restored_matches: normalMatches,
      restored_transition_s: normalDurationSec,
    },
  };
}

async function openTab(debugBase, runtime) {
  const created = await waitJson(`${debugBase}/json/new?about:blank`, 8000).catch(async () => {
    const res = await fetch(`${debugBase}/json/new?about:blank`, { method: "PUT" });
    return await res.json();
  });
  const conn = await openSocket(created.webSocketDebuggerUrl, runtime);
  await conn.send("Page.enable");
  await conn.send("Runtime.enable");
  await conn.send("Network.enable");
  await conn.send("Emulation.setDeviceMetricsOverride", {
    width: 1440,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  });
  return conn;
}

async function main(runtime) {
  const cfg = JSON.parse(await readStdin());
  const baseUrl = String(cfg.base_url || "").replace(/\/+$/, "");
  const consoleToken = String(cfg.console_token || "");
  const portalInviteToken = String(cfg.portal_invite_token || "");
  const engagementId = String(cfg.engagement_id || "e-motion-1");
  const idleMs = Number(cfg.idle_ms || 5000);

  const chrome = findBrowser();
  if (!chrome) throw new Error("No Chrome/Edge executable found");

  const port = await freePort();
  const profile = mkdtempSync(join(tmpdir(), "bandi-motion-cdp-"));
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
  const uiConn = await openSocket(firstPage.webSocketDebuggerUrl, runtime);
  await uiConn.send("Page.enable");
  await uiConn.send("Runtime.enable");
  await uiConn.send("Network.enable");
  await uiConn.send("Emulation.setDeviceMetricsOverride", {
    width: 1440,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  });

  const fdeUi = await runFdeUiChecks(uiConn, baseUrl, consoleToken, engagementId, idleMs);

  const portalConn = await openTab(debugBase, runtime);
  const fdePortal = await runPortalChecks(portalConn, baseUrl, portalInviteToken, idleMs);

  const jsErrors = [...uiConn.jsErrors, ...portalConn.jsErrors];
  const consoleErrors = [...uiConn.consoleErrors, ...portalConn.consoleErrors];
  const externalUrls = [...uiConn.externalUrls, ...portalConn.externalUrls];

  console.log(
    JSON.stringify({
      ok: jsErrors.length === 0 && consoleErrors.length === 0 && externalUrls.length === 0,
      browser: String(version.Browser || ""),
      idle_ms: idleMs,
      fde_ui: fdeUi,
      fde_portal: fdePortal,
      js_errors: jsErrors,
      console_errors: consoleErrors,
      external_urls: externalUrls,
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
