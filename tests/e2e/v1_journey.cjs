// 第一版主壳的真浏览器验收（设计稿第 6 节第 14 条），由 run_v1.py 对着假服务起跑：
//   node v1_journey.cjs <假服务地址> <输出目录> <playwright 模块路径> [浏览器可执行文件]
// 中文账号：邮箱登录 → 交代一句 → 服务端回执「在办」→ 流里来回复与成果卡 → 「更多 · 待办」新建一条 → 撤回；
// 英文账号：注册 → 邮件里的验证链接 → 英文首页。两边都截首页图，并断言普通视图没有 DAG / 执行树、没有「新对话」「清空对话」，
// 控制台没有错误、请求没有意外失败，本机存储里只有已知的非秘密键。
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const [base, out, playwrightModule, executable] = process.argv.slice(2);
const { chromium } = require(playwrightModule);
const DEMO = { email: "lin.zhou@example.com", password: "xuanpu-demo-2026" };
// 本机存储里允许出现的键：都是时间点或皮肤布置，不是秘密
const ALLOWED_STORAGE = new Set(["xv1.overview.left_at", "xv1.stage.skin_prefs"]);
// 普通视图里不该出现的字样（中英）：会话管理与执行编排
const FORBIDDEN_TEXT = ["新对话", "清空对话", "执行编排", "执行树", "DAG", "New conversation", "New chat", "Clear conversation", "Clear chat"];
// 回执画出的时限：设计稿要 100 毫秒，真浏览器里轮询与截图有抖动，这里放宽到 500 毫秒并把实测值写进日志
const RECEIPT_BUDGET_MS = 500;
const log = [];

/** 记一行日志（同时打到标准输出，run.txt 里能看到）。 */
function note(line) {
  log.push(line);
  console.log(line);
}

/** 盯住一页的控制台错误、页面异常与失败请求；allowed(url, status) 为真的 HTTP 失败不算。 */
function watch(page, label, allowed) {
  const problems = [];
  const state = { closing: false, problems, streamCloses: 0 };
  page.on("pageerror", err => problems.push(`${label} pageerror: ${err.message}`));
  page.on("console", msg => {
    if (msg.type() !== "error") return;
    const where = msg.location() && msg.location().url;
    // 浏览器自己为 4xx 记的「Failed to load resource」：放过已允许的那几条
    if (/^Failed to load resource/.test(msg.text()) && where && allowed(where, 401)) return;
    problems.push(`${label} console.error: ${msg.text()} @ ${where || "?"}`);
  });
  page.on("response", res => {
    if (res.status() >= 400 && !allowed(res.url(), res.status())) problems.push(`${label} HTTP ${res.status()} ${res.request().method()} ${res.url()}`);
  });
  page.on("requestfailed", req => {
    if (state.closing) return;
    // 天眼关掉时主动 abort 自己那条事件流，是预期的；别的中断都算问题
    const failure = req.failure() && req.failure().errorText;
    if (failure === "net::ERR_ABORTED" && new URL(req.url()).pathname === "/v2/stream" && state.streamCloses > 0) {
      state.streamCloses -= 1;
      return;
    }
    problems.push(`${label} requestfailed: ${req.method()} ${req.url()} ${req.failure() && req.failure().errorText}`);
  });
  return state;
}

/** 只有「还没登录时取 /v2/me」的 401 是预期的。 */
function allowAnonymousMe(url, status) {
  return status === 401 && new URL(url).pathname === "/v2/me";
}

/** 截一张图并记下文件名；target 是页面或某个元素的 locator。 */
async function shot(target, name) {
  const file = path.join(out, name + ".png");
  await target.screenshot({ path: file });
  note(`截图 ${file}`);
}

