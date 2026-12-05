// 浏览器推送前端的真脚本行为（N6 设计稿第 5.10 节、验收 11、17）：push.js 加载、进首页、进「我 · 通知」都不请求通知权限，
// 只有点按钮时请求 1 次；iOS 非独立窗口只给主屏提示；拒绝过就不再请求；钥匙换了退订重订；订阅号与服务端算法一致；
// forgetDevice 删服务端与浏览器两边；设置里没有推送的键时不发任何推送的请求。sw.js：显示白名单里的那句话并回执、
// 解不开也显示一条、点开只去本站相对路径、换订阅时重订登记、没有 fetch 处理器。
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const nodeCrypto = require("node:crypto");
const h = require("./v1/harness.cjs");

const EXPECTED_ID = process.env.PUSH_EXPECTED_ID || "";
const ENDPOINT = "https://fcm.googleapis.com/fcm/send/behavior-1";
const SERVER_KEY = "BAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
const OLD_KEY = "BAEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE";
const BASE = h.loadFixture("notifications").settings;
const PUSH_SETTINGS = { ...BASE, push_enabled: true, push_available: true, push_devices: 0 };

const cases = [];
const test = (name, fn) => cases.push([name, fn]);

/** base64url 解成字节。 */
function bytes(text) {
  return new Uint8Array(Buffer.from(text, "base64url"));
}

/** 一台假浏览器的推送能力：Notification、PushManager、serviceWorker，记下每次调用。 */
function fakeBrowser(win, opts = {}) {
  const log = { requestPermission: 0, register: [], subscribe: [], unsubscribe: 0 };
  // 订阅号的 SHA-256 换成同步算好再交回：真 crypto.subtle 在 Node 的线程池里算，满载机器上 env.flush()
  // 的固定轮数内可能还没算完，用例会偶发失败（全量里出现过两次）；算法与结果不变，只去掉对线程池时序的依赖。
  win.crypto = { ...win.crypto, subtle: { digest: async (alg, data) => {
    assert.equal(alg, "SHA-256");
    const out = nodeCrypto.createHash("sha256").update(Buffer.from(data)).digest();
    return out.buffer.slice(out.byteOffset, out.byteOffset + out.byteLength);
  } } };
  let subscription = opts.subscribed ? makeSub(opts.subscribed.endpoint, opts.subscribed.key) : null;
  function makeSub(endpoint, key) {
    return {
      endpoint,
      options: { applicationServerKey: bytes(key).buffer },
      toJSON: () => ({ endpoint, keys: { p256dh: "p-" + endpoint.slice(-3), auth: "a-" + endpoint.slice(-3) } }),
      unsubscribe: async () => { log.unsubscribe++; subscription = null; return true; },
    };
  }
  let n = 0;
  const pushManager = {
    getSubscription: async () => subscription,
    subscribe: async options => {
      log.subscribe.push(options);
      subscription = makeSub(ENDPOINT.replace("behavior-1", "behavior-new" + (++n)), Buffer.from(options.applicationServerKey).toString("base64url"));
      return subscription;
    },
  };
  const registration = { pushManager };
  win.isSecureContext = opts.secure !== false;
  win.atob = globalThis.atob;
  win.PushManager = function PushManager() {};
  win.Notification = {
    permission: opts.permission || "default",
    requestPermission: async () => { log.requestPermission++; win.Notification.permission = opts.grant || "granted"; return win.Notification.permission; },
  };
  win.navigator.serviceWorker = {
    register: async (url, o) => { log.register.push([url, o]); return registration; },
    getRegistration: async () => (opts.registered === false ? undefined : registration),
  };
  if (opts.ios) {
    win.navigator.userAgent = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit Safari/604.1";
    win.navigator.standalone = Boolean(opts.standalone);
  }
  return { log, current: () => subscription };
}

