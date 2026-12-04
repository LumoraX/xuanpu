// 第二版界面的真浏览器走查（N8 稿第 6 节验收 24），由 tests/e2e/run_v2.py 对着第二版假服务（mock_v2 --v2）起跑：
//   node journey_v2.cjs <假服务地址> <输出目录> <playwright 模块路径> [浏览器可执行文件]
// 中文账号：邮箱登录 → 对话里的拟稿卡改一个字、保存（第 4 版）→ 发出 → 卡变「已发出」；查证卡看详情 → 记成已证实；
// 授权卡确认 → 「更多 · 长期授权」里看到同一条（生效中）→ 收回 → 已收回；
// 360×740 视口下首页与「更多」的「长期授权」「人与关系」两栏 document.documentElement.scrollWidth ≤ 360。
// 全程控制台 0 错误、请求没有意外失败（只放过未登录时取 /v2/me 的 401）。截图与日志留在输出目录。
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const [base, out, playwrightModule, executable] = process.argv.slice(2);
const { chromium } = require(playwrightModule);
const DEMO = { email: "lin.zhou@example.com", password: "xuanpu-demo-2026" };
const NARROW = { width: 360, height: 740 };
const log = [];

/** 记一行日志（同时打到标准输出）。 */
function note(line) {
  log.push(line);
  console.log(line);
}

/** 盯住一页的控制台错误、页面异常与失败请求；只有未登录取 /v2/me 的 401 是预期的。 */
function watch(page, label) {
  const problems = [];
  const state = { closing: false, problems };
  const allowed = (url, status) => status === 401 && new URL(url).pathname === "/v2/me";
  page.on("pageerror", err => problems.push(`${label} pageerror: ${err.message}`));
  page.on("console", msg => {
    if (msg.type() !== "error") return;
    const where = msg.location() && msg.location().url;
    if (/^Failed to load resource/.test(msg.text()) && where && allowed(where, 401)) return;
    problems.push(`${label} console.error: ${msg.text()} @ ${where || "?"}`);
  });
  page.on("response", res => {
    if (res.status() >= 400 && !allowed(res.url(), res.status())) problems.push(`${label} HTTP ${res.status()} ${res.request().method()} ${res.url()}`);
  });
  page.on("requestfailed", req => {
    if (state.closing) return;
    const failure = req.failure() && req.failure().errorText;
    // 换页（整页跳转）时浏览器中断还挂着的事件流，是预期的
    if (failure === "net::ERR_ABORTED" && new URL(req.url()).pathname === "/v2/stream") return;
    problems.push(`${label} requestfailed: ${req.method()} ${req.url()} ${failure}`);
  });
  return state;
}

/** 截一张图并记下文件名。 */
async function shot(target, name) {
  const file = path.join(out, name + ".png");
  await target.screenshot({ path: file });
  note(`截图 ${file}`);
  return file;
}

/** 页面里的一条文案。 */
function word(page, key, vars) {
  return page.evaluate(([k, v]) => window.XV1.i18n.t(k, v), [key, vars || {}]);
}

/** 等一个请求的响应（按方法与路径）。 */
function responseTo(page, method, pathname) {
  return page.waitForResponse(res => res.request().method() === method && new URL(res.url()).pathname === pathname);
}

/** 邮箱登录演示账号，等首页与对话出来。 */
async function login(page) {
  await page.goto(base + "/");
  await page.waitForURL(url => new URL(url).pathname === "/login");
  await page.fill('input[name="email"]', DEMO.email);
  await page.fill('input[name="password"]', DEMO.password);
  await page.click('form[data-role] button[type="submit"]');
  await page.waitForURL(url => new URL(url).pathname === "/");
  await page.locator("#xv1-home").waitFor({ state: "visible" });
  await page.locator("#xv1-conversation .xv1-msg").first().waitFor();
}

