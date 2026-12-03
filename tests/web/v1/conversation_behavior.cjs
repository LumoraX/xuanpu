// 一场对话的真脚本行为：2000 条历史逐页向上取完、无重复；搜索结果点开后定位（没加载的一页页往上取）；
// 四种卡片各发对的请求；改魂、改名字两种提议卡点了才改（不点不发请求）；成果先取 /v2/artifacts/{id}、没有查看器时给 /v2/files/{file_id} 链接；
// 消息正文只当文字；页面上没有「新对话」「清空对话」。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");
const { bootHome, message } = require("./talk_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

/** 起首页并登记，收尾时检查没有没人接的请求。 */
async function boot(opts) {
  const home = await bootHome(opts);
  envs.push(home.env);
  return home;
}
/** 对话列表里的消息节点（不含待发的）。 */
const listed = home => home.$$('#xv1-conversation [data-role="messages"] .xv1-msg');

test("(c) 2000 messages paged up to the start: 2000 unique ids in order", async () => {
  const home = await boot({ count: 2000 });
  const { env, t } = home;
  const box = home.$("#xv1-conversation");
  assert.equal(listed(home).length, 50, "first screen is the latest page");
  for (let i = 0; i < 100 && home.env.callsTo("GET /v2/conversation/messages").length < 41; i++) {
    box.scrollTop = 0;
    box.dispatchEvent(new h.FakeEvent("scroll"));
    await env.flush();
  }
  const ids = listed(home).map(n => n.getAttribute("data-id"));
  assert.equal(ids.length, 2000);
  assert.equal(new Set(ids).size, 2000, "no duplicates");
  assert.deepEqual(ids, [...ids].sort(), "oldest first");
  const pages = home.env.callsTo("GET /v2/conversation/messages");
  assert.equal(pages.length, 40);
  assert.equal(pages[0].query.before, undefined);
  assert.equal(pages[0].query.limit, "50");
  assert.equal(pages[1].query.before, "m-1950");
  assert.ok(h.allText(box).includes(t("history_start")));
  box.dispatchEvent(new h.FakeEvent("scroll"));
  await env.flush();
  assert.equal(home.env.callsTo("GET /v2/conversation/messages").length, 40, "nothing more to fetch");
});

test("(c) a search hit not yet loaded: older pages load until it is found, then scrollIntoView", async () => {
  const home = await boot({ count: 2000 });
  const { env } = home;
  home.talk.messages[7].text = "where is the needle passport";
  const input = home.$('[data-role="search-input"]');
  input.value = "needle";
  home.$(".xv1-convo-search button").click();
  await env.flush();
  assert.equal(env.callsTo("GET /v2/conversation/search")[0].query.q, "needle");
  const hit = home.$('.xv1-convo-result[data-message-id="m-0007"]');
  assert.ok(hit, "result listed");
  assert.ok(h.allText(hit).includes("where is the needle passport"));
  hit.click();
  await env.flush();
  const node = home.$('#xv1-conversation [data-id="m-0007"]');
  assert.ok(node, "the message was loaded");
  assert.ok(env.document.scrolledIntoView.includes(node), "scrolled to the message");
  assert.ok(node.classList.contains("is-found"));
  assert.equal(listed(home).length, 2000);
  // 已经加载的结果直接定位，不再取
  const before = env.callsTo("GET /v2/conversation/messages").length;
  home.talk.messages[1990].text = "second needle";
  home.$(".xv1-convo-search button").click();
  await env.flush();
  home.$('.xv1-convo-result[data-message-id="m-1990"]').click();
  await env.flush();
  assert.equal(env.callsTo("GET /v2/conversation/messages").length, before);
  assert.ok(env.document.scrolledIntoView.includes(home.$('#xv1-conversation [data-id="m-1990"]')));
});

test("ReplySent for a message not yet here fetches the latest page and merges it once", async () => {
  const home = await boot({ count: 120 });
  const { env, talk } = home;
  const a = talk.pushReply("first proactive note");
  const b = talk.pushReply("second proactive note");
  await env.flush();
  for (const id of [a.id, b.id]) assert.equal(home.$$('#xv1-conversation [data-id="' + id + '"]').length, 1, id);
  assert.equal(listed(home).length, 52);
  // 一下来了 60 条新的（比一页多）：往前补到接上为止
  for (let i = 0; i < 59; i++) talk.messages.push(message("m-burst-" + String(i).padStart(2, "0"), "butler", "burst " + i, Date.parse("2026-12-01T00:00:00Z") + i * 1000));
  talk.pushReply("last of the burst");
  await env.flush();
  const ids = listed(home).map(n => n.getAttribute("data-id"));
  assert.equal(ids.length, 112);
  assert.equal(new Set(ids).size, 112);
});

test("message text is rendered as text only", async () => {
  const evil = '<img src=x onerror="globalThis.pwned=1">';
  const home = await boot({ seed: [message("m-evil", "butler", evil, Date.parse("2026-11-30T00:00:00Z"), {
    attachments: [{ id: "f9", name: '<script>x</script>.txt', content_type: "text/plain", size: 3 }],
  })] });
  const { env } = home;
  assert.equal(env.document.querySelectorAll("img").length, 0, "no element from message text");
  assert.equal(env.document.querySelectorAll("#xv1-conversation script").length, 0);
  assert.ok(h.allText(home.$("#xv1-conversation")).includes(evil), "shown literally");
  assert.equal(env.window.pwned, undefined);
  assert.equal(home.$('#xv1-conversation a[href="/v2/files/f9"]').textContent, "<script>x</script>.txt");
});

/** 一条带四种卡片的管家消息。 */
function cardMessage() {
  return message("m-cards", "butler", "here is what I have", Date.parse("2026-11-30T12:00:00Z"), { cards: [
    { kind: "result", title: "Trip plan", artifact_ids: ["a1"] },
    { kind: "decision", decision_id: "d1", summary: "Pay the deposit of 300" },
    { kind: "concern", summary: "Which hotel?", options: ["The quiet one", "The cheap one"] },
    { kind: "undo", undo_id: "u1", summary: "Moved the meeting", expires_at: "2026-12-31T00:00:00Z" },
  ] });
}
const ARTIFACT = { id: "a1", file_id: "f1", version: 2, name: "plan.md", content_type: "text/markdown", job_id: "j1", commission_id: "c1", artisan_id: "w", created_at: "2026-11-30T12:00:00Z", versions: [] };
const OK = { ok: true, data: {}, undo: null, decision_id: null, reason: null };

test("(e) each card kind sends the right request", async () => {
  const home = await boot({ seed: [cardMessage()], ackDelay: 0, routes: {
    "GET /v2/artifacts/:id": () => ARTIFACT,
    "POST /v2/decisions/:id": () => OK,
    "POST /v2/undo/:id": () => OK,
  } });
  const { env, t } = home;
  const card = kind => home.$('#xv1-conversation [data-card="' + kind + '"]');
  for (const kind of ["result", "decision", "concern", "undo"]) assert.ok(card(kind), kind);

  // 成果：先取 /v2/artifacts/{id}，没有查看器时给 /v2/files/{file_id} 的下载链接
  card("result").querySelector("button").click();
  await env.flush();
  assert.equal(env.callsTo("GET /v2/artifacts/a1").length, 1);
  const link = card("result").querySelector("a");
  assert.equal(link.getAttribute("href"), "/v2/files/f1?version=2");
  assert.equal(link.textContent, "plan.md");

  // 拍板
  card("decision").querySelector('[data-action="approve"]').click();
  await env.flush();
  const decided = env.callsTo("POST /v2/decisions/d1");
  assert.equal(decided.length, 1);
  assert.deepEqual(h.plain(decided[0].body), { approved: true });
  assert.equal(decided[0].headers["x-requested-by"], "xuanpu");
  assert.equal(card("decision").getAttribute("data-decided"), "approved");
  assert.ok(h.allText(card("decision")).includes(t("decision_approved")));

  // 关切：选项作为一句话经输入框发出
  card("concern").querySelectorAll("button")[1].click();
  await env.flush();
  const sent = env.callsTo("POST /v2/conversation/messages");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].body.get("text"), "The cheap one");
  assert.ok(sent[0].body.get("request_id"));

  // 撤回
  card("undo").querySelector('[data-action="undo"]').click();
  await env.flush();
  assert.equal(env.callsTo("POST /v2/undo/u1").length, 1);
  assert.equal(card("undo").getAttribute("data-undone"), "true");
  assert.ok(h.allText(card("undo")).includes(t("undo_done")));
});

