// xuanpu 控制台：直接调用平台的 HTTP 接口。没有构建步骤，没有依赖。
"use strict";

const $ = (id) => document.getElementById(id);

// ---------- 连接 ----------

const CONSOLE_TABS = new Set(["sessions", "functions", "marketplace", "packages", "secrets", "capabilities", "audit", "usage", "users"]);
function isAdminPath(pathname = location.pathname) {
  return pathname === "/admin" || pathname.startsWith("/admin/");
}
function isWorkspacePath(pathname = location.pathname) {
  return pathname === "/workspace" || pathname.startsWith("/workspace/");
}
function routeBasePath(pathname = location.pathname) {
  return isAdminPath(pathname) ? "/admin" : "/workspace";
}
function tabFromLocation() {
  const path = location.pathname || "";
  for (const base of ["/workspace", "/admin"]) {
    if (path.startsWith(base + "/")) {
      const seg = path.slice(base.length + 1).split("/")[0];
      if (CONSOLE_TABS.has(seg)) return seg;
    }
  }
  const hash = (location.hash || "").replace(/^#/, "");
  if (CONSOLE_TABS.has(hash)) return hash;
  return "sessions";
}
const adminMode = isAdminPath() || new URLSearchParams(location.search).get("admin") === "1";
const conn = {
  baseUrl: adminMode ? localStorage.getItem("xuanpu.baseUrl") || "" : "",
  apiKey: adminMode ? sessionStorage.getItem("xuanpu.apiKey") || "" : "",
  epoch: 0, controller: new AbortController(), me: null, ready: false, features: {},
};

function url(path) {
  return (conn.baseUrl || "").replace(/\/+$/, "") + path;
}

function preferredLanguages() {
  const docLang = globalThis.document && document.documentElement && document.documentElement.lang;
  const nav = globalThis.navigator || {};
  const languages = [docLang, ...(nav.languages && nav.languages.length ? nav.languages : [nav.language])];
  return [...new Set(languages.filter(Boolean))].join(",") || "zh-CN";
}

function headers(extra) {
  return { "Accept-Language": preferredLanguages(),
    ...(conn.apiKey ? { Authorization: "Bearer " + conn.apiKey } : { "X-Requested-By": "xuanpu" }), ...(extra || {}) };
}

async function api(method, path, options = {}) {
  const epoch = conn.epoch;
  const init = { ...requestOptions(), method, headers: headers(options.headers) };
  if(options.signal)init.signal=options.signal;
  if (options.json !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.json);
  } else if (options.body !== undefined) {
    init.body = options.body;
  }
  const response = await fetch(url(path), init);
  const text = await response.text();
  if (epoch !== conn.epoch) throw new DOMException("身份已切换", "AbortError");
  let body = {};
  try { body = text ? JSON.parse(text) : {}; } catch { body = { raw: text }; }
  if (!response.ok) {
    const error = body.error || { code: "http_" + response.status, message: text.slice(0, 200) };
    if (response.status === 401 && conn.me) resetIdentity();
    throw Object.assign(new Error(error.message), { code: error.code, details: error, status: response.status });
  }
  return body;
}

function toast(message, kind) {
  const box = $("toast");
  box.textContent = message;
  box.className = "toast " + (kind || "");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => box.classList.add("hidden"), 5000);
}

function fail(error) {
  if (error.name === "AbortError") return;
  console.error(error);
  toast(error.message || String(error));
}

function when(seconds) {
  return seconds ? new Date(seconds * 1000).toLocaleString() : "";
}

// ---------- 第一版安全基线关掉的入口 ----------

// L14 默认关掉的管理员页签（能力市场）：服务端没有开关字段可读，只能探测一次接口。
// 2xx 才出现页签；404（没挂载）、403（无权）不出现；其他失败这次也不出现并记日志。结果随身份清空。
const CONSOLE_FEATURE_PROBES = { marketplace: "/v1/marketplace/items?kind=artisan" };

