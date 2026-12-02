// 主对话的输入提示只查本人资料，确认事项时沿用现有的事项上下文。
"use strict";

const workspaceChatContextLabels={person:"人物",organization:"公司",matter:"事项",date:"时间",verify:"待核实"};

class WorkspaceChatContext {
  constructor(input,form,{request,identity,active,choose,show,lookup}) {
    this.input=input;
    this.request=request;
    this.identity=identity;
    this.active=active;
    this.choose=choose;
    this.show=show;
    this.lookup=lookup;
    this.sequence=0;
    this.ignored=new Set();
    this.root=this.node("section","","chat-input-context hidden");
    this.root.setAttribute("aria-label","对话输入上下文");
    this.toggle=this.button("上下文提示",()=>this.setOpen(!this.open));
    this.toggle.classList.add("chat-context-toggle");
    this.toggle.setAttribute("aria-controls","chat-context-matches");
    this.list=this.node("div","","chat-context-matches");
    this.list.id="chat-context-matches";
    this.root.append(this.toggle,this.list);
    this.setOpen(false);
    form.prepend(this.root);
    input.addEventListener("input",event=>{if(!event.isComposing)this.schedule();});
    input.addEventListener("compositionend",()=>this.schedule());
    this.root.addEventListener("keydown",event=>{
      if(event.key!=="Escape")return;
      this.setOpen(false);
      this.toggle.focus();
    });
  }

  node(tag,text,className="") {
    const node=document.createElement(tag);
    node.textContent=text;
    node.className=className;
    return node;
  }

  button(title,action) {
    const button=this.node("button",title,"chat-context-action");
    button.type="button";
    button.addEventListener("click",action);
    return button;
  }

  setOpen(open) {
    this.open=open;
    this.toggle.setAttribute("aria-expanded",String(open));
    this.list.classList.toggle("hidden",!open);
  }

  reset() {
    this.cancel();
    this.ignored.clear();
    this.root.classList.add("hidden");
    this.list.replaceChildren();
    this.setOpen(false);
  }

  cancel() {
    clearTimeout(this.timer);
    this.controller?.abort();
    this.sequence++;
  }

  schedule() {
    this.cancel();
    const {value,selectionStart}=this.input;
    if(!this.active() || !value.trim()) {
      this.reset();
      return;
    }
    // 输入过长时只查询光标附近的一段，边界不切开 UTF-16 代理对。
    let start=Math.max(0,selectionStart-4000);
    let end=Math.min(value.length,start+5500);
    if(/[\uDC00-\uDFFF]/u.test(value[start] || ""))start--;
    if(/[\uD800-\uDBFF]/u.test(value[end-1] || ""))end--;
    const text=value.slice(start,end);
    this.list.replaceChildren(this.node("p","正在查找…","chat-context-meta"));
    const sequence=this.sequence,identity=this.identity();
    const current=()=>sequence===this.sequence && identity===this.identity() &&
      this.active() && value===this.input.value;
    this.timer=setTimeout(()=>this.scan(text,start,current),380);
  }

  async scan(text,start,current) {
    if(!current())return;
    if(!text.trim()){this.render([],current);return;}
    const controller=new AbortController();
    this.controller=controller;
    try {
      const {items}=await this.request("POST","/v1/workspace/input-context",{json:{text},signal:controller.signal});
      if(!current())return;
      const hints=items.map(hint=>({...hint,start:hint.start+start,end:hint.end+start}));
      this.render(hints,current);
    } catch(error) {
      if(!current() || error.name==="AbortError")return;
      this.root.classList.remove("hidden");
      this.toggle.textContent="上下文提示";
      this.list.replaceChildren(this.node("p",error.message,"chat-context-meta"),
        this.button("重试",()=>this.schedule()));
    }
  }

