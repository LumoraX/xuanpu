// 第二版界面行为测试共用的假路由与启动帮手（N8）：在第一版的假对话（tests/web/v1/talk_mock.cjs）之上，
// 用内存状态实现第二版各线的 HTTP 路径（形状照 docs/architecture/http-api.md），供 T1–T7 的 *_behavior.cjs 复用。
//
// 用法一览：
//   const m = require("./v2_mock.cjs");
//   const home = await m.bootV2({ mode: "v2", seed: [m.cardMessage("m-1", [m.card("decision_do")])], locale: "zh" });
//   home = { env, talk, lines, XV1, t, $, $$ }；lines.emit(type, payload) 往事件流推一条（与 talk.emit 同一条流）。
//
//   m.createLines({ mode, missing, latency, decisions }) -> lines（bootV2 内部会建，也可单独用）：
//     mode："v2"（缺省，全部路径）或 "v1"（第二版的新路径一律回 404 not_found、/v2/decisions 没有五个新键）；
//     missing：若批路径单独设成 404，可含 "semantic"（GET /v2/memory/semantic）、"watches"（GET /v2/queries/silence.watches）、
//              "hold"（POST /v2/commands/silence.hold）；
//     latency：每个第二版路径（含 /v2/decisions）在假时钟上等多少毫秒再回（缺省 0），用来量同时在途的请求数（概览并取的 /v2/decisions 与 silence.watches 不计）；
//     decisions：覆盖 /v2/decisions 的列表（缺省按 mode 取 fixtures/decisions.json）。
//   lines.routes：{ "方法 路径": 处理函数 }，并进 createEnv 的路由表；lines.state：内存状态（drafts/grants/inquiries/consults 是 Map，
//     relations/contradictions/semantic/silence/watches/decisions/uses）；lines.commands：收到的命令 [{name, body, headers}]；
//     lines.active / lines.maxActive：当前与历史最多同时在途的第二版请求数；lines.hits[路由键]：每条路由被请求的次数。
//   m.bootV2(opts)：起一个首页。opts 另有 now（假时钟起点毫秒，缺省 NOW = 2026-12-08T07:00:00Z 即上海 15:00）、
//     url（起始地址，缺省 "/"）、locale（"zh" 缺省 / "en"）、timezone（缺省 "Asia/Shanghai"）、displayName（缺省「陈明」）、seed（预置消息）、count（历史条数）、
//     routes（额外路由，最后并入）、before(XV1, env)（脚本跑完、主壳启动前调用，比如登记替身卡片渲染器）、scripts（替换首屏脚本表）。
//   m.fixture(name)：读 tests/web/v2/fixtures/<name>.json 的新副本；m.card(name)：fixtures/cards.json 里的一张卡（新副本）。
//   m.cardMessage(id, cards, at?)：一条带卡片的管家消息；m.serialize(node)：把 DOM 子树写成稳定的字符串（比对「逐字相同」用）。
//   m.browserFocus() -> restore()：让假 DOM 像真浏览器那样，摘下（或挪动）含焦点的子树时焦点掉回 body；测完调 restore() 还原。
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const h = require("../v1/harness.cjs");
const { FakeNode } = require("../v1/fake_dom.cjs");
const { ME, message, createTalk } = require("../v1/talk_mock.cjs");

const FIXTURES = path.join(__dirname, "fixtures");
const NOW = Date.parse("2026-12-08T07:00:00Z");
const OPTIONAL = { semantic: "GET /v2/memory/semantic", watches: "GET /v2/queries/silence.watches", hold: "POST /v2/commands/silence.hold" };

/** 读一份第二版夹具（每次新副本）。 */
function fixture(name) {
  return JSON.parse(fs.readFileSync(path.join(FIXTURES, name + ".json"), "utf8"));
}
/** fixtures/cards.json 里的一张卡（新副本）。 */
function card(name) {
  const all = fixture("cards");
  if (!all[name]) throw new Error("v2_mock: no card fixture " + name);
  return all[name];
}
/** 一条带卡片的管家消息。 */
function cardMessage(id, cards, at) {
  return message(id, "butler", "", at ?? NOW - 3600000, { cards });
}