async function probeConsoleFeatures() {
  if (conn.me?.role !== "tenant_admin") return;
  for (const [name, path] of Object.entries(CONSOLE_FEATURE_PROBES)) {
    try {
      await api("GET", path);
      conn.features[name] = true;
    } catch (error) {
      if (error.name === "AbortError") throw error;
      conn.features[name] = false;
      if (error.status !== 404 && error.status !== 403) console.error("探测入口 " + name + " 失败", error);
    }
  }
}

// 页签带 data-feature 时，还要那项能力探测为开着才出现
function featureOpen(node) {
  const name = node.dataset && node.dataset.feature;
  return !name || conn.features[name] === true;
}

// ---------- 标签页 ----------

function activateTab(tab, { syncUrl = true, button: clicked = null } = {}) {
  const tabsEl = $("tabs");
  const button = clicked || (tabsEl && tabsEl.querySelector ? tabsEl.querySelector(`button[data-tab="${tab}"]`) : null);
  if (!button || button.classList.contains("hidden")) return false;
  // 切页保留输入，但旧识别结果不得抢占新打开的功能表单。
  if (chat.routing) chat.generation++;
  if (typeof dismissReminderContext === "function") dismissReminderContext();
  if (typeof dismissProactiveContext === "function") dismissProactiveContext();
  for (const item of tabsEl.querySelectorAll("button")) item.classList.toggle("active", item === button);
  for (const section of document.querySelectorAll(".tab")) {
    section.classList.toggle("active", section.id === "tab-" + tab);
  }
  if (syncUrl && typeof history !== "undefined" && history && typeof history.pushState === "function") {
    const base = routeBasePath();
    const targetPath = tab === "sessions" ? base : base + "/" + tab;
    const nextUrl = targetPath + (location.search || "");
    if (location.pathname !== targetPath) {
      try { history.pushState(null, "", nextUrl); } catch {}
    }
  }
  if (tab === "users") loadUsers(true).catch(fail);
  if (tab === "marketplace" && typeof loadMarketplace === "function") loadMarketplace().catch(fail);
  if (tab === "secrets" && typeof loadSecrets === "function") loadSecrets().catch(fail);
  if (tab === "capabilities") openCapabilities(true).catch(fail);
  if (tab === "usage" && !$("usage-since").value) {
    const today = new Date().toISOString().slice(0, 10);
    $("usage-until").value = today;
    $("usage-since").value = new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10);
    loadUsage().catch(fail);
  }
  return true;
}

$("tabs").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-tab]");
  if (!button || button.classList.contains("hidden")) return;
  if (button.classList.contains("active")) return;
  activateTab(button.dataset.tab, { syncUrl: true, button });
});

if (typeof window !== "undefined" && window && typeof window.addEventListener === "function") {
  window.addEventListener("popstate", () => {
    if (conn.ready) activateTab(tabFromLocation(), { syncUrl: false });
  });
}

// ---------- 会话 ----------

// streaming：正在流式输出的那一轮 { sessionId, submissionId }（停止按钮停的是它）；
// submissionId 在收到 turn 帧之前为 null；没有在输出时 streaming 为 null
const chat = { sessionId: null, status: null, streaming: null, generation: 0, creating: false, routing: false, routeContext: [] };
// 匠人给员工看的名字由业务包声明（metadata.displayName），服务端在会话与业务包视图里给出
function businessName(item) { return item.display_name || item.package || item.name || ""; }
function sessionMemoryKey() {
  const me = conn.me;
  return me ? `xuanpu.lastSession.${me.tenant_id}.${me.user_id || me.key_id}` : null;
}

