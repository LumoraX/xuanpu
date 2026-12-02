// 正文保留普通文本，显式选择的对象另存标识和 UTF-16 范围。
"use strict";

const workspaceReferenceLimit=40;

function workspaceReferenceEdit(previous,next,selection) {
  const delta=next.length-previous.length;
  if(selection) {
    let {start,end,type}=selection;
    if(start===end && delta<0) {
      if(type.endsWith("Backward"))start=Math.max(0,start+delta);
      if(type.endsWith("Forward"))end=Math.min(previous.length,end-delta);
    }
    const insertedEnd=end+delta;
    if(insertedEnd>=start && previous.slice(0,start)===next.slice(0,start) &&
      previous.slice(end)===next.slice(insertedEnd))return {start,end,delta};
  }
  let start=0,end=previous.length,nextEnd=next.length;
  while(start<end && start<nextEnd && previous[start]===next[start])start++;
  while(end>start && nextEnd>start && previous[end-1]===next[nextEnd-1]){end--;nextEnd--;}
  return {start,end,delta};
}

function workspaceReferenceCaret(body) {
  const bounds=body.getBoundingClientRect(),cursor=body.selectionStart;
  if(cursor>100000)return {left:bounds.left,top:Math.min(bounds.bottom,innerHeight-34),height:28};
  const style=getComputedStyle(body),mirror=wsText("div",body.value.slice(0,cursor),"file-reference-caret");
  const caret=wsText("span",body.value.slice(cursor,cursor+256).split("\n",1)[0] || "\u200b");
  Object.assign(mirror.style,{width:body.clientWidth+"px",font:style.font,letterSpacing:style.letterSpacing,tabSize:style.tabSize});
  mirror.append(caret);
  document.body.append(mirror);
  const origin=mirror.getBoundingClientRect(),point=caret.getClientRects()[0];
  mirror.remove();
  return {
    left:bounds.left+point.left-origin.left-body.scrollLeft,
    top:bounds.top+point.top-origin.top-body.scrollTop,
    height:point.height,
  };
}

function workspaceFileDropOffset(body,x,y) {
  const position=document.caretPositionFromPoint?.(x,y);
  if(position?.offsetNode===body)return position.offset;

  // 只提供旧光标接口的浏览器需要通过同样排版的文本取落点。
  const bounds=body.getBoundingClientRect(),style=getComputedStyle(body);
  const mirror=wsText("div",body.value+"\u200b","file-reference-drop-mirror");
  Object.assign(mirror.style,{
    left:bounds.left+body.clientLeft+"px",top:bounds.top+body.clientTop+"px",
    width:body.clientWidth+"px",height:body.clientHeight+"px",padding:style.padding,
    font:style.font,letterSpacing:style.letterSpacing,tabSize:style.tabSize,
    direction:style.direction,textAlign:style.textAlign,whiteSpace:style.whiteSpace,
    overflowWrap:style.overflowWrap,wordBreak:style.wordBreak,
  });
  document.body.append(mirror);
  mirror.scrollTop=body.scrollTop;
  mirror.scrollLeft=body.scrollLeft;
  const hit=document.caretRangeFromPoint?.(x,y);
  const offset=hit?.startContainer===mirror.firstChild ? hit.startOffset : body.value.length;
  mirror.remove();
  return Math.min(offset,body.value.length);
}

function enableWorkspaceFileReferenceDrop(editor) {
  const {body,references}=editor;
  const highlight="file-reference-drop-active";
  function source(event) {
    if(!editor.current() || !event.dataTransfer?.types.includes(workspaceTreeFileTransfer))return null;
    const file=workspace.files.get(workspaceFileTree.dragged);
    return file?.kind==="file" && file.id!==editor.item?.id && !file.trashed_at ? file : null;
  }
  body.addEventListener("dragover",event=>{
    if(!source(event))return;
    event.preventDefault();
    event.dataTransfer.dropEffect="copy";
    body.classList.add(highlight);
  });
  body.addEventListener("dragleave",()=>body.classList.remove(highlight));
  body.addEventListener("drop",event=>{
    body.classList.remove(highlight);
    const file=source(event);
    if(!file || event.dataTransfer.getData(workspaceTreeFileTransfer)!==file.id)return;
    event.preventDefault();
    if(references.items.length>=workspaceReferenceLimit) {
      toast("此文件已达到引用数量上限。","info");
      return;
    }
    const offset=workspaceFileDropOffset(body,event.clientX,event.clientY);
    const existing=references.items.find(ref=>ref.start<offset && offset<ref.end);
    // 落在已有引用内时，插在它旁边，保留两条引用。
    const index=existing ? (offset-existing.start<existing.end-offset ? existing.start : existing.end) : offset;
    const prefix=index && !/\s/u.test(body.value[index-1]) ? " " : "";
    body.focus({preventScroll:true});
    references.insert(index,index,{kind:"file",id:file.id,label:file.data.name},prefix);
  });
}

