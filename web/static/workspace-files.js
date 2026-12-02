// 文件层级、版本、回收站和附件共享服务端个人空间。
"use strict";
function fileSize(bytes) { return bytes>=1048576?(bytes/1048576).toFixed(1)+" MB":bytes>=1024?(bytes/1024).toFixed(1)+" KB":bytes+" B"; }
function isWorkspaceFileNode(item) { return item.kind==="file" || item.kind==="folder"; }
function workspaceFilePath(nodes,identifier) {
  const chain=[],seen=new Set();
  while(identifier && !seen.has(identifier)) {
    seen.add(identifier);
    const node=nodes.get(identifier);
    if(!node)break;
    chain.push(node);
    identifier=node.data.parent_id;
  }
  return chain.reverse();
}
function openWorkspaceSubfiles(item) {
  return openWorkspace("file",{parent:item.id,picking:workspace.picking});
}
function renderFileToolbar(box) {
  const upload=document.createElement("input");upload.type="file";upload.multiple=true;upload.className="hidden";upload.setAttribute("aria-label","上传文件");
  upload.addEventListener("change",()=>uploadWorkspaceFiles(upload.files,{parent:workspace.parent}).catch(fail));
  const tools=wsText("div","","file-list-toolbar");
  const secondary=[wsButton("刷新",refreshWorkspace)];
  if(!workspace.trashed) {
    tools.append(upload,wsButton(workspace.parent?"新建子文件":"新建文件",()=>createTextFile(),"file-list-create"),
      wsButton("上传文件",()=>upload.click(),"ghost file-list-quiet"));
    secondary.unshift(wsButton("关联在线文件",()=>editWorkspaceRecord("file")));
  }
  const search=document.createElement("input");search.type="search";search.placeholder="筛选名称、标签";search.setAttribute("aria-label","搜索文件");search.value=workspace.search;
  search.addEventListener("change",()=>{workspace.search=search.value.trim();return refreshWorkspace();});
  tools.append(search);
  if(!workspace.trashed && !workspace.parent && !workspace.picking)tools.append(workspaceFileDateFilter());
  tools.append(wsButton(workspace.trashed?"返回文件":"回收站",()=>{workspace.trashed=!workspace.trashed;workspace.parent=null;workspace.fileDate="";return refreshWorkspace();},"ghost file-list-quiet"),
    workspaceFileListMenu(secondary,"更多文件列表操作"));
  const chain=workspaceFilePath(workspace.files,workspace.parent);
  box.append(tools);
  if(chain.length)box.append(workspaceFileListLocation(chain));
}

function workspaceFileDateFilter() {
  const group=wsText("div","","file-list-date-filter");
  const label=wsText("label","归属日期");
  const input=document.createElement("input");
  input.type="date";
  input.value=workspace.fileDate;
  input.setAttribute("aria-label","按归属日期筛选");
  const clear=wsButton("清除日期",()=>{
    input.value="";
    apply();
    input.focus();
  },"ghost file-list-quiet");
  function apply() {
    workspace.fileDate=input.value;
    clear.hidden=!input.value;
    $("workspace-content").replaceChildren();
    renderWorkspaceFiles(workspace.items);
  }
  input.addEventListener("change",apply);
  clear.hidden=!input.value;
  label.append(input);
  group.append(label,clear);
  return group;
}

function workspaceFileListLocation(chain) {
  const crumbs=wsText("nav","","workspace-breadcrumb file-list-location");
  crumbs.setAttribute("aria-label","文件位置");
  crumbs.append(wsButton("全部文件",()=>openWorkspace("file",{picking:workspace.picking}),"ghost file-list-quiet"));
  for(const node of chain) {
    const separator=wsText("span","/","file-list-separator");
    separator.setAttribute("aria-hidden","true");
    crumbs.append(separator,wsButton(node.data.name,()=>openWorkspaceSubfiles(node),"ghost file-list-quiet"));
  }
  const parent=chain.at(-1);
  if(!workspace.picking && workspaceEditableText(parent))crumbs.append(wsButton("编辑上级文件",()=>openTextFileEditor(parent),"ghost file-list-quiet file-list-edit-parent"));
  return crumbs;
}

function workspaceFileExtension(name) {
  const value=String(name || "").trim().toLowerCase(),dot=value.lastIndexOf(".");
  return dot>0 && dot<value.length-1 ? value.slice(dot+1) : "";
}

function workspaceEditableText(item) {
  if(item?.kind!=="file" || item.data.source_url)return false;
  const ext=workspaceFileExtension(item?.data?.name),mime=String(item?.data?.mime_type || "").toLowerCase();
  return ["md","markdown","txt","text"].includes(ext) || mime.startsWith("text/") || mime==="application/markdown";
}

