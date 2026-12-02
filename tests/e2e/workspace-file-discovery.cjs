// 从真实个人工作站打开固定链接、定位正文，以及验证候选和来处。
const assert = require('node:assert/strict');
const path = require('node:path');

async function request(page, method, uri, json) {
  return page.evaluate(async ({method, uri, json}) => {
    const response = await fetch(uri, {
      method,
      headers: {'X-Requested-By': 'xuanpu', 'Content-Type': 'application/json'},
      ...(json === undefined ? {} : {body: JSON.stringify(json)}),
    });
    return {status: response.status, body: response.headers.get('content-type')?.includes('application/json') ? await response.json() : null};
  }, {method, uri, json});
}

module.exports = async function checkDiscovery(page, other, out, {createNamedFile, module}) {
  const base = '/v1/workspace';
  await module('file');
  const file = await createNamedFile('查找验收稿', null, '📎 经营手记\n跨月经营复盘在例会上审议。');
  const title = page.getByLabel('文件标题', {exact: true});
  const body = page.getByLabel('文件正文', {exact: true});
  await page.keyboard.press('Control+k');
  const lookup = page.getByRole('dialog', {name: '查找文件'});
  await lookup.getByText('最近打开', {exact: true}).waitFor();
  await lookup.getByText('查找验收稿', {exact: true}).waitFor();
  const query = lookup.getByRole('searchbox', {name: '查找文件'});
  await query.fill('跨月经营复盘');
  await lookup.locator('mark').filter({hasText:'跨月经营复盘'}).waitFor();
  await page.screenshot({path: path.join(out, 'workspace-file-search.png')});
  await query.press('Enter');
  await body.waitFor();
  await page.waitForFunction(() => {
    const input = document.querySelector('.file-editor-body');
    return input?.value.slice(input.selectionStart, input.selectionEnd) === '跨月经营复盘';
  });
  await title.waitFor();
  await page.keyboard.press('Control+k');
  await lookup.waitFor();
  await page.keyboard.press('Escape');
  await lookup.waitFor({state:'hidden'});
  assert.equal(await body.isVisible(), true, '收起查找后继续编辑当前文件');
  await page.getByLabel('文件操作', {exact: true}).click();
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.getByRole('button', {name: '复制文件链接', exact: true}).click();
  await page.getByText('文件链接已复制', {exact: true}).waitFor();
  const link = await page.evaluate(() => navigator.clipboard.readText());
  assert.equal(new URL(link).searchParams.get('file'), file.id);
  const location = base + '/file-locations/' + file.id;
  const record = base + '/items/' + file.id;
  const current = (await request(page, 'GET', location)).body;
  const renamed = await request(page, 'PATCH', record, {version: current.version, data: {name: '移名验收稿'}});
  assert.equal(renamed.status, 200);
  await page.goto(link);
  await page.waitForFunction(() => document.querySelector('.file-editor-title')?.value === '移名验收稿');
  await page.reload();
  await page.waitForFunction(() => document.querySelector('.file-editor-title')?.value === '移名验收稿');
  assert.equal((await request(other, 'GET', location)).status, 404);
  const trashed = await request(page, 'DELETE', record + '?version=' + renamed.body.version);
  assert.equal(trashed.status, 200);
  await page.reload();
  await page.getByText('文件不存在、已回收或当前不可访问。', {exact:true}).waitFor();
  assert.equal(await title.isVisible(), false);
  const restore = await request(page, 'POST', record + '/restore?version=' + trashed.body.version);
  assert.equal(restore.status, 200);

  const org = await request(page, 'POST', '/v1/people/orgs', {
    request_id: 'discovery-browser-org',
    profile: {name: '百溪数据有限公司', summary: '主人此前记录的签约主体'},
  });
  assert.equal(org.status, 201);
  const name = '上下文验收稿';
  const note = await createNamedFile(name, null, '📎 百溪数据公司明天确认价格，好像仍需核实。');
  const tree = page.locator('#workspace-file-tree');
  await tree.getByRole('button', {name, exact: true}).click();
  await body.waitFor();
  await page.getByRole('button', {name:'上下文', exact:true}).click();
  const hints = page.getByRole('region', {name:'上下文提示'});
  await hints.getByText('主人此前记录的签约主体', {exact:true}).waitFor();
  await hints.getByRole('button', {name:'补上日期', exact:true}).waitFor();
  await page.screenshot({path: path.join(out, 'workspace-file-context.png')});
  await hints.getByRole('button', {name:'关联 百溪数据有限公司', exact:true}).click();
  await page.locator('#file-editor-status').getByText('已保存', {exact:true}).waitFor();
  const after = (await request(page, 'GET', base + '/file-locations/' + note.id)).body;
  assert.equal(after.data.references[0].id, org.body.id);
  await body.evaluate(input => {
    const position = input.value.indexOf('@百溪') + 1;
    input.setSelectionRange(position, position);
  });
  await body.press('Alt+Enter');
  const card = page.getByLabel('引用详情', {exact:true});
  await card.getByText('百溪数据有限公司', {exact:true}).waitFor();
  await card.getByRole('button', {name:'被引用', exact:true}).click();
  const backlinks = page.getByRole('dialog', {name:'被引用', exact:true});
  await backlinks.getByText('@百溪数据公司', {exact:true}).waitFor();
  await page.screenshot({path: path.join(out, 'workspace-file-backlinks.png')});
  await backlinks.getByRole('button').filter({hasText:name}).click();
  await page.waitForFunction(() => {
    const input = document.querySelector('.file-editor-body');
    return input?.value.slice(input.selectionStart,input.selectionEnd)==='@百溪数据公司';
  });
  await page.locator('#new-session-btn').click();
  await page.locator('#workspace-window').waitFor({state:'hidden'});
  await page.locator('#message').waitFor();
  await module('file');
};
