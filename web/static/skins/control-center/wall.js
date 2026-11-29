// 控制中心皮肤：大屏墙。每一块都是真正的网页元素放进三维里（字是清楚的），画布在那里留一个「洞」让它露出来。
// 屏上内容来自 model.js 的视图；哪几块、谁是主屏由本人决定（皮肤自己的设置）。
// 点屏上带 data-act 的元素 → 交给 main.js 处理（打开待办、去处理、看项目……）。

import { WIDGETS, wallSlots } from "./model.js";

const SC = .0074;   // 网页像素 → 米

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
}
function act(node, a) { if (a) node.dataset.act = a; return node; }
function dot(c) { const u = el("u"); u.style.setProperty("--c", c || "#5ee6ff"); return u; }

function head(p, title, right) {
  const h = el("header");
  h.append(el("b", "", title));
  if (right) h.append(el("span", "", right));
  p.append(h);
}

function row(p, parts, opts = {}) {
  const r = act(el("div", "li" + (opts.bad ? " bad" : "")), opts.act);
  if (opts.c) r.append(dot(opts.c));
  for (const [tag, text] of parts) r.append(el(tag, "", text));
  p.append(r);
}

// ---------- 各块的画法：p 是块的根元素，role 是 main / side / half，d 是 main.js 给的数据 ----------
const BUILD = {
  tasks(p, role, d) {
    const v = d.dev ? d.runs : d.tasks, main = role === "main";
    head(p, v.title, main ? d.clock : "");
    const he = act(el("div", "hero" + (v.hero.need ? " need" : "") + (v.hero.done ? " done" : "")), v.hero.act ? "open:" + v.hero.act : null);
    he.append(el("div", "k", v.hero.k), el("h1", "", v.hero.t));
    if (role !== "half" && v.hero.s) he.append(el("p", "", v.hero.s));
    if (main) {
      const r = el("div", "row");
      for (const c of v.hero.chips || []) r.append(el("span", "chipw", c));
      if (v.hero.go) r.append(el("span", "go", v.hero.go + " ▸"));
      if (r.children.length) he.append(r);
    }
    p.append(he);
    if (role === "half") return;
    if (v.cards.length) {
      const duo = el("div", "duo");
      if (!main) duo.style.gridTemplateColumns = "1fr";
      for (const c of v.cards) {
        const cd = act(el("div", "cardw"), c.act ? "open:" + c.act : c.key ? "actor:" + c.key : null), k = el("div", "k", c.k);
        if (c.m) k.append(el("i", "", c.m));
        const s = el("p"); s.append(dot(c.c), c.s || "");
        cd.append(k, el("h2", "", c.t), s);
        duo.append(cd);
      }
      p.append(duo);
    }
    if (main && v.foot.length) {
      const ft = el("div", "foot");
      for (const f of v.foot) {
        const c = act(el("div", "cnt" + (f[2] === true ? " bad" : "")), typeof f[2] === "string" ? "open:" + f[2] : null);
        c.append(el("b", "", f[0]), f[1]);
        ft.append(c);
      }
      p.append(ft);
    }
  },
  sched(p, role, d) {
    const events = d.world.events || [], reminders = d.world.reminders || [];
    head(p, "日程", "");
    const nx = act(el("div", "next"), "open:todos");
    nx.append(el("div", "t", String(events.length)), el("h2", "", events.length ? "个日程" : "今天没有日程"), el("p", "", reminders.length ? reminders.length + " 条提醒在等着" : "没有提醒"));
    p.append(nx);
    if (role === "half") return;
    for (const e of events.slice(0, 3)) row(p, [["b", "日程"], ["span", e.title]], { act: "open:todos" });
    for (const r of reminders.slice(0, 3)) row(p, [["b", "提醒"], ["span", r.title]], { act: "open:reminders" });
  },
  proj(p, role, d) {
    const list = d.world.matters || [];
    head(p, "项目", String(list.length));
    if (!list.length) { p.append(act(el("div", "empty", "还没有项目。资料与项目都在资料库里。"), "open:matters")); return; }
    for (const m of list.slice(0, role === "half" ? 2 : 5)) {
      const box = act(el("div", "pj"), "open:matters"), h3 = el("h3", "", m.title);
      if (m.status) h3.append(el("i", "", m.status));
      box.append(h3);
      p.append(box);
    }
  },
  feed(p, role, d) {
    const v = d.events;
    head(p, v.title, "");
    if (!v.rows.length) { p.append(el("div", "empty", d.dev ? "这次执行还没有工具调用。" : "还没有动静。")); return; }
    for (const r of v.rows.slice(0, role === "half" ? 4 : 9)) {
      if (d.dev) row(p, [["b", r.time.slice(3)], ["span", r.text], ["em", r.right]], { c: d.colors[r.who], bad: r.bad, act: "span:" + r.span_id });
      else row(p, [["span", r.text]], { c: d.colors[r.who], bad: r.bad, act: "actor:" + r.who });
    }
  },
  team(p, role, d) {
    head(p, "队伍", "");
    for (const m of d.team.slice(0, role === "half" ? 4 : 8)) row(p, [["span", m.name], ["em", m.text]], { c: m.c, bad: m.need, act: "actor:" + m.key });
  },
  usage(p, role, d) {
    const v = d.usage;
    head(p, d.dev ? "用量 USAGE" : "用量", "这件事");
    const box = el("div");
    box.append(el("div", "bign", v.tokens), el("p", "", "tokens · 到此刻"));
    p.append(box);
    if (role === "half") return;
    for (const [name, value, bad] of v.rows) row(p, [["span", name], ["em", value]], { bad });
  },
};

