// 第一版主壳行为测试的共用夹具：在 Node 的 vm 里搭一个假浏览器（假 DOM、假 fetch、地址与历史、假时钟），跑真脚本。
//
// 用法一览（后续任务都按这里的接口写测试）：
//   const h = require("./harness.cjs");
//   const env = h.createEnv({ url: "/", language: "zh-CN", routes: { "GET /v2/me": () => me }, embedded: false });
//   env.loadPage("v1/index.html");          // 把页面骨架解析进 env.document（不执行其中脚本）
//   env.run(h.coreScripts());               // 按 index.html 的顺序在同一 vm 上下文里跑首屏脚本；也可 h.runScripts(env, [...])
//                                          （小院场景换成记账替身，见 coreScripts 与 stub_courtyard_scene.js）
//   const shell = await h.startShell(env);  // 调 XV1.shell.start 并等到首屏画完
//   await env.flush();                      // 让排队的 Promise、fetch 响应、按需脚本都跑完（不推进假时钟）
//   await env.tick(1000);                   // 推进假时钟 1000 毫秒，按到期顺序跑 setTimeout/setInterval/requestAnimationFrame
//
// 路由表（假 fetch）：键是 "方法 路径"，路径段可写 ":名字"（进 req.params）或以 "*" 结尾（前缀匹配）；
//   值是函数 (req) => 回应，或一个固定回应。回应可以是：普通值（200 JSON）、h.json(body, {status, headers, delay})、
//   h.apiError(status, code, message, {delay})、h.text(body, {status, headers, delay})、原生 Response，或 env.sse() 给的流。
//   req = {method, url, path, query, params, headers(小写键), body(JSON 已解析 / FormData / 原文), signal}。
//   每次调用记进 env.calls（同上形状）；没有匹配的路由回 404 信封并记进 env.unmatched。env.route(key, handler) 运行中增改路由。
//   env.assertNoUnmatched() 在 env.unmatched 非空时抛错（列出那些请求）；测试收尾时调用，页面发了没人接的请求就失败。
//   env.callsTo("GET /v2/me") 按同样的写法筛调用记录。delay 用假时钟计时：要 env.tick 才会回。
// 事件流：const s = env.sse(); 路由里返回 s；s.send({id, event, data}) 推一帧、s.comment("keepalive")、s.close()、s.fail()；
//   s.connections 是每次连接的记录（含请求），断开（abort）后 s.open 为 false。
// 其他：env.window（vm 全局）、env.document、env.location、env.history（back/forward 异步派发 popstate）、
//   env.logs（console 每条 {level, args}）、env.logsAt("warn")、env.scripts（按需插入的 <script src> 地址）、
//   env.pageLoads（整页跳转：location.assign/replace、未拦截的链接点击）、env.now()（假时钟毫秒）、env.media（matchMedia 查询结果表）、
//   env.storage（localStorage 的 Map）。
//   h.allText(root, {visibleOnly}) 取子树里主人读得到的文字（文本、placeholder/title/aria-label/alt、输入框与文本框当前的值），
//     用来查「页面上写了什么」。
//   h.allStrings(root) 取子树里一切字符串：文本节点（含 script/style、含 hidden 子树）、每个元素的全部属性值（value、data-*、
//     href……）、input/textarea/select 当前的值；用来查「DOM 里还留没留着某段原文」（例如密钥提交后不留明文），不要用 allText 查这个。
//   h.loadFixture(name) 读 tests/web/v1/fixtures/<name>.json（每次给新副本）。h.fileList(files)、h.dataTransfer(files) 造文件列表与拖放数据。
//   注意：vm 里造出来的数组与对象原型属于另一个 realm，assert.deepStrictEqual 会判不等；先 h.plain(value) 转成本 realm 的普通值再比。
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { FakeEvent, FakeEventTarget, FakeNode, FakeElement, FakeDocument, parseHtmlInto, walk } = require("./fake_dom.cjs");