/** 命令结果（CommandResult）。 */
function result(data, extra = {}) {
  return { ok: true, data: data ?? {}, undo: null, decision_id: null, reason: null, ...extra };
}

/** 把 DOM 子树写成稳定的字符串：标签、按名排序的属性、文字，逐层缩进。 */
function serialize(node, depth = 0) {
  const pad = "  ".repeat(depth);
  if (node.nodeType === 3) return pad + JSON.stringify(node.data) + "\n";
  const attrs = node.getAttributeNames().sort().map(n => " " + n + "=" + JSON.stringify(node.getAttribute(n))).join("");
  const flags = ["disabled", "hidden"].filter(f => node[f]).map(f => " ." + f).join("");
  return pad + "<" + node.localName + attrs + flags + ">\n" + [...node.childNodes].map(c => serialize(c, depth + 1)).join("");
}

/** 摘下含焦点的子树时焦点掉回 body（真浏览器如此；假 DOM 缺省不失焦）。返回还原函数。 */
function browserFocus() {
  const proto = FakeNode.prototype;
  const original = proto.removeChild;
  proto.removeChild = function (child) {
    const doc = this.ownerDocument || this;
    const active = doc && doc.activeElement;
    const out = original.call(this, child);
    if (active && child.contains(active)) doc.activeElement = doc.body;
    return out;
  };
  return () => { proto.removeChild = original; };
}

/** 拟稿相关的命令：发、丢、撤回邀请。 */
function draftCommand(lines, name, body) {
  const draft = lines.state.drafts.get(body && body.draft_id);
  if (!draft) return h.apiError(404, "draft_not_found");
  if (name.startsWith("outbound.send_")) {
    if (draft.state !== "draft") return result(null, { ok: false, reason: "this draft cannot be sent now" });
    draft.state = "sent";
  } else if (name === "outbound.discard_draft") draft.state = "discarded";
  else if (name === "outbound.cancel_invite") {
    // 与 N1 一致：撤回邀请是再发一次取消，拟稿仍是 sent（视图里没有「已撤回」的标记）
    if (draft.state !== "sent" || draft.channel !== "invite") return result(null, { ok: false, reason: "only a sent invite can be withdrawn" });
  }
  return result({ draft_id: draft.id, state: draft.state });
}

/** POST /v2/commands/{name}：本线用到的命令，改内存状态；不认识的 404 command_not_found。 */
function command(lines, req) {
  const name = req.params.name;
  const body = req.body || {};
  lines.commands.push({ name, body, headers: req.headers });
  const s = lines.state;
  if (name.startsWith("outbound.")) return draftCommand(lines, name, body);
  if (name === "grants.discard_proposal") {
    const grant = s.grants.get(body.grant_id);
    if (!grant) return h.apiError(404, "grant_not_found");
    // 与 N2 一致：作废提议是删掉那条文档（之后列表里没有它），只许 proposed
    if (grant.state !== "proposed") return h.apiError(409, "grant_state_conflict");
    s.grants.delete(grant.id);
    return result({ grant_id: grant.id, discarded: true, at: new Date(lines.now()).toISOString() });
  }
  if (name === "inquiry.cancel") {
    const inquiry = s.inquiries.get(body.inquiry_id);
    if (!inquiry) return h.apiError(404, "inquiry_not_found");
    inquiry.state = "cancelled";
    return result({ inquiry_id: inquiry.id });
  }
  if (name === "memory.resolve_contradiction") {
    const found = s.contradictions.find(c => c.id === body.contradiction_id);
    if (!found) return h.apiError(404, "not_found");
    found.state = "resolved";
    found.kept_assertion_id = body.keep_assertion_id ?? null;
    return result({ contradiction_id: found.id }, { undo: { undo_id: "undo_ctr", expires_at: "2027-01-07T07:00:00Z" } });
  }
  if (name === "silence.hold") {
    const watch = s.watches.find(w => w.decision_id === body.decision_id);
    if (!watch) return h.apiError(404, "not_found");
    watch.state = "held";
    watch.held_reason = body.reason;
    return result({ decision_id: watch.decision_id, state: "held" });
  }
  return h.apiError(404, "command_not_found", "v2_mock: no command " + name);
}

