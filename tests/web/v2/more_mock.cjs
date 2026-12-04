// 「更多」行为测试的启动帮手（N8 T6）：在 v2_mock 的第二版假路由之上，加 /v2/forms、通用查询与留痕。
//
// 用法：
//   const mm = require("./more_mock.cjs");
//   const more = await mm.bootMore({ mode: "v2", section: "grants", locale: "zh", forms, queries, width, routes, missing });
//   more = { env, lines, XV1, t, forms, page(), $, $$, go(section) }。
//   mm.formsFor(mode, locale)：第一版模式给第一版夹具的表单；第二版模式另加 fixtures/forms-v2.zh.json 里各线真实的表单
//     （由真组合根第二版全开导出：命令名、栏、list_query 都照各线 forms.py）。
//   查询：第一版夹具 queries.json 的给数据，connections.list 用连接夹具（同第一版测试）；第二版模式下 grants.list、outbound.drafts、inquiry.list、memory.contradictions
//     取 lines.state 的内存状态（外层键照各线查询处理函数）；其余 404 command_not_found。
//   命令：memory.unlink 在这里记进 lines.commands 并办成，其余照 v2_mock。
"use strict";
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");

const TEN = ["files", "matters", "todos", "calendar", "reminders", "people", "connections", "grants", "records", "settings"];

/** 某种模式与语言下「更多」用的表单。 */
function formsFor(mode, locale) {
  const base = h.loadFixture("forms." + (locale || "zh"));
  if (mode === "v1") return base;
  return { forms: [...base.forms, ...m.fixture("forms-v2.zh").forms] };
}

/** 通用查询路由：第二版的四条查询取内存状态，第一版夹具的给数据，其余 404。 */
function queryRoute(lines, queries) {
  const s = lines.state;
  const v2 = {
    "grants.list": () => ({ grants: [...s.grants.values()] }),
    "outbound.drafts": () => ({ drafts: [...s.drafts.values()] }),
    "inquiry.list": () => ({ inquiries: [...s.inquiries.values()] }),
    "memory.contradictions": () => ({ contradictions: s.contradictions.filter(c => c.state === "open") }),
  };
  return req => {
    const name = req.params.name;
    if (Object.prototype.hasOwnProperty.call(queries, name)) return { data: queries[name] };
    if (lines.mode === "v2" && v2[name]) return { data: v2[name]() };
    if (name === "connections.list") return { data: h.loadFixture("connections") };
    return h.apiError(404, "command_not_found", "no query " + name);
  };
}

/** 起「更多」的某一栏（见文件头）。 */
async function bootMore(opts = {}) {
  const mode = opts.mode || "v2";
  const locale = opts.locale || "zh";
  const lines = m.createLines({ mode, missing: opts.missing });
  const forms = opts.forms || formsFor(mode, locale);
  const queries = opts.queries || h.loadFixture("queries");
  const records = queries["governance.records"] ? queries["governance.records"].records : [];
  const own = {
    "GET /v2/forms": () => forms,
    "GET /v2/queries/:name": queryRoute(lines, queries),
    "GET /v2/records": { records, next_after: null },
    "POST /v2/undo/:id": req => { lines.commands.push({ name: "undo", id: req.params.id }); return m.result({}); },
    // memory.unlink 不在 v2_mock 的命令里：这里记下并办成（N5 不给撤回句柄）；其余命令交给 v2_mock
    "POST /v2/commands/:name": req => {
      if (lines.mode === "v2" && req.params.name === "memory.unlink") {
        lines.commands.push({ name: "memory.unlink", body: req.body, headers: req.headers });
        return m.result({ relation_id: req.body && req.body.relation_id });
      }
      return lines.routes["POST /v2/commands/:name"](req);
    },
  };
  const env = h.createEnv({
    url: "/more/" + (opts.section || "files"), language: locale === "zh" ? "zh-CN" : "en-US", now: m.NOW,
    width: opts.width, media: opts.media,
    routes: { ...lines.routes, ...own, ...(opts.routes || {}) },
  });
  lines.env = env;
  env.route("GET /v2/me", () => ({ ...require("../v1/talk_mock.cjs").ME, display_name: "陈明", locale, timezone: "Asia/Shanghai" }));
  env.route("GET /v2/stream", () => h.text("", { headers: { "content-type": "text/event-stream" } }));
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  await h.startShell(env);
  await env.flush();
  const XV1 = env.window.XV1;
  const page = () => env.document.getElementById("xv1-page");
  return {
    env, lines, XV1, t: XV1.i18n.t, forms, page,
    $: sel => page().querySelector(sel),
    $$: sel => page().querySelectorAll(sel),
    go: async section => { await XV1.shell.current.navigate("/more/" + section); await env.flush(); },
  };
}

module.exports = { TEN, formsFor, bootMore };
