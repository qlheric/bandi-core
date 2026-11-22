"use strict";

/* ══════════════════════════════════════════════════════════════
   本地控制台的页面逻辑（**原生 JS，无框架**）

   纪律：
   * **只读接口不带凭据**；**写接口一律带 `X-Console-Token`**；
   * **不假装** —— 空数据要显示具体原因，不留空白框；
   * **每 15 秒**只刷**当前页签**的数据（不是全刷 ⇒ 不打爆本机）；
   * **token 不进 URL、不进日志、不进 localStorage 以外的地方**。
   ══════════════════════════════════════════════════════════════ */

/** 当前页签。 */
const BIZ_STATUS = {
  ok: "已完成", succeeded: "已完成", success: "已完成", done: "已完成",
  running: "推进中", queued: "排队中", created: "待开始", todo: "待开始",
  failed: "失败", timeout: "超时", cancelled: "已取消", canceled: "已取消",
  blocked: "受阻", dead: "死信", rejected: "打回", dead_letter: "死信",
  auth_required: "待登录", waiting_dependency: "等依赖", submitted: "待验收", unknown: "状态未知"
};
const BIZ_CAPS = {
  "task.plan": "拆单", "task.accept": "验收", "code.edit": "改代码",
  "test.run": "跑测试", "git.diff": "看改动", "review.readonly": "独立评审",
  "design.ui": "界面设计", "long.context": "长文分析", "chat": "问答",
  "gate.run": "门禁", "package": "交付打包", "automation": "自动化", "code.review": "代码评审", "text.analysis": "文本分析", "mcp.use": "调用工具"
};
const BIZ_LANES = { human: "等你拍板", doing: "推进中", review: "待验收", blocked: "异常", dead: "死信", todo: "待开始", done: "已完成" };
const BIZ_TYPES = { general: "日常", implement: "开发", fix: "修复", integrate: "集成", test: "测试", summary: "总结", report: "报告", analysis: "分析", research: "调研", fast: "快检", code: "开发" };
function bizType(value) { return BIZ_TYPES[String(value || "").toLowerCase()] || String(value || "业务"); }
function bizAgent(value) {
  const raw = String(value || "").trim();
  if (!raw) { return "自动派单"; }
  if (raw === "feishu") { return "飞书"; }
  if (raw === "M1") { return "执行引擎"; }
  const body = raw.indexOf("|") >= 0 ? raw.split("|")[1] : raw;
  const names = {
    "dsh-lead": "DSH", "claude-code": "Claude", "claude-code-write": "Claude（写）",
    "zai": "Z.AI", "kimi-code": "Kimi", "hermes": "Hermes", "minimax-code": "MiniMax",
    "codex-cli": "Codex", "opencode": "OpenCode", "cursor-agent": "Cursor", "zcode": "ZCode"
  };
  const id = raw.split("|")[0].replace(/^agent:/, "");
  return (names[id] || id || "班底") + (body && body !== id ? " · " + body : "");
}
function bizStatus(value) { return BIZ_STATUS[String(value || "").toLowerCase()] || String(value || "状态未知"); }
function bizCap(value) { return BIZ_CAPS[value] || value; }
let currentTab = "cockpit";
/** 自动刷新定时器。 */
let autoTimer = null;
/** 自动刷新开着没有。 */
let autoOn = true;
let liveSource = null;
let liveRefreshAt = 0;
/** 产物中心当前筛选（all / daily / brief / report / handoff）。 */
let artifactKind = "all";
/** 产物中心当前选中的路径（空 = 没选）。 */
let selectedPath = "";
/** 最近一次 run 列表的来源（m1 / chain_log）。 */
let source = "";
/** 写操作 token（**只存在浏览器里**；**不进 URL、不打日志**）。 */
let consoleToken = "";
/** 401 之后「等老大输 token」的 Promise 求解器（`null` = 现在没有人在等）。 */
let tokenRetryResolve = null;

/** token 在 localStorage 里的键名。 */
const TOKEN_STORE_KEY = "bandi.console.token";

/** 取元素（省事）。 */
function $(id) { return document.getElementById(id); }

