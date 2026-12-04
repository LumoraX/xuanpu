// 「我 · 名字与对外名义」：GET /v2/butler/profile 取 {name, outward_mode, outward_asked, onboarding}；
// PUT /v2/butler/profile {name?, outward_mode?} 只发改了的那几项（真接口多余字段 400、一项都没给也 400），
// 响应带 undo 列表（每项一个撤回句柄）。对外名义只能在三种取值里选，与 server/contexts/steward/domain/soul.py 的 OUTWARD_MODES 一致。
// 第二版（N8 稿第 5.9 节）：GET /v2/silence/settings 不是 404 时，名字块下面再画两块——
//   「署名会怎么写」：按名义下拉与主人的显示名列三句（主人批准的 / 按长期授权发的 / 你没回、我到点发的），
//     名义与署名身份的对应照 N1 的 server/contexts/outbound/domain/signature.py，文案经 XV1.v2.outbound.signLine；改下拉即重画，不发请求。
//   「久不回时」：开关与时长（1–168 整数小时，带五个快捷值；出界当场说明、不发），保存 PUT /v2/silence/settings 只带改了的项，
//     结果 data.pending_with_wait > 0 时说还有几件照原来的时间办，撤回句柄给「撤回」（撤回后重取）。
//   404（段关着）两块都不画，页面与第一版逐字相同。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  // 对外名义的取值与文案键（文案与对话里的「改名字提议」卡共用）
  const OUTWARD_MODES = [
    ["owner_confirmed_as_owner;grant_as_butler", "outward_confirmed_or_granted"],
    ["always_as_owner", "outward_always_as_owner"],
    ["always_as_butler", "outward_always_as_butler"],
  ];

  /** 和取回的资料比，改了哪几项；名字去掉首尾空白。 */
  function changes(view) {
    const body = {};
    const name = view.name.value.trim();
    if (name !== (view.current.name || "")) body.name = name;
    if (view.mode.value !== view.current.outward_mode) body.outward_mode = view.mode.value;
    return body;
  }

  /** 保存：名字不能空；没改什么就不发；办成说「已保存」，每个撤回句柄给一个撤回。 */
  async function saveProfile(view) {
    const { ctx, kit } = view;
    if (!view.name.value.trim()) { view.status.textContent = ctx.t("me_profile_required"); return; }
    const body = changes(view);
    if (Object.keys(body).length === 0) { view.status.textContent = ctx.t("me_profile_unchanged"); return; }
    view.save.disabled = true;
    view.status.textContent = ctx.t("more_submitting");
    view.actions.replaceChildren();
    try {
      const profile = await ctx.api.put("/v2/butler/profile", body);
      if (!ctx.alive()) return;
      fill(view, profile);
      view.status.textContent = ctx.t("me_saved");
      for (const undo of profile.undo || []) kit.undoButton(ctx, undo, view.status, view.actions, () => reload(view));
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
    } finally {
      view.save.disabled = false;
    }
  }

  /** 把取回的资料记下并填进控件；有署名预览就跟着重画。 */
  function fill(view, profile) {
    view.current = { name: profile.name || "", outward_mode: profile.outward_mode };
    view.name.value = view.current.name;
    view.mode.value = profile.outward_mode;
    if (view.preview) view.preview();
  }

  /** 撤回之后重取。 */
  async function reload(view) {
    try {
      const profile = await view.ctx.api.get("/v2/butler/profile");
      if (view.ctx.alive()) fill(view, profile);
    } catch (err) {
      if (view.ctx.alive()) view.status.textContent = view.kit.errorText(view.ctx.t, err);
    }
  }

  /** 对外名义的下拉框：三种取值，文字走文案。 */
  function modeSelect(doc, kit, t) {
    const select = kit.el(doc, "select", "xv1-select");
    select.setAttribute("name", "outward_mode");
    for (const [value, key] of OUTWARD_MODES) {
      const option = kit.el(doc, "option", null, t(key));
      option.setAttribute("value", value);
      select.append(option);
    }
    return select;
  }

  /** 画名字页。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const doc = ctx.doc;
    const profile = await kit.load(ctx, host, () => ctx.api.get("/v2/butler/profile"));
    if (!profile || !ctx.alive()) return null;
    const block = kit.section(doc, ctx.t("me_page_profile"), "profile");
    const name = kit.input(doc, "text", "name");
    name.setAttribute("maxlength", "20");
    const mode = modeSelect(doc, kit, ctx.t);
    const save = kit.button(doc, "xv1-button--primary", ctx.t("me_save"), "save");
    const status = kit.status(doc);
    const actions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(save, status, actions);
    block.append(
      kit.field(doc, "xv1-me-name", ctx.t("me_profile_name"), name),
      kit.el(doc, "p", "xv1-muted xv1-me-hint", ctx.t("me_profile_name_hint")),
      kit.field(doc, "xv1-me-outward", ctx.t("me_profile_outward"), mode),
      kit.el(doc, "p", "xv1-muted xv1-me-hint", ctx.t("me_profile_outward_hint")),
      foot);
    host.replaceChildren(block);
    const view = { ctx, kit, name, mode, save, status, actions, current: null, preview: null };
    fill(view, profile);
    save.addEventListener("click", () => kit.report(saveProfile(view)));
    await mountSecondVersion(host, view);
    return null;
  }

  // ---- 第二版：署名预览与久不回（见文件头） ----

  // 依据 × 对外名义 → 署名身份（N1 signature.py 的 _TABLE；久不回一律 butler_unconfirmed，不查表）
  const SIGN_AS = {
    owner_said: { "owner_confirmed_as_owner;grant_as_butler": "owner", always_as_owner: "owner", always_as_butler: "butler" },
    grant: { "owner_confirmed_as_owner;grant_as_butler": "butler", always_as_owner: "owner", always_as_butler: "butler" },
  };
  const QUICK_HOURS = [4, 12, 24, 48, 72];

  /** 署名预览一块：三句，按当前下拉的名义算；返回 [块, 重画函数]。 */
  function signatureBlock(view) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const block = kit.section(doc, t("v2_me_sign_title"), "signature");
    const list = kit.el(doc, "ul", "xv1-me-rows");
    list.setAttribute("data-role", "sign-preview");
    const name = (ctx.me && ctx.me.display_name) || "";
    const draw = () => {
      const outbound = XV1.v2.outbound;
      const signs = [
        ["owner_said", SIGN_AS.owner_said[view.mode.value] || "owner"],
        ["grant", SIGN_AS.grant[view.mode.value] || "butler"],
        ["silence_rule", "butler_unconfirmed"],
      ];
      list.replaceChildren(...signs.map(([basis, sign]) => {
        const item = kit.el(doc, "li", null, t("v2_me_sign_" + basis, { line: outbound.signLine(t, sign, name) }));
        item.setAttribute("data-sign", basis);
        return item;
      }));
    };
    block.append(kit.el(doc, "p", "xv1-muted xv1-me-hint", t("v2_me_sign_hint")), list);
    return [block, draw];
  }

  /** 时长框里的值：1–168 的整数给数，否则 null。 */
  function hoursValue(input) {
    const text = String(input.value).trim();
    if (!/^\d+$/.test(text)) return null;
    const hours = Number(text);
    return hours >= 1 && hours <= 168 ? hours : null;
  }

  /** 把久不回设置填进控件并记下。 */
  function fillSilence(sv, settings) {
    sv.current = { enabled: Boolean(settings.enabled), hours: settings.hours };
    sv.enabled.checked = sv.current.enabled;
    sv.hours.value = String(settings.hours);
  }

  /** 撤回之后重取久不回设置。 */
  async function reloadSilence(sv) {
    try {
      const settings = await sv.ctx.api.get("/v2/silence/settings");
      if (sv.ctx.alive()) fillSilence(sv, settings);
    } catch (err) {
      if (sv.ctx.alive()) sv.status.textContent = sv.kit.errorText(sv.ctx.t, err);
    }
  }

  /** 保存久不回设置：出界当场说、不发；没改不发；只带改了的项。 */
  async function saveSilence(sv) {
    const { ctx, kit } = sv;
    const t = ctx.t;
    sv.pending.replaceChildren();
    const hours = hoursValue(sv.hours);
    if (hours === null) { sv.status.textContent = t("v2_me_silence_hours_range"); return; }
    const body = {};
    if (sv.enabled.checked !== sv.current.enabled) body.enabled = sv.enabled.checked;
    if (hours !== sv.current.hours) body.hours = hours;
    if (Object.keys(body).length === 0) { sv.status.textContent = t("me_profile_unchanged"); return; }
    sv.save.disabled = true;
    sv.status.textContent = t("more_submitting");
    sv.actions.replaceChildren();
    try {
      const result = await ctx.api.put("/v2/silence/settings", body);
      if (!ctx.alive()) return;
      const ok = kit.showResult(ctx, sv.status, sv.actions, result, { okText: t("me_saved"), onUndone: () => reloadSilence(sv) });
      if (!ok) return;
      fillSilence(sv, result.data);
      const waiting = Number(result.data.pending_with_wait) || 0;
      if (waiting > 0) {
        const line = kit.el(ctx.doc, "p", "xv1-muted xv1-me-hint", t("v2_me_silence_pending", { count: waiting }));
        line.setAttribute("data-role", "silence-pending");
        sv.pending.append(line);
      }
    } catch (err) {
      if (ctx.alive()) sv.status.textContent = kit.errorText(t, err);
    } finally {
      sv.save.disabled = false;
    }
  }

  /** 时长的五个快捷值：点了只填框，不发请求。 */
  function quickButtons(sv) {
    const { ctx, kit } = sv;
    const group = kit.el(ctx.doc, "div", "xv1-me-actions");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", ctx.t("v2_me_silence_quick"));
    for (const hours of QUICK_HOURS) {
      const node = kit.button(ctx.doc, "xv1-button--quiet", ctx.t("v2_me_silence_hours_n", { hours }));
      node.setAttribute("data-hours", String(hours));
      node.addEventListener("click", () => { sv.hours.value = String(hours); sv.status.textContent = ""; });
      group.append(node);
    }
    return group;
  }

  /** 久不回一块（见文件头）。 */
  function silenceBlock(ctx, kit, settings) {
    const { doc, t } = ctx;
    const block = kit.section(doc, t("v2_me_silence_title"), "silence");
    const enabled = kit.input(doc, "checkbox", "enabled");
    enabled.className = "xv1-check";
    const hours = kit.input(doc, "number", "hours");
    for (const [attr, value] of [["min", "1"], ["max", "168"], ["step", "1"], ["inputmode", "numeric"]]) hours.setAttribute(attr, value);
    const sv = {
      ctx, kit, enabled, hours, current: null,
      save: kit.button(doc, "xv1-button--primary", t("me_save"), "silence-save"),
      status: kit.status(doc, "silence-status"),
      actions: kit.el(doc, "div", "xv1-me-actions"),
      pending: kit.el(doc, "div"),
    };
    fillSilence(sv, settings);
    sv.save.addEventListener("click", () => kit.report(saveSilence(sv)));
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(sv.save, sv.status, sv.actions);
    block.append(
      kit.field(doc, "xv1-me-silence-enabled", t("v2_me_silence_enabled"), enabled),
      kit.field(doc, "xv1-me-silence-hours", t("v2_me_silence_hours"), hours),
      quickButtons(sv),
      kit.el(doc, "p", "xv1-muted xv1-me-hint", t("v2_me_silence_hint")),
      foot, sv.pending);
    return block;
  }

  /** 第二版两块：取久不回设置，404 什么也不画；别的错误在久不回块里说明，署名预览照画。 */
  async function mountSecondVersion(host, view) {
    const { ctx, kit } = view;
    let settings = null;
    let failure = null;
    try {
      settings = await ctx.api.get("/v2/silence/settings");
    } catch (err) {
      if (err instanceof XV1.ApiError && err.status === 404) return;
      failure = err;
    }
    if (!ctx.alive() || !XV1.v2 || !XV1.v2.outbound) return;
    const [signature, draw] = signatureBlock(view);
    view.preview = draw;
    draw();
    view.mode.addEventListener("change", draw);
    view.mode.addEventListener("input", draw);
    let silence;
    if (failure) {
      silence = kit.section(ctx.doc, ctx.t("v2_me_silence_title"), "silence");
      silence.append(kit.el(ctx.doc, "p", "xv1-error", ctx.t("me_load_failed") + " " + kit.errorText(ctx.t, failure)));
    } else {
      silence = silenceBlock(ctx, kit, settings);
    }
    host.append(signature, silence);
  }

  XV1.mePages.profile = { mount };
})(globalThis);