/** 普通视图：四块与两个入口都在；没有 DAG / 执行树 / 天眼元素；没有会话管理字样。 */
async function assertPlainView(page, locale) {
  const seen = await page.evaluate(() => {
    const visible = id => { const node = document.getElementById(id); return Boolean(node && node.offsetParent !== null); };
    const suspicious = [];
    for (const node of document.querySelectorAll("*")) {
      const tag = [node.id, typeof node.className === "string" ? node.className : "", node.getAttribute("data-role") || ""].join(" ").toLowerCase();
      if (/dag|exec-tree|execution-tree|xv1-ty-|tianyan-box/.test(tag)) suspicious.push(tag.trim());
    }
    const topbar = document.getElementById("xv1-topbar");
    return {
      parts: ["xv1-stage", "xv1-overview", "xv1-conversation", "xv1-composer"].map(id => [id, visible(id)]),
      suspicious,
      text: document.body.innerText,
      topbar: topbar ? topbar.innerText : "",
      lang: document.documentElement.getAttribute("lang"),
      more: window.XV1.i18n.t("more_title"),
      me: window.XV1.i18n.t("me_title"),
    };
  });
  for (const [id, shown] of seen.parts) assert.ok(shown, `${locale}: #${id} 应可见`);
  assert.deepEqual(seen.suspicious, [], `${locale}: 普通视图里不该有 DAG / 执行树 / 天眼元素`);
  for (const word of FORBIDDEN_TEXT) assert.ok(!seen.text.includes(word), `${locale}: 普通视图里出现了「${word}」`);
  assert.ok(seen.topbar.includes(seen.more) && seen.topbar.includes(seen.me), `${locale}: 顶栏要有「更多」「我」`);
  note(`${locale}: 普通视图四块都在，lang=${seen.lang}，顶栏「${seen.more}」「${seen.me}」，无 DAG、无「新对话」`);
  return seen;
}

/** 本机存储：只许已知的非秘密键；会话 cookie 是 HttpOnly，脚本读不到。 */
async function assertStorage(page, locale) {
  const dump = await page.evaluate(() => ({
    local: Object.keys(localStorage), session: Object.keys(sessionStorage), cookie: document.cookie,
  }));
  note(`${locale}: localStorage 键 ${JSON.stringify(dump.local)}，sessionStorage 键 ${JSON.stringify(dump.session)}`);
  for (const key of dump.local) assert.ok(ALLOWED_STORAGE.has(key), `${locale}: localStorage 里有未知键 ${key}`);
  assert.deepEqual(dump.session, [], `${locale}: sessionStorage 应为空`);
  assert.ok(!/xp_session/.test(dump.cookie), `${locale}: 会话 cookie 不该被脚本读到`);
}

/** 邮箱登录演示账号，等首页出来。 */
async function login(page) {
  await page.goto(base + "/");
  await page.waitForURL(url => new URL(url).pathname === "/login");
  await page.locator('form[data-role] input[name="email"]').waitFor();
  await shot(page, "login-zh");
  await page.fill('input[name="email"]', DEMO.email);
  await page.fill('input[name="password"]', DEMO.password);
  await page.click('form[data-role] button[type="submit"]');
  await page.waitForURL(url => new URL(url).pathname === "/");
  await page.locator("#xv1-home").waitFor({ state: "visible" });
  await page.locator("#xv1-conversation .xv1-msg").first().waitFor();
  note("zh: 邮箱登录成功，首页已出");
}

