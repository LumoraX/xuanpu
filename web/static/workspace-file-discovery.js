// 固定链接只携带标识，查找和最近打开都以服务端的当前活动记录为准。
"use strict";

const workspaceFileLookup={dialog:null,controller:null,epoch:0,sequence:0,timer:null};

function workspaceFileLink(id) {
  const address=new URL("/workspace",location.origin);
  const tenant=new URLSearchParams(location.search).get("tenant");
  if(tenant)address.searchParams.set("tenant",tenant);
  address.searchParams.set("file",id);
  return address;
}

async function copyWorkspaceFileLink(item) {
  const link=workspaceFileLink(item.id).href;
  if(navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(link);
      toast("文件链接已复制","info");
      return;
    } catch(error) {
      if(error.name!=="NotAllowedError" && error.name!=="SecurityError")throw error;
    }
  }
  const dialog=wsText("dialog","","file-search-dialog");
  dialog.dataset.workspaceFileDialog="";
  const input=wsText("input","");
  input.readOnly=true;
  input.value=link;
  input.setAttribute("aria-label","文件固定链接");
  dialog.setAttribute("aria-label","文件固定链接");
  dialog.append(input,wsButton("关闭",()=>dialog.close()));
  dialog.addEventListener("close",()=>dialog.remove(),{once:true});
  document.body.append(dialog);
  dialog.showModal();
  input.select();
}

function recordWorkspaceFileOpened(item) {
  if(!item || item.trashed_at || !conn.me?.user_id || !conn.ready)return;
  const epoch=conn.epoch;
  api("POST",workspaceBase+"/file-locations/"+encodeURIComponent(item.id)+"/opened").catch(error=>{
    if(epoch===conn.epoch && ![404,409].includes(error.status) && error.name!=="AbortError")fail(error);
  });
}

function requestedWorkspaceFile() {
  const identifier=new URLSearchParams(location.search).get("file");
  return identifier && /^[A-Za-z0-9_.:-]{1,128}$/.test(identifier) ? identifier : null;
}

function clearWorkspaceFileLink() {
  if(!requestedWorkspaceFile())return;
  const address=new URL(location.href);
  address.searchParams.delete("file");
  history.replaceState(history.state,"",address);
}

async function openWorkspaceRequestedFile() {
  const file=requestedWorkspaceFile();
  if(!file || !conn.me?.user_id || !conn.ready || adminMode)return;
  try {
    await openWorkspaceFileLocation(file);
  } catch(error) {
    if(error.status!==404)throw error;
    await openWorkspace("file",{preserveFileLink:true});
    $("workspace-feedback").textContent="文件不存在、已回收或当前不可访问。";
  }
}

async function openWorkspaceFileLocation(id,{revision,start,end,quote}={}) {
  const generation=workspace.generation,epoch=conn.epoch;
  const preserveLink=requestedWorkspaceFile()===id;
  const item=await api("GET",workspaceBase+"/file-locations/"+encodeURIComponent(id));
  if(!workspaceCurrent(generation,epoch))return false;
  const anchor=typeof quote==="string" ? {start,end,quote} : null;
  if((!anchor || item.data.butler_delivery_id) && revision && revision!==item.data.current_revision) {
    await showWorkspaceLocatedRevision(item,revision,generation,epoch,{anchor,preserveLink});
    return true;
  }
  if(item.data.butler_delivery_id) {
    await openWorkspaceButlerOutput(item);
  } else {
    if(workspace.kind!=="file" || workspace.trashed || workspace.picking || !workspace.files.size) {
      await openWorkspace("file",{preserveFileLink:true});
    }
    if(epoch!==conn.epoch || workspace.kind!=="file" || workspace.trashed || workspace.picking)return false;
    workspace.files.set(id,item);
    if(anchor)await openWorkspaceFileSource(id,revision,anchor,"文件原文");
    else await openWorkspaceTreeFile(id,{preserveFileLink:preserveLink});
  }
  if(anchor && workspace.fileEditor?.item?.id===id && workspace.fileEditor.item.data.current_revision===revision &&
     workspace.fileEditor.body.value.slice(start,end)===quote)focusWorkspaceFileSource(workspace.fileEditor.body,anchor);
  return true;
}

