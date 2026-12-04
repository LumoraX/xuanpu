// 拟稿卡与拟稿面板（N8 T2，稿第 5.3 节）的真脚本行为：合成（验收 4）、按现时状态的按钮表（验收 5）、改稿与冲突（验收 6）、
// 署名行中英文（验收 7）、invite_reply 只读、404 与网络错误、外来正文只当文字、事件流重取、二次确认与焦点、面板复用。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

/** 起第二版首页并登记。 */
async function boot(opts) {
  const home = await m.bootV2(opts);
  envs.push(home.env);
  await home.env.flush();
  return home;
}
/** 一条消息里的卡片。 */
const cardsIn = (home, id) => home.$$('#xv1-conversation [data-id="' + id + '"] .xv1-msg-card');
/** 一条消息里的拟稿卡。 */
const draftIn = (home, id) => home.$('#xv1-conversation [data-id="' + id + '"] [data-card="draft"]');
/** 卡里可点的动作按钮名（data-action），按出现顺序。 */
const actionsOf = box => [...box.querySelectorAll(".xv1-msg-card-actions button")].map(b => b.getAttribute("data-action"));
/** 卡里按 data-action 找按钮。 */
const btn = (box, action) => box.querySelector('[data-action="' + action + '"]');
/** 某一行（data-role）的文字，没有时 null。 */
const line = (box, role) => { const n = box.querySelector('[data-role="' + role + '"]'); return n ? n.textContent : null; };
/** 控制台错误条数。 */
const errors = home => home.env.logsAt("error").length;

/** 一张 draft 卡（快照）。 */
function draftCard(id, extra) {
  return { ...m.card("draft_mail"), draft_id: id, decision_id: null, ...(extra || {}) };
}
/** 往假服务里加一份 DraftView。 */
function addDraft(lines, id, extra) {
  const base = m.fixture("drafts").drafts.find(d => d.id === "drf_3");
  lines.state.drafts.set(id, { ...base, id, ...(extra || {}) });
}
/** 在启动前加拟稿的 before 钩子：XV1 加载完后改假服务的状态（bootV2 先建 lines 再跑脚本，这里拿不到 lines，所以用 routes 覆盖）。 */
function extraDrafts(map) {
  return { "GET /v2/outbound/drafts/:id": req => map[req.params.id] || h.apiError(404, "draft_not_found") };
}

test("acceptance 4: a draft and its decision render as one draft card; send posts the decision exactly once", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-pair", [m.card("draft_mail"), m.card("decision_do")])] });
  const { env } = home;
  const kinds = [...cardsIn(home, "m-pair")].map(n => n.getAttribute("data-card"));
  assert.deepEqual(kinds, ["draft"]);
  assert.equal(home.$$('#xv1-conversation [data-card="decision"]').length, 0);
  const box = draftIn(home, "m-pair");
  assert.deepEqual(actionsOf(box), ["send", "decline", "edit"]);
  assert.equal(box.querySelectorAll('[data-action="send"]').length, 1, "one set of buttons");
  assert.ok(line(box, "wait-line").startsWith("到 12月8日 20:00 你还没回，我就照这份办"), line(box, "wait-line"));
  assert.equal(line(box, "basis-line"), "依据：你亲口说的");
  btn(box, "send").click();
  await env.flush();
  const posts = env.callsTo("POST /v2/decisions/:id");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/v2/decisions/dec_1");
  assert.deepEqual(h.plain(posts[0].body), { approved: true });
  assert.equal(env.callsTo("POST /v2/commands/:name").length, 0);
  const after = draftIn(home, "m-pair");
  assert.deepEqual(actionsOf(after), []);
  assert.equal(line(after, "draft-state"), "已发出。");
  assert.equal(line(after, "wait-line"), null);
  assert.equal(errors(home), 0);
});

