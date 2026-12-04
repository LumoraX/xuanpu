// 查证卡与会诊卡（N8 T4，稿第 5.6 节）的真脚本行为：待核实徽标、两处一致、出处只认 http/https 与外链属性、
// 外来文字只当文字、看详情后记成已证实（卡内二次确认）与撤回、「盯着」与不用盯了、事件流重取；
// 会诊的匠人名、状态行、分歧编号与「我来定」预填（不发）、一致的地方折叠、打开比对报告与各自的成果；面板复用；英文（验收 14、15）。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const EVIL = "<img src=x onerror=alert(1)><script>alert(2)</script>";
const CJK = /[　-鿿＀-￯]/;

/** 起第二版首页并登记。 */
async function boot(opts) {
  const home = await m.bootV2(opts);
  envs.push(home.env);
  await home.env.flush();
  return home;
}
/** 一条消息里的某种卡。 */
const cardIn = (home, id, kind) => home.$('#xv1-conversation [data-id="' + id + '"] [data-card="' + kind + '"]');
/** 卡里按 data-action 找按钮（全部）。 */
const btns = (box, action) => [...box.querySelectorAll('[data-action="' + action + '"]')];
const btn = (box, action) => btns(box, action)[0] || null;
/** 某一行（data-role）的文字，没有时 null。 */
const line = (box, role) => { const n = box.querySelector('[data-role="' + role + '"]'); return n ? n.textContent : null; };
const errors = home => home.env.logsAt("error").length;
const calls = (env, path) => env.calls.filter(c => c.path === path);
/** 成果路由：比对报告是 html（只给下载），其余是 markdown。 */
const artifactRoute = req => ({ id: req.params.id, name: req.params.id + ".md", file_id: "f_" + req.params.id, version: 1, content_type: req.params.id === "art_cmp" ? "text/html" : "text/markdown" });

test("acceptance 14: badges per finding, two sources agree, no 'verified' wording, safe links", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-i1", [m.card("inquiry_resolved")])] });
  const { env } = home;
  const box = cardIn(home, "m-i1", "inquiry");
  assert.equal(box.getAttribute("role"), "group");
  assert.equal(line(box, "question"), "王海峰是做什么的？");
  assert.equal(line(box, "inquiry-state"), "查到 2 条，都还待核实。");
  assert.equal(line(box, "searches"), "查了 2/3 次");
  const badges = [...box.querySelectorAll('[data-role="badge"]')];
  assert.equal(badges.length, m.fixture("inquiries").inquiries[0].findings.length);
  assert.ok(badges.every(b => b.textContent === "待核实"));
  assert.equal(line(box, "agreeing"), "两处说法一致（仍待核实）");
  assert.ok(!h.allText(env.document).includes("已证实"), "no 'verified' wording before details");
  const links = [...box.querySelectorAll("a")];
  assert.deepEqual(links.map(a => a.getAttribute("href")), ["https://example.com/team", "https://news.example.cn/a"]);
  for (const a of links) {
    assert.deepEqual(a.getAttribute("rel").split(" ").sort(), ["nofollow", "noopener", "noreferrer"]);
    assert.equal(a.getAttribute("referrerpolicy"), "no-referrer");
    assert.equal(a.getAttribute("target"), "_blank");
    assert.ok(a.textContent.includes("外部链接，新窗口打开"));
  }
  assert.ok(links[0].textContent.startsWith("某某资本官网（example.com）"));
  assert.ok(line(box, "sources").includes("旧闻"), "the javascript: source is text");
  assert.equal(box.querySelectorAll('a[href^="javascript"]').length, 0);
  assert.equal(calls(env, "/v2/inquiries/inq_1").length, 1);
  assert.equal(errors(home), 0);
});

