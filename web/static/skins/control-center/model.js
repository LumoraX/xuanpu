// 控制中心皮肤的纯逻辑：事实（poses、世界数据、feed）→ 机器人去哪、在干什么、大屏上写什么、回放时间线。
// 没有三维、没有 DOM，Node 里可以直接测（tests/web/stage_skins_behavior.mjs）。
// 画面上每个动作都来自一条已有事实；看不懂的事实按「待命」画，不编造。

// 舱内坐标（米）：大屏在 z = -8，镜头在 z ≈ +7；指挥台在 (0, -5.2)
export const DESKS = {
  shelf: { name: "资料库", en: "ARCHIVE", c: "#6fb6ff", pos: [-5.2, -5.7], station: "books", click: "books" },
  pc: { name: "外联台", en: "COMMS", c: "#5fe0b6", pos: [-2.75, -5.7], station: "computer", click: null },
  cab: { name: "卷宗", en: "RECORDS", c: "#ffd27a", pos: [2.75, -5.7], station: "cabinet", click: "cabinet" },
  bench: { name: "工坊", en: "LAB", c: "#c7a6ff", pos: [5.2, -5.7], station: "bench", click: null },
};
// 工位（R7 词汇）→ 控制中心的工位
const STATION_DESK = { books: "shelf", computer: "pc", cabinet: "cab", bench: "bench" };
const BUTLER_HOME = [0, -4.8], BUTLER_TABLE = [0, -5.45], BOARD_SPOT = [[-1.35, -7.05], [1.35, -7.05], [0, -7.25]];
export const DOCK_Z = -7.55;
// 后墙六个舱位（落在立柱之间），由中间向两边填；再多的人站到两侧墙边的待命台
export const BAYS = [-1.35, 1.35, -4.075, 4.075, -6.875, 6.875];
export const SIDE_PADS = [[-9.3, -5.6], [9.3, -5.6], [-9.3, -3.6], [9.3, -3.6], [-9.3, -1.6], [9.3, -1.6]];
export const MAX_DOCKS = BAYS.length + SIDE_PADS.length;

export function deskSlots(id) {
  const [x, z] = DESKS[id].pos;
  return [[x - .55, z - .75], [x + .55, z - .75], [x, z - 1.3], [x - .95, z - 1.25], [x + .95, z - 1.25]];
}

// 每位匠人一个固定舱位（按名册顺序）；返回 { 包名: [x, z, 舱位序号] }，序号 < 6 是后墙舱位
export function dockLayout(keys) {
  const list = keys.filter(k => k !== "butler").slice(0, MAX_DOCKS), out = {};
  list.forEach((k, i) => { out[k] = i < BAYS.length ? [BAYS[i], DOCK_Z, i] : [...SIDE_PADS[i - BAYS.length], i]; });
  return out;
}