test("(e) result card uses an artifact viewer when one is present; expired undo has no button", async () => {
  const msg = cardMessage();
  msg.cards[3].expires_at = "2026-11-01T00:00:00Z";
  const home = await boot({ seed: [msg], routes: { "GET /v2/artifacts/:id": () => ARTIFACT } });
  const { env, XV1, t } = home;
  const seen = [];
  XV1.cards.artifactViewer = (slot, artifact) => { seen.push(artifact.id); slot.append(env.document.createElement("iframe")); return true; };
  const result = home.$('#xv1-conversation [data-card="result"]');
  result.querySelector("button").click();
  await env.flush();
  assert.deepEqual(seen, ["a1"]);
  assert.equal(result.querySelectorAll("a").length, 0, "viewer took it, no download link");
  const undo = home.$('#xv1-conversation [data-card="undo"]');
  assert.equal(undo.querySelectorAll("button").length, 0);
  assert.ok(h.allText(undo).includes(t("undo_expired")));
});

test("(e) artisan HTML / SVG / XML / JS output is never handed to a viewer: download link only", async () => {
  for (const content_type of ["text/html", "text/html; charset=utf-8", "image/svg+xml", "application/xml", "text/javascript", "application/atom+xml"]) {
    const home = await boot({ seed: [cardMessage()], routes: { "GET /v2/artifacts/:id": () => ({ ...ARTIFACT, name: "x.html", content_type }) } });
    const { env, XV1 } = home;
    const seen = [];
    XV1.cards.artifactViewer = () => { seen.push(content_type); return true; };
    const result = home.$('#xv1-conversation [data-card="result"]');
    result.querySelector("button").click();
    await env.flush();
    assert.deepEqual(seen, [], "viewer not called for " + content_type);
    const link = result.querySelector("a");
    assert.equal(link.getAttribute("href"), "/v2/files/f1?version=2");
    assert.equal(link.getAttribute("download"), "x.html");
    assert.equal(result.querySelectorAll("iframe").length, 0);
  }
});

