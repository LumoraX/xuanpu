// 授权卡与授权面板（N8 T3，稿第 5.5 节）的真脚本行为：四行范围在四种状态下都在、按现时状态的按钮表、确认、不用了、
// 收回的卡内二次确认、延期日期框（最早明天、最晚今天加 365 天、默认原到期加 90 天）、用过几次、快照与现时不一致、
// 事件流作废重取、理解行（偏好不给确认）、404 与网络错误、外来复述只当文字、面板从 GrantView 复用、中英文（验收 12）。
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
/** 一条消息里的授权卡。 */
const grantIn = (home, id) => home.$('#xv1-conversation [data-id="' + id + '"] [data-card="grant"]');
/** 卡里的动作按钮名（data-action），按出现顺序。 */
const actionsOf = box => [...box.querySelectorAll(".xv1-msg-card-actions button")].map(b => b.getAttribute("data-action"));
/** 卡里按 data-action 找按钮。 */
const btn = (box, action) => box.querySelector('[data-action="' + action + '"]');
/** 某一行（data-role）的文字，没有时 null。 */
const line = (box, role) => { const n = box.querySelector('[data-role="' + role + '"]'); return n ? n.textContent : null; };
/** 控制台错误条数。 */
const errors = home => home.env.logsAt("error").length;
/** 某个 GrantView（夹具）。 */
const view = id => m.fixture("grants").grants.find(g => g.id === id);
/** 照 GrantView 拼一张授权卡快照（卡上三样是字符串数组）。 */
function snapOf(id, extra) {
  const v = view(id);
  return {
    kind: "grant", grant_id: v.id, state: v.state, summary: v.summary, counterparty: v.counterparty.map(c => c.label),
    actions: v.actions.map(a => a.title), conditions: v.conditions.map(c => c.text), until: v.until, reading: "grant", ...(extra || {}),
  };
}
/** 四种状态各一张卡的首页。 */
function fourCards() {
  return [
    m.cardMessage("m-g1", [m.card("grant_proposed")]),
    m.cardMessage("m-g2", [m.card("grant_active")]),
    m.cardMessage("m-g3", [snapOf("g3")]),
    m.cardMessage("m-g4", [snapOf("g4")]),
  ];
}

test("acceptance 12: the four scope rows are drawn in proposed, active, expired and revoked; buttons follow the live state", async () => {
  const home = await boot({ locale: "zh", seed: fourCards() });
  const g1 = grantIn(home, "m-g1");
  assert.equal(line(g1, "summary"), "老周约的会，工作日 9–18 点不冲突就直接接，到 3 月 2 日");
  assert.equal(line(g1, "scope-who"), "老周");
  assert.equal(line(g1, "scope-what"), "回复会议邀请");
  assert.equal(line(g1, "scope-conditions"), "工作日 09:00–18:00；不和已有日程冲突");
  assert.equal(line(g1, "scope-until"), "2027年3月2日（还有 84 天）");
  assert.deepEqual([...g1.querySelectorAll("dt")].map(n => n.textContent), ["对谁", "做什么", "条件", "到什么时候"]);
  assert.equal(line(g1, "reading"), "我是按「长期授权」理解的：这等于让我不问你就对外办事，所以要你确认一次。");
  assert.equal(line(g1, "reading-note"), "每次用到都会留痕；随时能在「更多 · 长期授权」里收回。");
  assert.equal(line(g1, "grant-state"), "等你确认。");
  assert.deepEqual(actionsOf(g1), ["confirm", "discard"]);
  const g2 = grantIn(home, "m-g2");
  assert.equal(line(g2, "scope-conditions"), "没有别的条件");
  assert.equal(line(g2, "scope-schedule"), "每周一 09:00：把上周小结拟好发给合伙人");
  assert.equal(line(g2, "scope-until"), "2027年6月1日（还有 175 天）");
  assert.equal(line(g2, "reading"), null, "the reading line belongs to the proposal");
  assert.equal(line(g2, "grant-state"), "生效中。");
  assert.deepEqual(actionsOf(g2), ["revoke", "extend", "uses"]);
  assert.equal(btn(g2, "uses").textContent, "用过 2 次");
  const g3 = grantIn(home, "m-g3");
  assert.equal(line(g3, "scope-who"), "老张");
  assert.equal(line(g3, "scope-conditions"), "每周至多 3 次");
  assert.equal(line(g3, "scope-until"), "2027年1月1日", "no countdown once revoked");
  assert.equal(line(g3, "grant-state"), "已收回。");
  assert.deepEqual(actionsOf(g3), []);
  const g4 = grantIn(home, "m-g4");
  assert.equal(line(g4, "scope-who"), "团队成员");
  assert.equal(line(g4, "scope-schedule"), "12月20日 09:00 一次：把年会通知发给团队");
  assert.equal(line(g4, "grant-state"), "这条提议 7 天没确认，已作废。");
  assert.deepEqual(actionsOf(g4), ["renew"]);
  for (const box of [g1, g2, g3, g4]) {
    for (const role of ["scope-who", "scope-what", "scope-conditions", "scope-until"]) assert.ok(line(box, role), role);
    assert.equal(box.getAttribute("role"), "group");
    const ids = box.getAttribute("aria-labelledby").split(" ");
    assert.equal(ids.length, 2);
    assert.ok(ids.every(id => home.env.document.getElementById(id)), "labelled by the label and the summary");
  }
  assert.equal(home.env.callsTo("GET /v2/grants").length, 1, "one list for all four cards");
  assert.equal(errors(home), 0);
});

