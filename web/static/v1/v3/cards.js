// 第三版四张对话新卡片（U1）：cross_compartment、org_item、market_risk、skill_proposal。
// 严格遵循 spec/experience/v1/conversation-message.schema.json；绝不修改 cards.js 与 v2/*.js；
// 全部使用 XV1.cards.kit.groupFrame（role=group + aria-labelledby）与安全 DOM API。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v3 = XV1.v3 || {};
  const kit = () => XV1.cards.kit;
  const P = () => XV1.v2.panel;
  const W = () => XV1.v2.waiting;

  // 向第二版现时状态底座登记第三版视图取用
  if (XV1.v2 && XV1.v2.live && typeof XV1.v2.live.define === "function") {
    XV1.v2.live.define("skill_proposal", {
      list: { path: "/v2/evolution/proposals", pick: (b, id) => ((b && b.proposals) || []).find(p => p.proposal_id === id) || null },
      events: ["evolution.CapabilityApproved", "evolution.CapabilityRejected", "evolution.CapabilityRolledBack"],
      idKey: "proposal_id",
    });
    XV1.v2.live.define("org_assignment", {
      list: { path: "/v2/organizations/assignments", pick: (b, id) => ((b && b.assignments) || []).find(a => a.assignment_id === id) || null },
      events: ["organization.AssignmentUpdated", "organization.AssignmentAccepted"],
      idKey: "assignment_id",
    });
  }

  /** 把隔间标识转成可读名：private 或 realm:<id>。 */
  function compartmentLabel(t, raw) {
    const s = String(raw || "");
    if (s === "private") return t("v3_comp_private");
    return s.startsWith("realm:") ? t("v3_comp_realm", { id: s.slice(6) }) : s;
  }

  /** 给按钮挂带对象名的可读标签（截断至 40 字）。 */
  function nameBtn(btn, t, key, obj) {
    const label = W() && typeof W().named === "function" ? W().named(t, key, obj) : t(key, { name: String(obj || "") });
    btn.setAttribute("aria-label", label);
  }

  /** 造带 action 与可读名的按钮。 */
  function actBtn(doc, label, action, cls, aria) {
    const btn = kit().button(doc, label, cls);
    btn.setAttribute("data-action", action);
    if (aria) btn.setAttribute("aria-label", aria);
    return btn;
  }

  /** 把接口错误转成给主人看的一句话。 */
  function errMsg(t, err) {
    return err instanceof XV1.ApiError && err.status < 500 && err.message ? t("decision_not_done", { reason: err.message }) : t("card_failed");
  }

  /** 把风险条目代码转成易懂文案。 */
  function warningLabel(t, raw) {
    const s = String(raw || "");
    if (s === "not_from_official_market") return t("v3_risk_warn_unofficial");
    if (s.startsWith("requests_network:")) return t("v3_risk_warn_network", { detail: s.slice(17) });
    if (s.startsWith("requests_effect:")) return t("v3_risk_warn_effect", { detail: s.slice(16) });
    if (s.startsWith("requests_memory_write:")) return t("v3_risk_warn_memory", { detail: s.slice(22) });
    return s;
  }

  /** 订阅一条事件（优先走 ctx.live.listen，其次 ctx.stream.subscribe）。 */
  function subscribeEvent(ctx, type, fn) {
    if (ctx.live && typeof ctx.live.listen === "function") return ctx.live.listen(type, fn);
    if (ctx.stream && typeof ctx.stream.subscribe === "function") return ctx.stream.subscribe(type, fn);
    return () => {};
  }

  /** 执行卡内异步动作：禁用容器内全部按钮，失败恢复并提示，成功调 onOk。 */
  async function runCardAction(actions, status, t, label, request, onOk) {
    const btns = [...actions.querySelectorAll("button")];
    btns.forEach(b => { b.disabled = true; });
    try {
      const res = await request();
      if (res && res.ok === false) {
        status.textContent = t("decision_not_done", { reason: String(res.reason || t("card_failed")) });
        btns.forEach(b => { b.disabled = false; });
        return;
      }
      onOk(res);
    } catch (err) {
      root.console.error("xv1: " + label + " failed", err);
      status.textContent = errMsg(t, err);
      btns.forEach(b => { b.disabled = false; });
    }
  }

  // ---- 1. cross_compartment：跨隔间当次确认卡 ----

  /** 渲染跨隔间确认卡：标明源隔间与目标隔间，仅当次有效，同意 / 不带过去走 POST /v2/decisions/{id}。 */
  function crossCompartmentCard(card, ctx) {
    const { document: doc, t } = ctx;
    const box = kit().groupFrame(ctx, "cross_compartment", "v3_card_cross_label");
    box.setAttribute("data-decision-id", String(card.decision_id));
    const title = kit().el(doc, "p", "xv1-msg-card-title", String(card.summary || ""));
    title.setAttribute("data-role", "summary");
    const fromText = (card.from_compartments || []).map(c => compartmentLabel(t, c)).join(", ");
    const flow = kit().el(doc, "p", "xv1-v3-flow", t("v3_cross_flow", { from: fromText, to: compartmentLabel(t, card.to_compartment) }));
    flow.setAttribute("data-role", "flow");
    const actions = kit().el(doc, "div", "xv1-msg-card-actions");
    box.append(title, flow, kit().el(doc, "p", "xv1-msg-card-meta", t("v3_cross_once_note")), actions);
    const status = kit().statusLine(ctx, box);

    let state = String(card.state || "waiting");
    let stop = () => {};
    const paint = () => {
      box.setAttribute("data-state", state);
      actions.replaceChildren();
      if (state !== "waiting") {
        status.textContent = t(state === "approved" ? "v3_cross_state_approved" : "v3_cross_state_rejected");
        return;
      }
      const yes = actBtn(doc, t("v3_cross_approve"), "approve", "xv1-button--primary");
      const no = actBtn(doc, t("v3_cross_reject"), "reject");
      nameBtn(yes, t, "v3_cross_approve_named", card.summary);
      nameBtn(no, t, "v3_cross_reject_named", card.summary);
      const decide = approved => runCardAction(actions, status, t, "cross_compartment decision",
        () => ctx.api.post("/v2/decisions/" + encodeURIComponent(card.decision_id), { approved }),
        () => { stop(); state = approved ? "approved" : "rejected"; paint(); });
      yes.addEventListener("click", () => decide(true));
      no.addEventListener("click", () => decide(false));
      actions.append(yes, no);
      status.textContent = t("v3_cross_state_waiting");
    };
    if (state === "waiting") {
      stop = kit().watchDecision(ctx, card.decision_id, out => { state = out === "approved" ? "approved" : "rejected"; paint(); });
    }
    paint();
    box.xv1Dispose = () => { stop(); };
    return box;
  }

  // ---- 2. org_item：组织邀请 / 交办 / 审批卡 ----

  const ORG_STATE_KEYS = {
    dispatched: "v3_org_state_dispatched", accepted: "v3_org_state_accepted", declined: "v3_org_state_declined",
    reschedule_requested: "v3_org_state_reschedule_requested", draft_ready: "v3_org_state_draft_ready",
    pending_acceptance: "v3_org_state_pending_acceptance", completed: "v3_org_state_completed",
    cancelled: "v3_org_state_cancelled", pending: "v3_org_state_pending", waiting: "v3_org_state_waiting",
    approved: "v3_org_state_approved", rejected: "v3_org_state_rejected",
  };

  /** 渲染组织邀请、交办或审批卡。 */
  function orgItemCard(card, ctx) {
    const { document: doc, t } = ctx;
    const labelKey = card.item_kind === "invite" ? "v3_card_org_invite"
      : card.item_kind === "approval" ? "v3_card_org_approval" : "v3_card_org_assignment";
    const box = kit().groupFrame(ctx, "org_item", labelKey);
    box.setAttribute("data-item-kind", String(card.item_kind));
    box.setAttribute("data-ref-id", String(card.ref_id));
    const title = kit().el(doc, "p", "xv1-msg-card-title", String(card.summary || ""));
    title.setAttribute("data-role", "summary");
    const metaParts = [t("v3_org_item_org", { org: String(card.org_name || "") })];
    if (card.seat_name) metaParts.push(t("v3_org_item_seat", { seat: String(card.seat_name) }));
    if (card.due_at) metaParts.push(t("v3_org_item_due", { time: ctx.formatDateTime(card.due_at) }));
    const stateLine = kit().el(doc, "p", "xv1-msg-card-meta");
    stateLine.setAttribute("data-role", "item-state");
    const actions = kit().el(doc, "div", "xv1-msg-card-actions");
    const confirmSlot = kit().el(doc, "div");
    box.append(title, kit().el(doc, "p", "xv1-msg-card-meta", metaParts.join(" · ")), stateLine, actions, confirmSlot);
    const status = kit().statusLine(ctx, box);

    let state = String(card.state || "pending");
    const offs = [];
    const ariaOf = (actionKey, obj) => t("v3_org_action_named", { action: t(actionKey), name: String(obj || "") });

    const paint = () => {
      box.setAttribute("data-state", state);
      stateLine.textContent = ORG_STATE_KEYS[state] ? t(ORG_STATE_KEYS[state]) : state;
      actions.replaceChildren();
      confirmSlot.replaceChildren();
      if (card.item_kind === "invite" && (state === "pending" || state === "waiting")) {
        const join = actBtn(doc, t("v3_org_invite_accept"), "accept", "xv1-button--primary", ariaOf("v3_org_invite_accept", card.org_name));
        const ign = actBtn(doc, t("v3_org_invite_ignore"), "ignore", null, ariaOf("v3_org_invite_ignore", card.org_name));
        join.addEventListener("click", () => runCardAction(actions, status, t, "accept org invite",
          () => ctx.api.post("/v2/federation/invites/accept", { invite_id: card.ref_id }),
          () => { state = "accepted"; status.textContent = t("v3_org_invite_accepted"); paint(); }));
        ign.addEventListener("click", () => { state = "declined"; status.textContent = t("v3_org_invite_ignored"); paint(); });
        actions.append(join, ign);
      } else if (card.item_kind === "assignment" && (state === "dispatched" || state === "pending")) {
        const acc = actBtn(doc, t("v3_org_assign_accept"), "accept", "xv1-button--primary", ariaOf("v3_org_assign_accept", card.summary));
        const dec = actBtn(doc, t("v3_org_assign_decline"), "decline", null, ariaOf("v3_org_assign_decline", card.summary));
        const resch = actBtn(doc, t("v3_org_assign_reschedule"), "reschedule", "xv1-button--quiet", ariaOf("v3_org_assign_reschedule", card.summary));
        const respond = response => runCardAction(actions, status, t, "respond assignment", () => {
          const key = P() && typeof P().newKey === "function" ? P().newKey() : String(Date.now());
          return ctx.api.post("/v2/commands/compartments.respond_assignment", { assignment_id: card.ref_id, response }, { headers: { "Idempotency-Key": key } });
        }, () => {
          state = response === "accept" ? "accepted" : "declined";
          status.textContent = t(response === "accept" ? "v3_org_assign_accepted" : "v3_org_assign_declined");
          paint();
        });
        acc.addEventListener("click", () => respond("accept"));
        dec.addEventListener("click", () => P().confirm({ doc, t, box, confirm: confirmSlot }, dec, "v3_org_assign_confirm_decline", () => respond("decline")));
        resch.addEventListener("click", () => {
          if (typeof ctx.prefill !== "function") return;
          ctx.prefill(t("v3_org_reschedule_prefill", { org: String(card.org_name || ""), summary: String(card.summary || "") }));
          status.textContent = t("v3_org_reschedule_hint");
        });
        actions.append(acc, dec, resch);
      } else if (card.item_kind === "approval" && (state === "waiting" || state === "pending")) {
        const yes = actBtn(doc, t("v3_org_approval_approve"), "approve", "xv1-button--primary", ariaOf("v3_org_approval_approve", card.summary));
        const no = actBtn(doc, t("v3_org_approval_reject"), "reject", null, ariaOf("v3_org_approval_reject", card.summary));
        const decide = approved => runCardAction(actions, status, t, "org approval",
          () => ctx.api.post("/v2/decisions/" + encodeURIComponent(card.ref_id), { approved }),
          () => { state = approved ? "approved" : "rejected"; status.textContent = t(approved ? "decision_approved" : "decision_declined"); paint(); });
        yes.addEventListener("click", () => decide(true));
        no.addEventListener("click", () => decide(false));
        actions.append(yes, no);
      }
    };

    if (card.item_kind === "approval" && (state === "waiting" || state === "pending")) {
      offs.push(kit().watchDecision(ctx, card.ref_id, out => {
        state = out === "approved" ? "approved" : "rejected";
        status.textContent = kit().settledText(ctx, out);
        paint();
      }));
    }
    if (card.item_kind === "assignment") {
      for (const ev of ["organization.AssignmentUpdated", "organization.AssignmentAccepted"]) {
        offs.push(subscribeEvent(ctx, ev, e => {
          if (e && e.payload && e.payload.assignment_id === card.ref_id && e.payload.state) { state = String(e.payload.state); paint(); }
        }));
      }
    }
    paint();
    box.xv1Dispose = () => { for (const off of offs.splice(0)) off(); };
    return box;
  }

  // ---- 3. market_risk：非官方市场插件风险确认卡 ----

  /** 渲染非官方插件风险提醒卡：首次点「仍然安装」先出卡内二次确认，确认后才发 risk_accepted: true。 */
  function marketRiskCard(card, ctx) {
    const { document: doc, t } = ctx;
    const box = kit().groupFrame(ctx, "market_risk", "v3_card_risk_label");
    box.setAttribute("data-plugin-id", String(card.plugin_id));
    const banner = kit().el(doc, "p", "xv1-v3-risk-banner", t("v3_risk_unofficial_banner"));
    const meta = kit().el(doc, "p", "xv1-msg-card-title", t("v3_risk_plugin_meta", {
      name: String(card.display_name || card.plugin_id), id: String(card.plugin_id), version: String(card.version),
    }));
    const warnList = kit().el(doc, "ul", "xv1-more-list");
    for (const w of card.warnings || []) warnList.appendChild(kit().el(doc, "li", null, warningLabel(t, w)));
    const hosts = Array.isArray(card.network_hosts) ? card.network_hosts : [];
    const hostLine = kit().el(doc, "p", "xv1-msg-card-meta",
      t("v3_risk_hosts_title") + ": " + (hosts.length ? hosts.join(", ") : t("v3_risk_hosts_none")));
    const actions = kit().el(doc, "div", "xv1-msg-card-actions");
    const confirmSlot = kit().el(doc, "div");
    box.append(banner, meta, warnList, hostLine, actions, confirmSlot);
    const status = kit().statusLine(ctx, box);

    let state = String(card.state || "pending");
    let off = () => {};
    const paint = () => {
      box.setAttribute("data-state", state);
      actions.replaceChildren();
      confirmSlot.replaceChildren();
      if (state !== "pending") {
        status.textContent = t(state === "installed" ? "v3_risk_state_installed" : "v3_risk_state_cancelled");
        return;
      }
      const install = actBtn(doc, t("v3_risk_install"), "install", "xv1-button--primary");
      const cancel = actBtn(doc, t("v3_risk_cancel"), "cancel");
      nameBtn(install, t, "v3_risk_install_named", card.display_name || card.plugin_id);
      nameBtn(cancel, t, "v3_risk_cancel_named", card.display_name || card.plugin_id);
      install.addEventListener("click", () => {
        P().confirm({ doc, t, box, confirm: confirmSlot }, install, "v3_risk_confirm_text", () => runCardAction(actions, status, t, "risk install",
          () => ctx.api.post("/v2/market/install", {
            install_token: card.install_token, plugin_id: card.plugin_id, version: card.version, risk_accepted: true,
          }),
          () => { state = "installed"; paint(); }));
      });
      cancel.addEventListener("click", () => { state = "cancelled"; paint(); });
      actions.append(install, cancel);
      status.textContent = t("v3_risk_state_pending");
    };
    if (state === "pending") {
      off = subscribeEvent(ctx, "plugins.PluginInstalled", e => {
        if (e && e.payload && e.payload.plugin_id === card.plugin_id) { state = "installed"; paint(); }
      });
    }
    paint();
    box.xv1Dispose = () => { off(); };
    return box;
  }

  // ---- 4. skill_proposal：管家提议新本事卡 ----

  /** 渲染管家提议新本事卡：pending_owner 给「同意启用 / 不用了」；approved 且有上一版给「退回上一版」。 */
  function skillProposalCard(card, ctx) {
    const { document: doc, t } = ctx;
    const box = kit().groupFrame(ctx, "skill_proposal", card.capability_kind === "artisan" ? "v3_card_proposal_artisan" : "v3_card_proposal_skill");
    box.setAttribute("data-proposal-id", String(card.proposal_id));
    box.setAttribute("data-plugin-id", String(card.plugin_id));
    const title = kit().el(doc, "p", "xv1-msg-card-title", String(card.title || ""));
    title.setAttribute("data-role", "title");
    const why = kit().el(doc, "p", "xv1-msg-card-meta", t("v3_proposal_why", { why: String(card.why_repeated || "") }));
    const gate = kit().el(doc, "p", "xv1-msg-card-meta", t("v3_proposal_gate_summary", {
      tests: Number(card.tests_passed || 0), closure: Math.round(Number(card.eval_closure || 0) * 100),
    }));
    const stateLine = kit().el(doc, "p", "xv1-msg-card-meta");
    stateLine.setAttribute("data-role", "proposal-state");
    const actions = kit().el(doc, "div", "xv1-msg-card-actions");
    box.append(title, why, gate, stateLine, actions);
    const status = kit().statusLine(ctx, box);

    let state = String(card.state || "pending_owner");
    let prevVersion = card.previous_version || null;
    const offs = [];
    const paint = () => {
      box.setAttribute("data-state", state);
      actions.replaceChildren();
      const key = "v3_proposal_state_" + state;
      const loc = XV1.locales[XV1.i18n.locale()] || {};
      stateLine.textContent = Object.prototype.hasOwnProperty.call(loc, key) ? t(key) : state;
      if (state === "pending_owner") {
        const yes = actBtn(doc, t("v3_proposal_approve"), "approve", "xv1-button--primary");
        const no = actBtn(doc, t("v3_proposal_reject"), "reject");
        nameBtn(yes, t, "v3_proposal_approve_named", card.title);
        nameBtn(no, t, "v3_proposal_reject_named", card.title);
        yes.addEventListener("click", () => runCardAction(actions, status, t, "approve proposal",
          () => ctx.api.post("/v2/evolution/proposals/" + encodeURIComponent(card.proposal_id) + "/approve", {}),
          res => {
            if (res && res.previous_version) prevVersion = res.previous_version;
            state = "approved";
            status.textContent = t("v3_proposal_state_approved");
            paint();
          }));
        no.addEventListener("click", () => runCardAction(actions, status, t, "reject proposal",
          () => ctx.api.post("/v2/evolution/proposals/" + encodeURIComponent(card.proposal_id) + "/reject", {}),
          () => { state = "rejected"; status.textContent = t("v3_proposal_state_rejected"); paint(); }));
        actions.append(yes, no);
      } else if (state === "approved" && prevVersion) {
        const rb = actBtn(doc, t("v3_proposal_rollback"), "rollback", "xv1-button--quiet");
        nameBtn(rb, t, "v3_proposal_rollback_named", card.title);
        rb.addEventListener("click", () => runCardAction(actions, status, t, "rollback capability",
          () => ctx.api.post("/v2/plugins/" + encodeURIComponent(card.plugin_id) + "/rollback", {}),
          res => {
            const ver = (res && res.version) || prevVersion;
            state = "rolled_back";
            prevVersion = null;
            status.textContent = t("v3_proposal_rolled_back_to", { version: String(ver) });
            paint();
          }));
        actions.append(rb);
      }
    };
    for (const [ev, next] of [["evolution.CapabilityApproved", "approved"], ["evolution.CapabilityRejected", "rejected"], ["evolution.CapabilityRolledBack", "rolled_back"]]) {
      offs.push(subscribeEvent(ctx, ev, e => {
        const p = e && e.payload;
        if (!p) return;
        if (p.proposal_id === card.proposal_id || (ev === "evolution.CapabilityRolledBack" && p.plugin_id === card.plugin_id)) {
          state = next;
          if (next === "rolled_back") prevVersion = null;
          paint();
        }
      }));
    }
    paint();
    box.xv1Dispose = () => { for (const off of offs.splice(0)) off(); };
    return box;
  }

  XV1.cards.register("cross_compartment", crossCompartmentCard);
  XV1.cards.register("org_item", orgItemCard);
  XV1.cards.register("market_risk", marketRiskCard);
  XV1.cards.register("skill_proposal", skillProposalCard);
  XV1.v3.cards = { crossCompartmentCard, orgItemCard, marketRiskCard, skillProposalCard, compartmentLabel, warningLabel };
})(globalThis);
