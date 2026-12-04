// 「更多 · 人与关系」的栏目视图（按需加载，N8 稿第 5.8 节）：语义检索状态行、关系（搜索、以某人为中心、按跳数分组、
// 宽屏时两圈小图）、说法对不上的地方（以哪条为准 / 都对，结果可撤回）。由 more.js 在本栏表单带关系版图的查询时加载。
//
// XV1.moreSections.people = { owns, mount(ctx) -> { node, reload(), dispose() } }：
//   owns 是本视图接管的查询（memory.related、memory.contradictions），more.js 不再另画它们的通用列表；
//   ctx 是卡片上下文（XV1.v2.live.context）加 undo(undoId, statusNode, done)。
// XV1.moreItemViews["memory.contradictions"] = (item, ctx) -> 元素：一处矛盾（同一画法也用在本视图里）。
// 请求：GET /v2/memory/semantic（404 时看 GET /v2/memory/related 响应的 semantic）、GET /v2/memory/related?q=|entity_id=&hops=3&limit=20、
//   GET /v2/memory/contradictions?state=open；POST /v2/commands/memory.unlink {relation_id}（二次确认）、
//   POST /v2/commands/memory.resolve_contradiction {contradiction_id, keep_assertion_id|null}（都带 Idempotency-Key）。
// 实体名、谓词、值都是主人或外来的文字，一律 textContent；小图用 createElementNS 建，不拼标记。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const OWNS = ["memory.related", "memory.contradictions"];
  const QUERY_MAX = 40;
  const HOPS = 3;
  const LIMIT = 20;
  const MAX_DOTS = 20;
  const WIDE = "(min-width: 600px)";
  const SVG = "http://www.w3.org/2000/svg";
  const SIZE = 240;
  const RINGS = [0, 62, 104];
  // 有文案的谓词：任职与常见关系（其余 rel.* 去掉前缀原样显示）
  const RELATIONS = ["works_at", "mentions", "rel.colleague", "rel.team_member", "rel.partner", "rel.client", "rel.family", "rel.friend",
    "rel.reports_to", "rel.competitor", "rel.rival", "rel.litigant", "rel.ex_partner"];
  // 会出矛盾的单值谓词（服务端的 predicate_text 只有中文，这几种在页面上按语言写）
  const SINGLE = ["works_at", "title", "department", "city", "birthday", "gender"];
  const PROVENANCES = ["owner_said", "verified", "pending", "inferred"];
  const SEMANTIC = {
    "vector/near_full": s => ["v2_people_semantic_near_full", { count: s.eligible, max: s.max_rows }],
    "text/unavailable": () => ["v2_people_semantic_unavailable"],
    "text/building": s => ["v2_people_semantic_building", { indexed: s.indexed, eligible: s.eligible }],
    "text/budget": () => ["v2_people_semantic_budget"],
    "text/full": s => ["v2_people_semantic_full", { max: s.max_rows }],
    "text/off": () => ["v2_people_semantic_off"],
  };
  const kit = () => XV1.cards.kit;
  const P = () => XV1.v2.panel;

  /** 建一个元素，可带 data-role。 */
  function el(doc, tag, cls, text, role) {
    const node = kit().el(doc, tag, cls, text);
    if (role) node.setAttribute("data-role", role);
    return node;
  }

  /** 谓词的文字：有文案的按语言写，其余 rel.* 去掉前缀。 */
  function relationText(t, predicate) {
    if (RELATIONS.includes(predicate)) return t("v2_rel_" + predicate.replace(/^rel\./, ""));
    return String(predicate).replace(/^rel\./, "");
  }

  /** 出处徽标（文字，不靠颜色）；外面读来的另加一枚。 */
  function badges(doc, t, provenance, trust) {
    const out = [];
    if (PROVENANCES.includes(provenance)) out.push(el(doc, "span", "xv1-draft-badge", t("v2_prov_" + provenance), "provenance"));
    else root.console.warn("xv1: people view got an unknown provenance: " + provenance);
    if (trust === "external") out.push(el(doc, "span", "xv1-draft-badge", t("v2_prov_external"), "external"));
    return out;
  }

  /** 语义检索状态的一句话；ready 不画（null）。认不得的组合记警告、不画。 */
  function semanticText(t, s) {
    if (!s || (s.mode === "vector" && s.reason === "ready")) return null;
    const make = SEMANTIC[s.mode + "/" + s.reason];
    if (!make) { root.console.warn("xv1: unknown semantic status " + s.mode + "/" + s.reason); return null; }
    const [key, params] = make(s);
    return t(key, params);
  }

  /** 第二版命令：带 Idempotency-Key 的 POST /v2/commands/{name}。 */
  function command(ctx, name, body) {
    return ctx.api.post("/v2/commands/" + encodeURIComponent(name), body, { headers: { "Idempotency-Key": P().newKey() } });
  }

  /** 办一件事并把结果写进 status：办成调 onOk(result)，没办成说理由（role=alert，读屏立刻念）；返回是否办成。 */
  async function act(ctx, status, request, onOk) {
    let result;
    try {
      result = await request();
    } catch (err) {
      if (!(err instanceof XV1.ApiError)) root.console.warn("xv1: people action failed", err);
      status.setAttribute("role", "alert");
      status.textContent = P().failText({ t: ctx.t }, err);
      return false;
    }
    if (!result || !result.ok) {
      status.setAttribute("role", "alert");
      status.textContent = ctx.t("decision_not_done", { reason: String((result && result.reason) || ctx.t("card_failed")) });
      return false;
    }
    status.setAttribute("role", "status");
    onOk(result);
    return true;
  }

  // ---- 矛盾 ----

  /** 一处说法对不上：标题、逐条值（出处、记下时间、以这条为准）、都对；办成后结果可撤回（ctx.undo）。 */
  function contradictionNode(c, ctx) {
    const doc = ctx.document;
    const t = ctx.t;
    const box = el(doc, "div", "xv1-more-contradiction", null, "contradiction");
    box.setAttribute("data-contradiction", String(c.id));
    const predicate = SINGLE.includes(c.predicate) ? t("v2_pred_" + c.predicate) : String(c.predicate_text || c.predicate);
    const rows = Array.isArray(c.assertions) ? c.assertions : [];
    box.appendChild(el(doc, "p", "xv1-more-contradiction-title", t("v2_contradiction_title", { name: String(c.subject_name), predicate, count: rows.length }), "title"));
    const list = el(doc, "ul", "xv1-more-list");
    const status = el(doc, "p", "xv1-more-status", null, "status");
    status.setAttribute("role", "status");
    const actions = el(doc, "div", "xv1-more-actions", null, "actions");
    const buttons = [];
    const resolve = (keep, doneKey) => {
      buttons.forEach(b => { b.disabled = true; });
      actions.replaceChildren();
      status.textContent = t("more_submitting");
      act(ctx, status, () => command(ctx, "memory.resolve_contradiction", { contradiction_id: c.id, keep_assertion_id: keep }), result => {
        status.textContent = t(doneKey);
        if (result.undo && result.undo.undo_id && ctx.undo) actions.appendChild(undoButton(ctx, result.undo.undo_id, status));
      }).then(ok => { if (!ok) buttons.forEach(b => { b.disabled = false; }); }).catch(err => root.console.error(err));
    };
    for (const row of rows) {
      const li = el(doc, "li", "xv1-more-item", null, "assertion");
      li.setAttribute("data-assertion", String(row.id));
      const value = el(doc, "span", "xv1-more-contradiction-value", String(row.value), "value");
      const when = row.recorded_at ? el(doc, "span", "xv1-muted", t("v2_contradiction_recorded", { time: ctx.formatDateTime(row.recorded_at) }), "recorded") : null;
      const keep = kit().button(doc, t("v2_contradiction_keep"), "xv1-button--quiet");
      keep.setAttribute("data-action", "keep");
      keep.setAttribute("aria-label", t("v2_contradiction_keep_named", { value: String(row.value) }));
      keep.addEventListener("click", () => resolve(row.id, "v2_contradiction_kept"));
      buttons.push(keep);
      li.append(value, " ", ...badges(doc, t, row.provenance, null), " ", ...(when ? [when, " "] : []), keep);
      list.appendChild(li);
    }
    const both = kit().button(doc, t("v2_contradiction_both"), "xv1-button--quiet");
    both.setAttribute("data-action", "both");
    both.addEventListener("click", () => resolve(null, "v2_contradiction_both_done"));
    buttons.push(both);
    if (c.label && c.label.trust === "external") box.appendChild(el(doc, "span", "xv1-draft-badge", t("v2_prov_external"), "external"));
    box.append(list, both, status, actions);
    return box;
  }

  /** 「撤回」按钮：走第一版的撤回流程（more.js 交来的 ctx.undo）。 */
  function undoButton(ctx, undoId, status) {
    const undo = kit().button(ctx.document, ctx.t("more_undo"), "xv1-button--quiet");
    undo.setAttribute("data-role", "undo");
    undo.addEventListener("click", () => {
      undo.disabled = true;
      ctx.undo(undoId, status, ok => { if (ok) undo.remove(); else undo.disabled = false; });
    });
    return undo;
  }

  // ---- 关系 ----

  /** 一个名字按钮：点了以它为中心。 */
  function nameButton(v, id, name) {
    const b = kit().button(v.doc, String(name), "xv1-button--quiet xv1-people-name");
    b.setAttribute("data-action", "center");
    b.setAttribute("data-entity", String(id));
    b.setAttribute("aria-label", v.t("v2_people_name_named", { name: String(name) }));
    b.addEventListener("click", () => v.center(id));
    return b;
  }

  /** 一条关系：「陈总 —在…工作→ 某某资本」、出处徽标、一跳的「断开」（卡内二次确认）。 */
  function relationNode(v, r) {
    const doc = v.doc;
    const li = el(doc, "li", "xv1-more-item xv1-people-relation", null, "relation");
    const pred = relationText(v.t, r.predicate);
    li.append(nameButton(v, r.subject_id, r.subject_name), el(doc, "span", "xv1-people-pred", " —" + pred + "→ ", "predicate"),
      nameButton(v, r.object_id, r.object_name), " ", ...badges(doc, v.t, r.provenance, r.label && r.label.trust));
    if (r.hops === 1 && r.relation_id) {
      const slot = el(doc, "div", null, null, "confirm-slot");
      const status = el(doc, "span", "xv1-more-status", null, "status");
      status.setAttribute("role", "status");
      const unlink = kit().button(doc, v.t("v2_people_unlink"), "xv1-button--quiet");
      unlink.setAttribute("data-action", "unlink");
      unlink.setAttribute("data-target", String(r.relation_id));
      unlink.setAttribute("aria-label", v.t("v2_people_unlink_named", { text: String(r.subject_name) + " —" + pred + "→ " + String(r.object_name) }));
      const p = { doc, t: v.t, box: li, confirm: slot };
      unlink.addEventListener("click", () => P().confirm(p, unlink, "v2_people_confirm_unlink", () => {
        unlink.disabled = true;
        act(v.ctx, status, () => command(v.ctx, "memory.unlink", { relation_id: r.relation_id }), () => {
          status.textContent = v.t("v2_people_unlinked");
          v.reload();
        }).then(ok => { if (!ok) unlink.disabled = false; }).catch(err => root.console.error(err));
      }));
      li.append(" ", unlink, status, slot);
    }
    return li;
  }

  /** 宽屏的两圈小图：中心人物在圆心，一跳在内圈、更远的在外圈，至多 MAX_DOTS 个点；点点等于点名字。 */
  function mapNode(v, center, relations) {
    const doc = v.doc;
    const svg = doc.createElementNS(SVG, "svg");
    const dots = [];
    for (const r of relations) if (r.subject_id === center.id && !dots.some(d => d.id === r.object_id)) dots.push({ id: r.object_id, name: r.object_name, ring: r.hops === 1 ? 1 : 2 });
    const shown = dots.slice(0, MAX_DOTS);
    svg.setAttribute("viewBox", "0 0 " + SIZE + " " + SIZE);
    svg.setAttribute("class", "xv1-people-map");
    svg.setAttribute("role", "img");
    svg.setAttribute("data-role", "map");
    svg.setAttribute("aria-label", v.t("v2_people_map_label", { name: String(center.name), count: shown.length }));
    const mid = SIZE / 2;
    for (const radius of RINGS.slice(1)) {
      const ring = doc.createElementNS(SVG, "circle");
      for (const [k, val] of [["cx", mid], ["cy", mid], ["r", radius], ["class", "xv1-people-ring"]]) ring.setAttribute(k, String(val));
      svg.appendChild(ring);
    }
    svg.appendChild(dot(doc, mid, mid, 10, center.name, "xv1-people-dot xv1-people-dot--center"));
    for (const ring of [1, 2]) {
      const onRing = shown.filter(d => d.ring === ring);
      onRing.forEach((d, i) => {
        const angle = (2 * Math.PI * i) / onRing.length - Math.PI / 2;
        const node = dot(doc, mid + RINGS[ring] * Math.cos(angle), mid + RINGS[ring] * Math.sin(angle), 7, d.name, "xv1-people-dot");
        node.setAttribute("data-entity", String(d.id));
        node.addEventListener("click", () => v.center(d.id));
        svg.appendChild(node);
      });
    }
    return svg;
  }

  /** 图上的一个点：圆加 <title> 写名字。 */
  function dot(doc, x, y, r, name, cls) {
    const g = doc.createElementNS(SVG, "g");
    g.setAttribute("class", cls);
    g.setAttribute("data-role", "dot");
    const circle = doc.createElementNS(SVG, "circle");
    for (const [k, val] of [["cx", x.toFixed(1)], ["cy", y.toFixed(1)], ["r", r]]) circle.setAttribute(k, String(val));
    const title = doc.createElementNS(SVG, "title");
    title.textContent = String(name);
    g.append(circle, title);
    return g;
  }

  /** 画关系结果：中心、（宽屏）小图、按跳数分组的列表。 */
  function drawRelations(v, params, body) {
    const doc = v.doc;
    const relations = Array.isArray(body && body.relations) ? body.relations : [];
    if (relations.length === 0) { v.results.replaceChildren(el(doc, "p", "xv1-muted", v.t("v2_people_none"), "relations-empty")); return; }
    const first = relations[0];
    const center = params.entity_id ? { id: params.entity_id, name: (relations.find(r => r.subject_id === params.entity_id) || first).subject_name } : { id: first.subject_id, name: first.subject_name };
    const parts = [el(doc, "p", "xv1-muted", v.t("v2_people_center", { name: String(center.name) }), "center")];
    const media = typeof root.matchMedia === "function" ? root.matchMedia(WIDE) : null;
    if (media && media.matches) parts.push(mapNode(v, center, relations));
    for (const hops of [1, 2, 3]) {
      const group = relations.filter(r => r.hops === hops);
      if (group.length === 0) continue;
      const section = el(doc, "section", "xv1-people-group", null, "group");
      section.setAttribute("data-hops", String(hops));
      const ul = el(doc, "ul", "xv1-more-list");
      group.forEach(r => ul.appendChild(relationNode(v, r)));
      section.append(el(doc, "h4", null, v.t("v2_people_hops_" + hops)), ul);
      parts.push(section);
    }
    v.results.replaceChildren(...parts);
  }

  /** 取一次关系（q 或 entity_id）；顺带把响应里的 semantic 用作语义状态的退路。 */
  async function loadRelations(v, params) {
    v.params = params;
    const seq = ++v.seq;
    v.results.replaceChildren(el(v.doc, "p", "xv1-muted", v.t("loading")));
    let body;
    try {
      body = await v.ctx.api.get("/v2/memory/related", { ...params, hops: HOPS, limit: LIMIT });
    } catch (err) {
      if (v.disposed || seq !== v.seq) return;
      root.console.warn("xv1: people view could not load relations", err);
      v.results.replaceChildren(el(v.doc, "p", "xv1-error", v.t("v2_people_failed"), "relations-failed"));
      return;
    }
    if (v.disposed || seq !== v.seq) return;
    if (v.semanticGone) v.semantic.textContent = body && body.semantic === "text" ? v.t("v2_people_semantic_text") : "";
    drawRelations(v, params, body);
  }

  /** 语义检索状态行：GET /v2/memory/semantic；404（没批）时等关系响应里的 semantic。 */
  async function loadSemantic(v) {
    let status;
    try {
      status = await v.ctx.api.get("/v2/memory/semantic");
    } catch (err) {
      if (v.disposed) return;
      if (err instanceof XV1.ApiError && err.status === 404) { v.semanticGone = true; return; }
      root.console.warn("xv1: people view could not load the semantic status", err);
      return;
    }
    if (v.disposed) return;
    v.semantic.textContent = semanticText(v.t, status) || "";
  }

  /** 矛盾一块：GET /v2/memory/contradictions?state=open。 */
  async function loadContradictions(v) {
    const seq = ++v.cseq;
    let body;
    try {
      body = await v.ctx.api.get("/v2/memory/contradictions", { state: "open" });
    } catch (err) {
      if (v.disposed || seq !== v.cseq) return;
      root.console.warn("xv1: people view could not load contradictions", err);
      v.conflicts.replaceChildren(el(v.doc, "p", "xv1-error", v.t("v2_people_contradictions_failed")));
      return;
    }
    if (v.disposed || seq !== v.cseq) return;
    const items = Array.isArray(body && body.contradictions) ? body.contradictions : [];
    if (items.length === 0) { v.conflicts.replaceChildren(el(v.doc, "p", "xv1-muted", v.t("v2_people_contradictions_none"))); return; }
    const ul = el(v.doc, "ul", "xv1-more-list");
    for (const c of items) {
      const li = el(v.doc, "li", "xv1-more-item");
      li.appendChild(contradictionNode(c, v.ctx));
      ul.appendChild(li);
    }
    v.conflicts.replaceChildren(ul);
  }

  /** 搜索框（≤ 40 字）：提交时按名字找。 */
  function searchForm(v) {
    const doc = v.doc;
    const form = el(doc, "form", "xv1-people-search", null, "search");
    const input = doc.createElement("input");
    input.type = "search";
    input.name = "q";
    input.maxLength = QUERY_MAX;
    input.setAttribute("maxlength", String(QUERY_MAX));
    input.setAttribute("aria-label", v.t("v2_people_search_label"));
    input.placeholder = v.t("v2_people_search_label");
    const go = el(doc, "button", "xv1-button", v.t("v2_people_search"));
    go.setAttribute("type", "submit");
    form.append(input, go);
    form.addEventListener("submit", event => {
      event.preventDefault();
      const q = [...String(input.value || "").trim()].slice(0, QUERY_MAX).join("");
      if (q) loadRelations(v, { q }).catch(err => root.console.error(err));
    });
    return form;
  }

  /** 挂载本栏视图（见文件头）。 */
  function mount(ctx) {
    const doc = ctx.document;
    const t = ctx.t;
    const node = el(doc, "div", "xv1-more-people", null, "people");
    const v = { ctx, doc, t, node, seq: 0, cseq: 0, params: null, disposed: false, semanticGone: false };
    v.semantic = el(doc, "p", "xv1-muted", null, "semantic");
    v.semantic.setAttribute("role", "status");
    v.results = el(doc, "div", "xv1-people-results", null, "relations");
    v.results.appendChild(el(doc, "p", "xv1-muted", t("v2_people_search_hint")));
    v.conflicts = el(doc, "div", "xv1-people-conflicts", null, "contradictions");
    v.center = id => { loadRelations(v, { entity_id: id }).catch(err => root.console.error(err)); };
    v.reload = () => {
      if (v.params) loadRelations(v, v.params).catch(err => root.console.error(err));
      loadContradictions(v).catch(err => root.console.error(err));
    };
    const rel = el(doc, "section", "xv1-more-listbox");
    rel.append(el(doc, "h3", null, t("v2_people_relations")), searchForm(v), v.results);
    const con = el(doc, "section", "xv1-more-listbox");
    con.append(el(doc, "h3", null, t("v2_people_contradictions")), v.conflicts);
    node.append(v.semantic, rel, con);
    loadSemantic(v).catch(err => root.console.error(err));
    loadContradictions(v).catch(err => root.console.error(err));
    return { node, reload: v.reload, dispose() { v.disposed = true; } };
  }

  XV1.moreSections = XV1.moreSections || {};
  XV1.moreSections.people = { owns: OWNS, mount };
  XV1.moreItemViews = XV1.moreItemViews || {};
  XV1.moreItemViews["memory.contradictions"] = contradictionNode;
  XV1.morePeople = { semanticText, relationText };
})(globalThis);