  render(hints,current) {
    const available=hints.filter(hint=>!this.ignored.has(hint.key));
    this.root.classList.toggle("hidden",!available.length);
    this.toggle.textContent=available.length ? `上下文提示 · ${available.length}` : "上下文提示";
    this.list.replaceChildren(...available.map(hint=>this.hint(hint,hints,current)));
  }

  hint(hint,hints,current) {
    const row=this.node("section","","chat-context-hint");
    const label=this.button(hint.text,()=>{
      if(!current())return;
      this.input.focus({preventScroll:true});
      this.input.setSelectionRange(hint.start,hint.end);
    });
    label.classList.add("chat-context-quote");
    const detail=[...new Set([workspaceChatContextLabels[hint.kind],hint.detail])].filter(Boolean).join(" · ");
    row.append(label,this.node("span",detail,"chat-context-meta"),this.button("忽略",()=>{
      if(!current())return;
      this.ignored.add(hint.key);
      this.render(hints,current);
      (this.root.classList.contains("hidden")?this.input:this.toggle).focus({preventScroll:true});
    }));
    for(const value of hint.candidates)row.append(this.candidate(hint,value,current));
    if(hint.candidates.length) {
      const matches=this.node("div","","chat-context-evidence");
      row.append(this.button("查看相关文件",()=>{
        if(!current())return;
        const query=hint.candidates.length===1 ? hint.candidates[0].label : hint.text;
        if(this.lookup)this.lookup(query);
        else this.findFiles(query,matches,current);
      }),matches);
    }
    return row;
  }

  candidate(hint,target,current) {
    const option=this.node("div","","chat-context-candidate");
    option.append(this.node("strong",target.label));
    if(target.detail)option.append(this.node("span",target.detail,"chat-context-meta"));
    if(hint.kind==="matter" && this.choose)option.append(this.button("关联事项 "+target.label,()=>{
      if(current() && this.choose(target))this.input.focus({preventScroll:true});
    }));
    if(this.show) {
      const open=this.button("打开档案",()=>{
        if(current())this.show({kind:hint.kind,id:target.id});
      });
      open.setAttribute("aria-label","打开 "+target.label+" 的档案");
      option.append(open);
    }
    if(target.background)option.append(this.node("p",target.background,"chat-context-meta"));
    return option;
  }

  async findFiles(query,list,current) {
    list.textContent="正在查找…";
    try {
      const {items}=await this.request("POST","/v1/workspace/file-search",{json:{q:query,limit:5}});
      if(!current() || !list.isConnected)return;
      const links=items.map(item=>{
        const link=this.node("a",item.name);
        link.href="/workspace?"+new URLSearchParams({file:item.id});
        link.target="_blank";
        link.rel="noopener";
        return link;
      });
      if(links.length)list.replaceChildren(...links);
      else list.textContent="没有找到相关文件。";
    } catch(error) {
      if(current() && error.name!=="AbortError")list.textContent=error.message;
    }
  }
}

function mountWorkspaceChatContext() {
  const input=document.getElementById("message"),form=input?.closest("form");
  if(!form)return null;
  if(typeof entryApi==="function")return new WorkspaceChatContext(input,form,{
    request:entryApi,
    identity:()=>entry.epoch,
    active:()=>Boolean(entry.me?.user_id) && !input.disabled,
  });
  return new WorkspaceChatContext(input,form,{
    request:api,
    identity:()=>conn.epoch,
    active:()=>Boolean(conn.ready && conn.me?.user_id && !chat.sessionId && !chat.routing && !chat.streaming && !input.disabled),
    choose:target=>{
      workspaceChat.matter={id:target.id,data:{title:target.label}};
      workspaceChat.request=null;
      renderAttachmentChips();
      return true;
    },
    show:target=>openWorkspaceReferenceTarget(target).catch(fail),
    lookup:query=>openWorkspaceFileLookup(query),
  });
}

const workspaceChatContext=mountWorkspaceChatContext();
function resetWorkspaceChatContext() {
  workspaceChatContext?.reset();
}
