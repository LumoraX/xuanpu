// 写作页和待办列表操作同一条待办。原文件版本在创建时确定。
"use strict";

class WorkspaceFileTodos {
  constructor(editor) {
    this.editor=editor;
    this.items=[];
    this.loadGeneration=0;
    this.enrichments=new Map();
    this.inline=new WorkspaceInlineFileTodos(editor,this);
    this.root=wsText("section","","file-todos hidden");
    this.root.setAttribute("aria-label","文件待办");
    this.formSlot=wsText("div","");
    this.cards=wsText("div","","file-todo-cards");
    this.feedback=wsText("p","","status hidden");
    this.feedback.setAttribute("role","status");
    this.root.append(this.formSlot,this.cards,this.feedback);
  }

  path() { return `${workspaceBase}/files/${encodeURIComponent(this.editor.item.id)}/todos`; }

  async load() {
    const generation=++this.loadGeneration;
    try {
      const {items}=await api("GET",this.path());
      if(!this.editor.current() || this.loadGeneration!==generation)return;
      this.items=items;
      this.report("");
      this.render();
    } catch(error) {
      if(this.editor.current() && this.loadGeneration===generation)this.report("无法读取文件待办。"+error.message,()=>this.load());
    }
  }

  report(message,retry) {
    this.feedback.textContent=message;
    if(retry)this.feedback.append(wsButton("重试",retry));
    this.feedback.classList.toggle("hidden",!message);
    this.syncVisibility();
  }

  syncVisibility() {
    this.root.classList.toggle("hidden",!this.formSlot.childElementCount && !this.items.length && this.feedback.classList.contains("hidden"));
  }

  open(selection,anchor,snapshot) {
    if(this.formSlot.childElementCount){this.formSlot.querySelector("input").focus();return;}
    const form=wsText("form","","workspace-form file-todo-form");
    form.setAttribute("aria-label","新建待办");
    const selected=selection.trim();
    const title=wsField(form,"title","待办标题",selected.split("\n",1)[0].slice(0,200),"text",{required:true,maxLength:200});
    const description=wsField(form,"description","说明与关联",selected.includes("\n") || selected.length>200 ? selected : "","textarea",{maxLength:20000});
    description.placeholder="写补充说明，输入 @ 关联人物或事项";
    const dates=wsText("div","","file-todo-dates");
    const start=wsField(dates,"start_at","开始时间","","datetime-local");
    const end=wsField(dates,"due_at","结束时间","","datetime-local");
    const timezone=wsText("p",`按当前设备时区输入（${browserTimezone()}）`,"meta file-todo-timezone");
    const pending=wsText("p","","status hidden");
    pending.setAttribute("role","status");
    const showError=message=>{pending.textContent=message;pending.classList.toggle("hidden",!message);};
    const controls=wsText("div","","row");
    const submit=wsButton("保存待办",()=>{},"");
    submit.type="submit";
    const close=()=>{
      mentions.close();
      this.formSlot.replaceChildren();
      this.syncVisibility();
    };
    const cancel=wsButton("取消",()=>{close();this.editor.body.focus();});
    const mentions=new WorkspaceFileReferences({
      body:description,current:()=>this.editor.current() && form.isConnected,schedule:()=>showError(""),
    },[],{kinds:["person","matter"],id:"workspace-todo-reference-options"});
    const attempt={requestId:crypto.randomUUID(),body:null};
    controls.append(submit,cancel);
    form.append(dates,timezone,controls,pending,mentions.menu);
    form.addEventListener("submit",async event=>{
      event.preventDefault();
      if(submit.disabled)return;
      const payload=attempt.body ?? fileTodoInput(title,description,start,end,mentions.items,attempt.requestId);
      if(typeof payload==="string"){showError(payload);return;}
      const fields=[title,description,start,end,submit,cancel];
      for(const field of fields)field.disabled=true;
      showError("正在保存待办…");
      try {
        const item=await this.create(payload,attempt,anchor,snapshot);
        if(!this.editor.current())return;
        if(!item){showError("请先重试保存文件。");return;}
        close();
        this.replace(item);
        refreshWorkspaceSummary().catch(fail);
        this.enrich(item);
        this.cards.querySelector(`[data-todo-id="${CSS.escape(item.id)}"] .file-todo-title`)?.focus();
      } catch(error) {
        if(error.status && error.status<500)attempt.body=null;
        if(this.editor.current())showError(attempt.body ? "未收到保存结果。再次保存可核对原提交。" : error.message);
      } finally {
        for(const field of fields)field.disabled=false;
        if(attempt.body && form.isConnected)for(const field of [title,description,start,end])field.disabled=true;
      }
    });
    this.formSlot.append(form);
    this.syncVisibility();
    title.focus();
    if(selected)title.select();
  }

  create(payload,attempt,anchor,snapshot) {
    return this.editor.enqueue(async()=>{
      if(!await this.editor.save())return null;
      if(!attempt.body) {
        const {item}=this.editor;
        const body={...payload,source_revision:item.data.current_revision};
        if(anchor)body.source_anchor=workspaceSavedSourceRange(this.editor,anchor,snapshot);
        attempt.body=body;
      }
      return api("POST",this.path(),{json:attempt.body});
    });
  }