async function createTextFile(text="") {
  const editor=mountWorkspaceFileEditor(null,text,++workspace.generation,conn.epoch);
  if(!text && await editor.recovery.offer())return true;
  return editor.flush();
}

async function createWorkspaceChildFile(editor,text="") {
  if(!editor.current() || !await finishWorkspaceFileEdit())return false;
  selectWorkspaceView("file",{parent:editor.item.id});
  return createTextFile(text);
}

async function readWorkspaceFileText(item,revision=item.data.current_revision,keepBOM=Boolean(item.data.references?.length)) {
  const path=`${workspaceBase}/files/${encodeURIComponent(item.id)}/content?revision=${revision}`;
  const response=await fetch(url(path),{...requestOptions(),headers:headers()});
  if(!response.ok){let message="读取文件失败";try{const body=await response.json();message=body.error?.message || message;}catch{}throw new Error(message);}
  const text=keepBOM ? new TextDecoder("utf-8",{ignoreBOM:true}).decode(await response.arrayBuffer()) : await response.text();
  return text.replace(/\r\n?/g,"\n");
}

function renderPlainMarkdownPreview(container,editor) {
  container.replaceChildren();
  let offset=0,referenceIndex=0,list=null;
  const references=editor.references.items;
  for(const line of editor.body.value.split("\n")) {
    const trimmed=line.trim(),marker=trimmed.match(workspaceFileLineMarker);
    const format=marker?.[1] || "";
    const listTag=/^\d/u.test(format)?"ol":["-","*"].includes(format)?"ul":"";
    const node=document.createElement(format.startsWith("#") ? "h"+format.length : listTag ? "li" : "p");
    let start=line.length-line.trimStart().length+(marker?.[0].length ?? 0);
    const end=line.trimEnd().length;
    while(referenceIndex<references.length && references[referenceIndex].start<offset+line.length) {
      const ref=references[referenceIndex++],index=ref.start-offset;
      if(index<start || ref.end>offset+end)continue;
      appendWorkspaceFilePreviewText(node,line.slice(start,index));
      node.append(workspaceReferenceButton(ref,editor));
      start=ref.end-offset;
    }
    appendWorkspaceFilePreviewText(node,line.slice(start,end));
    if(listTag) {
      if(list?.localName!==listTag){list=document.createElement(listTag);container.append(list);}
      list.append(node);
    } else {list=null;container.append(node);}
    offset+=line.length+1;
  }
}

function renderPersonAssociationPanel(container,editor) {
  const count=(editor.item.data.person_ids || []).length;
  const status=wsText("p",count ? `已固定关联 ${count} 位人物` : "尚未固定人物关联","meta");
  status.setAttribute("role","status");
  const matchesBox=wsText("div","");
  let saving=false;
  function showMatches(matches) {
    matchesBox.replaceChildren();
    const linked=new Set(editor.item.data.person_ids || []);
    for(const match of matches) {
      const row=wsText("div","","file-editor-person-row");
      row.append(wsText("span",`“${match.text}” · ${match.start+1}-${match.end}`,"meta"));
      const candidates=match.candidates.map(candidate=>({
        id:candidate.person_id,
        label:[candidate.name || candidate.label,candidate.organization,candidate.title].filter(Boolean).join(" · "),
      }));
      for(const candidate of candidates) {
        const duplicate=candidates.some(other=>other.id!==candidate.id && other.label===candidate.label);
        const label=duplicate ? `${candidate.label}（${candidate.id.slice(-8)}）` : candidate.label;
        const selected=linked.has(candidate.id);
        const action=wsButton((selected ? "已关联 · " : "关联 · ")+label,()=>linkPerson(candidate.id,matches));
        action.disabled=selected;
        row.append(action);
      }
      matchesBox.append(row);
    }
  }
  async function linkPerson(personId,matches) {
    if(saving)return;
    saving=true;
    button.disabled=true;
    try {
      if(!await editor.associate(personId))return;
      status.textContent=`已固定关联 ${editor.item.data.person_ids.length} 位人物`;
      showMatches(matches);
    } catch(error){status.textContent=error.status===409?"文件已更新，请返回后重新打开。":error.message;}
    finally{saving=false;button.disabled=false;}
  }
  const button=wsButton("识别输入中的人物",async()=>{
    button.disabled=true;matchesBox.replaceChildren();status.textContent="正在查找已有姓名和别名…";
    try {
      const {items}=await api("POST","/v1/people/mentions",{json:{text:editor.body.value,limit:50}});
      status.textContent=items.length ? "请选择要固定关联的人物，后续同名输入不会改写它。" : "没有找到已有人物或别名。";
      showMatches(items);
    } catch(error){status.textContent=error.message;}
    finally{button.disabled=false;}
  },"");
  container.append(status,button,matchesBox);
}