/** 交代一句：回执是服务端写的「在办」，及时画出；随后流里来回复与成果卡，不重复。 */
async function sayOneSentence(page) {
  const sentence = "帮我比较三家宽带套餐，挑一个最划算的";
  const input = page.locator('[data-role="composer-input"]');
  await input.fill(sentence);
  const answered = page.waitForResponse(res => new URL(res.url()).pathname === "/v2/conversation/messages" && res.request().method() === "POST");
  await page.click('[data-role="send"]');
  await page.locator('[data-role="sending"]').waitFor();
  assert.equal(await input.inputValue(), "", "发出后输入框应清空");
  assert.ok(await input.isEditable(), "发出后输入框应仍可输入");
  const res = await answered;
  const startedAt = Date.now();
  assert.equal(res.status(), 200);
  const receipt = await res.json();
  assert.equal(receipt.state, "working");
  const reply = page.locator(`.xv1-msg[data-id="${receipt.reply.id}"]`);
  await reply.waitFor({ timeout: 5000 });
  const elapsed = Date.now() - startedAt;
  assert.equal((await reply.locator(".xv1-msg-text").innerText()).trim(), receipt.reply.text, "「在办」必须是服务端原话");
  note(`zh: 服务端回执「${receipt.reply.text}」在响应后 ${elapsed} ms 画出`);
  assert.ok(elapsed <= RECEIPT_BUDGET_MS, `回执画得太慢：${elapsed} ms`);
  assert.equal(await page.locator('[data-role="sending"]').count(), 0, "回执到了不该还有「发送中」");
  await shot(page, "receipt-zh");
  // 流里来的回复：提到这件事、带成果卡的另一条管家消息（不是回执那条），只出现一次
  const done = page.locator(".xv1-msg--butler")
    .filter({ hasText: sentence, has: page.locator(".xv1-msg-card--result") });
  await done.first().waitFor({ timeout: 10000 });
  await page.waitForTimeout(300);
  assert.equal(await done.count(), 1, "流里的回复不该重复");
  assert.notEqual(await done.getAttribute("data-id"), receipt.reply.id);
  const card = done.locator(".xv1-msg-card--result");
  const doneText = await done.locator(".xv1-msg-text").innerText();
  for (const id of [receipt.owner_message.id, receipt.reply.id]) {
    assert.equal(await page.locator(`.xv1-msg[data-id="${id}"]`).count(), 1, `消息 ${id} 不该重复`);
  }
  note(`zh: 流里来了回复「${doneText.trim()}」与成果卡「${(await card.innerText()).replace(/\s+/g, " ").trim()}」`);
  await card.scrollIntoViewIfNeeded();
  await shot(page, "reply-zh");
}

/** 天眼：默认关；打开后能看到按委托分组的事件，关掉后普通视图里又看不到。 */
async function tianyanRoundTrip(page, watcher) {
  const toggle = page.locator('[data-role="tianyan-toggle"]');
  const saved = () => page.waitForResponse(res => new URL(res.url()).pathname === "/v2/me/preferences" && res.request().method() === "PUT");
  let put = saved();
  await toggle.click();
  assert.equal((await put).status(), 200, "打开天眼应把偏好存进账号");
  const box = page.locator('[data-role="tianyan"]');
  await box.locator(".xv1-ty-event").first().waitFor({ timeout: 5000 });
  const events = await box.locator(".xv1-ty-event").count();
  note(`zh: 打开天眼，看到 ${events} 条事件`);
  // 鼠标移开、等按钮的过渡动画走完再截，免得截到半透明的中间态
  await page.mouse.move(0, 0);
  await page.waitForTimeout(400);
  await shot(page, "tianyan-zh");
  put = saved();
  watcher.streamCloses += 1;
  await toggle.click();
  assert.equal((await put).status(), 200, "关掉天眼应把偏好存进账号");
  await box.waitFor({ state: "detached" });
  await assertPlainView(page, "zh");
}

