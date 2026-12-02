// 段落旁的复选框更新原待办，来源始终定位到创建时的正文版本。
"use strict";

function workspaceFileAnchorAt(text,start,end) {
  if(start===end) {
    const next=text.indexOf("\n",end);
    end=next<0?text.length:next;
    start=start===0?0:text.lastIndexOf("\n",start-1)+1;
  }
  // 长选区也保留可定位的开头，避免在代理对中间切断。
  let limit=Math.min(end,start+2000);
  if(limit<end && /[\uD800-\uDBFF]/u.test(text[limit-1]))limit--;
  const quote=text.slice(start,limit);
  return quote.trim()?{start,end:limit,quote,origin_unique:text.indexOf(quote)===text.lastIndexOf(quote)}:null;
}

function workspaceMatchingAnchor(text,anchor,exactVersion) {
  if(exactVersion && text.slice(anchor.start,anchor.end)===anchor.quote)return anchor;
  if(!anchor.origin_unique)return null;
  const start=text.indexOf(anchor.quote);
  if(start<0 || start!==text.lastIndexOf(anchor.quote))return null;
  return {...anchor,start,end:start+anchor.quote.length};
}

function workspaceSavedSourceRange(editor,anchor,snapshot) {
  const range=workspaceMatchingAnchor(editor.savedText,anchor,snapshot===editor.savedText);
  if(!range)throw new Error("原段落已改动，请从正文重新选择。");
  const dropBOM=editor.savedText.startsWith("\ufeff") && !editor.item.data.references?.length ? 1 : 0;
  return {start:Math.max(0,range.start-dropBOM),end:range.end-dropBOM};
}

function workspaceFileTextPositions(body,offsets) {
  if(!body.isConnected || !body.clientWidth || !offsets.length)return [];
  const style=getComputedStyle(body),lineHeight=parseFloat(style.lineHeight) || 24;
  const limit=Math.max(...offsets)+256;
  const mirror=wsText("div","","file-reference-caret");
  Object.assign(mirror.style,{
    width:body.clientWidth+"px",font:style.font,lineHeight:style.lineHeight,
    letterSpacing:style.letterSpacing,tabSize:style.tabSize,
  });
  const value=document.createTextNode(body.value.slice(0,limit)+"\u200b");
  mirror.append(value);
  document.body.append(mirror);
  const start=mirror.getBoundingClientRect().top;
  const positions=offsets.map(offset=>{
    const range=document.createRange();
    range.setStart(value,offset);
    range.setEnd(value,offset+1);
    const top=range.getBoundingClientRect().top-start;
    return Math.round(Math.round(top/lineHeight)*lineHeight-body.scrollTop);
  });
  mirror.remove();
  return positions;
}

class WorkspaceInlineFileTodos {
  constructor(editor,todos) {
    this.editor=editor;
    this.todos=todos;
    this.region=wsText("section","","file-inline-todos hidden");
    this.region.setAttribute("aria-label","段落待办");
    this.wrap=wsText("div","","file-editor-text");
    this.wrap.append(editor.body,this.region);
    this.observer=new ResizeObserver(()=>this.schedule());
    this.observer.observe(editor.body);
    editor.body.addEventListener("scroll",()=>this.schedule());
  }

  schedule() {
    if(this.frame)return;
    this.frame=requestAnimationFrame(()=>{this.frame=null;this.render();});
  }

  dispose() {
    this.observer.disconnect();
    cancelAnimationFrame(this.frame);
    this.frame=null;
  }

  render() {
    const {body,item,savedText}=this.editor;
    if(!this.editor.current())return;
    const text=body.value;
    const anchors=this.todos.items.flatMap(todo=>{
      const anchor=todo.data.source_anchor;
      if(!anchor)return [];
      const exact=text===savedText && todo.data.source_file_revision===item?.data.current_revision;
      const range=workspaceMatchingAnchor(text,anchor,exact);
      return range?[{todo,offset:range.start}]:[];
    });
    this.region.classList.toggle("hidden",!anchors.length);
    if(!anchors.length){this.region.replaceChildren();return;}
    const active=document.activeElement;
    const focus=this.region.contains(active)?active.closest("[data-todo-id]")?.dataset.todoId:null;
    const positions=workspaceFileTextPositions(body,anchors.map(anchor=>anchor.offset));
    const groups=new Map();
    for(const [index,position] of positions.entries()) {
      if(position<0 || position>=body.clientHeight)continue;
      if(!groups.has(position))groups.set(position,[]);
      groups.get(position).push(anchors[index].todo);
    }
    const openLines=new Set(Array.from(this.region.querySelectorAll("details[open]"),line=>line.dataset.ids));
    this.region.replaceChildren(...Array.from(groups,([top,items])=>this.line(top,items,openLines)));
    if(focus)this.region.querySelector(`[data-todo-id="${CSS.escape(focus)}"] input`)?.focus({preventScroll:true});
  }