test("snapshot first: all text drawn, buttons disabled and aria-busy until the live view arrives", async () => {
  const home = await boot({ locale: "zh", latency: 100, seed: [m.cardMessage("m-1", [m.card("draft_mail"), m.card("decision_do")])] });
  const box = draftIn(home, "m-1");
  assert.equal(line(box, "subject"), "主题：周五的安排");
  assert.equal(line(box, "body"), "老张，我这边晚十分钟，九点十分到。");
  const buttons = [...box.querySelectorAll(".xv1-msg-card-actions button")];
  assert.ok(buttons.length > 0 && buttons.every(b => b.disabled && b.getAttribute("aria-busy") === "true"));
  await home.env.tick(200);
  const live = draftIn(home, "m-1");
  assert.ok([...live.querySelectorAll(".xv1-msg-card-actions button")].every(b => !b.disabled && !b.hasAttribute("aria-busy")));
  assert.equal(line(live, "body"), "老张，我这边晚十分钟，九点十分到。\n\n陈明", "full body from the view, newlines kept");
  assert.equal(live.querySelector('[data-role="body"]').localName, "pre");
});

test("acceptance 5: the button table for draft, pending, sent invite, sent mail, failed, discarded; owner send carries an Idempotency-Key", async () => {
  const views = Object.fromEntries(m.fixture("drafts").drafts.map(d => [d.id, d]));
  const base = views.drf_3;
  views.drf_m = { ...base, id: "drf_m", channel: "mail", subject: "周五", state: "draft", version: 2 };
  views.drf_s = { ...base, id: "drf_s", channel: "mail", state: "sent", sign_as: "owner" };
  views.drf_f = { ...base, id: "drf_f", state: "failed" };
  views.drf_d = { ...base, id: "drf_d", state: "discarded" };
  views.drf_p = { ...views.drf_1, id: "drf_p", state: "sent", sign_as: "owner" };
  const seed = [
    m.cardMessage("m-draft", [draftCard("drf_m")]),
    m.cardMessage("m-pending", [draftCard("drf_1", { decision_id: "dec_1" })]),
    m.cardMessage("m-invite", [draftCard("drf_4", { channel: "invite" })]),
    m.cardMessage("m-mail", [draftCard("drf_s")]),
    m.cardMessage("m-failed", [draftCard("drf_f", { channel: "message" })]),
    m.cardMessage("m-gone", [draftCard("drf_d", { channel: "message" })]),
    m.cardMessage("m-stale", [draftCard("drf_p", { decision_id: "dec_7" })]),
  ];
  const home = await boot({ locale: "zh", seed, routes: { ...extraDrafts(views), "POST /v2/commands/:name": req => {
    views[req.body.draft_id].state = "sent";
    return m.result({ draft_id: req.body.draft_id });
  } } });
  const { env } = home;
  assert.deepEqual(actionsOf(draftIn(home, "m-draft")), ["send", "edit", "discard"]);
  assert.deepEqual(actionsOf(draftIn(home, "m-pending")), ["send", "decline", "edit"]);
  assert.deepEqual(actionsOf(draftIn(home, "m-invite")), ["cancel-invite"]);
  assert.deepEqual(actionsOf(draftIn(home, "m-mail")), []);
  assert.equal(line(draftIn(home, "m-mail"), "draft-state"), "已发出。");
  assert.deepEqual(actionsOf(draftIn(home, "m-failed")), []);
  assert.equal(line(draftIn(home, "m-failed"), "draft-state"), "没发出去。");
  assert.deepEqual(actionsOf(draftIn(home, "m-gone")), []);
  assert.equal(line(draftIn(home, "m-gone"), "draft-state"), "已丢弃。");
  assert.deepEqual(actionsOf(draftIn(home, "m-stale")), [], "snapshot pending, live sent: no send button");
  assert.equal(btn(draftIn(home, "m-stale"), "send"), null);
  btn(draftIn(home, "m-draft"), "send").click();
  await env.flush();
  const calls = env.callsTo("POST /v2/commands/:name");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, "/v2/commands/outbound.send_mail");
  assert.deepEqual(h.plain(calls[0].body), { draft_id: "drf_m", draft_version: 2 });
  assert.ok(/^[0-9a-f-]{16,}$/.test(calls[0].headers["idempotency-key"] || ""), "Idempotency-Key header");
  assert.deepEqual(actionsOf(draftIn(home, "m-draft")), []);
  assert.equal(line(draftIn(home, "m-draft"), "draft-state"), "已发出。");
  assert.equal(errors(home), 0);
});

