// 「我 · 模型密钥」：GET /v2/models/provider 显示当前配置（只有密钥末四位提示）；表单 PUT /v2/models/key。
// 密钥只写不回显：读出后立即清空输入框，原文只在这一次请求的局部变量里，不进任何模块状态、DOM 或本机存储。
// 办成后 reloadMe() 重取 /v2/me，概览顶部的「去设模型密钥」随之收起。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  const PROVIDERS = ["openai", "openai_compatible"];
  const TIERS = ["fast", "balanced", "deep"];

  /** 当前配置的几行：服务商、档位到模型、密钥提示、地址主机。 */
  function drawInfo(view, info) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const rows = [];
    const line = (label, value, role) => {
      const node = kit.el(doc, "div", "xv1-me-row");
      node.setAttribute("data-role", role);
      node.append(kit.el(doc, "span", "xv1-muted", label), kit.el(doc, "span", null, value));
      rows.push(node);
    };
    if (!info.configured) {
      view.info.replaceChildren(kit.el(doc, "p", "xv1-muted", t("me_key_not_configured")));
      return;
    }
    line(t("me_key_provider"), String(info.display_name || info.provider || ""), "provider");
    for (const tier of TIERS) if (info.models && info.models[tier]) line(t("me_key_model_" + tier), String(info.models[tier]), "model-" + tier);
    if (info.key_hint) line(t("me_key_hint"), String(info.key_hint), "key-hint");
    if (info.base_url_host) line(t("me_key_base_url_host"), String(info.base_url_host), "base-url-host");
    view.info.replaceChildren(...rows);
    if (PROVIDERS.includes(info.provider)) view.provider.value = info.provider;
  }

  /** 密钥错误的说法：key_invalid 用本地文案「密钥无效」，其余用服务端的话并附错误码。 */
  function keyError(view, err) {
    const t = view.ctx.t;
    if (err instanceof XV1.ApiError && err.code === "key_invalid") return t("me_key_invalid");
    if (err instanceof XV1.ApiError) return err.message + " (" + err.code + ")";
    return view.kit.errorText(t, err);
  }

  /** 收集请求体并立刻清空密钥框；密钥留空时不发（服务端沿用已存的那把）。 */
  function takeBody(view) {
    const body = { provider: view.provider.value };
    const key = view.key.value;
    view.key.value = "";
    if (key.trim() !== "") body.api_key = key.trim();
    const baseUrl = view.baseUrl.value.trim();
    if (baseUrl !== "") body.base_url = baseUrl;
    const models = {};
    for (const tier of TIERS) { const v = view.models[tier].value.trim(); if (v) models[tier] = v; }
    if (Object.keys(models).length) body.models = models;
    return body;
  }

  /** 提交：PUT /v2/models/key；办成画新配置、给撤回、重取 me。 */
  async function submitKey(view) {
    const { ctx, kit } = view;
    view.submit.disabled = true;
    view.status.textContent = ctx.t("me_key_checking");
    view.actions.replaceChildren();
    let info;
    try {
      info = await ctx.api.put("/v2/models/key", takeBody(view));
    } catch (err) {
      if (ctx.alive()) view.status.textContent = keyError(view, err);
      return;
    } finally {
      view.submit.disabled = false;
    }
    if (!ctx.alive()) return;
    drawInfo(view, info);
    view.status.textContent = ctx.t("me_key_saved");
    kit.undoButton(ctx, info.undo, view.status, view.actions, () => afterUndo(view));
    if (ctx.reloadMe) await ctx.reloadMe();
  }

  /** 撤回之后：重取配置与 me。 */
  async function afterUndo(view) {
    const { ctx } = view;
    try {
      const info = await ctx.api.get("/v2/models/provider");
      if (ctx.alive()) drawInfo(view, info);
      if (ctx.reloadMe) await ctx.reloadMe();
    } catch (err) {
      if (ctx.alive()) view.status.textContent = view.kit.errorText(ctx.t, err);
    }
  }

  /** 表单：服务商、密钥（password）、兼容服务的地址、三档模型名（选填）。 */
  function keyForm(view) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const form = kit.el(doc, "form", "xv1-form xv1-me-form");
    form.setAttribute("data-role", "key-form");
    form.setAttribute("novalidate", "");
    form.setAttribute("autocomplete", "off");
    view.provider = kit.el(doc, "select", "xv1-select");
    view.provider.setAttribute("name", "provider");
    for (const p of PROVIDERS) {
      const option = kit.el(doc, "option", null, t("me_key_provider_" + p));
      option.setAttribute("value", p);
      view.provider.appendChild(option);
    }
    view.key = kit.input(doc, "password", "api_key");
    view.key.setAttribute("autocomplete", "new-password");
    view.baseUrl = kit.input(doc, "url", "base_url");
    view.baseUrl.setAttribute("placeholder", "https://");
    form.append(kit.field(doc, "xv1-me-key-provider", t("me_key_provider"), view.provider), kit.field(doc, "xv1-me-key", t("me_key_label"), view.key),
      kit.field(doc, "xv1-me-key-base-url", t("me_key_base_url"), view.baseUrl));
    view.models = {};
    for (const tier of TIERS) {
      view.models[tier] = kit.input(doc, "text", "model_" + tier);
      form.appendChild(kit.field(doc, "xv1-me-key-model-" + tier, t("me_key_model_" + tier), view.models[tier]));
    }
    view.submit = kit.button(doc, "xv1-button--primary", t("me_key_submit"), "submit-key", "submit");
    view.status = kit.status(doc);
    view.actions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(view.submit, view.status, view.actions);
    form.append(kit.el(doc, "p", "xv1-muted xv1-me-hint", t("me_key_write_only")), foot);
    form.addEventListener("submit", event => {
      event.preventDefault();
      kit.report(submitKey(view));
    });
    return form;
  }

  /** 画密钥页。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const info = await kit.load(ctx, host, () => ctx.api.get("/v2/models/provider"));
    if (!info || !ctx.alive()) return null;
    const view = { ctx, kit };
    const block = kit.section(ctx.doc, ctx.t("me_page_model_key"), "model-key");
    view.info = kit.el(ctx.doc, "div", "xv1-me-rows");
    view.info.setAttribute("data-role", "provider-info");
    block.append(view.info, keyForm(view));
    host.replaceChildren(block);
    drawInfo(view, info);
    return null;
  }

  XV1.mePages["model-key"] = { mount };
})(globalThis);