class WorkspaceFileDraft {
  constructor(item,text,title,body,feedback,retry,generation,epoch,references) {
    this.dates=workspaceEditorDateFields(this);
    this.item=item;
    this.savedText=text;
    this.title=title;
    this.body=body;
    this.feedback=feedback;
    this.retry=retry;
    this.generation=generation;
    this.epoch=epoch;
    this.parent=item ? item.data.parent_id : workspace.parent;
    this.names=new Set(Array.from(workspace.files.values())
      .filter(record=>record.id!==item?.id && record.data.parent_id===this.parent)
      .map(record=>record.data.name));
    this.defaultName=this.untitledName();
    this.title.placeholder=this.defaultName;
    this.operation=Promise.resolve();
    this.attempt=null;
    this.references=new WorkspaceFileReferences(this,references);
    this.savedReferences=references;
    this.todos=new WorkspaceFileTodos(this);
    this.questions=new WorkspaceFileQuestions(this);
    this.projectTodos=new WorkspaceFileProjectTodos(this);
    this.recovery=new WorkspaceFileRecovery(this);
    this.attachments=new WorkspaceFileAttachments(this);
    this.outline=workspaceFileHeadingOutline(this);
    this.context=new WorkspaceFileContext(this);
  }

  get item() { return this.record; }

  set item(record) {
    this.record=record;
    this.dates.render(record);
    this.dates.root.classList.toggle("hidden",!record);
  }

  untitledName() {
    let name="未命名",number=1;
    while(this.names.has(name))name="未命名 "+(++number);
    return name;
  }

  current() {
    return workspace.fileEditor===this && workspaceCurrent(this.generation,this.epoch);
  }

  name() {
    return this.title.value.trim() || this.defaultName;
  }

  dirty() {
    return Boolean(this.recovery?.conflict || this.forceWrite || this.attempt) || !this.item || this.item.data.name!==this.name() ||
      this.savedText!==this.body.value || this.savedReferences!==this.references.items;
  }

  dispose() {
    clearTimeout(this.timer);
    this.recovery.dispose();
    this.context.dispose();
    this.references.close();this.todos.inline.dispose();this.questions.dispose();this.projectTodos.dispose();
  }

  schedule() {
    clearTimeout(this.timer);
    this.todos.inline.schedule();
    this.outline.update();
    this.recovery.persist();
    if(this.recovery.conflict)return;
    this.setStatus(this.dirty() ? "等待保存…" : "已保存");
    this.timer=setTimeout(()=>this.flush().catch(fail),1200);
  }

  setStatus(text,failed=false) {
    if(this.feedback.textContent!==text)this.feedback.textContent=text;
    this.feedback.classList.toggle("file-save-error",failed);
    this.retry.classList.toggle("hidden",!failed);
  }

  enqueue(action) {
    const operation=this.operation.then(action);
    this.operation=operation.then(()=>undefined,()=>undefined);
    return operation;
  }

  flush() {
    clearTimeout(this.timer);
    return this.enqueue(()=>this.save());
  }

  async save() {
    if(this.recovery.conflict)return false;
    while(this.current() && this.dirty()) {
      const draft=this.attempt ?? {name:this.name(),text:this.body.value,references:this.references.items,requestId:crypto.randomUUID()};
      this.attempt=draft;
      await this.recovery.persist();
      if(!this.current())return false;
      this.setStatus("正在保存…");
      try {
        const created=!this.item;
        const saved=await this.write(draft);
        if(!this.current())return false;
        const nameChanged=this.item?.data.name!==saved.data.name;
        this.item=saved;
        workspace.files.set(saved.id,saved);
        if(created){this.recovery.created(saved);setWorkspaceTreeActive(saved.id);recordWorkspaceFileOpened(saved);}
        if(nameChanged)renderWorkspaceFileTree();
        this.savedText=draft.text;
        this.savedReferences=draft.references;
        this.todos.inline.schedule();
        this.attempt=null;
        this.forceWrite=false;
        await this.recovery.persist();
        if(created)refreshWorkspaceSummary().catch(fail);
      } catch(error) {
        if(!this.current())return false;
        if(error.status && error.status<500)this.attempt=null;
        const nameCollision=error.message==="同一目录已有同名文件或文件夹";
        if(error.status===409 && error.message==="记录版本已变化，请刷新后重试")this.recovery.showConflict();
        this.recovery.persist();
        if(!this.item && !this.title.value.trim() && nameCollision) {
          this.names.add(draft.name);
          this.defaultName=this.untitledName();
          this.title.placeholder=this.defaultName;
          continue;
        }
        if(!this.recovery.conflict) {
          this.setStatus("保存失败 · "+(nameCollision?"同级已有同名文件":error.message),true);
          this.recovery.showFailure();
        }
        return false;
      }
    }
    if(!this.current())return false;
    this.recovery.clearFailure();
    this.setStatus("已保存");
    return true;
  }

