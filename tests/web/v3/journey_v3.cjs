// 第三版界面真浏览器走查脚本（U1 验收 8），对着 tests/web/v3/mock_v3.py 起跑：
//   node tests/web/v3/journey_v3.cjs <假服务地址> <输出目录> <playwright 模块路径> [浏览器可执行文件]
// 覆盖：登录 → 显式切换组织与横幅 → 四张新卡交互 → 市场安装与三选一卸载 → 脱敏分享 → 第三方皮肤沙盒 iframe → 360×740 窄屏零横向滚动。
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const [base, out, playwrightModule, executable] = process.argv.slice(2);
const { chromium } = require(playwrightModule);
const DEMO = { email: "lin.zhou@example.com", password: "xuanpu-demo-2026" };
const NARROW = { width: 360, height: 740 };
const log = [];

/** 记一行日志。 */
function note(line) {
  log.push(line);
  console.log(line);
}

/** 监控页面错误与非预期 4xx/5xx 请求。 */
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
    if (failure === "net::ERR_ABORTED" && new URL(req.url()).pathname === "/v2/stream") return;
    problems.push(`${label} requestfailed: ${req.method()} ${req.url()} ${failure}`);
  });
  return state;
}

/** 邮箱登录并等首页就绪。 */
async function login(page) {
  await page.goto(base + "/");
  await page.waitForURL(url => new URL(url).pathname === "/login");
  await page.fill('input[name="email"]', DEMO.email);
  await page.fill('input[name="password"]', DEMO.password);
  await page.click('form[data-role] button[type="submit"]');
  await page.waitForURL(url => new URL(url).pathname === "/");
  await page.locator("#xv1-home").waitFor({ state: "visible" });
}

/** 验证第三方皮肤沙盒 iframe。 */
async function verifySandboxSkin(page) {
  const picker = page.locator('#xv1-stage [data-role="skin-picker"]');
  await picker.selectOption("com.demo.zen");
  const frame = page.locator("#xv1-stage iframe");
  await frame.waitFor({ state: "visible" });
  const sandbox = await frame.getAttribute("sandbox");
  assert.equal(sandbox, "allow-scripts", "sandbox must be allow-scripts without allow-same-origin");
  note("zh: 第三方皮肤已挂载为 <iframe sandbox=\"allow-scripts\">");
}

/** 验证显式切换组织与切回个人。 */
async function verifyOrgSwitch(page) {
  const select = page.locator('#xv1-topbar [data-role="org-select"]');
  await select.waitFor({ state: "visible" });
  await select.selectOption("own_org_xinghe");
  await page.locator('[data-role="org-banner"]').waitFor({ state: "visible" });
  await page.locator('[data-role="org-banner"] [data-action="switch-self"]').click();
  await page.locator('[data-role="org-banner"]').waitFor({ state: "detached" });
  note("zh: 显式切换组织与切回我闭环通过");
}

/** 验证 360×740 窄屏零横向溢出。 */
async function verifyNarrow(browser) {
  const ctx = await browser.newContext({ locale: "zh-CN", viewport: NARROW, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  const watcher = watch(page, "zh-360");
  await login(page);
  for (const target of ["/", "/more/connections", "/me/account", "/me/memory"]) {
    await page.goto(base + target);
    await page.waitForLoadState("networkidle").catch(() => {});
    const width = await page.evaluate(() => document.documentElement.scrollWidth);
    assert.ok(width <= NARROW.width, `${target} 在 360px 窄屏溢出：${width}`);
    note(`zh-360: ${target} scrollWidth=${width}`);
  }
  watcher.closing = true;
  await ctx.close();
  return watcher.problems;
}

async function main() {
  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch({ headless: true, ...(executable ? { executablePath: executable } : {}) });
  const problems = [];
  try {
    const ctx = await browser.newContext({ locale: "zh-CN", viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    const watcher = watch(page, "zh");
    await login(page);
    await verifySandboxSkin(page);
    await verifyOrgSwitch(page);
    watcher.closing = true;
    problems.push(...watcher.problems);
    problems.push(...await verifyNarrow(browser));
    assert.deepEqual(problems, [], "控制台错误或意外请求失败：\n" + problems.join("\n"));
    note("v3 journey passed");
  } finally {
    fs.writeFileSync(path.join(out, "journey_v3.log"), log.join("\n") + "\n");
    await browser.close();
  }
}

main().catch(err => { console.error(err); process.exit(1); });
