// 原始资料同时回到文件版本、附件和持久消息。
const assert=require('node:assert/strict');
const path=require('node:path');

module.exports=async function checkWorkspaceMaterials(page,other,out,{file,project,module}) {
  const messageText='普通对话并发验收';
  const sent=await page.evaluate(async({messageText,attachment})=>{
    const response=await fetch('/v1/assistant/route',{
      method:'POST',headers:{'X-Requested-By':'xuanpu','Content-Type':'application/json'},
      body:JSON.stringify({text:messageText,request_id:crypto.randomUUID(),attachments:[attachment],
        input_files:[{item_id:attachment,revision:1}],timezone:'Asia/Shanghai'}),
    });
    return {status:response.status,text:await response.text()};
  },{messageText,attachment:file.id});
  assert.equal(sent.status,200,sent.text);
  await module('material');
  const list=page.locator('.workspace-material-list');
  const documentCard=list.locator(`[data-material-id="file:${project.id}:1"]`);
  const fileCard=list.locator(`[data-material-id="file:${file.id}:1"]`);
  const origin=list.locator('[data-material-id^="message:"]').filter({hasText:messageText}).filter({
    has:page.getByRole('button',{name:file.data.name+' · 版本 1',exact:true}),
  });
  await origin.waitFor();
  await documentCard.getByText(/^文件 ·/).waitFor();
  await fileCard.getByText(/^附件 ·/).waitFor();
  const date=page.getByLabel('输入记录日期',{exact:true});
  const currentDay=await date.inputValue();
  await page.getByRole('button',{name:'前一天',exact:true}).click();
  await page.getByText('这一天没有输入记录。',{exact:true}).waitFor();
  assert.notEqual(await date.inputValue(),currentDay);
  await page.getByRole('button',{name:'今天',exact:true}).click();
  await origin.waitFor();
  assert.equal(await date.inputValue(),currentDay);
  await page.screenshot({path:path.join(out,'workspace-materials.png')});
  const id=await origin.getAttribute('data-material-id');
  const otherResponse=await other.evaluate(async id=>(await fetch('/v1/workspace/materials/messages/'+id)).status,id.split(':')[1]);
  assert.equal(otherResponse,404,'其他员工不能打开原始消息');
  await origin.getByRole('button',{name:'查看对话原文',exact:true}).click();
  const original=page.getByRole('region',{name:'对话原文',exact:true});
  await original.getByText(messageText,{exact:true}).waitFor();
  await original.getByRole('button',{name:file.data.name+' · 版本 1',exact:true}).click();
  await page.getByRole('region',{name:'文件历史版本',exact:true}).getByText('验收附件正文：订单二十单。',{exact:true}).waitFor();
  await module('file');
};