  write(draft) {
    const params=new URLSearchParams({request_id:draft.requestId});
    const method=this.item ? "PUT" : "POST";
    let path=workspaceBase+"/files";
    if(this.item) {
      path+=`/${encodeURIComponent(this.item.id)}/content`;
      params.set("version",String(this.item.version));
    } else if(this.parent)params.set("parent_id",this.parent);
    if(draft.name!==this.item?.data.name)params.set("name",draft.name);
    const headers={"Content-Type":this.item?.data.mime_type || "text/plain"};
    if(draft.references.length) {
      if(!headers["Content-Type"].startsWith("text/") && headers["Content-Type"]!=="application/markdown")headers["Content-Type"]="text/plain";
      headers["X-Workspace-References"]=JSON.stringify(draft.references);
    }
    return api(method,path+"?"+params,{body:draft.text,headers});
  }

  associate(personId) {
    return this.enqueue(async()=>{
      if(!await this.save())return false;
      const item=this.item;
      this.item=await api("PUT",`${workspaceBase}/files/${encodeURIComponent(item.id)}/people`,{
        json:{person_ids:[...new Set([...(item.data.person_ids || []),personId])],version:item.version},
      });
      if(!this.current())return false;
      workspace.files.set(this.item.id,this.item);
      return true;
    });
  }
}

function renderWorkspaceFileActions(editor) {
  const menu=wsText("details","","file-editor-menu"),summary=wsText("summary","⋯");
  summary.setAttribute("aria-label","文件操作");
  const actions=wsText("div","","file-editor-actions");
  const panel=wsText("section","","file-editor-panel hidden");
  function dismiss() {
    menu.open=false;
    panel.classList.add("hidden");
    panel.replaceChildren();
  }
  function openPanel(title) {
    dismiss();
    const close=wsButton("关闭",()=>{dismiss();summary.focus();});
    close.setAttribute("aria-label","关闭面板");
    const header=wsText("div","","file-editor-panel-header");
    header.append(wsText("h3",title),close);
    const content=wsText("div","");
    panel.setAttribute("aria-label",title);
    panel.replaceChildren(header,content);
    panel.classList.remove("hidden");
    close.focus();
    return content;
  }
  if(!editor.item?.data.butler_delivery_id)actions.append(wsButton("新建子文件",()=>createWorkspaceChildFile(editor)),wsButton("打开子文件",async()=>{
    menu.open=false;
    if(await editor.flush())return openWorkspaceSubfiles(editor.item);
  }));
  actions.append(wsButton("预览",()=>{
    const preview=openPanel("预览");
    preview.id="workspace-file-preview";
    preview.className="file-editor-preview";
    renderPlainMarkdownPreview(preview,editor);
  }),wsButton("引用对象",()=>{
    return renderWorkspaceReferencePanel(openPanel("引用对象"),editor);
  }),wsButton("版本记录",async()=>{
    menu.open=false;
    if(!editor.item && !await editor.flush())return;
    const content=openPanel("版本记录"),item=editor.item;
    content.textContent="正在读取…";
    try {
      const {items}=await api("GET",`${workspaceBase}/files/${encodeURIComponent(item.id)}/versions`);
      if(!content.isConnected)return;
      content.replaceChildren();
      renderWorkspaceFileVersions(content,item,items,editor);
    } catch(error){content.textContent=error.message;}
  }),wsButton("人物关联",async()=>{
    menu.open=false;
    if(await editor.flush())renderPersonAssociationPanel(openPanel("人物关联"),editor);
  }),wsButton("下载",async()=>{
    menu.open=false;
    if(await editor.flush())await downloadWorkspaceFile(editor.item);
  }),wsButton("复制文件链接",async()=>{
    menu.open=false;
    if(await editor.flush())return copyWorkspaceFileLink(editor.item);
  }),wsButton("被引用",async()=>{
    menu.open=false;
    if(await editor.flush())return openWorkspaceBacklinks({kind:"file",id:editor.item.id});
  }));
  if(editor.item?.data.butler_delivery_id && typeof openWorkspaceButlerOutputSources==="function")actions.append(wsButton("查看整理来源",()=>{
    dismiss();return openWorkspaceButlerOutputSources(editor.item);
  }));
  if(!editor.item?.data.butler_delivery_id && typeof openWorkspaceButlerDelivery==="function")actions.append(wsButton("交给管家整理",()=>{
    dismiss();return openWorkspaceButlerDelivery(editor);
  }));
  menu.append(summary,actions);
  const controls=wsText("div","","file-editor-controls");
  controls.append(menu,panel);
  controls.addEventListener("keydown",event=>{
    if(event.key!=="Escape" || (!menu.open && panel.classList.contains("hidden")))return;
    event.preventDefault();dismiss();summary.focus();
  });
  editor.title.addEventListener("focus",dismiss);
  editor.body.addEventListener("focus",dismiss);
  return controls;
}

