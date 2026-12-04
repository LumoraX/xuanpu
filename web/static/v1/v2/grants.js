// 授权卡与授权面板（N8 稿第 5.5 节）：复述、四行范围、理解行、按现时状态的按钮；对话里的 grant 卡与「更多 · 长期授权」列表项共用。
//
// XV1.v2.grants：
//   panel(source, ctx, opts) -> 元素（div[data-card=grant]，role=group，以小标题与复述 aria-labelledby）：
//     source：授权号（字符串，经 ctx.live 的 grant 种类取：整表一次 GET /v2/grants?state=all），
//       或一份 GrantView（先照它画、不发请求；本条的事件来了、或在面板上办了事才开始现取）。
//     ctx：卡片上下文 { api, t, document, live?, stream?, now, timezone, formatDateTime }。
//     opts：{ card?: GrantCard 快照（没有视图前照它画；reading 只在快照上） }。
//     元素上挂 xv1Dispose()：撤下现取与事件订阅。
//   card(card, ctx)：登记给 XV1.cards 的 grant 渲染器。localDay(ms, timezone) / addDays(day, n)：主人本地日期 YYYY-MM-DD。
// 按钮：proposed → 确认（POST /v2/grants/{id}/confirm）、不用了（命令 grants.discard_proposal {grant_id}；偏好理解的不给确认）；
//   active → 收回（卡内确认后 DELETE /v2/grants/{id}）、延期（日期框：最早明天、最晚今天加 365 天，默认原到期加 90 天，
//   POST …/extend {until: "YYYY-MM-DD"}）、用过 N 次（展开 GET …/uses?limit=50）；expired → 续到…（同延期）；revoked → 无。
// 外来文字（复述、对方称呼、动作名、条件）一律 textContent。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v2 = XV1.v2 || {};
  const EVENTS = ["GrantProposed", "GrantConfirmed", "GrantExtended", "GrantRevoked", "GrantExpired", "GrantUsed"].map(n => "governance." + n);
  const DAY = 86400000;
  const MAX_DAYS = 365;
  const EXTRA_DAYS = 90;
  const NAME_MAX = 20;
  const TAGS = { zh: "zh-CN", en: "en" };
  const kit = () => XV1.cards.kit;

  /** 某一刻在主人时区里的本地日期 YYYY-MM-DD。 */
  function localDay(ms, timezone) {
    const parts = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: timezone || undefined }).formatToParts(new Date(ms));
    const part = type => parts.find(x => x.type === type).value;
    return part("year") + "-" + part("month") + "-" + part("day");
  }

  /** YYYY-MM-DD 的那天 0 点（UTC 毫秒，只拿来算日子与格式化）。 */
  function dayMs(day) {
    const [y, mo, d] = day.split("-").map(Number);
    return Date.UTC(y, mo - 1, d);
  }

  /** 往后数 n 天。 */
  const addDays = (day, n) => new Date(dayMs(day) + n * DAY).toISOString().slice(0, 10);

  /** 一个本地日期写成「2027年3月2日」/「March 2, 2027」；withYear 假时「12月20日」/「December 20」。 */
  function dayText(day, withYear) {
    const opts = withYear ? { dateStyle: "long", timeZone: "UTC" } : { month: "long", day: "numeric", timeZone: "UTC" };
    return new Intl.DateTimeFormat(TAGS[XV1.i18n.locale()], opts).format(new Date(dayMs(day)));
  }

  /** 卡片上下文里的「现在」（毫秒）。 */
  const nowOf = p => (typeof p.ctx.now === "function" ? p.ctx.now() : Date.now());

  /** 把快照、视图并成一份要画的样子（快照里三样已是字符串，视图里取 label / title / text）。 */
  function model(p) {
    const v = p.view;
    const s = p.snap || {};
    const texts = (list, key) => (list || []).map(x => (typeof x === "string" ? x : String(x[key])));
    return {
      state: v ? v.state : s.state, summary: v ? v.summary : s.summary,
      who: v ? texts(v.counterparty, "label") : texts(s.counterparty),
      what: v ? texts(v.actions, "title") : texts(s.actions),
      conditions: v ? texts(v.conditions, "text") : texts(s.conditions),
      until: v ? v.until : s.until, schedule: v ? v.schedule : null,
      reading: s.reading || "grant", lapsed: Boolean(v && v.state === "expired" && !v.confirmed_at),
      uses: v ? v.uses_count : null,
    };
  }

  /** 按钮可读名里的对象：复述，过长截断。 */
  function objectName(m) {
    const chars = [...String(m.summary || "")];
    return chars.length > NAME_MAX ? chars.slice(0, NAME_MAX).join("") + "…" : chars.join("");
  }

  /** 按现时状态该给的按钮（data-action 名）。 */
  function actionsFor(p, m) {
    if (p.phase === "gone" || p.discarded) return [];
    if (m.state === "proposed") return m.reading === "preference" ? ["discard"] : ["confirm", "discard"];
    if (m.state === "active") return m.uses > 0 ? ["revoke", "extend", "uses"] : ["revoke", "extend"];
    if (m.state === "expired") return ["renew"];
    return [];
  }

  /** 状态行。 */
  function stateText(p, m) {
    if (p.discarded) return p.t("v2_grant_state_discarded");
    if (p.phase === "gone") return p.t("v2_live_gone");
    if (p.phase === "failed") return p.t("v2_live_failed");
    if (m.lapsed) return p.t("v2_grant_state_lapsed");
    return ["proposed", "active", "expired", "revoked"].includes(m.state) ? p.t("v2_grant_state_" + m.state) : "";
  }

  /** 「到什么时候」：日期，还在等或生效时加剩几天。 */
  function untilText(p, m) {
    if (!m.until) return "";
    const tz = p.ctx.timezone;
    const day = localDay(Date.parse(m.until), tz);
    const date = dayText(day, true);
    if (p.discarded || p.phase === "gone" || !["proposed", "active"].includes(m.state)) return date;
    const left = Math.round((dayMs(day) - dayMs(localDay(nowOf(p), tz))) / DAY);
    if (left > 1) return p.t("v2_grant_left_days", { date, count: left });
    if (left === 1) return p.t("v2_grant_left_day", { date });
    return left === 0 ? p.t("v2_grant_left_today", { date }) : date;
  }

  /** 定期的那一句：每周一 09:00：…；每月 5 日 09:00：…；12月20日 09:00 一次：…。 */
  function scheduleText(t, s) {
    if (!s) return null;
    if (s.kind === "weekly") return t("v2_grant_schedule_weekly", { weekday: t("v2_grant_weekday_" + s.day), time: s.at, brief: s.brief });
    if (s.kind === "monthly") return t("v2_grant_schedule_monthly", { day: s.day, time: s.at, brief: s.brief });
    if (s.kind === "once") return t("v2_grant_schedule_once", { date: dayText(s.on, false), time: s.at, brief: s.brief });
    throw new RangeError("grants: unknown schedule kind " + s.kind);
  }

  /** 一行文字（data-role 标好）。 */
  function textLine(p, tag, role, text, className) {
    const node = kit().el(p.doc, tag, className || "xv1-msg-card-meta", text);
    node.setAttribute("data-role", role);
    return node;
  }

  /** 四行范围：对谁、做什么（定期的另起一行）、条件（空写「没有别的条件」）、到什么时候。 */
  function scope(p, m) {
    const t = p.t;
    const dl = kit().el(p.doc, "dl", "xv1-grant-scope");
    const row = (labelKey, role, text, extra) => {
      dl.append(kit().el(p.doc, "dt", "xv1-grant-scope-label", t(labelKey)), textLine(p, "dd", role, text, "xv1-grant-scope-value"));
      if (extra) dl.append(textLine(p, "dd", extra.role, extra.text, "xv1-grant-scope-value"));
    };
    const schedule = scheduleText(t, m.schedule);
    row("v2_grant_who", "scope-who", m.who.join(t("v2_grant_sep")));
    row("v2_grant_what", "scope-what", m.what.join(t("v2_grant_sep")), schedule ? { role: "scope-schedule", text: schedule } : null);
    row("v2_grant_conditions", "scope-conditions", m.conditions.length ? m.conditions.join(t("v2_grant_cond_sep")) : t("v2_grant_no_conditions"));
    row("v2_grant_until", "scope-until", untilText(p, m));
    return dl;
  }

  /** 画复述、范围与理解行：偏好理解的总画那一句；长期授权的理解只在等确认时画。 */
  function drawText(p, m) {
    const summary = textLine(p, "p", "summary", String(m.summary || ""), "xv1-msg-card-title");
    summary.setAttribute("id", p.summaryId);
    const out = [summary, scope(p, m)];
    if (m.reading === "preference") out.push(textLine(p, "p", "reading", p.t("v2_grant_reading_preference")));
    else if (m.state === "proposed" && !p.discarded && p.phase !== "gone") {
      out.push(textLine(p, "p", "reading", p.t("v2_grant_reading_grant")), textLine(p, "p", "reading-note", p.t("v2_grant_reading_note")));
    }
    p.text.replaceChildren(...out);
  }

  /** 画按钮：取到视图前不可点并 aria-busy；取不到时另给「重试」。 */
  function drawActions(p, m) {
    const t = p.t;
    const name = objectName(m);
    const waiting = p.phase === "loading" || p.phase === "failed";
    const nodes = actionsFor(p, m).map(action => {
      const label = action === "uses" ? (m.uses === 1 ? t("v2_grant_uses_one") : t("v2_grant_uses", { count: m.uses })) : t("v2_grant_" + action);
      const b = kit().button(p.doc, label, action === "confirm" ? "xv1-button--primary" : "");
      b.setAttribute("data-action", action);
      b.setAttribute("aria-label", t("v2_grant_" + action + "_named", { name }));
      if (action === "extend" || action === "renew") b.setAttribute("aria-expanded", p.dates && p.dates.action === action ? "true" : "false");
      if (action === "uses") b.setAttribute("aria-expanded", p.usesOpen ? "true" : "false");
      if (waiting || p.busy) b.disabled = true;
      if (waiting) b.setAttribute("aria-busy", "true");
      b.addEventListener("click", () => { act(p, action, b); });
      return b;
    });
    if (p.phase === "failed") {
      const retry = kit().button(p.doc, t("v2_live_retry"), "xv1-button--quiet");
      retry.setAttribute("data-action", "retry");
      retry.addEventListener("click", () => { p.phase = "loading"; render(p); live(p).retry("grant", p.id); });
      nodes.push(retry);
    }
    p.actions.replaceChildren(...nodes);
    p.state.textContent = stateText(p, m);
  }

  /** 按现在知道的全部重画；日期框、用到记录跟着按钮走，按钮没了就收起。 */
  function render(p) {
    const m = model(p);
    const actions = actionsFor(p, m);
    if (p.dates && !actions.includes(p.dates.action)) { p.dates = null; p.dateSlot.replaceChildren(); }
    if (p.usesOpen && !actions.includes("uses")) { p.usesOpen = false; p.usesSlot.replaceChildren(); }
    drawText(p, m);
    drawActions(p, m);
  }

  /** 卡片上下文里的现时取用实例。 */
  function live(p) {
    if (!p.live) p.live = p.ctx.live || XV1.v2.live.of({ api: p.ctx.api, stream: p.ctx.stream || null, document: p.doc });
    return p.live;
  }

  /** 面板到过页面、现在又不在了：撤下订阅。 */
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

  /** 开始现取（只开一次）；refetch 时作废整表重取（缓存里那份是旧的才作废，免得和事件流的作废重复取）。 */
  function follow(p, refetch) {
    if (p.disposed) return;
    const l = live(p);
    if (refetch && (p.watching || l.peek("grant", p.id))) l.invalidate("grant", p.id);
    if (p.watching) return;
    p.watching = true;
    p.offs.push(l.watch("grant", p.id, view => {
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

  /** 从视图起的面板：本条的事件来了才开始现取（等同一事件的其余订阅者先作废，再看缓存）。 */
  function listenLazily(p) {
    for (const type of EVENTS) {
      p.offs.push(live(p).listen(type, envelope => {
        const payload = envelope && envelope.payload;
        if (!payload || payload.grant_id !== p.id || p.watching) return;
        Promise.resolve().then(() => { follow(p, true); });
      }));
    }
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

  /** 办一件事（期间按钮都不可点）；成功时回来的 GrantView 先画上，再作废缓存重取。 */
  async function run(p, request, onOk) {
    p.busy = true;
    render(p);
    say(p, "");
    let result = null;
    let error = null;
    try { result = await request(); } catch (err) { error = err; }
    p.busy = false;
    if (error) {
      if (!(error instanceof XV1.ApiError)) root.console.warn("xv1: grant action failed: " + p.id, error);
      say(p, failText(p, error), true);
    } else if (result && result.ok === false) say(p, p.t("decision_not_done", { reason: String(result.reason || p.t("card_failed")) }), true);
    else {
      if (result && result.data && result.data.id === p.id) { p.view = result.data; p.phase = "ok"; }
      onOk(result);
    }
    render(p);
    if (!error) follow(p, true);
  }

  /** 新的 Idempotency-Key。 */
  function newKey() {
    const c = root.crypto;
    if (c && typeof c.randomUUID === "function") return c.randomUUID();
    return Array.from(c.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
  }

  const path = (p, tail) => "/v2/grants/" + encodeURIComponent(p.id) + (tail || "");

  /** 点了一个动作按钮。 */
  function act(p, action, origin) {
    const api = p.ctx.api;
    if (action === "confirm") run(p, () => api.post(path(p, "/confirm")), () => { say(p, p.t("v2_grant_confirmed")); });
    else if (action === "discard") {
      const headers = { "Idempotency-Key": newKey() };
      run(p, () => api.post("/v2/commands/grants.discard_proposal", { grant_id: p.id }, { headers }), () => { p.discarded = true; say(p, p.t("v2_grant_discarded")); });
    } else if (action === "revoke") {
      confirm(p, origin, () => run(p, () => api.del(path(p)), () => { say(p, p.t("v2_grant_state_revoked")); }));
    } else if (action === "extend" || action === "renew") {
      if (p.dates) closeDates(p); else openDates(p, action);
    } else if (action === "uses") toggleUses(p);
  }

  /** 卡内二次确认：焦点进「确定」；取消时收起、焦点回原来那个按钮。 */
  function confirm(p, origin, onYes) {
    const action = origin.getAttribute("data-action");
    const back = () => { const b = p.actions.querySelector('[data-action="' + action + '"]'); if (b) b.focus(); };
    const box = kit().el(p.doc, "div", "xv1-draft-confirm");
    box.setAttribute("data-role", "confirm");
    box.append(textLine(p, "p", "confirm-text", p.t("v2_grant_confirm_revoke")));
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

  /** 延期 / 续到的可选范围与默认：最早明天、最晚今天加 365 天，默认原到期加 90 天（夹在范围里）。 */
  function dateRange(p) {
    const tz = p.ctx.timezone;
    const today = localDay(nowOf(p), tz);
    const min = addDays(today, 1);
    const max = addDays(today, MAX_DAYS);
    const until = model(p).until;
    const wanted = until ? addDays(localDay(Date.parse(until), tz), EXTRA_DAYS) : max;
    return { min, max, value: wanted < min ? min : wanted > max ? max : wanted };
  }

  /** 展开日期框，焦点进框；Esc 等于取消。 */
  function openDates(p, action) {
    const range = dateRange(p);
    const box = kit().el(p.doc, "div", "xv1-draft-editor xv1-grant-dates");
    box.setAttribute("data-role", "date-editor");
    const label = kit().el(p.doc, "label", "xv1-field xv1-draft-field");
    const input = p.doc.createElement("input");
    input.type = "date";
    input.className = "xv1-input xv1-draft-input";
    input.setAttribute("data-role", "grant-date");
    input.setAttribute("min", range.min);
    input.setAttribute("max", range.max);
    input.value = range.value;
    label.append(kit().el(p.doc, "span", "xv1-field-label", p.t("v2_grant_date_field")), input);
    const buttons = kit().el(p.doc, "div", "xv1-msg-card-actions");
    const save = kit().button(p.doc, p.t("v2_grant_date_save"), "xv1-button--primary");
    const cancel = kit().button(p.doc, p.t("v2_confirm_cancel"));
    save.setAttribute("data-action", "date-save");
    cancel.setAttribute("data-action", "date-cancel");
    save.addEventListener("click", () => { saveDate(p, input.value, range); });
    cancel.addEventListener("click", () => { closeDates(p); });
    buttons.append(save, cancel);
    box.append(label, buttons);
    box.addEventListener("keydown", event => { if (event.key === "Escape") closeDates(p); });
    p.dates = { action, box };
    p.dateSlot.replaceChildren(box);
    render(p);
    input.focus();
  }

  /** 收起日期框，焦点回原按钮。 */
  function closeDates(p) {
    const action = p.dates ? p.dates.action : null;
    p.dates = null;
    p.dateSlot.replaceChildren();
    if (p.alert) { p.alert.remove(); p.alert = null; }
    render(p);
    const b = action && p.actions.querySelector('[data-action="' + action + '"]');
    if (b) b.focus();
  }

  /** 延到选的那天：不在范围里当场说明、不发请求。 */
  function saveDate(p, value, range) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value < range.min || value > range.max) {
      say(p, p.t("v2_grant_date_range", { min: dayText(range.min, true), max: dayText(range.max, true) }), true);
      return;
    }
    run(p, () => p.ctx.api.post(path(p, "/extend"), { until: value }), () => {
      closeDates(p);
      say(p, p.t("v2_grant_extended", { date: dayText(value, true) }));
    });
  }

  /** 展开 / 收起用到的记录：每次展开现取 GET …/uses?limit=50，列时间与动作名（视图里有的写它的 title）。 */
  async function toggleUses(p) {
    if (p.usesOpen) { p.usesOpen = false; p.usesSlot.replaceChildren(); render(p); return; }
    p.usesOpen = true;
    render(p);
    let body = null;
    try { body = await p.ctx.api.get(path(p, "/uses"), { limit: 50 }); } catch (err) {
      if (!(err instanceof XV1.ApiError)) root.console.warn("xv1: grant uses failed: " + p.id, err);
      say(p, failText(p, err), true);
      p.usesOpen = false;
      render(p);
      return;
    }
    if (!p.usesOpen) return;
    const titles = new Map(((p.view && p.view.actions) || []).map(a => [a.name, a.title]));
    const uses = body.uses || [];
    const list = kit().el(p.doc, "ul", "xv1-grant-uses");
    list.setAttribute("data-role", "uses");
    for (const use of uses) {
      list.append(kit().el(p.doc, "li", "xv1-msg-card-meta", p.t("v2_grant_uses_item", { time: p.ctx.formatDateTime(use.at), action: titles.get(use.action) || use.action })));
    }
    p.usesSlot.replaceChildren(uses.length ? list : textLine(p, "p", "uses-empty", p.t("v2_grant_uses_empty")));
  }

  /** 授权面板（见文件头）。 */
  function panel(source, ctx, opts) {
    const o = opts || {};
    const first = source && typeof source === "object" ? source : null;
    const snap = o.card || null;
    const id = first ? first.id : (typeof source === "string" ? source : snap && snap.grant_id);
    if (!id) throw new TypeError("grants: panel needs a grant id or a GrantView");
    const box = kit().groupFrame(ctx, "grant", "v2_grant_label");
    const p = { ctx, t: ctx.t, doc: ctx.document, id, snap, view: first, phase: first ? "ok" : "loading", box, offs: [] };
    p.summaryId = box.firstChild.getAttribute("id") + "-summary";
    p.text = kit().el(p.doc, "div", "xv1-grant-text");
    p.state = textLine(p, "p", "grant-state", "", "xv1-msg-card-meta xv1-grant-state");
    p.actions = kit().el(p.doc, "div", "xv1-msg-card-actions");
    p.confirm = kit().el(p.doc, "div", "xv1-draft-confirm-slot");
    p.dateSlot = kit().el(p.doc, "div", "xv1-grant-date-slot");
    p.usesSlot = kit().el(p.doc, "div", "xv1-grant-uses-slot");
    box.append(p.text, p.state, p.actions, p.confirm, p.dateSlot, p.usesSlot);
    p.status = kit().statusLine(ctx, box);
    box.setAttribute("aria-labelledby", box.firstChild.getAttribute("id") + " " + p.summaryId);
    render(p);
    if (first) listenLazily(p); else follow(p, false);
    box.xv1Dispose = () => { dispose(p); };
    return box;
  }

  /** 对话里的 grant 卡（XV1.cards 的渲染器）。 */
  function card(snapshot, ctx) {
    return panel(snapshot.grant_id, ctx, { card: snapshot });
  }

  XV1.v2.grants = { panel, card, localDay, addDays };
  XV1.cards.register("grant", card);
})(globalThis);