test("acceptance 14: details, then 'mark as verified' only after the in-card confirm sends exactly one PATCH", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-i1", [m.card("inquiry_resolved")])] });
  const { env } = home;
  const box = cardIn(home, "m-i1", "inquiry");
  const details = btn(box, "details");
  assert.equal(details.getAttribute("aria-expanded"), "false");
  details.click();
  await env.flush();
  assert.equal(btn(box, "details").getAttribute("aria-expanded"), "true");
  assert.equal(btns(box, "verify").length, 1, "only the finding with an assertion_id");
  assert.equal(btns(box, "retract").length, 1);
  assert.equal(btn(box, "verify").textContent, "对，记成已证实");
  assert.equal(box.querySelectorAll('[data-role="detail-sources"] a').length, 2);
  btn(box, "verify").click();
  await env.flush();
  assert.equal(env.callsTo("PATCH /v2/memory/:id").length, 0, "the first click only asks");
  assert.equal(line(box, "confirm-text"), "记成已证实后，管家会把它当事实用。");
  assert.equal(env.document.activeElement, btn(box, "confirm"));
  btn(box, "confirm").click();
  await env.flush();
  const patches = env.callsTo("PATCH /v2/memory/:id");
  assert.equal(patches.length, 1);
  assert.equal(patches[0].path, "/v2/memory/a1");
  assert.deepEqual(h.plain(patches[0].body), { state: "verified" });
  assert.equal(box.querySelector('[role="status"]').textContent, "记下了，之后当事实用。");
  assert.equal(btns(box, "verify").length, 0, "done findings lose their buttons");
  assert.equal(errors(home), 0);
});

/** 焦点在不在卡里某个还在页面上的按钮（data-action）上。 */
const focusedOn = (env, box, action) => { const a = env.document.activeElement; return Boolean(a && a.isConnected && box.contains(a) && a.getAttribute("data-action") === action); };

test("keyboard focus survives redraws: 'details' keeps focus when clicked and after a refetch", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-i1", [m.card("inquiry_resolved")])] });
  const { env, lines } = home;
  const box = cardIn(home, "m-i1", "inquiry");
  btn(box, "details").focus();
  btn(box, "details").click();
  await env.flush();
  assert.ok(focusedOn(env, box, "details"), "after expanding");
  lines.emit("steward.InquiryProgressed", { inquiry_id: m.card("inquiry_resolved").inquiry_id });
  await env.flush();
  assert.ok(focusedOn(env, box, "details"), "after a refetch");
});

test("retract patches {state: retracted}; the confirm can be cancelled with focus back", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-i1", [m.card("inquiry_resolved")])] });
  const { env } = home;
  const box = cardIn(home, "m-i1", "inquiry");
  btn(box, "details").click();
  btn(box, "verify").click();
  btn(box, "confirm-cancel").click();
  assert.equal(line(box, "confirm-text"), null);
  assert.equal(env.document.activeElement, btn(box, "verify"));
  btn(box, "retract").click();
  await env.flush();
  const patches = env.callsTo("PATCH /v2/memory/:id");
  assert.equal(patches.length, 1);
  assert.deepEqual(h.plain(patches[0].body), { state: "retracted" });
  assert.equal(box.querySelector('[role="status"]').textContent, "撤回了，这条不再算数。");
});

test("acceptance 14: markup in findings and titles stays text; non-http sources in the snapshot are text", async () => {
  const lines = m.createLines();
  const view = lines.state.inquiries.get("inq_1");
  const routes = {
    "GET /v2/inquiries/:id": () => ({ ...view, findings: [{ ...view.findings[0], text: EVIL, sources: [{ title: EVIL, url: "data:text/html,x", fetched_at: view.opened_at }] }] }),
  };
  const snap = { ...m.card("inquiry_resolved"), findings: [EVIL], sources: [[EVIL, "javascript:alert(1)"], ["ftp", "ftp://example.com/x"], ["ok", "http://example.org/p"]] };
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-e", [snap])], routes });
  const box = cardIn(home, "m-e", "inquiry");
  btn(box, "details").click();
  await home.env.flush();
  assert.equal(box.querySelectorAll("img, script").length, 0);
  assert.equal(home.env.document.querySelectorAll("img").length, 0);
  assert.ok(box.textContent.includes(EVIL));
  assert.equal(box.querySelectorAll("a").length, 0, "data: is not a link");
  assert.equal(errors(home), 0);
  // 取不到现时视图时照快照画：只有 http 那条是链接
  const home2 = await boot({ locale: "zh", seed: [m.cardMessage("m-e", [snap])], routes: { "GET /v2/inquiries/:id": () => h.apiError(503, "unavailable") } });
  const box2 = cardIn(home2, "m-e", "inquiry");
  assert.equal(box2.querySelectorAll('[data-role="badge"]').length, 1);
  assert.deepEqual([...box2.querySelectorAll("a")].map(a => a.getAttribute("href")), ["http://example.org/p"]);
  assert.ok(line(box2, "sources").includes(EVIL));
  assert.equal(line(box2, "inquiry-state"), "现在取不到最新的状态。");
  assert.ok(btn(box2, "details").disabled);
  assert.ok(btn(box2, "retry"));
});