test("discard and cancel-invite ask inside the card first; focus moves into the confirm and back", async () => {
  const home = await boot({ locale: "zh", seed: [
    m.cardMessage("m-d", [draftCard("drf_3", { channel: "message" })]),
    m.cardMessage("m-i", [draftCard("drf_4", { channel: "invite" })]),
  ] });
  const { env, lines } = home;
  let box = draftIn(home, "m-d");
  btn(box, "discard").click();
  await env.flush();
  assert.equal(lines.commands.length, 0, "first click sends nothing");
  assert.equal(env.document.activeElement, btn(box, "confirm"));
  btn(box, "confirm-cancel").click();
  assert.equal(box.querySelector('[data-role="confirm"]'), null);
  assert.equal(env.document.activeElement, btn(box, "discard"));
  btn(box, "discard").click();
  btn(box, "confirm").click();
  await env.flush();
  assert.equal(lines.commands.length, 1);
  assert.equal(lines.commands[0].name, "outbound.discard_draft");
  assert.deepEqual(h.plain(lines.commands[0].body), { draft_id: "drf_3" });
  assert.ok(lines.commands[0].headers["idempotency-key"]);
  box = draftIn(home, "m-d");
  assert.equal(line(box, "draft-state"), "已丢弃。");
  const invite = draftIn(home, "m-i");
  btn(invite, "cancel-invite").click();
  assert.equal(line(invite, "confirm-text"), "撤回会给对方发一封取消通知。");
  assert.equal(env.document.activeElement, btn(invite, "confirm"));
  btn(invite, "confirm").click();
  await env.flush();
  assert.equal(lines.commands[1].name, "outbound.cancel_invite");
  assert.deepEqual(h.plain(lines.commands[1].body), { draft_id: "drf_4" });
  assert.deepEqual(actionsOf(draftIn(home, "m-i")), [], "no second withdraw: the view stays sent");
  assert.equal(line(draftIn(home, "m-i"), "draft-state"), "邀请已撤回，已给对方发了取消通知。");
  assert.equal(errors(home), 0);
});

test("acceptance 6: edit saves only changed fields with expected_version; version line updates; pending note; Esc returns focus", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [m.card("draft_mail"), m.card("decision_do")])] });
  const { env } = home;
  let box = draftIn(home, "m-1");
  assert.equal(line(box, "version"), "第 3 版 · 管家改过");
  const edit = btn(box, "edit");
  assert.equal(edit.getAttribute("aria-expanded"), "false");
  edit.click();
  assert.equal(btn(box, "edit").getAttribute("aria-expanded"), "true");
  const area = box.querySelector('[data-role="draft-editor"] textarea');
  assert.equal(env.document.activeElement, area);
  assert.equal(box.querySelector('[data-role="draft-editor"] input').value, "周五的安排");
  area.value = "老张，我这边晚十五分钟。";
  btn(box, "save").click();
  await env.flush();
  const puts = env.callsTo("PUT /v2/outbound/drafts/:id");
  assert.equal(puts.length, 1);
  assert.deepEqual(h.plain(puts[0].body), { expected_version: 3, body: "老张，我这边晚十五分钟。" });
  box = draftIn(home, "m-1");
  assert.equal(line(box, "version"), "第 4 版 · 你改过");
  assert.equal(box.querySelector('[data-role="draft-editor"]'), null);
  assert.ok(box.querySelector('[role="status"]').textContent.includes("你同意时、或到点自己发时，发的都是这一版"));
  // 超长不发请求
  btn(box, "edit").click();
  box.querySelector('[data-role="draft-editor"] textarea').value = "长".repeat(20001);
  btn(box, "save").click();
  await env.flush();
  assert.equal(env.callsTo("PUT /v2/outbound/drafts/:id").length, 1, "20001 characters: no request");
  assert.ok(box.querySelector('[role="alert"]').textContent.includes("20000"));
  box.querySelector('[data-role="draft-editor"] textarea').value = "短";
  box.querySelector('[data-role="draft-editor"] input').value = "题".repeat(201);
  btn(box, "save").click();
  await env.flush();
  assert.equal(env.callsTo("PUT /v2/outbound/drafts/:id").length, 1, "201-character subject: no request");
  // Esc = 放弃，焦点回「改一改」
  box.querySelector('[data-role="draft-editor"]').dispatchEvent(new h.FakeEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(box.querySelector('[data-role="draft-editor"]'), null);
  assert.equal(env.document.activeElement, btn(box, "edit"));
  assert.equal(btn(box, "edit").getAttribute("aria-expanded"), "false");
  assert.equal(errors(home), 0);
});

