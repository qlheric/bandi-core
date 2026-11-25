/* 3D 作战室页：仅注入 getJSON/openTaskDrawer，UI 基础函数从 console-ui 引入。 */
import { $, esc, badge } from "./console-ui.js";

export function createTheaterPage(deps) {
  const { getJSON, openTaskDrawer } = deps;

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
          // 标签以中心点定位：夹到画布内，避免右侧 agent 名称被裁掉。
          const half = Math.max(36, (entry.el.offsetWidth || 72) / 2);
          const labelX = Math.max(half + 4, Math.min(rect.width - half - 4, x));
          const labelY = Math.max(16, Math.min(rect.height - 16, y + entry.dy));
          entry.el.style.left = labelX + "px";
          entry.el.style.top = labelY + "px";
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

  return { loadTheater, stopTheater, resetTheater, toggleTheaterScope };
}