function addWorkspaceFileCommands(canvas,editor) {
  const body=editor.body;
  const menu=wsText("div","","file-command-menu hidden");
  menu.setAttribute("role","group");menu.setAttribute("aria-label","文件命令");
  let selection=null;

  function dismiss(restore=false) {
    menu.classList.add("hidden");
    if(restore && selection) {
      body.focus({preventScroll:true});
      body.setSelectionRange(selection.start,selection.end);
    }
  }
  function open() {
    const start=body.selectionStart,end=body.selectionEnd;
    selection={start,end};
    const activeSelection=start!==end;
    const text=activeSelection?body.value.slice(start,end):body.value;
    const child=content=>{
      dismiss(true);
      return createWorkspaceChildFile(editor,content);
    };
    menu.replaceChildren();
    if(!editor.item?.data.butler_delivery_id) {
      menu.append(wsButton("新建子文件",()=>child("")));
      if(text)menu.append(wsButton(activeSelection?"复制选中内容到子文件":"复制正文到子文件",()=>child(text)));
    }
    menu.append(wsButton("新建待办",()=>{
      dismiss(true);
      const anchor=workspaceFileAnchorAt(body.value,start,end);
      editor.todos.open(activeSelection?text:(anchor?.quote ?? ""),anchor,body.value);
    }));
    if(activeSelection)menu.append(wsButton("问管家",()=>{dismiss(true);editor.questions.open();}));
    menu.append(wsButton("插入项目待办清单",()=>{dismiss(true);return editor.projectTodos.open();}));
    for(const [label,marker] of Object.entries(workspaceFileFormats))menu.append(wsButton(label,()=>{
      dismiss(true);workspaceFormatFileLine(editor,marker,start);
    }));
    menu.append(wsButton("插入链接",()=>{dismiss(true);openWorkspaceFileLinkForm(editor,start,end);}),
      wsButton("插入附件",()=>{dismiss(true);editor.attachments.picker.click();}));
    menu.append(wsButton("输入 /",()=>{
      dismiss(true);
      editor.references.replace(start,end,"/");
    }));
    menu.classList.remove("hidden");
    const bounds=body.getBoundingClientRect();
    menu.style.left=Math.max(12,Math.min(bounds.left,innerWidth-menu.offsetWidth-12))+"px";
    menu.style.top=Math.max(12,Math.min(bounds.top+12,innerHeight-menu.offsetHeight-12))+"px";
    menu.firstElementChild.focus({preventScroll:true});
  }
  body.addEventListener("keydown",event=>{
    if(event.key!=="/" || event.isComposing || event.keyCode===229 || event.metaKey || event.ctrlKey || event.altKey)return;
    const cursor=body.selectionStart;
    const lineStart=body.value.lastIndexOf("\n",cursor-1)+1;
    if(cursor===body.selectionEnd && body.value.slice(lineStart,cursor).trim())return;
    event.preventDefault();open();
  });
  menu.addEventListener("focusout",event=>{if(!menu.contains(event.relatedTarget))dismiss();});
  menu.addEventListener("keydown",event=>{
    if(event.key==="Escape") {
      event.preventDefault();dismiss(true);
    } else if(event.key==="ArrowDown" || event.key==="ArrowUp") {
      event.preventDefault();
      const buttons=Array.from(menu.children),step=event.key==="ArrowDown"?1:-1;
      const index=buttons.indexOf(document.activeElement);
      buttons[(index+step+buttons.length)%buttons.length].focus();
    }
  });
  canvas.append(menu);
}

