// 旧入口藏起 L14 关掉的死路：在 Node 里跑真实的旧脚本，默认配置（404/403）下入口不出现，服务端放行时出现。
// 覆盖：极简入口的「发布与回退」「跨节点诊断」页签与插件中心的「干净卸载」、能力市场探测；完整工作台的「能力市场」页签。
"use strict";
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ENTRY_SCRIPTS = ["entry.js", "plugin-host.js", "builtin-plugins.js", "bubble-format.js", "entry-attachments.js", "entry-notifications.js", "capture-card.js", "people-graph.js", "contacts-drawer.js", "board-drawer.js", "workbench-drawer.js", "cards.js", "module-cards.js", "collab-cards.js", "progress-card.js", "dashboard.js", "tips.js", "entry-boot.js"];
const NOT_FOUND = () => ({ status: 404, json: { error: { code: "not_found", message: "Not Found" } } });
const FORBIDDEN = () => ({ status: 403, json: { error: { code: "permission_denied", message: "没有权限" } } });
const PLUGINS = () => ({ json: { items: [{ plugin_id: "topic-watch", display_name: "话题关注", version: "1.0.0", state: "mounted", health: { ok: true } }] } });

// 极简入口用的假 DOM 节点：只实现旧脚本用到的那几样
function element(tag = "div") {
  const classes = new Set();
  return {
    tag, children: [], listeners: {}, dataset: {}, style: {}, attrs: {}, value: "", disabled: false, parentNode: null, _text: "", href: "", type: "",
    get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
    set textContent(value) { this._text = String(value); this.children = []; },
    get className() { return [...classes].join(" "); },
    set className(value) { classes.clear(); for (const c of String(value).split(/\s+/)) if (c) classes.add(c); },
    classList: {
      add: v => classes.add(v), remove: v => classes.delete(v), contains: v => classes.has(v),
      toggle: (v, yes) => { const on = yes === undefined ? !classes.has(v) : yes; if (on) classes.add(v); else classes.delete(v); return on; },
    },
    appendChild(child) { if (child.parentNode) child.remove(); this.children.push(child); child.parentNode = this; return child; },
    append(...items) { for (const item of items) this.appendChild(item); },
    replaceChildren(...items) { for (const c of this.children) c.parentNode = null; this.children = []; this.append(...items); },
    remove() { if (this.parentNode) { this.parentNode.children = this.parentNode.children.filter(n => n !== this); this.parentNode = null; } },
    addEventListener(name, callback) { this.listeners[name] = callback; },
    focus() {}, scrollIntoView() {}, requestSubmit() { this.listeners.submit({ preventDefault() {} }); },
    setAttribute(k, v) { this.attrs[k] = String(v); },
  };
}

function all(root, predicate, found = []) {
  for (const child of root.children) { if (predicate(child)) found.push(child); all(child, predicate, found); }
  return found;
}
const byText = (root, tag, text) => all(root, n => n.tag === tag && n.textContent.includes(text));

function pendingStream(init) {
  return new Promise((_, reject) => {
    if (init && init.signal) init.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
  });
}

