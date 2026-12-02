// 左侧文件树沿用工作区文件与版本，按当前主人保存展开状态。
"use strict";

const workspaceFileTree={expanded:new Set(),children:new Map(),active:null,dragged:null,dropRow:null,moving:false};
const workspaceTreeFileTransfer="application/x-xuanpu-tree-file";

function compareWorkspaceTreeFiles(left,right) {
  const order=(left.file_order ?? Number.MAX_SAFE_INTEGER)-(right.file_order ?? Number.MAX_SAFE_INTEGER);
  if(order)return order;
  const leftName=left.data.name.toLowerCase(),rightName=right.data.name.toLowerCase();
  if(leftName!==rightName)return leftName<rightName?-1:1;
  return left.id.localeCompare(right.id);
}

function setWorkspaceTreeActive(identifier) {
  workspaceFileTree.active=identifier;
  if(identifier)revealWorkspaceTreeParents(workspace.files.get(identifier)?.data.parent_id);
}

function loadWorkspaceTreeExpansion() {
  const user=conn.me;
  const key=user?.user_id ? "xuanpu.fileTree."+JSON.stringify([url(""),user.tenant_id,user.user_id]) : null;
  if(workspaceFileTree.storageKey===key)return;
  workspaceFileTree.storageKey=key;
  workspaceFileTree.expanded.clear();
  if(!key)return;
  try {
    const items=JSON.parse(localStorage.getItem(key) ?? "[]");
    if(!Array.isArray(items))throw new Error("展开状态格式有误");
    for(const id of items)if(typeof id==="string")workspaceFileTree.expanded.add(id);
  } catch(error){toast("未能恢复文件树展开状态 · "+error.message,"info");}
}

function saveWorkspaceTreeExpansion() {
  try {
    const key=workspaceFileTree.storageKey;
    if(key)localStorage.setItem(key,JSON.stringify(Array.from(workspaceFileTree.expanded)));
  } catch(error){toast("未能保存文件树展开状态 · "+error.message,"info");}
}

function setWorkspaceTreeExpanded(identifier,expanded=true) {
  loadWorkspaceTreeExpansion();
  if(expanded===workspaceFileTree.expanded.has(identifier))return;
  if(expanded)workspaceFileTree.expanded.add(identifier);
  else workspaceFileTree.expanded.delete(identifier);
  saveWorkspaceTreeExpansion();
}

function revealWorkspaceTreeParents(parent) {
  loadWorkspaceTreeExpansion();
  let changed=false;
  for(const file of workspaceFilePath(workspace.files,parent)) {
    if(workspaceFileTree.expanded.has(file.id))continue;
    workspaceFileTree.expanded.add(file.id);
    changed=true;
  }
  if(changed)saveWorkspaceTreeExpansion();
}

function resetWorkspaceFileTree() {
  workspaceFileTree.expanded.clear();
  workspaceFileTree.storageKey=null;
  workspaceFileTree.children.clear();
  workspaceFileTree.active=null;
  workspaceFileTree.moving=false;
  finishWorkspaceTreeDrag();
}

function renderWorkspaceTreeRow(item,children) {
  const row=wsText("div","","workspace-tree-row");
  row.dataset.fileId=item.id;
  row.draggable=!workspace.trashed;
  const expanded=children.length>0 && workspaceFileTree.expanded.has(item.id);
  if(children.length) {
    const toggle=wsButton("",()=>{
      setWorkspaceTreeExpanded(item.id,!expanded);
      renderWorkspaceFileTree();
    },"workspace-tree-toggle");
    toggle.setAttribute("aria-label",(expanded?"折叠 ":"展开 ")+item.data.name);
    toggle.setAttribute("aria-expanded",String(expanded));
    row.append(toggle);
  } else {
    row.append(wsText("span","","workspace-tree-spacer"));
  }
  const name=wsButton(item.data.name,()=>openWorkspaceTreeFile(item.id),"workspace-tree-name");
  name.title=item.data.name;
  name.setAttribute("aria-keyshortcuts","Alt+ArrowUp Alt+ArrowDown");
  if(workspaceFileTree.active===item.id)name.setAttribute("aria-current","true");
  row.append(name);
  const add=wsButton("+",()=>createWorkspaceTreeChild(item.id),"workspace-tree-add");
  add.setAttribute("aria-label",`在 ${item.data.name} 下新建子文件`);
  add.title="新建子文件";
  row.append(add);
  return {row,expanded};
}