test("acceptance 6: 409 draft_conflict keeps the owner's words, refetches, and 'save mine again' carries the new version", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [m.card("draft_mail"), m.card("decision_do")])] });
  const { env, lines } = home;
  let box = draftIn(home, "m-1");
  btn(box, "edit").click();
  box.querySelector('[data-role="draft-editor"] textarea').value = "我的版本";
  // 管家在背后改到了第 4 版
  const server = lines.state.drafts.get("drf_1");
  server.version = 4;
  server.body = "管家的版本";
  btn(box, "save").click();
  await env.flush();
  box = draftIn(home, "m-1");
  const alert = box.querySelector('[role="alert"]');
  assert.ok(alert && alert.textContent.includes("这份拟稿刚被改过"), alert && alert.textContent);
  assert.equal(box.querySelector('[data-role="draft-editor"] textarea').value, "我的版本");
  assert.equal(line(box, "body"), "管家的版本", "the card shows the refetched view");
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").length, 2);
  assert.equal(btn(box, "save"), null);
  btn(box, "save-again").click();
  await env.flush();
  const puts = env.callsTo("PUT /v2/outbound/drafts/:id");
  assert.equal(puts.length, 2);
  assert.deepEqual(h.plain(puts[1].body), { expected_version: 4, body: "我的版本" });
  box = draftIn(home, "m-1");
  assert.equal(line(box, "version"), "第 5 版 · 你改过");
  assert.equal(box.querySelector('[role="alert"]'), null);
  // 再起一次冲突，放弃我的改动
  btn(box, "edit").click();
  box.querySelector('[data-role="draft-editor"] textarea').value = "又一版";
  server.version = 9;
  btn(box, "save").click();
  await env.flush();
  btn(draftIn(home, "m-1"), "abandon").click();
  box = draftIn(home, "m-1");
  assert.equal(box.querySelector('[data-role="draft-editor"]'), null);
  assert.equal(env.document.activeElement, btn(box, "edit"));
  assert.equal(errors(home), 0);
});

test("acceptance 6: the butler's edit arriving mid-editing (DraftEdited) makes save conflict (409), never overwrite; the owner's words and focus stay", async () => {
  const restore = m.browserFocus();
  try {
    const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [m.card("draft_mail"), m.card("decision_do")])] });
    const { env, lines } = home;
    let box = draftIn(home, "m-1");
    btn(box, "edit").click();
    const area = box.querySelector('[data-role="draft-editor"] textarea');
    assert.ok(env.document.activeElement === area);
    area.value = "主人的版本";
    // 管家此时改到第 4 版并发事件：卡跟着重取，编辑框里主人写的字与焦点都还在
    const server = lines.state.drafts.get("drf_1");
    server.version = 4;
    server.body = "管家的版本";
    lines.emit("outbound.DraftEdited", { draft_id: "drf_1" });
    await env.flush();
    box = draftIn(home, "m-1");
    assert.equal(line(box, "body"), "管家的版本", "the card follows the live view");
    assert.ok(box.querySelector('[data-role="draft-editor"] textarea') === area, "same editor");
    assert.equal(area.value, "主人的版本");
    assert.ok(env.document.activeElement === area, "focus stays in the editor");
    btn(box, "save").click();
    await env.flush();
    const puts = env.callsTo("PUT /v2/outbound/drafts/:id");
    assert.equal(puts.length, 1);
    assert.equal(h.plain(puts[0].body).expected_version, 3, "the version the owner started editing");
    box = draftIn(home, "m-1");
    const alert = box.querySelector('[role="alert"]');
    assert.ok(alert && alert.textContent.includes("这份拟稿刚被改过"), alert && alert.textContent);
    assert.equal(server.body, "管家的版本", "the butler's version is not overwritten");
    assert.equal(box.querySelector('[data-role="draft-editor"] textarea').value, "主人的版本");
    // 主人明说「用我的改动再存一次」才换成重取到的版本
    btn(box, "save-again").click();
    await env.flush();
    assert.deepEqual(h.plain(env.callsTo("PUT /v2/outbound/drafts/:id")[1].body), { expected_version: 4, body: "主人的版本" });
    assert.equal(errors(home), 0);
  } finally { restore(); }
});

