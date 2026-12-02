// 真实个人工作站旅程：点击、上传、下载和刷新；模型仅由验收服务固定响应。
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');

async function dragTreeRow(page,source,target,targetHeightFraction=.5) {
  await source.scrollIntoViewIfNeeded();
  const origin=await source.boundingBox();
  assert(origin,'拖动文件行应可见');
  const x=origin.x+origin.width/2,y=origin.y+origin.height/2;
  await page.mouse.move(x,y);
  await page.mouse.down();
  try {
    await page.mouse.move(x+12,y,{steps:4});
    await target.scrollIntoViewIfNeeded();
    const destination=await target.boundingBox();
    assert(destination,'放置目标应可见');
    const targetX=destination.x+destination.width/2,targetY=destination.y+destination.height*targetHeightFraction;
    await page.mouse.move(targetX-2,targetY,{steps:8});
    await page.mouse.move(targetX,targetY);
  } finally {
    await page.mouse.up();
  }
}

async function checkSidebarFileTree(page,out,{project,file,items,readBody,createNamedFile}) {
  const tree=page.locator('#workspace-file-tree');
  const row=item=>tree.locator(`.workspace-tree-row[data-file-id="${item.id}"]`);
  const projectRow=row(project),fileRow=row(file);
  const expand=projectRow.getByRole('button',{name:`展开 ${project.data.name}`,exact:true});
  const collapse=projectRow.getByRole('button',{name:`折叠 ${project.data.name}`,exact:true});
  const fileData=async item=>(await items('file')).find(saved=>saved.id===item.id).data;
  const isMoveRequest=(request,item)=>request.method()==='POST' && new URL(request.url()).pathname===`/v1/workspace/items/${item.id}/move`;
  const moved=async(source,target,item,targetHeightFraction)=>{
    const [result]=await Promise.all([
      page.waitForResponse(response=>isMoveRequest(response.request(),item)),
      dragTreeRow(page,source,target,targetHeightFraction),
    ]);
    assert(result.ok(),'移动文件请求应成功');
    return result.request().postDataJSON();
  };

  const sample=await createNamedFile('侧栏拖动验收',null,'文件树正文');
  const sampleRow=row(sample);
  await projectRow.waitFor();
  if(await expand.isVisible())await expand.click();
  await fileRow.waitFor();
  await collapse.click();
  await collapse.waitFor({state:'hidden'});
  await fileRow.waitFor({state:'hidden'});
  await expand.click();
  await fileRow.waitFor();

  const invalidMoves=[];
  const track=request=>{
    if(isMoveRequest(request,project))invalidMoves.push(request);
  };
  page.on('request',track);
  try {
    await dragTreeRow(page,projectRow,fileRow);
    assert.equal((await fileData(project)).parent_id,null,'父文件不能移到自己的子文件下面');
  } finally {
    page.off('request',track);
  }
  assert.equal(invalidMoves.length,0,'循环放置不应发送移动请求');

  await moved(sampleRow,projectRow,sample);
  assert.equal((await fileData(sample)).parent_id,project.id);
  await sampleRow.waitFor();
  await collapse.click();
  await sampleRow.waitFor({state:'hidden'});
  await expand.click();
  await sampleRow.getByRole('button',{name:sample.data.name,exact:true}).click();
  const editor=page.getByLabel('文件正文',{exact:true});
  await editor.waitFor();
  assert.equal(await editor.inputValue(),'文件树正文');
  await fileRow.waitFor();
  await page.locator('#toast').waitFor({state:'hidden'});
  for(const label of ['折叠 历史资料','折叠 报价索引']) {
    const siblingBranch=tree.getByRole('button',{name:label,exact:true});
    if(await siblingBranch.isVisible())await siblingBranch.click();
  }
  await page.evaluate(()=>{
    window.scrollTo(0,0);
    document.getElementById('workspace-tree-items').scrollTop=0;
  });
  await page.screenshot({path:path.join(out,'workspace-file-tree.png')});

  const draft='文件树正文\n\n待保存的改动';
  await editor.fill(draft);
  const rootDrop=tree.getByRole('button',{name:'移动到根层级',exact:true});
  await moved(sampleRow,rootDrop,sample);
  assert.equal((await fileData(sample)).parent_id,null);
  assert.equal(await editor.inputValue(),draft,'移动正在编辑的文件后应继续写作');
  assert.equal(await readBody(sample.id),draft,'移动前保存正在编辑的正文');
  await collapse.click();
  await fileRow.waitFor({state:'hidden'});
  await sampleRow.waitFor();

  const reorder=await moved(sampleRow,projectRow,sample,.12);
  assert.equal(reorder.parent_id,null);
  assert.equal(reorder.before_id,project.id,'拖到上沿应排在目标前面');
  await page.reload();
  await page.locator('#workspace-nav [data-workspace="file"]').click();
  await sampleRow.waitFor();await projectRow.waitFor();
  const rootRows=tree.locator('#workspace-tree-items > li > .workspace-tree-row');
  const order=await rootRows.evaluateAll(rows=>rows.map(row=>row.dataset.fileId));
  assert(order.indexOf(sample.id)<order.indexOf(project.id),'刷新后应保留手动排序');
  const name=sampleRow.getByRole('button',{name:sample.data.name,exact:true});
  const [keyboardMove]=await Promise.all([
    page.waitForResponse(response=>isMoveRequest(response.request(),sample)),
    name.press('Alt+ArrowDown'),
  ]);
  assert(keyboardMove.ok(),'键盘应可调整同级顺序');
  await page.waitForFunction(([first,second])=>{
    const ids=Array.from(document.querySelectorAll('#workspace-tree-items > li > .workspace-tree-row'),row=>row.dataset.fileId);
    return ids.indexOf(first)>=0 && ids.indexOf(first)<ids.indexOf(second);
  },[project.id,sample.id]);
}

