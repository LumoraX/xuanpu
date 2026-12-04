// 概览「等我」（N8 T5，稿第 5.4 节「概览『等我』」与「锚点」）的真脚本行为：并取 /v2/decisions 与若批的 silence.watches、
// 等待行、按钮名按 action、看拟稿就地展开（可改稿）、到点也别自己办（验收 10）、按到期先后排（验收 9）、通知「去定」、
// #waiting / #notifications 锚点（验收 11）；第一版形状下「等我」与改动前逐字相同，只多 1 次 GET /v2/decisions（验收 3 的这一块）。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

/** 起第二版首页：概览回 overview-waiting 夹具（或 opts.overview），其余照 v2_mock。 */
async function boot(opts = {}) {
  const body = opts.overview || m.fixture("overview-waiting");
  const home = await m.bootV2({ ...opts, routes: { "GET /v2/overview": () => body, ...(opts.routes || {}) } });
  envs.push(home.env);
  await home.env.flush();
  return home;
}
/** 「等我」里一项（按 data-id，不拼选择器）。 */
const item = (home, id) => home.$$('#xv1-overview [data-block="waiting"] [data-item]').find(n => n.getAttribute("data-id") === id);
/** 一块里各项的 data-id，按显示顺序。 */
const ids = (home, block) => home.$$('#xv1-overview [data-block="' + block + '"] [data-item]').map(n => n.getAttribute("data-id"));
/** 一项里的动作按钮（data-action 与文字）。 */
const buttons = node => node.querySelectorAll('[data-role="actions"] button').map(b => [b.getAttribute("data-action"), b.textContent]);
/** 一项的等待行文字，没有时 null。 */
const waitLine = node => { const n = node.querySelector('[data-role="wait-line"]'); return n ? n.textContent : null; };
/** 控制台错误条数。 */
const errors = home => home.env.logsAt("error").length;
/** 推一条事件，等节流窗口过去让概览重取。 */
async function refetch(home) {
  await home.env.tick(1000);
  home.lines.emit("workshop.JobStarted", {});
  await home.env.flush();
}

test("first-version shape: the overview DOM is byte-for-byte the old one; only one extra GET /v2/decisions per fetch", async () => {
  const golden = m.fixture("v1-overview-dom");
  for (const locale of ["zh", "en"]) {
    const home = await boot({ mode: "v1", locale });
    assert.equal(m.serialize(home.$("#xv1-overview")), golden.dom[locale], locale);
    assert.equal(home.env.callsTo("GET /v2/overview").length, 1);
    assert.equal(home.env.callsTo("GET /v2/decisions").length, 1);
    assert.equal(home.env.callsTo("GET /v2/queries/silence.watches").length, 0, "no watches without second-version decisions");
    await refetch(home);
    assert.equal(home.env.callsTo("GET /v2/overview").length, 2);
    assert.equal(home.env.callsTo("GET /v2/decisions").length, 2);
    assert.equal(m.serialize(home.$("#xv1-overview")), golden.dom[locale], locale + " after a refetch");
    assert.equal(home.XV1.v2.waiting.stats().lines, 0);
    assert.equal(errors(home), 0);
  }
});

test("a failing /v2/decisions draws the first-version list (a warning, no error)", async () => {
  const golden = m.fixture("v1-overview-dom");
  const home = await boot({ mode: "v1", routes: { "GET /v2/decisions": () => h.apiError(500, "internal", "boom") } });
  assert.equal(m.serialize(home.$("#xv1-overview")), golden.dom.zh);
  assert.equal(errors(home), 0);
  assert.ok(home.env.logsAt("warn").length >= 1);
});