test("acceptance 12: confirm posts /v2/grants/g1/confirm and the card turns active", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g1", [m.card("grant_proposed")])] });
  const { env } = home;
  const box = grantIn(home, "m-g1");
  const confirm = btn(box, "confirm");
  assert.equal(confirm.textContent, "确认");
  assert.equal(confirm.getAttribute("aria-label"), "确认这条长期授权：老周约的会，工作日 9–18 点不冲突就…");
  confirm.click();
  await env.flush();
  const posts = env.callsTo("POST /v2/grants/:id/confirm");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/v2/grants/g1/confirm");
  assert.equal(line(box, "grant-state"), "生效中。");
  assert.deepEqual(actionsOf(box), ["revoke", "extend"]);
  assert.equal(box.querySelector('[role="status"]').textContent, "已确认，从现在起生效。");
  assert.equal(line(box, "scope-who"), "老周");
  assert.equal(errors(home), 0);
});

test("discard posts grants.discard_proposal {grant_id} and the card says the proposal is dropped", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g1", [m.card("grant_proposed")])] });
  const { env, lines } = home;
  const box = grantIn(home, "m-g1");
  btn(box, "discard").click();
  await env.flush();
  const calls = lines.commands.filter(c => c.name === "grants.discard_proposal");
  assert.equal(calls.length, 1);
  assert.deepEqual(h.plain(calls[0].body), { grant_id: "g1" });
  assert.ok(calls[0].headers["idempotency-key"], "commands carry an Idempotency-Key");
  assert.deepEqual(actionsOf(box), []);
  assert.equal(line(box, "grant-state"), "这条提议不用了，已作废。");
  assert.equal(line(box, "reading"), null);
  assert.equal(line(box, "scope-what"), "回复会议邀请", "the scope stays readable");
  assert.equal(errors(home), 0);
});

test("acceptance 12: revoke asks inside the card first; only the card's OK sends DELETE /v2/grants/g2", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g2", [m.card("grant_active")])] });
  const { env } = home;
  const box = grantIn(home, "m-g2");
  btn(box, "revoke").click();
  await env.flush();
  assert.equal(env.callsTo("DELETE /v2/grants/:id").length, 0, "first click sends nothing");
  assert.equal(line(box, "confirm-text"), "收回后，这类事又会每次问你。");
  assert.equal(env.document.activeElement, btn(box, "confirm"));
  btn(box, "confirm-cancel").click();
  assert.equal(box.querySelector('[data-role="confirm"]'), null);
  assert.equal(env.document.activeElement, btn(box, "revoke"));
  btn(box, "revoke").click();
  btn(box, "confirm").click();
  await env.flush();
  const deletes = env.callsTo("DELETE /v2/grants/:id");
  assert.equal(deletes.length, 1);
  assert.equal(deletes[0].path, "/v2/grants/g2");
  assert.equal(line(box, "grant-state"), "已收回。");
  // 走查发现：结果说明曾与状态行同一句「已收回。」，页面上写两遍、读屏也读两遍
  const said = box.querySelector('[role="status"]').textContent;
  assert.equal(said, "收回了，这类事以后又会每次问你。");
  assert.equal(box.textContent.split("已收回。").length - 1, 1, "the state is said once");
  assert.deepEqual(actionsOf(box), []);
  assert.equal(errors(home), 0);
});

