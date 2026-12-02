// 编辑中的候选与已保存的引用共用原对象；候选要由主人确认。
"use strict";

async function openWorkspaceBacklinks(target) {
  const epoch=conn.epoch;
  const dialog=wsText("dialog","","file-search-dialog");
  dialog.dataset.workspaceFileDialog="";
  const list=wsText("div","","file-search-results");
  const status=wsText("p","正在查找…","status");
  dialog.setAttribute("aria-label","被引用");
  status.setAttribute("role","status");
  dialog.append(wsText("h3","被引用"),wsButton("关闭",()=>dialog.close()),status,list);
  dialog.addEventListener("close",()=>dialog.remove(),{once:true});
  document.body.append(dialog);
  dialog.showModal();
  try {
    const {items}=await api("GET",`${workspaceBase}/backlinks/${target.kind}/${encodeURIComponent(target.id)}`);
    if(!dialog.open || epoch!==conn.epoch)return;
    status.textContent=items.length ? "" : "暂无文件引用此对象。";
    list.append(...items.map(hit=>workspaceFileResult(hit,async()=>{
      dialog.close();
      await openWorkspaceFileLocation(hit.id,{revision:hit.revision,...hit.anchor});
    })));
  } catch(error) {
    if(dialog.open && epoch===conn.epoch)status.textContent=error.message;
  }
}

class WorkspaceFileContext {
  constructor(editor) {
    this.editor=editor;
    this.body=editor.body;
    this.root=wsText("section","","file-input-context hidden");
    this.root.setAttribute("aria-label","上下文提示");
    this.list=wsText("div","","file-input-context-panel hidden");
    this.list.id="workspace-file-context-panel";
    this.list.tabIndex=-1;
    this.button=wsButton("上下文",()=>this.toggle(), "ghost");
    this.button.setAttribute("aria-label","上下文");
    this.button.setAttribute("aria-expanded","false");
    this.button.setAttribute("aria-controls",this.list.id);
    this.root.append(this.list);
    this.card=wsText("aside","","file-reference-menu file-hover-card hidden");
    this.card.setAttribute("aria-label","引用详情");
    this.root.append(this.card);
    this.sequence=0;
    this.dismissed=new Set();
    this.bind();
  }

  bind() {
    const body=this.body;
    body.setAttribute("aria-keyshortcuts","Alt+Enter");
    body.addEventListener("input",event=>{if(!event.isComposing)this.schedule();});
    body.addEventListener("compositionend",()=>this.schedule());
    body.addEventListener("pointermove",event=>this.hover(event));
    body.addEventListener("pointerleave",()=>this.deferHide());
    body.addEventListener("keydown",event=>{
      if(event.altKey && event.key==="Enter" && !event.isComposing) {
        const ref=this.at(body.selectionStart);
        if(ref){event.preventDefault();this.preview(ref,workspaceReferenceCaret(body),true);}
      } else if(event.key==="Escape" && this.reference){event.preventDefault();this.hideCard();}
    });
    this.card.addEventListener("pointerenter",()=>clearTimeout(this.hideTimer));
    this.card.addEventListener("pointerleave",()=>this.deferHide());
    this.card.addEventListener("keydown",event=>{
      if(event.key==="Escape"){event.preventDefault();this.hideCard();body.focus();}
    });
    this.list.addEventListener("keydown",event=>{
      if(event.key==="Escape"){event.preventDefault();this.toggle();this.button.focus();}
    });
  }

  toggle() {
    const open=this.button.getAttribute("aria-expanded")==="true";
    this.button.setAttribute("aria-expanded",String(!open));
    this.list.classList.toggle("hidden",open);
    if(!open){
      this.root.classList.remove("hidden");
      this.list.replaceChildren(wsText("p","正在查找…","meta"));
      this.positionList();
      this.list.focus({preventScroll:true});
      this.schedule(0);
    }
  }

  schedule(delay=400) {
    clearTimeout(this.timer);
    this.controller?.abort();
    this.sequence++;
    this.hideCard();
    this.timer=setTimeout(()=>this.scan(this.sequence),delay);
  }