test("a watching inquiry says until when and the next check; 'stop watching' confirms, then sends inquiry.cancel once", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-i2", [m.card("inquiry_open")])] });
  const { env, lines, XV1 } = home;
  const box = cardIn(home, "m-i2", "inquiry");
  assert.equal(line(box, "inquiry-state"), "正在查…");
  const next = XV1.i18n.formatDateTime("2026-12-09T01:00:00Z", "Asia/Shanghai", "zh");
  assert.equal(line(box, "watch"), "盯到 12月31日，下次查在 " + next);
  assert.equal(box.querySelectorAll('[data-role="badge"]').length, 0);
  assert.equal(btn(box, "details"), null, "nothing to detail yet");
  btn(box, "unwatch").click();
  assert.equal(lines.commands.length, 0);
  assert.equal(line(box, "confirm-text"), "不盯了之后，这件不会再去查。");
  btn(box, "confirm").click();
  await env.flush();
  const sent = lines.commands.filter(c => c.name === "inquiry.cancel");
  assert.equal(sent.length, 1);
  assert.deepEqual(h.plain(sent[0].body), { inquiry_id: "inq_2" });
  assert.ok(sent[0].headers["idempotency-key"]);
  assert.equal(line(box, "inquiry-state"), "已取消。");
  assert.equal(btn(box, "unwatch"), null);
  assert.equal(line(box, "watch"), null);
  assert.equal(errors(home), 0);
});

test("steward.InquiryResolved{inquiry_id} refetches that inquiry exactly once; other ids do nothing", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-i2", [m.card("inquiry_open")])] });
  const { env, lines } = home;
  assert.equal(calls(env, "/v2/inquiries/inq_2").length, 1);
  const inq = lines.state.inquiries.get("inq_2");
  inq.state = "resolved";
  inq.findings = [{ text: "周日照常营业。", provenance: "pending", assertion_id: null, sources: [] }];
  lines.emit("steward.InquiryResolved", { inquiry_id: "inq_2" });
  lines.emit("steward.InquiryProgressed", { inquiry_id: "inq_9" });
  await env.flush();
  await env.tick(100);
  assert.equal(calls(env, "/v2/inquiries/inq_2").length, 2);
  const box = cardIn(home, "m-i2", "inquiry");
  assert.equal(line(box, "inquiry-state"), "查到 1 条，还待核实。");
  assert.equal(box.querySelectorAll('[data-role="badge"]').length, 1);
});

test("acceptance 15: running says 3 artisans; ConsultConcluded refetches the consult exactly once", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-c2", [m.card("consult_running")]), m.cardMessage("m-c1", [m.card("consult_concluded")])] });
  const { env, lines } = home;
  const run = cardIn(home, "m-c2", "consult");
  assert.equal(run.getAttribute("role"), "group");
  assert.equal(line(run, "consult-state"), "3 位匠人在各自给结论。");
  assert.equal(line(run, "artisans"), "调研匠人、报告匠人、文书匠人");
  const before = calls(env, "/v2/workshop/consults/cns_1").length;
  assert.equal(before, 1);
  lines.emit("workshop.ConsultConcluded", { consult_id: "cns_1" });
  await env.flush();
  await env.tick(100);
  assert.equal(calls(env, "/v2/workshop/consults/cns_1").length, 2);
  assert.equal(calls(env, "/v2/workshop/consults/cns_2").length, 1);
  lines.state.consults.get("cns_2").state = "failed";
  lines.emit("workshop.ConsultStarted", { consult_id: "cns_2" });
  await env.flush();
  assert.equal(line(run, "consult-state"), "会诊没做成。");
  assert.equal(errors(home), 0);
});