// 极简入口：按「方法 路径」路由的假 fetch；没登记的请求按网络错误抛出
function entryHarness(me, routes) {
  const nodes = new Map(), calls = [];
  const node = id => { if (!nodes.has(id)) nodes.set(id, element(id === "composer" ? "form" : "div")); return nodes.get(id); };
  const table = {
    "GET /v1/me": () => ({ json: me }),
    "GET /v1/workspace/messages": () => ({ json: { items: [] } }),
    "GET /v1/dashboard": () => ({ json: { blocks: [], tips: [] } }),
    "GET /v1/notifications": () => ({ json: { items: [] } }),
    "GET /v1/notifications/events": (_call, init) => pendingStream(init),
    "GET /v1/assistant/task-boards": () => ({ json: { items: [] } }),
    "GET /v1/plugins/ui": () => ({ json: { items: [] } }),
    ...routes,
  };
  const fetch = async (url, init = {}) => {
    const method = init.method || "GET";
    calls.push({ method, url });
    const handler = table[method + " " + url] || table[method + " " + url.split("?")[0]];
    if (!handler) throw new Error("未预期的请求 " + method + " " + url);
    const result = await handler({ method, url }, init);
    const status = result.status || 200;
    return { ok: status < 400, status, headers: { get: () => null }, text: async () => JSON.stringify(result.json || {}), body: result.stream };
  };
  const context = vm.createContext({
    console: { error() {}, log: console.log }, crypto, AbortController, DOMException, TextDecoder, TextEncoder, URL, URLSearchParams, Uint8Array, Intl,
    document: { getElementById: node, createElement: element, createElementNS: (_, tag) => element(tag) }, fetch, Math, JSON, Date, Promise, Map, Set,
    location: { search: "", hash: "", pathname: "/", assign() {}, replace() {} },
  });
  return { context, nodes: node, calls };
}

function loadEntry(h, dir) {
  for (const name of ENTRY_SCRIPTS) vm.runInContext(fs.readFileSync(path.join(dir, name), "utf8"), h.context, { filename: name });
}

const settle = () => new Promise(resolve => setImmediate(resolve));
async function flush() { for (let i = 0; i < 20; i++) await settle(); }

// 打开辅助工作台，返回页签文字与工作台节点
async function openWorkbench(h) {
  h.nodes("entry-workbench").listeners.click();
  await flush();
  const wb = h.nodes("workbench-overlay");
  const tabs = all(wb, n => n.tag === "button" && n.className.includes("wb-tab")).map(n => n.textContent);
  return { wb, tabs };
}

async function openPluginCenter(h, wb) {
  byText(wb, "button", "插件中心")[0].listeners.click();
  await flush();
  return h.nodes("workbench-overlay");
}

// 默认配置（L14）：造匠、市场 404，卸载只给平台管理员 —— 租户管理员看不到这三处入口
async function entryDefaultHidesDeadEnds(dir) {
  const me = { user_id: "usr_alice", tenant_id: "acme", display_name: "Alice", role: "tenant_admin", entry: "minimal" };
  const h = entryHarness(me, {
    "GET /v1/marketplace/items": NOT_FOUND,
    "GET /v1/releases/artisan/xuanpu-probe": NOT_FOUND,
    "GET /v1/plugins": PLUGINS,
  });
  loadEntry(h, dir); await flush();
  assert.equal(await h.context.entryFeature("marketplace"), false, "市场 404 时能力市场入口不出现");
  assert.equal(await h.context.entryFeature("marketplace"), false);
  assert.equal(h.calls.filter(c => c.url.startsWith("/v1/marketplace/items")).length, 1, "同一身份只探测一次");

  const { wb, tabs } = await openWorkbench(h);
  assert.ok(!tabs.includes("发布与回退"), "造匠 404 时不出现发布与回退：" + tabs.join("、"));
  assert.ok(tabs.includes("跨节点诊断"), "有员工身份时诊断页签照常出现");
  assert.ok(h.calls.some(c => c.url === "/v1/releases/artisan/xuanpu-probe"), "租户管理员先探测发布接口");
  const center = await openPluginCenter(h, wb);
  assert.ok(center.textContent.includes("话题关注"), "插件中心照常列出插件");
  assert.equal(byText(center, "button", "干净卸载").length, 0, "租户管理员不再看到干净卸载（只给平台管理员）");

  // 没有员工身份的调用者，诊断接口 403：诊断页签不出现
  vm.runInContext("entry.me = { ...entry.me, user_id: null }; workbenchState.tab = 'tasks'; renderWorkbenchDrawer();", h.context);
  const noUser = all(h.nodes("workbench-overlay"), n => n.tag === "button" && n.className.includes("wb-tab")).map(n => n.textContent);
  assert.ok(!noUser.includes("跨节点诊断"), "没有员工身份时不出现诊断页签");
}

