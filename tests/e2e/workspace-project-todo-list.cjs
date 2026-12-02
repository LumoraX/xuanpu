// 验收文件内项目清单和「我的待办」使用同一条待办记录。
const assert = require('node:assert/strict');
const path = require('node:path');

const fileName = '项目待办清单浏览器验收';
const projectTitle = '采购联调项目';
const renamedProject = '采购联调项目新版名称';
const todoTitle = '汇总首批采购报价';
const otherTodoTitle = '审阅独立项目需求';

function workspaceRequest(page, endpoint, method = 'GET', data = null) {
  return page.evaluate(async ({endpoint, method, data}) => {
    const response = await fetch(endpoint, {
      method,
      headers: {'Content-Type': 'application/json', 'X-Requested-By': 'xuanpu'},
      ...(data === null ? {} : {body: JSON.stringify(data)}),
    });
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  }, {endpoint, method, data});
}

function createRecord(page, kind, data) {
  return workspaceRequest(page, '/v1/workspace/items', 'POST', {kind, data, request_id: `project-list-journey-${kind}-${data.title}`});
}

async function openFile(page, selectModule, file) {
  await selectModule('file');
  await page.locator(`.workspace-tree-row[data-file-id="${file.id}"] .workspace-tree-name`).click();
  await page.waitForFunction(name => document.querySelector('[aria-label="文件标题"]')?.value === name, fileName);
}

async function insertChecklist(page, body, project) {
  await body.evaluate(input => {
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });
  await body.press('/');
  await page.getByRole('group', {name: '文件命令', exact: true})
    .getByRole('button', {name: '插入项目待办清单', exact: true}).click();
  const form = page.getByRole('form', {name: '添加项目待办清单', exact: true});
  await form.getByLabel('项目', {exact: true}).selectOption(project.id);
  await form.getByRole('button', {name: '插入清单', exact: true}).click();
}

async function checkSameFileTodo(page, body, file, checklist) {
  const title = '按文件进展复核报价';
  await body.evaluate(input => {
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });
  await body.press('/');
  await page.getByRole('group', {name: '文件命令', exact: true})
    .getByRole('button', {name: '新建待办', exact: true}).click();
  const form = page.getByRole('form', {name: '新建待办', exact: true});
  await form.getByLabel('待办标题', {exact: true}).fill(title);
  await form.getByLabel('说明与关联', {exact: true}).press('@');
  await page.keyboard.insertText(projectTitle);
  await page.getByRole('listbox', {name: '引用对象'}).getByRole('option', {name: new RegExp(`事项.*${projectTitle}`)}).click();
  const [saved] = await Promise.all([
    page.waitForResponse(response =>
      new URL(response.url()).pathname === `/v1/workspace/files/${file.id}/todos` && response.request().method() === 'POST'),
    form.getByRole('button', {name: '保存待办', exact: true}).click(),
  ]);
  assert(saved.ok(), await saved.text());
  const todo = await saved.json();
  const fileTodo = page.getByRole('region', {name: '文件待办', exact: true}).locator(`[data-todo-id="${todo.id}"]`);
  const embedded = checklist.locator(`[data-project-todo-id="${todo.id}"]`);
  const pending = embedded.getByRole('checkbox', {name: `完成待办 ${title}`, exact: true});
  const completed = embedded.getByRole('checkbox', {name: `重新打开待办 ${title}`, exact: true});
  await pending.waitFor({timeout: 5000});
  await fileTodo.getByText('管家正在补充…', {exact: true}).waitFor({state: 'hidden'});
  await fileTodo.getByRole('button', {name: '完成', exact: true}).click();
  await completed.waitFor({timeout: 5000});
  assert.equal(await completed.isChecked(), true);
  await completed.click();
  await fileTodo.getByText('待完成', {exact: true}).waitFor({timeout: 5000});
  await pending.waitFor({timeout: 5000});
  assert.equal(await pending.isChecked(), false);
  return todo;
}