class WorkspaceFileReferences {
  constructor(editor,items,{kinds,id="workspace-reference-options"}={}) {
    this.editor=editor;
    this.kinds=kinds;
    this.body=editor.body;
    this.text=this.body.value;
    this.items=items;
    this.menu=wsText("div","","file-reference-menu hidden");
    this.menu.id=id;
    this.menu.setAttribute("role","listbox");
    this.menu.setAttribute("aria-label","引用对象");
    this.body.setAttribute("aria-controls",this.menu.id);
    this.body.setAttribute("aria-autocomplete","list");
    this.body.addEventListener("beforeinput",event=>{
      this.selection={start:this.body.selectionStart,end:this.body.selectionEnd,type:event.inputType || ""};
    });
    this.body.addEventListener("input",event=>{
      this.syncText(this.selection);
      this.selection=null;
      if(!event.isComposing)this.scan();
    });
    this.body.addEventListener("compositionstart",()=>this.close());
    this.body.addEventListener("compositionend",()=>{this.syncText();this.scan();});
    this.body.addEventListener("keydown",event=>this.handleKey(event));
    this.body.addEventListener("blur",()=>this.close());
    this.body.addEventListener("click",()=>this.close());
    this.menu.addEventListener("pointerdown",event=>{if(event.target.closest("button"))event.preventDefault();});
  }

  syncText(selection) {
    const next=this.body.value;
    if(next!==this.text)this.rebase(workspaceReferenceEdit(this.text,next,selection));
    this.text=next;
  }

  rebase({start,end,delta}) {
    if(!this.items.some(reference=>reference.end>start && (delta || reference.start<end)))return;
    // 普通修改只移动未触及的引用。改写引用显示文字时，删除该处的绑定。
    this.items=this.items.flatMap(reference=>{
      if(reference.end<=start)return [reference];
      if(reference.start>=end)return [{...reference,start:reference.start+delta,end:reference.end+delta}];
      return [];
    });
  }

  replace(start,end,text,reference=null) {
    this.rebase({start,end,delta:text.length-(end-start)});
    this.body.setRangeText(text,start,end,"end");
    this.text=this.body.value;
    if(reference)this.items=[...this.items,reference].sort((a,b)=>a.start-b.start);
    this.editor.schedule();
  }

  remove(reference) {
    this.items=this.items.filter(item=>item!==reference);
    this.editor.schedule();
  }

