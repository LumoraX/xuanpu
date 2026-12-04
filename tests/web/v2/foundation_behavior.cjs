// 第二版界面底座（N8 T1）的真脚本行为：等待行六种情况的中英文字与每分钟重算（验收 8）；首屏现时取用的合并与限流（验收 13）；
// 拟稿卡与判定卡合成（替身渲染器）；判定卡的等待行、依据行、role=group 与事件流收尾；第一版形状的旧卡 DOM 逐字不变；
// 第二版语言包键一致、与主语言包不重名、重名以主语言包为准（验收 21 的一部分）；卡片上下文的 prefill、ownerName、timezone。
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const LOCALES = path.join(h.STATIC_DIR, "v1", "locales");

/** 起第二版首页并登记，收尾时检查没有没人接的请求。 */
async function boot(opts) {
  const home = await m.bootV2(opts);
  envs.push(home.env);
  return home;
}
/** 一条消息里的卡片。 */
const cardsIn = (home, id) => home.$$('#xv1-conversation [data-id="' + id + '"] .xv1-msg-card');
/** 控制台错误条数。 */
const errors = home => home.env.logsAt("error").length;

const EXPECT = {
  zh: {
    do: "到 12月9日 15:00 你还没回，我就照这份办（发出的话署名注明你还没确认）",
    skip: "到 12月9日 15:00 你还没回，这件我就先不办了",
    none: "这件一直等你定",
    due: "已到约定时间，正在按说好的办",
    held: "已改成一直等你定",
    soon: "到 12月8日 20:00 你还没回，我就照这份办（发出的话署名注明你还没确认）（还有 5 小时）",
    far: "到 12月10日 15:00 你还没回，这件我就先不办了",
  },
  en: {
    do: "If you haven't replied by Dec 9, 15:00, I'll go ahead (anything sent will say you haven't confirmed)",
    skip: "If you haven't replied by Dec 9, 15:00, I'll hold off",
    none: "This waits for your call",
    due: "Time's up — acting on what we agreed",
    held: "Waiting for your call — no deadline",
    soon: "If you haven't replied by Dec 8, 20:00, I'll go ahead (anything sent will say you haven't confirmed) (5 hours left)",
    far: "If you haven't replied by Dec 10, 15:00, I'll hold off",
  },
};

test("acceptance 8: the six waiting-line cases in zh and en (clock 2026-12-08 15:00 Shanghai)", async () => {
  const home = await boot({ locale: "zh" });
  const { XV1 } = home;
  const w = XV1.v2.waiting;
  const base = { decision_id: "d", summary: "s" };
  const at = iso => ({ ...base, wait_until: iso });
  for (const locale of ["zh", "en"]) {
    XV1.i18n.setLocale(locale);
    const o = { now: m.NOW, timezone: "Asia/Shanghai" };
    const e = EXPECT[locale];
    assert.equal(w.text({ ...at("2026-12-09T07:00:00Z"), on_silence: "do" }, o), e.do);
    assert.equal(w.text({ ...at("2026-12-09T07:00:00Z"), on_silence: "skip" }, o), e.skip);
    assert.equal(w.text({ ...base, wait_until: null, on_silence: null, basis: null, draft_ref: null, action: "outbound.send_mail" }, o), e.none);
    assert.equal(w.text(base, o), null, "first-version shape draws nothing");
    assert.equal(w.text({ ...at("2026-12-08T06:59:00Z"), on_silence: "do" }, o), e.due);
    assert.equal(w.text({ ...at("2026-12-09T07:00:00Z"), on_silence: "do" }, { ...o, held: true }), e.held);
    assert.equal(w.text({ ...at("2026-12-08T12:00:00Z"), on_silence: "do" }, o), e.soon);
    assert.equal(w.text({ ...at("2026-12-10T07:00:00Z"), on_silence: "skip" }, o), e.far);
    assert.equal(w.basisText("grant"), locale === "zh" ? "依据：长期授权" : "Basis: a standing grant");
    assert.equal(w.basisText(null), null);
  }
});