/** 改稿：版本不符或不在可改的状态 409 draft_conflict；只改给了的项，版本加一。 */
function editDraft(lines, req) {
  const draft = lines.state.drafts.get(req.params.id);
  if (!draft) return h.apiError(404, "draft_not_found");
  const body = req.body || {};
  if (body.expected_version !== draft.version || !["draft", "pending"].includes(draft.state)) return h.apiError(409, "draft_conflict");
  for (const key of ["subject", "body", "to", "cc"]) if (key in body) draft[key] = body[key];
  draft.version += 1;
  draft.edited_by = "owner";
  draft.updated_at = new Date(lines.now()).toISOString();
  return result({ draft_id: draft.id, version: draft.version, state: draft.state }, { undo: { undo_id: "undo_" + draft.id, expires_at: "2027-01-07T07:00:00Z" } });
}

/** 授权状态迁移：确认、延期（{until: "YYYY-MM-DD"}，上海当天 23:59:59）、收回。 */
function grantRoutes(lines) {
  const s = lines.state;
  const find = req => s.grants.get(req.params.id);
  const move = (req, from, change) => {
    const grant = find(req);
    if (!grant) return h.apiError(404, "grant_not_found");
    if (!from.includes(grant.state)) return h.apiError(409, "grant_state_conflict");
    change(grant);
    return result(grant);
  };
  return {
    "GET /v2/grants": req => {
      const state = req.query.state || "all";
      return { grants: [...s.grants.values()].filter(g => state === "all" || g.state === state) };
    },
    "GET /v2/grants/:id": req => find(req) || h.apiError(404, "grant_not_found"),
    "POST /v2/grants/:id/confirm": req => move(req, ["proposed"], g => { g.state = "active"; g.confirmed_at = new Date(lines.now()).toISOString(); }),
    "POST /v2/grants/:id/extend": req => {
      const until = req.body && req.body.until;
      if (typeof until !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(until)) return h.apiError(400, "grant_invalid");
      return move(req, ["active", "expired"], g => { g.state = "active"; g.until = new Date(until + "T23:59:59+08:00").toISOString().replace(".000", ""); });
    },
    "DELETE /v2/grants/:id": req => move(req, ["active"], g => { g.state = "revoked"; g.revoked_at = new Date(lines.now()).toISOString(); }),
    "GET /v2/grants/:id/uses": req => (find(req) ? { uses: s.uses[req.params.id] || [] } : h.apiError(404, "grant_not_found")),
  };
}

/** 拟稿、邀请、已发出。 */
function outboundRoutes(lines) {
  const s = lines.state;
  return {
    "GET /v2/outbound/drafts": req => {
      const state = req.query.state || "all";
      return { drafts: [...s.drafts.values()].filter(d => state === "all" || d.state === state).slice(0, Number(req.query.limit || 50)) };
    },
    "GET /v2/outbound/drafts/:id": req => s.drafts.get(req.params.id) || h.apiError(404, "draft_not_found"),
    "PUT /v2/outbound/drafts/:id": req => editDraft(lines, req),
    "GET /v2/outbound/invitations": () => ({ invitations: [] }),
    "GET /v2/outbound/sent": () => ({ sent: [] }),
  };
}