async function showWorkspaceLocatedRevision(item,revision,generation,epoch,{anchor,preserveLink}) {
  if(!await finishWorkspaceFileEdit() || !workspaceCurrent(generation,epoch))return;
  const {items}=await api("GET",`${workspaceBase}/files/${encodeURIComponent(item.id)}/versions`);
  const version=items.find(value=>value.revision===revision);
  if(!version)throw new Error("文件历史版本不可用。");
  const mime=version.mime_type;
  const text=mime?.startsWith("text/") || mime==="application/markdown"
    ? await readWorkspaceFileText(item,revision,Boolean(version.references?.length)) : null;
  await api("GET",workspaceBase+"/file-locations/"+encodeURIComponent(item.id));
  if(!workspaceCurrent(generation,epoch))return;
  selectWorkspaceView(item.data.butler_delivery_id?"butler-delivery":"file",{parent:item.data.parent_id ?? null,preserveFileLink:preserveLink});
  workspace.generation++;
  setWorkspaceTreeActive(item.id);
  renderWorkspaceFileTree();
  $("workspace-feedback").textContent="";
  $("workspace-title").textContent="文件";
  $("workspace-toolbar").replaceChildren(wsButton("查看当前文件",()=>openWorkspaceFileLocation(item.id)));
  const region=wsText("section","","file-editor");
  region.setAttribute("aria-label","文件历史版本");
  region.append(wsText("h1",item.data.name),wsText("p","版本 "+revision,"meta"));
  let mark=null;
  if(text!==null) {
    const body=wsText("p",text,"file-todo-source-text");
    if(anchor && text.slice(anchor.start,anchor.end)===anchor.quote){
      mark=wsText("mark",anchor.quote);
      mark.tabIndex=-1;
      body.replaceChildren(text.slice(0,anchor.start),mark,text.slice(anchor.end));
    }
    region.append(body);
  }
  else region.append(wsButton("下载此版本",()=>downloadWorkspaceFile(item,revision)));
  $("workspace-content").replaceChildren(region);
  recordWorkspaceFileOpened(item);
  if(mark){mark.focus({preventScroll:true});mark.scrollIntoView({block:"center"});}
}

function workspaceFileResultText(hit) {
  const excerpt=wsText("span","","file-search-excerpt");
  if(hit.anchor)excerpt.append(hit.anchor.before,wsText("mark",hit.anchor.quote),hit.anchor.after);
  return excerpt;
}

function workspaceFileResult(hit,action=()=>openWorkspaceFileLocation(hit.id,{revision:hit.anchor ? hit.revision : undefined,...hit.anchor})) {
  const button=wsButton("",action,"ghost file-search-result");
  button.append(wsText("strong",hit.name),wsText("span",hit.path.join(" / ") || (hit.butler?"管家产物":"全部文件"),"meta"));
  if(hit.anchor)button.append(workspaceFileResultText(hit));
  return button;
}

function closeWorkspaceFileLookup() {
  const state=workspaceFileLookup;
  clearTimeout(state.timer);
  state.controller?.abort();
  state.sequence++;
  state.dialog?.remove();
  state.dialog=null;
}

function resetWorkspaceFileDiscovery() {
  closeWorkspaceFileLookup();
  for(const panel of document.querySelectorAll("[data-workspace-file-dialog]"))panel.remove();
}