/** 转义（所有进 innerHTML 的外部文本都要过一遍）。 */
function esc(value) {
  if (value === null || value === undefined) { return ""; }
  return String(value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

/** 时间戳压成 "MM-DD HH:MM"。 */
function shortTime(ts) {
  if (!ts) { return "—"; }
  const text = String(ts).replace("T", " ");
  const m = text.match(/(\d{2}-\d{2})[ ]?(\d{2}:\d{2})/);
  return m ? (m[1] + " " + m[2]) : text.slice(0, 16);
}

/** 数字千分位。 */
function num(value) {
  if (typeof value !== "number" || !isFinite(value)) { return "—"; }
  return value.toLocaleString("zh-CN");
}

/** 字节数 ⇒ 人类可读。 */
function bytes(size) {
  if (typeof size !== "number" || !isFinite(size)) { return "—"; }
  if (size < 1024) { return size + " B"; }
  if (size < 1024 * 1024) { return (size / 1024).toFixed(1) + " KB"; }
  return (size / 1024 / 1024).toFixed(1) + " MB";
}

/** 状态徽标（state: ok / bad / warn / idle）。 */
function badge(state, label) {
  const key = state || "idle";
  return '<span class="badge" data-s="' + esc(key) + '">' + esc(label) + "</span>";
}

/** 取数据（**只读** ⇒ 不带 token）。 */
async function getJSON(path) {
  const resp = await fetch(path, { headers: { "Accept": "application/json" } });
  let payload = null;
  try { payload = await resp.json(); } catch (err) { payload = null; }
  return { status: resp.status, ok: resp.ok, payload: payload };
}

/** 错误说明（从响应体里挖 —— Phase 2 的错误体是 `{error:{code,message}}`）。 */
function errText(res, fallback) {
  const payload = res && res.payload;
  if (payload) {
    if (payload.error) {
      if (typeof payload.error === "object") {
        return String(payload.error.message || payload.error.code || "写操作失败");
      }
      return String(payload.error);
    }
    if (payload.errors && payload.errors.length) { return String(payload.errors[0]); }
  }
  return fallback || ("HTTP " + (res ? res.status : "?"));
}

/** 错误码（Phase 2 的错误体带 `code`）。 */
function errCode(res) {
  const payload = res && res.payload;
  if (payload && payload.error && typeof payload.error === "object") {
    return String(payload.error.code || "");
  }
  return "";
}

/* ── token ─────────────────────────────────────────────── */

/** 从 localStorage 读 token（**读不到就是没有**）。 */
function loadToken() {
  try {
    consoleToken = window.localStorage.getItem(TOKEN_STORE_KEY) || "";
  } catch (err) {
    consoleToken = "";
  }
  const chip = $("token-chip");
  if (chip) { chip.hidden = !consoleToken; }
}

/** 存 token（**只进 localStorage**）。 */
function saveToken(value) {
  consoleToken = String(value || "").trim();
  try {
    if (consoleToken) {
      window.localStorage.setItem(TOKEN_STORE_KEY, consoleToken);
    } else {
      window.localStorage.removeItem(TOKEN_STORE_KEY);
    }
  } catch (err) {
    /* localStorage 不可用 ⇒ 只是这次会话里有 */
  }
  const chip = $("token-chip");
  if (chip) { chip.hidden = !consoleToken; }
}

/** 打开 token 输入框 ⇒ 返回一个 Promise（老大输完 ⇒ 解析成 `true`；取消 ⇒ `false`）。

**为什么用 Promise 而不是「传一个回调」**：
调用方（`postJSON`）要**等**老大输完 token 才知道**最终**的结果
⇒ 回调式写法会让「重试的结果」与「第一次的结果」打架
（真机实测：审批成功了，页面却还挂着「没成」的提示，列表也不刷新）。
*/
function requestToken() {
  return new Promise(function (resolve) {
    tokenRetryResolve = resolve;
    $("token-err").textContent = "";
    $("token-input").value = consoleToken || "";
    $("tokenbox").classList.add("is-open");
    $("token-input").focus();
  });
}

/** 关掉 token 输入框（**不**结算 Promise —— 由调用方决定）。 */
function closeTokenBox() {
  $("tokenbox").classList.remove("is-open");
}

/** 发写请求（**一律带 token**）。

 * 401 ⇒ 弹 token 框（输好后自动重试这次动作）；
 * 其它错误 ⇒ 原样把**真错误**（含 M1 的 code）带出去。 */
async function postJSON(path, body, retried) {
  const headers = { "Accept": "application/json", "Content-Type": "application/json" };
  if (consoleToken) { headers["X-Console-Token"] = consoleToken; }
  const resp = await fetch(path, {
    method: "POST",
    headers: headers,
    body: JSON.stringify(body || {})
  });
  let payload = null;
  try { payload = await resp.json(); } catch (err) { payload = null; }
  const res = { status: resp.status, ok: resp.ok, payload: payload };

  if (resp.status !== 401) { return res; }

  // 401 ⇒ 要 token。**已经重试过一次还 401** ⇒ 如实报 401（**不许死循环**）。
  if (retried) { return res; }

  const gave = await requestToken();
  if (!gave) { return res; }        // 老大取消了 ⇒ 如实把 401 带回去
  return postJSON(path, body, true);  // 带 token 重试**一次**
}

/* ── 页签 ─────────────────────────────────────────────── */

function showTab(name) {
  if (name !== "theater") { stopTheater(); }
  currentTab = name;
  for (const tab of document.querySelectorAll(".tab")) {
    tab.setAttribute("aria-selected", tab.dataset.tab === name ? "true" : "false");
  }
  for (const pane of document.querySelectorAll(".pane")) {
    pane.classList.toggle("is-active", pane.id === "pane-" + name);
  }
  refreshCurrent();
}

const tabs = Array.from(document.querySelectorAll(".tab"));
tabs.forEach(function (tab, index) {
  tab.addEventListener("click", function () { showTab(tab.dataset.tab); });
  tab.addEventListener("keydown", function (event) {
    let next = null;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      next = tabs[(index + 1) % tabs.length];
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      next = tabs[(index - 1 + tabs.length) % tabs.length];
    } else if (event.key === "Home") {
      next = tabs[0];
    } else if (event.key === "End") {
      next = tabs[tabs.length - 1];
    }
    if (next) {
      event.preventDefault();
      next.focus();
      next.click();
    }
  });
});

/* ── 待审批（Phase 2B）───────────────────────────────── */

async function loadApprovals() {
  const res = await getJSON("/api/approvals");
  const box = $("approvals");
  const note = $("approvals-note");

  if (!res.ok || !res.payload) {
    note.textContent = "取不到";
    box.innerHTML = '<div class="empty">取不到待审批列表：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }

  const items = res.payload.items || [];
  const errors = res.payload.errors || [];
  const navBadge = $("nav-approvals");
  if (navBadge) { navBadge.textContent = items.length ? String(items.length) : ""; }
  const heroCount = $("hero-approvals");
  if (heroCount) { heroCount.textContent = String(items.length); }
  note.textContent = items.length + " 条在等" + (errors.length ? "（有来源读不到）" : "");

  let html = "";
  if (errors.length) {
    html += errors.map(function (e) {
      return '<div class="alert" data-s="warn">' + esc(e) + "</div>";
    }).join("");
  }
  if (!items.length) {
    html += '<div class="empty empty--approval"><b>现在没有要你拍板的事。</b>'
      + '<span>有审批卡时，会在这里出现正文、影响面和通过/驳回按钮。</span></div>';
  } else {
    html += '<div class="approvals">' + items.map(function (item) {
      const cardId = item.card_id || 0;
      const source = item.source === "m1_only" ? "无本地审批卡" : "本地审批卡";
      const wait = (typeof item.age_s === "number") ? Math.round(item.age_s) + " 秒" : "—";
      const title = item.title ? String(item.title) : "（无标题）";
      const canAct = cardId || (item.source === "m1_only" && item.run_id);
      const runAttr = item.source === "m1_only" && item.run_id
        ? ' data-run="' + esc(item.run_id) + '"' : "";
      const buttons = canAct
        ? '<button class="btn btn--ok" data-act="approve" data-card="' + esc(cardId)
          + '"' + runAttr + ' data-title="' + esc(title) + '">通过</button>'
          + '<button class="btn btn--bad" data-act="deny" data-card="' + esc(cardId)
          + '"' + runAttr + ' data-title="' + esc(title) + '">驳回</button>'
        : '<span class="badge" data-s="idle">没有本地审批卡 —— 不能在这里拍板</span>';
      const preview = item.prompt_preview
        ? '<div class="approval__prompt">' + esc(item.prompt_preview) + "</div>"
        : (item.source === "m1_only"
          ? '<div class="approval__prompt empty-inline">M1-only：本地没有正文；只能按 run 拍板（放行不跑 worker）</div>'
          : "");
      return '<div class="approval">'
        + '<div class="approval__title">' + esc(title) + "</div>"
        + preview
        + '<div class="approval__meta">'
        + "<span>卡号 " + esc(cardId) + "</span>"
        + "<span>run " + esc(item.run_id || "—") + "</span>"
        + "<span>等了 " + esc(wait) + "</span>"
        + "<span>" + esc(source) + "</span>"
        + "<span>" + (item.prompt_available ? "有正文" : "无正文（放行不跑 worker）") + "</span>"
        + "</div>"
        + '<div class="approval__actions">' + buttons + "</div>"
        + "</div>";
    }).join("") + "</div>";
  }
  box.innerHTML = html;

  for (const btn of box.querySelectorAll("button[data-act]")) {
    btn.addEventListener("click", function () { decideApproval(btn.dataset.act, btn); });
  }
}

/** 拍板（通过 / 驳回）—— **先 confirm 二次确认**，再发请求。 */
async function decideApproval(action, btn) {
  const cardId = btn.dataset.card;
  const runId = btn.dataset.run || "";
  const title = btn.dataset.title || "";
  const word = action === "approve" ? "通过" : "驳回";
  if (!window.confirm("确定" + word + "这条审批？\n\n" + title + "\n" + (runId ? "run：" + runId : "卡号：" + cardId))) {
    return;
  }
  btn.disabled = true;
  const body = runId ? { run_id: runId } : {};
  const res = await postJSON(
    "/api/approvals/" + encodeURIComponent(cardId) + "/" + action, body
  );
  btn.disabled = false;

  if (!res.ok) {
    const code = errCode(res);
    alert("没成：" + errText(res) + (code ? "\n（错误码：" + code + "）" : ""));
    return;
  }
  const payload = res.payload || {};
  if (payload.already) {
    alert("这张卡**已经拍过板**了 —— 本次没有重复执行。");
  } else if (payload.prompt_missing) {
    alert("已" + word + "，但**双库里没有这个事项的正文** ⇒ 没有跑 worker（不编正文）。");
  } else {
    alert("已" + word + "。M1 那边 run 状态：" + (payload.run_status || "—"));
  }
  loadApprovals();
  if (currentTab === "schedules") { loadWriteLog(); }
}

/* ── 派活（Phase 2D）───────────────────────────────────────── */

/** 任务状态 → 徽标颜色。 */
const JOB_STATES = {
  queued: "idle", running: "warn", ok: "ok", failed: "bad", timeout: "bad"
};

/** 任务状态 → 中文名。 */
const JOB_LABELS = {
  queued: "排队中", running: "跑着呢", ok: "完成", failed: "失败", timeout: "超时"
};

/**
 * 派活下拉的说明（**只分析，不改文件**）。
 *
 * **TASK-059 起只有 6 档**（老大钦定）⇒ 下面这张表按**执行器**给说明，
 * 选中哪一档就把那一档的 `note` 显示在下拉旁边。
 */
const ANALYTIC_ADVICE = {
  claude: "Claude Code 分析执行器 —— 只读（临时配置禁写文件与命令），只回答、不改代码。",
  kimi: "Kimi 分析执行器 —— 只读（只读 agent 定义，无写工具），只回答、不改代码。",
  deepseek: "DeepSeek 官方 API 直连 —— 纯 chat 接口（没有工具），只回答、不改代码。"
};

/** 派活下拉旁的固定说明（TASK-059 · 6 档口径）。 */
const DISPATCH_NOTE = "分析型（只读）；DeepSeek 档为 deepseek-flash（v4.1-flash 本机不可用，见 note）";

/** 自动路由表（TASK-060）—— 从 `GET /api/routing` 拉（**只读**）。 */
let routingTable = null;

/** 任务类型下拉里的「按任务类型自动选」那一项的值（**空串**）。 */
const AUTO_ROUTE_VALUE = "";

/**
 * 拉自动路由表（TASK-060）⇒ `GET /api/routing`（**只读**，不要 token）。
 *
 * * 路由表是**后端写死的常量** ⇒ 页面拿到的链路与实际跑的链路**永远一致**；
 * * 拉不到 ⇒ `routingTable = null`（页面退回到「没读到路由表」，**不编**）。
 */
async function loadRouting() {
  const res = await getJSON("/api/routing");
  routingTable = (res.ok && res.payload) ? res.payload : null;
  renderDispatchKinds();
  renderDispatchChain();
}

/**
 * 填「任务类型」下拉（TASK-060）。
 *
 * * 数据源：`/api/routing` 的 `kinds`（**后端写死** ⇒ 5 条规则永远齐）；
 * * 顺序就是路由表的顺序（**自动（默认）/ 代码 / 审查 / 长文 / 快速**）；
 * * 拉不到 ⇒ 只有一个「（没读到路由表）」选项（**不编**）。
 */
function renderDispatchKinds() {
  const sel = $("dispatch-kind");
  const kinds = (routingTable && routingTable.kinds) || [];
  if (!kinds.length) {
    sel.innerHTML = '<option value="">（没读到路由表）</option>';
    sel.disabled = true;
    return;
  }
  sel.disabled = false;
  sel.innerHTML = kinds.map(function (item) {
    return '<option value="' + esc(item.kind || "") + '"'
      + ">" + esc(item.label || item.kind || "") + "</option>";
  }).join("");
}

/** 当前选中的任务类型（`""` = 没选）。 */
function currentDispatchKind() {
  return $("dispatch-kind").value || "";
}

/**
 * 画「这条活会怎么走」（TASK-060）。
 *
 * * 形状：`code → Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro`；
 * * 后面附**回退上限**（最多尝试 N 次）⇒ 老大看得见**不会无限重试**。
 */
function renderDispatchChain() {
  const box = $("dispatch-chain");
  if (!box) { return; }
  const kind = currentDispatchKind();
  const routes = (routingTable && routingTable.routes) || [];
  const route = routes.find(function (item) { return item.kind === kind; });
  if (!route) {
    box.textContent = "—";
    return;
  }
  const labels = (route.steps || []).map(function (step) { return step.label; });
  const attempts = (routingTable && routingTable.max_attempts) || 3;
  const fallbacks = (routingTable && routingTable.max_fallbacks) || 2;
  box.textContent = route.kind + " → " + labels.join(" → ")
    + " · 最多尝试 " + attempts + " 次（回退 " + fallbacks + " 次）";
}

/** 当前选中的执行器串 ⇒ `{kind, value}`（kind 为 claude / kimi / deepseek）。 */
function currentDispatchExecutor() {
  const raw = $("dispatch-executor").value || "";
  const idx = raw.indexOf(":");
  if (idx < 0) { return { kind: raw, value: "" }; }
  return { kind: raw.slice(0, idx), value: raw.slice(idx + 1) };
}

/**
 * 填派活下拉框（TASK-059 · **只有 6 个精选模型**）。
 *
 * * 下拉的**显示名**是 `label`（如「Claude Fable 5.2」），
 *   **value** 是 `执行器:模型`（如 `claude:claude-fable-5-2`）；
 * * **worker / ollama 都不在这个下拉里** —— worker 跑飞书与审批链路，
 *   ollama 已被老大拍板移除 ⇒ 这里只放**分析型**的 6 档；
 * * 数据源：`/api/executors/settings` 的 `options.dispatch_models`
 *   （**写死的 6 档** ⇒ 永远有内容，不依赖线路）。
 */
function renderDispatchExecutors() {
  const sel = $("dispatch-executor");
  const options = (executorSettings && executorSettings.options) || {};
  const list = options.dispatch_models || [];
  const catalogHTML = modelCatalogOptionsHTML();

  if (!list.length && !catalogHTML) {
    sel.innerHTML = '<option value="">(没读到可用的模型)</option>';
    sel.disabled = true;
    renderDispatchModels();
    return;
  }
  sel.disabled = false;
  // **第一项是「按任务类型自动选」**（TASK-060）——
  // 选了它 ⇒ **不提交 executor** ⇒ 走任务类型的**自动路由链**（失败会自动回退）；
  // 显式挑了某一档 ⇒ 提交 `executor` ⇒ **按你指定的跑，不回退**。
  sel.innerHTML = '<option value="' + AUTO_ROUTE_VALUE + '"'
    + ' data-kind="" data-note="按任务类型自动选（失败会自动回退）"'
    + ">按任务类型自动选</option>" + list.map(function (item) {
    const value = String(item.executor || "") + ":" + String(item.model || "");
    return '<option value="' + esc(value) + '"'
      + ' data-kind="' + esc(item.executor || "") + '"'
      + ' data-note="' + esc(item.note || "") + '"'
      + ">" + esc(item.label || value) + "</option>";
  }).join("") + catalogHTML;
  renderDispatchModels();
}

/**
 * 填下拉旁的说明（**跟着选中的那一档走**）。
 *
 * * 选中哪一档就显示那一档的 `note` + 执行器的只读说明；
 * * 末尾固定附一句 6 档口径说明（**DeepSeek 档是 deepseek-flash**）。
 */
function renderDispatchModels() {
  const sel = $("dispatch-executor");
  const advise = $("dispatch-advise");
  const picked = currentDispatchExecutor();

  if (!picked.kind) {
    advise.textContent = "按任务类型自动选（路由链第一项）—— "
      + "失败会自动回退到下一项；" + DISPATCH_NOTE;
    return;
  }
  const option = sel.options[sel.selectedIndex];
  const note = (option && option.getAttribute("data-note")) || "";
  const kindNote = ANALYTIC_ADVICE[picked.kind] || "";
  advise.textContent = (note ? note + " —— " : "") + kindNote + " " + DISPATCH_NOTE;
}

/** 提交时用的执行器串（**执行器:模型** —— 下拉的 value 就是它）。 */
function dispatchExecutorValue() {
  return $("dispatch-executor").value || "";
}

/** 提交一条活 —— **先二次确认**，再 POST（401 复用 token 框）。 */
async function submitDispatch() {
  const box = $("dispatch-prompt");
  const note = $("dispatch-result");
  const prompt = box.value.trim();
  if (!prompt) {
    note.textContent = "先写一句要做什么。";
    return;
  }
  const executor = dispatchExecutorValue();
  const kind = currentDispatchKind();
  if (!kind && !executor) {
    note.textContent = "先选一个任务类型，或显式选一个模型（6 档里的一个）。";
    return;
  }
  // **谁说了算**（TASK-060）：
  // * 选了模型 ⇒ 显式执行（**不回退**）；
  // * 没选模型 ⇒ 走**任务类型的路由链**（失败**自动回退**）。
  const who = executor || (kind + " 路由链");
  if (!window.confirm("派这条活给 " + who + "？\n\n"
    + prompt)) {
    return;
  }
  const body = { prompt: prompt };
  if (kind) { body.kind = kind; }
  if (executor) { body.executor = executor; }
  const boundTask = $("dispatch-task").value.trim();
  if (boundTask) { body.task_id = boundTask; }
  $("btn-dispatch").disabled = true;
  const res = await postJSON("/api/dispatch", body);
  $("btn-dispatch").disabled = false;
  if (!res.ok) {
    const code = errCode(res);
    // **429 = 队列满了**（TASK-057）⇒ 给一句能直接照着做的说明。
    if (res.status === 429 || code === "queue_full") {
      // **后端那句本身就是一句完整的话**
      // （「队列满了（上限 N 条，含正在跑的那条）—— 等前面的跑完再提交。」）
      // ⇒ **原样显示**，别再套前缀（套一层就重复了）。
      const why = (res.payload && res.payload.error && res.payload.error.message) || "";
      note.textContent = why || "队列满了 —— 等前面的跑完再提交。";
      return;
    }
    note.textContent = "没成：" + errText(res) + (code ? ("（" + code + "）") : "");
    return;
  }
  const payload = res.payload || {};
  const pos = Number(payload.position || 0);
  note.textContent = (pos > 0 ? ("已入队，第 " + pos + " 位 · ") : "已入队 · ")
    + "job_id " + (payload.job_id || "—");
  box.value = "";
  loadJobs();
}

/** 拉最近的派活任务并渲染（**状态徽标 / 耗时 / 结果摘要 / 真错误**）。 */
async function loadJobs() {
  const res = await getJSON("/api/jobs?limit=20");
  const box = $("jobs");
  const note = $("jobs-note");
  if (!res.ok || !res.payload) {
    note.textContent = "取不到";
    box.innerHTML = '<div class="empty">取不到派活任务列表：<b>'
      + esc(errText(res)) + "</b></div>";
    return;
  }
  const items = res.payload.items || [];
  note.textContent = items.length + " 条 · 新的在前";
  if (!items.length) {
    box.innerHTML = '<div class="empty">还没有派过活（不是读不到，是真的没有）。</div>';
    return;
  }
  box.innerHTML = '<div class="jobs">' + items.map(function (job) {
    const st = String(job.status || "");
    const dur = (typeof job.duration_ms === "number") ? (job.duration_ms + " ms") : "—";
    const pos = Number(job.position || 0);
    // **排队中的活带位次**（第 N 位）—— 正在跑 / 已结束的没有位次。
    const label = (st === "queued" && pos > 0)
      ? (JOB_LABELS[st] + "（第 " + pos + " 位）") : (JOB_LABELS[st] || st);
    let html = '<div class="job" data-job-id="' + esc(job.job_id || "") + '">'
      + '<div class="job__top">'
      + badge(JOB_STATES[st] || "idle", label)
      + '<span class="job__id">' + esc(job.job_id || "—") + "</span>"
      + '<span class="job__exec">' + esc(job.executor || "—") + "</span>"
      + ((job.model && job.model !== job.executor)
        ? '<span class="job__exec">模型 ' + esc(job.model) + "</span>" : "")
      + ((job.kind)
        ? '<span class="job__exec">类型 ' + esc(job.kind) + "</span>" : "")
      + ((Number(job.attempt || 1) > 1)
        ? '<span class="job__exec">第 ' + esc(job.attempt) + " 次</span>" : "")
      + ((job.fallback_of)
        ? '<span class="job__exec">回退自 ' + esc(job.fallback_of) + "</span>" : "")
      + "</div>"
      + '<div class="job__meta">'
      + "<span>建 " + esc(shortTime(job.created_at)) + "</span>"
      + "<span>耗时 " + esc(dur) + "</span>"
      + "</div>"
      + '<div class="job__summary">' + esc(job.prompt_preview || "") + "</div>";
    if (job.result_summary) {
      html += '<div class="job__summary">' + esc(job.result_summary) + "</div>";
    }
    if (job.error) {
      html += '<div class="job__error">' + esc(job.error) + "</div>";
    }
    // **只有排队中的能取消**（正在跑的取消不了 —— 后端也会拦）。
    if (st === "queued") {
      html += '<div><button class="btn job__cancel" data-cancel-job="'
        + esc(job.job_id || "") + '">取消这条</button></div>';
    }
    return html + "</div>";
  }).join("") + "</div>";
}

/** 取消一条**排队中**的活（TASK-057）⇒ `POST /api/jobs/{id}/cancel`。 */
async function cancelJob(jobId) {
  if (!jobId) { return; }
  if (!window.confirm("取消排队中的这条活？\n\njob_id " + jobId)) { return; }
  const res = await postJSON("/api/jobs/" + encodeURIComponent(jobId) + "/cancel", {});
  if (!res.ok) {
    const code = errCode(res);
    $("jobs-note").textContent = "没取消成：" + errText(res)
      + (code ? ("（" + code + "）") : "");
    loadJobs();
    return;
  }
  $("jobs-note").textContent = "已取消 · job_id " + jobId;
  loadJobs();
}

/* ── 驾驶舱 ───────────────────────────────────────────── */

async function loadHealth() {
  const res = await getJSON("/api/health");
  if (!res.ok || !res.payload) {
    return { ok: false, detail: errText(res, "健康接口没响应") };
  }
  return { ok: true, data: res.payload };
}

/* 页面构建标识：由服务端在 index.html 里注入；health.build 与它不一致 ⇒ 自动刷新。 */
const PAGE_BUILD = (document.querySelector('meta[name="console-build"]') || {}).content || "—";

function syncBuildChip() {
  const chip = $("build-chip");
  if (chip) { chip.querySelector("b").textContent = PAGE_BUILD; }
}


function dedupeBoardCards(cards) {
  const byRun = new Map();
  const out = [];
  for (const card of cards) {
    const runId = card.run_id || "";
    if (!runId) { out.push(card); continue; }
    const prev = byRun.get(runId);
    if (!prev) { byRun.set(runId, card); out.push(card); continue; }
    const prevFeishu = (prev.subtitle || prev.agent || "") === "feishu";
    const curFeishu = (card.subtitle || card.agent || "") === "feishu";
    if (curFeishu && !prevFeishu) {
      const index = out.indexOf(prev);
      if (index >= 0) { out[index] = card; }
      byRun.set(runId, card);
    }
  }
  return out;
}

async function loadBusinessBrief() {
  const dateEl = $("today-label");
  if (dateEl) {
    const now = new Date();
    dateEl.textContent = now.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", weekday: "short" });
  }
  const [boardRes, agentsRes, metricsRes] = await Promise.all([
    getJSON("/api/board"),
    getJSON("/api/agents"),
    getJSON("/api/metrics")
  ]);
  const board = (boardRes.ok && boardRes.payload) ? boardRes.payload : {};
  const cards = dedupeBoardCards((board.cards || []).filter(function (c) { return c.kind !== "run"; }));
  const counts = {};
  cards.forEach(function (c) { counts[c.lane] = (counts[c.lane] || 0) + 1; });
  const metrics = (metricsRes.ok && metricsRes.payload) ? metricsRes.payload : {};
  const overdue = Number(metrics.overdue_tasks || 0);
  const kpis = [
    { k: "等你拍板", v: counts.human || 0, s: (counts.human ? "warn" : "ok"), sub: "需要你确认" },
    { k: "推进中", v: counts.doing || 0, s: "ok", sub: "团队正在做" },
    { k: "待验收", v: counts.review || 0, s: "warn", sub: "等你或独立评审" },
    { k: "需处理", v: (counts.blocked || 0) + (counts.dead || 0), s: ((counts.blocked || 0) + (counts.dead || 0) ? "bad" : "ok"), sub: "失败 / 死信" },
    { k: "已超时", v: overdue, s: (overdue ? "bad" : "ok"), sub: "过截止时间" }
  ];
  const box = $("brief-kpis");
  if (box) {
    box.innerHTML = kpis.map(function (x) {
      return '<div class="brief-kpi" data-s="' + esc(x.s) + '"><span>' + esc(x.k) + '</span><b>' + esc(x.v) + '</b><small>' + esc(x.sub) + '</small></div>';
    }).join("");
  }
  const focus = cards.filter(function (c) { return c.lane !== "done"; }).slice(0, 4);
  const focusBox = $("brief-focus");
  const focusNote = $("brief-focus-note");
  if (focusBox) {
    focusBox.innerHTML = focus.length ? focus.map(function (c) {
      return '<div class="brief-item"><span class="brief-item__lane">' + esc(BIZ_LANES[c.lane] || c.lane || "业务") + '</span>'
        + '<div><div class="brief-item__title">' + esc(c.title || "未命名业务") + '</div>'
        + '<div class="brief-item__meta">' + esc(c.next || c.subtitle || "打开业务看细节") + '</div></div>'
        + '<span class="brief-item__meta">' + esc(c.agent || "自动派单") + '</span></div>';
    }).join("") : '<div class="empty"><b>今天没有卡住的业务。</b><span>新任务可以从下面「下一条任务」直接下达。</span></div>';
  }
  if (focusNote) { focusNote.textContent = focus.length ? focus.length + " 条优先" : "清空"; }

  const teamBox = $("brief-team");
  const agents = ((agentsRes.ok && agentsRes.payload) ? (agentsRes.payload.agents || []) : [])
    .filter(function (a) { return a.id !== "zcode"; });
  if (teamBox) {
    const ready = agents.filter(function (a) { return a.verified === true && a.health === "ok"; }).length;
    const waiting = agents.length - ready;
    teamBox.innerHTML = '<div class="team-line"><b>可用员工</b><span>' + ready + ' 人</span></div>'
      + '<div class="team-line"><b>待处理 / 待登录</b><span>' + waiting + ' 人</span></div>'
      + agents.slice(0, 5).map(function (a) {
        const state = a.health === "ok" ? "在线" : (a.health === "degraded" ? "降级" : (a.health === "auth_required" ? "待登录" : "待验证"));
        return '<div class="team-line"><b>' + esc(a.name) + '</b><span>' + esc(state) + '</span></div>';
      }).join("");
  }

  const flowDefs = [
    { key: "todo", name: "接单", hint: "待开始", lanes: ["todo"] },
    { key: "doing", name: "推进", hint: "正在做", lanes: ["doing"] },
    { key: "review", name: "待验收", hint: "等确认", lanes: ["review"] },
    { key: "done", name: "完成", hint: "已交付", lanes: ["done"] },
    { key: "human", name: "卡住", hint: "需要你 / 异常", lanes: ["human", "blocked", "dead"] }
  ];
  const flowRail = $("flow-rail");
  if (flowRail) {
    flowRail.innerHTML = flowDefs.map(function (def) {
      const items = cards.filter(function (c) { return def.lanes.indexOf(c.lane) >= 0; });
      const shown = items.slice(0, 3);
      return '<div class="flow-stage" data-s="' + esc(def.key) + '" data-count="' + items.length + '">'
        + '<div class="flow-stage__name">' + esc(def.name) + '</div>'
        + '<b class="flow-stage__count">' + items.length + '</b>'
        + '<div class="flow-stage__hint">' + esc(def.hint) + '</div>'
        + '<div class="flow-stage__items">' + shown.map(function (c) {
            return '<button class="flow-stage__item" data-flow-task="' + esc(c.detail_id || "") + '" title="' + esc(c.title || "") + '">' + esc(c.title || "未命名业务") + '</button>';
          }).join("") + (items.length > shown.length ? '<span class="flow-stage__hint">还有 ' + (items.length - shown.length) + ' 条</span>' : "") + '</div></div>';
    }).join("");
  }
  const nextBox = $("flow-next");
  if (nextBox) {
    const urgent = cards.filter(function (c) { return ["human", "blocked", "dead"].indexOf(c.lane) >= 0; });
    const review = cards.filter(function (c) { return c.lane === "review"; });
    const items = urgent.concat(review).slice(0, 3);
    const actions = items.map(function (c) {
      const what = c.lane === "human" ? "等你拍板" : (c.lane === "review" ? "去验收" : "处理异常");
      return '<span class="flow-next__item">' + esc(what) + '：' + esc(c.title || "未命名业务") + '</span>';
    });
    nextBox.innerHTML = '<span class="flow-next__label">下一步</span>'
      + (actions.length ? actions.join("") : '<span class="flow-next__empty">没有卡点，可以接一条新业务。</span>')
      + '<button class="btn" id="btn-flow-new">＋ 新建业务</button>';
  }
}

document.addEventListener("click", function (event) {
  const flow = event.target.closest("[data-flow-task]");
  if (flow) { openTaskDrawer(flow.getAttribute("data-flow-task")); return; }
  if (event.target.closest("#btn-flow-new")) { openTaskCreate(); }
});

async function loadCockpit() {
  const health = await loadHealth();
  const runsRes = await getJSON("/api/runs?limit=20");
  const issues = [];

  /* ── 状态条 ── */
  const stats = [];
  if (!health.ok) {
    stats.push({ k: "健康", v: "探不到", s: "bad", sub: health.detail });
    issues.push({ s: "bad", text: "健康接口探不到：" + health.detail });
  } else {
    const h = health.data;
    if (h.build && PAGE_BUILD !== "—" && h.build !== PAGE_BUILD) {
      // 服务端已更新 ⇒ 重新拉页面（旧页面不会自己变新）
      location.reload();
      return;
    }
    const m1 = h.m1 || {};
    if (m1.ok === true) {
      stats.push({ k: "M1", v: m1.degraded ? "降级" : "正常", s: m1.degraded ? "warn" : "ok", sub: m1.base_url || "" });
      if (m1.degraded) { issues.push({ s: "warn", text: "M1 自报降级（degraded=true）。" }); }
    } else if (m1.ok === false) {
      stats.push({ k: "M1", v: "异常", s: "bad", sub: m1.base_url || "" });
      issues.push({ s: "bad", text: "M1 的 /healthz 回了失败（HTTP " + (m1.http_status || "?") + "）。" });
    } else {
      stats.push({ k: "M1", v: "没响应", s: "warn", sub: m1.base_url || "" });
      issues.push({ s: "warn", text: "M1 没响应 —— 数据源不可用（运行列表可能只剩兜底口径）。" });
    }

    const gw = h.gateway || {};
    const dl = h.daily || {};
    stats.push({
      k: "飞书网关", v: gw.running === true ? "在跑" : (gw.running === false ? "没在跑" : "未知"),
      s: gw.running === true ? "ok" : (gw.running === false ? "bad" : "idle"),
      sub: gw.detail || ""
    });
    stats.push({
      k: "日报调度", v: dl.running === true ? "在跑" : (dl.running === false ? "没在跑" : "未知"),
      s: dl.running === true ? "ok" : (dl.running === false ? "bad" : "idle"),
      sub: dl.detail || ""
    });

    // T21b：简报调度（下次时间）与待审批数（来自 /api/health 的 brief / approvals）
    const br = h.brief || {};
    const brReason = {
      missing: "loop.log 不存在",
      read_error: "loop.log 读不了",
      no_line: "没有 next run 行",
      tz_unavailable: "时区库不可用",
      bad_line: "next run 行格式不对"
    }[br.reason] || "";
    stats.push({
      k: "简报调度", v: br.available === true ? (br.stale ? "已过期" : "已排") : "未知",
      s: br.available === true ? (br.stale ? "warn" : "idle") : "warn",
      sub: br.available === true ? shortTime(br.next_run_at) : (brReason || br.source || "loop.log 不可用")
    });
    if (br.available !== true) {
      issues.push({ s: "warn", text: "简报调度探不到：" + (brReason || "loop.log 不可用") + "。" });
    }
    const ap = h.approvals || {};
    const apCount = (typeof ap.count === "number") ? ap.count : null;
    const apPartial = ap.partial === true || (Array.isArray(ap.errors) && ap.errors.length > 0);
    stats.push({
      k: "待审批",
      v: apCount === null ? "未知" : (apPartial ? "≥ " + apCount + " 条" : apCount + " 条"),
      s: apPartial ? "warn" : (apCount === null ? "idle" : (apCount > 0 ? "warn" : "ok")),
      sub: apPartial ? "M1 不可用：仅本地账" : "本地+M1；30 秒缓存"
    });
    if (apPartial) {
      issues.push({ s: "warn", text: "待审批数只统计到本地账（M1 探不到），卡片显示为下界。" });
    }
    if (apCount !== null && apCount > 0) {
      issues.push({ s: "warn", text: "有 " + apCount + " 条待审批 —— 见驾驶舱待审批区。" });
    }

    if (gw.running === false) { issues.push({ s: "bad", text: "飞书网关没在跑 —— 飞书单子进不来。" }); }
    if (dl.running === false) { issues.push({ s: "bad", text: "日报循环没在跑 —— 今天的日报出不来。" }); }
    if (gw.running === null || dl.running === null) {
      issues.push({ s: "warn", text: "进程探测没给出结论（是「不知道」，不是「没跑」）。" });
    }
  }

  /* ── 今日运行 ── */
  const runsBox = $("runs");
  const note = $("runs-note");
  if (!runsRes.ok || !runsRes.payload) {
    source = "";
    $("src").textContent = "—";
    note.textContent = "取不到";
    runsBox.innerHTML = '<div class="empty">取不到 run 列表：<b>' + esc(errText(runsRes)) + "</b></div>";
    issues.push({ s: "bad", text: "run 列表取不到：" + errText(runsRes) });
  } else {
    source = runsRes.payload.source || "";
    $("src").textContent = source === "m1" ? "M1 账本" : (source === "chain_log" ? "任务日志" : "—");
    const runs = runsRes.payload.runs || [];
    const tasksRes = await getJSON("/api/tasks?limit=100");
    const taskMap = {};
    if (tasksRes.ok && tasksRes.payload) {
      for (const task of (tasksRes.payload.items || [])) {
        if (task.run_id) {
          if (!taskMap[task.run_id] || task.source === "feishu") { taskMap[task.run_id] = task; }
        }
      }
    }
    note.textContent = runs.length + " 条 · 来源 " + (source === "m1" ? "M1 账本" : "本地任务日志");
    if (source === "chain_log") {
      issues.push({ s: "warn", text: "M1 列表接口不可用，现在看的是本地任务日志兜底 —— 状态是「未知」，不是真实状态。" });
    }
    if (!runs.length) {
      runsBox.innerHTML = '<div class="empty">这个窗口<b>一条 run 都没有</b>。</div>';
    } else {
      runsBox.innerHTML = '<div class="runs">' + runs.map(function (run) {
        const rid = String(run.run_id || "");
        const task = taskMap[rid] || {};
        const title = task.title || (run.title ? String(run.title) : "一次业务执行");
        const meta = [task.task_type ? bizType(task.task_type) : "", task.source === "feishu" ? "飞书" : "班底", shortTime(run.ts)].filter(Boolean).join(" · ");
        return '<div class="run" data-run-id="' + esc(rid) + '">'
          + '<div><div class="run__title">' + esc(title) + '</div>'
          + '<div class="run__meta"><span>' + esc(meta) + '</span></div></div>'
          + badge(bizStatus(run.status), bizStatus(run.status))
          + '</div>';
      }).join("") + "</div>";
    }
  }

  /* ── 异常区 ── */
  const issuesBox = $("issues");
  if (!issues.length) {
    issuesBox.innerHTML = '<div class="alert" data-s="ok">没有发现异常。</div>';
  } else {
    issuesBox.innerHTML = issues.map(function (item) {
      return '<div class="alert" data-s="' + esc(item.s) + '">' + esc(item.text) + "</div>";
    }).join("");
  }

  /* ── 状态条渲染 ── */
  $("stats").innerHTML = stats.map(function (item) {
    return '<div class="stat" data-s="' + esc(item.s) + '">'
      + '<span class="stat__k">' + esc(item.k) + "</span>"
      + '<span class="stat__v"><span class="dot" data-s="' + esc(item.s) + '"></span>'
      + esc(item.v) + "</span>"
      + '<span class="stat__sub">' + esc(item.sub || "") + "</span>"
      + "</div>";
  }).join("");
}

/* ── 产物中心 ─────────────────────────────────────────── */

const KIND_LABELS = {
  all: "全部", daily: "日报", brief: "简报", report: "报告", handoff: "回执"
};

function renderFilters() {
  const box = $("afilters");
  box.innerHTML = Object.keys(KIND_LABELS).map(function (key) {
    return '<button class="chip" data-kind="' + esc(key) + '" aria-pressed="'
      + (artifactKind === key ? "true" : "false") + '">' + esc(KIND_LABELS[key]) + "</button>";
  }).join("");
  for (const chip of box.querySelectorAll(".chip")) {
    chip.addEventListener("click", function () {
      artifactKind = chip.dataset.kind;
      selectedPath = "";
      renderFilters();
      loadArtifacts();
    });
  }
}

async function loadArtifacts() {
  const res = await getJSON("/api/artifacts?kind=" + encodeURIComponent(artifactKind) + "&limit=50");
  const list = $("alist");
  const note = $("anote");

  if (!res.ok || !res.payload) {
    note.textContent = "取不到";
    list.innerHTML = '<div class="empty">取不到产物列表：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }

  const items = res.payload.items || [];
  const errors = res.payload.errors || [];
  note.textContent = items.length + " 条"
    + (res.payload.truncated ? "（已截断）" : "")
    + " · 来源 " + (res.payload.source === "log" ? "日志行" : "真实文件");

  if (errors.length) {
    list.innerHTML = errors.map(function (e) {
      return '<div class="alert" data-s="warn">这个来源读不到：' + esc(e) + "</div>";
    }).join("")
      + (items.length ? items.map(itemHTML).join("") : "");
  } else if (!items.length) {
    list.innerHTML = '<div class="empty">这个筛选下<b>没有产物</b>（不是读不到，是真的没有）。</div>';
    return;
  } else {
    list.innerHTML = items.map(itemHTML).join("");
  }

  for (const node of list.querySelectorAll(".aitem")) {
    node.addEventListener("click", function () {
      selectedPath = node.dataset.path;
      for (const other of list.querySelectorAll(".aitem")) {
        other.classList.toggle("is-active", other.dataset.path === selectedPath);
      }
      loadArtifactContent(selectedPath);
    });
  }
}

function itemHTML(item) {
  const when = item.date || shortTime(item.mtime);
  return '<button class="aitem' + (item.path === selectedPath ? " is-active" : "") + '" data-path="'
    + esc(item.path) + '">'
    + '<div class="aitem__title">' + esc(item.title) + "</div>"
    + '<div class="aitem__meta">'
    + "<span>" + esc(when) + "</span>"
    + "<span>" + esc(bytes(item.size)) + "</span>"
    + "<span>" + esc(item.kind) + "</span>"
    + "</div></button>";
}

async function loadArtifactContent(path) {
  const title = $("apreview-title");
  const pathBox = $("apreview-path");
  const body = $("apreview-body");
  title.textContent = "读取中…";
  pathBox.textContent = path;
  body.textContent = "";

  const res = await getJSON("/api/artifacts/content?path=" + encodeURIComponent(path));
  if (!res.ok || !res.payload) {
    title.textContent = "读不到内容";
    body.textContent = errText(res, ("HTTP " + res.status));
    return;
  }
  title.textContent = "内容预览 · " + bytes(res.payload.size) + " · " + shortTime(res.payload.mtime);
  pathBox.textContent = res.payload.path;
  body.textContent = res.payload.content;
}

/* ── 执行器（只读现状 + Phase 2C 默认执行器）───────────────── */

/** 执行器 id → 注册表里的字段名（**口径一处**）。 */
const DEFAULT_FIELD = {
  "claude-hand": "default_hand_profile",
  "feishu-worker": "default_worker_profile"
};

/** 当前注册表设置（页面内的一份副本，供渲染下拉框用）。 */
let executorSettings = null;
let modelCatalog = null;

async function loadModelCatalog() {
  const res = await getJSON("/api/models");
  modelCatalog = (res.ok && res.payload && res.payload.agents) ? res.payload.agents : [];
}

function modelCatalogOptionsHTML() {
  if (!modelCatalog || !modelCatalog.length) { return ""; }
  return modelCatalog.map(function (agent) {
    const prefix = agent.headless === false ? agent.label + "（需 TTY）" : agent.label;
    return (agent.groups || []).map(function (group) {
      const opts = (group.models || []).map(function (m) {
        return '<option value="' + esc(m.value) + '"'
          + ' data-kind="' + esc(agent.id) + '"'
          + ' data-note="' + esc(prefix + " · " + group.label) + '">'
          + esc(m.label) + "</option>";
      }).join("");
      return opts ? '<optgroup label="' + esc(prefix + " · " + group.label) + '">' + opts + "</optgroup>" : "";
    }).join("");
  }).join("");
}

async function loadExecutors() {
  const res = await getJSON("/api/executors");
  const box = $("execs");
  if (!res.ok || !res.payload) {
    box.innerHTML = '<div class="empty">取不到执行器信息：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const list = res.payload.executors || [];
  const errors = res.payload.errors || [];
  $("exec-errors").innerHTML = errors.length
    ? '<div class="empty">部分线路配置需要确认；现有派单不受影响。</div>' : "";
  let html = "";
  if (!list.length) {
    html += '<div class="empty">没有执行器信息（不是读不到，是真的没有）。</div>';
  } else {
    html += list.map(function (ex) {
      const statusState = ex.status === "running" ? "ok" : (ex.status === "stopped" ? "bad" : "idle");
      const statusLabel = ex.status === "running" ? "在跑" : (ex.status === "stopped" ? "停了" : "未知");
      return '<div class="exec">'
        + '<div class="exec__name">' + esc(ex.id === "claude-hand" ? "Claude Code（执行）" : ex.name) + "</div>"
        + '<div class="exec__kind">' + esc(ex.id === "dsh-lead" ? "业务编排" : "执行通道") + "</div>"
        + '<dl class="kv">'
        + "<dt>模型</dt><dd>" + esc(/harness|headless|profile|patch/i.test(ex.model || "") ? "由系统默认" : (ex.model || "随任务")) + "</dd>"
        + "<dt>状态</dt><dd>" + badge(statusState, statusLabel) + "</dd>"
        + "<dt>最近活动</dt><dd>" + esc(ex.last_seen || "暂无") + "</dd>"
        + "<dt>备注</dt><dd>" + esc(/patch|headless|Phase|allow/i.test(ex.note || "") ? "由系统配置管理" : (ex.note || "—")) + "</dd>"
        + "</dl>"
        + defaultExecutorHTML(ex)
        + "</div>";
    }).join("");
  }
  box.innerHTML = html;
  bindDefaultExecutorButtons(box);
}

/** 每张执行器卡下方的「默认执行器」控件（**只有手与 worker 可改**）。 */
function defaultExecutorHTML(ex) {
  const field = DEFAULT_FIELD[ex.id];
  if (!field) {
    // 会话模型（脑）⇒ **只读展示**（改它属于动 DSH 的运行时）。
    return '<details class="exec__advanced"><summary>高级设置</summary><div class="exec__default">'
      + '<div class="exec__default-title">默认执行器</div>'
      + '<div class="exec__default-row"><span class="badge" data-s="idle">只读</span></div>'
      + '<div class="exec__default-note">由 DSH 运行时决定，控制台不改。</div>'
      + "</div></details>";
  }

  const options = (executorSettings && executorSettings.options) || {};
  const values = (ex.id === "claude-hand")
    ? (options.hand_profiles || [])
    : (options.worker_profiles || []);
  const current = (executorSettings && executorSettings.current) || {};
  const picked = current[field] || "";

  let select = '<select class="sel" id="sel-' + esc(ex.id) + '">';
  select += '<option value="">（未设置，用系统默认）</option>';
  values.forEach(function (v) {
    select += '<option value="' + esc(v) + '"' + (v === picked ? " selected" : "") + ">"
      + esc(v) + "</option>";
  });
  select += "</select>";

  return '<details class="exec__advanced"><summary>高级设置</summary><div class="exec__default">'
    + '<div class="exec__default-title">默认执行器</div>'
    + '<div class="exec__default-row">'
    + select
    + '<button class="btn" data-save-default="' + esc(ex.id) + '">保存为默认</button>'
    + "</div>"
    + '<div class="exec__default-note">当前：<b>'
    + esc(picked || "（未设置，用系统默认）")
    + "</b> —— 保存会先写快照（可回滚）。</div>"
    + "</div></details>";
}

/** 把「保存为默认」按钮绑上事件。 */
function bindDefaultExecutorButtons(box) {
  for (const btn of box.querySelectorAll("button[data-save-default]")) {
    btn.addEventListener("click", function () { saveDefaultExecutor(btn); });
  }
}

/** 保存默认执行器 —— **先 confirm 二次确认**，再发请求。 */
async function saveDefaultExecutor(btn) {
  const exId = btn.dataset.saveDefault;
  const field = DEFAULT_FIELD[exId];
  const sel = $("sel-" + exId);
  if (!field || !sel) { return; }

  const value = sel.value;
  const current = (executorSettings && executorSettings.current) || {};
  const oldValue = current[field] || "（未设置，用系统默认）";
  const newValue = value || "（未设置，用系统默认）";

  if (value === "") {
    alert("本轮 2C 只支持「选一个默认值」—— 取消设置（置空）还没做。");
    return;
  }
  if (!window.confirm("把默认执行器从「" + oldValue + "」改为「" + newValue + "」？\n\n"
    + "会写一份快照（可回滚），只改控制台自己的登记簿。")) {
    return;
  }

  const body = {};
  body[field] = value;
  btn.disabled = true;
  const res = await postJSON("/api/executors/settings", body);
  btn.disabled = false;

  if (!res.ok) {
    const code = errCode(res);
    alert("没成：" + errText(res) + (code ? "\n（错误码：" + code + "）" : ""));
    return;
  }
  const payload = res.payload || {};
  alert("已保存为默认：" + newValue
    + (payload.snapshot ? ("\n快照：" + payload.snapshot) : ""));
  await refreshExecutorSettings();
  loadExecutors();
  loadSnapshots();
}

/* ── 执行器注册表设置（Phase 2C）────────────────────────── */

async function refreshExecutorSettings() {
  const res = await getJSON("/api/executors/settings");
  if (!res.ok || !res.payload) {
    executorSettings = null;
    return;
  }
  executorSettings = res.payload;
}

/* ── 快照与回滚（Phase 2C）──────────────────────────────── */

async function loadSnapshots() {
  const res = await getJSON("/api/snapshots");
  const box = $("snapshots");
  const note = $("snapshots-note");
  if (!res.ok || !res.payload) {
    note.textContent = "取不到";
    box.innerHTML = '<div class="empty">取不到快照列表：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const items = res.payload.snapshots || [];
  note.textContent = items.length + " 份 · 新的在前";
  if (!items.length) {
    box.innerHTML = '<div class="empty">还没有快照（不是读不到，是真的没有）。<br>'
      + "改一次默认执行器就会自动留一份。</div>";
    return;
  }
  box.innerHTML = '<div class="snapshots">' + items.map(function (item) {
    return '<div class="snapshot">'
      + '<div><div class="snapshot__name">' + esc(item.name) + "</div>"
      + '<div class="snapshot__meta">' + esc(item.created_at || "—") + " · "
      + esc(bytes(item.size)) + "</div></div>"
      + '<button class="btn btn--bad" data-rollback="' + esc(item.name)
      + '">回滚到此版本</button>'
      + "</div>";
  }).join("") + "</div>";

  for (const btn of box.querySelectorAll("button[data-rollback]")) {
    btn.addEventListener("click", function () { doRollback(btn); });
  }
}

/** 回滚 —— **二次确认**（回滚会覆盖当前注册表）。 */
async function doRollback(btn) {
  const name = btn.dataset.rollback;
  if (!window.confirm("回滚到快照「" + name + "」？\n\n当前注册表会被覆盖成快照里的内容"
    + "（覆盖前也会先留一份快照，撤得回来）。")) {
    return;
  }
  btn.disabled = true;
  const res = await postJSON("/api/rollback", { snapshot: name });
  btn.disabled = false;

  if (!res.ok) {
    const code = errCode(res);
    alert("没成：" + errText(res) + (code ? "\n（错误码：" + code + "）" : ""));
    return;
  }
  alert("已回滚到：" + name);
  await refreshExecutorSettings();
  loadSnapshots();
  loadExecutors();
}

/* ── 业务看板（P1）────────────────────────────────────── */

const BOARD_STATE = {
  todo: "idle", doing: "ok", human: "warn", review: "warn", verified: "ok", done: "ok", blocked: "bad", dead_letter: "bad", auth_required: "warn", rejected: "bad", waiting_dependency: "warn",
  queued: "idle", created: "idle",
  running: "ok", started: "ok",
  waiting_approval: "warn", paused: "warn",
  ok: "ok", succeeded: "ok",
  failed: "bad", timeout: "bad", cancelled: "bad", outcome_unknown: "bad", degraded: "bad",
};

async function loadOrcaActive() {
  const box = $("orca-active");
  if (!box) { return; }
  const res = await getJSON("/api/orca/active");
  if (!res.ok || !res.payload) {
    box.innerHTML = '<span class="orca-active__label">Orca 活跃</span><span class="orca-active__empty">取不到</span>';
    return;
  }
  const items = res.payload.items || [];
  if (!items.length) {
    box.innerHTML = '<span class="orca-active__label">Orca 活跃</span><span class="orca-active__empty">没有运行中的 Orca worker</span>';
    return;
  }
  box.innerHTML = '<span class="orca-active__label">Orca 活跃 ' + items.length + '</span>'
    + items.map(function (item) {
      const agent = String(item.agent || "").replace("orca:", "") || "—";
      const state = item.agent_state || item.status || "—";
      const cls = item.done ? " is-done" : (item.error ? " is-bad" : "");
      return '<span class="orca-active__item' + cls + '" title="' + esc(item.workspace_id || "") + '">'
        + esc(agent) + ' · ' + esc(state) + ' · ' + esc(item.age_min || 0) + 'm</span>';
    }).join("");
}

async function loadLanes() {
  const box = $("lane-note");
  if (!box) { return; }
  const res = await getJSON("/api/lanes");
  if (!res.ok || !res.payload) { box.textContent = "产线 —"; return; }
  const lanes = res.payload.lanes || [];
  box.textContent = lanes.map(function (lane) {
    return (lane.label || lane.id) + " " + (lane.active_tasks || 0) + "/" + (lane.tasks || 0);
  }).join(" · ");
}

async function loadBoard() {
  const box = $("board");
  const note = $("board-note");
  if (box) { box.setAttribute("aria-busy", "true"); }
  const res = await getJSON("/api/board");
  if (box) { box.setAttribute("aria-busy", "false"); }
  if (!res.ok || !res.payload) {
    note.textContent = "取不到";
    box.innerHTML = '<div class="empty">取不到业务看板：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const payload = res.payload;
  const lanes = payload.lanes || [];
  const cards = dedupeBoardCards((payload.cards || []).filter(function (c) { return c.kind !== "run"; }));
  const errors = payload.errors || [];
  note.textContent = cards.length + " 条业务 · 实时聚合";
  loadLanes();
  loadOrcaActive();

  let html = "";
  if (errors.length) {
    html += '<div class="board__errors">' + errors.map(function (e) {
      return '<div class="alert" data-s="warn">' + esc(e) + "</div>";
    }).join("") + "</div>";
  }
  html += '<div class="board__grid">' + lanes.map(function (lane) {
    const laneCards = cards.filter(function (card) { return card.lane === lane.id; });
    const caps = {doing: 5, human: 5, review: 5};
    const cap = caps[lane.id];
    const over = cap && laneCards.length > cap;
    const countLabel = cap ? (laneCards.length + " / " + cap) : String(laneCards.length);
    let col = '<section class="board__col" data-lane="' + esc(lane.id) + '">'
      + '<div class="board__colhead"><span>' + esc(lane.title) + "</span>"
      + '<b class="' + (over ? "is-over" : "") + '">' + countLabel + "</b></div>"
      + '<div class="board__hint">' + esc(lane.hint) + "</div>"
      + '<div class="board__cards">';
    if (!laneCards.length) {
      const emptyText = lane.id === "human" ? "没有需要你拍板的"
        : lane.id === "done" ? "还没有完成项" : "这一列暂时没有";
      col += '<div class="board__empty">' + emptyText + '</div>';
    } else {
      col += laneCards.map(function (card, index) {
        const st = BOARD_STATE[card.status] || "idle";
        return '<article class="bcard" data-lane="' + esc(card.lane || "") + '" data-kind="' + esc(card.kind) + '" '
          + 'data-detail-id="' + esc(card.detail_id || "") + '" '
          + 'data-card-id="' + esc(card.card_id == null ? "" : card.card_id) + '" '
          + 'style="--i:' + index + '">'
          + '<div class="bcard__top">' + badge(st, bizStatus(card.status))
          + '<span class="bcard__agent">' + esc(bizAgent(card.agent)) + "</span></div>"
          + '<div class="bcard__title">' + esc(card.title || "—") + "</div>"
          + '<div class="bcard__meta"><span>' + esc(String(card.subtitle || "").replace(/^console · /, "").replace(/agent:[^|]+\|/, "")) + "</span>"
          + '<span>' + esc(shortTime(card.created_at)) + "</span></div>"
          + '<div class="bcard__next">' + esc(card.next || "看详情") + " →</div>"
          + "</article>";
      }).join("");
    }
    col += "</div></section>";
    return col;
  }).join("") + "</div>";
  box.innerHTML = html;

  const taskCounts = payload.task_counts || payload.counts || {};
  const active = (taskCounts.todo || 0) + (taskCounts.doing || 0) + (taskCounts.human || 0);
  const badgeEl = $("nav-board");
  if (badgeEl) { badgeEl.textContent = active ? String(active) : ""; }
  loadMergeQueue();
}

async function loadMergeQueue() {
  const res = await getJSON("/api/merge-queue");
  const note = $("merge-note");
  if (!note) { return; }
  if (!res.ok || !res.payload) { note.textContent = "合并队列 —"; return; }
  const items = res.payload.items || [];
  const queued = items.filter(function (item) { return item.status === "queued"; }).length;
  note.textContent = "待合并 " + queued + " / " + items.length;
}

async function mergeNext() {
  if (!window.confirm("合并队头一条到目标分支？\n\n冲突会停下，不会强推。")) { return; }
  const res = await postJSON("/api/merge-queue/merge", {});
  if (!res.ok) {
    alert("没合并成：" + errText(res));
    loadMergeQueue();
    return;
  }
  const entry = (res.payload || {}).entry;
  if (!entry) { alert("队列是空的。"); loadMergeQueue(); return; }
  alert(entry.status === "merged" ? ("已合并：" + entry.task_id) : ("停下：" + (entry.error || entry.status)));
  loadBoard();
}

function focusApprovals() {
  showTab("cockpit");
  setTimeout(function () {
    const target = $("approvals");
    if (target) {
      target.scrollIntoView({behavior: "smooth", block: "center"});
      target.classList.add("is-flash");
      setTimeout(function () { target.classList.remove("is-flash"); }, 1200);
    }
  }, 180);
}

/* ── 员工 / Agent Hub ─────────────────────────────────── */

async function loadAgents() {
  const res = await getJSON("/api/agents");
  const box = $("agents");
  if (!res.ok || !res.payload) {
    box.innerHTML = '<div class="empty">取不到 Agent 列表：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const list = (res.payload.agents || []).filter(function (a) { return a.id !== "zcode"; });
  if (!list.length) {
    box.innerHTML = '<div class="empty">还没有注册 Agent。</div>';
    return;
  }
  box.innerHTML = list.map(function (a) {
    const ok = a.verified === true;
    const healthLabels = { degraded: "降级", auth_required: "待登录", gui_only: "仅桌面", blocked: "受阻" };
    const healthText = healthLabels[a.health] || "";
    const badgeText = ok ? (healthText || "已验证") : (healthText || "待验证");
    const badge = '<span class="agent__badge ' + (ok && !healthText ? "ok" : "warn") + '">' + esc(badgeText) + "</span>";
    const caps = (a.capabilities || []).map(function (c) {
      return '<span class="chip">' + esc(bizCap(c)) + "</span>";
    }).join("");
    const topCaps = (a.capabilities || []).slice(0, 2).map(function (c) {
      return '<span class="agent__cap">' + esc(bizCap(c)) + "</span>";
    }).join("");
    const models = (a.models || []).length
      ? a.models.map(function (m) { return '<span class="chip chip--model">' + esc(m) + "</span>"; }).join("")
      : '<span class="chip chip--model">模型随运行时/线路</span>';
    return '<details class="agent">'
      + '<summary class="agent__head">'
      + '<span class="agent__dot" data-s="' + (ok ? "ok" : "idle") + '"></span>'
      + '<span class="agent__name">' + esc(a.name) + "</span>"
      + '<span class="agent__runtime">' + esc(a.runtime) + " · " + esc(a.transport) + "</span>"
      + '<span class="agent__topcaps">' + topCaps + "</span>"
      + badge
      + "</summary>"
      + '<div class="agent__body">'
      + '<div class="agent__row"><b>能力</b><div class="chips">' + caps + "</div></div>"
      + '<div class="agent__row"><b>模型</b><div class="chips">' + models + "</div></div>"
      + '<div class="agent__row"><b>权限</b><span class="mono">' + esc(JSON.stringify(a.permissions || {})) + "</span></div>"
      + '<div class="agent__row"><b>并发</b><span>' + esc(a.concurrency) + "</span>"
      + '<b style="margin-left:18px">健康</b><span>' + esc(a.health || "unknown") + "</span></div>"
      + (a.notes ? '<div class="agent__note">' + esc(a.notes) + "</div>" : "")
      + "</div></details>";
  }).join("");
}

/* ── 调度 ─────────────────────────────────────────────── */

async function loadSchedules() {
  const res = await getJSON("/api/schedules");
  const box = $("schedules");
  if (!res.ok || !res.payload) {
    box.innerHTML = '<div class="empty">取不到调度列表：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const list = res.payload.schedules || [];
  const errors = res.payload.errors || [];
  let html = "";
  if (errors.length) {
    html += errors.map(function (e) {
      return '<div class="alert" data-s="warn">' + esc(e) + "</div>";
    }).join("");
  }
  if (!list.length) {
    html += '<div class="empty">没有调度记录（不是读不到，是真的没有）。</div>';
  } else {
    html += '<div class="table-wrap"><table class="grid"><thead><tr>'
      + "<th>来源</th><th>名称</th><th>表达式</th><th>时区</th><th>状态</th><th>上次</th><th>下次</th><th>动作</th>"
      + "</tr></thead><tbody>"
      + list.map(function (s) {
        const state = s.status === "active" ? "ok" : (s.status === "paused" ? "warn" : "idle");
        const statusText = s.status === "active" ? "启用" : (s.status === "paused" ? "暂停" : "停用");
        const sourceText = s.source === "cron" ? "定时器" : (s.source === "dsh" ? "班底" : (s.source || "—"));
        const canToggle = s.source === "cron" && s.id;
        const want = s.status === "active" ? "disable" : "enable";
        const label = s.status === "active" ? "停用" : "启用";
        const actCell = canToggle
          ? '<button class="btn btn--sm" data-sched="' + esc(s.id) + '" data-act="' + want
            + '" data-title="' + esc(s.title) + '">' + label + "</button>"
            + '<button class="btn btn--sm" data-sched-edit="' + esc(s.id) + '" data-title="' + esc(s.title)
            + '" style="margin-left:4px">编辑</button>'
            + '<button class="btn btn--sm" data-sched-run="' + esc(s.id) + '" data-title="' + esc(s.title)
            + '" style="margin-left:4px">立即</button>'
          : '<span class="empty-inline">—（内置只读）</span>';
        return "<tr>"
          + "<td>" + esc(sourceText) + "</td>"
          + "<td>" + esc(s.title) + "</td>"
          + '<td class="mono" title="' + esc(s.expression || "") + '">' + esc(s.expression ? "按计划" : "—") + "</td>"
          + "<td>" + esc(s.timezone || "—") + "</td>"
          + "<td>" + badge(state, statusText) + "</td>"
          + '<td class="num">' + esc(shortTime(s.last_run_at)) + "</td>"
          + '<td class="num">' + esc(shortTime(s.next_run_at)) + "</td>"
          + "<td>" + actCell + "</td>"
          + "</tr>";
      }).join("")
      + "</tbody></table></div>";
  }
  box.innerHTML = html;
  for (const btn of box.querySelectorAll("button[data-sched]")) {
    btn.addEventListener("click", function () { toggleSchedule(btn); });
  }
  for (const btn of box.querySelectorAll("button[data-sched-edit]")) {
    btn.addEventListener("click", function () { editSchedule(btn); });
  }
  for (const btn of box.querySelectorAll("button[data-sched-run]")) {
    btn.addEventListener("click", function () { runScheduleNow(btn); });
  }
}

async function editSchedule(btn) {
  const id = btn.dataset.schedEdit;
  const title = btn.dataset.title || "";
  const schedule = window.prompt("cron 表达式（分 时 日 月 周）", "");
  if (schedule === null) { return; }
  const timeoutRaw = window.prompt("超时秒数（留空不改）", "");
  const fields = {};
  if (schedule.trim()) { fields.schedule = schedule.trim(); }
  if (timeoutRaw && /^\d+$/.test(timeoutRaw.trim())) { fields.timeoutSeconds = Number(timeoutRaw.trim()); }
  if (!Object.keys(fields).length) { alert("没有要改的字段。"); return; }
  if (!window.confirm("修改调度参数？\n\n" + title + "\n" + id + "\n" + JSON.stringify(fields))) { return; }
  btn.disabled = true;
  const res = await postJSON("/api/schedules/" + encodeURIComponent(id) + "/update", { fields: fields });
  btn.disabled = false;
  if (!res.ok) { alert("没改成：" + errText(res)); return; }
  await loadSchedules();
}

async function runScheduleNow(btn) {
  const id = btn.dataset.schedRun;
  const title = btn.dataset.title || "";
  if (!window.confirm("请求调度器下一轮立即取这条？\n\n" + title + "\n" + id)) { return; }
  btn.disabled = true;
  const res = await postJSON("/api/schedules/" + encodeURIComponent(id) + "/run-now", {});
  btn.disabled = false;
  if (!res.ok) { alert("没请求成：" + errText(res)); return; }
  alert("已写 nextRunAt=now；调度器下一轮会取。");
  await loadSchedules();
}

/** 启停一条 cron 任务（先二次确认，再 POST；401 由 postJSON 统一要 token）。 */
async function toggleSchedule(btn) {
  const id = btn.dataset.sched;
  const action = btn.dataset.act;
  const title = btn.dataset.title || "";
  const word = action === "enable" ? "启用" : "停用";
  if (!window.confirm("确定" + word + "这条定时任务？\n\n" + title + "\n" + id)) {
    return;
  }
  btn.disabled = true;
  const res = await postJSON("/api/schedules/" + encodeURIComponent(id) + "/" + action, {});
  btn.disabled = false;
  if (!res.ok) {
    const code = errCode(res);
    alert("没成：" + errText(res) + (code ? "\n（错误码：" + code + "）" : ""));
    return;
  }
  const payload = res.payload || {};
  alert(payload.changed
    ? ("已" + word + "：M1 下次调度按 DSH cron 任务库生效。\n快照：" + (payload.snapshot || "—"))
    : "已经是目标状态，没有重复写。");
  loadSchedules();
  loadWriteLog();
}

/* ── 最近写操作（Phase 2A）───────────────────────────── */

const RESULT_STATES = {
  started: "warn", ok: "ok", error: "bad", denied: "bad"
};

async function loadWriteLog() {
  const res = await getJSON("/api/audit?limit=20");
  const box = $("writelog");
  const note = $("writelog-note");
  if (!res.ok || !res.payload) {
    note.textContent = "取不到";
    box.innerHTML = '<div class="empty">取不到写操作流水：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const entries = res.payload.entries || [];
  note.textContent = entries.length + " 条 · 新的在前";
  if (!entries.length) {
    box.innerHTML = '<div class="empty">还没有写操作记录（不是读不到，是真的没有）。</div>';
    return;
  }
  box.innerHTML = '<div class="table-wrap"><table class="grid"><thead><tr>'
    + "<th>时间</th><th>动作</th><th>对象</th><th>结果</th><th>耗时</th>"
    + "</tr></thead><tbody>"
    + entries.map(function (e) {
      const target = e.target || {};
      const targetText = target.card_id !== undefined && target.card_id !== null
        ? ("卡 " + target.card_id + (target.run_id ? (" · " + target.run_id) : ""))
        : (target.method ? (target.method + " " + (target.path || "")) : "—");
      const state = RESULT_STATES[e.result] || "idle";
      const dur = (typeof e.duration_ms === "number") ? (e.duration_ms + " ms") : "—";
      return "<tr>"
        + '<td class="num">' + esc(shortTime(e.ts)) + "</td>"
        + '<td class="mono">' + esc(e.action || "—") + "</td>"
        + '<td class="mono">' + esc(targetText) + "</td>"
        + "<td>" + badge(state, e.result || "—") + "</td>"
        + '<td class="num">' + esc(dur) + "</td>"
        + "</tr>";
    }).join("")
    + "</tbody></table></div>";
}

/* ── 任务抽屉（P0）────────────────────────────────────── */

function openDrawer(kicker, title, bodyHtml) {
  $("drawer-kicker").textContent = kicker || "DETAIL";
  $("drawer-title").textContent = title || "—";
  $("drawer-body").innerHTML = bodyHtml || "";
  $("drawer").classList.add("is-open");
  $("drawer").setAttribute("aria-hidden", "false");
  $("drawer-backdrop").classList.add("is-open");
}

function closeDrawer() {
  $("drawer").classList.remove("is-open");
  $("drawer").setAttribute("aria-hidden", "true");
  $("drawer-backdrop").classList.remove("is-open");
}

function drawerSkeleton() {
  return '<div class="drawer__skeleton" style="width:72%"></div>'
    + '<div class="drawer__skeleton" style="width:92%"></div>'
    + '<div class="drawer__skeleton" style="width:56%"></div>';
}

function kv(rows) {
  return '<div class="drawer__kv">' + rows.map(function (row) {
    return "<b>" + esc(row[0]) + "</b><span>" + esc(row[1] == null ? "—" : row[1]) + "</span>";
  }).join("") + "</div>";
}

function fmtAuditPayload(payload) {
  if (!payload || typeof payload !== "object") { return ""; }
  return Object.keys(payload).map(function (key) {
    const value = payload[key];
    const text = (value && typeof value === "object") ? JSON.stringify(value) : String(value);
    return key + "=" + text;
  }).join(" · ").slice(0, 220);
}

function fmtBudget(budget) {
  if (!budget || typeof budget !== "object") { return "—"; }
  const steps = (budget.used_steps == null ? "?" : budget.used_steps) + "/" + (budget.max_steps == null ? "?" : budget.max_steps);
  const tokens = (budget.used_tokens == null ? "?" : budget.used_tokens) + "/" + (budget.max_tokens == null ? "?" : budget.max_tokens);
  const cost = (budget.used_cost_usd == null ? "?" : budget.used_cost_usd) + "/" + (budget.max_cost_usd == null ? "?" : budget.max_cost_usd) + " " + (budget.currency || "");
  return "steps " + steps + " · tokens " + tokens + " · cost " + cost;
}

function firstRunTime(run, auditEntries) {
  if (run.created_at) { return run.created_at; }
  const first = (auditEntries || []).find(function (e) { return e && e.ts_ms; });
  return first ? new Date(first.ts_ms).toISOString() : "";
}

async function openRunDrawer(runId) {
  openDrawer("RUN", runId.slice(0, 24) + (runId.length > 24 ? "…" : ""), drawerSkeleton());
  const [detail, audit] = await Promise.all([
    getJSON("/api/runs/" + encodeURIComponent(runId)),
    getJSON("/api/runs/" + encodeURIComponent(runId) + "/audit"),
  ]);
  if (!detail.ok || !detail.payload) {
    $("drawer-body").innerHTML = '<div class="drawer__empty">取不到 run 详情：<b>'
      + esc(errText(detail)) + "</b></div>";
    return;
  }
  const run = detail.payload;
  const auditEntries = (audit.ok && audit.payload && audit.payload.entries) || [];
  let html = '<div class="drawer__section"><h3>状态</h3>'
    + badge(run.status ? "ok" : "idle", run.status || "未知")
    + kv([
      ["run_id", run.run_id || runId],
      ["task", run.task || "—"],
      ["created", shortTime(firstRunTime(run, auditEntries))],
      ["updated", shortTime(run.updated_at || "")],
      ["budget", fmtBudget(run.budget)],
      ["usage", run.usage ? fmtAuditPayload(run.usage) : "—"],
    ])
    + "</div>";
  html += '<div class="drawer__section"><h3>时间线</h3>';
  if (!auditEntries.length) {
    html += '<div class="drawer__empty">还没有审计事件。</div>';
  } else {
    html += '<ul class="drawer__timeline">' + auditEntries.slice(-14).map(function (e) {
      const payload = fmtAuditPayload(e.payload);
      return '<li><div class="t">#' + esc(e.seq) + " · " + esc(e.type) + " · "
        + esc(e.ts_ms ? shortTime(new Date(e.ts_ms).toISOString()) : "") + "</div>"
        + (payload ? esc(payload) : "") + "</li>";
    }).join("") + "</ul>";
  }
  html += "</div>";
  $("drawer-body").innerHTML = html;
}

async function openTaskDrawer(taskId) {
  openDrawer("TASK", taskId, drawerSkeleton());
  const res = await getJSON("/api/tasks/" + encodeURIComponent(taskId));
  if (!res.ok || !res.payload) {
    $("drawer-body").innerHTML = '<div class="drawer__empty">取不到任务详情：<b>'
      + esc(errText(res)) + "</b></div>";
    return;
  }
  const task = res.payload;
  const events = task.events || [];
  let html = '<div class="drawer__section"><h3>当前状态</h3>'
    + badge(BOARD_STATE[task.status] || "idle", bizStatus(task.status))
    + kv([
      ["task_id", task.id || taskId],
      ["标题", task.title || "—"],
      ["产线", task.lane === "orca" ? "Orca（可选执行层）" : "原链路（M1/DSH）"],
      ["来源", task.source || "—"],
      ["执行者", task.agent || "—"],
      ["run_id", task.run_id || "—"],
      ["父任务", task.parent_id || "—"],
      ["项目", task.project_id || "—"],
      ["截止", task.due_at ? shortTime(task.due_at) : "未设"],
      ["依赖", (task.depends_on || []).join(", ") || "未记录"],
      ["类型", task.task_type || "—"],
      ["创建", shortTime(task.created_at)],
      ["更新", shortTime(task.updated_at)],
    ])
    + "</div>";
  html += '<div class="drawer__section"><h3>进度时间线</h3>';
  if (!events.length) {
    html += '<div class="drawer__empty">还没有事件。</div>';
  } else {
    html += '<ul class="drawer__timeline">' + events.map(function (e) {
      const detail = [e.status ? "status=" + e.status : "", e.agent ? "agent=" + e.agent : "", e.note || ""]
        .filter(Boolean).join(" · ");
      return '<li><div class="t">' + esc(e.type || "event") + " · " + esc(shortTime(e.at)) + "</div>"
        + (detail ? esc(detail) : "") + "</li>";
    }).join("") + "</ul>";
  }
  html += "</div>";
  if (task.result && Object.keys(task.result).length) {
    const r = task.result;
    html += '<div class="drawer__section"><h3>交付回执</h3>'
      + (r.verdict ? badge(r.verdict === "PASS" ? "ok" : "bad", r.verdict) : "")
      + '<div class="drawer__kv"><b>summary</b><span>' + esc(r.summary || "—") + "</span></div>"
      + (Array.isArray(r.commands) && r.commands.length
        ? '<div class="drawer__kv"><b>commands</b><span>' + r.commands.map(function (c) {
            return esc((c.cmd || "") + " · exit " + (c.exit == null ? "?" : c.exit));
          }).join("<br>") + "</span></div>" : "")
      + (Array.isArray(r.artifacts) && r.artifacts.length
        ? '<div class="drawer__kv"><b>artifacts</b><span>' + r.artifacts.map(function (a) {
            return esc((a.path || a.name || "—") + (a.hash ? " · " + a.hash : ""));
          }).join("<br>") + "</span></div>" : "")
      + (r.context_delta && Array.isArray(r.context_delta.decisions) && r.context_delta.decisions.length
        ? '<div class="drawer__kv"><b>决策 delta</b><span>' + r.context_delta.decisions.map(function (x) {
            return esc(x.title || x.body || "");
          }).join("<br>") + "</span></div>" : "")
      + (r.context_delta && Array.isArray(r.context_delta.open_questions) && r.context_delta.open_questions.length
        ? '<div class="drawer__kv"><b>开放问题</b><span>' + r.context_delta.open_questions.map(esc).join("<br>") + "</span></div>" : "")
      + "</div>";
  }
  const quick = [];
  if (task.status === "human" && !task.approved) {
    quick.push('<button class="btn btn--ok" data-task-action="approve">批准执行</button>');
  }
  if (["review", "verified"].includes(task.status)) {
    quick.push('<button class="btn btn--ok" data-task-action="accept">验收通过</button>');
  }
  if (["review", "verified", "doing", "human"].includes(task.status)) {
    quick.push('<button class="btn btn--bad" data-task-action="reject">打回</button>');
  }
  if (["blocked", "rejected", "dead_letter", "failed"].includes(task.status)) {
    quick.push('<button class="btn" data-task-action="retry">重试</button>');
    quick.push('<button class="btn" data-task-action="local">换本地 Agent</button>');
  }
  if (!task.run_id && ["todo", "human", "blocked", "rejected", "failed"].includes(task.status)) {
    quick.push('<button class="btn" data-task-action="orca">派到 Orca</button>');
  }
  if (task.run_id && String(task.agent || "").indexOf("orca:") === 0) {
    quick.push('<button class="btn" data-task-action="orca-sync">同步 Orca</button>');
    quick.push('<button class="btn btn--bad" data-task-action="orca-cancel">取消 Orca</button>');
  }
  if (quick.length) {
    html += '<div class="drawer__section drawer__decision"><h3>决策</h3><div class="drawer__actions">'
      + quick.join("") + "</div>"
      + '<div class="drawer__hint">验收会写入任务账并标记完成；打回会留下原因；重试会按原类型重新派单。</div></div>';
  }
  html += '<div class="drawer__section"><h3>推进</h3><div class="drawer__actions">'
    + '<button class="btn" data-task-event="started">开始</button>'
    + '<button class="btn" data-task-event="needs_human">等我拍板</button>'
    + '<button class="btn btn--ok" data-task-event="completed">完成</button>'
    + '<button class="btn" data-task-event="verified">验证通过</button>'
    + '<button class="btn" data-task-event="signed">签署</button>'
    + '<button class="btn" data-task-deps="1">编辑依赖</button>'
    + '<button class="btn btn--bad" data-task-event="failed">失败</button>'
    + "</div></div>";
  $("drawer-body").innerHTML = html;
}

function taskAssigneeOptionsHTML() {
  return '<option value="">自动（原链路）</option>'
    + '<optgroup label="原链路 · M1/DSH">'
    + '<option value="agent:cursor-agent|auto">Cursor · 改代码</option>'
    + '<option value="agent:codex-cli|llmapi@gpt-6.1-sol">Codex · 改代码</option>'
    + '<option value="agent:claude-code-write|llmapi@claude-opus-5-5">Claude（写）· 改代码</option>'
    + '<option value="agent:zai|GLM-5.3">Z.AI · 只读评审</option>'
    + '<option value="agent:minimax-code|MiniMax-M3">MiniMax · 只读分析</option>'
    + '</optgroup>'
    + '<optgroup label="Orca · 可选执行层（不自动回退）">'
    + '<option value="orca:claude">Orca · Claude</option>'
    + '<option value="orca:cursor">Orca · Cursor</option>'
    + '<option value="orca:codex">Orca · Codex</option>'
    + '<option value="orca:kimi">Orca · Kimi</option>'
    + '<option value="orca:opencode">Orca · OpenCode</option>'
    + '<option value="orca:grok">Orca · Grok</option>'
    + '<option value="orca:hermes">Orca · Hermes</option>'
    + '<option value="orca:qoder">Orca · Qoder</option>'
    + '</optgroup>';
}

function taskDispatchKind(type) {
  return {implement: "code", fix: "code", test: "code", review: "review",
          report: "long", summary: "long", analysis: "long", research: "long",
          general: "fast"}[type] || "fast";
}

function openTaskCreate() {
  openDrawer("TASK", "记一条业务",
    '<form id="task-form" class="task-form">'
    + '<label>标题<input id="task-title" maxlength="160" placeholder="一句话说清这单业务" required></label>'
    + '<label>类型<select id="task-type"><option value="general">一般</option><option value="report">出报表</option><option value="summary">做总结</option><option value="analysis">产品分析</option><option value="research">调研</option><option value="implement">开发</option><option value="test">测试</option><option value="review">评审</option></select></label>'
    + '<label>风险<select id="task-risk"><option value="low">低</option><option value="medium">中</option><option value="high">高（需批准）</option></select></label>'
    + '<label>来源<select id="task-source"><option value="feishu">飞书</option><option value="console" selected>控制台</option><option value="cron">定时</option><option value="github">GitHub</option><option value="manual">手工</option></select></label>'
    + '<label>内容预览<textarea id="task-preview" rows="3" maxlength="240" placeholder="要做什么（只存预览，不存全文）"></textarea></label>'
    + '<label>验收标准（一行一条）<textarea id="task-acceptance" rows="2" placeholder="例如：输出包含 3 个结论；数据必须来自真实文件"></textarea></label>'
    + '<label>交给谁<select id="task-assignee">' + taskAssigneeOptionsHTML() + "</select></label>"
    + '<label>项目 ID（可选）<input id="task-project" placeholder="project-1"></label>'
    + '<label>截止时间（可选）<input type="datetime-local" id="task-due"></label>'
    + '<label class="checkline"><input type="checkbox" id="task-product"> 产品型订单（先填目录/技术栈/分工）</label>'
    + '<div id="task-product-fields" hidden>'
    + '<label>建库目录<input id="task-target" placeholder="G:\\workagent1\\my-product"></label>'
    + '<label>技术栈<input id="task-tech" placeholder="Electron + Node / Python / Web"></label>'
    + '<label>分工<textarea id="task-division" rows="2" placeholder="谁做什么；先方案后实现"></textarea></label>'
    + '</div>'
    + '<label>依赖任务 ID（可选，逗号分隔；不填 = 并行）<input id="task-depends" placeholder="task_xxx, task_yyy"></label>'
    + '<label class="checkline"><input type="checkbox" id="task-dispatch" checked> 建完直接派单</label>'
    + '<div class="drawer__actions"><button class="btn btn--ok" type="submit">建单并派单</button>'
    + '<button class="btn" type="button" id="task-cancel">取消</button></div>'
    + "</form>");
  $("task-cancel").addEventListener("click", closeDrawer);
  const dueInput = $("task-due");
  if (dueInput && !dueInput.value) {
    const due = new Date(Date.now() + 24 * 60 * 60 * 1000);
    const pad = function (n) { return String(n).padStart(2, "0"); };
    dueInput.value = due.getFullYear() + "-" + pad(due.getMonth() + 1) + "-" + pad(due.getDate())
      + "T" + pad(due.getHours()) + ":" + pad(due.getMinutes());
  }
  const productToggle = $("task-product");
  const productFields = $("task-product-fields");
  if (productToggle && productFields) {
    productToggle.addEventListener("change", function () {
      productFields.hidden = !productToggle.checked;
    });
  }
  $("task-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const title = $("task-title").value.trim();
    if (!title) { alert("标题不能为空。"); return; }
    let preview = $("task-preview").value.trim();
    const acceptance = $("task-acceptance").value.split("\n").map(function (s) { return s.trim(); }).filter(Boolean);
    const product = $("task-product") && $("task-product").checked;
    if (product) {
      const target = $("task-target").value.trim();
      const tech = $("task-tech").value.trim();
      const division = $("task-division").value.trim();
      if (!target || !tech || !division) {
        alert("产品型订单要先填：建库目录、技术栈、分工。");
        return;
      }
      preview = "【产品立项】\n目录=" + target + "\n技术栈=" + tech + "\n分工=" + division + "\n\n" + preview;
    }
    const type = $("task-type").value;
    const assignee = $("task-assignee").value;
    const submit = event.target.querySelector("button[type=submit]");
    submit.disabled = true;
    const res = await postJSON("/api/tasks", {
      title: title,
      task_type: type,
      risk: $("task-risk") ? $("task-risk").value : "low",
      source: $("task-source").value,
      prompt_preview: preview,
      acceptance: acceptance,
      agent: assignee,
      depends_on: $("task-depends").value.split(",").map(function (s) { return s.trim(); }).filter(Boolean),
      project_id: $("task-project").value.trim(),
    });
    if (!res.ok) { submit.disabled = false; alert("没建成：" + errText(res)); return; }
    const task = res.payload.task || {};
    const shouldDispatch = $("task-dispatch") && $("task-dispatch").checked;
    if (!shouldDispatch) {
      submit.disabled = false;
      closeDrawer();
      await loadBoard();
      alert("已建单：" + (task.id || "") + "。需要时在看板里派单。");
      return;
    }
    if (assignee.indexOf("orca:") === 0) {
      const agent = assignee.slice(5) || "claude";
      const orca = await postJSON("/api/tasks/" + encodeURIComponent(task.id) + "/orca", {
        agent: agent, activate: true,
      });
      submit.disabled = false;
      if (!orca.ok) { alert("任务已建单，但 Orca 派发失败：" + errText(orca)); return; }
      closeDrawer();
      await loadBoard();
      alert("已建单并派到 Orca：" + (task.id || ""));
      return;
    }
    const prompt = [title, preview, acceptance.length ? "验收标准：\n" + acceptance.map(function (s) { return "- " + s; }).join("\n") : ""].filter(Boolean).join("\n\n");
    const dispatch = await postJSON("/api/dispatch", {
      prompt: prompt,
      task_id: task.id || "",
      executor: assignee || undefined,
      kind: taskDispatchKind(type),
    });
    submit.disabled = false;
    closeDrawer();
    await loadBoard();
    if (!dispatch.ok) {
      alert("任务已建好（" + (task.id || "") + "），但派单失败：" + errText(dispatch) + "\n任务仍在看板，可再次派单。");
      return;
    }
    alert("已建单并派单：" + (task.id || "") + " → " + (dispatch.payload.executor || "自动路由"));
  });
}

async function editTaskDependencies(taskId) {
  const res = await getJSON("/api/tasks/" + encodeURIComponent(taskId));
  if (!res.ok || !res.payload) { alert("取不到任务：" + errText(res)); return; }
  const current = (res.payload.depends_on || []).join(", ");
  const raw = window.prompt("依赖任务 ID（逗号分隔；留空 = 并行）", current);
  if (raw === null) { return; }
  const deps = raw.split(",").map(function (s) { return s.trim(); }).filter(Boolean);
  const out = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/dependencies", {
    depends_on: deps,
  });
  if (!out.ok) { alert("依赖没改成：" + errText(out)); return; }
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function taskApproveAction(taskId) {
  const res = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/approve", {actor: "业务负责人"});
  if (!res.ok) { alert("批准失败：" + errText(res)); return; }
  await loadBoard();
  await taskRetryAction(taskId);
}

async function taskAcceptAction(taskId) {
  const actor = window.prompt("验收人 / 验收依据（会写进任务账）", "");
  if (actor === null) { return; }
  const res = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/events", {
    type: "signed", actor: actor.trim() || "业务负责人", note: "验收通过",
  });
  if (!res.ok) { alert("验收没记上：" + errText(res)); return; }
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function taskRejectAction(taskId) {
  const reason = window.prompt("打回原因（会写进任务账）", "");
  if (reason === null) { return; }
  if (!reason.trim()) { alert("打回要写原因。"); return; }
  const res = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/events", {
    type: "rejected", actor: "业务负责人", note: reason.trim(),
  });
  if (!res.ok) { alert("打回没记上：" + errText(res)); return; }
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function taskLocalRetryAction(taskId) {
  if (!window.confirm("改用本地 Cursor 执行同一任务（只读优先），确定？")) { return; }
  const res = await getJSON("/api/tasks/" + encodeURIComponent(taskId));
  if (!res.ok || !res.payload) { alert("取不到任务：" + errText(res)); return; }
  const task = res.payload;
  const acceptance = (task.acceptance || []).map(String).filter(Boolean);
  const prompt = [task.title || "重试任务", task.prompt_preview || "",
    acceptance.length ? "验收标准：\n" + acceptance.map(function (s) { return "- " + s; }).join("\n") : "",
    "只读优先，不要修改仓库文件。"]
    .filter(Boolean).join("\n\n");
  const out = await postJSON("/api/dispatch", {
    prompt: prompt,
    task_id: taskId,
    executor: "agent:cursor-agent|auto",
    kind: taskDispatchKind(task.task_type || "general"),
  });
  if (!out.ok) { alert("本地派单失败：" + errText(out)); return; }
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function taskOrcaAction(taskId) {
  const agent = window.prompt("Orca agent（claude/cursor/codex/kimi/opencode/grok/hermes/qoder）", "claude");
  if (agent === null) { return; }
  if (!window.confirm("在 Orca 新建可见 worktree（" + (agent.trim() || "claude") + "）执行这条任务？")) { return; }
  const out = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/orca", {
    agent: agent.trim() || "claude", activate: true,
  });
  if (!out.ok) { alert("Orca 派发失败：" + errText(out)); return; }
  const ws = (out.payload && out.payload.workspace) || {};
  alert("已派到 Orca：" + (ws.display_name || ws.worktree_id || "worktree") + "\n可在 Orca 面板查看进度。");
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function taskOrcaSyncAction(taskId) {
  const res = await getJSON("/api/tasks/" + encodeURIComponent(taskId) + "/orca");
  if (!res.ok || !res.payload) { alert("取不到 Orca 状态：" + errText(res)); return; }
  const p = res.payload;
  alert("Orca 状态：" + (p.orca_status || "—") + "\nAgent：" + (p.agent_state || "—") +
    (p.last_message ? "\n\n" + String(p.last_message).slice(0, 600) : ""));
}

async function taskOrcaCancelAction(taskId) {
  if (!window.confirm("取消 Orca worker 并删除它的 worktree？任务会退回「等我拍板」。")) { return; }
  const out = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/orca/cancel", {});
  if (!out.ok) { alert("取消失败：" + errText(out)); return; }
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function taskRetryAction(taskId) {
  if (!window.confirm("重试会按原任务类型重新派单，确定？")) { return; }
  const res = await getJSON("/api/tasks/" + encodeURIComponent(taskId));
  if (!res.ok || !res.payload) { alert("取不到任务：" + errText(res)); return; }
  const task = res.payload;
  if (String(task.agent || "").indexOf("orca:") === 0) {
    const agent = String(task.agent).slice(5) || "claude";
    const out = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/orca", {
      agent: agent, activate: true,
    });
    if (!out.ok) { alert("Orca 重试失败：" + errText(out)); return; }
    await loadBoard();
    await openTaskDrawer(taskId);
    return;
  }
  const acceptance = (task.acceptance || []).map(String).filter(Boolean);
  const prompt = [task.title || "重试任务", task.prompt_preview || "",
    acceptance.length ? "验收标准：\n" + acceptance.map(function (s) { return "- " + s; }).join("\n") : ""]
    .filter(Boolean).join("\n\n");
  const out = await postJSON("/api/dispatch", {
    prompt: prompt,
    task_id: taskId,
    executor: task.agent || undefined,
    kind: taskDispatchKind(task.task_type || "general"),
  });
  if (!out.ok) { alert("重试派单失败：" + errText(out)); return; }
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function taskEvent(taskId, type) {
  const body = {type: type};
  if (type === "acknowledged") {
    const evidence = window.prompt("开工证据（命令/产物路径）");
    if (!evidence) { return; }
    body.evidence = evidence;
    body.actor = "worker";
  }
  if (type === "verified" || type === "signed") {
    const actor = window.prompt(type === "verified" ? "验证者是谁？" : "签署者是谁？");
    if (!actor) { return; }
    body.actor = actor;
  }
  const res = await postJSON("/api/tasks/" + encodeURIComponent(taskId) + "/events", body);
  if (!res.ok) { alert("没记上：" + errText(res)); return; }
  await loadBoard();
  await openTaskDrawer(taskId);
}

async function openJobDrawer(jobId) {
  openDrawer("JOB", jobId.slice(0, 24) + (jobId.length > 24 ? "…" : ""), drawerSkeleton());
  const res = await getJSON("/api/jobs/" + encodeURIComponent(jobId));
  if (!res.ok || !res.payload) {
    $("drawer-body").innerHTML = '<div class="drawer__empty">取不到任务详情：<b>'
      + esc(errText(res)) + "</b></div>";
    return;
  }
  const job = res.payload;
  let html = '<div class="drawer__section"><h3>状态</h3>'
    + badge(JOB_STATES[job.status] || "idle", JOB_LABELS[job.status] || job.status || "未知")
    + kv([
      ["job_id", job.job_id || jobId],
      ["executor", job.executor || "—"],
      ["model", job.model || "—"],
      ["kind", job.kind || "—"],
      ["attempt", job.attempt || 1],
      ["created", shortTime(job.created_at)],
      ["duration", (typeof job.duration_ms === "number") ? job.duration_ms + " ms" : "—"],
    ])
    + "</div>";
  html += '<div class="drawer__section"><h3>内容</h3><div>' + esc(job.prompt_preview || "（没有 prompt 预览）") + "</div>";
  if (job.result_summary) { html += '<h3 style="margin-top:14px">结果</h3><div>' + esc(job.result_summary) + "</div>"; }
  if (job.error) { html += '<h3 style="margin-top:14px">错误</h3><div class="job__error">' + esc(job.error) + "</div>"; }
  html += "</div>";
  $("drawer-body").innerHTML = html;
}

/* ── 作战室（独立 3D 层）──────────────────────────────── */

let theaterState = null;
let theaterScope = "active";

function theaterIsActive(task) {
  return ["todo", "doing", "human", "review", "verified", "waiting_dependency", "auth_required"]
    .includes(String(task.status || ""));
}

function theaterColor(status) {
  const map = {doing: "#46d6c8", human: "#ffb454", review: "#8fa8ff",
    verified: "#8fa8ff", done: "#6ee7a8", blocked: "#ff6b6b", dead_letter: "#ff6b6b",
    rejected: "#ff6b6b", todo: "#5e7186", waiting_dependency: "#5e7186"};
  return map[status] || "#5e7186";
}

function theaterDotTexture() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 64;
  const ctx = canvas.getContext("2d");
  const grad = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
  grad.addColorStop(0, "rgba(255,255,255,1)");
  grad.addColorStop(0.25, "rgba(255,255,255,.9)");
  grad.addColorStop(0.55, "rgba(255,255,255,.28)");
  grad.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 64, 64);
  return new THREE.CanvasTexture(canvas);
}

function stopTheater() {
  if (!theaterState) { return; }
  cancelAnimationFrame(theaterState.raf);
  try { if (theaterState.dispose) { theaterState.dispose(); } } catch (err) { void err; }
  try { theaterState.renderer.dispose(); } catch (err) { void err; }
  const labels = $("theater-labels");
  if (labels) { labels.innerHTML = ""; }
  const empty = $("theater-empty");
  if (empty) { empty.hidden = true; }
  theaterState = null;
}

function theaterGraph(tasks) {
  const byId = new Map(tasks.map(t => [t.id, t]));
  const deps = new Map();
  tasks.forEach(function (task) {
    deps.set(task.id, (task.depends_on || []).map(String).filter(id => byId.has(id)));
  });
  const level = new Map();
  function calcLevel(id, stack) {
    if (level.has(id)) { return level.get(id); }
    if (stack.has(id)) { return 0; }
    stack.add(id);
    const ds = deps.get(id) || [];
    const value = ds.length ? Math.max.apply(null, ds.map(d => calcLevel(d, stack))) + 1 : 0;
    stack.delete(id);
    level.set(id, value);
    return value;
  }
  tasks.forEach(t => calcLevel(t.id, new Set()));

  const longest = new Map();
  function calcLongest(id, stack) {
    if (longest.has(id)) { return longest.get(id); }
    if (stack.has(id)) { return 1; }
    stack.add(id);
    const ds = deps.get(id) || [];
    const value = ds.length ? Math.max.apply(null, ds.map(d => calcLongest(d, stack))) + 1 : 1;
    stack.delete(id);
    longest.set(id, value);
    return value;
  }
  tasks.forEach(t => calcLongest(t.id, new Set()));
  const critical = new Set();
  if (tasks.length) {
    let cur = tasks.reduce((best, task) => (longest.get(task.id) || 0) > (longest.get(best.id) || 0) ? task : best, tasks[0]);
    while (cur) {
      critical.add(cur.id);
      const ds = deps.get(cur.id) || [];
      if (!ds.length) { break; }
      cur = byId.get(ds.reduce((best, id) => (longest.get(id) || 0) > (longest.get(best) || 0) ? id : best, ds[0]));
    }
  }
  const maxLevel = tasks.length ? Math.max.apply(null, tasks.map(t => level.get(t.id) || 0)) : 0;
  const edgeCount = tasks.reduce((n, task) => n + (deps.get(task.id) || []).length, 0);
  return {byId, deps, level, longest, critical, maxLevel, edgeCount};
}

function renderSequence(tasks, allTasks, graph) {
  const board = $("sequence-board");
  const edges = $("sequence-edges");
  const note = $("sequence-note");
  if (!board || !edges) { return; }
  board.innerHTML = "";
  edges.innerHTML = "";
  if (note) {
    if (!tasks.length) {
      note.textContent = allTasks.length ? ("已隐藏 " + allTasks.length + " 条历史 · 当前无活跃任务") : "暂无任务";
    } else if (!graph.edgeCount) {
      note.textContent = "依赖未记录 · 全部按并行展示";
    } else {
      note.textContent = "按 depends_on 推 · 同级可并行 · 橙色为关键路径";
    }
  }
  const panel = board.closest(".sequence-panel");
  const toggle = $("sequence-toggle");
  if (panel && toggle) {
    panel.classList.toggle("is-collapsed", !graph.edgeCount);
    toggle.textContent = panel.classList.contains("is-collapsed") ? "展开" : "收起";
    toggle.onclick = function () {
      panel.classList.toggle("is-collapsed");
      toggle.textContent = panel.classList.contains("is-collapsed") ? "展开" : "收起";
    };
  }
  if (!tasks.length) {
    board.style.gridTemplateColumns = "1fr";
    board.innerHTML = '<div class="seq-empty">没有可排的任务</div>';
    return;
  }
  const lanes = Array.from(new Set(tasks.map(t => String(t.agent || "未分配"))));
  const cols = Math.max(1, graph.maxLevel + 1);
  board.style.gridTemplateColumns = "86px repeat(" + cols + ", minmax(155px, 240px))";
  const head = document.createElement("div");
  head.className = "seq-head"; head.textContent = "AGENT / STEP";
  board.appendChild(head);
  for (let i = 0; i < cols; i++) {
    const cell = document.createElement("div");
    cell.className = "seq-head"; cell.textContent = "STEP " + String(i + 1).padStart(2, "0");
    board.appendChild(cell);
  }
  lanes.forEach(function (lane) {
    const label = document.createElement("div");
    label.className = "seq-lane";
    label.innerHTML = '<i></i>' + esc(lane);
    board.appendChild(label);
    const byLevel = new Map();
    tasks.filter(t => String(t.agent || "未分配") === lane).forEach(function (task) {
      const key = graph.level.get(task.id) || 0;
      if (!byLevel.has(key)) { byLevel.set(key, []); }
      byLevel.get(key).push(task);
    });
    for (let level = 0; level < cols; level++) {
      const cell = document.createElement("div");
      cell.className = "seq-cell";
      (byLevel.get(level) || []).forEach(function (task) {
        const card = document.createElement("div");
        card.dataset.taskId = task.id;
        const waiting = (task.depends_on || []).length > 0 && task.status === "waiting_dependency";
        card.className = "seq-card is-" + String(task.status || "todo") + (waiting ? " is-waiting" : "") + (graph.critical.has(task.id) ? " is-critical" : "");
        let cardTitle = String(task.title || task.id).replace(/^run run_/, "run_").replace(/^run /, "");
        if (cardTitle.length > 20) { cardTitle = cardTitle.slice(0, 18) + "…"; }
        card.innerHTML = '<span class="seq-step">L' + (level + 1) + '</span>'
          + "<b>" + esc(cardTitle) + "</b>"
          + "<em>" + esc(task.status || "todo") + (task.agent ? " · " + esc(task.agent) : "") + "</em>";
        card.addEventListener("click", function () { openTaskDrawer(task.id); });
        cell.appendChild(card);
      });
      board.appendChild(cell);
    }
  });
  requestAnimationFrame(function () {
    const scroll = board.closest(".sequence-scroll");
    if (!scroll) { return; }
    const boardRect = board.getBoundingClientRect();
    const scrollRect = scroll.getBoundingClientRect();
    edges.style.left = (boardRect.left - scrollRect.left + scroll.scrollLeft) + "px";
    edges.style.top = (boardRect.top - scrollRect.top + scroll.scrollTop) + "px";
    edges.style.width = board.scrollWidth + "px";
    edges.style.height = board.scrollHeight + "px";
    const svgNs = edges.namespaceURI;
    const defs = document.createElementNS(svgNs, "defs");
    defs.innerHTML = '<marker id="seq-arrow" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 Z" fill="#6f8fa2"/></marker>';
    edges.appendChild(defs);
    tasks.forEach(function (task) {
      const to = board.querySelector('[data-task-id="' + task.id + '"]');
      if (!to) { return; }
      (task.depends_on || []).forEach(function (depId) {
        const from = board.querySelector('[data-task-id="' + depId + '"]');
        if (!from) { return; }
        const a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
        const x1 = a.left - boardRect.left + a.width / 2;
        const y1 = a.top - boardRect.top + a.height / 2;
        const x2 = b.left - boardRect.left + b.width / 2;
        const y2 = b.top - boardRect.top + b.height / 2;
        const path = document.createElementNS(svgNs, "path");
        const mid = (x1 + x2) / 2;
        path.setAttribute("d", "M" + x1 + "," + y1 + " C" + mid + "," + y1 + " " + mid + "," + y2 + " " + x2 + "," + y2);
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", graph.critical.has(task.id) ? "#b7793f" : "#466a7c");
        path.setAttribute("stroke-width", "1");
        path.setAttribute("stroke-opacity", "0.8");
        path.setAttribute("marker-end", "url(#seq-arrow)");
        edges.appendChild(path);
      });
    });
  });
}

let threePromise = null;

function ensureThree() {
  if (window.THREE) { return Promise.resolve(true); }
  if (threePromise) { return threePromise; }
  threePromise = new Promise(function (resolve) {
    const script = document.createElement("script");
    script.src = "/vendor/three.min.js";
    script.async = true;
    script.onload = function () { resolve(Boolean(window.THREE)); };
    script.onerror = function () { threePromise = null; resolve(false); };
    document.head.appendChild(script);
  });
  return threePromise;
}

async function loadTheater() {
  if (theaterState) { return; }
  const host = $("theater-canvas");
  const labels = $("theater-labels");
  const empty = $("theater-empty");
  const fallback = $("theater-fallback");
  const hover = $("theater-hover");
  if (hover) { hover.textContent = "—"; }
  if (!(await ensureThree())) {
    if (fallback) {
      fallback.hidden = false;
      fallback.innerHTML = "<b>Three.js 加载失败。</b><br>业务页不受影响；任务列表仍在「业务」页。";
    }
    return;
  }
  await getJSON("/api/board"); // 先同步 M1 run → Task
  const [tasksRes, agentsRes] = await Promise.all([
    getJSON("/api/tasks?limit=100"),
    getJSON("/api/agents"),
  ]);
  const allTasks = (tasksRes.ok && tasksRes.payload && tasksRes.payload.items) || [];
  const tasks = theaterScope === "active" ? allTasks.filter(theaterIsActive) : allTasks;
  const agents = (agentsRes.ok && agentsRes.payload && agentsRes.payload.agents) || [];

  if ($("theater-total")) {
    $("theater-total").textContent = String(tasks.length);
    $("theater-doing").textContent = String(tasks.filter(t => t.status === "doing" || t.status === "waiting_dependency").length);
    $("theater-human").textContent = String(tasks.filter(t => t.status === "human" || t.status === "auth_required").length);
    $("theater-review").textContent = String(tasks.filter(t => t.status === "review" || t.status === "verified").length);
  }
  const scopeBtn = $("theater-scope");
  if (scopeBtn) { scopeBtn.textContent = theaterScope === "active" ? "含历史" : "只看活跃"; }
  if (empty) {
    empty.hidden = tasks.length > 0;
    if (!tasks.length) {
      const hidden = allTasks.length - tasks.length;
      empty.textContent = hidden > 0 ? ("当前没有活跃任务 · 已隐藏 " + hidden + " 条历史") : "当前没有任务";
    }
  }
  const graph = theaterGraph(tasks);
  const orderNote = $("theater-order");
  if (orderNote) {
    orderNote.textContent = graph.edgeCount ? "内圈先 · 外圈后 · 同级并行" : "依赖未记录 · 全部并行";
  }
  renderSequence(tasks, allTasks, graph);
  if (!window.THREE || !host) {
    fallback.hidden = false;
    fallback.innerHTML = "<b>当前浏览器没有 WebGL/Three.js。</b><br>任务列表仍可在「任务」页查看。";
    return;
  }
  fallback.hidden = true;
  host.innerHTML = "";
  if (labels) { labels.innerHTML = ""; }

  try {
    const width = host.clientWidth || 900;
    const height = host.clientHeight || 600;
    const scene = new THREE.Scene();
    scene.fog = new THREE.FogExp2(0x02040a, 0.038);
    const camera = new THREE.PerspectiveCamera(44, width / height, 0.1, 100);
    camera.position.set(0, 6.9, 15.8);
    camera.lookAt(0, 0.9, 0);
    const renderer = new THREE.WebGLRenderer({antialias: true, alpha: true});
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width, height);
    renderer.setClearColor(0x02040a, 0);
    host.appendChild(renderer.domElement);

    scene.add(new THREE.AmbientLight(0x7f9bb3, 0.75));
    const keyLight = new THREE.PointLight(0x46d6c8, 1.1, 30);
    keyLight.position.set(7, 7, 9); scene.add(keyLight);
    const warmLight = new THREE.PointLight(0xffb454, 0.65, 26);
    warmLight.position.set(-8, -2, 6); scene.add(warmLight);

    const group = new THREE.Group();
    scene.add(group);
    const dot = theaterDotTexture();
    const clickable = [];
    const labelEntries = [];
    const pulses = [];

    const labelsLayer = labels;
    function addLabel(node, text, cls, dy) {
      if (!labelsLayer) { return null; }
      const el = document.createElement("div");
      el.className = "t-label" + (cls ? " " + cls : "");
      el.textContent = String(text || "");
      labelsLayer.appendChild(el);
      labelEntries.push({node: node, el: el, dy: Number(dy) || 0});
      return el;
    }

    function halo(color, scale, opacity) {
      const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
        map: dot, color: color, transparent: true, opacity: opacity,
        blending: THREE.AdditiveBlending, depthWrite: false,
      }));
      sprite.scale.set(scale, scale, 1);
      return sprite;
    }

    // 地面网格 + 同心环（空间基准，不是装饰动画）
    const grid = new THREE.GridHelper(42, 42, 0x173247, 0x0a1722);
    grid.position.y = -2.1;
    if (grid.material) { grid.material.transparent = true; grid.material.opacity = 0.12; }
    group.add(grid);
    [4.6, 7.6, 10.6].forEach(function (r) {
      const ring = new THREE.Mesh(
        new THREE.RingGeometry(r, r + 0.012, 128),
        new THREE.MeshBasicMaterial({color: 0x2a5a6a, transparent: true, opacity: 0.12, side: THREE.DoubleSide})
      );
      ring.rotation.x = -Math.PI / 2;
      ring.position.y = -2.05;
      group.add(ring);
    });

    // 中心：线框核心 + 暖色心跳
    const centerGroup = new THREE.Group();
    centerGroup.position.y = 0.5;
    const wire = new THREE.Mesh(
      new THREE.IcosahedronGeometry(0.95, 1),
      new THREE.MeshBasicMaterial({color: 0x6fe3e0, wireframe: true, transparent: true, opacity: 0.55})
    );
    centerGroup.add(wire);
    const centerCore = new THREE.Mesh(
      new THREE.SphereGeometry(0.2, 20, 20),
      new THREE.MeshBasicMaterial({color: 0xffc46a})
    );
    centerGroup.add(centerCore);
    const centerHalo = halo(0xffb454, 2.4, 0.42);
    const centerAura = halo(0x46d6c8, 10.5, 0.10);
    centerGroup.add(centerAura);
    const coreGlow = halo(0xfff3dd, 3.8, 0.55);
    centerGroup.add(coreGlow);
    centerGroup.add(centerHalo);
    group.add(centerGroup);
    addLabel(centerGroup, "班底", "is-agent is-hot", -28);

    // Agent 环：每个 Agent 用自己的招牌形体，不再共用八面体
    const agentPositions = new Map();
    const agentTotems = [];
    const AGENT_BRANDS = {
      "claude-code": {color: 0xe08a63, shape: "claude", logo: "claude", bg: "#C96442", fg: "white"},
      "cursor-agent": {color: 0xe7e7e2, shape: "cursor", logo: "cursor", bg: "#111111", fg: "white"},
      "opencode": {color: 0xf0f0ea, shape: "opencode", logo: "opencode", bg: "#F2F2EC", fg: "black"},
      "codex-cli": {color: 0xffffff, shape: "codex", logo: "openai", bg: "#111111", fg: "white"},
      "kimi-code": {color: 0x6f8cff, shape: "kimi", logo: "kimi", bg: "#4D6BFE", fg: "white"},
      "dsh": {color: 0x6f8cff, shape: "deepseek", logo: "deepseek", bg: "#4D6BFE", fg: "white"},
      "dsh-lead": {color: 0x6f8cff, shape: "deepseek", logo: "deepseek", bg: "#4D6BFE", fg: "white"},
      "hermes": {color: 0xd8b46a, shape: "hermes", logo: "hermes", bg: "#EFE3CF", fg: "black"},
      "minimax-code": {color: 0xff5a5f, shape: "minimax", logo: "minimax", bg: "#E5484D", fg: "white"},
    };

    async function makeAgentBadge(brand) {
      try {
        const res = await fetch("/vendor/logos/" + brand.logo + ".svg");
        if (!res.ok) { return null; }
        const svg = await res.text();
        const blobUrl = URL.createObjectURL(new Blob([svg], {type: "image/svg+xml"}));
        const img = await new Promise(function (resolve, reject) {
          const image = new Image();
          image.onload = function () { resolve(image); };
          image.onerror = reject;
          image.src = blobUrl;
        });
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 256;
        const ctx = canvas.getContext("2d");
        ctx.beginPath(); ctx.arc(128, 128, 116, 0, Math.PI * 2); ctx.closePath();
        ctx.fillStyle = brand.bg; ctx.fill();
        ctx.lineWidth = 4; ctx.strokeStyle = "rgba(255,255,255,.28)"; ctx.stroke();
        ctx.save();
        if (brand.fg === "white") { ctx.filter = "invert(1) brightness(1.35)"; }
        const size = brand.logo === "hermes" ? 188 : 160;
        ctx.drawImage(img, (256 - size) / 2, (256 - size) / 2, size, size);
        ctx.restore();
        URL.revokeObjectURL(blobUrl);
        const texture = new THREE.CanvasTexture(canvas);
        texture.colorSpace = THREE.SRGBColorSpace;
        texture.needsUpdate = true;
        return texture;
      } catch (err) {
        return null;
      }
    }
    const logoTextures = {};
    await Promise.all(Object.keys(AGENT_BRANDS).map(async function (id) {
      logoTextures[id] = await makeAgentBadge(AGENT_BRANDS[id]);
    }));

    function polyShape(points) {
      const shape = new THREE.Shape();
      shape.moveTo(points[0][0], points[0][1]);
      points.slice(1).forEach(p => shape.lineTo(p[0], p[1]));
      shape.closePath();
      return shape;
    }
    function starShape(rays, outer, inner) {
      const shape = new THREE.Shape();
      for (let i = 0; i < rays * 2; i++) {
        const a = (i / (rays * 2)) * Math.PI * 2 - Math.PI / 2;
        const r = i % 2 ? inner : outer;
        const x = Math.cos(a) * r, y = Math.sin(a) * r;
        if (i === 0) { shape.moveTo(x, y); } else { shape.lineTo(x, y); }
      }
      shape.closePath();
      return shape;
    }
    function extruded(shape, color, depth, bevel) {
      const geo = new THREE.ExtrudeGeometry(shape, {
        depth: depth || 0.08, bevelEnabled: true, bevelSize: bevel || 0.012,
        bevelThickness: bevel || 0.012, bevelSegments: 1, curveSegments: 12,
      });
      geo.center();
      return new THREE.Mesh(geo, new THREE.MeshStandardMaterial({
        color, emissive: color, emissiveIntensity: 0.16, metalness: 0.32, roughness: 0.38,
      }));
    }
    function brandCore(shapeName, color) {
      if (shapeName === "claude") {
        const star = extruded(starShape(8, 0.42, 0.13), color, 0.10, 0.014);
        star.rotation.z = 0.2; return star;
      }
      if (shapeName === "cursor") {
        const g = new THREE.Group();
        const cube = new THREE.Mesh(
          new THREE.BoxGeometry(0.38, 0.38, 0.38),
          new THREE.MeshStandardMaterial({color: color, transparent: true, opacity: 0.14, metalness: 0.6, roughness: 0.22})
        );
        g.add(cube);
        const edges = new THREE.LineSegments(
          new THREE.EdgesGeometry(cube.geometry),
          new THREE.LineBasicMaterial({color: color, transparent: true, opacity: 0.95})
        );
        g.add(edges); return g;
      }
      if (shapeName === "opencode") {
        const g = new THREE.Group();
        const mat = new THREE.MeshStandardMaterial({color: color, emissive: color, emissiveIntensity: 0.16, metalness: 0.35, roughness: 0.35});
        [[0, 0.24, 0.56, 0.055], [0, -0.24, 0.56, 0.055], [-0.25, 0, 0.055, 0.48], [0.25, 0, 0.055, 0.48]].forEach(function (b) {
          const bar = new THREE.Mesh(new THREE.BoxGeometry(b[2], b[3], 0.07), mat);
          bar.position.set(b[0], b[1], 0); g.add(bar);
        });
        const chevron1 = new THREE.Mesh(new THREE.BoxGeometry(0.18, 0.045, 0.06), mat);
        chevron1.position.set(-0.05, 0.03, 0.06); chevron1.rotation.z = -0.75; g.add(chevron1);
        const chevron2 = chevron1.clone(); chevron2.rotation.z = 0.75; chevron2.position.set(0.05, 0.03, 0.06); g.add(chevron2);
        const underscore = new THREE.Mesh(new THREE.BoxGeometry(0.15, 0.04, 0.06), mat);
        underscore.position.set(0.03, -0.12, 0.06); g.add(underscore);
        return g;
      }
      if (shapeName === "codex") {
        const g = new THREE.Group();
        const mat = new THREE.MeshBasicMaterial({color: color, transparent: true, opacity: 0.88});
        for (let i = 0; i < 6; i++) {
          const ring = new THREE.Mesh(new THREE.TorusGeometry(0.24, 0.028, 8, 48), mat);
          ring.scale.set(1, 0.52, 1);
          ring.rotation.z = i * Math.PI / 3;
          ring.rotation.x = 0.40 + i * 0.06;
          g.add(ring);
        }
        const core = new THREE.Mesh(new THREE.SphereGeometry(0.055, 12, 12), mat);
        g.add(core);
        return g;
      }
      if (shapeName === "kimi") {
        return extruded(polyShape([
          [-0.30, -0.46], [-0.30, 0.46], [-0.16, 0.46], [-0.16, 0.10],
          [0.10, 0.46], [0.30, 0.46], [-0.02, 0.02], [0.30, -0.46],
          [0.10, -0.46], [-0.16, -0.14], [-0.16, -0.46],
        ]), color, 0.09, 0.012);
      }
      if (shapeName === "minimax") {
        return extruded(polyShape([
          [-0.44, -0.42], [-0.44, 0.42], [-0.27, 0.42], [0.00, 0.02],
          [0.27, 0.42], [0.44, 0.42], [0.44, -0.42], [0.28, -0.42],
          [0.28, 0.04], [0.00, -0.34], [-0.28, 0.04], [-0.28, -0.42],
        ]), color, 0.09, 0.012);
      }
      if (shapeName === "hermes") {
        const g = new THREE.Group();
        const gold = new THREE.MeshStandardMaterial({color: color, emissive: color, emissiveIntensity: 0.18, metalness: 0.55, roughness: 0.3});
        const staff = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.025, 0.78, 10), gold);
        g.add(staff);
        const wingShape = polyShape([[0, 0], [0.30, 0.14], [0.24, 0.02], [0.34, -0.06], [0.05, -0.06]]);
        const wingL = extruded(wingShape, color, 0.045, 0.008); wingL.position.set(-0.04, 0.18, 0); wingL.rotation.z = 0.1; g.add(wingL);
        const wingR = extruded(wingShape, color, 0.045, 0.008); wingR.position.set(0.04, 0.18, 0); wingR.rotation.z = Math.PI; g.add(wingR);
        const orb = new THREE.Mesh(new THREE.SphereGeometry(0.065, 14, 14), gold);
        orb.position.set(0, 0.40, 0); g.add(orb);
        return g;
      }
      // DeepSeek 鲸：侧影挤出，比球体更像“招牌”
      const g = new THREE.Group();
      const whaleShape = polyShape([
        [-0.46, 0.02], [-0.34, 0.18], [-0.12, 0.24], [0.10, 0.20],
        [0.27, 0.11], [0.40, 0.20], [0.35, 0.02], [0.44, -0.09],
        [0.20, -0.19], [-0.03, -0.21], [-0.27, -0.14], [-0.43, -0.06],
      ]);
      const whale = extruded(whaleShape, color, 0.12, 0.015);
      g.add(whale);
      const eye = new THREE.Mesh(new THREE.SphereGeometry(0.022, 8, 8), new THREE.MeshBasicMaterial({color: 0xffffff}));
      eye.position.set(-0.24, 0.08, 0.075); g.add(eye);
      const fin = new THREE.Mesh(new THREE.ConeGeometry(0.06, 0.16, 3), new THREE.MeshBasicMaterial({color: color}));
      fin.rotation.z = -0.7; fin.position.set(-0.06, -0.16, 0.04); g.add(fin);
      return g;
    }

    agents.forEach(function (agent, i) {
      const angle = (i / Math.max(1, agents.length)) * Math.PI * 2 - Math.PI / 2;
      const radius = 5.25;
      const x = Math.cos(angle) * radius, z = Math.sin(angle) * radius;
      const y = 1.25 + (i % 2) * 0.22;
      agentPositions.set(agent.id, new THREE.Vector3(x, y, z));
      const brand = AGENT_BRANDS[agent.id] || {color: 0x9fb3c4, shape: "codex"};
      const color = brand.color;
      const holder = new THREE.Group();
      holder.position.set(x, y, z);
      const core = brandCore(brand.shape, color);
      const coreScale = {claude: 0.92, cursor: 0.95, opencode: 0.92, codex: 0.86, kimi: 0.88, deepseek: 1.10, hermes: 1.02, minimax: 0.72}[brand.shape] || 1;
      core.scale.setScalar(coreScale);
      core.userData = {kind: "agent", id: agent.id, name: agent.name || agent.id};
      holder.add(core);
      const base = new THREE.Mesh(
        new THREE.TorusGeometry(0.48, 0.012, 6, 48),
        new THREE.MeshBasicMaterial({color: color, transparent: true, opacity: 0.55, blending: THREE.AdditiveBlending, depthWrite: false})
      );
      base.rotation.x = Math.PI / 2; base.position.y = -0.38; holder.add(base);
      const glow = halo(color, 1.9, 0.24); holder.add(glow);
      const hit = new THREE.Mesh(
        new THREE.SphereGeometry(0.52, 10, 10),
        new THREE.MeshBasicMaterial({transparent: true, opacity: 0, depthWrite: false})
      );
      hit.userData = {kind: "agent", id: agent.id, name: agent.name || agent.id};
      holder.add(hit); clickable.push(hit);
      const badgeTexture = logoTextures[agent.id];
      if (badgeTexture) {
        const badge = new THREE.Sprite(new THREE.SpriteMaterial({
          map: badgeTexture, transparent: true, depthTest: false, depthWrite: false,
        }));
        badge.scale.set(0.66, 0.66, 1);
        badge.position.set(0, 0.08, 0.42);
        badge.renderOrder = 30;
        holder.add(badge);
      }
      group.add(holder);
      agentTotems.push({group: holder, core: core, base: base, phase: i * 0.7, y: y});
      const agentLabel = addLabel(holder, agent.name || agent.id, "is-agent", -26);
      if (agentLabel) {
        const hex = "#" + color.toString(16).padStart(6, "0");
        agentLabel.style.color = hex;
        agentLabel.style.borderLeftColor = hex;
      }
      const edge = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(0, 0.5, 0), new THREE.Vector3(x, y, z)]),
        new THREE.LineBasicMaterial({color: 0x2f6672, transparent: true, opacity: 0.28, blending: THREE.AdditiveBlending, depthWrite: false})
      );
      group.add(edge);
    });

    // 任务环
    const taskMap = new Map(tasks.map(t => [t.id, t]));
    const taskPositions = new Map();
    tasks.forEach(function (task, i) {
      const angle = (i / Math.max(1, tasks.length)) * Math.PI * 2 + 0.4;
      const step = graph.level.get(task.id) || 0;
      const radius = 7.2 + step * 1.55 + (i % 2) * 0.35;
      taskPositions.set(task.id, new THREE.Vector3(
        Math.cos(angle) * radius,
        0.85 + (i % 3) * 0.45 + step * 0.18,
        Math.sin(angle) * radius
      ));
    });
    tasks.forEach(function (task, i) {
      const color = theaterColor(task.status);
      const pos = taskPositions.get(task.id);
      const active = theaterIsActive(task);
      const core = new THREE.Mesh(
        new THREE.SphereGeometry(active ? 0.12 : 0.08, 14, 14),
        new THREE.MeshBasicMaterial({color: color})
      );
      core.position.copy(pos);
      core.userData = {kind: "task", id: task.id, title: task.title || task.id, status: task.status};
      group.add(core); clickable.push(core);
      const glow = halo(color, active ? 2.1 : 1.35, active ? 0.5 : 0.25);
      glow.position.copy(pos); group.add(glow);
      if (active) {
        const ring = new THREE.Mesh(
          new THREE.RingGeometry(0.23, 0.245, 40),
          new THREE.MeshBasicMaterial({color: color, transparent: true, opacity: 0.55, side: THREE.DoubleSide})
        );
        ring.position.copy(pos); ring.rotation.x = -Math.PI / 2;
        group.add(ring);
        pulses.push({halo: glow, ring: ring, base: 0.5, phase: i * 0.9});
      }
      let title = String(task.title || task.id).replace(/^run /, "");
      if (title.length > 15) { title = title.slice(0, 13) + "…"; }
      title = "L" + ((graph.level.get(task.id) || 0) + 1) + "  " + title;
      addLabel(core, title, active ? "is-hot" : "is-dim", 16);
      const parentPos = task.parent_id && taskPositions.get(task.parent_id);
      const from = parentPos ? parentPos.clone() : new THREE.Vector3(0, 0.5, 0);
      const mid = from.clone().add(pos).multiplyScalar(0.5);
      mid.y += 0.6;
      const curve = new THREE.QuadraticBezierCurve3(from, mid, pos.clone());
      const edge = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints(curve.getPoints(18)),
        new THREE.LineBasicMaterial({color: color, transparent: true, opacity: parentPos ? 0.34 : 0.14, blending: THREE.AdditiveBlending, depthWrite: false})
      );
      group.add(edge);
      (task.depends_on || []).forEach(function (depId) {
        const depPos = taskPositions.get(depId);
        if (!depPos) { return; }
        const depMid = depPos.clone().add(pos).multiplyScalar(0.5);
        depMid.y += 0.55;
        const depCurve = new THREE.QuadraticBezierCurve3(depPos.clone(), depMid, pos.clone());
        const depLine = new THREE.Line(
          new THREE.BufferGeometry().setFromPoints(depCurve.getPoints(18)),
          new THREE.LineBasicMaterial({color: 0x6fa9b8, transparent: true, opacity: 0.5, blending: THREE.AdditiveBlending, depthWrite: false})
        );
        group.add(depLine);
      });
    });

    // 星系尘埃：不是装饰随机点，按三条旋臂铺开，给 Agent 一个“所在世界”
    const starCount = 14000;
    const starGeo = new THREE.BufferGeometry();
    const posArr = new Float32Array(starCount * 3);
    const colArr = new Float32Array(starCount * 3);
    const palette = [new THREE.Color(0x6ff0e0), new THREE.Color(0xffc47a), new THREE.Color(0xb8d4ee)];
    for (let i = 0; i < starCount; i++) {
      const radius = Math.pow(Math.random(), 0.5) * 13.6;
      const branch = i % 3;
      const angle = radius * 0.55 + branch * (Math.PI * 2 / 3) + (Math.random() - 0.5) * 0.45;
      const spread = (Math.random() - 0.5) * (0.8 + radius * 0.10);
      posArr[i * 3] = Math.cos(angle) * radius + spread;
      posArr[i * 3 + 1] = (Math.random() - 0.5) * (0.65 + radius * 0.08);
      posArr[i * 3 + 2] = Math.sin(angle) * radius + (Math.random() - 0.5) * spread;
      const color = palette[branch].clone().lerp(new THREE.Color(0xffffff), Math.random() * 0.35);
      colArr[i * 3] = color.r; colArr[i * 3 + 1] = color.g; colArr[i * 3 + 2] = color.b;
    }
    starGeo.setAttribute("position", new THREE.BufferAttribute(posArr, 3));
    starGeo.setAttribute("color", new THREE.BufferAttribute(colArr, 3));
    scene.add(new THREE.Points(starGeo, new THREE.PointsMaterial({
      size: 0.052, vertexColors: true, transparent: true, opacity: 0.92,
      blending: THREE.AdditiveBlending, depthWrite: false, sizeAttenuation: true,
    })));
    // 远处星云（低透明度体积感）
    const nebula = halo(0x2c6f7c, 24, 0.055);
    nebula.position.set(-5, -1, -6); group.add(nebula);
    const nebula2 = halo(0x8b5a32, 17, 0.045);
    nebula2.position.set(8, 2, 4); group.add(nebula2);
    const nebula3 = halo(0x465d88, 20, 0.035);
    nebula3.position.set(2, -3, 9); group.add(nebula3);

    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let dragging = false, moved = false, lastX = 0, lastY = 0;
    const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    function hitAt(clientX, clientY) {
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, camera);
      return raycaster.intersectObjects(clickable, false)[0];
    }
    function setHot(id) {
      labelEntries.forEach(function (entry) {
        entry.el.classList.toggle("is-hot", !!id && entry.node.userData && entry.node.userData.id === id);
      });
    }
    const onDown = function (event) {
      dragging = true; moved = false; lastX = event.clientX; lastY = event.clientY;
      renderer.domElement.style.cursor = "grabbing";
    };
    const onMove = function (event) {
      if (dragging) {
        const dx = event.clientX - lastX, dy = event.clientY - lastY;
        if (Math.abs(dx) + Math.abs(dy) > 2) { moved = true; }
        group.rotation.y += dx * 0.0045;
        group.rotation.x = Math.max(-0.55, Math.min(0.55, group.rotation.x + dy * 0.003));
        lastX = event.clientX; lastY = event.clientY;
        return;
      }
      const hit = hitAt(event.clientX, event.clientY);
      renderer.domElement.style.cursor = hit ? "pointer" : "grab";
      const data = hit && hit.object.userData;
      setHot(data && data.id);
      if (hover) {
        if (!data) { hover.textContent = "—"; }
        else if (data.kind === "task") { hover.textContent = (data.title || data.id) + " · " + (data.status || ""); }
        else if (data.kind === "agent") { hover.textContent = (data.name || data.id) + " · AGENT"; }
      }
    };
    const onUp = function (event) {
      dragging = false;
      renderer.domElement.style.cursor = "grab";
      if (moved) { return; }
      const hit = hitAt(event.clientX, event.clientY);
      const data = hit && hit.object.userData;
      if (data && data.kind === "task" && data.id) { openTaskDrawer(data.id); }
    };
    const onWheel = function (event) {
      event.preventDefault();
      camera.position.z = Math.max(10, Math.min(26, camera.position.z + event.deltaY * 0.01));
      camera.lookAt(0, 1.2, 0);
    };
    renderer.domElement.addEventListener("pointerdown", onDown);
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    renderer.domElement.addEventListener("wheel", onWheel, {passive: false});

    const clock = new THREE.Clock();
    const tmp = new THREE.Vector3();
    function placeLabels() {
      const rect = host.getBoundingClientRect();
      labelEntries.forEach(function (entry) {
        entry.node.getWorldPosition(tmp);
        tmp.project(camera);
        if (tmp.z < -1 || tmp.z > 1) { entry.el.style.opacity = "0"; return; }
        const x = (tmp.x * 0.5 + 0.5) * rect.width;
        const y = (-tmp.y * 0.5 + 0.5) * rect.height;
        entry.el.style.left = x + "px";
        entry.el.style.top = (y + entry.dy) + "px";
        entry.el.style.opacity = "1";
      });
    }
    const onVisibility = function () {
      if (!theaterState) { return; }
      if (document.hidden) {
        cancelAnimationFrame(theaterState.raf);
        theaterState.raf = 0;
      } else if (!theaterState.raf) {
        animate();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    const animate = function () {
      if (!theaterState) { return; }
      if (document.hidden) { theaterState.raf = 0; return; }
      theaterState.raf = requestAnimationFrame(animate);
      const elapsed = clock.getElapsedTime();
      if (!reduceMotion && !dragging && pulses.length) { group.rotation.y += 0.00055; }
      agentTotems.forEach(function (item, i) {
        if (!reduceMotion) {
          item.core.rotation.y += 0.002 + i * 0.00012;
          item.group.position.y = item.y + Math.sin(elapsed * 0.7 + item.phase) * 0.025;
        }
      });
      pulses.forEach(function (pulse) {
        const wave = 0.5 + Math.sin(elapsed * 1.7 + pulse.phase) * 0.5;
        pulse.halo.material.opacity = 0.3 + wave * 0.22;
        if (pulse.ring) {
          pulse.ring.scale.setScalar(1 + wave * 0.28);
          pulse.ring.material.opacity = 0.5 - wave * 0.18;
        }
      });
      placeLabels();
      renderer.render(scene, camera);
    };

    theaterState = {
      raf: 0, renderer, scene, camera, group, host, clickable, labelEntries,
      dispose: function () {
        renderer.domElement.removeEventListener("pointerdown", onDown);
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        renderer.domElement.removeEventListener("wheel", onWheel);
        document.removeEventListener("visibilitychange", onVisibility);
        try { window.removeEventListener("resize", resize); } catch (err) { void err; }
      },
    };
    const resize = function () {
      if (!theaterState) { return; }
      const w = host.clientWidth || 900, h = host.clientHeight || 600;
      camera.aspect = w / h; camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    };
    window.addEventListener("resize", resize);
    theaterState.resize = resize;
    animate();
  } catch (err) {
    fallback.hidden = false;
    fallback.innerHTML = "<b>3D 初始化失败：</b>" + esc(String(err && err.message || err)) + "<br>任务列表仍可在「任务」页查看。";
  }
}

