/* 业务看板页：只依赖注入的 API/UI 与状态常量，不直接摸全局。 */
import { $, esc, shortTime, badge } from "./console-ui.js";

export function createBoardPage(deps) {
  const { getJSON, postJSON, errText, dedupeBoardCards, bizStatus, bizAgent, BOARD_STATE } = deps;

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

  function boardSkeletonHTML() {

    return '<div class="board__skeleton" aria-hidden="true">'

      + '<span></span><span></span><span></span><span></span><span></span></div>';

  }

  async function loadBoard() {

    const box = $("board");

    const note = $("board-note");

    if (box) {

      box.setAttribute("aria-busy", "true");

      if (!box.dataset.ready) { box.innerHTML = boardSkeletonHTML(); }

    }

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

    if (box) { box.dataset.ready = "1"; }

    loadLanes();

    loadOrcaActive();



    let html = "";

    if (!cards.length) {

      html += '<div class="board__empty board__empty--page">当前没有业务单。可以从「＋ 记一条业务」开始。</div>';

    }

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

  return { loadBoard, loadOrcaActive, loadLanes, loadMergeQueue, mergeNext };
}

