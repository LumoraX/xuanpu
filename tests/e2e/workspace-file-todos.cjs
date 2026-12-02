// 验收写作页录入待办和个人待办共用同一条记录。
const assert = require('node:assert/strict');
const path = require('node:path');

const title = '核对报价并给采购回复';
const description = '先核对供货周期，再整理差异。';
const start = '2026-12-08T09:00';
const end = '2026-12-08T10:30';
const sourceParagraph = '采购复核后联系🧪供应商。';
const draft = '📌 下次报价资料\n' + sourceParagraph + '\n后续报价会参考本周记录。\n' + sourceParagraph + '\n';
const anchorStart = draft.indexOf(sourceParagraph);
const anchorEnd = anchorStart + sourceParagraph.length;

function entries(page, file) {
  return page.evaluate(async id => {
    const response = await fetch(`/v1/workspace/files/${id}/todos`);
    if (!response.ok) throw new Error(await response.text());
    return (await response.json()).items;
  }, file.id);
}

async function openFile(page, module, file) {
  await module('file');
  await page.locator(`.workspace-tree-row[data-file-id="${file.id}"] .workspace-tree-name`).click();
  await page.waitForFunction(name => document.querySelector('[aria-label="文件标题"]')?.value === name, file.data.name);
}

async function chooseContext(page, field, query, name) {
  await field.evaluate(input => {
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });
  await field.press('@');
  await page.keyboard.insertText(query);
  await page.getByRole('listbox', {name: '引用对象'}).getByRole('option', {name}).click();
}

function paragraphTodo(page, todo) {
  return page.getByRole('region', {name: '段落待办'}).locator(`[data-todo-id="${todo.id}"]`);
}

async function saveFileTodo(page, out, form, file) {
  const writePath = `/v1/workspace/files/${file.id}/todos`;
  const writeRoute = '**' + writePath;
  const isWrite = response => new URL(response.url()).pathname === writePath && response.request().method() === 'POST';
  let original;
  const loseFirstReply = async route => {
    if (route.request().method() !== 'POST' || original) return route.continue();
    const response = await route.fetch();
    assert(response.ok(), await response.text());
    original = await response.json();
    await route.fulfill({status: 503, json: {error: {message: '测试：待办已保存，回执未到达'}}});
  };
  await page.route(writeRoute, loseFirstReply);

  // 故意延后管家请求，确认写作页可以先使用已保存的待办。
  let release;
  const resume = new Promise(resolve => {release = resolve;});
  const enrichmentRequests = [];
  let settle;
  const resumed = new Promise(resolve => {settle = resolve;});
  await page.route('**/v1/assistant/messages', async route => {
    enrichmentRequests.push(route.request());
    await resume;
    try {
      await route.continue();
      settle(null);
    } catch (error) {
      settle(error);
    }
  }, {times: 1});
  const save = form.getByRole('button', {name: '保存待办', exact: true});
  try {
    const [lost] = await Promise.all([page.waitForResponse(isWrite), save.click()]);
    assert.equal(lost.status(), 503);
    await form.getByText('未收到保存结果。再次保存可核对原提交。', {exact: true}).waitFor();
    assert.deepEqual((await entries(page, file)).map(item => item.id), [original.id]);
    assert.equal(enrichmentRequests.length, 0, '等待保存回执期间不重复触发补充');

    const [response, enrichment] = await Promise.all([
      page.waitForResponse(isWrite),
      page.waitForRequest(request => new URL(request.url()).pathname === '/v1/assistant/messages' && request.method() === 'POST' && request.postDataJSON()?.todo_enrichment_id),
      save.click(),
    ]);
    assert(response.ok(), await response.text());
    assert.deepEqual(response.request().postDataJSON(), lost.request().postDataJSON(), '重试沿用原请求标识与待办内容');
    const todo = await response.json();
    assert.equal(todo.id, original.id, '重试返回初次保存的待办');
    assert.equal(enrichment.postDataJSON().todo_enrichment_id, todo.id, '管家补充原待办的上下文');
    await page.getByRole('region', {name: '文件待办'}).getByRole('button', {name: title, exact: true}).waitFor();
    await page.screenshot({path: path.join(out, 'workspace-file-todo-saved.png')});
    return todo;
  } finally {
    release();
    const intercepted = enrichmentRequests[0];
    if (intercepted) {
      const failed = await resumed;
      if (failed) throw failed;
      assert(await intercepted.response(), '管家请求应走到响应阶段再刷新工作台');
    }
    await page.unroute(writeRoute, loseFirstReply);
  }
}

async function createFileTodo(page, out, body, file) {
  await body.evaluate((input, [start, end]) => {
    input.focus();
    input.setSelectionRange(start, end);
  }, [anchorStart, anchorEnd]);
  await page.keyboard.press('/');
  await page.getByRole('group', {name: '文件命令'}).getByRole('button', {name: '新建待办', exact: true}).click();
  const form = page.getByRole('form', {name: '新建待办'});
  const titleInput = form.getByLabel('待办标题', {exact: true});
  assert.equal(await titleInput.inputValue(), sourceParagraph, '用选中段落预填待办标题');
  await titleInput.fill(title);
  const context = form.getByLabel('说明与关联', {exact: true});
  await context.fill(description + '\n');
  await chooseContext(page, context, '王总', /人物.*王总.*甲公司/);
  await chooseContext(page, context, '周报整理', /事项.*周报整理/);
  await form.getByLabel('开始时间', {exact: true}).fill(start);
  await form.getByLabel('结束时间', {exact: true}).fill(end);
  await page.screenshot({path: path.join(out, 'workspace-file-todo-compose.png')});
  return saveFileTodo(page, out, form, file);
}

