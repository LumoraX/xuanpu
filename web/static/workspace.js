// 原生个人工作区：所有模块使用同一权限、数据与版本规则。
"use strict";
const workspace = {kind:null, generation:0, parent:null, trashed:false, search:"", fileDate:"", items:[], files:new Map(), settings:null, summary:null, matter:null, picking:false, fileEditor:null};
const workspaceNames = {file:"我的文件",folder:"文件",matter:"我的事项",todo:"我的待办",event:"我的日程",skill:"个人能力",settings:"助手设置",proactive:"业务跟进",task:"我的工作",definition:"执行安排",finance:"财务记录与审批",material:"输入记录","butler-delivery":"管家产物"};
const workspaceDocumentKinds=new Set(["file","material","butler-delivery"]);
const workspaceRecordStatus={active:"进行中",completed:"已完成",archived:"已归档",open:"待完成",done:"已完成"};
const workspaceBase = "/v1/workspace";
function wsButton(text, action, kind="ghost") {
  const button=document.createElement("button"); button.type="button"; button.className=kind; button.textContent=text;
  button.addEventListener("click",()=>Promise.resolve().then(action).catch(fail)); return button;
}
function wsText(tag,text,className="") {
  const node=document.createElement(tag); node.textContent=text; node.className=className; return node;
}
function workspaceCurrent(generation,epoch) { return generation===workspace.generation && epoch===conn.epoch && conn.ready; }
function isWorkspaceDocumentView() { return workspaceDocumentKinds.has(workspace.kind) && !workspace.picking; }
function clearWorkspaceFileEditor() {
  workspace.fileEditor?.dispose();
  workspace.fileEditor=null;
  document.body.classList.remove("workspace-writing");
}
async function finishWorkspaceFileEdit() {
  const editor=workspace.fileEditor;
  if(!editor)return true;
  if(!await editor.flush() || workspace.fileEditor!==editor)return false;
  clearWorkspaceFileEditor();
  return true;
}
function resetWorkspace() {
  clearWorkspaceFileEditor();
  if(typeof resetWorkspaceFileDiscovery==="function")resetWorkspaceFileDiscovery();
  if(typeof resetWorkspaceButlerDeliveries==="function")resetWorkspaceButlerDeliveries();
  workspace.generation++; workspace.kind=null; workspace.settings=null; workspace.summary=null; workspace.items=[]; workspace.parent=null; workspace.matter=null;
  workspace.files.clear();
  workspace.trashed=false; workspace.picking=false; workspace.search=""; workspace.fileDate="";
  resetWorkspaceFileTree();
  $("workspace-window").classList.add("hidden"); $("workspace-nav").classList.add("hidden");
  $("workspace-content").replaceChildren(); $("workspace-toolbar").replaceChildren(); $("workspace-draft").replaceChildren();
  $("workspace-feedback").textContent=""; $("assistant-name").textContent="玄圃助手";
  document.body.classList.remove("workspace-open"); resetWorkspaceChat();
  if(typeof resetTaskDefinitions==="function")resetTaskDefinitions();
  if(typeof resetWorkTasks==="function")resetWorkTasks();
  if(typeof resetProactive==="function")resetProactive();
  if(typeof resetFinance==="function")resetFinance();
}
async function startWorkspace() {
  if (!conn.me?.user_id || !conn.ready) return;
  $("workspace-nav").classList.remove("hidden"); $("attach-file").disabled=false;
  await refreshWorkspaceSummary();
  if (!chat.sessionId) await loadMainConversation();
  if(typeof openWorkspaceRequestedFile==="function")await openWorkspaceRequestedFile();
}
async function refreshWorkspaceSummary() {
  if(!conn.ready || !conn.me?.user_id)return;
  const epoch=conn.epoch;
  const [summary,settings]=await Promise.all([api("GET",workspaceBase+"/summary"),api("GET",workspaceBase+"/settings")]);
  if(epoch!==conn.epoch)return;
  workspace.summary=summary;workspace.settings=settings; $("assistant-name").textContent=settings.assistant_name;
  for(const node of document.querySelectorAll("[data-count]")) node.textContent=summary.counts[node.dataset.count] || "";
}
async function openWorkspace(kind,options={}) {
  if(!conn.ready || !conn.me?.user_id)return;
  if(workspace.fileEditor && !await finishWorkspaceFileEdit())return;
  selectWorkspaceView(kind,options);
  await refreshWorkspace();
}
function selectWorkspaceView(kind,{picking=false,matter=null,parent=null,preserveFileLink=false}={}) {
  if(!preserveFileLink && typeof clearWorkspaceFileLink==="function")clearWorkspaceFileLink();
  workspace.kind=kind; workspace.parent=parent; workspace.search=""; workspace.fileDate=""; workspace.trashed=false; workspace.picking=picking; workspace.matter=matter;
  if(isWorkspaceDocumentView() && !$("tab-sessions").classList.contains("active"))activateTab("sessions");
  $("workspace-window").classList.remove("hidden"); document.body.classList.add("workspace-open");
  for(const node of document.querySelectorAll("[data-workspace]"))node.setAttribute("aria-expanded",String(node.dataset.workspace===kind));
  setWorkspaceTreeActive(parent);
  if(parent)setWorkspaceTreeExpanded(parent);
  renderWorkspaceFileTree();
}
async function closeWorkspace() {
  if(workspace.fileEditor && !await finishWorkspaceFileEdit())return;
  if(typeof clearWorkspaceFileLink==="function")clearWorkspaceFileLink();
  workspace.generation++; workspace.kind=null; workspace.picking=false;
  $("workspace-window").classList.add("hidden"); document.body.classList.remove("workspace-open");
  for(const node of document.querySelectorAll("[data-workspace]"))node.setAttribute("aria-expanded","false");
  renderWorkspaceFileTree();
}
async function refreshWorkspace() {
  if(workspace.fileEditor && !await finishWorkspaceFileEdit())return;
  const generation=++workspace.generation,epoch=conn.epoch,kind=workspace.kind;
  if(!kind)return;
  if(kind==="file" && (workspace.trashed || $("workspace-file-tree").classList.contains("hidden")))renderWorkspaceFileTree();
  $("workspace-title").textContent=workspaceNames[kind]+(workspace.picking?" · 选择附件":"");
  $("workspace-feedback").textContent="正在加载…";
  $("workspace-content").replaceChildren(); $("workspace-toolbar").replaceChildren();
  try {
    if(kind==="definition") {
      await renderTaskDefinitionList(generation,epoch);
      return;
    }
    if(kind==="finance") {
      await renderFinanceList(generation,epoch);
    } else if(kind==="task") {
      await renderWorkTaskList(generation,epoch);
    } else if(kind==="proactive") {
      await renderProactiveList(generation,epoch);
    } else if(kind==="material") {
      await renderWorkspaceMaterials(generation,epoch);
    } else if(kind==="butler-delivery") {
      await renderWorkspaceButlerDelivery(generation,epoch);
    } else if(kind==="settings") {
      const settings=await api("GET",workspaceBase+"/settings");
      if(!workspaceCurrent(generation,epoch))return;
      workspace.settings=settings; renderWorkspaceSettings(settings);
    } else {
      const params=new URLSearchParams({trashed:String(workspace.trashed)});
      if(kind!=="file")params.set("kind",kind);
      if(workspace.search)params.set("search",workspace.search);
      const {items}=await api("GET",workspaceBase+"/items?"+params);
      if(!workspaceCurrent(generation,epoch))return;
      const visibleItems=kind==="file"?items.filter(item=>!item.data.butler_delivery_id):items;
      workspace.items=visibleItems;
      if(kind==="file" && !workspace.trashed && !workspace.search) {
        workspace.files=new Map(visibleItems.filter(isWorkspaceFileNode).map(item=>[item.id,item]));
        renderWorkspaceFileTree();
      }
      renderWorkspaceToolbar(kind);
      if(kind==="file")renderWorkspaceFiles(visibleItems);
      else renderWorkspaceRecords(items.filter(x=>!workspace.matter || x.data.matter_id===workspace.matter));
      if(kind==="event" && !workspace.trashed)await appendCalendarReminders(generation,epoch);
      if(kind==="todo" && !workspace.trashed)await appendWorkspaceApprovals(generation,epoch);
    }
    if(kind!=="finance" && workspaceCurrent(generation,epoch))$("workspace-feedback").textContent="";
  } catch(error) {
    if(!workspaceCurrent(generation,epoch)||error.name==="AbortError")return;
    $("workspace-feedback").textContent=error.message;
    $("workspace-content").append(wsButton("重新加载",refreshWorkspace));
  }
}
function renderWorkspaceToolbar(kind) {
  const box=$("workspace-toolbar");
  if(kind==="file") { renderFileToolbar(box); return; }
  box.append(wsButton("新建"+{matter:"事项",todo:"待办",event:"日程",skill:"能力"}[kind],()=>editWorkspaceRecord(kind),""));
  const search=document.createElement("input");search.type="search";search.placeholder="搜索"+workspaceNames[kind];search.setAttribute("aria-label",search.placeholder);search.value=workspace.search;
  search.addEventListener("change",()=>{workspace.search=search.value.trim();refreshWorkspace();});
  box.append(search,wsButton(workspace.trashed?"返回列表":"回收站",()=>{workspace.trashed=!workspace.trashed;return refreshWorkspace();}),wsButton("刷新",refreshWorkspace));
}
function renderWorkspaceRecords(items) {
  const box=$("workspace-content");
  if(!items.length)box.append(wsText("p",workspace.trashed?"回收站是空的。":"这里还没有记录。直接在对话中告诉助手，或点击新建。","workspace-empty"));
  const timestamp=item=>(item.kind==="event"?item.data.start_at:item.data.due_at) ?? Infinity;
  const sorted=[...items].sort((a,b)=>timestamp(a)-timestamp(b));
  for(const item of sorted)box.append(workspaceRecordCard(item));
}
function workspaceRecordCard(item) {
  const card=wsText("article","","workspace-record"),data=item.data;
  card.append(wsText("h3",data.title || data.name));
  if(data.description)card.append(wsText("p",data.description));
  if(data.status)card.append(wsText("span",workspaceRecordStatus[data.status] || data.status,"tag"));
  if(item.kind==="skill")card.append(wsText("span",data.enabled?"对话中启用":"已停用","tag"));
  if(item.kind==="todo" && data.start_at)card.append(wsText("p","开始 "+workspaceTime(data.start_at),"meta"));
  if(data.due_at)card.append(wsText("p","截止 "+workspaceTime(data.due_at),"meta"));
  if(item.kind==="event" && data.start_at)card.append(wsText("p",workspaceTime(data.start_at)+" — "+workspaceTime(data.end_at)+" · "+data.timezone,"meta"));
  if(item.kind==="todo" && data.butler_context) {
    const note=wsText("details","","file-todo-context");
    note.append(wsText("summary","管家补充"),wsText("p",data.butler_context));
    card.append(note);
  }
  card.append(wsText("p","更新于 "+workspaceTime(item.updated_at),"meta"));
  const actions=wsText("div","","row");
  if(item.trashed_at)actions.append(wsButton("恢复",()=>workspaceMutation(()=>api("POST",`${workspaceBase}/items/${item.id}/restore?version=${item.version}`))));
  else {
    actions.append(wsButton("编辑",()=>editWorkspaceRecord(item.kind,item)));
    if(item.kind==="matter")actions.append(wsButton("查看事项",()=>showMatter(item)),wsButton("聊这件事",()=>talkAboutMatter(item)));
    if(item.kind==="todo")actions.append(wsButton(data.status==="done"?"重新打开":"完成",()=>patchWorkspaceItem(item,{status:data.status==="done"?"open":"done"})));
    if(item.kind==="todo" || item.kind==="matter")actions.append(wsButton("被引用",()=>openWorkspaceBacklinks(item)));
    if(item.kind==="todo" && data.source_file_id)actions.append(wsButton(data.source_anchor?"打开来源段落":"打开来源文件",()=>openWorkspaceTodoSource(item)));
    if(item.kind==="skill")actions.append(wsButton(data.enabled?"停用":"启用",()=>patchWorkspaceItem(item,{enabled:!data.enabled})));
    actions.append(wsButton("移入回收站",()=>trashWorkspaceItem(item)));
  }
  card.append(actions);return card;
}
async function workspaceMutation(work,success="已保存") {
  const generation=workspace.generation,epoch=conn.epoch;
  $("workspace-feedback").textContent="正在保存…";
  try {
    const result=await work();
    if(epoch!==conn.epoch)return;
    if(workspaceCurrent(generation,epoch))await refreshWorkspace();
    await refreshWorkspaceSummary();toast(success,"info");return result;
  } catch(error) {
    if(workspaceCurrent(generation,epoch))$("workspace-feedback").textContent=error.status===409?"记录已改变，请刷新后重试。" : error.message;
    throw error;
  }
}
function saveWorkspaceRecordUpdate(item,data) { return api("PATCH",`${workspaceBase}/items/${encodeURIComponent(item.id)}`,{json:{data,version:item.version}}); }
function patchWorkspaceItem(item,data) { return workspaceMutation(()=>saveWorkspaceRecordUpdate(item,data)); }
function trashWorkspaceItem(item) {
  const descendants=isWorkspaceFileNode(item)?"子文件也会一同移入，可在回收站恢复。":"";
  if(!confirm(`将“${item.data.title || item.data.name}”移入回收站？${descendants}`))return;
  return workspaceMutation(()=>api("DELETE",`${workspaceBase}/items/${item.id}?version=${item.version}`),"已移入回收站");
}
function workspaceTime(value) {
  if(!value && value!==0)return "";
  try {
    return new Date(value*1000).toLocaleString("zh-CN",{timeZone:workspace.settings?.timezone || browserTimezone()});
  } catch(error) {
    if(!(error instanceof RangeError))throw error;
    return new Date(value*1000).toLocaleString("zh-CN",{timeZone:"UTC"})+" UTC（所选时区暂不受浏览器支持）";
  }
}
// 从引用进入同一张待办卡片，继续使用原有编辑与完成操作。
function showWorkspaceTodo(item) {
  workspace.generation++;
  $("workspace-title").textContent=workspaceNames.todo;
  $("workspace-feedback").textContent="";
  $("workspace-toolbar").replaceChildren(wsButton("返回待办",refreshWorkspace));
  const card=workspaceRecordCard(item);
  card.tabIndex=-1;
  $("workspace-content").replaceChildren(card);
  card.focus();
}
async function showMatter(item) {
  const generation=++workspace.generation,epoch=conn.epoch;
  const {items}=await api("GET",workspaceBase+"/items");
  if(!workspaceCurrent(generation,epoch))return;
  $("workspace-toolbar").replaceChildren(wsButton("返回事项",refreshWorkspace),wsButton("聊这件事",()=>talkAboutMatter(item)));
  const box=$("workspace-content");box.replaceChildren(workspaceRecordCard(item));
  box.append(wsText("h3","关联资料与工作"));
  const linked=items.filter(x=>x.data.matter_id===item.id);
  if(!linked.length)box.append(wsText("p","尚无关联。上传文件或创建待办时可以选择此事项。","status"));
  for(const record of linked)box.append(record.kind==="file"?workspaceFileCard(record):workspaceRecordCard(record));
  try {
    const {items:matterPeople}=await api("GET",workspaceBase+"/items/"+encodeURIComponent(item.id)+"/people");
    if(!workspaceCurrent(generation,epoch))return;
    box.append(wsText("h3","关联人物（"+(matterPeople?.length||0)+"）"));
    if(!matterPeople?.length) {
      box.append(wsText("p","尚无关联人物。可在「功能 → 人物与关系」或对话中将人物关联到此事项。","status"));
    }
    for(const entry of matterPeople||[]) {
      const card=wsText("article","","workspace-record");
      const title=entry.person.name+(entry.person.organization?" · "+entry.person.organization:"");
      const relDesc=(entry.relation.relation_type||"关联")+(entry.relation.role?" · "+entry.relation.role:"");
      card.append(wsText("h4",title),wsText("p",relDesc,"meta"));
      if(typeof openPeople==="function") {
        card.append(wsButton("查看人物名片",()=>{closeWorkspace();openPeople(entry.person.id);}));
      }
      box.append(card);
    }
  } catch { /* 事项关联人物加载失败不影响事项正文 */ }
  const {items:messages}=await api("GET",workspaceBase+"/messages?latest=true&limit=100&matter_id="+encodeURIComponent(item.id));
  if(!workspaceCurrent(generation,epoch))return;
  box.append(wsText("h3","事项对话与进展"));
  if(!messages.length)box.append(wsText("p","点击“聊这件事”，在此事项下继续工作。","status"));
  for(const message of messages) {
    const entry=wsText("article","","workspace-record");entry.append(wsText("p",(message.role==="user"?"你":"助手")+" · "+workspaceTime(message.created_at),"meta"),wsText("p",message.text));box.append(entry);
  }
  if(messages.length===100)box.append(wsText("p","显示此事项最近100条对话。","status"));
}
async function appendCalendarReminders(generation,epoch) {
  const {items}=await api("GET","/v1/reminders?status=active");
  if(!workspaceCurrent(generation,epoch)||!items.length)return;
  const box=$("workspace-content");box.append(wsText("h3","等待提醒"));
  for(const item of items) {
    const card=wsText("article","","workspace-record");card.append(wsText("h3",item.title),wsText("p",workspaceTime(item.next_due_at || item.due_at),"meta"),wsButton("管理提醒",()=>{document.querySelector('[data-tab="sessions"]').click();closeWorkspace();return showReminderManager();}));box.append(card);
  }
}
async function appendWorkspaceApprovals(generation,epoch) {
  await appendWorkspaceProposals(generation,epoch);
  const {sessions}=await api("GET","/v1/sessions?status=active&mine=true&limit=100");
  if(sessions.length===100)$("workspace-content").append(wsText("p","当前显示最近 100 个业务对话中的确认任务；更早对话可在业务记录中查看。","status"));
  for(const session of sessions) {
    if(!workspaceCurrent(generation,epoch))return;
    const {pending}=await api("GET",`/v1/sessions/${session.session_id}/pending`);
    if(!workspaceCurrent(generation,epoch))return;
    for(const item of pending) {
      const card=wsText("article","","workspace-record");card.append(wsText("h3","等你确认 · "+businessName(session)),wsText("p",item.detail?.display_name || item.detail?.target || item.reason),wsButton("查看并处理",()=>{closeWorkspace();document.querySelector('[data-tab="sessions"]').click();return openSession(session);}));$("workspace-content").prepend(card);
    }
  }
}
for(const button of document.querySelectorAll("[data-workspace]"))button.addEventListener("click",()=>openWorkspace(button.dataset.workspace).catch(fail));
$("workspace-close").addEventListener("click",()=>closeWorkspace().catch(fail));
document.addEventListener("keydown",event=>{
  if(event.key==="Escape" && !event.defaultPrevented && workspace.kind && !document.querySelector("dialog[open]"))closeWorkspace().catch(fail);
});
