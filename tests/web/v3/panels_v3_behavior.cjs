// 验收 5、6、7：官方市场一键安装、插件开关与三选一卸载、组织目标满 5 条置灰提示、纠偏洞察与回退、脱敏分享预览与确认、第三方皮肤 sandbox_iframe。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const v3 = require("./v3_mock.cjs");

const envs = [];
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("acceptance 5: market install, plugin toggle, and 3-way uninstall requires selecting keep/export/delete", async () => {
  const home = await v3.bootV3({ url: "/more/connections" });
  envs.push(home.env);
  // 一键安装官方包
  const installBtn = home.$('[data-market-plugin="official.notion.sync"] [data-action="market-install"]');
  assert.ok(installBtn);
  installBtn.click();
  await home.env.flush();
  assert.equal(home.env.callsTo("POST /v2/market/install").length, 1);

  // 启停插件开关
  const toggleBtn = home.$('[data-installed-plugin="official.search.basic"] [data-action="plugin-toggle"]');
  assert.ok(toggleBtn);
  toggleBtn.click();
  await home.env.flush();
  const toggles = home.env.callsTo("POST /v2/plugins/:id/toggle");
  assert.equal(toggles.length, 1);
  assert.equal(toggles[0].body.enabled, false);

  // 点卸载 → 确认按钮默认禁用，选 export 后才可点并发 DELETE ?data_action=export
  const unBtn = home.$('[data-installed-plugin="official.search.basic"] [data-action="plugin-uninstall"]');
  unBtn.click();
  const panel = home.$('[data-installed-plugin="official.search.basic"] [data-role="uninstall-panel"]');
  assert.ok(panel);
  const confirm = panel.querySelector('[data-action="confirm-uninstall"]');
  assert.equal(confirm.disabled, true, "confirm disabled until one of keep/export/delete is selected");
  confirm.click();
  assert.equal(home.env.callsTo("DELETE /v2/plugins/:id").length, 0);

  const exportRadio = panel.querySelector('[data-action-choice="export"]');
  exportRadio.checked = true;
  exportRadio.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  assert.equal(confirm.disabled, false);
  confirm.click();
  await home.env.flush();
  const dels = home.env.callsTo("DELETE /v2/plugins/:id");
  assert.equal(dels.length, 1);
  assert.equal(dels[0].query.data_action, "export");
});

test("acceptance 5: organization goals panel disables create button when 5 active goals exist and re-enables after retiring one", async () => {
  const home = await v3.bootV3({ goalsCount: 5 });
  envs.push(home.env);
  // 先切到组织视角
  const select = home.$('#xv1-topbar [data-role="org-select"]');
  select.value = "own_org_xinghe";
  select.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  await home.env.flush();

  await home.XV1.shell.current.navigate("/more/matters");
  await home.env.flush();
  const createBtn = home.$('[data-role="org-goals-block"] [data-action="create-goal"]');
  const notice = home.$('[data-role="goals-limit-notice"]');
  assert.ok(createBtn && createBtn.disabled === true, "disabled at 5 active goals");
  assert.equal(notice.hidden, false);
  assert.ok(notice.textContent.includes("5"));

  // 停用一条后新建按钮恢复可点
  home.$('[data-goal-id="goal_5"] [data-action="retire-goal"]').click();
  await home.env.flush();
  assert.equal(home.env.callsTo("DELETE /v2/organizations/goals/:id").length, 1);
  assert.equal(createBtn.disabled, false);
  assert.equal(notice.hidden, true);
});

test("acceptance 6: /me/account share conversation previews redacted text with highlights before enabling confirm", async () => {
  const home = await v3.bootV3({ url: "/me/account" });
  envs.push(home.env);
  const block = home.$('[data-block="share"]');
  assert.ok(block);
  const previewBtn = block.querySelector('[data-role="share-preview"]');
  const confirmBtn = block.querySelector('[data-role="share-confirm"]');
  assert.equal(confirmBtn.disabled, true, "confirm disabled before preview");

  // 从最近对话中精准勾选 2 条消息（m-share-1、m-share-2）
  const boxes = ["m-share-1", "m-share-2"].map(id => block.querySelector('input[type="checkbox"][data-message-id="' + id + '"]'));
  assert.ok(boxes.every(Boolean));
  for (const b of boxes) { b.checked = true; b.dispatchEvent(new h.FakeEvent("change", { bubbles: true })); }
  previewBtn.click();
  await home.env.flush();

  const prevCalls = home.env.callsTo("POST /v2/evolution/shares/preview");
  assert.equal(prevCalls.length, 1);
  assert.deepEqual(h.plain(prevCalls[0].body.message_ids), ["m-share-1", "m-share-2"]);
  const marks = block.querySelectorAll("mark.xv1-v3-redacted");
  assert.ok(marks.length >= 2, "redacted tokens highlighted with mark");
  assert.equal(confirmBtn.disabled, false, "confirm enabled after preview");

  confirmBtn.click();
  await home.env.flush();
  const confCalls = home.env.callsTo("POST /v2/evolution/shares/confirm");
  assert.equal(confCalls.length, 1);
  assert.equal(confCalls[0].body.preview_id, "shr_prev_1");
});

