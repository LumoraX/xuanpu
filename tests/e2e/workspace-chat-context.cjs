// 主对话的候选提示只在输入后出现，确认事项不改写原话。
const assert=require('node:assert/strict');
const path=require('node:path');

module.exports=async function checkWorkspaceChatContext(page,out,matter) {
  const close=page.locator('#workspace-close');
  if(await close.isVisible())await close.click();
  await page.locator('#new-session-btn').click();
  const input=page.locator('#message');
  const panel=page.getByRole('region',{name:'对话输入上下文',exact:true});
  await panel.waitFor({state:'hidden'});
  const text='事项进展验收：'+matter.data.title+'下周更新，还不确定。';
  await input.fill(text);
  await panel.getByRole('button',{name:/^上下文提示 ·/}).click();
  await panel.getByRole('button',{name:'下周',exact:true}).click();
  assert.equal(await input.evaluate(node=>node.value.slice(node.selectionStart,node.selectionEnd)),'下周');
  await panel.getByRole('button',{name:'关联事项 '+matter.data.title,exact:true}).click();
  await page.getByRole('button',{name:'移除关联事项 '+matter.data.title,exact:true}).waitFor();
  assert.equal(await input.inputValue(),text);
  await page.screenshot({path:path.join(out,'workspace-chat-context.png')});
  const [sent]=await Promise.all([
    page.waitForRequest(request=>request.method()==='POST' && new URL(request.url()).pathname==='/v1/assistant/route'),
    page.locator('#send-btn').click(),
  ]);
  const payload=sent.postDataJSON();
  assert.equal(payload.text,text);
  assert.equal(payload.matter_id,matter.id);
  await page.waitForFunction(()=>!document.getElementById('send-btn').disabled);
  await panel.waitFor({state:'hidden'});
  const saved=await page.evaluate(async data=>{
    const api='/v1/workspace/messages?latest=true&matter_id='+encodeURIComponent(data.id);
    return (await (await fetch(api)).json()).items.find(row=>row.role==='user' && row.text===data.text);
  },{id:matter.id,text});
  assert(saved,'发送后的持久原话与关联事项保持一致');
  await page.getByRole('button',{name:'移除关联事项 '+matter.data.title,exact:true}).click();
};
