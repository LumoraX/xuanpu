// 控制中心皮肤：画面上的网页层——机器人头顶标签、右上角图标、天眼的回放条、看一个角色的面板、布置大屏的面板。
// 只管画和收点击；状态在 main.js。

import { WIDGETS, timeline, clock, secs, toolName, ms } from "./model.js";

export function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
}

const ICON = {
  people: "M4 5h16v14H4z M9 11a2 2 0 1 0 0-4 2 2 0 0 0 0 4z M6 16c.5-2 1.8-3 3-3s2.5 1 3 3 M14 9h4 M14 12h4 M14 15h3",
  files: "M7 3h7l4 4v14H7z M14 3v4h4 M10 12h5 M10 16h5",
  gear: "M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7z M12 2.5v3 M12 18.5v3 M2.5 12h3 M18.5 12h3 M5.3 5.3l2.1 2.1 M16.6 16.6l2.1 2.1 M5.3 18.7l2.1-2.1 M16.6 7.4l2.1-2.1",
};
function icon(id) {
  const NS = "http://www.w3.org/2000/svg", s = document.createElementNS(NS, "svg"), p = document.createElementNS(NS, "path");
  s.setAttribute("viewBox", "0 0 24 24"); p.setAttribute("d", ICON[id]); s.append(p);
  return s;
}
function btn(cls, text, onClick, label) {
  const b = el("button", cls, text);
  b.type = "button";
  if (label) { b.title = label; b.setAttribute("aria-label", label); }
  b.addEventListener("click", ev => { ev.stopPropagation(); onClick(ev); });
  return b;
}

// 画面骨架：三维层（网页元素层在下、画布在上）、标签层、HUD、面板、回放条
export function buildShell(host, h) {
  const root = el("div", "cc-root"), view = el("div", "cc-view");
  const css3d = el("div", "cc-css3d"), canvas = el("canvas", "cc-gl"), tags = el("div", "cc-tags"), title = el("div", "cc-hud cc-tl");
  const tr = el("div", "cc-hud cc-tr"), zoom = el("div", "cc-hud cc-zoom"), sheet = el("aside", "cc-sheet hidden"), replay = el("div", "cc-replay hidden");
  const follow = btn("cc-chip hidden", "", () => h.unfollow(), "不再跟随");
  const all = btn("cc-chip hidden", "全景", () => h.overview(), "回到全景");
  const people = btn("cc-ib", null, () => h.open("people"), "通讯录"); people.append(icon("people"));
  const files = btn("cc-ib", null, () => h.open("files"), "资料"); files.append(icon("files"));
  const gear = btn("cc-ib", null, () => h.config(), "布置大屏"); gear.append(icon("gear"));
  tr.append(follow, all, people, files, gear);
  zoom.append(btn("cc-ib", "＋", () => h.zoom(-2), "放大"), btn("cc-ib", "−", () => h.zoom(2), "缩小"));
  view.append(css3d, canvas, tags, title, tr, zoom, sheet);
  root.append(view, replay);
  host.append(root);
  return { root, view, css3d, canvas, tags, title, follow, all, sheet, replay };
}

// ---------- 头顶标签 ----------
export function makeTag(layer, c) {
  const t = el("div", "cc-tag");
  t.style.setProperty("--c", c);
  t.style.display = "none";
  layer.append(t);
  return { node: t, key: "", w: 0, on: false };
}

export function setTag(tag, info) {
  const key = info.on ? [info.name, info.text, info.timer, info.need, info.rest].join("|") : "off";
  tag.on = Boolean(info.on);
  if (key === tag.key) return;
  tag.key = key;
  tag.node.style.display = info.on ? "" : "none";
  if (!info.on) return;
  tag.node.className = "cc-tag" + (info.need ? " need" : "") + (info.rest ? " rest" : "");
  tag.node.replaceChildren(el("i"), el("b", "", info.name));
  if (info.text) tag.node.append(info.text);
  if (info.timer) tag.node.append(el("em", "", info.timer));
  tag.w = tag.node.offsetWidth;
}

