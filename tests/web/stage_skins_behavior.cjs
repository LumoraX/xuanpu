// 舞台皮肤宿主（stage-skins.js）：在 Node 里跑真实脚本（plugin-host.js + stage-skins.js），假页面只够它用。
// 覆盖：小院是默认皮肤、选皮肤只写舞台字段、这台设备画不了就退回小院、挂载出错退回小院、
// iframe 皮肤必须声明 stage.observe、只认自己挂的 iframe、stage.audit 权限、皮肤报失败后退回小院；
// 偏好读写可注入（configure({prefs})）：不注入时走 /v1/workspace/settings，注入后一次也不碰它。
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
// vm 里建的数组与对象原型不同，比较前转成普通数据
const same = (actual, expected, message) => assert.deepEqual(JSON.parse(JSON.stringify(actual)), expected, message);

function node(tag) {
  const n = {
    tagName: String(tag).toUpperCase(), children: [], attrs: {}, listeners: {}, className: "", textContent: "", style: {}, dataset: {},
    classList: { _s: new Set(), add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); }, contains(c) { return this._s.has(c); }, toggle(c, on) { if (on ?? !this._s.has(c)) this._s.add(c); else this._s.delete(c); } },
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k]; },
    append(...cs) { for (const c of cs) { this.children.push(c); c.parent = this; } }, appendChild(c) { this.append(c); return c; },
    replaceChildren(...cs) { this.children = []; this.append(...cs); },
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this); },
    addEventListener(k, fn) { this.listeners[k] = fn; },
  };
  if (tag === "iframe") n.contentWindow = { posted: [], postMessage(m) { this.posted.push(JSON.parse(JSON.stringify(m))); } };
  return n;
}

function harness(settings = {}) {
  const calls = [], windowListeners = [];
  let current = { version: 3, stage_skin: null, stage_mode: "normal", stage_prefs: {}, assistant_name: "玄圃助手", ...settings };
  const entryApi = async (method, url, opts = {}) => {
    calls.push([method, url, opts.json ? JSON.parse(JSON.stringify(opts.json)) : null]);
    if (url === "/v1/workspace/settings" && method === "GET") return { ...current };
    if (url === "/v1/workspace/settings" && method === "PUT") {
      if (opts.json.version !== current.version) throw Object.assign(new Error("版本冲突"), { status: 409 });
      const { version, ...rest } = opts.json;
      current = { ...current, ...rest, version: current.version + 1 };
      return { ...current };
    }
    if (url.startsWith("/v1/traces/")) return { arguments: { q: 1 }, output: "ok" };
    throw new Error("未预期的请求 " + url);
  };
  const ctx = vm.createContext({
    console, Math, JSON, Date, Map, Set, Promise, Object, Array, String, Number, Error, setTimeout,
    entryApi, entry: { settings: null, epoch: 0, cleanups: new Set() }, isStale: () => false, report: () => {},
    el: (tag, text, cls) => { const n = node(tag); if (text) n.textContent = text; if (cls) n.className = cls; return n; },
    addEventListener: (k, fn) => windowListeners.push(fn),
  });
  ctx.globalThis = ctx;
  const dir = process.argv[2];
  for (const name of ["plugin-host.js", "stage-skins.js"]) vm.runInContext(fs.readFileSync(path.join(dir, name), "utf8"), ctx, { filename: name });
  // 小院的场景用假的：记录被调用了什么
  const made = [];
  ctx.Courtyard = { scene: { THEME_ORDER: ["courtyard"], THEMES: { courtyard: { label: "小院" } }, create: (host, opts) => { const s = fake("courtyard", opts); made.push(s); return s; } } };
  function fake(id, opts) { return { id, opts, log: [], cast(k) { this.log.push(["cast", k]); }, settle(p) { this.log.push(["settle", p]); }, play() {}, idle: async () => {}, select() {}, setWorld() {}, restyle() {}, destroy() { this.destroyed = true; } }; }
  return { ctx, calls, made, fake, get settings() { return current; }, S: ctx.XuanpuStage, H: ctx.XuanpuPluginHost, windowListeners };
}

const tick = () => new Promise(r => setTimeout(r, 0));