test("acceptance 7: stage-host loads /v2/plugins/ui third-party skin into sandbox=\"allow-scripts\" iframe without allow-same-origin", async () => {
  const home = await v3.bootV3({ url: "/" });
  envs.push(home.env);
  const picker = home.$('#xv1-stage [data-role="skin-picker"]');
  const values = [...picker.querySelectorAll("option")].map(o => o.value);
  assert.ok(values.includes("com.demo.zen"), "third-party skin listed in picker: " + values.join(","));

  picker.value = "com.demo.zen";
  picker.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  await home.env.flush();

  const iframe = home.$("#xv1-stage iframe");
  assert.ok(iframe, "third-party skin renders sandbox iframe");
  assert.equal(iframe.getAttribute("sandbox"), "allow-scripts");
  assert.ok(!String(iframe.getAttribute("sandbox")).includes("allow-same-origin"));
  assert.equal(iframe.getAttribute("referrerpolicy"), "no-referrer");
  assert.equal(iframe.getAttribute("src"), "/v2/plugins/ui/com.demo.zen/assets/index.html");
});

test("organization seats handover, issue invite, and personal compartment exit work end-to-end", async () => {
  // 个人视角隔间查看目标与退出
  const person = await v3.bootV3({ url: "/more/connections" });
  envs.push(person.env);
  person.$('[data-compartment="rlm_xinghe"] [data-action="compartment-goals"]').click();
  await person.env.flush();
  assert.equal(person.env.callsTo("GET /v2/compartments/:id/goals").length, 1);
  person.$('[data-compartment="rlm_xinghe"] [data-action="compartment-exit"]').click();
  person.$('[data-compartment="rlm_xinghe"] [data-role="confirm"] [data-action="confirm"]').click();
  await person.env.flush();
  assert.equal(person.env.callsTo("POST /v2/compartments/:id/exit").length, 1);

  // 组织视角 /more/people：签发邀请 & 席位换人交接
  const org = await v3.bootV3({ url: "/" });
  envs.push(org.env);
  const sel = org.$('#xv1-topbar [data-role="org-select"]');
  sel.value = "own_org_xinghe";
  sel.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  await org.env.flush();
  await org.XV1.shell.current.navigate("/more/people");
  await org.env.flush();
  org.$('[data-action="issue-invite"]').click();
  await org.env.flush();
  assert.equal(org.env.callsTo("POST /v2/federation/invites").length, 1);
  org.$('[data-seat-id="seat_1"] [data-action="handover"]').click();
  const hForm = org.$('[data-seat-id="seat_1"] [data-role="handover-form"]');
  hForm.requestSubmit();
  await org.env.flush();
  assert.equal(org.env.callsTo("POST /v2/organizations/seats/:id/handover").length, 1);
});

test("/me/memory shows learning insights & forged proposals rollback, and hides cleanly on 404", async () => {
  const home = await v3.bootV3({ url: "/me/memory" });
  envs.push(home.env);
  assert.ok(home.$('[data-block="learning"]').textContent.includes("周报先写结论"));
  const rb = home.$('[data-block="proposals"] [data-role="rollback"]');
  assert.ok(rb);
  rb.click();
  await home.env.flush();
  assert.equal(home.env.callsTo("POST /v2/plugins/:id/rollback").length, 1);

  const quiet = await v3.bootV3({ url: "/me/memory", missing: ["learning", "evolution"] });
  envs.push(quiet.env);
  assert.equal(quiet.$('[data-block="learning"]'), null);
  assert.equal(quiet.$('[data-block="proposals"]'), null);
  assert.equal(quiet.env.logsAt("error").length, 0);
});

(async () => {
  for (const [name, fn] of cases) {
    try { await fn(); } catch (err) { console.error("FAIL: " + name); console.error(err); process.exit(1); }
  }
  for (const env of envs) env.assertNoUnmatched();
  console.log("v3 panels behavior passed");
})();
