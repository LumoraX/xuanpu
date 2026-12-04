// 一场对话：首屏取最新一页，滚到顶向上翻页直到 next_before=null；按 id 合并去重、按 at 排序；顶部搜索并定位；流里来 ReplySent 时补上新消息；卡片交给 cards.js。没有「新对话」「清空」。
//
// 与输入框的联系：XV1.conversation.channel(document) 给出同一页上共享的 {view, composer}；
//   view.addPending({text, files}) -> {resolve(receipt), fail(retry)}：输入框发出后立即画主人原话与「发送中」，
//   响应到了用服务端的 owner_message 与 reply 换掉它（文字全部来自服务端，页面不编「在办」）。
//   composer.send(text)：卡片里 concern 的选项经它发出；composer.prefill(text)：卡片把一句话填进输入框（不发）。
// 卡片上下文（交给 XV1.cards.renderAll）：api、t、document、formatDateTime、now、sendText、prefill、
//   stream（主壳那条事件流）、live（XV1.v2.live.of 给的同页实例）、ownerName（/v2/me 的 display_name）、timezone（主人时区）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const PAGE = 50;
  const TOP_THRESHOLD = 48;
  const NEAR_BOTTOM = 80;
  const CATCH_UP_PAGES = 20;
  const channels = new WeakMap();

  /** 同一页（document）上对话与输入框共享的联络点。 */
  function channel(document) {
    let entry = channels.get(document);
    if (!entry) { entry = { view: null, composer: null }; channels.set(document, entry); }
    return entry;
  }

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

  /** 两条消息的先后：先比 at，同一时刻按第一次见到的顺序。 */
  function before(a, b) {
    return a.time !== b.time ? a.time < b.time : a.arrival < b.arrival;
  }

  /** 附件：每个一条到 /v2/files/{id} 的链接。 */
  function attachmentList(doc, attachments) {
    const list = el(doc, "ul", "xv1-msg-files");
    for (const file of attachments) {
      const item = el(doc, "li");
      const link = el(doc, "a", null, file.name);
      link.setAttribute("href", "/v2/files/" + encodeURIComponent(file.id));
      link.setAttribute("download", file.name);
      item.append(link);
      list.append(item);
    }
    return list;
  }

  /** 画一条消息：正文、附件、卡片、时间。 */
  function messageNode(view, message) {
    const { doc, deps } = view;
    const node = el(doc, "li", "xv1-msg xv1-msg--" + message.role);
    node.setAttribute("data-id", message.id);
    node.setAttribute("data-role", message.role);
    const bubble = el(doc, "div", "xv1-msg-bubble");
    bubble.setAttribute("aria-label", deps.t(message.role === "owner" ? "role_owner" : "role_butler"));
    if (message.text) bubble.append(el(doc, "p", "xv1-msg-text", message.text));
    if (message.attachments && message.attachments.length) bubble.append(attachmentList(doc, message.attachments));
    for (const rendered of XV1.cards.renderAll(message.cards || [], view.cardContext)) bubble.append(rendered);
    const time = el(doc, "time", "xv1-msg-time", deps.formatDateTime(message.at));
    time.setAttribute("datetime", message.at);
    node.append(bubble, time);
    return node;
  }

  /**
   * 合并一批消息：已有的跳过，新的按 (at, 先来后到) 插到对的位置；返回新增条数。
   * older 为真表示这是往上翻到的更早一页：同一时刻的消息排在已有的前面（先来后到记成负数）。
   */
  function merge(view, messages, older) {
    let added = 0;
    const base = older ? (view.headArrival -= messages.length) : 0;
    messages.forEach((message, index) => {
      if (!message || typeof message.id !== "string" || view.byId.has(message.id)) return;
      const time = Date.parse(message.at);
      if (Number.isNaN(time)) throw new RangeError("conversation: message " + message.id + " has an invalid time");
      const arrival = older ? base + index : view.arrival++;
      const entry = { id: message.id, time, arrival, node: messageNode(view, message) };
      let lo = 0;
      let hi = view.order.length;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (before(view.order[mid], entry)) lo = mid + 1; else hi = mid; }
      const next = view.order[lo];
      view.list.insertBefore(entry.node, next ? next.node : null);
      view.order.splice(lo, 0, entry);
      view.byId.set(entry.id, entry);
      added += 1;
    });
    return added;
  }

  /** 顶部的状态：还有更早的就给「更早的消息」，取完了说明这是开头；出错时说明并允许重试。 */
  function drawTop(view) {
    const { t } = view.deps;
    view.olderButton.hidden = !view.loaded || !view.hasMore;
    view.olderButton.disabled = Boolean(view.olderPromise);
    view.retryButton.hidden = !view.failed;
    if (view.failed) view.topStatus.textContent = t("load_failed");
    else if (view.olderPromise) view.topStatus.textContent = t("loading_older");
    else if (view.loaded && !view.hasMore) view.topStatus.textContent = t("history_start");
    else view.topStatus.textContent = "";
  }

  /** 滚到最底下。 */
  function scrollToBottom(view) {
    view.root.scrollTop = view.root.scrollHeight;
  }

  /** 是否停在底部附近（新消息来时决定要不要跟着滚）。 */
  function nearBottom(view) {
    const box = view.root;
    return box.scrollHeight - box.scrollTop - box.clientHeight < NEAR_BOTTOM;
  }

  /** 取一页：before 为 null 时是最新一页。 */
  function fetchPage(view, beforeId) {
    return view.deps.api.get("/v2/conversation/messages", { before: beforeId || null, limit: PAGE });
  }

  /** 首屏：取最新一页，滚到底。 */
  async function loadLatest(view) {
    view.failed = false;
    drawTop(view);
    try {
      const page = await fetchPage(view, null);
      if (view.disposed) return;
      merge(view, page.items || []);
      view.nextBefore = page.next_before || null;
      view.hasMore = Boolean(view.nextBefore);
      view.loaded = true;
    } catch (err) {
      if (view.disposed) return;
      root.console.error("xv1: conversation failed to load", err);
      view.failed = true;
    }
    drawTop(view);
    scrollToBottom(view);
  }

  /** 向上翻一页（同一时刻只有一个在取）；翻完保持主人眼前的位置不跳。 */
  function loadOlder(view) {
    if (view.olderPromise) return view.olderPromise;
    if (!view.loaded || !view.hasMore || !view.order.length) return Promise.resolve(false);
    view.failed = false;
    const run = async () => {
      const box = view.root;
      const fromBottom = box.scrollHeight - box.scrollTop;
      try {
        const page = await fetchPage(view, view.nextBefore || view.order[0].id);
        if (view.disposed) return false;
        merge(view, page.items || [], true);
        view.nextBefore = page.next_before || null;
        view.hasMore = Boolean(view.nextBefore);
        box.scrollTop = Math.max(0, box.scrollHeight - fromBottom);
        return true;
      } catch (err) {
        if (view.disposed) return false;
        root.console.error("xv1: older messages failed to load", err);
        view.failed = true;
        return false;
      }
    };
    view.olderPromise = run().finally(() => { view.olderPromise = null; if (!view.disposed) drawTop(view); });
    drawTop(view);
    return view.olderPromise;
  }

  /** 补上新消息：取最新一页合并；和已有的接不上时再往前取，直到接上（至多 CATCH_UP_PAGES 页）。 */
  async function catchUpOnce(view) {
    const follow = nearBottom(view);
    let page = await fetchPage(view, null);
    for (let i = 0; !view.disposed; i++) {
      const messages = page.items || [];
      const overlaps = messages.some(m => view.byId.has(m.id));
      merge(view, messages, i > 0);
      const nextBefore = page.next_before || null;
      if (overlaps || !nextBefore || !messages.length || !view.order.length || i >= CATCH_UP_PAGES) break;
      page = await fetchPage(view, nextBefore);
    }
    if (!view.disposed && follow) scrollToBottom(view);
  }

  /** 流里来了 ReplySent：已经有这条就不动；否则补取，正在补时合并成再补一次。 */
  function onReplySent(view, envelope) {
    const id = envelope && envelope.payload && envelope.payload.message_id;
    if (id && view.byId.has(id)) return;
    if (view.catchUp) { view.catchUpAgain = true; return; }
    view.catchUp = (async () => {
      do {
        view.catchUpAgain = false;
        try { await catchUpOnce(view); } catch (err) { root.console.error("xv1: new messages failed to load", err); }
      } while (view.catchUpAgain && !view.disposed);
    })().finally(() => { view.catchUp = null; });
  }

  /** 定位到一条消息：没加载就一页页往上取，找到后 scrollIntoView 并高亮。 */
  async function jumpTo(view, id) {
    const { t } = view.deps;
    view.searchStatus.textContent = "";
    while (!view.byId.has(id) && view.hasMore && !view.disposed) {
      if (!(await loadOlder(view))) break;
    }
    const entry = view.byId.get(id);
    if (!entry) { view.searchStatus.textContent = t("search_not_found"); return false; }
    for (const old of view.list.querySelectorAll(".xv1-msg.is-found")) old.classList.remove("is-found");
    entry.node.classList.add("is-found");
    entry.node.scrollIntoView({ block: "center" });
    return true;
  }

  /** 画搜索结果：每条一个按钮（时间与正文），点了定位。 */
  function drawResults(view, messages) {
    const { doc, deps } = view;
    const list = el(doc, "ul", "xv1-convo-results-list");
    for (const message of messages.slice().reverse()) {
      const item = el(doc, "li");
      const pick = button(doc, "", "xv1-convo-result");
      pick.setAttribute("data-message-id", message.id);
      pick.append(el(doc, "span", "xv1-convo-result-time", deps.formatDateTime(message.at)), el(doc, "span", "xv1-convo-result-text", message.text));
      pick.addEventListener("click", () => { jumpTo(view, message.id); });
      item.append(pick);
      list.append(item);
    }
    view.searchStatus.textContent = messages.length ? deps.t("search_count", { count: messages.length }) : deps.t("search_empty");
    view.results.replaceChildren(list);
    view.resultsBox.hidden = false;
  }

  /** 搜索：GET /v2/conversation/search?q=。 */
  async function search(view, query) {
    const q = query.trim();
    if (!q) { view.resultsBox.hidden = true; return; }
    // 每次搜索编号；晚到的旧结果不盖掉新的。
    const seq = view.searchSeq = (view.searchSeq || 0) + 1;
    view.searchStatus.textContent = view.deps.t("loading");
    view.resultsBox.hidden = false;
    try {
      const found = await view.deps.api.get("/v2/conversation/search", { q });
      if (!view.disposed && seq === view.searchSeq) drawResults(view, found.items || []);
    } catch (err) {
      root.console.error("xv1: search failed", err);
      if (!view.disposed && seq === view.searchSeq) view.searchStatus.textContent = view.deps.t("search_failed");
    }
  }

  /** 顶部搜索框：输入框、搜索按钮；结果框带一个「收起」。 */
  function buildSearch(view) {
    const { doc, deps } = view;
    const form = el(doc, "form", "xv1-convo-search");
    form.setAttribute("role", "search");
    const input = el(doc, "input", "xv1-input");
    input.type = "search";
    input.setAttribute("data-role", "search-input");
    input.setAttribute("placeholder", deps.t("search_placeholder"));
    input.setAttribute("aria-label", deps.t("search_placeholder"));
    const go = el(doc, "button", "xv1-button", deps.t("search_submit"));
    go.type = "submit";
    form.append(input, go);
    form.addEventListener("submit", event => { event.preventDefault(); search(view, input.value); });
    view.resultsBox = el(doc, "div", "xv1-convo-results");
    view.resultsBox.hidden = true;
    view.searchStatus = el(doc, "p", "xv1-muted xv1-convo-results-status");
    view.searchStatus.setAttribute("role", "status");
    const close = button(doc, deps.t("search_close"), "xv1-button--quiet");
    close.addEventListener("click", () => { view.resultsBox.hidden = true; input.value = ""; });
    view.results = el(doc, "div");
    const head = el(doc, "div", "xv1-convo-results-head");
    head.append(view.searchStatus, close);
    view.resultsBox.append(head, view.results);
    const bar = el(doc, "div", "xv1-convo-head");
    bar.append(form, view.resultsBox);
    return bar;
  }

  /** 主人刚发出、响应还没回来的一句：原话、附件名与「发送中」；回来后换成服务端的两条消息。 */
  function addPending(view, { text, files }) {
    const { doc, t } = view;
    const node = el(doc, "li", "xv1-msg xv1-msg--owner is-pending");
    const bubble = el(doc, "div", "xv1-msg-bubble");
    if (text) bubble.append(el(doc, "p", "xv1-msg-text", text));
    if (files && files.length) {
      const names = el(doc, "ul", "xv1-msg-files");
      for (const file of files) names.append(el(doc, "li", null, file.name));
      bubble.append(names);
    }
    const status = el(doc, "p", "xv1-msg-status", t("sending"));
    status.setAttribute("role", "status");
    status.setAttribute("data-role", "sending");
    node.append(bubble, status);
    view.pending.append(node);
    scrollToBottom(view);
    return {
      /** 响应到了：去掉这一句，合并服务端写好的原话与回执。 */
      resolve(receipt) {
        node.remove();
        merge(view, [receipt && receipt.owner_message, receipt && receipt.reply].filter(Boolean));
        scrollToBottom(view);
      },
      /**
       * 没发出去：说明原因（缺省「没发出去」）；给了 retry 时附「重试」（输入框用同一个 request_id 再发），
       * 没给 retry（服务端明确拒了这一句）时只说明、不给重试。
       */
      fail(retry, reason) {
        status.textContent = reason || t("send_failed");
        status.removeAttribute("data-role");
        node.classList.add("is-failed");
        if (typeof retry !== "function") return;
        const again = button(doc, t("retry"), "xv1-button--quiet");
        again.addEventListener("click", () => {
          again.remove();
          node.classList.remove("is-failed");
          status.textContent = t("sending");
          status.setAttribute("data-role", "sending");
          retry();
        });
        status.append(" ", again);
      },
    };
  }

  /** 卡片上下文里跟着 me 走的两项：主人的显示名（署名用）与时区（等待行用）。 */
  function takeMe(view, me) {
    view.cardContext.ownerName = (me && me.display_name) || "";
    view.cardContext.timezone = (me && me.timezone) || null;
  }

  /** 搭起对话的骨架：搜索、顶部状态、消息列表、待发列表。 */
  function createView(rootEl, deps) {
    const doc = deps.document;
    const view = {
      root: rootEl, deps, doc, t: deps.t, byId: new Map(), order: [], arrival: 0, headArrival: 0,
      loaded: false, hasMore: false, nextBefore: null, failed: false, disposed: false, olderPromise: null, catchUp: null, catchUpAgain: false,
    };
    view.cardContext = {
      api: deps.api, t: deps.t, document: doc, formatDateTime: deps.formatDateTime, now: () => Date.now(),
      sendText: text => {
        const composer = channel(doc).composer;
        if (!composer) throw new Error("conversation: no composer on this page");
        return composer.send(text);
      },
      prefill: text => {
        const composer = channel(doc).composer;
        if (!composer || typeof composer.prefill !== "function") throw new Error("conversation: no composer on this page");
        composer.prefill(text);
      },
      stream: deps.stream || null,
      live: XV1.v2 && XV1.v2.live ? XV1.v2.live.of({ api: deps.api, stream: deps.stream || null, document: doc }) : null,
    };
    takeMe(view, deps.me);
    const top = el(doc, "div", "xv1-convo-top");
    view.topStatus = el(doc, "p", "xv1-muted xv1-convo-top-status");
    view.topStatus.setAttribute("role", "status");
    view.olderButton = button(doc, deps.t("load_older"), "xv1-button--quiet");
    view.olderButton.setAttribute("data-role", "load-older");
    view.olderButton.addEventListener("click", () => { loadOlder(view); });
    view.retryButton = button(doc, deps.t("retry"), "xv1-button--quiet");
    view.retryButton.addEventListener("click", () => { if (view.loaded) loadOlder(view); else loadLatest(view); });
    top.append(view.olderButton, view.topStatus, view.retryButton);
    view.list = el(doc, "ol", "xv1-messages");
    view.list.setAttribute("role", "log");
    view.list.setAttribute("data-role", "messages");
    view.list.setAttribute("aria-live", "polite");
    view.pending = el(doc, "ol", "xv1-messages xv1-messages--pending");
    rootEl.replaceChildren(buildSearch(view), top, view.list, view.pending);
    rootEl.addEventListener("scroll", view.onScroll = () => {
      if (rootEl.scrollTop <= TOP_THRESHOLD && view.loaded && view.hasMore) loadOlder(view);
    });
    drawTop(view);
    return view;
  }

  /** 首页挂载：建视图、取最新一页、订阅 ReplySent、登记到联络点。 */
  function mount(rootEl, deps) {
    const view = createView(rootEl, deps);
    const link = channel(deps.document);
    const api = {
      addPending: options => addPending(view, options),
      loadOlder: () => loadOlder(view),
      jumpTo: id => jumpTo(view, id),
      count: () => view.order.length,
      hasMore: () => view.hasMore,
    };
    link.view = api;
    const unsubscribe = deps.stream && typeof deps.stream.subscribe === "function" ? deps.stream.subscribe("steward.ReplySent", envelope => onReplySent(view, envelope)) : null;
    view.ready = loadLatest(view);
    return {
      view: api,
      ready: view.ready,
      /** 主壳重取 me 后（同一位主人）：更新卡片上下文里的显示名与时区，之后画的卡用新的。 */
      meChanged(me) { takeMe(view, me); },
      /** 卸下：取消订阅，迟到的响应不再画。 */
      unmount() {
        view.disposed = true;
        if (unsubscribe) unsubscribe();
        rootEl.removeEventListener("scroll", view.onScroll);
        if (link.view === api) link.view = null;
      },
    };
  }

  XV1.conversation = { channel, mount };
  XV1.home = XV1.home || {};
  XV1.home.conversation = { mount };
})(globalThis);