test("(e) a failed decision keeps the buttons and says why", async () => {
  const home = await boot({ seed: [cardMessage()], routes: { "POST /v2/decisions/:id": () => ({ ...OK, ok: false, reason: "already decided" }) } });
  const { env, t } = home;
  const card = home.$('#xv1-conversation [data-card="decision"]');
  card.querySelector('[data-action="decline"]').click();
  await env.flush();
  assert.deepEqual(h.plain(env.callsTo("POST /v2/decisions/d1")[0].body), { approved: false });
  assert.ok(h.allText(card).includes(t("decision_not_done", { reason: "already decided" })));
  assert.equal(card.querySelector('[data-action="approve"]').disabled, false);
});

/** 一条带两张提议卡的管家消息：改魂、改名字（对外名义没提议，是 null）。 */
function proposalMessage(profile) {
  return message("m-proposals", "butler", "two suggestions", Date.parse("2026-11-30T13:00:00Z"), { cards: [
    { kind: "soul_proposal", summary: "Keep replies short", text: 'Be brief. <img src=x onerror="globalThis.pwned=1">' },
    { kind: "profile_proposal", summary: "A shorter name", name: "Pu", outward_mode: null, ...(profile || {}) },
  ] });
}
const PROFILE = { name: "Pu", outward_mode: "always_as_owner", outward_asked: true, onboarding: null, undo: [] };

test("(e) proposal cards show the summary and the proposed change as text only", async () => {
  const home = await boot({ seed: [proposalMessage()] });
  const { env, t } = home;
  const soul = home.$('#xv1-conversation [data-card="soul_proposal"]');
  const profile = home.$('#xv1-conversation [data-card="profile_proposal"]');
  assert.ok(h.allText(soul).includes(t("card_soul_proposal_label")));
  assert.ok(h.allText(soul).includes("Keep replies short"));
  assert.ok(h.allText(soul).includes('Be brief. <img src=x onerror="globalThis.pwned=1">'), "proposed soul shown literally");
  assert.equal(env.document.querySelectorAll("#xv1-conversation img").length, 0);
  assert.equal(env.window.pwned, undefined);
  assert.ok(h.allText(profile).includes("A shorter name"));
  assert.ok(h.allText(profile).includes(t("card_profile_name", { name: "Pu" })));
  assert.ok(!h.allText(profile).includes(t("card_profile_outward", { mode: "" }).trim()), "no outward line when not proposed");
  for (const card of [soul, profile]) {
    assert.ok(card.querySelector('[data-action="apply"]'));
    assert.ok(card.querySelector('[data-action="dismiss"]'));
  }
});

