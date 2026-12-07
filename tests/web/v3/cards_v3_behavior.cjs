// 验收 4 & 8：四张第三版新卡交互、二次确认、退回上一版、无障碍（role=group/aria-labelledby/按钮可读名）与英文零 CJK。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const m = require("../v2/v2_mock.cjs");
const v3 = require("./v3_mock.cjs");

const envs = [];
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const CJK = /[　-鿿豈-﫿＀-￯]/;

function seedV3Cards() {
  return [
    m.cardMessage("m-cross", [v3.card("cross_waiting")]),
    m.cardMessage("m-invite", [v3.card("org_invite")]),
    m.cardMessage("m-asg", [v3.card("org_assignment")]),
    m.cardMessage("m-risk", [v3.card("market_risk_pending")]),
    m.cardMessage("m-skill", [v3.card("skill_proposal_pending")]),
  ];
}

test("acceptance 4: cross_compartment approve sends exactly one decision POST and settles", async () => {
  const home = await v3.bootV3({ seed: seedV3Cards() });
  envs.push(home.env);
  const card = home.$('#xv1-conversation [data-id="m-cross"] [data-card="cross_compartment"]');
  assert.ok(card.querySelector('[data-role="flow"]').textContent.includes("私人"));
  card.querySelector('[data-action="approve"]').click();
  await home.env.flush();
  const calls = home.env.callsTo("POST /v2/decisions/:id").filter(c => c.params.id === "dec_v3_cross_1");
  assert.equal(calls.length, 1);
  assert.deepEqual(h.plain(calls[0].body), { approved: true });
  assert.equal(card.getAttribute("data-state"), "approved");
  assert.equal(card.querySelector('[data-action="approve"]'), null);
});

test("acceptance 4: org_item invite accept & assignment reschedule prefills composer without sending", async () => {
  const home = await v3.bootV3({ seed: seedV3Cards() });
  envs.push(home.env);
  const inv = home.$('#xv1-conversation [data-id="m-invite"] [data-card="org_item"]');
  inv.querySelector('[data-action="accept"]').click();
  await home.env.flush();
  assert.equal(home.env.callsTo("POST /v2/federation/invites/accept").length, 1);
  assert.equal(inv.getAttribute("data-state"), "accepted");

  const asg = home.$('#xv1-conversation [data-id="m-asg"] [data-card="org_item"]');
  asg.querySelector('[data-action="reschedule"]').click();
  const input = home.$('#xv1-composer [data-role="composer-input"]');
  assert.ok(input.value.includes("星河工作室"), "reschedule prefills composer");
  assert.equal(home.env.callsTo("POST /v2/commands/:name").length, 0, "prefill does not send");
  asg.querySelector('[data-action="accept"]').click();
  await home.env.flush();
  const cmds = home.env.callsTo("POST /v2/commands/:name");
  assert.equal(cmds.length, 1);
  assert.equal(cmds[0].params.name, "compartments.respond_assignment");
  assert.equal(cmds[0].body.response, "accept");
});

test("acceptance 4: market_risk requires in-card second confirm before POST risk_accepted=true", async () => {
  const home = await v3.bootV3({ seed: seedV3Cards() });
  envs.push(home.env);
  const card = home.$('#xv1-conversation [data-id="m-risk"] [data-card="market_risk"]');
  card.querySelector('[data-action="install"]').click();
  await home.env.flush();
  assert.equal(home.env.callsTo("POST /v2/market/install").length, 0, "first click never installs");
  const confirmBtn = card.querySelector('[data-role="confirm"] [data-action="confirm"]');
  assert.ok(confirmBtn, "in-card second confirm shown");
  confirmBtn.click();
  await home.env.flush();
  const calls = home.env.callsTo("POST /v2/market/install");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.risk_accepted, true);
  assert.equal(calls[0].body.install_token, "tok_risk_01");
  assert.equal(card.getAttribute("data-state"), "installed");
});

test("acceptance 4: skill_proposal approve turns into enabled with rollback button, rollback posts /v2/plugins/{id}/rollback", async () => {
  const home = await v3.bootV3({ seed: seedV3Cards() });
  envs.push(home.env);
  const card = home.$('#xv1-conversation [data-id="m-skill"] [data-card="skill_proposal"]');
  card.querySelector('[data-action="approve"]').click();
  await home.env.flush();
  assert.equal(home.env.callsTo("POST /v2/evolution/proposals/:id/approve").length, 1);
  assert.equal(card.getAttribute("data-state"), "approved");
  assert.ok(card.querySelector('[data-role="proposal-state"]').textContent.includes("已启用"));
  const rb = card.querySelector('[data-action="rollback"]');
  assert.ok(rb, "rollback button appears after approval when previous_version exists");
  rb.click();
  await home.env.flush();
  const rbCalls = home.env.callsTo("POST /v2/plugins/:id/rollback");
  assert.equal(rbCalls.length, 1);
  assert.equal(rbCalls[0].params.id, "owner.skill.weekly_digest");
  assert.equal(card.getAttribute("data-state"), "rolled_back");
});

test("acceptance 8: all four v3 cards have role=group, aria-labelledby, named buttons, and zero UI CJK in English", async () => {
  for (const locale of ["zh", "en"]) {
    const enSeed = [
      m.cardMessage("m-1", [{ ...v3.card("cross_waiting"), summary: "Bring notes across" }]),
      m.cardMessage("m-2", [{ ...v3.card("org_assignment"), org_name: "Studio A", seat_name: "Legal", summary: "Review SLA" }]),
      m.cardMessage("m-3", [{ ...v3.card("market_risk_pending"), display_name: "Feed Tool" }]),
      m.cardMessage("m-4", [{ ...v3.card("skill_proposal_pending"), title: "Weekly Digest", why_repeated: "Repeated 4 times" }]),
    ];
    const home = await v3.bootV3({ locale, displayName: "Ming", seed: enSeed });
    envs.push(home.env);
    const cards = home.$$("#xv1-conversation [data-card]");
    assert.equal(cards.length, 4, locale);
    for (const c of cards) {
      assert.equal(c.getAttribute("role"), "group");
      const labelId = c.getAttribute("aria-labelledby");
      const labelNode = labelId && home.env.document.getElementById(labelId);
      assert.ok(labelNode && c.contains(labelNode) && labelNode.textContent.trim());
      for (const b of c.querySelectorAll("button")) {
        const name = (b.getAttribute("aria-label") || b.textContent || "").trim();
        assert.ok(name, "button has accessible name");
      }
      if (locale === "en") assert.ok(!CJK.test(h.allText(c)), "no CJK in en card: " + h.allText(c));
    }
    assert.equal(home.env.logsAt("error").length, 0, locale);
  }
});

(async () => {
  for (const [name, fn] of cases) {
    try { await fn(); } catch (err) { console.error("FAIL: " + name); console.error(err); process.exit(1); }
  }
  for (const env of envs) env.assertNoUnmatched();
  console.log("v3 cards behavior passed");
})();