module.exports=async function workspaceJourney(page,other,out,mock) {
  await require('./composer.cjs')(page,out);
  const module=async kind=>{
    const navigation=page.locator(`#workspace-nav [data-workspace="${kind}"]`);
    await navigation.click();
    await page.locator(`#workspace-nav [data-workspace="${kind}"][aria-expanded="true"]`).waitFor();
    await page.locator('#workspace-feedback').filter({hasText:'正在加载'}).waitFor({state:'hidden'});
  };
  const save=async()=>{await page.locator('#workspace-content button[type=submit]').click();await page.locator('#workspace-content .workspace-form').waitFor({state:'hidden'});};
  const items=async(kind)=>page.evaluate(async kind=>(await (await fetch('/v1/workspace/items?kind='+kind)).json()).items,kind);
  const createFile=page.locator('#workspace-toolbar').getByRole('button',{name:/^新建(?:子)?文件$/});
  const title=page.getByLabel('文件标题',{exact:true}),body=page.getByLabel('文件正文',{exact:true});
  const saved=page.locator('#file-editor-status').filter({hasText:/^已保存$/});
  const fileMenu=page.getByLabel('文件操作',{exact:true});
  const backToFiles=page.getByRole('button',{name:'返回文件',exact:true});
  const fileRow=item=>page.locator(`.workspace-record[data-file-id="${item.id}"]`);
  const fileAction=async(row,name)=>{
    await row.waitFor();
    const action=row.getByRole('button',{name,exact:true});
    if(!await action.isVisible())await row.getByLabel('更多文件操作',{exact:true}).click();
    await action.click();
  };
  const openChildren=item=>fileAction(fileRow(item),'打开子文件');
  const parentField=page.getByLabel('上级文件',{exact:true});
  const readBody=async id=>page.evaluate(async fileId=>{
    const response=await fetch(`/v1/workspace/files/${fileId}/content`);
    if(!response.ok)throw new Error(await response.text());
    return response.text();
  },id);
  const createNamedFile=async(name,parentId,text='')=>{
    await createFile.click();
    await title.fill(name);
    if(text)await body.fill(text);
    await backToFiles.click();
    await createFile.waitFor();
    const item=(await items('file')).find(item=>item.data.name===name && item.data.parent_id===parentId);
    assert(item,`应创建文件 ${name}`);
    return item;
  };
  await module('file');
  assert.equal(await page.getByRole('button',{name:'新建文件夹',exact:true}).isVisible(),false);
  const project=await createNamedFile('旅程资料',null,'旅程资料正文');
  await openChildren(project);
  await page.getByLabel('上传文件',{exact:true}).setInputFiles({name:'旅程.txt',mimeType:'text/plain',buffer:Buffer.from('验收附件正文：订单二十单。')});
  await page.locator('.workspace-record').filter({hasText:'旅程.txt'}).waitFor();
  const file=(await items('file')).find(item=>item.data.name==='旅程.txt');
  assert.equal(file.data.parent_id,project.id);
  assert.equal(await readBody(project.id),'旅程资料正文','挂载子文件后保留父文件正文');
  const tripFile=fileRow(file);
  const download=page.waitForEvent('download');await fileAction(tripFile,'下载');
  const got=await download;assert.equal(fs.readFileSync(await got.path(),'utf8'),'验收附件正文：订单二十单。');
  await fileAction(tripFile,'版本');
  await page.getByLabel('上传新版本',{exact:true}).setInputFiles({name:'new.txt',mimeType:'text/plain',buffer:Buffer.from('验收附件正文：订单三十单。')});
  await tripFile.getByText(/版本 2/).waitFor();
  assert.equal(await page.evaluate(async id=>await (await fetch(`/v1/workspace/files/${id}/content?revision=1`)).text(),file.id),'验收附件正文：订单二十单。');
  const closePanel=page.getByRole('button',{name:'关闭面板',exact:true});
  const peopleAction=page.getByRole('button',{name:'人物关联',exact:true});
  const previewAction=page.getByRole('button',{name:'预览',exact:true});
  const versionsAction=page.getByRole('button',{name:'版本记录',exact:true});
  const recognize=page.getByRole('button',{name:'识别输入中的人物',exact:true});
  const screenshotEditor=async name=>{
    await page.locator('#toast').waitFor({state:'hidden'});
    await page.evaluate(()=>new Promise(resolve=>{
      window.scrollTo(0,0);
      requestAnimationFrame(()=>requestAnimationFrame(resolve));
    }));
    await page.screenshot({path:path.join(out,name)});
  };
  const dialogs=[];
  const dismissDialog=dialog=>{dialogs.push(dialog.type());return dialog.dismiss();};
  page.on('dialog',dismissDialog);
  try { await createFile.click(); } finally { page.off('dialog',dismissDialog); }
  assert.deepEqual(dialogs,[],'新建文件应直接进入正文页，不弹出命名对话框');
  await title.waitFor();
  assert.equal(await title.inputValue(),'');
  assert.equal(await title.getAttribute('placeholder'),'未命名');
  assert(await title.evaluate(input=>input===document.activeElement));
  for(const control of [peopleAction,previewAction,versionsAction,recognize]) assert.equal(await control.isVisible(),false);
  assert.equal(await page.getByRole('button',{name:'保存新版本',exact:true}).count(),0);
  await saved.waitFor();
  await screenshotEditor('workspace-file-blank.png');
  const written='会议记录\n\n王总确认周五前发报价。';
  const editSaved=page.waitForResponse(response=>{
    const target=new URL(response.url());
    return response.request().method()==='PUT' && target.pathname.endsWith('/content') && target.searchParams.get('name')==='会议';
  });
  await title.fill('会议');await title.press('Enter');
  assert(await body.evaluate(input=>input===document.activeElement));
  await body.fill(written);
  assert((await editSaved).ok());await saved.waitFor();
  const savedNote=(await items('file')).find(item=>item.data.name==='会议' && item.data.parent_id===project.id);
  assert.equal(await readBody(savedNote.id),written);
  await screenshotEditor('workspace-file-editor.png');
  await page.setViewportSize({width:375,height:812});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'正文页在窄屏不应横向溢出');
  await screenshotEditor('workspace-file-editor-mobile.png');
  await page.setViewportSize({width:1280,height:720});
  await fileMenu.click();await screenshotEditor('workspace-file-menu.png');await previewAction.click();
  await page.locator('#workspace-file-preview').getByText('王总确认周五前发报价。',{exact:true}).waitFor();
  await closePanel.click();
  await fileMenu.click();await versionsAction.click();
  await page.getByRole('heading',{name:'版本 1',exact:true}).waitFor();
  await closePanel.click();
  const person=async organization=>page.evaluate(async company=>{
    const response=await fetch('/v1/people',{method:'POST',headers:{'Content-Type':'application/json','X-Requested-By':'xuanpu'},
      body:JSON.stringify({request_id:crypto.randomUUID(),profile:{name:'王总',organization:company,title:'项目负责人'}})});
    if(response.status!==201)throw new Error(await response.text());
    return response.json();
  },organization);
  const linkedPerson=await person('甲公司');await person('乙公司');
  await fileMenu.click();await peopleAction.click();
  const linkedButton=page.getByRole('button',{name:'已关联 · 王总 · 甲公司 · 项目负责人',exact:true});
  await recognize.click();
  await page.getByRole('button',{name:'关联 · 王总 · 乙公司 · 项目负责人',exact:true}).waitFor();
  await page.getByRole('button',{name:'关联 · 王总 · 甲公司 · 项目负责人',exact:true}).click();
  await linkedButton.waitFor();assert(await linkedButton.isDisabled());
  await person('丙公司');await recognize.click();
  await page.getByRole('button',{name:'关联 · 王总 · 丙公司 · 项目负责人',exact:true}).waitFor();
  assert.equal(await linkedButton.count(),1);
  assert.deepEqual((await items('file')).find(item=>item.id===savedNote.id).data.person_ids,[linkedPerson.id]);
  await closePanel.click();
  const finalText=written+'\n\n下次会后更新。';
  const savePath=`**/v1/workspace/files/${savedNote.id}/content?**`;
  await page.route(savePath,async route=>{
    const response=await route.fetch();
    assert(response.ok());
    await route.fulfill({status:503,json:{error:{code:'test_save_timeout',message:'暂时无法确认保存'}}});
  },{times:1});
  const retry=page.getByRole('button',{name:'重试保存',exact:true});
  const firstDraft=written+'\n\n等待回复。';
  await body.fill(firstDraft);await backToFiles.click();
  await retry.waitFor();
  assert.equal(await body.inputValue(),firstDraft,'保存回执失败时保留编辑内容');
  await retry.click();await saved.waitFor();
  const retriedNote=(await items('file')).find(item=>item.id===savedNote.id);
  assert.equal(retriedNote.data.current_revision,savedNote.data.current_revision+1,'重试使用同一请求，避免重复写版本');
  await body.fill(finalText);await backToFiles.click();
  await createFile.waitFor();
  assert.equal(await readBody(savedNote.id),finalText,'立刻返回时应保存尚在防抖的正文');
  for(let index=0;index<2;index++) {
    await createFile.click();await title.waitFor();
    assert.equal(await title.inputValue(),'');
    await backToFiles.click();await createFile.waitFor();
  }
  const unnamed=(await items('file')).filter(item=>item.data.parent_id===savedNote.data.parent_id && item.data.name.startsWith('未命名'));
  assert.equal(unnamed.length,2);
  assert.equal(new Set(unnamed.map(item=>item.data.name)).size,2);
  const note=fileRow(savedNote);
  await note.getByRole('button',{name:'编辑文件',exact:true}).click();
  const excerpt='王总确认周五前发报价。';
  await body.evaluate((input,text)=>{
    const start=input.value.indexOf(text);
    if(start<0)throw new Error('找不到待复制正文');
    input.focus();
    input.setSelectionRange(start,start+text.length);
  },excerpt);
  await page.keyboard.press('/');
  const copyChild=page.getByRole('button',{name:'复制选中内容到子文件',exact:true});
  await copyChild.waitFor();
  assert.equal(await body.inputValue(),finalText,'斜杠菜单保留原文件里的选区');
  await screenshotEditor('workspace-file-slash.png');
  await copyChild.click();
  await page.waitForFunction(text=>document.querySelector('[aria-label="文件正文"]')?.value===text,excerpt);
  await title.fill('报价摘录');
  await backToFiles.click();await createFile.waitFor();
  const copied=(await items('file')).find(item=>item.data.name==='报价摘录' && item.data.parent_id===savedNote.id);
  assert(copied,'选中文本应保存到原文件的子文件');
  await fileRow(copied).waitFor();
  assert.equal(await readBody(copied.id),excerpt);
  assert.equal(await readBody(savedNote.id),finalText);
  await page.getByRole('button',{name:'编辑上级文件',exact:true}).click();
  await body.evaluate(input=>{input.focus();input.setSelectionRange(0,0);});
  await page.keyboard.press('/');
  const copyWhole=page.getByRole('button',{name:'复制正文到子文件',exact:true});
  await copyWhole.waitFor();
  await page.keyboard.press('Escape');
  assert.equal(await copyWhole.isVisible(),false);
  assert.equal(await body.inputValue(),finalText);
  await page.keyboard.press('/');await copyWhole.click();
  await page.waitForFunction(()=>document.querySelector('[aria-label="文件标题"]')?.value==='');
  assert.equal(await body.inputValue(),finalText);
  await title.fill('会议正文副本');
  await backToFiles.click();await createFile.waitFor();
  const fullCopy=(await items('file')).find(item=>item.data.name==='会议正文副本' && item.data.parent_id===savedNote.id);
  assert(fullCopy,'未选择正文时可以复制全文');
  assert.equal(await readBody(fullCopy.id),finalText);
  await page.locator('#workspace-toolbar').getByRole('button',{name:'旅程资料',exact:true}).click();
  const branch=await createNamedFile('报价索引',project.id,'报价索引正文');
  await fileAction(note,'属性 / 移动');
  await page.getByLabel('名称',{exact:true}).fill('报价会议记录');
  await parentField.selectOption(branch.id);await save();
  await note.waitFor({state:'hidden'});
  await openChildren(branch);
  await note.getByRole('heading',{name:/报价会议记录/}).waitFor();
  await screenshotEditor('workspace-file-children.png');
  await note.getByRole('button',{name:'编辑文件',exact:true}).click();
  assert.equal(await title.inputValue(),'报价会议记录');
  assert.equal(await body.inputValue(),finalText);
  await fileMenu.click();await peopleAction.click();
  await page.getByText('已固定关联 1 位人物',{exact:true}).waitFor();
  await closePanel.click();
  await module('matter');await page.getByRole('button',{name:'新建事项',exact:true}).click();
  await page.getByLabel('标题',{exact:true}).fill('周报整理');await page.getByLabel('说明',{exact:true}).fill('把资料和工作放在一起');await save();
  const matter=(await items('matter'))[0];
  await module('todo');await page.getByRole('button',{name:'新建待办',exact:true}).click();
  await page.getByLabel('标题',{exact:true}).fill('检查订单');await page.getByLabel('关联事项',{exact:true}).selectOption(matter.id);await save();
  await page.locator('.workspace-record').filter({hasText:'检查订单'}).getByRole('button',{name:'完成',exact:true}).click();
  await page.locator('.workspace-record').filter({hasText:'检查订单'}).getByText('已完成',{exact:true}).waitFor();
  await module('event');await page.getByRole('button',{name:'新建日程',exact:true}).click();
  await page.getByLabel('标题',{exact:true}).fill('周报回顾');
  await page.getByLabel('开始（当前设备时区）',{exact:true}).fill('2026-10-10T09:00');await page.getByLabel('结束（当前设备时区）',{exact:true}).fill('2026-10-10T10:00');
  await page.getByLabel('关联事项',{exact:true}).selectOption(matter.id);await save();
  await module('skill');await page.getByRole('button',{name:'新建能力',exact:true}).click();
  await page.getByLabel('标题',{exact:true}).fill('我的周报方法');await page.getByLabel('工作指令',{exact:true}).fill('先写进展，再写风险和计划。');await save();
  await module('settings');await page.getByLabel('助手名字',{exact:true}).fill('小玄');await page.getByLabel('怎么称呼你',{exact:true}).fill('同事');
  await page.getByRole('button',{name:'保存设置',exact:true}).click();await page.locator('#assistant-name').filter({hasText:'小玄'}).waitFor();
  await page.reload();await page.locator('#assistant-name').filter({hasText:'小玄'}).waitFor();
  await module('file');await openChildren(project);
  await fileAction(tripFile,'属性 / 移动');await page.getByLabel('关联事项',{exact:true}).selectOption(matter.id);await page.getByLabel('标签（用逗号分隔）',{exact:true}).fill('周报，订单');await save();
  await fileAction(tripFile,'加入对话');await page.locator('#workspace-close').click();
  const routed=page.waitForRequest(request=>new URL(request.url()).pathname==='/v1/assistant/route' && request.method()==='POST');
  await page.locator('#new-session-btn').click();await page.locator('#message').fill('总结工作站附件');await page.locator('#send-btn').click();
  assert.deepEqual((await routed).postDataJSON().input_files,[{item_id:file.id,revision:2}]);
  await page.getByText('已收到文件引用，正文留待后续处理。',{exact:true}).waitFor();
  await page.waitForFunction(()=>!document.getElementById('send-btn').disabled);
  await page.getByRole('button',{name:'移除附件 旅程.txt',exact:true}).click();
  await page.locator('#message').fill('记录工作站待办');await page.locator('#send-btn').click();
  await page.locator('#workspace-draft').getByLabel('标题',{exact:true}).waitFor();
  await page.locator('#workspace-draft').getByLabel('标题',{exact:true}).fill('尚未确认的编辑');
  await page.locator('#attach-file').click();await page.locator('#attach-file').click();
  assert.equal(await page.locator('#workspace-draft').getByLabel('标题',{exact:true}).inputValue(),'尚未确认的编辑','附件菜单不能清除业务确认内容');
  assert.equal((await items('todo')).some(x=>x.data.title==='对话创建的周报待办'),false);
  await page.reload();await page.locator('#workspace-draft').getByLabel('标题',{exact:true}).waitFor();
  await page.locator('#workspace-draft button[type=submit]').click();await page.getByText('已保存：对话创建的周报待办',{exact:true}).waitFor();
  await page.reload();await page.locator('#transcript').getByText('记录工作站待办',{exact:true}).waitFor();
  assert.equal((await items('todo')).filter(x=>x.data.title==='对话创建的周报待办').length,1);
  assert.equal(await page.locator('#workspace-draft').isVisible(),false);
  await page.locator('#transcript').getByText('已保存：对话创建的周报待办',{exact:true}).waitFor();
  // 即使终态聊天未写入，领域确认回执仍能在刷新时恢复正确提示。
  await page.route('**/v1/workspace/messages?**',async route=>{
    const response=await route.fetch(),data=await response.json();
    data.items=data.items.filter(item=>!item.request_id.endsWith(':confirmed'));
    await route.fulfill({json:data});
  });
  await page.reload();await page.locator('#transcript').getByText('已保存：对话创建的周报待办',{exact:true}).waitFor();
  assert.equal(await page.locator('#workspace-draft').isVisible(),false);
  await page.unroute('**/v1/workspace/messages?**');
  assert.equal(await other.evaluate(async id=>(await fetch('/v1/workspace/items/'+id)).status,file.id),404);
  await module('matter');await page.getByRole('button',{name:'查看事项',exact:true}).click();
  await tripFile.getByRole('heading',{name:/旅程\.txt/}).waitFor();await page.locator('#workspace-content').getByText('检查订单',{exact:true}).waitFor();
  await page.locator('#workspace-toolbar').getByRole('button',{name:'聊这件事',exact:true}).click();
  await page.locator('#message').fill('事项进展验收：资料已整理');await page.locator('#send-btn').click();
  await page.getByText('事项进展已记录。',{exact:true}).waitFor();
  await page.waitForFunction(()=>!document.getElementById('send-btn').disabled);
  await module('matter');await page.getByRole('button',{name:'查看事项',exact:true}).click();
  await page.locator('#workspace-content').getByText('事项进展验收：资料已整理',{exact:true}).waitFor();
  await page.screenshot({path:path.join(out,'workstation-matter.png'),fullPage:true});
  await module('file');page.once('dialog',dialog=>dialog.accept());await fileAction(fileRow(project),'移入回收站');
  await fileRow(project).waitFor({state:'hidden'});
  await page.locator('#workspace-toolbar').getByRole('button',{name:'回收站',exact:true}).click();
  for(const descendant of [project,file,branch,savedNote,copied,fullCopy])await fileRow(descendant).waitFor();
  await fileRow(project).getByRole('button',{name:'恢复',exact:true}).click();
  await fileRow(project).waitFor({state:'hidden'});
  await page.locator('#workspace-toolbar').getByRole('button',{name:'返回文件',exact:true}).click();
  await openChildren(project);
  await openChildren(branch);
  await openChildren(savedNote);
  await fileRow(copied).waitFor();
  assert.equal(await readBody(project.id),'旅程资料正文');
  assert.equal(await readBody(copied.id),excerpt);
  await page.setViewportSize({width:375,height:812});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'工作站窄屏不应横向溢出');
  await page.screenshot({path:path.join(out,'workstation-mobile.png'),fullPage:true});
  await page.locator('#workspace-close').click();await page.setViewportSize({width:1280,height:720});
  // 历史快照迟到时，不得清空已经完成的新一轮对话。
  let releaseHistory,historyRequested,historyFinished;
  const held=new Promise(resolve=>releaseHistory=resolve);
  const requested=new Promise(resolve=>historyRequested=resolve);
  const finished=new Promise(resolve=>historyFinished=resolve);
  await page.route('**/v1/workspace/items?kind=file',async route=>{historyRequested();await held;await route.continue();historyFinished();},{times:1});
  await page.locator('#new-session-btn').click();await requested;
  await page.locator('#message').fill('普通对话并发验收');await page.locator('#send-btn').click();
  await page.getByText('新回复不能被旧历史覆盖。',{exact:true}).waitFor();
  const oldResponse=page.waitForResponse(response=>response.url().endsWith('/v1/workspace/items?kind=file'));
  releaseHistory();await finished;await oldResponse;
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  await page.getByText('新回复不能被旧历史覆盖。',{exact:true}).waitFor();
  // 全局搜索不能把独立文件意外挂到正在浏览的上级文件下。
  await module('file');await page.getByLabel('上传文件',{exact:true}).setInputFiles({name:'根目录.txt',mimeType:'text/plain',buffer:Buffer.from('root')});
  await page.locator('.workspace-record').filter({hasText:'根目录.txt'}).waitFor();
  await openChildren(project);
  await page.getByLabel('搜索文件',{exact:true}).fill('根目录');await page.getByLabel('搜索文件',{exact:true}).press('Tab');
  await fileAction(page.locator('.workspace-record').filter({hasText:'根目录.txt'}),'属性 / 移动');
  assert.equal(await parentField.inputValue(),'');
  await page.getByLabel('标签（用逗号分隔）',{exact:true}).fill('根目录测试');await save();
  assert.equal((await items('file')).find(x=>x.data.name==='根目录.txt').data.parent_id,null);
  await page.locator('#workspace-close').click();

  const legacy=await page.evaluate(async()=>{
    const headers={'X-Requested-By':'xuanpu'};
    const folder=await fetch('/v1/workspace/items',{
      method:'POST',headers:{...headers,'Content-Type':'application/json'},
      body:JSON.stringify({kind:'folder',data:{name:'历史资料'},request_id:crypto.randomUUID()}),
    });
    if(!folder.ok)throw new Error(await folder.text());
    const parent=await folder.json();
    const query=new URLSearchParams({name:'原有内容',request_id:crypto.randomUUID(),parent_id:parent.id});
    const file=await fetch('/v1/workspace/files?'+query,{
      method:'POST',headers:{...headers,'Content-Type':'text/plain'},body:'既有层级正文',
    });
    if(!file.ok)throw new Error(await file.text());
    return {parent,child:await file.json()};
  });
  await module('file');await openChildren(legacy.parent);
  await fileRow(legacy.child).waitFor();
  assert.equal(await readBody(legacy.child.id),'既有层级正文');
  await page.locator('#workspace-close').click();

  await module('file');
  await checkSidebarFileTree(page,out,{project,file,items,readBody,createNamedFile});
  await require('./workspace-mentions.cjs')(page,other,out,{createNamedFile,readBody,fileAction,matter,person:linkedPerson});
  await require('./workspace-file-todos.cjs')(page,other,out,{createNamedFile,items,module,matter,person:linkedPerson,readBody});
  if(mock)await require('./workspace-file-answers.cjs')(page,other,out,{createNamedFile,items,module,readBody,mock});
  if(mock)await require('./workspace-butler-delivery.cjs')(page,other,out,{createNamedFile,module,readBody});
  await require('./workspace-project-todo-list.cjs')(page,other,out,{createNamedFile,items,module,readBody});
  await require('./workspace-file-writing.cjs')(page,out,{items,createNamedFile,readBody,module});
  await require('./workspace-materials.cjs')(page,other,out,{file,project,module});
  await require('./workspace-file-discovery.cjs')(page,other,out,{createNamedFile,module});
  await require('./workspace-chat-context.cjs')(page,out,matter);

  // 旧链接或浏览器不支持的时区不能让整个工作窗口失效。
  await page.route('**/v1/workspace/items?trashed=false',async route=>{
    const response=await route.fetch(),data=await response.json();
    data.items.push({id:'invalid-old-reference',kind:'file',version:1,updated_at:1,trashed_at:null,data:{name:'旧链接',source_url:'https://example.com:bad/file',parent_id:null,tags:[]}});
    await route.fulfill({json:data});
  });
  await module('file');
  const oldLink=page.locator('.workspace-record').filter({hasText:'旧链接'});
  await oldLink.getByText('文件链接无效，请移入回收站后重新关联有效链接。',{exact:true}).waitFor();
  const oldLinkMenu=oldLink.getByLabel('更多文件操作',{exact:true});
  await oldLinkMenu.press('Enter');
  const oldLinkTrash=oldLink.getByRole('button',{name:'移入回收站',exact:true});
  await oldLinkTrash.waitFor();
  await oldLinkMenu.press('Escape');
  await oldLinkTrash.waitFor({state:'hidden'});
  assert(await oldLink.isVisible(),'收起文件操作不会关闭工作站');
  await page.unroute('**/v1/workspace/items?trashed=false');
  await module('settings');await page.getByLabel('时间显示时区',{exact:true}).fill('Invalid/Timezone');
  await page.getByRole('button',{name:'保存设置',exact:true}).click();
  await page.getByText('当前浏览器不支持这个时区，请选择有效时区，例如 Asia/Shanghai。',{exact:true}).waitFor();
  assert((await page.evaluate(()=>{const original=workspace.settings.timezone;workspace.settings.timezone='Invalid/Timezone';try{return workspaceTime(1);}finally{workspace.settings.timezone=original;}})).includes('UTC（所选时区暂不受浏览器支持）'));
  await page.locator('#workspace-close').click();

  // 超过旧的 10,000 条上限时仍首屏显示最新记录，更早记录按游标逐页补读。
  let historyCalls=0;
  await page.route('**/v1/workspace/messages?**',async route=>{
    const query=new URL(route.request().url()).searchParams;historyCalls++;
    assert.equal(query.get('latest'),'true');
    const end=Math.min(10002,Number(query.get('before_id') || 10003)-1);
    const records=Array.from({length:Math.min(100,end)},(_,index)=>({id:end-99+index,role:'assistant',text:'历史验收消息 '+(end-99+index),attachments:[],metadata:{}}));
    await route.fulfill({json:{items:records}});
  });
  await page.locator('#new-session-btn').click();
  await page.locator('#transcript').getByText('历史验收消息 10002',{exact:true}).waitFor();
  assert.equal(historyCalls,1);
  await page.locator('#message').fill('普通对话并发验收');await page.locator('#send-btn').click();
  await page.getByText('新回复不能被旧历史覆盖。',{exact:true}).waitFor();
  await page.waitForFunction(()=>!document.getElementById('send-btn').disabled);
  await page.getByRole('button',{name:'加载更早记录',exact:true}).click();
  await page.locator('#transcript').getByText('历史验收消息 9803',{exact:true}).waitFor();
  await page.locator('#transcript').getByText('历史验收消息 10002',{exact:true}).waitFor();
  assert.equal(historyCalls,2);
  await page.unroute('**/v1/workspace/messages?**');await page.locator('#new-session-btn').click();

  await require('./composer.cjs').withAttachments(page,out);
  console.log(`workstation journey passed: sidebar file tree/drag/nested files/slash copy/object mentions/file todos/paragraph anchors/${mock?'file answers/':''}project todo list/version/trash/matters/todos/calendar/skills/settings/chat/attachments/isolation/mobile`);
};