const STATIC_DIR = path.resolve(__dirname, "../../../web/static");
const FIXTURES_DIR = path.join(__dirname, "fixtures");
const ORIGIN = "http://xuanpu.test";
const REPLY = Symbol("harness.reply");
const DEFAULT_NOW = Date.parse("2026-12-01T01:00:00.000Z");
// 首屏脚本里换成测试替身的旧入口脚本（见 coreScripts）
const SUBSTITUTES = { "courtyard-scene.js": path.join(__dirname, "stub_courtyard_scene.js") };

/** 读夹具：tests/web/v1/fixtures/<name>.json，每次解析出新对象，测试改了也不影响别的用例。 */
function loadFixture(name) {
  return JSON.parse(fs.readFileSync(path.join(FIXTURES_DIR, name + ".json"), "utf8"));
}

/** 构造一个回应：JSON 体，可带状态码、响应头与假时钟延迟。 */
function json(body, opts = {}) {
  return { [REPLY]: true, status: opts.status ?? 200, headers: { "content-type": "application/json", ...(opts.headers || {}) }, body: body === undefined ? null : JSON.stringify(body), delay: opts.delay || 0 };
}
/** 构造一个错误信封回应 {"error": {code, message}}。 */
function apiError(status, code, message, opts = {}) {
  return json({ error: { code, message: message ?? code } }, { ...opts, status });
}
/** 构造一个文本回应（204 等无体回应用 text(null, {status: 204})）。 */
function text(body, opts = {}) {
  return { [REPLY]: true, status: opts.status ?? 200, headers: { "content-type": "text/plain; charset=utf-8", ...(opts.headers || {}) }, body: body === null ? null : String(body), delay: opts.delay || 0 };
}

/** 把 vm 里的值转成本 realm 的普通 JSON 值，便于 deepStrictEqual 比较。 */
function plain(value) {
  return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}

/** 文件列表：数组外加 item(i)，可直接赋给 input.files。 */
function fileList(files) {
  const list = [...files];
  list.item = i => list[i] || null;
  return list;
}
/** 拖放 / 粘贴用的 dataTransfer：files 与 items（kind=file，可 getAsFile）。 */
function dataTransfer(files) {
  return { files: fileList(files), items: files.map(f => ({ kind: "file", type: f.type, getAsFile: () => f })), types: files.length ? ["Files"] : [] };
}

/** 子树里全部可读文字：文本节点、placeholder/title/aria-label/alt 属性、输入框与文本框的值；visibleOnly 时跳过 hidden 的子树。 */
function allText(root, opts = {}) {
  const parts = [];
  const visit = node => {
    if (node.nodeType === 3) { parts.push(node.data); return; }
    if (node.nodeType === 1) {
      if (opts.visibleOnly && node.hidden) return;
      if (node.localName === "script" || node.localName === "style") return;
      for (const attr of ["placeholder", "title", "aria-label", "alt"]) if (node.hasAttribute(attr)) parts.push(node.getAttribute(attr));
      if ((node.localName === "input" || node.localName === "textarea") && node.value) parts.push(node.value);
    }
    for (const child of node.childNodes) visit(child);
  };
  visit(root.documentElement || root);
  return parts.join("\n");
}

/** 子树里的一切字符串：文本节点、全部属性值、表单控件当前的值；不跳过 hidden、script、style。 */
function allStrings(root) {
  const parts = [];
  const visit = node => {
    if (node.nodeType === 3) { parts.push(node.data); return; }
    if (node.nodeType === 1) {
      for (const name of node.getAttributeNames()) parts.push(node.getAttribute(name));
      if (["input", "textarea", "select"].includes(node.localName)) parts.push(node.value);
    }
    for (const child of node.childNodes) visit(child);
  };
  visit(root.documentElement || root);
  return parts.join("\n");
}

/**
 * 首屏脚本：按 index.html 里 <script src="/assets/..."> 的顺序，给出相对 web/static 的路径。
 * 旧入口的小院场景（courtyard-scene.js）用 innerHTML 拼插画，假 DOM 不支持，这里换成记账替身 stub_courtyard_scene.js（绝对路径）。
 */
function coreScripts(page = "v1/index.html") {
  const html = fs.readFileSync(path.join(STATIC_DIR, page), "utf8").replace(/<!--[\s\S]*?-->/g, "");
  return [...html.matchAll(/<script[^>]*\ssrc="\/assets\/([^"?]+)(?:\?[^"]*)?"/g)].map(m => (m[1] in SUBSTITUTES ? SUBSTITUTES[m[1]] : m[1]));
}