test("a network failure keeps the Idempotency-Key only while the draft version is the same", async () => {
  let fail = true;
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [draftCard("drf_3", { channel: "message" })])], routes: {
    "POST /v2/commands/:name": () => (fail ? h.apiError(503, "unavailable") : m.result({ draft_id: "drf_3" })),
  } });
  const { env, lines } = home;
  const sends = () => env.callsTo("POST /v2/commands/:name").map(c => ({ key: c.headers["idempotency-key"], version: h.plain(c.body).draft_version }));
  btn(draftIn(home, "m-1"), "send").click();
  await env.flush();
  btn(draftIn(home, "m-1"), "send").click();
  await env.flush();
  lines.state.drafts.get("drf_3").version = 2;
  lines.emit("outbound.DraftEdited", { draft_id: "drf_3" });
  await env.flush();
  fail = false;
  btn(draftIn(home, "m-1"), "send").click();
  await env.flush();
  const [a, b, c] = sends();
  assert.deepEqual([a.version, b.version, c.version], [1, 1, 2]);
  assert.equal(a.key, b.key, "same request retried: same key");
  assert.notEqual(c.key, a.key, "a different version is a different request: new key");
});

/** 焦点在不在卡里某个还在页面上的按钮（data-action）上。 */
const focusedOn = (env, box, action) => { const a = env.document.activeElement; return Boolean(a && a.isConnected && box.contains(a) && a.getAttribute("data-action") === action); };

test("keyboard focus survives redraws: a focused button gets focus back on its new twin after a refetch", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [draftCard("drf_3", { channel: "message" })])] });
  const { env, lines } = home;
  btn(draftIn(home, "m-1"), "discard").focus();
  lines.emit("outbound.DraftEdited", { draft_id: "drf_3" });
  await env.flush();
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").length, 2, "refetched");
  assert.ok(focusedOn(env, draftIn(home, "m-1"), "discard"), "focus is back on discard");
});

const SIGN = {
  zh: {
    owner: "以你的名义发，不加署名。",
    butler: "署名：——陈明的管家",
    butler_unconfirmed: "署名：（陈明的管家代发，陈明还没有确认）",
    both: "你同意就以你的名义发，不加署名；到点我自己发的话署名写成（陈明的管家代发，陈明还没有确认）。",
  },
  en: {
    owner: "Goes out in your name, with no signature.",
    butler: "Signed: — 陈明's butler",
    butler_unconfirmed: "Signed: (Sent by 陈明's butler; 陈明 hasn't confirmed yet)",
    both: "If you approve, it goes out in your name with no signature; if I send it myself when time's up, it will be signed (Sent by 陈明's butler; 陈明 hasn't confirmed yet).",
  },
};

test("acceptance 7: signature lines word for word (N1 5.4) in zh and en; pending with on_silence=do shows both", async () => {
  for (const locale of ["zh", "en"]) {
    const views = {};
    const base = m.fixture("drafts").drafts.find(d => d.id === "drf_3");
    for (const sign of ["owner", "butler", "butler_unconfirmed"]) views["s_" + sign] = { ...base, id: "s_" + sign, channel: "mail", state: "sent", sign_as: sign };
    views.drf_1 = m.fixture("drafts").drafts[0];
    views.d_butler = { ...base, id: "d_butler", sign_as: null };
    const seed = Object.keys(views).filter(k => k.startsWith("s_")).map(id => m.cardMessage("m-" + id, [draftCard(id)]));
    seed.push(m.cardMessage("m-pair", [m.card("draft_mail"), m.card("decision_do")]));
    seed.push(m.cardMessage("m-d", [draftCard("d_butler", { sign_as: "butler" })]));
    const home = await boot({ locale, seed, routes: extraDrafts(views) });
    const s = SIGN[locale];
    for (const sign of ["owner", "butler", "butler_unconfirmed"]) assert.equal(line(draftIn(home, "m-s_" + sign), "sign-line"), s[sign], locale + " " + sign);
    assert.equal(line(draftIn(home, "m-pair"), "sign-line"), s.both, locale + " both");
    assert.equal(line(draftIn(home, "m-d"), "sign-line"), s.butler, locale + " draft signed by the butler");
    assert.equal(errors(home), 0);
  }
});