test("acceptance 9: each item has a wait line, buttons named by action, view-draft; one overview and one decisions per fetch", async () => {
  const home = await boot();
  const { t, env } = home;
  assert.equal(env.callsTo("GET /v2/overview").length, 1);
  assert.equal(env.callsTo("GET /v2/decisions").length, 1);
  assert.equal(env.callsTo("GET /v2/queries/silence.watches").length, 1);
  assert.equal(env.callsTo("GET /v2/queries/silence.watches")[0].query.state, "waiting");
  const dec1 = item(home, "decision:dec_1");
  assert.deepEqual(h.plain(buttons(dec1)), [["approve", t("v2_draft_send")], ["decline", t("v2_draft_decline")], ["view-draft", t("v2_overview_view_draft")], ["hold", t("v2_wait_hold")]]);
  assert.ok(waitLine(dec1).includes(t("v2_wait_left_hours", { count: 5 })), waitLine(dec1));
  assert.ok(waitLine(dec1).startsWith("到 12月8日 20:00 你还没回，我就照这份办"), waitLine(dec1));
  const dec2 = item(home, "decision:dec_2");
  assert.deepEqual(h.plain(buttons(dec2)), [["approve", t("v2_draft_reply_yes")], ["decline", t("v2_draft_reply_no")]]);
  assert.equal(waitLine(dec2), "到 12月10日 15:00 你还没回，这件我就先不办了");
  const dec3 = item(home, "decision:dec_3");
  assert.deepEqual(h.plain(buttons(dec3)), [["approve", t("decision_approve")], ["decline", t("decision_decline")]]);
  assert.equal(waitLine(dec3), t("v2_wait_none"));
  assert.equal(item(home, "commission_blocked:c_9").querySelector("[data-action]"), null);
  assert.equal(waitLine(item(home, "commission_blocked:c_9")), null);
  // 同意走原来的拍板路径
  dec2.querySelector('[data-action="approve"]').click();
  await env.flush();
  assert.deepEqual(h.plain(env.callsTo("POST /v2/decisions/:id")[0].body), { approved: true });
  await env.tick(1000);
  assert.equal(env.callsTo("GET /v2/overview").length, 2);
  assert.equal(env.callsTo("GET /v2/decisions").length, 2);
  assert.equal(errors(home), 0);
});

test("acceptance 9: wait_until 18:00, 16:00 and none sort 16:00, 18:00, none; fresh-since-last-visit still comes first", async () => {
  const decisions = [
    { decision_id: "a", summary: "A", created_at: "2026-12-08T06:00:00Z", commission_id: null, wait_until: "2026-12-08T10:00:00Z", on_silence: "skip", basis: null, draft_ref: null, action: null },
    { decision_id: "b", summary: "B", created_at: "2026-12-08T06:00:00Z", commission_id: null, wait_until: "2026-12-08T08:00:00Z", on_silence: "skip", basis: null, draft_ref: null, action: null },
    { decision_id: "c", summary: "C", created_at: "2026-12-08T06:00:00Z", commission_id: null, wait_until: null, on_silence: null, basis: null, draft_ref: null, action: null },
  ];
  const overview = { today: [], in_progress: [], notifications: [], waiting: [
    { id: "decision:a", kind: "decision", title: "A", due_at: "2026-12-08T10:00:00Z", ref: "a" },
    { id: "decision:c", kind: "decision", title: "C", due_at: "2026-12-08T06:00:00Z", ref: "c" },
    { id: "decision:b", kind: "decision", title: "B", due_at: "2026-12-08T08:00:00Z", ref: "b" },
  ] };
  const home = await boot({ decisions, overview });
  assert.deepEqual(h.plain(ids(home, "waiting")), ["decision:b", "decision:a", "decision:c"]);
  // 上次离开在 c 之后、a/b 之前 → 新增的 a、b 照样在前；离开在 a 与 b 之间 → a 新增在前，b、c 一组
  home.env.storage.set("xv1.overview.left_at", "2026-12-08T09:00:00.000Z");
  home.env.document.visibilityState = "visible";
  home.env.document.dispatchEvent(new h.FakeEvent("visibilitychange"));
  assert.deepEqual(h.plain(ids(home, "waiting")), ["decision:a", "decision:b", "decision:c"]);
});