test("acceptance 12: the extend date box runs from tomorrow to today + 365 days, defaults to the old end + 90 days", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g2", [m.card("grant_active")])] });
  const { env } = home;
  const box = grantIn(home, "m-g2");
  const extend = btn(box, "extend");
  assert.equal(extend.getAttribute("aria-expanded"), "false");
  extend.click();
  const input = box.querySelector('[data-role="grant-date"]');
  assert.equal(input.type, "date");
  assert.equal(input.getAttribute("min"), "2026-12-09");
  assert.equal(input.getAttribute("max"), "2027-12-08");
  assert.equal(input.value, "2027-08-30");
  assert.equal(env.document.activeElement, input);
  assert.equal(btn(box, "extend").getAttribute("aria-expanded"), "true");
  input.value = "2027-12-09";
  btn(box, "date-save").click();
  await env.flush();
  assert.equal(env.callsTo("POST /v2/grants/:id/extend").length, 0, "past the limit: no request");
  assert.equal(box.querySelector('[role="alert"]').textContent, "要选 2026年12月9日 到 2027年12月8日 之间的一天。");
  input.value = "2027-08-30";
  btn(box, "date-save").click();
  await env.flush();
  const posts = env.callsTo("POST /v2/grants/:id/extend");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/v2/grants/g2/extend");
  assert.deepEqual(h.plain(posts[0].body), { until: "2027-08-30" });
  assert.equal(box.querySelector('[role="status"]').textContent, "已延到 2027年8月30日。");
  assert.equal(box.querySelector('[role="alert"]'), null);
  assert.equal(line(box, "scope-until"), "2027年8月30日（还有 265 天）");
  assert.equal(box.querySelector('[data-role="grant-date"]'), null);
  // Esc 收起日期框，焦点回「延期」
  btn(box, "extend").click();
  box.querySelector('[data-role="date-editor"]').dispatchEvent(new h.FakeEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(box.querySelector('[data-role="date-editor"]'), null);
  assert.equal(env.document.activeElement, btn(box, "extend"));
  assert.equal(errors(home), 0);
});

test("an expired proposal offers renew with the same date box; renewing posts extend", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g4", [snapOf("g4")])] });
  const { env } = home;
  const box = grantIn(home, "m-g4");
  assert.equal(btn(box, "renew").textContent, "续到…");
  btn(box, "renew").click();
  const input = box.querySelector('[data-role="grant-date"]');
  assert.equal(input.value, "2027-03-21");
  btn(box, "date-save").click();
  await env.flush();
  assert.deepEqual(h.plain(env.callsTo("POST /v2/grants/:id/extend")[0].body), { until: "2027-03-21" });
  assert.equal(line(box, "grant-state"), "生效中。");
  assert.equal(errors(home), 0);
});

test("used N times expands GET …/uses?limit=50 with time and action title", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g2", [m.card("grant_active")])] });
  const { env, XV1 } = home;
  const box = grantIn(home, "m-g2");
  const uses = btn(box, "uses");
  assert.equal(uses.getAttribute("aria-expanded"), "false");
  uses.click();
  await env.flush();
  const calls = env.callsTo("GET /v2/grants/:id/uses");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, "/v2/grants/g2/uses");
  assert.equal(calls[0].query.limit, "50");
  const items = [...box.querySelectorAll('[data-role="uses"] li')].map(n => n.textContent);
  const at = iso => XV1.i18n.formatDateTime(iso, "Asia/Shanghai");
  assert.deepEqual(items, [at("2026-12-07T01:00:00Z") + " · 发邮件", at("2026-11-30T01:00:00Z") + " · 发邮件"]);
  assert.equal(btn(box, "uses").getAttribute("aria-expanded"), "true");
  btn(box, "uses").click();
  assert.equal(box.querySelector('[data-role="uses"]'), null);
  assert.equal(btn(box, "uses").getAttribute("aria-expanded"), "false");
  assert.equal(errors(home), 0);
});

/** 焦点在不在卡里某个还在页面上的按钮（data-action）上。 */
const focusedOn = (env, box, action) => { const a = env.document.activeElement; return Boolean(a && a.isConnected && box.contains(a) && a.getAttribute("data-action") === action); };

