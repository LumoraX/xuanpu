// 「我 · 名字与对外名义」：GET /v2/butler/profile 取 {name, outward_mode, outward_asked, onboarding}；
// PUT /v2/butler/profile {name?, outward_mode?} 只发改了的那几项（真接口多余字段 400、一项都没给也 400），
// 响应带 undo 列表（每项一个撤回句柄）。对外名义只能在三种取值里选，与 server/contexts/steward/domain/soul.py 的 OUTWARD_MODES 一致。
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

  /** 把取回的资料记下并填进控件。 */
  function fill(view, profile) {
    view.current = { name: profile.name || "", outward_mode: profile.outward_mode };
    view.name.value = view.current.name;
    view.mode.value = profile.outward_mode;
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
    const view = { ctx, kit, name, mode, save, status, actions, current: null };
    fill(view, profile);
    save.addEventListener("click", () => kit.report(saveProfile(view)));
    return null;
  }

  XV1.mePages.profile = { mount };
})(globalThis);
