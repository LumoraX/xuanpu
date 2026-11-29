// 对话内卡片：确认卡、列表卡、按钮卡、答复卡、通知卡。
// 所有操作调用原模块的接口，带原幂等键与版本号；必须本人原生选择的动作只给按钮，由本人点击。
"use strict";

const LIST_KINDS = { reminder: "提醒", todo: "待办", event: "日程", matter: "事项", file: "文件" };
const MORE = {
  workspace: ["个人工作台", "/workspace/functions"],
};

function card(title, className) {
  const node = el("section", null, "card " + (className || ""));
  node.appendChild(el("h3", title));
  return node;
}

// 一条管家或分流回执里的全部卡片。
function renderRouteCards(route, options = {}) {
  const proposalId = route.proposal_id;
  if (Array.isArray(route.executed_actions) && route.executed_actions.length) {
    appendCard(executedActionsCard(route.executed_actions, options.requestId || route.request_id || "", options));
  }
  if (route.reminder_draft && proposalId) appendCard(confirmCard("reminder", route.reminder_draft, proposalId, options));
  if (route.workspace_draft && proposalId) appendCard(confirmCard("workspace", route.workspace_draft, proposalId, options));
  if (route.people_draft && proposalId) appendCard(peopleContactCard(route.people_draft, proposalId, options));
  if (route.open_reminders) appendCard(listCard("reminder"));
  if (route.open_workspace) appendCard(LIST_KINDS[route.open_workspace] ? listCard(route.open_workspace) : moreCard("workspace"));
  if (route.open_people) {
    if (typeof openContactsDrawer === "function") {
      openContactsDrawer().catch(report);
      const node = card("通讯录");
      node.appendChild(button("打开通讯录", () => openContactsDrawer().catch(report), "primary"));
      appendCard(node);
    } else {
      appendCard(moreCard("workspace"));
    }
  }
  if (route.work_task_id) appendCard(workTaskCard(route.work_task_id));
  // 其余五个模块的卡片见 module-cards.js 与 collab-cards.js
  if (route.proactive_draft || route.open_proactive) appendCard(proactiveCard(route.proactive_draft));
  if (route.task_definition_draft || route.open_task_definitions) appendCard(definitionCard(route.task_definition_draft));
  if (route.open_connections) appendCard(connectionsCard());
  if (route.shared_draft || route.open_shared) appendCard(sharedCard(route.shared_draft, proposalId));
  if (route.handoff_draft || route.open_collaboration) appendCard(collaborationCard(route.handoff_draft, proposalId));
}

