// 对话与输入行为测试共用的假对话：照 tests/web/v1/_mock_talk.py 的形状，在假 fetch 上实现
// POST/GET /v2/conversation/messages、GET /v2/conversation/search、GET /v2/stream（外加一份空概览），并能像真服务那样稍后补一条回复进流。
"use strict";
const h = require("./harness.cjs");

const ME = {
  owner_id: "owner-1", email: "owner@example.com", display_name: "Owner", locale: "en", timezone: "UTC",
  model_configured: true, login_methods: ["email"], preferences: { skin: "courtyard", tianyan: false },
};
const BASE = Date.parse("2026-06-01T00:00:00Z");

/** 一条对话消息（形状照 conversation-message.schema.json）。 */
function message(id, role, text, at, extra = {}) {
  return { id, role, text, at: new Date(at).toISOString(), attachments: [], commission_ids: [], cards: [], ...extra };
}

/** 预置 count 条历史：m-0000 起，主人与管家交替，每条隔一分钟。 */
function history(count) {
  const list = [];
  for (let i = 0; i < count; i++) {
    const id = "m-" + String(i).padStart(4, "0");
    list.push(message(id, i % 2 ? "butler" : "owner", "history line " + i, BASE + i * 60000));
  }
  return list;
}

/**
 * 建假对话。opts：count（历史条数）、seed（额外的历史消息，排在最后）、ackDelay（回执延迟，毫秒，假时钟）、
 * post（自定义 POST 处理，(req, talk) => 回应 | undefined 时走默认）。
 * 返回 talk：{ messages, receipts, sse, routes, finish(ownerId), pushReply(msg) }。
 */
function createTalk(opts = {}) {
  const talk = { messages: [...history(opts.count || 0), ...(opts.seed || [])], receipts: new Map(), sse: h.createEnv().sse(), seq: 0, live: 0 };
  const clock = () => (talk.env ? talk.env.now() : Date.now());
  /** 往流里推一帧。 */
  talk.emit = (type, payload) => { talk.seq += 1; talk.sse.send({ id: talk.seq, event: type, data: { event_id: "e" + talk.seq, seq: talk.seq, type, payload, stage: null } }); };
  /** 像真服务那样补一条回复：写进对话，再往流里推 ReplySent。 */
  talk.pushReply = (text, extra = {}) => {
    const reply = message("m-live-" + ++talk.live, "butler", text, clock(), extra);
    talk.messages.push(reply);
    talk.emit("steward.ReplySent", { message_id: reply.id, reply_to: null, card_kinds: [], asks_owner: false, proactive: false });
    return reply;
  };
  /** 默认的发消息：同一 request_id 回同一份回执；先写好主人原话与「在办」回执，延迟 ackDelay 回应。 */
  const post = req => {
    const custom = opts.post && opts.post(req, talk);
    if (custom !== undefined) return custom;
    const requestId = req.body.get("request_id");
    if (!talk.receipts.has(requestId)) {
      const text = req.body.get("text") || "";
      const owner = message("m-live-" + ++talk.live, "owner", text, clock());
      const reply = message("m-live-" + ++talk.live, "butler", "SERVER RECEIPT for " + text, clock() + 1);
      talk.messages.push(owner, reply);
      talk.receipts.set(requestId, { owner_message: owner, reply, state: "working" });
    }
    return h.json(talk.receipts.get(requestId), { delay: opts.ackDelay ?? 200 });
  };
  const list = req => {
    const limit = Number(req.query.limit || 50);
    let end = talk.messages.length;
    if (req.query.before) end = talk.messages.findIndex(m => m.id === req.query.before);
    if (end < 0) return h.apiError(404, "not_found", "no such message");
    const start = Math.max(0, end - limit);
    const items = talk.messages.slice(start, end);
    return { items, next_before: items.length && start > 0 ? items[0].id : null };
  };
  const search = req => {
    const q = String(req.query.q || "").toLowerCase();
    return { items: talk.messages.filter(m => m.text.toLowerCase().includes(q)).slice(-50) };
  };
  talk.routes = {
    "GET /v2/me": () => ME,
    "GET /v2/conversation/messages": list,
    "POST /v2/conversation/messages": post,
    "GET /v2/conversation/search": search,
    "GET /v2/stream": talk.sse,
    // 首页概览（Task 5 起首页挂概览）：四块都空；概览测试自己覆盖这条
    "GET /v2/overview": () => ({ today: [], waiting: [], in_progress: [], notifications: [] }),
    // 概览每次重取并取的判定列表（第一版形状，空）；第二版测试经 v2_mock 覆盖这条
    "GET /v2/decisions": () => ({ decisions: [] }),
    // 首页舞台（Task 6 起首页挂舞台）：没有事件；舞台测试自己覆盖这条
    "GET /v2/stage": () => ({ events: [], last_seq: 0 }),
  };
  return talk;
}

/** 起一个首页：假对话 + 主壳；返回 { env, talk, XV1, t, $, $$ }。 */
async function bootHome(opts = {}) {
  const talk = createTalk(opts);
  const env = h.createEnv({ url: "/", language: opts.language || "en-US", routes: { ...talk.routes, ...(opts.routes || {}) } });
  talk.env = env;
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  const me = opts.locale ? { ...ME, locale: opts.locale } : ME;
  env.route("GET /v2/me", () => me);
  await h.startShell(env);
  const XV1 = env.window.XV1;
  return {
    env, talk, XV1, t: XV1.i18n.t,
    $: sel => env.document.querySelector(sel),
    $$: sel => env.document.querySelectorAll(sel),
  };
}

/** 在输入框里打一句并发出（走表单提交）。 */
function typeAndSend(env, text) {
  const input = env.document.querySelector('[data-role="composer-input"]');
  input.value = text;
  env.document.querySelector('[data-role="send"]').click();
}

module.exports = { ME, message, history, createTalk, bootHome, typeAndSend };