test("decision card (v2 shape): group frame, waiting and basis lines; one 60 s timer recomputes once; stops while hidden", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-do", [m.card("decision_do")])] });
  const { env, XV1 } = home;
  const [box] = cardsIn(home, "m-do");
  assert.equal(box.getAttribute("role"), "group");
  const label = env.document.getElementById(box.getAttribute("aria-labelledby"));
  assert.ok(label && box.contains(label) && label.textContent === home.t("card_decision_label"));
  const line = box.querySelector('[data-role="wait-line"]');
  assert.equal(line.textContent, EXPECT.zh.soon);
  assert.equal(line.getAttribute("aria-live"), "off", "the countdown is kept out of the live region");
  assert.equal(line.getAttribute("role"), null);
  assert.equal(box.querySelector('[data-role="basis-line"]').textContent, "依据：你亲口说的");
  assert.equal(XV1.v2.waiting.stats().ticks, 0);
  await env.tick(60000);
  assert.equal(XV1.v2.waiting.stats().ticks, 1, "recomputed exactly once after 60 s");
  assert.ok(line.textContent.endsWith("（还有 4 小时）"), line.textContent);
  env.document.visibilityState = "hidden";
  env.document.dispatchEvent(new h.FakeEvent("visibilitychange"));
  await env.tick(180000);
  assert.equal(XV1.v2.waiting.stats().ticks, 1, "no recompute while the page is hidden");
  env.document.visibilityState = "visible";
  env.document.dispatchEvent(new h.FakeEvent("visibilitychange"));
  await env.tick(60000);
  assert.equal(XV1.v2.waiting.stats().ticks, 2);
  assert.equal(errors(home), 0);
});

test("first-version cards (no new keys) render byte-for-byte as before, in zh and en", async () => {
  const golden = m.fixture("v1-cards-dom");
  for (const locale of ["zh", "en"]) {
    const home = await boot({ mode: "v1", locale, seed: [m.cardMessage("m-old", golden.cards)] });
    assert.equal(m.serialize(home.$('#xv1-conversation [data-id="m-old"] .xv1-msg-bubble')), golden.dom[locale], locale);
    assert.equal(home.XV1.v2.waiting.stats().lines, 0, "no timer for first-version cards");
    assert.equal(errors(home), 0);
  }
});

test("decision cards close on DecisionMade / SilenceSettled / DecisionWithdrawn for their own id only", async () => {
  const old = { kind: "decision", decision_id: "d9", summary: "first-version card" };
  const home = await boot({ locale: "zh", seed: [
    m.cardMessage("m-1", [m.card("decision_do")]), m.cardMessage("m-2", [m.card("decision_skip")]),
    m.cardMessage("m-3", [m.card("decision_nowait")]), m.cardMessage("m-4", [old]),
  ] });
  const { env, lines } = home;
  const card = id => cardsIn(home, id)[0];
  const status = id => card(id).querySelector(".xv1-msg-card-status").textContent;
  lines.emit("governance.DecisionMade", { decision_id: "dec_9", resolution: "approved" });
  await env.flush();
  for (const id of ["m-1", "m-2", "m-3"]) assert.ok(card(id).querySelector(".xv1-msg-card-actions"), id);
  lines.emit("governance.DecisionMade", { decision_id: "dec_1", resolution: "approved" });
  lines.emit("governance.SilenceSettled", { decision_id: "dec_2", act: false, reason: "r", deferral_ref: null });
  lines.emit("governance.DecisionWithdrawn", { decision_id: "dec_3", reason: "r", deferral_ref: null });
  lines.emit("governance.DecisionMade", { decision_id: "d9", resolution: "approved" });
  await env.flush();
  assert.equal(status("m-1"), "已同意。");
  assert.equal(status("m-2"), "你没回，这件先没办。");
  assert.equal(status("m-3"), "这件已收回。");
  for (const id of ["m-1", "m-2", "m-3"]) {
    assert.equal(card(id).querySelector(".xv1-msg-card-actions"), null, id);
    assert.equal(card(id).querySelector('[data-role="wait-line"]'), null, id);
  }
  assert.equal(card("m-1").getAttribute("data-decided"), "approved");
  assert.equal(card("m-2").getAttribute("data-decided"), "settled_skipped");
  assert.ok(card("m-4").querySelector(".xv1-msg-card-actions"), "first-version cards keep their buttons");
  lines.emit("governance.SilenceSettled", { decision_id: "dec_1", act: true, reason: "r", deferral_ref: null });
  await env.flush();
  assert.equal(status("m-1"), "已同意。", "settled once");
  assert.equal(errors(home), 0);
});

