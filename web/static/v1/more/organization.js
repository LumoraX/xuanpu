// 组织视角下「更多」按需面板（U1，仅在 me.kind === "organization" 时加载）：
// - people 栏：组织席位（成员坐 / 匠人坐 / 匠人起草成员复核）、换人交接（保留历史）与一键签发成员邀请；
// - matters 栏：组织目标（同时生效 ≤ 5 条，满 5 条置灰新建并提示先停用旧条）与席位交办进度。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.moreV3Sections = XV1.moreV3Sections || {};
  const MAX_GOALS = 5;
  const kit = () => XV1.cards.kit;

  /** 建元素帮手。 */
  function el(doc, tag, cls, text, role) {
    const node = kit().el(doc, tag, cls, text);
    if (role) node.setAttribute("data-role", role);
    return node;
  }

  /** 造带占位符与可读标签的输入框。 */
  function mkInput(doc, name, label, type, val) {
    const node = el(doc, "input", "xv1-input");
    node.type = type || "text";
    node.name = name;
    if (label) { node.placeholder = label; node.setAttribute("aria-label", label); }
    if (val !== undefined && val !== null) node.value = String(val);
    return node;
  }

  /** 造负责方式下拉框。 */
  function holderSelect(doc, t, value) {
    const sel = el(doc, "select", "xv1-input");
    sel.name = "holder_kind";
    sel.setAttribute("aria-label", t("v3_org_seat_holder_label"));
    for (const k of ["member", "artisan", "assisted"]) {
      const opt = el(doc, "option", null, t("v3_org_seat_holder_" + k));
      opt.value = k;
      sel.appendChild(opt);
    }
    if (value) sel.value = value;
    return sel;
  }

  const is404 = err => err instanceof XV1.ApiError && err.status === 404;
  const errText = (t, err) => (err instanceof XV1.ApiError && err.message ? err.message : t("more_network_failed"));
  const holderText = (t, k) => (k === "member" || k === "artisan" || k === "assisted" ? t("v3_org_seat_holder_" + k) : String(k || ""));

  // ---- people 栏：席位、换人交接与签发邀请 ----

  function mountPeople(ctx) {
    const { document: doc, t, api } = ctx;
    const node = el(doc, "div", "xv1-v3-section", null, "v3-org-people");
    const block = el(doc, "section", "xv1-v3-block", null, "org-seats-block");
    let disposed = false;

    const headRow = el(doc, "div", "xv1-v3-row");
    const inviteBtn = kit().button(doc, t("v3_org_invite_issue"), "xv1-button--primary");
    inviteBtn.setAttribute("data-action", "issue-invite");
    headRow.append(el(doc, "h3", null, t("v3_org_seats_title")), inviteBtn);

    const status = el(doc, "p", "xv1-more-status", null, "seats-status");
    status.setAttribute("role", "status");
    const listBox = el(doc, "div", null, null, "seats-list");

    inviteBtn.addEventListener("click", async () => {
      inviteBtn.disabled = true;
      status.textContent = t("more_submitting");
      try {
        const res = await api.post("/v2/federation/invites", { ttl_hours: 72 });
        if (disposed) return;
        const code = (res && (res.invite_id || (res.invite && res.invite.invite_id))) || JSON.stringify(res || {});
        status.textContent = t("v3_org_invite_issued", { code: String(code) });
      } catch (err) { if (!disposed) status.textContent = errText(t, err); }
      finally { inviteBtn.disabled = false; }
    });

    const addForm = el(doc, "form", "xv1-v3-form", null, "seat-add-form");
    const nameIn = mkInput(doc, "name", t("v3_org_seat_name"));
    const respIn = mkInput(doc, "responsibility", t("v3_org_seat_resp"));
    const slaIn = mkInput(doc, "sla_hours", t("v3_org_seat_sla_label"), "number", 24);
    slaIn.min = "1";
    slaIn.max = "720";
    const holderSel = holderSelect(doc, t);
    const memberIn = mkInput(doc, "member_binding_id", t("v3_org_seat_member_label"));
    const artisanIn = mkInput(doc, "artisan_id", t("v3_org_seat_artisan_label"));
    const approverWrap = el(doc, "label", "xv1-v3-radio-option");
    const approverBox = doc.createElement("input");
    approverBox.type = "checkbox";
    approverBox.name = "is_approver";
    approverWrap.append(approverBox, doc.createTextNode(t("v3_org_seat_approver_label")));
    const saveBtn = kit().button(doc, t("v3_org_seat_add_submit"), "xv1-button--primary");
    saveBtn.type = "submit";
    addForm.append(el(doc, "h4", null, t("v3_org_seat_add_title")), nameIn, respIn, slaIn, holderSel, memberIn, artisanIn, approverWrap, saveBtn);
    addForm.addEventListener("submit", async event => {
      event.preventDefault();
      const name = nameIn.value.trim();
      if (!name) return;
      saveBtn.disabled = true;
      try {
        await api.post("/v2/organizations/seats", {
          name, responsibility: respIn.value.trim(), sla_hours: Number(slaIn.value) || 24,
          holder_kind: holderSel.value, member_binding_id: memberIn.value.trim() || null,
          artisan_id: artisanIn.value.trim() || null, is_approver: Boolean(approverBox.checked),
        });
        if (disposed) return;
        nameIn.value = "";
        respIn.value = "";
        status.textContent = t("v3_org_seat_saved");
        await load();
      } catch (err) { if (!disposed) status.textContent = errText(t, err); }
      finally { saveBtn.disabled = false; }
    });

    const openHandover = (seat, slot) => {
      const form = el(doc, "form", "xv1-v3-inline-form", null, "handover-form");
      const sel = holderSelect(doc, t, seat.holder_kind || "member");
      const mIn = mkInput(doc, "member_binding_id", t("v3_org_seat_member_label"), "text", seat.member_binding_id || "");
      const aIn = mkInput(doc, "artisan_id", t("v3_org_seat_artisan_label"), "text", seat.artisan_id || "");
      const go = kit().button(doc, t("v3_org_seat_handover_submit"), "xv1-button--primary");
      go.type = "submit";
      go.setAttribute("data-action", "handover-submit");
      const cancel = kit().button(doc, t("v2_confirm_cancel"), "xv1-button--quiet");
      cancel.addEventListener("click", () => slot.replaceChildren());
      form.append(sel, mIn, aIn, go, cancel);
      form.addEventListener("submit", async event => {
        event.preventDefault();
        go.disabled = true;
        try {
          await api.post("/v2/organizations/seats/" + encodeURIComponent(seat.seat_id) + "/handover", {
            holder_kind: sel.value, member_binding_id: mIn.value.trim() || null, artisan_id: aIn.value.trim() || null,
          });
          if (disposed) return;
          status.textContent = t("v3_org_seat_handover_done", { name: String(seat.name) });
          await load();
        } catch (err) { if (!disposed) status.textContent = errText(t, err); go.disabled = false; }
      });
      slot.replaceChildren(form);
    };

    const load = async () => {
      listBox.replaceChildren(el(doc, "p", "xv1-muted", t("loading")));
      let res;
      try { res = await api.get("/v2/organizations/seats"); } catch (err) {
        if (disposed) return;
        if (is404(err)) { block.hidden = true; return; }
        listBox.replaceChildren(el(doc, "p", "xv1-error", errText(t, err)));
        return;
      }
      if (disposed) return;
      block.hidden = false;
      const seats = Array.isArray(res && res.seats) ? res.seats : [];
      if (!seats.length) { listBox.replaceChildren(el(doc, "p", "xv1-muted", t("v3_org_seats_empty"))); return; }
      const ul = el(doc, "ul", "xv1-more-list");
      for (const seat of seats) {
        const li = el(doc, "li", "xv1-more-item");
        li.setAttribute("data-seat-id", String(seat.seat_id));
        const row = el(doc, "div", "xv1-v3-row");
        const meta = el(doc, "div", "xv1-v3-inline-form");
        meta.append(el(doc, "strong", null, String(seat.name)),
          el(doc, "span", "xv1-v3-badge", holderText(t, seat.holder_kind)),
          el(doc, "span", "xv1-v3-badge", t("v3_org_seat_sla", { hours: Number(seat.sla_hours || 24) })));
        if (seat.is_approver) meta.appendChild(el(doc, "span", "xv1-v3-badge xv1-v3-badge--official", t("v3_org_seat_approver")));
        const slot = el(doc, "div");
        const handBtn = kit().button(doc, t("v3_org_seat_handover"), "xv1-button--quiet");
        handBtn.setAttribute("data-action", "handover");
        handBtn.addEventListener("click", () => openHandover(seat, slot));
        row.append(meta, handBtn);
        li.appendChild(row);
        if (seat.responsibility) li.appendChild(el(doc, "p", "xv1-muted", String(seat.responsibility)));
        li.appendChild(slot);
        ul.appendChild(li);
      }
      listBox.replaceChildren(ul);
    };

    block.append(headRow, status, listBox, addForm);
    node.appendChild(block);
    load();
    return { node, reload: load, dispose() { disposed = true; } };
  }

  // ---- matters 栏：组织目标（≤ 5 条）与席位交办进度 ----

  function mountMatters(ctx) {
    const { document: doc, t, api } = ctx;
    const node = el(doc, "div", "xv1-v3-section", null, "v3-org-matters");
    let disposed = false;
    let activeGoalCount = 0;

    const goalsBlock = el(doc, "section", "xv1-v3-block", null, "org-goals-block");
    const countBadge = el(doc, "span", "xv1-v3-badge", "", "goals-count");
    const goalHead = el(doc, "div", "xv1-v3-row");
    goalHead.append(el(doc, "h3", null, t("v3_org_goals_title")), countBadge);
    const goalNotice = el(doc, "p", "xv1-v3-risk-banner", "", "goals-limit-notice");
    goalNotice.hidden = true;
    const goalStatus = el(doc, "p", "xv1-more-status", null, "goals-status");
    goalStatus.setAttribute("role", "status");
    const goalsList = el(doc, "div", null, null, "goals-list");

    const goalForm = el(doc, "form", "xv1-v3-form", null, "goal-add-form");
    const gTitle = mkInput(doc, "title", t("v3_org_goal_title_label"));
    const gWhy = mkInput(doc, "why", t("v3_org_goal_why_label"));
    const gDeadline = mkInput(doc, "deadline", t("v3_org_goal_deadline_label"), "date");
    const gSeat = mkInput(doc, "responsible_seat_id", t("v3_org_goal_seat_label"));
    const gPrio = mkInput(doc, "priority", t("v3_org_goal_priority_label"), "number", 1);
    gPrio.min = "1";
    gPrio.max = "5";
    const gCriteria = mkInput(doc, "criteria", t("v3_org_goal_criteria_label"));
    const createGoalBtn = kit().button(doc, t("v3_org_goal_add_submit"), "xv1-button--primary");
    createGoalBtn.type = "submit";
    createGoalBtn.setAttribute("data-action", "create-goal");
    goalForm.append(el(doc, "h4", null, t("v3_org_goal_add_title")), gTitle, gWhy, gDeadline, gSeat, gPrio, gCriteria, createGoalBtn);

    goalForm.addEventListener("submit", async event => {
      event.preventDefault();
      if (activeGoalCount >= MAX_GOALS || !gTitle.value.trim()) return;
      createGoalBtn.disabled = true;
      try {
        await api.post("/v2/organizations/goals", {
          title: gTitle.value.trim(), why: gWhy.value.trim(), deadline: gDeadline.value || "2026-12-31",
          responsible_seat_id: gSeat.value.trim(), priority: Number(gPrio.value) || 1, criteria: gCriteria.value.trim() || null,
        });
        if (disposed) return;
        gTitle.value = "";
        gWhy.value = "";
        gCriteria.value = "";
        goalStatus.textContent = t("v3_org_goal_saved");
        await loadGoals();
      } catch (err) {
        if (!disposed) goalStatus.textContent = errText(t, err);
        if (activeGoalCount < MAX_GOALS) createGoalBtn.disabled = false;
      }
    });

    const loadGoals = async () => {
      goalsList.replaceChildren(el(doc, "p", "xv1-muted", t("loading")));
      let res;
      try { res = await api.get("/v2/organizations/goals"); } catch (err) {
        if (disposed) return;
        if (is404(err)) { goalsBlock.hidden = true; return; }
        goalsList.replaceChildren(el(doc, "p", "xv1-error", errText(t, err)));
        return;
      }
      if (disposed) return;
      goalsBlock.hidden = false;
      const all = Array.isArray(res && res.goals) ? res.goals : [];
      const active = all.filter(g => g.state !== "retired").sort((a, b) => Number(a.priority || 5) - Number(b.priority || 5));
      activeGoalCount = active.length;
      countBadge.textContent = t("v3_org_goals_count", { active: activeGoalCount, max: MAX_GOALS });
      const full = activeGoalCount >= MAX_GOALS;
      createGoalBtn.disabled = full;
      goalNotice.hidden = !full;
      goalNotice.textContent = full ? t("v3_org_goals_full") : "";
      if (!active.length) { goalsList.replaceChildren(el(doc, "p", "xv1-muted", t("v3_org_goals_empty"))); return; }
      const ul = el(doc, "ul", "xv1-more-list");
      for (const g of active) {
        const li = el(doc, "li", "xv1-more-item");
        li.setAttribute("data-goal-id", String(g.goal_id));
        const row = el(doc, "div", "xv1-v3-row");
        const retireBtn = kit().button(doc, t("v3_org_goal_retire"), "xv1-button--quiet");
        retireBtn.setAttribute("data-action", "retire-goal");
        retireBtn.addEventListener("click", async () => {
          retireBtn.disabled = true;
          try {
            await api.del("/v2/organizations/goals/" + encodeURIComponent(g.goal_id));
            if (disposed) return;
            goalStatus.textContent = t("v3_org_goal_retired", { title: String(g.title) });
            await loadGoals();
          } catch (err) { if (!disposed) goalStatus.textContent = errText(t, err); retireBtn.disabled = false; }
        });
        row.append(el(doc, "strong", null, "P" + String(g.priority) + " · " + String(g.title)), el(doc, "span", "xv1-muted", String(g.deadline || "")), retireBtn);
        li.appendChild(row);
        if (g.why) li.appendChild(el(doc, "p", "xv1-muted", String(g.why)));
        ul.appendChild(li);
      }
      goalsList.replaceChildren(ul);
    };
    goalsBlock.append(goalHead, goalNotice, goalStatus, goalsList, goalForm);

    const asgBlock = el(doc, "section", "xv1-v3-block", null, "org-assignments-block");
    asgBlock.appendChild(el(doc, "h3", null, t("v3_org_assignments_title")));
    const asgStatus = el(doc, "p", "xv1-more-status", null, "assignments-status");
    asgStatus.setAttribute("role", "status");
    const asgList = el(doc, "div", null, null, "assignments-list");
    const asgForm = el(doc, "form", "xv1-v3-inline-form", null, "assignment-dispatch-form");
    const aSeat = mkInput(doc, "seat_id", t("v3_org_goal_seat_label"));
    const aBrief = mkInput(doc, "brief", t("v3_org_assign_brief_label"));
    const aBtn = kit().button(doc, t("v3_org_assign_dispatch_submit"));
    aBtn.type = "submit";
    asgForm.append(aSeat, aBrief, aBtn);
    asgForm.addEventListener("submit", async event => {
      event.preventDefault();
      if (!aSeat.value.trim() || !aBrief.value.trim()) return;
      aBtn.disabled = true;
      try {
        await api.post("/v2/organizations/assignments", { seat_id: aSeat.value.trim(), brief: aBrief.value.trim() });
        if (disposed) return;
        aBrief.value = "";
        asgStatus.textContent = t("v3_org_assign_dispatched");
        await loadAssignments();
      } catch (err) { if (!disposed) asgStatus.textContent = errText(t, err); }
      finally { aBtn.disabled = false; }
    });

    const loadAssignments = async () => {
      asgList.replaceChildren(el(doc, "p", "xv1-muted", t("loading")));
      let res;
      try { res = await api.get("/v2/organizations/assignments"); } catch (err) {
        if (disposed) return;
        if (is404(err)) { asgBlock.hidden = true; return; }
        asgList.replaceChildren(el(doc, "p", "xv1-error", errText(t, err)));
        return;
      }
      if (disposed) return;
      asgBlock.hidden = false;
      const rows = Array.isArray(res && res.assignments) ? res.assignments : [];
      if (!rows.length) { asgList.replaceChildren(el(doc, "p", "xv1-muted", t("v3_org_assignments_empty"))); return; }
      const ul = el(doc, "ul", "xv1-more-list");
      for (const a of rows) {
        const li = el(doc, "li", "xv1-more-item");
        li.setAttribute("data-assignment-id", String(a.assignment_id));
        const row = el(doc, "div", "xv1-v3-row");
        row.append(el(doc, "strong", null, String(a.brief)), el(doc, "span", "xv1-v3-badge", String(a.state)));
        li.appendChild(row);
        ul.appendChild(li);
      }
      asgList.replaceChildren(ul);
    };

    asgBlock.append(asgStatus, asgList, asgForm);
    node.append(goalsBlock, asgBlock);
    loadGoals();
    loadAssignments();
    return { node, reload() { loadGoals(); loadAssignments(); }, dispose() { disposed = true; } };
  }

  XV1.moreV3Sections.people = { mount: mountPeople };
  XV1.moreV3Sections.matters = { mount: mountMatters };
})(globalThis);
