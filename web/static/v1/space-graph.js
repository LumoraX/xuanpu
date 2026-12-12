// 空间 · 全域关系图谱（节点-边）：纯 DOM / SVG 构建，支持人物、组织、项目、文档四类节点、
// 拖拽节点、画布平移缩放、按类型筛选、1 跳邻居聚焦与右侧检查器直达详情。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const SVG_NS = "http://www.w3.org/2000/svg";
  const VIEW_W = 880;
  const VIEW_H = 540;
  const CX = VIEW_W / 2;
  const CY = VIEW_H / 2;

  const NODE_META = {
    person: { r: 22, tab: "people", badge: "P", cls: "is-person" },
    organization: { r: 24, tab: "organizations", badge: "O", cls: "is-org" },
    matter: { r: 26, tab: "matters", badge: "M", cls: "is-matter" },
    file: { r: 20, tab: "files", badge: "F", cls: "is-file" },
  };

  /** 建普通 HTML 元素。 */
  function el(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 建 SVG 元素并设属性。 */
  function svgEl(doc, tag, attrs, text) {
    const node = doc.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    }
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 按节点类型与索引给一套稳定的环状初始坐标，避免文字叠在一起。 */
  function initialPositions(nodes) {
    const pos = {};
    const groups = { matter: [], person: [], organization: [], file: [] };
    for (const n of nodes) (groups[n.type] || groups.person).push(n);
    const placeRing = (list, rx, ry, offset) => {
      const total = list.length;
      if (!total) return;
      list.forEach((node, i) => {
        const angle = offset + (i / total) * Math.PI * 2;
        pos[node.id] = { x: Math.round(CX + Math.cos(angle) * rx), y: Math.round(CY + Math.sin(angle) * ry) };
      });
    };
    if (groups.matter.length === 1) pos[groups.matter[0].id] = { x: CX, y: CY };
    else placeRing(groups.matter, 115, 80, -Math.PI / 4);
    placeRing(groups.person, 270, 175, -Math.PI / 2);
    placeRing(groups.organization, 340, 120, Math.PI * 0.85);
    placeRing(groups.file, 200, 215, Math.PI / 6);
    return pos;
  }

  /** 从真实 /v2 数据构造 {nodes, edges}。 */
  function buildGraph(data, t) {
    const nodes = [];
    const nodeMap = new Map();
    const edges = [];
    const seenEdge = new Set();

    const addNode = node => {
      if (!node || !node.id || nodeMap.has(node.id)) return;
      nodeMap.set(node.id, node);
      nodes.push(node);
    };
    const addEdge = (from, to, label) => {
      if (!from || !to || from === to || !nodeMap.has(from) || !nodeMap.has(to)) return;
      const key = from + "|" + to + "|" + label;
      const rev = to + "|" + from + "|" + label;
      if (seenEdge.has(key) || seenEdge.has(rev)) return;
      seenEdge.add(key);
      edges.push({ from, to, label: String(label || "") });
    };

    const entities = Array.isArray(data.entities) ? data.entities : [];
    const assertions = Array.isArray(data.assertions) ? data.assertions : [];
    const matters = Array.isArray(data.matters) ? data.matters : [];
    const files = Array.isArray(data.files) ? data.files : [];

    for (const e of entities) {
      if (e.kind === "self") continue;
      const type = e.kind === "organization" ? "organization" : (e.kind === "matter" ? "matter" : "person");
      addNode({ id: e.id, type, name: String(e.name || e.id), sub: (e.aliases || []).join(" / ") });
    }
    for (const m of matters) {
      addNode({ id: m.id, type: "matter", name: String(m.title || m.id), sub: String(m.description || "") });
    }
    for (const f of files) {
      addNode({ id: f.id, type: "file", name: String(f.name || f.id), sub: "v" + String(f.version || 1) + " · " + String(f.content_type || "") });
    }

    // 1. 实体之间的显式断言边（works_at、rel.* 等值为另一实体 id 的断言）
    for (const a of assertions) {
      const subj = typeof a.subject === "string" ? a.subject : null;
      const val = typeof a.value === "string" ? a.value : "";
      if (subj && nodeMap.has(subj) && nodeMap.has(val)) {
        addEdge(subj, val, a.predicate_text || a.predicate || t("space_graph_rel"));
      }
      // 断言文本里提到项目名时连到项目节点
      if (subj && nodeMap.has(subj) && val) {
        for (const m of matters) {
          if (m.title && m.title.length >= 2 && val.includes(m.title)) {
            addEdge(subj, m.id, t("space_graph_edge_related"));
          }
        }
      }
    }

    // 2. 文件归属项目边 + 文件名提及项目/人物边
    for (const f of files) {
      if (f.matter_id && nodeMap.has(f.matter_id)) addEdge(f.id, f.matter_id, t("space_graph_edge_belongs"));
      const fname = String(f.name || "");
      for (const m of matters) {
        const key = String(m.title || "").replace(/\u9879\u76ee$/u, "");
        if (key.length >= 2 && fname.includes(key)) addEdge(f.id, m.id, t("space_graph_edge_belongs"));
      }
    }

    // 3. 项目描述里提到人物名字时连线
    for (const m of matters) {
      const desc = String(m.description || "") + " " + String(m.title || "");
      for (const e of entities) {
        if (e.kind !== "self" && e.name && e.name.length >= 2 && desc.includes(e.name)) {
          addEdge(e.id, m.id, t("space_graph_edge_related"));
        }
      }
    }

    return { nodes, edges };
  }

  /** 挂载节点-边关系图谱，返回 { select(id), update(data), destroy() }。 */
  function mount(host, opts) {
    const doc = opts.document || root.document;
    const t = opts.t;
    const onOpen = opts.onOpen || (() => {});

    const st = {
      data: opts.data || {},
      graph: { nodes: [], edges: [] },
      pos: {},
      types: { person: true, organization: true, matter: true, file: true },
      showLabels: true,
      onlyNeighbors: false,
      selectedId: opts.selectedId || null,
      zoom: 1,
      pan: { x: 0, y: 0 },
      disposed: false,
    };

    const wrap = el(doc, "div", "xv1-sg");
    const main = el(doc, "div", "xv1-sg-main");
    const bar = el(doc, "div", "xv1-sg-bar");
    const filters = el(doc, "div", "xv1-sg-filters");
    const controls = el(doc, "div", "xv1-sg-controls");

    const typeLabels = {
      person: t("space_type_person"),
      organization: t("space_type_org"),
      matter: t("space_type_matter"),
      file: t("space_type_file"),
    };

    for (const type of ["person", "organization", "matter", "file"]) {
      const label = el(doc, "label", "xv1-sg-chip " + NODE_META[type].cls);
      const chk = el(doc, "input");
      chk.type = "checkbox";
      chk.checked = true;
      chk.setAttribute("data-graph-type", type);
      chk.addEventListener("change", () => { st.types[type] = Boolean(chk.checked); draw(); });
      label.append(chk, el(doc, "span", "xv1-sg-dot"), el(doc, "span", null, typeLabels[type]));
      filters.appendChild(label);
    }

    const edgeLbl = el(doc, "label", "xv1-sg-toggle");
    const edgeChk = el(doc, "input");
    edgeChk.type = "checkbox";
    edgeChk.checked = true;
    edgeChk.addEventListener("change", () => { st.showLabels = Boolean(edgeChk.checked); draw(); });
    edgeLbl.append(edgeChk, el(doc, "span", null, t("space_graph_edge_labels")));
    filters.appendChild(edgeLbl);

    const hopsBtn = el(doc, "button", "xv1-button xv1-button--quiet", t("space_graph_hops_off"));
    hopsBtn.type = "button";
    hopsBtn.setAttribute("data-role", "graph-hops");
    hopsBtn.addEventListener("click", () => {
      st.onlyNeighbors = !st.onlyNeighbors;
      hopsBtn.textContent = t(st.onlyNeighbors ? "space_graph_hops_on" : "space_graph_hops_off");
      draw();
    });

    const zoomIn = el(doc, "button", "xv1-button xv1-button--quiet", "+");
    zoomIn.type = "button";
    zoomIn.addEventListener("click", () => { st.zoom = Math.min(2.2, st.zoom * 1.18); draw(); });

    const zoomOut = el(doc, "button", "xv1-button xv1-button--quiet", "-");
    zoomOut.type = "button";
    zoomOut.addEventListener("click", () => { st.zoom = Math.max(0.55, st.zoom * 0.85); draw(); });

    const resetBtn = el(doc, "button", "xv1-button xv1-button--quiet", t("space_graph_reset"));
    resetBtn.type = "button";
    resetBtn.addEventListener("click", () => {
      st.zoom = 1;
      st.pan = { x: 0, y: 0 };
      st.onlyNeighbors = false;
      hopsBtn.textContent = t("space_graph_hops_off");
      st.pos = initialPositions(st.graph.nodes);
      draw();
    });

    controls.append(hopsBtn, zoomIn, zoomOut, resetBtn);
    bar.append(filters, controls);

    const canvasWrap = el(doc, "div", "xv1-sg-canvas");
    const svg = svgEl(doc, "svg", {
      class: "xv1-sg-svg",
      viewBox: "0 0 " + VIEW_W + " " + VIEW_H,
      preserveAspectRatio: "xMidYMid meet",
      "data-role": "space-graph-svg",
    });
    const defs = svgEl(doc, "defs");
    const makeMarker = (id, cls) => {
      const m = svgEl(doc, "marker", { id, viewBox: "0 0 10 10", refX: "27", refY: "5", markerWidth: "6", markerHeight: "6", orient: "auto-start-reverse" });
      m.appendChild(svgEl(doc, "path", { d: "M 0 1.5 L 10 5 L 0 8.5 z", class: cls }));
      return m;
    };
    defs.append(makeMarker("xv1-arrow-muted", "xv1-sg-arrow-muted"), makeMarker("xv1-arrow-active", "xv1-sg-arrow-active"));
    const viewport = svgEl(doc, "g", { "data-role": "graph-viewport" });
    svg.append(defs, viewport);

    const hint = el(doc, "p", "xv1-sg-hint", t("space_graph_hint"));
    canvasWrap.append(svg, hint);
    main.append(bar, canvasWrap);

    const inspector = el(doc, "aside", "xv1-sg-inspector");
    inspector.setAttribute("data-role", "graph-inspector");
    wrap.append(main, inspector);
    host.replaceChildren(wrap);

    // 拖拽节点与画布平移
    let drag = null;
    let panStart = null;
    let moved = false;

    function svgPoint(ev) {
      const rect = svg.getBoundingClientRect ? svg.getBoundingClientRect() : { left: 0, top: 0, width: VIEW_W, height: VIEW_H };
      const w = rect.width || VIEW_W;
      const h = rect.height || VIEW_H;
      const sx = ((ev.clientX - rect.left) / w) * VIEW_W;
      const sy = ((ev.clientY - rect.top) / h) * VIEW_H;
      return {
        x: (sx - CX - st.pan.x) / st.zoom + CX,
        y: (sy - CY - st.pan.y) / st.zoom + CY,
      };
    }

    svg.addEventListener("pointerdown", ev => {
      const nodeEl = ev.target && ev.target.closest ? ev.target.closest("[data-node-id]") : null;
      moved = false;
      if (nodeEl) {
        const id = nodeEl.getAttribute("data-node-id");
        const cur = st.pos[id];
        if (!cur) return;
        const pt = svgPoint(ev);
        drag = { id, dx: cur.x - pt.x, dy: cur.y - pt.y };
        if (typeof svg.setPointerCapture === "function" && ev.pointerId !== undefined) svg.setPointerCapture(ev.pointerId);
      } else {
        panStart = { x: ev.clientX || 0, y: ev.clientY || 0, px: st.pan.x, py: st.pan.y };
        if (typeof svg.setPointerCapture === "function" && ev.pointerId !== undefined) svg.setPointerCapture(ev.pointerId);
      }
    });

    svg.addEventListener("pointermove", ev => {
      if (drag) {
        moved = true;
        const pt = svgPoint(ev);
        st.pos[drag.id] = { x: Math.round(pt.x + drag.dx), y: Math.round(pt.y + drag.dy) };
        draw();
      } else if (panStart) {
        const dx = (ev.clientX || 0) - panStart.x;
        const dy = (ev.clientY || 0) - panStart.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) moved = true;
        const rect = svg.getBoundingClientRect ? svg.getBoundingClientRect() : { width: VIEW_W, height: VIEW_H };
        st.pan = {
          x: panStart.px + dx * (VIEW_W / (rect.width || VIEW_W)),
          y: panStart.py + dy * (VIEW_H / (rect.height || VIEW_H)),
        };
        draw();
      }
    });

    svg.addEventListener("pointerup", () => {
      if (drag && !moved) { st.selectedId = drag.id; draw(); }
      drag = null;
      panStart = null;
    });

    svg.addEventListener("wheel", ev => {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      st.zoom = Math.max(0.55, Math.min(2.2, st.zoom * (ev.deltaY < 0 ? 1.12 : 0.89)));
      draw();
    }, { passive: false });

    function drawInspector(selNode, allNodes, allEdges) {
      inspector.replaceChildren();
      if (!selNode) {
        inspector.appendChild(el(doc, "p", "xv1-muted", t("space_graph_empty")));
        return;
      }
      const meta = NODE_META[selNode.type] || NODE_META.person;
      const head = el(doc, "div", "xv1-sg-insp-head");
      const badge = el(doc, "span", "xv1-sg-type " + meta.cls, typeLabels[selNode.type]);
      head.append(badge, el(doc, "h3", "xv1-sg-insp-title", selNode.name));
      if (selNode.sub) head.appendChild(el(doc, "p", "xv1-muted xv1-sg-insp-sub", selNode.sub));
      const openBtn = el(doc, "button", "xv1-button xv1-button--primary", t("space_graph_open_detail"));
      openBtn.type = "button";
      openBtn.setAttribute("data-role", "graph-open-detail");
      openBtn.addEventListener("click", () => onOpen(meta.tab, selNode.id));
      head.appendChild(openBtn);
      inspector.appendChild(head);

      const nodeById = new Map(allNodes.map(n => [n.id, n]));
      const rels = allEdges.filter(e => e.from === selNode.id || e.to === selNode.id).map(e => {
        const otherId = e.from === selNode.id ? e.to : e.from;
        const other = nodeById.get(otherId);
        return other ? { other, label: e.label, out: e.from === selNode.id } : null;
      }).filter(Boolean);

      inspector.appendChild(el(doc, "h4", "xv1-sg-insp-subhead", t("space_graph_neighbors", { count: rels.length })));
      if (!rels.length) {
        inspector.appendChild(el(doc, "p", "xv1-muted", t("space_graph_no_edges")));
        return;
      }
      const ul = el(doc, "ul", "xv1-sg-rel-list");
      for (const rel of rels) {
        const om = NODE_META[rel.other.type] || NODE_META.person;
        const li = el(doc, "li");
        const btn = el(doc, "button", "xv1-sg-rel-btn " + om.cls);
        btn.type = "button";
        btn.append(
          el(doc, "span", "xv1-sg-rel-label", rel.label + (rel.out ? " ->" : " <-")),
          el(doc, "span", "xv1-sg-rel-name", rel.other.name),
        );
        btn.addEventListener("click", () => { st.selectedId = rel.other.id; draw(); });
        li.appendChild(btn);
        ul.appendChild(li);
      }
      inspector.appendChild(ul);
    }

    function draw() {
      if (st.disposed) return;
      const { nodes, edges } = st.graph;
      const visible = nodes.filter(n => st.types[n.type]);
      const visibleIds = new Set(visible.map(n => n.id));
      const visEdges = edges.filter(e => visibleIds.has(e.from) && visibleIds.has(e.to));

      const selId = visibleIds.has(st.selectedId) ? st.selectedId : (visible[0] ? visible[0].id : null);
      st.selectedId = selId;

      const neighbors = new Set();
      if (selId) {
        neighbors.add(selId);
        for (const e of visEdges) {
          if (e.from === selId) neighbors.add(e.to);
          if (e.to === selId) neighbors.add(e.from);
        }
      }

      const drawNodes = st.onlyNeighbors && selId ? visible.filter(n => neighbors.has(n.id)) : visible;
      const drawIds = new Set(drawNodes.map(n => n.id));
      const drawEdges = visEdges.filter(e => drawIds.has(e.from) && drawIds.has(e.to));

      viewport.setAttribute("transform", "translate(" + (CX + st.pan.x) + " " + (CY + st.pan.y) + ") scale(" + st.zoom + ") translate(" + (-CX) + " " + (-CY) + ")");
      const children = [];

      for (const e of drawEdges) {
        const a = st.pos[e.from];
        const b = st.pos[e.to];
        if (!a || !b) continue;
        const active = Boolean(selId && (e.from === selId || e.to === selId));
        children.push(svgEl(doc, "line", {
          x1: a.x, y1: a.y, x2: b.x, y2: b.y,
          class: "xv1-sg-edge" + (active ? " is-active" : (selId ? " is-dim" : "")),
          "marker-end": active ? "url(#xv1-arrow-active)" : "url(#xv1-arrow-muted)",
        }));
        if (st.showLabels && (!selId || active) && e.label) {
          const mx = Math.round((a.x + b.x) / 2);
          const my = Math.round((a.y + b.y) / 2);
          const g = svgEl(doc, "g", { transform: "translate(" + mx + " " + my + ")", class: "xv1-sg-edge-lbl" });
          const w = Math.max(44, e.label.length * 11 + 12);
          g.append(
            svgEl(doc, "rect", { x: -w / 2, y: -9, width: w, height: 18, rx: 6, class: "xv1-sg-pill-bg" + (active ? " is-active" : "") }),
            svgEl(doc, "text", { "text-anchor": "middle", dy: "3.5", class: "xv1-sg-pill-text" }, e.label),
          );
          children.push(g);
        }
      }

      for (const n of drawNodes) {
        const pos = st.pos[n.id];
        if (!pos) continue;
        const meta = NODE_META[n.type] || NODE_META.person;
        const isSel = n.id === selId;
        const dim = Boolean(selId && !neighbors.has(n.id));
        const g = svgEl(doc, "g", {
          class: "xv1-sg-node " + meta.cls + (isSel ? " is-selected" : "") + (dim ? " is-dim" : ""),
          "data-node-id": n.id,
          "data-node-type": n.type,
          transform: "translate(" + pos.x + " " + pos.y + ")",
        });
        if (isSel) g.appendChild(svgEl(doc, "circle", { r: meta.r + 6, class: "xv1-sg-ring" }));
        g.append(
          svgEl(doc, "circle", { r: meta.r, class: "xv1-sg-circle" }),
          svgEl(doc, "text", { "text-anchor": "middle", dy: "4.5", class: "xv1-sg-badge" }, meta.badge),
        );
        const shortName = n.name.length > 11 ? n.name.slice(0, 10) + "..." : n.name;
        const lw = Math.max(58, shortName.length * 11 + 14);
        const lg = svgEl(doc, "g", { transform: "translate(0 " + (meta.r + 15) + ")" });
        lg.append(
          svgEl(doc, "rect", { x: -lw / 2, y: -9, width: lw, height: 18, rx: 6, class: "xv1-sg-label-bg" + (isSel ? " is-selected" : "") }),
          svgEl(doc, "text", { "text-anchor": "middle", dy: "3.5", class: "xv1-sg-label-text" }, shortName),
        );
        g.appendChild(lg);
        g.addEventListener("click", () => { if (!moved) { st.selectedId = n.id; draw(); } });
        children.push(g);
      }

      viewport.replaceChildren(...children);
      drawInspector(nodes.find(n => n.id === selId) || null, nodes, edges);
    }

    function update(nextData) {
      st.data = nextData || {};
      st.graph = buildGraph(st.data, t);
      const fresh = initialPositions(st.graph.nodes);
      for (const n of st.graph.nodes) if (!st.pos[n.id]) st.pos[n.id] = fresh[n.id];
      draw();
    }

    update(st.data);

    return {
      select(id) { st.selectedId = id; draw(); },
      update,
      destroy() { st.disposed = true; },
    };
  }

  XV1.spaceGraph = { mount, buildGraph };
})(globalThis);