test("SilenceSettled act=true reads 'went ahead as agreed' (en)", async () => {
  const home = await boot({ locale: "en", seed: [m.cardMessage("m-1", [m.card("decision_do")])] });
  home.lines.emit("governance.SilenceSettled", { decision_id: "dec_1", act: true, reason: "r", deferral_ref: null });
  await home.env.flush();
  assert.equal(cardsIn(home, "m-1")[0].querySelector(".xv1-msg-card-status").textContent, "You didn't reply, so I went ahead as agreed.");
});

/** 替身拟稿渲染器：记下拿到的配对判定卡与上下文。 */
function standInDraft(seen) {
  return (XV1) => XV1.cards.register("draft", (card, ctx, decision) => {
    seen.push({ card, decision: decision ? h.plain(decision) : null, ownerName: ctx.ownerName, timezone: ctx.timezone, ctx });
    const box = XV1.cards.kit.groupFrame(ctx, "draft", "card_decision_label");
    box.append(XV1.cards.kit.el(ctx.document, "p", "xv1-msg-card-title", card.preview));
    return box;
  }, { replace: true });
}

test("a draft and the decision on the same draft merge into one card (stand-in draft renderer)", async () => {
  const seen = [];
  const home = await boot({ locale: "zh", before: standInDraft(seen), seed: [
    m.cardMessage("m-pair", [m.card("draft_mail"), m.card("decision_do")]),
    m.cardMessage("m-ref", [m.card("decision_do"), { ...m.card("draft_mail"), decision_id: null }]),
    m.cardMessage("m-apart", [m.card("draft_invite_reply"), m.card("decision_skip")]),
  ] });
  const kinds = id => [...cardsIn(home, id)].map(n => n.getAttribute("data-card"));
  assert.deepEqual(kinds("m-pair"), ["draft"]);
  assert.deepEqual(kinds("m-ref"), ["draft"], "decision.draft_ref alone is enough");
  assert.deepEqual(kinds("m-apart"), ["draft", "decision"]);
  assert.equal(seen[0].decision.decision_id, "dec_1");
  assert.equal(seen[2].decision, null);
  assert.equal(seen[0].ownerName, "陈明");
  assert.equal(seen[0].timezone, "Asia/Shanghai");
  assert.equal(home.env.callsTo("POST /v2/decisions/:id").length, 0);
});

test("ctx.prefill puts text in the composer and focuses it without sending", async () => {
  const seen = [];
  const home = await boot({ locale: "zh", before: standInDraft(seen), seed: [m.cardMessage("m-pair", [m.card("draft_mail")])] });
  seen[0].ctx.prefill("关于第 1 处分歧（市场规模），我的看法是：");
  const input = home.$('[data-role="composer-input"]');
  assert.equal(input.value, "关于第 1 处分歧（市场规模），我的看法是：");
  assert.equal(home.env.document.activeElement, input);
  await home.env.flush();
  assert.equal(home.env.callsTo("POST /v2/conversation/messages").length, 0);
});

