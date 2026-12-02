// 用真实授权跳转登录两个浏览器会话，独立验收个人工作站。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.argv[3]);
const {base, mock} = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = path.dirname(process.argv[2]);

async function login(page, user, entry) {
  await page.goto(base + entry + '?tenant=acme');
  await page.getByRole('button', {name:'用飞书登录', exact:true}).click();
  await page.waitForURL(mock + '/open-apis/authen/v1/authorize?**');
  await page.locator('#' + user).click();
  await page.waitForURL(url => url.origin === base && url.pathname !== '/v1/auth/feishu/callback');
  await page.locator('#entry-more:visible, #workspace-nav:visible').waitFor();
  if (new URL(page.url()).pathname === '/') await page.locator('#entry-more').click();
  await page.locator('#workspace-nav').waitFor();
}

async function main() {
  const browser = await chromium.launch({headless:true, ...(process.argv[4] ? {executablePath:process.argv[4]} : {})});
  const alice = await browser.newPage();
  const bob = await browser.newPage();
  const errors = [];
  for (const page of [alice, bob]) page.on('pageerror', error => errors.push(error.message));
  try {
    await Promise.all([login(alice, 'alice', '/workspace'), login(bob, 'bob', '/')]);
    await require('./workspace.cjs')(alice, bob, out, mock);
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(out, 'workspace-result.json'), JSON.stringify({passed:true, chromium:browser.version(), errors}, null, 2));
  } catch (error) {
    await alice.screenshot({path:path.join(out, 'workspace-failed.png'), fullPage:true}).catch(() => {});
    throw error;
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
