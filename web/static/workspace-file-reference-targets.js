// 正文引用查找和打开个人空间的现有对象。
"use strict";

const workspaceReferenceKinds={
  file:"文件",person:"人物",matter:"事项",organization:"公司 / 组织",todo:"待办",
};

function workspaceReferenceSummary(kind,record) {
  if(kind==="file") {
    const parent=record.data.parent_id;
    const path=workspaceFilePath(workspace.files,parent).map(item=>item.data.name).join(" / ");
    return {kind,id:record.id,label:record.data.name,detail:parent ? path : record.data.butler_delivery_id ? "管家产物" : "全部文件"};
  }
  if(kind==="matter" || kind==="todo") {
    const status=workspaceRecordStatus[record.data.status];
    const due=record.data.due_at ? "截止 "+workspaceTime(record.data.due_at) : "";
    const detail=[status,due,record.data.description?.trim().slice(0,60)].filter(Boolean).join(" · ");
    return {kind,id:record.id,label:record.data.title,detail};
  }
  const profile=record.profile;
  const fields=kind==="person" ? [profile.organization,profile.title] : [profile.industry,profile.city];
  return {kind,id:record.id,label:record.name,detail:fields.filter(Boolean).join(" · ")};
}

async function findWorkspaceReferenceTargets(query,signal,kinds) {
  const term=query.trim();
  const epoch=conn.epoch;
  const peopleParams=new URLSearchParams({limit:"20",...(term ? {q:term} : {})});
  const search=term ? "&"+new URLSearchParams({search:term}) : "";
  const sources=[
    ["file",workspaceBase+"/items?kind=file"+search],
    ["person","/v1/people?"+peopleParams],
    ["matter",workspaceBase+"/items?kind=matter"+search],
    ["organization","/v1/people/orgs?"+peopleParams],
    ["todo",workspaceBase+"/items?kind=todo"+search],
  ].filter(([kind])=>!kinds || kinds.includes(kind));
  const results=await Promise.allSettled(sources.map(async ([kind,path])=>{
    const {items}=await api("GET",path,{signal});
    return items.filter(record=>!record.trashed_at && !record.merged_into_id &&
      (kind!=="file" || (record.kind==="file" && record.id!==workspace.fileEditor?.item?.id)))
      .map(record=>workspaceReferenceSummary(kind,record));
  }));
  signal?.throwIfAborted();
  if(epoch!==conn.epoch)throw new DOMException("身份已切换","AbortError");
  if(results.every(result=>result.status==="rejected"))throw results[0].reason;

  const unavailableKinds=[];
  const normalized=term.toLowerCase();
  const targets=results.flatMap((result,index)=>{
    if(result.status==="rejected") {
      unavailableKinds.push(sources[index][0]);
      return [];
    }
    const matches=result.value;
    // 优先展示匹配的名称，同名同摘要用记录标识区分。
    matches.sort((left,right)=>Number(right.label.toLowerCase()===normalized)-Number(left.label.toLowerCase()===normalized));
    return matches.slice(0,6).map(target=>{
      const duplicate=matches.some(other=>other.id!==target.id && other.label===target.label && other.detail===target.detail);
      return duplicate ? {...target, detail:[target.detail,target.id.slice(-8)].filter(Boolean).join(" · ")} : target;
    });
  });
  if(unavailableKinds.length)targets.unavailableKinds=unavailableKinds;
  return targets;
}

async function readWorkspaceReferenceTarget(kind,id) {
  const key=encodeURIComponent(id);
  const workspaceRecord=["file","matter","todo"].includes(kind);
  const paths={
    person:"/v1/people/"+key,organization:"/v1/people/orgs/"+key,
  };
  const path=workspaceRecord ? workspaceBase+"/items/"+key : paths[kind];
  const result=path ? await api("GET",path) : null;
  const record=workspaceRecord ? result : (kind==="person" ? result?.person : result?.org);
  // 详情接口可能返回已合并档案的去向，引用仍绑定原有标识。
  if(!record || record.id!==id || record.trashed_at || record.merged_into_id || (workspaceRecord && record.kind!==kind)) {
    throw Object.assign(new Error("引用对象当前不可用"),{status:404});
  }
  return record;
}

async function resolveWorkspaceReferenceTarget(kind,id) {
  return workspaceReferenceSummary(kind,await readWorkspaceReferenceTarget(kind,id));
}

async function openWorkspaceReferenceTarget(target) {
  const generation=workspace.generation,epoch=conn.epoch;
  const item=await readWorkspaceReferenceTarget(target.kind,target.id);
  if(!workspaceCurrent(generation,epoch))return;

  if(target.kind==="file") {
    if(item.data.butler_delivery_id)return openWorkspaceButlerOutput(item);
    workspace.files.set(item.id,item);
    return openWorkspaceTreeFile(item.id);
  }
  if(target.kind==="matter" || target.kind==="todo") {
    if(!await finishWorkspaceFileEdit() || !workspaceCurrent(generation,epoch))return;
    selectWorkspaceView(target.kind);
    return target.kind==="matter" ? showMatter(item) : showWorkspaceTodo(item);
  }

  await closeWorkspace();
  if(!workspaceCurrent(generation+1,epoch) || workspace.kind!==null)return;
  const isPerson=target.kind==="person";
  peopleState.view=isPerson ? "people" : "orgs";
  for(const button of $("people-panel").querySelectorAll("[data-kg-view]")) {
    button.classList.toggle("ghost",button.dataset.kgView!==peopleState.view);
  }
  const peopleGeneration=peopleState.generation+1;
  await openPeople(isPerson ? item.id : null);
  if(!isPerson && peopleLive(epoch,peopleGeneration))return loadOrgGraphDetail(item.id,epoch,peopleGeneration);
}
