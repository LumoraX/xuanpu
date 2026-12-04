// 天眼（按需加载）：用自己的一条事件流（XV1.stream.create({api, afterSeq: 0})）从头读本人的全部事件，之后继续接；
// 按 commission_id 分组（无委托的归「其他」），每个委托画步骤图，底部时间轴按 seq 拖动回放舞台。
//
// - 步骤图节点：CommissionOpened、各 JobStarted、JobAccepted、CommissionClosed；边：开委托 → 首个 job，
//   relay_from → 后一个 job，job → 它的 JobAccepted。用 DOM 盒子画，不引库。未知类型照样列进事件流，只是不进步骤图。
// - 会诊（第二版，N8 稿第 3 节第 6 条）：workshop.ConsultStarted {consult_id, artisan_ids, job_ids} 是一个节点，
//   每个 job_ids 一条分支（会诊 → 那个 job），workshop.ConsultConcluded {consult_id, state, agreements, disagreements} 汇合
//   （各分支 → 汇合节点）；步骤图下另画一个「会诊」组（role=group）：分支列表与汇合一句。会诊排在委托之后第一个时，开委托连到会诊。
//   只在天眼里画；普通视图没有它。
// - 时间轴 <input type="range">：拖到某个 seq 时用 stageModel 从头重放到该 seq，交给舞台（opts.stage.replay → 皮肤 settle）；
//   拖到最右回到实时（opts.stage.live）。
// - 载荷的值只当文字；请求里没有任何主人参数（只读本人的流）。
//
// 接口：XV1.tianyan.open(container, {api, t, document, formatDateTime, stage: {replay(state), live()}}) -> {close()}；
//   close 停流并清空容器（容器本身由舞台宿主移除）。XV1.tianyan.buildGraph(envelopes) 给出 {nodes, edges, consults}（测试与绘制共用；
//   consults 每项 {id, jobs, state: null|"concluded"|"failed", agreements, disagreements}）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const OTHER = "other";

  /** 建一个带类名与文字的元素。 */
  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** 一个委托的步骤图（见文件头）；envelopes 按 seq 升序。 */
  function buildGraph(envelopes) {
    const nodes = [];
    const edges = [];
    const seen = new Set();
    const addNode = (id, kind, job) => { if (!seen.has(id)) { seen.add(id); nodes.push({ id, kind, job: job || null }); } };
    const consults = new Map();
    let opened = null;
    let firstStep = null;
    for (const envelope of envelopes) {
      const payload = envelope.payload && typeof envelope.payload === "object" ? envelope.payload : {};
      const commission = envelope.commission_id || payload.commission_id;
      switch (envelope.type) {
        case "steward.CommissionOpened":
          opened = "open:" + commission;
          addNode(opened, "opened");
          break;
        case "workshop.JobStarted":
          if (!payload.job_id) break;
          addNode("job:" + payload.job_id, "job", payload.job_id);
          if (firstStep === null) firstStep = "job:" + payload.job_id;
          // relay_from 服务端是号的列表（workshop.events.JobStarted），旧夹具是单个号：两种都认
          for (const from of [].concat(payload.relay_from || [])) if (from) edges.push({ from: "job:" + from, to: "job:" + payload.job_id });
          break;
        case "workshop.JobAccepted":
          if (!payload.job_id) break;
          addNode("accepted:" + payload.job_id, "accepted", payload.job_id);
          edges.push({ from: "job:" + payload.job_id, to: "accepted:" + payload.job_id });
          break;
        case "steward.CommissionClosed":
          addNode("closed:" + commission, "closed");
          break;
        case "workshop.ConsultStarted":
          if (firstStep === null && payload.consult_id) firstStep = "consult:" + payload.consult_id;
          consultStarted(payload, consults, addNode, edges);
          break;
        case "workshop.ConsultConcluded":
          consultConcluded(payload, consults, addNode, edges);
          break;
        default:
          break;
      }
    }
    if (opened && firstStep) edges.unshift({ from: opened, to: firstStep });
    return { nodes, edges, consults: [...consults.values()] };
  }

  /** 会诊开始：会诊节点，每个派工一条分支（派工节点先立起来，开工前也看得到分支）。 */
  function consultStarted(payload, consults, addNode, edges) {
    if (!payload.consult_id) return;
    const id = String(payload.consult_id);
    const jobs = Array.isArray(payload.job_ids) ? payload.job_ids.filter(job => typeof job === "string" && job) : [];
    consults.set(id, { id, jobs, state: null, agreements: 0, disagreements: 0 });
    addNode("consult:" + id, "consult");
    for (const job of jobs) {
      addNode("job:" + job, "job", job);
      edges.push({ from: "consult:" + id, to: "job:" + job });
    }
  }

  /** 会诊有了结论：汇合节点，各分支连过去；记下一致与分歧的条数。 */
  function consultConcluded(payload, consults, addNode, edges) {
    const consult = consults.get(String(payload.consult_id));
    if (!consult || consult.state) return;
    consult.state = payload.state === "failed" ? "failed" : "concluded";
    consult.agreements = payload.agreements;
    consult.disagreements = payload.disagreements;
    addNode("merged:" + consult.id, "merged");
    for (const job of consult.jobs) edges.push({ from: "job:" + job, to: "merged:" + consult.id });
  }

  /** 「会诊」组：小标题、每个派工一条分支、汇合一句。 */
  function consultGroup(view, consult) {
    const { doc, t } = view;
    const group = el(doc, "div", "xv1-ty-consult");
    group.setAttribute("data-consult", consult.id);
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", t("v2_tianyan_consult_label", { id: consult.id, count: consult.jobs.length }));
    const branches = el(doc, "ol", "xv1-ty-branches");
    for (const job of consult.jobs) {
      const item = el(doc, "li", "xv1-ty-node", t("tianyan_node_job", { job }));
      item.setAttribute("data-branch", job);
      branches.append(item);
    }
    const merge = consult.state === null ? t("v2_tianyan_consult_pending")
      : consult.state === "failed" ? t("v2_tianyan_consult_failed")
        : t("v2_tianyan_consult_concluded", { agreements: consult.agreements, disagreements: consult.disagreements });
    const line = el(doc, "p", "xv1-muted", merge);
    line.setAttribute("data-role", "consult-merge");
    group.append(el(doc, "h5", "xv1-ty-sub", t("v2_tianyan_consult")), branches, line);
    return group;
  }

  /** 节点上的文字。 */
  function nodeLabel(t, node) {
    if (node.kind === "job") return t("tianyan_node_job", { job: node.job });
    if (node.kind === "accepted") return t("tianyan_node_accepted", { job: node.job });
    if (node.kind === "consult") return t("v2_tianyan_node_consult");
    if (node.kind === "merged") return t("v2_tianyan_node_consult_merged");
    return t("tianyan_node_" + node.kind);
  }

  /** 画一个委托的步骤图：节点盒子一行，边列在下面（「A → B」）。 */
  function drawGraph(view, envelopes) {
    const { doc, t } = view;
    const graph = buildGraph(envelopes);
    const box = el(doc, "div", "xv1-ty-graph");
    box.setAttribute("data-graph", "");
    box.append(el(doc, "h4", "xv1-ty-sub", t("tianyan_graph")));
    const labels = new Map();
    const list = el(doc, "ol", "xv1-ty-nodes");
    for (const node of graph.nodes) {
      const label = nodeLabel(t, node);
      labels.set(node.id, label);
      const item = el(doc, "li", "xv1-ty-node", label);
      item.setAttribute("data-node", node.id);
      item.setAttribute("data-kind", node.kind);
      list.append(item);
    }
    const lines = el(doc, "ul", "xv1-ty-edges");
    for (const edge of graph.edges) {
      const item = el(doc, "li", "xv1-ty-edge", (labels.get(edge.from) || edge.from) + " → " + (labels.get(edge.to) || edge.to));
      item.setAttribute("data-from", edge.from);
      item.setAttribute("data-to", edge.to);
      lines.append(item);
    }
    box.append(list, lines);
    for (const consult of graph.consults) box.append(consultGroup(view, consult));
    return box;
  }

  /** 载荷的一个值：字符串原样，其余转成 JSON 文字。 */
  function valueText(value) {
    return typeof value === "string" ? value : JSON.stringify(value);
  }

  /** 事件流里的一条：seq、类型、时间、谁，再列出载荷（只当文字）。 */
  function eventNode(view, envelope) {
    const { doc } = view;
    const item = el(doc, "li", "xv1-ty-event");
    item.setAttribute("data-seq", String(envelope.seq));
    item.setAttribute("data-type", String(envelope.type));
    const head = el(doc, "div", "xv1-ty-head");
    head.append(el(doc, "span", "xv1-ty-seq", "#" + envelope.seq), el(doc, "span", "xv1-ty-type", String(envelope.type)));
    if (envelope.at) {
      const time = el(doc, "time", "xv1-muted", view.formatDateTime ? view.formatDateTime(envelope.at) : String(envelope.at));
      time.setAttribute("datetime", String(envelope.at));
      head.append(time);
    }
    const actor = envelope.actor || {};
    if (actor.kind) head.append(el(doc, "span", "xv1-muted", String(actor.kind) + ":" + String(actor.id)));
    item.append(head);
    const payload = envelope.payload && typeof envelope.payload === "object" ? envelope.payload : {};
    const list = el(doc, "dl", "xv1-ty-payload");
    for (const [key, value] of Object.entries(payload)) list.append(el(doc, "dt", null, key), el(doc, "dd", null, valueText(value)));
    if (list.children.length) item.append(list);
    return item;
  }

  /** 按委托分组：组按首条 seq 排，「其他」放最后。 */
  function groupsOf(envelopes) {
    const groups = new Map();
    for (const envelope of envelopes) {
      const id = typeof envelope.commission_id === "string" && envelope.commission_id ? envelope.commission_id : OTHER;
      if (!groups.has(id)) groups.set(id, []);
      groups.get(id).push(envelope);
    }
    const ids = [...groups.keys()].filter(id => id !== OTHER);
    if (groups.has(OTHER)) ids.push(OTHER);
    return ids.map(id => ({ id, envelopes: groups.get(id) }));
  }

  /** 画分组：每组标题、步骤图（有委托的）与事件流。 */
  function drawGroups(view) {
    const { doc, t } = view;
    if (!view.envelopes.length) { view.groups.replaceChildren(el(doc, "p", "xv1-muted", t("tianyan_empty"))); return; }
    const sections = groupsOf(view.envelopes).map(group => {
      const section = el(doc, "section", "xv1-ty-group");
      section.setAttribute("data-commission", group.id);
      section.append(el(doc, "h3", "xv1-ty-title", group.id === OTHER ? t("tianyan_other") : t("tianyan_commission", { id: group.id })));
      if (group.id !== OTHER) section.append(drawGraph(view, group.envelopes));
      const list = el(doc, "ol", "xv1-ty-events");
      for (const envelope of group.envelopes) list.append(eventNode(view, envelope));
      section.append(list);
      return section;
    });
    view.groups.replaceChildren(...sections);
  }

  /** 时间轴：0 到最新 seq；跟着实时时停在最右。 */
  function drawTimeline(view) {
    const max = view.envelopes.length ? view.envelopes[view.envelopes.length - 1].seq : 0;
    view.range.max = String(max);
    if (view.following) view.position = max;
    view.range.value = String(view.position);
    view.output.textContent = view.following ? view.t("tianyan_live") : view.t("tianyan_at_seq", { seq: view.position });
  }

  /** 重放到某个 seq：只用带 event_ref 的舞台事件（不编造），交给舞台。 */
  function replayTo(view, seq) {
    let state = XV1.stageModel.empty();
    for (const envelope of view.envelopes) {
      if (envelope.seq > seq) break;
      if (envelope.stage && envelope.stage.event_ref) state = XV1.stageModel.reduce(state, envelope.stage);
    }
    view.stage.replay(state);
  }

  /** 拖时间轴：拖到最右回实时，否则回放。 */
  function onScrub(view) {
    const max = Number(view.range.max) || 0;
    const value = Number(view.range.value) || 0;
    view.position = value;
    view.following = value >= max;
    if (view.following) view.stage.live();
    else replayTo(view, value);
    drawTimeline(view);
  }

  /** 下一个微任务里重画（一批帧合成一次）。 */
  function schedule(view) {
    if (view.queued) return;
    view.queued = true;
    root.queueMicrotask(() => {
      view.queued = false;
      if (view.disposed) return;
      drawTimeline(view);
      drawGroups(view);
    });
  }

  /** 搭骨架：标题、时间轴、分组区。 */
  function build(view) {
    const { doc, t } = view;
    const panel = el(doc, "section", "xv1-tianyan");
    panel.setAttribute("aria-label", t("tianyan"));
    const bar = el(doc, "div", "xv1-ty-timeline");
    view.range = el(doc, "input", "xv1-ty-range");
    view.range.type = "range";
    view.range.min = "0";
    view.range.max = "0";
    view.range.step = "1";
    view.range.setAttribute("data-role", "timeline");
    view.range.setAttribute("aria-label", t("tianyan_timeline"));
    view.range.addEventListener("input", () => onScrub(view));
    view.output = el(doc, "output", "xv1-muted");
    bar.append(view.range, view.output);
    view.groups = el(doc, "div", "xv1-ty-groups");
    view.groups.setAttribute("data-role", "tianyan-groups");
    panel.append(el(doc, "h2", "xv1-ty-heading", t("tianyan")), bar, view.groups);
    view.container.replaceChildren(panel);
  }

  /** 打开天眼（见文件头）。 */
  function open(container, opts) {
    const doc = opts.document || root.document;
    const view = {
      container, doc, t: opts.t, stage: opts.stage, formatDateTime: opts.formatDateTime,
      envelopes: [], following: true, position: 0, queued: false, disposed: false,
    };
    build(view);
    drawTimeline(view);
    drawGroups(view);
    const stream = XV1.stream.create({ api: opts.api, afterSeq: 0 });
    const unsubscribe = stream.subscribe("*", envelope => {
      view.envelopes.push(envelope);
      schedule(view);
    });
    return {
      close() {
        view.disposed = true;
        unsubscribe();
        stream.close();
        container.replaceChildren();
      },
    };
  }

  XV1.tianyan = { open, buildGraph };
})(globalThis);