/** 「更多 · 待办」：照表单新建一条，点「撤回」，结果显示已撤回。 */
async function createAndUndoTodo(page) {
  const words = await page.evaluate(() => ({
    more: window.XV1.i18n.t("more_title"), todos: window.XV1.i18n.t("more_section_todos"),
    done: window.XV1.i18n.t("more_done"), undone: window.XV1.i18n.t("more_undone"),
  }));
  await page.locator("#xv1-topbar").getByText(words.more, { exact: true }).click();
  await page.waitForURL(url => new URL(url).pathname.startsWith("/more"));
  await page.locator('[data-role="sections"]').getByText(words.todos, { exact: true }).click();
  await page.waitForURL(url => new URL(url).pathname === "/more/todos");
  const card = page.locator('section[data-command="agenda.create_todo"]');
  await card.waitFor();
  const title = "周五前把物业费交了";
  await card.locator('[name="title"]').fill(title);
  const committed = page.waitForResponse(res => new URL(res.url()).pathname === "/v2/commands/agenda.create_todo");
  await card.locator('button[type="submit"]').click();
  const result = await (await committed).json();
  assert.equal(result.ok, true, "新建待办应办成");
  assert.ok(result.undo && result.undo.undo_id, "结果应带 undo");
  await card.locator('[data-role="status"]').getByText(words.done).waitFor();
  // 列表按 list_query 重取：新建的这条出现，撤回后消失
  const listed = page.locator('[data-section-body="todos"] .xv1-more-listbox').getByText(title, { exact: true });
  await listed.waitFor();
  await shot(card, "todo-created-zh");
  const undone = page.waitForResponse(res => new URL(res.url()).pathname === "/v2/undo/" + result.undo.undo_id && res.request().method() === "POST");
  await card.locator('[data-role="undo"]').click();
  assert.equal((await undone).status(), 200);
  await card.locator('[data-role="status"]').getByText(words.undone).waitFor();
  assert.equal(await card.locator('[data-role="undo"]').count(), 0, "撤回后不该还有「撤回」按钮");
  await listed.waitFor({ state: "detached" });
  note(`zh: 「${words.todos}」新建「${title}」（${result.undo.undo_id}）并出现在列表里；撤回后显示「${words.undone}」，列表里不再有它`);
  await shot(card, "todo-undone-zh");
}

/** 英文：注册 → 取「发出」的验证链接 → 打开后登录进英文首页。 */
async function englishHome(context) {
  const page = await context.newPage();
  const watcher = watch(page, "en", allowAnonymousMe);
  const email = "e2e.reader@example.com";
  await page.goto(base + "/signup");
  await page.locator('input[name="display_name"]').waitFor();
  await shot(page, "signup-en");
  await page.fill('input[name="email"]', email);
  await page.fill('input[name="password"]', "reader-pass-2026");
  await page.fill('input[name="display_name"]', "Reader");
  await page.click('form[data-role] button[type="submit"]');
  await page.locator('[data-role="signup-sent"]').waitFor();
  const outbox = await (await context.request.get(base + "/__mock/outbox")).json();
  const mail = outbox.mail.filter(item => item.to === email && item.purpose === "verify_email").pop();
  assert.ok(mail, "假服务应「发出」验证信");
  await page.goto(mail.link);
  await page.locator("#xv1-home").waitFor({ state: "visible" });
  await page.locator("#xv1-conversation .xv1-msg").first().waitFor();
  assert.equal(new URL(page.url()).hash, "", "验证令牌应从地址栏去掉");
  const seen = await assertPlainView(page, "en");
  assert.equal(seen.lang, "en");
  await shot(page, "home-en");
  await assertStorage(page, "en");
  watcher.closing = true;
  return watcher.problems;
}

/** 跑完整条路径；任何断言失败都以非零退出，截图与日志留在输出目录。 */
async function main() {
  const browser = await chromium.launch({ headless: true, ...(executable ? { executablePath: executable } : {}) });
  const problems = [];
  let page = null;
  try {
    const zh = await browser.newContext({ locale: "zh-CN", viewport: { width: 1440, height: 900 } });
    page = await zh.newPage();
    const watcher = watch(page, "zh", allowAnonymousMe);
    await login(page);
    const seen = await assertPlainView(page, "zh");
    assert.equal(seen.lang, "zh-CN");
    await shot(page, "home-zh");
    await sayOneSentence(page);
    await tianyanRoundTrip(page, watcher);
    await createAndUndoTodo(page);
    await assertStorage(page, "zh");
    watcher.closing = true;
    problems.push(...watcher.problems);
    const en = await browser.newContext({ locale: "en-US", viewport: { width: 1440, height: 900 } });
    problems.push(...await englishHome(en));
    assert.deepEqual(problems, [], "控制台错误或意外的失败请求：\n" + problems.join("\n"));
    note("v1 journey passed");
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
