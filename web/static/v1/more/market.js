// 「更多 · 连接」第三版按需面板（U1）：
// 1. 官方市场搜索与一键安装；2. 非官方插件包上传风险预检与二次确认安装；
// 3. 本主人已装插件独立启用/停用、一键退回上一版、三选一数据处置卸载（keep / export / delete）；
// 4. 个人视角下的组织创建、粘贴邀请码加入、已加入的组织隔间目标查看与退出清理缓存。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.moreV3Sections = XV1.moreV3Sections || {};
  const kit = () => XV1.cards.kit;

  /** 建元素帮手，可带 data-role。 */
  function el(doc, tag, cls, text, role) {
    const node = kit().el(doc, tag, cls, text);
    if (role) node.setAttribute("data-role", role);
    return node;
  }

  /** 造带占位符与可读标签的输入框。 */
  function mkInput(doc, name, label, type) {
    const node = el(doc, "input", "xv1-input");
    node.type = type || "text";
    node.name = name;
    if (label) { node.setAttribute("placeholder", label); node.setAttribute("aria-label", label); }
    return node;
  }

  /** 按语言取多语言字典值。 */
  function pickText(map, locale, fallback) {
    if (typeof map === "string") return map;
    if (!map || typeof map !== "object") return String(fallback || "");
    const tag = XV1.i18n.tag(locale);
    return String(map[tag] || map[locale] || map["zh-CN"] || map.en || Object.values(map)[0] || fallback || "");
  }

  const is404 = err => err instanceof XV1.ApiError && err.status === 404;
  const errText = (t, err) => (err instanceof XV1.ApiError && err.message ? err.message : t("more_network_failed"));
  function sourceText(t, src) {
    const key = "v3_plugins_source_" + String(src || "");
    const loc = XV1.locales[XV1.i18n.locale()] || {};
    return Object.prototype.hasOwnProperty.call(loc, key) ? t(key) : String(src || "");
  }

  // ---- 区块 1：官方市场 ----

  function buildMarketBlock(v) {
    const { doc, t, api } = v;
    const block = el(doc, "section", "xv1-v3-block", null, "market-block");
    block.appendChild(el(doc, "h3", null, t("v3_market_title")));
    const form = el(doc, "form", "xv1-v3-inline-form", null, "market-search");
    const qInput = mkInput(doc, "q", t("v3_market_search_placeholder"), "search");
    const kindSel = el(doc, "select", "xv1-input");
    kindSel.name = "kind";
    kindSel.setAttribute("aria-label", t("v3_market_kind_all"));
    for (const [val, key] of [["", "v3_market_kind_all"], ["connection", "v3_market_kind_connection"],
      ["artisan", "v3_market_kind_artisan"], ["skill", "v3_market_kind_skill"], ["skin", "v3_market_kind_skin"]]) {
      const opt = el(doc, "option", null, t(key));
      opt.value = val;
      kindSel.appendChild(opt);
    }
    const submit = kit().button(doc, t("v3_market_search_submit"));
    submit.type = "submit";
    form.append(qInput, kindSel, submit);
    const status = el(doc, "p", "xv1-more-status", null, "market-status");
    status.setAttribute("role", "status");
    const listBox = el(doc, "div", null, null, "market-list");
    block.append(form, status, listBox);

    const load = async () => {
      listBox.replaceChildren(el(doc, "p", "xv1-muted", t("loading")));
      let res;
      try {
        res = await api.get("/v2/market/items", { q: qInput.value.trim() || null, kind: kindSel.value || null, locale: XV1.i18n.tag(v.locale) });
      } catch (err) {
        if (v.disposed) return;
        if (is404(err)) { block.hidden = true; return; }
        listBox.replaceChildren(el(doc, "p", "xv1-error", errText(t, err)));
        return;
      }
      if (v.disposed) return;
      block.hidden = false;
      const items = Array.isArray(res && res.items) ? res.items : [];
      if (!items.length) { listBox.replaceChildren(el(doc, "p", "xv1-muted", t("v3_market_empty"))); return; }
      const ul = el(doc, "ul", "xv1-more-list");
      for (const item of items) {
        const li = el(doc, "li", "xv1-more-item");
        li.setAttribute("data-market-plugin", String(item.plugin_id));
        const name = pickText(item.display_name, v.locale, item.plugin_id);
        const summary = pickText(item.summary, v.locale, "");
        const row = el(doc, "div", "xv1-v3-row");
        const badges = el(doc, "div", "xv1-v3-inline-form");
        if (item.signed_by_official) badges.appendChild(el(doc, "span", "xv1-v3-badge xv1-v3-badge--official", t("v3_market_official_badge")));
        if (typeof item.eval_score === "number") badges.appendChild(el(doc, "span", "xv1-v3-badge", t("v3_market_eval_score", { score: Math.round(item.eval_score * 100) })));
        const btn = kit().button(doc, t("v3_market_install"), "xv1-button--primary");
        btn.setAttribute("data-action", "market-install");
        btn.setAttribute("data-plugin-id", String(item.plugin_id));
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          status.textContent = t("more_submitting");
          try {
            await api.post("/v2/market/install", { plugin_id: item.plugin_id, version: item.version });
            if (v.disposed) return;
            status.textContent = t("v3_market_installed_done", { name });
            v.reloadPlugins();
          } catch (err) {
            if (!v.disposed) status.textContent = errText(t, err);
            btn.disabled = false;
          }
        });
        row.append(el(doc, "strong", null, name + " v" + String(item.version)), badges, btn);
        li.appendChild(row);
        if (summary) li.appendChild(el(doc, "p", "xv1-muted", summary));
        const hosts = item.permissions && Array.isArray(item.permissions.network) ? item.permissions.network : [];
        if (hosts.length) li.appendChild(el(doc, "p", "xv1-msg-card-meta", t("v3_risk_hosts_title") + ": " + hosts.join(", ")));
        ul.appendChild(li);
      }
      listBox.replaceChildren(ul);
    };
    form.addEventListener("submit", event => { event.preventDefault(); load(); });
    return { node: block, load };
  }

  // ---- 区块 2：非官方市场插件包风险预检与安装 ----

  function buildExternalBlock(v) {
    const { doc, t, api } = v;
    const block = el(doc, "section", "xv1-v3-block", null, "external-plugin-block");
    block.append(el(doc, "h3", null, t("v3_market_external_title")), el(doc, "p", "xv1-muted", t("v3_market_external_hint")));
    const form = el(doc, "form", "xv1-v3-inline-form", null, "external-inspect-form");
    const fileInput = mkInput(doc, "archive", t("v3_market_external_file"), "file");
    fileInput.accept = ".zip";
    const inspectBtn = kit().button(doc, t("v3_market_external_inspect"));
    inspectBtn.type = "submit";
    inspectBtn.setAttribute("data-action", "market-inspect");
    form.append(fileInput, inspectBtn);
    const status = el(doc, "p", "xv1-more-status", null, "external-status");
    status.setAttribute("role", "status");
    const reportBox = el(doc, "div", null, null, "external-report");
    block.append(form, status, reportBox);

    form.addEventListener("submit", async event => {
      event.preventDefault();
      const body = new FormData();
      const file = fileInput.files && fileInput.files[0];
      if (file) body.append("archive", file, file.name);
      inspectBtn.disabled = true;
      status.textContent = t("loading");
      reportBox.replaceChildren();
      try {
        const res = await api.form("/v2/market/inspect", body);
        if (v.disposed) return;
        status.textContent = "";
        const report = (res && res.risk_report) || res || {};
        const card = {
          kind: "market_risk",
          install_token: String((res && res.install_token) || report.install_token || "tok_ext"),
          plugin_id: String(report.plugin_id || "external.plugin"),
          display_name: String(report.display_name || report.plugin_id || "external.plugin"),
          version: String(report.version || "0.1.0"),
          warnings: Array.isArray(report.warnings) ? report.warnings : ["not_from_official_market"],
          network_hosts: (report.permissions && Array.isArray(report.permissions.network)) ? report.permissions.network : (report.network_hosts || []),
          state: "pending",
        };
        const rendered = XV1.cards.render(card, v.ctx);
        if (rendered) reportBox.replaceChildren(rendered);
      } catch (err) {
        if (!v.disposed) {
          if (is404(err)) { block.hidden = true; return; }
          status.textContent = errText(t, err);
        }
      } finally { inspectBtn.disabled = false; }
    });
    return { node: block };
  }

  // ---- 区块 3：本主人已装插件（开关、回退、三选一卸载） ----

  function buildPluginsBlock(v) {
    const { doc, t, api } = v;
    const block = el(doc, "section", "xv1-v3-block", null, "plugins-block");
    block.appendChild(el(doc, "h3", null, t("v3_plugins_title")));
    const status = el(doc, "p", "xv1-more-status", null, "plugins-status");
    status.setAttribute("role", "status");
    const listBox = el(doc, "div", null, null, "plugins-list");
    block.append(status, listBox);

    const openUninstall = (plugin, slot) => {
      slot.replaceChildren();
      const group = el(doc, "div", "xv1-v3-radio-group", null, "uninstall-panel");
      group.setAttribute("role", "radiogroup");
      group.setAttribute("aria-label", t("v3_uninstall_prompt", { name: String(plugin.plugin_id) }));
      group.appendChild(el(doc, "p", null, t("v3_uninstall_prompt", { name: String(plugin.plugin_id) })));
      let chosen = null;
      const confirmBtn = kit().button(doc, t("v3_uninstall_confirm"), "xv1-button--danger");
      confirmBtn.setAttribute("data-action", "confirm-uninstall");
      confirmBtn.disabled = true;
      for (const [val, key] of [["keep", "v3_uninstall_keep"], ["export", "v3_uninstall_export"], ["delete", "v3_uninstall_delete"]]) {
        const label = el(doc, "label", "xv1-v3-radio-option");
        const radio = doc.createElement("input");
        radio.type = "radio";
        radio.name = "uninstall-" + String(plugin.plugin_id);
        radio.value = val;
        radio.setAttribute("data-action-choice", val);
        radio.addEventListener("change", () => { chosen = val; confirmBtn.disabled = false; });
        label.append(radio, doc.createTextNode(t(key)));
        group.appendChild(label);
      }
      const cancelBtn = kit().button(doc, t("v2_confirm_cancel"), "xv1-button--quiet");
      cancelBtn.addEventListener("click", () => slot.replaceChildren());
      confirmBtn.addEventListener("click", async () => {
        if (!chosen) return;
        confirmBtn.disabled = true;
        status.textContent = t("more_submitting");
        try {
          await api.del("/v2/plugins/" + encodeURIComponent(plugin.plugin_id), { query: { data_action: chosen } });
          if (v.disposed) return;
          status.textContent = t("v3_uninstall_done", { name: String(plugin.plugin_id) });
          await load();
        } catch (err) {
          if (!v.disposed) status.textContent = errText(t, err);
          confirmBtn.disabled = false;
        }
      });
      const foot = el(doc, "div", "xv1-msg-card-actions");
      foot.append(confirmBtn, cancelBtn);
      group.appendChild(foot);
      slot.appendChild(group);
    };

    const load = async () => {
      listBox.replaceChildren(el(doc, "p", "xv1-muted", t("loading")));
      let res;
      try { res = await api.get("/v2/plugins"); } catch (err) {
        if (v.disposed) return;
        if (is404(err)) { block.hidden = true; return; }
        listBox.replaceChildren(el(doc, "p", "xv1-error", errText(t, err)));
        return;
      }
      if (v.disposed) return;
      block.hidden = false;
      const plugins = Array.isArray(res && res.plugins) ? res.plugins : [];
      if (!plugins.length) { listBox.replaceChildren(el(doc, "p", "xv1-muted", t("v3_plugins_empty"))); return; }
      const ul = el(doc, "ul", "xv1-more-list");
      for (const p of plugins) {
        const li = el(doc, "li", "xv1-more-item");
        li.setAttribute("data-installed-plugin", String(p.plugin_id));
        const row = el(doc, "div", "xv1-v3-row");
        const head = el(doc, "div", "xv1-v3-inline-form");
        head.append(el(doc, "strong", null, String(p.plugin_id) + " v" + String(p.version)),
          el(doc, "span", "xv1-v3-badge", sourceText(t, p.source)),
          el(doc, "span", "xv1-v3-badge", t(p.enabled ? "v3_plugins_enabled" : "v3_plugins_disabled"), "plugin-state"));
        const btns = el(doc, "div", "xv1-msg-card-actions");
        const toggle = kit().button(doc, t(p.enabled ? "v3_plugins_disable" : "v3_plugins_enable"), "xv1-button--quiet");
        toggle.setAttribute("data-action", "plugin-toggle");
        toggle.addEventListener("click", async () => {
          toggle.disabled = true;
          try { await api.post("/v2/plugins/" + encodeURIComponent(p.plugin_id) + "/toggle", { enabled: !p.enabled }); if (!v.disposed) await load(); }
          catch (err) { if (!v.disposed) status.textContent = errText(t, err); toggle.disabled = false; }
        });
        btns.appendChild(toggle);
        if (p.previous_version) {
          const rb = kit().button(doc, t("v3_plugins_rollback"), "xv1-button--quiet");
          rb.setAttribute("data-action", "plugin-rollback");
          rb.addEventListener("click", async () => {
            rb.disabled = true;
            try { await api.post("/v2/plugins/" + encodeURIComponent(p.plugin_id) + "/rollback", {}); if (!v.disposed) await load(); }
            catch (err) { if (!v.disposed) status.textContent = errText(t, err); rb.disabled = false; }
          });
          btns.appendChild(rb);
        }
        const slot = el(doc, "div");
        const un = kit().button(doc, t("v3_plugins_uninstall"), "xv1-button--quiet");
        un.setAttribute("data-action", "plugin-uninstall");
        un.addEventListener("click", () => openUninstall(p, slot));
        btns.appendChild(un);
        row.append(head, btns);
        li.append(row, slot);
        ul.appendChild(li);
      }
      listBox.replaceChildren(ul);
    };
    return { node: block, load };
  }

  // ---- 区块 4：我的组织与隔间（仅个人视角） ----

  function buildCompartmentsBlock(v) {
    const { doc, t, api, deps } = v;
    const block = el(doc, "section", "xv1-v3-block", null, "compartments-block");
    block.appendChild(el(doc, "h3", null, t("v3_compartments_title")));
    const status = el(doc, "p", "xv1-more-status", null, "compartments-status");
    status.setAttribute("role", "status");

    const createForm = el(doc, "form", "xv1-v3-inline-form", null, "create-org-form");
    const orgName = mkInput(doc, "display_name", t("v3_compartments_create_name"));
    const createBtn = kit().button(doc, t("v3_compartments_create_submit"), "xv1-button--primary");
    createBtn.type = "submit";
    createForm.append(orgName, createBtn);
    createForm.addEventListener("submit", async event => {
      event.preventDefault();
      const name = orgName.value.trim();
      if (!name) return;
      createBtn.disabled = true;
      try {
        await api.post("/v2/organizations", {
          display_name: name, locale: (deps.me && deps.me.locale) || XV1.i18n.tag(v.locale),
          timezone: (deps.me && deps.me.timezone) || "Asia/Shanghai",
        });
        if (v.disposed) return;
        orgName.value = "";
        status.textContent = t("v3_compartments_created", { name });
        if (typeof deps.reloadMe === "function") await deps.reloadMe();
        await load();
      } catch (err) { if (!v.disposed) status.textContent = errText(t, err); }
      finally { createBtn.disabled = false; }
    });

    const joinForm = el(doc, "form", "xv1-v3-inline-form", null, "join-org-form");
    const inviteInput = mkInput(doc, "invite", t("v3_compartments_join_code"));
    const joinBtn = kit().button(doc, t("v3_compartments_join_submit"));
    joinBtn.type = "submit";
    joinForm.append(inviteInput, joinBtn);
    joinForm.addEventListener("submit", async event => {
      event.preventDefault();
      const raw = inviteInput.value.trim();
      if (!raw) return;
      joinBtn.disabled = true;
      let body = { invite_code: raw };
      if (raw.startsWith("{")) { try { body = { invite: JSON.parse(raw) }; } catch (err) { body = { invite_code: raw }; } }
      try {
        await api.post("/v2/federation/invites/accept", body);
        if (v.disposed) return;
        inviteInput.value = "";
        status.textContent = t("v3_compartments_joined");
        await load();
      } catch (err) { if (!v.disposed) status.textContent = errText(t, err); }
      finally { joinBtn.disabled = false; }
    });

    const listBox = el(doc, "div", null, null, "compartments-list");
    block.append(createForm, joinForm, status, listBox);

    const load = async () => {
      listBox.replaceChildren(el(doc, "p", "xv1-muted", t("loading")));
      let res;
      try { res = await api.get("/v2/compartments"); } catch (err) {
        if (v.disposed) return;
        if (is404(err)) { block.hidden = true; return; }
        listBox.replaceChildren(el(doc, "p", "xv1-error", errText(t, err)));
        return;
      }
      if (v.disposed) return;
      block.hidden = false;
      const items = Array.isArray(res && res.compartments) ? res.compartments : [];
      if (!items.length) { listBox.replaceChildren(el(doc, "p", "xv1-muted", t("v3_compartments_empty"))); return; }
      const ul = el(doc, "ul", "xv1-more-list");
      for (const comp of items) {
        const realmId = String(comp.realm_id || (comp.compartment && comp.compartment.realm_id) || comp.id || "");
        const li = el(doc, "li", "xv1-more-item");
        li.setAttribute("data-compartment", realmId);
        const row = el(doc, "div", "xv1-v3-row");
        const btns = el(doc, "div", "xv1-msg-card-actions");
        const detail = el(doc, "div");
        if (comp.state !== "exited") {
          const goalsBtn = kit().button(doc, t("v3_compartments_goals"), "xv1-button--quiet");
          goalsBtn.setAttribute("data-action", "compartment-goals");
          goalsBtn.addEventListener("click", async () => {
            goalsBtn.disabled = true;
            try {
              const gRes = await api.get("/v2/compartments/" + encodeURIComponent(realmId) + "/goals");
              if (v.disposed) return;
              const goals = Array.isArray(gRes && gRes.goals) ? gRes.goals : [];
              if (!goals.length) detail.replaceChildren(el(doc, "p", "xv1-muted", t("v3_compartments_goals_empty")));
              else {
                const gl = el(doc, "ul", "xv1-more-list");
                goals.forEach(g => gl.appendChild(el(doc, "li", null, "P" + String(g.priority) + " · " + String(g.title))));
                detail.replaceChildren(gl);
              }
            } catch (err) { if (!v.disposed) detail.replaceChildren(el(doc, "p", "xv1-error", errText(t, err))); }
            finally { goalsBtn.disabled = false; }
          });
          const exitBtn = kit().button(doc, t("v3_compartments_exit"), "xv1-button--quiet");
          exitBtn.setAttribute("data-action", "compartment-exit");
          exitBtn.addEventListener("click", () => {
            const cBox = el(doc, "div", "xv1-draft-confirm", null, "confirm");
            const yes = kit().button(doc, t("v2_confirm_ok"), "xv1-button--primary");
            yes.setAttribute("data-action", "confirm");
            const no = kit().button(doc, t("v2_confirm_cancel"));
            no.addEventListener("click", () => cBox.remove());
            yes.addEventListener("click", async () => {
              yes.disabled = true;
              try {
                await api.post("/v2/compartments/" + encodeURIComponent(realmId) + "/exit", { purge_cache: true });
                if (v.disposed) return;
                status.textContent = t("v3_compartments_exited", { name: String(comp.display_name || realmId) });
                await load();
              } catch (err) { if (!v.disposed) status.textContent = errText(t, err); yes.disabled = false; }
            });
            cBox.append(el(doc, "p", "xv1-msg-card-meta", t("v3_compartments_exit_confirm", { name: String(comp.display_name || realmId) })), yes, no);
            detail.replaceChildren(cBox);
          });
          btns.append(goalsBtn, exitBtn);
        }
        row.append(el(doc, "strong", null, String(comp.display_name || realmId)),
          el(doc, "span", "xv1-v3-badge", t(comp.state === "exited" ? "v3_compartments_state_exited" : "v3_compartments_state_active")), btns);
        li.append(row, detail);
        ul.appendChild(li);
      }
      listBox.replaceChildren(ul);
    };
    return { node: block, load };
  }

  /** 挂载到「更多 · 连接」栏。 */
  function mount(ctx, deps) {
    const doc = ctx.document;
    const node = el(doc, "div", "xv1-v3-section", null, "v3-market");
    const v = { ctx, deps, doc, t: ctx.t, api: ctx.api, locale: deps.locale || XV1.i18n.locale(), disposed: false, reloadPlugins: () => {} };
    const market = buildMarketBlock(v);
    const external = buildExternalBlock(v);
    const plugins = buildPluginsBlock(v);
    v.reloadPlugins = () => plugins.load();
    node.append(market.node, external.node, plugins.node);
    const comps = deps.me && deps.me.kind === "person" ? buildCompartmentsBlock(v) : null;
    if (comps) node.appendChild(comps.node);
    market.load();
    plugins.load();
    if (comps) comps.load();
    return { node, reload() { market.load(); plugins.load(); if (comps) comps.load(); }, dispose() { v.disposed = true; } };
  }

  XV1.moreV3Sections.connections = { mount };
})(globalThis);
