// 「我 · 通知」：GET /v2/notifications/settings 取晨报时间、静默起止、每日次数（以及能用时的邮件、飞书自发开关）；
// PUT /v2/notifications/settings 只发改了的那几项；422 invalid_settings / nothing_to_change、409 self_message_unavailable 显示服务端的话。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  const TIMES = ["brief_time", "quiet_start", "quiet_end"];
  // 开关与它的「能不能用」：不能用时不画
  const TOGGLES = [["email_enabled", "email_available"], ["self_message_enabled", "self_message_available"]];
  const LIMIT = /^\d{1,2}$/;

  /** 把设置填进控件，记下作为比较「改了什么」的底。 */
  function fill(view, settings) {
    view.base = settings;
    for (const key of TIMES) view.inputs[key].value = settings[key] || "";
    view.inputs.daily_limit.value = String(settings.daily_limit);
    for (const [key, available] of TOGGLES) {
      view.rows[key].hidden = !settings[available];
      view.inputs[key].checked = Boolean(settings[key]);
    }
    view.remaining.textContent = view.ctx.t("me_notify_remaining", { count: settings.remaining_today });
  }

  /** 改了的几项；每日次数不是 0–99 的整数时给 error。 */
  function changes(view) {
    const out = {};
    for (const key of TIMES) { const v = view.inputs[key].value.trim(); if (v !== (view.base[key] || "")) out[key] = v; }
    const raw = view.inputs.daily_limit.value.trim();
    if (!LIMIT.test(raw)) return { error: view.ctx.t("me_notify_limit_invalid") };
    if (Number(raw) !== view.base.daily_limit) out.daily_limit = Number(raw);
    for (const [key, available] of TOGGLES) {
      if (!view.base[available]) continue;
      const on = Boolean(view.inputs[key].checked);
      if (on !== Boolean(view.base[key])) out[key] = on;
    }
    return { body: out };
  }

  /** 保存：没改就不发；办成填回新设置并给撤回。 */
  async function saveSettings(view) {
    const { ctx, kit } = view;
    const got = changes(view);
    if (got.error) { view.status.textContent = got.error; return; }
    if (Object.keys(got.body).length === 0) { view.status.textContent = ctx.t("me_notify_nothing"); return; }
    view.status.textContent = ctx.t("more_submitting");
    view.actions.replaceChildren();
    try {
      const settings = await ctx.api.put("/v2/notifications/settings", got.body);
      if (!ctx.alive()) return;
      fill(view, settings);
      view.status.textContent = ctx.t("me_saved");
      kit.undoButton(ctx, settings.undo, view.status, view.actions, () => reload(view));
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
    }
  }

  /** 撤回之后重取。 */
  async function reload(view) {
    try {
      const settings = await view.ctx.api.get("/v2/notifications/settings");
      if (view.ctx.alive()) fill(view, settings);
    } catch (err) {
      if (view.ctx.alive()) view.status.textContent = view.kit.errorText(view.ctx.t, err);
    }
  }

  /** 搭表单：三个时间、每日次数、两个开关。 */
  function build(view) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const form = kit.el(doc, "form", "xv1-form xv1-me-form");
    form.setAttribute("data-role", "notify-form");
    form.setAttribute("novalidate", "");
    for (const key of TIMES) {
      view.inputs[key] = kit.input(doc, "time", key);
      form.appendChild(kit.field(doc, "xv1-me-notify-" + key, t("me_notify_" + key), view.inputs[key]));
    }
    view.inputs.daily_limit = kit.input(doc, "number", "daily_limit");
    view.inputs.daily_limit.setAttribute("min", "0");
    view.inputs.daily_limit.setAttribute("max", "20");
    form.appendChild(kit.field(doc, "xv1-me-notify-daily-limit", t("me_notify_daily_limit"), view.inputs.daily_limit));
    for (const [key] of TOGGLES) {
      const box = kit.input(doc, "checkbox", key);
      box.className = "xv1-check";
      view.inputs[key] = box;
      const row = kit.field(doc, "xv1-me-notify-" + key, t("me_notify_" + key), box);
      row.classList.add("xv1-field--check");
      view.rows[key] = row;
      form.appendChild(row);
    }
    view.remaining = kit.el(doc, "p", "xv1-muted xv1-me-hint");
    const submit = kit.button(doc, "xv1-button--primary", t("me_save"), "save", "submit");
    view.status = kit.status(doc);
    view.actions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(submit, view.status, view.actions);
    form.append(view.remaining, foot);
    form.addEventListener("submit", event => {
      event.preventDefault();
      kit.report(saveSettings(view));
    });
    return form;
  }

  /** 画通知页。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const settings = await kit.load(ctx, host, () => ctx.api.get("/v2/notifications/settings"));
    if (!settings || !ctx.alive()) return null;
    const view = { ctx, kit, inputs: {}, rows: {}, base: null };
    const block = kit.section(ctx.doc, ctx.t("me_page_notifications"), "notifications");
    block.append(kit.el(ctx.doc, "p", "xv1-muted", ctx.t("me_notify_hint")), build(view));
    host.replaceChildren(block);
    fill(view, settings);
    return null;
  }

  XV1.mePages.notifications = { mount };
})(globalThis);