  trigger() {
    const body=this.body,cursor=body.selectionStart;
    if(document.activeElement!==body || !cursor || cursor!==body.selectionEnd)return null;
    const start=Math.max(body.value.lastIndexOf("@",cursor-1),body.value.lastIndexOf("＠",cursor-1));
    if(start<0 || cursor-start>61 || (start && !/[\s(（[【「『《，。！？；：、\p{Script=Han}]/u.test(body.value[start-1])))return null;
    const query=body.value.slice(start+1,cursor);
    if(query.includes("\n") || this.items.some(ref=>ref.start===start))return null;
    return {start,end:cursor,query};
  }

  scan() {
    const trigger=this.trigger();
    this.close();
    if(!trigger || !this.editor.current())return;
    this.active=trigger;
    this.renderStatus(this.items.length>=workspaceReferenceLimit?"此文件已达到引用数量上限。":"正在查找…");
    if(this.items.length>=workspaceReferenceLimit)return;
    const controller=new AbortController();
    this.controller=controller;
    this.timer=setTimeout(async()=>{
      try {
        const matches=await findWorkspaceReferenceTargets(trigger.query.trim(),controller.signal,this.kinds);
        if(!this.isActive(trigger))return;
        this.render(matches);
      } catch(error) {
        if(this.isActive(trigger) && error.name!=="AbortError")this.renderStatus(error.message || "查找引用对象失败。");
      }
    },160);
  }

  isActive(trigger) {
    const focus=this.trigger();
    return this.editor.current() && this.active===trigger && focus?.start===trigger.start && focus.end===trigger.end && focus.query===trigger.query;
  }

  renderStatus(message) {
    const line=wsText("div",message,"file-reference-status");
    line.setAttribute("role","status");
    this.menu.replaceChildren(line);
    this.position();
  }

  render(matches) {
    const unavailable=matches.unavailableKinds?.map(kind=>workspaceReferenceKinds[kind]).join("、");
    if(!matches.length){this.renderStatus(unavailable ? `部分查找失败（${unavailable}）。` : "没有匹配的引用对象。");return;}
    this.options=matches.map((target,index)=>{
      const button=wsButton("",()=>this.choose(target),"ghost file-reference-option");
      const type=workspaceReferenceKinds[target.kind];
      button.id=this.menu.id+"-"+index;
      button.tabIndex=-1;
      button.dataset.kind=target.kind;
      button.setAttribute("role","option");
      button.setAttribute("aria-selected","false");
      button.append(wsText("span",type,"file-reference-kind"),wsText("span",target.label,"file-reference-name"));
      if(target.detail)button.append(wsText("span",target.detail,"file-reference-detail"));
      return button;
    });
    this.menu.replaceChildren(...this.options);
    if(unavailable)this.menu.append(wsText("div",`部分查找失败（${unavailable}）。`,"file-reference-status"));
    this.position();
  }

  position() {
    const caret=workspaceReferenceCaret(this.body);
    this.menu.classList.remove("hidden");
    const left=Math.max(12,Math.min(caret.left,innerWidth-this.menu.offsetWidth-12));
    const below=caret.top+caret.height+7,above=caret.top-this.menu.offsetHeight-7;
    const preferred=below+this.menu.offsetHeight<=innerHeight-12 || above<12 ? below : above;
    const top=Math.max(12,Math.min(preferred,innerHeight-this.menu.offsetHeight-12));
    this.menu.style.left=left+"px";
    this.menu.style.top=top+"px";
  }

  close() {
    clearTimeout(this.timer);
    this.controller?.abort();
    this.controller=null;
    this.active=null;
    this.options=[];
    this.selected=-1;
    this.menu.classList.add("hidden");
    this.menu.replaceChildren();
    this.body.removeAttribute("aria-activedescendant");
  }

  handleKey(event) {
    if(!this.active || event.isComposing || event.keyCode===229)return;
    if(event.key==="Escape") {
      event.preventDefault();
      this.close();
    } else if(this.options.length && ["ArrowDown","ArrowUp"].includes(event.key)) {
      event.preventDefault();
      const length=this.options.length,step=event.key==="ArrowDown"?1:-1;
      this.options[this.selected]?.setAttribute("aria-selected","false");
      this.selected=this.selected<0?(step===1?0:length-1):(this.selected+step+length)%length;
      const option=this.options[this.selected];
      option.setAttribute("aria-selected","true");
      this.body.setAttribute("aria-activedescendant",option.id);
      option.scrollIntoView({block:"nearest"});
    } else if(event.key==="Enter" && this.selected>=0) {
      event.preventDefault();
      this.options[this.selected].click();
    } else if(["ArrowLeft","ArrowRight","Home","End","Tab"].includes(event.key)) {
      this.close();
    }
  }

  choose(target) {
    const trigger=this.active;
    if(!trigger || !this.isActive(trigger) || this.items.length>=workspaceReferenceLimit)return;
    this.insert(trigger.start,trigger.end,target);
  }

  insert(start,end,target,prefix="") {
    const text="@"+target.label.replace(/[\r\n\v\f\u0085\u2028\u2029]+/gu," ").trim();
    const suffix=/^\s/u.test(this.body.value.slice(end,end+1))?"":" ";
    const referenceStart=start+prefix.length;
    this.close();
    this.replace(start,end,prefix+text+suffix,{kind:target.kind,id:target.id,start:referenceStart,end:referenceStart+text.length});
  }
}

function workspaceReferenceButton(reference,editor) {
  const text=editor.body.value.slice(reference.start,reference.end);
  const button=wsButton(text,()=>openWorkspaceReferenceTarget(reference),"ghost file-reference-link");
  return button;
}

async function renderWorkspaceReferencePanel(container,editor) {
  if(!editor.references.items.length){container.textContent="此文件没有引用对象。在正文输入 @ 可选择已有对象。";return;}
  const list=wsText("ul","","file-reference-list");
  const lookups=new Map();
  for(const reference of editor.references.items) {
    const row=wsText("li","","file-reference-entry");
    const name=workspaceReferenceButton(reference,editor);
    name.disabled=true;
    const detail=wsText("span","","meta");
    const remove=wsButton("解除引用",()=>{
      editor.references.remove(reference);
      return renderWorkspaceReferencePanel(container,editor);
    });
    remove.setAttribute("aria-label","解除引用 "+editor.body.value.slice(reference.start,reference.end));
    row.append(wsText("span",workspaceReferenceKinds[reference.kind],"file-reference-kind"),name,detail,remove);
    list.append(row);
    const key=reference.kind+":"+reference.id;
    if(!lookups.has(key))lookups.set(key,resolveWorkspaceReferenceTarget(reference.kind,reference.id));
    lookups.get(key).then(target=>{
      if(!editor.current() || !row.isConnected)return;
      name.textContent=target.label;
      name.disabled=false;
      detail.textContent=target.detail || "";
    }).catch(error=>{
      if(editor.current() && row.isConnected)detail.textContent=error.message || "引用对象暂不可用";
    });
  }
  container.replaceChildren(list);
}
