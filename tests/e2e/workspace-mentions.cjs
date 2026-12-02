// 在浏览器内验收正文引用及其对应的个人工作台对象。
const assert = require('node:assert/strict');
const path = require('node:path');

function editorActions(page, source) {
  const body = page.getByLabel('文件正文', {exact: true});
  const title = page.getByLabel('文件标题', {exact: true});
  const fileNav = page.locator('#workspace-nav [data-workspace="file"]');
  const picker = page.getByRole('listbox', {name: '引用对象'});
  const menu = page.getByLabel('文件操作', {exact: true});
  const saved = page.locator('#file-editor-status').filter({hasText: /^已保存$/});
  const waitForTitle = name => page.waitForFunction(expected =>
    document.querySelector('[aria-label="文件标题"]')?.value === expected, name);
  const openFile = async item => {
    await page.locator(`.workspace-tree-row[data-file-id="${item.id}"] .workspace-tree-name`).click();
    await waitForTitle(item.data.name);
  };
  const returnToSource = async () => {
    if (!await fileNav.isVisible()) await page.locator('#tabs [data-tab="sessions"]').click();
    await fileNav.click();
    await openFile(source);
  };
  const readItem = id => page.evaluate(async id => {
    const response = await fetch('/v1/workspace/items/' + encodeURIComponent(id));
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  }, id);
  const savedReferences = async () => (await readItem(source.id)).data.references || [];
  const append = async text => {
    await body.focus();
    await body.evaluate(input => input.setSelectionRange(input.value.length, input.value.length));
    await page.keyboard.insertText(text);
  };
  const search = async query => {
    await body.press('@');
    await page.keyboard.insertText(query);
  };
  const openReferencePanel = async () => {
    await menu.click();
    await page.getByRole('button', {name: '引用对象', exact: true}).click();
    return page.getByRole('region', {name: '引用对象'});
  };
  return {body, title, picker, saved, waitForTitle, returnToSource, readItem, savedReferences, append, search, openReferencePanel};
}

async function createMentionFixtures(page, other, createNamedFile) {
  const targetName = '周报整理';
  const target = await createNamedFile(targetName, null, '引用目标正文');
  const source = await createNamedFile('对象引用验收记录', null, '');
  const org = await page.evaluate(async () => {
    const response = await fetch('/v1/people/orgs', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Requested-By': 'xuanpu'},
      body: JSON.stringify({
        request_id: crypto.randomUUID(),
        profile: {name: '鼎天司科技有限公司', aliases: ['鼎天司'], city: '上海'},
      }),
    });
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  });

  // 同名记录需要按对象类型、完成状态和主人区分。
  const createTodo = (tab, status, description) => tab.evaluate(async data => {
    const response = await fetch('/v1/workspace/items', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Requested-By': 'xuanpu'},
      body: JSON.stringify({kind: 'todo', request_id: crypto.randomUUID(), data}),
    });
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  }, {title: targetName, status, description});
  const todo = await createTodo(page, 'done', '已经交付周报');
  await createTodo(page, 'open', '等校对完再交周报');
  await createTodo(other, 'done', '另一位主人的待办');
  await other.evaluate(async name => {
    const query = new URLSearchParams({name, request_id: crypto.randomUUID()});
    const response = await fetch('/v1/workspace/files?' + query, {
      method: 'POST',
      headers: {'Content-Type': 'text/plain', 'X-Requested-By': 'xuanpu'},
      body: '另一位主人的同名文件',
    });
    if (!response.ok) throw new Error(await response.text());
  }, targetName);
  return {target, source, org, todo};
}