/* 重置视角 */
async function resetTheater() {
  stopTheater();
  await loadTheater();
}

/* 切换历史/活跃 */
async function toggleTheaterScope() {
  theaterScope = theaterScope === "active" ? "all" : "active";
  await resetTheater();
}

/* ── 记忆库（纸面，和主界面同一套语言）────────────────── */

let memoryScope = "repo";
let memoryQuery = "";
let memorySelected = null;

function memoryStatus() { return memoryScope === "candidate" ? "candidate" : "active"; }

async function loadMemory() {
  const [countRes, projectsRes] = await Promise.all([
    getJSON("/api/memory/entries?scope=all&status=candidate"),
    getJSON("/api/memory/projects"),
  ]);
  if (projectsRes.ok && projectsRes.payload && $("memory-project-note")) {
    const projects = projectsRes.payload.items || [];
    $("memory-project-note").textContent = projects.length
      ? ("项目 " + projects.length + " · 最近 " + (projects[0].status || "active"))
      : "项目 0";
  }
  if (countRes.ok && countRes.payload && $("memory-candidate-count")) {
    $("memory-candidate-count").textContent = String((countRes.payload.items || []).length);
  }
  const scope = memoryScope === "candidate" ? "all" : memoryScope;
  const status = memoryStatus();
  let url = "/api/memory/entries?scope=" + encodeURIComponent(scope) + "&status=" + encodeURIComponent(status);
  if (memoryQuery) {
    url = "/api/memory/search?q=" + encodeURIComponent(memoryQuery) + "&scope=" + encodeURIComponent(scope) + "&status=" + encodeURIComponent(status);
  }
  const res = await getJSON(url);
  const list = $("memory-list");
  if (!list) { return; }
  if (!res.ok || !res.payload) {
    list.innerHTML = '<div class="drawer__empty">取不到记忆：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const items = res.payload.items || [];
  if (!items.length) {
    list.innerHTML = '<div class="drawer__empty">' + (memoryQuery ? "没有匹配的记忆。" : "这里还没有记忆。") + "</div>";
    return;
  }
  list.innerHTML = items.map(function (item) {
    const kind = item.kind || "fact";
    const kindLabel = {playbook: "工作流", decision: "决策", fact: "事实", preference: "偏好"}[String(kind).toLowerCase()] || "经验";
    const status = item.status === "candidate" ? "候选" : (item.space_id === "global" ? "全局" : "本库");
    return '<div class="memory-card' + (memorySelected === item.id ? " is-active" : "") + '" data-memory-id="' + esc(item.id) + '">'
      + '<div class="memory-card__meta"><span class="memory-kind k-' + esc(kind) + '">' + esc(kindLabel) + '</span><span>' + esc(status) + '</span><span>班底</span></div>'
      + '<div class="memory-card__title">' + esc(item.title || "—") + '</div>'
      + '<div class="memory-card__body">' + esc(item.body || "") + '</div>'
      + "</div>";
  }).join("");
  if (!memorySelected && items.length) {
    memorySelected = items[0].id;
    await selectMemory(items[0].id);
  }
}

async function selectMemory(entryId) {
  memorySelected = entryId;
  const res = await getJSON("/api/memory/entries/" + encodeURIComponent(entryId));
  const box = $("memory-detail");
  if (!res.ok || !res.payload) {
    box.innerHTML = '<div class="drawer__empty">取不到记忆：<b>' + esc(errText(res)) + "</b></div>";
    return;
  }
  const entry = res.payload;
  const actions = [];
  if (entry.status === "candidate") {
    actions.push('<button class="btn" data-memory-promote="repo" data-memory-id="' + esc(entry.id) + '">晋升本库</button>');
    actions.push('<button class="btn btn--ok" data-memory-promote="global" data-memory-id="' + esc(entry.id) + '">晋升全局</button>');
  } else if (entry.space_id !== "global") {
    actions.push('<button class="btn btn--ok" data-memory-promote="global" data-memory-id="' + esc(entry.id) + '">晋升全局</button>');
  }
  const kindLabel = {playbook: "工作流", decision: "决策", fact: "事实", preference: "偏好"}[String(entry.kind || "").toLowerCase()] || "经验";
  const statusLabel = entry.status === "candidate" ? "候选" : (entry.space_id === "global" ? "全局" : "本库");
  box.innerHTML = '<h2>' + esc(entry.title || "—") + "</h2>"
    + '<div class="memory-detail__meta"><span class="memory-kind k-' + esc(entry.kind) + '">' + esc(kindLabel) + "</span>"
    + "<span>" + esc(statusLabel) + "</span></div>"
    + '<div class="memory-detail__body">' + esc(entry.body || "") + "</div>"
    + (actions.length ? '<div class="memory-detail__actions">' + actions.join("") + "</div>" : "");
  await loadMemory();
}

function openMemoryCreate() {
  openDrawer("MEMORY", "记一条记忆",
    '<form id="memory-form" class="task-form">'
    + '<label>标题<input id="memory-title" maxlength="160" required placeholder="一句话结论"></label>'
    + '<label>类型<select id="memory-kind"><option value="fact">事实</option><option value="decision">决策</option><option value="playbook">工作流</option><option value="preference">偏好</option></select></label>'
    + '<label>作用域<select id="memory-scope"><option value="repo" selected>本库</option><option value="global">全局（仍需候选/签核）</option></select></label>'
    + '<label>项目 ID（可选）<input id="memory-project" placeholder="project-1"></label>'
    + '<label>正文<textarea id="memory-body" rows="5" required placeholder="结论、出处、约束；不写聊天记录"></textarea></label>'
    + '<div class="drawer__actions"><button class="btn btn--ok" type="submit">记下</button><button class="btn" type="button" id="memory-cancel">取消</button></div>'
    + "</form>");
  $("memory-cancel").addEventListener("click", closeDrawer);
  $("memory-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const res = await postJSON("/api/memory/entries", {
      title: $("memory-title").value.trim(),
      body: $("memory-body").value.trim(),
      kind: $("memory-kind").value,
      scope: $("memory-scope").value,
      project_id: $("memory-project").value.trim(),
    });
    if (!res.ok) { alert("没记上：" + errText(res)); return; }
    closeDrawer();
    await loadMemory();
  });
}

