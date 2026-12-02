// 文件保存清单引用，勾选走工作台同一条待办的版本化更新。
"use strict";

class WorkspaceFileProjectTodos {
  constructor(editor) {
    this.editor=editor;
    this.items=[];
    this.pending=new Map();
    this.sequence=0;
    this.controller=new AbortController();
    this.root=wsText("section","","file-project-todos hidden");
    this.root.setAttribute("aria-label","项目待办清单");
    this.formSlot=wsText("div","");
    this.lists=wsText("div","");
    this.feedback=wsText("p","","status hidden");
    this.feedback.setAttribute("role","status");
    this.root.append(this.formSlot,this.lists,this.feedback);
    const refresh=()=>{if(!document.hidden)this.load();};
    window.addEventListener("focus",refresh,{signal:this.controller.signal});
    document.addEventListener("visibilitychange",refresh,{signal:this.controller.signal});
  }

  dispose() {
    this.controller.abort();
    clearTimeout(this.timer);
  }

  path() { return `${workspaceBase}/files/${encodeURIComponent(this.editor.item.id)}/todo-lists`; }

  async load(force=false) {
    if(!this.editor.current() || !this.editor.item)return;
    if(!force && !this.items.length && !this.editor.item.data.todo_list_matter_ids?.length)return;
    clearTimeout(this.timer);
    const sequence=++this.sequence;
    try {
      const {items}=await api("GET",this.path(),{signal:this.controller.signal});
      if(!this.current(sequence))return;
      const changed=projectTodoListKey(items)!==projectTodoListKey(this.items);
      this.items=items;
      if(changed)this.render();
      this.report("");
    } catch(error) {
      if(this.current(sequence) && error.name!=="AbortError")this.report(error.message || "无法读取项目待办清单。",()=>this.load(true));
    } finally {
      if(this.current(sequence))this.schedule();
    }
  }

  current(sequence) { return this.editor.current() && sequence===this.sequence; }

