// 验收 2、3、7.2：第三版关着零差异、显式组织切换（X-Xuanpu-Owner 头、横幅、输入框文案、切回清头）、普通成员无切换器、组织视角隐藏注销块。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const v3 = require("./v3_mock.cjs");

const envs = [];
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("acceptance 2: v3 disabled (v2 mode) renders no switcher, no banner, no v3 extra blocks, 0 console errors", async () => {
  const home = await v3.bootV3({ mode: "v2" });
  envs.push(home.env);
  assert.equal(home.$('#xv1-topbar [data-role="org-switcher"]'), null);
  assert.equal(home.$('[data-role="org-banner"]'), null);
  assert.equal(home.$("#xv1-app").getAttribute("data-owner-kind"), null);
  await home.XV1.shell.current.navigate("/more/connections");
  await home.env.flush();
  assert.equal(home.$('[data-role="v3-market"]'), null);
  await home.XV1.shell.current.navigate("/me/account");
  await home.env.flush();
  assert.equal(home.$('[data-block="share"]'), null);
  assert.ok(home.$('[data-block="delete"]'));
  assert.equal(home.env.logsAt("error").length, 0);
});

test("acceptance 3: non-admin member (managed_organizations=[]) sees no switcher", async () => {
  const home = await v3.bootV3({ mode: "v3", isAdmin: false });
  envs.push(home.env);
  assert.equal(home.$('#xv1-topbar [data-role="org-switcher"]'), null);
  assert.equal(home.$('[data-role="org-banner"]'), null);
  assert.equal(home.env.logsAt("error").length, 0);
});

test("acceptance 3 & 7.2: admin switches to org -> X-Xuanpu-Owner header attached, banner & placeholder updated, delete hidden; switch back clears header", async () => {
  const home = await v3.bootV3({ mode: "v3", isAdmin: true });
  envs.push(home.env);
  const select = home.$('#xv1-topbar [data-role="org-select"]');
  assert.ok(select, "admin sees org switcher");
  assert.equal(select.value, "");
  assert.equal(home.$('[data-role="org-banner"]'), null);

  // 切换到星河工作室
  const beforeCount = home.env.calls.length;
  select.value = "own_org_xinghe";
  select.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  await home.env.flush();

  assert.equal(home.env.window.sessionStorage.getItem("xv1.active_org"), "own_org_xinghe");
  assert.equal(home.$("#xv1-app").getAttribute("data-owner-kind"), "organization");
  const banner = home.$('[data-role="org-banner"]');
  assert.ok(banner && banner.textContent.includes("星河工作室"));
  const input = home.$('#xv1-composer [data-role="composer-input"]');
  assert.ok(input.getAttribute("placeholder").includes("星河工作室"));

  // 验证切换后发出的 /v2/overview、/v2/conversation/messages、/v2/commands/* 全带 X-Xuanpu-Owner
  await home.XV1.shell.current.api.post("/v2/commands/organization.dispatch_seat", { seat_id: "seat_1" });
  const afterCalls = home.env.calls.slice(beforeCount);
  for (const p of ["/v2/overview", "/v2/conversation/messages", "/v2/commands/organization.dispatch_seat"]) {
    const found = afterCalls.find(c => c.path === p);
    assert.ok(found, "expected request to " + p);
    assert.equal(found.headers["x-xuanpu-owner"], "own_org_xinghe", p);
  }

  // 组织视角进入 /me/account：隐藏个人注销块，显示组织防误触提示
  await home.XV1.shell.current.navigate("/me/account");
  await home.env.flush();
  assert.equal(home.$('[data-block="delete"]'), null, "delete account hidden in org view");
  assert.ok(home.$('[data-block="org-notice"]'));

  // 点横幅「切回我」：清掉 sessionStorage 与请求头
  const backCount = home.env.calls.length;
  home.$('[data-role="org-banner"] [data-action="switch-self"]').click();
  await home.env.flush();
  assert.equal(home.env.window.sessionStorage.getItem("xv1.active_org"), null);
  assert.equal(home.$('[data-role="org-banner"]'), null);
  assert.equal(home.$("#xv1-app").getAttribute("data-owner-kind"), null);
  const afterBack = home.env.calls.slice(backCount).filter(c => c.path === "/v2/me");
  assert.ok(afterBack.length >= 1);
  assert.equal(afterBack[0].headers["x-xuanpu-owner"], undefined);
  assert.equal(home.env.logsAt("error").length, 0);
});

(async () => {
  for (const [name, fn] of cases) {
    try { await fn(); } catch (err) { console.error("FAIL: " + name); console.error(err); process.exit(1); }
  }
  for (const env of envs) env.assertNoUnmatched();
  console.log("org switch behavior passed");
})();
