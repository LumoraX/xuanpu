// 写作恢复走真实浏览器、文件权限和版本接口。
const assert=require('node:assert/strict');
const path=require('node:path');

function writingControls(page) {
  const body=page.getByLabel('文件正文',{exact:true});
  const title=page.getByLabel('文件标题',{exact:true});
  const command=page.getByLabel('文件命令',{exact:true});
  const saved=page.locator('#file-editor-status').filter({hasText:/^已保存$/});
  const menu=page.getByLabel('文件操作',{exact:true});
  const select=async(start,end=start)=>{
    await body.focus();
    await body.evaluate((field,[start,end])=>field.setSelectionRange(start,end),[start,end]);
  };
  const action=async(name,start,end=start)=>{
    await select(start,end);
    await body.press('/');
    await command.getByRole('button',{name,exact:true}).click();
  };
  return {body,title,select,saved,menu,action};
}

async function checkFormatting(page,out,controls) {
  const {body,saved,menu,action}=controls;
  await body.fill('会议主题\n事项一\n网页');
  await action('一级标题',0);
  await action('项目符号列表','# 会议主题\n'.length);
  const text=await body.inputValue();
  await action('插入链接',text.indexOf('网页'),text.length);
  const linkForm=page.getByRole('form',{name:'插入链接',exact:true});
  await linkForm.getByLabel('链接地址',{exact:true}).fill('https://example.test/report');
  await linkForm.getByRole('button',{name:'插入链接',exact:true}).click();
  await saved.waitFor();
  await page.locator('.file-writing-outline summary').click();
  await page.getByRole('navigation',{name:'文件目录'}).getByRole('button',{name:'会议主题',exact:true}).click();
  assert.equal(await body.evaluate(field=>field.value.slice(field.selectionStart,field.selectionEnd)),'会议主题');
  await menu.click();
  await page.getByRole('button',{name:'预览',exact:true}).click();
  const preview=page.locator('#workspace-file-preview');
  await preview.getByRole('heading',{name:'会议主题',exact:true}).waitFor();
  assert.equal(await preview.locator('ul li').textContent(),'事项一');
  assert.equal(await preview.getByRole('link',{name:'网页'}).getAttribute('href'),'https://example.test/report');
  await page.screenshot({path:path.join(out,'workspace-file-writing-preview.png')});
  await page.getByRole('button',{name:'关闭面板',exact:true}).click();
}

async function checkAttachments(page,controls,items,child) {
  const {body,select,saved}=controls;
  await select((await body.inputValue()).length);
  await body.evaluate(field=>{
    const data=new DataTransfer();
    data.items.add(new File(['粘贴得到的附件'], '粘贴记录.txt', {type:'text/plain'}));
    field.dispatchEvent(new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true}));
  });
  await page.waitForFunction(()=>document.querySelector('.file-editor-body').value.includes('@粘贴记录.txt'));
  await saved.waitFor();

  const drop=await page.evaluateHandle(()=>{
    const data=new DataTransfer();
    data.items.add(new File(['拖入得到的附件'], '拖入记录.txt', {type:'text/plain'}));
    return data;
  });
  const bounds=await body.boundingBox();
  await body.dispatchEvent('drop',{dataTransfer:drop,clientX:bounds.x+1,clientY:bounds.y+15});
  await page.waitForFunction(()=>document.querySelector('.file-editor-body').value.includes('@拖入记录.txt'));
  await saved.waitFor();
  const all=await items('file');
  const files=all.filter(file=>file.data.parent_id===child.id);
  assert.equal(files.length,2);
  const document=all.find(file=>file.id===child.id);
  assert.deepEqual(document.data.references.map(ref=>ref.id).sort(),files.map(file=>file.id).sort());
  return document;
}

async function checkVersionRestore(page,controls,document,items,readBody) {
  const {body,saved,menu}=controls;
  const original=await body.inputValue();
  await body.fill('即将被历史正文恢复的新版本');
  await saved.waitFor();
  const current=(await items('file')).find(file=>file.id===document.id);
  await menu.click();
  await page.getByRole('button',{name:'版本记录',exact:true}).click();
  const panel=page.getByRole('region',{name:'版本记录',exact:true});
  const version='版本 '+document.data.current_revision;
  const card=panel.locator('.workspace-record').filter({has:page.getByRole('heading',{name:version,exact:true})});
  await card.getByRole('button',{name:'预览此版本',exact:true}).click();
  await card.getByRole('button',{name:'@粘贴记录.txt',exact:true}).waitFor();
  await card.getByRole('button',{name:'恢复为新版本',exact:true}).click();
  await page.waitForFunction(text=>document.querySelector('.file-editor-body')?.value===text,original);
  assert.equal(await body.inputValue(),original);
  const restored=(await items('file')).find(file=>file.id===document.id);
  assert.equal(restored.data.current_revision,current.data.current_revision+1);
  assert.deepEqual(restored.data.references,document.data.references);
  assert.equal(await readBody(restored.id),original);
  return restored;
}