async function promoteMemory(entryId, target) {
  const actor = window.prompt("签核人（谁批准这条晋升）", "lead");
  if (!actor) { return; }
  const res = await postJSON("/api/memory/entries/" + encodeURIComponent(entryId) + "/promote", {
    target: target, actor: actor,
  });
  if (!res.ok) { alert("没晋升：" + errText(res)); return; }
  await loadMemory();
  await selectMemory(res.payload.entry.id);
}

async function consolidateMemory() {
  const projectId = window.prompt("项目 ID（库内项目结束后整理）");
  if (!projectId) { return; }
  const taskIds = window.prompt("证据任务 ID（逗号分隔；有 ≥2 个完成任务才会生成 workflow 候选）", "");
  if (taskIds === null) { return; }
  const actor = window.prompt("整理人", "lead");
  if (!actor) { return; }
  const res = await postJSON("/api/memory/consolidate", {
    project_id: projectId, actor: actor,
    task_ids: taskIds.split(",").map(function (s) { return s.trim(); }).filter(Boolean),
  });
  if (!res.ok) { alert("没整理成：" + errText(res)); return; }
  const result = res.payload.result || {};
  alert("已生成 " + (result.count || 0) + " 条全局候选"
    + (result.playbook_id ? "（含 workflow 候选）" : "")
    + "；到「候选」里逐条签核。");
  memoryScope = "candidate";
  await loadMemory();
}