  line(top,items,openLines) {
    const multiple=items.length>1;
    const row=wsText(multiple?"details":"div","","file-inline-todo-line");
    row.style.top=top+"px";
    if(multiple) {
      row.dataset.ids=items.map(item=>item.id).join(" ");
      row.open=openLines.has(row.dataset.ids);
      const summary=wsText("summary",String(items.length));
      summary.setAttribute("aria-label",`本行 ${items.length} 条待办`);
      row.append(summary);
    }
    const controls=wsText("div","","file-inline-todo-controls");
    for(const item of items) {
      const done=item.data.status==="done";
      const label=wsText("label",multiple?item.data.title:"");
      label.dataset.todoId=item.id;
      label.title=item.data.title;
      const check=wsText("input","");
      check.type="checkbox";
      check.checked=done;
      check.setAttribute("aria-label",(done?"重新打开待办 ":"完成待办 ")+item.data.title);
      check.addEventListener("change",()=>this.todos.change(item,check));
      label.prepend(check);
      controls.append(label);
    }
    row.append(controls);
    return row;
  }
}

async function openWorkspaceTodoSource(todo) {
  const {source_file_id:id,source_file_revision:revision,source_anchor:anchor}=todo.data;
  return openWorkspaceFileSource(id,revision,anchor,"待办来源");
}

async function openWorkspaceFileSource(id,revision,anchor,label) {
  if(!anchor)return openWorkspaceReferenceTarget({kind:"file",id});
  const generation=workspace.generation,epoch=conn.epoch;
  if(!await finishWorkspaceFileEdit() || !workspaceCurrent(generation,epoch))return;
  const file=await readWorkspaceReferenceTarget("file",id);
  if(!workspaceCurrent(generation,epoch))return;
  workspace.files.set(id,file);
  if(file.data.current_revision===revision && workspaceEditableText(file)) {
    await openWorkspaceTreeFile(id,{preserveFileLink:requestedWorkspaceFile()===id});
    const editor=workspace.fileEditor;
    if(editor?.item?.id!==id || editor.epoch!==epoch || editor.item.data.current_revision!==revision)return;
    if(editor.body.value.slice(anchor.start,anchor.end)!==anchor.quote)throw new Error("来源段落与保存的版本不符。");
    focusWorkspaceFileSource(editor.body,anchor);
    return;
  }
  const {items}=await api("GET",`${workspaceBase}/files/${encodeURIComponent(id)}/versions`);
  const version=items.find(item=>item.revision===revision);
  if(!version)throw new Error("文件的来源版本不可用。");
  const text=await readWorkspaceFileText(file,revision,Boolean(version.references?.length));
  const active=await readWorkspaceReferenceTarget("file",id);
  if(workspaceCurrent(generation,epoch))showWorkspaceFileSource(active,revision,text,anchor,label);
}

function focusWorkspaceFileSource(body,anchor) {
  body.focus({preventScroll:true});
  body.setSelectionRange(anchor.start,anchor.end);
  const [top]=workspaceFileTextPositions(body,[anchor.start]);
  if(top===undefined)return;
  const bounds=body.getBoundingClientRect();
  const pane=$("workspace-content");
  const view=pane.getBoundingClientRect();
  const marker=bounds.top+top;
  if(pane.scrollHeight>pane.clientHeight+1)pane.scrollTop+=marker-view.top-view.height*.43;
  else window.scrollBy(0,marker-innerHeight*.43);
}

function showWorkspaceFileSource(file,revision,text,anchor,label) {
  if(text.slice(anchor.start,anchor.end)!==anchor.quote)throw new Error("来源段落与保存的版本不符。");
  selectWorkspaceView("file",{parent:file.data.parent_id ?? null,preserveFileLink:requestedWorkspaceFile()===file.id});
  workspace.generation++;
  setWorkspaceTreeActive(file.id);
  renderWorkspaceFileTree();
  $("workspace-title").textContent="文件";
  $("workspace-feedback").textContent="";
  $("workspace-toolbar").replaceChildren(wsButton("查看当前文件",()=>openWorkspaceReferenceTarget({kind:"file",id:file.id})));
  const region=wsText("section","","file-editor file-todo-source");
  region.setAttribute("aria-label",label);
  const excerpt=wsText("p","","file-todo-source-text");
  const mark=wsText("mark",anchor.quote);
  mark.tabIndex=-1;
  excerpt.append(text.slice(Math.max(0,anchor.start-300),anchor.start),mark,text.slice(anchor.end,anchor.end+300));
  region.append(wsText("h1",file.data.name),wsText("p",`${label} · 版本 ${revision}`,"meta"),excerpt);
  $("workspace-content").replaceChildren(region);
  recordWorkspaceFileOpened(file);
  mark.focus({preventScroll:true});
  mark.scrollIntoView({block:"center"});
}