test("trust badge, recipients and cc by name; english labels", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [m.card("draft_mail"), m.card("decision_do")]), m.cardMessage("m-2", [draftCard("drf_3", { channel: "message" })])] });
  const box = draftIn(home, "m-1");
  assert.equal(line(box, "trust-badge"), "碰过外面的内容");
  assert.equal(line(box, "to"), "给：老张、李总");
  assert.equal(line(box, "cc"), "抄送：王海峰");
  assert.equal(box.querySelector(".xv1-msg-card-label").textContent.startsWith("拟稿 · 邮件"), true);
  assert.equal(line(draftIn(home, "m-2"), "trust-badge"), null);
  assert.equal(line(draftIn(home, "m-2"), "cc"), null);
  const en = await boot({ locale: "en", seed: [m.cardMessage("m-1", [m.card("draft_mail"), m.card("decision_do")])] });
  const ebox = draftIn(en, "m-1");
  assert.equal(line(ebox, "trust-badge"), "Touched outside content");
  assert.equal(line(ebox, "version"), "Version 3 · edited by the butler");
  assert.equal(btn(ebox, "send").textContent, "Send");
  assert.equal(btn(ebox, "send").getAttribute("aria-label"), "Send this draft: 周五的安排");
});

test("accessibility: role=group with aria-labelledby; button names carry the object; edit has aria-expanded", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [m.card("draft_mail"), m.card("decision_do")])] });
  const box = draftIn(home, "m-1");
  assert.equal(box.getAttribute("role"), "group");
  const ids = box.getAttribute("aria-labelledby").split(" ");
  assert.ok(ids.length >= 1 && ids.every(id => box.contains(home.env.document.getElementById(id))));
  assert.equal(btn(box, "send").textContent, "发出");
  assert.equal(btn(box, "send").getAttribute("aria-label"), "发出这份拟稿：周五的安排");
  for (const b of box.querySelectorAll("button")) assert.ok((b.getAttribute("aria-label") || b.textContent).trim(), "every button has a name");
  assert.equal(btn(box, "edit").getAttribute("aria-expanded"), "false");
});

test("invite_reply: snapshot only, no DraftView request, reply buttons on the merged decision, cannot be edited", async () => {
  const reply = { ...m.card("draft_invite_reply"), decision_id: "dec_2" };
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-r", [reply, m.card("decision_skip")])] });
  const { env } = home;
  const box = draftIn(home, "m-r");
  assert.equal(home.$$('#xv1-conversation [data-card="decision"]').length, 0);
  assert.equal(line(box, "body"), "接受：12月11日 10:00–11:00 的会");
  assert.deepEqual(actionsOf(box), ["reply-yes", "reply-no"]);
  assert.equal(btn(box, "reply-yes").textContent, "照这样回");
  assert.equal(btn(box, "reply-no").textContent, "先不回");
  assert.equal(btn(box, "edit"), null);
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").length, 0);
  assert.ok(line(box, "wait-line").includes("这件我就先不办了"));
  btn(box, "reply-no").click();
  await env.flush();
  const posts = env.callsTo("POST /v2/decisions/:id");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/v2/decisions/dec_2");
  assert.deepEqual(h.plain(posts[0].body), { approved: false });
  assert.deepEqual(actionsOf(draftIn(home, "m-r")), []);
  assert.equal(errors(home), 0);
});

test("404 says it is gone and drops the buttons; a network error keeps the snapshot and offers retry", async () => {
  let down = true;
  const view = m.fixture("drafts").drafts.find(d => d.id === "drf_3");
  const home = await boot({ locale: "zh", seed: [
    m.cardMessage("m-x", [draftCard("drf_x")]),
    m.cardMessage("m-n", [draftCard("drf_n", { channel: "message", preview: "快照" })]),
  ], routes: { "GET /v2/outbound/drafts/:id": req => {
    if (req.params.id === "drf_n") return down ? Promise.reject(new TypeError("network down")) : { ...view, id: "drf_n" };
    return h.apiError(404, "draft_not_found");
  } } });
  const { env } = home;
  const gone = draftIn(home, "m-x");
  assert.deepEqual(actionsOf(gone), []);
  assert.equal(line(gone, "draft-state"), "这份已经不在了。");
  let box = draftIn(home, "m-n");
  assert.equal(line(box, "body"), "快照");
  const buttons = [...box.querySelectorAll(".xv1-msg-card-actions button")].filter(b => b.getAttribute("data-action") !== "retry");
  assert.ok(buttons.length && buttons.every(b => b.disabled && b.getAttribute("aria-busy") === "true"));
  assert.equal(btn(box, "retry").disabled, false);
  assert.equal(line(box, "draft-state"), "现在取不到最新的状态。");
  down = false;
  btn(box, "retry").click();
  await env.flush();
  box = draftIn(home, "m-n");
  assert.deepEqual(actionsOf(box), ["send", "edit", "discard"]);
  assert.ok([...box.querySelectorAll(".xv1-msg-card-actions button")].every(b => !b.disabled));
  assert.equal(line(box, "body"), "周五见。");
});

