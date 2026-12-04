// 「更多」的真脚本行为（红线 8：每个领域命令都能在这里手动做完）：十栏按夹具归位、新命令不改代码就出现、
// 列表通用渲染只当文字且不显示密钥、提交（JSON / multipart、Idempotency-Key 重试同一个）、结果（撤回、停在门前、没办成）、
// 必填校验、密钥提交后不留明文、长期授权为空的说明、留痕翻页；脚本源码里没有任何具体命令名；
// 给了命令行参数（真服务端组合出的表单 JSON 路径）时，再用真表单把每一栏画一遍。
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const h = require("./harness.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

const TEN = ["files", "matters", "todos", "calendar", "reminders", "people", "connections", "grants", "records", "settings"];
const ME = {
  owner_id: "owner-1", email: "owner@example.com", display_name: "Owner", locale: "zh-CN", timezone: "Asia/Shanghai",
  model_configured: true, login_methods: ["email"], preferences: { skin: "courtyard", tianyan: false },
};
const HOME_ROUTES = {
  "GET /v2/conversation/messages": { items: [], next_before: null },
  "GET /v2/stream": () => h.text("", { headers: { "content-type": "text/event-stream" } }),
  "GET /v2/overview": { today: [], waiting: [], in_progress: [], notifications: [] },
  "GET /v2/decisions": { decisions: [] },
  "GET /v2/stage": { events: [], last_seq: 0 },
};
const UNDO = { undo_id: "undo-77", expires_at: "2026-12-31T09:00:00Z" };
const OK_UNDO = { ok: true, data: {}, undo: UNDO, decision_id: null, reason: null };
// 每种控件在页面上应是什么元素（bool 必填是勾选框，选填是三态下拉：不改 / 是 / 否）
const CONTROL = {
  text: ["input", "text"], textarea: ["textarea", null], number: ["input", "number"], date: ["input", "date"],
  datetime: ["input", "datetime-local"], select: ["select", null], multiselect: ["select", null], file: ["input", "file"],
  secret: ["input", "password"], ref: ["input", "text"],
};

/** 查询路由：夹具里的给数据，connections.list 用连接夹具，其余 404。 */
function queryRoute(queries) {
  return req => {
    const name = req.params.name;
    if (Object.prototype.hasOwnProperty.call(queries, name)) return { data: queries[name] };
    if (name === "connections.list") return { data: h.loadFixture("connections") };
    return h.apiError(404, "command_not_found", "no query " + name);
  };
}

/**
 * 起「更多」页：主壳 + 首屏脚本，地址缺省 /more/files。
 * opts：url、forms（表单 JSON，缺省夹具 forms.zh）、queries（缺省夹具 queries）、routes（覆盖）、me。
 */
async function boot(opts = {}) {
  const forms = opts.forms || h.loadFixture("forms.zh");
  const queries = opts.queries || h.loadFixture("queries");
  const records = queries["governance.records"] ? queries["governance.records"].records : [];
  const routes = {
    ...HOME_ROUTES,
    "GET /v2/me": () => ({ ...ME, ...(opts.me || {}) }),
    "GET /v2/forms": () => forms,
    "GET /v2/queries/:name": queryRoute(queries),
    "GET /v2/records": { records, next_after: null },
    "POST /v2/commands/:name": OK_UNDO,
    "POST /v2/undo/:id": { ok: true, data: {}, undo: null, decision_id: null, reason: null },
    ...(opts.routes || {}),
  };
  const env = h.createEnv({ url: opts.url || "/more/files", routes });
  envs.push(env);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  await h.startShell(env);
  await env.flush();
  const XV1 = env.window.XV1;
  const page = () => env.document.getElementById("xv1-page");
  return {
    env, XV1, t: XV1.i18n.t, forms,
    page,
    $: sel => page().querySelector(sel),
    $$: sel => page().querySelectorAll(sel),
    card: name => page().querySelector('[data-command="' + name + '"]'),
    go: async section => { await XV1.shell.current.navigate("/more/" + section); await env.flush(); },
  };
}

/** 卡片里某个字段的控件。 */
function control(card, name) {
  return card.querySelector('[data-field="' + name + '"] [name="' + name + '"]');
}

/** 填一个控件的值并派发 input / change。 */
function fill(card, name, value) {
  const el = control(card, name);
  assert.ok(el, "control " + name);
  if (el.type === "checkbox") el.checked = Boolean(value);
  else if (el.multiple) for (const o of el.options) o.selected = value.includes(o.value);
  else if (el.type === "file") el.files = h.fileList(value);
  else el.value = value;
  el.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  el.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  return el;
}

/** 提交一张卡片并等请求回来。 */
async function submit(env, card) {
  card.querySelector("form").requestSubmit();
  await env.flush();
}

/** 卡片的结果说明文字。 */
function status(card) {
  return card.querySelector('[data-role="status"]').textContent;
}

test("ten sections in order with localized titles; each section holds exactly the fixture's forms with the right controls", async () => {
  const more = await boot();
  const forms = more.forms.forms;
  assert.equal(more.env.callsTo("GET /v2/forms").length, 1);
  assert.equal(more.env.callsTo("GET /v2/forms")[0].query.locale, "zh");
  const tabs = more.$$('[data-role="sections"] a[data-section]');
  assert.deepEqual(tabs.map(a => a.getAttribute("data-section")), TEN);
  assert.deepEqual(tabs.map(a => a.textContent), TEN.map(s => more.t("more_section_" + s)));
  assert.deepEqual(tabs.map(a => a.getAttribute("href")), TEN.map(s => "/more/" + s));
  for (const section of TEN) {
    await more.go(section);
    const shown = more.$$("[data-command]").map(n => n.getAttribute("data-command"));
    assert.deepEqual(shown, forms.filter(f => f.section === section).map(f => f.command), section);
    assert.equal(more.$('[data-role="sections"] [aria-current="page"]').getAttribute("data-section"), section);
    for (const form of forms.filter(f => f.section === section)) {
      const card = more.card(form.command);
      assert.equal(card.querySelector("h3").textContent, form.title);
      for (const field of form.fields) {
        const el = control(card, field.name);
        assert.ok(el, form.command + "." + field.name);
        assert.equal(el.getAttribute("data-kind"), field.kind);
        const label = card.querySelector('[data-field="' + field.name + '"] label');
        assert.equal(label.textContent, field.label);
        if (field.kind === "bool") {
          if (field.required) assert.equal(el.type, "checkbox");
          else assert.deepEqual(Array.from(el.options, o => o.value), ["", "true", "false"]);
          continue;
        }
        const [tag, type] = CONTROL[field.kind];
        assert.equal(el.localName, tag, field.kind);
        if (type) assert.equal(el.type, type, field.kind);
        if (field.kind === "multiselect") assert.equal(el.multiple, true);
        if (field.kind === "ref") assert.equal(el.getAttribute("data-ref"), field.ref);
        if (field.kind === "select" || field.kind === "multiselect") {
          const values = Array.from(el.options, o => o.value).filter(v => v !== "");
          assert.deepEqual(values, field.options);
        }
      }
    }
  }
  more.env.assertNoUnmatched();
});

test("forms follow the owner's language; /more alone opens the files section", async () => {
  const forms = h.loadFixture("forms.en");
  const more = await boot({ url: "/more", me: { locale: "en" }, forms });
  assert.equal(more.env.callsTo("GET /v2/forms")[0].query.locale, "en");
  assert.equal(more.$('[data-role="sections"] [aria-current="page"]').getAttribute("data-section"), "files");
  assert.equal(more.$("h2").textContent, more.t("more_section_files"));
  assert.equal(more.t("more_section_files"), more.XV1.locales.en.more_section_files);
});

test("a new command in the server's forms shows up in its section with no code change; unknown sections still appear", async () => {
  const forms = h.loadFixture("forms.zh");
  forms.forms.push({
    command: "zz_new.snooze_everything", title: "Snooze everything", section: "todos", list_query: null,
    fields: [{ name: "minutes", kind: "number", label: "Minutes", required: true, options: [], ref: null }],
  });
  forms.forms.push({
    command: "zz_garden.water", title: "Water the garden", section: "garden", list_query: null,
    fields: [],
  });
  const more = await boot({ url: "/more/todos", forms });
  assert.ok(more.card("zz_new.snooze_everything"));
  assert.equal(control(more.card("zz_new.snooze_everything"), "minutes").type, "number");
  const tabs = more.$$('[data-role="sections"] a[data-section]').map(a => a.getAttribute("data-section"));
  assert.deepEqual(tabs, [...TEN, "garden"]);
  await more.go("garden");
  assert.ok(more.card("zz_garden.water"));
  assert.equal(more.$("h2").textContent, "garden");
  // 没有字段的命令也能提交（只按一下）
  await submit(more.env, more.card("zz_garden.water"));
  assert.equal(more.env.callsTo("POST /v2/commands/:name")[0].path, "/v2/commands/zz_garden.water");
});

test("lists: one query per list_query, first array field rendered generically as text only; secret keys never shown", async () => {
  const queries = h.loadFixture("queries");
  const evil = "<img src=x onerror=alert(1)>";
  queries["agenda.todos"].todos.push({ id: "todo-x", title: evil, nested: { a: [1, 2] }, done: null });
  const more = await boot({ url: "/more/todos", queries });
  const calls = more.env.callsTo("GET /v2/queries/:name");
  assert.deepEqual(calls.map(c => c.path), ["/v2/queries/agenda.todos"]);
  const list = more.$('[data-list="agenda.todos"]');
  const items = list.querySelectorAll("[data-item]");
  assert.equal(items.length, queries["agenda.todos"].todos.length);
  assert.equal(list.querySelectorAll("img").length, 0);
  assert.ok(h.allText(list).includes(evil));
  assert.ok(h.allText(list).includes('{"a":[1,2]}'));
  // 键名是本栏表单里同名字段的文案
  const titleLabel = more.forms.forms.find(f => f.command === "agenda.create_todo").fields.find(f => f.name === "title").label;
  assert.ok(h.allText(items[0]).includes(titleLabel));

  // 连接栏：列表项里出现与 secret 字段同名的键，值不显示
  const q2 = h.loadFixture("queries");
  const more2 = await boot({
    url: "/more/connections", queries: q2,
    routes: { "GET /v2/queries/:name": () => ({ data: { search: { mode: "key" }, connections: [{ id: "c-1", api_key: "sk-leak-9999" }] } }) },
  });
  const text = h.allStrings(more2.page());
  assert.ok(!text.includes("sk-leak-9999"));
  assert.ok(h.allText(more2.$('[data-list="connections.list"]')).includes(more2.t("more_hidden")));
});

test("a list query that fails says so without breaking the section's forms", async () => {
  const more = await boot({ url: "/more/todos", routes: { "GET /v2/queries/:name": h.apiError(400, "invalid_request", "bad") } });
  assert.ok(h.allText(more.$('[data-list="agenda.todos"]')).includes(more.t("more_list_failed")));
  assert.ok(more.card("agenda.create_todo"));
});

test("submit JSON with Idempotency-Key; result offers 撤回 which posts /v2/undo/{id} and refreshes the list", async () => {
  const more = await boot({ url: "/more/todos" });
  const card = more.card("agenda.create_todo");
  fill(card, "title", "  Buy milk ");
  fill(card, "due", "2026-12-03");
  fill(card, "priority", "high");
  await submit(more.env, card);
  const posts = more.env.callsTo("POST /v2/commands/:name");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/v2/commands/agenda.create_todo");
  assert.deepEqual(h.plain(posts[0].body), { title: "  Buy milk ", due: "2026-12-03", priority: "high" });
  assert.ok(posts[0].headers["idempotency-key"]);
  assert.equal(posts[0].headers["x-requested-by"], "xuanpu");
  assert.ok(posts[0].headers["content-type"].includes("application/json"));
  assert.equal(status(card), more.t("more_done"));
  // 办成后表单清空、列表重取
  assert.equal(control(card, "title").value, "");
  assert.equal(more.env.callsTo("GET /v2/queries/:name").length, 2);
  const undo = card.querySelector('[data-role="undo"]');
  assert.equal(undo.textContent, more.t("more_undo"));
  undo.click();
  await more.env.flush();
  const undos = more.env.callsTo("POST /v2/undo/:id");
  assert.equal(undos.length, 1);
  assert.equal(undos[0].path, "/v2/undo/undo-77");
  assert.equal(undos[0].headers["x-requested-by"], "xuanpu");
  assert.equal(status(card), more.t("more_undone"));
  assert.equal(card.querySelector('[data-role="undo"]'), null);
  assert.equal(more.env.callsTo("GET /v2/queries/:name").length, 3);
});

test("numbers, datetimes, multiselect and booleans are sent as typed JSON; optional empties are left out", async () => {
  const more = await boot({ url: "/more/calendar" });
  const card = more.card("agenda.create_event");
  fill(card, "title", "Trip");
  fill(card, "start", "2026-12-09T14:00");
  fill(card, "duration_minutes", "120");
  await submit(more.env, card);
  let body = h.plain(more.env.callsTo("POST /v2/commands/:name").at(-1).body);
  assert.deepEqual(body, { title: "Trip", start: new Date("2026-12-09T14:00").toISOString(), duration_minutes: 120 });

  await more.go("matters");
  const matter = more.card("matters.create_matter");
  fill(matter, "title", "House");
  fill(matter, "tags", ["family", "money"]);
  await submit(more.env, matter);
  body = h.plain(more.env.callsTo("POST /v2/commands/:name").at(-1).body);
  assert.deepEqual(body, { title: "House", tags: ["family", "money"] });

  await more.go("settings");
  const settings = more.card("notify.update_settings");
  fill(settings, "email_enabled", "false");
  fill(settings, "daily_limit", "3");
  await submit(more.env, settings);
  body = h.plain(more.env.callsTo("POST /v2/commands/:name").at(-1).body);
  assert.deepEqual(body, { daily_limit: 3, email_enabled: false });
  const reset = more.card("steward.reset_soul");
  fill(reset, "confirm", true);
  await submit(more.env, reset);
  assert.deepEqual(h.plain(more.env.callsTo("POST /v2/commands/:name").at(-1).body), { confirm: true });
});

test("required fields and bad numbers block the submit with a message per field", async () => {
  const more = await boot({ url: "/more/calendar" });
  const card = more.card("agenda.create_event");
  fill(card, "duration_minutes", "abc");
  await submit(more.env, card);
  assert.equal(more.env.callsTo("POST /v2/commands/:name").length, 0);
  const err = name => card.querySelector('[data-field="' + name + '"] [data-role="field-error"]').textContent;
  assert.equal(err("title"), more.t("more_required", { label: card.querySelector('[data-field="title"] label').textContent }));
  assert.ok(err("start").length > 0);
  assert.ok(err("duration_minutes").length > 0);
  assert.equal(err("location"), "");
});

test("a form with a file field goes multipart: one file per file field, other fields as text, multiselect repeated", async () => {
  const forms = h.loadFixture("forms.zh");
  forms.forms.push({
    command: "zz_files.attach", title: "Attach", section: "files", list_query: null,
    fields: [
      { name: "doc", kind: "file", label: "Doc", required: true, options: [], ref: null },
      { name: "tags", kind: "multiselect", label: "Tags", required: false, options: ["a", "b", "c"], ref: null },
      { name: "pinned", kind: "bool", label: "Pinned", required: true, options: [], ref: null },
      { name: "empty", kind: "text", label: "Empty", required: false, options: [], ref: null },
    ],
  });
  const more = await boot({ url: "/more/files", forms });
  const upload = more.card("files.upload");
  fill(upload, "file", [new File(["hello"], "a.txt", { type: "text/plain" })]);
  fill(upload, "note", "for the record");
  await submit(more.env, upload);
  let req = more.env.callsTo("POST /v2/commands/:name").at(-1);
  assert.equal(req.path, "/v2/commands/files.upload");
  assert.equal(typeof req.body.getAll, "function", "FormData body");
  assert.ok(!String(req.headers["content-type"] || "").includes("json"));
  assert.ok(req.headers["idempotency-key"]);
  assert.equal(req.body.getAll("file").length, 1);
  assert.equal(req.body.get("file").name, "a.txt");
  assert.equal(req.body.get("note"), "for the record");

  const attach = more.card("zz_files.attach");
  fill(attach, "doc", [new File(["x"], "b.pdf")]);
  fill(attach, "tags", ["a", "c"]);
  await submit(more.env, attach);
  req = more.env.callsTo("POST /v2/commands/:name").at(-1);
  assert.deepEqual([...req.body.getAll("tags")], ["a", "c"]);
  assert.equal(req.body.get("pinned"), "false");
  assert.equal(req.body.has("empty"), false);
  // 必填的文件没选：不发
  await submit(more.env, upload);
  assert.equal(more.env.callsTo("POST /v2/commands/:name").length, 2);
});

test("secret: sent once, then the password box is empty and the text is nowhere in the DOM", async () => {
  const secret = "sk-very-secret-42";
  const more = await boot({ url: "/more/connections", routes: { "POST /v2/commands/:name": { ok: false, data: {}, undo: null, decision_id: null, reason: "nope" } } });
  const card = more.card("connections.set_search");
  fill(card, "enabled", true);
  fill(card, "provider", control(card, "provider").options[1].value);
  const box = fill(card, "api_key", secret);
  assert.equal(box.type, "password");
  await submit(more.env, card);
  assert.equal(h.plain(more.env.callsTo("POST /v2/commands/:name")[0].body).api_key, secret);
  assert.equal(box.value, "");
  assert.ok(!h.allStrings(more.env.document).includes(secret));
});

test("ok=false shows the server's reason as text; decision_id says it stopped at the gate and must be resubmitted", async () => {
  const reason = "<b>not today</b>";
  const more = await boot({ url: "/more/people", routes: {
    "POST /v2/commands/:name": req => (req.params.name.includes("outward")
      ? { ok: false, data: {}, undo: null, decision_id: "dec-9", reason: "waiting" }
      : { ok: false, data: {}, undo: null, decision_id: null, reason }),
  } });
  const add = more.card("people.add_contact");
  fill(add, "name", "Wang");
  await submit(more.env, add);
  assert.ok(status(add).includes(reason));
  assert.equal(add.querySelectorAll("b").length, 0);
  assert.equal(add.querySelector('[data-role="undo"]'), null);
  assert.equal(control(add, "name").value, "Wang", "kept for another try");

  const out = more.card("people.send_outward_email");
  fill(out, "to", "ct-1");
  fill(out, "subject", "Hi");
  fill(out, "body", "Hello");
  assert.equal(control(out, "to").getAttribute("data-ref"), "contacts");
  await submit(more.env, out);
  assert.equal(status(out), more.t("more_waiting_decision"));
});

test("Idempotency-Key: a retry after a network failure reuses the key; the next submission gets a new one", async () => {
  let fail = true;
  const more = await boot({ url: "/more/todos", routes: {
    "POST /v2/commands/:name": () => { if (fail) { fail = false; throw new TypeError("network down"); } return OK_UNDO; },
  } });
  const card = more.card("agenda.create_todo");
  fill(card, "title", "Pay rent");
  await submit(more.env, card);
  assert.equal(status(card), more.t("more_network_failed"));
  assert.equal(control(card, "title").value, "Pay rent");
  await submit(more.env, card);
  fill(card, "title", "Another");
  await submit(more.env, card);
  const keys = more.env.callsTo("POST /v2/commands/:name").map(c => c.headers["idempotency-key"]);
  assert.equal(keys.length, 3);
  assert.equal(keys[0], keys[1]);
  assert.notEqual(keys[1], keys[2]);
  assert.ok(keys.every(Boolean));
});

test("undo that is gone or expired explains why", async () => {
  for (const [statusCode, code, key] of [[404, "undo_not_found", "more_undo_not_found"], [409, "undo_expired", "more_undo_expired"]]) {
    const more = await boot({ url: "/more/todos", routes: { "POST /v2/undo/:id": h.apiError(statusCode, code, code) } });
    const card = more.card("agenda.create_todo");
    fill(card, "title", "x");
    await submit(more.env, card);
    card.querySelector('[data-role="undo"]').click();
    await more.env.flush();
    assert.equal(status(card), more.t(key));
  }
});

test("grants: with no forms it says there are no standing grants yet", async () => {
  const more = await boot({ url: "/more/grants" });
  assert.equal(more.$$("[data-command]").length, 0);
  assert.ok(h.allText(more.page()).includes(more.t("more_grants_empty")));
});

test("records: pages through /v2/records with next_after; a record with undo_id can be undone", async () => {
  const rows = Array.from({ length: 5 }, (_, i) => ({
    id: "rec-" + (100 - i), at: "2026-12-01T0" + i + ":00:00Z", actor: { kind: "owner", id: "owner-1" },
    action: "x.y", summary: "<i>record " + i + "</i>", undo_id: i === 0 ? "u-1" : null,
  }));
  const more = await boot({ url: "/more/records", routes: {
    "GET /v2/records": req => {
      const start = req.query.after ? rows.findIndex(r => r.id === req.query.after) + 1 : 0;
      const page = rows.slice(start, start + 2);
      return { records: page, next_after: start + 2 < rows.length ? page[page.length - 1].id : null };
    },
  } });
  const box = () => more.$('[data-role="records"]');
  const ids = () => box().querySelectorAll("[data-record]").map(n => n.getAttribute("data-record"));
  const first = more.env.callsTo("GET /v2/records")[0];
  assert.equal(first.query.after, undefined);
  assert.ok(first.query.limit);
  assert.deepEqual(ids(), ["rec-100", "rec-99"]);
  assert.equal(box().querySelectorAll("i").length, 0);
  assert.ok(h.allText(box()).includes("<i>record 0</i>"));
  const older = () => box().querySelector('[data-role="older"]');
  older().click();
  await more.env.flush();
  assert.equal(more.env.callsTo("GET /v2/records")[1].query.after, "rec-99");
  older().click();
  await more.env.flush();
  assert.deepEqual(ids(), rows.map(r => r.id));
  assert.equal(older().hidden, true);
  box().querySelector('[data-record="rec-100"] [data-role="undo"]').click();
  await more.env.flush();
  assert.equal(more.env.callsTo("POST /v2/undo/:id")[0].path, "/v2/undo/u-1");
  // 留痕栏的表单照常在
  assert.ok(more.card("governance.undo"));
});

test("forms that fail to load say so", async () => {
  const more = await boot({ url: "/more/todos", routes: { "GET /v2/forms": h.apiError(500, "internal", "boom") } });
  assert.ok(h.allText(more.page()).includes(more.t("more_forms_failed")));
});

test("static: the page scripts contain no concrete command or query name", () => {
  const names = new Set();
  for (const name of ["forms.zh", "forms.en"]) {
    for (const f of h.loadFixture(name).forms) { names.add(f.command); if (f.list_query) names.add(f.list_query); }
  }
  for (const q of Object.keys(h.loadFixture("queries"))) names.add(q);
  for (const file of ["v1/more.js", "v1/forms.js"]) {
    const source = fs.readFileSync(path.join(h.STATIC_DIR, file), "utf8");
    for (const name of names) assert.ok(!source.includes(name), file + " mentions " + name);
  }
});

test("forms.js exports the eleven field kinds of the schema", async () => {
  const more = await boot({ url: "/more/files" });
  assert.deepEqual(h.plain(more.XV1.forms.KINDS).sort(), Object.keys(CONTROL).concat("bool").sort());
});

// 真服务端的表单（test_more.py 由组合根导出后把路径传进来）
const REAL = process.argv[2];
if (REAL) {
  test("the real server's forms: every form renders in its section with one control per field", async () => {
    const forms = JSON.parse(fs.readFileSync(REAL, "utf8"));
    const more = await boot({ url: "/more/files", forms, routes: {
      "GET /v2/queries/:name": { data: { items: [] } },
      // 第二版开着时真表单里有「人与关系」的两条查询，按需视图 more/people.js 会取这两条（N8）
      "GET /v2/memory/semantic": () => h.apiError(404, "not_found"),
      "GET /v2/memory/contradictions": { contradictions: [] },
    } });
    const kinds = new Set(more.XV1.forms.KINDS);
    const sections = [...new Set(forms.forms.map(f => f.section))];
    for (const section of sections) {
      await more.go(section);
      const want = forms.forms.filter(f => f.section === section);
      assert.deepEqual(more.$$("[data-command]").map(n => n.getAttribute("data-command")), want.map(f => f.command), section);
      for (const form of want) {
        const card = more.card(form.command);
        for (const field of form.fields) {
          assert.ok(kinds.has(field.kind), field.kind);
          assert.ok(control(card, field.name), form.command + "." + field.name);
        }
      }
    }
    for (const file of ["v1/more.js", "v1/forms.js"]) {
      const source = fs.readFileSync(path.join(h.STATIC_DIR, file), "utf8");
      for (const f of forms.forms) assert.ok(!source.includes(f.command), file + " mentions " + f.command);
    }
    more.env.assertNoUnmatched();
  });
}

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
  await new Promise(r => setImmediate(r));
  if (unhandled.length) { console.error("unhandled rejections", unhandled); process.exit(1); }
  console.log("more behavior passed");
})();