function openWorkspaceFileLookup(query="") {
  if(!conn.ready || !conn.me?.user_id || adminMode)return;
  const state=workspaceFileLookup;
  if(state.dialog){state.input.focus();return;}
  const dialog=wsText("dialog","","file-search-dialog file-search-palette");
  dialog.dataset.workspaceFileDialog="";
  const input=wsText("input","");
  const results=wsText("div","","file-search-results");
  const feedback=wsText("p","","status");
  input.type="search";
  input.maxLength=160;
  if(typeof query==="string")input.value=query.slice(0,input.maxLength);
  input.placeholder="搜索文件标题或正文";
  input.setAttribute("aria-label","查找文件");
  dialog.setAttribute("aria-label","查找文件");
  feedback.setAttribute("role","status");
  const bar=wsText("div","","file-search-toolbar");
  const icon=wsText("span","","workspace-search-icon");
  icon.setAttribute("aria-hidden","true");
  const close=wsButton("关闭",()=>dialog.close(),"ghost file-search-close");
  const shortcuts=wsText("div","","file-search-shortcuts");
  shortcuts.append(wsText("kbd","↑ ↓"),"选择",wsText("kbd","Enter"),"打开");
  bar.append(icon,input,close);
  dialog.append(bar,feedback,results,shortcuts);
  dialog.addEventListener("close",()=>{if(state.dialog===dialog)closeWorkspaceFileLookup();},{once:true});
  dialog.addEventListener("keydown",event=>navigateWorkspaceFileLookup(event,input,results));
  Object.assign(state,{dialog,input,results,feedback,epoch:conn.epoch});
  input.addEventListener("input",()=>queueWorkspaceFileLookup(state,160));
  document.body.append(dialog);
  dialog.showModal();
  input.focus();
  queueWorkspaceFileLookup(state,0);
}

function navigateWorkspaceFileLookup(event,input,results) {
  if(event.isComposing)return;
  const buttons=Array.from(results.querySelectorAll("button"));
  if(event.key==="Enter" && event.target===input && buttons.length) {
    event.preventDefault();
    buttons[0].click();
  } else if(["ArrowUp","ArrowDown"].includes(event.key) && buttons.length) {
    event.preventDefault();
    const position=[input,...buttons];
    const current=position.indexOf(document.activeElement);
    position[(current+(event.key==="ArrowDown"?1:-1)+position.length)%position.length].focus();
  }
}

function queueWorkspaceFileLookup(state,delay) {
  clearTimeout(state.timer);
  state.controller?.abort();
  const sequence=++state.sequence;
  state.results.replaceChildren();
  state.feedback.textContent="正在查找…";
  state.timer=setTimeout(()=>loadWorkspaceFileLookup(state,sequence),delay);
}

async function loadWorkspaceFileLookup(state,sequence) {
  const query=state.input.value.trim();
  const controller=new AbortController();
  state.controller=controller;
  const active=()=>state.dialog && state.epoch===conn.epoch && state.sequence===sequence;
  try {
    const {items}=query
      ? await api("POST",workspaceBase+"/file-search",{json:{q:query},signal:controller.signal})
      : await api("GET",workspaceBase+"/file-search",{signal:controller.signal});
    if(!active())return;
    state.feedback.textContent=query ? (items.length?"":"没有找到文件。") : (items.length?"最近打开":"还没有打开过文件。");
    state.results.replaceChildren(...items.map(hit=>workspaceFileResult(hit,async()=>{
      state.dialog.close();
      closeWorkspaceFileLookup();
      await openWorkspaceFileLocation(hit.id,{revision:hit.anchor ? hit.revision : undefined,...hit.anchor});
    })));
  } catch(error) {
    if(active() && error.name!=="AbortError")state.feedback.textContent=error.message;
  }
}

document.addEventListener("keydown",event=>{
  if((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase()==="k" &&
     conn.ready && conn.me?.user_id && !adminMode) {
    event.preventDefault();
    openWorkspaceFileLookup();
  }
});
window.addEventListener("popstate",()=>openWorkspaceRequestedFile().catch(fail));
const workspaceFileLookupButton=$("workspace-file-lookup");
const workspaceLookupShortcut=wsText("kbd",/Mac|iPhone|iPad/.test(navigator.userAgentData?.platform || navigator.platform) ? "⌘ K" : "Ctrl K");
workspaceLookupShortcut.setAttribute("aria-hidden","true");
workspaceFileLookupButton.append(workspaceLookupShortcut);
workspaceFileLookupButton.addEventListener("click",openWorkspaceFileLookup);
