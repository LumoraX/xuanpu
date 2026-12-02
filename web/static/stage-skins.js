// 舞台皮肤宿主（stage-skin 槽位，协议见 docs/architecture/stage-skins.md）。
// 入口页上「管家和匠人此刻在做什么」的画法是插件：小院是一个皮肤，控制中心是另一个，匠人包也可以自带。
// 宿主（courtyard-stage.js）只管事实；这里负责选哪个皮肤、按什么视图画、把事实交给它、把它的点击交回宿主。
// 内置皮肤在页面里运行；匠人包的皮肤只能在 sandbox="allow-scripts" 的 iframe 里运行，事实经 postMessage 推过去。
"use strict";

(function initXuanpuStage() {
  const COURTYARD = "builtin:courtyard";
  const MODES = new Set(["normal", "dev"]);
  const OPEN_TARGETS = new Set(["people", "matters", "files", "todos", "reminders"]);
  const st = { skinId: null, mode: "normal", prefs: {}, loaded: false, active: null, notice: "", listeners: new Set(), saving: Promise.resolve(), broken: new Map() };

  const pluginHost = () => globalThis.XuanpuPluginHost || null;
  const api = () => (typeof entryApi === "function" ? entryApi : null);

  // 能挂上的皮肤：内置皮肤要有 create；iframe 皮肤要有入口并声明了 stage.observe
  function usable(def) {
    if (!def) return false;
    if (def.mode === "sandbox_iframe") return Boolean(def.entry_url) && def.bridge_permissions.includes("stage.observe");
    return Boolean(def.skin && typeof def.skin.create === "function");
  }

  function supported(def) {
    if (def.mode === "sandbox_iframe" || !def.skin || typeof def.skin.supported !== "function") return true;
    try { return Boolean(def.skin.supported()); } catch { return false; }
  }

  function skins() {
    const host = pluginHost();
    return host ? host.list("stage-skin").filter(usable) : [];
  }

  // 本人选的皮肤这台设备上画不出来时退回小院，并说明原因
  function resolve(id) {
    const list = skins();
    const want = id ? list.find(d => d.plugin_id === id) : null;
    if (want && st.broken.has(want.plugin_id)) return { def: skins().find(d => d.plugin_id === COURTYARD) || null, notice: st.broken.get(want.plugin_id) };
    if (want && supported(want)) return { def: want, notice: "" };
    const courtyard = list.find(d => d.plugin_id === COURTYARD) || null;
    if (!id || id === COURTYARD) return { def: courtyard, notice: "" };
    return { def: courtyard, notice: want ? "这台设备显示不了「" + want.title + "」，先用小院。" : "" };
  }

  function emit(reason) {
    for (const fn of st.listeners) {
      try { fn(reason); } catch (error) { console.error("舞台皮肤切换回调出错", error); }
    }
  }

  // 偏好读写是注入的：prefs = {load(): Promise<{skin, mode, skinPrefs} | null>, save(patch): Promise}，
  // patch 的键只有 skin / mode / skinPrefs。旧入口不注入，默认实现就是原来读写 /v1/workspace/settings 的做法；
  // 新主壳经 configure({prefs}) 换成自己的实现（偏好跟着账号走）。
  const workspacePrefs = {
    // 读本人的选择；入口页别处已读过设置就直接用。拿不到接口或页面已换了身份时返回 null
    async load() {
      const call = api();
      if (!call) return null;
      if (globalThis.entry && entry.settings) return fromSettings(entry.settings);
      const epoch = globalThis.entry ? entry.epoch : null;
      const data = await call("GET", "/v1/workspace/settings");
      if (epoch !== null && typeof isStale === "function" && isStale(epoch)) return null;
      if (globalThis.entry) entry.settings = data;
      return fromSettings(data);
    },
    // 只带舞台的三个字段与版本；版本冲突时重读一次再写
    async save(patch) {
      const call = api();
      if (!call || !globalThis.entry) return;
      const fields = toSettings(patch);
      if (!entry.settings) entry.settings = await call("GET", "/v1/workspace/settings");
      try {
        entry.settings = await call("PUT", "/v1/workspace/settings", { json: { ...fields, version: entry.settings.version } });
      } catch (error) {
        if (!error || error.status !== 409) throw error;
        entry.settings = await call("GET", "/v1/workspace/settings");
        entry.settings = await call("PUT", "/v1/workspace/settings", { json: { ...fields, version: entry.settings.version } });
      }
    },
  };
  let prefsImpl = workspacePrefs;

  // /v1/workspace/settings 的字段名 ↔ 注入接口的字段名
  function fromSettings(settings) {
    if (!settings || typeof settings !== "object") return null;
    return { skin: settings.stage_skin, mode: settings.stage_mode, skinPrefs: settings.stage_prefs };
  }

  function toSettings(patch) {
    const out = {};
    if ("skin" in patch) out.stage_skin = patch.skin;
    if ("mode" in patch) out.stage_mode = patch.mode;
    if ("skinPrefs" in patch) out.stage_prefs = patch.skinPrefs;
    return out;
  }

  // 换掉偏好的读写实现；形状不对直接报错，不悄悄退回默认实现
  function configure(options) {
    const prefs = options && options.prefs;
    if (!prefs || typeof prefs.load !== "function" || typeof prefs.save !== "function") {
      throw new TypeError("XuanpuStage.configure 需要 prefs.load 与 prefs.save");
    }
    prefsImpl = prefs;
  }

  function applyPrefs(prefs) {
    st.skinId = typeof prefs.skin === "string" && prefs.skin ? prefs.skin : null;
    st.mode = MODES.has(prefs.mode) ? prefs.mode : "normal";
    st.prefs = prefs.skinPrefs && typeof prefs.skinPrefs === "object" ? { ...prefs.skinPrefs } : {};
  }

  // 读本人的选择（跟着账号走）；读不到（null）时不改当前选择
  async function load() {
    const before = st.skinId + "|" + st.mode;
    const prefs = await prefsImpl.load();
    if (!prefs || typeof prefs !== "object") return false;
    applyPrefs(prefs);
    st.loaded = true;
    if (before !== st.skinId + "|" + st.mode) emit("settings");
    return true;
  }

  // 写一处改动；写入排队，前一次失败不挡后一次。失败交给页面的 report，没有就记到控制台
  function save(patch) {
    const impl = prefsImpl;
    const write = () => impl.save(patch);
    st.saving = st.saving.then(write, write);
    return st.saving.catch(error => {
      if (typeof report === "function") report(error);
      else console.error("舞台偏好没存上", error);
    });
  }

  function choose(id) {
    const next = id && id !== COURTYARD ? id : null;
    if (next === st.skinId) return;
    st.skinId = next;
    emit("skin");
    save({ skin: next });
  }

  function setMode(mode) {
    const next = MODES.has(mode) ? mode : "normal";
    if (next === st.mode) return;
    st.mode = next;
    if (st.active && st.active.scene && typeof st.active.scene.setMode === "function") st.active.scene.setMode(next);
    emit("mode");
    save({ mode: next });
  }

  function savePrefs(skinId, value) {
    if (!value || typeof value !== "object") return;
    st.prefs = { ...st.prefs, [skinId]: value };
    save({ skinPrefs: st.prefs });
  }

  // 皮肤自己发现挂不起来（例如模块下载失败）：这次打开期间不再用它，退回小院
  function fail(pluginId, message) {
    st.broken.set(pluginId, String(message || "这个皮肤没能打开，先用小院。"));
    if (st.active && st.active.id === pluginId) emit("broken");
  }

  function onChange(fn) { st.listeners.add(fn); return () => st.listeners.delete(fn); }

  // 匠人包的皮肤晚于舞台注册：本人选的正是它时，注册后换上
  function pluginsChanged() {
    const { def } = resolve(st.skinId);
    if (def && st.active && st.active.id !== def.plugin_id) emit("plugins");
  }

  async function audit(traceId, spanId) {
    const call = api();
    if (!call || !traceId || !spanId) throw new Error("缺少执行记录");
    return call("GET", "/v1/traces/" + encodeURIComponent(traceId) + "/spans/" + encodeURIComponent(spanId) + "/audit");
  }

  // 给皮肤的上下文：宿主的回调 + 视图、本皮肤自己的设置、看一步的入参与返回
  function contextFor(def, base) {
    const id = def.plugin_id;
    return {
      look: base.look || (() => ({})),
      onSelect: base.onSelect || (() => {}),
      onStationClick: base.onStationClick || (() => {}),
      open: target => openTarget(base, target),
      mode: st.mode,
      prefs: { get: () => ({ ...(st.prefs[id] || {}) }), set: value => savePrefs(id, value) },
      audit,
    };
  }

  function openTarget(base, target) {
    const t = String(target || "");
    if (!OPEN_TARGETS.has(t) && !t.startsWith("pending:")) return false;
    if (typeof base.open === "function") base.open(t);
    return true;
  }

  // 挂上本人选的皮肤；返回场景对象（R7 场景接口）。出错一律退回小院
  function createScene(hostEl, base = {}) {
    const { def, notice } = resolve(st.skinId);
    st.notice = notice;
    if (!def) return null;
    try {
      const scene = def.mode === "sandbox_iframe" ? sandboxScene(hostEl, def, base) : def.skin.create(hostEl, contextFor(def, base));
      if (!scene) throw new Error("皮肤没有返回场景");
      if (typeof scene.setMode === "function") scene.setMode(st.mode);
      st.active = { id: def.plugin_id, scene, def };
      return scene;
    } catch (error) {
      console.error("舞台皮肤挂载失败，退回小院", def.plugin_id, error);
      if (typeof hostEl.replaceChildren === "function") hostEl.replaceChildren();
      const courtyard = skins().find(d => d.plugin_id === COURTYARD);
      if (!courtyard || def.plugin_id === COURTYARD) throw error;
      st.notice = "「" + def.title + "」没能打开，先用小院。";
      const scene = courtyard.skin.create(hostEl, contextFor(courtyard, base));
      st.active = { id: COURTYARD, scene, def: courtyard };
      return scene;
    }
  }

  // ---------- 匠人包的皮肤：沙盒 iframe + 消息 ----------
  // 宿主 → 皮肤 {type:"xuanpu:stage", op, data}；皮肤 → 宿主 {type:"xuanpu:stage_intent", intent, ...}
  const frames = new Map();
  let listening = false;

  function plain(value) {
    try { return JSON.parse(JSON.stringify(value === undefined ? null : value)); } catch { return null; }
  }

  function sandboxScene(hostEl, def, base) {
    ensureListener();
    const frame = el("iframe", null, "stage-skin-frame");
    frame.setAttribute("sandbox", "allow-scripts");
    frame.setAttribute("referrerpolicy", "no-referrer");
    frame.setAttribute("title", def.title);
    frame.setAttribute("src", def.entry_url);
    hostEl.appendChild(frame);
    const ctx = contextFor(def, base);
    const last = { cast: null, settle: null, world: {}, feed: null, select: null };
    let idleWaiters = [];
    const meta = { def, ctx, frame, last, ready: false, flushIdle: () => { const w = idleWaiters; idleWaiters = []; for (const fn of w) fn(); } };
    const post = (op, data) => {
      if (!meta.ready || !frame.contentWindow) return;
      frame.contentWindow.postMessage({ type: "xuanpu:stage", op, data: plain(data) }, "*");
    };
    meta.post = post;
    meta.replay = () => {
      post("init", { plugin_id: def.plugin_id, mode: st.mode, prefs: ctx.prefs.get(), permissions: [...def.bridge_permissions] });
      if (last.cast) post("cast", last.cast);
      post("world", last.world);
      if (last.settle) post("settle", last.settle);
      if (last.feed) post("feed", last.feed);
      if (last.select) post("select", last.select);
    };
    const bind = () => { if (frame.contentWindow) frames.set(frame.contentWindow, meta); };
    bind();
    if (typeof frame.addEventListener === "function") frame.addEventListener("load", bind);
    return {
      cast: keys => { last.cast = [...new Set(["butler", ...(keys || [])])]; post("cast", last.cast); },
      settle: poses => { last.settle = poses || {}; post("settle", last.settle); },
      play: beats => post("play", beats || []),
      // 皮肤说播完了才兑现；皮肤不回话时最多等 4 秒，宿主照样对齐到事实
      idle: () => new Promise(resolveIdle => {
        if (!meta.ready) { resolveIdle(); return; }
        idleWaiters.push(resolveIdle);
        if (typeof setTimeout === "function") setTimeout(() => { idleWaiters = idleWaiters.filter(fn => fn !== resolveIdle); resolveIdle(); }, 4000);
      }),
      select: key => { last.select = key || null; post("select", last.select); },
      setWorld: patch => { last.world = { ...last.world, ...(patch || {}) }; post("world", last.world); },
      setFeed: feed => { last.feed = feed || null; post("feed", last.feed); },
      setMode: mode => post("mode", mode),
      restyle: () => {},
      destroy: () => {
        for (const [win, m] of frames) if (m === meta) frames.delete(win);
        meta.flushIdle();
        if (typeof frame.remove === "function") frame.remove();
      },
    };
  }

  function ensureListener() {
    if (listening || typeof globalThis.addEventListener !== "function") return;
    globalThis.addEventListener("message", event => { handleMessage(event).catch(() => {}); });
    listening = true;
  }

  // 只认自己挂上的那个 iframe 发来的消息；能做的事只有下面这几样
  async function handleMessage(event) {
    const data = event && event.data;
    if (!data || typeof data !== "object" || data.type !== "xuanpu:stage_intent") return false;
    const meta = event.source ? frames.get(event.source) : null;
    if (!meta) return false;
    const { ctx, def } = meta;
    switch (data.intent) {
      case "ready":
        meta.ready = true;
        meta.replay();
        return true;
      case "select":
        if (typeof data.key === "string") ctx.onSelect(data.key);
        return true;
      case "station":
        if (typeof data.key === "string") ctx.onStationClick(data.key);
        return true;
      case "open":
        ctx.open(data.target);
        return true;
      case "prefs":
        if (data.value && typeof data.value === "object") ctx.prefs.set(plain(data.value));
        return true;
      case "idle":
        meta.flushIdle();
        return true;
      case "audit": {
        const reqId = data.reqId || null;
        if (!def.bridge_permissions.includes("stage.audit")) {
          event.source.postMessage({ type: "xuanpu:stage", op: "audit", reqId, error: "permission_denied" }, "*");
          return true;
        }
        try {
          const result = await ctx.audit(String(data.trace_id || ""), String(data.span_id || ""));
          event.source.postMessage({ type: "xuanpu:stage", op: "audit", reqId, data: plain(result) }, "*");
        } catch (error) {
          event.source.postMessage({ type: "xuanpu:stage", op: "audit", reqId, error: (error && error.message) || "读取失败" }, "*");
        }
        return true;
      }
      default:
        return false;
    }
  }

  // ---------- 小院：第一个皮肤 ----------
  function registerCourtyard() {
    const host = pluginHost();
    if (!host || host.get(COURTYARD)) return;
    host.register({
      plugin_id: COURTYARD,
      title: "小院",
      slot: "stage-skin",
      source_layer: "L2_builtin",
      skin: {
        variants: () => {
          const mod = globalThis.Courtyard && globalThis.Courtyard.scene;
          return mod && Array.isArray(mod.THEME_ORDER) ? mod.THEME_ORDER.map(id => ({ id, label: (mod.THEMES[id] || {}).label || id })) : [];
        },
        create: (hostEl, ctx) => globalThis.Courtyard.scene.create(hostEl, { look: ctx.look, onSelect: ctx.onSelect, onStationClick: ctx.onStationClick }),
      },
    });
  }
  registerCourtyard();

  globalThis.XuanpuStage = {
    COURTYARD,
    skins: () => skins().map(d => ({ id: d.plugin_id, title: d.title, available: supported(d), sandbox: d.mode === "sandbox_iframe" })),
    activeId: () => (st.active ? st.active.id : null),
    active: () => st.active,
    chosen: () => st.skinId || COURTYARD,
    mode: () => st.mode,
    notice: () => st.notice,
    loaded: () => st.loaded,
    variants: () => {
      const def = st.active && st.active.def;
      const v = def && def.skin && def.skin.variants;
      return typeof v === "function" ? v() : (Array.isArray(v) ? v : []);
    },
    load, configure, choose, setMode, onChange, pluginsChanged, createScene, handleMessage, audit, fail,
    // 换了登录身份：忘掉上一位的选择（监听由舞台自己注销）
    forget: () => { Object.assign(st, { skinId: null, mode: "normal", prefs: {}, loaded: false, active: null, notice: "" }); st.broken.clear(); frames.clear(); },
    // 测试用
    _state: st,
    _reset: () => { prefsImpl = workspacePrefs; Object.assign(st, { skinId: null, mode: "normal", prefs: {}, loaded: false, active: null, notice: "" }); st.listeners.clear(); st.broken.clear(); frames.clear(); },
  };
})();