test("outside text stays text: an <img onerror> body leaves no img in the DOM", async () => {
  const evil = "<img src=x onerror=alert(1)>";
  const view = { ...m.fixture("drafts").drafts.find(d => d.id === "drf_3"), id: "drf_e", body: evil, subject: evil, to: [{ contact_id: "c", name: evil }], trust: "external" };
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-e", [draftCard("drf_e", { preview: evil, subject: evil, to: [evil] })])], routes: extraDrafts({ drf_e: view }) });
  const box = draftIn(home, "m-e");
  assert.equal(line(box, "body"), evil);
  assert.equal(home.$$("#xv1-conversation img").length, 0);
  assert.ok(h.allText(box).includes(evil));
});

test("an unknown channel from the server does not break the card: plain label, no error thrown", async () => {
  const view = { ...m.fixture("drafts").drafts.find(d => d.id === "drf_3"), id: "drf_x", channel: "fax" };
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-x", [draftCard("drf_x", { channel: "message" })])], routes: extraDrafts({ drf_x: view }) });
  const box = draftIn(home, "m-x");
  assert.ok(box, "card drawn");
  assert.equal(box.querySelector(".xv1-msg-card-label").textContent.startsWith(home.t("v2_draft_label_plain")), true);
});

test("stream events refetch: outbound.Sent for this draft redraws it as sent; other ids do nothing", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-1", [draftCard("drf_3", { channel: "message" })])] });
  const { env, lines } = home;
  const count = () => env.callsTo("GET /v2/outbound/drafts/:id").length;
  assert.equal(count(), 1);
  lines.emit("outbound.Sent", { draft_id: "drf_other" });
  await env.flush();
  assert.equal(count(), 1);
  lines.state.drafts.get("drf_3").state = "sent";
  lines.emit("outbound.Sent", { draft_id: "drf_3" });
  await env.flush();
  assert.equal(count(), 2);
  assert.equal(line(draftIn(home, "m-1"), "draft-state"), "已发出。");
  for (const type of ["outbound.DraftEdited", "outbound.SendFailed", "outbound.DraftDiscarded", "outbound.InviteCancelled"]) {
    lines.emit(type, { draft_id: "drf_3" });
    await env.flush();
  }
  assert.equal(count(), 6);
});

test("XV1.v2.outbound.panel: reusable from a DraftView (no fetch until an event), decide:false hides decision buttons", async () => {
  const home = await boot({ locale: "zh" });
  const { env, XV1, lines } = home;
  const api = XV1.api.create({ fetch: env.window.fetch, location: env.location });
  const live = XV1.v2.live.create({ api, stream: { subscribe: () => () => {} } });
  const ctx = { api, t: XV1.i18n.t, document: env.document, formatDateTime: s => s, now: () => env.now(), live, ownerName: "陈明", timezone: "Asia/Shanghai" };
  const view = m.fixture("drafts").drafts[0];
  const node = XV1.v2.outbound.panel(view, ctx, { decide: false });
  env.document.body.append(node);
  assert.deepEqual(actionsOf(node), ["edit"]);
  assert.ok(line(node, "wait-line"), "waiting line comes from the view");
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").length, 0);
  const byId = XV1.v2.outbound.panel("drf_3", ctx);
  env.document.body.append(byId);
  await env.flush();
  assert.deepEqual(actionsOf(byId), ["send", "edit", "discard"]);
  assert.equal(typeof node.xv1Dispose, "function");
  node.xv1Dispose();
  byId.xv1Dispose();
  assert.ok(lines);
});

(async () => {
  for (const [name, fn] of cases) {
    try {
      await fn();
    } catch (err) {
      console.error("FAIL: " + name);
      console.error(err);
      process.exit(1);
    }
  }
  for (const env of envs) env.assertNoUnmatched();
  await new Promise(r => setImmediate(r));
  if (unhandled.length) { console.error("unhandled rejections", unhandled); process.exit(1); }
  console.log("draft behavior passed");
})();