  async scan(sequence) {
    const editor=this.editor;
    if(!editor.current())return;
    const value=this.body.value;
    let start=Math.max(0,this.body.selectionStart-3500);
    if(/[\uDC00-\uDFFF]/u.test(value[start] || ""))start--;
    let end=start+5500;
    if(/[\uD800-\uDBFF]/u.test(value[end-1] || ""))end--;
    const text=value.slice(start,end);
    if(!text.trim()){this.render([]);return;}
    const controller=new AbortController();
    this.controller=controller;
    const revision=editor.item?.data.current_revision;
    const source=editor.item && revision ? {file_id:editor.item.id,revision} : {};
    const active=()=>editor.current() && value===this.body.value && sequence===this.sequence;
    try {
      const {items}=await api("POST",workspaceBase+"/input-context",{json:{text,...source},signal:controller.signal});
      if(!active())return;
      const hints=items.map(hint=>({...hint,start:hint.start+start,end:hint.end+start}));
      this.render(hints.filter(hint=>this.available(hint,value)));
    } catch(error) {
      if(!active() || error.name==="AbortError")return;
      if(error.status===409 && revision!==editor.item?.data.current_revision)this.schedule(0);
      else if(this.button.getAttribute("aria-expanded")==="true")this.list.textContent=error.message;
    }
  }

  available(hint,value=this.body.value) {
    return !this.dismissed.has(hint.key) && value.slice(hint.start,hint.end)===hint.text &&
      !this.editor.references.items.some(ref=>ref.start<hint.end && ref.end>hint.start);
  }

  render(hints) {
    const open=this.button.getAttribute("aria-expanded")==="true";
    this.button.textContent=hints.length ? `上下文 ${hints.length}` : "上下文";
    this.root.classList.toggle("hidden",!open && !this.reference);
    this.list.classList.toggle("hidden",!open);
    this.list.replaceChildren(...(hints.length ? hints.map(hint=>this.hint(hint)) : [wsText("p","目前没有上下文提示。","meta")]));
    if(open)this.positionList();
  }

  positionList() {
    const bounds=this.button.getBoundingClientRect();
    this.list.style.left=Math.max(12,Math.min(bounds.right-this.list.offsetWidth,innerWidth-this.list.offsetWidth-12))+"px";
    this.list.style.top=Math.max(12,Math.min(bounds.bottom+8,innerHeight-this.list.offsetHeight-12))+"px";
  }

  hint(hint) {
    const row=wsText("section","","file-context-row");
    const title=wsButton(hint.text,()=>{
      if(this.available(hint))focusWorkspaceFileSource(this.body,hint);
    });
    title.classList.add("file-context-quote");
    row.append(title,wsText("span",workspaceReferenceKinds[hint.kind] || hint.detail,"meta"));
    for(const target of hint.candidates)row.append(this.candidate(hint,target));
    if(hint.kind==="date" && /^\d{4}-\d{2}-\d{2}$/.test(hint.detail) && hint.text!==hint.detail){
      row.append(wsButton("补上日期",()=>{
        if(!this.available(hint))return;
        this.editor.references.replace(hint.end,hint.end,"（"+hint.detail+"）");
        this.dismissed.add(hint.key);
        this.schedule(0);
      }));
    }
    row.append(wsButton("忽略",()=>this.ignore(hint)));
    return row;
  }

  candidate(hint,target) {
    const detail=target.detail || (hint.candidates.length>1 ? target.id.slice(-8) : "");
    const option=wsText("div","","file-context-candidate");
    const label=[target.label,detail].filter(Boolean).join(" · ");
    const confirm=wsButton("关联 "+label,()=>{
      if(!this.available(hint))return;
      if(this.editor.references.items.length>=workspaceReferenceLimit)throw new Error("此文件已达到引用数量上限。");
      this.editor.references.insert(hint.start,hint.end,{kind:hint.kind,id:target.id,label:hint.text});
      this.schedule(0);
    });
    option.append(confirm,wsButton("看档案",()=>openWorkspaceReferenceTarget({kind:hint.kind,id:target.id})));
    if(target.background)option.append(wsText("p",target.background,"meta"));
    if(hint.kind==="organization" || hint.kind==="person"){
      option.append(wsButton("查相关资料",()=>openWorkspaceFileLookup(hint.text)));
    }
    return option;
  }