module.exports = async function checkFileTodos(page, other, out, fixtures) {
  const {createNamedFile, items, module, matter, person, readBody} = fixtures;
  await module('file');
  const file = await createNamedFile('文内待办验收记录', null, '下次报价资料');
  await openFile(page, module, file);
  const body = page.getByLabel('文件正文', {exact: true});
  await body.fill(draft);
  const todo = await createFileTodo(page, out, body, file);
  const savedFile = (await items('file')).find(record => record.id === file.id);
  const times = await page.evaluate(values => values.map(value => new Date(value).getTime() / 1000), [start, end]);
  assert.equal(todo.kind, 'todo');
  assert.equal(todo.data.title, title);
  assert(todo.data.description.startsWith(description), '保留主人输入的原始说明');
  assert.deepEqual(todo.data.person_ids, [person.id]);
  assert.equal(todo.data.matter_id, matter.id);
  assert.equal(todo.data.start_at, times[0]);
  assert.equal(todo.data.due_at, times[1]);
  assert.equal(todo.data.source_file_id, file.id);
  assert.equal(todo.data.source_file_revision, savedFile.data.current_revision);
  assert.deepEqual(todo.data.source_anchor, {start: anchorStart, end: anchorEnd, quote: sourceParagraph, origin_unique: false}, '保存字段以含表情符号的正文 UTF-16 位置定位');
  assert.equal(await readBody(file.id), draft, '待办链接到写作页中最新的原始正文');
  assert.equal(await other.evaluate(async id => (await fetch(`/v1/workspace/files/${id}/todos`)).status, file.id), 404);

  const linked = page.getByRole('region', {name: '文件待办'});
  await linked.getByText(title, {exact: true}).waitFor();
  await page.reload();
  await openFile(page, module, file);
  await linked.getByText(title, {exact: true}).waitFor();
  assert.deepEqual((await entries(page, file)).map(item => item.id), [todo.id], '刷新后仍为同一待办');

  const paragraph = paragraphTodo(page, todo);
  const complete = paragraph.getByRole('checkbox', {name: `完成待办 ${title}`, exact: true});
  await complete.waitFor();
  assert.equal(await complete.isChecked(), false);
  await page.screenshot({path: path.join(out, 'workspace-paragraph-todo.png')});
  const updated = page.waitForResponse(response => new URL(response.url()).pathname === `/v1/workspace/items/${todo.id}` && response.request().method() === 'PATCH');
  await complete.click();
  const completed = await updated;
  assert(completed.ok(), await completed.text());
  assert.deepEqual(completed.request().postDataJSON().data, {status: 'done'});
  const reopen = paragraph.getByRole('checkbox', {name: `重新打开待办 ${title}`, exact: true});
  await reopen.waitFor();
  assert(await reopen.isChecked(), '就地勾选后显示为完成');

  await module('todo');
  const task = page.locator('#workspace-content .workspace-record').filter({hasText: title});
  await task.getByText('已完成', {exact: true}).waitFor();
  const tasks = (await items('todo')).filter(item => item.data.title === title);
  assert.deepEqual(tasks.map(item => [item.id, item.data.status]), [[todo.id, 'done']], '原位勾选更新同一条待办记录');
  await task.getByRole('button', {name: '重新打开', exact: true}).click();
  await task.getByText('待完成', {exact: true}).waitFor();

  const openSource = task.getByRole('button', {name: '打开来源段落', exact: true});
  await openSource.click();
  await page.waitForFunction(({start, end, quote}) => {
    const input = document.querySelector('textarea[aria-label="文件正文"]');
    return input && input === document.activeElement && input.selectionStart === start && input.selectionEnd === end && input.value.slice(start, end) === quote;
  }, {start: anchorStart, end: anchorEnd, quote: sourceParagraph});
  await complete.waitFor();
  assert.equal(await complete.isChecked(), false, '普通待办重开后反映到原位复选框');

  const changed = draft.replace(sourceParagraph, '这一段后续已重写。');
  await body.fill(changed);
  await module('todo');
  await openSource.waitFor();
  assert.equal(await readBody(file.id), changed, '离开前保存新段落');
  await openSource.click();
  const historical = page.getByRole('region', {name: '待办来源'});
  const quote = historical.locator('mark');
  await quote.waitFor();
  assert.equal(await quote.textContent(), sourceParagraph);
  await historical.getByText(`版本 ${todo.data.source_file_revision}`, {exact: false}).waitFor();
  await page.screenshot({path: path.join(out, 'workspace-paragraph-todo-history.png')});
  await page.locator('#workspace-toolbar').getByRole('button', {name: '查看当前文件', exact: true}).click();
  await body.waitFor();
  assert.equal(await body.inputValue(), changed, '查看原始段落后还能返回当前正文');
  await linked.getByText(title, {exact: true}).waitFor();
  await paragraph.waitFor({state: 'hidden'}); // 同文的另一段不能被当成来源。
  assert.deepEqual((await entries(page, file)).map(item => [item.id, item.data.status]), [[todo.id, 'open']]);
};