async function loadSessions() {
  const status = $("show-closed").checked ? "" : "&status=active";
  const body = await api("GET", "/v1/sessions?limit=100" + status + (conn.me?.user_id && !adminMode ? "&mine=true" : ""));
  const list = $("session-list");
  list.innerHTML = "";
  for (const session of body.sessions) {
    const item = document.createElement("li");
    item.dataset.id = session.session_id;
    item.classList.toggle("active", session.session_id === chat.sessionId);
    item.innerHTML =
      `<div>${escape(businessName(session))} <span class="tag ${session.status === "active" ? "ok" : ""}">${session.status === "active" ? "进行中" : "已结束"}</span></div>` +
      `<div class="meta">${when(session.updated_at)}</div>`;
    item.addEventListener("click", () => openSession(session).catch(fail));
    list.appendChild(item);
  }
  return body.sessions;
}

$("refresh-sessions").addEventListener("click", () => loadSessions().catch(fail));
$("show-closed").addEventListener("change", () => loadSessions().catch(fail));

// 新对话不创建业务会话；第一句话由服务端识别能力后创建。
function startConversation() {
  if (chat.streaming || chat.routing) { toast("请等当前请求完成，或先停止回复。", "info"); return; }
  if (!conn.me) return;
  dismissReminderContext();
  if(typeof dismissProactiveContext==="function")dismissProactiveContext();
  if(typeof clearWorkspaceConversationContext === "function") clearWorkspaceConversationContext();
  chat.generation += 1;
  chat.sessionId = null;
  chat.status = null;
  chat.routeContext = [];
  const memoryKey = sessionMemoryKey();
  if (memoryKey) sessionStorage.removeItem(memoryKey);
  for (const id of ["transcript", "pending"]) $(id).innerHTML = "";
  $("pending").classList.add("hidden");
  $("welcome").classList.remove("hidden");
  $("suggestions").classList.remove("hidden");
  $("chat-head").textContent = "直接告诉我，你想办什么？";
  $("message").disabled = false;
  $("send-btn").disabled = false;
  $("message").value = "";
  for (const item of $("session-list").children) item.classList.remove("active");
  if (typeof loadMainConversation === "function") loadMainConversation().catch(fail);
}
$("new-session").addEventListener("submit", event => {
  event.preventDefault();
  if (typeof isWorkspaceDocumentView === "function" && isWorkspaceDocumentView()) {
    closeWorkspace().then(() => { if (!workspace.kind) startConversation(); }).catch(fail);
    return;
  }
  startConversation();
});