function fmtOutcomeTime(ts) {
  if (!ts) return "";
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtOutcomeDate(ts) {
  if (!ts) return "";
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

// 一次性最终成果可视化总览：把本轮落库的会议记录、核心结论、实体、待办/日程、正式文档与归档状态一屏展示。
function buildOutcomeShowcase(actions) {
  const bundleAct = actions.find((a) => a && a.action === "capture_bundle" && a.details);
  const noteActs = actions.filter((a) => a && a.action === "save_note_file" && a.details);
  const clsActs = actions.filter((a) => a && a.action === "classify_file" && a.details);
  if (!bundleAct && !noteActs.length && !clsActs.length) return null;

  const wrap = el("div", null, "outcome-showcase");
  const details = bundleAct ? bundleAct.details : null;
  const rec = details && details.record ? details.record : null;

  // 合并文档与归类结果（按 item_id 聚合为一张份文档卡）
  const filesMap = new Map();
  for (const act of noteActs) {
    const d = act.details;
    filesMap.set(d.item_id, {
      item_id: d.item_id,
      name: d.name,
      preview: d.preview || "",
      size: d.size || 0,
      isGenerated: true,
      folder_name: null,
      category_name: null,
      tags: [],
      knowledge_indexed: false,
    });
  }
  for (const act of clsActs) {
    const d = act.details;
    const prev = filesMap.get(d.item_id) || {
      item_id: d.item_id,
      name: d.name,
      preview: "",
      size: 0,
      isGenerated: false,
    };
    filesMap.set(d.item_id, {
      ...prev,
      folder_name: d.folder_name || prev.folder_name,
      category_name: d.category_name || prev.category_name,
      tags: Array.isArray(d.tags) ? d.tags : (prev.tags || []),
      knowledge_indexed: Boolean(d.knowledge_indexed || prev.knowledge_indexed),
    });
  }
  const files = [...filesMap.values()];

  // 1. 头部总览条：标题 + 时间地点 + 成果统计 KPI 胶囊
  const hero = el("div", null, "outcome-hero");
  const kindMap = { meeting: "会议纪要", note: "随手记", card: "名片", call: "通话记录" };
  const titleRow = el("div", null, "outcome-title-row");
  titleRow.append(
    el("span", (rec && kindMap[rec.record_kind]) || "成果交付", "outcome-kind-badge"),
    el("strong", (rec && rec.title) || (files[0] && files[0].name) || "本轮整理成果", "outcome-title")
  );
  hero.appendChild(titleRow);
  const metaParts = [];
  if (rec && rec.occurred_at) metaParts.push("时间：" + fmtOutcomeTime(rec.occurred_at));
  if (rec && rec.location) metaParts.push("地点：" + rec.location);
  if (metaParts.length) hero.appendChild(el("div", metaParts.join(" · "), "outcome-meta"));

  const metrics = el("div", null, "outcome-kpis");
  if (details && details.orgs && details.orgs.length) metrics.appendChild(el("span", details.orgs.length + " 家公司", "outcome-kpi"));
  if (details && details.persons && details.persons.length) metrics.appendChild(el("span", details.persons.length + " 位人物", "outcome-kpi"));
  if (details && details.todos && details.todos.length) metrics.appendChild(el("span", details.todos.length + " 条待办", "outcome-kpi accent"));
  if (details && details.events && details.events.length) metrics.appendChild(el("span", details.events.length + " 条日程", "outcome-kpi accent"));
  if (files.length) metrics.appendChild(el("span", files.length + " 份归档文档", "outcome-kpi"));
  if (files.some((f) => f.knowledge_indexed)) metrics.appendChild(el("span", "知识库已同步", "outcome-kpi ok"));
  if (metrics.children.length) hero.appendChild(metrics);
  wrap.appendChild(hero);

  // 2. 摘要 + 核心结论 + 待确认
  if (rec && (rec.summary || (rec.decisions && rec.decisions.length) || (rec.open_questions && rec.open_questions.length))) {
    if (rec.summary) wrap.appendChild(el("p", rec.summary, "outcome-summary"));
    const cols = el("div", null, "outcome-cols");
    if (rec.decisions && rec.decisions.length) {
      const box = el("div", null, "outcome-panel decisions");
      box.appendChild(el("div", "核心结论（" + rec.decisions.length + "）", "outcome-panel-title"));
      const ul = el("ul", null, "outcome-bullets");
      for (const item of rec.decisions) ul.appendChild(el("li", item));
      box.appendChild(ul);
      cols.appendChild(box);
    }
    if (rec.open_questions && rec.open_questions.length) {
      const box = el("div", null, "outcome-panel questions");
      box.appendChild(el("div", "待确认项（" + rec.open_questions.length + "）", "outcome-panel-title"));
      const ul = el("ul", null, "outcome-bullets");
      for (const item of rec.open_questions) ul.appendChild(el("li", item));
      box.appendChild(ul);
      cols.appendChild(box);
    }
    if (cols.children.length) wrap.appendChild(cols);
  }

  // 3. 关联实体芯片栏（公司 / 人物 / 项目）
  if (details && ((details.matters && details.matters.length) || (details.orgs && details.orgs.length) || (details.persons && details.persons.length))) {
    const row = el("div", null, "outcome-entities");
    const openShelf = typeof openBookshelfDrawer === "function" ? openBookshelfDrawer : (typeof openContactsDrawer === "function" ? openContactsDrawer : null);
    for (const m of details.matters || []) {
      const chip = button("项目 · " + m.title, () => openShelf && openShelf({ tab: "matters" }).catch(report), "outcome-chip matter");
      row.appendChild(chip);
    }
    for (const o of details.orgs || []) {
      const chip = button("公司 · " + o.name, () => openShelf && openShelf({ tab: "orgs" }).catch(report), "outcome-chip org");
      row.appendChild(chip);
    }
    for (const p of details.persons || []) {
      const label = p.organization ? `${p.name}（${p.organization}）` : p.name;
      const chip = button("人脉 · " + label, () => openShelf && openShelf({ tab: "people" }).catch(report), "outcome-chip person");
      row.appendChild(chip);
    }
    wrap.appendChild(row);
  }

  // 4. 待办与日程行动清单
  if (details && ((details.todos && details.todos.length) || (details.events && details.events.length))) {
    const sec = el("div", null, "outcome-panel todos");
    const head = el("div", null, "outcome-panel-head");
    head.appendChild(el("span", "行动清单与日程", "outcome-panel-title"));
    if (typeof openBoardDrawer === "function") {
      head.appendChild(button("打开看板", () => openBoardDrawer({ tab: "todos" }).catch(report), "outcome-mini-btn"));
    }
    sec.appendChild(head);
    const ul = el("ul", null, "outcome-todo-list");
    for (const ev of details.events || []) {
      const li = el("li", null, "outcome-todo-item");
      li.append(el("span", "日程", "outcome-tag event"), el("span", ev.title, "outcome-todo-text"));
      if (ev.start_at) li.appendChild(el("span", fmtOutcomeTime(ev.start_at), "outcome-due"));
      ul.appendChild(li);
    }
    for (const td of details.todos || []) {
      const li = el("li", null, "outcome-todo-item");
      li.append(el("span", "待办", "outcome-tag todo"), el("span", td.title, "outcome-todo-text"));
      if (td.due_at) li.appendChild(el("span", "截止 " + fmtOutcomeDate(td.due_at), "outcome-due"));
      ul.appendChild(li);
    }
    sec.appendChild(ul);
    wrap.appendChild(sec);
  }

  // 5. 沉淀文档与归档成果（含直接 Markdown 预览 + 右侧分屏一键展开全文）
  if (files.length) {
    const sec = el("div", null, "outcome-panel files");
    sec.appendChild(el("div", "文档沉淀与业务归档（" + files.length + "）", "outcome-panel-title"));
    for (const f of files) {
      const cardRow = el("div", null, "outcome-file-card");
      const top = el("div", null, "outcome-file-head");
      const nameWrap = el("div", null, "outcome-file-meta");
      nameWrap.appendChild(el("strong", f.name, "outcome-file-name"));
      const badges = el("div", null, "outcome-file-badges");
      if (f.folder_name) badges.appendChild(el("span", f.folder_name, "outcome-folder-pill"));
      for (const tg of (f.tags || []).slice(0, 4)) badges.appendChild(el("span", "#" + tg, "outcome-tag-pill"));
      if (f.knowledge_indexed) badges.appendChild(el("span", "已入知识库", "outcome-kb-pill"));
      if (badges.children.length) nameWrap.appendChild(badges);
      top.appendChild(nameWrap);
      if (typeof openWorkspaceFilePreview === "function") {
        top.appendChild(button("在工作台看全文", () => openWorkspaceFilePreview(f.item_id, f.name, f.preview).catch(report), "primary outcome-mini-btn"));
      }
      cardRow.appendChild(top);
      if (f.preview) {
        const det = el("details", null, "outcome-doc-preview");
        det.open = f.isGenerated;
        det.appendChild(el("summary", f.isGenerated ? "正式会议纪要预览（点击收起/展开）" : "文档节选预览"));
        const body = el("div", null, "outcome-doc-body");
        if (typeof renderAssistantBubble === "function") renderAssistantBubble(body, f.preview);
        else body.textContent = f.preview;
        det.appendChild(body);
        cardRow.appendChild(det);
      }
      sec.appendChild(cardRow);
    }
    wrap.appendChild(sec);
  }

  return wrap;
}

// 私人助理自主办理回执卡：先给一次性最终成果可视化总览，再附逐项动作清单与一键撤回。
function executedActionsCard(actions, requestId, options = {}) {
  const reqId = String(requestId || "").replace(/:assistant$/, "");
  const node = card("助理已办好", "auto-actions-card");
  const showcase = buildOutcomeShowcase(actions);
  if (showcase) node.appendChild(showcase);
  const list = el("ul", null, "auto-actions-list");
  const controls = new Map();
  for (const item of actions) {
    const li = el("li", null, "auto-action-item");
    const info = el("div", null, "auto-action-info");
    info.append(el("span", item.title || "已办理", "auto-action-tag"));
    if (item.summary) info.append(el("span", item.summary, "auto-action-summary"));
    if (item.diff) {
      const det = el("details", null, "action-diff");
      det.appendChild(el("summary", "查看修改 Diff"));
      const pre = el("pre", null, "diff-lines");
      for (const line of String(item.diff).split("\n")) {
        const cls = line.startsWith("+") && !line.startsWith("+++")
          ? "diff-add"
          : line.startsWith("-") && !line.startsWith("---")
            ? "diff-del"
            : line.startsWith("@@") ? "diff-hunk" : "diff-ctx";
        pre.appendChild(el("span", line + "\n", cls));
      }
      det.appendChild(pre);
      info.appendChild(det);
    }
    li.appendChild(info);
    const status = el("span", "", "meta auto-action-state");
    if (item.action === "capture_bundle" && typeof openContactsDrawer === "function") {
      li.appendChild(button("查看通讯录", () => openContactsDrawer().catch(report), "auto-action-undo"));
    }
    if (item.undoable && reqId && item.action_id) {
      const btn = button("撤回", async () => {
        const epoch = entry.epoch;
        btn.disabled = true;
        status.textContent = "撤回中…";
        try {
          await entryApi(
            "POST",
            "/v1/assistant/actions/" + encodeURIComponent(reqId) + "/" + encodeURIComponent(item.action_id) + "/undo",
            {}
          );
          if (isStale(epoch)) return;
          btn.classList.add("hidden");
          status.textContent = "已撤回";
          refreshOverview().catch(report);
        } catch (error) {
          if (isStale(epoch)) return;
          btn.disabled = false;
          status.textContent = error.message || "撤回失败";
        }
      }, "auto-action-undo");
      controls.set(item.action_id, { btn, status });
      li.append(btn, status);
    } else {
      li.appendChild(status);
    }
    list.appendChild(li);
  }
  node.appendChild(list);
  if (actions.some(item => item.action === "create_reminder") && typeof createBrowserNotificationBanner === "function") {
    const banner = createBrowserNotificationBanner();
    if (banner) node.appendChild(banner);
  }
  if (options.restore && reqId && controls.size) {
    restoreUndoneActions(reqId, controls);
  }
  return node;
}

async function restoreUndoneActions(reqId, controls) {
  const epoch = entry.epoch;
  try {
    const body = await entryApi("GET", "/v1/assistant/actions/" + encodeURIComponent(reqId));
    if (isStale(epoch)) return;
    for (const aid of body.undone || []) {
      const ctrl = controls.get(aid);
      if (ctrl) {
        ctrl.btn.classList.add("hidden");
        ctrl.status.textContent = "已撤回";
      }
    }
  } catch (error) {
    if (!isStale(epoch) && error.status !== 404) report(error);
  }
}

// 需要本人原生选择或确认的动作：给一个明确按钮，由本人点击后在「更多」里完成。
function moreCard(key) {
  const [name, href] = MORE[key];
  const node = card(name);
  node.appendChild(el("p", "这一步需要你本人选择或确认，请在下面打开后操作。", "meta"));
  const link = el("a", "打开" + name);
  link.href = href;
  node.appendChild(link);
  return node;
}

function draftLines(kind, draft) {
  if (kind === "reminder") return [draft.title, when(draft.due_at) + " · " + (draft.timezone || "")];
  if (kind === "people") {
    const names = (draft.persons || []).map((item) => (item.action === "update" ? "更新 " : "新建 ") + (item.profile?.name || ""));
    const lines = [];
    if (names.length) lines.push("人物：" + names.join("、"));
    if ((draft.relations || []).length) lines.push("关系：" + draft.relations.length + " 条");
    if (draft.note?.content) lines.push("备注：" + draft.note.content.slice(0, 80));
    return lines.length ? lines : ["保存人物与关系记录"];
  }
  const data = draft.data || {};
  return [(LIST_KINDS[draft.kind] || draft.kind) + "：" + (data.title || data.name || "")];
}

// 个人知识图谱「原始记录拆解确认卡」位于 capture-card.js。

// 草稿确认卡：确认或取消都走 /v1/assistant/proposals，以草稿标识为幂等键；刷新后按持久状态恢复。
function confirmCard(kind, draft, proposalId, options = {}) {
  const node = card("请确认");
  for (const line of draftLines(kind, draft)) node.appendChild(el("p", line));
  const picks = kind === "people" ? (draft.persons || []).map(() => "") : [];
  if (kind === "people") {
    (draft.persons || []).forEach((item, idx) => {
      const cands = item.similar_candidates || [];
      if (item.action === "create" && cands.length) {
        const label = el("label", "发现疑似已有人物：", "meta");
        const sel = document.createElement("select");
        sel.append(new Option("作为新人物建档", ""));
        for (const c of cands) {
          sel.append(new Option("更新已有：" + c.name + (c.organization ? " · " + c.organization : ""), c.person_id));
        }
        sel.addEventListener("change", () => { picks[idx] = sel.value; });
        label.appendChild(sel);
        node.appendChild(label);
      }
    });
  }
  const row = el("div", null, "row"), status = el("p", "", "meta");
  const buildData = () => (kind === "reminder" ? withoutRequestId(draft) : kind === "people" ? cleanPeopleDraft(draft, picks) : (draft.data || {}));
  const path = "/v1/assistant/proposals/" + encodeURIComponent(proposalId);
  const settle = (text) => { row.replaceChildren(); status.textContent = text; };
  const act = (suffix, getBody, done) => async () => {
    const epoch = entry.epoch;
    if (kind === "reminder" && suffix === "/confirm" &&
        typeof browserNotificationState === "function" && browserNotificationState() === "default" &&
        typeof requestBrowserNotificationPermission === "function") {
      requestBrowserNotificationPermission().catch(() => {});
    }
    for (const item of row.children) item.disabled = true;
    try {
      const body = getBody ? getBody() : undefined;
      await entryApi("POST", path + suffix, body === undefined ? {} : { json: body });
      if (!isStale(epoch)) { settle(done); refreshOverview().catch(report); }
    } catch (error) {
      if (isStale(epoch)) return;
      for (const item of row.children) item.disabled = false;
      status.textContent = error.message;
    }
  };
  row.append(button("确认", act("/confirm", () => ({ data: buildData() }), "已保存"), "primary"),
    button("取消", act("/cancel", null, "已取消")));
  node.append(row, status);
  if (options.restore) restoreProposal(path, row, settle);
  entry.cards.set("proposal:" + proposalId, node);
  return node;
}

function withoutRequestId(draft) {
  const copy = { ...draft };
  delete copy.request_id;
  return copy;
}

async function restoreProposal(path, row, settle) {
  const epoch = entry.epoch;
  try {
    const saved = await entryApi("GET", path);
    if (isStale(epoch)) return;
    if (saved.state === "confirmed") settle("已保存");
    else if (saved.state === "cancelled") settle("已取消");
  } catch (error) {
    if (!isStale(epoch)) { row.replaceChildren(); report(error); }
  }
}

const LIST_SOURCES = {
  reminder: () => "/v1/reminders",
  todo: () => "/v1/workspace/items?kind=todo",
  event: () => "/v1/workspace/items?kind=event",
  matter: () => "/v1/workspace/items?kind=matter",
  file: () => "/v1/workspace/items?kind=file",
};

// 列表卡：读原模块接口；可做的操作带原版本号。
function listCard(kind) {
  const node = card("你的" + LIST_KINDS[kind]);
  const list = el("ul"), status = el("p", "读取中…", "meta");
  node.append(list, status);
  const load = async () => {
    const epoch = entry.epoch;
    try {
      const body = await entryApi("GET", LIST_SOURCES[kind]());
      if (isStale(epoch)) return;
      let items = body.items || [];
      if (kind === "reminder") {
        items = items
          .filter(item => item && item.status !== "cancelled")
          .sort((a, b) => (a.status === "active" ? 0 : 1) - (b.status === "active" ? 0 : 1));
      }
      items = items.slice(0, 20);
      list.replaceChildren(...items.map(item => listRow(kind, item, load)));
      status.textContent = items.length ? "" : "暂无记录";
    } catch (error) {
      if (!isStale(epoch)) status.textContent = "读取失败：" + error.message;
    }
  };
  load();
  return node;
}

function listRow(kind, item, reload) {
  const row = el("li");
  if (kind === "reminder") {
    const isActive = !item.status || item.status === "active";
    const stateLabel = isActive ? "等待提醒" : "已提醒";
    row.append(el("span", item.title + " · " + when(item.due_at) + " · " + stateLabel + " "));
    if (isActive) {
      row.append(button("取消提醒", mutate("DELETE", "/v1/reminders/" + encodeURIComponent(item.reminder_id) +
        "?version=" + item.version, undefined, reload)));
    }
    return row;
  }
  const data = item.data || {};
  row.appendChild(el("span", (data.title || data.name || "") + " "));
  if (kind === "todo" && data.status === "open") {
    row.appendChild(button("标记完成", mutate("PATCH", "/v1/workspace/items/" + encodeURIComponent(item.id),
      { data: { ...data, status: "done" }, version: item.version }, reload)));
  }
  if (kind === "event") row.appendChild(el("span", when(data.start_at), "meta"));
  if (kind === "file") {
    const link = el("a", "下载");
    link.href = "/v1/workspace/files/" + encodeURIComponent(item.id) + "/content";
    row.appendChild(link);
  }
  return row;
}

function mutate(method, path, json, reload) {
  return async (event) => {
    const epoch = entry.epoch, target = event && event.target;
    if (target) target.disabled = true;
    try {
      await entryApi(method, path, json === undefined ? {} : { json });
      if (!isStale(epoch)) { await reload(); refreshOverview().catch(report); }
    } catch (error) {
      if (isStale(epoch)) return;
      if (target) target.disabled = false;
      report(error);
    }
  };
}

// 交办工作：显示受理后的状态；成果与行动项在「更多」里处理。
function workTaskCard(taskId) {
  const node = card("交办工作"), status = el("p", "读取中…", "meta");
  const link = el("a", "在「更多」里查看成果");
  link.href = "/workspace/functions";
  node.append(status, link);
  const epoch = entry.epoch;
  entryApi("GET", "/v1/work-tasks/" + encodeURIComponent(taskId)).then(task => {
    if (!isStale(epoch)) status.textContent = "状态：" + task.status;
  }).catch(error => { if (!isStale(epoch)) status.textContent = "读取失败：" + error.message; });
  return node;
}

// 渲染审批项的具体操作名与脱敏参数，供对话审批卡与小院顶部待确认横幅共用。
function renderApprovalDetailsBlock(details) {
  if (!Array.isArray(details) || !details.length) return null;
  const wrap = el("div", null, "approval-detail-list");
  for (const d of details) {
    const box = el("div", null, "approval-detail-item");
    const head = el("div", null, "approval-detail-head");
    head.append(
      el("span", d.reason_label || (d.kind === "system_retry" ? "服务异常重试" : "操作确认"), "approval-reason-badge" + (d.kind === "system_retry" ? " retry" : "")),
      el("strong", d.display_name || d.target || "待确认操作", "approval-detail-title")
    );
    if (d.target && d.target !== d.display_name) head.append(el("span", d.target, "meta"));
    box.append(head);
    if (d.summary) box.append(el("div", d.summary, "approval-detail-summary"));
    if (d.arguments !== null && d.arguments !== undefined && d.arguments !== "") {
      const det = el("details", null, "approval-args-box");
      det.append(el("summary", "查看完整参数"));
      const txt = typeof d.arguments === "string" ? d.arguments : JSON.stringify(d.arguments, null, 2);
      det.append(el("pre", txt, "span-code"));
      box.append(det);
    }
    wrap.append(box);
  }
  return wrap;
}

// 为审批/提问/裁决项构建可直接查看详情与就地处理的控件（对话卡与小院横幅共用）。
function renderPendingActionControls(item, container, options = {}) {
  const details = Array.isArray(item.approval_details) ? item.approval_details : [];
  const detailsNode = renderApprovalDetailsBlock(details);
  if (detailsNode) container.appendChild(detailsNode);
  const status = el("p", "", "meta");
  if (item.kind === "approval") {
    const isRetry = details.length > 0 && details.every(d => d.kind === "system_retry");
    const row = el("div", null, "approval-actions");
    const reqIds = { approve: requestId(), reject: requestId() };
    const decide = async (decision) => {
      const epoch = entry.epoch;
      approveBtn.disabled = true;
      rejectBtn.disabled = true;
      if (container && container.dataset) container.dataset.busy = "1";
      status.textContent = decision === "approve" ? "正在提交确认…" : "正在提交拒绝…";
      try {
        await entryApi("POST", "/v1/assistant/pending/" + encodeURIComponent(item.pending_id) + "/decide",
          { json: { request_id: reqIds[decision], decision } });
        if (isStale(epoch)) return;
        row.remove();
        status.textContent = decision === "approve"
          ? (isRetry ? "已触发重试，匠人继续执行中…" : "已同意执行，匠人继续处理中…")
          : (isRetry ? "已中止本次异常任务" : "已拒绝这项操作");
        if (typeof refreshOverview === "function") refreshOverview().catch(report);
        if (typeof options.onResolved === "function") options.onResolved(decision);
      } catch (error) {
        if (isStale(epoch)) return;
        if (container && container.dataset) delete container.dataset.busy;
        approveBtn.disabled = false;
        rejectBtn.disabled = false;
        status.textContent = (error && error.message) || "处理失败";
      }
    };
    const approveBtn = button(isRetry ? "立即重试" : "同意执行", () => decide("approve"), "primary");
    const rejectBtn = button(isRetry ? "中止任务" : "拒绝", () => decide("reject"));
    row.append(approveBtn, rejectBtn);
    container.append(row, status);
    return;
  }
  const input = el("textarea");
  input.rows = options.compact ? 1 : 2;
  input.placeholder = "输入你的答复，原话转给匠人…";
  const id = requestId();
  const send = button("答复", async () => {
    const epoch = entry.epoch;
    send.disabled = true;
    if (container && container.dataset) container.dataset.busy = "1";
    try {
      await entryApi("POST", "/v1/assistant/pending/" + encodeURIComponent(item.pending_id) + "/answer",
        { json: { request_id: id, text: input.value } });
      if (!isStale(epoch)) {
        status.textContent = "已转达";
        send.remove();
        input.remove();
        if (typeof refreshOverview === "function") refreshOverview().catch(report);
        if (typeof options.onResolved === "function") options.onResolved("answered");
      }
    } catch (error) {
      if (!isStale(epoch)) {
        if (container && container.dataset) delete container.dataset.busy;
        send.disabled = false;
        status.textContent = error.message;
      }
    }
  }, "primary");
  const row = el("div", null, "approval-actions");
  row.append(send);
  container.append(input, row, status);
}

// 匠人提问/审批卡：直接展示确认内容与参数详情，支持就地同意/拒绝或原话答复。
function answerCard(item) {
  const title = item.kind === "approval" ? "等你确认" : item.kind === "ruling" ? "等你裁决" : "匠人在问你";
  const node = card(title);
  node.appendChild(el("p", item.question));
  renderPendingActionControls(item, node);
  return node;
}

// 通知卡：最近的通知，可逐条标为已读（原通知接口）。
function notificationCard() {
  const node = card("通知"), list = el("ul"), status = el("p", "读取中…", "meta");
  if (typeof createBrowserNotificationBanner === "function") {
    const banner = createBrowserNotificationBanner();
    if (banner) node.appendChild(banner);
  }
  node.append(list, status);
  const load = async () => {
    const epoch = entry.epoch;
    try {
      const body = await entryApi("GET", "/v1/notifications?latest=true&limit=20");
      if (isStale(epoch)) return;
      const items = (body.items || []).slice().reverse();
      list.replaceChildren(...items.map(item => {
        const row = el("li");
        const timeText = item.due_at != null ? "原定 " + when(item.due_at) : when(item.created_at);
        row.appendChild(el("span", item.title + (timeText ? " · " + timeText : "") + " "));
        if (item.body) row.appendChild(el("span", item.body + " ", "meta"));
        if (!item.read_at) {
          row.appendChild(button("标为已读", mutate("POST",
            "/v1/notifications/" + item.notification_id + "/read", undefined, async () => {
              if (typeof dismissEntryNotificationAlert === "function") dismissEntryNotificationAlert(item.notification_id);
              await load();
              if (typeof refreshEntryNotifications === "function") refreshEntryNotifications(epoch, { alertNew: false }).catch(() => {});
            })));
        } else {
          row.appendChild(el("span", "已读", "meta"));
        }
        return row;
      }));
      status.textContent = items.length ? "" : "暂无通知";
    } catch (error) {
      if (!isStale(epoch)) status.textContent = "读取失败：" + error.message;
    }
  };
  load();
  return node;
}