async function defaultsToCourtyard() {
  const h = harness();
  same(h.S.skins().map(s => s.id), ["builtin:courtyard"]);
  await h.S.load();
  const scene = h.S.createScene(node("div"), { look: () => ({}) });
  assert.equal(scene.id, "courtyard");
  assert.equal(h.S.activeId(), "builtin:courtyard");
  assert.equal(h.S.notice(), "");
  same(h.S.variants(), [{ id: "courtyard", label: "小院" }]);
}

async function chooseSavesOnlyStageFields() {
  const h = harness();
  h.H.register({ plugin_id: "builtin:x", title: "X", slot: "stage-skin", skin: { create: (host, ctx) => Object.assign(h.fake("x"), { ctx }) } });
  await h.S.load();
  const seen = [];
  h.S.onChange(r => seen.push(r));
  h.S.choose("builtin:x");
  h.S.setMode("dev");
  await h.S._state.saving;
  const puts = h.calls.filter(c => c[0] === "PUT").map(c => c[2]);
  same(puts, [{ stage_skin: "builtin:x", version: 3 }, { stage_mode: "dev", version: 4 }]);
  same(seen, ["skin", "mode"]);
  const scene = h.S.createScene(node("div"), {});
  assert.equal(scene.id, "x");
  assert.equal(scene.ctx.mode, "dev");
  // 皮肤自己的设置：只存在自己名下
  scene.ctx.prefs.set({ wall: [1] });
  await h.S._state.saving;
  same(h.settings.stage_prefs, { "builtin:x": { wall: [1] } });
  same(scene.ctx.prefs.get(), { wall: [1] });
  // 选回小院存为空
  h.S.choose("builtin:courtyard");
  await h.S._state.saving;
  assert.equal(h.settings.stage_skin, null);
}

async function versionConflictRetriesOnce() {
  const h = harness();
  await h.S.load();
  h.ctx.entry.settings.version = 1;           // 页面别处拿的是旧版本
  h.S.setMode("dev");
  await h.S._state.saving;
  assert.equal(h.settings.stage_mode, "dev");
}

async function unsupportedOrBrokenFallsBack() {
  const h = harness({ stage_skin: "builtin:heavy" });
  h.H.register({ plugin_id: "builtin:heavy", title: "重皮肤", slot: "stage-skin", skin: { supported: () => false, create: () => h.fake("heavy") } });
  await h.S.load();
  const a = h.S.createScene(node("div"), {});
  assert.equal(a.id, "courtyard");
  assert.match(h.S.notice(), /这台设备显示不了「重皮肤」/);
  assert.equal(h.S.skins().find(s => s.id === "builtin:heavy").available, false);

  const h2 = harness({ stage_skin: "builtin:boom" });
  h2.H.register({ plugin_id: "builtin:boom", title: "会炸", slot: "stage-skin", skin: { create: () => { throw new Error("炸了"); } } });
  await h2.S.load();
  const quiet = console.error; console.error = () => {};
  const b = h2.S.createScene(node("div"), {});
  console.error = quiet;
  assert.equal(b.id, "courtyard");
  assert.match(h2.S.notice(), /「会炸」没能打开/);

  // 选的皮肤还没注册（匠人包的皮肤晚到）：先用小院，注册后通知舞台换上
  const h3 = harness({ stage_skin: "artisan:pkg:late" });
  await h3.S.load();
  const seen = [];
  h3.S.onChange(r => seen.push(r));
  assert.equal(h3.S.createScene(node("div"), {}).id, "courtyard");
  h3.H.register({ plugin_id: "artisan:pkg:late", title: "晚到", slot: "stage-skin", mode: "sandbox_iframe", source_layer: "L1_artisan", entry_url: "/v1/plugins/ui/pkg/1.0.0/index.html", bridge_permissions: ["stage.observe"] });
  h3.S.pluginsChanged();
  same(seen, ["plugins"]);

  // 皮肤报告失败：退回小院
  const h4 = harness({ stage_skin: "builtin:y" });
  h4.H.register({ plugin_id: "builtin:y", title: "Y", slot: "stage-skin", skin: { create: () => h4.fake("y") } });
  await h4.S.load();
  const seen4 = [];
  h4.S.onChange(r => seen4.push(r));
  assert.equal(h4.S.createScene(node("div"), {}).id, "y");
  h4.S.fail("builtin:y", "没加载上");
  same(seen4, ["broken"]);
  assert.equal(h4.S.createScene(node("div"), {}).id, "courtyard");
  assert.equal(h4.S.notice(), "没加载上");
}

