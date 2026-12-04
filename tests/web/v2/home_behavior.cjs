// 首页整体验收（N8 T9）：第二版关着时首页整页与合并前逐字相同、请求只多 1 次 GET /v2/decisions、控制台 0 错误（验收 3）；
// 顶栏链接与路由表数量不变（验收 2 的页面部分，计数的静态部分在 test_static_v2.py）；四种新卡的无障碍（验收 22）；
// 英文下拟稿卡与授权卡除夹具数据外没有中日韩字符（验收 21，查证与会诊卡见 findings_behavior.cjs）。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");
const hm = require("./home_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const CJK = /[　-鿿豈-﫿＀-￯]/;
const NEW_KINDS = ["draft", "grant", "inquiry", "consult"];

/** 控制台错误条数。 */
const errors = home => home.env.logsAt("error").length;
/** 顶栏导航链接的 href，按顺序。 */
const navLinks = home => home.$$("#xv1-topbar nav a").map(a => a.getAttribute("href"));

/** 一条消息里的四种新卡各一张，外加拟稿与判定合成的一张。 */
function seedFour() {
  return [
    m.cardMessage("m-d", [m.card("draft_mail"), m.card("decision_do")]),
    m.cardMessage("m-d2", [m.card("draft_invite_reply")]),
    m.cardMessage("m-g1", [m.card("grant_proposed")]),
    m.cardMessage("m-g2", [m.card("grant_active")]),
    m.cardMessage("m-i", [m.card("inquiry_resolved")]),
    m.cardMessage("m-c", [m.card("consult_concluded")]),
  ];
}

/** 一份 JSON 里的全部字符串（夹具数据，比对时从页面文字里去掉）。 */
function stringsOf(value, out = []) {
  if (typeof value === "string") out.push(value);
  else if (Array.isArray(value)) for (const v of value) stringsOf(v, out);
  else if (value && typeof value === "object") for (const v of Object.values(value)) stringsOf(v, out);
  return out;
}

test("acceptance 3: second version off — the home page is byte-for-byte the pre-merge one; only one extra GET /v2/decisions", async () => {
  const golden = m.fixture("v1-home-dom");
  for (const locale of ["zh", "en"]) {
    const home = await hm.bootHome({ locale });
    envs.push(home.env);
    assert.equal(hm.snapshot(home), golden.dom[locale], locale);
    const now = hm.requests(home);
    const expected = { ...golden.requests[locale] };
    expected["GET /v2/decisions"] = (expected["GET /v2/decisions"] || 0) + 1;
    assert.deepEqual(now, Object.fromEntries(Object.entries(expected).sort()), locale);
    assert.equal(errors(home), 0, locale);
    assert.equal(home.XV1.v2.waiting.stats().lines, 0);
  }
});

test("acceptance 2: the top bar keeps the same links and the shell keeps nine routes, in both modes", async () => {
  const golden = m.fixture("v1-home-dom");
  for (const mode of ["v1", "v2"]) {
    const home = await m.bootV2({ mode, seed: seedFour() });
    envs.push(home.env);
    await home.env.flush();
    assert.deepEqual(h.plain(navLinks(home)), ["/space", "/more", "/me"], mode);
    assert.ok(golden.dom.zh.includes('href="/space"') && golden.dom.zh.includes('href="/me"'));
    assert.equal(home.XV1.shell.routes.length, 9, mode);
    assert.equal(home.$$("#xv1-app > header, #xv1-app > main").length, 3, mode);
    assert.equal(errors(home), 0, mode);
  }
});

test("acceptance 22: every new card is a group labelled by its own title; every button has a non-empty name", async () => {
  for (const locale of ["zh", "en"]) {
    const home = await m.bootV2({ locale, seed: seedFour() });
    envs.push(home.env);
    await home.env.flush();
    const { env } = home;
    // 展开能展开的（看详情、改一改、用过几次），让展开后才出现的按钮也受检
    for (const action of ["details", "edit", "uses"]) {
      for (const b of home.$$('#xv1-conversation [data-card] [data-action="' + action + '"]')) b.click();
    }
    await env.flush();
    const cards = home.$$("#xv1-conversation [data-card]").filter(c => NEW_KINDS.includes(c.getAttribute("data-card")));
    assert.deepEqual([...new Set(cards.map(c => c.getAttribute("data-card")))].sort(), [...NEW_KINDS].sort(), locale);
    assert.equal(home.$$('#xv1-conversation [data-card="decision"]').length, 0, "the decision merged into its draft");
    for (const card of cards) {
      const kind = card.getAttribute("data-card");
      assert.equal(card.getAttribute("role"), "group", kind);
      const ids = (card.getAttribute("aria-labelledby") || "").split(" ").filter(Boolean);
      assert.ok(ids.length >= 1, kind + ": aria-labelledby");
      // 每个号都指向卡内的元素，合起来的可读名不空（没有主题的拟稿，主题那一段是空的）
      const labels = ids.map(id => env.document.getElementById(id));
      assert.ok(labels.every(n => n && card.contains(n)), kind + ": labels inside the card");
      assert.ok(labels.map(n => n.textContent).join(" ").trim(), kind + ": non-empty name");
      const buttons = card.querySelectorAll("button");
      for (const b of buttons) {
        const name = (b.getAttribute("aria-label") || b.textContent || "").trim();
        assert.ok(name, kind + ": button " + b.getAttribute("data-action") + " has a name");
      }
    }
    assert.ok(cards.reduce((n, c) => n + c.querySelectorAll("button").length, 0) >= 10, "buttons were checked");
    assert.equal(errors(home), 0, locale);
  }
});

test("acceptance 22: the v2 decision card and the overview's v2 waiting items name the object on approve / decline", async () => {
  const overview = m.fixture("overview-waiting");
  const long = { ...m.card("decision_nowait"), decision_id: "dec_long", summary: "长".repeat(45) };
  const home = await m.bootV2({ locale: "zh", seed: [m.cardMessage("m-dec", [m.card("decision_skip")]), m.cardMessage("m-long", [long])], routes: { "GET /v2/overview": () => overview } });
  envs.push(home.env);
  await home.env.flush();
  const label = (box, action) => box.querySelector('[data-action="' + action + '"]').getAttribute("aria-label");
  const card = home.$('#xv1-conversation [data-id="m-dec"] [data-card="decision"]');
  const summary = m.card("decision_skip").summary;
  assert.equal(label(card, "approve"), "同意：" + summary);
  assert.equal(label(card, "decline"), "不同意：" + summary);
  const longCard = home.$('#xv1-conversation [data-id="m-long"] [data-card="decision"]');
  assert.equal(label(longCard, "approve"), "同意：" + "长".repeat(40) + "…", "long summaries are cut at 40 characters");
  const item = id => home.$$('#xv1-overview [data-block="waiting"] [data-item]').find(n => n.getAttribute("data-id") === id);
  const title = id => overview.waiting.find(i => i.id === id).title;
  assert.equal(label(item("decision:dec_1"), "approve"), "发出这份拟稿：" + title("decision:dec_1"));
  assert.equal(label(item("decision:dec_1"), "decline"), "不发这份拟稿：" + title("decision:dec_1"));
  assert.equal(label(item("decision:dec_2"), "approve"), "照这样回：" + title("decision:dec_2"));
  assert.equal(label(item("decision:dec_3"), "decline"), "不同意：" + title("decision:dec_3"));
  assert.equal(errors(home), 0);
});

test("acceptance 21: in English the draft and grant cards carry no CJK beyond the fixture data", async () => {
  const home = await m.bootV2({ locale: "en", displayName: "Ming", seed: seedFour() });
  envs.push(home.env);
  await home.env.flush();
  for (const b of home.$$('#xv1-conversation [data-card] [data-action="edit"], #xv1-conversation [data-card] [data-action="uses"]')) b.click();
  await home.env.flush();
  const data = [...stringsOf(m.fixture("drafts")), ...stringsOf(m.fixture("grants")), ...stringsOf(m.fixture("cards")), ...stringsOf(m.fixture("grant-uses"))]
    .filter(s => CJK.test(s)).sort((a, b) => b.length - a.length);
  for (const id of ["m-d", "m-d2", "m-g1", "m-g2"]) {
    let text = h.allText(home.$('#xv1-conversation [data-id="' + id + '"] [data-card]'));
    // 可读名里的对象会截短成「前几个字…」：先去掉夹具字符串的这种前缀，再去掉完整的
    for (const s of data) for (let k = s.length; k >= 2; k--) text = text.split(s.slice(0, k) + "\u2026").join("");
    for (const s of data) text = text.split(s).join("");
    assert.ok(!CJK.test(text), id + ": " + text);
  }
  assert.equal(errors(home), 0);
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
  console.log("home behavior passed");
})();
