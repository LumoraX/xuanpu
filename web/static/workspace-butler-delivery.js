// 原始资料先保存，管家产物以独立文件交付并保留固定来源。
"use strict";

const workspaceButlerDeliveriesPath="/v1/workspace/butler-deliveries";
const workspaceButlerDeliveryStates={pending:"待整理",running:"整理中",done:"已交付",cancelled:"已取消",failed:"整理失败"};
const workspaceButlerResearchStates={unverified:"外部线索 · 待核实",unavailable:"当前未能公开查证",no_evidence:"公开查询未返回可核实的出处"};

function workspaceButlerDialog(name) {
  const dialog=wsText("dialog","","file-search-dialog");
  dialog.dataset.butlerDeliveryDialog="";
  dialog.setAttribute("aria-label",name);
  dialog.append(wsText("h3",name));
  dialog.addEventListener("close",()=>dialog.remove(),{once:true});
  document.body.append(dialog);
  return dialog;
}

function resetWorkspaceButlerDeliveries() {
  for(const dialog of document.querySelectorAll("[data-butler-delivery-dialog]"))dialog.remove();
}

async function openWorkspaceButlerDelivery(editor) {
  const start=editor.body.selectionStart,end=editor.body.selectionEnd,text=editor.body.value;
  if(!await editor.flush() || !editor.current() || !editor.item)return;
  const source={file_id:editor.item.id,revision:editor.item.data.current_revision};
  if(end>start && editor.body.value===text)source.source_anchor={start,end};
  return openWorkspaceButlerSourceDelivery(source,editor);
}

async function toggleWorkspaceButlerOrganization(editor) {
  return editor.enqueue(async()=>{
    if(!await editor.save() || !editor.current() || !editor.item)return;
    const file=editor.item;
    const updated=await api("PUT",
      `${workspaceBase}/files/${encodeURIComponent(file.id)}/butler-organization`,{
        json:{version:file.version,enabled:!file.data.butler_organize},
      });
    if(!editor.current())return;
    editor.item=updated;
    workspace.files.set(updated.id,updated);
    return updated;
  });
}

function openWorkspaceButlerSourceDelivery(source,editor=null) {
  const dialog=workspaceButlerDialog("交给管家整理");
  const form=wsText("form","","workspace-form");
  const details=wsText("textarea","");
  details.setAttribute("aria-label","整理要求");
  details.placeholder="整理要点、待核实的问题和下一步建议";
  details.maxLength=2000;
  details.rows=4;
  const query=wsText("input","");
  query.setAttribute("aria-label","公开搜索词（可选）");
  query.placeholder="留空时仅使用内部资料";
  query.maxLength=300;
  const queryLabel=wsText("label","公开搜索词（可选）");
  queryLabel.append(query);
  const detailsLabel=wsText("label","整理要求");
  detailsLabel.append(details);
  const status=wsText("p","","status");
  status.setAttribute("role","status");
  const submit=wsText("button","开始整理");
  submit.type="submit";
  const cancel=wsButton("关闭",()=>dialog.close());
  form.append(detailsLabel,queryLabel,status,submit,cancel);
  if(editor) {
    const policyLabel=()=>editor.item?.data.butler_organize ? "关闭保存后自动整理" : "开启保存后自动整理";
    const policy=wsButton(policyLabel(),async()=>{
      policy.disabled=true;
      try {
        const updated=await toggleWorkspaceButlerOrganization(editor);
        if(!updated || !dialog.open)return;
        policy.textContent=policyLabel();
        status.textContent=updated.data.butler_organize ? "之后保存新版本时，管家会在后台整理。" : "已关闭保存后自动整理。";
      } finally { policy.disabled=false; }
    });
    form.append(policy);
  }
  const epoch=conn.epoch,requestId=crypto.randomUUID();
  form.addEventListener("submit",async event=>{
    event.preventDefault();
    if(epoch!==conn.epoch || !conn.ready){dialog.close();return;}
    submit.disabled=true;
    const research=query.value.trim();
    try {
      const saved=await api("POST",workspaceButlerDeliveriesPath,{json:{
        request_id:requestId,sources:[source],
        instructions:details.value.trim() || "整理要点、待核实的问题和下一步建议。",
        ...(research ? {research_query:research} : {}),
      }});
      if(epoch!==conn.epoch || !dialog.open)return;
      form.replaceChildren(
        wsText("p",workspaceButlerDeliveryStates[saved.state],"status"),
        wsButton("查看整理进度",async()=>{dialog.close();await openWorkspace("butler-delivery");}),
        wsButton("继续写作",()=>dialog.close()),
      );
    } catch(error) {
      if(epoch===conn.epoch && dialog.open)status.textContent=error.message;
    } finally { submit.disabled=false; }
  });
  dialog.append(form);
  dialog.showModal();
  details.focus();
}