/** 在同一个 vm 上下文里按顺序跑真脚本；target 是 createEnv 的结果或 vm 上下文，路径相对 web/static（也可绝对路径）。 */
function runScripts(target, files) {
  const context = target.context || target;
  for (const file of files) {
    const full = path.isAbsolute(file) ? file : path.join(STATIC_DIR, file);
    vm.runInContext(fs.readFileSync(full, "utf8"), context, { filename: full });
  }
}

/** 启动主壳：调 XV1.shell.start（默认以 vm 全局为 root），等首屏画完再 flush 一轮。 */
async function startShell(env, extra = {}) {
  const shell = await env.window.XV1.shell.start({ root: env.window, ...extra });
  await env.flush();
  return shell;
}

/** 路由键 "GET /v2/x/:id" 编译成匹配函数。 */
function compileRoute(key) {
  const [method, pattern] = key.trim().split(/\s+/, 2);
  if (!method || !pattern) throw new Error("harness: route key must be 'METHOD /path': " + key);
  const prefix = pattern.endsWith("*");
  const segs = (prefix ? pattern.slice(0, -1) : pattern).split("/");
  return (m, pathname) => {
    if (m !== method.toUpperCase()) return null;
    const parts = pathname.split("/");
    if (prefix ? parts.length < segs.length : parts.length !== segs.length) return null;
    const params = {};
    for (let i = 0; i < segs.length; i++) {
      if (prefix && i === segs.length - 1) { if (!parts.slice(i).join("/").startsWith(segs[i])) return null; continue; }
      if (segs[i].startsWith(":")) params[segs[i].slice(1)] = decodeURIComponent(parts[i]);
      else if (segs[i] !== parts[i]) return null;
    }
    return params;
  };
}

/** 假时钟：可推进的毫秒数与一张定时器表（setTimeout/setInterval/requestAnimationFrame 共用）。 */
function createClock(start, flush) {
  const timers = new Map();
  let seq = 0;
  const clock = { now: start, errors: [] };
  const add = (fn, ms, args, repeat) => {
    if (typeof fn !== "function") throw new TypeError("harness: timer callback must be a function");
    const id = ++seq;
    const delay = Math.max(0, Number(ms) || 0);
    timers.set(id, { id, fn, args, due: clock.now + delay, every: repeat ? Math.max(1, delay) : 0 });
    return id;
  };
  clock.setTimeout = (fn, ms, ...args) => add(fn, ms, args, false);
  clock.setInterval = (fn, ms, ...args) => add(fn, ms, args, true);
  clock.clearTimeout = id => { timers.delete(id); };
  clock.clearInterval = clock.clearTimeout;
  clock.requestAnimationFrame = fn => add(() => fn(clock.now - start), 16, [], false);
  clock.cancelAnimationFrame = clock.clearTimeout;
  clock.pending = () => timers.size;
  /** 推进 ms：每个到期的定时器按 (到期时间, 登记顺序) 跑，跑完一个就 flush 一轮微任务；定时器里抛错在推进结束后统一抛出。 */
  clock.tick = async ms => {
    const end = clock.now + Math.max(0, ms);
    const errors = [];
    await flush();
    for (;;) {
      let next = null;
      for (const t of timers.values()) if (t.due <= end && (!next || t.due < next.due || (t.due === next.due && t.id < next.id))) next = t;
      if (!next) break;
      clock.now = Math.max(clock.now, next.due);
      if (next.every) next.due += next.every; else timers.delete(next.id);
      try { next.fn(...next.args); } catch (err) { errors.push(err); }
      await flush();
    }
    clock.now = end;
    await flush();
    if (errors.length) { clock.errors.push(...errors); throw errors.length === 1 ? errors[0] : new AggregateError(errors, "harness: timer callbacks threw"); }
  };
  return clock;
}