test("acceptance 9: view-draft opens the draft panel in place (editable), survives a refetch, and closes again", async () => {
  const home = await boot();
  const { env } = home;
  const toggle = () => item(home, "decision:dec_1").querySelector('[data-action="view-draft"]');
  assert.equal(toggle().getAttribute("aria-expanded"), "false");
  toggle().click();
  await env.flush();
  assert.equal(toggle().getAttribute("aria-expanded"), "true");
  const panel = item(home, "decision:dec_1").querySelector('[data-card="draft"]');
  assert.ok(panel);
  assert.equal(toggle().getAttribute("aria-controls"), panel.getAttribute("id"));
  const panelActions = panel.querySelectorAll(".xv1-msg-card-actions button").map(b => b.getAttribute("data-action"));
  assert.deepEqual(h.plain(panelActions), ["edit"], "the overview has its own send/decline");
  panel.querySelector('[data-action="edit"]').click();
  panel.querySelector('[data-role="draft-editor"] textarea').value = "改过的正文";
  panel.querySelector('[data-action="save"]').click();
  await env.flush();
  const puts = env.callsTo("PUT /v2/outbound/drafts/:id");
  assert.equal(puts.length, 1);
  assert.deepEqual(h.plain(puts[0].body), { expected_version: 3, body: "改过的正文" });
  await refetch(home);
  assert.equal(item(home, "decision:dec_1").querySelector('[data-card="draft"]'), panel, "same panel after a refetch");
  toggle().click();
  assert.equal(toggle().getAttribute("aria-expanded"), "false");
  assert.equal(item(home, "decision:dec_1").querySelector('[data-card="draft"]'), null);
  assert.equal(errors(home), 0);
});

test("acceptance 9: typing in the expanded draft panel survives refetches: the panel is never moved, text, caret and focus stay", async () => {
  const restore = m.browserFocus();
  try {
    const overview = m.fixture("overview-waiting");
    const home = await boot({ overview });
    const { env } = home;
    item(home, "decision:dec_1").querySelector('[data-action="view-draft"]').click();
    await env.flush();
    const li = item(home, "decision:dec_1");
    const panel = li.querySelector('[data-card="draft"]');
    panel.querySelector('[data-action="edit"]').click();
    const area = panel.querySelector('[data-role="draft-editor"] textarea');
    area.value = "正在打的字";
    assert.ok(env.document.activeElement === area);
    // 重取两次：标题变了，「等我」里多了一项排在前面
    overview.waiting[0].title = "新标题";
    await refetch(home);
    overview.waiting.unshift({ ...overview.waiting[overview.waiting.length - 1], id: "extra-1", title: "多出来的一项" });
    await refetch(home);
    const now = item(home, "decision:dec_1");
    assert.ok(now === li, "the item holding the panel is the same node");
    assert.ok(now.querySelector('[data-card="draft"]') === panel, "same panel");
    assert.ok(panel.isConnected);
    assert.ok(env.document.activeElement === area, "focus stays in the editor");
    assert.equal(area.value, "正在打的字");
    assert.ok(ids(home, "waiting").includes("extra-1"), "the refetch was drawn");
    assert.ok(home.$('#xv1-overview [data-block="waiting"]').textContent.includes(overview.waiting.find(i => i.id === "decision:dec_1").title));
    assert.equal(errors(home), 0);
  } finally { restore(); }
});