  replace(item) {
    const current=this.items.find(record=>record.id===item.id);
    if(current && current.version>item.version)return;
    this.loadGeneration++;
    this.items=this.items.filter(record=>record.id!==item.id);
    if(!item.trashed_at)this.items.push(item);
    this.items.sort((a,b)=>a.created_at-b.created_at || a.id.localeCompare(b.id));
    this.editor.projectTodos.update(item);
    this.render();
  }

  render() {
    this.inline.schedule();
    if(!this.items.length){this.cards.replaceChildren();this.syncVisibility();return;}
    const title=wsText("h2","文件待办");
    this.cards.replaceChildren(title,...this.items.map(item=>this.card(item)));
    this.syncVisibility();
  }

  card(item) {
    const {data}=item,done=data.status==="done";
    const row=wsText("article","","file-todo-card");
    row.dataset.todoId=item.id;
    const header=wsText("div","","file-todo-header");
    const title=wsButton(data.title,()=>openWorkspaceReferenceTarget({kind:"todo",id:item.id}),"ghost file-todo-title");
    const change=wsButton(done?"重新打开":"完成",()=>this.change(item,change));
    header.append(title,wsText("span",workspaceRecordStatus[data.status],"meta"),change);
    if(data.source_anchor)header.append(wsButton("打开来源段落",()=>openWorkspaceTodoSource(item)));
    row.append(header);
    const times=[data.start_at && "开始 "+workspaceTime(data.start_at),data.due_at && "结束 "+workspaceTime(data.due_at)];
    if(times.some(Boolean)) {
      times.push(workspace.settings?.timezone || browserTimezone());
      row.append(wsText("p",times.filter(Boolean).join(" · "),"meta"));
    }
    if(data.description)row.append(wsText("p",data.description,"file-todo-description"));
    const attempt=this.enrichments.get(item.id);
    if(data.butler_context) {
      const note=wsText("details","","file-todo-context");
      note.append(wsText("summary","管家补充"),wsText("p",data.butler_context));
      row.append(note);
    } else if(attempt?.running) {
      row.append(wsText("p","管家正在补充…","meta"));
    } else {
      if(attempt?.message)row.append(wsText("p",attempt.message,"meta"));
      row.append(wsButton("请管家补充",()=>this.enrich(item)));
    }
    return row;
  }

  async change(item,button) {
    button.disabled=true;
    try {
      const status=item.data.status==="done"?"open":"done";
      const updated=await saveWorkspaceRecordUpdate(item,{status});
      if(this.editor.current())this.replace(updated);
    } catch(error) {
      if(button.type==="checkbox")button.checked=item.data.status==="done";
      if(this.editor.current())this.report(error.message,()=>this.load());
    } finally {
      button.disabled=false;
    }
  }

  async enrich(item) {
    if(this.enrichments.get(item.id)?.running)return;
    const prior=this.enrichments.get(item.id);
    const attempt={running:true,requestId:prior?.requestId || crypto.randomUUID()};
    this.enrichments.set(item.id,attempt);
    this.render();
    try {
      const receipt=await api("POST","/v1/assistant/messages",{json:{
        request_id:attempt.requestId,text:"请为这条文件待办补充背景和下一步建议。",timezone:browserTimezone(),todo_enrichment_id:item.id,
      }});
      if(!this.editor.current())return;
      const updated=await api("GET",`${workspaceBase}/items/${encodeURIComponent(item.id)}`);
      if(this.editor.current())this.replace(updated);
      if(!updated.data.butler_context) {
        const processing=["running","queued"].includes(receipt.state);
        attempt.message=processing ? "管家仍在处理，可稍后查看。" : "管家暂未补充背景。";
        if(!processing)attempt.requestId=null;
      }
    } catch(error) {
      if(error.name!=="AbortError")attempt.message=error.message || "管家暂时无法补充此待办。";
      if(error.status && error.status<500 && error.status!==409)attempt.requestId=null;
    } finally {
      attempt.running=false;
      if(this.editor.current())this.render();
    }
  }
}

function fileTodoInput(title,description,start,end,references,requestId) {
  const name=title.value.trim();
  if(!name)return "请填写待办标题。";
  const matters=[...new Set(references.filter(ref=>ref.kind==="matter").map(ref=>ref.id))];
  if(matters.length>1)return "一条待办归属一个事项，请保留一个事项引用。";
  const people=[...new Set(references.filter(ref=>ref.kind==="person").map(ref=>ref.id))];
  if(people.length>30)return "一条待办最多可关联 30 位人物。";
  const starts=formTimestamp(start.value),ends=formTimestamp(end.value);
  if(starts!==null && ends!==null && ends<starts)return "结束时间不能早于开始时间。";
  return {
    title:name,description:description.value.trim(),request_id:requestId,
    start_at:starts,due_at:ends,matter_id:matters[0] || null,
    person_ids:people,
  };
}
