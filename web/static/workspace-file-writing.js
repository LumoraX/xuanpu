// 文件写作、附件和保存在当前浏览器的未提交草稿。
"use strict";

let workspaceDraftDatabase;

function workspaceDraftDB() {
  if(workspaceDraftDatabase)return workspaceDraftDatabase;
  workspaceDraftDatabase=new Promise((resolve,reject)=>{
    const request=indexedDB.open("xuanpu-file-drafts",1);
    request.onupgradeneeded=()=>{
      const drafts=request.result.createObjectStore("drafts",{keyPath:"key"});
      drafts.createIndex("group","group");
    };
    request.onsuccess=()=>resolve(request.result);
    request.onerror=()=>reject(request.error);
    request.onblocked=()=>reject(new Error("本机草稿库在其他页面使用中"));
  });
  return workspaceDraftDatabase;
}

async function workspaceDraftStorage(mode,action) {
  const db=await workspaceDraftDB();
  return new Promise((resolve,reject)=>{
    const tx=db.transaction("drafts",mode);
    const request=action(tx.objectStore("drafts"));
    tx.oncomplete=()=>resolve(request.result);
    tx.onabort=()=>reject(tx.error ?? new Error("草稿操作未保存"));
  });
}

function workspaceDraftGroup(item,parent) {
  return JSON.stringify([url(""),conn.me.tenant_id,conn.me.user_id,item?.id ?? ["new",parent]]);
}

class WorkspaceFileRecovery {
  constructor(editor) {
    this.editor=editor;
    this.group=workspaceDraftGroup(editor.item,editor.parent);
    this.key=crypto.randomUUID();
    this.operation=Promise.resolve();
    this.notice=wsText("section","","file-draft-recovery hidden");
    this.notice.setAttribute("aria-label","本机草稿");
    this.online=()=>{if(editor.current() && editor.dirty() && !this.conflict)editor.flush().catch(fail);};
    window.addEventListener("online",this.online);
  }

  dispose() {window.removeEventListener("online",this.online);}

  report(error) {
    if(!this.editor.current())return;
    this.storageError??=wsText("p","","status");
    this.storageError.textContent="本机草稿未能保存或读取 · "+error.message;
    this.storageError.setAttribute("role","status");
    this.notice.append(this.storageError);
    this.notice.classList.remove("hidden");
  }

  async offer() {
    const editor=this.editor;
    try {
      const records=await workspaceDraftStorage("readonly",store=>store.index("group").getAll(this.group));
      if(!editor.current() || this.latest || this.conflict)return;
      const drafts=records.filter(row=>row.key!==this.key &&
        (row.text!==editor.savedText || row.title!==editor.title.value || JSON.stringify(row.references)!==JSON.stringify(editor.savedReferences)));
      if(!drafts.length)return;
      drafts.sort((left,right)=>right.updated-left.updated);
      this.notice.replaceChildren(wsText("p","有尚未提交的本机草稿。","status"));
      for(const draft of drafts) {
        const date=new Date(draft.updated).toLocaleString();
        this.notice.append(wsButton(`恢复本机草稿 · ${draft.title || editor.defaultName} · ${date}`,()=>this.restore(draft)));
      }
      if(!editor.item)this.notice.append(wsButton("继续新建",()=>{
        this.notice.classList.add("hidden");return editor.flush();
      }));
      this.notice.classList.remove("hidden");
      return true;
    } catch(error){this.report(error);}
  }

  async restore(draft) {
    const editor=this.editor;
    if(!editor.current() || this.latest || !editor.item && editor.attempt)return;
    const remoteChanged=Boolean(draft.blocked || editor.item && draft.version!==editor.item.version);
    this.notice.replaceChildren();
    this.notice.classList.add("hidden");
    editor.title.value=draft.title;
    editor.body.value=draft.text;
    editor.references.text=draft.text;
    editor.references.items=draft.references;
    this.recovered=draft;
    editor.attempt=remoteChanged ? null : draft.attempt;
    editor.body.focus({preventScroll:true});
    if(remoteChanged)this.showConflict();
    editor.schedule();
    await this.persist();
  }