/** 起主壳到 url；opts.browser 传给 fakeBrowser，opts.routes 增改路由。 */
async function boot(url, opts = {}) {
  const devices = [];
  let env = null;
  const routes = {
    "GET /v2/me": () => ({ ...h.loadFixture("me"), model_configured: true }),
    "GET /v2/conversation/messages": { items: [], next_before: null },
    "GET /v2/stream": () => h.text("", { headers: { "content-type": "text/event-stream" } }),
    "GET /v2/overview": { today: [], waiting: [], in_progress: [], notifications: [] },
    "GET /v2/stage": { events: [], last_seq: 0 },
    "GET /v2/notifications/settings": PUSH_SETTINGS,
    "GET /v2/push/key": { public_key: SERVER_KEY, enabled: true },
    "GET /v2/push/subscriptions": () => ({ subscriptions: devices }),
    "POST /v2/push/subscriptions": async req => {
      // 照服务端：订阅号由 endpoint 算出，登记后出现在列表里
      const id = await env.window.XV1.push.subscriptionId(req.body.endpoint);
      devices.push({ id, endpoint_host: "fcm.googleapis.com", ua_hint: req.body.ua_hint || "", created_at: "2026-12-08T07:00:00Z", last_ok_at: null });
      return h.json({ id }, { status: 201 });
    },
    "DELETE /v2/push/subscriptions/:id": () => h.text("", { status: 204 }),
    ...(opts.routes || {}),
  };
  env = h.createEnv({ url, routes, language: opts.language || "zh-CN" });
  const browser = fakeBrowser(env.window, opts.browser || {});
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  await h.startShell(env);
  await env.flush();
  const page = () => env.document.getElementById("xv1-page");
  return { env, browser, XV1: env.window.XV1, t: env.window.XV1.i18n.t, $: sel => page().querySelector(sel), $$: sel => page().querySelectorAll(sel), text: () => h.allText(page()) };
}

test("loading the home page and the notifications page never asks for permission; only the button does, once", async () => {
  const home = await boot("/");
  assert.equal(home.browser.log.requestPermission, 0);
  assert.equal(home.browser.log.register.length, 0, "no service worker registered on load");
  const me = await boot("/me/notifications");
  assert.equal(me.browser.log.requestPermission, 0, "entering the page does not ask");
  const button = me.$('[data-role="push-enable"]');
  assert.ok(button, "button shown");
  assert.equal(button.textContent, me.t("push_enable"));
  button.click();
  await me.env.flush();
  assert.equal(me.browser.log.requestPermission, 1);
  assert.deepEqual(h.plain(me.browser.log.register), [["/v2/push/sw.js", { scope: "/" }]]);
  assert.equal(me.browser.log.subscribe[0].userVisibleOnly, true);
  assert.deepEqual([...new Uint8Array(me.browser.log.subscribe[0].applicationServerKey)], [...bytes(SERVER_KEY)]);
  const posts = me.env.callsTo("POST /v2/push/subscriptions").map(c => h.plain(c.body));
  assert.equal(posts.length, 1);
  assert.equal(posts[0].endpoint.startsWith("https://fcm.googleapis.com/"), true);
  assert.deepEqual(Object.keys(posts[0].keys).sort(), ["auth", "p256dh"]);
  assert.ok(posts[0].ua_hint.length <= 40);
  assert.ok(me.text().includes(me.t("push_on_here")));
  me.env.assertNoUnmatched();
});

test("permission refused: says so, nothing subscribed", async () => {
  const me = await boot("/me/notifications", { browser: { grant: "denied" } });
  me.$('[data-role="push-enable"]').click();
  await me.env.flush();
  assert.equal(me.browser.log.requestPermission, 1);
  assert.equal(me.env.callsTo("POST /v2/push/subscriptions").length, 0);
  assert.ok(me.text().includes(me.t("push_state_denied")));
});

test("iOS outside the home screen: home-screen steps, no button", async () => {
  const me = await boot("/me/notifications", { browser: { ios: true } });
  assert.ok(me.text().includes(me.t("push_state_ios_home_screen")));
  assert.equal(me.$('[data-role="push-enable"]'), null);
  const standalone = await boot("/me/notifications", { browser: { ios: true, standalone: true } });
  assert.ok(standalone.$('[data-role="push-enable"]'));
});