function mountWorkspaceFileEditor(item,text,generation,epoch,references=item?.data.references ?? []) {
  const canvas=wsText("article","","file-editor");
  const title=wsText("input","","file-editor-title");
  title.type="text";title.setAttribute("aria-label","文件标题");title.maxLength=255;title.value=item?.data.name || "";
  const body=wsText("textarea","","file-editor-body");
  body.setAttribute("aria-label","文件正文");body.placeholder="开始写…";body.value=text;
  const status=wsText("span",item ? "已保存" : "","file-editor-status");
  status.id="file-editor-status";status.setAttribute("role","status");
  const retry=wsButton("重试保存",()=>editor.flush(),"ghost hidden");
  const editor=new WorkspaceFileDraft(item,text,title,body,status,retry,generation,epoch,references);
  workspace.fileEditor=editor;
  if(item)recordWorkspaceFileOpened(item);
  enableWorkspaceFileReferenceDrop(editor);
  setWorkspaceTreeActive(item?.id ?? null);
  renderWorkspaceFileTree();
  const parent=workspace.files.get(workspace.parent);
  const back=wsButton(parent?.data.name || (workspace.kind==="butler-delivery" ? "管家产物" : "文件"),refreshWorkspace);
  back.setAttribute("aria-label","返回文件");
  back.classList.add("file-editor-back");
  back.title=back.textContent;
  const toolbar=wsText("div","","file-editor-bar");
  toolbar.append(back,status,retry,editor.questions.jump,editor.outline.menu,editor.context.button,renderWorkspaceFileActions(editor));
  for(const field of [title,body]) {
    field.addEventListener("input",event=>{if(!event.isComposing)editor.schedule();});
    field.addEventListener("compositionend",()=>editor.schedule());
  }
  title.addEventListener("keydown",event=>{
    if(event.key==="Enter" && !event.isComposing && event.keyCode!==229){event.preventDefault();body.focus();}
  });
  canvas.append(title,editor.dates.root,editor.recovery.notice,editor.attachments.picker,editor.todos.inline.wrap,
    editor.attachments.notice,editor.context.root,editor.references.menu,editor.questions.actions,editor.questions.popup,
    editor.projectTodos.root,editor.questions.root,editor.todos.root);
  addWorkspaceFileCommands(canvas,editor);
  document.body.classList.add("workspace-writing");
  $("workspace-feedback").textContent="";
  $("workspace-toolbar").replaceChildren(toolbar);
  $("workspace-content").replaceChildren(canvas);
  $("workspace-content").scrollTop=0;
  (item ? body : title).focus();
  if(item){editor.todos.load();editor.questions.load();editor.projectTodos.load();editor.recovery.offer();}
  return editor;
}

async function openTextFileEditor(item) {
  const generation=++workspace.generation,epoch=conn.epoch;
  $("workspace-toolbar").replaceChildren(wsButton("返回文件",refreshWorkspace),wsText("span","正在读取…","status"));
  $("workspace-content").replaceChildren();
  try {
    const text=await readWorkspaceFileText(item);
    if(workspaceCurrent(generation,epoch))mountWorkspaceFileEditor(item,text,generation,epoch);
  } catch(error) {
    if(!workspaceCurrent(generation,epoch))return;
    $("workspace-toolbar").replaceChildren(wsButton("返回文件",refreshWorkspace));
    $("workspace-content").replaceChildren(wsText("p",error.message,"status"));
  }
}
function renderWorkspaceFiles(items) {
  const box=$("workspace-content");
  const selectedDate=workspace.parent===null && workspace.fileDate;
  const files=items.filter(item=>selectedDate
    ? item.kind==="file" && item.data.document_date===selectedDate
    : isWorkspaceFileNode(item) && (workspace.search || workspace.trashed || (item.data.parent_id ?? null)===workspace.parent));
  const empty=workspace.trashed?"回收站是空的。":workspace.search || selectedDate?"没有匹配的文件。":workspace.parent?"还没有子文件。":"还没有文件。";
  const list=wsText("div","","file-list-rows");
  if(!files.length)list.append(wsText("p",empty,"workspace-empty"));
  for(const item of files.sort(compareWorkspaceTreeFiles))list.append(workspaceFileCard(item));
  box.append(list);
  if(workspace.summary && !workspace.picking) {
    const quota=wsText("p",`空间 ${fileSize(workspace.summary.used_bytes)} / ${fileSize(workspace.summary.quota_bytes)} · 单文件上限 20 MB`,"file-list-quota");
    quota.title="历史版本和回收站计入已用空间";
    box.append(quota);
  }
}
function workspaceFileCard(item) {
  const data=item.data,card=wsText("article","","workspace-record file-list-entry");card.dataset.fileId=item.id;
  const icon=wsText("span","","file-list-icon");
  icon.dataset.kind=item.kind;
  icon.setAttribute("aria-hidden","true");
  const heading=wsText("div","","file-list-heading");
  const title=wsText("h3",data.name);title.title=data.name;
  const details=item.kind==="file"?(data.source_url?"外部文件链接":fileSize(data.size)+" · 版本 "+data.current_revision):"";
  const day=data.document_date && "归属日期 "+data.document_date;
  heading.append(title,wsText("p",[day,details,"更新于 "+workspaceTime(item.updated_at),...(data.tags || [])].filter(Boolean).join(" · "),"meta"));
  const actions=wsText("div","","file-list-row-actions");
  if(item.trashed_at) {
    actions.append(wsButton("恢复",()=>workspaceMutation(()=>api("POST",`${workspaceBase}/items/${item.id}/restore?version=${item.version}`)),"ghost file-list-primary"));
  } else {
    const choices=workspaceFileChoices(item,heading);
    const primary=choices.shift();
    primary.classList.add("file-list-primary");
    actions.append(primary,workspaceFileListMenu(choices,"更多文件操作"));
  }
  card.append(icon,heading,actions);return card;
}