  persist() {
    const editor=this.editor;
    const previous=this.latest;
    const draft=editor.dirty() ? {
      key:this.key,group:this.group,version:editor.item?.version ?? null,updated:Date.now(),stamp:crypto.randomUUID(),
      title:editor.title.value,text:editor.body.value,references:editor.references.items,attempt:editor.attempt,
      blocked:Boolean(this.conflict),
    } : null;
    if(draft && previous && previous.title===draft.title && previous.text===draft.text && previous.references===draft.references &&
      previous.version===draft.version && previous.attempt===draft.attempt && previous.blocked===draft.blocked)return this.operation;
    this.latest=draft;
    this.operation=this.operation.then(async()=>{
      if(draft)await workspaceDraftStorage("readwrite",store=>store.put(draft));
      else if(previous)await workspaceDraftStorage("readwrite",store=>store.delete(this.key));
      if(this.recovered)await this.removeRecovered();
      this.retained=draft;
      return true;
    }).catch(error=>{this.report(error);if(this.latest===draft)this.latest=undefined;return false;});
    return this.operation;
  }

  async removeRecovered() {
    const recovered=this.recovered;
    await workspaceDraftStorage("readwrite",store=>{
      const request=store.get(recovered.key);
      request.onsuccess=()=>{
        if(request.result?.stamp===recovered.stamp)store.delete(recovered.key);
      };
      return request;
    });
    if(this.recovered===recovered)this.recovered=null;
  }

  created(item) {this.group=workspaceDraftGroup(item,null);}

  safeToLeave() {
    const editor=this.editor,draft=this.retained;
    return draft?.title===editor.title.value && draft.text===editor.body.value && draft.references===editor.references.items;
  }

  leaveButton() {
    return wsButton("保留草稿并返回文件",async()=>{
      if(!await this.persist() || !this.editor.current())return;
      clearWorkspaceFileEditor();
      return refreshWorkspace();
    });
  }

  showFailure() {
    this.failure??=this.leaveButton();
    this.notice.classList.remove("hidden");
    this.notice.append(this.failure);
  }

  clearFailure() {
    this.failure?.remove();
    this.failure=null;
    if(!this.notice.childNodes.length)this.notice.classList.add("hidden");
  }

  showConflict() {
    const editor=this.editor;
    this.conflict=true;
    editor.setStatus("文件版本已更新 · 本机草稿待处理",true);
    this.notice.classList.remove("hidden");
    this.notice.replaceChildren(wsText("p","另一处已保存新版本。可以保留这里的文字，基于最新版本保存。","status"),
      wsButton("以本机草稿保存新版本",async()=>{
        await editor.enqueue(async()=>{
          const item=await readWorkspaceReferenceTarget("file",editor.item.id);
          if(!editor.current())return;
          editor.item=item;
          editor.attempt=null;
          editor.forceWrite=true;
          this.conflict=false;
          this.notice.classList.add("hidden");
          await editor.save();
        });
      }),this.leaveButton());
  }
}