// 投到屏幕上的标签互相避让：从下往上放，撞上了就往上挪一行
export function placeTags(items, W) {
  const placed = [];
  items.sort((p, q) => q.sy - p.sy).forEach(o => {
    const w = o.tag.w || 80, lx = Math.max(6, Math.min(W - w - 6, o.sx - w / 2));
    let ly = o.sy - 6, guard = 0;
    while (guard++ < 8 && placed.some(r => lx < r.x + r.w + 6 && lx + w + 6 > r.x && Math.abs(ly - r.y) < 28)) ly -= 28;
    placed.push({ x: lx, y: ly, w });
    o.tag.node.style.visibility = o.vis ? "" : "hidden";
    o.tag.node.style.transform = "translate(" + lx.toFixed(1) + "px," + ly.toFixed(1) + "px) translateY(-100%)";
  });
}

// ---------- 天眼回放条 ----------
// r：{ spans, now, t, live, playing, names, colors }；h：{ seek(t), live(), play(), step(dir), pick(key) }
export function drawReplay(box, r, h) {
  const tl = timeline(r.spans, r.now);
  box.replaceChildren();
  const ctl = el("div", "cc-rctl");
  ctl.append(
    btn("cc-tb", "⏮", () => h.step(-1), "上一个事件"),
    btn("cc-tb big", r.playing ? "⏸" : "▶", () => h.play(), r.playing ? "暂停" : "从这里播放"),
    btn("cc-tb", "⏭", () => h.step(1), "下一个事件"),
    el("span", "cc-clock", clock(r.live ? r.now : r.t)),
    btn("cc-tb" + (r.live ? " on" : ""), "● 实时", () => h.live(), "回到此刻"),
    el("span", "cc-note", tl.lanes.length ? "拖时间条回到任意一刻 · ⏮ ⏭ 逐个事件跳" : "说一句话以后，这里是这次执行的时间线"));
  box.append(ctl);
  const clockEl = ctl.querySelector(".cc-clock");
  if (!tl.lanes.length) return { tl, move: t => { clockEl.textContent = clock(t); } };
  const span = tl.t1 - tl.t0, pos = t => ((t - tl.t0) / span * 100).toFixed(3) + "%";
  const lanes = el("div", "cc-lanes");
  for (const lane of tl.lanes) {
    const row = el("div", "cc-lane");
    row.style.setProperty("--c", r.colors[lane.key] || "#5ee6ff");
    const name = btn("cc-lname", lane.key === "butler" ? "管家" : (r.names[lane.key] || lane.key), () => h.pick(lane.key), "看这一位");
    const track = el("div", "cc-track");
    for (const s of lane.segments) {
      if (s.kind === "artisan" || s.kind === "butler") { const b = el("i", "cc-span base"); b.style.left = pos(s.s); b.style.width = pos(tl.t0 + Math.max(span * .004, s.e - s.s)); track.append(b); continue; }
      const b = el("i", "cc-span" + (s.err ? " err" : "") + (s.kind === "wait" ? " wait" : ""));
      b.style.left = pos(s.s); b.style.width = pos(tl.t0 + Math.max(span * .006, s.e - s.s));
      b.title = toolName(s.name) + " · " + secs((s.e - s.s) / 1000);
      track.append(b);
    }
    row.append(name, track);
    lanes.append(row);
  }
  const head = el("div", "cc-head"), at = t => { const f = Math.max(0, Math.min(1, (t - tl.t0) / span)); head.style.left = "calc(96px + (100% - 96px) * " + f.toFixed(4) + ")"; };
  at(r.live ? r.now : r.t);
  lanes.append(head);
  // 在时间条上按下拖动：回到那一刻
  const seekAt = ev => { const rect = lanes.getBoundingClientRect(), x0 = rect.left + 96, f = Math.max(0, Math.min(1, (ev.clientX - x0) / Math.max(1, rect.width - 96))); h.seek(tl.t0 + f * span); };
  lanes.addEventListener("pointerdown", ev => {
    if (ev.target.closest && ev.target.closest(".cc-lname")) return;
    seekAt(ev);
    const move = e => seekAt(e), up = () => { removeEventListener("pointermove", move); removeEventListener("pointerup", up); };
    addEventListener("pointermove", move); addEventListener("pointerup", up);
  });
  const ticks = el("div", "cc-ticks");
  for (let i = 0; i <= 3; i++) ticks.append(el("span", "", clock(tl.t0 + span * i / 3)));
  box.append(lanes, ticks);
  return { tl, move: t => { clockEl.textContent = clock(t); at(t); } };
}

