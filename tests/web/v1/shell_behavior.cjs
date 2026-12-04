// 第一版主壳的真脚本行为：语言选择、请求头与错误信封、401 转登录、路由与按需加载、首页四个挂载点、拒绝被嵌入、自动启动；
// 页面挂载出错的兜底、坏 JSON、登录后回原路径的地址校验，以及测试夹具自身（allStrings、事件可取消、未匹配请求）。
// 每个用例结束时检查：没有发出没人接的请求（env.assertNoUnmatched），没有没人接的 Promise 拒绝。
"use strict";
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const h = require("./harness.cjs");

// 首页对话与事件流（Task 4 起首页挂对话与输入）：空对话、立即结束的流
const HOME_ROUTES = {
  "GET /v2/conversation/messages": { items: [], next_before: null },
  "GET /v2/stream": () => h.text("", { headers: { "content-type": "text/event-stream" } }),
  // 首页概览（Task 5 起首页挂概览）：四块都空
  "GET /v2/overview": { today: [], waiting: [], in_progress: [], notifications: [] },
  "GET /v2/decisions": { decisions: [] },
  // 首页舞台（Task 6 起首页挂舞台）：没有事件
  "GET /v2/stage": { events: [], last_seq: 0 },
  // 「更多」（Task 8 起按表单生成）：没有表单
  "GET /v2/forms": { forms: [] },
  "GET /v2/usage": () => h.loadFixture("usage"),
};
const ME = {
  owner_id: "owner-1", email: "owner@example.com", display_name: "Owner", locale: "zh-CN", timezone: "Asia/Shanghai",
  model_configured: true, login_methods: ["email"], preferences: { skin: "courtyard", tianyan: false },
};

/** 建环境、装 index.html 骨架、跑首屏脚本。 */
function boot(opts = {}) {
  const env = h.createEnv({ ...opts, routes: { ...HOME_ROUTES, "GET /v2/me": () => ME, ...(opts.routes || {}) } });
  envs.push(env);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  return env;
}
const $ = (env, sel) => env.document.querySelector(sel);
const fingerprint = rel => crypto.createHash("sha256").update(fs.readFileSync(path.join(h.STATIC_DIR, "v1", rel))).digest("hex").slice(0, 16);

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("pickLocale: me first, then browser, else en", () => {
  const { i18n } = boot().window.XV1;
  assert.equal(i18n.pickLocale({ locale: "zh-CN" }, "en-US"), "zh");
  assert.equal(i18n.pickLocale({ locale: "en-GB" }, "zh-CN"), "en");
  assert.equal(i18n.pickLocale(null, "zh-TW"), "zh");
  assert.equal(i18n.pickLocale({ locale: null }, "en-US"), "en");
  assert.equal(i18n.pickLocale({ locale: "fr-FR" }, "de-DE"), "en");
  assert.equal(i18n.pickLocale({}, undefined), "en");
});

test("t interpolates and throws on missing key or param", () => {
  const { i18n, locales } = boot().window.XV1;
  i18n.setLocale("zh");
  assert.equal(i18n.t("brand"), locales.zh.brand);
  locales.zh.__probe = "{a}-{b}";
  assert.equal(i18n.t("__probe", { a: 1, b: "x" }), "1-x");
  assert.throws(() => i18n.t("__probe", { a: 1 }), /b/);
  assert.throws(() => i18n.t("no_such_key"), /no_such_key/);
  i18n.setLocale("en");
  assert.equal(i18n.t("brand"), locales.en.brand);
  assert.throws(() => i18n.setLocale("fr"), /fr/);
});

test("formatDateTime uses the owner's timezone", () => {
  const { i18n } = boot().window.XV1;
  assert.match(i18n.formatDateTime("2026-12-01T01:00:00Z", "Asia/Shanghai", "en"), /9:00/);
  assert.match(i18n.formatDateTime("2026-12-01T01:00:00Z", "America/New_York", "en"), /8:00/);
  assert.match(i18n.formatDateTime("2026-12-01T01:00:00Z", "UTC", "zh"), /2026/);
  assert.throws(() => i18n.formatDateTime("not a date", "UTC", "en"), /not a date/);
});