async function checkRecoveredDraft(page,out,controls,file,items,module) {
  const {body,saved}=controls;
  const target='/v1/workspace/files/'+file.id+'/content';
  const fileContent=url=>url.pathname===target;
  const unsaved='网络中断时的本机草稿';
  await page.route(fileContent,route=>route.request().method()==='PUT'?route.abort('internetdisconnected'):route.continue());
  try {
    await body.fill(unsaved);
    await page.locator('#file-editor-status').filter({hasText:/保存失败/}).waitFor();
  } finally {await page.unroute(fileContent);}
  const updated=await page.evaluate(async({target,version})=>{
    const write=await fetch(target+`?version=${version}&request_id=${crypto.randomUUID()}`,{
      method:'PUT',headers:{'Content-Type':'text/plain','X-Requested-By':'xuanpu'},body:'另一个客户端已经保存',
    });
    return write.ok;
  },{target,version:file.version});
  assert(updated,'另一处保存成功');
  await page.reload();
  await module('file');
  const row=page.locator(`#workspace-file-tree .workspace-tree-row[data-file-id="${file.id}"]`);
  await row.getByRole('button',{name:file.data.name,exact:true}).click();
  assert.equal(await body.inputValue(),'另一个客户端已经保存');
  await page.getByRole('button',{name:/^恢复本机草稿/}).click();
  await page.locator('#file-editor-status').filter({hasText:/文件版本已更新/}).waitFor();
  assert.equal(await body.inputValue(),unsaved);
  await page.screenshot({path:path.join(out,'workspace-file-draft-conflict.png')});
  await page.getByRole('button',{name:'以本机草稿保存新版本',exact:true}).click();
  await saved.waitFor();
  const current=(await items('file')).find(item=>item.id===file.id);
  assert.equal(current.data.current_revision,file.data.current_revision+2);
}

async function checkFileDates(page,file,module) {
  const day=page.getByLabel('归属日期',{exact:true});
  const created=page.getByLabel('创建时间',{exact:true});
  const originalCreated=await created.getAttribute('datetime');
  assert.equal(originalCreated,new Date(file.created_at*1000).toISOString());
  assert.equal(await day.inputValue(),file.data.document_date);
  const target='2001-03-21';
  const [reply]=await Promise.all([
    page.waitForResponse(response=>response.request().method()==='PATCH' &&
      new URL(response.url()).pathname==='/v1/workspace/items/'+file.id),
    day.fill(target),
  ]);
  assert(reply.ok(),'归属日期应保存成功');
  const updated=await reply.json();
  assert.equal(updated.data.current_revision,file.data.current_revision);
  await page.reload();
  await module('file');
  const filter=page.getByLabel('按归属日期筛选',{exact:true});
  await filter.fill(target);
  const row=page.locator(`#workspace-content [data-file-id="${file.id}"]`);
  await row.getByRole('button',{name:'编辑文件',exact:true}).click();
  assert.equal(await day.inputValue(),target);
  assert.equal(await created.getAttribute('datetime'),originalCreated);
}

module.exports=async function checkWorkspaceFileWriting(page,out,{items,createNamedFile,readBody,module}) {
  await module('file');
  const parent=await createNamedFile('写作恢复验收',null,'上级正文');
  const tree=page.locator('#workspace-file-tree');
  const row=tree.locator(`.workspace-tree-row[data-file-id="${parent.id}"]`);
  await row.hover();
  await row.getByRole('button',{name:'在 写作恢复验收 下新建子文件',exact:true}).click();
  const controls=writingControls(page);
  await controls.title.fill('写作子文件');
  await checkFormatting(page,out,controls);
  const child=(await items('file')).find(item=>item.data.name==='写作子文件');
  assert.equal(child.data.parent_id,parent.id);
  const document=await checkAttachments(page,controls,items,child);
  const restored=await checkVersionRestore(page,controls,document,items,readBody);
  await checkRecoveredDraft(page,out,controls,restored,items,module);
  const current=(await items('file')).find(file=>file.id===child.id);
  await checkFileDates(page,current,module);
  // 重开时子文件能从树直接打开，上级展开状态随页面刷新保留。
  assert(await tree.getByRole('button',{name:'折叠 写作恢复验收',exact:true}).isVisible());
  await module('file');
};