/** 假地址：href/pathname/search/hash/origin，assign/replace 记成整页跳转。 */
function createLocation(env, initial) {
  let url = new URL(initial, ORIGIN);
  const location = {
    get href() { return url.href; }, set href(v) { location.assign(v); },
    get origin() { return url.origin; }, get protocol() { return url.protocol; }, get host() { return url.host; },
    get pathname() { return url.pathname; }, get search() { return url.search; }, get hash() { return url.hash; },
    assign(v) { url = new URL(v, url); env.pageLoads.push({ kind: "assign", url: url.href }); },
    replace(v) { url = new URL(v, url); env.pageLoads.push({ kind: "replace", url: url.href }); },
    reload() { env.pageLoads.push({ kind: "reload", url: url.href }); },
    toString() { return url.href; },
    _set(v) { url = new URL(v, url); },
  };
  return location;
}

/** 假历史：pushState/replaceState 只改地址；back/forward/go 异步派发 popstate（像浏览器那样）。 */
function createHistory(env) {
  const entries = [{ state: null, url: env.location.href }];
  let index = 0;
  const go = n => {
    const target = index + n;
    if (n === 0 || target < 0 || target >= entries.length) return;
    index = target;
    env.location._set(entries[index].url);
    setImmediate(() => env.windowTarget.dispatchEvent(new FakeEvent("popstate", { state: entries[index].state })));
  };
  return {
    get length() { return entries.length; },
    get state() { return entries[index].state; },
    pushState(state, _title, url) {
      entries.splice(index + 1);
      if (url !== undefined && url !== null) env.location._set(url);
      entries.push({ state: state ?? null, url: env.location.href });
      index = entries.length - 1;
    },
    replaceState(state, _title, url) {
      if (url !== undefined && url !== null) env.location._set(url);
      entries[index] = { state: state ?? null, url: env.location.href };
    },
    back() { go(-1); }, forward() { go(1); }, go,
    entries,
  };
}

/** 读请求体：JSON 头的字符串解析成对象，FormData 原样，其余原文。 */
function readBody(init, headers) {
  const body = init.body;
  if (body === undefined || body === null) return null;
  if (typeof body === "string" && String(headers["content-type"] || "").includes("application/json")) return JSON.parse(body);
  return body;
}

/** 把路由处理结果变成原生 Response（delay 用假时钟等）。 */
async function toResponse(env, out, req) {
  if (out && typeof out.reply === "function" && out.isSse) return out.reply(req);
  if (out instanceof Response) return out;
  const spec = out && out[REPLY] ? out : json(out);
  if (spec.delay) await env.sleep(spec.delay, req.signal);
  const noBody = spec.status === 204 || spec.status === 304;
  return new Response(noBody ? null : spec.body, { status: spec.status, headers: spec.headers });
}

/** 假 fetch：按路由表回应，记录每次调用；signal 已中止或等待中中止时以 AbortError 拒绝。 */
function createFetch(env) {
  return async function fetch(input, init = {}) {
    const url = new URL(typeof input === "string" ? input : String(input.url || input), env.location.href);
    const method = String(init.method || "GET").toUpperCase();
    const headers = Object.fromEntries(new Headers(init.headers || {}).entries());
    const req = {
      method, url: url.href, path: url.pathname, query: Object.fromEntries(url.searchParams.entries()),
      params: {}, headers, body: readBody(init, headers), credentials: init.credentials, signal: init.signal || null,
    };
    env.calls.push(req);
    if (req.signal && req.signal.aborted) throw new DOMException("aborted", "AbortError");
    for (const [key, route] of env.routeTable) {
      const params = route.match(method, url.pathname);
      if (!params) continue;
      req.params = params;
      const out = typeof route.handler === "function" ? await route.handler(req) : route.handler;
      return toResponse(env, out, req);
    }
    env.unmatched.push(method + " " + url.pathname);
    return toResponse(env, apiError(404, "not_found", "harness: no route for " + method + " " + url.pathname), req);
  };
}

