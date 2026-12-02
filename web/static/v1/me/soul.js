// 「我 · 魂」：GET /v2/soul 显示魂的文字与版本；PUT /v2/soul {text} 保存（可撤回）；
// 「恢复默认」二次确认后 POST /v2/commands/steward.reset_soul——这是第一版页面代码里唯一写明的具体命令名（静态检查列为例外），
// 因为魂没有专门的「恢复默认」接口，恢复默认就是这条命令（W0b 第 9 节）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  const RESET_COMMAND = "steward.reset_soul";

  /** 版本一行：版本号，默认魂另加一句。 */
  function versionText(t, soul) {
    const line = t("me_soul_version", { version: soul.version });
    return soul.is_default ? line + " " + t("me_soul_is_default") : line;
  }

  /** 保存：PUT /v2/soul {text}；办成更新版本并给撤回。 */
  async function saveSoul(view) {
    const { ctx, kit } = view;
    const text = view.textarea.value;
    if (text.trim() === "") { view.status.textContent = ctx.t("me_soul_empty"); return; }
    view.save.disabled = true;
    view.status.textContent = ctx.t("more_submitting");
    view.actions.replaceChildren();
    try {
      const soul = await ctx.api.put("/v2/soul", { text });
      if (!ctx.alive()) return;
      view.version.textContent = versionText(ctx.t, soul);
      view.status.textContent = ctx.t("me_saved");
      kit.undoButton(ctx, soul.undo, view.status, view.actions, () => reload(view));
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
    } finally {
      view.save.disabled = false;
    }
  }

  /** 恢复默认：二次确认之后发恢复默认的命令，结果按 CommandResult 画。 */
  async function reset(view) {
    const { ctx, kit } = view;
    view.status.textContent = ctx.t("more_submitting");
    let result;
    try {
      result = await ctx.api.post("/v2/commands/" + RESET_COMMAND, { confirm: true });
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
      return;
    }
    if (!ctx.alive()) return;
    if (kit.showResult(ctx, view.status, view.actions, result, { onUndone: () => reload(view) })) await refill(view);
  }

  /** 重新取魂并填回输入框与版本（恢复默认、撤回之后）。 */
  async function refill(view) {
    const soul = await view.ctx.api.get("/v2/soul");
    if (!view.ctx.alive()) return;
    view.textarea.value = soul.text;
    view.version.textContent = versionText(view.ctx.t, soul);
  }

  /** 撤回之后重取；取不到时说明。 */
  async function reload(view) {
    try {
      await refill(view);
    } catch (err) {
      if (view.ctx.alive()) view.status.textContent = view.kit.errorText(view.ctx.t, err);
    }
  }

  /** 画魂页。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const doc = ctx.doc;
    const soul = await kit.load(ctx, host, () => ctx.api.get("/v2/soul"));
    if (!soul || !ctx.alive()) return null;
    const block = kit.section(doc, ctx.t("me_page_soul"), "soul");
    const textarea = kit.el(doc, "textarea", "xv1-textarea xv1-me-soul");
    textarea.setAttribute("name", "text");
    textarea.value = soul.text;
    const version = kit.el(doc, "p", "xv1-muted", versionText(ctx.t, soul));
    version.setAttribute("data-role", "version");
    const save = kit.button(doc, "xv1-button--primary", ctx.t("me_save"), "save");
    const resetBtn = kit.button(doc, null, ctx.t("me_soul_reset"), "reset");
    const status = kit.status(doc);
    const actions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(save, resetBtn, status, actions);
    block.append(kit.el(doc, "p", "xv1-muted", ctx.t("me_soul_hint")), kit.field(doc, "xv1-me-soul", ctx.t("me_soul_label"), textarea), version, foot);
    host.replaceChildren(block);
    const view = { ctx, kit, textarea, version, save, status, actions };
    save.addEventListener("click", () => kit.report(saveSoul(view)));
    resetBtn.addEventListener("click", () => {
      kit.confirmPanel(ctx, foot, ctx.t("me_soul_reset_confirm"), ctx.t("me_soul_reset"), () => reset(view));
    });
    return null;
  }

  XV1.mePages.soul = { mount };
})(globalThis);