// 造匠打开但调用者无权（403）：同样不出现发布与回退；身份切换后重新探测
async function entryForbiddenHidesReleases(dir) {
  const me = { user_id: "usr_bob", tenant_id: "acme", display_name: "Bob", role: "tenant_admin", entry: "minimal" };
  const h = entryHarness(me, { "GET /v1/releases/artisan/xuanpu-probe": FORBIDDEN, "GET /v1/marketplace/items": FORBIDDEN });
  loadEntry(h, dir); await flush();
  const { tabs } = await openWorkbench(h);
  assert.ok(!tabs.includes("发布与回退"), "发布接口 403 时不出现");
  assert.equal(await h.context.entryFeature("marketplace"), false, "市场 403 时不出现");
  vm.runInContext("resetEntry()", h.context);
  await h.context.entryFeature("marketplace");
  assert.equal(h.calls.filter(c => c.url.startsWith("/v1/marketplace/items")).length, 2, "新身份代际重新探测");
}

// 普通成员：不探测发布接口，也不出现发布与回退
async function entryMemberSkipsProbe(dir) {
  const me = { user_id: "usr_carol", tenant_id: "acme", display_name: "Carol", role: "tenant_member", entry: "minimal" };
  const h = entryHarness(me, {});
  loadEntry(h, dir); await flush();
  const { tabs } = await openWorkbench(h);
  assert.ok(!tabs.includes("发布与回退"));
  assert.ok(!h.calls.some(c => c.url.startsWith("/v1/releases/")), "成员不探测发布接口");
}

// 服务端放行：造匠、市场打开时租户管理员看到发布与回退与市场；平台管理员看到干净卸载
async function entryAllowedShowsEntries(dir) {
  const admin = { user_id: "usr_alice", tenant_id: "acme", display_name: "Alice", role: "tenant_admin", entry: "minimal" };
  const h = entryHarness(admin, {
    "GET /v1/marketplace/items": () => ({ json: { items: [] } }),
    "GET /v1/releases/artisan/xuanpu-probe": () => ({ json: { items: [] } }),
  });
  loadEntry(h, dir); await flush();
  assert.equal(await h.context.entryFeature("marketplace"), true, "市场开着时出现入口");
  const { tabs } = await openWorkbench(h);
  assert.ok(tabs.includes("发布与回退"), "造匠开着且是租户管理员时出现：" + tabs.join("、"));

  const root = { user_id: "usr_ops", tenant_id: "acme", display_name: "Ops", role: "platform_admin", entry: "minimal" };
  let unmounted = false;
  const p = entryHarness(root, {
    "GET /v1/plugins": PLUGINS,
    "POST /v1/plugins/topic-watch/unmount": () => { unmounted = true; return { json: { plugin_id: "topic-watch", state: "unmounted" } }; },
  });
  loadEntry(p, dir); await flush();
  const opened = await openWorkbench(p);
  assert.ok(!opened.tabs.includes("发布与回退"), "发布接口只给租户管理员，平台管理员不出现");
  assert.ok(!p.calls.some(c => c.url.startsWith("/v1/releases/")), "平台管理员不探测发布接口");
  const center = await openPluginCenter(p, opened.wb);
  const unmount = byText(center, "button", "干净卸载");
  assert.equal(unmount.length, 1, "平台管理员看到干净卸载");
  await unmount[0].listeners.click(); await flush();
  assert.equal(unmounted, true);
}