// 匠人颜色：小院外观色偏淡，控制中心要亮一点的霓虹色；同一个包名永远同一种颜色
const NEON = ["#ff8fb0", "#6fb6ff", "#ffd75a", "#7fe6a3", "#c7a6ff", "#5fe0d6", "#ff9f6b", "#a8e05f", "#f08cff", "#7fa8ff"];
export function colorFor(key, look) {
  if (key === "butler") return "#ffb454";
  const named = { white: "#d9e6f2", apricot: "#ffb26b", peach: "#ff8fb0", yellow: "#ffd75a", green: "#7fe6a3", blue: "#6fb6ff" };
  if (look && named[look.color]) return named[look.color];
  let h = 0; for (const ch of String(key)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return NEON[h % NEON.length];
}

// 机器人的耳朵（沿用小院的物种）；不认识的物种不加
export function earsFor(look, key) {
  const s = look && look.species;
  if (key === "butler") return "fox";
  return ["fox", "cat", "bear", "rabbit", "chick", "sprout"].includes(s) ? s : "none";
}

// 一个角色此刻：去哪（tx,tz）、什么状态（mode）、出没出错、在哪个工位
// mode：sleep 待命舱休眠 · calm 站着 · tool 在工位干活 · think 想下一步 · wait 等你 · cheer 刚办完
export function planFor(key, pose, ctx) {
  const p = pose || {}, butler = key === "butler", dock = ctx.docks[key] || null;
  const plan = { key, tx: 0, tz: 0, mode: "calm", err: false, desk: null, need: false, bubble: p.bubble || "", height: butler ? .86 : 1.14 };
  if (p.face === "dizzy") plan.err = true;
  if (butler) {
    if (p.at === "table" || p.red) Object.assign(plan, { mode: "wait", need: true });
    else if (p.at === "station" && STATION_DESK[p.station]) {
      const desk = STATION_DESK[p.station], slot = deskSlots(desk)[0];
      Object.assign(plan, { mode: "tool", desk, tx: slot[0], tz: slot[1] });
      return plan;
    } else if (p.prop === "tea") plan.mode = "think";
    else if (p.face === "happy" && p.bubble) plan.mode = "calm";
    const at = p.at === "table" ? BUTLER_TABLE : BUTLER_HOME;
    plan.tx = at[0]; plan.tz = at[1];
    return plan;
  }
  const home = dock || [0, DOCK_Z];
  if (p.pose === "asking") {
    Object.assign(plan, { mode: "wait", need: Boolean(p.red), tx: home[0], tz: home[1] + .9, height: .9 });
    return plan;
  }
  if (p.at === "station" && p.station === "bed") {
    Object.assign(plan, { mode: "sleep", tx: home[0], tz: home[1], height: .42 });
    return plan;
  }
  if (p.at === "station" && p.station === "tv") {
    const slot = BOARD_SPOT[ctx.slotIndex("tv", key) % BOARD_SPOT.length];
    Object.assign(plan, { mode: "tool", tx: slot[0], tz: slot[1] });
    return plan;
  }
  if (p.at === "station" && STATION_DESK[p.station]) {
    const desk = STATION_DESK[p.station], slots = deskSlots(desk), slot = slots[ctx.slotIndex(desk, key) % slots.length];
    Object.assign(plan, { mode: "tool", desk, tx: slot[0], tz: slot[1] });
    return plan;
  }
  if (p.at === "table") {
    Object.assign(plan, { mode: "think", tx: BUTLER_TABLE[0] + (ctx.slotIndex("table", key) % 2 ? 1.1 : -1.1), tz: BUTLER_TABLE[1] + .2, height: .9 });
    return plan;
  }
  Object.assign(plan, { mode: plan.err ? "calm" : "sleep", tx: home[0], tz: plan.err ? home[1] + .7 : home[1], height: plan.err ? .8 : .42 });
  return plan;
}

// 一次算全体：同一工位的人依次占位
export function plansFor(keys, poses) {
  const docks = dockLayout(keys), used = {};
  const ctx = { docks, slotIndex: (place, key) => { const list = used[place] = used[place] || []; if (!list.includes(key)) list.push(key); return list.indexOf(key); } };
  const out = {};
  for (const key of ["butler", ...keys.filter(k => k !== "butler")]) out[key] = planFor(key, (poses || {})[key], ctx);
  return { plans: out, docks };
}

// ---------- 事实工具 ----------
const TERMINAL = new Set(["completed", "failed", "cancelled", "unknown"]);
export const ms = iso => { const n = Date.parse(iso || ""); return Number.isNaN(n) ? null : n; };

// 每个 span 属于谁：管家或某个匠人包（沿着父链找到派工 span，包名是派工名的第一段）
export function ownerIndex(spans) {
  const map = new Map(spans.map(s => [s.span_id, s])), owner = new Map();
  const find = s => {
    if (owner.has(s.span_id)) return owner.get(s.span_id);
    let cur = s, who = "butler", guard = 0;
    while (cur && guard++ < 64) {
      if (cur.kind === "dispatch") { who = String(cur.name || "").split("/")[0] || "butler"; break; }
      cur = cur.parent_span_id ? map.get(cur.parent_span_id) : null;
    }
    owner.set(s.span_id, who);
    return who;
  };
  for (const s of spans) find(s);
  return owner;
}

// 回放：把执行记录剪到时刻 t（毫秒）——之后才开始的去掉，之后才结束的算还在进行
export function clipSpans(spans, t) {
  const out = [];
  for (const s of spans) {
    const start = ms(s.started_at);
    if (start === null || start > t) continue;
    const end = ms(s.ended_at);
    if (end !== null && end > t) out.push({ ...s, ended_at: null, state: "running", end_reason: null });
    else out.push({ ...s });
  }
  return out;
}

// 时间线：每个角色一条泳道，工具与等待是一段段色块；事件时刻用于「上一个 / 下一个」
export function timeline(spans, nowMs) {
  const owner = ownerIndex(spans), lanes = new Map(), marks = new Set();
  let t0 = Infinity, t1 = -Infinity;
  for (const s of spans) {
    const a = ms(s.started_at); if (a === null) continue;
    const b = ms(s.ended_at) ?? nowMs;
    t0 = Math.min(t0, a); t1 = Math.max(t1, b); marks.add(a); if (ms(s.ended_at) !== null) marks.add(b);
    const who = owner.get(s.span_id);
    if (!lanes.has(who)) lanes.set(who, { key: who, segments: [] });
    if (s.kind === "tool" || s.kind === "wait" || s.kind === "artisan" || s.kind === "butler") {
      lanes.get(who).segments.push({ s: a, e: b, kind: s.kind, name: s.name, err: s.state === "failed", span_id: s.span_id, open: ms(s.ended_at) === null });
    }
  }
  if (!Number.isFinite(t0)) return { t0: nowMs, t1: nowMs, lanes: [], marks: [] };
  const order = [...lanes.values()].sort((x, y) => (x.key === "butler" ? -1 : y.key === "butler" ? 1 : x.key.localeCompare(y.key)));
  return { t0, t1: Math.max(t1, t0 + 1000), lanes: order, marks: [...marks].sort((x, y) => x - y) };
}

// 某个角色此刻正在做的那一步（最新一个还没结束的工具或等待；没有就最近结束的一个）
export function currentStep(spans, key, t) {
  const owner = ownerIndex(spans);
  const mine = spans.filter(s => owner.get(s.span_id) === key && (s.kind === "tool" || s.kind === "wait") && ms(s.started_at) !== null && ms(s.started_at) <= t)
    .sort((a, b) => ms(a.started_at) - ms(b.started_at));
  const open = mine.filter(s => !TERMINAL.has(s.state) || ms(s.ended_at) === null || ms(s.ended_at) > t);
  return open[open.length - 1] || mine[mine.length - 1] || null;
}

export function toolName(name) { return String(name || "").split("__").pop().split(".").pop(); }

export function secs(d) { return d < 60 ? d.toFixed(1) + "s" : Math.floor(d / 60) + "m" + String(Math.round(d % 60)).padStart(2, "0") + "s"; }
export function mmss(d) { d = Math.max(0, Math.floor(d)); return Math.floor(d / 60) + ":" + String(d % 60).padStart(2, "0"); }
export function clock(t) { const d = new Date(t); return [d.getHours(), d.getMinutes(), d.getSeconds()].map(v => String(v).padStart(2, "0")).join(":"); }

export function tokensOf(spans) {
  let n = 0; for (const s of spans) n += (Number(s.input_tokens) || 0) + (Number(s.output_tokens) || 0); return n;
}

export function kTokens(n) { return n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n); }