test("start picks me.locale over the browser, sets lang, draws the top bar", async () => {
  const env = boot({ language: "en-US" });
  const shell = await h.startShell(env);
  const { locales } = env.window.XV1;
  assert.equal(shell.locale, "zh");
  assert.equal(env.document.documentElement.getAttribute("lang"), "zh-CN");
  assert.equal(env.document.title, locales.zh.brand);
  assert.equal($(env, "#xv1-topbar .xv1-brand").textContent, locales.zh.brand);
  assert.equal($(env, '#xv1-topbar a[href="/more"]').textContent, locales.zh.nav_more);
  assert.equal($(env, '#xv1-topbar a[href="/me"]').textContent, locales.zh.nav_me);
  const badge = $(env, '#xv1-topbar [data-role="notify-count"]');
  assert.ok(badge && badge.hidden, "notification badge placeholder is hidden until overview sets it");
  assert.equal($(env, "#xv1-home").hidden, false);
  assert.equal($(env, "#xv1-page").hidden, true);
  for (const part of ["stage", "overview", "conversation", "composer"]) assert.ok($(env, "#xv1-" + part).childNodes.length > 0, part + " is mounted");
  assert.deepEqual(env.unmatched, []);
});

test("browser language decides when me has no locale; unknown falls back to en", async () => {
  const zh = boot({ language: "zh-TW", routes: { "GET /v2/me": () => ({ ...ME, locale: null }) } });
  assert.equal((await h.startShell(zh)).locale, "zh");
  const en = boot({ language: "de-DE", routes: { "GET /v2/me": () => ({ ...ME, locale: "fr" }) } });
  assert.equal((await h.startShell(en)).locale, "en");
  assert.equal(en.document.documentElement.getAttribute("lang"), "en");
  assert.equal($(en, "#xv1-topbar .xv1-brand").textContent, en.window.XV1.locales.en.brand);
});

test("requests carry X-Requested-By, Accept-Language and same-origin credentials", async () => {
  const env = boot({ language: "en-US", routes: { "GET /v2/me": () => ME, "GET /v2/overview": () => ({ ok: 1 }) } });
  const shell = await h.startShell(env);
  const [first] = env.callsTo("GET /v2/me");
  assert.equal(first.headers["x-requested-by"], "xuanpu", "the exact value the server's CSRF check requires");
  assert.equal(first.headers["accept-language"], "en", "before /v2/me answers, the browser language is used");
  assert.equal(first.credentials, "same-origin");
  assert.deepEqual(await shell.api.get("/v2/overview", { after: 3, q: "a b", skip: null }), { ok: 1 });
  // 首页概览挂载时自己也取过一次（不带参数）；这里看的是带参数的那次
  const later = env.callsTo("GET /v2/overview").find(c => c.query.after === "3");
  assert.equal(later.headers["accept-language"], "zh-CN");
  assert.deepEqual(later.query, { after: "3", q: "a b" });
});