async function showMemoryBrief() {
  const taskId = window.prompt("任务 ID（留空 = 只按本库记忆编译）", "");
  if (taskId === null) { return; }
  const res = await getJSON("/api/memory/brief?budget=2500" + (taskId ? "&task_id=" + encodeURIComponent(taskId) : ""));
  if (!res.ok || !res.payload) { alert("Brief 失败：" + errText(res)); return; }
  openDrawer("MEMORY BRIEF", "Context Brief", '<pre class="memory-brief">' + esc(res.payload.markdown || "") + "</pre>");
}

/* ── 刷新节奏 ─────────────────────────────────────────── *//* ── 刷新节奏 ─────────────────────────────────────────── */

async function refreshCurrent() {
  if (currentTab === "cockpit") {
    await loadCockpit();
    await loadApprovals();
    await loadBusinessBrief();
    await refreshExecutorSettings();
    renderDispatchExecutors();
    await loadRouting();
    await loadJobs();
    return;
  }
  if (currentTab === "theater") { await loadTheater(); return; }
  if (currentTab === "memory") { await loadMemory(); return; }
  if (currentTab === "board") { await loadBoard(); return; }
  if (currentTab === "artifacts") { await loadArtifacts(); return; }
  if (currentTab === "agents") { await loadAgents(); return; }
  if (currentTab === "executors") {
    await refreshExecutorSettings();
    await loadExecutors();
    await loadSnapshots();
    return;
  }
  if (currentTab === "schedules") { await loadSchedules(); await loadWriteLog(); return; }
}