// ---------- 面板 ----------
function sheetHead(sheet, title, close) {
  const hd = el("header");
  hd.append(el("b", "", title), btn("cc-close", "关闭 Esc", close, "关闭"));
  sheet.append(hd);
}

// 看一个角色：此刻这一步、它说的话、入参与返回（天眼），以及它做过的每一步
export function drawInspector(sheet, x, h) {
  sheet.replaceChildren();
  sheet.classList.remove("hidden");
  sheetHead(sheet, x.title, h.close);
  if (x.sub) sheet.append(el("p", "cc-sub", x.sub));
  const step = x.step;
  if (!step) { sheet.append(el("p", "cc-empty", x.dev ? "这一位在这次执行里还没有动手。" : "在待命舱休息，有活会叫它。")); return; }
  const now = el("div", "cc-now" + (step.state === "failed" ? " bad" : ""));
  now.append(el("b", "", x.dev ? toolName(step.name) : (step.say || "在办")), el("span", "", (x.open ? "进行中 · 已 " : "用时 ") + x.elapsed));
  sheet.append(now);
  if (x.dev) {
    const kv = el("dl", "cc-kv");
    for (const [k, v] of [["步骤", step.name], ["开始", clock(ms(step.started_at))], ["状态", step.state], ["tokens", (step.input_tokens || 0) + " 入 / " + (step.output_tokens || 0) + " 出"]]) kv.append(el("dt", "", k), el("dd", "", String(v)));
    sheet.append(kv);
    if (step.say) { sheet.append(el("h4", "", "它说")); sheet.append(el("blockquote", "", step.say)); }
    if (x.audit === "loading") sheet.append(el("p", "cc-empty", "正在读入参与返回…"));
    else if (x.audit && x.audit.error) sheet.append(el("p", "cc-empty", "读不到入参与返回：" + x.audit.error));
    else if (x.audit) {
      sheet.append(el("h4", "", "入参"), el("pre", "", JSON.stringify(x.audit.arguments ?? null)));
      sheet.append(el("h4", "", "返回"), el("pre", "", typeof x.audit.output === "string" ? x.audit.output : JSON.stringify(x.audit.output ?? null)));
    } else if (step.kind === "tool") sheet.append(btn("cc-btn", "看入参与返回", () => h.audit(step), "看这一步的入参与返回"));
  }
  if (x.history.length > 1) {
    sheet.append(el("h4", "", x.dev ? "它做过的每一步（点一下回到那一刻）" : "它做过的事"));
    const ul = el("ul", "cc-hist");
    for (const s of x.history) {
      const li = el("li", s.span_id === step.span_id ? "on" : "");
      li.append(el("span", "", x.dev ? clock(ms(s.started_at)) + "  " + toolName(s.name) : (s.say || toolName(s.name))), el("em", "", s.ended_at ? secs((ms(s.ended_at) - ms(s.started_at)) / 1000) : "…"));
      if (x.dev) li.addEventListener("click", () => h.seek(ms(s.started_at) + 10));
      ul.append(li);
    }
    sheet.append(ul);
  }
}

// 布置大屏：开关、上下挪、恢复默认；只影响本人、当前视图
export function drawConfig(sheet, c, h) {
  sheet.replaceChildren();
  sheet.classList.remove("hidden");
  sheetHead(sheet, "布置大屏", h.close);
  sheet.append(el("p", "cc-sub", "开着的第 1 块是主屏，其余排在左右两侧，最多 5 块。只影响你自己的" + (c.dev ? "天眼视图。" : "普通视图。")));
  let seen = 0;
  c.list.forEach((it, i) => {
    const w = WIDGETS[it[0]], row = el("div", "cc-cfg" + (it[1] ? "" : " off"));
    const sw = btn("cc-sw" + (it[1] ? " on" : ""), null, () => h.toggle(i), it[1] ? "隐藏" : "显示");
    const g = el("div", "g");
    g.append(el("div", "t", (c.dev && w.dev) || w.name), el("div", "s", w.desc));
    row.append(sw, g);
    if (it[1]) { if (seen === 0) row.append(el("span", "cc-badge", "主屏")); seen++; }
    row.append(btn("cc-mini", "↑", () => h.move(i, -1), "往前"), btn("cc-mini", "↓", () => h.move(i, 1), "往后"));
    sheet.append(row);
  });
  sheet.append(btn("cc-btn", "恢复默认", () => h.reset(), "恢复默认"));
}
