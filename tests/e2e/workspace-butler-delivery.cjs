// 真实工作站中把固定版选区交给管家，打开、修改和回查产物。
const assert=require('node:assert/strict');
const path=require('node:path');

module.exports=async function checkButlerDelivery(page,other,out,fixtures) {
  const {createNamedFile,module:selectModule,readBody}=fixtures;
  const title='管家整理浏览器验收';
  const quote='采购签字价每件 316 元。📌';
  const original='会议记录\n'+quote+'\n负责人尚未确定。';
  const request='整理验收：从会议原句写一页采购简报';
  const report='采购简报\n\n签字价为每件 316 元，交货日期待核实。';
  const endpoint='/v1/workspace/butler-deliveries';
  await selectModule('file');
  const source=await createNamedFile(title,null,original);
  const row=page.locator(`.workspace-tree-row[data-file-id="${source.id}"] .workspace-tree-name`);
  await row.click();
  const body=page.getByRole('textbox',{name:'文件正文',exact:true});
  const fileMenu=page.getByLabel('文件操作',{exact:true});
  await body.evaluate((node,quote)=>{
    const start=node.value.indexOf(quote);
    node.setSelectionRange(start,start+quote.length);
  },quote);
  await fileMenu.click();
  await page.getByRole('button',{name:'交给管家整理',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'交给管家整理',exact:true});
  await dialog.getByRole('textbox',{name:'整理要求',exact:true}).fill(request);
  const [accepted]=await Promise.all([
    page.waitForResponse(response=>new URL(response.url()).pathname===endpoint && response.request().method()==='POST'),
    dialog.getByRole('button',{name:'开始整理',exact:true}).click(),
  ]);
  assert(accepted.ok(),await accepted.text());
  const pending=await accepted.json();
  assert.equal(pending.sources[0].source_anchor.quote,quote);
  assert.equal(pending.sources[0].revision,source.data.current_revision);
  assert.equal(await other.evaluate(async endpoint=>(await fetch(endpoint)).status,endpoint+'/'+pending.id),404);
  await dialog.getByRole('button',{name:'继续写作',exact:true}).click();
  const revised='后续确认价 320 元，保留旧版本查证。';
  const [updated]=await Promise.all([
    page.waitForResponse(response=>new URL(response.url()).pathname===`/v1/workspace/files/${source.id}/content` &&
      response.request().method()==='PUT'),
    body.fill(revised),
  ]);
  assert(updated.ok());
  await selectModule('butler-delivery');
  const card=page.locator('#workspace-content .workspace-record').filter({hasText:'整理 · '+title});
  await card.getByRole('button',{name:'打开产物',exact:true}).waitFor({timeout:10000});
  const outcome=await page.evaluate(async endpoint=>(await fetch(endpoint)).json(),endpoint+'/'+pending.id);
  assert.equal(outcome.state,'done');
  await page.screenshot({path:path.join(out,'workspace-butler-delivery.png')});
  await card.getByRole('button',{name:'打开产物',exact:true}).click();
  await body.waitFor();
  assert.equal(await body.inputValue(),report);
  assert.equal(await readBody(source.id),revised);

  const corrected=report+'\n\n主人补充：安排下周核验。';
  const [saved]=await Promise.all([
    page.waitForResponse(response=>new URL(response.url()).pathname===`/v1/workspace/files/${outcome.file.id}/content` &&
      response.request().method()==='PUT'),
    body.fill(corrected),
  ]);
  assert(saved.ok(),await saved.text());
  await page.reload();
  await selectModule('butler-delivery');
  await card.getByRole('button',{name:'打开产物',exact:true}).click();
  await body.waitFor();
  assert.equal(await body.inputValue(),corrected,'刷新保留主人编辑');
  await fileMenu.click();
  await page.getByRole('button',{name:'查看整理来源',exact:true}).click();
  const sources=page.getByRole('dialog',{name:'整理来源',exact:true});
  assert.equal(await sources.locator('blockquote').textContent(),quote);
  await sources.getByRole('button',{name:`${title} · 版本 ${pending.sources[0].revision}`,exact:true}).click();
  await page.getByRole('region',{name:'文件原文',exact:true}).locator('mark').filter({hasText:quote}).waitFor();
};