test("denied before, insecure, unsupported, server off: only the explanation, never asks", async () => {
  const denied = await boot("/me/notifications", { browser: { permission: "denied" } });
  assert.ok(denied.text().includes(denied.t("push_state_denied")));
  assert.equal(denied.$('[data-role="push-enable"]'), null);
  assert.equal(denied.browser.log.requestPermission, 0);
  const insecure = await boot("/me/notifications", { browser: { secure: false } });
  assert.ok(insecure.text().includes(insecure.t("push_state_insecure")));
  const off = await boot("/me/notifications", { routes: { "GET /v2/notifications/settings": { ...PUSH_SETTINGS, push_available: false } } });
  assert.ok(off.text().includes(off.t("push_state_server_off")));
  assert.equal(off.$('[data-field="push_enabled"]').hidden, true);
  const env = h.createEnv({ url: "/" });
  h.runScripts(env, ["v1/push.js"]);
  env.window.isSecureContext = true;
  assert.equal(env.window.XV1.push.environment(), "unsupported");
});

test("server key changed: unsubscribe and subscribe again with the new key, without asking", async () => {
  const me = await boot("/me/notifications", { browser: { permission: "granted", subscribed: { endpoint: ENDPOINT, key: OLD_KEY } } });
  assert.equal(me.browser.log.requestPermission, 0);
  assert.equal(me.browser.log.unsubscribe, 1);
  assert.equal(me.browser.log.subscribe.length, 1);
  assert.equal(me.env.callsTo("POST /v2/push/subscriptions").length, 1);
  assert.equal(me.env.callsTo("DELETE /v2/push/subscriptions/:id").length, 1, "the old device record is dropped on the server too");
  const same = await boot("/me/notifications", { browser: { permission: "granted", subscribed: { endpoint: ENDPOINT, key: SERVER_KEY } } });
  assert.equal(same.browser.log.subscribe.length, 0, "same key: no new browser subscription");
  assert.equal(same.browser.log.unsubscribe, 0);
  // 服务端列表里没有这台（假服务起始为空）：只把现有订阅重新登记一次，第二次进页面就不再登记
  assert.equal(same.env.callsTo("POST /v2/push/subscriptions").length, 1);
  await same.XV1.shell.current.navigate("/me/profile");
  await same.env.flush();
  await same.XV1.shell.current.navigate("/me/notifications");
  await same.env.flush();
  assert.equal(same.env.callsTo("POST /v2/push/subscriptions").length, 1);
});

test("subscribed here but missing on the server: registered again without asking", async () => {
  let listed = { subscriptions: [] };
  const me = await boot("/me/notifications", {
    browser: { permission: "granted", subscribed: { endpoint: ENDPOINT, key: SERVER_KEY } },
    routes: {
      "GET /v2/push/subscriptions": () => listed,
      "POST /v2/push/subscriptions": req => { listed = { subscriptions: [{ id: "psub_back", endpoint_host: "fcm.googleapis.com", ua_hint: "x", created_at: "t", last_ok_at: null }] }; return h.json({ id: "psub_back" }); },
    },
  });
  assert.equal(me.browser.log.requestPermission, 0);
  assert.deepEqual(me.env.callsTo("POST /v2/push/subscriptions").map(c => h.plain(c.body).endpoint), [ENDPOINT]);
  assert.ok(h.allText(me.$$("[data-device]")[0]).includes(me.t("push_this_device")));
});

test("subscription id matches the server, device list marks this one, remove works", async () => {
  const env = h.createEnv({ url: "/" });
  h.runScripts(env, ["v1/push.js"]);
  env.window.TextEncoder = TextEncoder;
  const id = await env.window.XV1.push.subscriptionId(ENDPOINT);
  if (EXPECTED_ID) assert.equal(id, EXPECTED_ID);
  assert.match(id, /^psub_[a-z2-7]{26}$/);
  const list = { subscriptions: [{ id, endpoint_host: "fcm.googleapis.com", ua_hint: "Chrome on macOS", created_at: "2026-12-08T07:00:00Z", last_ok_at: null },
    { id: "psub_other", endpoint_host: "updates.push.services.mozilla.com", ua_hint: "", created_at: "2026-12-08T07:00:00Z", last_ok_at: null }] };
  const me = await boot("/me/notifications", {
    browser: { permission: "granted", subscribed: { endpoint: ENDPOINT, key: SERVER_KEY } },
    routes: { "GET /v2/push/subscriptions": () => list },
  });
  const rows = me.$$("[data-device]");
  assert.equal(rows.length, 2);
  assert.ok(h.allText(rows[0]).includes(me.t("push_this_device")));
  assert.ok(h.allText(rows[1]).includes(me.t("push_unknown_device")));
  assert.equal(me.$('[data-role="push-enable"]'), null, "already on here: no button");
  rows[0].querySelector('[data-role="push-remove"]').click();
  await me.env.flush();
  assert.deepEqual(me.env.callsTo("DELETE /v2/push/subscriptions/:id").map(c => c.path), ["/v2/push/subscriptions/" + id]);
  assert.equal(me.browser.log.unsubscribe, 1, "removing this device drops the browser subscription too");
});