/** 查证、会诊、关系版图、久不回、判定。 */
function otherRoutes(lines) {
  const s = lines.state;
  return {
    "GET /v2/inquiries": req => {
      const state = req.query.state || "all";
      const open = ["open", "running"];
      const pick = i => state === "all" || (state === "open" ? open.includes(i.state) : state === "resolved" ? ["resolved", "failed", "cancelled"].includes(i.state) : i.state === state);
      return { inquiries: [...s.inquiries.values()].filter(pick) };
    },
    "GET /v2/inquiries/:id": req => s.inquiries.get(req.params.id) || h.apiError(404, "inquiry_not_found"),
    "GET /v2/workshop/consults/:id": req => s.consults.get(req.params.id) || h.apiError(404, "consult_not_found"),
    "GET /v2/memory/related": req => {
      if (Boolean(req.query.entity_id) === Boolean(req.query.q)) return h.apiError(400, "invalid_request");
      return s.relations;
    },
    "GET /v2/memory/contradictions": req => {
      const state = req.query.state || "open";
      return { contradictions: s.contradictions.filter(c => state === "all" || c.state === state) };
    },
    "GET /v2/memory/semantic": () => s.semantic,
    "GET /v2/silence/settings": () => s.silence,
    "PUT /v2/silence/settings": req => {
      const body = req.body || {};
      if ("hours" in body && !(Number.isInteger(body.hours) && body.hours >= 1 && body.hours <= 168)) return h.apiError(400, "invalid_request");
      Object.assign(s.silence, body, { updated_at: new Date(lines.now()).toISOString() });
      const waiting = s.watches.filter(w => w.state === "waiting").length;
      return result({ ...s.silence, pending_with_wait: waiting }, { undo: { undo_id: "undo_silence", expires_at: "2027-01-07T07:00:00Z" } });
    },
    "GET /v2/queries/silence.watches": req => {
      const all = req.query.state === "all";
      return { data: { watches: s.watches.filter(w => all || w.state === "waiting") } };
    },
    "POST /v2/commands/:name": req => command(lines, req),
  };
}

/** 第一版就有的两条：判定列表与拍板（第一版模式下没有五个新键）、改记忆。 */
function sharedRoutes(lines) {
  const s = lines.state;
  return {
    "GET /v2/decisions": () => ({ decisions: s.decisions }),
    "POST /v2/decisions/:id": req => {
      const at = s.decisions.findIndex(d => d.decision_id === req.params.id);
      if (at < 0) return h.apiError(404, "decision_not_found");
      const [gone] = s.decisions.splice(at, 1);
      const draft = gone.draft_ref ? s.drafts.get(gone.draft_ref) : null;
      if (draft) draft.state = req.body && req.body.approved ? "sent" : "discarded";
      return result({});
    },
    "PATCH /v2/memory/:id": req => {
      lines.commands.push({ name: "PATCH /v2/memory", body: req.body, headers: req.headers, id: req.params.id });
      return result({ id: req.params.id }, { undo: { undo_id: "undo_" + req.params.id, expires_at: "2027-01-07T07:00:00Z" } });
    },
  };
}

// 概览每次重取都并取的判定列表与盯守不算进「同时在途」（那个上限管的是卡片现取，见验收 13）
const UNCOUNTED = new Set(["GET /v2/decisions", "GET /v2/queries/silence.watches"]);

/** 给一条路由包上计数与假时钟延迟（量同时在途的请求数）。 */
function instrument(lines, key, handler) {
  if (UNCOUNTED.has(key)) {
    return async req => {
      lines.hits[key] = (lines.hits[key] || 0) + 1;
      if (lines.latency && lines.env) await lines.env.sleep(lines.latency, req.signal);
      return handler(req);
    };
  }
  return async req => {
    lines.hits[key] = (lines.hits[key] || 0) + 1;
    lines.active += 1;
    lines.maxActive = Math.max(lines.maxActive, lines.active);
    try {
      if (lines.latency && lines.env) await lines.env.sleep(lines.latency, req.signal);
      return handler(req);
    } finally {
      lines.active -= 1;
    }
  };
}