async function sandboxSkinProtocol() {
  const h = harness({ stage_skin: "artisan:pkg:stage" });
  // 没声明 stage.observe 的 iframe 皮肤不出现在可选列表里
  h.H.register({ plugin_id: "artisan:pkg:nope", title: "没权限", slot: "stage-skin", mode: "sandbox_iframe", source_layer: "L1_artisan", entry_url: "/x", bridge_permissions: [] });
  h.H.register({ plugin_id: "artisan:pkg:stage", title: "我的舞台", slot: "stage-skin", mode: "sandbox_iframe", source_layer: "L1_artisan", package: "pkg", entry_url: "/v1/plugins/ui/pkg/1.0.0/index.html", bridge_permissions: ["stage.observe"] });
  same(h.S.skins().map(s => s.id), ["builtin:courtyard", "artisan:pkg:stage"]);
  await h.S.load();
  const host = node("div"), picked = [], opened = [];
  const scene = h.S.createScene(host, { onSelect: k => picked.push(k), onStationClick: k => picked.push("station:" + k), open: t => opened.push(t) });
  const frame = host.children[0];
  assert.equal(frame.tagName, "IFRAME");
  assert.equal(frame.attrs.sandbox, "allow-scripts");
  assert.equal(frame.attrs.src, "/v1/plugins/ui/pkg/1.0.0/index.html");
  const win = frame.contentWindow;
  // 皮肤没说 ready 之前什么都不发
  scene.cast(["fin"]);
  scene.settle({ fin: { at: "station", station: "books" } });
  scene.setWorld({ todos: [{ id: "t1", title: "回电话", done: false }] });
  assert.equal(win.posted.length, 0);
  const send = (data, source = win) => h.S.handleMessage({ source, data });
  assert.equal(await send({ type: "xuanpu:stage_intent", intent: "ready" }), true);
  same(win.posted.map(m => m.op), ["init", "cast", "world", "settle"]);
  same(win.posted[1].data, ["butler", "fin"]);
  assert.equal(win.posted[0].data.mode, "normal");
  scene.setFeed({ version: 1, spans: [] });
  assert.equal(win.posted.at(-1).op, "feed");
  // 点击交回宿主；不认识的去处被挡下
  await send({ type: "xuanpu:stage_intent", intent: "select", key: "fin" });
  await send({ type: "xuanpu:stage_intent", intent: "station", key: "books" });
  await send({ type: "xuanpu:stage_intent", intent: "open", target: "pending:p1" });
  await send({ type: "xuanpu:stage_intent", intent: "open", target: "javascript:alert(1)" });
  same(picked, ["fin", "station:books"]);
  same(opened, ["pending:p1"]);
  // 别的窗口发来的消息不认
  assert.equal(await send({ type: "xuanpu:stage_intent", intent: "select", key: "x" }, { postMessage() {} }), false);
  // 没有 stage.audit 就拿不到入参与返回
  const replies = [];
  const source = Object.assign(win, { postMessage(m) { replies.push(m); } });
  await send({ type: "xuanpu:stage_intent", intent: "audit", reqId: "r1", trace_id: "tr", span_id: "sp" }, source);
  assert.equal(replies[0].error, "permission_denied");
  assert.equal(h.calls.some(c => c[1].startsWith("/v1/traces/")), false);
  // idle：皮肤说播完才兑现
  let done = false;
  scene.idle().then(() => { done = true; });
  await tick();
  assert.equal(done, false);
  await send({ type: "xuanpu:stage_intent", intent: "idle" });
  await tick();
  assert.equal(done, true);
  scene.destroy();
  assert.equal(host.children.length, 0);
  assert.equal(await send({ type: "xuanpu:stage_intent", intent: "select", key: "fin" }), false);
}

async function sandboxAuditWithPermission() {
  const h = harness({ stage_skin: "artisan:pkg:dev" });
  h.H.register({ plugin_id: "artisan:pkg:dev", title: "开发者舞台", slot: "stage-skin", mode: "sandbox_iframe", source_layer: "L1_artisan", entry_url: "/e", bridge_permissions: ["stage.observe", "stage.audit"] });
  await h.S.load();
  const host = node("div");
  h.S.createScene(host, {});
  const win = host.children[0].contentWindow, replies = [];
  await h.S.handleMessage({ source: win, data: { type: "xuanpu:stage_intent", intent: "ready" } });
  win.postMessage = m => replies.push(m);
  await h.S.handleMessage({ source: win, data: { type: "xuanpu:stage_intent", intent: "audit", reqId: "r2", trace_id: "tr", span_id: "sp" } });
  same(JSON.parse(JSON.stringify(replies[0])), { type: "xuanpu:stage", op: "audit", reqId: "r2", data: { arguments: { q: 1 }, output: "ok" } });
  assert.ok(h.calls.some(c => c[1] === "/v1/traces/tr/spans/sp/audit"));
}

