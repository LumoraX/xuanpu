// 「我 · 用量与月上限」：GET /v2/usage?month=YYYY-MM 看一个月的用量（可前后翻月）；
// PUT /v2/usage/cap {amount, unit, near_ratio?} 设或改月上限，amount 为 null 即去掉；422 invalid_cap、409 cap_refused 显示服务端的话。
// 金额与比例由服务端以字符串给回，原样显示，不在页面里换算。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;
  const PURPOSES = ["owner_task", "proactive", "verification", "artisan", "onboarding", "indexing"];
  const UNITS = ["usd", "tokens"];

  /** 前后挪一个月：YYYY-MM 加 step（±1）。 */
  function shiftMonth(month, step) {
    const [y, m] = month.split("-").map(Number);
    const index = y * 12 + (m - 1) + step;
    return String(Math.floor(index / 12)) + "-" + String((index % 12) + 1).padStart(2, "0");
  }

  /** 一个金额（字符串原样）按单位说出来。 */
  function amountText(t, amount, unit) {
    return t(unit === "tokens" ? "me_usage_amount_tokens" : "me_usage_amount_usd", { amount: String(amount) });
  }

  /** 一行「名字：值」。 */
  function row(kit, doc, label, value, role) {
    const dl = kit.el(doc, "div", "xv1-me-row");
    if (role) dl.setAttribute("data-role", role);
    dl.append(kit.el(doc, "span", "xv1-muted", label), kit.el(doc, "span", null, value));
    return dl;
  }

  /** 一组用量数：费用估计、调用次数、输入与输出的 token。 */
  function totalsText(t, n) {
    return t("me_usage_totals", { cost: amountText(t, n.cost_estimate, "usd"), calls: n.calls, input: n.input_tokens, output: n.output_tokens });
  }

  /** 画这个月的用量与上限。 */
  function drawUsage(view, usage) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    view.month = usage.month;
    view.cap = usage.cap && usage.cap.amount !== null && usage.cap.amount !== undefined ? usage.cap : null;
    view.monthLabel.textContent = usage.month;
    const parts = [
      row(kit, doc, t("me_usage_state"), t("me_usage_state_" + usage.state), "state"),
      row(kit, doc, t("me_usage_total"), totalsText(t, usage.totals), "totals"),
      row(kit, doc, t("me_usage_cap"), view.cap ? t("me_usage_cap_value", { amount: amountText(t, view.cap.amount, view.cap.unit), ratio: view.cap.near_ratio }) : t("me_usage_no_cap"), "cap"),
    ];
    const purposes = kit.el(doc, "div", "xv1-me-rows");
    purposes.setAttribute("data-role", "by-purpose");
    for (const key of PURPOSES) if (usage.by_purpose && usage.by_purpose[key]) purposes.appendChild(row(kit, doc, t("me_usage_purpose_" + key), totalsText(t, usage.by_purpose[key])));
    parts.push(kit.el(doc, "h3", null, t("me_usage_by_purpose")), purposes);
    if (usage.search) parts.push(row(kit, doc, t("me_usage_search"), t("me_usage_search_value", { calls: usage.search.calls, cost: amountText(t, usage.search.cost_estimate, "usd") }), "search"));
    if (usage.priced === false) parts.push(kit.el(doc, "p", "xv1-muted", t("me_usage_unpriced")));
    if (usage.timezone) parts.push(kit.el(doc, "p", "xv1-muted xv1-me-hint", t("me_usage_timezone", { timezone: usage.timezone })));
    view.body.replaceChildren(...parts);
    view.remove.hidden = !view.cap;
    if (view.cap) view.unit.value = view.cap.unit;
  }

  /** 取一个月（不给就是服务端的当月）。 */
  async function loadMonth(view, month) {
    const { ctx, kit } = view;
    view.body.replaceChildren(kit.el(ctx.doc, "p", "xv1-muted", ctx.t("loading")));
    try {
      const usage = await ctx.api.get("/v2/usage", month ? { month } : null);
      if (ctx.alive()) drawUsage(view, usage);
    } catch (err) {
      if (ctx.alive()) view.body.replaceChildren(kit.el(ctx.doc, "p", "xv1-error", kit.errorText(ctx.t, err)));
    }
  }

  /** 读上限表单：金额必须是正数；比例选填，填了要在 0 与 1 之间（服务端再校验一次）。 */
  function readCap(view) {
    const t = view.ctx.t;
    const amount = Number(view.amount.value.trim());
    if (view.amount.value.trim() === "" || !Number.isFinite(amount)) return { error: t("me_usage_cap_amount_invalid") };
    const body = { amount, unit: view.unit.value };
    const ratioRaw = view.ratio.value.trim();
    if (ratioRaw !== "") {
      const ratio = Number(ratioRaw);
      if (!Number.isFinite(ratio)) return { error: t("me_usage_cap_ratio_invalid") };
      body.near_ratio = ratio;
    }
    return { body };
  }

  /** PUT /v2/usage/cap：办成给撤回并重取这个月；没办成显示服务端的话。 */
  async function putCap(view, body) {
    const { ctx, kit } = view;
    view.status.textContent = ctx.t("more_submitting");
    view.actions.replaceChildren();
    try {
      const res = await ctx.api.put("/v2/usage/cap", body);
      if (!ctx.alive()) return;
      view.status.textContent = ctx.t(body.amount === null ? "me_usage_cap_removed" : "me_saved");
      kit.undoButton(ctx, res.undo, view.status, view.actions, () => loadMonth(view, view.month));
      view.amount.value = "";
      view.ratio.value = "";
      await loadMonth(view, view.month);
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
    }
  }

  /** 上限表单：金额、单位、提醒比例；「设上限」与「去掉上限」。 */
  function capForm(view) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const form = kit.el(doc, "form", "xv1-form xv1-me-form");
    form.setAttribute("data-role", "cap-form");
    form.setAttribute("novalidate", "");
    view.amount = kit.input(doc, "text", "amount");
    view.amount.setAttribute("inputmode", "decimal");
    view.unit = kit.el(doc, "select", "xv1-select");
    view.unit.setAttribute("name", "unit");
    for (const unit of UNITS) {
      const option = kit.el(doc, "option", null, t("me_usage_unit_" + unit));
      option.setAttribute("value", unit);
      view.unit.appendChild(option);
    }
    view.ratio = kit.input(doc, "text", "near_ratio");
    view.ratio.setAttribute("inputmode", "decimal");
    view.ratio.setAttribute("placeholder", "0.8");
    const submit = kit.button(doc, "xv1-button--primary", t("me_usage_cap_set"), "set-cap", "submit");
    view.remove = kit.button(doc, null, t("me_usage_cap_remove"), "remove-cap");
    view.status = kit.status(doc);
    view.actions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(submit, view.remove, view.status, view.actions);
    form.append(kit.field(doc, "xv1-me-cap-amount", t("me_usage_cap_amount"), view.amount), kit.field(doc, "xv1-me-cap-unit", t("me_usage_cap_unit"), view.unit),
      kit.field(doc, "xv1-me-cap-ratio", t("me_usage_cap_ratio"), view.ratio), foot);
    form.addEventListener("submit", event => {
      event.preventDefault();
      const got = readCap(view);
      if (got.error) { view.status.textContent = got.error; return; }
      kit.report(putCap(view, got.body));
    });
    view.remove.addEventListener("click", () => kit.report(putCap(view, { amount: null, unit: view.cap ? view.cap.unit : view.unit.value })));
    return form;
  }

  /** 画用量页：月份切换、这个月的数、上限表单。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const doc = ctx.doc;
    const asked = ctx.route && ctx.route.query && MONTH.test(ctx.route.query.month || "") ? ctx.route.query.month : null;
    const view = { ctx, kit, month: asked, cap: null };
    const block = kit.section(doc, ctx.t("me_page_usage"), "usage");
    const nav = kit.el(doc, "div", "xv1-me-month");
    const prev = kit.button(doc, "xv1-button--quiet", ctx.t("me_usage_prev"), "prev-month");
    const next = kit.button(doc, "xv1-button--quiet", ctx.t("me_usage_next"), "next-month");
    view.monthLabel = kit.el(doc, "strong", null, asked || "");
    view.monthLabel.setAttribute("data-role", "month");
    nav.append(prev, view.monthLabel, next);
    view.body = kit.el(doc, "div", "xv1-me-rows");
    const capBlock = kit.section(doc, ctx.t("me_usage_cap_title"), "cap");
    capBlock.appendChild(capForm(view));
    block.append(nav, view.body);
    host.replaceChildren(block, capBlock);
    prev.addEventListener("click", () => { if (view.month) kit.report(loadMonth(view, shiftMonth(view.month, -1))); });
    next.addEventListener("click", () => { if (view.month) kit.report(loadMonth(view, shiftMonth(view.month, 1))); });
    await loadMonth(view, asked);
    return null;
  }

  XV1.mePages.usage = { mount, shiftMonth };
})(globalThis);
