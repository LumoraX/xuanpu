// 「我」（按需加载）：八个设置页的导航与路由，以及各页共用的小件（XV1.meKit）。
// 每一页是 me/<页>.js，点开才加载，登记在 XV1.mePages[<页>] = { mount(host, ctx) }，mount 可返回 { unmount() }。
// ctx：{ doc, t, api, me, route, navigate, refresh, reloadMe, assign, formatDateTime, alive(), setTimeout, clearTimeout, kit }
//   alive() 在离开本页后为假，异步回来的结果据此丢弃；setTimeout / clearTimeout 是注入的计时器（测试里是假时钟）。
// 「更多」的「设置」栏与这里指向同一份数据，「我」只是更顺手的入口。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.pages = XV1.pages || {};
  XV1.mePages = XV1.mePages || {};
  // 八个页，顺序即导航顺序；第一页是 /me 的默认页
  const PAGES = ["soul", "profile", "usage", "model-key", "notifications", "connections", "account", "memory"];

  /** 建一个元素，可带类名与文字（文字一律当纯文本）。 */
  function el(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 一个按钮：type 缺省 button（不提交表单），可带 data-role。 */
  function button(doc, cls, text, role, type) {
    const node = el(doc, "button", "xv1-button" + (cls ? " " + cls : ""), text);
    node.setAttribute("type", type || "button");
    if (role) node.setAttribute("data-role", role);
    return node;
  }

  /** 一个输入框：类型、名字、可带初值。 */
  function input(doc, type, name, value) {
    const node = el(doc, "input", "xv1-input");
    node.type = type;
    node.setAttribute("name", name);
    if (value !== undefined && value !== null) node.value = String(value);
    return node;
  }

  /** 一行字段：标签加控件（标签用 for 指向控件）。 */
  function field(doc, id, label, control) {
    const row = el(doc, "div", "xv1-field");
    row.setAttribute("data-field", control.getAttribute("name") || id);
    const tag = el(doc, "label", "xv1-field-label", label);
    tag.setAttribute("for", id);
    control.setAttribute("id", id);
    row.append(tag, control);
    return row;
  }

  /** 一段带标题的卡片区块；name 写进 data-block。 */
  function section(doc, title, name) {
    const node = el(doc, "section", "xv1-card xv1-me-block");
    if (name) node.setAttribute("data-block", name);
    if (title) node.appendChild(el(doc, "h2", null, title));
    return node;
  }

  /** 状态行（aria-live），用来说「办好了」「没办成」之类。 */
  function status(doc, role) {
    const node = el(doc, "p", "xv1-me-status");
    node.setAttribute("data-role", role || "status");
    node.setAttribute("aria-live", "polite");
    return node;
  }

  /** 后台跑的 Promise：拒绝时记控制台，不让它变成没人接的拒绝。 */
  function report(promise) {
    Promise.resolve(promise).catch(err => root.console.error(err));
  }

  /** 请求失败的说明：接口错误用服务端给的话，断网之类用通用说明。 */
  function errorText(t, err) {
    if (err instanceof XV1.ApiError) return err.message;
    root.console.warn(err);
    return t("more_network_failed");
  }

  /** 撤回失败的说明。 */
  function undoError(t, err) {
    if (err instanceof XV1.ApiError && err.code === "undo_not_found") return t("more_undo_not_found");
    if (err instanceof XV1.ApiError && err.code === "undo_expired") return t("more_undo_expired");
    return errorText(t, err);
  }

  /**
   * 在 actions 里放一个「撤回」：点了 POST /v2/undo/{undo_id}，结论写进 statusNode；
   * 办成后收起按钮并调 onUndone()（各页据此重取）。undo 为空时什么也不放。
   */
  function undoButton(ctx, undo, statusNode, actions, onUndone) {
    if (!undo || !undo.undo_id) return null;
    const t = ctx.t;
    const node = button(ctx.doc, "xv1-button--quiet", t("more_undo"), "undo");
    node.addEventListener("click", () => {
      node.disabled = true;
      statusNode.textContent = t("more_undoing");
      report((async () => {
        let message;
        let ok = false;
        try {
          const res = await ctx.api.post("/v2/undo/" + encodeURIComponent(undo.undo_id), {});
          ok = Boolean(res && res.ok);
          message = ok ? t("more_undone") : String((res && res.reason) || t("more_failed"));
        } catch (err) {
          message = undoError(t, err);
        }
        if (!ctx.alive()) return;
        statusNode.textContent = message;
        if (!ok) { node.disabled = false; return; }
        node.remove();
        if (onUndone) await onUndone();
      })());
    });
    actions.appendChild(node);
    return node;
  }

  /**
   * 把 CommandResult 画进状态行：办成（可撤回）、停在门前、没办成。返回是否办成。
   * okText 是办成时的说法（缺省「办好了」）。
   */
  function showResult(ctx, statusNode, actions, result, opts) {
    const o = opts || {};
    actions.replaceChildren();
    if (result && result.decision_id && !result.ok) { statusNode.textContent = ctx.t("more_waiting_decision"); return false; }
    if (!result || !result.ok) { statusNode.textContent = String((result && result.reason) || ctx.t("more_failed")); return false; }
    statusNode.textContent = o.okText || ctx.t("more_done");
    undoButton(ctx, result.undo, statusNode, actions, o.onUndone);
    return true;
  }

  /**
   * 二次确认：在 host 里展开一句说明与「确定」「算了」；点「确定」调 onConfirm()。
   * 返回面板节点；再次调用会先收起上一个。
   */
  function confirmPanel(ctx, host, message, confirmText, onConfirm) {
    const doc = ctx.doc;
    const old = host.querySelector('[data-role="confirm"]');
    if (old) old.remove();
    const panel = el(doc, "div", "xv1-me-confirm");
    panel.setAttribute("data-role", "confirm");
    panel.setAttribute("role", "alertdialog");
    const yes = button(doc, "xv1-button--primary", confirmText, "confirm-yes");
    const no = button(doc, "xv1-button--quiet", ctx.t("me_cancel"), "confirm-no");
    yes.addEventListener("click", () => { panel.remove(); report(onConfirm()); });
    no.addEventListener("click", () => panel.remove());
    panel.append(el(doc, "p", null, message), yes, no);
    host.appendChild(panel);
    return panel;
  }

  /** 读一个页面要的数据：失败时在 host 里说明并给 null（调用方据此停下）。 */
  async function load(ctx, host, request) {
    try {
      return await request();
    } catch (err) {
      if (!ctx.alive()) return null;
      host.replaceChildren(el(ctx.doc, "p", "xv1-error", ctx.t("me_load_failed") + " " + errorText(ctx.t, err)));
      return null;
    }
  }

  XV1.meKit = { PAGES, el, button, input, field, section, status, report, errorText, showResult, undoButton, confirmPanel, load };

  /** 八页导航：站内链接，当前页标 aria-current。 */
  function drawNav(doc, t, active) {
    const nav = el(doc, "nav", "xv1-more-nav xv1-me-nav");
    nav.setAttribute("data-role", "me-pages");
    nav.setAttribute("aria-label", t("me_title"));
    for (const name of PAGES) {
      const a = el(doc, "a", null, t("me_page_" + name.replace("-", "_")));
      a.setAttribute("href", "/me/" + name);
      a.setAttribute("data-xv1-link", "");
      a.setAttribute("data-page", name);
      if (name === active) a.setAttribute("aria-current", "page");
      nav.appendChild(a);
    }
    return nav;
  }

  /** 加载并挂一页；加载失败或离开了就停下。 */
  async function show(state, name, host) {
    try {
      await state.deps.loader.load("me/" + name + ".js");
    } catch (err) {
      if (!state.alive) return;
      root.console.error(err);
      host.replaceChildren(el(state.doc, "p", "xv1-error", state.t("page_load_failed")));
      return;
    }
    if (!state.alive) return;
    const mod = XV1.mePages[name];
    if (!mod || typeof mod.mount !== "function") { host.replaceChildren(el(state.doc, "p", "xv1-empty", state.t("page_unavailable"))); return; }
    host.replaceChildren();
    let handle;
    try {
      handle = await mod.mount(host, state.ctx);
    } catch (err) {
      root.console.error("xv1: me page failed to mount: " + name, err);
      if (state.alive) host.replaceChildren(el(state.doc, "p", "xv1-error", state.t("page_load_failed")));
      return;
    }
    if (!state.alive) { if (handle && typeof handle.unmount === "function") handle.unmount(); return; }
    state.child = handle || null;
  }

  /** 交给各页的上下文。 */
  function makeCtx(state, deps) {
    return {
      doc: state.doc, t: deps.t, api: deps.api, me: deps.me, route: deps.route, navigate: deps.navigate,
      refresh: deps.refresh, reloadMe: deps.reloadMe, assign: deps.assign, formatDateTime: deps.formatDateTime,
      alive: () => state.alive,
      setTimeout: deps.setTimeout || ((fn, ms) => root.setTimeout(fn, ms)),
      clearTimeout: deps.clearTimeout || (id => root.clearTimeout(id)),
      kit: XV1.meKit,
    };
  }

  /** 挂载「我」：/me 是第一页，/me/<页> 是那一页，别的说找不到。 */
  function mount(host, deps) {
    const doc = host.ownerDocument;
    const rest = deps.route && deps.route.rest ? deps.route.rest : [];
    const name = rest[0] || PAGES[0];
    const state = { doc, t: deps.t, deps, alive: true, child: null, ctx: null };
    state.ctx = makeCtx(state, deps);
    const body = el(doc, "div", "xv1-me");
    body.setAttribute("data-me-page", name);
    host.replaceChildren(el(doc, "h1", null, deps.t("me_title")), drawNav(doc, deps.t, name), body);
    if (!PAGES.includes(name) || rest.length > 1) {
      body.appendChild(el(doc, "p", "xv1-empty", deps.t("page_not_found")));
    } else {
      body.appendChild(el(doc, "p", "xv1-muted", deps.t("loading")));
      report(show(state, name, body));
    }
    return {
      unmount() {
        state.alive = false;
        const child = state.child;
        state.child = null;
        if (child && typeof child.unmount === "function") child.unmount();
      },
    };
  }

  XV1.pages.me = { mount };
})(globalThis);