function escape(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function append(kind, text) {
  const node = document.createElement("div");
  node.className = "msg " + kind;
  node.textContent = text;
  $("transcript").appendChild(node);
  $("transcript").scrollTop = $("transcript").scrollHeight;
  return node;
}

async function openSession(session, {fromRoute = false} = {}) {
  if (chat.streaming || (chat.routing && !fromRoute)) { toast("请等当前请求完成，或先停止回复。", "info"); return; }
  dismissReminderContext();
  if(typeof dismissProactiveContext==="function")dismissProactiveContext();
  if(typeof clearWorkspaceConversationContext === "function") clearWorkspaceConversationContext();
  if (!fromRoute) chat.routeContext = [];
  const generation = ++chat.generation;
  $("pending").innerHTML = "";
  $("pending").classList.add("hidden");
  const memoryKey = sessionMemoryKey();
  if (memoryKey) sessionStorage.setItem(memoryKey, session.session_id);
  $("welcome").classList.add("hidden");
  $("suggestions").classList.toggle("hidden", session.status !== "active");
  chat.sessionId = session.session_id;
  chat.status = session.status;
  for (const item of $("session-list").children) item.classList.toggle("active", item.dataset.id === session.session_id);
  $("chat-head").innerHTML =
    `<span>${escape(businessName(session))} · ${session.status === "active" ? "进行中" : "已结束，可以开始新对话"}</span>` +
    `<span><button type="button" id="close-session" class="danger" ${session.status !== "active" ? "disabled" : ""}>关闭会话</button></span>`;
  $("close-session").addEventListener("click", closeSession);
  $("transcript").innerHTML = "";
  const active = session.status === "active";
  $("message").disabled = !active || chat.routing;
  $("send-btn").disabled = !active || chat.routing;
  await loadHistory(session.session_id, generation);
  if (generation !== chat.generation) return;
  await loadPending();
  return generation === chat.generation ? generation : undefined;
}

async function loadHistory(sessionId, generation = chat.generation) {
  // 从经过会话归属检查的历史接口恢复对话，普通成员只可读自己的会话；
  // 工具调用与挂起作为事件行
  const historyPath = `/v1/sessions/${encodeURIComponent(sessionId)}/history?limit=200`;
  let after = 0;
  const records = [];
  for (;;) {
    const page = await api("GET", `${historyPath}&after_id=${after}`);
    if (generation !== chat.generation || sessionId !== chat.sessionId) return;
    records.push(...page.records);
    if (page.next_after_id == null) break;
    after = page.next_after_id;
  }
  const stopped = new Set();
  for (const record of records) {
    if (record.kind === "session_created") append("event", "会话创建 · " + when(record.at));
    else if (record.kind === "turn_started") append("event", "— 一轮对话 " + when(record.at) + " —");
    else if (record.kind === "message_sent" && record.data.text) append("user", record.data.text);
    else if (record.kind === "tool_call_completed") append("event", `工具 ${record.data.name}${record.data.is_error ? " ✗" : " ✓"} ${record.data.duration_ms ?? ""}ms`);
    else if (isStopped(record)) stopped.add(record.data.submission_id);
    else if (record.kind === "turn_text") {
      if (record.data.text) append("assistant", record.data.text);
      // 被停下的一轮：收尾记录在回复全文之前，「已停止」补在全文之后
      if (stopped.has(record.data.submission_id)) append("event", "已停止");
    }
    else if (record.kind === "turn_suspended") append("event", "等待审批");
    else if (isStoppedInQueue(record)) append("event", "已停止（还在排队，没有开始）");
    else if (record.kind === "turn_failed") append("error", "本轮失败：" + (record.data.error || ""));
    else if (record.kind === "suspension_resolved_by") append("event", "审批结果已送回");
    else if (record.kind === "suspension_resolve_rejected") append("error", "审批结果未被受理：" + (record.data.reason || ""));
  }
}

// 正在跑时被停下：根 turn 以 turn_completed 收尾，end_reason 为 cancelled
function isStopped(event) {
  return event.kind === "turn_completed" && event.data.is_root && event.data.end_reason === "cancelled";
}

// 还在排队时被停下：以 turn_failed 收尾，kind 为 cancelled
function isStoppedInQueue(event) {
  return event.kind === "turn_failed" && event.data.is_root && event.data.kind === "cancelled";
}

async function loadPending() {
  const box = $("pending");
  if (!chat.sessionId) { box.classList.add("hidden"); return; }
  const generation = chat.generation;
  const sessionId = chat.sessionId;
  const body = await api("GET", `/v1/sessions/${sessionId}/pending`);
  if (generation !== chat.generation || sessionId !== chat.sessionId) return;
  box.innerHTML = "";
  if (!body.pending.length) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  for (const item of body.pending) {
    const card = document.createElement("div");
    card.className = "card";
    const detail = item.detail || {};
    const summary = detail.target ? (detail.display_name || detail.target) : item.reason;
    card.innerHTML =
      `<div><strong>${escape(item.reason === "permission" ? "审批" : item.reason)}</strong> ${escape(summary)}<br>` +
      `<code>${escape(JSON.stringify(detail.args ?? detail, null, 1))}</code></div>` +
      `<div><button type="button" data-grant="true">批准</button> <button type="button" data-grant="false" class="ghost">拒绝</button></div>`;
    for (const button of card.querySelectorAll("button")) {
      button.addEventListener("click", () => resolve(item.request_id, button.dataset.grant === "true", sessionId, generation));
    }
    box.appendChild(card);
  }
}

async function resolve(requestId, granted, sessionId, generation) {
  if (sessionId !== chat.sessionId || generation !== chat.generation || chat.streaming || chat.routing) return;
  const resolutions = {};
  resolutions[requestId] = { granted, reason: granted ? "控制台批准" : "控制台拒绝" };
  append("event", (granted ? "批准" : "拒绝") + " " + requestId);
  await streamTurn(`/v1/sessions/${sessionId}/resume`, { resolutions });
}

// 保留澄清问题，避免“第二种”等回答送入业务时丢失指代。
function businessMessage(text, context) {
  if (!context.length) return text;
  return "前面的需求澄清：\n" + [...context, {role:"user", text}]
    .map(item => `${item.role === "user" ? "用户" : "助手"}：${item.text}`).join("\n");
}

// 先识别当前需求，再沿用既有的权限、审批及业务运行时。
$("send").addEventListener("submit", async event => {
  event.preventDefault();
  const text = $("message").value.trim();
  if (!text || !conn.me || chat.streaming || chat.routing) return;
  const epoch = conn.epoch;
  let generation = chat.generation;
  const extras = typeof workspaceRouteExtras === "function" ? workspaceRouteExtras(text) : {};
  chat.routing = true;
  $("send-btn").disabled = true;
  $("send-btn").textContent = "正在理解…";
  $("message").disabled = true;
  $("new-session-btn").disabled = true;
  try {
    const route = await api("POST", "/v1/assistant/route", {json: {
      text, ...(chat.sessionId ? {session_id: chat.sessionId} : {}), context: chat.routeContext, timezone:browserTimezone(),
      ...extras,
    }});
    if (epoch !== conn.epoch || generation !== chat.generation) return;
    if (typeof handleCollaborationRoute === "function" && await handleCollaborationRoute(route,text)) return;
    if (typeof handleSharedRoute === "function" && await handleSharedRoute(route,text)) return;
    if (typeof handleConnectionRoute === "function" && await handleConnectionRoute(route,text)) return;
    if (typeof handleTaskDefinitionRoute === "function" && await handleTaskDefinitionRoute(route,text)) return;
    if (typeof handleWorkTaskRoute === "function" && await handleWorkTaskRoute(route,text)) return;
    if (typeof handleProactiveRoute === "function" && await handleProactiveRoute(route,text)) return;
    if (typeof handleWorkspaceRoute === "function" && await handleWorkspaceRoute(route,text)) return;
    if (typeof workspaceRouteAccepted === "function") workspaceRouteAccepted();
    if (route.reminder_draft || route.open_reminders) {
      $("welcome").classList.add("hidden"); append("user",text); if(typeof appendSentFiles === "function")await appendSentFiles(extras.attachments); append("assistant",route.message);
      chat.routeContext=[]; $("message").value="";
      if(route.reminder_draft) showReminderDraft(route.reminder_draft,route.proposal_id);
      else await showReminderManager();
      return;
    }
    dismissReminderContext();
    if(typeof dismissProactiveContext==="function")dismissProactiveContext();
    if (!route.session) {
      $("welcome").classList.add("hidden");
      append("user", text);
      if(typeof appendSentFiles === "function")await appendSentFiles(extras.attachments);
      append("assistant", route.message || "请再说明一下你想办理的事情。");
      chat.routeContext.push({role:"user", text:text.slice(0, 2000)},
        {role:"assistant", text:(route.message || "").slice(0, 2000)});
      chat.routeContext = chat.routeContext.slice(-6);
      $("message").value = "";
      return;
    }
    const message = businessMessage(text, chat.routeContext);
    if (route.session.session_id !== chat.sessionId) {
      await loadSessions();
      if (epoch !== conn.epoch || generation !== chat.generation) return;
      generation = await openSession(route.session, {fromRoute:true});
    }
    if (epoch !== conn.epoch || generation !== chat.generation) return;
    chat.routeContext = [];
    $("message").value = "";
    append("user", message);
    if(typeof appendSentFiles === "function")await appendSentFiles(extras.attachments);
    await streamTurn(`/v1/sessions/${chat.sessionId}/messages`, {text: message, ...(extras.attachments?.length ? {attachments:extras.attachments} : {})});
  } catch (error) {
    if (epoch === conn.epoch) fail(error); // 识别失败保留草稿，让用户直接重试。
  } finally {
    if (epoch === conn.epoch) {
      chat.routing = false;
      $("send-btn").textContent = "发送";
      $("message").disabled = false;
      $("send-btn").disabled = false;
      $("new-session-btn").disabled = false;
    }
  }
});

$("message").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("send").requestSubmit();
  }
});