async function listWorkspaceButlerDeliveriesForSource(ref) {
  const params=new URLSearchParams(ref.file_id ? {file_id:ref.file_id,revision:String(ref.revision)} : {message_id:String(ref.message_id)});
  const {items}=await api("GET",workspaceButlerDeliveriesPath+"?"+params);
  return items;
}

async function openWorkspaceButlerOutput(item) {
  if(item.trashed_at)throw new Error("这份管家产物已在回收站。");
  const opened=workspace.fileEditor?.item;
  if(opened?.id===item.id && opened.version>=item.version)return;
  const epoch=conn.epoch;
  if(!await finishWorkspaceFileEdit() || epoch!==conn.epoch)return;
  if(!$("tab-sessions").classList.contains("active"))activateTab("sessions");
  selectWorkspaceView("butler-delivery",{preserveFileLink:requestedWorkspaceFile()===item.id});
  $("workspace-title").textContent="管家产物";
  $("workspace-feedback").textContent="";
  await openTextFileEditor(item);
}

function workspaceButlerSourceUrl(source) {
  return openWorkspaceFileLocation(source.file_id,{
    revision:source.revision || undefined,
    ...source.source_anchor,
  });
}

function renderWorkspaceButlerSources(job,dialog=null) {
  const section=wsText("section","","workspace-butler-sources");
  const list=wsText("ul","");
  for(const source of job.sources) {
    const row=wsText("li","");
    if(!source.available)row.textContent=source.title;
    else {
      const version=source.revision ? " · 版本 "+source.revision : "";
      row.append(wsButton(source.title+version,()=>{
        dialog?.close();
        return source.message_id ? openWorkspaceMaterialMessage(source.message_id) : workspaceButlerSourceUrl(source);
      }));
      if(source.source_anchor?.quote)row.append(wsText("blockquote",source.source_anchor.quote));
    }
    list.append(row);
  }
  for(const evidence of job.external_evidence) {
    const row=wsText("li","");
    const link=wsText("a",evidence.title);
    link.href=evidence.url;link.target="_blank";link.rel="noopener noreferrer";
    row.append(link,wsText("span"," · 待核实","meta"));
    list.append(row);
  }
  const research=workspaceButlerResearchStates[job.research_status];
  if(research)section.append(wsText("p",research,"meta"));
  section.append(list);
  return section;
}

async function openWorkspaceButlerOutputSources(item) {
  const epoch=conn.epoch;
  const job=await api("GET",workspaceButlerDeliveriesPath+"/"+encodeURIComponent(item.data.butler_delivery_id));
  if(epoch!==conn.epoch || workspace.fileEditor?.item?.id!==item.id)return;
  const dialog=workspaceButlerDialog("整理来源");
  dialog.append(renderWorkspaceButlerSources(job,dialog),wsButton("关闭",()=>dialog.close()));
  dialog.showModal();
}