test("acceptance 15: two numbered disagreements; 'I'll decide' prefills the composer and sends nothing; agreements fold", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-c1", [m.card("consult_concluded")])] });
  const { env } = home;
  const box = cardIn(home, "m-c1", "consult");
  assert.equal(line(box, "consult-state"), "有了结论。");
  assert.equal(line(box, "artisans"), "调研匠人、报告匠人、表格与图表匠人");
  assert.equal(line(box, "conclusion"), m.card("consult_concluded").conclusion);
  const items = [...box.querySelectorAll('ol[data-role="disagreements"] > li')];
  assert.equal(items.length, 2);
  assert.equal(line(box, "disagreements-title"), "分歧（要你来定）");
  const posts = env.callsTo("POST /v2/conversation/messages").length;
  btns(box, "decide")[0].click();
  await env.flush();
  const input = env.document.querySelector(".xv1-composer-input");
  assert.equal(input.value, "关于第 1 处分歧（市场规模），我的看法是：");
  assert.equal(env.document.activeElement, input);
  assert.equal(env.callsTo("POST /v2/conversation/messages").length, posts, "nothing sent");
  assert.equal(line(box, "prefill-hint"), "改好后发给管家。");
  assert.equal(btns(box, "decide")[1].getAttribute("aria-label"), "我来定第 2 处分歧");
  const fold = box.querySelector("details");
  assert.ok(fold && !fold.open);
  assert.equal(fold.querySelector("summary").textContent, "一致的地方（3）");
  assert.equal(fold.querySelectorAll("li").length, 3);
  assert.equal(errors(home), 0);
});

test("open the comparison report (live content: download only) and each artisan's work", async () => {
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-c1", [m.card("consult_concluded")])], routes: { "GET /v2/artifacts/:id": artifactRoute } });
  const { env } = home;
  const box = cardIn(home, "m-c1", "consult");
  btn(box, "open-report").click();
  await env.flush();
  assert.deepEqual(env.callsTo("GET /v2/artifacts/:id").map(c => c.path), ["/v2/artifacts/art_cmp"]);
  const report = box.querySelector('[data-artifact-id="art_cmp"] a');
  assert.equal(report.getAttribute("href"), "/v2/files/f_art_cmp?version=1");
  assert.ok(btn(box, "open-report").disabled);
  btn(box, "open-each").click();
  await env.flush();
  assert.deepEqual(env.callsTo("GET /v2/artifacts/:id").map(c => c.path).slice(1), ["/v2/artifacts/art_r1", "/v2/artifacts/art_r2", "/v2/artifacts/art_r3"]);
  assert.equal(box.querySelectorAll("[data-artifact-id]").length, 4);
  assert.equal(errors(home), 0);
});

test("unknown artisans show their id; markup in conclusion and disagreements stays text", async () => {
  const snap = { ...m.card("consult_concluded"), consult_id: "cns_x", artisan_ids: ["researcher", "lawyer"], conclusion: EVIL, disagreements: [EVIL] };
  const home = await boot({ locale: "zh", seed: [m.cardMessage("m-x", [snap])], routes: { "GET /v2/workshop/consults/:id": () => ({ ...snap, agreements: [EVIL], artifact_ids: [] }) } });
  const box = cardIn(home, "m-x", "consult");
  assert.equal(line(box, "artisans"), "调研匠人、lawyer");
  assert.equal(box.querySelectorAll("img, script").length, 0);
  assert.equal(line(box, "conclusion"), EVIL);
  assert.equal(btn(box, "open-report"), null, "no artifacts, no open buttons");
  assert.equal(errors(home), 0);
});

