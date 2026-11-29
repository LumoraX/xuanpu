// 控制中心皮肤：三维写实的指挥舱。管家和匠人是机器人，在工位上干活、回待命舱休眠；大屏墙放本人选的几块。
// 实现舞台皮肤协议 v1 的场景接口（cast / settle / play / idle / select / setWorld / setFeed / setMode / restyle / destroy）。
// 设计：docs/superpowers/specs/2026-11-28-stage-skins-design.md；原型：docs/superpowers/specs/prototypes/2026-11-28-control-center-v7.html

import * as THREE from "../../vendor/three/three.module.min.js";
import { CSS3DRenderer, CSS3DObject } from "../../vendor/three/CSS3DRenderer.js";
import { RoundedBoxGeometry } from "../../vendor/three/RoundedBoxGeometry.js";
import { createKit } from "./kit.js";
import { createFX } from "./fx.js";
import { buildRoom } from "./room.js";
import { createBots } from "./bots.js";
import { createWall } from "./wall.js";
import { buildShell, makeTag, setTag, placeTags, drawReplay, drawInspector, drawConfig } from "./hud.js";
import * as M from "./model.js";

const T3 = THREE;
const BASECAM = { x: 0, y: 3.3, z: -8, d: 15.6, az: 0, pol: 1.47 }, TANH = Math.tan(19 * Math.PI / 180);

