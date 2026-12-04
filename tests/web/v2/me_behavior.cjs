// 「我」与 N6 的请求（N8 T7，稿第 5.9 节；验收 18、19）的真脚本行为：名字页的署名预览（随名义下拉变、不发请求）与
// 久不回块（GET/PUT 的方法与路径、只带改了的项、出界不发、还有几件在等的说明、撤回、404 整块不在）；
// 退出登录与注销在调接口前先让推送忘掉本机（抛错照常退出、没有 XV1.push 不报错）；用量认第六种用途 indexing；
// 第一版模式下八页与改动前逐字相同。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");
const mm = require("./me_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

/** 起一页并记下环境（收尾时查没人接的请求）。 */
async function boot(opts) {
  const me = await mm.bootMe(opts);
  envs.push(me.env);
  return me;
}
/** 控制台错误条数。 */
const errors = me => me.env.logsAt("error").length;
/** 给控件填值并派发 input / change。 */
function fill(node, value) {
  assert.ok(node, "control exists");
  if (node.type === "checkbox") node.checked = Boolean(value);
  else node.value = value;
  node.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  node.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
}
/** 点一下并等请求回来。 */
async function click(env, node) {
  assert.ok(node, "button exists");
  node.click();
  await env.flush();
}
/** 署名预览三句（按 data-sign 取）。 */
function preview(me) {
  const out = {};
  for (const li of me.$$('[data-role="sign-preview"] [data-sign]')) out[li.getAttribute("data-sign")] = li.textContent;
  return out;
}

test("first-version mode: the eight pages are byte-for-byte the old ones; no console errors", async () => {
  const golden = m.fixture("v1-me-dom");
  for (const locale of ["zh", "en"]) {
    for (const page of mm.PAGES) {
      const me = await boot({ mode: "v1", page, locale });
      assert.equal(m.serialize(me.page()), golden.dom[locale][page], locale + " " + page);
      assert.equal(errors(me), 0, locale + " " + page);
    }
  }
});

test("profile: the signature preview follows the outward-mode select without any request; the silence line never changes", async () => {
  const me = await boot({ page: "profile" });
  const block = me.$('[data-block="signature"]');
  assert.ok(block, "signature block drawn when the second version is on");
  assert.equal(block.querySelector("h2").textContent, "署名会怎么写");
  const silence = "署名：（陈明的管家代发，陈明还没有确认）";
  assert.deepEqual(preview(me), {
    owner_said: "你批准的：以你的名义发，不加署名。",
    grant: "按长期授权发的：署名：——陈明的管家",
    silence_rule: "你没回、我到点发的：" + silence,
  });
  const before = me.env.calls.length;
  const select = me.$('select[name="outward_mode"]');
  fill(select, "always_as_owner");
  assert.deepEqual(preview(me), {
    owner_said: "你批准的：以你的名义发，不加署名。",
    grant: "按长期授权发的：以你的名义发，不加署名。",
    silence_rule: "你没回、我到点发的：" + silence,
  });
  fill(select, "always_as_butler");
  assert.deepEqual(preview(me), {
    owner_said: "你批准的：署名：——陈明的管家",
    grant: "按长期授权发的：署名：——陈明的管家",
    silence_rule: "你没回、我到点发的：" + silence,
  });
  assert.equal(me.env.calls.length, before, "changing the select sends nothing");
  const en = await boot({ page: "profile", locale: "en" });
  fill(en.$('select[name="outward_mode"]'), "always_as_butler");
  assert.deepEqual(preview(en), {
    owner_said: "When you approve: Signed: — 陈明's butler",
    grant: "Under a standing permission: Signed: — 陈明's butler",
    silence_rule: "When you didn't reply in time: Signed: (Sent by 陈明's butler; 陈明 hasn't confirmed yet)",
  });
  assert.equal(errors(me) + errors(en), 0);
});

test("silence: GET fills the switch and hours; quick values; out-of-range is explained on the spot and not sent; PUT carries only what changed", async () => {
  const me = await boot({ page: "profile" });
  assert.equal(me.env.callsTo("GET /v2/silence/settings").length, 1);
  const block = me.$('[data-block="silence"]');
  assert.ok(block);
  assert.equal(block.querySelector("h2").textContent, "久不回时");
  assert.ok(h.allText(block).includes("默认等一天，或者等到这件事的期限之前。钱、组织里的审批、外面读来的内容提出来的事，一直等你定。"));
  const enabled = block.querySelector('input[name="enabled"]');
  const hours = block.querySelector('input[name="hours"]');
  assert.equal(enabled.checked, true);
  assert.equal(hours.value, "24");
  assert.equal(hours.getAttribute("min"), "1");
  assert.equal(hours.getAttribute("max"), "168");
  assert.deepEqual(h.plain(block.querySelectorAll("[data-hours]").map(b => b.getAttribute("data-hours"))), ["4", "12", "24", "48", "72"]);
  const save = block.querySelector('[data-role="silence-save"]');
  const status = block.querySelector('[data-role="silence-status"]');
  // 没改不发
  await click(me.env, save);
  assert.equal(me.env.callsTo("PUT /v2/silence/settings").length, 0);
  assert.equal(status.textContent, "没有改动。");
  // 出界当场说明、不发
  for (const bad of ["0", "169", "2.5", ""]) {
    fill(hours, bad);
    await click(me.env, save);
    assert.equal(me.env.callsTo("PUT /v2/silence/settings").length, 0, "hours " + bad + " is not sent");
    assert.equal(status.textContent, "时长要是 1 到 168 之间的整数小时。");
  }
  // 快捷值只填框
  await click(me.env, block.querySelector('[data-hours="48"]'));
  assert.equal(hours.value, "48");
  assert.equal(me.env.callsTo("PUT /v2/silence/settings").length, 0);
  // 只改时长：两件在等的说明、撤回
  await click(me.env, save);
  const puts = me.env.callsTo("PUT /v2/silence/settings");
  assert.deepEqual(h.plain(puts.map(c => [c.method, c.path, c.body])), [["PUT", "/v2/silence/settings", { hours: 48 }]]);
  assert.equal(status.textContent, "已保存。");
  assert.equal(block.querySelector('[data-role="silence-pending"]').textContent,
    "还有 2 件在等的照原来说好的时间办；不想让它们自己办，在「等我」里拒绝或说一声「先别发」。");
  await click(me.env, block.querySelector('[data-role="undo"]'));
  assert.deepEqual(h.plain(me.env.callsTo("POST /v2/undo/:id").map(c => c.path)), ["/v2/undo/undo_silence"]);
  assert.equal(me.env.callsTo("GET /v2/silence/settings").length, 2, "refetched after the undo");
  // 只改开关
  fill(enabled, false);
  await click(me.env, save);
  assert.deepEqual(h.plain(me.env.callsTo("PUT /v2/silence/settings").map(c => c.body)), [{ hours: 48 }, { enabled: false }]);
  assert.equal(errors(me), 0);
});

test("silence: no waiting items means no extra sentence; 404 means neither block is drawn", async () => {
  const me = await boot({ page: "profile" });
  me.lines.state.watches.forEach(w => { w.state = "settled"; });
  fill(me.$('[data-block="silence"] input[name="hours"]'), "12");
  await click(me.env, me.$('[data-role="silence-save"]'));
  assert.equal(me.$('[data-role="silence-status"]').textContent, "已保存。");
  assert.equal(me.$('[data-role="silence-pending"]'), null);
  const off = await boot({ page: "profile", routes: { "GET /v2/silence/settings": () => h.apiError(404, "not_found") } });
  assert.equal(off.$('[data-block="silence"]'), null);
  assert.equal(off.$('[data-block="signature"]'), null);
  assert.ok(off.$('[data-block="profile"]'));
  assert.equal(errors(me) + errors(off), 0);
});

/** 起「我 · 导出与注销」，带一个记下调用时刻的假推送（push 为 null 时不装）。 */
async function bootAccount(push, routes) {
  const log = { forgot: [], callsAt: [] };
  const me = await boot({
    page: "account",
    routes: { "POST /v2/auth/logout": h.text(null, { status: 204 }), "POST /v2/me/delete": h.json({ status: "erasing" }, { status: 202 }), ...(routes || {}) },
  });
  if (!push) {
    delete me.XV1.push;  // 真 push.js（N6）已定义它；这里模拟推送脚本没加载
  } else {
    me.XV1.push = {
      forgetDevice: async () => {
        log.forgot.push(me.env.calls.map(c => c.method + " " + c.path));
        if (push === "throws") throw new Error("push service unreachable");
      },
    };
  }
  return { me, log };
}

test("logout: forgetDevice runs once before POST /v2/auth/logout; a throw is a warning and logout goes on; no XV1.push is fine", async () => {
  const ok = await bootAccount("ok");
  await click(ok.me.env, ok.me.$('[data-role="logout"]'));
  assert.equal(ok.log.forgot.length, 1);
  assert.ok(!ok.log.forgot[0].includes("POST /v2/auth/logout"), "forgotten before the logout request");
  assert.equal(ok.me.env.callsTo("POST /v2/auth/logout").length, 1);
  assert.deepEqual(ok.me.env.pageLoads.map(p => p.url), ["http://xuanpu.test/login"]);

  const bad = await bootAccount("throws");
  await click(bad.me.env, bad.me.$('[data-role="logout"]'));
  assert.equal(bad.log.forgot.length, 1);
  assert.equal(bad.me.env.callsTo("POST /v2/auth/logout").length, 1);
  assert.deepEqual(bad.me.env.pageLoads.map(p => p.url), ["http://xuanpu.test/login"]);
  assert.equal(bad.me.env.logsAt("warn").length, 1);
  assert.equal(errors(bad.me), 0);

  const none = await bootAccount(null);
  assert.equal(none.me.XV1.push, undefined, "simulated: push.js not loaded");
  await click(none.me.env, none.me.$('[data-role="logout"]'));
  assert.equal(none.me.env.callsTo("POST /v2/auth/logout").length, 1);
  assert.deepEqual(none.me.env.pageLoads.map(p => p.url), ["http://xuanpu.test/login"]);
  assert.equal(errors(none.me) + none.me.env.logsAt("warn").length, 0);
});

test("delete account: forgetDevice runs once before POST /v2/me/delete, the same three ways", async () => {
  for (const push of ["ok", "throws", null]) {
    const { me, log } = await bootAccount(push);
    fill(me.$('input[name="email_confirmation"]'), "owner@example.com");
    await click(me.env, me.$('[data-role="delete"]'));
    assert.equal(log.forgot.length, 0, "nothing before the second confirm");
    await click(me.env, me.$('[data-role="confirm-yes"]'));
    assert.equal(log.forgot.length, push ? 1 : 0, String(push));
    if (push) assert.ok(!log.forgot[0].includes("POST /v2/me/delete"));
    assert.equal(me.env.callsTo("POST /v2/me/delete").length, 1);
    assert.deepEqual(me.env.pageLoads.map(p => p.url), ["http://xuanpu.test/login"]);
    assert.equal(me.env.logsAt("warn").length, push === "throws" ? 1 : 0);
    assert.equal(errors(me), 0);
  }
});

test("usage: the sixth purpose, indexing, gets its own row in both languages", async () => {
  for (const [locale, label] of [["zh", "建索引"], ["en", "Indexing"]]) {
    const me = await boot({ page: "usage", locale, routes: { "GET /v2/usage": h.loadFixture("usage") } });
    const rows = h.allText(me.$('[data-role="by-purpose"]'));
    assert.ok(rows.includes(label), locale + ": " + rows);
    assert.equal(errors(me), 0);
  }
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
  console.log("me behavior passed");
})();