export function createWall(kit, FX, scene, cssScene, CSS3DObject, screenGlass) {
  const T3 = kit.T3, add = kit.add, sh = kit.sh, rbox = kit.rbox, emis = kit.emis, col = kit.col, ctex = kit.ctex, MAT = kit.MAT, EM = kit.EM;
  const group = new T3.Group();
  scene.add(group);
  // 洞：写入全透明，让垫在画布下面的网页元素露出来，同时照常写深度，三维物体能挡住它
  const holeM = new T3.ShaderMaterial({ vertexShader: "void main(){ gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.); }", fragmentShader: "void main(){ gl_FragColor = vec4(0.); }", blending: T3.NoBlending });
  const glowVS = "varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.); }";
  let panels = [], sig = "";

  // 屏幕内容的「亮度替身」：一张很小的图，按网页元素的位置与颜色涂出来，给地面倒影、环境反光与泛光提供光
  function proxyDraw(p) {
    const c = p.px.ctx, cw = p.px.c.width, ch = p.px.c.height, W = p.el.offsetWidth || 1, H = p.el.offsetHeight || 1, sx = cw / W, sy = ch / H;
    c.globalAlpha = 1; c.fillStyle = "#0b1b2a"; c.fillRect(0, 0, cw, ch);
    for (const k of p.el.querySelectorAll("*")) {
      const w = k.offsetWidth, h = k.offsetHeight;
      if (!w || !h) continue;
      let x = 0, y = 0, q = k;
      while (q && q !== p.el) { x += q.offsetLeft; y += q.offsetTop; q = q.offsetParent; }
      if (!q) continue;
      const cl = k.classList;
      const fill = cl.contains("hero") ? (cl.contains("need") ? "rgba(255,84,54,.55)" : "rgba(94,230,255,.2)") : cl.contains("cardw") ? "rgba(95,220,175,.2)" : cl.contains("go") ? "rgba(255,120,80,1)" : cl.contains("cnt") ? "rgba(140,190,230,.1)" : null;
      if (fill) { c.globalAlpha = 1; c.fillStyle = fill; c.fillRect(x * sx, y * sy, w * sx, h * sy); }
      if (k.firstChild && k.firstChild.nodeType === 3 && k.textContent.trim()) {
        const cs = getComputedStyle(k), fs = parseFloat(cs.fontSize) || 20, tw = Math.min(w, k.textContent.length * fs * .62);
        c.globalAlpha = Math.min(.5, .1 + fs / 240); c.fillStyle = cs.color; c.fillRect(x * sx, (y + h * .2) * sy, tw * sx, h * .6 * sy);
      }
    }
    c.globalAlpha = 1;
    p.px.t.needsUpdate = true;
  }

  function clear() {
    for (const p of panels) {
      cssScene.remove(p.obj);
      p.el.remove();
      p.px.t.dispose();
      for (const d of p.dispose) d.dispose();
      const i = FX.reflHide.indexOf(p.hole);
      if (i >= 0) FX.reflHide.splice(i, 1);
    }
    while (group.children.length) group.remove(group.children[0]);
    panels = []; sig = "";
  }

  function frame(spec) {
    const { x, y, z, ry, w, h, role, id } = spec;
    const pe = el("div", "wp " + role);
    pe.style.width = Math.round(w / SC) + "px"; pe.style.height = Math.round(h / SC) + "px";
    const obj = new CSS3DObject(pe);
    obj.position.set(x, y, z); obj.rotation.y = ry; obj.scale.setScalar(SC);
    cssScene.add(obj);
    const g = new T3.Group(); g.position.set(x, y, z); g.rotation.y = ry; group.add(g);
    const pg = new T3.PlaneGeometry(w, h), bz = .085, dis = [pg], hole = add(pg, holeM, 0, 0, 0, g);
    FX.reflHide.push(hole);
    const fr = (gw, gh, fx, fy) => { const gg = rbox(gw, gh, .07, .016); dis.push(gg); sh(add(gg, MAT.trim, fx, fy, .004, g), true, false); };
    const back = rbox(w + bz * 2 + .02, h + bz * 2 + .02, .16, .03); dis.push(back); sh(add(back, MAT.gun, 0, 0, -.09, g), true, false);
    fr(w + bz * 2, bz, 0, h / 2 + bz / 2); fr(w + bz * 2, bz, 0, -h / 2 - bz / 2); fr(bz, h, -w / 2 - bz / 2, 0); fr(bz, h, w / 2 + bz / 2, 0);
    const lg = new T3.BoxGeometry(w * .22, .012, .012), lm = emis(WIDGETS[id].c, 3); dis.push(lg, lm); add(lg, lm, 0, -h / 2 - bz - .012, .02, g);
    const dg = new T3.SphereGeometry(.012, 8, 6); dis.push(dg); add(dg, EM.green, w / 2 + bz / 2, -h / 2 - bz / 2, .042, g);
    add(pg, screenGlass, 0, 0, .006, g);
    // 亮度替身：一份给倒影与环境（图层 1），一份只进泛光（图层 2）
    const px = ctex(96, Math.max(16, Math.round(96 * h / w)));
    px.t.generateMipmaps = false; px.t.minFilter = T3.LinearFilter;
    const m1 = new T3.MeshBasicMaterial({ map: px.t, color: col("#ffffff", 6), fog: false }), pr = add(pg, m1, 0, 0, .012, g);
    pr.layers.set(1);
    const m2 = new T3.ShaderMaterial({ uniforms: { map: { value: px.t }, tScene: FX.glowU.tScene, uRes: FX.glowU.uRes, uK: { value: 1.25 } }, vertexShader: glowVS, depthTest: false, depthWrite: false,
      blending: T3.CustomBlending, blendEquation: T3.AddEquation, blendSrc: T3.OneFactor, blendDst: T3.OneFactor,
      fragmentShader: "uniform sampler2D map, tScene; uniform vec2 uRes; uniform float uK; varying vec2 vUv; void main(){ float a = texture2D(tScene, gl_FragCoord.xy / uRes).a; vec3 c = texture2D(map, vUv).rgb; gl_FragColor = vec4(c * c * uK * (1. - clamp(a, 0., 1.)), 1.); }" });
    add(pg, m2, 0, 0, 0, g).layers.set(2);
    dis.push(m1, m2);
    const p = { ...spec, el: pe, obj, hole, px, dispose: dis };
    hole.userData.panel = p;
    panels.push(p);
  }

  return {
    // list：本视图的布置 [[块, 开关], ...]
    layout(list) { clear(); for (const s of wallSlots(list)) frame(s); },
    // d：main.js 算好的数据；force 为假时内容没变就不重画
    draw(d, key, force) {
      if (!force && key === sig) return false;
      sig = key;
      for (const p of panels) { p.el.replaceChildren(); BUILD[p.id](p.el, p.role, d); proxyDraw(p); }
      return true;
    },
    panels: () => panels,
    holes: () => panels.map(p => p.hole),
    dispose() { clear(); scene.remove(group); holeM.dispose(); },
  };
}