function workspaceFileChoices(item,heading) {
  const choices=[];
  const existing=item.kind==="file";
  const attach=()=>{stageWorkspaceFile(item);if(workspace.picking)return closeWorkspace();};
  if(existing && workspace.picking)choices.push(wsButton("选择附件",attach));
  if(existing && item.data.source_url) {
    const link=workspaceSafeFileLink(item.data.source_url);
    if(link)choices.push(link);
    else heading.append(wsText("p","文件链接无效，请移入回收站后重新关联有效链接。","status"));
  } else if(existing) {
    if(workspaceEditableText(item))choices.push(wsButton("编辑文件",()=>openTextFileEditor(item)));
    choices.push(wsButton("下载",()=>downloadWorkspaceFile(item)),wsButton("版本",()=>showFileVersions(item)));
  }
  choices.push(wsButton("打开子文件",()=>openWorkspaceSubfiles(item)));
  if(existing)choices.push(wsButton("复制文件链接",()=>copyWorkspaceFileLink(item)));
  if(existing && !workspace.picking)choices.push(wsButton("加入对话",attach));
  choices.push(wsButton("属性 / 移动",()=>editWorkspaceRecord(item.kind,item)),wsButton("移入回收站",()=>trashWorkspaceItem(item),"file-list-danger"));
  return choices;
}

function workspaceSafeFileLink(source) {
  try {
    const parsed=new URL(source);
    if(parsed.protocol!=="https:" || parsed.username || parsed.password)return null;
    const link=wsText("a","打开原文");
    link.href=parsed.href;link.target="_blank";link.rel="noopener noreferrer";
    return link;
  } catch(error) {
    if(!(error instanceof TypeError))throw error;
    return null;
  }
}

function workspaceFileListMenu(actions,label) {
  const menu=wsText("details","","file-list-menu");
  const trigger=wsText("summary","⋯");
  trigger.setAttribute("aria-label",label);
  trigger.title=label;
  const panel=wsText("div","","file-list-menu-panel");
  panel.append(...actions);
  menu.append(trigger,panel);
  menu.addEventListener("toggle",()=>{
    if(!menu.open)return;
    closeWorkspaceFileListMenus(menu);
    positionWorkspaceFileListMenu(trigger,panel);
  });
  menu.addEventListener("focusout",event=>{
    if(event.relatedTarget && !menu.contains(event.relatedTarget))menu.open=false;
  });
  panel.addEventListener("click",event=>{
    if(!event.target.closest("button, a"))return;
    menu.open=false;
    trigger.focus({preventScroll:true});
  });
  menu.addEventListener("keydown",event=>{
    if(event.key!=="Escape" || !menu.open)return;
    event.preventDefault();
    menu.open=false;
    trigger.focus({preventScroll:true});
  });
  return menu;
}

function positionWorkspaceFileListMenu(trigger,panel) {
  const rect=trigger.getBoundingClientRect();
  const left=Math.max(10,Math.min(rect.right-panel.offsetWidth,innerWidth-panel.offsetWidth-10));
  const below=rect.bottom+5;
  const top=below+panel.offsetHeight<=innerHeight-10?below:Math.max(10,rect.top-panel.offsetHeight-5);
  panel.style.left=left+"px";
  panel.style.top=top+"px";
}

function closeWorkspaceFileListMenus(except=null) {
  for(const menu of document.querySelectorAll(".file-list-menu[open]")) {
    if(menu!==except)menu.open=false;
  }
}