// 流式输出时把「发送」换成「停止」，流结束后换回来。「停止」要等拿到这一轮的 submission_id 才可用
function setStreaming(sessionId) {
  chat.streaming = sessionId === null ? null : { sessionId, submissionId: null };
  $("send-btn").classList.toggle("hidden", sessionId !== null);
  $("stop-btn").classList.toggle("hidden", sessionId === null);
  $("stop-btn").disabled = true;
  $("send-btn").disabled = sessionId !== null || chat.status !== "active";
}

// 停不了（还没开始或已经结束）：提示一下，按钮恢复，流还在的话可以再试
function notStopped() {
  toast("这一轮还没开始或已经结束", "info");
  $("stop-btn").disabled = !(chat.streaming && chat.streaming.submissionId);
}

$("stop-btn").addEventListener("click", async () => {
  const target = chat.streaming;
  if (!target || !target.submissionId) return;
  $("stop-btn").disabled = true;
  try {
    // 只停这个页面正在看的这一轮，不碰同一会话里别的标签页、别的凭据发起的对话；
    // 被停的那一轮照常从事件流收尾
    const body = await api("POST", `/v1/sessions/${target.sessionId}/cancel`, {
      json: { submission_id: target.submissionId },
    });
    if (body.status === "unconfirmed") {
      toast("停止尚未确认，请等待原回复状态或稍后重试。", "info");
      $("stop-btn").disabled = false;
    } else if (!body.cancelled.length && !body.preparing_cancelled) notStopped();
  } catch (error) {
    if (error.code === "invalid_request") {
      notStopped();
    } else {
      $("stop-btn").disabled = false;
      fail(error);
    }
  }
});