test("keyboard focus survives redraws: 'used N times' keeps focus when clicked and after a refetch", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g2", [m.card("grant_active")])] });
  const { env, lines } = home;
  const box = grantIn(home, "m-g2");
  btn(box, "uses").focus();
  btn(box, "uses").click();
  await env.flush();
  assert.ok(focusedOn(env, box, "uses"), "after expanding");
  lines.emit("governance.GrantUsed", { grant_id: "g2" });
  await env.flush();
  assert.ok(focusedOn(env, box, "uses"), "after a refetch");
});

test("acceptance 12: snapshot says proposed, the list says revoked -> only 'revoked', no buttons, no reading", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-x", [{ ...m.card("grant_proposed"), grant_id: "g3" }])] });
  const box = grantIn(home, "m-x");
  assert.equal(line(box, "grant-state"), "已收回。");
  assert.deepEqual(actionsOf(box), []);
  assert.equal(line(box, "reading"), null);
  assert.equal(line(box, "scope-who"), "老张", "rows follow the live view");
});

test("acceptance 12: one governance.GrantRevoked{grant_id:g1} refetches GET /v2/grants exactly once", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-g1", [m.card("grant_proposed")])] });
  const { env, lines } = home;
  assert.equal(env.callsTo("GET /v2/grants").length, 1);
  lines.state.grants.get("g1").state = "revoked";
  lines.emit("governance.GrantRevoked", { grant_id: "g1" });
  await env.flush();
  await env.tick(100);
  assert.equal(env.callsTo("GET /v2/grants").length, 2);
  const box = grantIn(home, "m-g1");
  assert.equal(line(box, "grant-state"), "已收回。");
  assert.deepEqual(actionsOf(box), []);
  for (const type of ["GrantProposed", "GrantConfirmed", "GrantExtended", "GrantExpired", "GrantUsed"]) {
    lines.emit("governance." + type, { grant_id: "g1" });
    await env.flush();
  }
  assert.equal(env.callsTo("GET /v2/grants").length, 7, "each grant event refetches once");
});

test("snapshot first: text drawn at once, buttons disabled and aria-busy until the list arrives", async () => {
  const home = await boot({ locale: "zh", latency: 100, seed: [m.cardMessage("m-g1", [m.card("grant_proposed")])] });
  const box = grantIn(home, "m-g1");
  assert.equal(line(box, "scope-who"), "老周");
  assert.equal(line(box, "scope-until"), "2027年3月2日（还有 84 天）");
  const buttons = [...box.querySelectorAll(".xv1-msg-card-actions button")];
  assert.deepEqual(buttons.map(b => b.getAttribute("data-action")), ["confirm", "discard"]);
  assert.ok(buttons.every(b => b.disabled && b.getAttribute("aria-busy") === "true"));
  await home.env.tick(200);
  assert.ok([...box.querySelectorAll(".xv1-msg-card-actions button")].every(b => !b.disabled && !b.hasAttribute("aria-busy")));
});

test("a preference reading draws only the preference sentence and never a confirm button", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-p", [{ ...m.card("grant_proposed"), reading: "preference" }])] });
  const box = grantIn(home, "m-p");
  assert.equal(line(box, "reading"), "我是按偏好理解的：只管你自己地盘里的事。");
  assert.equal(line(box, "reading-note"), null);
  assert.equal(btn(box, "confirm"), null);
});

test("404 says it's gone and hides buttons; a network error keeps the snapshot and offers retry", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-9", [{ ...m.card("grant_active"), grant_id: "g9" }])] });
  const gone = grantIn(home, "m-9");
  assert.equal(line(gone, "grant-state"), "这份已经不在了。");
  assert.deepEqual(actionsOf(gone), []);
  assert.equal(line(gone, "scope-who"), "合伙人", "snapshot text stays");
  let fail = true;
  const lines = m.createLines();
  const home2 = await boot({
    locale: "zh", seed: [m.cardMessage("m-g2", [m.card("grant_active")])],
    routes: { "GET /v2/grants": req => (fail ? h.apiError(503, "unavailable") : lines.routes["GET /v2/grants"](req)) },
  });
  const box = grantIn(home2, "m-g2");
  assert.equal(line(box, "grant-state"), "现在取不到最新的状态。");
  assert.ok(["revoke", "extend"].every(a => btn(box, a).disabled));
  fail = false;
  btn(box, "retry").click();
  await home2.env.flush();
  assert.deepEqual(actionsOf(box), ["revoke", "extend", "uses"]);
  assert.ok(!btn(box, "revoke").disabled);
});

