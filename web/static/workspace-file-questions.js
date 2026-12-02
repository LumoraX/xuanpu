// 选区问答与正文分开保存，写作页可继续编辑并回查所用版本。
"use strict";

class WorkspaceFileQuestions {
  constructor(editor) {
    this.editor=editor;
    this.items=new Map();
    this.attempts=new Map();
    this.controller=new AbortController();
    this.actions=wsText("div","","file-selection-actions hidden");
    this.actions.setAttribute("role","group");
    this.actions.setAttribute("aria-label","选区操作");
    const ask=wsButton("问管家",()=>this.open(),"ghost");
    ask.addEventListener("pointerdown",event=>event.preventDefault());
    this.actions.append(ask);
    this.popup=wsText("div","","file-question-popup hidden");
    this.root=wsText("section","","file-questions hidden");
    this.root.setAttribute("aria-label","文件问答");
    this.root.tabIndex=-1;
    this.jump=wsButton("问答",()=>{
      this.root.scrollIntoView({block:"start"});
      this.root.focus({preventScroll:true});
    },"ghost hidden");
    this.cards=wsText("div","","file-question-cards");
    this.feedback=wsText("p","","status hidden");
    this.feedback.setAttribute("role","status");
    this.root.append(this.cards,this.feedback);
    this.bindSelection();
  }

  bindSelection() {
    const body=this.editor.body,signal=this.controller.signal;
    for(const type of ["select","pointerup","keyup"])body.addEventListener(type,event=>{
      if(event.key!=="Escape" && !event.isComposing)this.refreshSelection();
    },{signal});
    body.addEventListener("keydown",event=>{
      if(event.key==="Escape")this.actions.classList.add("hidden");
    },{signal});
    for(const element of [body,this.actions,this.popup])element.addEventListener("focusout",event=>{
      if(event.relatedTarget!==body && !this.actions.contains(event.relatedTarget) && !this.popup.contains(event.relatedTarget)) {
        this.actions.classList.add("hidden");
      }
    },{signal});
    window.addEventListener("scroll",()=>{
      if(!this.actions.classList.contains("hidden"))this.position(this.actions);
    },{capture:true,signal});
  }

  dispose() {
    this.controller.abort();
    clearTimeout(this.timer);
  }

  path() { return `${workspaceBase}/files/${encodeURIComponent(this.editor.item.id)}/answers`; }

  selection() {
    const body=this.editor.body,start=body.selectionStart,end=body.selectionEnd;
    return start===end?null:workspaceFileAnchorAt(body.value,start,end);
  }

  refreshSelection() {
    const active=this.editor.current() && document.activeElement===this.editor.body && !this.popup.childElementCount && this.selection();
    this.actions.classList.toggle("hidden",!active);
    if(active)this.position(this.actions);
  }

  position(node) {
    const caret=workspaceReferenceCaret(this.editor.body);
    const left=Math.max(12,Math.min(caret.left,innerWidth-node.offsetWidth-12));
    const below=caret.top+caret.height+6,above=caret.top-node.offsetHeight-6;
    const top=below+node.offsetHeight<=innerHeight-12 || above<12 ? below : above;
    node.style.left=left+"px";
    node.style.top=Math.max(12,Math.min(top,innerHeight-node.offsetHeight-12))+"px";
  }