async function selectMentions(page, out, editor) {
  const {body, picker, saved, append, search} = editor;
  await body.fill('📎 下次跟进写邮件给 qa');
  await body.press('@');
  await page.keyboard.insertText('company.test');
  assert.equal(await picker.isVisible(), false, '邮件地址中的 @ 保持普通字符');
  await append('\n资料：');
  await search('周报整理');
  const fileOption = picker.getByRole('option', {name: /文件.*周报整理/});
  await fileOption.waitFor();
  assert.equal(await fileOption.count(), 1, '候选只显示本人的同名文件');
  await picker.getByRole('option', {name: /事项.*周报整理/}).waitFor();
  await page.screenshot({path: path.join(out, 'workspace-mention-picker.png')});
  await body.press('ArrowDown');
  await body.press('Enter');
  await picker.waitFor({state: 'hidden'});

  await append('\n联系人：');
  await body.press('@');
  const keyboard = await page.context().newCDPSession(page);
  try {
    await keyboard.send('Input.imeSetComposition', {text: 'wangzong', selectionStart: 8, selectionEnd: 8});
    await keyboard.send('Input.imeSetComposition', {text: '王总', selectionStart: 2, selectionEnd: 2});
    await keyboard.send('Input.insertText', {text: '王总'});
  } finally {
    await keyboard.detach();
  }
  const choosePerson = picker.getByRole('option', {name: /王总.*甲公司/});
  await choosePerson.waitFor();
  assert(await picker.getByRole('option', {name: /王总.*乙公司/}).isVisible(), '候选需要区分同名人物');
  await page.screenshot({path: path.join(out, 'workspace-mention-people.png')});
  await choosePerson.click();
  await append('\n相关公司＠鼎天司');
  await picker.getByRole('option', {name: /组织.*鼎天司科技有限公司/}).click();
  await append('\n所属事项：');
  await search('周报');
  await picker.getByRole('option', {name: /事项.*周报整理/}).click();
  await append('\n关联待办：');
  await search('周报整理');
  const todoOptions = picker.getByRole('option', {name: /^待办.*周报整理/});
  const done = todoOptions.filter({hasText: '已完成'});
  await done.waitFor();
  assert.equal(await todoOptions.count(), 2, '待办候选只显示本人记录');
  assert(await todoOptions.filter({hasText: '待完成'}).isVisible(), '用完成状态区分同名待办');
  await page.screenshot({path: path.join(out, 'workspace-mention-todo.png')});
  await done.click();
  await append('\n原样写入：');
  await search('未知对象');
  await picker.waitFor();
  await body.press('Escape');
  await picker.waitFor({state: 'hidden'});
  await saved.waitFor();

  const text = await body.inputValue();
  assert(text.includes('qa@company.test'));
  assert(text.includes('@未知对象'), 'Esc 关闭后保留普通正文');
  return text;
}

async function followMentions(page, out, editor, targetName, expected) {
  const {body, title, saved, waitForTitle, returnToSource, savedReferences, openReferencePanel} = editor;
  const renamedTarget = '改名后的引用验收资料';
  // 刷新后从引用打开对象。文件改名后，同一引用继续指向原对象。
  await page.reload();
  await returnToSource();
  await page.getByLabel('文件操作', {exact: true}).click();
  await page.getByRole('button', {name: '预览', exact: true}).click();
  await page.locator('#workspace-file-preview').getByRole('button', {name: '@' + targetName, exact: true}).first().waitFor();
  await page.getByRole('button', {name: '关闭面板', exact: true}).click();
  let references = await openReferencePanel();
  await references.getByRole('listitem').filter({hasText: /^文件/}).getByRole('button', {name: targetName, exact: true}).click();
  await waitForTitle(targetName);
  assert.equal(await body.inputValue(), '引用目标正文');
  await title.fill(renamedTarget);
  await saved.waitFor();
  await returnToSource();
  references = await openReferencePanel();
  await references.getByRole('button', {name: renamedTarget, exact: true}).waitFor();
  assert.deepEqual(await savedReferences(), expected, '改名后引用仍指向原对象');
  await page.screenshot({path: path.join(out, 'workspace-mention-references.png')});
  await references.getByRole('button', {name: '王总', exact: true}).click();
  await page.locator('#people-detail').getByText('公司/职位：甲公司 · 项目负责人', {exact: true}).waitFor();
  await page.locator('#close-people').click();
  await returnToSource();
  references = await openReferencePanel();
  await references.getByRole('button', {name: '鼎天司科技有限公司', exact: true}).click();
  await page.locator('#people-detail').getByRole('heading', {name: '鼎天司科技有限公司', exact: true}).waitFor();
  await page.locator('#close-people').click();
  await returnToSource();
  references = await openReferencePanel();
  await references.getByRole('listitem').filter({hasText: /^事项/}).getByRole('button', {name: '周报整理', exact: true}).click();
  await page.locator('#workspace-content').getByText('把资料和工作放在一起', {exact: true}).waitFor();
  await returnToSource();
  references = await openReferencePanel();
  await references.getByRole('listitem').filter({hasText: /^待办/}).getByRole('button', {name: '周报整理', exact: true}).click();
  await page.getByRole('button', {name: '返回待办', exact: true}).waitFor();
  const cards = page.locator('#workspace-content .workspace-record');
  const todo = cards.filter({hasText: '已经交付周报'});
  await todo.getByRole('heading', {name: '周报整理', exact: true}).waitFor();
  await todo.getByText('已完成', {exact: true}).waitFor();
  assert.equal(await cards.count(), 1, '引用直接打开选中的待办详情');
  assert(await todo.evaluate(card => card === document.activeElement), '打开后聚焦选中的待办');
  await page.screenshot({path: path.join(out, 'workspace-mention-todo-detail.png')});
}

