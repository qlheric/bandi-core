/* 任务抽屉视图：只负责读任务详情并渲染，动作仍由 console.js 的事件代理处理。 */
import { $, esc, shortTime, badge, drawerSkeleton, kv } from "./console-ui.js";

export function createTaskPage(deps) {
  const { getJSON, postJSON, errText, openDrawer, closeDrawer, loadBoard, BOARD_STATE, bizStatus } = deps;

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
    const deps = (task.depends_on || []).join("、");
    const triage = (function () {
      switch (task.status) {
        case "waiting_dependency":
          return { why: "依赖未完成：" + (deps || "未记录"), next: "等依赖完成后才会继续，现在不派单、不重复执行。" };
        case "review":
        case "submitted":
          return { why: "等待验收：上一位执行者已交回执", next: "请验收人或独立评审确认；通过后才进入收尾。" };
        case "verified":
          return { why: "已验收，尚未收尾", next: "可以合并/收尾；如需新动作，明确指定下一步。" };
        case "auth_required":
          return { why: "执行器未登录", next: "先完成授权；授权前任务不会假装在执行。" };
        case "todo":
          return { why: deps ? "等待上一阶段：" + deps : "还没有执行者接手", next: deps ? "依赖完成后继续；现在不派单。" : "可以派单，或先补依赖/验收标准。" };
        case "doing":
          return { why: "已有执行者接手", next: "等回执或超时再处理；不要重复派单。" };
        case "human":
          return { why: "需要你或负责人拍板", next: "确认后才会继续；下面有批准/打回入口。" };
        case "blocked":
          return { why: "执行失败或被阻塞", next: "看时间线里的失败原因；修好后重试或换本地 Agent。" };
        case "rejected":
          return { why: "已被打回", next: "按打回原因修改后重试；原结果不算已交付。" };
        case "dead_letter":
          return { why: "重试次数已耗尽", next: "人工判断是修、拆小还是放弃；不要继续盲重试。" };
        case "done":
          return { why: "任务已完成", next: "如需新动作，请新建一条，不要复用旧结论。" };
        default:
          return { why: "状态未知", next: "先看时间线和回执，再决定下一步。" };
      }
    })();
    const evidence = (task.result && task.result.summary)
      || (events.slice().reverse().find(function (e) { return e && e.note; }) || {}).note
      || "还没有回执或事件";
    html += '<div class="drawer__triage">'
      + '<div><b>为什么</b><span>' + esc(triage.why) + '</span></div>'
      + '<div><b>下一步</b><span>' + esc(triage.next) + '</span></div>'
      + '<div><b>证据</b><span>' + esc(String(evidence).slice(0, 180)) + '</span></div>'
      + '</div>';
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

  return { openTaskDrawer, openTaskCreate, editTaskDependencies, taskApproveAction, taskAcceptAction, taskRejectAction, taskLocalRetryAction, taskOrcaAction, taskOrcaSyncAction, taskOrcaCancelAction, taskRetryAction, taskEvent };
}