class WorkspaceButlerDeliveriesView {
  constructor(generation,epoch) {
    this.generation=generation;this.epoch=epoch;
    this.serial=0;
    this.key=null;
    this.limit=40;
    this.pages=1;
    this.content=$("workspace-content");
  }

  current() {
    return workspaceCurrent(this.generation,this.epoch) && workspace.kind==="butler-delivery";
  }

  async load(force=false) {
    if(!this.current())return;
    clearTimeout(this.timer);
    const serial=++this.serial;
    try {
      let page=await api("GET",workspaceButlerDeliveriesPath+"?limit="+this.limit);
      for(let pageIndex=1;pageIndex<this.pages && page.next;pageIndex++) {
        if(!this.current() || this.serial!==serial)return;
        const more=await api("GET",workspaceButlerDeliveriesPath+"?"+new URLSearchParams({...page.next,limit:this.limit}));
        page={items:[...page.items,...more.items],next:more.next};
      }
      if(!this.current() || this.serial!==serial)return;
      $("workspace-feedback").textContent="";
      const key=JSON.stringify(page);
      if(force || key!==this.key)this.render(page);
      this.key=key;
      if(page.items.some(job=>job.state==="running" || job.state==="pending")) {
        this.timer=setTimeout(()=>this.load(),1500);
      }
    } catch(error) {
      if(this.current() && this.serial===serial)$("workspace-feedback").textContent=error.message;
    }
  }

  render(page) {
    if(!page.items.length){this.content.replaceChildren(wsText("p","还没有管家产物。","status"));return;}
    const expanded=new Set(Array.from(this.content.querySelectorAll("[data-delivery-id] details[open]"),
      detail=>detail.closest("[data-delivery-id]").dataset.deliveryId));
    const nodes=page.items.map(job=>this.card(job,expanded.has(job.id)));
    if(page.next)nodes.push(wsButton("加载更早的整理",()=>{
      this.pages++;
      return this.load(true);
    }));
    this.content.replaceChildren(...nodes);
  }

  card(job,expanded) {
    const card=wsText("article","","workspace-record");
    card.dataset.deliveryId=job.id;
    const file=job.file || job.trashed_file;
    card.append(wsText("h3",file?.data.name || job.sources[0]?.title || "材料整理"));
    card.append(wsText("p",workspaceButlerDeliveryStates[job.state]+" · "+workspaceTime(job.created_at),"meta"));
    if(job.error)card.append(wsText("p",job.error,"status"));
    const sources=wsText("details","");
    sources.open=expanded;
    sources.append(wsText("summary","整理来源"),renderWorkspaceButlerSources(job));
    card.append(sources);
    this.actions(card,job);
    return card;
  }

  actions(card,job) {
    const bar=wsText("div","","row");
    if(job.file)bar.append(
      wsButton("打开产物",()=>openWorkspaceButlerOutput(job.file)),
      wsButton("下载",()=>downloadWorkspaceFile(job.file)),
      wsButton("移入回收站",()=>trashWorkspaceItem(job.file)),
    );
    if(job.trashed_file)bar.append(wsButton("恢复产物",async()=>{
      const file=job.trashed_file;
      await api("POST",`${workspaceBase}/items/${encodeURIComponent(file.id)}/restore?version=${file.version}`);
      return this.load(true);
    }));
    if(["pending","running"].includes(job.state))bar.append(wsButton("取消整理",()=>this.action(job,"cancel")));
    if(["failed","cancelled"].includes(job.state))bar.append(wsButton("重试整理",()=>this.action(job,"retry")));
    card.append(bar);
  }

  async action(job,operation) {
    await api("POST",workspaceButlerDeliveriesPath+"/"+encodeURIComponent(job.id)+"/"+operation);
    if(this.current())await this.load(true);
  }
}

async function renderWorkspaceButlerDelivery(generation,epoch) {
  const view=new WorkspaceButlerDeliveriesView(generation,epoch);
  $("workspace-toolbar").append(wsButton("刷新",()=>view.load(true)));
  await view.load();
}