async function streamTurn(path, json) {
  const epoch = conn.epoch;
  setStreaming(chat.sessionId);
  $("pending").classList.add("hidden");
  let bubble = null;
  try {
    const response = await fetch(url(path), {
      ...requestOptions(),
      method: "POST",
      headers: headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(json),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error((body.error && body.error.message) || ("HTTP " + response.status));
    }
    for await (const [name, data] of sse(response)) {
      if (epoch !== conn.epoch) throw new DOMException("身份已切换", "AbortError");
      if (name === "error") {
        if(data.error?.code==="shared_access_revoked")$("transcript").replaceChildren();
        throw Object.assign(new Error(data.error?.message||"阅读已停止，请重新核对来源。"),{code:data.error?.code});
      } else if (name === "turn") {
        chat.streaming.submissionId = data.submission_id;
        $("stop-btn").disabled = false;
      } else if (name === "assistant_text") {
        if (!bubble) bubble = append("assistant", "");
        bubble.textContent += data.data.delta || "";
        $("transcript").scrollTop = $("transcript").scrollHeight;
      } else if (name === "tool_call_started") {
        bubble = null;
        append("event", `调用工具 ${data.data.name}`);
      } else if (name === "tool_call_completed") {
        append("event", `工具 ${data.data.name}${data.data.is_error ? " ✗" : " ✓"} ${data.data.duration_ms ?? ""}ms`);
      } else if (name === "turn_suspended") {
        append("event", "等待审批");
      } else if (name === "suspension_partially_resolved") {
        append("event", "已送回部分审批，其余待办仍在等待");
      } else if (name === "suspension_resolve_rejected") {
        append("error", "审批结果未被受理：" + (data.data.reason || ""));
      } else if (isStopped(data)) {
        append("event", "已停止");
      } else if (isStoppedInQueue(data)) {
        append("event", "已停止（还在排队，没有开始）");
      } else if (name === "turn_failed") {
        append("error", "本轮失败：" + (data.data.error || ""));
      }
    }
  } catch (error) {
    if (epoch === conn.epoch) fail(error);
  } finally {
    if (epoch !== conn.epoch) return;
    setStreaming(null);
    await loadPending().catch(fail);
    if (epoch !== conn.epoch) return;
    await loadSessions().catch(fail);
  }
}

// 解析 SSE：一帧一个 [事件名, 数据]
async function* sse(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index;
    while ((index = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      let name = null;
      const data = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) name = line.slice(7);
        else if (line.startsWith("data: ")) data.push(line.slice(6));
      }
      if (name) yield [name, data.length ? JSON.parse(data.join("\n")) : {}];
    }
  }
  } finally {
    try { await reader.cancel(); } finally { reader.releaseLock(); }
  }
}