  open() {
    const anchor=this.selection();
    if(!anchor || !this.editor.current())return;
    if(this.popup.childElementCount){this.popup.querySelector("textarea").focus();return;}
    const snapshot=this.editor.body.value;
    const form=wsText("form","","workspace-form file-question-form");
    form.setAttribute("aria-label","问管家");
    const quote=wsText("blockquote",anchor.quote,"file-question-quote");
    const input=wsField(form,"question","你的问题","","textarea",{required:true,maxLength:2000});
    input.placeholder="想了解这段内容的什么？";
    form.prepend(quote);
    if(anchor.end<this.editor.body.selectionEnd)quote.after(wsText("p","本次提问使用选区的开头部分。","meta"));
    const status=wsText("p","","status hidden");
    status.setAttribute("role","status");
    const send=wsButton("发送给管家",()=>{},"");
    send.type="submit";
    const cancel=wsButton("取消",()=>this.dismiss());
    const actions=wsText("div","","row");
    actions.append(send,cancel);
    form.append(actions,status);
    form.addEventListener("submit",async event=>{
      event.preventDefault();
      const question=input.value.trim();
      if(send.disabled)return;
      if(!question) {
        status.textContent="请填写你的问题。";
        status.classList.remove("hidden");
        return;
      }
      send.disabled=cancel.disabled=input.disabled=true;
      try {
        const job=await this.prepare(question,anchor,snapshot);
        if(!this.editor.current())return;
        this.dismiss();
        this.post(job);
      } catch(error) {
        status.textContent=error.message;
        status.classList.remove("hidden");
        send.disabled=cancel.disabled=input.disabled=false;
      }
    });
    form.addEventListener("keydown",event=>{
      if(event.key==="Escape" && !send.disabled && !event.isComposing){event.preventDefault();this.dismiss();}
      if(event.key==="Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing){event.preventDefault();form.requestSubmit();}
    });
    this.actions.classList.add("hidden");
    this.popup.append(form);
    this.popup.classList.remove("hidden");
    this.position(this.popup);
    input.focus({preventScroll:true});
  }

  dismiss() {
    this.popup.replaceChildren();
    this.popup.classList.add("hidden");
    const body=this.editor.body;
    body.setSelectionRange(body.selectionEnd,body.selectionEnd);
    body.focus({preventScroll:true});
  }

  prepare(question,anchor,snapshot) {
    return this.editor.enqueue(async()=>{
      if(!await this.editor.save())throw new Error("请先重试保存文件。");
      const requestId=crypto.randomUUID(),file=this.editor.item;
      const range=workspaceSavedSourceRange(this.editor,anchor,snapshot);
      const payload={request_id:requestId,question,source_revision:file.data.current_revision,source_anchor:range};
      return {payload,item:{
        id:requestId,file_id:file.id,question,source_revision:payload.source_revision,
        source_anchor:{...anchor,...range},state:"pending",created_at:Date.now()/1000,
      }};
    });
  }

  async post(job) {
    const id=job.item.id;
    this.attempts.set(id,job);
    this.items.set(id,job.item);
    this.render();
    this.scheduleRead();
    try {
      const item=await api("POST",this.path(),{json:job.payload});
      if(!this.editor.current())return;
      this.attempts.delete(id);
      if(this.merge(item))this.render();
    } catch(error) {
      if(!this.editor.current())return;
      const current=this.items.get(id);
      if(current?.state==="pending" && this.attempts.has(id)) {
        this.items.set(id,{...job.item,state:"failed",error:error.message,canRetry:true});
        this.render();
      }
    } finally {
      if(this.editor.current())this.scheduleRead();
    }
  }

  merge(item) {
    const previous=this.items.get(item.id);
    if(previous && !previous.canRetry && previous.state!=="pending" && item.state==="pending")return false;
    this.attempts.delete(item.id);
    if(previous && !previous.canRetry && previous.state===item.state && previous.answer===item.answer && previous.error===item.error)return false;
    this.items.set(item.id,item);
    return true;
  }

  async load() {
    if(this.loading || !this.editor.current())return;
    this.loading=true;
    clearTimeout(this.timer);
    try {
      const {items}=await api("GET",this.path(),{signal:this.controller.signal});
      if(!this.editor.current())return;
      let changed=false;
      for(const item of items)if(this.merge(item))changed=true;
      if(changed)this.render();
      this.report("");
    } catch(error) {
      if(this.editor.current() && error.name!=="AbortError")this.report(error.message || "暂时无法读取文件问答。");
    } finally {
      this.loading=false;
      if(this.editor.current())this.scheduleRead();
    }
  }

  scheduleRead() {
    clearTimeout(this.timer);
    if(Array.from(this.items.values()).some(item=>item.state==="pending"))this.timer=setTimeout(()=>this.load(),1500);
  }

  report(message) {
    this.feedback.textContent=message;
    this.feedback.classList.toggle("hidden",!message);
    if(message)this.feedback.append(wsButton("重试读取",()=>this.load()));
    this.syncVisibility();
  }

  syncVisibility() {
    const hidden=!this.items.size && this.feedback.classList.contains("hidden");
    this.root.classList.toggle("hidden",hidden);
    this.jump.classList.toggle("hidden",hidden);
  }

  render() {
    const items=Array.from(this.items.values()).sort((a,b)=>a.created_at-b.created_at || a.id.localeCompare(b.id));
    this.cards.replaceChildren(wsText("h2","文件问答"),...items.map(item=>this.card(item)));
    this.syncVisibility();
  }

  card(item) {
    const row=wsText("article","","file-question-card");
    row.dataset.answerId=item.id;
    row.append(wsText("h3",item.question));
    if(item.state==="pending") {
      const status=wsText("p","管家正在回答…","meta");status.setAttribute("role","status");
      row.append(status);
    } else if(item.state==="failed") {
      row.append(wsText("p",item.error || "管家暂时无法回答。","status"));
      if(item.canRetry && this.attempts.has(item.id))row.append(wsButton("重试发送",()=>this.post(this.attempts.get(item.id))));
      else row.append(wsButton("重新提问",()=>this.retry(item)));
    } else {
      row.append(wsText("p",item.answer,"file-question-answer"));
      const links=wsText("div","","row");
      links.append(wsButton("查看原文",()=>openWorkspaceFileSource(item.file_id,item.source_revision,item.source_anchor,"问答来源")),
        wsButton("插入正文",()=>this.insert(item.answer)));
      row.append(links);
    }
    return row;
  }

  retry(item) {
    const id=crypto.randomUUID(),{start,end}=item.source_anchor;
    return this.post({
      payload:{request_id:id,question:item.question,source_revision:item.source_revision,source_anchor:{start,end}},
      item:{...item,id,state:"pending",answer:null,error:null,created_at:Date.now()/1000},
    });
  }

  insert(answer) {
    if(!this.editor.current() || !answer)return;
    const body=this.editor.body,at=body.selectionEnd;
    const before=at?"\n\n":"",after=at<body.value.length?"\n\n":"";
    this.editor.references.replace(at,at,before+answer+after);
    body.focus();
  }
}