  schedule() {
    clearTimeout(this.timer);
    if(this.items.length && !document.hidden)this.timer=setTimeout(()=>this.load(),15000);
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

  async open() {
    if(this.formSlot.childElementCount){this.formSlot.querySelector("select")?.focus();return;}
    const form=wsText("form","","workspace-form file-project-todo-form");
    form.setAttribute("aria-label","添加项目待办清单");
    const status=wsText("p","正在读取项目…","status");
    status.setAttribute("role","status");
    const close=()=>{
      this.formSlot.replaceChildren();
      this.syncVisibility();
    };
    const cancel=wsButton("取消",()=>{close();this.editor.body.focus();});
    form.append(status,cancel);
    this.formSlot.append(form);
    this.syncVisibility();
    try {
      const {items}=await api("GET",`${workspaceBase}/items?kind=matter`,{signal:this.controller.signal});
      if(!this.editor.current() || !form.isConnected)return;
      const attached=new Set(this.editor.item?.data.todo_list_matter_ids ?? []);
      const projects=items.filter(project=>!attached.has(project.id));
      if(!projects.length){status.textContent="没有可插入的项目清单。";return;}
      form.replaceChildren();
      const associated=this.editor.item?.data.matter_id;
      const initial=projects.some(project=>project.id===associated) ? associated : "";
      const select=wsField(form,"matter_id","项目",initial,"text",{required:true,options:[
        ["","请选择项目"],...projects.map(project=>[project.id,project.data.title]),
      ]});
      const buttons=wsText("div","","row");
      const insert=wsButton("插入清单",()=>{},"");
      insert.type="submit";
      buttons.append(insert,cancel);
      status.textContent="";
      form.append(buttons,status);
      form.addEventListener("submit",async event=>{
        event.preventDefault();
        if(insert.disabled || !select.value)return;
        insert.disabled=select.disabled=cancel.disabled=true;
        try {
          await this.setAttached(select.value,true);
          if(!this.editor.current())return;
          close();
          await this.load(true);
          this.lists.querySelector(`[data-matter-id="${CSS.escape(select.value)}"]`)?.focus();
        } catch(error){status.textContent=error.message;}
        finally{insert.disabled=select.disabled=cancel.disabled=false;}
      });
      select.focus();
    } catch(error) {
      if(this.editor.current() && form.isConnected)status.textContent=error.message || "无法读取项目。";
    }
  }

  setAttached(matterId,attached) {
    return this.editor.enqueue(async()=>{
      if(!await this.editor.save())throw new Error("请先重试保存文件。");
      if(!this.editor.current())return;
      const file=this.editor.item;
      const path=`${this.path()}/${encodeURIComponent(matterId)}`;
      const method=attached?"PUT":"DELETE";
      let latest;
      try {
        latest=await api(method,`${path}?version=${file.version}`);
      } catch(error) {
        if(error.status!==409 || !this.editor.current())throw error;
        const current=await readWorkspaceReferenceTarget("file",file.id);
        if(!this.editor.current())return;
        this.adopt(current);
        latest=await api(method,`${path}?version=${current.version}`);
      }
      this.adopt(latest);
    });
  }

  adopt(file) {
    if(!this.editor.current())return;
    const previous=this.editor.item.data;
    if(file.data.current_revision!==previous.current_revision)throw new Error("文件正文有新版本，请重新打开文件。");
    if(this.editor.name()===previous.name && file.data.name!==previous.name)this.editor.title.value=file.data.name;
    this.editor.item=file;
    workspace.files.set(file.id,file);
    if(file.data.name!==previous.name || file.data.parent_id!==previous.parent_id) {
      workspace.parent=file.data.parent_id ?? null;
      setWorkspaceTreeActive(file.id);
      renderWorkspaceFileTree();
    }
  }

  async remove(matterId,button) {
    button.disabled=true;
    try {
      await this.setAttached(matterId,false);
      if(!this.editor.current())return;
      this.items=this.items.filter(item=>item.matter_id!==matterId);
      this.render();
      await this.load(true);
    } catch(error) {
      if(this.editor.current())this.report(error.message);
    } finally {button.disabled=false;}
  }

  render() {
    const active=document.activeElement;
    const focus=this.lists.contains(active)?active.closest("[data-project-todo-id]")?.dataset.projectTodoId:null;
    const title=active?.classList.contains("project-todo-title");
    this.lists.replaceChildren(...this.items.map(item=>this.group(item)));
    if(focus) {
      const selector=title?".project-todo-title":"input";
      this.lists.querySelector(`[data-project-todo-id="${CSS.escape(focus)}"] ${selector}`)?.focus({preventScroll:true});
    }
    this.syncVisibility();
  }

  group(item) {
    const section=wsText("article","","file-project-todo-list");
    section.dataset.matterId=item.matter_id;
    section.tabIndex=-1;
    const header=wsText("div","","file-project-todo-header");
    const remove=wsButton("移除清单",()=>this.remove(item.matter_id,remove));
    header.append(wsText("h3",item.title || "项目不可用"),remove);
    section.append(header);
    if(!item.available) {
      section.append(wsText("p","项目不可用。","meta"));
    } else if(!item.todos.length) {
      section.append(wsText("p","这个项目还没有待办。","meta"));
    } else {
      const rows=wsText("ul","","file-project-todo-rows");
      const sorted=[...item.todos].sort((a,b)=>Number(a.data.status==="done")-Number(b.data.status==="done") ||
        (a.data.due_at ?? Infinity)-(b.data.due_at ?? Infinity));
      rows.append(...sorted.map(todo=>this.row(todo)));
      section.append(rows);
    }
    return section;
  }

  row(todo) {
    const {data}=todo,pending=this.pending.get(todo.id),done=(pending ?? data.status)==="done";
    const row=wsText("li","","file-project-todo-row");
    row.dataset.projectTodoId=todo.id;
    row.classList.toggle("done",done);
    const label=wsText("label","","project-todo-check");
    const check=wsText("input","");
    check.type="checkbox";
    check.checked=done;
    check.disabled=Boolean(pending);
    check.setAttribute("aria-label",(done?"重新打开待办 ":"完成待办 ")+data.title);
    check.addEventListener("change",()=>this.toggle(todo,check));
    label.append(check);
    row.append(label,wsButton(data.title,()=>openWorkspaceReferenceTarget({kind:"todo",id:todo.id}),"ghost project-todo-title"));
    if(data.due_at)row.append(wsText("span",`截止 ${workspaceTime(data.due_at)}`,"meta"));
    return row;
  }

  update(todo) {
    const list=this.items.find(item=>item.matter_id===todo.data.matter_id);
    if(!list?.available)return false;
    const current=list.todos.find(item=>item.id===todo.id);
    if(current?.version>=todo.version)return false;
    this.sequence++;
    list.todos=list.todos.filter(item=>item.id!==todo.id);
    if(!todo.trashed_at)list.todos.push(todo);
    this.render();
    this.schedule();
    return true;
  }

  async toggle(todo,check) {
    if(this.pending.has(todo.id))return;
    const status=check.checked?"done":"open";
    this.pending.set(todo.id,status);
    check.disabled=true;
    try {
      const updated=await saveWorkspaceRecordUpdate(todo,{status});
      if(!this.editor.current())return;
      this.pending.delete(todo.id);
      if(!this.update(updated))this.render();
      if(updated.data.source_file_id===this.editor.item.id)this.editor.todos.replace(updated);
      this.report("");
    } catch(error) {
      check.checked=todo.data.status==="done";
      if(this.editor.current()) {
        this.pending.delete(todo.id);
        this.render();
        this.report(error.message,()=>this.load(true));
        if(error.status===409)await this.load(true);
      }
    } finally {this.pending.delete(todo.id);check.disabled=false;}
  }
}

function projectTodoListKey(lists) {
  return JSON.stringify(lists.map(list=>[list.matter_id,list.title,list.available,list.todos.map(todo=>[todo.id,todo.version])]));
}