/** 对话里的一张卡。 */
function cardOf(page, messageId, kind) {
  return page.locator(`#xv1-conversation .xv1-msg[data-id="${messageId}"] [data-card="${kind}"]`);
}

/** 拟稿卡：改一个字并保存（第 4 版），再发出，卡变「已发出」。 */
async function editAndSendDraft(page) {
  const card = cardOf(page, "m-v2-draft", "draft");
  await card.scrollIntoViewIfNeeded();
  await card.locator('[data-action="send"]').waitFor();
  assert.equal(await page.locator('#xv1-conversation .xv1-msg[data-id="m-v2-draft"] [data-card="decision"]').count(), 0, "判定卡应合进拟稿卡");
  await card.locator('[data-action="edit"]').click();
  const body = card.locator('[data-role="draft-editor"] textarea');
  const before = await body.inputValue();
  const after = before.replace("十分钟", "五分钟");
  assert.notEqual(after, before, "夹具正文里应有「十分钟」");
  await body.fill(after);
  const saved = responseTo(page, "PUT", "/v2/outbound/drafts/drf_1");
  await card.locator('[data-action="save"]').click();
  const put = await saved;
  assert.deepEqual(put.request().postDataJSON(), { expected_version: 3, body: after });
  assert.equal((await put.json()).ok, true);
  await card.locator('[data-role="version"]').getByText(await word(page, "v2_draft_version_owner", { version: 4 })).waitFor();
  assert.equal((await card.locator('[data-role="body"]').innerText()).trim(), after.trim());
  note(`zh: 拟稿改了一个字并保存（第 4 版）：「${after.split("\n")[0]}」`);
  await shot(card, "draft-edited-zh");
  const decided = responseTo(page, "POST", "/v2/decisions/dec_1");
  await card.locator('[data-action="send"]').click();
  const post = await decided;
  assert.deepEqual(post.request().postDataJSON(), { approved: true });
  const sent = await word(page, "v2_draft_state_sent");
  await card.locator('[data-role="draft-state"]').getByText(sent).waitFor({ timeout: 5000 });
  assert.equal(await card.locator('[data-action="send"]').count(), 0, "发出后不该还有「发出」");
  note(`zh: 点「发出」→ POST /v2/decisions/dec_1 {approved:true} → 卡上写「${sent}」`);
  await shot(card, "draft-sent-zh");
}

/** 查证卡：看详情 → 对，记成已证实 → 卡内确认 → PATCH /v2/memory/a1。 */
async function verifyFinding(page) {
  const card = cardOf(page, "m-v2-inquiry", "inquiry");
  await card.scrollIntoViewIfNeeded();
  await card.locator('[data-action="details"]').click();
  await card.locator('[data-action="verify"]').first().click();
  const patched = responseTo(page, "PATCH", "/v2/memory/a1");
  await card.locator('[data-role="confirm"] [data-action="confirm"]').click();
  const res = await patched;
  assert.deepEqual(res.request().postDataJSON(), { state: "verified" });
  const done = await word(page, "v2_inquiry_verified");
  await card.getByText(done).first().waitFor();
  note(`zh: 查证卡记成已证实 → PATCH /v2/memory/a1 {state:"verified"} → 「${done}」`);
  await shot(card, "inquiry-verified-zh");
}