/** 可控的 SSE 流：路由里返回它，每次请求开一条新连接；send/comment 写进最新的打开连接。 */
function createSse() {
  const encoder = new TextEncoder();
  const sse = { isSse: true, connections: [] };
  const current = () => {
    const conn = sse.connections[sse.connections.length - 1];
    if (!conn || !conn.open) throw new Error("harness: sse has no open connection");
    return conn;
  };
  sse.reply = req => {
    const conn = { req, open: true, controller: null };
    const stream = new ReadableStream({ start(c) { conn.controller = c; }, cancel() { conn.open = false; } });
    if (req.signal) req.signal.addEventListener("abort", () => { if (conn.open) { conn.open = false; conn.controller.error(new DOMException("aborted", "AbortError")); } });
    sse.connections.push(conn);
    return new Response(stream, { status: 200, headers: { "content-type": "text/event-stream" } });
  };
  /** 推一帧：{id, event, data}，data 是对象时 JSON 序列化。 */
  sse.send = frame => {
    const lines = [];
    if (frame.id !== undefined) lines.push("id: " + frame.id);
    if (frame.event) lines.push("event: " + frame.event);
    const data = typeof frame.data === "string" ? frame.data : JSON.stringify(frame.data);
    for (const line of data.split("\n")) lines.push("data: " + line);
    current().controller.enqueue(encoder.encode(lines.join("\n") + "\n\n"));
  };
  sse.comment = note => current().controller.enqueue(encoder.encode(": " + note + "\n\n"));
  sse.close = () => { const c = current(); c.open = false; c.controller.close(); };
  sse.fail = () => { const c = current(); c.open = false; c.controller.error(new TypeError("network error")); };
  Object.defineProperty(sse, "open", { get: () => sse.connections.some(c => c.open) });
  return sse;
}

/** 按需脚本：<script src="/assets/..."> 插进文档后，异步读 web/static 下的文件在同一上下文执行，再派发 load（找不到派发 error）。 */
function loadInsertedScript(env, el) {
  const src = el.getAttribute("src");
  env.scripts.push(src);
  const url = new URL(src, env.location.href);
  const rel = url.pathname.startsWith("/assets/") ? url.pathname.slice("/assets/".length) : null;
  setImmediate(() => {
    const full = rel && path.join(STATIC_DIR, rel);
    if (!full || !fs.existsSync(full)) { el.dispatchEvent(new FakeEvent("error")); return; }
    runScripts(env, [full]);
    el.dispatchEvent(new FakeEvent("load"));
  });
}

/** 简单的 Storage：getItem/setItem/removeItem/clear，底层是 env.storage 这张 Map。 */
function createStorage(map) {
  return {
    getItem: k => (map.has(String(k)) ? map.get(String(k)) : null),
    setItem: (k, v) => { map.set(String(k), String(v)); },
    removeItem: k => { map.delete(String(k)); },
    clear: () => map.clear(),
    get length() { return map.size; },
  };
}

/** 事件构造器：都落到 FakeEvent；CustomEvent 带 detail。 */
function eventClasses() {
  class CustomEvent extends FakeEvent { constructor(type, init = {}) { super(type, init); this.detail = init.detail ?? null; } }
  const alias = () => class extends FakeEvent {};
  return {
    Event: FakeEvent, CustomEvent, KeyboardEvent: alias(), MouseEvent: alias(), InputEvent: alias(), FocusEvent: alias(),
    DragEvent: alias(), ClipboardEvent: alias(), PopStateEvent: alias(), ErrorEvent: alias(),
  };
}

/** vm 全局：浏览器常用的全局对象与函数。 */
function buildGlobals(env, opts) {
  const clock = env.clock;
  class FakeDate extends Date {
    constructor(...args) { if (args.length === 0) super(clock.now); else super(...args); }
    static now() { return clock.now; }
  }
  const log = level => (...args) => { env.logs.push({ level, args }); if (opts.echo) console[level === "debug" ? "log" : level](...args); };
  let uuid = 0;
  return {
    document: env.document, location: env.location, history: env.history,
    navigator: { language: opts.language ?? "en-US", languages: [opts.language ?? "en-US"], userAgent: "xuanpu-harness", onLine: true },
    fetch: env.fetch, console: { log: log("log"), info: log("info"), warn: log("warn"), error: log("error"), debug: log("debug") },
    setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout, setInterval: clock.setInterval, clearInterval: clock.clearInterval,
    requestAnimationFrame: clock.requestAnimationFrame, cancelAnimationFrame: clock.cancelAnimationFrame,
    queueMicrotask, structuredClone, Date: FakeDate, performance: { now: () => clock.now - env.startedAt },
    URL, URLSearchParams, Headers, Request, Response, FormData, Blob, File, TextEncoder, TextDecoder,
    ReadableStream, AbortController, AbortSignal, DOMException,
    crypto: { randomUUID: () => "00000000-0000-4000-8000-" + String(++uuid).padStart(12, "0"), getRandomValues: a => globalThis.crypto.getRandomValues(a), subtle: globalThis.crypto.subtle },
    localStorage: createStorage(env.storage), sessionStorage: createStorage(new Map()),
    matchMedia: q => ({ matches: Boolean(env.media[q]), media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }),
    getComputedStyle: el => el.style, innerWidth: opts.width ?? 1280, innerHeight: opts.height ?? 800, devicePixelRatio: 1,
    Node: FakeNode, Element: FakeElement, HTMLElement: FakeElement, EventTarget: FakeEventTarget,
    ...eventClasses(),
  };
}