async function closeSession() {
  if (chat.streaming || chat.routing) { toast("请先等当前请求结束，再结束会话。", "info"); return; }
  if (!chat.sessionId || !confirm("关闭这个会话？进行中的对话会被取消。")) return;
  try {
    const session = await api("DELETE", `/v1/sessions/${chat.sessionId}`);
    await loadSessions();
    await openSession(session);
  } catch (error) { fail(error); }
}

// ---------- 业务包 ----------

async function loadPackages() {
  const body = await api("GET", "/v1/packages");
  const rows = $("package-table").querySelector("tbody");
  rows.innerHTML = "";
  for (const item of body.packages) {
    const row = document.createElement("tr");
    row.innerHTML =
      `<td>${escape(item.name)}</td><td class="mono">${escape(item.version)}</td>` +
      `<td>${item.active ? '<span class="tag ok">生效</span>' : ""}</td>` +
      `<td>${when(item.published_at)}</td><td class="mono">${escape(item.published_by)}</td>` +
      `<td class="mono">${escape(item.digest.slice(7, 19))}</td>` +
      `<td><button type="button" class="ghost" data-act="activate" ${item.active ? "disabled" : ""}>设为生效</button> ` +
      `<button type="button" class="ghost" data-act="eval">评测</button></td>`;
    row.querySelector('[data-act="activate"]').addEventListener("click", async () => {
      try {
        await api("POST", `/v1/packages/${item.name}/activate`, { json: { version: item.version } });
        await loadPackages();
      } catch (error) { fail(error); }
    });
    row.querySelector('[data-act="eval"]').addEventListener("click", async () => {
      const epoch = conn.epoch;
      const report = $("eval-report");
      report.classList.remove("hidden");
      report.textContent = `正在评测 ${item.name} ${item.version}…`;
      try {
        const result = await api("POST", `/v1/packages/${item.name}/evals`, { json: { version: item.version } });
        const lines = [`${result.package} ${result.version}：${result.total} 个用例，${result.failed} 个未通过，共 ${result.total_tokens} token`];
        for (const c of result.cases) {
          lines.push(`  [${c.passed ? "通过" : "未通过"}] ${c.name}  ${c.outcome}  ${c.total_tokens} token  ${c.duration_ms} ms`);
          for (const reason of c.reasons) lines.push(`      - ${reason}`);
          if (c.reply) lines.push(`      回复：${c.reply.slice(0, 200)}`);
        }
        report.textContent = lines.join("\n");
      } catch (error) { if (epoch === conn.epoch && error.name !== "AbortError") report.textContent = "评测失败：" + error.message; }
    });
    rows.appendChild(row);
  }
  await loadBusinessChoices();
}

