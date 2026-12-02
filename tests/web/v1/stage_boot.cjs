// 舞台与天眼行为测试共用：起整页首页（假对话 + 主壳 + 全部首屏脚本），舞台的设备探测、帧回调与时钟可注入，
// GET /v2/stream 每次连接按顺序发给 streams[0]、streams[1]……（主壳共用的那条是第一条，天眼自己的是后面的）。
"use strict";
const h = require("./harness.cjs");
const { ME, createTalk } = require("./talk_mock.cjs");

/**
 * opts：me（覆盖 ME 的字段，preferences 整个替换）、stage（GET /v2/stage 的回应，缺省夹具 stage）、
 * webgl2（布尔，缺省 true）、raf（帧回调，缺省假时钟每 16 毫秒一帧）、routes、beforeStart(env)、language。
 * 返回 { env, talk, XV1, t, me, streams, $, $$, stage, courtyard(), put() }。
 */
async function bootStage(opts = {}) {
  const talk = createTalk({ count: 0 });
  const streams = [talk.sse];
  let connects = 0;
  const stream = req => {
    while (streams.length <= connects) streams.push(h.createEnv().sse());
    const sse = streams[connects++];
    return sse.reply(req);
  };
  const stageBody = opts.stage || h.loadFixture("stage");
  const routes = {
    ...talk.routes,
    "GET /v2/stream": stream,
    "GET /v2/stage": typeof stageBody === "function" ? stageBody : () => stageBody,
    "PUT /v2/me/preferences": req => {
      me.preferences = { ...me.preferences, ...req.body };
      return { preferences: me.preferences };
    },
    ...(opts.routes || {}),
  };
  const env = h.createEnv({ url: "/", language: opts.language || "zh-CN", routes });
  talk.env = env;
  const me = { ...ME, locale: "zh-CN", timezone: "Asia/Shanghai", ...(opts.me || {}) };
  env.route("GET /v2/me", () => me);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  const XV1 = env.window.XV1;
  XV1.stageHost.env = {
    webgl2: () => opts.webgl2 !== false,
    raf: opts.raf ? opts.raf(env) : undefined,
    now: () => env.now(),
  };
  if (opts.beforeStart) opts.beforeStart(env);
  await h.startShell(env);
  await env.flush();
  const record = env.window.__courtyard;
  return {
    env, talk, XV1, t: XV1.i18n.t, me, streams,
    $: sel => env.document.querySelector(sel),
    $$: sel => env.document.querySelectorAll(sel),
    stage: env.document.querySelector("#xv1-stage"),
    /** 最近挂上的小院替身（没有给 null）。 */
    courtyard: () => (record.scenes.length ? record.scenes[record.scenes.length - 1] : null),
    /** 发出的 PUT /v2/me/preferences 请求体。 */
    put: () => env.callsTo("PUT /v2/me/preferences").map(c => h.plain(c.body)),
  };
}

/** 往某条流里推一帧（形状照 /v2/stream 的 data）。 */
function frame(sse, seq, type, extra = {}) {
  sse.send({ id: seq, event: type, data: { event_id: "e" + seq, seq, type, actor: { kind: "butler", id: "butler" }, at: "2026-12-01T09:00:00+08:00", commission_id: null, causation_id: null, payload: {}, trust: "owner", stage: null, ...extra } });
}

/** 场景里最后一次 settle 的 poses。 */
function lastPoses(scene) {
  const calls = scene.calls.filter(c => c[0] === "settle");
  return calls.length ? h.plain(calls[calls.length - 1][1][0]) : null;
}

module.exports = { bootStage, frame, lastPoses };