test("forgetDevice deletes on the server and in the browser; failures only warn", async () => {
  const me = await boot("/", { browser: { permission: "granted", subscribed: { endpoint: ENDPOINT, key: SERVER_KEY } } });
  me.env.window.TextEncoder = TextEncoder;
  await me.XV1.push.forgetDevice();
  const calls = me.env.callsTo("DELETE /v2/push/subscriptions/:id");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].headers["x-requested-by"], "xuanpu");
  assert.equal(me.browser.log.unsubscribe, 1);
  const broken = await boot("/", { browser: { permission: "granted", subscribed: { endpoint: ENDPOINT, key: SERVER_KEY } },
    routes: { "DELETE /v2/push/subscriptions/:id": () => h.apiError(500, "boom", "boom") } });
  await broken.XV1.push.forgetDevice();
  assert.equal(broken.browser.log.unsubscribe, 1);
});

test("settings without push keys: no push block, no push requests (first version unchanged)", async () => {
  const me = await boot("/me/notifications", { routes: { "GET /v2/notifications/settings": BASE } });
  assert.equal(me.$('[data-block="push"]'), null);
  assert.equal(me.env.calls.filter(c => c.path.startsWith("/v2/push/")).length, 0);
  assert.equal(me.$('[data-field="push_enabled"]'), null, "no push toggle at all, same DOM as the first version");
  me.env.assertNoUnmatched();
});

// ---- Service Worker ----

