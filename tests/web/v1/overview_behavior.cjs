// 概览的真脚本行为：整页首页（主壳 + 对话 + 输入 + 概览）里，四块按夹具归位；通知标题只出现在「通知」块；
// 「同意」「不同意」发 POST /v2/decisions/{id}；暂时取不到的块不说「没有」；流里的事件节流 1 秒重取；
// 紧急通知置顶高亮并写进顶栏徽标；没设模型密钥时顶部提示；取不到概览时说明而不是画空列表；
// 回来时上次离开之后新增的「等我」与通知排在最前；标题只当文字。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");
const { ME, createTalk } = require("./talk_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const BLOCKS = ["today", "waiting", "in_progress", "notifications"];
const LEFT_KEY = "xv1.overview.left_at";
const OK = { ok: true, data: {}, undo: null, decision_id: null, reason: null };

/**
 * 起整页首页：假对话、主壳与全部首屏脚本，GET /v2/overview 回 opts.overview（缺省夹具 overview）。
 * opts：me（覆盖 ME 的字段）、overview（对象或路由函数）、routes、storage（预置 localStorage）、beforeStart(env)。
 */
async function boot(opts = {}) {
  const talk = createTalk({ count: 3 });
  const body = opts.overview || h.loadFixture("overview");
  const routes = { ...talk.routes, "GET /v2/overview": typeof body === "function" ? body : () => body, ...(opts.routes || {}) };
  const env = h.createEnv({ url: "/", routes });
  talk.env = env;
  for (const [k, v] of Object.entries(opts.storage || {})) env.storage.set(k, v);
  const me = { ...ME, timezone: "Asia/Shanghai", ...(opts.me || {}) };
  env.route("GET /v2/me", () => me);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  if (opts.beforeStart) opts.beforeStart(env);
  await h.startShell(env);
  envs.push(env);
  const XV1 = env.window.XV1;
  return {
    env, talk, XV1, t: XV1.i18n.t, me,
    $: sel => env.document.querySelector(sel),
    $$: sel => env.document.querySelectorAll(sel),
    block: name => env.document.querySelector('#xv1-overview [data-block="' + name + '"]'),
    ids: name => env.document.querySelectorAll('#xv1-overview [data-block="' + name + '"] [data-item]').map(n => n.getAttribute("data-id")),
  };
}

/** 一段文字在整页可读文字里出现几次。 */
function count(text, needle) {
  return text.split(needle).length - 1;
}

test("four blocks match the fixture, with locale-aware due times in the owner's timezone", async () => {
  const home = await boot();
  const fixture = h.loadFixture("overview");
  assert.equal(home.env.callsTo("GET /v2/overview").length, 1);
  for (const name of BLOCKS) {
    assert.ok(home.block(name), name + " block");
    assert.deepEqual(home.ids(name), fixture[name].map(i => i.id), name);
    for (const item of fixture[name]) {
      const node = home.$('#xv1-overview [data-block="' + name + '"] [data-id="' + item.id + '"]');
      assert.equal(node.querySelector('[data-role="title"]').textContent, item.title);
      const time = node.querySelector("time");
      if (!item.due_at) { assert.equal(time, null); continue; }
      assert.equal(time.getAttribute("datetime"), item.due_at);
      assert.equal(time.textContent, home.XV1.i18n.formatDateTime(item.due_at, "Asia/Shanghai", "en"));
    }
  }
  const heads = BLOCKS.map(name => home.block(name).querySelector("h2").textContent);
  assert.deepEqual(heads, BLOCKS.map(name => home.t("overview_" + name)));
});

test("notification titles appear only inside the notifications block, nowhere else on the home page", async () => {
  const home = await boot();
  const page = h.allStrings(home.env.document);
  const inside = h.allStrings(home.block("notifications"));
  for (const item of h.loadFixture("overview").notifications) {
    assert.equal(count(inside, item.title), 1, item.title);
    assert.equal(count(page, item.title), 1, "only once on the whole page: " + item.title);
  }
  // 没有弹窗、提示条或通知中心
  assert.equal(home.$$('[role="alert"], [role="dialog"], dialog, .xv1-toast').length, 0);
});

test("approve sends POST /v2/decisions/{id} {approved: true}; the item shows decided and the overview is refetched", async () => {
  const home = await boot({ routes: { "POST /v2/decisions/:id": () => OK } });
  const { env, t } = home;
  const item = home.$('#xv1-overview [data-id="decision:dec-201"]');
  assert.equal(home.$$('#xv1-overview [data-block="waiting"] [data-action="approve"]').length, 2, "only decisions get buttons");
  assert.equal(home.$('#xv1-overview [data-id="commission_blocked:c-103"] [data-action]'), null);
  assert.equal(home.$('#xv1-overview [data-block="notifications"] [data-action]'), null);
  item.querySelector('[data-action="approve"]').click();
  await env.flush();
  const call = env.callsTo("POST /v2/decisions/dec-201")[0];
  assert.deepEqual(h.plain(call.body), { approved: true });
  assert.equal(call.headers["x-requested-by"], "xuanpu");
  const after = home.$('#xv1-overview [data-id="decision:dec-201"]');
  assert.equal(after.getAttribute("data-decided"), "approved");
  assert.ok(h.allText(after).includes(t("decision_approved")));
  assert.equal(after.querySelector("[data-action]"), null);
  await env.tick(1000);
  assert.equal(env.callsTo("GET /v2/overview").length, 2, "refetched after deciding");
  // 不同意，且 ref 写成 decision:<id> 的也认
  const body = h.loadFixture("overview");
  body.waiting = [{ id: "x1", kind: "approval", title: "pay the plumber", ref: "decision:dec-9" }];
  env.route("GET /v2/overview", () => body);
  await env.tick(1000);
  home.talk.emit("governance.DecisionRequested", { decision_id: "dec-9" });
  await env.flush();
  home.$('#xv1-overview [data-id="x1"] [data-action="decline"]').click();
  await env.flush();
  assert.deepEqual(h.plain(env.callsTo("POST /v2/decisions/dec-9")[0].body), { approved: false });
  assert.equal(home.$('#xv1-overview [data-id="x1"]').getAttribute("data-decided"), "declined");
});

test("a decision that is gone (404 decision_not_found) says so; a refused one keeps its buttons", async () => {
  const home = await boot({ routes: {
    "POST /v2/decisions/dec-201": () => h.apiError(404, "decision_not_found", "no such decision"),
    "POST /v2/decisions/dec-202": () => ({ ...OK, ok: false, reason: "already decided" }),
  } });
  const { env, t } = home;
  home.$('#xv1-overview [data-id="decision:dec-201"] [data-action="approve"]').click();
  await env.flush();
  const gone = home.$('#xv1-overview [data-id="decision:dec-201"]');
  assert.ok(h.allText(gone).includes(t("overview_decision_gone")));
  assert.equal(gone.querySelector("[data-action]"), null);
  home.$('#xv1-overview [data-id="decision:dec-202"] [data-action="decline"]').click();
  await env.flush();
  const refused = home.$('#xv1-overview [data-id="decision:dec-202"]');
  assert.ok(h.allText(refused).includes(t("decision_not_done", { reason: "already decided" })));
  assert.equal(refused.querySelector('[data-action="approve"]').disabled, false);
});

test("a block listed in unavailable says 'temporarily unavailable', not 'none'", async () => {
  const home = await boot({ overview: h.loadFixture("overview-unavailable") });
  const { t } = home;
  const block = home.block("notifications");
  assert.ok(block.querySelector('[data-role="unavailable"]'));
  assert.ok(h.allText(block).includes(t("overview_unavailable")));
  assert.ok(!h.allText(block).includes(t("overview_empty_notifications")));
  assert.equal(home.ids("waiting").length, 3, "the other blocks still render");
  // 真的空时才说「没有」
  const empty = await boot({ overview: { today: [], waiting: [], in_progress: [], notifications: [] } });
  for (const name of BLOCKS) {
    assert.ok(h.allText(empty.block(name)).includes(empty.t("overview_empty_" + name)), name);
    assert.ok(!h.allText(empty.block(name)).includes(empty.t("overview_unavailable")), name);
  }
});

test("stream events refetch the overview, throttled to once per second with a trailing fetch", async () => {
  const home = await boot();
  const { env, talk } = home;
  const gets = () => env.callsTo("GET /v2/overview").length;
  assert.equal(gets(), 1);
  // 首取之后 1 秒内的多条事件：到 1 秒时合成一次
  for (let i = 0; i < 5; i++) talk.emit("workshop.JobStarted", { n: i });
  await env.flush();
  assert.equal(gets(), 1, "nothing inside the window");
  await env.tick(1000);
  assert.equal(gets(), 2, "one trailing fetch");
  await env.tick(1500);
  assert.equal(gets(), 2, "quiet stream, no polling");
  // 窗口外来一条：立刻取；紧接着又来几条：窗口结束时再取一次
  talk.emit("steward.ReplySent", { message_id: "none" });
  await env.flush();
  assert.equal(gets(), 3, "leading fetch");
  await env.tick(300);
  talk.emit("workshop.JobAccepted", {});
  await env.tick(300);
  talk.emit("workshop.JobAccepted", {});
  await env.flush();
  assert.equal(gets(), 3);
  await env.tick(400);
  assert.equal(gets(), 4, "trailing fetch after the last event");
  await env.tick(3000);
  assert.equal(gets(), 4);
  // 新数据画上
  const body = h.loadFixture("overview");
  body.in_progress.push({ id: "commission:c-200", kind: "commission", title: "book the dentist", ref: "c-200" });
  env.route("GET /v2/overview", () => body);
  talk.emit("steward.CommissionOpened", {});
  await env.flush();
  assert.ok(home.ids("in_progress").includes("commission:c-200"));
});

test("interrupt notifications are pinned to the top, highlighted, and counted in the top-bar badge", async () => {
  const body = h.loadFixture("overview");
  body.notifications = [
    { id: "n1", kind: "brief.digest", title: "morning brief", ref: null },
    { id: "n2", kind: "decision.interrupt", title: "decide today", ref: "dec-201" },
    { id: "n3", kind: "notification", title: "result ready", ref: "m-1" },
    { id: "n4", kind: "notification", title: "door camera", ref: null, urgency: "interrupt" },
  ];
  const home = await boot({ overview: body });
  assert.deepEqual(home.ids("notifications"), ["n2", "n4", "n1", "n3"]);
  for (const id of ["n2", "n4"]) {
    const node = home.$('#xv1-overview [data-id="' + id + '"]');
    assert.ok(node.classList.contains("is-interrupt"));
    assert.equal(node.getAttribute("data-urgent"), "true");
  }
  assert.ok(!home.$('#xv1-overview [data-id="n1"]').classList.contains("is-interrupt"));
  const badge = home.$('#xv1-topbar [data-role="notify-count"]');
  assert.equal(badge.hidden, false);
  assert.equal(badge.textContent, "2");
  // 紧急的没了，徽标收起
  const calm = h.loadFixture("overview");
  calm.notifications = [body.notifications[0]];
  home.env.route("GET /v2/overview", () => calm);
  await home.env.tick(1000);
  home.talk.emit("notify.Read", {});
  await home.env.flush();
  assert.equal(badge.hidden, true);
  // 夹具本身：ntf-401 是紧急的
  const plainHome = await boot();
  assert.equal(plainHome.$('#xv1-topbar [data-role="notify-count"]').textContent, "1");
});

test("no model key: a banner at the top links to /me/model-key; with a key there is none", async () => {
  const home = await boot({ me: { model_configured: false } });
  const banner = home.$('#xv1-overview [data-role="model-key-banner"]');
  assert.ok(banner);
  assert.equal(home.$("#xv1-overview").firstElementChild || home.$("#xv1-overview").children[0], banner, "first thing in the overview");
  assert.ok(h.allText(banner).includes(home.t("overview_model_key")));
  const link = banner.querySelector("a");
  assert.equal(link.getAttribute("href"), "/me/model-key");
  assert.ok(link.hasAttribute("data-xv1-link"));
  const ok = await boot();
  assert.equal(ok.$('[data-role="model-key-banner"]'), null);
});

test("a failed fetch shows an error state with retry, not empty lists", async () => {
  let fail = true;
  const home = await boot({ overview: () => (fail ? h.apiError(500, "internal", "boom") : h.loadFixture("overview")) });
  const { env, t } = home;
  const box = home.$("#xv1-overview");
  assert.ok(h.allText(box).includes(t("overview_failed")));
  for (const name of BLOCKS) assert.ok(!h.allText(box).includes(t("overview_empty_" + name)), name);
  assert.equal(home.$$("#xv1-overview [data-item]").length, 0);
  fail = false;
  await env.tick(1000);
  box.querySelector('[data-action="retry"]').click();
  await env.flush();
  assert.equal(home.ids("waiting").length, 3);
  assert.ok(!h.allText(box).includes(t("overview_failed")));
  // 之后某次重取失败：保留已有的内容并说明没刷新成功
  fail = true;
  await env.tick(1000);
  home.talk.emit("workshop.JobStarted", {});
  await env.flush();
  assert.equal(home.ids("waiting").length, 3);
  assert.ok(h.allText(box).includes(t("overview_stale")));
});

test("titles are text only: markup in a title is not parsed", async () => {
  const evil = '<img src=x onerror="alert(1)"><b>bold</b>';
  const body = h.loadFixture("overview");
  body.today[0].title = evil;
  body.notifications[1].title = evil + " n";
  const home = await boot({ overview: body });
  assert.equal(home.$$("#xv1-overview img, #xv1-overview b").length, 0);
  assert.equal(home.$('#xv1-overview [data-id="event:cal-31"] [data-role="title"]').textContent, evil);
});

test("returning owner: waiting items and notifications newer than the last visit come first", async () => {
  const body = h.loadFixture("overview");
  const [dec201, dec202, blocked] = body.waiting;
  body.waiting = [blocked, dec202, dec201];
  body.notifications = [
    { id: "n-old", kind: "notification", title: "old result", ref: null, due_at: "2026-11-30T09:00:00+08:00" },
    { id: "n-new", kind: "notification", title: "new result", ref: null, due_at: "2026-12-01T07:00:00+08:00" },
  ];
  // 上次离开：2026-11-30 23:00（+08:00）；dec-201（08:40）与 n-new 是之后的
  const home = await boot({ overview: body, storage: { [LEFT_KEY]: "2026-11-30T15:00:00.000Z" } });
  assert.deepEqual(home.ids("waiting"), ["decision:dec-201", "commission_blocked:c-103", "decision:dec-202"]);
  assert.deepEqual(home.ids("notifications"), ["n-new", "n-old"]);
  assert.ok(home.$('#xv1-overview [data-id="decision:dec-201"]').classList.contains("is-new"));
  assert.ok(!home.$('#xv1-overview [data-id="decision:dec-202"]').classList.contains("is-new"));
  assert.deepEqual(home.ids("today"), h.loadFixture("overview").today.map(i => i.id), "today keeps the API order");
  // 离开时记下时间（不是秘密，只是一个时间点）
  home.env.window.dispatchEvent(new h.FakeEvent("pagehide"));
  assert.equal(home.env.storage.get(LEFT_KEY), new Date(home.env.now()).toISOString());
  // 没记过：照接口顺序
  const fresh = await boot({ overview: body });
  assert.deepEqual(fresh.ids("waiting"), body.waiting.map(i => i.id));
  assert.equal(fresh.$$("#xv1-overview .is-new").length, 0);
  // localStorage 取不到：不排，照常画
  const blocked2 = await boot({ overview: body, beforeStart: env => {
    env.window.localStorage = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); } };
  } });
  assert.deepEqual(blocked2.ids("waiting"), body.waiting.map(i => i.id));
  blocked2.env.window.dispatchEvent(new h.FakeEvent("pagehide"));
});

test("unmount (session lost) stops refetching and hides the badge", async () => {
  const home = await boot();
  const { env } = home;
  const before = env.callsTo("GET /v2/overview").length;
  env.window.XV1.shell.current.lostSession();
  await env.flush();
  assert.equal(home.$("#xv1-overview").children.length, 0);
  assert.equal(home.$('#xv1-topbar [data-role="notify-count"]').hidden, true);
  await env.tick(5000);
  assert.equal(env.callsTo("GET /v2/overview").length, before);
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
