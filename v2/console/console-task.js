/* 任务抽屉视图：只负责读任务详情并渲染，动作仍由 console.js 的事件代理处理。 */
import { $, esc, shortTime, badge, drawerSkeleton, kv } from "./console-ui.js";

export function createTaskPage(deps) {
  const { getJSON, errText, openDrawer, BOARD_STATE, bizStatus } = deps;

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
    if (task.status === "waiting_dependency" || (task.status === "todo" && (task.depends_on || []).length)) {
      html += '<div class="drawer__notice"><b>等待上一阶段</b>'
        + '依赖完成后才会继续：' + esc((task.depends_on || []).join("、") || "未记录")
        + "。现在不会派单，也不会重复执行。</div>";
    } else if (task.status === "review" || task.status === "submitted") {
      html += '<div class="drawer__notice"><b>等待验收</b>'
        + "需要你或独立评审人确认，不会自动通过；验收后才进入收尾。</div>";
    } else if (task.status === "verified") {
      html += '<div class="drawer__notice"><b>已验收</b>'
        + "可以合并 / 收尾；如果还有后续动作，请明确指定下一步。</div>";
    } else if (task.status === "auth_required") {
      html += '<div class="drawer__notice"><b>需要登录</b>'
        + "执行器当前未登录；先完成授权，任务不会假装在执行。</div>";
    }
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

  return { openTaskDrawer };
}
