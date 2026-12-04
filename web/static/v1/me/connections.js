// 「我 · 连接」：GET /v2/connections 看已连的 Google、飞书与联网搜索；
// 「连上」POST /v2/connections/{google|feishu}/start 拿 CommandResult，把浏览器带去 data.authorize_url（只认 https 或本站路径）；
// 断开 DELETE /v2/connections/{id}（有 data.notice 就照说）；各类正本 PUT /v2/connections/primary {kind, connection_id|null}（可撤回）；
// 搜索 POST /v2/connections/search-model/start 或 search-key/start {api_key}（密钥读出即清空，不留）。
// 授权回来落在 /more/connections?status=…&connection=…&ask_primary=…（「更多」把它转到这里），本页照查询串说明结果，
// 有 ask_primary 时问主人以哪家为准。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  const OAUTH = ["google", "feishu"];
  const KINDS = ["calendar", "todo", "contact"];
  const REASONS = ["expired", "denied", "admin_approval", "failed"];

  /** 授权地址的校验与主壳共用一份（XV1.api.safeRedirect）。 */
  const safeAuthorizeUrl = raw => XV1.api.safeRedirect(raw);

  /** 一家连接的名字（Google、飞书、搜索密钥；不认识的原样）。 */
  function providerName(t, provider) {
    return ["google", "feishu", "search-key", "search-model"].includes(provider) ? t("me_conn_provider_" + provider.replace("-", "_")) : String(provider);
  }

  /** 连接状态的说法。 */
  function statusText(t, status) {
    return status === "needs_reauth" ? t("me_conn_needs_reauth") : t("me_conn_status_ok");
  }

  /** 一项能力的说法：类别、读、写的范围、开没开。 */
  function capabilityText(t, cap) {
    const parts = [String(cap.kind)];
    if (cap.reads) parts.push(t("me_conn_reads"));
    if (cap.writes && cap.writes !== "none") parts.push(t("me_conn_writes", { scope: String(cap.writes) }));
    if (!cap.enabled || !cap.granted) parts.push(t("me_conn_off"));
    return parts.join(" · ");
  }

  /** 开始连一家：拿授权地址，合格才整页跳过去。 */
  async function start(view, provider, statusNode) {
    const { ctx, kit } = view;
    statusNode.textContent = ctx.t("me_conn_starting");
    let result;
    try {
      result = await ctx.api.post("/v2/connections/" + encodeURIComponent(provider) + "/start");
    } catch (err) {
      if (ctx.alive()) statusNode.textContent = kit.errorText(ctx.t, err);
      return;
    }
    if (!ctx.alive()) return;
    if (!result || !result.ok) { kit.showResult(ctx, statusNode, kit.el(ctx.doc, "div"), result); return; }
    const target = safeAuthorizeUrl(result.data && result.data.authorize_url);
    if (!target) { statusNode.textContent = ctx.t("me_conn_bad_url"); root.console.error("xv1: refused authorize_url", result.data); return; }
    ctx.assign(target);
  }

  /** 断开一家（确认之后）。 */
  async function disconnect(view, item, statusNode) {
    const { ctx, kit } = view;
    statusNode.textContent = ctx.t("more_submitting");
    let result;
    try {
      result = await ctx.api.del("/v2/connections/" + encodeURIComponent(item.id));
    } catch (err) {
      if (ctx.alive()) statusNode.textContent = kit.errorText(ctx.t, err);
      return;
    }
    if (!ctx.alive()) return;
    const actions = kit.el(ctx.doc, "div");
    if (!kit.showResult(ctx, view.status, actions, result, { okText: ctx.t("me_conn_disconnected") })) { statusNode.textContent = view.status.textContent; return; }
    if (result.data && result.data.notice) view.status.textContent += " " + String(result.data.notice);
    await reload(view);
  }

  /** 一条连接：名字、账号、状态、能力；「断开」，要重新授权的加「重新连上」。 */
  function connectionNode(view, item) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const li = kit.el(doc, "li", "xv1-more-item xv1-me-conn");
    li.setAttribute("data-connection", String(item.id));
    const head = kit.el(doc, "div", "xv1-me-row");
    head.append(kit.el(doc, "strong", null, providerName(t, item.provider)), kit.el(doc, "span", null, String(item.account || "")),
      kit.el(doc, "span", item.status === "needs_reauth" ? "xv1-error" : "xv1-muted", statusText(t, item.status)));
    li.appendChild(head);
    const caps = kit.el(doc, "ul", "xv1-me-caps");
    for (const cap of item.capabilities || []) caps.appendChild(kit.el(doc, "li", null, capabilityText(t, cap)));
    if (item.connected_at) li.appendChild(kit.el(doc, "p", "xv1-muted xv1-me-hint", t("me_conn_since", { at: ctx.formatDateTime(item.connected_at) })));
    const status = kit.status(doc, "conn-status");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    if (item.status === "needs_reauth" && OAUTH.includes(item.provider)) {
      const again = kit.button(doc, null, t("me_conn_reconnect"), "reconnect");
      again.addEventListener("click", () => kit.report(start(view, item.provider, status)));
      foot.appendChild(again);
    }
    const off = kit.button(doc, "xv1-button--quiet", t("me_conn_disconnect"), "disconnect");
    off.addEventListener("click", () => kit.confirmPanel(ctx, foot, t("me_conn_disconnect_confirm", { name: providerName(t, item.provider) }), t("me_conn_disconnect"), () => disconnect(view, item, status)));
    foot.append(off, status);
    li.append(caps, foot);
    return li;
  }

  /** 定正本：PUT /v2/connections/primary，办成给撤回并重取。 */
  async function setPrimary(view, kind, connectionId) {
    const { ctx, kit } = view;
    view.status.textContent = ctx.t("more_submitting");
    let result;
    try {
      result = await ctx.api.put("/v2/connections/primary", { kind, connection_id: connectionId });
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
      return;
    }
    if (!ctx.alive()) return;
    if (kit.showResult(ctx, view.status, view.actions, result, { okText: ctx.t("me_conn_primary_set"), onUndone: () => reload(view) })) await reload(view);
  }

  /** 各类正本：每类一个下拉（玄圃自己的一份，或某个有这类能力的连接），改了就保存。 */
  function primaryBlock(view, data) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const block = kit.section(doc, t("me_conn_primary_title"), "primary");
    block.appendChild(kit.el(doc, "p", "xv1-muted xv1-me-hint", t("me_conn_primary_hint")));
    for (const kind of KINDS) {
      const select = kit.el(doc, "select", "xv1-select");
      select.setAttribute("name", "primary_" + kind);
      const own = kit.el(doc, "option", null, t("me_conn_primary_own"));
      own.setAttribute("value", "");
      select.appendChild(own);
      for (const item of data.connections || []) {
        if (!(item.capabilities || []).some(c => c.kind === kind && c.granted)) continue;
        const option = kit.el(doc, "option", null, providerName(t, item.provider) + " · " + String(item.account || ""));
        option.setAttribute("value", String(item.id));
        select.appendChild(option);
      }
      select.value = data.primary && data.primary[kind] ? data.primary[kind] : "";
      select.addEventListener("change", () => kit.report(setPrimary(view, kind, select.value || null)));
      block.appendChild(kit.field(doc, "xv1-me-primary-" + kind, t("me_conn_kind_" + kind), select));
    }
    return block;
  }

  /** 搜索：切到模型自带的，或交一把搜索密钥（读出即清空输入框）。 */
  async function setSearch(view, provider, body) {
    const { ctx, kit } = view;
    view.searchStatus.textContent = ctx.t("more_submitting");
    let result;
    try {
      result = await ctx.api.post("/v2/connections/" + provider + "/start", body);
    } catch (err) {
      if (ctx.alive()) view.searchStatus.textContent = kit.errorText(ctx.t, err);
      return;
    }
    if (!ctx.alive()) return;
    if (kit.showResult(ctx, view.searchStatus, view.searchActions, result, { onUndone: () => reload(view) })) await reload(view);
  }

  /** 搜索一块：现状、「用模型自带的搜索」、搜索密钥表单。 */
  function searchBlock(view, search) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const block = kit.section(doc, t("me_conn_search_title"), "search");
    const now = search && search.enabled ? t("me_conn_search_on", { name: providerName(t, search.provider) }) : t("me_conn_search_off");
    const state = kit.el(doc, "p", null, now);
    state.setAttribute("data-role", "search-state");
    const model = kit.button(doc, null, t("me_conn_search_model"), "search-model");
    model.addEventListener("click", () => kit.report(setSearch(view, "search-model")));
    const form = kit.el(doc, "form", "xv1-form xv1-me-form");
    form.setAttribute("data-role", "search-key-form");
    form.setAttribute("novalidate", "");
    const key = kit.input(doc, "password", "api_key");
    key.setAttribute("autocomplete", "new-password");
    const submit = kit.button(doc, "xv1-button--primary", t("me_conn_search_key_submit"), "search-key", "submit");
    view.searchStatus = kit.status(doc, "search-status");
    view.searchActions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(submit, view.searchStatus, view.searchActions);
    form.append(kit.field(doc, "xv1-me-search-key", t("me_conn_search_key"), key), foot);
    form.addEventListener("submit", event => {
      event.preventDefault();
      const value = key.value.trim();
      key.value = "";
      if (!value) { view.searchStatus.textContent = t("me_conn_search_key_required"); return; }
      kit.report(setSearch(view, "search-key", { api_key: value }));
    });
    block.append(state, model, form);
    return block;
  }

  /** 授权回来的说明，与 ask_primary 时的「以哪家为准」。 */
  function callbackBlock(view, query, data) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    if (!query || !query.status) return null;
    const box = kit.el(doc, "div", "xv1-card xv1-me-notice");
    box.setAttribute("data-role", "callback");
    box.setAttribute("role", "status");
    if (query.status !== "connected") {
      const reason = REASONS.includes(query.reason) ? query.reason : "failed";
      box.classList.add("xv1-me-notice--error");
      box.appendChild(kit.el(doc, "p", null, t("me_conn_error_" + reason)));
      return box;
    }
    const item = (data.connections || []).find(c => c.id === query.connection);
    box.appendChild(kit.el(doc, "p", null, t("me_conn_connected", { name: item ? providerName(t, item.provider) : "" })));
    const kinds = String(query.ask_primary || "").split(",").filter(k => KINDS.includes(k));
    if (kinds.length && query.connection) {
      box.appendChild(kit.el(doc, "p", "xv1-muted", t("me_conn_ask_primary")));
      for (const kind of kinds) {
        const use = kit.button(doc, null, t("me_conn_use_as_primary", { kind: t("me_conn_kind_" + kind) }), "ask-primary-" + kind);
        use.addEventListener("click", () => { use.disabled = true; kit.report(setPrimary(view, kind, query.connection)); });
        box.appendChild(use);
      }
    }
    return box;
  }

  /** 渲染单张独立插件 Settings 卡片并绑定保存动作。 */
  function pluginCard(view, schema, index) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const card = kit.el(doc, "div", "xv1-card xv1-more-card");
    card.setAttribute("data-plugin-card", String(schema.plugin_id));
    card.appendChild(kit.el(doc, "h4", null, schema.title || schema.plugin_id));
    if (schema.description) card.appendChild(kit.el(doc, "p", "xv1-muted xv1-me-hint", schema.description));
    const formView = XV1.pluginSettings.render(doc, schema, t, index);
    const submit = kit.el(doc, "button", "xv1-button xv1-button--primary", t("plugin_settings_save"));
    submit.setAttribute("type", "submit");
    const status = kit.status(doc, "plugin-settings-status");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(submit, status);
    formView.node.appendChild(foot);
    formView.node.addEventListener("submit", event => {
      event.preventDefault();
      const got = formView.read();
      if (!got.ok) { status.textContent = t("more_fix_fields"); return; }
      formView.clearSecrets();
      submit.disabled = true;
      status.textContent = t("more_submitting");
      kit.report((async () => {
        try {
          const updated = await ctx.api.put(
            "/v2/plugin-settings/" + encodeURIComponent(schema.plugin_id) + "?locale=" + encodeURIComponent(ctx.locale || "zh"),
            { values: got.values },
          );
          if (!ctx.alive()) return;
          status.textContent = t("plugin_settings_saved");
          if (updated && updated.plugin_id) card.replaceWith(pluginCard(view, updated, index));
        } catch (err) {
          if (!ctx.alive()) return;
          if (err && err.body && err.body.error && err.body.error.field_errors) {
            formView.applyServerErrors(err.body.error.field_errors);
          }
          status.textContent = kit.errorText(t, err);
        } finally {
          submit.disabled = false;
        }
      })());
    });
    card.appendChild(formView.node);
    return card;
  }

  /** 按需拉取已登记的独立插件 Settings（后端无此接口或无插件时静默跳过）。 */
  async function loadPluginSettings(view) {
    const { ctx, kit } = view;
    if (!ctx.loader || typeof ctx.loader.load !== "function") return;
    let res;
    try {
      res = await ctx.api.get("/v2/plugin-settings", { locale: ctx.locale || "zh" });
    } catch {
      return;
    }
    if (!ctx.alive()) return;
    const list = (res && Array.isArray(res.plugins)) ? res.plugins : [];
    if (list.length === 0) return;
    try {
      await ctx.loader.load("plugin-settings.js");
    } catch {
      return;
    }
    if (!ctx.alive() || !XV1.pluginSettings) return;
    const block = kit.section(ctx.doc, ctx.t("plugin_settings_title"), "plugin-settings");
    list.forEach((schema, i) => block.appendChild(pluginCard(view, schema, i)));
    if (view.pluginBlock && view.pluginBlock.parentNode) view.pluginBlock.replaceWith(block);
    else view.host.appendChild(block);
    view.pluginBlock = block;
  }

  /** 画全部：回调说明、已连的、连上新的、正本、搜索。 */
  function draw(view, data) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const list = kit.section(doc, t("me_page_connections"), "connections");
    const ul = kit.el(doc, "ul", "xv1-more-list");
    for (const item of data.connections || []) if (item.provider !== "search-key") ul.appendChild(connectionNode(view, item));
    if (!ul.children.length) list.appendChild(kit.el(doc, "p", "xv1-muted", t("me_conn_none")));
    const add = kit.el(doc, "div", "xv1-me-foot");
    const startStatus = kit.status(doc, "start-status");
    for (const provider of OAUTH) {
      const go = kit.button(doc, "xv1-button--primary", t("me_conn_connect_" + provider), "connect-" + provider);
      go.addEventListener("click", () => kit.report(start(view, provider, startStatus)));
      add.appendChild(go);
    }
    add.appendChild(startStatus);
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(view.status, view.actions);
    list.append(ul, add, foot);
    const parts = [list, primaryBlock(view, data), searchBlock(view, data.search)];
    if (view.callback === undefined) view.callback = callbackBlock(view, view.query, data);
    if (view.callback) parts.unshift(view.callback);
    if (view.pluginBlock) parts.push(view.pluginBlock);
    view.host.replaceChildren(...parts);
  }

  /** 重取并重画（办成、撤回之后）；状态行原样保留。 */
  async function reload(view) {
    try {
      const data = await view.ctx.api.get("/v2/connections");
      if (view.ctx.alive()) draw(view, data);
    } catch (err) {
      if (view.ctx.alive()) view.status.textContent = view.kit.errorText(view.ctx.t, err);
    }
  }

  /** 画连接页。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const data = await kit.load(ctx, host, () => ctx.api.get("/v2/connections"));
    if (!data || !ctx.alive()) return null;
    const view = { ctx, kit, host, query: ctx.route ? ctx.route.query : null, callback: undefined, pluginBlock: null };
    view.status = kit.status(ctx.doc);
    view.actions = kit.el(ctx.doc, "div", "xv1-me-actions");
    draw(view, data);
    kit.report(loadPluginSettings(view));
    return null;
  }

  XV1.mePages.connections = { mount, safeAuthorizeUrl };
})(globalThis);
