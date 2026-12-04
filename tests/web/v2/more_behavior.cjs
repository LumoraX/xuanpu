// 「更多」（N8 T6，稿第 5.7、5.8 节；验收 16、17）的真脚本行为：列表项视图登记表（长期授权一栏是授权面板、拟稿是拟稿面板、
// 没登记的照旧画键值、新加的表单不改页面代码就出现）、「人与关系」的语义检索状态（七种与 404 退回）、关系按跳数分组、
// 宽屏两圈小图（窄屏不画、至多 20 点）、断开、矛盾裁决两种请求体与撤回；第一版模式下十栏与改动前逐字相同。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");
const mm = require("./more_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const WIDE = { "(min-width: 600px)": true };

/** 起一栏并记下环境（收尾时查没人接的请求）。 */
async function boot(opts) {
  const more = await mm.bootMore(opts);
  envs.push(more.env);
  return more;
}
/** 控制台错误条数。 */
const errors = more => more.env.logsAt("error").length;
/** 某条命令收到的请求体。 */
const commandsTo = (more, name) => more.lines.commands.filter(c => c.name === name);
/** 某一栏在表单里的命令。 */
const formsIn = (more, section) => more.forms.forms.filter(f => f.section === section).map(f => f.command);
/** 页面里 data-role 的文字。 */
const roleText = (node, role) => { const n = node.querySelector('[data-role="' + role + '"]'); return n ? n.textContent : null; };

test("first-version mode: the ten sections are byte-for-byte the old ones and nothing extra is requested", async () => {
  const golden = m.fixture("v1-more-dom");
  for (const locale of ["zh", "en"]) {
    const more = await boot({ mode: "v1", locale, section: "files" });
    for (const section of mm.TEN) {
      await more.go(section);
      assert.equal(m.serialize(more.page()), golden.dom[locale][section], locale + " " + section);
    }
    assert.equal(more.env.calls.filter(c => c.path.startsWith("/v2/memory")).length, 0);
    assert.ok(!more.env.scripts.some(src => src.includes("more/people.js")), "the people view is not loaded");
    assert.equal(errors(more), 0);
  }
});

test("grants: list items are grant panels drawn from the list (no refetch); forms are exactly the section's forms", async () => {
  const more = await boot({ section: "grants" });
  const items = more.$$('[data-list="grants.list"] > ul > li[data-item]');
  assert.equal(items.length, more.lines.state.grants.size);
  for (const li of items) assert.ok(li.querySelector('[data-card="grant"]'), "each item is a grant panel");
  assert.equal(more.$$('[data-list="grants.list"] dl.xv1-more-kv').length, 0, "no key/value rows");
  assert.deepEqual(more.$$("[data-command]").map(n => n.getAttribute("data-command")), formsIn(more, "grants"));
  assert.ok(formsIn(more, "grants").length >= 6);
  assert.equal(more.env.callsTo("GET /v2/grants").length, 0, "the panels draw the views they were given");
  // 收回一条：卡内确认后 DELETE，办成后整张列表重取（旧面板撤下）
  const active = items.find(li => li.querySelector('[data-action="revoke"]'));
  active.querySelector('[data-action="revoke"]').click();
  active.querySelector('[data-action="confirm"]').click();
  await more.env.flush();
  assert.equal(more.env.callsTo("DELETE /v2/grants/:id").length, 1);
  assert.equal(errors(more), 0);
});

test("two list reloads racing: the slower one wins and every panel taken off the page was disposed", async () => {
  const more = await boot({ section: "grants", routes: {
    "GET /v2/queries/:name": req => (req.params.name === "grants.list"
      ? h.json({ data: m.fixture("grants") }, { delay: 100 })
      : h.apiError(404, "command_not_found")),
    "POST /v2/commands/:name": () => m.result({}),
  } });
  const { env } = more;
  const wait = async ms => { await env.tick(ms); await env.flush(); };
  await wait(100);
  const box = more.$('[data-list="grants.list"]');
  assert.ok(box.querySelector('[data-card="grant"]'), "first load drawn");
  const submit = async () => {
    const card = more.$('[data-command="grants.revoke"]');
    card.querySelector('input[name="grant_id"]').value = "g2";
    card.querySelector('button[type="submit"]').click();
    await env.flush();
  };
  const seen = new Set();
  const disposed = new Set();
  const track = () => {
    for (const panel of box.querySelectorAll('[data-card="grant"]')) {
      if (seen.has(panel)) continue;
      seen.add(panel);
      const original = panel.xv1Dispose;
      panel.xv1Dispose = () => { disposed.add(panel); original(); };
    }
  };
  track();
  await submit();
  await wait(50);
  await submit();
  await wait(50);
  track();
  await wait(60);
  track();
  assert.ok(box.querySelector('[data-card="grant"]'), "the last load is drawn");
  const leaked = [...seen].filter(panel => !panel.isConnected && !disposed.has(panel));
  assert.equal(leaked.length, 0, "panels off the page but still subscribed");
  assert.equal(errors(more), 0);
});

test("grants: with forms but no grants yet the section still says there are no standing grants", async () => {
  const more = await mm.bootMore({ section: "grants" });
  envs.push(more.env);
  more.lines.state.grants.clear();
  await more.go("files");
  await more.go("grants");
  assert.equal(more.$('[data-list="grants.list"]').textContent, more.t("more_grants_empty"));
  assert.equal(more.t("more_grants_empty"), "还没有长期授权。");
});

test("drafts are draft panels; queries without a registered view still draw key/value lists", async () => {
  const more = await boot({ section: "connections" });
  const drafts = more.$$('[data-list="outbound.drafts"] li[data-item]');
  assert.equal(drafts.length, more.lines.state.drafts.size);
  for (const li of drafts) assert.ok(li.querySelector('[data-card="draft"]'));
  assert.ok(more.$('[data-list="connections.list"] dl.xv1-more-kv'), "connections.list has no view: key/value as before");
  assert.deepEqual(more.$$("[data-command]").map(n => n.getAttribute("data-command")), formsIn(more, "connections"));
  await more.go("files");
  assert.ok(more.$$('[data-list="files.list"] li[data-item] > dl').length > 0);
  assert.equal(errors(more), 0);
});

test("a new fixture form shows up without page changes; an inquiry.list query draws inquiry panels", async () => {
  const forms = mm.formsFor("v2", "zh");
  forms.forms.push(
    { command: "demo.ping", title: "Ping", section: "matters", list_query: "demo.items", fields: [{ name: "note", kind: "text", label: "Note", required: false, options: [] }] },
    { command: "demo.ask", title: "Ask", section: "matters", list_query: "inquiry.list", fields: [] },
  );
  const queries = { ...h.loadFixture("queries"), "demo.items": { items: [{ id: "d1", note: "<img src=x onerror=alert(1)>" }] } };
  const more = await boot({ section: "matters", forms, queries });
  assert.ok(more.$('[data-command="demo.ping"]'));
  assert.deepEqual(more.$$("[data-command]").map(n => n.getAttribute("data-command")), formsIn(more, "matters"));
  const demo = more.$('[data-list="demo.items"]');
  assert.equal(demo.querySelectorAll("dl").length, 1);
  assert.equal(demo.querySelectorAll("img").length, 0);
  const inquiries = more.$$('[data-list="inquiry.list"] li[data-item]');
  assert.equal(inquiries.length, more.lines.state.inquiries.size);
  for (const li of inquiries) assert.ok(li.querySelector('[data-card="inquiry"]'));
  assert.equal(errors(more), 0);
});

// 稿第 5.8 节的表（数字取自夹具）
const SEMANTIC = {
  vector_ready: "",
  vector_near_full: "记忆快到 20000 条上限了（已有 18200 条），到了会暂停语义检索",
  text_unavailable: "语义检索未开启：当前模型不提供向量接口，先用文字检索",
  text_building: "语义检索正在建索引（已建 1200 / 2000 条），建好之前先用文字检索",
  text_budget: "快到本月用量上限，语义检索先停了，改用文字检索",
  text_full: "记忆超过 20000 条，语义检索暂停，改用文字检索",
  text_off: "语义检索没有打开，现在用的是文字检索",
};

/** 在「人与关系」一栏按名字找一次。 */
async function search(more, q) {
  const form = more.$('[data-role="search"]');
  form.querySelector("input").value = q;
  form.requestSubmit();
  await more.env.flush();
}

test("people: seven semantic states read as in the table; numbers come from the response", async () => {
  const fx = m.fixture("semantic");
  for (const [name, text] of Object.entries(SEMANTIC)) {
    const more = await mm.bootMore({ section: "people", routes: { "GET /v2/memory/semantic": () => fx[name] } });
    envs.push(more.env);
    assert.equal(roleText(more.page(), "semantic"), text, name);
    assert.equal(errors(more), 0);
  }
  const en = await boot({ section: "people", locale: "en", routes: { "GET /v2/memory/semantic": () => fx.text_building } });
  assert.equal(roleText(en.page(), "semantic"), "Semantic search is building its index (1200 / 2000 done); text search is used until it's ready");
});

test("people: without the status endpoint (404) the line falls back to the related response's semantic", async () => {
  const more = await boot({ section: "people", missing: ["semantic"] });
  assert.equal(roleText(more.page(), "semantic"), "");
  more.lines.state.relations.semantic = "text";
  await search(more, "陈");
  assert.equal(roleText(more.page(), "semantic"), "语义检索未开启，现在用的是文字检索");
  more.lines.state.relations.semantic = "vector";
  await search(more, "陈");
  assert.equal(roleText(more.page(), "semantic"), "");
  assert.equal(errors(more), 0);
});

test("people: relations grouped by hops, predicate wording, provenance badges, centering, unlink with a confirm", async () => {
  const more = await boot({ section: "people" });
  assert.equal(more.$('[data-list="memory.related"]'), null, "the people view owns memory.related");
  assert.equal(more.$('[data-list="memory.contradictions"]'), null, "the people view owns memory.contradictions");
  assert.equal(typeof more.XV1.moreItemViews["memory.contradictions"], "function");
  await search(more, "陈总");
  const call = more.env.callsTo("GET /v2/memory/related").at(-1);
  assert.deepEqual(h.plain(call.query), { q: "陈总", hops: "3", limit: "20" });
  const groups = more.$$('[data-role="group"]');
  assert.deepEqual(groups.map(g => g.getAttribute("data-hops")), ["1", "2", "3"]);
  assert.deepEqual(groups.map(g => g.querySelector("h4").textContent), ["直接相关", "隔一层", "隔两层"]);
  const rows = more.$$('[data-role="relation"]');
  const line = li => [...li.querySelectorAll('[data-action="center"], [data-role="predicate"]')].map(n => n.textContent).join("");
  assert.equal(line(rows[0]), "陈总 —在…工作→ 某某资本");
  assert.equal(line(rows[1]), "陈总 —同事→ 王海峰");
  assert.equal(line(rows[2]), "陈总 —合伙人→ 李总");
  assert.equal(line(rows[3]), "陈总 —mentor_of→ 赵老师");
  assert.deepEqual(rows.map(r => roleText(r, "provenance")), ["你说的", "待核实", "已证实", "推演"]);
  assert.deepEqual(rows.map(r => roleText(r, "external")), [null, "外面读来的", null, null]);
  assert.deepEqual(rows.map(r => Boolean(r.querySelector('[data-action="unlink"]'))), [true, true, false, false]);
  assert.equal(roleText(more.page(), "center"), "以 陈总 为中心");
  // 断开：第一次点只出确认，确定后才发
  rows[0].querySelector('[data-action="unlink"]').click();
  assert.equal(commandsTo(more, "memory.unlink").length, 0);
  rows[0].querySelector('[data-action="confirm"]').click();
  await more.env.flush();
  const unlink = commandsTo(more, "memory.unlink");
  assert.equal(unlink.length, 1);
  assert.deepEqual(h.plain(unlink[0].body), { relation_id: "rel_1" });
  assert.ok(unlink[0].headers["idempotency-key"]);
  // 点名字以它为中心
  more.$$('[data-role="relation"]')[1].querySelectorAll('[data-action="center"]')[1].click();
  await more.env.flush();
  assert.deepEqual(h.plain(more.env.callsTo("GET /v2/memory/related").at(-1).query), { entity_id: "ent_wang", hops: "3", limit: "20" });
  assert.equal(errors(more), 0);
});

test("people: no map at 375 px; at 1280 px a map with at most 20 dots, titles, a summary label, and clickable dots", async () => {
  const narrow = await boot({ section: "people", width: 375 });
  await search(narrow, "陈总");
  assert.equal(narrow.$$("svg").length, 0);
  assert.ok(narrow.$$('[data-role="relation"]').length > 0, "the list alone is the full equivalent");
  const many = m.fixture("relations");
  for (let i = 0; i < 25; i++) {
    many.relations.push({ ...many.relations[0], object_id: "ent_x" + i, object_name: "<b>人" + i + "</b>", hops: 1 + (i % 2), relation_id: i % 2 ? null : "rel_x" + i });
  }
  const wide = await boot({ section: "people", width: 1280, media: WIDE, routes: { "GET /v2/memory/related": () => many } });
  await search(wide, "陈总");
  const svg = wide.$("svg");
  assert.ok(svg);
  assert.equal(svg.getAttribute("role"), "img");
  assert.match(svg.getAttribute("aria-label"), /^以 陈总 为中心的关系图，20 个相关的人或事/);
  const dots = svg.querySelectorAll('[data-role="dot"][data-entity]');
  assert.ok(dots.length > 0 && dots.length <= 20, String(dots.length));
  assert.equal(dots.length, 20);
  for (const d of dots) assert.ok(d.querySelector("title").textContent);
  assert.equal(svg.querySelectorAll("b").length, 0, "names are text inside <title>");
  dots[0].dispatchEvent(new h.FakeEvent("click", { bubbles: true }));
  await wide.env.flush();
  assert.equal(wide.env.callsTo("GET /v2/memory/related").at(-1).query.entity_id, dots[0].getAttribute("data-entity"));
  assert.equal(errors(wide), 0);
});

test("contradictions: wording, keep this one (keep_assertion_id a2) with undo, and both are right (null)", async () => {
  const more = await boot({ section: "people" });
  assert.equal(more.env.callsTo("GET /v2/memory/contradictions").at(-1).query.state, "open");
  const item = more.$('[data-role="contradiction"]');
  assert.equal(roleText(item, "title"), "关于 陈总 的 职务，有 2 种说法");
  const rows = item.querySelectorAll('[data-role="assertion"]');
  assert.deepEqual(rows.map(r => roleText(r, "value")), ["合伙人", "副总裁"]);
  assert.deepEqual(rows.map(r => roleText(r, "provenance")), ["你说的", "待核实"]);
  assert.ok(roleText(rows[0], "recorded").startsWith("记下于 "));
  assert.equal(rows[0].querySelector('[data-action="keep"]').getAttribute("aria-label"), "以这条为准：合伙人");
  rows[0].querySelector('[data-action="keep"]').click();
  await more.env.flush();
  const sent = commandsTo(more, "memory.resolve_contradiction");
  assert.equal(sent.length, 1);
  assert.deepEqual(h.plain(sent[0].body), { contradiction_id: "ctr_1", keep_assertion_id: "a2" });
  assert.ok(sent[0].headers["idempotency-key"]);
  assert.equal(roleText(item, "status"), "记下了，以这条为准。");
  item.querySelector('[data-role="undo"]').click();
  await more.env.flush();
  assert.deepEqual(commandsTo(more, "undo").map(c => c.id), ["undo_ctr"]);
  assert.equal(more.env.callsTo("POST /v2/undo/:id").length, 1);

  const again = await boot({ section: "people" });
  again.$('[data-role="contradiction"] [data-action="both"]').click();
  await again.env.flush();
  assert.deepEqual(h.plain(commandsTo(again, "memory.resolve_contradiction")[0].body), { contradiction_id: "ctr_1", keep_assertion_id: null });
  assert.equal(roleText(again.$('[data-role="contradiction"]'), "status"), "记下了，两种说法都算数。");
  assert.equal(errors(more) + errors(again), 0);
});

test("people: a failed resolve or unlink is announced with role=alert", async () => {
  const more = await boot({ section: "people", routes: { "POST /v2/commands/:name": () => h.apiError(503, "unavailable") } });
  const item = more.$('[data-role="contradiction"]');
  item.querySelector('[data-action="both"]').click();
  await more.env.flush();
  const status = item.querySelector('[data-role="status"]');
  assert.equal(status.getAttribute("role"), "alert");
  assert.ok(status.textContent);
  await search(more, "陈总");
  const row = more.$$('[data-role="relation"]')[0];
  row.querySelector('[data-action="unlink"]').click();
  row.querySelector('[data-action="confirm"]').click();
  await more.env.flush();
  const unlinked = row.querySelector('[data-role="status"]');
  assert.equal(unlinked.getAttribute("role"), "alert");
  assert.ok(unlinked.textContent);
});

test("contradiction item view works on its own; foreign names and values stay text", async () => {
  const more = await boot({ section: "people" });
  const evil = "<img src=x onerror=alert(1)>";
  const c = { ...m.fixture("contradictions").contradictions[0], subject_name: evil };
  c.assertions[0].value = evil;
  const ctx = { ...more.XV1.v2.live.context({ api: more.XV1.shell.current.api, t: more.t, document: more.env.document, formatDateTime: iso => iso }) };
  const node = more.XV1.moreItemViews["memory.contradictions"](c, ctx);
  assert.equal(node.querySelectorAll("img").length, 0);
  assert.ok(roleText(node, "title").includes(evil));
  assert.equal(roleText(node.querySelector('[data-role="assertion"]'), "value"), evil);
  const en = await boot({ section: "people", locale: "en" });
  assert.equal(roleText(en.$('[data-role="contradiction"]'), "title"), "陈总's title: 2 different accounts");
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
  console.log("more behavior passed");
})();
