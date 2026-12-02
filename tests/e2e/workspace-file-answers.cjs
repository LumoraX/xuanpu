// 从实际写作选区发起管家作业，验收文件内回答和版本定位。
const assert = require('node:assert/strict');
const path = require('node:path');

const filename = '文件问答浏览器验收';
const quote = '采购确认首批报价为 128 元。🧪';
const question = '浏览器验收：旧版报价的依据是什么？';
const answer = '原文依据是采购确认的首批报价，每件 128 元。';
const initial = '📌 项目报价纪要\n' + quote + '\n后续安排等待回复。';
const edited = initial.replace(quote, '复核后以 156 元为准。');
const start = initial.indexOf(quote);
const anchor = {start, end: start + quote.length};

function waitForFileWrite(page, file) {
  return page.waitForResponse(response =>
    new URL(response.url()).pathname === `/v1/workspace/files/${file.id}/content` &&
    response.request().method() === 'PUT');
}

function readJson(page, path) {
  return page.evaluate(async endpoint => {
    const response = await fetch(endpoint);
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  }, path);
}

async function openFile(page, selectModule, file) {
  await selectModule('file');
  await page.locator(`.workspace-tree-row[data-file-id="${file.id}"] .workspace-tree-name`).click();
  await page.waitForFunction(name => document.querySelector('[aria-label="文件标题"]')?.value === name, filename);
}

async function chooseSource(page, body) {
  await body.evaluate((input, start) => {
    input.focus();
    input.setSelectionRange(start, start);
  }, start);
  for (const _ of quote) await page.keyboard.press('Shift+ArrowRight');
  assert.deepEqual(await body.evaluate(input => ({
    start: input.selectionStart, end: input.selectionEnd,
  })), anchor, '键盘选中含表情符号的原句');
  await page.getByRole('group', {name: '选区操作', exact: true})
    .getByRole('button', {name: '问管家', exact: true}).click();
}

async function sendWithLostReceipt(page, endpoint, form, region) {
  const routePattern = '**' + endpoint;
  const sent = response => new URL(response.url()).pathname === endpoint && response.request().method() === 'POST';
  let first;
  const loseReceipt = async route => {
    if (route.request().method() !== 'POST' || first) return route.continue();
    const response = await route.fetch();
    assert(response.ok(), await response.text());
    first = await response.json();
    await route.fulfill({status: 503, json: {error: {message: '测试：问题已保存，回执未到达。'}}});
  };
  await page.route(routePattern, loseReceipt);
  try {
    const [lost] = await Promise.all([
      page.waitForResponse(sent),
      form.getByRole('button', {name: '发送给管家', exact: true}).click(),
    ]);
    assert.equal(lost.status(), 503);
    const [retry] = await Promise.all([
      page.waitForResponse(sent),
      region.getByRole('button', {name: '重试发送', exact: true}).click(),
    ]);
    assert(retry.ok(), await retry.text());
    const posted = retry.request().postDataJSON();
    assert.deepEqual(posted, lost.request().postDataJSON(), '重试使用同一个问题和冻结版本');
    const pending = await retry.json();
    assert.equal(pending.id, first.id);
    return {pending, posted};
  } finally {
    await page.unroute(routePattern, loseReceipt);
  }
}

module.exports = async function checkFileAnswers(page, other, out, fixtures) {
  const {createNamedFile, items, module: selectModule, readBody, mock} = fixtures;
  const messages = '/v1/workspace/messages?latest=true&limit=100';
  const chatBefore = await readJson(page, messages);
  await selectModule('file');
  const file = await createNamedFile(filename, null, '准备开始写作。');
  await openFile(page, selectModule, file);
  const body = page.getByLabel('文件正文', {exact: true});
  const region = page.getByRole('region', {name: '文件问答', exact: true});
  const endpoint = `/v1/workspace/files/${file.id}/answers`;
  // 发问前文件仍有待保存的正文，必须固定包含选区的版本。
  await body.fill(initial);
  await chooseSource(page, body);
  const form = page.getByRole('form', {name: '问管家', exact: true});
  await form.getByRole('textbox', {name: '你的问题', exact: true}).fill(question);
  await page.screenshot({path: path.join(out, 'workspace-file-answer-prompt.png')});

  try {
    const {pending, posted} = await sendWithLostReceipt(page, endpoint, form, region);
    assert.equal(posted.question, question);
    assert.deepEqual(posted.source_anchor, anchor);
    assert.equal(pending.state, 'pending');
    assert.equal(pending.source_anchor.quote, quote);
    assert.equal(pending.source_revision, (await items('file')).find(item => item.id === file.id).data.current_revision);
    assert.equal(await readBody(file.id), initial);
    await region.getByText('管家正在回答…', {exact: true}).waitFor();
    assert.equal(await other.evaluate(async endpoint => (await fetch(endpoint)).status, endpoint), 404);
    assert.equal(await other.evaluate(async ({endpoint, posted}) => (await fetch(endpoint, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Requested-By': 'xuanpu'},
      body: JSON.stringify(posted),
    })).status, {endpoint, posted}), 404);

    // 测试模型尚未响应，正文可继续编辑并保存。
    const put = waitForFileWrite(page, file);
    await body.fill(edited);
    assert((await put).ok());
    assert.equal(await readBody(file.id), edited);
    assert.equal((await readJson(page, endpoint)).items[0].state, 'pending');
    const release = await page.request.post(mock + '/test/file-answer/release');
    assert(release.ok(), await release.text());
    await region.getByText(answer, {exact: true}).waitFor();
    assert.equal(await body.inputValue(), edited, '模型返回后原文件草稿仍在');
    assert.deepEqual(await readJson(page, messages), chatBefore, '文件答复不会写入主对话');
    const records = (await readJson(page, endpoint)).items;
    assert.equal(records.length, 1);
    const [stored] = records;
    assert.equal(stored.id, pending.id);
    assert.equal(stored.state, 'done');
    assert.equal(stored.answer, answer);
    assert.equal(stored.source_revision, posted.source_revision);
    const counters = await page.request.get(mock + '/healthz');
    assert.equal((await counters.json()).file_answer_calls, 1, '回执丢失重试不重复调用管家');
    await page.screenshot({path: path.join(out, 'workspace-file-answer-result.png')});

    await page.reload();
    await openFile(page, selectModule, file);
    await region.getByText(answer, {exact: true}).waitFor();
    assert.equal(await body.inputValue(), edited);
    await region.getByRole('button', {name: '查看原文', exact: true}).click();
    const historical = page.getByRole('region', {name: '问答来源', exact: true});
    const quotedSource = historical.locator('mark').filter({hasText: quote});
    await quotedSource.waitFor();
    assert.equal(await quotedSource.textContent(), quote);
    await historical.getByText(`版本 ${posted.source_revision}`, {exact: false}).waitFor();
    await page.screenshot({path: path.join(out, 'workspace-file-answer-origin.png')});
    await page.getByRole('button', {name: '查看当前文件', exact: true}).click();
    await region.getByText(answer, {exact: true}).waitFor();
    await body.evaluate(input => input.setSelectionRange(input.value.length, input.value.length));
    const savedInsertion = waitForFileWrite(page, file);
    await region.getByRole('button', {name: '插入正文', exact: true}).click();
    assert((await savedInsertion).ok());
    assert.equal(await readBody(file.id), edited + '\n\n' + answer);
  } finally {
    await page.request.post(mock + '/test/file-answer/release');
  }
};