/** 建第二版假路由（见文件头）。 */
function createLines(opts = {}) {
  const mode = opts.mode || "v2";
  if (!["v1", "v2"].includes(mode)) throw new Error("v2_mock: mode must be v1 or v2");
  const missing = new Set(opts.missing || []);
  for (const name of missing) if (!OPTIONAL[name]) throw new Error("v2_mock: unknown optional path " + name);
  const lines = {
    mode, latency: opts.latency || 0, env: null, talk: null, commands: [], hits: {}, active: 0, maxActive: 0,
    now: () => (lines.env ? lines.env.now() : NOW),
    emit: (type, payload) => { if (!lines.talk) throw new Error("v2_mock: emit needs a booted talk"); lines.talk.emit(type, payload); },
  };
  lines.state = {
    drafts: new Map(fixture("drafts").drafts.map(d => [d.id, d])),
    grants: new Map(fixture("grants").grants.map(g => [g.id, g])),
    uses: { g2: fixture("grant-uses").uses },
    inquiries: new Map(fixture("inquiries").inquiries.map(i => [i.id, i])),
    consults: new Map(Object.entries(fixture("consults"))),
    relations: fixture("relations"),
    contradictions: fixture("contradictions").contradictions,
    semantic: fixture("semantic").vector_ready,
    silence: fixture("silence-settings"),
    watches: fixture("silence-watches").data.watches,
    decisions: opts.decisions || fixture("decisions")[mode].decisions,
  };
  const fresh = { ...grantRoutes(lines), ...outboundRoutes(lines), ...otherRoutes(lines) };
  const routes = {};
  for (const [key, handler] of Object.entries(fresh)) {
    const off = mode === "v1" || [...missing].some(name => OPTIONAL[name] === key);
    if (key === "POST /v2/commands/:name") {
      // 命令总线第一版就有：第一版模式下本线的命令都没登记（404 command_not_found），silence.hold 没批时同样
      routes[key] = instrument(lines, key, req => {
        if (mode === "v1" || (missing.has("hold") && req.params.name === "silence.hold")) return h.apiError(404, "command_not_found");
        return handler(req);
      });
      continue;
    }
    routes[key] = instrument(lines, key, off ? () => h.apiError(404, "not_found") : handler);
  }
  for (const [key, handler] of Object.entries(sharedRoutes(lines))) routes[key] = instrument(lines, key, handler);
  lines.routes = routes;
  return lines;
}

/** 起一个第二版首页（见文件头）。 */
async function bootV2(opts = {}) {
  const lines = createLines(opts);
  const talk = createTalk({ count: opts.count || 0, seed: opts.seed || [] });
  const locale = opts.locale || "zh";
  const env = h.createEnv({
    url: opts.url || "/", language: locale === "zh" ? "zh-CN" : "en-US", now: opts.now ?? NOW,
    routes: { ...talk.routes, ...lines.routes, ...(opts.routes || {}) },
  });
  talk.env = env;
  lines.env = env;
  lines.talk = talk;
  env.loadPage("v1/index.html");
  env.run(opts.scripts || h.coreScripts());
  const me = { ...ME, display_name: opts.displayName ?? "陈明", locale, timezone: opts.timezone || "Asia/Shanghai" };
  env.route("GET /v2/me", () => me);
  if (typeof opts.before === "function") opts.before(env.window.XV1, env);
  await h.startShell(env);
  const XV1 = env.window.XV1;
  return {
    env, talk, lines, XV1, t: XV1.i18n.t, me,
    $: sel => env.document.querySelector(sel),
    $$: sel => env.document.querySelectorAll(sel),
  };
}

module.exports = { NOW, FIXTURES, fixture, card, cardMessage, result, serialize, browserFocus, createLines, bootV2 };