async function textDropPoint(body, offset) {
  return body.evaluate((input, offset) => {
    // 验收正文的各行都短于编辑区宽度，以当前浏览器字体量出原生拖放坐标。
    const before = input.value.slice(0, offset).split('\n');
    const style = getComputedStyle(input);
    const canvas = document.createElement('canvas').getContext('2d');
    canvas.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    return {
      x: parseFloat(style.paddingLeft) + canvas.measureText(before.at(-1)).width,
      y: parseFloat(style.paddingTop) + (before.length - 0.5) * parseFloat(style.lineHeight),
    };
  }, offset);
}

async function dragFileOverBody(page, out, row, body, offset) {
  await row.scrollIntoViewIfNeeded();
  const origin = await row.boundingBox();
  const destination = await body.boundingBox();
  assert(origin && destination, '文件树行和正文应同时可见');
  const {x, y} = await textDropPoint(body, offset);
  const startX = origin.x + origin.width / 2;
  const startY = origin.y + origin.height / 2;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  try {
    await page.mouse.move(startX + 12, startY, {steps: 4});
    await page.mouse.move(destination.x + x - 2, destination.y + y, {steps: 8});
    await page.mouse.move(destination.x + x, destination.y + y);
    assert.notEqual(await body.evaluate(input => getComputedStyle(input).outlineStyle), 'none', '拖至正文时出现可见落点提示');
    await page.screenshot({path: path.join(out, 'workspace-file-drag-over-body.png')});
  } finally {
    await page.mouse.up();
  }
  assert.equal(await body.evaluate(input => input.classList.contains('file-reference-drop-active')), false);
}