// 完整工作台（/workspace）：轻量 DOM，按 id 取节点；页签按钮由 querySelectorAll 交出
function consoleHarness(dir, respond) {
  const elements = new Map();
  const node = id => {
    if (!elements.has(id)) {
      const n = element("div"); n.id = id;
      n.querySelector = () => node(id + "-body"); n.querySelectorAll = () => []; n.removeAttribute = () => {};
      elements.set(id, n);
    }
    return elements.get(id);
  };
  const market = element("button"); market.dataset.tab = "marketplace"; market.dataset.feature = "marketplace"; market.className = "hidden";
  const users = element("button"); users.dataset.tab = "users"; users.className = "hidden";
  const calls = [];
  const storage = { getItem: () => "", setItem() {}, removeItem() {} };
  const context = vm.createContext({
    console: { error() {}, log: console.log }, URL, URLSearchParams, AbortController, DOMException, setTimeout, clearTimeout,
    localStorage: storage, sessionStorage: storage, location: { origin: "http://localhost", pathname: "/workspace", search: "", hash: "", assign() {} },
    document: { getElementById: node, querySelectorAll: sel => (sel === "[data-admin]" ? [market, users] : []), createElement: element, addEventListener() {} },
    window: { addEventListener() {} },
    fetch: async url => { calls.push(url); const r = respond(url); return { ok: r.status < 400, status: r.status, text: async () => JSON.stringify(r.json || {}) }; },
  });
  for (const name of ["app.js", "notification-alerts.js", "notification-center.js", "reminders.js", "identity.js", "marketplace.js"]) {
    vm.runInContext(fs.readFileSync(path.join(dir, name), "utf8"), context, { filename: name });
  }
  return { context, market, users, calls, run: code => vm.runInContext(code, context) };
}

async function consoleMarketplaceTab(dir) {
  // 默认配置：市场 404，租户管理员也看不到能力市场页签，直接访问 /workspace/marketplace 也打不开
  const off = consoleHarness(dir, url => (url.startsWith("/v1/marketplace/") ? NOT_FOUND() : { status: 200, json: {} }));
  await settle();
  off.run('conn.me = { role: "tenant_admin", user_id: "usr_alice" }');
  await off.run("probeConsoleFeatures()");
  off.run("applyPermissions()");
  assert.equal(off.market.classList.contains("hidden"), true, "市场 404 时能力市场页签不出现");
  assert.equal(off.users.classList.contains("hidden"), false, "其他管理员页签照常");
  assert.equal(off.run("activateTab")("marketplace", { syncUrl: false, button: off.market }), false, "藏起的页签不能经地址打开");
  assert.ok(off.calls.some(url => url.startsWith("/v1/marketplace/items")), "先探测市场接口");

  // 市场打开：页签出现；换身份后探测结果清空
  const on = consoleHarness(dir, () => ({ status: 200, json: { items: [] } }));
  await settle();
  on.run('conn.me = { role: "tenant_admin", user_id: "usr_alice" }');
  await on.run("probeConsoleFeatures()");
  on.run("applyPermissions()");
  assert.equal(on.market.classList.contains("hidden"), false, "市场开着时出现能力市场页签");
  on.run("resetIdentity()");
  on.run('conn.me = { role: "tenant_admin", user_id: "usr_bob" }; applyPermissions()');
  assert.equal(on.market.classList.contains("hidden"), true, "新身份没探测前不出现");

  // 成员不探测
  const member = consoleHarness(dir, () => ({ status: 200, json: {} }));
  await settle();
  member.run('conn.me = { role: "tenant_member", user_id: "usr_carol" }');
  await member.run("probeConsoleFeatures()");
  assert.ok(!member.calls.some(url => url.startsWith("/v1/marketplace/")), "成员不探测市场接口");
}

const dir = process.argv[2];
(async () => {
  await entryDefaultHidesDeadEnds(dir);
  await entryForbiddenHidesReleases(dir);
  await entryMemberSkipsProbe(dir);
  await entryAllowedShowsEntries(dir);
  await consoleMarketplaceTab(dir);
  console.log("legacy gating behavior passed");
})().catch(error => { console.error(error); process.exit(1); });
