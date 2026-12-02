// 「我 · 名字与对外名义」：GET /v2/butler/profile 取管家的名字与对外名义，PUT /v2/butler/profile {name, public_name} 保存。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};

  /** 保存：两样都要填；办成说「已保存」，响应带 undo 时给撤回。 */
  async function saveProfile(view) {
    const { ctx, kit } = view;
    const name = view.name.value.trim();
    const publicName = view.publicName.value.trim();
    if (!name || !publicName) { view.status.textContent = ctx.t("me_profile_required"); return; }
    view.save.disabled = true;
    view.status.textContent = ctx.t("more_submitting");
    view.actions.replaceChildren();
    try {
      const profile = await ctx.api.put("/v2/butler/profile", { name, public_name: publicName });
      if (!ctx.alive()) return;
      fill(view, profile);
      view.status.textContent = ctx.t("me_saved");
      kit.undoButton(ctx, profile.undo, view.status, view.actions, () => reload(view));
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
    } finally {
      view.save.disabled = false;
    }
  }

  /** 把取回的名字填进输入框。 */
  function fill(view, profile) {
    view.name.value = profile.name || "";
    view.publicName.value = profile.public_name || "";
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

  /** 画名字页。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const doc = ctx.doc;
    const profile = await kit.load(ctx, host, () => ctx.api.get("/v2/butler/profile"));
    if (!profile || !ctx.alive()) return null;
    const block = kit.section(doc, ctx.t("me_page_profile"), "profile");
    const name = kit.input(doc, "text", "name");
    const publicName = kit.input(doc, "text", "public_name");
    const save = kit.button(doc, "xv1-button--primary", ctx.t("me_save"), "save");
    const status = kit.status(doc);
    const actions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(save, status, actions);
    block.append(
      kit.field(doc, "xv1-me-name", ctx.t("me_profile_name"), name),
      kit.el(doc, "p", "xv1-muted xv1-me-hint", ctx.t("me_profile_name_hint")),
      kit.field(doc, "xv1-me-public-name", ctx.t("me_profile_public_name"), publicName),
      kit.el(doc, "p", "xv1-muted xv1-me-hint", ctx.t("me_profile_public_name_hint")),
      foot);
    host.replaceChildren(block);
    const view = { ctx, kit, name, publicName, save, status, actions };
    fill(view, profile);
    save.addEventListener("click", () => kit.report(saveProfile(view)));
    return null;
  }

  XV1.mePages.profile = { mount };
})(globalThis);