// 头顶标签：普通视图只给在干活、等你、刚办完的人，写人话；天眼给每个人，写包名、工具与耗时
export function tagFor(key, plan, ctx) {
  const name = key === "butler" ? "管家" : (ctx.names[key] || key);
  if (ctx.mode === "dev") {
    const step = ctx.step, d = step ? Math.max(0, (ctx.t - ms(step.started_at)) / 1000) : 0;
    const open = step && (ms(step.ended_at) === null || ms(step.ended_at) > ctx.t);
    const text = plan.mode === "sleep" ? "standby" : plan.mode === "wait" ? "waiting_input" : step && open ? toolName(step.name) + (step.state === "failed" ? " ✕" : "") : plan.mode === "think" || plan.mode === "tool" ? "model" : "idle";
    return { on: true, name: key === "butler" ? "butler" : key, text, timer: step && open && plan.mode !== "sleep" ? Math.floor(d) + "s" : "", need: plan.need, rest: plan.mode === "sleep" };
  }
  if (plan.mode === "sleep" && !plan.err) return { on: false };
  let text = "";
  if (plan.mode === "wait") text = plan.bubble || "等你";
  else if (plan.err) text = "没办成";
  else if (plan.mode === "tool") text = (ctx.step && ctx.step.say) || plan.bubble || (plan.desk ? "在" + DESKS[plan.desk].name : "在干活");
  else if (plan.mode === "think") text = key === "butler" ? (plan.bubble || "等匠人交回") : "想下一步";
  else if (plan.mode === "cheer") text = "办完交回";
  else if (key === "butler") text = plan.bubble || "";
  if (!text && key === "butler") return { on: false };
  return { on: true, name, text: text.length > 26 ? text.slice(0, 25) + "…" : text, timer: "", need: plan.need, rest: false };
}