test("foreign summary, names and conditions with markup stay text", async () => {
  const evil = "<b>x</b><img src=x onerror=alert(1)><script>alert(2)</script>";
  const card = { ...m.card("grant_proposed"), grant_id: "g9", summary: evil, counterparty: [evil], actions: [evil], conditions: [evil] };
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-e", [card])] });
  const box = grantIn(home, "m-e");
  assert.equal(box.querySelectorAll("b, img, script").length, 0);
  assert.equal(line(box, "summary"), evil);
  assert.equal(line(box, "scope-who"), evil);
  assert.equal(line(box, "scope-conditions"), evil);
  assert.equal(errors(home), 0);
});

test("English: rows, countdown, schedule and accessible names", async () => {
  const home = await boot({ locale: "en", seed: fourCards() });
  const g1 = grantIn(home, "m-g1");
  assert.deepEqual([...g1.querySelectorAll("dt")].map(n => n.textContent), ["Who", "What", "Conditions", "Until"]);
  assert.equal(line(g1, "scope-until"), "March 2, 2027 (84 days left)");
  assert.equal(line(g1, "scope-conditions"), "工作日 09:00–18:00; 不和已有日程冲突");
  assert.equal(line(g1, "grant-state"), "Waiting for you to confirm.");
  assert.ok(btn(g1, "confirm").getAttribute("aria-label").startsWith("Confirm this standing grant: "));
  const g2 = grantIn(home, "m-g2");
  assert.equal(line(g2, "scope-schedule"), "Every Monday at 09:00: 把上周小结拟好发给合伙人");
  assert.equal(line(g2, "scope-conditions"), "No other conditions");
  assert.equal(btn(g2, "uses").textContent, "Used 2 times");
  assert.equal(line(grantIn(home, "m-g4"), "scope-schedule"), "Once on December 20 at 09:00: 把年会通知发给团队");
  assert.equal(line(grantIn(home, "m-g4"), "grant-state"), "This proposal wasn't confirmed within 7 days and has lapsed.");
  btn(g2, "revoke").click();
  assert.equal(line(g2, "confirm-text"), "Once revoked, I'll ask you about this kind of thing every time again.");
  assert.equal(errors(home), 0);
});

test("XV1.v2.grants.panel: from GrantViews no request until an event for that grant; from an id it fetches the list once", async () => {
  const home = await boot({ locale: "zh" });
  const { env, XV1 } = home;
  const api = XV1.api.create({ fetch: env.window.fetch, location: env.location });
  const subs = new Map();
  const stream = {
    subscribe(type, fn) { if (!subs.has(type)) subs.set(type, new Set()); subs.get(type).add(fn); return () => subs.get(type).delete(fn); },
    fire(type, payload) { for (const fn of [...(subs.get(type) || [])]) fn({ type, payload }); },
  };
  const live = XV1.v2.live.create({ api, stream });
  const ctx = { api, t: XV1.i18n.t, document: env.document, formatDateTime: s => s, now: () => env.now(), live, timezone: "Asia/Shanghai" };
  const before = env.callsTo("GET /v2/grants").length;
  const nodes = m.fixture("grants").grants.map(v => XV1.v2.grants.panel(v, ctx));
  for (const node of nodes) env.document.body.append(node);
  await env.flush();
  assert.equal(env.callsTo("GET /v2/grants").length, before, "views given: no request");
  assert.deepEqual(nodes.map(actionsOf), [["confirm", "discard"], ["revoke", "extend", "uses"], [], ["renew"]]);
  assert.ok(nodes.every(n => n.querySelectorAll("button[disabled]").length === 0));
  stream.fire("governance.GrantExtended", { grant_id: "g2" });
  await env.flush();
  assert.equal(env.callsTo("GET /v2/grants").length, before + 1);
  const byId = XV1.v2.grants.panel("g1", ctx);
  env.document.body.append(byId);
  await env.flush();
  assert.equal(env.callsTo("GET /v2/grants").length, before + 1, "the cached list serves the id");
  assert.deepEqual(actionsOf(byId), ["confirm", "discard"]);
  for (const node of [...nodes, byId]) { assert.equal(typeof node.xv1Dispose, "function"); node.xv1Dispose(); }
  stream.fire("governance.GrantRevoked", { grant_id: "g1" });
  await env.flush();
  assert.equal(env.callsTo("GET /v2/grants").length, before + 1, "disposed panels add nothing");
  assert.throws(() => XV1.v2.grants.panel(null, ctx), /needs a grant id/);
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
  console.log("grant behavior passed");
})();