test("api: JSON and FormData bodies, 204, error envelope and non-JSON errors", async () => {
  const env = boot({ routes: {
    "POST /v2/commands/:name": req => ({ name: req.params.name, body: req.body }),
    "PUT /v2/soul": h.text(null, { status: 204 }),
    "POST /v2/undo/:id": h.apiError(409, "undo_expired", "expired"),
    "GET /v2/boom": h.text("upstream died", { status: 502 }),
  } });
  const XV1 = env.window.XV1;
  const api = XV1.api.create({ fetch: env.window.fetch, locale: "en", onUnauthorized: () => assert.fail("not 401") });
  const sent = await api.post("/v2/commands/todo.add", { title: "x" }, { headers: { "Idempotency-Key": "k1" } });
  assert.deepEqual(sent, { name: "todo.add", body: { title: "x" } });
  const call = env.callsTo("POST /v2/commands/:name")[0];
  assert.equal(call.headers["content-type"], "application/json");
  assert.equal(call.headers["idempotency-key"], "k1");
  const form = new env.window.FormData();
  form.append("text", "hello");
  await api.form("/v2/commands/file.add", form);
  const formCall = env.callsTo("POST /v2/commands/:name")[1];
  assert.ok(formCall.body instanceof FormData);
  assert.equal(formCall.headers["content-type"], undefined, "the browser sets the multipart boundary itself");
  assert.equal(await api.put("/v2/soul", { text: "t" }), null);
  await assert.rejects(api.post("/v2/undo/u1"), err => err instanceof XV1.ApiError && err.status === 409 && err.code === "undo_expired" && err.message === "expired");
  await assert.rejects(api.get("/v2/boom"), err => err.status === 502 && err.code === "http_502");
});

test("401 sends the owner to /login without a full page load", async () => {
  const env = boot({ url: "/", language: "zh-CN", routes: { "GET /v2/me": h.apiError(401, "unauthenticated", "login") } });
  const shell = await h.startShell(env);
  assert.equal(env.location.pathname, "/login");
  assert.deepEqual(env.pageLoads, []);
  assert.equal(shell.me, null);
  assert.equal(shell.locale, "zh");
  assert.equal($(env, "#xv1-home").hidden, true);
  assert.equal($(env, "#xv1-page").hidden, false);
  assert.equal(env.callsTo("GET /v2/me").length, 1);
});

test("401 on the login or signup page does not redirect again", async () => {
  for (const url of ["/login", "/signup", "/setup", "/verify-email", "/reset-password"]) {
    let redirected = 0;
    const env = boot({ url, routes: { "GET /v2/me": h.apiError(401, "unauthenticated", "login") } });
    const api = env.window.XV1.api.create({ fetch: env.window.fetch, locale: "en", location: env.location, onUnauthorized: () => { redirected += 1; } });
    await assert.rejects(api.get("/v2/me"), err => err.status === 401);
    assert.equal(redirected, 0, url);
    await h.startShell(env);
    assert.equal(env.location.pathname, url);
    assert.equal(env.history.length, 1);
  }
});

test("/more/todos lazily loads more.js by its manifest fingerprint and mounts the page", async () => {
  const env = boot({ url: "/more/todos" });
  await h.startShell(env);
  // more.js 再按需拉表单渲染脚本 forms.js
  assert.deepEqual(env.scripts, ["/assets/v1/more.js?v=" + fingerprint("more.js"), "/assets/v1/forms.js?v=" + fingerprint("forms.js")]);
  assert.equal($(env, "#xv1-home").hidden, true);
  assert.equal($(env, "#xv1-page").hidden, false);
  assert.ok(h.allText($(env, "#xv1-page")).includes(env.window.XV1.locales.zh.more_title));
  // 换成探针页，确认契约（deps 的形状）与已加载的脚本不再重复加载
  const seen = [];
  env.window.XV1.pages.more = { mount: (el, deps) => { seen.push({ el, deps }); } };
  const shell = env.window.XV1.shell.current;
  await shell.navigate("/more/files");
  await env.flush();
  assert.equal(env.scripts.length, 2);
  assert.equal(seen.length, 1);
  const { el, deps } = seen[0];
  assert.equal(el, $(env, "#xv1-page"));
  assert.deepEqual(h.plain(deps.route.rest), ["files"]);
  assert.equal(deps.route.name, "more");
  assert.equal(deps.me.owner_id, "owner-1");
  for (const key of ["api", "t", "navigate", "badge", "formatDateTime"]) assert.ok(deps[key], key);
  assert.equal(deps.t("nav_me"), env.window.XV1.locales.zh.nav_me);
  assert.equal(env.location.pathname, "/more/files");
});