// 真实舞台（courtyard-stage.js）经皮肤宿主建场景：换皮肤时卸下旧场景、把此刻的事实补给新场景；setFeed 拿到完整事实
async function stageRemountsAndFeeds() {
  const h = harness();
  const dir = process.argv[2];
  const doc = { createElement: tag => node(tag), createElementNS: (ns, tag) => node(tag) };
  Object.assign(h.ctx, {
    document: doc, localStorage: undefined,
    button: (label, onClick, cls) => { const b = node("button"); b.textContent = label; b.className = cls || ""; b.addEventListener("click", onClick); return b; },
  });
  const routes = {
    "/v1/assistant/artisans": { items: [{ package: "fin", name: "财务匠人", entry: "x" }] },
  };
  const base = h.ctx.entryApi;
  h.ctx.entryApi = async (method, url, opts) => (routes[url] ? routes[url] : url.startsWith("/v1/workspace/items") || url.startsWith("/v1/reminders") || url.startsWith("/v1/people") ? { items: [] } : base(method, url, opts));
  for (const name of ["courtyard-art.js", "courtyard-model.js", "courtyard-stage.js"]) vm.runInContext(fs.readFileSync(path.join(dir, name), "utf8"), h.ctx, { filename: name });
  const feeds = [], made = [];
  h.H.register({ plugin_id: "builtin:rec", title: "记录", slot: "stage-skin", skin: { create: (host, ctx) => { const sc = Object.assign(h.fake("rec"), { ctx, worlds: [], setFeed(f) { feeds.push(JSON.parse(JSON.stringify(f))); }, setWorld(p) { this.worlds.push(p); }, setMode(m) { this.mode = m; } }); made.push(sc); return sc; } } });
  const stageEl = node("section");
  assert.equal(h.ctx.Courtyard.stage.mount(stageEl, {}), true);
  for (let i = 0; i < 5; i++) await tick();
  assert.equal(h.ctx.XuanpuStage.activeId(), "builtin:courtyard");
  // 舞台条上有画面选择与天眼开关
  const all = []; const walk = n => { for (const c of n.children || []) { all.push(c); walk(c); } }; walk(stageEl);
  assert.ok(all.some(n => n.className === "cy-skin-select"));
  assert.ok(all.some(n => String(n.className).startsWith("cy-eye-btn")));
  // 换成记录皮肤：新场景拿到名册与世界数据
  h.ctx.XuanpuStage.choose("builtin:rec");
  await h.S._state.saving;
  const rec = made.at(-1);
  assert.ok(rec, "换皮肤后应挂上新场景");
  same(rec.log[0], ["cast", ["fin"]]);
  assert.ok(rec.worlds.some(w => Array.isArray(w.artisans) && w.artisans[0].package === "fin"));
  assert.equal(feeds.at(-1).version, 1);
  same(feeds.at(-1).roster, [{ package: "fin", name: "财务匠人", description: "" }]);
  assert.equal(feeds.at(-1).trace, null);
  // 天眼：皮肤收到视图、事实里写明视图
  h.ctx.XuanpuStage.setMode("dev");
  assert.equal(rec.mode, "dev");
  assert.equal(feeds.at(-1).mode, "dev");
  // 焦点：一次请求的事实原样交给皮肤
  const T = s => new Date(Date.UTC(2026, 10, 28, 8, 0, s)).toISOString();
  const spans = [
    { span_id: "b", kind: "butler", name: "butler", parent_span_id: null, state: "running", started_at: T(0), ended_at: null, ref: null, say: null },
    { span_id: "d", kind: "dispatch", name: "fin/check", parent_span_id: "b", state: "running", started_at: T(1), ended_at: null, ref: "dsp_1", say: null },
  ];
  const state = { prev: spans, sel: null, progress: { traceId: "tr_1", header: { title: "butler" } }, details: () => ({ dispatch: id => (id === "dsp_1" ? { instruction: "对账", items: [] } : undefined), group: () => undefined, reply: () => "", step: () => "" }) };
  h.ctx.Courtyard.stage.focus(state);
  const f = feeds.at(-1);
  assert.equal(f.trace.trace_id, "tr_1");
  assert.equal(f.trace.active, true);
  assert.equal(f.spans.length, 2);
  same(Object.keys(f.dispatches), ["dsp_1"]);
  assert.equal(f.summary.state, "正在办");
  // 换回小院：旧场景被卸下
  h.ctx.XuanpuStage.choose("builtin:courtyard");
  assert.equal(rec.destroyed, true);
  assert.equal(h.ctx.XuanpuStage.activeId(), "builtin:courtyard");
}

