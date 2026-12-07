// 「更多」（按需加载）：GET /v2/forms 的表单按 section 分进十栏，每栏先出列表（list_query 的查询结果）再出表单；
// 提交走 POST /v2/commands/{命令}（带 Idempotency-Key），结果可撤回、可停在门前、可没办成；留痕栏另翻 /v2/records。
// 红线 8：这里是不靠模型的手动兜底，页面不认识任何具体命令——命令名、查询名、栏目都来自服务端的表单。
// 第二版（N8 稿第 5.7 节）：XV1.moreItemViews[查询名] = (item, ctx) => 元素 —— 有登记视图的列表用它画每一项，没有的照旧画键值；
//   ctx 是卡片上下文（XV1.v2.live.context）另加 undo(undoId, statusNode, done)（第一版的撤回流程）。本文件登记
//   grants.list（授权面板）、outbound.drafts（拟稿面板）、inquiry.list（查证面板），memory.contradictions 由 more/people.js 登记。
// 栏目视图：本栏表单的 list_query 在 SECTION_SCRIPTS 里时先按需加载那个脚本；它登记 XV1.moreSections[栏] =
//   { owns: [查询名], mount(ctx) -> { node, reload(), dispose() } }，node 挂在列表与表单之上，owns 里的查询不再另画通用列表。
//   第二版关着（表单里没有这些查询）时不加载、不多发请求，十栏与改动前逐字相同。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.pages = XV1.pages || {};
  // 十栏的顺序；服务端给了别的栏目时排在后面，照样出现（不丢命令）
  const SECTIONS = ["files", "matters", "todos", "calendar", "reminders", "people", "connections", "grants", "records", "settings"];
  const RECORDS_SECTION = "records";
  const GRANTS_SECTION = "grants";
  const CONNECTIONS_SECTION = "connections";
  const RECORDS_PAGE = 50;
  // 列表查询 → 要先加载的栏目视图脚本（「人与关系」的关系与矛盾，N8 稿第 5.8 节）
  const SECTION_SCRIPTS = { "memory.related": "more/people.js", "memory.contradictions": "more/people.js" };
  const itemViews = XV1.moreItemViews = XV1.moreItemViews || {};
  XV1.moreSections = XV1.moreSections || {};
  XV1.moreV3Sections = XV1.moreV3Sections || {};

  /** 登记第二版的一种面板为列表项视图（模块没加载时不登记，照旧画键值）。 */
  function registerPanel(query, make) {
    if (!itemViews[query]) itemViews[query] = (item, ctx) => make()(item, ctx);
  }
  registerPanel("grants.list", () => XV1.v2.grants.panel);
  registerPanel("outbound.drafts", () => XV1.v2.outbound.panel);
  registerPanel("inquiry.list", () => XV1.v2.findings.inquiryPanel);

  /** 建一个元素，可带类名与文字。 */
  function el(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 一个按钮（type=button，不提交表单）。 */
  function button(doc, cls, text, role) {
    const node = el(doc, "button", cls, text);
    node.setAttribute("type", "button");
    if (role) node.setAttribute("data-role", role);
    return node;
  }

  /** 新的 Idempotency-Key：有 randomUUID 用它，没有（非安全上下文）用随机字节拼。 */
  function newKey() {
    const c = root.crypto;
    if (c && typeof c.randomUUID === "function") return c.randomUUID();
    const bytes = c.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
  }

  /** 栏名：十栏走文案，别的栏目原样显示服务端给的名字。 */
  function sectionTitle(t, section) {
    return SECTIONS.includes(section) ? t("more_section_" + section) : section;
  }

  /** 全部栏目：十栏在前，服务端多给的按出现顺序排在后面。 */
  function sectionsOf(forms) {
    const extra = [];
    for (const form of forms) if (!SECTIONS.includes(form.section) && !extra.includes(form.section)) extra.push(form.section);
    return SECTIONS.concat(extra);
  }

  /** 列表项里一个值的文字：空给破折号，对象与数组转 JSON；一律只当文字。 */
  function valueText(value) {
    if (value === null || value === undefined) return "—";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  /** 查询结果里的列表：结果本身是数组就用它，否则取对象里第一个数组字段；没有给 null。 */
  function firstArray(data) {
    if (Array.isArray(data)) return data;
    if (!data || typeof data !== "object") return null;
    for (const value of Object.values(data)) if (Array.isArray(value)) return value;
    return null;
  }

  /** 画一项：键值对（键名优先用本栏表单里同名字段的文案）；secret 字段同名的键不显示值。 */
  function itemNode(state, item, labels) {
    const doc = state.doc;
    const li = el(doc, "li", "xv1-more-item");
    li.setAttribute("data-item", "");
    const dl = el(doc, "dl", "xv1-more-kv");
    const entries = item && typeof item === "object" && !Array.isArray(item) ? Object.entries(item) : [["", item]];
    for (const [key, value] of entries) {
      const shown = state.secrets.has(key) ? state.t("more_hidden") : valueText(value);
      dl.append(el(doc, "dt", null, labels.get(key) || key), el(doc, "dd", null, shown));
    }
    li.appendChild(dl);
    return li;
  }

  /** 卡片上下文（第一次用时建）：列表项视图与栏目视图共用，带第一版的撤回流程。 */
  function cardContext(state) {
    if (!state.ctx) {
      state.ctx = XV1.v2.live.context(state.deps, { undo: (undoId, statusNode, done) => report(runUndo(state, undoId, statusNode, done)) });
    }
    return state.ctx;
  }

  /** 用登记的视图画一项：视图元素包在列表项里，记下来以便重取或离开时撤下它的现取与订阅。 */
  function viewItemNode(state, box, view, item) {
    const li = el(state.doc, "li", "xv1-more-item xv1-more-item--view");
    li.setAttribute("data-item", "");
    const node = view(item, cardContext(state));
    box.xv1Views.push(node);
    li.appendChild(node);
    return li;
  }

  /** 撤下 box 里上一次画的视图。 */
  function disposeViews(box) {
    for (const node of (box.xv1Views || []).splice(0)) if (typeof node.xv1Dispose === "function") node.xv1Dispose();
  }

  /** 取一条列表查询并画进 box；失败时说明，不影响本栏表单。同一块两次取交错时只画最后发起的那次。 */
  async function loadList(state, box, query, labels) {
    const seq = box.xv1Seq = (box.xv1Seq || 0) + 1;
    disposeViews(box);
    box.replaceChildren(el(state.doc, "p", "xv1-muted", state.t("loading")));
    let items;
    try {
      const res = await state.api.get("/v2/queries/" + encodeURIComponent(query));
      items = firstArray(res && res.data);
    } catch (err) {
      if (!state.alive || box.xv1Seq !== seq) return;
      root.console.warn(err);
      box.replaceChildren(el(state.doc, "p", "xv1-error", state.t("more_list_failed")));
      return;
    }
    if (!state.alive || box.xv1Seq !== seq) return;
    const view = Object.prototype.hasOwnProperty.call(itemViews, query) ? itemViews[query] : null;
    if (!items || items.length === 0) {
      // 长期授权一栏有了表单之后，列表空着仍说「还没有长期授权」
      if (view && state.requested === GRANTS_SECTION) box.replaceChildren(el(state.doc, "p", "xv1-empty", state.t("more_grants_empty")));
      else box.replaceChildren(el(state.doc, "p", "xv1-muted", state.t("more_list_empty")));
      return;
    }
    const ul = el(state.doc, "ul", "xv1-more-list");
    box.xv1Views = [];
    items.forEach(item => ul.appendChild(view ? viewItemNode(state, box, view, item) : itemNode(state, item, labels)));
    box.replaceChildren(ul);
  }

  /** 重取本栏全部列表（提交或撤回办成后调用）。 */
  function reloadLists(state) {
    for (const list of state.lists) report(loadList(state, list.box, list.query, list.labels));
    if (state.records) report(state.records.reload());
    if (state.sectionView) state.sectionView.reload();
    if (state.v3SectionView && typeof state.v3SectionView.reload === "function") state.v3SectionView.reload();
  }

  /** 后台跑的 Promise：拒绝时记控制台，不让它变成没人接的拒绝。 */
  function report(promise) {
    Promise.resolve(promise).catch(err => root.console.error(err));
  }

  /**
   * 撤回：POST /v2/undo/{id}。办成说「已撤回」并重取列表；404 / 409 说明找不到或过期；没办成显示原因。
   * done(ok) 在有结论后调用（给调用方收起按钮）。
   */
  async function runUndo(state, undoId, statusNode, done) {
    statusNode.textContent = state.t("more_undoing");
    let message;
    let ok = false;
    try {
      const res = await state.api.post("/v2/undo/" + encodeURIComponent(undoId), {});
      ok = Boolean(res && res.ok);
      message = ok ? state.t("more_undone") : String((res && res.reason) || state.t("more_failed"));
    } catch (err) {
      message = undoError(state, err);
    }
    if (!state.alive) return;
    statusNode.textContent = message;
    if (done) done(ok);
    if (ok) reloadLists(state);
  }

  /** 撤回失败的说明。 */
  function undoError(state, err) {
    if (err instanceof XV1.ApiError && err.code === "undo_not_found") return state.t("more_undo_not_found");
    if (err instanceof XV1.ApiError && err.code === "undo_expired") return state.t("more_undo_expired");
    if (err instanceof XV1.ApiError) return err.message;
    return state.t("more_network_failed");
  }

  /** 把 CommandResult 画进卡片的结果区：办成（可撤回）、停在门前、没办成。 */
  function showResult(state, card, result) {
    const { status, actions } = card;
    actions.replaceChildren();
    if (result && result.decision_id && !result.ok) { status.textContent = state.t("more_waiting_decision"); return; }
    if (!result || !result.ok) { status.textContent = String((result && result.reason) || state.t("more_failed")); return; }
    status.textContent = state.t("more_done");
    if (!result.undo || !result.undo.undo_id) return;
    const undo = button(state.doc, "xv1-button xv1-button--quiet", state.t("more_undo"), "undo");
    undo.addEventListener("click", () => {
      undo.disabled = true;
      report(runUndo(state, result.undo.undo_id, status, ok => { if (ok) undo.remove(); else undo.disabled = false; }));
    });
    actions.appendChild(undo);
  }

  /**
   * 提交一张卡片。Idempotency-Key：同一次提交在没拿到结论（断网、5xx）前重试沿用同一个，拿到结论后丢掉；
   * 密钥读出后立即清空输入框，入参只在这次调用里，不进任何模块状态。
   */
  async function submitCard(state, card) {
    if (card.busy) return;
    const got = card.view.read();
    if (!got.ok) { card.status.textContent = state.t("more_fix_fields"); return; }
    card.view.clearSecrets();
    if (!card.key) card.key = newKey();
    card.busy = true;
    card.submit.disabled = true;
    card.status.textContent = state.t("more_submitting");
    card.actions.replaceChildren();
    const path = "/v2/commands/" + encodeURIComponent(card.form.command);
    const headers = { "Idempotency-Key": card.key };
    let result = null;
    let failure = null;
    try {
      result = got.multipart ? await state.api.form(path, got.body, { headers }) : await state.api.post(path, got.body, { headers });
    } catch (err) {
      failure = err;
    }
    card.busy = false;
    card.submit.disabled = false;
    if (!state.alive) return;
    if (failure) { submitFailed(state, card, failure); return; }
    card.key = null;
    showResult(state, card, result);
    if (result && result.ok) { card.view.reset(); reloadLists(state); }
  }

  /** 提交没拿到 CommandResult：断网或 5xx 留着键给重试；其余错误（4xx）是结论，丢掉键。 */
  function submitFailed(state, card, err) {
    const definite = err instanceof XV1.ApiError && err.status < 500;
    if (definite) card.key = null;
    else root.console.warn(err);
    card.status.textContent = err instanceof XV1.ApiError && definite ? err.message : state.t("more_network_failed");
  }

  /** 一张命令卡片：标题、表单、提交按钮、结果区。 */
  function cardNode(state, form, index) {
    const doc = state.doc;
    const node = el(doc, "section", "xv1-card xv1-more-card");
    node.setAttribute("data-command", form.command);
    const view = XV1.forms.render(doc, form, state.t, index);
    const submit = el(doc, "button", "xv1-button xv1-button--primary", state.t("more_submit"));
    submit.setAttribute("type", "submit");
    const foot = el(doc, "div", "xv1-more-foot");
    const status = el(doc, "p", "xv1-more-status");
    status.setAttribute("data-role", "status");
    status.setAttribute("aria-live", "polite");
    const actions = el(doc, "div", "xv1-more-actions");
    foot.append(submit, status, actions);
    view.node.appendChild(foot);
    node.append(el(doc, "h3", null, form.title), view.node);
    const card = { form, view, submit, status, actions, key: null, busy: false };
    view.node.addEventListener("submit", event => {
      event.preventDefault();
      report(submitCard(state, card));
    });
    return node;
  }

  /** 留痕一条：时间、谁、动作、摘要（只当文字）；有 undo_id 的可撤回。 */
  function recordNode(state, record) {
    const doc = state.doc;
    const li = el(doc, "li", "xv1-more-item xv1-more-record");
    li.setAttribute("data-record", String(record.id));
    const at = el(doc, "time", "xv1-muted", record.at ? state.formatDateTime(record.at) : "");
    if (record.at) at.setAttribute("datetime", record.at);
    const actor = record.actor ? valueText(record.actor.kind) : "";
    li.append(at, el(doc, "span", "xv1-more-record-actor", actor), el(doc, "span", "xv1-more-record-summary", valueText(record.summary)),
      el(doc, "code", "xv1-more-record-action", valueText(record.action)));
    if (record.undo_id) {
      const status = el(doc, "span", "xv1-more-status");
      const undo = button(doc, "xv1-button xv1-button--quiet", state.t("more_undo"), "undo");
      undo.addEventListener("click", () => {
        undo.disabled = true;
        report(runUndo(state, record.undo_id, status, ok => { if (ok) undo.remove(); else undo.disabled = false; }));
      });
      li.append(undo, status);
    }
    return li;
  }

  /** 留痕栏的翻页列表：GET /v2/records?limit=&after=，「更早的」按 next_after 往下翻。 */
  function recordsBox(state) {
    const doc = state.doc;
    const box = el(doc, "div", "xv1-more-records");
    box.setAttribute("data-role", "records");
    const ul = el(doc, "ul", "xv1-more-list");
    const note = el(doc, "p", "xv1-muted");
    const older = button(doc, "xv1-button", state.t("more_records_older"), "older");
    older.hidden = true;
    box.append(el(doc, "h3", null, state.t("more_records_title")), ul, note, older);
    let next = null;
    async function page(after) {
      older.disabled = true;
      note.textContent = state.t("loading");
      let res;
      try {
        res = await state.api.get("/v2/records", { limit: RECORDS_PAGE, after: after || null });
      } catch (err) {
        if (!state.alive) return;
        root.console.warn(err);
        note.textContent = state.t("more_list_failed");
        older.disabled = false;
        return;
      }
      if (!state.alive) return;
      const rows = (res && res.records) || [];
      rows.forEach(r => ul.appendChild(recordNode(state, r)));
      next = res && res.next_after ? res.next_after : null;
      note.textContent = ul.children.length === 0 ? state.t("more_list_empty") : "";
      older.hidden = !next;
      older.disabled = false;
    }
    older.addEventListener("click", () => { if (next) report(page(next)); });
    return { box, load: () => page(null), reload: () => { ul.replaceChildren(); return page(null); } };
  }

  /** 本栏的列表：每个不同的 list_query 一块（键名文案取本栏表单的字段）。 */
  function drawLists(state, forms, host, owned) {
    const labels = new Map();
    for (const form of forms) for (const f of form.fields || []) if (!labels.has(f.name)) labels.set(f.name, f.label);
    const queries = [];
    for (const form of forms) if (form.list_query && !queries.includes(form.list_query) && !owned.includes(form.list_query)) queries.push(form.list_query);
    for (const query of queries) {
      const box = el(state.doc, "div", "xv1-more-listbox");
      box.setAttribute("data-list", query);
      host.appendChild(box);
      state.lists.push({ box, query, labels });
      report(loadList(state, box, query, labels));
    }
  }

  /** 画一栏：标题、列表、（留痕栏的翻页留痕）、表单卡片；没有表单时说明。 */
  function drawSection(state, section) {
    const doc = state.doc;
    const forms = state.forms.filter(f => f.section === section);
    const body = el(doc, "div", "xv1-more-section");
    body.setAttribute("data-section-body", section);
    body.appendChild(el(doc, "h2", null, sectionTitle(state.t, section)));
    const owned = mountSectionView(state, section, forms, body);
    const hasV3 = mountV3SectionView(state, section, body);
    drawLists(state, forms, body, owned);
    if (section === RECORDS_SECTION) {
      state.records = recordsBox(state);
      body.appendChild(state.records.box);
      report(state.records.load());
    }
    if (forms.length === 0 && section !== RECORDS_SECTION && !hasV3) {
      body.appendChild(el(doc, "p", "xv1-empty", state.t(section === GRANTS_SECTION ? "more_grants_empty" : "more_section_empty")));
    }
    const cards = el(doc, "div", "xv1-more-cards");
    forms.forEach((form, i) => cards.appendChild(cardNode(state, form, i)));
    body.appendChild(cards);
    return body;
  }

  /** 本栏表单要的栏目视图脚本（去重）；第一版的表单一个也没有。 */
  function sectionScripts(forms) {
    const out = [];
    for (const form of forms) {
      const script = form.list_query && SECTION_SCRIPTS[form.list_query];
      if (script && !out.includes(script)) out.push(script);
    }
    return out;
  }

  /** 本栏的栏目视图（脚本已加载、登记了这一栏时）挂在列表之上；返回它接管的查询名。 */
  function mountSectionView(state, section, forms, body) {
    const spec = sectionScripts(forms).length && XV1.moreSections[section];
    if (!spec) return [];
    state.sectionView = spec.mount(cardContext(state));
    body.appendChild(state.sectionView.node);
    return spec.owns || [];
  }

  /** 栏目导航：站内链接，当前栏标 aria-current。 */
  function drawNav(state, sections, active) {
    const nav = el(state.doc, "nav", "xv1-more-nav");
    nav.setAttribute("data-role", "sections");
    nav.setAttribute("aria-label", state.t("more_title"));
    for (const section of sections) {
      const a = el(state.doc, "a", null, sectionTitle(state.t, section));
      a.setAttribute("href", "/more/" + encodeURIComponent(section));
      a.setAttribute("data-xv1-link", "");
      a.setAttribute("data-section", section);
      if (section === active) a.setAttribute("aria-current", "page");
      nav.appendChild(a);
    }
    return nav;
  }

  /** 取表单与表单脚本，画导航与当前栏。 */
  async function load(state, host) {
    let res;
    try {
      [, res] = await Promise.all([state.loader.load("forms.js"), state.api.get("/v2/forms", { locale: state.locale })]);
    } catch (err) {
      if (!state.alive) return;
      root.console.error(err);
      host.replaceChildren(el(state.doc, "p", "xv1-error", state.t("more_forms_failed")));
      return;
    }
    if (!state.alive) return;
    state.forms = (res && res.forms) || [];
    await loadSectionScripts(state);
    if (!state.alive) return;
    for (const form of state.forms) XV1.forms.secretNames(form).forEach(name => state.secrets.add(name));
    const sections = sectionsOf(state.forms);
    const active = state.requested || SECTIONS[0];
    if (!sections.includes(active)) {
      host.replaceChildren(drawNav(state, sections, null), el(state.doc, "p", "xv1-empty", state.t("page_not_found")));
      return;
    }
    host.replaceChildren(drawNav(state, sections, active), drawSection(state, active));
  }

  /** 第三版按需栏目脚本：仅在服务端启用第三版（me.kind 存在）时按栏目加载。 */
  function v3SectionScripts(state, section) {
    const me = state.deps && state.deps.me;
    if (!me || typeof me.kind !== "string") return [];
    if (section === CONNECTIONS_SECTION) return ["more/market.js"];
    if (me.kind === "organization" && (section === "people" || section === "matters")) return ["more/organization.js"];
    return [];
  }

  /** 本栏的第三版栏目视图（市场/插件、组织席位/目标）；挂在通用列表之上。 */
  function mountV3SectionView(state, section, body) {
    if (!v3SectionScripts(state, section).length) return false;
    const spec = XV1.moreV3Sections && XV1.moreV3Sections[section];
    if (!spec || typeof spec.mount !== "function") return false;
    state.v3SectionView = spec.mount(cardContext(state), state.deps);
    if (state.v3SectionView && state.v3SectionView.node) body.appendChild(state.v3SectionView.node);
    return Boolean(state.v3SectionView);
  }

  /** 先加载当前栏要的栏目视图脚本；加载失败记错误，这一栏照旧只画通用列表与表单。 */
  async function loadSectionScripts(state) {
    const active = state.requested || SECTIONS[0];
    const forms = state.forms.filter(f => f.section === active);
    const scripts = [...new Set([...sectionScripts(forms), ...v3SectionScripts(state, active)])];
    try {
      await Promise.all(scripts.map(name => state.loader.load(name)));
    } catch (err) {
      root.console.error(err);
    }
  }

  /**
   * 连接授权回来落在 /more/connections?status=…（服务端的缺省回跳地址）：原样带着查询串转到 /me/connections，
   * 由那一页说明结果、问以哪家为准；不留历史。是这种回跳时返回 true。
   */
  function forwardCallback(deps) {
    const route = deps.route;
    if (!route || route.rest[0] !== CONNECTIONS_SECTION || !route.query || !route.query.status) return false;
    const search = new URLSearchParams(route.query).toString();
    report(deps.navigate("/me/connections?" + search, { replace: true }));
    return true;
  }

  /** 挂载「更多」：/more 是第一栏，/more/<栏> 是那一栏。 */
  function mount(root_, deps) {
    if (forwardCallback(deps)) return null;
    const doc = root_.ownerDocument;
    const state = {
      doc, deps, t: deps.t, api: deps.api, loader: deps.loader, locale: deps.locale, formatDateTime: deps.formatDateTime,
      requested: deps.route && deps.route.rest && deps.route.rest[0] ? deps.route.rest[0] : null,
      alive: true, forms: [], lists: [], records: null, secrets: new Set(), ctx: null, sectionView: null, v3SectionView: null,
    };
    const host = el(doc, "div", "xv1-more");
    host.appendChild(el(doc, "p", "xv1-muted", deps.t("loading")));
    root_.replaceChildren(el(doc, "h1", null, deps.t("more_title")), host);
    report(load(state, host));
    return {
      unmount() {
        state.alive = false;
        for (const list of state.lists) disposeViews(list.box);
        if (state.sectionView) state.sectionView.dispose();
        if (state.v3SectionView && typeof state.v3SectionView.dispose === "function") state.v3SectionView.dispose();
      },
    };
  }

  XV1.pages.more = { mount };
})(globalThis);