test("/me/usage loads me/index.js, which then loads me/usage.js", async () => {
  const env = boot({ url: "/me/usage" });
  await h.startShell(env);
  assert.deepEqual(env.scripts, ["/assets/v1/me/index.js?v=" + fingerprint("me/index.js"), "/assets/v1/me/usage.js?v=" + fingerprint("me/usage.js")]);
  assert.ok(h.allText($(env, "#xv1-page")).includes(env.window.XV1.locales.zh.me_title));
});

test("top bar links navigate in place; back returns home without remounting home modules", async () => {
  const env = boot();
  const mounts = [];
  env.window.XV1.home = { overview: { mount: (el, deps) => { mounts.push({ el, deps }); } } };
  await h.startShell(env);
  assert.equal(mounts.length, 1);
  assert.equal(mounts[0].el, $(env, "#xv1-overview"));
  assert.equal(mounts[0].deps.route.name, "home");
  assert.equal($(env, "#xv1-stage").childNodes.length, 0, "absent modules leave the mount point empty");
  $(env, '#xv1-topbar a[href="/more"]').click();
  await env.flush();
  assert.deepEqual(env.pageLoads, []);
  assert.equal(env.location.pathname, "/more");
  assert.ok(env.scripts[0].startsWith("/assets/v1/more.js?v="));
  assert.equal($(env, "#xv1-home").hidden, true);
  env.history.back();
  await env.flush();
  assert.equal(env.location.pathname, "/");
  assert.equal($(env, "#xv1-home").hidden, false);
  assert.equal($(env, "#xv1-page").hidden, true);
  assert.equal(mounts.length, 1);
});

test("unknown path shows not-found; a failing lazy load is reported, not swallowed", async () => {
  const env = boot({ url: "/nowhere" });
  await h.startShell(env);
  assert.ok(h.allText($(env, "#xv1-page")).includes(env.window.XV1.locales.zh.page_not_found));
  const loader = env.window.XV1.loader.create({ document: env.document });
  await assert.rejects(loader.load("missing.js"), /missing\.js/);
  const broken = env.window.XV1.loader.create({ document: env.document, manifest: { "gone.js": "0000000000000000" } });
  await assert.rejects(broken.load("gone.js"), /gone\.js/);
});

test("embedded in a frame: refuse to render and make no request", async () => {
  const env = boot({ embedded: true, language: "zh-CN" });
  await h.startShell(env);
  assert.deepEqual(env.calls, []);
  assert.equal(h.allText(env.document.body).trim(), env.window.XV1.locales.zh.embedded_refused);
});

test("autostart on DOMContentLoaded in a real page load", async () => {
  const env = h.createEnv({ routes: { ...HOME_ROUTES, "GET /v2/me": () => ME } });
  env.loadPage("v1/index.html");
  env.document.readyState = "loading";
  env.run(h.coreScripts());
  assert.equal(env.calls.length, 0);
  env.document.readyState = "interactive";
  env.document.dispatchEvent(new h.FakeEvent("DOMContentLoaded"));
  await env.flush();
  assert.equal(env.callsTo("GET /v2/me").length, 1);
  assert.equal($(env, "#xv1-topbar .xv1-brand").textContent, env.window.XV1.locales.zh.brand);
});