function startLiveStream() {
  if (!window.EventSource || liveSource) { return; }
  try {
    liveSource = new EventSource("/api/events");
    liveSource.addEventListener("open", function () {
      const btn = $("btn-auto");
      if (btn && autoOn) { btn.textContent = "实时"; btn.title = "SSE 已连接"; }
    });
    liveSource.addEventListener("state", function () {
      if (!autoOn || document.hidden) { return; }
      const now = Date.now();
      if (now - liveRefreshAt < 400) { return; }
      liveRefreshAt = now;
      refreshCurrent();
    });
    liveSource.onerror = function () {
      try { liveSource.close(); } catch (err) { void err; }
      liveSource = null;
      if (autoOn) { $("btn-auto").textContent = "自动 15s"; }
      setTimeout(startLiveStream, 10000);
    };
  } catch (err) {
    liveSource = null;
    setTimeout(startLiveStream, 10000);
  }
}

function setAuto(on) {
  autoOn = !!on;
  $("btn-auto").setAttribute("aria-pressed", autoOn ? "true" : "false");
  $("btn-auto").textContent = autoOn ? (liveSource ? "实时" : "自动 15s") : "自动关";
  if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
  if (autoOn) {
    autoTimer = setInterval(function () {
      if (!document.hidden) { refreshCurrent(); }
    }, 15000);
  }
}

