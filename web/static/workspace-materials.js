// 原始资料按账号时区分日，打开时回查正本和版本。
"use strict";

const workspaceMaterialLabels={file:"文件",attachment:"附件",external:"外部文件",message:"对话输入"};
const workspaceMaterialStates={
  pending:"等待整理",running:"正在整理",done:"已整理",failed:"整理失败",cancelled:"已取消",
};

function shiftWorkspaceMaterialDay(day,step) {
  const value=new Date(day+"T00:00:00Z");
  value.setUTCDate(value.getUTCDate()+step);
  return value.toISOString().slice(0,10);
}

function workspaceMaterialSource(item) {
  if(item.kind==="message")return {message_id:item.message_id};
  return {file_id:item.file_id,revision:item.revision ?? 0};
}

function openWorkspaceMaterialFile(item) {
  return openWorkspaceFileLocation(item.file_id,{revision:item.revision});
}

function renderWorkspaceMaterialAttachments(items) {
  const attachments=wsText("div","","workspace-material-attachments");
  for(const item of items) {
    const label=item.revision ? `${item.title} · 版本 ${item.revision}` : item.title;
    attachments.append(wsButton(label,()=>openWorkspaceMaterialFile(item)));
  }
  return attachments;
}

function renderWorkspaceMaterialCard(item,day) {
  const card=wsText("article","","workspace-record workspace-material");
  card.dataset.materialId=item.id;
  const detail=[workspaceMaterialLabels[item.kind],item.local_time,item.revision ? "版本 "+item.revision : ""].filter(Boolean).join(" · ");
  const title=item.kind==="message" ? "查看对话原文" : item.title;
  card.append(wsButton(title,()=>item.kind==="message" ?
    openWorkspaceMaterialMessage(item.message_id,day) : openWorkspaceMaterialFile(item),"ghost workspace-material-title"));
  card.append(wsText("span",detail,"meta"));
  if(item.text)card.append(wsText("p",item.text,"workspace-material-text"));
  if(item.attachments?.length)card.append(renderWorkspaceMaterialAttachments(item.attachments));
  const source=workspaceMaterialSource(item);
  const controls=wsText("div","","workspace-material-actions");
  controls.append(wsButton("请管家整理",()=>openWorkspaceButlerSourceDelivery(source)));
  const status=wsText("span","","meta");
  status.dataset.materialStatus=item.id;
  controls.append(status);
  card.append(controls);
  return card;
}

async function renderWorkspaceMaterials(generation,epoch,day=null) {
  const current=()=>workspaceCurrent(generation,epoch) && workspace.kind==="material";
  const list=wsText("div","","workspace-material-list");
  const pending=wsText("p","正在读取…","status");
  $("workspace-content").replaceChildren(list,pending);
  const page=await api("GET",workspaceBase+"/materials"+(day ? "?"+new URLSearchParams({day}) : ""));
  if(!current())return;
  $("workspace-title").textContent="输入记录";
  const selectDay=day=>renderWorkspaceMaterials(++workspace.generation,epoch,day);
  const controls=$("workspace-toolbar");
  const calendar=wsText("input","","workspace-material-day");
  calendar.type="date";calendar.value=page.day;calendar.setAttribute("aria-label","输入记录日期");
  calendar.addEventListener("change",()=>{if(calendar.value)selectDay(calendar.value).catch(fail);});
  controls.replaceChildren(
    wsButton("前一天",()=>selectDay(shiftWorkspaceMaterialDay(page.day,-1))),
    calendar,
    wsButton("后一天",()=>selectDay(shiftWorkspaceMaterialDay(page.day,1))),
    wsButton("今天",()=>selectDay(null)),
    wsText("span",page.timezone,"meta"),
  );
  $("workspace-feedback").textContent="";
  pending.remove();
  appendWorkspaceMaterialPage(list,page,current);
  const processing=wsText("p","","meta");
  processing.setAttribute("role","status");
  $("workspace-content").append(processing);
  refreshWorkspaceMaterialProgress(list,processing,current);
}

function appendWorkspaceMaterialPage(list,page,current) {
  if(!page.items.length && !list.children.length)
    list.append(wsText("p","这一天没有输入记录。","workspace-empty"));
  for(const item of page.items)list.append(renderWorkspaceMaterialCard(item,page.day));
  if(!page.next_before)return;
  const more=wsButton("加载更多",async()=>{
    more.disabled=true;
    try {
      const params=new URLSearchParams({day:page.day,before:page.next_before});
      const next=await api("GET",workspaceBase+"/materials?"+params);
      if(!current())return;
      more.remove();
      appendWorkspaceMaterialPage(list,next,current);
    } finally {
      more.disabled=false;
    }
  });
  list.append(more);
}

async function refreshWorkspaceMaterialProgress(list,feedback,current) {
  if(!current() || !list.isConnected)return;
  try {
    const {items}=await api("GET",workspaceBase+"/butler-deliveries?limit=100");
    if(!current())return;
    const states=new Map();
    for(const item of [...items].sort((left,right)=>right.created_at-left.created_at)) {
      for(const source of item.sources) {
        const key=source.file_id ? `file:${source.file_id}:${source.revision}` : "message:"+source.message_id;
        if(!states.has(key))states.set(key,item.state);
      }
    }
    for(const element of list.querySelectorAll("[data-material-status]"))
      element.textContent=workspaceMaterialStates[states.get(element.dataset.materialStatus)] ?? "";
    feedback.textContent="";
  } catch(error) {
    if(current() && error.name!=="AbortError")feedback.textContent="暂时无法读取整理进度，将重试。";
  }
  if(current())setTimeout(()=>refreshWorkspaceMaterialProgress(list,feedback,current),10000);
}

async function openWorkspaceMaterialMessage(id,day=null) {
  const epoch=conn.epoch,start=workspace.generation;
  if(!await finishWorkspaceFileEdit() || !workspaceCurrent(start,epoch))return;
  const item=await api("GET",workspaceBase+"/materials/messages/"+encodeURIComponent(id));
  if(!workspaceCurrent(start,epoch))return;
  activateTab("sessions");
  selectWorkspaceView("material");
  const generation=++workspace.generation;
  $("workspace-title").textContent="对话原文";
  $("workspace-feedback").textContent="";
  const back=wsButton("返回输入记录",()=>renderWorkspaceMaterials(++workspace.generation,epoch,day));
  $("workspace-toolbar").replaceChildren(back);
  const section=wsText("section","","workspace-record workspace-material");
  section.setAttribute("aria-label","对话原文");
  section.append(wsText("p",item.text,"workspace-material-text"),renderWorkspaceMaterialAttachments(item.attachments));
  const original=$("transcript").querySelector(`[data-workspace-message-id="${CSS.escape(String(id))}"]`);
  if(original) {
    section.append(wsButton("在主对话中定位",async()=>{
      if(!workspaceCurrent(generation,epoch) || !original.isConnected)return;
      await closeWorkspace();
      original.tabIndex=-1;
      original.focus({preventScroll:true});
      original.scrollIntoView({block:"center"});
    }));
  }
  $("workspace-content").replaceChildren(section);
  back.focus({preventScroll:true});
}