function renderWorkspaceFileTree() {
  const tree=$("workspace-file-tree"),list=$("workspace-tree-items");
  const visible=workspace.kind==="file" && !workspace.picking;
  tree.classList.toggle("hidden",!visible || workspace.trashed);
  document.body.classList.toggle("workspace-file-browse",visible);
  document.body.classList.toggle("workspace-documents",isWorkspaceDocumentView());
  if(workspaceFileTree.dragged)return;
  if(tree.classList.contains("hidden")) {
    list.replaceChildren();
    return;
  }
  loadWorkspaceTreeExpansion();
  const currentFocus=document.activeElement?.closest(".workspace-tree-row");
  const focusedToggle=document.activeElement?.classList.contains("workspace-tree-toggle");
  const focusedAdd=document.activeElement?.classList.contains("workspace-tree-add");
  const scroll=list.scrollTop;
  const children=new Map();
  for(const file of workspace.files.values()) {
    if(file.data.butler_delivery_id)continue;
    const parent=file.data.parent_id ?? null;
    if(!children.has(parent))children.set(parent,[]);
    children.get(parent).push(file);
  }
  for(const siblings of children.values())siblings.sort(compareWorkspaceTreeFiles);
  workspaceFileTree.children=children;
  list.replaceChildren();
  const pending=[{group:list,items:children.get(null) ?? []}];
  const visibleIds=new Set();
  for(const {group,items} of pending) {
    for(const file of items) {
      if(visibleIds.has(file.id))continue;
      visibleIds.add(file.id);
      const entry=wsText("li",""),nested=children.get(file.id) ?? [];
      const {row,expanded}=renderWorkspaceTreeRow(file,nested);
      entry.append(row);
      group.append(entry);
      if(expanded) {
        const sublist=wsText("ul","","workspace-tree-branch");
        entry.append(sublist);
        pending.push({group:sublist,items:nested});
      }
      if(currentFocus?.dataset.fileId===file.id) {
        const selector=focusedToggle?".workspace-tree-toggle":focusedAdd?".workspace-tree-add":".workspace-tree-name";
        row.querySelector(selector)?.focus({preventScroll:true});
      }
    }
  }
  list.scrollTop=scroll;
}

async function createWorkspaceTreeChild(identifier) {
  const epoch=conn.epoch;
  if(workspaceFileTree.moving || workspace.picking || workspace.trashed)return;
  if(workspace.fileEditor && !await finishWorkspaceFileEdit())return;
  const parent=workspace.files.get(identifier);
  if(epoch!==conn.epoch || !parent || parent.data.butler_delivery_id || parent.trashed_at)return;
  selectWorkspaceView("file",{parent:identifier});
  setWorkspaceTreeExpanded(identifier);
  return createTextFile();
}

async function openWorkspaceTreeFile(identifier,{preserveFileLink=false}={}) {
  const epoch=conn.epoch;
  const opened=workspace.fileEditor?.item;
  const listed=workspace.files.get(identifier);
  if(workspaceFileTree.moving || (opened?.id===identifier && opened.version===listed?.version))return;
  if(workspace.fileEditor && !await finishWorkspaceFileEdit())return;
  const item=workspace.files.get(identifier);
  if(!item || epoch!==conn.epoch)return;
  if(item.kind==="folder")return openWorkspaceSubfiles(item);
  const parent=item.data.parent_id ?? null;
  selectWorkspaceView("file",{parent,preserveFileLink});
  setWorkspaceTreeActive(identifier);
  renderWorkspaceFileTree();
  if(workspaceEditableText(item))return openTextFileEditor(item);
  const nextGeneration=workspace.generation+1;
  await refreshWorkspace();
  if(workspaceCurrent(nextGeneration,epoch)) {
    const card=$("workspace-content").querySelector(`[data-file-id="${CSS.escape(identifier)}"] h3`);
    if(card) {
      card.tabIndex=-1;
      card.focus();
      recordWorkspaceFileOpened(item);
    }
  }
}

function workspaceTreeSiblings(parent) {
  return workspaceFileTree.children.get(parent) ?? [];
}

function workspaceTreeDrop(event) {
  const source=workspaceFileTree.dragged;
  const target=event.target.closest(".workspace-tree-row, #workspace-tree-root-drop");
  if(!source || !target)return null;
  if(target.id==="workspace-tree-root-drop")return {target,parent:null,before:null,zone:"inside"};
  const file=workspace.files.get(target.dataset.fileId);
  if(!file || file.id===source)return null;
  const parent=file.data.parent_id ?? null;
  const bounds=target.getBoundingClientRect();
  const ratio=(event.clientY-bounds.top)/bounds.height;
  if(ratio<0.24)return {target,parent,before:file.id,zone:"before"};
  if(ratio>0.76) {
    const siblings=workspaceTreeSiblings(parent).filter(item=>item.id!==source);
    const next=siblings[siblings.findIndex(item=>item.id===file.id)+1];
    return {target,parent,before:next?.id ?? null,zone:"after"};
  }
  return {target,parent:file.id,before:null,zone:"inside"};
}

function canMoveWorkspaceTreeFile(identifier,{parent,before,zone}) {
  const source=workspace.files.get(identifier);
  if(!source || workspace.kind!=="file" || workspace.picking || workspace.trashed)return false;
  if(workspaceFilePath(workspace.files,parent).some(file=>file.id===identifier))return false;
  if((source.data.parent_id ?? null)!==parent)return true;
  if(zone==="inside")return false;
  const siblings=workspaceTreeSiblings(parent),index=siblings.findIndex(file=>file.id===identifier);
  return before!==(siblings[index+1]?.id ?? null);
}