$("btn-refresh").addEventListener("click", function () { refreshCurrent(); });
$("btn-dispatch").addEventListener("click", function () { submitDispatch(); });
$("dispatch-executor").addEventListener("change", function () { renderDispatchModels(); });
// **任务类型**（TASK-060）—— 换类型 ⇒ 立刻显示**将走的链路**。
$("dispatch-kind").addEventListener("change", function () { renderDispatchChain(); });

// **取消排队中的活**（TASK-057）—— 用事件委托（列表每次重绘 ⇒ 不逐个绑按钮）。
$("btn-task-new").addEventListener("click", openTaskCreate);
$("btn-merge-next").addEventListener("click", mergeNext);
$("theater-reset").addEventListener("click", resetTheater);
$("theater-scope").addEventListener("click", toggleTheaterScope);
$("btn-memory-new").addEventListener("click", openMemoryCreate);
$("btn-memory-search").addEventListener("click", function () {
  memoryQuery = $("memory-q").value.trim();
  loadMemory();
});
$("memory-q").addEventListener("keydown", function (event) {
  if (event.key === "Enter") { memoryQuery = $("memory-q").value.trim(); loadMemory(); }
});
document.querySelectorAll("[data-memory-scope]").forEach(function (button) {
  button.addEventListener("click", function () {
    memoryScope = button.getAttribute("data-memory-scope");
    document.querySelectorAll("[data-memory-scope]").forEach(function (b) {
      b.classList.toggle("is-active", b === button);
    });
    loadMemory();
  });
});
$("btn-memory-consolidate").addEventListener("click", consolidateMemory);
$("btn-memory-brief").addEventListener("click", showMemoryBrief);
$("memory-list").addEventListener("click", function (event) {
  const card = event.target.closest("[data-memory-id]");
  if (card) { selectMemory(card.getAttribute("data-memory-id")); }
});
$("memory-detail").addEventListener("click", function (event) {
  const btn = event.target.closest("[data-memory-promote]");
  if (btn) { promoteMemory(btn.getAttribute("data-memory-id"), btn.getAttribute("data-memory-promote")); }
});
$("drawer-body").addEventListener("click", function (event) {
  const depBtn = event.target.closest("[data-task-deps]");
  if (depBtn) {
    editTaskDependencies($("drawer-title").textContent);
    return;
  }
  const actionBtn = event.target.closest("[data-task-action]");
  const taskId = $("drawer-title").textContent;
  if (actionBtn) {
    const action = actionBtn.getAttribute("data-task-action");
    if (action === "approve") { taskApproveAction(taskId); return; }
    if (action === "accept") { taskAcceptAction(taskId); return; }
    if (action === "reject") { taskRejectAction(taskId); return; }
    if (action === "retry") { taskRetryAction(taskId); return; }
    if (action === "local") { taskLocalRetryAction(taskId); return; }
    if (action === "orca") { taskOrcaAction(taskId); return; }
    if (action === "orca-sync") { taskOrcaSyncAction(taskId); return; }
    if (action === "orca-cancel") { taskOrcaCancelAction(taskId); return; }
  }
  const btn = event.target.closest("[data-task-event]");
  if (!btn) { return; }
  taskEvent(taskId, btn.getAttribute("data-task-event"));
});
$("board").addEventListener("click", function (event) {
  const card = event.target.closest("[data-kind]");
  if (!card) { return; }
  const kind = card.getAttribute("data-kind");
  const detail = card.getAttribute("data-detail-id");
  if (kind === "job" && detail) { openJobDrawer(detail); }
  else if (kind === "run" && detail) { openRunDrawer(detail); }
  else if (kind === "task" && detail) { openTaskDrawer(detail); }
  else if (kind === "approval") { focusApprovals(); }
});
$("jobs").addEventListener("click", function (event) {
  const button = event.target.closest("[data-cancel-job]");
  if (!button) { return; }
  cancelJob(button.getAttribute("data-cancel-job"));
});
$("btn-auto").addEventListener("click", function () { setAuto(!autoOn); });