test("a page whose mount throws or rejects shows page_load_failed and logs; links and back keep working", async () => {
  const env = boot({ url: "/more" });
  const shell = await h.startShell(env);
  const XV1 = env.window.XV1;
  const failed = XV1.locales.zh.page_load_failed;
  XV1.pages.more = { mount() { throw new Error("sync boom"); } };
  const link = env.document.createElement("a");
  link.setAttribute("href", "/more/files");
  link.setAttribute("data-xv1-link", "");
  $(env, "#xv1-topbar").append(link);
  link.click();
  await env.flush();
  assert.equal(env.location.pathname, "/more/files");
  assert.ok(h.allText($(env, "#xv1-page")).includes(failed), "sync throw is shown");
  assert.match(String(env.logsAt("error")[0].args[0]), /more/);
  XV1.pages.more = { mount: async () => { throw new Error("async boom"); } };
  await shell.navigate("/more/todos");
  assert.ok(h.allText($(env, "#xv1-page")).includes(failed), "async rejection is shown");
  assert.equal(env.logsAt("error").length, 2);
  // 卸载时抛错让 render 本身拒绝：点链接与浏览器后退都把它记进控制台，不留没人接的拒绝
  XV1.pages.more = { mount: () => ({ unmount() { throw new Error("unmount boom"); } }) };
  await shell.navigate("/more/x");
  link.click();
  await env.flush();
  assert.equal(env.logsAt("error").length, 3);
  assert.match(String(env.logsAt("error")[2].args[0]), /navigation failed/);
  XV1.pages.more = { mount: () => ({ unmount() { throw new Error("unmount boom 2"); } }) };
  await shell.navigate("/more/y");
  env.history.back();
  await env.flush();
  assert.match(String(env.logsAt("error")[3].args[0]), /history navigation failed/);
});

test("a slow async mount that finishes after the route changed is unmounted at once", async () => {
  const env = boot({ url: "/more" });
  const shell = await h.startShell(env);
  const XV1 = env.window.XV1;
  let release;
  const unmounted = [];
  XV1.pages.more = { mount: () => new Promise(r => { release = () => r({ unmount() { unmounted.push("late"); } }); }) };
  const first = shell.navigate("/more/slow");
  await env.flush();
  XV1.pages.more = { mount: () => ({ unmount() { unmounted.push("current"); } }) };
  await shell.navigate("/more/fast");
  release();
  await first;
  assert.deepEqual(unmounted, ["late"]);
  assert.ok(shell.pageHandle, "the current page keeps its handle");
});

test("api: a JSON content type with a malformed body becomes ApiError bad_response with the status", async () => {
  const env = boot({ routes: {
    "GET /v2/ok-bad": h.text("{not json", { headers: { "content-type": "application/json" } }),
    "GET /v2/err-bad": h.text("<html>oops</html>", { status: 502, headers: { "content-type": "application/json" } }),
  } });
  const XV1 = env.window.XV1;
  const api = XV1.api.create({ fetch: env.window.fetch, locale: "en" });
  await assert.rejects(api.get("/v2/ok-bad"), err => err instanceof XV1.ApiError && err.status === 200 && err.code === "bad_response" && err.body === "{not json");
  await assert.rejects(api.get("/v2/err-bad"), err => err instanceof XV1.ApiError && err.status === 502 && err.code === "bad_response" && /oops/.test(err.message));
});

test("safeNext only accepts same-origin relative paths; loginPath carries next except for home", () => {
  const { shell } = boot().window.XV1;
  for (const ok of ["/more/todos", "/me/usage?month=2026-11#top", "/"]) assert.equal(shell.safeNext(ok), ok);
  for (const bad of [undefined, null, "", "more", "//evil.example/x", "/\\evil.example", "/\t/evil.example", "https://evil.example/",
    "javascript:alert(1)", "/login", "/login?next=/x", "/signup", "/signup/", "/setup", "/verify-email", "/reset-password"]) {
    assert.equal(shell.safeNext(bad), "/", String(bad));
  }
  assert.equal(shell.loginPath("/"), "/login");
  assert.equal(shell.loginPath("//evil.example"), "/login");
  assert.equal(shell.loginPath("/me/usage?month=2026-11"), "/login?next=%2Fme%2Fusage%3Fmonth%3D2026-11");
});