async function moveWorkspaceTreeFile(identifier,destination) {
  if(workspaceFileTree.moving || !canMoveWorkspaceTreeFile(identifier,destination))return;
  const generation=workspace.generation,epoch=conn.epoch,editor=workspace.fileEditor;
  workspaceFileTree.moving=true;
  try {
    const move=async()=>{
      if(!workspaceCurrent(generation,epoch) || !canMoveWorkspaceTreeFile(identifier,destination))return;
      const file=workspace.files.get(identifier);
      const {item,siblings}=await api("POST",`${workspaceBase}/items/${encodeURIComponent(identifier)}/move`,{
        json:{version:file.version,parent_id:destination.parent,before_id:destination.before},
      });
      if(epoch!==conn.epoch)return;
      for(const sibling of siblings)workspace.files.set(sibling.id,sibling);
      const activeEditor=workspace.fileEditor;
      if(activeEditor?.current() && activeEditor.item?.id===identifier && activeEditor.item.version<item.version) {
        activeEditor.item=item;
        workspace.parent=item.data.parent_id ?? null;
        const back=$("workspace-toolbar").querySelector(".file-editor-back");
        back.textContent=workspace.files.get(workspace.parent)?.data.name ?? "文件";
        back.title=back.textContent;
      }
      revealWorkspaceTreeParents(destination.parent);
      if(!editor && workspaceCurrent(generation,epoch))await refreshWorkspace();
      else renderWorkspaceFileTree();
      toast((file.data.parent_id ?? null)===destination.parent?"文件顺序已更新":"文件已移动","info");
    };
    if(editor)await editor.enqueue(async()=>{if(await editor.save())await move();});
    else await move();
  } finally {
    if(epoch===conn.epoch)workspaceFileTree.moving=false;
  }
}

function setWorkspaceTreeDrop(target,zone) {
  const current=workspaceFileTree.dropRow;
  if(current!==target)current?.removeAttribute("data-drop-zone");
  workspaceFileTree.dropRow=target;
  if(target)target.dataset.dropZone=zone;
}

function finishWorkspaceTreeDrag() {
  workspaceFileTree.dragged=null;
  setWorkspaceTreeDrop(null);
  $("workspace-tree-root-drop").classList.add("hidden");
  renderWorkspaceFileTree();
}

$("workspace-file-tree").addEventListener("dragstart",event=>{
  const row=event.target.closest(".workspace-tree-row");
  if(!row?.draggable || workspaceFileTree.moving || !event.dataTransfer) {
    event.preventDefault();
    return;
  }
  workspaceFileTree.dragged=row.dataset.fileId;
  event.dataTransfer.setData(workspaceTreeFileTransfer,workspaceFileTree.dragged);
  // 文件树内移动记录，正文接收同一记录的引用。
  const file=workspace.files.get(workspaceFileTree.dragged);
  event.dataTransfer.effectAllowed=file?.kind==="file" ? "copyMove" : "move";
  $("workspace-tree-root-drop").classList.remove("hidden");
});
$("workspace-file-tree").addEventListener("dragover",event=>{
  const drop=workspaceTreeDrop(event);
  if(!drop || !canMoveWorkspaceTreeFile(workspaceFileTree.dragged,drop)) {
    setWorkspaceTreeDrop(null);
    return;
  }
  event.preventDefault();
  event.dataTransfer.dropEffect="move";
  setWorkspaceTreeDrop(drop.target,drop.zone);
});
$("workspace-file-tree").addEventListener("dragleave",event=>{
  if(!event.currentTarget.contains(event.relatedTarget))setWorkspaceTreeDrop(null);
});
$("workspace-file-tree").addEventListener("drop",event=>{
  const drop=workspaceTreeDrop(event),identifier=workspaceFileTree.dragged;
  if(!identifier)return;
  event.preventDefault();
  if(drop)moveWorkspaceTreeFile(identifier,drop).catch(fail);
  finishWorkspaceTreeDrag();
});
$("workspace-file-tree").addEventListener("dragend",finishWorkspaceTreeDrag);
$("workspace-file-tree").addEventListener("keydown",event=>{
  const button=event.target.closest(".workspace-tree-name");
  if(!button || !event.altKey || !["ArrowUp","ArrowDown"].includes(event.key))return;
  event.preventDefault();
  const id=button.closest(".workspace-tree-row").dataset.fileId;
  const parent=workspace.files.get(id)?.data.parent_id ?? null;
  const siblings=workspaceTreeSiblings(parent),index=siblings.findIndex(file=>file.id===id);
  const up=event.key==="ArrowUp";
  if((up && index<=0) || (!up && index>=siblings.length-1))return;
  const before=siblings[index+(up?-1:2)]?.id ?? null;
  moveWorkspaceTreeFile(id,{parent,before,zone:"before"}).catch(fail);
});