async function checkDraggedFileReference(page, out, {createNamedFile, readBody, fileAction}, secondTargetId) {
  const prefix = '原始记录 📎\n请参阅： ';
  const suffix = ' 核验结论\n原样结尾';
  const source = await createNamedFile('文件拖拽引用验收', null, prefix + suffix);
  const card = page.locator(`.workspace-record[data-file-id="${source.id}"]`);
  await fileAction(card, '打开子文件');
  await page.locator('#workspace-toolbar').getByRole('button', {name: '新建子文件', exact: true}).waitFor();
  const targetText = '原始资料只在原文件里';
  const target = await createNamedFile('拖入的参考资料', source.id, targetText);
  const {body, picker, saved, waitForTitle, returnToSource, readItem, savedReferences} = editorActions(page, source);
  await returnToSource();
  const tree = page.locator('#workspace-file-tree');
  const expand = tree.getByRole('button', {name: `展开 ${source.data.name}`, exact: true});
  if (await expand.isVisible()) await expand.click();
  const rowFor = id => tree.locator(`.workspace-tree-row[data-file-id="${id}"]`);
  const row = rowFor(target.id);
  await row.waitFor();
  await body.focus();
  await body.evaluate(input => input.setSelectionRange(0, 0));
  const label = '@' + target.data.name;
  const expected = [{kind: 'file', id: target.id, start: prefix.length, end: prefix.length + label.length}];

  // 把实际树行拖放到第二行中间，原先的光标在文首。
  await dragFileOverBody(page, out, row, body, prefix.length);
  assert.equal(await body.inputValue(), prefix + label + suffix, '按释放点插入引用并保留其余正文');
  assert.equal(await picker.isVisible(), false, '拖放直接绑定对象');
  await saved.waitFor();
  assert.equal(await readBody(source.id), prefix + label + suffix);
  assert.deepEqual(await savedReferences(), expected, '保存与 @ 选择一致的文件引用和正文范围');
  const dragged = await readItem(target.id);
  assert.equal(dragged.data.parent_id, source.id, '子文件仍保留在原父文件下');
  assert.equal(dragged.version, target.version, '拖放引用不改写原文件');
  assert.equal(dragged.file_order, target.file_order, '拖放引用不改变原文件顺序');

  // 落在已有标签的末字前时，把另一引用放到标签后面，两条绑定都保留。
  const secondTarget = await readItem(secondTargetId);
  const firstEnd = expected[0].end;
  const secondLabel = '@' + secondTarget.data.name;
  const nextBody = prefix + label + ' ' + secondLabel + suffix;
  // 第二次拖放停用新光标 API，检验旧浏览器打开相同落点的兼容路径。
  await page.evaluate(() => Object.defineProperty(document, 'caretPositionFromPoint', {value: undefined, configurable: true}));
  try {
    await rowFor(secondTargetId).dragTo(body, {targetPosition: await textDropPoint(body, firstEnd - 1)});
  } finally {
    await page.evaluate(() => delete document.caretPositionFromPoint);
  }
  assert.equal(await body.inputValue(), nextBody, '拖放保留已有引用的完整标签');
  await saved.waitFor();
  assert.deepEqual(await savedReferences(), [...expected, {
    kind: 'file', id: secondTargetId, start: firstEnd + 1, end: firstEnd + 1 + secondLabel.length,
  }]);

  await page.reload();
  await returnToSource();
  assert.equal(await body.inputValue(), nextBody, '刷新后引用仍保存在正文');
  if (await expand.isVisible()) await expand.click();
  await page.getByLabel('文件操作', {exact: true}).click();
  await page.getByRole('button', {name: '预览', exact: true}).click();
  const reference = page.locator('#workspace-file-preview').getByRole('button', {name: label, exact: true});
  await reference.waitFor();
  await page.screenshot({path: path.join(out, 'workspace-file-drag-reference.png')});
  await reference.click();
  await waitForTitle(target.data.name);
  assert.equal(await body.inputValue(), targetText, '点击引用打开原文件');
  await page.locator('#workspace-nav [data-workspace="file"]').click();
}

module.exports = async function checkWorkspaceMentions(page, other, out, fixtures) {
  const {createNamedFile, readBody, matter, person} = fixtures;
  const {target, source, org, todo} = await createMentionFixtures(page, other, createNamedFile);
  const editor = editorActions(page, source);
  const {body, saved, savedReferences, returnToSource} = editor;
  await returnToSource();
  const text = await selectMentions(page, out, editor);
  assert.equal(await readBody(source.id), text, '保存的正文保留可读标签');
  let cursor = 0;
  const expected = [
    {kind: 'file', id: target.id, label: '@' + target.data.name},
    {kind: 'person', id: person.id, label: '@王总'},
    {kind: 'organization', id: org.id, label: '@鼎天司科技有限公司'},
    {kind: 'matter', id: matter.id, label: '@周报整理'},
    {kind: 'todo', id: todo.id, label: '@周报整理'},
  ].map(({label, ...ref}) => {
    const start = text.indexOf(label, cursor);
    assert(start >= 0, '正文里包含选中的引用');
    cursor = start + label.length;
    return {...ref, start, end: cursor};
  });
  assert.deepEqual(await savedReferences(), expected, '保存五种已确认对象及其正文位置');
  await followMentions(page, out, editor, target.data.name, expected);

  // 普通编辑会随正文移动引用位置。删掉一个引用时保留其他对象。
  await returnToSource();
  await body.evaluate((input, reference) => input.setSelectionRange(reference.start, reference.end), expected[0]);
  await body.press('Backspace');
  await saved.waitFor();
  const removedWidth = expected[0].end - expected[0].start;
  assert.deepEqual(await savedReferences(), expected.slice(1).map(reference => ({
    ...reference, start: reference.start - removedWidth, end: reference.end - removedWidth,
  })));
  await returnToSource();
  await page.getByRole('button', {name: '返回文件', exact: true}).click();
  await checkDraggedFileReference(page, out, fixtures, target.id);
};