test("signed out at a deep link: goes to /login with next, keeping the original path", async () => {
  const env = boot({ url: "/me/usage?month=2026-11", routes: { "GET /v2/me": h.apiError(401, "unauthenticated", "login") } });
  await h.startShell(env);
  assert.equal(env.location.pathname, "/login");
  assert.equal(env.location.search, "?next=%2Fme%2Fusage%3Fmonth%3D2026-11");
  assert.deepEqual(env.scripts, [], "the protected page's script is not loaded");
});

test("refresh to a different owner drops the previous owner's home modules and stream", async () => {
  let me = ME;
  const env = boot({ routes: { "GET /v2/me": () => me } });
  const XV1 = env.window.XV1;
  const events = [];
  XV1.stream = { create: () => { const id = events.filter(e => e.startsWith("stream+")).length + 1; events.push("stream+" + id); return { close() { events.push("stream-" + id); } }; } };
  XV1.home = { overview: { mount: (el, deps) => { events.push("mount " + deps.me.owner_id); el.append(env.document.createTextNode(deps.me.owner_id)); return { unmount() { events.push("unmount"); } }; } } };
  const shell = await h.startShell(env);
  await shell.refresh();
  assert.deepEqual(events, ["stream+1", "mount owner-1"], "same owner: nothing is dropped");
  me = { ...ME, owner_id: "owner-2" };
  assert.equal((await shell.refresh()).owner_id, "owner-2");
  assert.deepEqual(events, ["stream+1", "mount owner-1", "stream-1", "unmount", "stream+2", "mount owner-2"]);
  assert.equal(h.allText($(env, "#xv1-overview")).trim(), "owner-2");
});

test("harness: allStrings sees attribute values, data-* and live input values; allText stays visible text", () => {
  const env = boot();
  const doc = env.document;
  const root = doc.createElement("div");
  const input = doc.createElement("input");
  input.setAttribute("value", "attr-secret");
  const typed = doc.createElement("input");
  typed.value = "typed-secret";
  const tagged = doc.createElement("span");
  tagged.setAttribute("data-key", "data-secret");
  const hidden = doc.createElement("p");
  hidden.hidden = true;
  hidden.textContent = "hidden-secret";
  root.append(input, typed, tagged, hidden);
  const all = h.allStrings(root);
  for (const secret of ["attr-secret", "typed-secret", "data-secret", "hidden-secret"]) assert.ok(all.includes(secret), secret);
  const visible = h.allText(root, { visibleOnly: true });
  assert.ok(visible.includes("attr-secret") && visible.includes("typed-secret"));
  assert.ok(!visible.includes("data-secret") && !visible.includes("hidden-secret"));
});

test("harness: events are not cancelable unless asked, clicks and submits are; unmatched requests are caught", async () => {
  const plain = new h.FakeEvent("custom");
  plain.preventDefault();
  assert.equal(plain.defaultPrevented, false);
  const env = boot();
  const form = env.document.createElement("form");
  const button = env.document.createElement("button");
  button.type = "submit";
  form.append(button);
  env.document.body.append(form);
  const seen = [];
  form.addEventListener("submit", e => { e.preventDefault(); seen.push(["submit", e.cancelable, e.defaultPrevented]); });
  env.document.addEventListener("click", e => { seen.push(["click", e.cancelable]); });
  button.click();
  assert.deepEqual(seen, [["click", true], ["submit", true, true]]);
  const stray = h.createEnv({});
  await stray.fetch("/v2/nobody-answers");
  assert.throws(() => stray.assertNoUnmatched(), /GET \/v2\/nobody-answers/);
});

(async () => {
  for (const [name, fn] of cases) {
    try {
      await fn();
      await new Promise(r => setImmediate(r));
      for (const env of envs.splice(0)) env.assertNoUnmatched();
      assert.deepEqual(unhandled.splice(0).map(String), [], "no unhandled promise rejections");
    } catch (err) { console.error("FAIL: " + name); throw err; }
  }
  console.log("shell behavior passed");
})().catch(err => { console.error(err); process.exit(1); });
