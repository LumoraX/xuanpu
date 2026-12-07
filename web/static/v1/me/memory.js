// 「我 · 管家记了什么」：默认 GET /v2/memory?subject=self 列出关于主人自己的；搜索时 GET /v2/memory?q=（空白不发 q）。
// 每条的值、说法、出处、状态都只当文字；改 PATCH /v2/memory/{id} {value}，证实或撤回 PATCH {state}，
// 忘掉二次确认后 DELETE /v2/memory/{id}；结果按 CommandResult 画，可撤回的给「撤回」。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  // 出处与状态里有文案的几种；别的原样显示
  const PROVENANCES = ["owner_said", "verified", "inferred", "pending"];
  const STATES = ["active", "retracted", "corrected"];

  /** 出处的说法。 */
  function provenanceText(t, value) {
    return PROVENANCES.includes(value) ? t("me_memory_provenance_" + value) : String(value);
  }

  /** 状态的说法。 */
  function stateText(t, value) {
    return STATES.includes(value) ? t("me_memory_state_" + value) : String(value);
  }

  /** 发一次改动（PATCH 或 DELETE），按 CommandResult 画结果，办成后重取。 */
  async function change(view, request) {
    const { ctx, kit } = view;
    view.status.textContent = ctx.t("more_submitting");
    let result;
    try {
      result = await request();
    } catch (err) {
      if (ctx.alive()) view.status.textContent = kit.errorText(ctx.t, err);
      return;
    }
    if (!ctx.alive()) return;
    if (kit.showResult(ctx, view.status, view.actions, result, { onUndone: () => search(view) })) await search(view);
  }

  /** 原地改值：一个输入框加「保存」「算了」。 */
  function editInline(view, item, li) {
    const { ctx, kit } = view;
    const old = li.querySelector('[data-role="edit-form"]');
    if (old) { old.remove(); return; }
    const form = kit.el(ctx.doc, "form", "xv1-me-edit");
    form.setAttribute("data-role", "edit-form");
    const value = kit.input(ctx.doc, "text", "value", item.value);
    const save = kit.button(ctx.doc, "xv1-button--primary", ctx.t("me_save"), "edit-save", "submit");
    const cancel = kit.button(ctx.doc, "xv1-button--quiet", ctx.t("me_cancel"), "edit-cancel");
    cancel.addEventListener("click", () => form.remove());
    form.addEventListener("submit", event => {
      event.preventDefault();
      const next = value.value.trim();
      if (!next) { view.status.textContent = ctx.t("me_memory_value_required"); return; }
      kit.report(change(view, () => ctx.api.patch("/v2/memory/" + encodeURIComponent(item.id), { value: next })));
    });
    form.append(value, save, cancel);
    li.appendChild(form);
  }

  /** 一条记忆：说法、值、出处、状态、记下的时间；改、证实、撤回、忘掉。 */
  function itemNode(view, item) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const li = kit.el(doc, "li", "xv1-more-item xv1-me-memory");
    li.setAttribute("data-assertion", String(item.id));
    const head = kit.el(doc, "div", "xv1-me-row");
    head.append(kit.el(doc, "span", "xv1-muted", String(item.predicate_text || item.predicate || "")), kit.el(doc, "strong", "xv1-me-memory-value", String(item.value)));
    const meta = kit.el(doc, "p", "xv1-muted xv1-me-hint", [provenanceText(t, item.provenance), stateText(t, item.state),
      item.recorded_at ? ctx.formatDateTime(item.recorded_at) : ""].filter(Boolean).join(" · "));
    meta.setAttribute("data-role", "meta");
    const path = "/v2/memory/" + encodeURIComponent(item.id);
    const tools = kit.el(doc, "div", "xv1-me-foot");
    const edit = kit.button(doc, "xv1-button--quiet", t("me_memory_edit"), "edit");
    edit.addEventListener("click", () => editInline(view, item, li));
    tools.appendChild(edit);
    if (item.provenance !== "verified" && item.provenance !== "owner_said") {
      const verify = kit.button(doc, "xv1-button--quiet", t("me_memory_verify"), "verify");
      verify.addEventListener("click", () => kit.report(change(view, () => ctx.api.patch(path, { state: "verified" }))));
      tools.appendChild(verify);
    }
    const retract = kit.button(doc, "xv1-button--quiet", t("me_memory_retract"), "retract");
    retract.addEventListener("click", () => kit.report(change(view, () => ctx.api.patch(path, { state: "retracted" }))));
    const forget = kit.button(doc, "xv1-button--quiet", t("me_memory_forget"), "forget");
    forget.addEventListener("click", () => kit.confirmPanel(ctx, tools, t("me_memory_forget_confirm"), t("me_memory_forget"), () => change(view, () => ctx.api.del(path))));
    tools.append(retract, forget);
    li.append(head, meta, tools);
    return li;
  }

  /** 按当前搜索词取一批：有词按词找，没有就列关于自己的。 */
  async function search(view) {
    const { ctx, kit } = view;
    const q = view.q.value.trim();
    const query = q ? { q } : { subject: "self" };
    view.list.replaceChildren(kit.el(ctx.doc, "p", "xv1-muted", ctx.t("loading")));
    let res;
    try {
      res = await ctx.api.get("/v2/memory", query);
    } catch (err) {
      if (ctx.alive()) view.list.replaceChildren(kit.el(ctx.doc, "p", "xv1-error", kit.errorText(ctx.t, err)));
      return;
    }
    if (!ctx.alive()) return;
    const items = (res && res.assertions) || [];
    if (!items.length) { view.list.replaceChildren(kit.el(ctx.doc, "p", "xv1-muted", ctx.t(q ? "me_memory_no_match" : "me_memory_empty"))); return; }
    const ul = kit.el(ctx.doc, "ul", "xv1-more-list");
    items.forEach(item => ul.appendChild(itemNode(view, item)));
    view.list.replaceChildren(ul);
  }

  /** 第三版「越用越懂」区块：GET /v2/learning/insights，404 时整块隐藏。 */
  async function loadLearning(view, host) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    let res;
    try {
      res = await ctx.api.get("/v2/learning/insights");
    } catch (err) {
      if (!ctx.alive()) return;
      if (err instanceof XV1.ApiError && err.status === 404) return;
      root.console.warn("xv1: could not load learning insights", err);
      return;
    }
    if (!ctx.alive() || !res) return;
    const block = kit.section(doc, t("v3_learning_title"), "learning");
    const prefs = Array.isArray(res.preferences) ? res.preferences : (Array.isArray(res.assertions) ? res.assertions : []);
    if (!prefs.length) {
      block.appendChild(kit.el(doc, "p", "xv1-muted", t("v3_learning_empty")));
    } else {
      const ul = kit.el(doc, "ul", "xv1-more-list");
      for (const item of prefs) {
        const li = kit.el(doc, "li", "xv1-more-item");
        li.appendChild(kit.el(doc, "span", null, String(item.summary || item.value || "")));
        ul.appendChild(li);
      }
      block.appendChild(ul);
    }
    const counts = res.counts || res.anonymous_counts;
    if (counts && typeof counts === "object") {
      const cBox = kit.el(doc, "div", "xv1-msg-card-meta");
      cBox.setAttribute("data-role", "learning-counts");
      cBox.append(
        kit.el(doc, "p", "xv1-muted", t("v3_learning_counts")),
        kit.el(doc, "p", null, t("v3_learning_count_repeats", { count: Number(counts.repeated_instructions || counts.repeats || 0) })),
        kit.el(doc, "p", null, t("v3_learning_count_dismissed", { count: Number(counts.dismissed_reminders || counts.dismissed || 0) }))
      );
      block.appendChild(cBox);
    }
    host.insertBefore(block, host.firstChild);
  }

  /** 第三版「自造技能与匠人版本」区块：GET /v2/evolution/proposals，404 时整块隐藏。 */
  async function loadProposals(view, host) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    let res;
    try {
      res = await ctx.api.get("/v2/evolution/proposals");
    } catch (err) {
      if (!ctx.alive()) return;
      if (err instanceof XV1.ApiError && err.status === 404) return;
      root.console.warn("xv1: could not load evolution proposals", err);
      return;
    }
    if (!ctx.alive() || !res) return;
    const block = kit.section(doc, t("v3_proposals_title"), "proposals");
    const status = kit.status(doc, "proposals-status");
    const items = Array.isArray(res.proposals) ? res.proposals : [];
    if (!items.length) {
      block.append(kit.el(doc, "p", "xv1-muted", t("v3_proposals_empty")), status);
    } else {
      const ul = kit.el(doc, "ul", "xv1-more-list");
      for (const p of items) {
        const li = kit.el(doc, "li", "xv1-more-item");
        li.setAttribute("data-proposal-id", String(p.proposal_id));
        const row = kit.el(doc, "div", "xv1-v3-row");
        row.append(
          kit.el(doc, "strong", null, String(p.title || p.plugin_id) + " v" + String(p.version || "")),
          kit.el(doc, "span", "xv1-v3-badge", String(p.state || ""))
        );
        if (p.state === "approved" && p.previous_version) {
          const rb = kit.button(doc, "xv1-button--quiet", t("v3_proposal_rollback"), "rollback");
          rb.addEventListener("click", async () => {
            rb.disabled = true;
            try {
              await ctx.api.post("/v2/plugins/" + encodeURIComponent(p.plugin_id) + "/rollback", {});
              if (!ctx.alive()) return;
              status.textContent = t("v3_proposal_rolled_back_to", { version: String(p.previous_version) });
              rb.remove();
            } catch (err) {
              if (ctx.alive()) status.textContent = kit.errorText(t, err);
              rb.disabled = false;
            }
          });
          row.appendChild(rb);
        }
        li.appendChild(row);
        ul.appendChild(li);
      }
      block.append(ul, status);
    }
    host.insertBefore(block, host.firstChild);
  }

  /** 画记忆页：搜索框、结果、状态行；第三版开启时顶部挂越用越懂与自造版本块。 */
  async function mount(host, ctx) {
    const kit = ctx.kit;
    const doc = ctx.doc;
    const view = { ctx, kit };
    const block = kit.section(doc, ctx.t("me_page_memory"), "memory");
    const form = kit.el(doc, "form", "xv1-me-search");
    form.setAttribute("data-role", "memory-search");
    form.setAttribute("role", "search");
    view.q = kit.input(doc, "search", "q");
    view.q.setAttribute("placeholder", ctx.t("me_memory_search_hint"));
    view.q.setAttribute("aria-label", ctx.t("me_memory_search_hint"));
    form.append(view.q, kit.button(doc, null, ctx.t("me_memory_search"), "search", "submit"));
    form.addEventListener("submit", event => { event.preventDefault(); kit.report(search(view)); });
    view.status = kit.status(doc);
    view.actions = kit.el(doc, "div", "xv1-me-actions");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(view.status, view.actions);
    view.list = kit.el(doc, "div", "xv1-me-memory-list");
    block.append(kit.el(doc, "p", "xv1-muted", ctx.t("me_memory_hint")), form, foot, view.list);
    host.replaceChildren(block);
    const jobs = [search(view)];
    if (ctx.me && typeof ctx.me.kind === "string") {
      jobs.push(loadProposals(view, host), loadLearning(view, host));
    }
    await Promise.all(jobs);
    return null;
  }

  XV1.mePages.memory = { mount };
})(globalThis);