module.exports = async function checkProjectTodoList(page, other, out, fixtures) {
  const {createNamedFile, items, module: selectModule, readBody} = fixtures;
  const project = await createRecord(page, 'matter', {title: projectTitle});
  const otherProject = await createRecord(page, 'matter', {title: '异步验收其他项目'});
  const todo = await createRecord(page, 'todo', {title: todoTitle, matter_id: project.id});
  const unrelated = await createRecord(page, 'todo', {title: otherTodoTitle, matter_id: otherProject.id});
  await selectModule('file');
  const file = await createNamedFile(fileName, null, '采购进展记录\n');
  await openFile(page, selectModule, file);
  const body = page.getByLabel('文件正文', {exact: true});
  const draft = '采购进展记录\n新增一行说明，嵌入清单需要保留正文。\n';
  const checklist = page.getByRole('region', {name: '项目待办清单', exact: true});
  const taskRow = checklist.locator(`[data-project-todo-id="${todo.id}"]`);
  const taskStatus = taskRow.getByRole('checkbox', {name: `完成待办 ${todoTitle}`, exact: true});
  const closedTaskStatus = taskRow.getByRole('checkbox', {name: `重新打开待办 ${todoTitle}`, exact: true});
  const endpoint = `/v1/workspace/files/${file.id}/todo-lists`;
  await body.fill(draft);
  await insertChecklist(page, body, project);
  await checklist.getByRole('heading', {name: projectTitle, exact: true}).waitFor();
  await taskStatus.waitFor();
  assert.equal(await taskStatus.isChecked(), false);
  assert.equal(await checklist.getByText(otherTodoTitle, {exact: true}).count(), 0);
  assert.equal(await readBody(file.id), draft, '嵌入项目清单应保留编辑中的正文');
  assert.equal(await other.evaluate(async endpoint => (await fetch(endpoint)).status, endpoint), 404);
  assert.equal(await other.evaluate(async ({endpoint, matterId, version}) => (await fetch(`${endpoint}/${matterId}?version=${version}`, {
    method: 'PUT', headers: {'X-Requested-By': 'xuanpu'},
  })).status, {endpoint, matterId: project.id, version: file.version}), 404);
  await checklist.scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(out, 'workspace-file-project-todo-list.png')});
  const fromFile = await checkSameFileTodo(page, body, file, checklist);

  // 文件中的复选框更新已有待办，随后在「我的待办」重新打开。
  const patchTodo = page.waitForResponse(response =>
    new URL(response.url()).pathname === `/v1/workspace/items/${todo.id}` && response.request().method() === 'PATCH');
  await taskStatus.click();
  const completed = await patchTodo;
  assert(completed.ok(), await completed.text());
  assert.deepEqual(completed.request().postDataJSON().data, {status: 'done'});
  await closedTaskStatus.waitFor();
  assert.equal(await closedTaskStatus.isChecked(), true);
  await selectModule('todo');
  const task = page.locator('#workspace-content .workspace-record').filter({hasText: todoTitle});
  await task.getByText('已完成', {exact: true}).waitFor();
  assert.deepEqual((await items('todo')).filter(item => item.data.title === todoTitle).map(item => [item.id, item.data.status]), [[todo.id, 'done']]);
  await task.getByRole('button', {name: '重新打开', exact: true}).click();
  await task.getByText('待完成', {exact: true}).waitFor();

  // 后来新增的待办由事项关系决定显示，另一事项的待办始终不进入此清单。
  const newTitle = '确认采购到货时间';
  const later = await createRecord(page, 'todo', {title: newTitle, matter_id: project.id});
  const newUnrelated = '本次新增的其他项目待办';
  await createRecord(page, 'todo', {title: newUnrelated, matter_id: otherProject.id});
  await workspaceRequest(page, `/v1/workspace/items/${project.id}`, 'PATCH', {
    version: project.version, data: {title: renamedProject},
  });
  await openFile(page, selectModule, file);
  await checklist.getByRole('heading', {name: renamedProject, exact: true}).waitFor();
  await checklist.getByRole('checkbox', {name: `完成待办 ${newTitle}`, exact: true}).waitFor();
  await taskStatus.waitFor();
  assert.equal(await taskStatus.isChecked(), false);
  assert.equal(await checklist.getByText(newUnrelated, {exact: true}).count(), 0);

  // 在工作区之外修改同一任务，回到已打开的文件即可看见新状态。
  const current = (await items('todo')).find(item => item.id === todo.id);
  await workspaceRequest(page, `/v1/workspace/items/${todo.id}`, 'PATCH', {
    version: current.version, data: {status: 'done'},
  });
  await page.bringToFront();
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await closedTaskStatus.waitFor();
  assert.equal(await closedTaskStatus.isChecked(), true);

  await page.reload();
  await openFile(page, selectModule, file);
  await checklist.getByRole('heading', {name: renamedProject, exact: true}).waitFor();
  await checklist.getByRole('button', {name: '移除清单', exact: true}).click();
  await checklist.waitFor({state: 'hidden'});
  assert.deepEqual((await workspaceRequest(page, endpoint)).items, []);
  assert.equal(await readBody(file.id), draft, '移除清单不改动正文');
  const remaining = await items('todo');
  for (const expected of [todo, later, unrelated, fromFile]) assert(remaining.some(item => item.id === expected.id), '移除清单不删除待办');
};