test("acceptance 13: 50 messages with 12 grant and 8 draft cards -> 1 grants request, each draft id once, never more than 4 in flight", async () => {
  const grantIds = ["g1", "g2", "g3", "g4"];
  const draftIds = ["drf_1", "drf_3", "drf_4", "drf_9", "drf_1", "drf_3", "drf_4", "drf_9"];
  const seed = [];
  for (let i = 0; i < 50; i++) {
    const cards = [];
    if (i < 12) cards.push({ ...m.card("grant_active"), grant_id: grantIds[i % 4] });
    else if (i < 20) cards.push({ ...m.card("draft_invite_reply"), draft_id: draftIds[i - 12] });
    seed.push(m.cardMessage("m-" + String(i).padStart(2, "0"), cards, m.NOW - (60 - i) * 60000));
  }
  const views = [];
  let shared = null;
  const register = XV1 => {
    for (const kind of ["grant", "draft"]) {
      XV1.cards.register(kind, (card, ctx) => {
        const id = card.grant_id || card.draft_id;
        const box = XV1.cards.kit.groupFrame(ctx, kind, "card_decision_label");
        box.setAttribute("data-id", id);
        shared = ctx.live;
        ctx.live.watch(kind, id, view => { views.push([kind, id, "ok", view.state]); }, reason => { views.push([kind, id, reason]); });
        return box;
      }, { replace: true });
    }
  };
  const home = await boot({ locale: "zh", seed, latency: 100, before: register });
  const { env, lines, XV1 } = home;
  await env.tick(2000);
  assert.equal(home.$$('#xv1-conversation [data-role="messages"] .xv1-msg').length, 50);
  assert.equal(env.callsTo("GET /v2/grants").length, 1);
  assert.equal(env.callsTo("GET /v2/grants")[0].query.state, "all");
  const draftCalls = env.callsTo("GET /v2/outbound/drafts/:id").map(c => c.path);
  assert.equal(draftCalls.length, 4);
  assert.equal(new Set(draftCalls).size, 4, "each draft id at most once");
  assert.ok(lines.maxActive <= 4, "in flight: " + lines.maxActive);
  assert.ok(lines.maxActive >= 2, "requests did overlap");
  assert.ok(shared.stats().maxInFlight <= 4);
  assert.equal(XV1.v2.live.of({ api: shared.api, stream: shared.stream, document: env.document }), shared, "one shared instance per page");
  assert.equal(views.length, 20, "every card heard back");
  assert.equal(views.filter(v => v[2] === "gone").length, 2, "drf_9 is 404 -> gone, twice");
  assert.ok(views.some(v => v[0] === "grant" && v[1] === "g3" && v[3] === "revoked"));
  // 事件流作废：授权整表重取一次；拟稿按 draft_id；判定定了时，在等这件的拟稿也重取
  lines.emit("governance.GrantRevoked", { grant_id: "g2" });
  await env.tick(500);
  assert.equal(env.callsTo("GET /v2/grants").length, 2);
  lines.emit("outbound.DraftEdited", { draft_id: "drf_3" });
  await env.tick(500);
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").filter(c => c.path.endsWith("/drf_3")).length, 2);
  lines.emit("governance.DecisionMade", { decision_id: "dec_1", resolution: "approved" });
  await env.tick(500);
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").filter(c => c.path.endsWith("/drf_1")).length, 2);
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").filter(c => c.path.endsWith("/drf_4")).length, 1);
  assert.equal(errors(home), 0);
});

test("live: 404 and network failures come back apart; invalidate refetches for watchers", async () => {
  const home = await boot({ locale: "zh", routes: { "GET /v2/inquiries/:id": req => (req.params.id === "boom" ? Promise.reject(new TypeError("network down")) : m.fixture("inquiries").inquiries[0]) } });
  const { env, XV1 } = home;
  const live = XV1.v2.live.create({ api: XV1.api.create({ fetch: env.window.fetch, location: env.location }) });
  const gone = await live.get("consult", "nope");
  assert.equal(gone.state, "gone");
  const failed = await live.get("inquiry", "boom");
  assert.equal(failed.state, "failed");
  const seen = [];
  const off = live.watch("inquiry", "inq_1", view => seen.push(view.state));
  await env.flush();
  live.invalidate("inquiry", "inq_1");
  await env.flush();
  assert.deepEqual(seen, ["resolved", "resolved"]);
  off();
  live.invalidate("inquiry", "inq_1");
  await env.flush();
  assert.equal(seen.length, 2, "no callbacks after unsubscribe");
  assert.equal(env.callsTo("GET /v2/inquiries/:id").filter(c => c.path.endsWith("/inq_1")).length, 2, "nobody watching: no refetch");
});

test("live: after invalidate, a slow answer from before never reaches watchers or overwrites the newer view", async () => {
  const home = await boot({ locale: "zh" });
  const { env, XV1 } = home;
  const waiting = [];
  const api = { get: () => new Promise(resolve => { waiting.push(resolve); }) };
  const live = XV1.v2.live.create({ api });
  const seen = [];
  live.watch("draft", "d1", view => seen.push(view.version));
  live.invalidate("draft", "d1");
  assert.equal(waiting.length, 2, "the old request is still in flight");
  waiting[1]({ id: "d1", version: 2 });
  await env.flush();
  waiting[0]({ id: "d1", version: 1 });
  await env.flush();
  assert.deepEqual(seen, [2], "the stale version 1 is dropped");
  assert.equal(live.peek("draft", "d1").view.version, 2);
});