function repositionWorkspaceFileListMenu() {
  const menu=document.querySelector(".file-list-menu[open]");
  if(!menu)return;
  const trigger=menu.firstElementChild,rect=trigger.getBoundingClientRect();
  const bounds=menu.closest(".workspace-content")?.getBoundingClientRect();
  if(rect.bottom<Math.max(0,bounds?.top ?? 0) || rect.top>Math.min(innerHeight,bounds?.bottom ?? innerHeight))menu.open=false;
  else positionWorkspaceFileListMenu(trigger,menu.lastElementChild);
}
async function uploadWorkspaceFiles(fileList,{parent=null,attach=false}={}) {
  const epoch=conn.epoch,files=Array.from(fileList || []);
  for(const file of files) {
    if(epoch!==conn.epoch)return;
    if(file.size>20*1024*1024)throw new Error(`“${file.name}”超过单文件 20 MB 限制。`);
    if(attach && workspaceChat.attachments.length>=8)throw new Error("一次最多添加 8 个附件。已上传的文件仍在个人空间中。");
    toast("正在上传："+file.name,"info");
    const params=new URLSearchParams({name:file.name,request_id:crypto.randomUUID(),source:"attachment"});if(parent)params.set("parent_id",parent);
    const item=await api("POST",workspaceBase+"/files?"+params,{body:file,headers:{"Content-Type":file.type || "application/octet-stream"}});
    if(epoch!==conn.epoch)return;
    if(attach)stageWorkspaceFile(item);
  }
  if(epoch!==conn.epoch)return;
  if(workspace.kind==="file")await refreshWorkspace();
  await refreshWorkspaceSummary();toast("文件已保存到个人空间。","info");
}
async function downloadWorkspaceFile(item,revision=null) {
  const epoch=conn.epoch,path=`${workspaceBase}/files/${item.id}/content`+(revision?`?revision=${revision}`:"");
  const response=await fetch(url(path),{...requestOptions(),headers:headers()});
  if(!response.ok)throw new Error((await response.json()).error?.message || "下载失败");
  const blob=await response.blob();if(epoch!==conn.epoch)return;
  const href=URL.createObjectURL(blob),link=document.createElement("a");link.href=href;link.download=item.data.name;link.click();setTimeout(()=>URL.revokeObjectURL(href),1000);
}
async function showFileVersions(item) {
  const generation=++workspace.generation,epoch=conn.epoch;
  const {items}=await api("GET",`${workspaceBase}/files/${item.id}/versions`);
  if(!workspaceCurrent(generation,epoch))return;
  $("workspace-toolbar").replaceChildren(wsButton("返回文件",refreshWorkspace));
  const box=$("workspace-content");box.replaceChildren(wsText("h3",item.data.name));
  const upload=document.createElement("input");upload.type="file";upload.setAttribute("aria-label","上传新版本");
  const requestId=crypto.randomUUID();
  upload.addEventListener("change",async()=>{
    const file=upload.files[0];if(!file)return;
    try{await workspaceMutation(()=>api("PUT",`${workspaceBase}/files/${item.id}/content?version=${item.version}&request_id=${requestId}`,{body:file,headers:{"Content-Type":file.type || "application/octet-stream"}}),"新版本已保存，旧版本仍可下载。");}
    catch(error){fail(error);}
  });box.append(wsText("p","上传新版本（保留原文件名称与历史版本）","status"),upload);
  renderWorkspaceFileVersions(box,item,items);
}
function renderWorkspaceFileVersions(box,item,versions,editor=null) {
  for(const version of Array.from(versions).reverse()) {
    const card=wsText("article","","workspace-record");
    const preview=wsText("section","","file-editor-preview hidden");
    preview.setAttribute("aria-label","历史正文 · 版本 "+version.revision);
    card.append(wsText("h3","版本 "+version.revision),wsText("p",fileSize(version.size)+" · "+workspaceTime(version.created_at),"meta"));
    if(workspaceHistoricalFileEditable(item,version))card.append(wsButton("预览此版本",async()=>{
      preview.classList.toggle("hidden");
      if(preview.classList.contains("hidden"))return;
      preview.textContent="正在读取…";
      try{await previewWorkspaceFileVersion(preview,item,version);}
      catch(error){preview.textContent=error.message;}
    }));
    if(version.revision!==item.data.current_revision)card.append(workspaceFileRestoreButton(item,version.revision,editor));
    card.append(wsButton("下载此版本",()=>downloadWorkspaceFile(item,version.revision)),preview);
    box.append(card);
  }
}
$("workspace-content").addEventListener("dragover",event=>{
  if(workspace.kind!=="file" || workspace.fileEditor || !event.dataTransfer.types.includes("Files"))return;
  event.preventDefault();$("workspace-content").classList.add("file-drop-active");
});
$("workspace-content").addEventListener("dragleave",()=>$("workspace-content").classList.remove("file-drop-active"));
$("workspace-content").addEventListener("drop",event=>{
  if(workspace.kind!=="file" || workspace.fileEditor || !event.dataTransfer.files.length)return;
  event.preventDefault();$("workspace-content").classList.remove("file-drop-active");
  uploadWorkspaceFiles(event.dataTransfer.files,{parent:workspace.parent}).catch(fail);
});
$("workspace-content").addEventListener("scroll",repositionWorkspaceFileListMenu,{passive:true});
document.addEventListener("pointerdown",event=>{
  if(!event.target.closest(".file-list-menu"))closeWorkspaceFileListMenus();
});
window.addEventListener("scroll",repositionWorkspaceFileListMenu,{passive:true});
window.addEventListener("resize",repositionWorkspaceFileListMenu);
window.addEventListener("beforeunload",event=>{
  if(!workspace.fileEditor?.dirty() || workspace.fileEditor.recovery.safeToLeave())return;
  event.preventDefault();event.returnValue="";
});