/**
 * 建一个假浏览器环境。opts：url（起始地址，默认 "/"）、language（navigator.language，默认 "en-US"）、
 * routes（路由表）、embedded（true 时 window.top 不是自己）、now（假时钟起点毫秒）、width/height、media、echo（console 也打到终端）。
 */
function createEnv(opts = {}) {
  const env = { calls: [], unmatched: [], logs: [], scripts: [], pageLoads: [], storage: new Map(), media: { ...(opts.media || {}) }, routeTable: [] };
  const flush = async (rounds = 25) => { for (let i = 0; i < rounds; i++) await new Promise(r => setImmediate(r)); };
  env.flush = flush;
  env.clock = createClock(opts.now ?? DEFAULT_NOW, flush);
  env.startedAt = env.clock.now;
  env.now = () => env.clock.now;
  env.tick = ms => env.clock.tick(ms);
  /** 假时钟上等 ms 毫秒；signal 中止时以 AbortError 拒绝。 */
  env.sleep = (ms, signal) => new Promise((resolve, reject) => {
    const id = env.clock.setTimeout(resolve, ms);
    if (signal) signal.addEventListener("abort", () => { env.clock.clearTimeout(id); reject(new DOMException("aborted", "AbortError")); });
  });
  env.route = (key, handler) => {
    env.routeTable = env.routeTable.filter(([k]) => k !== key);
    env.routeTable.push([key, { match: compileRoute(key), handler }]);
  };
  for (const [key, handler] of Object.entries(opts.routes || {})) env.route(key, handler);
  env.callsTo = key => { const match = compileRoute(key); return env.calls.filter(c => match(c.method, c.path)); };
  env.logsAt = level => env.logs.filter(l => l.level === level);
  env.assertNoUnmatched = () => {
    if (env.unmatched.length) throw new Error("harness: requests with no matching route: " + env.unmatched.join(", "));
  };
  env.sse = createSse;
  env.windowTarget = new FakeEventTarget();
  env.location = createLocation(env, opts.url || "/");
  env.history = createHistory(env);
  env.fetch = createFetch(env);
  env.document = new FakeDocument({
    inserted: el => { if (el.localName === "script" && el.getAttribute("src")) loadInsertedScript(env, el); },
    navigate: href => env.location.assign(href),
  });
  env.document.defaultView = env.windowTarget;
  env.document.readyState = "complete";
  const sandbox = buildGlobals(env, opts);
  for (const name of ["addEventListener", "removeEventListener", "dispatchEvent"]) sandbox[name] = (...a) => env.windowTarget[name](...a);
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.top = opts.embedded ? { embedder: true } : sandbox;
  env.context = vm.createContext(sandbox);
  env.window = sandbox;
  env.run = files => runScripts(env, files);
  /** 把 web/static 下的页面骨架解析进文档（不执行脚本）。 */
  env.loadPage = page => parseHtmlInto(env.document, fs.readFileSync(path.join(STATIC_DIR, page), "utf8"));
  return env;
}

module.exports = {
  STATIC_DIR, FIXTURES_DIR, ORIGIN, createEnv, runScripts, coreScripts, startShell, loadFixture, allText, allStrings,
  json, apiError, text, plain, fileList, dataTransfer, walk, FakeEvent,
};