/** 授权卡确认 → 「更多 · 长期授权」看到同一条生效中 → 收回（卡内确认）→ 已收回。 */
async function confirmThenRevokeGrant(page) {
  const card = cardOf(page, "m-v2-grant", "grant");
  await card.scrollIntoViewIfNeeded();
  const summary = (await card.locator('[data-role="summary"]').innerText()).trim();
  const confirmed = responseTo(page, "POST", "/v2/grants/g1/confirm");
  await card.locator('[data-action="confirm"]').click();
  assert.equal((await confirmed).status(), 200);
  const active = await word(page, "v2_grant_state_active");
  await card.locator('[data-role="grant-state"]').getByText(active).waitFor();
  note(`zh: 授权卡「${summary}」确认 → ${active}`);
  await shot(card, "grant-confirmed-zh");
  await page.locator('#xv1-topbar a[href="/more"]').click();
  await page.waitForURL(url => new URL(url).pathname.startsWith("/more"));
  await page.locator('[data-role="sections"] a[data-section="grants"]').click();
  await page.waitForURL(url => new URL(url).pathname === "/more/grants");
  const item = page.locator('[data-list="grants.list"] li[data-item]').filter({ hasText: summary });
  await item.locator('[data-role="grant-state"]').getByText(active).waitFor();
  assert.equal(await item.count(), 1, "「更多 · 长期授权」里应恰好有这一条");
  await item.locator('[data-action="revoke"]').click();
  const revoked = responseTo(page, "DELETE", "/v2/grants/g1");
  await item.locator('[data-role="confirm"] [data-action="confirm"]').click();
  assert.equal((await revoked).status(), 200);
  const gone = await word(page, "v2_grant_state_revoked");
  await page.locator('[data-list="grants.list"] li[data-item]').filter({ hasText: summary }).locator('[data-role="grant-state"]').getByText(gone).waitFor();
  note(`zh: 「更多 · 长期授权」里同一条（${active}）收回 → DELETE /v2/grants/g1 → ${gone}`);
  await shot(page, "more-grants-revoked-zh");
}

/** 窄屏：首页与「更多」两栏不出横向滚动。 */
async function narrow(browser) {
  const context = await browser.newContext({ locale: "zh-CN", viewport: NARROW, deviceScaleFactor: 2 });
  const page = await context.newPage();
  const watcher = watch(page, "zh-360");
  await login(page);
  const widths = {};
  widths.home = await page.evaluate(() => document.documentElement.scrollWidth);
  await shot(page, "home-360");
  for (const section of ["grants", "people"]) {
    await page.goto(base + "/more/" + section);
    await page.locator(`[data-role="sections"] a[data-section="${section}"][aria-current="page"]`).waitFor();
    await page.waitForLoadState("networkidle").catch(() => note(`zh-360: /more/${section} 没等到网络空闲`));
    widths[section] = await page.evaluate(() => document.documentElement.scrollWidth);
    await shot(page, "more-" + section + "-360");
  }
  note(`zh-360: scrollWidth ${JSON.stringify(widths)}`);
  for (const [where, width] of Object.entries(widths)) assert.ok(width <= NARROW.width, `${where} 在 360 宽下横向溢出：${width}`);
  watcher.closing = true;
  await context.close();
  return watcher.problems;
}

/** 跑完整条路径；任何断言失败都以非零退出。 */
async function main() {
  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch({ headless: true, ...(executable ? { executablePath: executable } : {}) });
  const problems = [];
  let page = null;
  try {
    const zh = await browser.newContext({ locale: "zh-CN", viewport: { width: 1280, height: 900 } });
    page = await zh.newPage();
    const watcher = watch(page, "zh");
    await login(page);
    note("zh: 登录成功，首页已出");
    await shot(page, "home-zh");
    await editAndSendDraft(page);
    await verifyFinding(page);
    await confirmThenRevokeGrant(page);
    watcher.closing = true;
    problems.push(...watcher.problems);
    problems.push(...await narrow(browser));
    assert.deepEqual(problems, [], "控制台错误或意外的失败请求：\n" + problems.join("\n"));
    note("v2 journey passed");
  } catch (err) {
    if (problems.length) note("问题：\n" + problems.join("\n"));
    if (page) await page.screenshot({ path: path.join(out, "failure.png") }).catch(shotErr => note(`失败截图没截成：${shotErr.message}`));
    throw err;
  } finally {
    fs.writeFileSync(path.join(out, "journey.log"), log.join("\n") + "\n");
    await browser.close();
  }
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
