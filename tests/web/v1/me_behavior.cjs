// 「我」的八个页的真脚本行为（设计稿第 5 节的表、第 6 节验收第 10 条）：每页的请求方法、路径与请求体；
// 魂的恢复默认要二次确认且是唯一写明的命令；用量翻月、设与去掉上限、服务端的拒绝原话；模型密钥提交后哪里都没有明文、
// 概览的密钥提示随之收起；通知只发改了的几项；连接的授权跳转（只认 https 或本站路径）、断开的提醒、正本可撤回、
// 搜索密钥不留、授权回来的说明（含经「更多」转来的）；导出轮询到可下载、离开即停；注销邮箱不对按钮不可用、二次确认、
// 退出登录；记忆只当文字、空白不发 q、改正证实撤回忘掉；页面脚本里没有别的具体命令名。
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const h = require("./harness.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

const PAGES = ["soul", "profile", "usage", "model-key", "notifications", "connections", "account", "memory"];
const ME = { ...h.loadFixture("me"), model_configured: true };
const UNDO = { undo_id: "undo-9", expires_at: "2026-12-31T09:00:00Z" };
const RESULT = (data, undo) => ({ ok: true, data: data || {}, undo: undo === undefined ? UNDO : undo, decision_id: null, reason: null });
const HOME_ROUTES = {
  "GET /v2/conversation/messages": { items: [], next_before: null },
  "GET /v2/stream": () => h.text("", { headers: { "content-type": "text/event-stream" } }),
  "GET /v2/overview": { today: [], waiting: [], in_progress: [], notifications: [] },
  "GET /v2/decisions": { decisions: [] },
  // 第二版的久不回设置（名字页取它定画不画第二版两块）：第一版没有这条，回 404
  "GET /v2/silence/settings": () => h.apiError(404, "not_found"),
  "GET /v2/stage": { events: [], last_seq: 0 },
  "POST /v2/undo/:id": RESULT({}, null),
};

/** 起主壳并打开 url（缺省 /me）；opts.me 覆盖主人资料，opts.routes 增改路由。 */
async function boot(url, opts = {}) {
  const me = { ...ME, ...(opts.me || {}) };
  const env = h.createEnv({ url: url || "/me", routes: { ...HOME_ROUTES, "GET /v2/me": () => me, ...(opts.routes || {}) } });
  envs.push(env);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  await h.startShell(env);
  await env.flush();
  const XV1 = env.window.XV1;
  const page = () => env.document.getElementById("xv1-page");
  return {
    env, XV1, me, t: XV1.i18n.t, page,
    $: sel => page().querySelector(sel),
    $$: sel => page().querySelectorAll(sel),
    text: () => h.allText(page()),
    go: async to => { await XV1.shell.current.navigate(to); await env.flush(); },
  };
}

/** 给控件填值并派发 input / change。 */
function fill(node, value) {
  assert.ok(node, "control exists");
  if (node.type === "checkbox") node.checked = Boolean(value);
  else node.value = value;
  node.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  node.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
}

/** 点一下并等请求回来。 */
async function click(env, node) {
  assert.ok(node, "button exists");
  node.click();
  await env.flush();
}

/** 提交一个表单并等请求回来。 */
async function submit(env, form) {
  assert.ok(form, "form exists");
  form.requestSubmit();
  await env.flush();
}

/** 只取页面发出的某类请求的 {method, path, query, body}（本 realm 的普通值）。 */
function sent(env, key) {
  return env.callsTo(key).map(c => h.plain({ method: c.method, path: c.path, query: c.query, body: c.body }));
}

/** 在一个对象图里找某段字符串（模块状态里留没留着密钥）。 */
function graphHas(value, needle, seen = new Set()) {
  if (typeof value === "string") return value.includes(needle);
  if (!value || (typeof value !== "object" && typeof value !== "function") || seen.has(value)) return false;
  seen.add(value);
  if (value.nodeType) return false; // DOM 另用 allStrings 查
  for (const key of Object.getOwnPropertyNames(value)) {
    let child;
    try { child = value[key]; } catch (err) { continue; }
    if (graphHas(child, needle, seen)) return true;
  }
  return false;
}

test("/me shows the eight pages in order and opens the soul; each page lazy-loads its own script; unknown pages say not found", async () => {
  const me = await boot("/me", { routes: { "GET /v2/soul": h.loadFixture("soul") } });
  const links = me.$$('[data-role="me-pages"] a');
  assert.deepEqual(links.map(a => a.getAttribute("href")), PAGES.map(p => "/me/" + p));
  assert.deepEqual(links.map(a => a.textContent), PAGES.map(p => me.t("me_page_" + p.replace("-", "_"))));
  assert.equal(me.$('[aria-current="page"]').getAttribute("data-page"), "soul");
  assert.ok(me.env.scripts.some(s => s.startsWith("/assets/v1/me/soul.js?v=")));
  const other = await boot("/me/nothing");
  assert.ok(other.text().includes(other.t("page_not_found")));
  assert.ok(!other.env.scripts.some(s => s.includes("/me/nothing")));
});

test("soul: GET shows text and version; save is PUT /v2/soul {text} with undo; reset needs a second confirm and posts the reset command", async () => {
  let soul = h.loadFixture("soul");
  const me = await boot("/me/soul", {
    routes: {
      "GET /v2/soul": () => soul,
      "PUT /v2/soul": req => { soul = { text: req.body.text, version: soul.version + 1, is_default: false }; return { ...soul, undo: UNDO }; },
      "POST /v2/commands/:name": RESULT({ text: "default", version: 3, is_default: true }),
    },
  });
  const area = me.$('textarea[name="text"]');
  assert.equal(area.value, soul.text);
  assert.ok(me.$('[data-role="version"]').textContent.includes(me.t("me_soul_version", { version: 1 })));
  fill(area, "Be brief.");
  await click(me.env, me.$('[data-role="save"]'));
  assert.deepEqual(sent(me.env, "PUT /v2/soul").map(c => c.body), [{ text: "Be brief." }]);
  assert.ok(me.$('[data-role="version"]').textContent.includes(me.t("me_soul_version", { version: 2 })));
  await click(me.env, me.$('[data-role="undo"]'));
  assert.deepEqual(sent(me.env, "POST /v2/undo/:id").map(c => c.path), ["/v2/undo/undo-9"]);
  await click(me.env, me.$('[data-role="reset"]'));
  assert.equal(me.env.callsTo("POST /v2/commands/:name").length, 0, "nothing is sent before the second confirm");
  await click(me.env, me.$('[data-role="confirm-no"]'));
  assert.equal(me.$('[data-role="confirm"]'), null);
  await click(me.env, me.$('[data-role="reset"]'));
  await click(me.env, me.$('[data-role="confirm-yes"]'));
  assert.deepEqual(sent(me.env, "POST /v2/commands/:name").map(c => [c.path, c.body]), [["/v2/commands/steward.reset_soul", { confirm: true }]]);
  me.env.assertNoUnmatched();
});

test("profile: GET /v2/butler/profile fills the name and outward mode; save PUTs only what changed, in the real shape", async () => {
  const profile = h.loadFixture("profile");
  const me = await boot("/me/profile", {
    routes: { "GET /v2/butler/profile": profile, "PUT /v2/butler/profile": req => ({ ...profile, ...req.body, undo: [UNDO] }) },
  });
  assert.equal(me.$('input[name="name"]').value, profile.name);
  const select = me.$('select[name="outward_mode"]');
  assert.deepEqual(select.querySelectorAll("option").map(o => o.getAttribute("value")),
    ["owner_confirmed_as_owner;grant_as_butler", "always_as_owner", "always_as_butler"]);
  assert.equal(select.value, profile.outward_mode);
  assert.equal(me.$('input[name="public_name"]'), null, "no free-text public name: the server takes outward_mode");
  await click(me.env, me.$('[data-role="save"]'));
  assert.equal(me.env.callsTo("PUT /v2/butler/profile").length, 0, "nothing changed, nothing sent");
  assert.ok(me.text().includes(me.t("me_profile_unchanged")));
  fill(me.$('input[name="name"]'), " Pu ");
  await click(me.env, me.$('[data-role="save"]'));
  fill(select, "always_as_butler");
  await click(me.env, me.$('[data-role="save"]'));
  assert.deepEqual(sent(me.env, "PUT /v2/butler/profile").map(c => c.body), [{ name: "Pu" }, { outward_mode: "always_as_butler" }]);
  assert.ok(me.text().includes(me.t("me_saved")));
  assert.ok(me.$('[data-role="undo"]'), "undo offered for the change");
  fill(me.$('input[name="name"]'), "  ");
  await click(me.env, me.$('[data-role="save"]'));
  assert.equal(me.env.callsTo("PUT /v2/butler/profile").length, 2, "empty name is not sent");
  me.env.assertNoUnmatched();
});

test("usage: GET /v2/usage with the month from the address, month switching, set and remove the cap, server refusals shown verbatim", async () => {
  const usage = h.loadFixture("usage");
  let capReply = req => ({ cap: { amount: String(req.body.amount), unit: req.body.unit, near_ratio: "0.8" }, undo: UNDO });
  const me = await boot("/me/usage?month=2026-12", {
    routes: { "GET /v2/usage": req => ({ ...usage, month: req.query.month || usage.month }), "PUT /v2/usage/cap": req => capReply(req) },
  });
  assert.deepEqual(sent(me.env, "GET /v2/usage")[0].query, { month: "2026-12" });
  assert.equal(me.$('[data-role="month"]').textContent, "2026-12");
  assert.ok(me.$('[data-role="totals"]').textContent.includes("16.42"), "amounts are shown as the server's strings");
  await click(me.env, me.$('[data-role="prev-month"]'));
  await click(me.env, me.$('[data-role="prev-month"]'));
  await click(me.env, me.$('[data-role="next-month"]'));
  assert.deepEqual(sent(me.env, "GET /v2/usage").map(c => c.query.month), ["2026-12", "2026-11", "2026-10", "2026-11"]);
  fill(me.$('input[name="amount"]'), "30");
  fill(me.$('select[name="unit"]'), "usd");
  await submit(me.env, me.$('[data-role="cap-form"]'));
  fill(me.$('input[name="amount"]'), "30");
  fill(me.$('input[name="near_ratio"]'), "0.5");
  await submit(me.env, me.$('[data-role="cap-form"]'));
  await click(me.env, me.$('[data-role="remove-cap"]'));
  assert.deepEqual(sent(me.env, "PUT /v2/usage/cap").map(c => c.body), [
    { amount: 30, unit: "usd" }, { amount: 30, unit: "usd", near_ratio: 0.5 }, { amount: null, unit: "usd" },
  ]);
  assert.ok(me.$('[data-role="undo"]'), "the cap change can be undone");
  capReply = () => h.apiError(422, "invalid_cap", "amount must be > 0");
  fill(me.$('input[name="amount"]'), "-1");
  await submit(me.env, me.$('[data-role="cap-form"]'));
  assert.ok(me.text().includes("amount must be > 0"));
  capReply = () => h.apiError(409, "cap_refused", "the model has no price in USD");
  fill(me.$('input[name="amount"]'), "5");
  await submit(me.env, me.$('[data-role="cap-form"]'));
  assert.ok(me.text().includes("the model has no price in USD"));
  me.env.assertNoUnmatched();
});

test("model key: PUT /v2/models/key; afterwards the plaintext is nowhere (DOM, values, state, storage) and the overview banner goes away", async () => {
  const SECRET = "sk-very-secret-key-7f3a9c";
  const state = { configured: false };
  const provider = () => (state.configured
    ? { configured: true, provider: "openai", display_name: "OpenAI", models: { fast: "gpt-4.1-mini" }, supports_web_search: true, key_hint: "sk-…9c", base_url_host: null }
    : h.loadFixture("provider"));
  let reply = () => { state.configured = true; return { ...provider(), undo: UNDO }; };
  const me = await boot("/", {
    me: { model_configured: false },
    routes: { "GET /v2/models/provider": provider, "PUT /v2/models/key": req => reply(req) },
  });
  me.env.route("GET /v2/me", () => ({ ...ME, model_configured: state.configured }));
  assert.ok(me.env.document.querySelector('#xv1-overview [data-role="model-key-banner"]'));
  await me.go("/me/model-key");
  assert.ok(me.text().includes(me.t("me_key_not_configured")));
  // 先试一把无效的：说「密钥无效」，原文同样不留
  reply = () => h.apiError(422, "key_invalid", "the key was rejected by the provider");
  fill(me.$('input[name="api_key"]'), SECRET + "-bad");
  await submit(me.env, me.$('[data-role="key-form"]'));
  assert.ok(me.text().includes(me.t("me_key_invalid")));
  assert.equal(me.$('input[name="api_key"]').value, "");
  reply = () => { state.configured = true; return { ...provider(), undo: UNDO }; };
  fill(me.$('input[name="api_key"]'), SECRET);
  await submit(me.env, me.$('[data-role="key-form"]'));
  assert.deepEqual(sent(me.env, "PUT /v2/models/key").map(c => c.body), [
    { provider: "openai", api_key: SECRET + "-bad" }, { provider: "openai", api_key: SECRET },
  ]);
  assert.equal(me.$('input[name="api_key"]').value, "");
  assert.ok(!h.allStrings(me.env.document).includes(SECRET), "no DOM node, attribute or value holds the key");
  assert.ok(![...me.env.storage.values()].some(v => v.includes(SECRET)), "localStorage");
  assert.equal(me.env.window.sessionStorage.length, 0, "sessionStorage");
  assert.ok(!graphHas(me.XV1, SECRET), "no module state holds the key");
  assert.ok(me.$('[data-role="key-hint"]').textContent.includes("sk-…9c"));
  assert.ok(me.$('[data-role="undo"]'));
  assert.equal(me.env.callsTo("GET /v2/me").length, 2, "me is fetched again after the key is saved");
  assert.equal(me.env.document.querySelector('#xv1-overview [data-role="model-key-banner"]'), null, "the overview banner is gone");
  for (const [code, status] of [["base_url_refused", 422], ["provider_unavailable", 503], ["call_denied", 409]]) {
    reply = () => h.apiError(status, code, "refused: " + code);
    fill(me.$('input[name="api_key"]'), SECRET);
    await submit(me.env, me.$('[data-role="key-form"]'));
    assert.ok(me.text().includes("refused: " + code) && me.text().includes(code), code);
  }
  assert.ok(!h.allStrings(me.env.document).includes(SECRET));
  me.env.assertNoUnmatched();
});

test("notifications: toggles only when available; PUT sends only the changed fields; server refusals shown", async () => {
  const settings = h.loadFixture("notifications").settings;
  let reply = req => ({ ...settings, ...req.body, undo: UNDO });
  const me = await boot("/me/notifications", {
    routes: { "GET /v2/notifications/settings": settings, "PUT /v2/notifications/settings": req => reply(req) },
  });
  assert.equal(me.$('input[name="brief_time"]').value, "08:00");
  assert.equal(me.$('[data-field="email_enabled"]').hidden, false);
  assert.equal(me.$('[data-field="self_message_enabled"]').hidden, true, "Feishu toggle is hidden while unavailable");
  await submit(me.env, me.$('[data-role="notify-form"]'));
  assert.equal(me.env.callsTo("PUT /v2/notifications/settings").length, 0, "nothing changed, nothing sent");
  fill(me.$('input[name="daily_limit"]'), "5");
  fill(me.$('input[name="quiet_start"]'), "23:00");
  fill(me.$('input[name="email_enabled"]'), false);
  await submit(me.env, me.$('[data-role="notify-form"]'));
  assert.deepEqual(sent(me.env, "PUT /v2/notifications/settings").map(c => c.body), [{ quiet_start: "23:00", daily_limit: 5, email_enabled: false }]);
  assert.ok(me.$('[data-role="undo"]'));
  reply = () => h.apiError(422, "invalid_settings", "daily_limit must be 0..20");
  fill(me.$('input[name="daily_limit"]'), "50");
  await submit(me.env, me.$('[data-role="notify-form"]'));
  assert.ok(me.text().includes("daily_limit must be 0..20"));
  me.env.assertNoUnmatched();
});

test("connections: list, connect goes to authorize_url (https or same-origin only), disconnect shows the notice, primary with undo, search key not kept", async () => {
  const data = h.loadFixture("connections");
  let authorize = "/v2/connections/google/callback?code=mock&state=cst-1";
  const me = await boot("/me/connections", {
    routes: {
      "GET /v2/connections": () => data,
      "POST /v2/connections/:provider/start": req => RESULT(req.params.provider.startsWith("search") ? { enabled: true, provider: req.params.provider } : { authorize_url: authorize }, req.params.provider.startsWith("search") ? UNDO : null),
      "DELETE /v2/connections/:id": RESULT({ provider: "feishu", revoked: false, notice: "remove it in Feishu yourself" }, null),
      "PUT /v2/connections/primary": req => RESULT({ ...req.body, previous: null }),
    },
  });
  assert.deepEqual(me.$$("[data-connection]").map(n => n.getAttribute("data-connection")), ["conn-g1", "conn-f1"]);
  assert.ok(me.$('[data-connection="conn-f1"] [data-role="reconnect"]'), "needs_reauth offers reconnecting");
  await click(me.env, me.$('[data-role="connect-google"]'));
  assert.deepEqual(sent(me.env, "POST /v2/connections/:provider/start").map(c => [c.path, c.body]), [["/v2/connections/google/start", null]]);
  assert.deepEqual(me.env.pageLoads.map(p => p.url), ["http://xuanpu.test" + authorize]);
  for (const bad of ["javascript:alert(1)", "http://evil.example/x", "//evil.example/x", "/\\evil"]) {
    authorize = bad;
    await click(me.env, me.$('[data-role="connect-feishu"]'));
    assert.equal(me.env.pageLoads.length, 1, bad);
    assert.ok(me.text().includes(me.t("me_conn_bad_url")), bad);
  }
  authorize = "https://accounts.example.com/o/oauth2?state=1";
  await click(me.env, me.$('[data-role="connect-feishu"]'));
  assert.equal(me.env.pageLoads[1].url, authorize);
  await click(me.env, me.$('[data-connection="conn-f1"] [data-role="disconnect"]'));
  assert.equal(me.env.callsTo("DELETE /v2/connections/:id").length, 0, "disconnect asks first");
  await click(me.env, me.$('[data-connection="conn-f1"] [data-role="confirm-yes"]'));
  assert.deepEqual(sent(me.env, "DELETE /v2/connections/:id").map(c => c.path), ["/v2/connections/conn-f1"]);
  assert.ok(me.text().includes("remove it in Feishu yourself"));
  fill(me.$('select[name="primary_todo"]'), "conn-f1");
  await me.env.flush();
  fill(me.$('select[name="primary_calendar"]'), "");
  await me.env.flush();
  assert.deepEqual(sent(me.env, "PUT /v2/connections/primary").map(c => c.body), [{ kind: "todo", connection_id: "conn-f1" }, { kind: "calendar", connection_id: null }]);
  assert.ok(me.$('[data-role="undo"]'));
  await click(me.env, me.$('[data-role="search-model"]'));
  const KEY = "search-secret-123456";
  fill(me.$('[data-role="search-key-form"] input[name="api_key"]'), KEY);
  await submit(me.env, me.$('[data-role="search-key-form"]'));
  assert.deepEqual(sent(me.env, "POST /v2/connections/:provider/start").slice(-2).map(c => [c.path, c.body]), [
    ["/v2/connections/search-model/start", null], ["/v2/connections/search-key/start", { api_key: KEY }],
  ]);
  assert.equal(me.$('[data-role="search-key-form"] input[name="api_key"]').value, "");
  assert.ok(!h.allStrings(me.env.document).includes(KEY));
  assert.ok(!graphHas(me.XV1, KEY));
  me.env.assertNoUnmatched();
});

test("connections callback: /more/connections?status=… forwards to /me/connections, says what happened and offers the primary choice", async () => {
  const data = h.loadFixture("connections");
  const me = await boot("/more/connections?status=connected&connection=conn-f1&ask_primary=calendar,todo", {
    routes: { "GET /v2/connections": () => data, "PUT /v2/connections/primary": req => RESULT({ ...req.body, previous: "conn-g1" }) },
  });
  assert.equal(me.env.location.pathname, "/me/connections");
  assert.equal(new URLSearchParams(me.env.location.search).get("ask_primary"), "calendar,todo");
  assert.equal(me.env.history.length, 1, "the forward does not add a history entry");
  assert.equal(me.env.callsTo("GET /v2/forms").length, 0);
  const box = me.$('[data-role="callback"]');
  assert.ok(h.allText(box).includes(me.t("me_conn_connected", { name: me.t("me_conn_provider_feishu") })));
  await click(me.env, box.querySelector('[data-role="ask-primary-calendar"]'));
  assert.deepEqual(sent(me.env, "PUT /v2/connections/primary").map(c => c.body), [{ kind: "calendar", connection_id: "conn-f1" }]);
  assert.ok(me.$('[data-role="ask-primary-todo"]'));
  const failed = await boot("/me/connections?status=error&reason=denied", { routes: { "GET /v2/connections": () => data } });
  assert.ok(h.allText(failed.$('[data-role="callback"]')).includes(failed.t("me_conn_error_denied")));
  const odd = await boot("/me/connections?status=error&reason=<b>x</b>", { routes: { "GET /v2/connections": () => data } });
  assert.ok(h.allText(odd.$('[data-role="callback"]')).includes(odd.t("me_conn_error_failed")));
  // 没有 status 的 /more/connections 照常是「更多」的连接栏
  const more = await boot("/more/connections", { routes: { "GET /v2/forms": { forms: [] } } });
  assert.equal(more.env.location.pathname, "/more/connections");
});

test("account: export polls with the injected clock until ready, then links the download; leaving the page stops polling", async () => {
  let polls = 0;
  const me = await boot("/me/account", {
    routes: {
      "POST /v2/me/export": h.json({ export_id: "exp-1" }, { status: 202 }),
      "GET /v2/me/export/:id": () => ({ export_id: "exp-1", status: ["queued", "running", "ready"][Math.min(polls++, 2)] }),
      "GET /v2/soul": h.loadFixture("soul"),
    },
  });
  await click(me.env, me.$('[data-role="export"]'));
  assert.equal(me.env.callsTo("GET /v2/me/export/:id").length, 1);
  assert.equal(me.$('[data-role="export-download"]'), null);
  await me.env.tick(2000);
  await me.env.tick(2000);
  assert.deepEqual(sent(me.env, "GET /v2/me/export/:id").map(c => c.path), Array(3).fill("/v2/me/export/exp-1"));
  assert.equal(me.$('[data-role="export-download"]').getAttribute("href"), "/v2/me/export/exp-1?download=1");
  await me.env.tick(10000);
  assert.equal(me.env.callsTo("GET /v2/me/export/:id").length, 3, "no polling after ready");
  polls = 0;
  await click(me.env, me.$('[data-role="export"]'));
  assert.equal(me.env.callsTo("GET /v2/me/export/:id").length, 4);
  await me.go("/me/soul");
  await me.env.tick(10000);
  assert.equal(me.env.callsTo("GET /v2/me/export/:id").length, 4, "polling stops when the page is left");
  me.env.assertNoUnmatched();
});

test("account: delete stays disabled until the own email is typed; confirms twice; posts email_confirmation; 400 shown; logout", async () => {
  let reply = h.json({ status: "erasing" }, { status: 202 });
  const me = await boot("/me/account", {
    routes: { "POST /v2/me/delete": () => reply, "POST /v2/auth/logout": h.text(null, { status: 204 }) },
  });
  const button = me.$('[data-role="delete"]');
  const email = me.$('input[name="email_confirmation"]');
  assert.equal(button.disabled, true);
  fill(email, "someone@example.com");
  assert.equal(button.disabled, true, "wrong email keeps it disabled");
  await click(me.env, button);
  assert.equal(me.$('[data-role="confirm"]'), null);
  fill(email, "  LIN.ZHOU@example.com ");
  assert.equal(button.disabled, false, "case and spaces do not matter");
  reply = h.apiError(400, "invalid_request", "sign in again within 10 minutes first");
  await click(me.env, button);
  assert.equal(me.env.callsTo("POST /v2/me/delete").length, 0, "the first click only asks");
  await click(me.env, me.$('[data-role="confirm-yes"]'));
  assert.deepEqual(sent(me.env, "POST /v2/me/delete").map(c => c.body), [{ email_confirmation: "LIN.ZHOU@example.com" }]);
  assert.ok(me.text().includes("sign in again within 10 minutes first"));
  assert.deepEqual(me.env.pageLoads, []);
  reply = h.json({ status: "erasing" }, { status: 202 });
  me.env.storage.set("xv1.overview.left_at", "2026-12-01T00:00:00Z");
  me.env.storage.set("xv1.stage.skin_prefs", "{}");
  await click(me.env, button);
  await click(me.env, me.$('[data-role="confirm-yes"]'));
  assert.deepEqual(me.env.pageLoads.map(p => p.url), ["http://xuanpu.test/login"]);
  assert.deepEqual([...me.env.storage.keys()].filter(k => k.startsWith("xv1.")), [], "delete clears the page's local keys");
  // 先进首页（概览、舞台挂上，它们会在离开页面时写本机存储），再去「我 · 账号」退出
  const out = await boot("/", { routes: { "POST /v2/auth/logout": h.text(null, { status: 204 }) } });
  await out.go("/me/account");
  out.env.storage.set("xv1.overview.left_at", "2026-12-01T00:00:00Z");
  out.env.storage.set("xv1.stage.skin_prefs", "{}");
  await click(out.env, out.$('[data-role="logout"]'));
  assert.deepEqual([...out.env.storage.keys()].filter(k => k.startsWith("xv1.")), [], "logout clears the page's local keys");
  out.env.window.dispatchEvent(new h.FakeEvent("pagehide"));
  assert.deepEqual([...out.env.storage.keys()].filter(k => k.startsWith("xv1.")), [], "leaving the page does not write them back");
  assert.equal(out.env.callsTo("POST /v2/auth/logout").length, 1);
  assert.deepEqual(out.env.pageLoads.map(p => p.url), ["http://xuanpu.test/login"]);
});

test("memory: subject=self by default, blank q never sent, values only as text, edit / verify / retract / forget with undo", async () => {
  const data = h.loadFixture("memory");
  data.assertions[0].value = "<img src=x onerror=alert(1)>";
  const me = await boot("/me/memory", {
    routes: {
      "GET /v2/memory": req => ({ assertions: req.query.q ? data.assertions.filter(a => a.value.includes(req.query.q)) : data.assertions.filter(a => a.subject === "self") }),
      "PATCH /v2/memory/:id": req => RESULT({ id: req.params.id }),
      "DELETE /v2/memory/:id": RESULT({ forgotten: true }, null),
    },
  });
  assert.deepEqual(sent(me.env, "GET /v2/memory")[0].query, { subject: "self" });
  assert.deepEqual(me.$$("[data-assertion]").map(n => n.getAttribute("data-assertion")), ["asr-1", "asr-3"]);
  assert.equal(me.page().querySelector("img"), null, "a value is text, never markup");
  assert.ok(me.text().includes("<img src=x onerror=alert(1)>"));
  assert.ok(me.text().includes(me.t("me_memory_provenance_owner_said")));
  fill(me.$('input[name="q"]'), "   ");
  await submit(me.env, me.$('[data-role="memory-search"]'));
  assert.deepEqual(sent(me.env, "GET /v2/memory")[1].query, { subject: "self" }, "blank q is not sent");
  fill(me.$('input[name="q"]'), " 导师 ");
  await submit(me.env, me.$('[data-role="memory-search"]'));
  assert.deepEqual(sent(me.env, "GET /v2/memory")[2].query, { q: "导师" });
  const inferred = me.$('[data-assertion="asr-2"]');
  assert.ok(inferred.querySelector('[data-role="verify"]'), "inferred ones can be confirmed");
  await click(me.env, inferred.querySelector('[data-role="verify"]'));
  await click(me.env, me.$('[data-assertion="asr-2"] [data-role="retract"]'));
  await click(me.env, me.$('[data-assertion="asr-2"] [data-role="edit"]'));
  fill(me.$('[data-assertion="asr-2"] input[name="value"]'), "advisor");
  await submit(me.env, me.$('[data-assertion="asr-2"] [data-role="edit-form"]'));
  assert.deepEqual(sent(me.env, "PATCH /v2/memory/:id").map(c => [c.path, c.body]), [
    ["/v2/memory/asr-2", { state: "verified" }], ["/v2/memory/asr-2", { state: "retracted" }], ["/v2/memory/asr-2", { value: "advisor" }],
  ]);
  assert.ok(me.$('[data-role="undo"]'), "a change can be undone");
  await click(me.env, me.$('[data-role="undo"]'));
  assert.equal(me.env.callsTo("POST /v2/undo/:id").length, 1);
  await click(me.env, me.$('[data-assertion="asr-2"] [data-role="forget"]'));
  assert.equal(me.env.callsTo("DELETE /v2/memory/:id").length, 0, "forget asks first");
  await click(me.env, me.$('[data-assertion="asr-2"] [data-role="confirm-yes"]'));
  assert.deepEqual(sent(me.env, "DELETE /v2/memory/:id").map(c => c.path), ["/v2/memory/asr-2"]);
  assert.equal(me.$('[data-role="undo"]'), null, "forgetting cannot be undone");
  me.env.assertNoUnmatched();
});

test("a page whose data cannot be loaded says so", async () => {
  const me = await boot("/me/profile", { routes: { "GET /v2/butler/profile": h.apiError(503, "unavailable", "try later") } });
  assert.ok(me.text().includes(me.t("me_load_failed")));
  assert.ok(me.text().includes("try later"));
});

test("static: me/ scripts name no command or query except the soul's reset, which only soul.js names", () => {
  const names = new Set();
  for (const name of ["forms.zh", "forms.en"]) {
    for (const f of h.loadFixture(name).forms) { names.add(f.command); if (f.list_query) names.add(f.list_query); }
  }
  for (const q of Object.keys(h.loadFixture("queries"))) names.add(q);
  const dir = path.join(h.STATIC_DIR, "v1", "me");
  const files = fs.readdirSync(dir).filter(f => f.endsWith(".js"));
  assert.deepEqual(files.sort(), ["index.js", ...PAGES.map(p => p + ".js")].sort());
  for (const file of files) {
    const source = fs.readFileSync(path.join(dir, file), "utf8");
    for (const name of names) {
      if (name === "steward.reset_soul" && file === "soul.js") continue;
      assert.ok(!source.includes(name), file + " mentions " + name);
    }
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
  await new Promise(r => setImmediate(r));
  if (unhandled.length) { console.error("unhandled rejections", unhandled); process.exit(1); }
  console.log("me behavior passed");
})();