  async ignore(hint) {
    if(!this.available(hint))return;
    const editor=this.editor;
    const text=this.body.value;
    if(!await editor.flush() || !editor.current() || text!==this.body.value || !this.available(hint))return;
    await api("POST",workspaceBase+"/input-context/ignore",{json:{
      file_id:editor.item.id,revision:editor.item.data.current_revision,key:hint.key,
    }});
    if(editor.current()){
      this.dismissed.add(hint.key);
      this.schedule(0);
    }
  }

  at(index) {
    return this.editor.references.items.find(ref=>ref.start<=index && index<ref.end);
  }

  hover(event) {
    if(!this.editor.references.items.length || event.buttons)return;
    clearTimeout(this.hideTimer);
    clearTimeout(this.hoverTimer);
    const point={left:event.clientX,top:event.clientY,height:12};
    this.hoverTimer=setTimeout(()=>{
      const index=workspaceFileDropOffset(this.body,point.left,point.top);
      const ref=this.at(index);
      if(ref)this.preview(ref,point);
      else this.hideCard();
    },240);
  }

  deferHide() {
    clearTimeout(this.hoverTimer);
    clearTimeout(this.hideTimer);
    this.hideTimer=setTimeout(()=>this.hideCard(),160);
  }

  async preview(ref,point,keyboard=false) {
    if(this.reference===ref){
      if(keyboard)this.card.querySelector("button")?.focus();
      return;
    }
    this.reference=ref;
    this.root.classList.remove("hidden");
    if(this.button.getAttribute("aria-expanded")!=="true")this.list.classList.add("hidden");
    this.card.classList.remove("hidden");
    this.card.replaceChildren(wsText("p","正在读取…","meta"));
    this.position(point);
    try {
      const target=await resolveWorkspaceReferenceTarget(ref.kind,ref.id);
      if(!this.editor.current() || this.reference!==ref)return;
      const open=wsButton("打开对象",()=>openWorkspaceReferenceTarget(ref));
      this.card.replaceChildren(wsText("strong",target.label),
        wsText("p",[workspaceReferenceKinds[ref.kind],target.detail].filter(Boolean).join(" · "),"meta"),
        open,wsButton("被引用",async()=>{this.hideCard();await openWorkspaceBacklinks(ref);}),
        wsButton("更换关联",()=>this.rebind(ref)));
      this.position(point);
      if(keyboard)open.focus();
    } catch(error) {
      if(this.editor.current() && this.reference===ref){
        this.card.replaceChildren(wsText("p",error.message,"status"));
        if(error.status===404)this.card.append(wsButton("更换关联",()=>this.rebind(ref)));
        this.position(point);
        if(keyboard)this.card.querySelector("button")?.focus();
      }
    }
  }

  rebind(ref) {
    const field=wsText("input","");
    field.type="search";
    field.setAttribute("aria-label","查找替代对象");
    const list=wsText("div","");
    const search=async()=>{
      const {value}=field;
      const matches=await findWorkspaceReferenceTargets(value.trim(),undefined,[ref.kind]);
      if(!this.editor.current() || this.reference!==ref || value!==field.value)return;
      list.replaceChildren(...matches.map(target=>wsButton([target.label,target.detail].filter(Boolean).join(" · "),()=>{
        if(!this.editor.references.items.includes(ref))return;
        this.editor.references.insert(ref.start,ref.end,{...target,label:this.body.value.slice(ref.start+1,ref.end)});
        this.hideCard();
        this.body.focus();
      })));
    };
    this.card.replaceChildren(field,wsButton("查找",search),list,wsButton("关闭",()=>{this.hideCard();this.body.focus();}));
    field.addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();search().catch(fail);}});
    field.focus();
  }

  position(point) {
    this.card.style.left=Math.max(12,Math.min(point.left,innerWidth-this.card.offsetWidth-12))+"px";
    const below=point.top+point.height+6;
    const top=below+this.card.offsetHeight>innerHeight-12
      ? Math.max(12,point.top-this.card.offsetHeight-6) : below;
    this.card.style.top=top+"px";
  }

  hideCard() {
    this.reference=null;
    this.card.classList.add("hidden");
    if(this.button.getAttribute("aria-expanded")!=="true")this.root.classList.add("hidden");
  }

  dispose() {
    clearTimeout(this.timer);
    clearTimeout(this.hoverTimer);
    clearTimeout(this.hideTimer);
    this.controller?.abort();
  }
}
