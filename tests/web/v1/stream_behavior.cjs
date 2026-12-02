// 事件流的真脚本行为：解析 SSE 帧、按 seq 去重、断线重连带 after_seq、退避 1、2、4……至多 30 秒、401 停下、关掉后不再连。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

/** 建环境、跑首屏脚本，给出请求客户端与一条事件流。 */
function setup(routes = {}, streamOpts = {}) {
  const env = h.createEnv({ routes });
  envs.push(env);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  const XV1 = env.window.XV1;
  const lost = [];
  const api = XV1.api.create({ fetch: env.fetch, locale: "en", location: env.location, onUnauthorized: () => lost.push("api") });
  const stream = XV1.stream.create({ api, root: env.window, onUnauthorized: () => lost.push("stream"), ...streamOpts });
  return { env, XV1, api, stream, lost };
}

/** 一帧信封：seq 与类型。 */
const frame = (seq, type = "steward.ReplySent", payload = {}) => ({ id: seq, event: type, data: { event_id: "e" + seq, seq, type, payload, stage: null } });

test("parses frames, ignores comments, dispatches by type and '*', drops duplicate and older seq", async () => {
  const sse = h.createEnv().sse();
  const { env, stream } = setup({ "GET /v2/stream": sse });
  const all = [];
  const replies = [];
  stream.subscribe("*", e => all.push(e.seq));
  stream.subscribe("steward.ReplySent", e => replies.push(e.payload.message_id));
  await env.flush();
  assert.equal(sse.connections.length, 1, "one subscribe starts one connection");
  const req = sse.connections[0].req;
  assert.equal(req.query.after_seq, "0");
  assert.equal(req.headers.accept, "text/event-stream");
  assert.equal(req.headers["x-requested-by"], "xuanpu");
  sse.comment("keepalive");
  sse.send(frame(1, "steward.ReplySent", { message_id: "m1" }));
  sse.send(frame(2, "workshop.JobStarted"));
  sse.send(frame(2, "workshop.JobStarted"));
  sse.send(frame(1, "steward.ReplySent", { message_id: "m1" }));
  sse.send({ id: 3, event: "x", data: '{"seq": 3,\n"type": "x"}' });
  await env.flush();
  assert.deepEqual(h.plain(all), [1, 2, 3], "duplicate seq is dispatched once, older seq dropped");
  assert.deepEqual(h.plain(replies), ["m1"]);
  assert.equal(stream.lastSeq(), 3);
  stream.close();
});

test("reconnects after a drop with after_seq = last seq; replayed frames are not dispatched again", async () => {
  const sse = h.createEnv().sse();
  const { env, stream } = setup({ "GET /v2/stream": sse });
  const all = [];
  stream.subscribe("*", e => all.push(e.seq));
  await env.flush();
  sse.send(frame(5));
  sse.send(frame(6));
  await env.flush();
  sse.close();
  await env.flush();
  assert.equal(sse.connections.length, 1);
  await env.tick(999);
  assert.equal(sse.connections.length, 1, "waits one second before reconnecting");
  await env.tick(1);
  assert.equal(sse.connections.length, 2);
  assert.equal(sse.connections[1].req.query.after_seq, "6");
  sse.send(frame(6));
  sse.send(frame(7));
  await env.flush();
  assert.deepEqual(h.plain(all), [5, 6, 7]);
  // 网络错误同样重连
  sse.fail();
  await env.tick(1000);
  assert.equal(sse.connections.length, 3);
  assert.equal(sse.connections[2].req.query.after_seq, "7");
  stream.close();
  assert.equal(sse.open, false, "close aborts the open connection");
  await env.tick(120000);
  assert.equal(sse.connections.length, 3, "a closed stream never reconnects");
});

test("backoff 1, 2, 4, 8, 16, 30, 30 seconds; a successful connection resets it", async () => {
  let failing = true;
  const sse = h.createEnv().sse();
  const at = [];
  const holder = {};
  const { env, stream } = setup({
    "GET /v2/stream": () => { at.push(holder.env.now()); return failing ? h.apiError(503, "unavailable", "down") : sse; },
  }, { autoStart: false });
  holder.env = env;
  stream.subscribe("*", () => {});
  stream.start();
  await env.tick(91000);
  const gaps = at.slice(1).map((t, i) => t - at[i]);
  assert.deepEqual(gaps, [1000, 2000, 4000, 8000, 16000, 30000, 30000]);
  failing = false;
  await env.tick(30000);
  assert.equal(sse.connections.length, 1);
  sse.close();
  await env.flush();
  const before = at.length;
  await env.tick(1000);
  assert.equal(at.length, before + 1, "after a good connection the next retry waits one second again");
  stream.close();
});

test("401 stops the stream for good and reports it", async () => {
  const { env, stream, lost } = setup({ "GET /v2/stream": h.apiError(401, "unauthenticated", "expired") });
  stream.subscribe("*", () => {});
  await env.flush();
  assert.deepEqual(h.plain(lost), ["api", "stream"]);
  assert.equal(stream.status().running, false);
  await env.tick(120000);
  assert.equal(env.callsTo("GET /v2/stream").length, 1, "no reconnect after 401");
});

test("seed moves the start forward; a subscriber that throws does not stop the others", async () => {
  const sse = h.createEnv().sse();
  const { env, stream } = setup({ "GET /v2/stream": sse }, { autoStart: false });
  const got = [];
  stream.subscribe("*", () => { throw new Error("boom"); });
  stream.subscribe("*", e => got.push(e.seq));
  stream.seed(40);
  await env.flush();
  assert.equal(sse.connections.length, 0, "autoStart: false waits for start()");
  stream.start();
  await env.flush();
  assert.equal(sse.connections[0].req.query.after_seq, "40");
  sse.send(frame(39));
  sse.send(frame(41));
  await env.flush();
  assert.deepEqual(h.plain(got), [41]);
  assert.equal(env.logsAt("error").length, 1);
  stream.close();
});

(async () => {
  for (const [name, fn] of cases) {
    try {
      await fn();
    } catch (err) {
      console.error("FAIL: " + name);
      console.error(err);
      process.exit(1);
    }
  }
  for (const env of envs) env.assertNoUnmatched();
  await new Promise(r => setImmediate(r));
  if (unhandled.length) { console.error("unhandled rejections", unhandled); process.exit(1); }
  console.log("stream behavior passed");
})();
