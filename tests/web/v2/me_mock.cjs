// 「我」行为测试的启动帮手（N8 T7）：在 v2_mock 的第二版假路由之上，加「我」八页各自要取的第一版接口。
//
// 用法：
//   const mm = require("./me_mock.cjs");
//   const me = await mm.bootMe({ mode: "v2", page: "profile", locale: "zh", routes, before });
//   me = { env, lines, XV1, t, page(), $, $$, text(), go(page) }。
//   mm.PAGES：八页，顺序同导航；mm.meRoutes()：八页要取的接口与撤回（第一版夹具；用量去掉第六种用途 indexing，
//     即 W3-0 之前的形状，用来比「改动前」的快照）。
"use strict";
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");

const PAGES = ["soul", "profile", "usage", "model-key", "notifications", "connections", "account", "memory"];

/** 八页要取的接口：第一版夹具。 */
function meRoutes() {
  const usage = h.loadFixture("usage");
  delete usage.by_purpose.indexing;
  const memory = h.loadFixture("memory");
  return {
    "GET /v2/soul": h.loadFixture("soul"),
    "GET /v2/butler/profile": h.loadFixture("profile"),
    "GET /v2/usage": req => ({ ...usage, month: req.query.month || usage.month }),
    "GET /v2/models/provider": h.loadFixture("provider"),
    "GET /v2/notifications/settings": h.loadFixture("notifications").settings,
    "GET /v2/connections": () => h.loadFixture("connections"),
    "GET /v2/memory": () => ({ assertions: memory.assertions.filter(a => a.subject === "self") }),
    "GET /v2/plugin-settings": { plugins: [] },
    "POST /v2/undo/:id": () => m.result({}),
  };
}

/** 起「我」的某一页（见文件头）。 */
async function bootMe(opts = {}) {
  const home = await m.bootV2({
    mode: opts.mode || "v2", url: "/me/" + (opts.page || "profile"), locale: opts.locale || "zh",
    routes: { ...meRoutes(), ...(opts.routes || {}) }, before: opts.before,
  });
  await home.env.flush();
  const page = () => home.env.document.getElementById("xv1-page");
  return {
    ...home, page,
    $: sel => page().querySelector(sel),
    $$: sel => page().querySelectorAll(sel),
    text: () => h.allText(page()),
    go: async name => { await home.XV1.shell.current.navigate("/me/" + name); await home.env.flush(); },
  };
}

module.exports = { PAGES, meRoutes, bootMe };