// ---------- 大屏 ----------
const KIND_WORD = { approval: "等你盖章", ruling: "等你裁决", question: "等你回复" };

function briefOf(text, n = 30) { const s = String(text || "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n - 1) + "…" : s; }

// 普通视图：只讲结果——等你的、正在办的、办完的；其余收成数字
export function tasksView(world, feed, names) {
  const w = world || {}, f = feed || {}, todos = (w.todos || []).filter(t => !t.done);
  const open = (f.open_items || [])[0] || null, sum = f.summary, trace = f.trace;
  let hero;
  if (open) {
    // 问题常是「一句问话 + 补充说明」：问话放大，说明放在下面
    const q = String(open.question || (trace && trace.title) || "有件事等你定"), cut = q.search(/[？?]/);
    const title = cut > 0 && cut < q.length - 1 ? q.slice(0, cut + 1) : q, rest = cut > 0 && cut < q.length - 1 ? q.slice(cut + 1).replace(/^[\s，,。；;]+/, "") : "";
    hero = { need: true, k: KIND_WORD[open.kind] || "等你", t: briefOf(title, 34), s: briefOf(rest || (sum ? sum.state : ""), 40),
      go: "去处理", act: open.pending_id ? "pending:" + open.pending_id : "todos" };
  } else if (trace && trace.active) {
    hero = { need: false, k: "正在办", t: briefOf(f.step || f.reply || "管家在办你交代的事", 34),
      s: sum ? [sum.artisans ? sum.artisans + " 位匠人" : "", sum.tools ? sum.tools + " 次工具" : "", sum.seconds !== null ? sum.seconds + " 秒" : ""].filter(Boolean).join(" · ") : "", act: null };
  } else if (trace && sum) {
    hero = { need: false, done: sum.state === "办完了", k: sum.state, t: briefOf(f.reply || "这件事" + sum.state, 34),
      s: [sum.artisans ? sum.artisans + " 位匠人" : "", sum.seconds !== null ? "用时 " + sum.seconds + " 秒" : ""].filter(Boolean).join(" · "), act: null };
  } else {
    hero = { need: false, k: "待命", t: "现在没有在办的事", s: "跟管家说一句话，它就开始办。", act: null };
  }
  const cards = [];
  for (const a of f.running || []) {
    if (cards.length >= 2) break;
    cards.push({ k: "正在办", m: a.elapsed, t: names[a.key] || a.key, s: briefOf(a.text, 22), c: a.c, act: null, key: a.key });
  }
  for (const t of todos) {
    if (cards.length >= 2) break;
    cards.push({ k: "你的待办", m: "", t: briefOf(t.title, 18), s: "点开看全部待办", c: "#6fb6ff", act: "todos" });
  }
  const foot = [
    [String(todos.length), "待办", "todos"],
    [String((w.reminders || []).length), "提醒", "reminders"],
    [String((w.events || []).length), "日程", "todos"],
  ];
  return { title: "事项", hero, cards, foot };
}

// 天眼：这次执行的全貌
export function runsView(feed, t, names) {
  const f = feed || {}, spans = f.spans || [], trace = f.trace;
  if (!trace || !spans.length) return { title: "运行 RUNS", hero: { k: "IDLE", t: "现在没有在跑的事", s: "说一句话，这里会显示这次执行的每一步。", chips: [] }, cards: [], foot: [] };
  const shown = spans.filter(s => ms(s.started_at) !== null && ms(s.started_at) <= t), owner = ownerIndex(spans);
  const tools = shown.filter(s => s.kind === "tool"), failed = shown.filter(s => s.state === "failed" && ms(s.ended_at) !== null && ms(s.ended_at) <= t).length;
  const start = Math.min(...spans.map(s => ms(s.started_at)).filter(n => n !== null));
  const need = (f.open_items || []).length > 0;
  // 标题：这次执行在办什么（第一张派工单的交代），没有派工时用 trace 标题
  const firstAsk = Object.values(f.dispatches || {}).map(d => d && d.instruction).find(Boolean);
  const title = firstAsk || (trace.title && trace.title !== "butler" ? trace.title : "管家自己在办");
  const hero = { need, k: need ? "WAITING_INPUT · 等本人" : trace.active ? "RUNNING" : "FINISHED", t: briefOf(title, 30),
    s: "trace " + String(trace.trace_id).slice(0, 8) + "… · " + shown.length + " spans · " + kTokens(tokensOf(shown)) + " tokens · " + clock(start) + " 起",
    chips: [mmss((t - start) / 1000)], go: need ? "去处理" : null, act: need && f.open_items[0].pending_id ? "pending:" + f.open_items[0].pending_id : null };
  const cards = [];
  const dispatches = shown.filter(s => s.kind === "dispatch");
  for (const d of dispatches.slice(-2)) {
    const pkg = String(d.name || "").split("/")[0], step = currentStep(spans, pkg, t), end = ms(d.ended_at);
    const running = end === null || end > t;
    cards.push({ k: running ? "RUNNING" : String(d.state || "").toUpperCase(), m: mmss(((running ? t : end) - ms(d.started_at)) / 1000), t: pkg, s: step ? toolName(step.name) : "—", c: null, act: null, key: pkg });
  }
  return { title: "运行 RUNS", hero, cards, foot: [[String(tools.length), "tools"], [String(failed), "failed", failed > 0], [kTokens(tokensOf(shown)), "tokens"]], owner };
}

// 动态：最近发生了什么（普通视图写旁白，天眼写工具与耗时）
export function eventsView(feed, t, mode, names) {
  const spans = (feed && feed.spans) || [], owner = ownerIndex(spans);
  const rows = spans.filter(s => (s.kind === "tool" || s.kind === "wait") && ms(s.started_at) !== null && ms(s.started_at) <= t)
    .sort((a, b) => ms(b.started_at) - ms(a.started_at)).slice(0, 9).map(s => {
      const who = owner.get(s.span_id), end = ms(s.ended_at), done = end !== null && end <= t;
      if (mode === "dev") return { who, time: clock(ms(s.started_at)), text: (who === "butler" ? "butler" : who) + " " + toolName(s.name), right: done ? secs((end - ms(s.started_at)) / 1000) : "…", bad: s.state === "failed" && done, span_id: s.span_id };
      return { who, time: "", text: (who === "butler" ? "管家" : names[who] || who) + " " + (s.say || "用了一次工具"), right: "", bad: s.state === "failed" && done, span_id: s.span_id };
    });
  return { title: mode === "dev" ? "事件 EVENTS" : "动态", rows };
}

export function usageView(feed, t) {
  const spans = ((feed && feed.spans) || []).filter(s => ms(s.started_at) !== null && ms(s.started_at) <= t);
  const failed = spans.filter(s => s.state === "failed" && ms(s.ended_at) !== null && ms(s.ended_at) <= t).length;
  const retries = spans.reduce((n, s) => n + Math.max(0, (Number(s.attempts) || 1) - 1), 0);
  const running = spans.filter(s => (s.kind === "tool" || s.kind === "wait") && (ms(s.ended_at) === null || ms(s.ended_at) > t)).length;
  const waiting = ((feed && feed.open_items) || []).length;
  return { tokens: kTokens(tokensOf(spans)), rows: [["在干活", String(running), false], ["等本人", String(waiting), waiting > 0], ["失败 / 重试", failed + " / " + retries, failed > 0]] };
}

// 大屏上哪几块、谁是主屏：每个视图一份，本人可改（存在皮肤自己的设置里）
export const WIDGETS = {
  tasks: { name: "事项", dev: "运行 RUNS", desc: "最要紧的一件放大，正在办的并排，其余收成数字", c: "#5ee6ff" },
  sched: { name: "日程", desc: "日程与提醒", c: "#6fb6ff" },
  proj: { name: "项目", desc: "进行中的项目", c: "#ffd27a" },
  feed: { name: "动态", dev: "事件 EVENTS", desc: "刚刚发生了什么", c: "#5fe0b6" },
  team: { name: "队伍", desc: "管家和每位匠人此刻在做什么", c: "#c7a6ff" },
  usage: { name: "用量", dev: "用量 USAGE", desc: "tokens、失败与重试", c: "#ff9f6b" },
};
export const DEFAULT_WALL = {
  normal: [["tasks", 1], ["sched", 1], ["proj", 1], ["feed", 0], ["team", 0], ["usage", 0]],
  dev: [["tasks", 1], ["feed", 1], ["usage", 1], ["team", 0], ["sched", 0], ["proj", 0]],
};

// 本人存的布置可能来自旧版本：去掉不认识的块，补上缺的块（关着放在后面）
export function normalizeWall(saved) {
  const out = {};
  for (const mode of ["normal", "dev"]) {
    const seen = new Set(), list = [];
    for (const e of (saved && Array.isArray(saved[mode]) ? saved[mode] : DEFAULT_WALL[mode])) {
      if (!Array.isArray(e) || !WIDGETS[e[0]] || seen.has(e[0])) continue;
      seen.add(e[0]); list.push([e[0], e[1] ? 1 : 0]);
    }
    for (const id of Object.keys(WIDGETS)) if (!seen.has(id)) list.push([id, 0]);
    out[mode] = list;
  }
  return out;
}

// 开着的最多 5 块：第 1 块主屏，其余左右两侧上下排
export function wallSlots(list) {
  const ids = list.filter(e => e[1]).map(e => e[0]).slice(0, 5), out = [];
  if (ids[0]) out.push({ id: ids[0], role: "main", x: 0, y: 4.95, z: -8, ry: 0, w: 8.6, h: 4.5 });
  for (const [a, b, side] of [[ids[1], ids[3], -1], [ids[2], ids[4], 1]]) {
    const x = side * 5.98, ry = -side * .38;
    if (a && b) { out.push({ id: a, role: "half", x, y: 6.13, z: -7.39, ry, w: 3.3, h: 2.15 }); out.push({ id: b, role: "half", x, y: 3.77, z: -7.39, ry, w: 3.3, h: 2.15 }); }
    else if (a) out.push({ id: a, role: "side", x, y: 4.95, z: -7.39, ry, w: 3.3, h: 4.5 });
  }
  return out;
}
