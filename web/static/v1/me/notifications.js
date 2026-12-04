// 「我 · 通知」：GET /v2/notifications/settings 取晨报时间、静默起止、每日次数（以及能用时的邮件、飞书自发开关）；
// PUT /v2/notifications/settings 只发改了的那几项；422 invalid_settings / nothing_to_change、409 self_message_unavailable 显示服务端的话。
// 第二版推送（N6）开着时设置里多 push_enabled / push_available / push_devices：总开关进同一个表单，表单下面多一块
// 「浏览器推送」（这台能不能收、按钮、设备列表）。设置里没有这几个键时与第一版一模一样，不发任何推送的请求。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  const TIMES = ["brief_time", "quiet_start", "quiet_end"];
  // 开关与它的「能不能用」：不能用时不画
  const TOGGLES = [["email_enabled", "email_available"], ["self_message_enabled", "self_message_available"],
    ["push_enabled", "push_available"]];
  const LIMIT = /^\d{1,2}$/;

  /** 把设置填进控件，记下作为比较「改了什么」的底。 */
  function fill(view, settings) {
    view.base = settings;
    for (const key of TIMES) view.inputs[key].value = settings[key] || "";
    view.inputs.daily_limit.value = String(settings.daily_limit);
    for (const [key, available] of TOGGLES) {
      if (!view.rows[key]) continue;
      view.rows[key].hidden = !settings[available];
      view.inputs[key].checked = Boolean(settings[key]);
    }
    view.remaining.textContent = view.ctx.t("me_notify_remaining", { count: settings.remaining_today });
  }

  /** 推送生效没有：设置里有 push_available 这个键（值可能是假：服务端还没就绪）。 */
  function pushActive(settings) {
    return Object.prototype.hasOwnProperty.call(settings, "push_available");
  }

  /** 设备列表的一行：名字、「这台」标记、删掉按钮。 */
  function deviceRow(view, item, mine) {
    const { ctx, kit } = view;
    const li = kit.el(ctx.doc, "li", "xv1-me-device");
    li.setAttribute("data-device", item.id);
    li.appendChild(kit.el(ctx.doc, "span", null, item.ua_hint || ctx.t("push_unknown_device")));
    if (item.id === mine) li.appendChild(kit.el(ctx.doc, "span", "xv1-muted", " · " + ctx.t("push_this_device")));
    const remove = kit.button(ctx.doc, null, ctx.t("push_remove"), "push-remove");
    remove.addEventListener("click", () => kit.report(removeDevice(view, item.id, mine)));
    li.appendChild(remove);
    return li;
  }

  /** 删一台，删完重画。 */
  async function removeDevice(view, id, mine) {
    try {
      await XV1.push.removeDevice(view.ctx.api, id, mine);
      if (!view.ctx.alive()) return;
      await drawPush(view);
      view.pushStatus.textContent = view.ctx.t("push_removed");
    } catch (err) {
      if (view.ctx.alive()) view.pushStatus.textContent = view.kit.errorText(view.ctx.t, err);
    }
  }

  /** 点「在这台设备上收推送」：权限只在这里请求（XV1.push.enable 第一步就是 requestPermission）。 */
  async function enablePush(view) {
    const { ctx } = view;
    view.pushStatus.textContent = ctx.t("push_enabling");
    try {
      const got = await XV1.push.enable(ctx.api);
      if (!ctx.alive()) return;
      await drawPush(view);
      view.pushStatus.textContent = ctx.t(got.ok ? "push_on_here" : "push_not_granted");
    } catch (err) {
      if (ctx.alive()) view.pushStatus.textContent = view.kit.errorText(ctx.t, err);
    }
  }

  /** 画「浏览器推送」一块：这台不能收就只说为什么；能收就给按钮（这台还没订时）与设备列表。 */
  async function drawPush(view) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const state = XV1.push.state(view.base);
    view.pushBody.replaceChildren();
    if (state !== "ready") {
      view.pushBody.appendChild(kit.el(doc, "p", "xv1-muted", t("push_state_" + state)));
      return;
    }
    let mine = await XV1.push.syncKey(ctx.api);
    let data = await ctx.api.get("/v2/push/subscriptions");
    if (mine && !data.subscriptions.some(item => item.id === mine)) {
      // 浏览器还订着、服务端却没有这台：重新登记，免得页面说「在收」其实收不到
      mine = await XV1.push.reattach(ctx.api);
      data = await ctx.api.get("/v2/push/subscriptions");
    }
    if (!ctx.alive()) return;
    if (mine) {
      view.pushBody.appendChild(kit.el(doc, "p", null, t("push_on_here")));
    } else {
      const button = kit.button(doc, "xv1-button--primary", t("push_enable"), "push-enable");
      button.addEventListener("click", () => kit.report(enablePush(view)));
      view.pushBody.appendChild(button);
    }
    view.pushBody.appendChild(kit.el(doc, "h3", null, t("push_devices")));
    if (!data.subscriptions.length) {
      view.pushBody.appendChild(kit.el(doc, "p", "xv1-muted", t("push_no_devices")));
      return;
    }
    const list = kit.el(doc, "ul", "xv1-me-devices");
    for (const item of data.subscriptions) list.appendChild(deviceRow(view, item, mine));
    view.pushBody.appendChild(list);
  }

  /** 「浏览器推送」一块的外壳。 */
  function pushBlock(view) {
    const { ctx, kit } = view;
    const block = kit.section(ctx.doc, ctx.t("push_title"), "push");
    view.pushBody = kit.el(ctx.doc, "div", "xv1-me-push");
    view.pushStatus = kit.status(ctx.doc, "push-status");
    block.append(kit.el(ctx.doc, "p", "xv1-muted", ctx.t("push_hint")), view.pushBody, view.pushStatus);
    return block;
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

  /** 搭表单：三个时间、每日次数、开关（设置里没有那项「能不能用」的键就不搭，推送不生效时同第一版）。 */
  function build(view, settings) {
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
    for (const [key, available] of TOGGLES) {
      if (!Object.prototype.hasOwnProperty.call(settings, available)) continue;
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
    block.append(kit.el(ctx.doc, "p", "xv1-muted", ctx.t("me_notify_hint")), build(view, settings));
    host.replaceChildren(block);
    fill(view, settings);
    if (pushActive(settings)) {
      host.appendChild(pushBlock(view));
      try {
        await drawPush(view);
      } catch (err) {
        if (ctx.alive()) view.pushStatus.textContent = kit.errorText(ctx.t, err);
      }
    }
    return null;
  }

  XV1.mePages.notifications = { mount };
})(globalThis);