/** 在 vm 里跑 sw.js：假 self、importScripts（/assets/ 对到 web/static/）、fetch、clients、registration。 */
function loadWorker(opts = {}) {
  const listeners = {};
  const shown = [];
  const fetched = [];
  const opened = [];
  const windows = opts.windows || [];
  const self = {
    navigator: { language: opts.language || "zh-CN" },
    location: { origin: h.ORIGIN },
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    skipWaiting: () => { self.skipped = true; },
    registration: {
      showNotification: async (title, options) => { shown.push([title, options]); },
      pushManager: { subscribe: async o => ({ toJSON: () => ({ endpoint: "https://fcm.googleapis.com/new", keys: { p256dh: "p", auth: "a" } }), o }) },
    },
    clients: { matchAll: async () => windows, openWindow: async url => { opened.push(url); }, claim: async () => {} },
  };
  const context = vm.createContext({
    self, console: { warn: () => {}, log: () => {} }, URL, JSON, Promise, Uint8Array, atob,
    fetch: async (url, init) => {
      fetched.push([url, init]);
      if (opts.fetchFails) throw new Error("offline");
      return { ok: true, json: async () => ({ public_key: SERVER_KEY, enabled: true }) };
    },
    importScripts: (...urls) => { for (const u of urls) vm.runInContext(fs.readFileSync(path.join(h.STATIC_DIR, u.replace(/^\/assets\//, "")), "utf8"), context); },
  });
  context.globalThis = context;
  Object.assign(context, { XV1: undefined });
  vm.runInContext("self.XV1 = undefined;", context);
  const source = fs.readFileSync(path.join(h.STATIC_DIR, "v1", "sw.js"), "utf8");
  vm.runInContext(source, context);
  self.XV1 = context.XV1;
  /** 派一个事件，等 waitUntil 里的 Promise。 */
  async function fire(type, event) {
    const waits = [];
    for (const fn of listeners[type] || []) fn({ ...event, waitUntil: p => waits.push(p) });
    await Promise.all(waits);
  }
  return { listeners, shown, fetched, opened, fire, self, source };
}

test("sw: shows the whitelisted sentence with tag and renotify, then posts the receipt", async () => {
  const sw = loadWorker();
  assert.deepEqual(Object.keys(sw.listeners).sort(), ["activate", "install", "notificationclick", "push", "pushsubscriptionchange"]);
  assert.ok(!sw.source.includes('addEventListener("fetch"'));
  const payload = { v: 1, d: "ntf_1:web_push", s: "psub_1", t: "玄圃", b: "有 1 件事等你定", u: "/#waiting", g: "tag22", r: true, p: "   " };
  await sw.fire("push", { data: { json: () => payload } });
  assert.deepEqual(sw.shown[0][0], "玄圃");
  assert.deepEqual(h.plain(sw.shown[0][1]), { body: "有 1 件事等你定", data: { url: "/#waiting" }, tag: "tag22", renotify: true });
  const [url, init] = sw.fetched[0];
  assert.equal(url, "/v2/push/receipts");
  assert.equal(init.credentials, "same-origin");
  assert.equal(init.headers["X-Requested-By"], "xuanpu");
  assert.deepEqual(JSON.parse(init.body), { d: "ntf_1:web_push", s: "psub_1" });
});

test("sw: unreadable payload still shows one notification; receipt failure is swallowed with a warning", async () => {
  const sw = loadWorker({ fetchFails: true });
  await sw.fire("push", { data: { json: () => { throw new SyntaxError("bad"); } } });
  assert.deepEqual(h.plain(sw.shown), [["玄圃", { body: "玄圃有新消息", data: { url: "/" } }]]);
  const en = loadWorker({ language: "en-US", fetchFails: true });
  await en.fire("push", { data: null });
  assert.equal(en.shown[0][0], "Xuanpu");
  await en.fire("push", { data: { json: () => ({ d: "d", s: "s", t: "Xuanpu", b: "x", u: "/" }) } });
  assert.equal(en.shown.length, 2, "receipt failure does not throw");
});

test("sw: click opens only same-site relative paths; focuses an existing window", async () => {
  for (const [given, expected] of [["/#notifications", "/#notifications"], ["//evil.example/x", "/"], ["https://evil.example", "/"], ["/\\evil", "/"], [undefined, "/"]]) {
    const sw = loadWorker();
    await sw.fire("notificationclick", { notification: { data: { url: given }, close() {} } });
    assert.deepEqual(sw.opened, [expected], String(given));
  }
  const focused = [];
  const win = { url: h.ORIGIN + "/me", focus: async () => focused.push("focus"), navigate: async u => { focused.push(u); return win; } };
  const other = { url: "https://other.example/", focus: async () => focused.push("wrong") };
  const sw = loadWorker({ windows: [other, win] });
  await sw.fire("notificationclick", { notification: { data: { url: "/#waiting" }, close() {} } });
  assert.deepEqual(focused, ["focus", "/#waiting"]);
  assert.deepEqual(sw.opened, []);
  const stale = { url: h.ORIGIN + "/", focus: async () => {}, navigate: async () => { throw new TypeError("not controlled"); } };
  const fallback = loadWorker({ windows: [stale] });
  await fallback.fire("notificationclick", { notification: { data: { url: "/#waiting" }, close() {} } });
  assert.deepEqual(fallback.opened, ["/#waiting"], "uncontrolled window: open a new one");
});

test("sw: subscription change re-subscribes with the old key and registers it", async () => {
  const sw = loadWorker();
  const key = bytes(SERVER_KEY).buffer;
  await sw.fire("pushsubscriptionchange", { oldSubscription: { options: { applicationServerKey: key } } });
  const [url, init] = sw.fetched[0];
  assert.equal(url, "/v2/push/subscriptions");
  assert.deepEqual(JSON.parse(init.body), { endpoint: "https://fcm.googleapis.com/new", keys: { p256dh: "p", auth: "a" } });
  const none = loadWorker();
  await none.fire("pushsubscriptionchange", { oldSubscription: null });
  assert.deepEqual(none.fetched.map(f => f[0]), ["/v2/push/key", "/v2/push/subscriptions"], "no old subscription: use the server key");
});

(async () => {
  for (const [name, fn] of cases) {
    try {
      await fn();
    } catch (err) {
      console.error("FAILED: " + name);
      throw err;
    }
  }
  console.log("push behavior passed (" + cases.length + " cases)");
})().catch(err => { console.error(err); process.exit(1); });