export function createControlCenter(host, ctx) {
  const reduce = (() => { try { return matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; } })();
  const ui = buildShell(host, {
    unfollow: () => { follow = false; selected = null; hidePanel(); },
    overview: () => overview(),
    open: t => ctx.open(t),
    config: () => openConfig(),
    zoom: d => { drag.zoom = Math.max(-8, Math.min(7, drag.zoom + d)); },
  });
  const R = new T3.WebGLRenderer({ canvas: ui.canvas, antialias: false, alpha: true, premultipliedAlpha: true, stencil: false, powerPreference: "high-performance" });
  const env = { quality: 2, reduce, view: ui.view, labels: [] };
  const pxr = () => Math.min(globalThis.devicePixelRatio || 1, env.quality >= 2 ? 2 : env.quality === 1 ? 1.25 : 1);
  R.setPixelRatio(pxr()); R.setClearColor(0x000000, 1); R.toneMapping = T3.NoToneMapping;
  R.shadowMap.enabled = true; R.shadowMap.type = T3.VSMShadowMap; R.shadowMap.autoUpdate = false;
  const scene = new T3.Scene(), cssScene = new T3.Scene();
  scene.fog = new T3.FogExp2(0x0a1420, .012);
  const camera = new T3.PerspectiveCamera(38, 1.6, .3, 700);
  const cssR = new CSS3DRenderer();
  ui.css3d.appendChild(cssR.domElement);

  const kit = createKit(T3, R, RoundedBoxGeometry, scene);
  const FX = createFX(kit, scene, camera, env);
  const room = buildRoom(kit, FX, scene, env);
  env.labels.push(...room.LABELS);
  const botKit = createBots(kit, scene, env);
  const wall = createWall(kit, FX, scene, cssScene, CSS3DObject, room.screenGlass);

  // ---------- 状态 ----------
  let keys = ["butler"], poses = {}, world = {}, feed = null, mode = ctx.mode === "dev" ? "dev" : "normal";
  let selected = null, follow = false, focusP = null, panel = null, destroyed = false, visible = true, raf = 0;
  let drag = { az: 0, pol: 0, zoom: 0 }, rig = { ...BASECAM }, down = null;
  const rp = { live: true, t: 0, playing: false, last: 0 };           // 天眼回放：live 为真时画此刻
  const effects = new Map();                                           // 节拍带来的短暂动作：{ 包名: { cheer|err|packet 到期时间 } }
  const bots = new Map();                                              // 包名 → { a, tag }
  let facts = { poses: {}, spans: [], t: Date.now() }, replayUI = null, replayKey = "";
  let docks = {}, plans = {}, wallCfg = M.normalizeWall((ctx.prefs.get() || {}).wall), envDirty = 2, envRT = null, booted = false;
  const names = {}, colors = {};

  const look = key => { try { return ctx.look(key) || {}; } catch { return {}; } };
  function nameOf(key) { return key === "butler" ? "管家" : names[key] || look(key).name || key; }

  // ---------- 角色 ----------
  function syncCast() {
    for (const [k, b] of bots) if (!keys.includes(k)) { botKit.drop(b.a); b.tag.node.remove(); bots.delete(k); }
    keys.forEach((k, i) => {
      colors[k] = M.colorFor(k, look(k));
      if (bots.has(k)) return;
      const at = M.dockLayout(keys)[k] || [0, -4.8];
      const a = { id: k, c: colors[k], kind: M.earsFor(look(k), k), i, name: nameOf(k), home: [at[0], at[1]] };
      botKit.make(a);
      bots.set(k, { a, tag: makeTag(ui.tags, colors[k]) });
    });
    replan();
  }

  // 此刻（或回放到的那一刻）的事实 → 每个机器人去哪、干什么；工位亮不亮；大屏写什么
  function factsNow() {
    if (mode !== "dev" || rp.live || !feed || !feed.spans.length) return { poses, spans: feed ? feed.spans : [], t: Date.now() };
    const spans = M.clipSpans(feed.spans, rp.t), cm = globalThis.Courtyard && globalThis.Courtyard.model;
    const details = { dispatch: id => feed.dispatches[id], group: id => feed.groups[id], reply: () => "", step: () => "" };
    let p = poses;
    try { if (cm) p = cm.poses(spans, details); } catch (error) { console.error("回放算姿态出错", error); }
    return { poses: p, spans, t: rp.t };
  }

  function replan() {
    const f = facts = factsNow(), now = Date.now(), res = M.plansFor(keys, f.poses);
    docks = res.docks; plans = res.plans;
    for (const [k, e] of effects) for (const n of Object.keys(e)) if (e[n] < now) delete e[n];
    for (const [k, b] of bots) {
      const p = plans[k], n = b.a.n, e = effects.get(k) || {};
      n.tx = p.tx; n.tz = p.tz; n.th = p.height;
      n.mode = e.cheer ? "cheer" : p.mode; n.err = p.err || Boolean(e.err);
      n.link = k !== "butler" && (p.mode === "tool" || Boolean(e.packet)) && (mode === "dev" || Boolean(e.packet));
    }
    room.docks.assign(docks, Object.fromEntries(keys.map(k => [k, nameOf(k)])), colors);
    const busy = {};
    for (const p of Object.values(plans)) if (p.desk) { busy[p.desk] = busy[p.desk] || { on: false, bad: false }; busy[p.desk].on = busy[p.desk].on || p.mode === "tool"; busy[p.desk].bad = busy[p.desk].bad || p.err; }
    for (const id of Object.keys(room.desks)) room.desks[id].set(Boolean(busy[id] && busy[id].on), Boolean(busy[id] && busy[id].bad));
    const waiting = Object.values(plans).some(p => p.need) || Boolean(feed && feed.open_items && feed.open_items.length && (rp.live || mode !== "dev"));
    room.alertRing.visible = room.alertGlow.visible = waiting;
    redrawWall(false);
    drawHud();
  }

  // ---------- 大屏 ----------
  function wallData() {
    const f = facts, t = f.t, fd = feed ? { ...feed, spans: f.spans } : null;
    const running = [];
    for (const k of keys) {
      const p = plans[k];
      if (!p || k === "butler" || (p.mode !== "tool" && p.mode !== "wait")) continue;
      const step = fd ? M.currentStep(fd.spans, k, t) : null;
      running.push({ key: k, c: colors[k], text: (step && step.say) || p.bubble || (p.mode === "wait" ? "等你" : "在干活"), elapsed: step ? M.mmss((t - M.ms(step.started_at)) / 1000) : "" });
    }
    const nm = Object.fromEntries(keys.map(k => [k, nameOf(k)]));
    return {
      dev: mode === "dev", clock: M.clock(t), world, colors,
      tasks: M.tasksView(world, fd ? { ...fd, running } : { running }, nm),
      runs: M.runsView(fd, t, nm),
      events: M.eventsView(fd, t, mode, nm),
      usage: M.usageView(fd, t),
      team: keys.map(k => { const tg = M.tagFor(k, plans[k] || { mode: "sleep" }, { mode: "normal", names: nm, t, step: fd ? M.currentStep(fd.spans, k, t) : null }); return { key: k, name: nameOf(k), c: colors[k], need: plans[k] && plans[k].need, text: tg.on ? tg.text || "在场" : "待命" }; }),
    };
  }

  function redrawWall(force) {
    const d = wallData();
    const key = JSON.stringify([d.dev, d.clock.slice(0, mode === "dev" ? 8 : 5), d.tasks, d.runs.hero, d.runs.cards, d.events.rows.length, d.usage, d.team.map(m => m.text), (world.matters || []).length, (world.events || []).length]);
    if (wall.draw(d, key, force)) envDirty = Math.max(envDirty, 1);
  }

  function layoutWall() { focusP = null; wall.layout(wallCfg[mode]); redrawWall(true); envDirty = 2; }

  // ---------- HUD ----------
  function drawHud() {
    const f = facts, sum = feed && feed.summary;
    ui.title.replaceChildren();
    const h = document.createElement("h2"); h.textContent = mode === "dev" ? "天眼" : "玄圃 · 控制中心";
    const p = document.createElement("p");
    if (mode === "dev") p.textContent = (rp.live ? "● 实时 " : "⏪ 回放 ") + M.clock(f.t) + (feed && feed.trace ? " · " + M.kTokens(M.tokensOf(f.spans.filter(s => M.ms(s.started_at) <= f.t))) + " tokens" : "");
    else p.textContent = sum ? "这件事" + sum.state : "";
    ui.title.append(h, p);
    ui.follow.classList.toggle("hidden", !(selected && follow));
    if (selected && follow) ui.follow.textContent = "跟随 " + (mode === "dev" && selected !== "butler" ? selected : nameOf(selected)) + " ✕";
    ui.all.classList.toggle("hidden", !(focusP || (selected && follow) || drag.az || drag.pol || drag.zoom));
    ui.replay.classList.toggle("hidden", mode !== "dev");
    if (mode === "dev") {
      // 回放条只在事实或播放状态变了时重建；其余时候只挪播放头、改时钟
      const spans = feed ? feed.spans : [], key = [spans.length, spans.map(s => s.state).join(), rp.live, rp.playing, Object.keys(names).length].join("|");
      if (key !== replayKey || !replayUI) { replayKey = key; replayUI = drawReplay(ui.replay, { spans, now: Date.now(), t: rp.t, live: rp.live, playing: rp.playing, names, colors }, replayHandlers); }
      else replayUI.move(rp.live ? Date.now() : rp.t);
    }
    if (panel && panel.kind === "actor") drawActor();
  }

  const replayHandlers = {
    seek: t => { rp.live = false; rp.playing = false; rp.t = t; replan(); },
    live: () => { rp.live = true; rp.playing = false; replan(); },
    play: () => {
      if (rp.playing) { rp.playing = false; drawHud(); return; }
      const tl = M.timeline(feed ? feed.spans : [], Date.now());
      if (rp.live || rp.t >= tl.t1) rp.t = tl.t0;
      rp.live = false; rp.playing = true; rp.last = 0; replan();
    },
    step: dir => {
      const tl = M.timeline(feed ? feed.spans : [], Date.now()), cur = rp.live ? tl.t1 : rp.t;
      const marks = dir > 0 ? tl.marks.filter(m => m > cur + 1) : tl.marks.filter(m => m < cur - 1).reverse();
      if (!marks.length) { if (dir > 0) replayHandlers.live(); return; }
      replayHandlers.seek(marks[0] + 1);
    },
    pick: key => pick(key, true),
  };

  // ---------- 面板 ----------
  function hidePanel() { panel = null; ui.sheet.classList.add("hidden"); drawHud(); }
  function overview() { focusP = null; follow = false; selected = null; drag = { az: 0, pol: 0, zoom: 0 }; panel = null; ui.sheet.classList.add("hidden"); drawHud(); }

  function drawActor() {
    const f = facts, key = panel.key, spans = f.spans, owner = M.ownerIndex(spans);
    const history = spans.filter(s => owner.get(s.span_id) === key && (s.kind === "tool" || s.kind === "wait")).sort((a, b) => M.ms(a.started_at) - M.ms(b.started_at)).slice(-12);
    const step = M.currentStep(spans, key, f.t), end = step ? M.ms(step.ended_at) : null, open = Boolean(step) && (end === null || end > f.t);
    drawInspector(ui.sheet, {
      title: mode === "dev" && key !== "butler" ? key : nameOf(key), sub: mode === "dev" ? (key === "butler" ? "管家" : nameOf(key)) : "", dev: mode === "dev",
      step, open, elapsed: step ? M.secs(((open ? f.t : end) - M.ms(step.started_at)) / 1000) : "",
      audit: step && panel.audit && panel.audit.span === step.span_id ? panel.audit.state : null, history,
    }, { close: hidePanel, seek: t => replayHandlers.seek(t), audit: s => loadAudit(s) });
  }

  async function loadAudit(step) {
    if (!feed || !feed.trace) return;
    const p = panel;
    p.audit = { span: step.span_id, state: "loading" }; drawActor();
    try { const data = await ctx.audit(feed.trace.trace_id, step.span_id); if (panel === p) p.audit = { span: step.span_id, state: data || {} }; }
    catch (error) { if (panel === p) p.audit = { span: step.span_id, state: { error: (error && error.message) || "读取失败" } }; }
    if (panel === p && !destroyed) drawActor();
  }

  function openConfig() {
    panel = { kind: "config" };
    const save = () => { ctx.prefs.set({ ...(ctx.prefs.get() || {}), wall: wallCfg }); layoutWall(); openConfig(); };
    drawConfig(ui.sheet, { dev: mode === "dev", list: wallCfg[mode] }, {
      close: hidePanel,
      toggle: i => { wallCfg[mode][i][1] = wallCfg[mode][i][1] ? 0 : 1; save(); },
      move: (i, d) => { const l = wallCfg[mode], j = i + d; if (j < 0 || j >= l.length) return; l.splice(j, 0, l.splice(i, 1)[0]); save(); },
      reset: () => { wallCfg[mode] = M.normalizeWall(null)[mode]; save(); },
    });
  }

  // 点了一个角色：镜头跟过去；交给宿主（展开进展）；天眼里同时打开它的面板
  function pick(key, fromHud) {
    if (!bots.has(key)) return;
    if (selected === key && follow && !fromHud) { follow = false; selected = null; hidePanel(); return; }
    focusP = null; selected = key; follow = true; drag = { az: 0, pol: 0, zoom: 0 };
    panel = mode === "dev" ? { kind: "actor", key } : null;
    if (!panel) ui.sheet.classList.add("hidden");
    try { ctx.onSelect(key); } catch (error) { console.error(error); }
    drawHud();
  }

  // 大屏上的点击
  function runAct(a) {
    const [kind, ...rest] = String(a).split(":"), arg = rest.join(":");
    if (kind === "open") ctx.open(arg);
    else if (kind === "actor") pick(arg);
    else if (kind === "span" && feed) {
      const s = feed.spans.find(x => x.span_id === arg);
      if (s) { const who = M.ownerIndex(feed.spans).get(arg); replayHandlers.seek(M.ms(s.started_at) + 10); pick(who, true); }
    }
  }

  // ---------- 镜头 ----------
  function camGoal(t) {
    const g = { ...BASECAM };
    g.d = Math.max(BASECAM.d, 7.95 / (TANH * camera.aspect) + 1.15);   // 窗口偏窄时镜头后退，两侧的屏不被裁掉
    if (focusP) { g.x = focusP.x; g.y = focusP.y; g.z = focusP.z; g.az = focusP.ry; g.pol = 1.565; g.d = Math.max(focusP.h / 2 / TANH, focusP.w / 2 / (TANH * camera.aspect)) * 1.1; }
    else if (selected && follow && bots.has(selected)) { const n = bots.get(selected).a.n; g.x = n.x; g.y = n.h + .2; g.z = n.z; g.d = 4.2; g.pol = 1.42; }
    else if (!reduce && !drag.az) g.az = Math.sin(t * .22) * .03;
    g.az += drag.az; g.pol = Math.max(.95, Math.min(1.568, g.pol + drag.pol)); g.d = Math.max(3, g.d + drag.zoom);
    return g;
  }

  // ---------- 环境反光：从舱中央拍一圈，带光泽的表面映着真实的舱内；大屏内容变了重拍 ----------
  const pmrem = new T3.PMREMGenerator(R), cubeRT = new T3.WebGLCubeRenderTarget(256, { type: T3.HalfFloatType });
  const cubeCam = new T3.CubeCamera(.3, 600, cubeRT); cubeCam.position.set(0, 2.4, -3.2); cubeCam.children.forEach(c => c.layers.enable(1));
  room.glassRefl.uniforms.tCube.value = room.screenGlass.uniforms.tCube.value = cubeRT.texture;
  function bakeEnv() {
    const hid = [...bots.values()].map(b => b.a.n.root).concat(wall.holes());
    hid.forEach(o => { o.visible = false; }); FX.floorU.uReflK.value = 0; room.glassRefl.visible = room.screenGlass.visible = false;
    cubeCam.update(R, scene);
    const e = pmrem.fromCubemap(cubeRT.texture); if (envRT) envRT.dispose(); envRT = e; scene.environment = e.texture;
    hid.forEach(o => { o.visible = true; }); FX.floorU.uReflK.value = 1; room.glassRefl.visible = room.screenGlass.visible = true;
  }

  // ---------- 每帧 ----------
  const tmp = new T3.Vector3(), lookAt = new T3.Vector3(), LOOK = { gridK: 0, exp: 1.2, sat: 1.06 };
  let slow = 0, lastTs = 0, cssBlur = -1, lastPlan = 0;
  function frame(ts) {
    raf = 0;
    if (destroyed) return;
    if (!ui.view.clientWidth || !ui.view.clientHeight) return;
    const t = ts / 1000, k = reduce ? 1 : .1;
    if (rp.playing && feed) {
      const tl = M.timeline(feed.spans, Date.now());
      if (rp.last) rp.t = Math.min(tl.t1, rp.t + (ts - rp.last) * 8);
      rp.last = ts;
      if (rp.t >= tl.t1) { rp.playing = false; rp.live = true; }
      replan();
    } else if (ts - lastPlan > 1000) { lastPlan = ts; replan(); }   // 计时与标签每秒走一次
    const bn = bots.get("butler").a.n;
    for (const [key, b] of bots) botKit.anim(b.a, t, k, { selected, dev: mode === "dev", dockRing: room.docks.ring(docks, key) });
    for (const [key, b] of bots) {
      const n = b.a.n;
      if (key === "butler") continue;
      n.pack.forEach((d, j) => {
        d.visible = n.link; if (!n.link) return;
        const u = (t * .5 + j / 3) % 1, v = 1 - u;
        d.position.set(v * v * bn.x + 2 * v * u * (bn.x + n.x) / 2 + u * u * n.x, v * v * (bn.h + .3) + 2 * v * u * 3.0 + u * u * (n.h + .3), v * v * bn.z + 2 * v * u * (bn.z + n.z) / 2 + u * u * n.z);
        d.material.opacity = Math.sin(u * Math.PI);
      });
    }
    for (const f of room.TICK) f(reduce ? 0 : t);
    const pulse = reduce ? .8 : .4 + Math.abs(Math.sin(t * 2.4)) * .6; room.alertRing.material.opacity = pulse; room.alertGlow.material.opacity = pulse * .7;
    const g = camGoal(t);
    for (const q of ["x", "y", "z", "d", "az", "pol"]) rig[q] += (g[q] - rig[q]) * k;
    camera.position.set(rig.x + rig.d * Math.sin(rig.pol) * Math.sin(rig.az), rig.y + rig.d * Math.cos(rig.pol), rig.z + rig.d * Math.sin(rig.pol) * Math.cos(rig.az));
    camera.lookAt(rig.x, rig.y, rig.z); lookAt.set(rig.x, rig.y, rig.z);
    // 景深：全景时只虚化近处；跟随时对焦在它身上，背后的大屏虚掉
    const P = FX.P, [fo, ra, ap] = focusP ? [rig.d, 6, 0] : selected && follow ? [rig.d, .7, 1.9] : [rig.d - 1.4, 3.6, .95];
    P.focus += (fo - P.focus) * k; P.range += (ra - P.range) * k; P.ap += (ap - P.ap) * k; P.exp += (LOOK.exp - P.exp) * k; P.sat += (LOOK.sat - P.sat) * k;
    room.gridM.uniforms.uK.value += (LOOK.gridK - room.gridM.uniforms.uK.value) * k;
    if (envDirty) { bakeEnv(); if (!booted) bakeEnv(); envDirty = 0; }
    FX.render(t, lookAt);
    cssR.render(cssScene, camera);
    // 大屏是网页元素，景深虚不到它：按同样的弥散圆给它加模糊
    const main = wall.panels()[0], wz = main ? -tmp.set(main.x, main.y, main.z).applyMatrix4(camera.matrixWorldInverse).z : P.focus;
    const coc = env.quality >= 2 ? Math.max(0, Math.min(1, (Math.abs(wz - P.focus) - P.range) / wz * P.ap)) : 0, bl = Math.round(coc * P.maxR * .55 * 2) / 2;
    if (bl !== cssBlur) { cssBlur = bl; ui.css3d.style.filter = bl > .4 ? "blur(" + bl + "px)" : ""; }
    projectTags();
    booted = true;
    // 机器跑不动就自动降一档画质
    if (lastTs) { slow = ts - lastTs > 34 ? slow + 1 : Math.max(0, slow - 2); if (slow > 70 && env.quality > 0) { env.quality--; slow = 0; R.setPixelRatio(pxr()); resize(); } }
    lastTs = ts;
    schedule();
  }
  function schedule() { if (!raf && visible && !destroyed && !document.hidden) raf = requestAnimationFrame(frame); }

  function projectTags() {
    const W = ui.view.clientWidth, H = ui.view.clientHeight, f = facts, items = [], nm = Object.fromEntries(keys.map(k => [k, nameOf(k)]));
    for (const [key, b] of bots) {
      const p = plans[key]; if (!p) continue;
      const n = b.a.n, info = M.tagFor(key, { ...p, mode: n.mode, err: n.err }, { mode, names: nm, t: f.t, step: feed ? M.currentStep(f.spans, key, f.t) : null });
      setTag(b.tag, info);
      if (!b.tag.on) continue;
      tmp.set(n.x, n.h + (key === "butler" ? .92 : .76), n.z).project(camera);
      items.push({ tag: b.tag, sx: (tmp.x * .5 + .5) * W, sy: (-tmp.y * .5 + .5) * H, vis: tmp.z < 1 });
    }
    placeTags(items, W);
  }

  function resize() {
    const w = ui.view.clientWidth, h = ui.view.clientHeight;
    if (!w || !h) return;
    R.setSize(w, h, false); cssR.setSize(w, h);
    camera.aspect = w / h; camera.updateProjectionMatrix();
    const pr = R.getPixelRatio(); FX.build(Math.round(w * pr), Math.round(h * pr));
  }
  const ro = typeof ResizeObserver === "function" ? new ResizeObserver(resize) : null;
  if (ro) ro.observe(ui.view);
  const io = typeof IntersectionObserver === "function" ? new IntersectionObserver(es => { visible = es.some(e => e.isIntersecting); schedule(); }) : null;
  if (io) io.observe(ui.view);
  const onVis = () => schedule();
  document.addEventListener("visibilitychange", onVis);

  // ---------- 拖动转视角；没拖动就算点击 ----------
  const ray = new T3.Raycaster(), ptr = new T3.Vector2();
  function hitTest(ev) {
    const r = ui.canvas.getBoundingClientRect();
    ptr.set((ev.clientX - r.left) / r.width * 2 - 1, -((ev.clientY - r.top) / r.height * 2 - 1));
    ray.setFromCamera(ptr, camera);
    return ray.intersectObjects([...bots.values()].map(b => b.a.n.shell).concat(wall.holes(), room.deskHits), false)[0] || null;
  }
  function actUnder(ev, p) {
    for (const node of document.elementsFromPoint(ev.clientX, ev.clientY)) {
      const c = node.closest ? node.closest("[data-act]") : null;
      if (c && p.el.contains(c)) return c.dataset.act;
    }
    return null;
  }
  const onDown = ev => { down = { x: ev.clientX, y: ev.clientY, az: drag.az, pol: drag.pol, moved: false }; ui.canvas.setPointerCapture(ev.pointerId); };
  const onMove = ev => {
    if (!down) { const h = hitTest(ev); ui.canvas.classList.toggle("hot", Boolean(h && (h.object.userData.id || h.object.userData.desk && room.desks[h.object.userData.desk].click || h.object.userData.panel && actUnder(ev, h.object.userData.panel)))); return; }
    const dx = ev.clientX - down.x, dy = ev.clientY - down.y;
    if (Math.abs(dx) + Math.abs(dy) > 5) down.moved = true;
    if (down.moved) { drag.az = Math.max(-.7, Math.min(.7, down.az - dx * .005)); drag.pol = Math.max(-.5, Math.min(.1, down.pol - dy * .004)); }
  };
  const onUp = ev => {
    const d = down; down = null;
    if (!d || d.moved) return;
    const h = hitTest(ev);
    if (!h) return;
    const u = h.object.userData;
    if (u.id) { pick(u.id); return; }
    if (u.desk) { const c = room.desks[u.desk].click; if (c) ctx.onStationClick(c); return; }
    if (u.panel) { const a = actUnder(ev, u.panel); if (a) runAct(a); else { focusP = u.panel; follow = false; selected = null; drawHud(); } }
  };
  const onKey = ev => {
    if (ev.key === "Escape" && (panel || focusP || follow)) overview();
    if (mode !== "dev" || !ui.root.contains(document.activeElement) && document.activeElement !== document.body) return;
    if (ev.key === "ArrowLeft") replayHandlers.step(-1); else if (ev.key === "ArrowRight") replayHandlers.step(1);
  };
  ui.canvas.addEventListener("pointerdown", onDown);
  ui.canvas.addEventListener("pointermove", onMove);
  ui.canvas.addEventListener("pointerup", onUp);
  document.addEventListener("keydown", onKey);

  function applyMode() {
    LOOK.exp = mode === "dev" ? .95 : 1.2; LOOK.sat = mode === "dev" ? .92 : 1.06; LOOK.gridK = mode === "dev" ? .5 : 0;
    FX.P.tint = mode === "dev" ? [.92, 1, 1.08] : [1, 1, 1];
    ui.root.classList.toggle("dev", mode === "dev");
    if (mode !== "dev") { rp.live = true; rp.playing = false; if (panel && panel.kind === "actor") hidePanel(); }
    for (const b of bots.values()) b.tag.key = "";
    layoutWall(); replan();
  }

  // ---------- 启动 ----------
  syncCast();
  applyMode();
  resize();
  rig = { ...camGoal(0) };
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (!destroyed) { env.labels.forEach(f => f()); envDirty = 2; } }, () => {});
  schedule();

  // ---------- 场景接口（舞台皮肤协议 v1） ----------
  let idleUntil = 0, settledOnce = false;
  return {
    cast(list) { keys = ["butler", ...new Set((list || []).filter(k => k && k !== "butler"))].slice(0, M.MAX_DOCKS + 1); syncCast(); },
    // 第一次拿到事实时直接摆到位（刚打开页面不该看到机器人横穿舱室），之后的变化才走过去
    settle(p) {
      poses = p || {}; replan();
      if (!settledOnce) { settledOnce = true; for (const b of bots.values()) { const n = b.a.n; n.x = n.tx; n.z = n.tz; n.h = n.th; } }
    },
    // 节拍只做短暂的点缀：交回时欢呼、出错闪一下、派活时信号从管家飞过去；位置与状态以 settle 为准
    play(beats) {
      const now = Date.now();
      for (const b of beats || []) {
        const e = effects.get(b.actor) || {};
        if (b.type === "brief") e.packet = now + 2200;
        else if (b.type === "return") { if (b.ok) e.cheer = now + 3200; else e.err = now + 3200; e.packet = now + 1600; }
        else if (b.type === "reply") e.cheer = now + 2600;
        else if (b.type === "done_tool" && !b.ok) e.err = now + 2000;
        effects.set(b.actor, e);
      }
      if (beats && beats.length) idleUntil = Math.max(idleUntil, now + (reduce ? 0 : 900));
      replan();
    },
    idle() { const wait = Math.max(0, idleUntil - Date.now()); return new Promise(res => setTimeout(res, wait)); },
    select(key) { if (key && bots.has(key) && key !== selected) { selected = key; drawHud(); } },
    setWorld(patch) {
      world = { ...world, ...(patch || {}) };
      if (Array.isArray(world.artisans)) for (const a of world.artisans) if (a && a.package) names[a.package] = a.name || a.package;
      for (const [k, b] of bots) b.tag.key = "";
      room.docks.assign(docks, Object.fromEntries(keys.map(k => [k, nameOf(k)])), colors);
      redrawWall(false);
    },
    setFeed(f) {
      feed = f && Array.isArray(f.spans) ? f : null;
      if (feed) for (const r of feed.roster || []) names[r.package] = r.name || r.package;
      replan();
    },
    setMode(m) { const next = m === "dev" ? "dev" : "normal"; if (next === mode) return; mode = next; applyMode(); },
    restyle() { for (const k of keys) colors[k] = M.colorFor(k, look(k)); replan(); },
    destroy() {
      destroyed = true;
      if (raf) cancelAnimationFrame(raf);
      if (ro) ro.disconnect(); if (io) io.disconnect();
      document.removeEventListener("visibilitychange", onVis); document.removeEventListener("keydown", onKey);
      wall.dispose();
      for (const b of bots.values()) botKit.drop(b.a);
      scene.traverse(o => { if (o.geometry) o.geometry.dispose(); if (o.material) [].concat(o.material).forEach(m => { for (const v of Object.values(m)) if (v && v.isTexture) v.dispose(); m.dispose(); }); });
      if (envRT) envRT.dispose(); cubeRT.dispose(); pmrem.dispose();
      R.dispose(); R.forceContextLoss();
      ui.root.remove();
    },
    // 自检用：看内部状态；模拟点一个角色、打开布置大屏
    _debug: () => ({ keys: [...keys], plans, mode, quality: env.quality, booted, docks }),
    _pick: key => pick(key, true),
    _config: () => openConfig(),
    _seek: t => replayHandlers.seek(t),
  };
}