// 不注入偏好：读写都走原来的 /v1/workspace/settings
async function defaultPrefsUseWorkspaceSettings() {
  const h = harness({ stage_skin: "builtin:x", stage_mode: "dev", stage_prefs: { "builtin:x": { a: 1 } } });
  assert.equal(await h.S.load(), true);
  same(h.calls.map(c => c.slice(0, 2)), [["GET", "/v1/workspace/settings"]]);
  assert.equal(h.S.chosen(), "builtin:x");
  assert.equal(h.S.mode(), "dev");
  h.S.setMode("normal");
  await h.S._state.saving;
  same(h.calls.at(-1), ["PUT", "/v1/workspace/settings", { stage_mode: "normal", version: 3 }]);
}

// 注入偏好：读写都交给注入的实现，字段是 skin / mode / skinPrefs，不碰 /v1/workspace/settings
async function injectedPrefsReplaceWorkspaceSettings() {
  const h = harness();
  const saved = [];
  let loads = 0;
  const prefs = {
    load: async () => { loads += 1; return { skin: "builtin:x", mode: "dev", skinPrefs: { "builtin:x": { wall: [2] } } }; },
    save: async patch => { saved.push(JSON.parse(JSON.stringify(patch))); },
  };
  h.H.register({ plugin_id: "builtin:x", title: "X", slot: "stage-skin", skin: { create: (host, ctx) => Object.assign(h.fake("x"), { ctx }) } });
  assert.throws(() => h.S.configure({ prefs: { load: async () => ({}) } }), /prefs/);
  h.S.configure({ prefs });
  assert.equal(await h.S.load(), true);
  assert.equal(loads, 1);
  assert.equal(h.S.chosen(), "builtin:x");
  assert.equal(h.S.mode(), "dev");
  const scene = h.S.createScene(node("div"), {});
  assert.equal(scene.id, "x");
  same(scene.ctx.prefs.get(), { wall: [2] });
  h.S.setMode("normal");
  h.S.choose("builtin:courtyard");
  scene.ctx.prefs.set({ wall: [3] });
  await h.S._state.saving;
  same(saved, [{ mode: "normal" }, { skin: null }, { skinPrefs: { "builtin:x": { wall: [3] } } }]);
  same(h.calls.filter(c => c[1] === "/v1/workspace/settings"), []);
  // 注入的读取没给出结果：当作没读到，不改当前选择
  h.S.configure({ prefs: { load: async () => null, save: async () => {} } });
  assert.equal(await h.S.load(), false);
  // 注入的保存失败：报出来，不吞
  const errors = [];
  h.ctx.report = e => errors.push(e.message);
  h.S.configure({ prefs: { load: async () => ({}), save: async () => { throw new Error("存不上"); } } });
  h.S.setMode("dev");
  await h.S._state.saving.catch(() => {});
  await tick();
  same(errors, ["存不上"]);
  // 测试复位后回到默认实现
  h.S._reset();
  await h.S.load();
  same(h.calls.filter(c => c[1] === "/v1/workspace/settings").map(c => c[0]), ["GET"]);
}

(async () => {
  await defaultsToCourtyard();
  await defaultPrefsUseWorkspaceSettings();
  await injectedPrefsReplaceWorkspaceSettings();
  await stageRemountsAndFeeds();
  await chooseSavesOnlyStageFields();
  await versionConflictRetriesOnce();
  await unsupportedOrBrokenFallsBack();
  await sandboxSkinProtocol();
  await sandboxAuditWithPermission();
  console.log("stage skins passed");
})().catch(error => { console.error(error); process.exit(1); });