$("publish").addEventListener("submit", async (event) => {
  event.preventDefault();
  const epoch = conn.epoch;
  const file = $("archive").files[0];
  if (!file) return;
  const status = $("publish-status");
  status.textContent = "上传中…";
  status.className = "status";
  try {
    const activate = $("publish-activate").checked ? "true" : "false";
    const body = await file.arrayBuffer();
    if (epoch !== conn.epoch) return;
    const result = await api("POST", `/v1/packages?activate=${activate}`, {
      body,
      headers: { "Content-Type": "application/zip" },
    });
    status.textContent = `已发布 ${result.name} ${result.version}`;
    status.className = "status ok";
    await loadPackages();
  } catch (error) {
    if (epoch !== conn.epoch || error.name === "AbortError") return;
    const problems = (error.details && error.details.problems) || [];
    status.textContent = error.message + (problems.length ? "：" + problems.join("；") : "");
    status.className = "status bad";
  }
});

// ---------- 审计 ----------

const audit = { after: 0 };

async function loadAudit(reset) {
  if (reset) {
    audit.after = 0;
    $("audit-table").querySelector("tbody").innerHTML = "";
  }
  const params = new URLSearchParams({ limit: "50", after_id: String(audit.after) });
  if ($("audit-session").value.trim()) params.set("session_id", $("audit-session").value.trim());
  if ($("audit-kind").value.trim()) params.set("kind", $("audit-kind").value.trim());
  if ($("audit-source").value) params.set("source", $("audit-source").value);
  const body = await api("GET", "/v1/audit?" + params.toString());
  const rows = $("audit-table").querySelector("tbody");
  for (const record of body.records) {
    const row = document.createElement("tr");
    row.innerHTML =
      `<td class="mono">${record.audit_id}</td><td>${when(record.at)}</td>` +
      `<td><span class="tag">${escape(record.source)}</span></td><td class="mono">${escape(record.kind)}</td>` +
      `<td class="mono">${escape(record.actor)}</td><td class="mono">${escape(record.session_id || "")}</td>` +
      `<td class="data">${escape(record.user_id || "—")}</td>`;
    rows.appendChild(row);
  }
  audit.after = body.next_after_id;
  $("audit-more").disabled = body.next_after_id == null;
}

$("audit-filter").addEventListener("submit", (event) => { event.preventDefault(); loadAudit(true).catch(fail); });
$("audit-more").addEventListener("click", () => loadAudit(false).catch(fail));

// ---------- 用量 ----------

async function loadUsage() {
  const since = $("usage-since").value;
  const until = $("usage-until").value;
  const body = await api("GET", `/v1/usage?since=${since}&until=${until}`);
  const rows = $("usage-table").querySelector("tbody");
  rows.innerHTML = "";
  let total = { turns: 0, input_tokens: 0, output_tokens: 0, total_tokens: 0 };
  for (const day of body.usage) {
    const row = document.createElement("tr");
    row.innerHTML = `<td class="mono">${day.day}</td><td>${day.turns}</td><td>${day.input_tokens}</td><td>${day.output_tokens}</td><td>${day.total_tokens}</td>`;
    rows.appendChild(row);
    for (const key of Object.keys(total)) total[key] += day[key];
  }
  const sum = document.createElement("tr");
  sum.innerHTML = `<td><strong>合计</strong></td><td>${total.turns}</td><td>${total.input_tokens}</td><td>${total.output_tokens}</td><td>${total.total_tokens}</td>`;
  rows.appendChild(sum);
}

$("usage-filter").addEventListener("submit", (event) => { event.preventDefault(); loadUsage().catch(fail); });

// 身份初始化由随后加载的 identity.js 负责。

// 示例只准备消息，由用户决定是否发送。
for (const button of document.querySelectorAll("[data-prompt]")) {
  button.addEventListener("click", () => {
    if (!conn.me || chat.streaming || chat.routing) return;
    $("message").value = button.dataset.prompt;
    $("message").focus();
  });
}