/* ── token 框 ── */

$("token-save").addEventListener("click", function () {
  const value = $("token-input").value.trim();
  if (!value) {
    $("token-err").textContent = "token 不能是空的。";
    return;
  }
  saveToken(value);
  const resolve = tokenRetryResolve;
  tokenRetryResolve = null;
  closeTokenBox();
  $("token-err").textContent = "";
  if (resolve) { resolve(true); }   // 放行等待中的那次写请求
});

$("token-cancel").addEventListener("click", function () {
  const resolve = tokenRetryResolve;
  tokenRetryResolve = null;
  closeTokenBox();
  if (resolve) { resolve(false); }  // 老大取消 ⇒ 如实把 401 带回去
});

$("token-input").addEventListener("keydown", function (event) {
  if (event.key === "Enter") { $("token-save").click(); }
});

/* 抽屉：运行/作业点开即看，不跳页 */
$("drawer-close").addEventListener("click", closeDrawer);
$("drawer-backdrop").addEventListener("click", closeDrawer);
document.addEventListener("keydown", function (event) {
  if (event.key === "Escape") { closeDrawer(); }
});
$("runs").addEventListener("click", function (event) {
  const card = event.target.closest("[data-run-id]");
  if (card) { openRunDrawer(card.getAttribute("data-run-id")); }
});
$("jobs").addEventListener("click", function (event) {
  if (event.target.closest("[data-cancel-job]")) { return; }
  const card = event.target.closest("[data-job-id]");
  if (card) { openJobDrawer(card.getAttribute("data-job-id")); }
});

/* 首屏 */
syncBuildChip();
loadToken();
renderFilters();
setAuto(true);
startLiveStream();
showTab("cockpit");