test("conversation unmount disposes its cards: remounting does not add listeners; old cards no longer fetch", async () => {
  const home = await boot({ locale: "zh", seed: [
    m.cardMessage("m-pair", [m.card("draft_mail"), m.card("decision_do")]),
    m.cardMessage("m-dec", [m.card("decision_skip")]),
    m.cardMessage("m-grant", [m.card("grant_proposed")]),
  ] });
  const { env, XV1 } = home;
  await env.flush();
  const subs = new Map();
  const stream = { subscribe(type, fn) { subs.set(type, fn); return () => { subs.delete(type); }; } };
  const api = XV1.api.create({ fetch: env.window.fetch, location: env.location });
  const deps = { api, t: XV1.i18n.t, document: env.document, formatDateTime: s => s, stream, me: { display_name: "陈明", timezone: "Asia/Shanghai" } };
  const live = XV1.v2.live.of({ api, stream, document: env.document });
  const mountOnce = async () => {
    const rootEl = env.document.createElement("div");
    env.document.body.append(rootEl);
    const mounted = XV1.conversation.mount(rootEl, deps);
    await mounted.ready;
    await env.flush();
    return { rootEl, mounted };
  };
  const first = await mountOnce();
  const once = live.stats();
  assert.ok(once.listeners > 0 && once.watchers > 0, JSON.stringify(once));
  first.mounted.unmount();
  first.rootEl.remove();
  const second = await mountOnce();
  const twice = live.stats();
  assert.equal(twice.listeners, once.listeners, "listeners do not pile up");
  assert.equal(twice.watchers, once.watchers, "watchers do not pile up");
  second.mounted.unmount();
  second.rootEl.remove();
  const before = env.callsTo("GET /v2/outbound/drafts/:id").length;
  subs.get("outbound.DraftEdited")({ type: "outbound.DraftEdited", payload: { draft_id: "drf_1" } });
  await env.flush();
  assert.equal(env.callsTo("GET /v2/outbound/drafts/:id").length, before, "unmounted cards do not refetch");
  assert.equal(live.stats().listeners < once.listeners, true, "the cards' own listeners are gone");
});

test("v2 locale files: identical keys, all v2_, no clash with the main tables; a clash logs an error and the main table wins", async () => {
  const keysOf = file => {
    const ctx = vm.createContext({ console });
    vm.runInContext(fs.readFileSync(path.join(LOCALES, file), "utf8"), ctx);
    const locales = ctx.XV1.locales;
    return Object.keys(locales.zh || locales.en).sort();
  };
  const zh = keysOf("v2.zh.js");
  assert.deepEqual(zh, keysOf("v2.en.js"));
  assert.ok(zh.length > 0 && zh.every(k => k.startsWith("v2_")));
  for (const [main, extra] of [["zh.js", "v2.zh.js"], ["en.js", "v2.en.js"]]) {
    const mainKeys = new Set(keysOf(main));
    assert.deepEqual(zh.filter(k => mainKeys.has(k)), [], main);
  }
  const logged = [];
  const ctx = vm.createContext({ console: { error: (...a) => logged.push(a.join(" ")) } });
  vm.runInContext('globalThis.XV1 = { locales: { zh: { v2_wait_none: "MAIN" } } };', ctx);
  vm.runInContext(fs.readFileSync(path.join(LOCALES, "v2.zh.js"), "utf8"), ctx);
  assert.equal(ctx.XV1.locales.zh.v2_wait_none, "MAIN");
  assert.equal(logged.length, 1);
  assert.ok(logged[0].includes("v2_wait_none"));
  const home = await boot({ locale: "en" });
  assert.equal(home.t("v2_wait_none"), "This waits for your call", "merged into the main table at load");
  assert.equal(errors(home), 0);
});

test("register refuses a second renderer for the same kind unless replace is set", async () => {
  const home = await boot({ locale: "zh" });
  const cards = home.XV1.cards;
  assert.throws(() => cards.register("decision", () => null), /already registered/);
  cards.register("x_test", () => null);
  assert.throws(() => cards.register("x_test", () => null));
  cards.register("x_test", () => null, { replace: true });
  assert.deepEqual(h.plain(cards.renderAll([{ kind: "x_test" }], {})), []);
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
  console.log("foundation behavior passed");
})();