test("(e) applying a soul proposal is PUT /v2/soul {text}; dismissing sends nothing", async () => {
  const home = await boot({ seed: [proposalMessage()], routes: { "PUT /v2/soul": () => ({ version: 4, undo: null }) } });
  const { env, t } = home;
  const profile = home.$('#xv1-conversation [data-card="profile_proposal"]');
  profile.querySelector('[data-action="dismiss"]').click();
  await env.flush();
  assert.equal(env.calls.filter(c => c.method !== "GET").length, 0, "dismiss changes nothing");
  assert.equal(profile.getAttribute("data-dismissed"), "true");
  assert.equal(profile.querySelector('[data-action="apply"]'), null);
  assert.ok(h.allText(profile).includes(t("proposal_dismissed")));
  const soul = home.$('#xv1-conversation [data-card="soul_proposal"]');
  soul.querySelector('[data-action="apply"]').click();
  await env.flush();
  const puts = env.callsTo("PUT /v2/soul");
  assert.equal(puts.length, 1);
  assert.deepEqual(h.plain(puts[0].body), { text: 'Be brief. <img src=x onerror="globalThis.pwned=1">' });
  assert.equal(soul.getAttribute("data-applied"), "true");
  assert.ok(h.allText(soul).includes(t("proposal_applied")));
  assert.equal(soul.querySelector('[data-action="apply"]'), null);
});

test("(e) applying a profile proposal sends only the proposed fields to PUT /v2/butler/profile", async () => {
  const home = await boot({ seed: [proposalMessage({ name: null, outward_mode: "always_as_owner" })], routes: { "PUT /v2/butler/profile": () => PROFILE } });
  const { env, t } = home;
  const profile = home.$('#xv1-conversation [data-card="profile_proposal"]');
  assert.ok(h.allText(profile).includes(t("card_profile_outward", { mode: t("outward_always_as_owner") })));
  profile.querySelector('[data-action="apply"]').click();
  await env.flush();
  const puts = env.callsTo("PUT /v2/butler/profile");
  assert.equal(puts.length, 1);
  assert.deepEqual(h.plain(puts[0].body), { outward_mode: "always_as_owner" });
  assert.equal(profile.getAttribute("data-applied"), "true");
  assert.ok(h.allText(profile).includes(t("proposal_applied")));
});

test("(e) a refused proposal keeps the buttons and says why", async () => {
  const home = await boot({ seed: [proposalMessage()], routes: { "PUT /v2/butler/profile": () => h.apiError(409, "conflict", "name taken") } });
  const { env, t } = home;
  const profile = home.$('#xv1-conversation [data-card="profile_proposal"]');
  profile.querySelector('[data-action="apply"]').click();
  await env.flush();
  assert.deepEqual(h.plain(env.callsTo("PUT /v2/butler/profile")[0].body), { name: "Pu" });
  assert.ok(h.allText(profile).includes(t("decision_not_done", { reason: "name taken" })));
  assert.equal(profile.querySelector('[data-action="apply"]').disabled, false);
  assert.equal(profile.getAttribute("data-applied"), null);
});

test("(g) no 'new conversation' or 'clear conversation' anywhere, in either language", async () => {
  const forbidden = /新对话|新会话|清空|new (conversation|chat)|clear (the )?(conversation|chat|history)/i;
  for (const locale of ["zh-CN", "en"]) {
    const home = await boot({ count: 3, seed: [cardMessage()], locale, routes: { "GET /v2/artifacts/:id": () => ARTIFACT } });
    const text = h.allText(home.env.document);
    assert.ok(!forbidden.test(text), locale + ": " + (text.match(forbidden) || [])[0]);
    for (const [key, value] of Object.entries(home.XV1.locales[locale.slice(0, 2)])) assert.ok(!forbidden.test(value), key);
    assert.equal(home.env.calls.filter(c => /clear|\/new\b/.test(c.path)).length, 0);
  }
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
  console.log("conversation behavior passed");
})();
