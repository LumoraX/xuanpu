// 概览：GET /v2/overview 的四块「今天 · 等我 · 在办 · 通知」。只画接口给的项，标题只当文字。
//
// - 流里来任何事件就重取，节流 1 秒：窗口外的事件立刻取，窗口内的合成窗口结束时的一次（最后一条之后一定再取一次）。
// - 「等我」里的拍板项（kind="decision"，或 ref 形如 decision:<id>）有「同意」「不同意」→ POST /v2/decisions/{id} {approved}。
// - 通知只在「通知」这一块：kind 里带 interrupt 或 urgency="interrupt" 的置顶高亮，数量写进顶栏徽标；不弹窗、不另做通知中心。
// - unavailable 里的块说「暂时取不到」，不说「没有」；整份取不到时说明并给「重试」，不画空列表。
// - 回来时：localStorage 记的上次离开时间（一个时间点，不是秘密）之后新增的「等我」与通知排在最前；取不到就不排。
// - me.model_configured === false 时顶部提示并链接 /me/model-key；主壳 reloadMe 后经 meChanged 收起或补上。
// 第二版（N8 稿第 5.4 节）：
// - 每次重取并行取一次 GET /v2/decisions，按判定号并进「等我」（概览形状不变）；判定是第二版形状（带 wait_until 等五键）时
//   另取 GET /v2/queries/silence.watches?state=waiting（若批路径，404 记下、之后不再取）。第一版形状或取不到时，「等我」照第一版画。
// - 第二版判定：等待行（XV1.v2.waiting）、按 action 起按钮名、有 draft_ref 的「看拟稿」就地展开拟稿面板（重取后仍是同一个面板）、
//   盯守在等且到点要办的「到点也别自己办」；同组里有截止的按时间先后排在前，没有的在后。
// - 「通知」里 ref 是「等我」里某件第二版判定的，给「去定」：滚到那一项、焦点放在它第一个按钮。
// - 锚点 #waiting、#notifications：首次画完与 hashchange 时滚到那一块、焦点放在块标题（这时才给标题 tabindex="-1"）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const BLOCKS = ["today", "waiting", "in_progress", "notifications"];
  // 回来时按「上次离开之后新增」排前的块（通知里装着做完的结果）
  const FRESH_FIRST = ["waiting", "notifications"];
  const THROTTLE_MS = 1000;
  const LEFT_KEY = "xv1.overview.left_at";
  const ANCHORS = { "#waiting": "waiting", "#notifications": "notifications" };
  let panelSeq = 0;

  /** 第二版等待行模块；没加载时给 null（此时一律照第一版画）。 */
  const waitingKit = () => (XV1.v2 && XV1.v2.waiting) || null;

  /** 建一个带类名与文字的元素。 */
  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** 建一个 type=button 的按钮。 */
  function button(doc, text, className) {
    const node = el(doc, "button", "xv1-button" + (className ? " " + className : ""), text);
    node.type = "button";
    return node;
  }

  /** 读上次离开的时间（毫秒）；没记过、取不到或不是时间时给 null（取不到记一条警告），此时不重排。 */
  function readLeftAt() {
    let raw;
    try {
      raw = root.localStorage.getItem(LEFT_KEY);
    } catch (err) {
      root.console.warn("xv1: overview cannot read the last visit time; keeping the server order", err);
      return null;
    }
    if (raw === null || raw === undefined) return null;
    const time = Date.parse(raw);
    if (Number.isNaN(time)) { root.console.warn("xv1: overview ignores a malformed last visit time: " + raw); return null; }
    return time;
  }

  /** 记下离开的时间；存不下时记一条警告（下次回来就不重排）。 */
  function writeLeftAt() {
    // 退出登录、注销清掉本机状态之后不再写回
    if (XV1.api && XV1.api.localWritesAllowed === false) return;
    try {
      root.localStorage.setItem(LEFT_KEY, new Date().toISOString());
    } catch (err) {
      root.console.warn("xv1: overview cannot store the last visit time", err);
    }
  }

  /** 是不是要打断主人的紧急通知。 */
  function isInterrupt(item) {
    return String(item.kind || "").includes("interrupt") || item.urgency === "interrupt";
  }

  /** 拍板项的决定 id：ref 形如 decision:<id> 取冒号后，kind="decision" 时 ref 本身就是；都不是给 null。 */
  function decisionId(item) {
    const ref = typeof item.ref === "string" ? item.ref : "";
    if (ref.startsWith("decision:") && ref.length > "decision:".length) return ref.slice("decision:".length);
    if (item.kind === "decision" && ref) return ref;
    return null;
  }

  /** 是否在上次离开之后新增（按项的时间；没有时间的不算新）。 */
  function isFresh(view, item) {
    if (view.leftAt === null || !item.due_at) return false;
    const time = Date.parse(item.due_at);
    return !Number.isNaN(time) && time > view.leftAt;
  }

  /** 这一项对应的第二版判定；第一版形状或不是拍板项时给 null。 */
  function decisionOf(view, item) {
    const id = decisionId(item);
    return id !== null && view.extra ? view.extra.decisions.get(id) || null : null;
  }

  /** 「等我」一项的截止（毫秒）；没有或不合法给 null。 */
  function waitAt(view, item) {
    const decision = decisionOf(view, item);
    const time = decision && decision.wait_until ? Date.parse(decision.wait_until) : NaN;
    return Number.isNaN(time) ? null : time;
  }

  /** 截止先后：有截止的按时间先后，没有的在后。 */
  function byDue(a, b) {
    if (a === b) return 0;
    if (a === null) return 1;
    if (b === null) return -1;
    return a - b;
  }

  /** 一块的显示顺序：通知先紧急；「等我」与通知再把新增的排前；「等我」同组再按截止先后；其余照接口顺序（稳定）。 */
  function ordered(view, name, items) {
    const rank = item => (name === "notifications" && isInterrupt(item) ? 0 : 2) + (FRESH_FIRST.includes(name) && isFresh(view, item) ? 0 : 1);
    const due = item => (name === "waiting" ? waitAt(view, item) : null);
    return items.map((item, index) => ({ item, index, rank: rank(item), due: due(item) }))
      .sort((a, b) => a.rank - b.rank || byDue(a.due, b.due) || a.index - b.index)
      .map(entry => entry.item);
  }

  /** 拍板后的结果说明。 */
  function outcomeText(t, result, approved) {
    if (result && result.ok) return t(approved ? "decision_approved" : "decision_declined");
    const reason = result && result.reason ? String(result.reason) : t("card_failed");
    return t("decision_not_done", { reason });
  }

  /** 把一项画成「已定」：收起按钮、写说明。 */
  function markDecided(node, state) {
    const actions = node.querySelector('[data-role="actions"]');
    if (actions) actions.remove();
    node.setAttribute("data-decided", state.decided);
    node.querySelector('[data-role="status"]').textContent = state.text;
  }

  /** 拍板：发请求，定了或已不在就记下并重取；被拒说明原因并留按钮；出错说明并留按钮。 */
  async function decide(view, node, id, approved) {
    const { t, api } = view.deps;
    const buttons = node.querySelectorAll("[data-action]");
    const status = node.querySelector('[data-role="status"]');
    buttons.forEach(b => { b.disabled = true; });
    let result;
    try {
      result = await api.post("/v2/decisions/" + encodeURIComponent(id), { approved });
    } catch (err) {
      if (view.disposed) return;
      if (err instanceof XV1.ApiError && err.status === 404 && err.code === "decision_not_found") {
        view.decided.set(id, { decided: "gone", text: t("overview_decision_gone") });
        markDecided(node, view.decided.get(id));
        schedule(view);
        return;
      }
      root.console.error("xv1: overview decision failed: " + id, err);
      status.textContent = t("card_failed");
      buttons.forEach(b => { b.disabled = false; });
      return;
    }
    if (view.disposed) return;
    if (!result || !result.ok) {
      status.textContent = outcomeText(t, result, approved);
      buttons.forEach(b => { b.disabled = false; });
      return;
    }
    view.decided.set(id, { decided: approved ? "approved" : "declined", text: outcomeText(t, result, approved) });
    markDecided(node, view.decided.get(id));
    schedule(view);
  }

  /** 按钮名：outbound.send_* 是「发出 / 不发」，outbound.respond_invite 是「照这样回 / 先不回」，其余「同意 / 不同意」；另给带对象的可读名键。 */
  function decisionLabels(decision) {
    const action = decision && typeof decision.action === "string" ? decision.action : "";
    if (action.startsWith("outbound.send_")) return ["v2_draft_send", "v2_draft_decline", "v2_draft_send_named", "v2_draft_decline_named"];
    if (action === "outbound.respond_invite") return ["v2_draft_reply_yes", "v2_draft_reply_no", "v2_draft_reply_yes_named", "v2_draft_reply_no_named"];
    return ["decision_approve", "decision_decline", "v2_decision_approve_named", "v2_decision_decline_named"];
  }

  /** 「同意」「不同意」两个按钮（第二版判定按 action 起名，另有看拟稿、到点也别自己办）。 */
  function decisionControls(view, node, id, decision) {
    const { t } = view.deps;
    const doc = view.doc;
    const actions = el(doc, "div", "xv1-ov-actions");
    actions.setAttribute("data-role", "actions");
    const [yesKey, noKey, yesNamed, noNamed] = decisionLabels(decision);
    const yes = button(doc, t(yesKey), "xv1-button--primary");
    const no = button(doc, t(noKey));
    yes.setAttribute("data-action", "approve");
    no.setAttribute("data-action", "decline");
    // 第二版判定：可读名带上对象（项的标题）；第一版形状不加
    if (decision) {
      const title = node.querySelector('[data-role="title"]').textContent;
      yes.setAttribute("aria-label", waitingKit().named(t, yesNamed, title));
      no.setAttribute("aria-label", waitingKit().named(t, noNamed, title));
    }
    yes.addEventListener("click", () => { decide(view, node, id, true); });
    no.addEventListener("click", () => { decide(view, node, id, false); });
    actions.append(yes, no);
    if (decision) extraControls(view, node, actions, id, decision);
    node.append(actions);
  }

  /** 页面上「等我」里的一项（按 data-id 找，不拼选择器）；没有给 null。 */
  function findItem(view, itemId) {
    return [...view.bodies.waiting.querySelectorAll("[data-item]")].find(n => n.getAttribute("data-id") === itemId) || null;
  }

  /** 滚到「等我」里的一项，焦点放在它第一个按钮。 */
  function focusItem(view, itemId) {
    const node = findItem(view, itemId);
    if (!node) return;
    node.scrollIntoView({ block: "center" });
    const first = node.querySelector('[data-role="actions"] button');
    if (first) first.focus();
  }

  /** 卡片上下文（拟稿面板用）：与对话里的同形，第一次用时建。 */
  function cardContext(view) {
    if (!view.ctx) view.ctx = XV1.v2.live.context(view.deps);
    return view.ctx;
  }

  /** 收起一项的拟稿面板：拿下并撤掉它的现取与订阅。 */
  function closePanel(view, id) {
    const panel = view.panels.get(id);
    if (!panel) return;
    view.panels.delete(id);
    panel.remove();
    panel.xv1Dispose();
  }

  /** 「看拟稿」：就地展开拟稿面板（不画它自己的发出 / 不发），再点收起。 */
  function draftToggle(view, node, id, decision) {
    const toggle = button(view.doc, view.deps.t("v2_overview_view_draft"));
    toggle.setAttribute("data-action", "view-draft");
    const sync = () => {
      const panel = view.panels.get(id);
      toggle.setAttribute("aria-expanded", panel ? "true" : "false");
      if (panel) toggle.setAttribute("aria-controls", panel.getAttribute("id"));
      else toggle.removeAttribute("aria-controls");
    };
    toggle.addEventListener("click", () => {
      if (view.panels.has(id)) closePanel(view, id);
      else {
        const panel = XV1.v2.outbound.panel(decision.draft_ref, cardContext(view), { decision, decide: false });
        panel.setAttribute("id", "xv1-ov-draft-" + (++panelSeq));
        view.panels.set(id, panel);
        node.append(panel);
      }
      sync();
    });
    sync();
    return toggle;
  }

  /** 是否已改成一直等：本页点过；或盯守取到了、这件的截止未到，却不在「在等」的盯守里（已被拦下）。 */
  function isHeld(view, id, decision) {
    if (view.held.has(id)) return true;
    const watches = view.extra && view.extra.watches;
    if (!watches || !decision.wait_until || watches.has(id)) return false;
    const due = Date.parse(decision.wait_until);
    return !Number.isNaN(due) && due > Date.now();
  }

  /** 第二版判定的另两个按钮：有拟稿的「看拟稿」；盯守在等、到点要办的「到点也别自己办」。 */
  function extraControls(view, node, actions, id, decision) {
    if (decision.draft_ref && XV1.v2.outbound) actions.append(draftToggle(view, node, id, decision));
    const watch = view.extra.watches ? view.extra.watches.get(id) : null;
    if (!watch || watch.state !== "waiting" || !decision.wait_until || decision.on_silence !== "do" || isHeld(view, id, decision)) return;
    const itemId = node.getAttribute("data-id");
    actions.append(waitingKit().holdButton(view.doc, id, {
      t: view.deps.t, api: view.deps.api,
      onHeld: () => {
        if (view.disposed) return;
        view.held.add(id);
        draw(view);
        focusItem(view, itemId);
      },
      onFail: text => {
        const current = findItem(view, itemId);
        const status = current && current.querySelector('[data-role="status"]');
        if (!status) return;
        status.textContent = text;
        status.setAttribute("role", "alert");
      },
    }));
  }

  /** 通知里的「去定」：ref 是「等我」里某件第二版判定时给；第一版形状不给。 */
  function goDecide(view, item) {
    const target = view.extra && typeof item.ref === "string" && view.extra.decisions.has(item.ref) ? view.waitingByDecision.get(item.ref) : null;
    if (!target) return null;
    const actions = el(view.doc, "div", "xv1-ov-actions");
    const go = button(view.doc, view.deps.t("v2_overview_go_decide"));
    go.setAttribute("data-action", "go-decide");
    go.addEventListener("click", () => { focusItem(view, target); });
    actions.append(go);
    return actions;
  }

  /** 项的时间：按主人时区与当前语言；时间不合法时记一条错误、不画时间（不画一个错的时间）。 */
  function timeNode(view, iso) {
    let text;
    try {
      text = view.deps.formatDateTime(iso);
    } catch (err) {
      root.console.error("xv1: overview item has an invalid time: " + iso, err);
      return null;
    }
    const time = el(view.doc, "time", "xv1-ov-time", text);
    time.setAttribute("datetime", iso);
    return time;
  }

  /**
   * 已展开拟稿面板的项：沿用页面上那个 li，清掉面板以外的内容与属性重画，面板节点不动
   * （真浏览器里挪动或摘下含焦点的节点会丢焦点与光标，主人可能正在面板里打字）。没有时给 null。
   */
  function reuseItem(panel) {
    const li = panel && panel.parentNode;
    if (!li) return null;
    for (const attr of li.getAttributeNames()) li.removeAttribute(attr);
    for (const child of [...li.childNodes]) if (child !== panel) child.remove();
    li.className = "xv1-ov-item";
    return li;
  }

  /** 画一项：标题（只当文字）、时间、紧急与新增标记；「等我」里的拍板项带按钮。 */
  function itemNode(view, name, item) {
    const { t } = view.deps;
    const doc = view.doc;
    const id = name === "waiting" ? decisionId(item) : null;
    const panel = id === null ? null : view.panels.get(id) || null;
    const node = reuseItem(panel) || el(doc, "li", "xv1-ov-item");
    node.setAttribute("data-item", "");
    node.setAttribute("data-id", String(item.id));
    node.setAttribute("data-kind", String(item.kind));
    const head = el(doc, "div", "xv1-ov-line");
    if (name === "notifications" && isInterrupt(item)) {
      node.classList.add("is-interrupt");
      node.setAttribute("data-urgent", "true");
      head.append(el(doc, "span", "xv1-ov-tag xv1-ov-tag--urgent", t("overview_urgent")));
    }
    if (FRESH_FIRST.includes(name) && isFresh(view, item)) {
      node.classList.add("is-new");
      head.append(el(doc, "span", "xv1-ov-tag", t("overview_new")));
    }
    const title = el(doc, "span", "xv1-ov-title", String(item.title));
    title.setAttribute("data-role", "title");
    head.append(title);
    const time = item.due_at ? timeNode(view, item.due_at) : null;
    if (time) head.append(time);
    node.append(head);
    if (name === "notifications") {
      const go = goDecide(view, item);
      if (go) node.append(go);
    }
    if (id === null) return node;
    const decision = decisionOf(view, item);
    const me = view.deps.me || {};
    const wait = decision ? waitingKit().line(doc, decision, { t, timezone: me.timezone || null, held: isHeld(view, id, decision) }) : null;
    if (wait) node.append(wait);
    const status = el(doc, "p", "xv1-ov-status");
    status.setAttribute("data-role", "status");
    status.setAttribute("aria-live", "polite");
    node.append(status);
    if (view.decided.has(id)) markDecided(node, view.decided.get(id));
    else decisionControls(view, node, id, decision);
    // 面板留在最后：沿用的 li 里把新画的挪到面板前面（面板本身不动），新 li 直接接上
    if (panel && panel.parentNode === node) panel.before(...[...node.childNodes].filter(child => child !== panel));
    else if (panel) node.append(panel);
    return node;
  }

  /** 画一块：取不到说「暂时取不到」，空的说「没有」，否则逐项。 */
  function drawBlock(view, name, data) {
    const { t } = view.deps;
    const doc = view.doc;
    const body = view.bodies[name];
    if ((data.unavailable || []).includes(name)) {
      const note = el(doc, "p", "xv1-muted xv1-ov-note", t("overview_unavailable"));
      note.setAttribute("data-role", "unavailable");
      body.replaceChildren(note);
      return;
    }
    const items = Array.isArray(data[name]) ? data[name] : [];
    if (!items.length) {
      const note = el(doc, "p", "xv1-muted xv1-ov-note", t("overview_empty_" + name));
      note.setAttribute("data-role", "empty");
      body.replaceChildren(note);
      return;
    }
    const nodes = ordered(view, name, items).map(item => itemNode(view, name, item));
    const old = body.firstChild;
    if (old && nodes.some(node => node.parentNode === old)) { place(old, nodes); return; }
    const list = el(doc, "ul", "xv1-ov-list");
    list.append(...nodes);
    body.replaceChildren(list);
  }

  /** 把 parent 的子节点排成 nodes：多的摘掉、缺的插进去，已在原位的（沿用的项）不挪。 */
  function place(parent, nodes) {
    const keep = new Set(nodes);
    for (const child of [...parent.childNodes]) if (!keep.has(child)) child.remove();
    nodes.forEach((node, i) => { if (parent.childNodes[i] !== node) parent.insertBefore(node, parent.childNodes[i] || null); });
  }

  /** 按当前数据重画四块与顶栏徽标；没有数据时（首取失败）只画说明。 */
  function draw(view) {
    const { t, badge } = view.deps;
    view.status.textContent = view.failed ? t(view.data ? "overview_stale" : "overview_failed") : "";
    view.status.hidden = !view.failed;
    view.retry.hidden = !view.failed;
    view.blocks.hidden = !view.data;
    if (!view.data) return;
    // 「等我」里拍板项的判定号 → 项号（通知的「去定」用）；不在「等我」里的拟稿面板收起
    const waiting = (view.data.unavailable || []).includes("waiting") || !Array.isArray(view.data.waiting) ? [] : view.data.waiting;
    view.waitingByDecision = new Map(waiting.filter(i => decisionId(i) !== null).map(i => [decisionId(i), String(i.id)]));
    for (const id of [...view.panels.keys()]) if (!view.waitingByDecision.has(id)) closePanel(view, id);
    for (const name of BLOCKS) drawBlock(view, name, view.data);
    const urgent = (view.data.unavailable || []).includes("notifications") ? 0 : (view.data.notifications || []).filter(isInterrupt).length;
    if (badge) badge.set(urgent);
  }

  /** 盯守（若批路径）：取到给 判定号 → 盯守；404 记下、之后不再取；其他错误记警告，都给 null（不给「到点也别自己办」）。 */
  async function loadWatches(view) {
    let res;
    try {
      res = await view.deps.api.get("/v2/queries/silence.watches", { state: "waiting" });
    } catch (err) {
      if (err instanceof XV1.ApiError && err.status === 404) { view.watchesGone = true; return null; }
      root.console.warn("xv1: overview cannot read silence watches", err);
      return null;
    }
    const list = res && res.data && Array.isArray(res.data.watches) ? res.data.watches : null;
    if (!list) { root.console.warn("xv1: overview ignores a malformed silence.watches response", res); return null; }
    return new Map(list.map(w => [w.decision_id, w]));
  }

  /** 第二版的判定（与盯守）：第一版形状、取不到或形状不对时给 null，「等我」照第一版画。 */
  async function loadExtra(view) {
    const kit = waitingKit();
    if (!kit) return null;
    let res;
    try {
      res = await view.deps.api.get("/v2/decisions");
    } catch (err) {
      root.console.warn("xv1: overview cannot read /v2/decisions; drawing the first-version waiting list", err);
      return null;
    }
    if (!res || !Array.isArray(res.decisions)) { root.console.warn("xv1: overview ignores a malformed /v2/decisions response", res); return null; }
    if (!res.decisions.some(kit.isV2)) return null;
    const decisions = new Map(res.decisions.map(d => [d.decision_id, d]));
    return { decisions, watches: view.watchesGone ? null : await loadWatches(view) };
  }

  /** 取概览本身：给 {data} 或 {error}。 */
  async function fetchOverview(view) {
    try {
      return { data: await view.deps.api.get("/v2/overview") };
    } catch (error) {
      return { error };
    }
  }

  /** 取一次概览（并取判定）：只认最新一次请求的结果；失败时保留已有内容并说明。 */
  async function load(view) {
    const seq = ++view.seq;
    const [over, extra] = await Promise.all([fetchOverview(view), loadExtra(view)]);
    if (view.disposed || seq !== view.seq) return;
    if (over.error) {
      root.console.error("xv1: overview failed to load", over.error);
      view.failed = true;
      draw(view);
      return;
    }
    const data = over.data;
    if (!data || typeof data !== "object") {
      // 形状不对与取不到同样处理：记控制台、显示「没取到」，不当成空的四块。
      root.console.error("xv1: overview response is not an object", data);
      view.failed = true;
      draw(view);
      return;
    }
    view.data = data;
    view.extra = extra;
    view.failed = false;
    draw(view);
    if (view.anchor) { const name = view.anchor; view.anchor = null; jump(view, name); }
  }

  /** 地址锚点对应的块名；不认识的给 null。 */
  function anchorBlock() {
    return ANCHORS[String((root.location && root.location.hash) || "")] || null;
  }

  /** 滚到一块、焦点放在块标题（这时才给标题 tabindex="-1"）。 */
  function jump(view, name) {
    const block = [...view.blocks.querySelectorAll("[data-block]")].find(n => n.getAttribute("data-block") === name);
    if (!block) return;
    const head = block.querySelector("h2");
    head.setAttribute("tabindex", "-1");
    block.scrollIntoView({ block: "start" });
    head.focus();
  }

  /** 取一次并开 1 秒窗口：窗口里来的事件只记一笔，窗口结束时补取一次（再开新窗口）。 */
  function fire(view) {
    view.dirty = false;
    view.ready = load(view);
    view.timer = root.setTimeout(() => {
      view.timer = null;
      if (view.dirty && !view.disposed) fire(view);
    }, THROTTLE_MS);
  }

  /** 要重取：窗口外立刻取，窗口内等窗口结束。 */
  function schedule(view) {
    if (view.disposed) return;
    if (view.timer) { view.dirty = true; return; }
    fire(view);
  }

  /** 没设模型密钥时的顶部提示。 */
  function keyBanner(view) {
    const { t } = view.deps;
    const banner = el(view.doc, "p", "xv1-ov-banner");
    banner.setAttribute("data-role", "model-key-banner");
    const link = el(view.doc, "a", null, t("overview_model_key_link"));
    link.setAttribute("href", "/me/model-key");
    link.setAttribute("data-xv1-link", "");
    banner.append(el(view.doc, "span", null, t("overview_model_key")), " ", link);
    return banner;
  }

  /** 搭骨架：密钥提示、状态行与重试、四块。 */
  function build(rootEl, deps) {
    const doc = deps.document;
    const t = deps.t;
    const view = { root: rootEl, deps, doc, data: null, failed: false, disposed: false, seq: 0, timer: null, dirty: false, decided: new Map(), bodies: {}, leftAt: readLeftAt(),
      extra: null, watchesGone: false, held: new Set(), panels: new Map(), waitingByDecision: new Map(), ctx: null, anchor: anchorBlock() };
    rootEl.setAttribute("aria-label", t("overview_label"));
    const parts = [];
    if (deps.me && deps.me.model_configured === false) { view.banner = keyBanner(view); parts.push(view.banner); }
    view.status = el(doc, "p", "xv1-error xv1-ov-status-line");
    view.status.setAttribute("role", "status");
    view.retry = button(doc, t("retry"), "xv1-button--quiet");
    view.retry.setAttribute("data-action", "retry");
    view.retry.addEventListener("click", () => { view.ready = load(view); });
    view.blocks = el(doc, "div", "xv1-ov-blocks");
    for (const name of BLOCKS) {
      const block = el(doc, "section", "xv1-ov-block xv1-ov-block--" + name.replace("_", "-"));
      block.setAttribute("data-block", name);
      block.append(el(doc, "h2", "xv1-ov-head", t("overview_" + name)));
      view.bodies[name] = el(doc, "div", "xv1-ov-body");
      block.append(view.bodies[name]);
      view.blocks.append(block);
    }
    parts.push(view.status, view.retry, view.blocks);
    rootEl.replaceChildren(...parts);
    view.status.hidden = true;
    view.retry.hidden = true;
    view.blocks.hidden = true;
    return view;
  }

  /** 首页挂载：搭骨架、首取、订阅全部流事件、离开时记时间。 */
  function mount(rootEl, deps) {
    const view = build(rootEl, deps);
    const stream = deps.stream;
    const unsubscribe = stream && typeof stream.subscribe === "function" ? stream.subscribe("*", () => schedule(view)) : null;
    const onHide = () => writeLeftAt();
    // 切走时记离开时间；切回来时以刚记下的时间为准重排
    const onVisibility = () => {
      if (deps.document.visibilityState === "hidden") { writeLeftAt(); return; }
      view.leftAt = readLeftAt();
      if (view.data) draw(view);
    };
    // 换锚点：画过了就立刻跳，还没画完就等首次画完
    const onHash = () => {
      const name = anchorBlock();
      if (!name) return;
      if (view.data) jump(view, name);
      else view.anchor = name;
    };
    root.addEventListener("pagehide", onHide);
    root.addEventListener("hashchange", onHash);
    deps.document.addEventListener("visibilitychange", onVisibility);
    fire(view);
    return {
      get ready() { return view.ready; },
      /** 主人资料变了（如刚设好模型密钥）：密钥提示跟着出现或收起。 */
      meChanged(me) {
        const missing = Boolean(me) && me.model_configured === false;
        if (missing && !view.banner) { view.banner = keyBanner(view); rootEl.prepend(view.banner); }
        if (!missing && view.banner) { view.banner.remove(); view.banner = null; }
      },
      /** 立刻重取一次（不经节流）。 */
      refresh: () => (view.ready = load(view)),
      /** 卸下：退订、停计时、记离开时间、收起徽标；迟到的响应不再画。 */
      unmount() {
        view.disposed = true;
        if (unsubscribe) unsubscribe();
        if (view.timer) root.clearTimeout(view.timer);
        view.timer = null;
        root.removeEventListener("pagehide", onHide);
        root.removeEventListener("hashchange", onHash);
        for (const id of [...view.panels.keys()]) closePanel(view, id);
        deps.document.removeEventListener("visibilitychange", onVisibility);
        writeLeftAt();
        if (deps.badge) deps.badge.set(0);
      },
    };
  }

  XV1.overview = { mount, isInterrupt, decisionId };
  XV1.home = XV1.home || {};
  XV1.home.overview = { mount };
})(globalThis);
