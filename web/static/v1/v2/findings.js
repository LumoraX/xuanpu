// 查证卡与会诊卡（N8 稿第 5.6 节）；对话里的卡与「更多」inquiry.list 的列表项共用面板。
// XV1.v2.findings.inquiryPanel / consultPanel(source, ctx, {card?}) -> 元素（role=group，挂 xv1Dispose()）：
//   source 是 id（经 ctx.live 现取）或一份视图（照它画、不发请求，本条事件来了才现取）。
// 查证：结论逐条标「待核实」；出处只认 http/https；看详情后才有记成已证实（卡内确认，PATCH /v2/memory/{id}）与撤回；
//   盯着的可「不用盯了」（inquiry.cancel）。会诊：分歧编号，「我来定」只预填不发；一致处折叠；成果走 kit.openArtifact。
// 外来文字一律 textContent。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v2 = XV1.v2 || {};
  const NAME_MAX = 20;
  const kit = () => XV1.cards.kit;
  const { live, follow, dispose, say, run, confirm, newKey, keepFocus } = XV1.v2.panel;

  /** 建一个元素（role 写进 data-role）。 */
  function el(p, tag, role, text, className) {
    const node = kit().el(p.doc, tag, className === undefined ? "xv1-msg-card-meta" : className, text);
    if (role) node.setAttribute("data-role", role);
    return node;
  }

  /** 截短到 NAME_MAX 个字。 */
  function short(text) {
    const chars = [...String(text || "").trim()];
    return chars.length > NAME_MAX ? chars.slice(0, NAME_MAX).join("") + "…" : chars.join("");
  }

  /** 动作按钮：取到视图前与办事中不可点。 */
  function act(p, action, label, named, onClick, target) {
    const b = kit().button(p.doc, label, action === "confirm" ? "xv1-button--primary" : "xv1-button--quiet");
    b.setAttribute("data-action", action);
    if (named) b.setAttribute("aria-label", named);
    if (target) b.setAttribute("data-target", target);
    const waiting = p.phase === "loading" || p.phase === "failed";
    if (waiting || p.busy) b.disabled = true;
    if (waiting) b.setAttribute("aria-busy", "true");
    b.addEventListener("click", () => { onClick(b); });
    return b;
  }

  /** 现取的状态：不在了、取不到，否则 null。 */
  const phaseText = p => (["gone", "failed"].includes(p.phase) ? p.t("v2_live_" + p.phase) : null);

  /** 取不到时的「重试」。 */
  function retry(p) {
    const b = kit().button(p.doc, p.t("v2_live_retry"), "xv1-button--quiet");
    b.setAttribute("data-action", "retry");
    b.addEventListener("click", () => { p.phase = "loading"; render(p); live(p).retry(p.kind, p.id); });
    return b;
  }

  /** 一条出处：http/https 画成外链（标题加域名、新窗口、不带来源），其余只画标题。 */
  function source(p, title, url) {
    let parsed = null;
    // 解析不了就不是链接（照样画标题），不是吞错
    try { parsed = new URL(String(url)); } catch (err) { parsed = null; }
    if (!parsed || !["http:", "https:"].includes(parsed.protocol)) return el(p, "span", null, String(title), "xv1-inquiry-source");
    const a = el(p, "a", null, p.t("v2_inquiry_source_host", { title: String(title), host: parsed.hostname }), "xv1-msg-card-file xv1-inquiry-source");
    const attrs = { href: parsed.href, target: "_blank", rel: "noopener noreferrer nofollow", referrerpolicy: "no-referrer" };
    for (const name of Object.keys(attrs)) a.setAttribute(name, attrs[name]);
    const arrow = el(p, "span", null, " \u2197", "");
    arrow.setAttribute("aria-hidden", "true");
    a.append(arrow, el(p, "span", null, " " + p.t("v2_inquiry_external"), "xv1-sr-only"));
    return a;
  }

  /** 问题行（aria-labelledby 指着它）。 */
  function title(p, text) {
    const node = el(p, "p", "question", String(text || ""), "xv1-msg-card-title");
    node.setAttribute("id", p.qid);
    return node;
  }

  /** 「出处：」一行；没有时 null。 */
  function sources(p, role, pairs) {
    if (!pairs.length) return null;
    const node = el(p, "p", role);
    node.append(p.t("v2_inquiry_sources"));
    pairs.forEach(([title, url], i) => { if (i) node.append(p.t("v2_inquiry_source_sep")); node.append(source(p, title, url)); });
    return node;
  }

  /** 一条结论，文字徽标在前。 */
  function finding(p, text) {
    const li = el(p, "li", "finding", undefined, "xv1-inquiry-finding");
    li.append(el(p, "span", "badge", p.t("v2_inquiry_badge"), "xv1-draft-badge xv1-inquiry-badge"), el(p, "span", "finding-text", String(text), ""));
    return li;
  }

  /** 查证的快照与视图并成一份（出处按地址去重）。 */
  function inquiryModel(p) {
    const v = p.view;
    if (!v) { const s = p.snap || {}; return { state: s.state, question: s.question, findings: s.findings || [], sources: s.sources || [], agree: s.agreeing_sources || 0 }; }
    const seen = new Map();
    for (const f of v.findings) for (const src of f.sources || []) if (!seen.has(src.url)) seen.set(src.url, [src.title, src.url]);
    return { state: v.state, question: v.question, findings: v.findings.map(f => f.text), sources: [...seen.values()], agree: v.agreeing_sources, view: v };
  }

  /** 查证的状态行。 */
  function inquiryState(p, m) {
    if (["open", "running"].includes(m.state)) return p.t("v2_inquiry_state_looking");
    if (m.state !== "resolved") return ["shelved", "failed", "cancelled"].includes(m.state) ? p.t("v2_inquiry_state_" + m.state) : "";
    const n = m.findings.length;
    return n > 1 ? p.t("v2_inquiry_state_resolved", { count: n }) : p.t(n ? "v2_inquiry_state_resolved_one" : "v2_inquiry_state_resolved_none");
  }

  /** 盯到哪天、下次几时查。 */
  function watchText(p, v) {
    const date = new Intl.DateTimeFormat(XV1.i18n.locale() === "zh" ? "zh-CN" : "en", { month: "long", day: "numeric", timeZone: p.ctx.timezone || undefined }).format(new Date(v.watch.until));
    return v.next_check_at ? p.t("v2_inquiry_watch", { date, time: p.ctx.formatDateTime(v.next_check_at) }) : p.t("v2_inquiry_watch_until", { date });
  }

  /** 看详情：逐条出处，有断言的给记成已证实 / 撤回。 */
  function inquiryDetails(p, v) {
    const list = el(p, "ul", "details", undefined, "xv1-inquiry-findings");
    for (const f of v.findings) {
      const li = finding(p, f.text);
      const src = sources(p, "detail-sources", (f.sources || []).map(s => [s.title, s.url]));
      if (src) li.append(src);
      const aid = f.assertion_id;
      const done = aid && p.marked[aid];
      if (done) li.append(el(p, "p", "marked", p.t("v2_inquiry_" + done)));
      else if (aid) {
        const row = el(p, "div", null, undefined, "xv1-msg-card-actions");
        const name = short(f.text);
        row.append(
          act(p, "verify", p.t("v2_inquiry_verify"), p.t("v2_inquiry_verify_named", { name }), b => { confirm(p, b, "v2_inquiry_confirm_verify", () => mark(p, aid, "verified")); }, aid),
          act(p, "retract", p.t("v2_inquiry_retract"), p.t("v2_inquiry_retract_named", { name }), () => { mark(p, aid, "retracted"); }, aid));
        li.append(row);
      }
      list.append(li);
    }
    return list;
  }

  /** 画查证卡的正文与按钮。 */
  function drawInquiry(p) {
    const m = inquiryModel(p);
    const v = m.view;
    const head = el(p, "div", null, undefined, "xv1-inquiry-head");
    head.append(el(p, "span", "inquiry-state", phaseText(p) || inquiryState(p, m), ""));
    if (v) head.append(el(p, "span", "searches", p.t("v2_inquiry_searches", { used: v.searches_used, max: v.max_searches }), ""));
    const out = [head];
    const watching = Boolean(v && v.watch && !["cancelled", "failed"].includes(v.state) && p.phase === "ok");
    if (watching) out.push(el(p, "p", "watch", watchText(p, v)));
    if (m.findings.length) {
      const list = el(p, "ul", "findings", undefined, "xv1-inquiry-findings");
      list.append(...m.findings.map(text => finding(p, text)));
      out.push(list);
    }
    if (m.agree >= 2) out.push(el(p, "p", "agreeing", m.agree === 2 ? p.t("v2_inquiry_agree_two") : p.t("v2_inquiry_agree_many", { count: m.agree })));
    const src = sources(p, "sources", m.sources);
    if (src) out.push(src);
    const actions = el(p, "div", null, undefined, "xv1-msg-card-actions");
    const name = short(m.question);
    if (m.findings.length) {
      const details = act(p, "details", p.t("v2_inquiry_details"), p.t("v2_inquiry_details_named", { name }), () => { p.open = !p.open; render(p); });
      details.setAttribute("aria-expanded", p.open && v ? "true" : "false");
      actions.append(details);
    }
    if (watching) actions.append(act(p, "unwatch", p.t("v2_inquiry_unwatch"), p.t("v2_inquiry_unwatch_named", { name }), b => { confirm(p, b, "v2_inquiry_confirm_unwatch", () => unwatch(p)); }));
    if (p.phase === "failed") actions.append(retry(p));
    out.push(actions);
    if (p.open && v) out.push(inquiryDetails(p, v));
    return [title(p, m.question), ...out];
  }

  /** 记成已证实 / 撤回（主人本人执行）。 */
  function mark(p, aid, state) {
    run(p, () => p.ctx.api.patch("/v2/memory/" + encodeURIComponent(aid), { state }), () => { p.marked[aid] = state; say(p, p.t("v2_inquiry_" + state)); }, true);
  }

  /** 不用盯了：inquiry.cancel，办完重取。 */
  function unwatch(p) {
    const headers = { "Idempotency-Key": newKey() };
    run(p, () => p.ctx.api.post("/v2/commands/inquiry.cancel", { inquiry_id: p.id }, { headers }), () => { say(p, p.t("v2_inquiry_unwatched")); });
  }

  /** 会诊的快照与视图并成一份。 */
  function consultModel(p) {
    const v = p.view || {};
    const s = p.snap || {};
    const pick = key => (p.view ? v[key] : s[key]);
    return { state: pick("state"), question: pick("question"), artisans: pick("artisan_ids") || [], conclusion: pick("conclusion"), disagreements: pick("disagreements") || [], agreements: v.agreements || [], artifacts: v.artifact_ids || [] };
  }

  /** 匠人名，不认识的照 id。 */
  function artisanName(id) {
    const table = (XV1.locales && XV1.locales[XV1.i18n.locale()]) || {};
    const key = "v2_artisan_" + id;
    return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : String(id);
  }

  /** 会诊的状态行。 */
  function consultState(p, m) {
    if (m.state === "running") return p.t("v2_consult_state_running", { count: m.artisans.length });
    return ["comparing", "concluded", "failed", "cancelled"].includes(m.state) ? p.t("v2_consult_state_" + m.state) : "";
  }

  /** 分歧编号；有输入框时给「我来定」。 */
  function disagreements(p, m) {
    const list = el(p, "ol", "disagreements", undefined, "xv1-consult-disagreements");
    m.disagreements.forEach((text, i) => {
      const li = el(p, "li", null, undefined, "xv1-consult-item");
      li.append(el(p, "span", "disagreement", String(text), ""));
      if (typeof p.ctx.prefill === "function") li.append(act(p, "decide", p.t("v2_consult_decide"), p.t("v2_consult_decide_named", { n: i + 1 }), () => { decide(p, i, String(text)); }));
      list.append(li);
    });
    return [el(p, "p", "disagreements-title", p.t("v2_consult_disagreements")), list];
  }

  /** 一致的地方折叠，重画时保留展开。 */
  function agreements(p, m) {
    const before = p.body.querySelector("details");
    const fold = el(p, "details", "agreements", undefined, "xv1-consult-agreements");
    fold.open = Boolean(before && before.open);
    const list = el(p, "ul", null, undefined, "");
    list.append(...m.agreements.map(text => el(p, "li", null, String(text))));
    fold.append(el(p, "summary", null, p.t("v2_consult_agreements", { count: m.agreements.length }), ""), list);
    return fold;
  }

  /** 画会诊卡的正文与按钮。 */
  function drawConsult(p) {
    const m = consultModel(p);
    const out = [
      title(p, m.question),
      el(p, "p", "artisans", m.artisans.map(artisanName).join(p.t("v2_grant_sep"))),
      el(p, "p", "consult-state", phaseText(p) || consultState(p, m)),
    ];
    if (m.conclusion) out.push(el(p, "p", "conclusion", String(m.conclusion), "xv1-consult-conclusion"));
    if (m.disagreements.length) out.push(...disagreements(p, m));
    if (m.agreements.length) out.push(agreements(p, m));
    const actions = el(p, "div", null, undefined, "xv1-msg-card-actions");
    // 比对的成果在前（N7）
    const report = m.state === "concluded" ? m.artifacts.slice(0, 1) : [];
    const each = m.artifacts.slice(report.length);
    if (report.length) actions.append(act(p, "open-report", p.t("v2_consult_open_report"), null, b => { open(p, b, report); }));
    if (each.length) actions.append(act(p, "open-each", p.t("v2_consult_open_each"), null, b => { open(p, b, each); }));
    for (const b of actions.querySelectorAll("button")) if (p.opened[b.getAttribute("data-action")]) b.disabled = true;
    if (p.phase === "failed") actions.append(retry(p));
    out.push(actions);
    return out;
  }

  /** 打开几份成果；打不开的让按钮能再点。 */
  async function open(p, b, ids) {
    const action = b.getAttribute("data-action");
    p.opened[action] = true;
    b.disabled = true;
    for (const id of ids) {
      const slot = el(p, "div", null, undefined, "xv1-msg-card-artifact");
      slot.setAttribute("data-artifact-id", id);
      p.files.append(slot);
      if (!(await kit().openArtifact(p.ctx, id, slot, p.status))) { slot.remove(); p.opened[action] = false; }
    }
    render(p);
  }

  /** 我来定：预填一句、不发，卡下提示。 */
  function decide(p, i, text) {
    const topic = short(text.split(/[:\uff1a]/, 1)[0]);
    try { p.ctx.prefill(p.t("v2_consult_prefill", { n: i + 1, topic })); } catch (err) {
      root.console.error("xv1: consult prefill failed: " + p.id, err);
      say(p, p.t("card_failed"), true);
      return;
    }
    if (!p.hint) { p.hint = el(p, "p", "prefill-hint", p.t("v2_consult_prefill_hint")); p.status.before(p.hint); }
  }

  const KINDS = {
    inquiry: { idKey: "inquiry_id", viewId: "id", label: "v2_inquiry_label", draw: drawInquiry, events: ["InquiryProgressed", "InquiryResolved", "InquiryShelved"].map(n => "steward." + n) },
    consult: { idKey: "consult_id", viewId: "consult_id", label: "v2_consult_label", draw: drawConsult, events: ["workshop.ConsultStarted", "workshop.ConsultConcluded"] },
  };

  /** 重画正文与按钮。 */
  function render(p) {
    keepFocus(p, () => { p.body.replaceChildren(...p.k.draw(p)); });
  }

  /** 从视图起的面板：本条的事件来了才开始现取。 */
  function listenLazily(p) {
    for (const type of p.k.events) {
      p.offs.push(live(p).listen(type, envelope => {
        const payload = envelope && envelope.payload;
        if (!payload || payload[p.k.idKey] !== p.id || p.watching) return;
        Promise.resolve().then(() => { follow(p, true); });
      }));
    }
  }

  /** 面板骨架（见文件头）。 */
  function panel(kind, source, ctx, opts) {
    const k = KINDS[kind];
    const first = source && typeof source === "object" ? source : null;
    const snap = (opts && opts.card) || null;
    const id = first ? first[k.viewId] : (typeof source === "string" ? source : snap && snap[k.idKey]);
    if (!id) throw new TypeError("findings: " + kind + " panel needs an id or a view");
    const box = kit().groupFrame(ctx, kind, k.label);
    const p = { kind, k, ctx, t: ctx.t, doc: ctx.document, id, snap, view: first, phase: first ? "ok" : "loading", box, offs: [], marked: {}, opened: {} };
    p.redraw = () => { render(p); };
    p.body = el(p, "div", null, undefined, "xv1-findings-body");
    p.confirm = el(p, "div", null, undefined, "xv1-draft-confirm-slot");
    p.files = el(p, "div", null, undefined, "xv1-consult-files");
    box.append(p.body, p.confirm, p.files);
    p.status = kit().statusLine(ctx, box);
    p.qid = box.firstChild.getAttribute("id") + "-q";
    box.setAttribute("aria-labelledby", box.firstChild.getAttribute("id") + " " + p.qid);
    render(p);
    if (first) listenLazily(p); else follow(p, false);
    box.xv1Dispose = () => { dispose(p); };
    return box;
  }

  const inquiryPanel = (source, ctx, opts) => panel("inquiry", source, ctx, opts);
  const consultPanel = (source, ctx, opts) => panel("consult", source, ctx, opts);
  XV1.v2.findings = { inquiryPanel, consultPanel };
  XV1.cards.register("inquiry", (card, ctx) => inquiryPanel(card.inquiry_id, ctx, { card }));
  XV1.cards.register("consult", (card, ctx) => consultPanel(card.consult_id, ctx, { card }));
})(globalThis);