test("acceptance 10: don't-act-at-deadline sends one silence.hold with decision_id; the wait line turns 'no deadline'", async () => {
  const home = await boot();
  const { env, t } = home;
  assert.equal(item(home, "decision:dec_2").querySelector('[data-action="hold"]'), null, "skip: no hold button");
  item(home, "decision:dec_1").querySelector('[data-action="hold"]').click();
  await env.flush();
  const holds = home.lines.commands.filter(c => c.name === "silence.hold");
  assert.equal(holds.length, 1);
  assert.equal(holds[0].body.decision_id, "dec_1");
  assert.equal(holds[0].body.reason, t("v2_wait_hold_reason"));
  assert.ok([...holds[0].body.reason].length <= 80);
  const dec1 = item(home, "decision:dec_1");
  assert.equal(waitLine(dec1), t("v2_wait_held"));
  assert.equal(dec1.querySelector('[data-action="hold"]'), null);
  assert.equal(env.document.activeElement, dec1.querySelector('[data-action="approve"]'));
  // 重取后仍是一直等（watches 里已没有它）
  await refetch(home);
  assert.equal(waitLine(item(home, "decision:dec_1")), t("v2_wait_held"));
  assert.equal(item(home, "decision:dec_1").querySelector('[data-action="hold"]'), null);
  assert.equal(errors(home), 0);
});

test("a failed silence.hold is announced with role=alert and the button comes back", async () => {
  const home = await boot({ routes: { "POST /v2/commands/:name": () => h.apiError(503, "unavailable") } });
  const { env } = home;
  item(home, "decision:dec_1").querySelector('[data-action="hold"]').click();
  await env.flush();
  const status = item(home, "decision:dec_1").querySelector('[data-role="status"]');
  assert.equal(status.getAttribute("role"), "alert");
  assert.equal(status.textContent, home.t("card_failed"));
  assert.equal(item(home, "decision:dec_1").querySelector('[data-action="hold"]').disabled, false);
});

test("acceptance 10: with silence.hold and silence.watches 404 there is no hold button, quietly", async () => {
  const home = await boot({ missing: ["hold", "watches"] });
  const { env } = home;
  assert.equal(home.$$('#xv1-overview [data-action="hold"]').length, 0);
  assert.ok(waitLine(item(home, "decision:dec_1")).startsWith("到 12月8日 20:00"));
  assert.equal(env.callsTo("GET /v2/queries/silence.watches").length, 1);
  await refetch(home);
  assert.equal(env.callsTo("GET /v2/queries/silence.watches").length, 1, "a 404 is remembered");
  assert.equal(home.$$('#xv1-overview [data-action="hold"]').length, 0);
  assert.equal(errors(home), 0);
});

test("a decision-reminder notification gets 'go decide': focus lands on the item's first button", async () => {
  const home = await boot();
  const { env, t } = home;
  const notes = home.$$('#xv1-overview [data-block="notifications"] [data-item]');
  const go = notes.map(n => n.querySelector('[data-action="go-decide"]'));
  assert.ok(go[0]);
  assert.equal(go[0].textContent, t("v2_overview_go_decide"));
  assert.equal(go[1], null, "no decision behind it");
  go[0].click();
  const target = item(home, "decision:dec_1");
  assert.equal(env.document.activeElement, target.querySelector('[data-role="actions"] button'));
  assert.ok(target.scrolledIntoView >= 1);
});

test("acceptance 11: /#waiting focuses the waiting heading after the first draw; hashchange to #notifications likewise", async () => {
  const home = await boot({ url: "/#waiting" });
  const { env } = home;
  const head = name => home.$('#xv1-overview [data-block="' + name + '"] h2');
  assert.equal(env.document.activeElement, head("waiting"));
  assert.equal(head("waiting").getAttribute("tabindex"), "-1");
  env.location._set("/#notifications");
  env.window.dispatchEvent(new h.FakeEvent("hashchange"));
  assert.equal(env.document.activeElement, head("notifications"));
  assert.ok(head("notifications").scrolledIntoView + home.$('#xv1-overview [data-block="notifications"]').scrolledIntoView >= 1);
  // 不认识的锚点不动焦点
  env.location._set("/#other");
  env.window.dispatchEvent(new h.FakeEvent("hashchange"));
  assert.equal(env.document.activeElement, head("notifications"));
  // 没有锚点：标题上不加 tabindex（第一版 DOM 不变）
  const plain = await boot();
  assert.equal(plain.$('#xv1-overview [data-block="waiting"] h2').getAttribute("tabindex"), null);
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
  console.log("overview behavior passed");
})();