test("English: both cards carry no CJK beyond the fixture data", async () => {
  const seed = [m.cardMessage("m-i1", [m.card("inquiry_resolved")]), m.cardMessage("m-i2", [m.card("inquiry_open")]),
    m.cardMessage("m-c1", [m.card("consult_concluded")]), m.cardMessage("m-c2", [m.card("consult_running")])];
  const home = await boot({ locale: "en", seed });
  const { env } = home;
  const i1 = cardIn(home, "m-i1", "inquiry");
  btn(i1, "details").click();
  btns(cardIn(home, "m-c1", "consult"), "decide")[0].click();
  await env.flush();
  assert.equal(line(i1, "inquiry-state"), "Found 2, all still unverified.");
  assert.equal(line(i1, "agreeing"), "Two sources agree (still unverified)");
  assert.equal(line(cardIn(home, "m-c2", "consult"), "consult-state"), "3 artisans are each reaching a conclusion.");
  assert.equal(line(cardIn(home, "m-c2", "consult"), "artisans"), "Research artisan, Report artisan, Document artisan");
  assert.equal(env.document.querySelector(".xv1-composer-input").value, "On disagreement 1 (市场规模), my view is: ");
  const data = [];
  for (const v of m.fixture("inquiries").inquiries) {
    data.push(v.question, v.watch && v.watch.rule);
    for (const f of v.findings) data.push(f.text, ...f.sources.map(s => s.title));
  }
  for (const c of Object.values(m.fixture("consults"))) data.push(c.question, c.conclusion, ...c.agreements, ...c.disagreements);
  data.push("市场规模");
  for (const id of ["m-i1", "m-i2", "m-c1", "m-c2"]) {
    let text = h.allText(home.$('#xv1-conversation [data-id="' + id + '"] [data-card]'));
    for (const s of data.filter(Boolean).sort((a, b) => b.length - a.length)) text = text.split(s).join("");
    assert.ok(!CJK.test(text), id + ": " + text);
  }
  assert.equal(errors(home), 0);
});

test("XV1.v2.findings.inquiryPanel / consultPanel: views draw without requests; an event starts fetching; dispose stops it", async () => {
  const home = await boot({ locale: "zh" });
  const { env, XV1 } = home;
  const api = XV1.api.create({ fetch: env.window.fetch, location: env.location });
  const subs = new Map();
  const stream = {
    subscribe(type, fn) { if (!subs.has(type)) subs.set(type, new Set()); subs.get(type).add(fn); return () => subs.get(type).delete(fn); },
    fire(type, payload) { for (const fn of [...(subs.get(type) || [])]) fn({ type, payload }); },
  };
  const live = XV1.v2.live.create({ api, stream });
  const ctx = { api, t: XV1.i18n.t, document: env.document, formatDateTime: s => s, now: () => env.now(), live, timezone: "Asia/Shanghai" };
  const nodes = m.fixture("inquiries").inquiries.map(v => XV1.v2.findings.inquiryPanel(v, ctx));
  const consult = XV1.v2.findings.consultPanel(m.fixture("consults").cns_1, ctx);
  for (const node of [...nodes, consult]) env.document.body.append(node);
  await env.flush();
  const before = env.calls.length;
  assert.equal(nodes[0].querySelectorAll('[data-role="badge"]').length, 2);
  assert.ok(!btn(nodes[0], "details").disabled);
  assert.equal(btns(consult, "decide").length, 0, "no composer in this context: no prefill buttons");
  assert.equal(consult.querySelectorAll('ol[data-role="disagreements"] > li').length, 2);
  stream.fire("steward.InquiryProgressed", { inquiry_id: "inq_1" });
  await env.flush();
  assert.equal(env.calls.length, before + 1);
  assert.equal(env.calls[before].path, "/v2/inquiries/inq_1");
  for (const node of [...nodes, consult]) { assert.equal(typeof node.xv1Dispose, "function"); node.xv1Dispose(); }
  stream.fire("steward.InquiryResolved", { inquiry_id: "inq_2" });
  stream.fire("workshop.ConsultConcluded", { consult_id: "cns_1" });
  await env.flush();
  assert.equal(env.calls.length, before + 1, "disposed panels add nothing");
  assert.throws(() => XV1.v2.findings.inquiryPanel(null, ctx), /needs/);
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
  console.log("findings behavior passed");
})();