const workspaceFileFormats={"一级标题":"# ","二级标题":"## ","三级标题":"### ","项目符号列表":"- ","编号列表":"1. "};
const workspaceFileLineMarker=/^(#{1,3}|[-*]|\d+\.)[ \t]+/u;

function workspaceFormatFileLine(editor,marker,start) {
  const body=editor.body;
  const first=start ? body.value.lastIndexOf("\n",start-1)+1 : 0;
  const existing=body.value.slice(first).match(workspaceFileLineMarker)?.[0] ?? "";
  editor.references.replace(first,first+existing.length,marker);
}

function workspaceFileHeadingOutline(editor) {
  const menu=wsText("details","","file-writing-outline");
  const summary=wsText("summary","目录");
  const list=wsText("nav","");
  list.setAttribute("aria-label","文件目录");
  menu.append(summary,list);
  let previous=null,scheduled=false;
  function update() {
    const body=editor.body;
    if(previous===body.value)return;
    previous=body.value;
    const headings=Array.from(previous.matchAll(/^(#{1,3})[ \t]+([^\n]+)/gmu));
    menu.classList.toggle("hidden",!headings.length);
    if(!menu.open)return;
    populate(headings);
  }
  function populate(headings) {
    list.replaceChildren();
    for(const heading of headings) {
      const label=heading[2];
      const jump=wsButton(label,()=>{
        menu.open=false;
        const start=heading.index+heading[0].length-label.length;
        focusWorkspaceFileSource(editor.body,{start,end:start+label.length});
      });
      jump.dataset.headingLevel=heading[1].length;
      list.append(jump);
    }
  }
  menu.addEventListener("toggle",()=>{if(menu.open)populate(Array.from(editor.body.value.matchAll(/^(#{1,3})[ \t]+([^\n]+)/gmu)));});
  update();
  return {menu,update:()=>{
    if(scheduled)return;
    scheduled=true;
    requestAnimationFrame(()=>{scheduled=false;if(editor.current())update();});
  }};
}

function workspaceFileWebLink(raw) {
  try {
    const parsed=new URL(raw);
    return parsed.protocol==="https:" && !parsed.username && !parsed.password ? parsed : null;
  } catch(error) {
    if(error instanceof TypeError)return null;
    throw error;
  }
}

function openWorkspaceFileLinkForm(editor,start,end) {
  const snapshot=editor.body.value;
  const form=wsText("form","","file-writing-link-form");
  form.setAttribute("aria-label","插入链接");
  const label=wsText("input","");
  label.setAttribute("aria-label","显示文字");
  label.value=snapshot.slice(start,end).replace(/[\r\n]/g," ");
  label.maxLength=200;
  const address=wsText("input","");
  address.type="url";
  address.required=true;
  address.placeholder="https://";
  address.setAttribute("aria-label","链接地址");
  const insert=wsText("button","插入链接");
  insert.type="submit";
  const close=wsButton("取消",()=>{form.remove();editor.body.focus();});
  form.append(label,address,insert,close);
  form.addEventListener("submit",event=>{
    event.preventDefault();
    if(editor.body.value!==snapshot) {
      form.remove();editor.body.focus();
      toast("正文已变化，请重新选择链接位置。","info");
      return;
    }
    const link=workspaceFileWebLink(address.value);
    if(!link || /[\s()<>]/u.test(link.href)) {
      address.setCustomValidity("请输入不含空格或括号的有效 HTTPS 网址");
      address.reportValidity();
      return;
    }
    const title=label.value.replace(/[\[\]]/gu,"").trim() || link.hostname;
    editor.references.replace(start,end,`[${title}](${link.href})`);
    form.remove();editor.body.focus();
  });
  address.addEventListener("input",()=>address.setCustomValidity(""));
  editor.body.closest(".file-editor").querySelector(".file-writing-link-form")?.remove();
  editor.body.closest(".file-editor").insertBefore(form,editor.todos.inline.wrap);
  address.focus();
}

function appendWorkspaceFilePreviewText(node,text) {
  let cursor=0;
  for(const link of text.matchAll(/\[([^\]\n]+)\]\((https:\/\/[^\s()<>]+)\)/gu)) {
    const address=workspaceFileWebLink(link[2]);
    if(!address)continue;
    const element=wsText("a",link[1]);
    element.href=address.href;element.target="_blank";element.rel="noopener noreferrer";
    node.append(text.slice(cursor,link.index),element);
    cursor=link.index+link[0].length;
  }
  node.append(text.slice(cursor));
}

class WorkspaceFileAttachments {
  constructor(editor) {
    this.editor=editor;
    this.notice=wsText("section","","file-writing-attachments hidden");
    this.notice.setAttribute("aria-label","正文附件");
    this.picker=wsText("input","","hidden");
    this.picker.type="file";this.picker.multiple=true;
    this.picker.setAttribute("aria-label","选择正文附件");
    this.picker.addEventListener("change",()=>{
      this.open(this.picker.files,editor.body.selectionStart);
      this.picker.value="";
    });
    this.listen(editor.body);
  }

  listen(body) {
    const highlight="file-reference-drop-active";
    body.addEventListener("dragover",event=>{
      if(!event.dataTransfer?.types.includes("Files"))return;
      event.preventDefault();event.dataTransfer.dropEffect="copy";body.classList.add(highlight);
    });
    body.addEventListener("dragleave",()=>body.classList.remove(highlight));
    body.addEventListener("drop",event=>{
      body.classList.remove(highlight);
      if(!event.dataTransfer?.files.length)return;
      event.preventDefault();
      this.open(event.dataTransfer.files,workspaceFileDropOffset(body,event.clientX,event.clientY));
    });
    body.addEventListener("paste",event=>{
      if(!event.clipboardData?.files.length)return;
      event.preventDefault();this.open(event.clipboardData.files,body.selectionStart);
    });
  }

  open(files,index) {
    if(!files.length || !this.editor.current())return;
    if(this.pending){toast("请先完成或取消正在添加的附件。");return;}
    this.pending={index,text:this.editor.body.value,files:Array.from(files,file=>({file,requestId:crypto.randomUUID()}))};
    this.run();
  }

  show(text,failed=false) {
    this.notice.classList.toggle("hidden",!text);
    const message=wsText("p",text,"status");message.setAttribute("role","status");
    this.notice.replaceChildren(message);
    if(failed)this.notice.append(wsButton("重试附件",()=>this.run()),wsButton("取消添加附件",()=>{
      this.pending=null;this.show("");
    }));
  }

  run() {
    const editor=this.editor;
    this.show("正在保存正文附件…");
    return editor.enqueue(()=>this.save()).catch(error=>{
      if(editor.current())this.show("附件未添加 · "+error.message,true);
    });
  }

  async save() {
    if(!await this.editor.save())throw new Error("请先处理文件保存");
    const pending=this.pending;
    while(this.editor.current() && pending.files.length) {
      if(this.editor.references.items.length>=workspaceReferenceLimit)throw new Error("此文件的引用已达上限");
      const entry=pending.files[0];
      entry.item??=await this.upload(entry);
      if(!this.editor.current())return;
      this.insert(entry.item,pending);
      pending.files.shift();
    }
    if(!this.editor.current())return;
    this.pending=null;
    this.show("");
    renderWorkspaceFileTree();
    refreshWorkspaceSummary().catch(fail);
    await this.editor.save();
  }

  async upload(entry) {
    const {file}=entry,editor=this.editor;
    if(file.size>20*1024*1024)throw new Error("附件超过单文件 20 MB 限制");
    const parent=editor.item.data.butler_delivery_id ? null : editor.item.id;
    const safeName=file.name.trim().replace(/[\\/\u0000-\u001f\u007f]/gu,"_").slice(0,220).trim();
    const base=safeName && !/^\.{1,2}$/u.test(safeName) ? safeName : "附件";
    const names=new Set(Array.from(workspace.files.values()).filter(item=>(item.data.parent_id ?? null)===parent)
      .map(item=>item.data.name.toLowerCase()));
    let suffix=1;
    while(editor.current()) {
      if(!entry.name) {
        entry.name=base;
        while(names.has(entry.name.toLowerCase()))entry.name=`${base} (${++suffix})`;
      }
      const params=new URLSearchParams({name:entry.name,request_id:entry.requestId,source:"attachment"});
      if(parent)params.set("parent_id",parent);
      try {
        return await api("POST",workspaceBase+"/files?"+params,{body:file,headers:{"Content-Type":file.type || "application/octet-stream"}});
      } catch(error) {
        if(error.message!=="同一目录已有同名文件或文件夹")throw error;
        names.add(entry.name.toLowerCase());entry.name=null;entry.requestId=crypto.randomUUID();
      }
    }
    throw new DOMException("身份已切换","AbortError");
  }

  insert(item,pending) {
    const editor=this.editor,body=editor.body;
    workspace.files.set(item.id,item);
    if(item.data.parent_id)revealWorkspaceTreeParents(item.data.parent_id);
    const edit=workspaceReferenceEdit(pending.text,body.value);
    let index=pending.index;
    if(index>=edit.end)index+=edit.delta;
    else if(index>edit.start)index=body.selectionStart;
    const existing=editor.references.items.find(ref=>ref.start<index && ref.end>index);
    if(existing)index=existing.end;
    const prefix=index && !/\s/u.test(body.value[index-1]) ? " " : "";
    editor.references.insert(index,index,{kind:"file",id:item.id,label:item.data.name},prefix);
    pending.text=body.value;
    pending.index=body.selectionStart;
  }
}

function workspaceHistoricalFileEditable(item,version) {
  const mime=version.mime_type;
  return workspaceEditableText({...item,data:{...item.data,mime_type:mime}});
}

async function previewWorkspaceFileVersion(container,item,version) {
  const text=await readWorkspaceFileText(item,version.revision,Boolean(version.references?.length));
  if(container.isConnected)renderPlainMarkdownPreview(container,{body:{value:text},references:{items:version.references ?? []}});
}

function workspaceFileRestoreButton(item,revision,editor) {
  const path=`${workspaceBase}/files/${encodeURIComponent(item.id)}/versions/${revision}/restore`;
  const generation=workspace.generation,epoch=conn.epoch;
  let params=null;
  const restore=async()=>{
    if(!workspaceCurrent(generation,epoch) || editor && !await editor.save())return;
    params??=new URLSearchParams({version:editor?.item.version ?? item.version,request_id:crypto.randomUUID()});
    let saved;
    try {saved=await api("POST",path+"?"+params);}
    catch(error){if(error.status && error.status<500)params=null;throw error;}
    if(!workspaceCurrent(generation,epoch))return;
    workspace.files.set(saved.id,saved);
    if(editor && editor.dirty()) {
      editor.item=saved;
      editor.recovery.showConflict();
      await editor.recovery.persist();
      return;
    }
    if(editor)clearWorkspaceFileEditor();
    toast("已恢复为新版本。","info");
    return workspaceEditableText(saved)?openTextFileEditor(saved):showFileVersions(saved);
  };
  const button=wsButton("恢复为新版本",async()=>{
    if(button.disabled)return;
    button.disabled=true;
    try{await (editor ? editor.enqueue(restore) : restore());}
    finally{button.disabled=false;}
  });
  return button;
}
