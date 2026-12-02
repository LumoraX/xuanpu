// 概览：GET /v2/overview 的四块「今天 · 等我 · 在办 · 通知」。只画接口给的项，标题只当文字。
//
// - 流里来任何事件就重取，节流 1 秒：窗口外的事件立刻取，窗口内的合成窗口结束时的一次（最后一条之后一定再取一次）。
// - 「等我」里的拍板项（kind="decision"，或 ref 形如 decision:<id>）有「同意」「不同意」→ POST /v2/decisions/{id} {approved}。
// - 通知只在「通知」这一块：kind 里带 interrupt 或 urgency="interrupt" 的置顶高亮，数量写进顶栏徽标；不弹窗、不另做通知中心。
// - unavailable 里的块说「暂时取不到」，不说「没有」；整份取不到时说明并给「重试」，不画空列表。
// - 回来时：localStorage 记的上次离开时间（一个时间点，不是秘密）之后新增的「等我」与通知排在最前；取不到就不排。
// - me.model_configured === false 时顶部提示并链接 /me/model-key；主壳 reloadMe 后经 meChanged 收起或补上。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const BLOCKS = ["today", "waiting", "in_progress", "notifications"];
  // 回来时按「上次离开之后新增」排前的块（通知里装着做完的结果）
  const FRESH_FIRST = ["waiting", "notifications"];
  const THROTTLE_MS = 1000;
  const LEFT_KEY = "xv1.overview.left_at";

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

  /** 一块的显示顺序：通知先紧急；「等我」与通知再把新增的排前；其余照接口顺序（稳定）。 */
  function ordered(view, name, items) {
    const rank = item => (name === "notifications" && isInterrupt(item) ? 0 : 2) + (FRESH_FIRST.includes(name) && isFresh(view, item) ? 0 : 1);
    return items.map((item, index) => ({ item, index, rank: rank(item) }))
      .sort((a, b) => a.rank - b.rank || a.index - b.index)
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

  /** 「同意」「不同意」两个按钮与状态行。 */
  function decisionControls(view, node, id) {
    const { t } = view.deps;
    const doc = view.doc;
    const actions = el(doc, "div", "xv1-ov-actions");
    actions.setAttribute("data-role", "actions");
    const yes = button(doc, t("decision_approve"), "xv1-button--primary");
    const no = button(doc, t("decision_decline"));
    yes.setAttribute("data-action", "approve");
    no.setAttribute("data-action", "decline");
    yes.addEventListener("click", () => { decide(view, node, id, true); });
    no.addEventListener("click", () => { decide(view, node, id, false); });
    actions.append(yes, no);
    node.append(actions);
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

  /** 画一项：标题（只当文字）、时间、紧急与新增标记；「等我」里的拍板项带按钮。 */
  function itemNode(view, name, item) {
    const { t } = view.deps;
    const doc = view.doc;
    const node = el(doc, "li", "xv1-ov-item");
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
    const id = name === "waiting" ? decisionId(item) : null;
    if (id === null) return node;
    const status = el(doc, "p", "xv1-ov-status");
    status.setAttribute("data-role", "status");
    status.setAttribute("aria-live", "polite");
    node.append(status);
    if (view.decided.has(id)) markDecided(node, view.decided.get(id));
    else decisionControls(view, node, id);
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
    const list = el(doc, "ul", "xv1-ov-list");
    for (const item of ordered(view, name, items)) list.append(itemNode(view, name, item));
    body.replaceChildren(list);
  }

  /** 按当前数据重画四块与顶栏徽标；没有数据时（首取失败）只画说明。 */
  function draw(view) {
    const { t, badge } = view.deps;
    view.status.textContent = view.failed ? t(view.data ? "overview_stale" : "overview_failed") : "";
    view.status.hidden = !view.failed;
    view.retry.hidden = !view.failed;
    view.blocks.hidden = !view.data;
    if (!view.data) return;
    for (const name of BLOCKS) drawBlock(view, name, view.data);
    const urgent = (view.data.unavailable || []).includes("notifications") ? 0 : (view.data.notifications || []).filter(isInterrupt).length;
    if (badge) badge.set(urgent);
  }

  /** 取一次概览：只认最新一次请求的结果；失败时保留已有内容并说明。 */
  async function load(view) {
    const seq = ++view.seq;
    let data;
    try {
      data = await view.deps.api.get("/v2/overview");
    } catch (err) {
      if (view.disposed || seq !== view.seq) return;
      root.console.error("xv1: overview failed to load", err);
      view.failed = true;
      draw(view);
      return;
    }
    if (view.disposed || seq !== view.seq) return;
    if (!data || typeof data !== "object") {
      // 形状不对与取不到同样处理：记控制台、显示「没取到」，不当成空的四块。
      root.console.error("xv1: overview response is not an object", data);
      view.failed = true;
      draw(view);
      return;
    }
    view.data = data;
    view.failed = false;
    draw(view);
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
    const view = { root: rootEl, deps, doc, data: null, failed: false, disposed: false, seq: 0, timer: null, dirty: false, decided: new Map(), bodies: {}, leftAt: readLeftAt() };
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
    root.addEventListener("pagehide", onHide);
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
