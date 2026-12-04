// 拟稿卡与拟稿面板（N8 稿第 5.3 节）：看、改、发、丢、撤回邀请、署名预览；对话里的 draft 卡、概览「看拟稿」、「更多」列表项共用。
//
// XV1.v2.outbound：
//   panel(source, ctx, opts) -> 元素（div[data-card=draft]，role=group，以小标题与主题 aria-labelledby）：
//     source：拟稿号（字符串，经 ctx.live 取 DraftView），或一份 DraftView（先照它画；之后本稿的事件来了、或在面板上办了事才开始现取）。
//     ctx：卡片上下文 { api, t, document, live（XV1.v2.live 的实例；缺时按 api/stream 取同页实例）, stream?, now, timezone, ownerName }。
//     opts：{ card?: DraftCard 快照（没有视图前照它画；sign_as 定「同意时」的署名）,
//             decision?: 同一件事的判定（卡片或 /v2/decisions 的一项）：等待行、依据行与判定按钮画进面板，订阅它的收尾事件,
//             decide?: 缺省真；假时不画在等稿的「发出 / 不发」（概览「等我」那一项自己有按钮），只留「改一改」 }。
//     元素上挂 xv1Dispose()：撤下现取与事件订阅（面板从页面上拿掉时调；对话里的卡不必调）。
//   card(card, ctx, decision?)：登记给 XV1.cards 的 draft 渲染器，即 panel(card.draft_id, ctx, { card, decision })。
//   signLine(t, signAs, name) -> 文字：署名行（N1 第 5.4 节的句子）；signature(t, signAs, name) -> 署名本身或 null（主人的名义）。
//   LIMITS = { subject: 200, body: 20000 }。
// 先照快照画全部文字，按钮置不可点并 aria-busy；取到视图后按现时状态重画按钮：
//   draft → 发出（POST /v2/commands/outbound.send_{渠道} {draft_id, draft_version}，带 Idempotency-Key）、改一改、不要了（卡内确认后 discard_draft）；
//   pending → 发出 / 不发（POST /v2/decisions/{decision_id} {approved}）、改一改；sent 的邀请 → 撤回邀请（卡内确认后 cancel_invite）；
//   其余只写状态。invite_reply 没有视图：只照快照画，配判定的「照这样回 / 先不回」。404 收起按钮；网络错误留快照、给「重试」。
// 改稿：PUT /v2/outbound/drafts/{id} {expected_version, subject?, body?}，只带改了的项；409 draft_conflict 留住主人写的字、重取视图，
//   给「用我的改动再存一次」（带新版本号）与「放弃我的改动」；Esc 等于放弃，焦点回「改一改」。外来文字一律 textContent。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v2 = XV1.v2 || {};
  const LIMITS = { subject: 200, body: 20000 };
  const SEND = { mail: "outbound.send_mail", message: "outbound.send_message", invite: "outbound.send_invite" };
  const STATE_KEYS = { sent: "v2_draft_state_sent", failed: "v2_draft_state_failed", discarded: "v2_draft_state_discarded" };
  const DRAFT_EVENTS = ["DraftEdited", "Sent", "SendFailed", "DraftDiscarded", "InviteCancelled"].map(n => "outbound." + n);
  const DECISION_EVENTS = ["governance.DecisionMade", "governance.SilenceSettled", "governance.DecisionWithdrawn"];
  // 本页撤回过的邀请：DraftView 撤回后仍是 sent、没有「已撤回」的标记，只能在本页记住，免得再给「撤回邀请」
  const cancelled = new Set();

  const kit = () => XV1.cards.kit;

  /** 新的 Idempotency-Key：有 randomUUID 用它，没有（非安全上下文）用随机字节拼。 */
  function newKey() {
    const c = root.crypto;
    if (c && typeof c.randomUUID === "function") return c.randomUUID();
    return Array.from(c.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
  }

  /** 字数按码点算（与服务端的 len 一致）。 */
  const count = text => [...String(text)].length;

  /** 署名本身（N1 第 5.4 节）；主人的名义没有署名，给 null。 */
  function signature(t, sign, name) {
    if (sign === "butler") return t("v2_sign_butler", { name });
    if (sign === "butler_unconfirmed") return t("v2_sign_butler_unconfirmed", { name });
    return null;
  }

  /** 署名行：主人的名义「以你的名义发，不加署名」，其余「署名：…」。 */
  function signLine(t, sign, name) {
    const text = signature(t, sign, name);
    return text === null ? t("v2_draft_sign_owner") : t("v2_draft_sign_named", { signature: text });
  }

  /** 把快照、视图与判定并成一份要画的样子。 */
  function model(p) {
    const v = p.view;
    const s = p.snap || {};
    const names = list => (list || []).map(r => (typeof r === "string" ? r : r.name));
    const decisionId = (v && v.decision_id) || (p.decision && p.decision.decision_id) || s.decision_id || null;
    return {
      channel: v ? v.channel : s.channel, version: v ? v.version : null, editedBy: v ? v.edited_by : null,
      to: names(v ? v.to : s.to), cc: names(v ? v.cc : []), subject: v ? v.subject : s.subject,
      body: v ? v.body : s.preview, trust: v ? v.trust : null, signAs: v ? v.sign_as : null,
      state: v ? v.state : (decisionId ? "pending" : "draft"), decisionId,
      waitUntil: v ? v.wait_until : (p.decision ? p.decision.wait_until : null),
      onSilence: v ? v.on_silence : (p.decision ? p.decision.on_silence : null),
    };
  }

  /** 卡上称呼这份拟稿用的名字（按钮可读名里的对象）：主题，没有就收件人，再没有就正文开头。 */
  function objectName(p, m) {
    if (m.subject) return m.subject;
    if (m.to.length) return m.to.join(p.t("v2_draft_names_sep"));
    return String(m.body || "").slice(0, 40);
  }

  /** 同意（或主人自己发）时的署名：快照说署管家的就署管家，其余是主人的名义（「代发、还没确认」只属于到点自己发）。 */
  function approveSign(p) {
    return p.snap && p.snap.sign_as === "butler" ? "butler" : "owner";
  }

  /** 署名行的文字：已发出的按视图；在等且到点会办的两种都说；其余按同意时的署名。 */
  function signText(p, m) {
    const t = p.t;
    if (m.state === "sent") return m.signAs ? signLine(t, m.signAs, p.name) : null;
    if (m.state === "failed" || m.state === "discarded") return null;
    const sign = approveSign(p);
    if (m.state === "pending" && m.onSilence === "do" && !p.settled) {
      const silence = signature(t, "butler_unconfirmed", p.name);
      const own = signature(t, sign, p.name);
      return own === null ? t("v2_draft_sign_both_owner", { silence }) : t("v2_draft_sign_both_named", { signature: own, silence });
    }
    return signLine(t, sign, p.name);
  }

  /** 按现时状态该给的按钮（data-action 名）。 */
  function actionsFor(p, m) {
    if (p.phase === "gone" || p.settled && !p.view) return [];
    if (m.channel === "invite_reply") return p.decision ? ["reply-yes", "reply-no"] : [];
    if (m.state === "draft") return ["send", "edit", "discard"];
    if (m.state === "pending") return p.settled ? [] : p.decide ? ["send", "decline", "edit"] : ["edit"];
    if (m.state === "sent" && m.channel === "invite" && !cancelled.has(p.id)) return ["cancel-invite"];
    return [];
  }

  const LABELS = {
    send: "v2_draft_send", decline: "v2_draft_decline", edit: "v2_draft_edit", discard: "v2_draft_discard",
    "cancel-invite": "v2_draft_cancel_invite", "reply-yes": "v2_draft_reply_yes", "reply-no": "v2_draft_reply_no",
  };

  /** 一行文字（data-role 标好，测试与样式都按它找）。 */
  function textLine(p, role, text, className) {
    const node = kit().el(p.doc, "p", className || "xv1-msg-card-meta", text);
    node.setAttribute("data-role", role);
    return node;
  }

  /** 画小标题（渠道与徽标）、版本、收件人、主题、正文、署名。 */
  function drawText(p, m) {
    const { t, doc } = p;
    const label = p.box.firstChild;
    label.replaceChildren(m.channel ? t("v2_draft_label", { channel: t("v2_channel_" + m.channel) }) : t("v2_draft_label_plain"));
    if (m.trust === "external") {
      const badge = kit().el(doc, "span", "xv1-draft-badge", t("v2_draft_external"));
      badge.setAttribute("data-role", "trust-badge");
      label.append(" ", badge);
    }
    const sep = t("v2_draft_names_sep");
    const out = [];
    if (m.version !== null) {
      const key = m.editedBy === "owner" ? "v2_draft_version_owner" : m.editedBy === "butler" ? "v2_draft_version_butler" : "v2_draft_version";
      out.push(textLine(p, "version", t(key, { version: m.version })));
    }
    if (m.to.length) out.push(textLine(p, "to", t("v2_draft_to", { names: m.to.join(sep) })));
    if (m.cc.length) out.push(textLine(p, "cc", t("v2_draft_cc", { names: m.cc.join(sep) })));
    const subject = textLine(p, "subject", m.subject ? t("v2_draft_subject", { subject: m.subject }) : "", "xv1-msg-card-title");
    subject.setAttribute("id", p.subjectId);
    subject.hidden = !m.subject;
    const body = kit().el(doc, "pre", "xv1-msg-card-quote xv1-draft-body", String(m.body || ""));
    body.setAttribute("data-role", "body");
    out.push(subject, body);
    const sign = signText(p, m);
    if (sign) out.push(textLine(p, "sign-line", sign));
    p.text.replaceChildren(...out);
  }

  /** 在等时的等待行与依据行（判定的依据，视图里的到点时间与打算为准）。 */
  function drawWaiting(p, m) {
    p.wait.replaceChildren();
    if (m.state !== "pending" || p.settled || p.phase === "gone") return;
    const waiting = XV1.v2.waiting;
    const decision = { ...(p.decision || {}), draft_ref: p.id, wait_until: m.waitUntil, on_silence: m.onSilence };
    const node = waiting.line(p.doc, decision, { t: p.t, now: p.ctx.now, timezone: p.ctx.timezone });
    if (node) p.wait.append(node);
    const basis = p.decision ? waiting.basisLine(p.doc, p.decision.basis, p.t) : null;
    if (basis) p.wait.append(basis);
  }

  /** 状态行：已发出 / 没发出去 / 已丢弃 / 已撤回、不在了、取不到。 */
  function stateText(p, m) {
    if (p.phase === "gone") return p.t("v2_live_gone");
    if (p.phase === "failed") return p.t("v2_live_failed");
    if (m.state === "sent" && cancelled.has(p.id)) return p.t("v2_draft_state_cancelled");
    return STATE_KEYS[m.state] ? p.t(STATE_KEYS[m.state]) : "";
  }

  /** 画按钮：取到视图前不可点并 aria-busy；取不到时另给「重试」。 */
  function drawActions(p, m) {
    const { t, doc } = p;
    const name = objectName(p, m);
    const waitingForView = p.phase === "loading" || p.phase === "failed";
    const nodes = actionsFor(p, m).map(action => {
      const b = kit().button(doc, t(LABELS[action]), action === "send" || action === "reply-yes" ? "xv1-button--primary" : "");
      b.setAttribute("data-action", action);
      b.setAttribute("aria-label", t(LABELS[action] + "_named", { name }));
      if (action === "edit") b.setAttribute("aria-expanded", p.editor ? "true" : "false");
      if (waitingForView || p.busy) b.disabled = true;
      if (waitingForView) b.setAttribute("aria-busy", "true");
      b.addEventListener("click", () => { act(p, action, b); });
      return b;
    });
    if (p.phase === "failed") {
      const retry = kit().button(doc, t("v2_live_retry"), "xv1-button--quiet");
      retry.setAttribute("data-action", "retry");
      retry.addEventListener("click", () => { p.phase = "loading"; render(p); live(p).retry("draft", p.id); });
      nodes.push(retry);
    }
    p.actions.replaceChildren(...nodes);
    const state = stateText(p, m);
    p.state.textContent = state;
    p.state.hidden = !state;
  }

  /** 按现在知道的全部重画（编辑框、确认面板、结果行不动）。 */
  function render(p) {
    const m = model(p);
    drawText(p, m);
    drawWaiting(p, m);
    drawActions(p, m);
    if (p.editor) syncEditor(p, m);
  }

  /** 卡片上下文里的现时取用实例。 */
  function live(p) {
    if (!p.live) p.live = p.ctx.live || XV1.v2.live.of({ api: p.ctx.api, stream: p.ctx.stream || null, document: p.doc });
    return p.live;
  }

  /** 开始现取（只开一次）；已在看时作废缓存重取。 */
  function follow(p, refetch) {
    if (p.channelOnly || p.disposed) return;
    if (p.watching) { if (refetch) live(p).invalidate("draft", p.id); return; }
    p.watching = true;
    p.offs.push(live(p).watch("draft", p.id, view => {
      if (detached(p)) return;
      p.view = view;
      p.phase = "ok";
      render(p);
    }, reason => {
      if (detached(p)) return;
      p.phase = reason === "gone" ? "gone" : "failed";
      render(p);
    }));
  }

  /** 面板到过页面、现在又不在了：撤下订阅，之后的回调不再画。 */
  function detached(p) {
    if (p.box.isConnected) { p.seen = true; return false; }
    if (p.seen) { dispose(p); return true; }
    return false;
  }

  /** 撤下全部订阅。 */
  function dispose(p) {
    p.disposed = true;
    for (const off of p.offs.splice(0)) off();
  }

  /** 从视图起的面板：本稿或它的判定有事件来了才开始现取。 */
  function listenLazily(p) {
    const on = (type, key, value) => p.offs.push(live(p).listen(type, envelope => {
      const payload = envelope && envelope.payload;
      if (payload && payload[key] && payload[key] === value()) follow(p, false);
    }));
    for (const type of DRAFT_EVENTS) on(type, "draft_id", () => p.id);
    for (const type of DECISION_EVENTS) on(type, "decision_id", () => model(p).decisionId);
  }

  /** 把一行结果写进状态行（role=status）或告警行（role=alert）。 */
  function say(p, text, alert) {
    p.status.textContent = alert ? "" : text;
    if (alert) {
      if (!p.alert) {
        p.alert = kit().el(p.doc, "p", "xv1-msg-card-status xv1-draft-alert");
        p.alert.setAttribute("role", "alert");
        p.status.before(p.alert);
      }
      p.alert.textContent = text;
    } else if (p.alert) { p.alert.remove(); p.alert = null; }
  }

  /** 接口错误说给主人听：4xx 带理由，其余「没办成」。 */
  function failText(p, err) {
    if (err instanceof XV1.ApiError && err.status < 500 && err.message) return p.t("decision_not_done", { reason: err.message });
    return p.t("card_failed");
  }

  /** 办一件事（发请求期间按钮都不可点），办完重取视图。 */
  async function run(p, request) {
    p.busy = true;
    render(p);
    say(p, "");
    let result = null;
    let error = null;
    try { result = await request(); } catch (err) { error = err; }
    p.busy = false;
    if (error) {
      if (!(error instanceof XV1.ApiError)) root.console.warn("xv1: draft action failed: " + p.id, error);
      say(p, failText(p, error), true);
    } else if (result && result.ok === false) say(p, p.t("decision_not_done", { reason: String(result.reason || p.t("card_failed")) }), true);
    render(p);
    if (!error) follow(p, true);
    return error ? null : result;
  }

  /** 发命令：带 Idempotency-Key；没拿到结论（断网、5xx）前重试沿用同一个。 */
  function command(p, name, body) {
    if (!p.keys[name]) p.keys[name] = newKey();
    return run(p, async () => {
      try {
        const result = await p.ctx.api.post("/v2/commands/" + encodeURIComponent(name), body, { headers: { "Idempotency-Key": p.keys[name] } });
        delete p.keys[name];
        return result;
      } catch (err) {
        if (err instanceof XV1.ApiError && err.status < 500) delete p.keys[name];
        throw err;
      }
    });
  }

  /** 在等的事：拍板 POST /v2/decisions/{id} {approved}。 */
  async function decide(p, approved) {
    const id = model(p).decisionId;
    const result = await run(p, () => p.ctx.api.post("/v2/decisions/" + encodeURIComponent(id), { approved }));
    if (result && result.ok) {
      p.settled = approved ? "approved" : "declined";
      p.box.setAttribute("data-decided", p.settled);
      say(p, p.t(approved ? "decision_approved" : "decision_declined"));
      render(p);
    }
  }

  /** 点了一个动作按钮。 */
  function act(p, action, origin) {
    const m = model(p);
    if (action === "send" && m.state === "draft") command(p, SEND[m.channel], { draft_id: p.id, draft_version: m.version });
    else if (action === "send" || action === "reply-yes") decide(p, true);
    else if (action === "decline" || action === "reply-no") decide(p, false);
    else if (action === "edit") { if (p.editor) closeEditor(p); else openEditor(p); }
    else if (action === "discard") confirm(p, origin, "v2_draft_confirm_discard", () => command(p, "outbound.discard_draft", { draft_id: p.id }));
    else if (action === "cancel-invite") {
      confirm(p, origin, "v2_draft_confirm_cancel", async () => {
        const result = await command(p, "outbound.cancel_invite", { draft_id: p.id });
        if (result && result.ok) { cancelled.add(p.id); render(p); say(p, p.t("v2_draft_state_cancelled")); }
      });
    }
  }

  /** 卡内二次确认：焦点进「确定」；取消时收起、焦点回原来那个按钮。 */
  function confirm(p, origin, textKey, onYes) {
    const action = origin.getAttribute("data-action");
    const back = () => { const b = p.actions.querySelector('[data-action="' + action + '"]'); if (b) b.focus(); };
    const box = kit().el(p.doc, "div", "xv1-draft-confirm");
    box.setAttribute("data-role", "confirm");
    box.append(textLine(p, "confirm-text", p.t(textKey)));
    const yes = kit().button(p.doc, p.t("v2_confirm_ok"), "xv1-button--primary");
    const no = kit().button(p.doc, p.t("v2_confirm_cancel"));
    yes.setAttribute("data-action", "confirm");
    no.setAttribute("data-action", "confirm-cancel");
    yes.addEventListener("click", () => { box.remove(); onYes(); });
    no.addEventListener("click", () => { box.remove(); back(); });
    box.addEventListener("keydown", event => { if (event.key === "Escape") { box.remove(); back(); } });
    box.append(yes, no);
    p.confirm.replaceChildren(box);
    yes.focus();
  }

  /** 一个带标签的输入框或文本框。 */
  function field(p, tag, labelKey, value) {
    const wrap = kit().el(p.doc, "label", "xv1-field xv1-draft-field");
    const input = p.doc.createElement(tag);
    if (tag === "input") input.type = "text";
    else input.rows = 6;
    input.className = (tag === "input" ? "xv1-input" : "xv1-textarea") + " xv1-draft-input";
    input.value = value;
    wrap.append(kit().el(p.doc, "span", "xv1-field-label", p.t(labelKey)), input);
    return { wrap, input };
  }

  /** 展开改稿：主题（这份有主题时）与正文，焦点进正文框；记下起点，保存时只带改了的项。 */
  function openEditor(p) {
    const m = model(p);
    if (!p.view) return;
    p.base = { subject: m.subject, body: m.body || "" };
    const box = kit().el(p.doc, "div", "xv1-draft-editor");
    box.setAttribute("data-role", "draft-editor");
    const subject = m.subject === null ? null : field(p, "input", "v2_draft_field_subject", m.subject);
    const body = field(p, "textarea", "v2_draft_field_body", m.body || "");
    const buttons = kit().el(p.doc, "div", "xv1-msg-card-actions");
    if (subject) box.append(subject.wrap);
    box.append(body.wrap, buttons);
    box.addEventListener("keydown", event => { if (event.key === "Escape") closeEditor(p); });
    p.editor = { box, subject: subject && subject.input, body: body.input, buttons, conflict: false };
    p.editorSlot.replaceChildren(box);
    render(p);
    body.input.focus();
  }

  /** 编辑框下面的按钮：平时「保存」「放弃我的改动」，冲突后「用我的改动再存一次」（还能改时）与「放弃我的改动」。 */
  function syncEditor(p, m) {
    const e = p.editor;
    const editable = m.state === "draft" || m.state === "pending";
    const nodes = [];
    const add = (action, key, primary, fn) => {
      const b = kit().button(p.doc, p.t(key), primary ? "xv1-button--primary" : "");
      b.setAttribute("data-action", action);
      if (p.busy) b.disabled = true;
      b.addEventListener("click", fn);
      nodes.push(b);
    };
    if (!e.conflict) add("save", "v2_draft_save", true, () => { save(p); });
    else if (editable) add("save-again", "v2_draft_save_again", true, () => { save(p); });
    add("abandon", "v2_draft_abandon", false, () => { closeEditor(p); });
    e.buttons.replaceChildren(...nodes);
  }

  /** 收起编辑框（放弃改动），焦点回「改一改」。 */
  function closeEditor(p) {
    p.editor = null;
    p.editorSlot.replaceChildren();
    if (p.alert) { p.alert.remove(); p.alert = null; }
    render(p);
    const edit = p.actions.querySelector('[data-action="edit"]');
    if (edit) edit.focus();
  }

  /** 读编辑框里改了的项；超长时说明并给 null。 */
  function changes(p) {
    const e = p.editor;
    const out = {};
    if (e.subject && e.subject.value !== p.base.subject) out.subject = e.subject.value;
    if (e.body.value !== p.base.body) out.body = e.body.value;
    for (const key of ["subject", "body"]) {
      if (key in out && count(out[key]) > LIMITS[key]) {
        say(p, p.t("v2_draft_too_long", { field: p.t("v2_draft_field_" + key), max: LIMITS[key], count: count(out[key]) }), true);
        return null;
      }
    }
    return out;
  }

  /** 保存：PUT 只带改了的项与 expected_version（当前视图的版本）；409 draft_conflict 留字、重取、换成「再存一次」。 */
  async function save(p) {
    const body = changes(p);
    if (!body) return;
    if (!Object.keys(body).length) { say(p, p.t("v2_draft_no_change")); return; }
    p.busy = true;
    render(p);
    let result = null;
    let error = null;
    try {
      result = await p.ctx.api.put("/v2/outbound/drafts/" + encodeURIComponent(p.id), { expected_version: p.view.version, ...body });
    } catch (err) { error = err; }
    p.busy = false;
    if (error && error instanceof XV1.ApiError && error.status === 409) {
      p.editor.conflict = true;
      say(p, p.t("v2_draft_conflict"), true);
      render(p);
      follow(p, true);
      return;
    }
    if (error || (result && result.ok === false)) { say(p, error ? failText(p, error) : p.t("decision_not_done", { reason: String(result.reason) }), true); render(p); return; }
    const pending = model(p).state === "pending";
    closeEditor(p);
    const saved = p.t("v2_draft_saved", { version: result && result.data ? result.data.version : p.view.version + 1 });
    say(p, pending ? saved + " " + p.t("v2_draft_pending_note") : saved);
    follow(p, true);
  }

  /** 拟稿面板（见文件头）。 */
  function panel(source, ctx, opts) {
    const o = opts || {};
    const first = source && typeof source === "object" ? source : null;
    const snap = o.card || null;
    const id = first ? first.id : (typeof source === "string" ? source : snap && snap.draft_id);
    if (!id) throw new TypeError("outbound: panel needs a draft id or a DraftView");
    const box = kit().groupFrame(ctx, "draft", "v2_draft_label_plain");
    const p = {
      ctx, t: ctx.t, doc: ctx.document, id, snap, decision: o.decision || null, decide: o.decide !== false,
      view: first, phase: first ? "ok" : "loading", name: ctx.ownerName || "", box, offs: [], keys: {},
      channelOnly: (first ? first.channel : snap && snap.channel) === "invite_reply",
      subjectId: box.firstChild.getAttribute("id") + "-subject",
    };
    if (p.channelOnly) p.phase = "ok";
    p.text = kit().el(p.doc, "div", "xv1-draft-text");
    p.wait = kit().el(p.doc, "div", "xv1-draft-wait");
    p.state = textLine(p, "draft-state", "", "xv1-msg-card-meta xv1-draft-state");
    p.actions = kit().el(p.doc, "div", "xv1-msg-card-actions");
    p.confirm = kit().el(p.doc, "div", "xv1-draft-confirm-slot");
    p.editorSlot = kit().el(p.doc, "div", "xv1-draft-editor-slot");
    box.append(p.text, p.wait, p.state, p.actions, p.confirm, p.editorSlot);
    p.status = kit().statusLine(ctx, box);
    box.setAttribute("aria-labelledby", box.firstChild.getAttribute("id") + " " + p.subjectId);
    if (p.decision) {
      p.offs.push(kit().watchDecision(ctx, p.decision.decision_id, outcome => {
        if (p.settled) return;
        p.settled = outcome;
        box.setAttribute("data-decided", outcome);
        say(p, kit().settledText(ctx, outcome));
        render(p);
      }));
    }
    render(p);
    if (!p.channelOnly) { if (first) listenLazily(p); else follow(p, false); }
    box.xv1Dispose = () => { dispose(p); };
    return box;
  }

  /** 对话里的 draft 卡（XV1.cards 的渲染器）。 */
  function card(snapshot, ctx, decision) {
    return panel(snapshot.draft_id, ctx, { card: snapshot, decision: decision || null });
  }

  XV1.v2.outbound = { panel, card, signLine, signature, LIMITS };
  XV1.cards.register("draft", card);
})(globalThis);
