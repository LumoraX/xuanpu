// 「空间」工作台（按需加载）：把第一版 /v2 里的文件（双栏阅读/Markdown 编辑/版本链）、项目聚合、
// 待办与提醒（直接勾选与快捷新建）、人物与关系档案（带出处与补记笔记）以及全域节点-边关系图谱
// 整合为面向真人的统一工作空间；所有写操作走 /v2/commands/*（带 Idempotency-Key），纯 DOM 构建。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.pages = XV1.pages || {};

  const TABS = ["files", "matters", "todos", "people", "organizations", "graph"];
  const TEXT_MIME = /^(text\/|application\/(json|xml|javascript|x-yaml))/i;
  const IMAGE_MIME = /^image\/(png|jpeg|jpg|gif|webp)$/i;
  const EDITOR_BUNDLE_URL = "/assets/vendor/editor/xuanpu-editor.min.js";
  let editorModPromise = null;

  /** 真浏览器环境下按需动态加载所见即所得块级编辑器；假 DOM 测试环境优雅退回纯 DOM 渲染。 */
  function loadWysiwygEditor(doc) {
    if (!doc || typeof doc.createRange !== "function") return Promise.resolve(null);
    if (!editorModPromise) {
      editorModPromise = import(EDITOR_BUNDLE_URL).catch(err => {
        root.console.warn("xv1: wysiwyg editor load failed, falling back to static renderer", err);
        return null;
      });
    }
    return editorModPromise;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    doc: ["M4 2.5h5.5L13 6v7.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-10a1 1 0 0 1 1-1Z", "M9.5 2.5V6H13", "M5.5 9h5", "M5.5 11.5h3.5"],
    folder: ["M2.5 4.5a1 1 0 0 1 1-1H6l1.3 1.5h5.2a1 1 0 0 1 1 1v6.5a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1v-8Z"],
    calendar: ["M3 4.5h10a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1Z", "M5.5 2.5v3", "M10.5 2.5v3", "M2 7.5h12"],
    clock: ["M8 2.5a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11Z", "M8 5v3.2l2.2 1.3"],
    size: ["M3 4h10", "M3 8h7", "M3 12h10"],
    user: ["M8 3a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Z", "M3.5 13.5a4.5 4.5 0 0 1 9 0"],
    shield: ["M8 2.2 13 4.2v3.6c0 3-2.1 5.1-5 6-2.9-.9-5-3-5-6V4.2L8 2.2Z"],
    tag: ["M3 8.2V3.5a.5.5 0 0 1 .5-.5h4.7l5.1 5.1a.8.8 0 0 1 0 1.1l-4.1 4.1a.8.8 0 0 1-1.1 0L3 8.2Z", "M5.8 5.8h.01"],
    history: ["M3 8a5 5 0 1 0 1.5-3.6L3 6", "M3 3v3h3", "M8 5.2V8l2 1.2"],
    info: ["M8 2.5a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11Z", "M8 7.5v3.2", "M8 5.2h.01"],
    code: ["M5.5 5 2.5 8l3 3", "M10.5 5 13.5 8l-3 3", "M9 3.5 7 12.5"],
    download: ["M8 2.5v7.5", "M5 7.5 8 10.5 11 7.5", "M3 13h10"],
    plus: ["M8 3.5v9", "M3.5 8h9"],
  };

  /** 纯 DOM 构造 AFFiNE 风格 1.5px 极简线性 SVG 图标。 */
  function svgIcon(doc, name, cls) {
    const svg = doc.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "15");
    svg.setAttribute("height", "15");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.45");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "xv1-sp-ico" + (cls ? " " + cls : ""));
    for (const d of ICONS[name] || []) {
      const p = doc.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    }
    return svg;
  }

  /** 建一个元素，可带类名与文字。 */
  function el(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 普通按钮（type=button）。 */
  function button(doc, cls, text, role) {
    const node = el(doc, "button", cls, text);
    node.type = "button";
    if (role) node.setAttribute("data-role", role);
    return node;
  }

  /** 生成 Idempotency-Key。 */
  function newKey() {
    const c = root.crypto;
    if (c && typeof c.randomUUID === "function") return c.randomUUID();
    return "sp-" + Date.now() + "-" + Math.random().toString(16).slice(2);
  }

  /** 字节数格式化。 */
  function formatSize(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  /** 安全取数组字段。 */
  function arr(res, key) {
    const data = res && res.data;
    if (!data) return [];
    if (Array.isArray(data[key])) return data[key];
    if (Array.isArray(data.items)) return data.items;
    return [];
  }

  /** 实体种类的展示文案（禁止把未知种类兜底成 Person）。 */
  function entityKindLabel(t, kind) {
    if (kind === "organization") return t("space_type_org");
    if (kind === "matter") return t("space_type_matter");
    if (kind === "document") return t("space_type_document");
    if (kind === "person") return t("space_type_person");
    return String(kind || "");
  }

  /** 调 /v2/commands/{name}（JSON 或 FormData），自动带 Idempotency-Key。 */
  function runCommand(st, name, body, multipart) {
    const path = "/v2/commands/" + encodeURIComponent(name);
    const headers = { "Idempotency-Key": newKey() };
    return multipart ? st.api.form(path, body, { headers }) : st.api.post(path, body, { headers });
  }

  /** 构造上传用的文本文件对象（兼容浏览器与测试里的 FakeBlob/File）。 */
  function makeTextFile(text, name, type) {
    if (typeof root.File === "function") return new root.File([text], name, { type });
    if (typeof root.Blob === "function") return new root.Blob([text], { type });
    return { name, type, text: async () => text, size: text.length };
  }

  /** 安全格式化日期时间（缺值返回空串）。 */
  function safeFormatDateTime(st, iso) {
    if (!iso || typeof st.formatDateTime !== "function") return "";
    try { return st.formatDateTime(iso); } catch (_) { return ""; }
  }

  /** 将 MIME 类型转为易读类型名。 */
  function friendlyMime(st, mime) {
    const m = String(mime || "").toLowerCase();
    if (m.includes("markdown") || m.endsWith("/md")) return st.t("space_file_type_markdown");
    if (m === "text/plain") return st.t("space_file_type_text");
    if (m.includes("json")) return st.t("space_file_type_json");
    if (IMAGE_MIME.test(m)) return st.t("space_file_type_image");
    return mime || st.t("space_file_type_binary");
  }

  /** 将操作者种类转为本地化文案。 */
  function actorLabel(st, by) {
    if (!by) return "";
    const map = {
      owner: "space_actor_owner",
      butler: "space_actor_butler",
      artisan: "space_actor_artisan",
      system: "space_actor_system",
    };
    return map[by] ? st.t(map[by]) : String(by);
  }

  /** 将文件安全标签转为本地化文案。 */
  function formatFileLabel(st, label) {
    if (!label || typeof label !== "object") return "";
    const trustMap = {
      owner: "space_trust_owner",
      verified: "space_trust_verified",
      inferred: "space_trust_inferred",
      external: "space_trust_external",
    };
    const sensMap = {
      normal: "space_sens_normal",
      private: "space_sens_private",
      secret: "space_sens_secret",
    };
    const parts = [];
    if (label.trust && trustMap[label.trust]) parts.push(st.t(trustMap[label.trust]));
    if (label.sensitivity && sensMap[label.sensitivity]) parts.push(st.t(sensMap[label.sensitivity]));
    return parts.join(" · ");
  }

  /** 在光标位置应用 Markdown 快捷格式，并触发 input 以刷新实时预览。 */
  function applyMarkdownFormat(area, action) {
    const val = area.value || "";
    const start = typeof area.selectionStart === "number" ? area.selectionStart : val.length;
    const end = typeof area.selectionEnd === "number" ? area.selectionEnd : val.length;
    const sel = val.slice(start, end);
    const wrap = (before, after, fallback) => {
      const inner = sel || fallback;
      return { text: before + inner + after, caretStart: start + before.length, caretEnd: start + before.length + inner.length };
    };
    const linePrefix = (prefix, fallback) => {
      const lineStart = val.lastIndexOf("\n", start - 1) + 1;
      const body = sel || fallback;
      const prefixed = body.split("\n").map(l => prefix + l).join("\n");
      if (!sel && start === lineStart) {
        return { text: prefixed, caretStart: start + prefix.length, caretEnd: start + prefixed.length };
      }
      const lead = start > 0 && val[start - 1] !== "\n" ? "\n" : "";
      return { text: lead + prefixed, caretStart: start + lead.length + prefix.length, caretEnd: start + lead.length + prefixed.length };
    };

    let patch;
    if (action === "h1") patch = linePrefix("# ", "Heading");
    else if (action === "h2") patch = linePrefix("## ", "Section");
    else if (action === "h3") patch = linePrefix("### ", "Subsection");
    else if (action === "bold") patch = wrap("**", "**", "bold");
    else if (action === "italic") patch = wrap("*", "*", "italic");
    else if (action === "strike") patch = wrap("~~", "~~", "text");
    else if (action === "code") patch = wrap("`", "`", "code");
    else if (action === "ul") patch = linePrefix("- ", "item");
    else if (action === "ol") patch = linePrefix("1. ", "item");
    else if (action === "task") patch = linePrefix("- [ ] ", "task");
    else if (action === "quote") patch = linePrefix("> ", "quote");
    else if (action === "hr") {
      const lead = start > 0 && val[start - 1] !== "\n" ? "\n\n" : "\n";
      const ins = lead + "---\n\n";
      patch = { text: ins, caretStart: start + ins.length, caretEnd: start + ins.length };
    } else if (action === "codeblock") {
      const lead = start > 0 && val[start - 1] !== "\n" ? "\n" : "";
      const inner = sel || "code";
      const ins = lead + "```\n" + inner + "\n```\n";
      patch = { text: ins, caretStart: start + lead.length + 4, caretEnd: start + lead.length + 4 + inner.length };
    } else if (action === "table") {
      const lead = start > 0 && val[start - 1] !== "\n" ? "\n\n" : "";
      const ins = lead + "| Column 1 | Column 2 |\n| --- | --- |\n| Value 1 | Value 2 |\n";
      patch = { text: ins, caretStart: start + ins.length, caretEnd: start + ins.length };
    } else {
      return;
    }

    area.value = val.slice(0, start) + patch.text + val.slice(end);
    if (typeof area.setSelectionRange === "function") area.setSelectionRange(patch.caretStart, patch.caretEnd);
    if (typeof area.focus === "function") area.focus();
    area.dispatchEvent(new root.Event("input", { bubbles: true }));
  }

  /** 纯 DOM 渲染 Markdown（优先委托按需加载的 XV1.spaceMarkdown；兜底纯文本段落）。 */
  function renderMarkdown(doc, text, st, onJump) {
    if (XV1.spaceMarkdown && typeof XV1.spaceMarkdown.render === "function") {
      return XV1.spaceMarkdown.render(doc, text, {
        entities: st.data.entities,
        matters: st.data.matters,
        onJump,
        t: st.t,
      });
    }
    const frag = doc.createDocumentFragment();
    for (const line of String(text || "").split(/\r?\n/)) {
      if (!line.trim()) continue;
      frag.appendChild(el(doc, "p", "xv1-sp-md-p", line));
    }
    return frag;
  }

  /** 安全跑异步并记日志。 */
  function report(promise) {
    Promise.resolve(promise).catch(err => root.console.error(err));
  }

  /** 把错误转成界面文字。 */
  function errorText(st, err) {
    if (err instanceof XV1.ApiError) return err.message;
    return st.t("space_action_failed");
  }

  /** 读全部基础数据（文件、项目、待办、提醒、人物、断言）。 */
  async function loadAllData(st) {
    const safeGet = (query, params) => st.api.get("/v2/queries/" + encodeURIComponent(query), params).catch(err => {
      root.console.warn("xv1: space query failed", query, err);
      return null;
    });
    const entParams = st.showInactive ? { limit: 200, include_inactive: true } : { limit: 200 };
    const [filesRes, mattersRes, todosRes, remindersRes, entitiesRes, assertionsRes] = await Promise.all([
      safeGet("vault.files"),
      safeGet("agenda.list_matters"),
      safeGet("agenda.list_todos"),
      safeGet("agenda.list_reminders"),
      safeGet("memory.entities", entParams),
      safeGet("memory.find", { limit: 200 }),
    ]);
    if (!st.alive) return;
    st.data = {
      files: arr(filesRes, "files"),
      matters: arr(mattersRes, "items"),
      todos: arr(todosRes, "items"),
      reminders: arr(remindersRes, "items"),
      entities: arr(entitiesRes, "entities"),
      assertions: arr(assertionsRes, "assertions"),
    };
  }

  /** 切换待办完成 / 重开状态。 */
  async function toggleTodo(st, todo, checked) {
    const cmd = checked ? "agenda.complete_todo" : "agenda.reopen_todo";
    await runCommand(st, cmd, { todo_id: todo.id }, false);
    await loadAllData(st);
  }

  /** 挂载「空间」页：/space/<tab>（缺省 files）。 */
  async function mount(host, deps) {
    const doc = deps.document || root.document;
    const initialTab = deps.route && deps.route.rest && TABS.includes(deps.route.rest[0]) ? deps.route.rest[0] : "files";
    const st = {
      doc,
      t: deps.t,
      api: deps.api,
      loader: deps.loader,
      navigate: deps.navigate,
      formatDateTime: deps.formatDateTime,
      alive: true,
      tab: initialTab,
      renderedTab: null,
      search: "",
      data: { files: [], matters: [], todos: [], reminders: [], entities: [], assertions: [] },
      fileMatterFilter: "",
      selectedFileId: null,
      selectedFileVersion: null,
      fileVersions: [],
      fileText: null,
      fileLoadError: "",
      fileLoading: false,
      editingFile: false,
      creatingFile: false,
      showFileProps: true,
      inspectorTab: "props",
      showVersionHistory: false,
      editorMode: "split",
      draftName: null,
      draftText: null,
      wysiwygDirty: false,
      wysiwygSaving: false,
      wysiwygSavedNotice: false,
      wysiwygHandle: null,
      editorMod: null,
      fileHeadings: [],
      addingCustomProp: false,
      pendingLeave: null,
      currentSaveFn: null,
      selectedMatterId: null,
      matterFilter: "active",
      confirmDeleteMatterId: null,
      editingMatterId: null,
      editingMatterField: null,
      todoFilter: "all",
      showInactive: false,
      selectedPersonId: null,
      selectedOrgId: null,
      confirmDeleteEntityId: null,
      reorgOpen: false,
      reorgAll: false,
      reorgInstruction: "",
      reorgLoading: false,
      reorgApplying: false,
      reorgPlan: null,
      reorgSelected: {},
      reorgMessage: "",
      reorgError: "",
      graphFocusId: null,
      graphHandle: null,
      statusText: "",
    };

    function destroyWysiwyg() {
      if (st.wysiwygHandle) {
        try { st.wysiwygHandle.destroy(); } catch (_) {}
        st.wysiwygHandle = null;
      }
    }

    /** 清空当前文档的未保存草稿与离开拦截态。 */
    function clearDraftState() {
      st.draftName = null;
      st.draftText = null;
      st.wysiwygDirty = false;
      st.wysiwygSavedNotice = false;
      st.addingCustomProp = false;
      st.pendingLeave = null;
    }

    /** 有未保存修改时弹出文档内确认条，无修改则直接放行。 */
    function guardDirty(action) {
      if (!st.wysiwygDirty) {
        st.pendingLeave = null;
        action();
        return;
      }
      st.pendingLeave = action;
      if (st.guardHostEl) {
        renderUnsavedGuard(st.guardHostEl);
      } else {
        renderBody();
      }
    }

    /** 渲染文档顶部的非阻塞「未保存更改」确认横幅。 */
    function renderUnsavedGuard(container) {
      if (!container) return;
      if (!st.pendingLeave) {
        container.replaceChildren();
        container.hidden = true;
        return;
      }
      const box = el(doc, "div", "xv1-sp-guard-banner");
      box.setAttribute("data-role", "unsaved-guard");
      const acts = el(doc, "div", "xv1-sp-history-actions");
      const saveGo = button(doc, "xv1-button xv1-button--primary", st.t("space_file_unsaved_save_continue"), "unsaved-save-continue");
      saveGo.addEventListener("click", () => {
        const next = st.pendingLeave;
        st.pendingLeave = null;
        if (typeof st.currentSaveFn === "function") {
          st.currentSaveFn(() => { if (typeof next === "function") next(); });
        } else {
          clearDraftState();
          if (typeof next === "function") next();
        }
      });
      const discardBtn = button(doc, "xv1-button xv1-button--danger", st.t("space_file_unsaved_discard"), "unsaved-discard");
      discardBtn.addEventListener("click", () => {
        const next = st.pendingLeave;
        clearDraftState();
        if (typeof next === "function") next();
      });
      const stayBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_file_unsaved_stay"), "unsaved-stay");
      stayBtn.addEventListener("click", () => {
        st.pendingLeave = null;
        renderUnsavedGuard(container);
      });
      acts.append(saveGo, discardBtn, stayBtn);
      box.append(el(doc, "span", null, st.t("space_file_unsaved_guard")), acts);
      container.replaceChildren(box);
      container.hidden = false;
    }

    const onBeforeUnload = ev => {
      if (!st.wysiwygDirty) return;
      ev.preventDefault();
      ev.returnValue = "";
    };
    if (root.window && typeof root.window.addEventListener === "function") {
      root.window.addEventListener("beforeunload", onBeforeUnload);
    }

    const wrap = el(doc, "div", "xv1-space");
    const header = el(doc, "header", "xv1-space-head");
    const titleWrap = el(doc, "div", "xv1-space-titleline");
    titleWrap.append(el(doc, "h1", "xv1-space-title", st.t("space_title")), el(doc, "p", "xv1-muted xv1-space-sub", st.t("space_subtitle")));

    const tools = el(doc, "div", "xv1-space-head-tools");
    const searchInput = el(doc, "input", "xv1-input xv1-space-search");
    searchInput.type = "search";
    searchInput.setAttribute("placeholder", st.t("space_search_placeholder"));
    searchInput.setAttribute("data-role", "space-search");
    searchInput.addEventListener("input", () => { st.search = searchInput.value.trim().toLowerCase(); renderBody(); });

    const moreLink = el(doc, "a", "xv1-button xv1-button--quiet", st.t("space_open_more_forms"));
    moreLink.setAttribute("href", "/more");
    moreLink.setAttribute("data-xv1-link", "");
    tools.append(searchInput, moreLink);
    header.append(titleWrap, tools);

    const tabsNav = el(doc, "nav", "xv1-space-tabs");
    tabsNav.setAttribute("data-role", "space-tabs");
    const body = el(doc, "div", "xv1-space-body");
    body.setAttribute("data-role", "space-body");
    wrap.append(header, tabsNav, body);
    host.replaceChildren(wrap);

    function syncTabUrl(tab) {
      if (root.history && typeof root.history.replaceState === "function") {
        root.history.replaceState(null, "", "/space/" + tab);
      }
    }

    function entityTabFor(ent) {
      if (!ent) return "people";
      if (ent.kind === "organization") return "organizations";
      if (ent.kind === "matter") return "matters";
      if (ent.kind === "document") return "files";
      return "people";
    }

    function jumpTo(tab, id) {
      let targetTab = TABS.includes(tab) ? tab : "files";
      let targetId = id;
      if ((targetTab === "people" || targetTab === "organizations") && id) {
        const ent = st.data.entities.find(e => e.id === id);
        if (ent) {
          targetTab = entityTabFor(ent);
          if (targetTab === "matters" && ent.matter_ref) targetId = ent.matter_ref;
          if (targetTab === "files" && ent.file_ref) targetId = ent.file_ref;
        }
      }
      const doJump = () => {
        st.tab = targetTab;
        st.editingFile = false;
        st.creatingFile = false;
        let fileToLoad = null;
        if (st.tab === "files" && targetId) {
          st.selectedFileId = targetId;
          st.selectedFileVersion = null;
          st.fileText = null;
          fileToLoad = st.data.files.find(f => f.id === targetId) || null;
          if (fileToLoad) st.selectedFileVersion = fileToLoad.version;
        }
        if (st.tab === "matters" && targetId) st.selectedMatterId = targetId;
        if (st.tab === "people" && targetId) st.selectedPersonId = targetId;
        if (st.tab === "organizations" && targetId) st.selectedOrgId = targetId;
        if (st.tab === "graph" && targetId) st.graphFocusId = targetId;
        syncTabUrl(st.tab);
        renderTabs();
        if (fileToLoad) report(loadFileDetail(fileToLoad, fileToLoad.version));
        else renderBody();
      };
      if (st.tab === "files" && (targetTab !== "files" || (targetId && targetId !== st.selectedFileId))) {
        guardDirty(doJump);
      } else {
        doJump();
      }
    }

    function renderTabs() {
      const counts = {
        files: st.data.files.length,
        matters: st.data.matters.length,
        todos: st.data.todos.filter(x => x.status !== "done").length,
        people: st.data.entities.filter(e => e.kind === "person" && (st.showInactive || e.state !== "inactive")).length,
        organizations: st.data.entities.filter(e => e.kind === "organization" && (st.showInactive || e.state !== "inactive")).length,
        graph: st.data.entities.filter(e => e.kind !== "self").length + st.data.matters.length + st.data.files.length,
      };
      const items = TABS.map(tab => {
        const a = el(doc, "a", "xv1-space-tab" + (tab === st.tab ? " is-active" : ""));
        a.setAttribute("href", "/space/" + tab);
        a.setAttribute("data-xv1-link", "");
        a.setAttribute("data-space-tab", tab);
        if (tab === st.tab) a.setAttribute("aria-current", "page");
        a.append(el(doc, "span", null, st.t("space_tab_" + tab)), el(doc, "span", "xv1-space-count", String(counts[tab])));
        a.addEventListener("click", ev => {
          if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
          ev.preventDefault();
          if (tab === st.tab) return;
          guardDirty(() => {
            st.tab = tab;
            st.editingFile = false;
            st.creatingFile = false;
            syncTabUrl(tab);
            renderTabs();
            if (tab === "files" && st.selectedFileId && st.fileText === null && !st.fileLoading) {
              const cur = st.data.files.find(f => f.id === st.selectedFileId);
              if (cur) { report(loadFileDetail(cur, st.selectedFileVersion || cur.version)); return; }
            }
            renderBody();
          });
        });
        return a;
      });
      tabsNav.replaceChildren(...items);
    }

    /** 加载选中文件的版本链与正文（文本类）。 */
    async function loadFileDetail(file, version) {
      if (!file) return;
      const targetId = file.id;
      const targetVer = version || file.version;
      st.fileLoading = true;
      st.fileLoadError = "";
      st.fileText = null;
      renderBody();
      try {
        const vRes = await st.api.get("/v2/queries/vault.versions", { file_id: targetId });
        if (!st.alive || st.selectedFileId !== targetId) return;
        st.fileVersions = arr(vRes, "versions").slice().reverse();
        const verObj = st.fileVersions.find(v => v.version === targetVer) || { version: targetVer, content_type: file.content_type };
        const mime = String(verObj.content_type || file.content_type || "");
        if (TEXT_MIME.test(mime)) {
          const res = await st.api.raw("GET", "/v2/files/" + encodeURIComponent(targetId), {
            query: { version: targetVer },
            headers: { Accept: "*/*" },
          });
          if (!st.alive || st.selectedFileId !== targetId) return;
          st.fileText = await res.text();
        }
      } catch (err) {
        if (!st.alive || st.selectedFileId !== targetId) return;
        st.fileLoadError = errorText(st, err);
      } finally {
        if (st.alive && st.selectedFileId === targetId) {
          st.fileLoading = false;
          renderBody();
        }
      }
    }

    // ---- TAB: 文件工作台 ----
    function renderFilesTab() {
      const split = el(doc, "div", "xv1-sp-split xv1-sp-files-shell");
      const aside = el(doc, "aside", "xv1-sp-aside");
      const bar = el(doc, "div", "xv1-sp-aside-bar");

      const filter = el(doc, "select", "xv1-select xv1-sp-filter");
      const allOpt = el(doc, "option", null, st.t("space_all_matters"));
      allOpt.value = "";
      filter.appendChild(allOpt);
      for (const m of st.data.matters) {
        const o = el(doc, "option", null, m.title);
        o.value = m.id;
        if (m.id === st.fileMatterFilter) o.selected = true;
        filter.appendChild(o);
      }
      filter.addEventListener("change", () => { st.fileMatterFilter = filter.value; renderBody(); });

      const newBtn = button(doc, "xv1-button xv1-button--primary xv1-sp-new-btn", null, "new-file");
      newBtn.append(svgIcon(doc, "plus"), el(doc, "span", null, st.t("space_file_new")));
      newBtn.addEventListener("click", () => {
        guardDirty(() => { st.creatingFile = true; st.editingFile = false; renderBody(); });
      });
      bar.append(filter, newBtn);
      aside.appendChild(bar);

      const visible = st.data.files.filter(f => {
        if (st.fileMatterFilter && f.matter_id !== st.fileMatterFilter) return false;
        if (st.search) {
          const hay = (String(f.folder || "") + "/" + String(f.name || "")).toLowerCase();
          if (!hay.includes(st.search)) return false;
        }
        return true;
      });

      const list = el(doc, "ul", "xv1-sp-list");
      list.setAttribute("data-role", "space-file-list");
      if (!visible.length) {
        aside.appendChild(el(doc, "p", "xv1-muted xv1-sp-pad", st.t("space_files_empty")));
      } else {
        for (const f of visible) {
          const li = el(doc, "li");
          const item = button(doc, "xv1-sp-list-btn" + (!st.creatingFile && f.id === st.selectedFileId ? " is-active" : ""));
          item.setAttribute("data-file-id", f.id);
          const dateStr = safeFormatDateTime(st, f.updated_at || f.created_at);
          const metaParts = [];
          if (f.folder) metaParts.push(f.folder);
          if (dateStr) metaParts.push(dateStr);
          metaParts.push(formatSize(f.size));
          const nameRow = el(doc, "span", "xv1-sp-list-title-row");
          nameRow.append(svgIcon(doc, "doc", "xv1-sp-list-ico"), el(doc, "span", "xv1-sp-list-name", f.name));
          item.append(
            nameRow,
            el(doc, "span", "xv1-sp-list-meta", metaParts.join(" · ")),
          );
          item.addEventListener("click", () => {
            if (!st.creatingFile && f.id === st.selectedFileId && st.selectedFileVersion === f.version) return;
            guardDirty(() => {
              st.creatingFile = false;
              st.editingFile = false;
              clearDraftState();
              st.showVersionHistory = false;
              st.selectedFileId = f.id;
              st.selectedFileVersion = f.version;
              report(loadFileDetail(f, f.version));
            });
          });
          li.appendChild(item);
          list.appendChild(li);
        }
        aside.appendChild(list);
      }

      const main = el(doc, "div", "xv1-sp-main");
      if (st.creatingFile) {
        renderCreateFileForm(main);
      } else {
        const selected = st.data.files.find(f => f.id === st.selectedFileId) || visible[0] || null;
        if (selected && st.selectedFileId !== selected.id) {
          st.selectedFileId = selected.id;
          st.selectedFileVersion = selected.version;
          report(loadFileDetail(selected, selected.version));
        }
        if (!selected) {
          main.appendChild(el(doc, "p", "xv1-muted xv1-sp-pad", st.t("space_files_empty")));
        } else {
          renderFileViewer(main, selected);
        }
      }

      split.append(aside, main);
      body.replaceChildren(split);
    }

    function renderCreateFileForm(main) {
      const card = el(doc, "div", "xv1-sp-editor-wrap");
      card.appendChild(el(doc, "h2", "xv1-sp-doc-title", st.t("space_file_new_title")));
      const form = el(doc, "form", "xv1-form");
      const nameInput = el(doc, "input", "xv1-input");
      nameInput.type = "text";
      nameInput.required = true;
      nameInput.setAttribute("name", "name");
      nameInput.setAttribute("placeholder", st.t("space_file_name_placeholder"));

      const matterSel = el(doc, "select", "xv1-select");
      matterSel.setAttribute("name", "matter_id");
      const noneOpt = el(doc, "option", null, st.t("space_no_matter"));
      noneOpt.value = "";
      matterSel.appendChild(noneOpt);
      for (const m of st.data.matters) {
        const o = el(doc, "option", null, m.title);
        o.value = m.id;
        if (m.id === st.fileMatterFilter) o.selected = true;
        matterSel.appendChild(o);
      }

      const folderInput = el(doc, "input", "xv1-input");
      folderInput.type = "text";
      folderInput.setAttribute("name", "folder");
      folderInput.setAttribute("data-role", "new-file-folder");
      folderInput.setAttribute("placeholder", st.t("space_file_folder_placeholder"));

      const contentArea = el(doc, "textarea", "xv1-textarea xv1-sp-textarea");
      contentArea.rows = 12;
      contentArea.setAttribute("name", "content");
      contentArea.setAttribute("placeholder", st.t("space_file_content_placeholder"));

      const status = el(doc, "p", "xv1-muted");
      const actions = el(doc, "div", "xv1-sp-actions");
      const saveBtn = el(doc, "button", "xv1-button xv1-button--primary", st.t("space_save"));
      saveBtn.type = "submit";
      const cancelBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_cancel"));
      cancelBtn.addEventListener("click", () => { st.creatingFile = false; renderBody(); });
      actions.append(saveBtn, cancelBtn, status);

      form.append(
        el(doc, "label", "xv1-field-label", st.t("space_file_name")), nameInput,
        el(doc, "label", "xv1-field-label", st.t("space_matter_label")), matterSel,
        el(doc, "label", "xv1-field-label", st.t("space_file_folder")), folderInput,
        el(doc, "label", "xv1-field-label", st.t("space_file_body")), contentArea,
        actions,
      );
      form.addEventListener("submit", ev => {
        ev.preventDefault();
        const name = nameInput.value.trim();
        if (!name) return;
        saveBtn.disabled = true;
        status.textContent = st.t("space_saving");
        const fd = new root.FormData();
        fd.append("name", name);
        if (matterSel.value) fd.append("matter_id", matterSel.value);
        if (folderInput.value.trim()) fd.append("folder", folderInput.value.trim());
        const filename = /\.[a-z0-9]+$/i.test(name) ? name : name + ".md";
        fd.append("file", makeTextFile(contentArea.value || "# " + name + "\n", filename, "text/markdown"), filename);
        report((async () => {
          try {
            const res = await runCommand(st, "vault.upload_file", fd, true);
            await loadAllData(st);
            if (!st.alive) return;
            st.creatingFile = false;
            const newId = res && res.data && res.data.file_id;
            const created = st.data.files.find(f => f.id === newId) || st.data.files[0];
            if (created) { st.selectedFileId = created.id; st.selectedFileVersion = created.version; }
            renderTabs();
            if (created) await loadFileDetail(created, created.version);
            else renderBody();
          } catch (err) {
            if (!st.alive) return;
            saveBtn.disabled = false;
            status.textContent = errorText(st, err);
          }
        })());
      });
      card.appendChild(form);
      main.appendChild(card);
    }

    /** 构造所见即所得编辑器的本地化文案表。 */
    function editorLabels() {
      return {
        placeholder: st.t("space_editor_placeholder"),
        slash_title: st.t("space_editor_slash_title"),
        slash_callout: st.t("space_editor_slash_callout"),
        fmt_h1: st.t("space_editor_fmt_h1"),
        fmt_h2: st.t("space_editor_fmt_h2"),
        fmt_h3: st.t("space_editor_fmt_h3"),
        fmt_bold: st.t("space_editor_fmt_bold"),
        fmt_italic: st.t("space_editor_fmt_italic"),
        fmt_strike: st.t("space_editor_fmt_strike"),
        fmt_code: st.t("space_editor_fmt_code"),
        fmt_highlight: st.t("space_editor_fmt_highlight"),
        fmt_link: st.t("space_editor_fmt_link"),
        fmt_ul: st.t("space_editor_fmt_ul"),
        fmt_ol: st.t("space_editor_fmt_ol"),
        fmt_task: st.t("space_editor_fmt_task"),
        fmt_quote: st.t("space_editor_fmt_quote"),
        fmt_hr: st.t("space_editor_fmt_hr"),
        fmt_codeblock: st.t("space_editor_fmt_codeblock"),
        fmt_table: st.t("space_editor_fmt_table"),
        callout_note: st.t("space_callout_note"),
        callout_tip: st.t("space_callout_tip"),
        callout_important: st.t("space_callout_important"),
        callout_warning: st.t("space_callout_warning"),
        callout_caution: st.t("space_callout_caution"),
        type_person: st.t("space_type_person"),
        type_org: st.t("space_type_org"),
        type_matter: st.t("space_type_matter"),
        save: st.t("space_save"),
        block_add: st.t("space_editor_block_add"),
        block_actions: st.t("space_editor_block_actions"),
        block_drag_hint: st.t("space_editor_block_drag_hint"),
        block_move_up: st.t("space_editor_block_move_up"),
        block_move_down: st.t("space_editor_block_move_down"),
        block_duplicate: st.t("space_editor_block_duplicate"),
        block_delete: st.t("space_editor_block_delete"),
        code_copy: st.t("space_code_copy"),
        code_copied: st.t("space_code_copied"),
        table_row_before: st.t("space_table_row_before"),
        table_row_after: st.t("space_table_row_after"),
        table_del_row: st.t("space_table_del_row"),
        table_col_before: st.t("space_table_col_before"),
        table_col_after: st.t("space_table_col_after"),
        table_del_col: st.t("space_table_del_col"),
        table_toggle_header: st.t("space_table_toggle_header"),
        table_delete: st.t("space_table_delete"),
      };
    }

    /** 提取文本里的标题目录（供纯 DOM 兜底与初始目录展示）。 */
    function extractMarkdownHeadings(text) {
      const parsed = XV1.spaceMarkdown && typeof XV1.spaceMarkdown.parseFrontmatter === "function"
        ? XV1.spaceMarkdown.parseFrontmatter(text)
        : { body: String(text || "") };
      const out = [];
      let inFence = false;
      for (const raw of parsed.body.split(/\r?\n/)) {
        if (/^\s*(?:`{3,}|~{3,})/.test(raw)) { inFence = !inFence; continue; }
        if (inFence) continue;
        const m = /^(#{1,4})\s+(.+?)(?:\s+#+\s*)?$/.exec(raw.trim());
        if (m) out.push({ level: m[1].length, text: m[2], pos: null });
      }
      return out;
    }

    /** 渲染标题下方的单行紧凑元信息条（不压低首屏正文）。 */
    function renderMetaStrip(file, verObj, isText, versions) {
      const strip = el(doc, "div", "xv1-sp-meta-strip");
      strip.setAttribute("data-role", "file-meta-strip");
      const oldest = versions.length ? versions[versions.length - 1] : null;
      const latest = versions.length ? versions[0] : null;
      const createdText = safeFormatDateTime(st, file.created_at || (oldest && oldest.created_at) || null);
      const updatedText = safeFormatDateTime(st, file.updated_at || (latest && latest.created_at) || (verObj && verObj.created_at) || null);
      const parts = [];
      if (createdText) parts.push(st.t("space_file_meta_created", { time: createdText }));
      if (updatedText && updatedText !== createdText) parts.push(st.t("space_file_meta_updated", { time: updatedText }));
      parts.push(formatSize(verObj.size || file.size));
      if (isText) {
        const bodyText = st.draftText !== null ? st.draftText : (st.fileText || "");
        if (bodyText && XV1.spaceMarkdown && typeof XV1.spaceMarkdown.computeStats === "function") {
          const stats = XV1.spaceMarkdown.computeStats(bodyText);
          if (stats.words > 0) parts.push(st.t("space_file_stats_words", { words: stats.words }));
          if (stats.readingMinutes > 0) parts.push(st.t("space_file_stats_read", { minutes: stats.readingMinutes }));
        }
      }
      strip.appendChild(el(doc, "span", "xv1-sp-meta-text", parts.join(" · ")));

      // 若 Frontmatter 含 tags / status，以轻量胶囊展示在同一行
      const fmSrc = st.draftText !== null ? st.draftText : (st.fileText || "");
      if (isText && fmSrc && XV1.spaceMarkdown && typeof XV1.spaceMarkdown.parseFrontmatter === "function") {
        const fm = XV1.spaceMarkdown.parseFrontmatter(fmSrc);
        const tagProp = fm.properties.find(p => /^(tags|status|category)$/i.test(p.key));
        if (tagProp && tagProp.value) {
          const chips = el(doc, "div", "xv1-sp-meta-tags");
          for (const item of tagProp.value.split(",").map(x => x.trim()).filter(Boolean).slice(0, 4)) {
            chips.appendChild(el(doc, "span", "xv1-sp-meta-tag", item));
          }
          strip.appendChild(chips);
        }
      }
      return strip;
    }

    /** 渲染右侧 AFFiNE 风格检视抽屉（属性 + 可编辑自定义属性 + 版本历史 + 目录大纲，不挤压正文首屏）。 */
    function renderFileInspector(file, ver, verObj, mime, isText, versions, isLatest, outlineHostRef, onPropsChanged) {
      const aside = el(doc, "aside", "xv1-sp-inspector");
      aside.setAttribute("data-role", "file-properties");

      const head = el(doc, "div", "xv1-sp-inspector-head");
      const tabWrap = el(doc, "div", "xv1-sp-inspector-tabs");
      for (const tabKey of ["props", "outline"]) {
        const tb = button(
          doc,
          "xv1-sp-inspector-tab" + (st.inspectorTab === tabKey ? " is-active" : ""),
          st.t("space_file_inspector_" + tabKey),
          "inspector-tab-" + tabKey,
        );
        tb.addEventListener("click", () => { st.inspectorTab = tabKey; renderBody(); });
        tabWrap.appendChild(tb);
      }
      const closeBtn = button(doc, "xv1-sp-props-toggle", "×", "collapse-file-properties");
      closeBtn.setAttribute("aria-label", st.t("space_file_props_collapse"));
      closeBtn.addEventListener("click", () => { st.showFileProps = false; renderBody(); });
      head.append(tabWrap, closeBtn);
      aside.appendChild(head);

      if (st.inspectorTab === "outline") {
        const outlineBox = el(doc, "div", "xv1-sp-outline");
        outlineBox.setAttribute("data-role", "file-outline");
        renderOutlineList(outlineBox, st.fileHeadings);
        outlineHostRef.node = outlineBox;
        aside.appendChild(outlineBox);
        return aside;
      }

      const grid = el(doc, "dl", "xv1-sp-prop-grid");
      const addRow = (labelText, valueNode, role, iconName) => {
        const dt = el(doc, "dt", "xv1-sp-prop-key");
        if (iconName) dt.appendChild(svgIcon(doc, iconName, "xv1-sp-prop-ico"));
        dt.appendChild(el(doc, "span", null, labelText));
        const dd = el(doc, "dd", "xv1-sp-prop-val");
        if (role) dd.setAttribute("data-prop", role);
        if (typeof valueNode === "string") dd.textContent = valueNode;
        else dd.appendChild(valueNode);
        grid.append(dt, dd);
      };

      const oldest = versions.length ? versions[versions.length - 1] : null;
      const latest = versions.length ? versions[0] : null;
      const createdIso = file.created_at || (oldest && oldest.created_at) || null;
      const updatedIso = file.updated_at || (latest && latest.created_at) || (verObj && verObj.created_at) || null;
      const createdText = safeFormatDateTime(st, createdIso) || "—";
      const updatedText = safeFormatDateTime(st, updatedIso) || "—";

      addRow(st.t("space_file_prop_created"), createdText, "created_at", "calendar");
      addRow(st.t("space_file_prop_updated"), updatedText, "updated_at", "clock");

      // 所属项目（可直接切换或跳转）
      const matterWrap = el(doc, "div", "xv1-sp-prop-inline");
      const mSel = el(doc, "select", "xv1-select xv1-sp-prop-select");
      mSel.setAttribute("data-role", "file-matter-select");
      const noneOpt = el(doc, "option", null, st.t("space_no_matter"));
      noneOpt.value = "";
      mSel.appendChild(noneOpt);
      for (const m of st.data.matters) {
        const o = el(doc, "option", null, m.title);
        o.value = m.id;
        if (m.id === file.matter_id) o.selected = true;
        mSel.appendChild(o);
      }
      mSel.addEventListener("change", () => {
        const nextMatter = mSel.value || null;
        mSel.disabled = true;
        report((async () => {
          try {
            await runCommand(st, "vault.move_file", { file_id: file.id, matter_id: nextMatter }, false);
            await loadAllData(st);
            if (st.alive) renderBody();
          } catch (err) {
            if (st.alive) { st.fileLoadError = errorText(st, err); renderBody(); }
          }
        })());
      });
      matterWrap.appendChild(mSel);
      const curMatter = st.data.matters.find(m => m.id === file.matter_id);
      if (curMatter) {
        const jumpBtn = button(doc, "xv1-sp-prop-link", st.t("space_file_open_matter"));
        jumpBtn.addEventListener("click", () => jumpTo("matters", curMatter.id));
        matterWrap.appendChild(jumpBtn);
      }
      addRow(st.t("space_file_prop_matter"), matterWrap, "matter", "folder");

      // 项目下相对文件夹（可随时调整归属目录）
      const folderForm = el(doc, "form", "xv1-sp-folder-move");
      const folderEdit = el(doc, "input", "xv1-input xv1-sp-folder-input");
      folderEdit.type = "text";
      folderEdit.value = String(file.folder || "");
      folderEdit.setAttribute("data-role", "file-folder-input");
      folderEdit.setAttribute("placeholder", st.t("space_file_folder"));
      const folderSave = el(doc, "button", "xv1-button xv1-button--quiet", st.t("space_file_move_save"));
      folderSave.type = "submit";
      folderSave.setAttribute("data-role", "file-folder-save");
      folderForm.append(folderEdit, folderSave);
      folderForm.addEventListener("submit", ev => {
        ev.preventDefault();
        const nextFolder = folderEdit.value.trim();
        if (nextFolder === String(file.folder || "")) return;
        folderSave.disabled = true;
        report((async () => {
          try {
            await runCommand(st, "vault.move_file", {
              file_id: file.id,
              matter_id: file.matter_id || null,
              folder: nextFolder,
            }, false);
            await loadAllData(st);
            if (!st.alive) return;
            renderTabs();
            renderBody();
          } catch (err) {
            if (st.alive) { folderSave.disabled = false; st.fileLoadError = errorText(st, err); renderBody(); }
          }
        })());
      });
      addRow(st.t("space_file_folder"), folderForm, "folder", "folder");

      // 文件类型
      const typeLabel = friendlyMime(st, mime);
      addRow(st.t("space_file_prop_type"), typeLabel, "content_type", "doc");

      // 大小与字数统计
      const sizeParts = [formatSize(verObj.size || file.size)];
      const bodyText = st.draftText !== null ? st.draftText : (st.fileText || "");
      if (isText && bodyText && XV1.spaceMarkdown && typeof XV1.spaceMarkdown.computeStats === "function") {
        const stats = XV1.spaceMarkdown.computeStats(bodyText);
        if (stats.words > 0) sizeParts.push(st.t("space_file_stats_words", { words: stats.words }));
        if (stats.readingMinutes > 0) sizeParts.push(st.t("space_file_stats_read", { minutes: stats.readingMinutes }));
      }
      addRow(st.t("space_file_prop_size"), sizeParts.join(" · "), "size", "size");

      // 来源 / 创建与更新者
      const createdBy = file.created_by || (oldest && oldest.by) || null;
      const updatedBy = file.updated_by || (latest && latest.by) || (verObj && verObj.by) || null;
      if (createdBy || updatedBy) {
        const srcText = createdBy && updatedBy && createdBy !== updatedBy
          ? actorLabel(st, createdBy) + " / " + actorLabel(st, updatedBy)
          : actorLabel(st, createdBy || updatedBy);
        addRow(st.t("space_file_prop_source"), srcText, "source", "user");
      }

      // 数据标签
      const lblText = formatFileLabel(st, file.label);
      if (lblText) addRow(st.t("space_file_prop_label"), lblText, "label", "shield");

      aside.appendChild(grid);

      // 自定义 Frontmatter 属性区（支持原位增、改、删并无损写回 YAML）
      if (isText && XV1.spaceMarkdown && typeof XV1.spaceMarkdown.parseFrontmatter === "function") {
        const customSec = el(doc, "div", "xv1-sp-inspector-sec");
        customSec.setAttribute("data-role", "file-custom-props");
        const cHead = el(doc, "div", "xv1-sp-inspector-sec-head");
        cHead.appendChild(el(doc, "span", "xv1-sp-props-title", st.t("space_file_custom_props")));
        if (isLatest) {
          const addBtn = button(doc, "xv1-sp-prop-link", st.t("space_file_prop_add"), "add-custom-prop");
          addBtn.addEventListener("click", () => {
            st.addingCustomProp = !st.addingCustomProp;
            renderCustomPropsBody();
          });
          cHead.appendChild(addBtn);
        }
        customSec.appendChild(cHead);
        const cBody = el(doc, "div", "xv1-sp-custom-props-body");
        customSec.appendChild(cBody);

        function readProps() {
          const curSrc = st.wysiwygHandle
            ? st.wysiwygHandle.getMarkdown()
            : (st.draftText !== null ? st.draftText : (st.fileText || ""));
          return XV1.spaceMarkdown.parseFrontmatter(curSrc).properties.map(p => ({ key: p.key, value: p.value }));
        }

        function commitProps(nextProps) {
          if (st.wysiwygHandle && typeof st.wysiwygHandle.setFrontmatterProperties === "function") {
            st.draftText = st.wysiwygHandle.setFrontmatterProperties(nextProps);
          } else {
            const curSrc = st.draftText !== null ? st.draftText : (st.fileText || "");
            st.draftText = XV1.spaceMarkdown.applyFrontmatter(curSrc, nextProps);
          }
          if (typeof onPropsChanged === "function") onPropsChanged();
        }

        function renderCustomPropsBody() {
          cBody.replaceChildren();
          const props = readProps();
          if (props.length) {
            const list = el(doc, "div", "xv1-sp-cprop-list");
            props.forEach((prop, idx) => {
              const row = el(doc, "div", "xv1-sp-cprop-row");
              const keyEl = el(doc, "span", "xv1-sp-prop-key xv1-sp-cprop-key", prop.key);
              if (isLatest) {
                const valWrap = el(doc, "div", "xv1-sp-cprop-edit");
                const valIn = el(doc, "input", "xv1-input xv1-sp-cprop-input");
                valIn.type = "text";
                valIn.value = prop.value || "";
                valIn.setAttribute("data-prop", "fm-" + prop.key);
                valIn.setAttribute("placeholder", st.t("space_file_prop_val_placeholder"));
                valIn.addEventListener("change", () => {
                  const latestProps = readProps();
                  if (latestProps[idx]) latestProps[idx].value = valIn.value.trim();
                  commitProps(latestProps);
                });
                const delBtn = button(doc, "xv1-sp-cprop-del", "×", "del-prop-" + prop.key);
                delBtn.setAttribute("title", st.t("space_file_prop_delete"));
                delBtn.setAttribute("aria-label", st.t("space_file_prop_delete"));
                delBtn.addEventListener("click", () => {
                  const latestProps = readProps().filter((_, i) => i !== idx);
                  commitProps(latestProps);
                  renderCustomPropsBody();
                });
                valWrap.append(valIn, delBtn);
                row.append(keyEl, valWrap);
              } else {
                const valSpan = el(doc, "span", "xv1-sp-prop-val", prop.value || "—");
                valSpan.setAttribute("data-prop", "fm-" + prop.key);
                row.append(keyEl, valSpan);
              }
              list.appendChild(row);
            });
            cBody.appendChild(list);
          }

          if (isLatest && st.addingCustomProp) {
            const form = el(doc, "form", "xv1-sp-cprop-form");
            form.setAttribute("data-role", "custom-prop-form");
            const kIn = el(doc, "input", "xv1-input xv1-sp-cprop-input");
            kIn.type = "text";
            kIn.required = true;
            kIn.setAttribute("data-role", "custom-prop-key");
            kIn.setAttribute("placeholder", st.t("space_file_prop_key_placeholder"));
            const vIn = el(doc, "input", "xv1-input xv1-sp-cprop-input");
            vIn.type = "text";
            vIn.setAttribute("data-role", "custom-prop-val");
            vIn.setAttribute("placeholder", st.t("space_file_prop_val_placeholder"));
            const fActs = el(doc, "div", "xv1-sp-prop-inline");
            const ok = el(doc, "button", "xv1-button xv1-button--primary xv1-sp-btn-xs", st.t("space_save"));
            ok.type = "submit";
            const cancel = button(doc, "xv1-button xv1-button--quiet xv1-sp-btn-xs", st.t("space_cancel"));
            cancel.addEventListener("click", () => { st.addingCustomProp = false; renderCustomPropsBody(); });
            fActs.append(ok, cancel);
            form.append(kIn, vIn, fActs);
            form.addEventListener("submit", ev => {
              ev.preventDefault();
              const k = kIn.value.trim();
              if (!k) return;
              const nextProps = readProps();
              const existing = nextProps.find(p => p.key === k);
              if (existing) existing.value = vIn.value.trim();
              else nextProps.push({ key: k, value: vIn.value.trim() });
              st.addingCustomProp = false;
              commitProps(nextProps);
              renderCustomPropsBody();
            });
            cBody.appendChild(form);
          }
        }

        renderCustomPropsBody();
        aside.appendChild(customSec);
      }

      // 版本历史（独立区块收纳在属性抽屉底部）
      const verSec = el(doc, "div", "xv1-sp-inspector-sec");
      verSec.setAttribute("data-role", "file-versions-section");
      const verHead = el(doc, "div", "xv1-sp-inspector-sec-head");
      verHead.appendChild(el(doc, "span", "xv1-sp-props-title", st.t("space_file_prop_versions")));
      verHead.appendChild(el(doc, "span", "xv1-muted xv1-sp-prop-hint", st.t("space_file_version_count", { count: versions.length })));
      verSec.appendChild(verHead);

      const verTop = el(doc, "div", "xv1-sp-prop-inline");
      const verSel = el(doc, "select", "xv1-select xv1-sp-prop-ver-select");
      verSel.setAttribute("data-role", "file-version-select");
      for (const v of versions) {
        const suffix = v.version === file.version ? " (" + st.t("space_latest") + ")" : "";
        const o = el(doc, "option", null, "v" + String(v.version) + suffix);
        o.value = String(v.version);
        if (v.version === ver) o.selected = true;
        verSel.appendChild(o);
      }
      verSel.addEventListener("change", () => {
        const nextVer = Number(verSel.value);
        if (nextVer === st.selectedFileVersion) return;
        verSel.value = String(st.selectedFileVersion || ver);
        guardDirty(() => {
          st.editingFile = false;
          clearDraftState();
          st.selectedFileVersion = nextVer;
          report(loadFileDetail(file, nextVer));
        });
      });
      verTop.appendChild(verSel);
      if (versions.length > 0) {
        const histBtn = button(
          doc,
          "xv1-sp-prop-link",
          st.t(st.showVersionHistory ? "space_file_version_history_hide" : "space_file_version_history_show"),
          "toggle-version-history",
        );
        histBtn.addEventListener("click", () => { st.showVersionHistory = !st.showVersionHistory; renderBody(); });
        verTop.appendChild(histBtn);
      }
      verSec.appendChild(verTop);

      if (st.showVersionHistory && versions.length) {
        const ul = el(doc, "ul", "xv1-sp-ver-list");
        ul.setAttribute("data-role", "file-version-list");
        for (const v of versions) {
          const li = el(doc, "li", "xv1-sp-ver-item" + (v.version === ver ? " is-active" : ""));
          const pickBtn = button(doc, "xv1-sp-ver-btn");
          const vHead = el(doc, "span", "xv1-sp-ver-badge", "v" + String(v.version) + (v.version === file.version ? " · " + st.t("space_latest") : ""));
          const vMetaParts = [];
          const vDate = safeFormatDateTime(st, v.created_at);
          if (vDate) vMetaParts.push(vDate);
          if (v.by) vMetaParts.push(actorLabel(st, v.by));
          vMetaParts.push(formatSize(v.size));
          pickBtn.append(vHead, el(doc, "span", "xv1-muted xv1-sp-ver-meta", vMetaParts.join(" · ")));
          pickBtn.addEventListener("click", () => {
            if (v.version === ver) return;
            guardDirty(() => {
              st.editingFile = false;
              clearDraftState();
              st.selectedFileVersion = v.version;
              report(loadFileDetail(file, v.version));
            });
          });
          li.appendChild(pickBtn);
          ul.appendChild(li);
        }
        verSec.appendChild(ul);
      }

      aside.appendChild(verSec);
      return aside;
    }

    /** 渲染目录大纲列表（点击平滑滚动到对应标题）。 */
    function renderOutlineList(container, headings) {
      container.replaceChildren();
      if (!headings || !headings.length) {
        container.appendChild(el(doc, "p", "xv1-muted xv1-sp-outline-empty", st.t("space_file_outline_empty")));
        return;
      }
      const ul = el(doc, "ul", "xv1-sp-outline-list");
      for (const h of headings) {
        const li = el(doc, "li", "xv1-sp-outline-item is-h" + String(h.level));
        const btn = button(doc, "xv1-sp-outline-btn", h.text);
        btn.addEventListener("click", () => {
          if (st.wysiwygHandle && typeof h.pos === "number") {
            st.wysiwygHandle.scrollToPos(h.pos);
          }
        });
        li.appendChild(btn);
        ul.appendChild(li);
      }
      container.appendChild(ul);
    }

    /** 渲染升级版 Markdown 编辑器（格式工具栏 + 源码/分栏/预览模式）。 */
    function renderMarkdownEditor(content, file, mime) {
      const form = el(doc, "form", "xv1-form xv1-sp-editor-form");

      const nameInput = el(doc, "input", "xv1-input xv1-sp-editor-title");
      nameInput.type = "text";
      nameInput.value = st.draftName !== null ? st.draftName : file.name;
      nameInput.setAttribute("placeholder", st.t("space_file_name_placeholder"));
      nameInput.addEventListener("input", () => { st.draftName = nameInput.value; });

      const area = el(doc, "textarea", "xv1-textarea xv1-sp-textarea");
      area.rows = 18;
      area.value = st.draftText !== null ? st.draftText : (st.fileText || "");
      area.setAttribute("data-role", "file-editor");
      area.setAttribute("placeholder", st.t("space_file_content_placeholder"));

      const previewPane = el(doc, "div", "xv1-sp-prose xv1-sp-editor-preview");
      previewPane.setAttribute("data-role", "file-editor-preview");

      function updatePreview() {
        const src = area.value || "";
        if (!src.trim()) {
          previewPane.replaceChildren(el(doc, "p", "xv1-muted", st.t("space_file_empty_preview")));
        } else {
          previewPane.replaceChildren(renderMarkdown(doc, src, st, jumpTo));
        }
      }

      area.addEventListener("input", () => {
        st.draftText = area.value;
        if (st.editorMode !== "write") updatePreview();
      });
      area.addEventListener("keydown", ev => {
        if (ev.key === "Tab") {
          ev.preventDefault();
          const start = area.selectionStart || 0;
          const end = area.selectionEnd || 0;
          area.value = area.value.slice(0, start) + "  " + area.value.slice(end);
          if (typeof area.setSelectionRange === "function") area.setSelectionRange(start + 2, start + 2);
          area.dispatchEvent(new root.Event("input", { bubbles: true }));
        }
      });

      // 格式工具栏与视图切换
      const bar = el(doc, "div", "xv1-sp-md-toolbar");
      const fmtGroup = el(doc, "div", "xv1-sp-md-fmt");
      const fmtItems = [
        ["h1", "H1", "space_editor_fmt_h1"],
        ["h2", "H2", "space_editor_fmt_h2"],
        ["h3", "H3", "space_editor_fmt_h3"],
        ["bold", "B", "space_editor_fmt_bold"],
        ["italic", "I", "space_editor_fmt_italic"],
        ["strike", "S", "space_editor_fmt_strike"],
        ["code", "</>", "space_editor_fmt_code"],
        ["ul", "•", "space_editor_fmt_ul"],
        ["ol", "1.", "space_editor_fmt_ol"],
        ["task", "☑", "space_editor_fmt_task"],
        ["quote", "❝", "space_editor_fmt_quote"],
        ["hr", "—", "space_editor_fmt_hr"],
        ["codeblock", "{}", "space_editor_fmt_codeblock"],
        ["table", "⊞", "space_editor_fmt_table"],
      ];
      for (const [act, glyph, tipKey] of fmtItems) {
        const b = button(doc, "xv1-sp-fmt-btn", glyph, "fmt-" + act);
        b.setAttribute("title", st.t(tipKey));
        b.setAttribute("aria-label", st.t(tipKey));
        b.addEventListener("click", () => {
          if (st.editorMode === "preview") { st.editorMode = "split"; renderBody(); return; }
          applyMarkdownFormat(area, act);
        });
        fmtGroup.appendChild(b);
      }

      const modeGroup = el(doc, "div", "xv1-sp-md-modes");
      for (const m of ["write", "split", "preview"]) {
        const mb = button(
          doc,
          "xv1-sp-mode-btn" + (st.editorMode === m ? " is-active" : ""),
          st.t("space_editor_mode_" + m),
          "editor-mode-" + m,
        );
        mb.addEventListener("click", () => {
          st.draftName = nameInput.value;
          st.draftText = area.value;
          st.editorMode = m;
          renderBody();
        });
        modeGroup.appendChild(mb);
      }
      bar.append(fmtGroup, modeGroup);

      const panes = el(doc, "div", "xv1-sp-editor-panes is-" + st.editorMode);
      if (st.editorMode === "write") {
        panes.appendChild(area);
      } else if (st.editorMode === "preview") {
        updatePreview();
        panes.appendChild(previewPane);
      } else {
        updatePreview();
        panes.append(area, previewPane);
      }

      const status = el(doc, "p", "xv1-muted");
      const actions = el(doc, "div", "xv1-sp-actions");
      const saveBtn = el(doc, "button", "xv1-button xv1-button--primary", st.t("space_save_new_version"));
      saveBtn.type = "submit";
      const cancelBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_cancel"));
      cancelBtn.addEventListener("click", () => {
        st.editingFile = false;
        st.draftName = null;
        st.draftText = null;
        renderBody();
      });
      actions.append(saveBtn, cancelBtn, status);

      form.append(nameInput, bar, panes, actions);
      form.addEventListener("submit", ev => {
        ev.preventDefault();
        saveBtn.disabled = true;
        status.textContent = st.t("space_saving");
        const fd = new root.FormData();
        const nextName = (nameInput.value || "").trim() || file.name;
        const bodyText = st.editorMode === "preview" ? (st.draftText !== null ? st.draftText : (st.fileText || "")) : area.value;
        fd.append("file_id", file.id);
        fd.append("name", nextName);
        const filename = /\.[a-z0-9]+$/i.test(nextName) ? nextName : nextName + ".md";
        fd.append("file", makeTextFile(bodyText, filename, mime || "text/markdown"), filename);
        report((async () => {
          try {
            const res = await runCommand(st, "vault.replace_file", fd, true);
            await loadAllData(st);
            if (!st.alive) return;
            const updated = st.data.files.find(f => f.id === file.id);
            const nextVer = (res && res.data && res.data.version) || (updated && updated.version) || file.version + 1;
            st.editingFile = false;
            st.draftName = null;
            st.draftText = null;
            st.selectedFileVersion = nextVer;
            renderTabs();
            if (updated) await loadFileDetail(updated, nextVer);
          } catch (err) {
            if (!st.alive) return;
            saveBtn.disabled = false;
            status.textContent = errorText(st, err);
          }
        })());
      });
      content.appendChild(form);
    }

    function renderFileViewer(main, file) {
      destroyWysiwyg();
      const ver = st.selectedFileVersion || file.version;
      const isLatest = ver === file.version;
      const versions = st.fileVersions.length
        ? st.fileVersions
        : [{
          version: file.version,
          name: file.name,
          size: file.size,
          content_type: file.content_type,
          created_at: file.updated_at || file.created_at || null,
          by: file.updated_by || file.created_by || null,
        }];
      const verObj = versions.find(v => v.version === ver) || file;
      const mime = String(verObj.content_type || file.content_type || "");
      const isText = TEXT_MIME.test(mime);
      const isImage = IMAGE_MIME.test(mime);
      const matter = st.data.matters.find(m => m.id === file.matter_id) || null;
      const hasWysiwyg = Boolean(st.editorMod && typeof st.editorMod.mountEditor === "function");

      // AFFiNE 48px 极简顶栏：左侧面包屑（项目 / 文档名）+ 保存态，右侧紧凑图标操作
      const toolbar = el(doc, "div", "xv1-sp-toolbar");
      const meta = el(doc, "div", "xv1-sp-toolbar-meta");
      const crumb = el(doc, "div", "xv1-sp-breadcrumb");
      if (matter) {
        const mBtn = button(doc, "xv1-sp-crumb-btn");
        mBtn.append(svgIcon(doc, "folder"), el(doc, "span", null, matter.title));
        mBtn.addEventListener("click", () => jumpTo("matters", matter.id));
        crumb.append(mBtn, el(doc, "span", "xv1-sp-crumb-sep", "/"));
      }
      const docCrumb = el(doc, "span", "xv1-sp-crumb-cur");
      docCrumb.append(svgIcon(doc, "doc"), el(doc, "span", "xv1-sp-crumb-name", file.name));
      crumb.appendChild(docCrumb);
      meta.appendChild(crumb);

      const saveStateEl = el(doc, "span", "xv1-sp-save-state");
      saveStateEl.setAttribute("data-role", "doc-save-state");
      if (st.wysiwygSaving) saveStateEl.textContent = st.t("space_saving");
      else if (st.wysiwygDirty) saveStateEl.textContent = st.t("space_file_unsaved");
      else if (st.wysiwygSavedNotice) saveStateEl.textContent = st.t("space_file_saved");
      meta.appendChild(saveStateEl);

      const ctrls = el(doc, "div", "xv1-sp-toolbar-actions");

      const saveDocBtn = button(doc, "xv1-button xv1-button--primary", st.t("space_save"), "save-doc");
      saveDocBtn.hidden = !(isText && isLatest && !st.editingFile && st.wysiwygDirty);
      const performWysiwygSave = afterSave => {
        if (st.wysiwygSaving || !isLatest || !isText) return;
        st.wysiwygSaving = true;
        saveDocBtn.disabled = true;
        saveStateEl.textContent = st.t("space_saving");
        const nextName = (st.draftName !== null ? st.draftName : file.name).trim() || file.name;
        const bodyText = st.wysiwygHandle ? st.wysiwygHandle.getMarkdown() : (st.draftText !== null ? st.draftText : (st.fileText || ""));
        const fd = new root.FormData();
        fd.append("file_id", file.id);
        fd.append("name", nextName);
        const filename = /\.[a-z0-9]+$/i.test(nextName) ? nextName : nextName + ".md";
        fd.append("file", makeTextFile(bodyText, filename, mime || "text/markdown"), filename);
        report((async () => {
          try {
            const res = await runCommand(st, "vault.replace_file", fd, true);
            await loadAllData(st);
            if (!st.alive) return;
            const updated = st.data.files.find(f => f.id === file.id);
            const nextVer = (res && res.data && res.data.version) || (updated && updated.version) || file.version + 1;
            st.wysiwygSaving = false;
            clearDraftState();
            st.wysiwygSavedNotice = true;
            st.selectedFileVersion = nextVer;
            renderTabs();
            if (typeof afterSave === "function") {
              afterSave();
            } else if (updated) {
              await loadFileDetail(updated, nextVer);
            }
          } catch (err) {
            if (!st.alive) return;
            st.wysiwygSaving = false;
            saveDocBtn.disabled = false;
            saveStateEl.textContent = errorText(st, err);
          }
        })());
      };
      st.currentSaveFn = performWysiwygSave;
      saveDocBtn.addEventListener("click", () => performWysiwygSave());
      ctrls.appendChild(saveDocBtn);

      if (isText && isLatest) {
        const toggleLabel = hasWysiwyg
          ? st.t(st.editingFile ? "space_file_wysiwyg_mode" : "space_file_source_mode")
          : st.t(st.editingFile ? "space_preview" : "space_edit");
        const editBtn = button(
          doc,
          hasWysiwyg ? "xv1-sp-tool-btn" : "xv1-button xv1-button--primary",
          null,
          "toggle-edit",
        );
        editBtn.append(svgIcon(doc, "code"), el(doc, "span", null, toggleLabel));
        editBtn.addEventListener("click", () => {
          if (!st.editingFile && st.wysiwygHandle) {
            st.draftText = st.wysiwygHandle.getMarkdown();
          }
          st.editingFile = !st.editingFile;
          renderBody();
        });
        ctrls.appendChild(editBtn);
      }

      const propsBtn = button(
        doc,
        "xv1-sp-tool-btn" + (st.showFileProps ? " is-active" : ""),
        null,
        "toggle-file-properties",
      );
      propsBtn.append(svgIcon(doc, "info"), el(doc, "span", null, st.t("space_file_props_toggle")));
      propsBtn.setAttribute("aria-expanded", st.showFileProps ? "true" : "false");
      propsBtn.addEventListener("click", () => { st.showFileProps = !st.showFileProps; renderBody(); });
      ctrls.appendChild(propsBtn);

      const dl = el(doc, "a", "xv1-sp-tool-btn");
      dl.append(svgIcon(doc, "download"), el(doc, "span", null, st.t("space_download")));
      dl.setAttribute("href", "/v2/files/" + encodeURIComponent(file.id) + "?version=" + encodeURIComponent(String(ver)));
      dl.setAttribute("download", file.name);
      ctrls.appendChild(dl);

      toolbar.append(meta, ctrls);
      main.appendChild(toolbar);

      // 未保存离开确认横幅挂载点
      const guardHost = el(doc, "div", "xv1-sp-guard-host");
      guardHost.hidden = true;
      st.guardHostEl = guardHost;
      renderUnsavedGuard(guardHost);
      main.appendChild(guardHost);

      // 仅在预览旧历史版本时给出明确横幅提示并提供“回到最新”与“恢复此版本”
      if (!isLatest) {
        const banner = el(doc, "div", "xv1-sp-history-banner");
        banner.setAttribute("data-role", "file-history-banner");
        const vDate = safeFormatDateTime(st, verObj.created_at);
        const msg = st.t("space_file_viewing_history", { version: ver }) + (vDate ? " · " + vDate : "");
        const bActs = el(doc, "div", "xv1-sp-history-actions");
        const backBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_file_back_latest"), "back-to-latest");
        backBtn.addEventListener("click", () => {
          st.editingFile = false;
          st.wysiwygDirty = false;
          st.selectedFileVersion = file.version;
          report(loadFileDetail(file, file.version));
        });
        const restoreBtn = button(doc, "xv1-button xv1-button--primary", st.t("space_restore_version"), "restore-version");
        restoreBtn.addEventListener("click", () => {
          restoreBtn.disabled = true;
          report((async () => {
            try {
              const res = await runCommand(st, "vault.restore_version", { file_id: file.id, version: ver }, false);
              await loadAllData(st);
              if (!st.alive) return;
              const updated = st.data.files.find(f => f.id === file.id);
              const nextVer = (res && res.data && res.data.version) || (updated && updated.version) || file.version;
              st.selectedFileVersion = nextVer;
              if (updated) await loadFileDetail(updated, nextVer);
            } catch (err) {
              if (st.alive) { st.fileLoadError = errorText(st, err); renderBody(); }
            }
          })());
        });
        bActs.append(backBtn, restoreBtn);
        banner.append(el(doc, "span", null, msg), bActs);
        main.appendChild(banner);
      }

      // 主画布 + 右侧 AFFiNE 属性/目录抽屉双栏布局
      const shell = el(doc, "div", "xv1-sp-doc-shell" + (st.showFileProps && !st.editingFile ? " has-inspector" : ""));
      const canvas = el(doc, "div", "xv1-sp-canvas");
      const content = el(doc, "div", "xv1-sp-doc");
      content.setAttribute("data-role", "file-viewer");

      const markDirty = () => {
        st.wysiwygDirty = true;
        st.wysiwygSavedNotice = false;
        saveStateEl.textContent = st.t("space_file_unsaved");
        if (isText && isLatest && !st.editingFile) {
          saveDocBtn.hidden = false;
        }
      };

      const metaStripHost = el(doc, "div", "xv1-sp-meta-host");
      const refreshMetaStrip = () => {
        metaStripHost.replaceChildren(renderMetaStrip(file, verObj, isText, versions));
      };

      if (!st.editingFile) {
        if (isText && isLatest && hasWysiwyg) {
          const titleIn = el(doc, "input", "xv1-sp-page-title");
          titleIn.type = "text";
          titleIn.value = st.draftName !== null ? st.draftName : file.name;
          titleIn.setAttribute("data-role", "doc-title-input");
          titleIn.setAttribute("placeholder", st.t("space_file_name_placeholder"));
          titleIn.addEventListener("input", () => {
            st.draftName = titleIn.value;
            markDirty();
          });
          titleIn.addEventListener("keydown", ev => {
            if (ev.key === "Enter") {
              ev.preventDefault();
              if (st.wysiwygHandle) st.wysiwygHandle.focus();
            } else if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "s") {
              ev.preventDefault();
              performWysiwygSave();
            }
          });
          content.appendChild(titleIn);
        } else {
          content.appendChild(el(doc, "h1", "xv1-sp-page-title", file.name));
        }
        refreshMetaStrip();
        content.appendChild(metaStripHost);
      }

      const outlineHostRef = { node: null };

      const linkedDocEnt = st.data.entities.find(e => e.kind === "document" && e.file_ref === file.id);
      if (linkedDocEnt) {
        const docAssertions = st.data.assertions.filter(a => a.subject === linkedDocEnt.id);
        const attrRow = el(doc, "div", "xv1-sp-doc-attrs");
        attrRow.appendChild(el(doc, "span", "xv1-muted", st.t("space_doc_attributes") + ":"));
        for (const a of docAssertions) {
          attrRow.appendChild(el(doc, "span", "xv1-sp-pill", (a.predicate_text || a.predicate) + ": " + String(a.value || "")));
        }
        const entBtn = button(doc, "xv1-sp-pill", linkedDocEnt.name);
        entBtn.addEventListener("click", () => jumpTo("people", linkedDocEnt.id));
        attrRow.appendChild(entBtn);
        content.appendChild(attrRow);
      }

      if (st.fileLoading) {
        content.appendChild(el(doc, "p", "xv1-muted", st.t("loading")));
      } else if (st.fileLoadError) {
        content.appendChild(el(doc, "p", "xv1-error", st.fileLoadError));
      } else if (st.editingFile && isText) {
        renderMarkdownEditor(content, file, mime);
      } else if (isText && hasWysiwyg) {
        const editorHost = el(doc, "div", "xv1-sp-wysiwyg-host");
        content.appendChild(editorHost);
        const initialMd = st.draftText !== null ? st.draftText : (st.fileText || "");
        st.fileHeadings = extractMarkdownHeadings(initialMd);
        st.wysiwygHandle = st.editorMod.mountEditor(editorHost, {
          markdown: initialMd,
          editable: isLatest,
          entities: st.data.entities,
          matters: st.data.matters,
          labels: editorLabels(),
          onJump: jumpTo,
          onChange(nextMd) {
            st.draftText = nextMd;
            markDirty();
          },
          onHeadings(headings) {
            st.fileHeadings = headings;
            if (outlineHostRef.node) renderOutlineList(outlineHostRef.node, headings);
          },
          onSave: performWysiwygSave,
        });
      } else if (isText) {
        st.fileHeadings = extractMarkdownHeadings(st.fileText || "");
        const prose = el(doc, "div", "xv1-sp-prose");
        prose.appendChild(renderMarkdown(doc, st.fileText || "", st, jumpTo));
        content.appendChild(prose);
      } else if (isImage) {
        st.fileHeadings = [];
        const img = el(doc, "img", "xv1-sp-img");
        img.setAttribute("src", "/v2/files/" + encodeURIComponent(file.id) + "?version=" + encodeURIComponent(String(ver)));
        img.setAttribute("alt", file.name);
        content.appendChild(img);
      } else {
        st.fileHeadings = [];
        const box = el(doc, "div", "xv1-card xv1-sp-binary");
        box.append(
          el(doc, "p", "xv1-muted", st.t("space_binary_preview_hint")),
          dl.cloneNode(true),
        );
        content.appendChild(box);
      }

      canvas.appendChild(content);
      shell.appendChild(canvas);
      if (st.showFileProps && !st.editingFile) {
        shell.appendChild(renderFileInspector(file, ver, verObj, mime, isText, versions, isLatest, outlineHostRef, () => {
          markDirty();
          refreshMetaStrip();
        }));
      }
      main.appendChild(shell);
    }

    // ---- TAB: 项目 / 事项聚合 ----
    function renderMattersTab() {
      const split = el(doc, "div", "xv1-sp-split");
      const aside = el(doc, "aside", "xv1-sp-aside");

      const newForm = el(doc, "form", "xv1-sp-inline-form");
      const titleIn = el(doc, "input", "xv1-input");
      titleIn.type = "text";
      titleIn.required = true;
      titleIn.setAttribute("placeholder", st.t("space_matter_new_placeholder"));
      const addBtn = el(doc, "button", "xv1-button xv1-button--primary", "+");
      addBtn.type = "submit";
      newForm.append(titleIn, addBtn);
      newForm.addEventListener("submit", ev => {
        ev.preventDefault();
        const title = titleIn.value.trim();
        if (!title) return;
        addBtn.disabled = true;
        report((async () => {
          try {
            const res = await runCommand(st, "agenda.create_matter", { title, description: "" }, false);
            await loadAllData(st);
            if (!st.alive) return;
            titleIn.value = "";
            addBtn.disabled = false;
            if (res && res.data && res.data.id) st.selectedMatterId = res.data.id;
            renderTabs();
            renderBody();
          } catch (err) {
            if (st.alive) { addBtn.disabled = false; st.statusText = errorText(st, err); renderBody(); }
          }
        })());
      });
      aside.appendChild(newForm);

      const mFilters = el(doc, "div", "xv1-sp-chips xv1-sp-aside-chips");
      for (const mk of ["active", "completed", "archived", "all"]) {
        const fb = button(doc, "xv1-sp-pill" + (st.matterFilter === mk ? " is-active" : ""), st.t("space_matter_filter_" + mk));
        fb.setAttribute("data-matter-filter", mk);
        fb.addEventListener("click", () => {
          st.matterFilter = mk;
          st.confirmDeleteMatterId = null;
          st.editingMatterId = null;
          st.editingMatterField = null;
          renderBody();
        });
        mFilters.appendChild(fb);
      }
      aside.appendChild(mFilters);

      const visible = st.data.matters.filter(m => {
        const mStatus = m.status || "active";
        if (st.matterFilter !== "all" && mStatus !== st.matterFilter) return false;
        if (st.search && !(String(m.title || "") + " " + String(m.description || "")).toLowerCase().includes(st.search)) return false;
        return true;
      });
      const startEditMatter = (matterId, field) => {
        st.selectedMatterId = matterId;
        st.confirmDeleteMatterId = null;
        st.editingMatterId = matterId;
        st.editingMatterField = field;
        st.statusText = "";
        renderBody();
      };
      const list = el(doc, "ul", "xv1-sp-list");
      for (const m of visible) {
        const openTodos = st.data.todos.filter(x => x.matter_id === m.id && x.status !== "done").length;
        const fCount = st.data.files.filter(x => x.matter_id === m.id).length;
        const mStatus = m.status || "active";
        const li = el(doc, "li");
        const btn = button(doc, "xv1-sp-list-btn" + (m.id === st.selectedMatterId ? " is-active" : "") + (mStatus === "archived" ? " is-inactive" : ""));
        btn.setAttribute("data-matter-id", m.id);
        const metaText = st.t("space_matter_counts", { todos: openTodos, files: fCount })
          + (mStatus !== "active" ? " · " + st.t("space_matter_status_" + mStatus) : "");
        btn.append(
          el(doc, "span", "xv1-sp-list-name", m.title),
          el(doc, "span", "xv1-sp-list-meta", metaText),
        );
        btn.addEventListener("click", () => {
          if (st.selectedMatterId === m.id && !st.confirmDeleteMatterId && !st.editingMatterId) return;
          st.selectedMatterId = m.id;
          st.confirmDeleteMatterId = null;
          st.editingMatterId = null;
          st.editingMatterField = null;
          renderBody();
        });
        btn.addEventListener("dblclick", () => startEditMatter(m.id, "title"));
        li.appendChild(btn);
        list.appendChild(li);
      }
      aside.appendChild(list);

      const main = el(doc, "div", "xv1-sp-main xv1-sp-pad");
      let pendingFocus = null;
      const m = visible.find(x => x.id === st.selectedMatterId) || visible[0] || null;
      if (m) st.selectedMatterId = m.id;
      if (!m) {
        main.appendChild(el(doc, "p", "xv1-muted", st.t("space_matters_empty")));
      } else {
        const mStatus = m.status || "active";
        const head = el(doc, "div", "xv1-sp-detail-head");
        const headLeft = el(doc, "div", "xv1-sp-detail-title-wrap");

        if (st.editingMatterId === m.id && st.editingMatterField === "title") {
          const titleInput = el(doc, "input", "xv1-input xv1-sp-inline-title-input");
          titleInput.type = "text";
          titleInput.maxLength = 500;
          titleInput.value = m.title || "";
          titleInput.setAttribute("data-role", "matter-title-input");
          titleInput.setAttribute("aria-label", st.t("space_matter_edit_title_hint"));
          let finished = false;
          const cancelTitle = () => {
            if (finished) return;
            finished = true;
            if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
            renderBody();
          };
          const commitTitle = () => {
            if (finished) return;
            finished = true;
            const nextTitle = titleInput.value.trim();
            if (!nextTitle || nextTitle === String(m.title || "").trim()) {
              if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
              renderBody();
              return;
            }
            titleInput.disabled = true;
            report((async () => {
              try {
                await runCommand(st, "agenda.update_matter", { matter_id: m.id, title: nextTitle }, false);
                await loadAllData(st);
                if (!st.alive) return;
                st.statusText = "";
                if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
                renderTabs();
                renderBody();
              } catch (err) {
                if (st.alive) {
                  if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
                  st.statusText = errorText(st, err);
                  renderBody();
                }
              }
            })());
          };
          titleInput.addEventListener("keydown", ev => {
            if (ev.key === "Escape") { ev.preventDefault(); cancelTitle(); }
            else if (ev.key === "Enter" && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); commitTitle(); }
          });
          titleInput.addEventListener("blur", commitTitle);
          headLeft.appendChild(titleInput);
          pendingFocus = titleInput;
        } else {
          const titleEl = el(doc, "h2", "xv1-sp-doc-title xv1-sp-editable", m.title);
          titleEl.setAttribute("data-role", "matter-title");
          titleEl.setAttribute("title", st.t("space_matter_edit_title_hint"));
          if (mStatus !== "active") {
            titleEl.appendChild(el(doc, "span", "xv1-sp-badge-inactive", st.t("space_matter_status_" + mStatus)));
          }
          titleEl.addEventListener("dblclick", () => startEditMatter(m.id, "title"));
          headLeft.appendChild(titleEl);
        }

        if (st.editingMatterId === m.id && st.editingMatterField === "description") {
          const descInput = el(doc, "textarea", "xv1-textarea xv1-sp-inline-desc-input");
          descInput.maxLength = 20000;
          descInput.rows = Math.min(6, Math.max(2, String(m.description || "").split("\n").length));
          descInput.value = m.description || "";
          descInput.setAttribute("data-role", "matter-description-input");
          descInput.setAttribute("placeholder", st.t("space_matter_desc_placeholder"));
          descInput.setAttribute("aria-label", st.t("space_matter_edit_desc_hint"));
          let finished = false;
          const cancelDesc = () => {
            if (finished) return;
            finished = true;
            if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
            renderBody();
          };
          const commitDesc = () => {
            if (finished) return;
            finished = true;
            const nextDesc = descInput.value.trim();
            if (nextDesc === String(m.description || "").trim()) {
              if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
              renderBody();
              return;
            }
            descInput.disabled = true;
            report((async () => {
              try {
                await runCommand(st, "agenda.update_matter", { matter_id: m.id, description: nextDesc }, false);
                await loadAllData(st);
                if (!st.alive) return;
                st.statusText = "";
                if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
                renderTabs();
                renderBody();
              } catch (err) {
                if (st.alive) {
                  if (st.editingMatterId === m.id) { st.editingMatterId = null; st.editingMatterField = null; }
                  st.statusText = errorText(st, err);
                  renderBody();
                }
              }
            })());
          };
          descInput.addEventListener("keydown", ev => {
            if (ev.key === "Escape") { ev.preventDefault(); cancelDesc(); }
            else if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey) && !ev.isComposing && ev.keyCode !== 229) {
              ev.preventDefault();
              commitDesc();
            }
          });
          descInput.addEventListener("blur", commitDesc);
          headLeft.appendChild(descInput);
          pendingFocus = descInput;
        } else {
          const descEl = el(doc, "p", "xv1-muted xv1-sp-matter-desc xv1-sp-editable", m.description || st.t("space_no_description"));
          descEl.setAttribute("data-role", "matter-description");
          descEl.setAttribute("title", st.t("space_matter_edit_desc_hint"));
          descEl.addEventListener("dblclick", () => startEditMatter(m.id, "description"));
          headLeft.appendChild(descEl);
        }

        const headActions = el(doc, "div", "xv1-sp-detail-actions");
        const toggleArchBtn = button(
          doc, "xv1-button xv1-button--quiet",
          st.t(mStatus === "archived" ? "space_matter_reactivate" : "space_matter_archive"),
          "toggle-matter-archive",
        );
        toggleArchBtn.addEventListener("click", () => {
          toggleArchBtn.disabled = true;
          report((async () => {
            try {
              if (mStatus === "archived") {
                await runCommand(st, "agenda.update_matter", { matter_id: m.id, status: "active" }, false);
              } else {
                await runCommand(st, "agenda.archive_matter", { matter_id: m.id }, false);
              }
              await loadAllData(st);
              if (!st.alive) return;
              st.confirmDeleteMatterId = null;
              renderTabs();
              renderBody();
            } catch (err) {
              if (st.alive) { toggleArchBtn.disabled = false; st.statusText = errorText(st, err); renderBody(); }
            }
          })());
        });
        headActions.appendChild(toggleArchBtn);

        if (st.confirmDeleteMatterId === m.id) {
          const confirmBtn = button(doc, "xv1-button xv1-button--danger", st.t("space_matter_delete_confirm"), "confirm-delete-matter");
          confirmBtn.addEventListener("click", () => {
            confirmBtn.disabled = true;
            report((async () => {
              try {
                await runCommand(st, "agenda.delete_matter", { matter_id: m.id }, false);
                await loadAllData(st);
                if (!st.alive) return;
                st.confirmDeleteMatterId = null;
                st.selectedMatterId = null;
                renderTabs();
                renderBody();
              } catch (err) {
                if (st.alive) { confirmBtn.disabled = false; st.statusText = errorText(st, err); renderBody(); }
              }
            })());
          });
          const cancelBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_cancel"));
          cancelBtn.addEventListener("click", () => { st.confirmDeleteMatterId = null; renderBody(); });
          headActions.append(confirmBtn, cancelBtn);
        } else {
          const delBtn = button(doc, "xv1-button xv1-button--danger", st.t("space_matter_delete"), "delete-matter");
          delBtn.addEventListener("click", () => { st.confirmDeleteMatterId = m.id; renderBody(); });
          headActions.appendChild(delBtn);
        }

        const gBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_locate_in_graph"));
        gBtn.addEventListener("click", () => jumpTo("graph", m.id));
        headActions.appendChild(gBtn);
        head.append(headLeft, headActions);
        main.appendChild(head);
        if (st.statusText) main.appendChild(el(doc, "p", "xv1-error", st.statusText));

        const grid = el(doc, "div", "xv1-sp-grid-2");

        // 关联文件（有文件夹时按目录树分组展示，无文件夹保持平铺）
        const fCard = el(doc, "section", "xv1-card xv1-sp-card");
        const mFiles = st.data.files.filter(f => f.matter_id === m.id || (m.title && String(f.name || "").includes(m.title.replace(/\u9879\u76ee$/u, ""))));
        fCard.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_linked_files", { count: mFiles.length })));
        const mkFileRow = f => {
          const li = el(doc, "li");
          const b = button(doc, "xv1-sp-row-link");
          b.append(el(doc, "span", null, f.name), el(doc, "span", "xv1-muted xv1-sp-mono", "v" + String(f.version)));
          b.addEventListener("click", () => jumpTo("files", f.id));
          li.appendChild(b);
          return li;
        };
        if (!mFiles.length) {
          fCard.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        } else {
          const hasFolders = mFiles.some(f => Boolean(String(f.folder || "").trim()));
          if (!hasFolders) {
            const ul = el(doc, "ul", "xv1-sp-sublist");
            for (const f of mFiles) ul.appendChild(mkFileRow(f));
            fCard.appendChild(ul);
          } else {
            const groups = new Map();
            for (const f of mFiles) {
              const key = String(f.folder || "").trim();
              if (!groups.has(key)) groups.set(key, []);
              groups.get(key).push(f);
            }
            const tree = el(doc, "div", "xv1-sp-folder-tree");
            tree.setAttribute("data-role", "matter-folder-tree");
            const sortedKeys = [...groups.keys()].sort((a, b) => {
              if (!a) return 1;
              if (!b) return -1;
              return a.localeCompare(b);
            });
            for (const key of sortedKeys) {
              const details = el(doc, "details", "xv1-sp-folder-group");
              details.open = true;
              details.setAttribute("data-folder", key);
              const label = key || st.t("space_file_root_folder");
              const items = groups.get(key);
              details.appendChild(el(doc, "summary", "xv1-sp-folder-head", label + " (" + String(items.length) + ")"));
              const ul = el(doc, "ul", "xv1-sp-sublist");
              for (const f of items) ul.appendChild(mkFileRow(f));
              details.appendChild(ul);
              tree.appendChild(details);
            }
            fCard.appendChild(tree);
          }
        }

        // 关联待办（可直接勾选）
        const tCard = el(doc, "section", "xv1-card xv1-sp-card");
        const mTodos = st.data.todos.filter(x => x.matter_id === m.id);
        tCard.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_linked_todos", { count: mTodos.length })));
        if (!mTodos.length) tCard.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        else {
          const ul = el(doc, "ul", "xv1-sp-sublist");
          for (const td of mTodos) ul.appendChild(todoRow(td, false));
          tCard.appendChild(ul);
        }

        grid.append(fCard, tCard);
        main.appendChild(grid);

        // 关联组织与相关人物（按实体分类严格分开展示）
        const matterEntityIds = new Set(
          st.data.entities.filter(e => e.kind === "matter" && e.matter_ref === m.id).map(e => e.id),
        );
        const matchesMatter = e => {
          const hitDesc = (String(m.description || "") + " " + String(m.title || "")).includes(e.name);
          const hitAssert = st.data.assertions.some(
            a => a.subject === e.id && (String(a.value || "").includes(m.title) || matterEntityIds.has(a.value)),
          );
          return hitDesc || hitAssert;
        };

        const relOrgs = st.data.entities.filter(e => e.kind === "organization" && e.state !== "inactive" && matchesMatter(e));
        const relPeople = st.data.entities.filter(e => e.kind === "person" && e.state !== "inactive" && matchesMatter(e));
        const relGrid = el(doc, "div", "xv1-sp-grid-2");

        const oCard = el(doc, "section", "xv1-card xv1-sp-card");
        oCard.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_linked_organizations", { count: relOrgs.length })));
        if (!relOrgs.length) {
          oCard.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        } else {
          const chips = el(doc, "div", "xv1-sp-chips");
          for (const e of relOrgs) {
            const c = button(doc, "xv1-sp-pill", e.name);
            c.addEventListener("click", () => jumpTo("organizations", e.id));
            chips.appendChild(c);
          }
          oCard.appendChild(chips);
        }

        const pCard = el(doc, "section", "xv1-card xv1-sp-card");
        pCard.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_linked_people", { count: relPeople.length })));
        if (!relPeople.length) {
          pCard.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        } else {
          const chips = el(doc, "div", "xv1-sp-chips");
          for (const e of relPeople) {
            const c = button(doc, "xv1-sp-pill", e.name);
            c.addEventListener("click", () => jumpTo("people", e.id));
            chips.appendChild(c);
          }
          pCard.appendChild(chips);
        }
        relGrid.append(oCard, pCard);
        main.appendChild(relGrid);
      }

      split.append(aside, main);
      body.replaceChildren(split);
      if (pendingFocus) {
        if (typeof pendingFocus.focus === "function") pendingFocus.focus();
        if (typeof pendingFocus.select === "function") pendingFocus.select();
      }
    }

    /** 单条待办（带复选框直连 agenda.complete_todo / agenda.reopen_todo）。 */
    function todoRow(td, showMatter) {
      const li = el(doc, "li", "xv1-sp-todo-item" + (td.status === "done" ? " is-done" : ""));
      li.setAttribute("data-todo-id", td.id);
      const label = el(doc, "label", "xv1-sp-todo-label");
      const chk = el(doc, "input", "xv1-check");
      chk.type = "checkbox";
      chk.checked = td.status === "done";
      chk.addEventListener("change", () => {
        chk.disabled = true;
        report((async () => {
          try {
            await toggleTodo(st, td, chk.checked);
            if (st.alive) { renderTabs(); renderBody(); }
          } catch (err) {
            if (st.alive) { chk.disabled = false; chk.checked = !chk.checked; st.statusText = errorText(st, err); renderBody(); }
          }
        })());
      });
      const textBox = el(doc, "div", "xv1-sp-todo-text");
      textBox.appendChild(el(doc, "span", "xv1-sp-todo-title", td.title));
      if (td.description) textBox.appendChild(el(doc, "p", "xv1-muted xv1-sp-todo-desc", td.description));
      label.append(chk, textBox);
      li.appendChild(label);

      const right = el(doc, "div", "xv1-sp-todo-meta");
      if (showMatter && td.matter_id) {
        const mat = st.data.matters.find(m => m.id === td.matter_id);
        if (mat) {
          const mb = button(doc, "xv1-sp-pill", mat.title);
          mb.addEventListener("click", () => jumpTo("matters", mat.id));
          right.appendChild(mb);
        }
      }
      const due = td.due || td.due_at;
      if (due) {
        const overdue = td.status !== "done" && Date.parse(due) < Date.now();
        const dueNode = el(doc, "span", "xv1-sp-due" + (overdue ? " is-overdue" : ""), st.formatDateTime(due));
        right.appendChild(dueNode);
      }
      li.appendChild(right);
      return li;
    }

    // ---- TAB: 待办与提醒 ----
    function renderTodosTab() {
      const box = el(doc, "div", "xv1-sp-pad xv1-sp-narrow");

      // 快捷新建一行
      const form = el(doc, "form", "xv1-card xv1-sp-quick-todo");
      const titleIn = el(doc, "input", "xv1-input");
      titleIn.type = "text";
      titleIn.required = true;
      titleIn.setAttribute("data-role", "quick-todo-title");
      titleIn.setAttribute("placeholder", st.t("space_todo_new_placeholder"));

      const matSel = el(doc, "select", "xv1-select");
      const noneOpt = el(doc, "option", null, st.t("space_no_matter"));
      noneOpt.value = "";
      matSel.appendChild(noneOpt);
      for (const m of st.data.matters) {
        const o = el(doc, "option", null, m.title);
        o.value = m.id;
        matSel.appendChild(o);
      }

      const addBtn = el(doc, "button", "xv1-button xv1-button--primary", st.t("space_todo_add"));
      addBtn.type = "submit";
      form.append(titleIn, matSel, addBtn);
      form.addEventListener("submit", ev => {
        ev.preventDefault();
        const title = titleIn.value.trim();
        if (!title) return;
        addBtn.disabled = true;
        const payload = { title, description: "" };
        if (matSel.value) payload.matter_id = matSel.value;
        report((async () => {
          try {
            await runCommand(st, "agenda.create_todo", payload, false);
            await loadAllData(st);
            if (!st.alive) return;
            titleIn.value = "";
            addBtn.disabled = false;
            renderTabs();
            renderBody();
          } catch (err) {
            if (st.alive) { addBtn.disabled = false; st.statusText = errorText(st, err); renderBody(); }
          }
        })());
      });
      box.appendChild(form);

      if (st.statusText) box.appendChild(el(doc, "p", "xv1-error", st.statusText));

      const filters = el(doc, "div", "xv1-sp-chips");
      for (const f of ["all", "open", "overdue", "done"]) {
        const fb = button(doc, "xv1-sp-pill" + (st.todoFilter === f ? " is-active" : ""), st.t("space_todo_filter_" + f));
        fb.addEventListener("click", () => { st.todoFilter = f; renderBody(); });
        filters.appendChild(fb);
      }
      box.appendChild(filters);

      const items = st.data.todos.filter(td => {
        const due = td.due || td.due_at;
        const isOver = td.status !== "done" && due && Date.parse(due) < Date.now();
        if (st.todoFilter === "open" && td.status === "done") return false;
        if (st.todoFilter === "done" && td.status !== "done") return false;
        if (st.todoFilter === "overdue" && !isOver) return false;
        if (st.search && !(String(td.title || "") + " " + String(td.description || "")).toLowerCase().includes(st.search)) return false;
        return true;
      });

      const ul = el(doc, "ul", "xv1-sp-todo-list");
      ul.setAttribute("data-role", "space-todo-list");
      if (!items.length) box.appendChild(el(doc, "p", "xv1-muted", st.t("space_todos_empty")));
      else {
        for (const td of items) ul.appendChild(todoRow(td, true));
        box.appendChild(ul);
      }

      // 提醒区
      const remSec = el(doc, "section", "xv1-sp-rem-section");
      remSec.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_reminders_title")));
      if (!st.data.reminders.length) {
        remSec.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
      } else {
        const rul = el(doc, "ul", "xv1-sp-rem-list");
        for (const r of st.data.reminders) {
          const li = el(doc, "li", "xv1-card xv1-sp-rem-item");
          li.append(
            el(doc, "span", "xv1-sp-todo-title", r.title || r.text || ""),
            el(doc, "span", "xv1-muted xv1-sp-mono", (r.due_at ? st.formatDateTime(r.due_at) : "") + " · " + String(r.status || "")),
          );
          rul.appendChild(li);
        }
        remSec.appendChild(rul);
      }
      box.appendChild(remSec);
      body.replaceChildren(box);
    }

    /** 渲染「信息重新整理」内联面板（在当前条目下展开：自定义提示词 -> 预览勾选 -> 可撤回执行）。 */
    function renderReorganizePanel(main, targetEnt) {
      const card = el(doc, "section", "xv1-card xv1-sp-card xv1-sp-reorg");
      card.setAttribute("data-role", "reorganize-panel");

      const top = el(doc, "div", "xv1-sp-detail-head");
      const titleBox = el(doc, "div");
      titleBox.append(
        el(doc, "h3", "xv1-sp-card-title", st.t("space_reorganize_title")),
        el(doc, "p", "xv1-muted", st.t("space_reorganize_desc")),
      );
      const closeBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_cancel"), "close-reorganize");
      closeBtn.addEventListener("click", () => { st.reorgOpen = false; renderBody(); });
      top.append(titleBox, closeBtn);
      card.appendChild(top);

      const promptBox = el(doc, "textarea", "xv1-input xv1-sp-reorg-textarea");
      promptBox.setAttribute("data-role", "reorg-instruction");
      promptBox.setAttribute("placeholder", st.t("space_reorganize_placeholder"));
      promptBox.value = st.reorgInstruction;
      promptBox.addEventListener("input", () => { st.reorgInstruction = promptBox.value; });
      card.appendChild(promptBox);

      const bar = el(doc, "div", "xv1-sp-detail-actions");
      const planBtn = button(
        doc, "xv1-button xv1-button--primary",
        st.t(st.reorgLoading ? "space_reorganize_planning" : "space_reorganize_plan"),
        "reorg-plan-btn",
      );
      planBtn.disabled = st.reorgLoading || st.reorgApplying;
      planBtn.addEventListener("click", () => {
        st.reorgLoading = true;
        st.reorgError = "";
        st.reorgMessage = "";
        renderBody();
        const bodyPayload = { instruction: st.reorgInstruction };
        if (!st.reorgAll && targetEnt && targetEnt.id) bodyPayload.entity_id = targetEnt.id;
        report((async () => {
          try {
            const res = await st.api.post("/v2/memory/reorganize/plan", bodyPayload);
            if (!st.alive) return;
            st.reorgPlan = res || { summary: "", actions: [] };
            st.reorgSelected = {};
            const list = Array.isArray(st.reorgPlan.actions) ? st.reorgPlan.actions : [];
            for (let i = 0; i < list.length; i++) st.reorgSelected[i] = true;
            st.reorgLoading = false;
            renderBody();
          } catch (err) {
            if (!st.alive) return;
            st.reorgLoading = false;
            st.reorgError = errorText(st, err);
            renderBody();
          }
        })());
      });
      bar.appendChild(planBtn);

      const allLbl = el(doc, "label", "xv1-sp-toggle");
      const allChk = el(doc, "input", "xv1-check");
      allChk.type = "checkbox";
      allChk.checked = st.reorgAll;
      allChk.setAttribute("data-role", "reorg-all-toggle");
      allChk.addEventListener("change", () => { st.reorgAll = allChk.checked; });
      allLbl.append(allChk, el(doc, "span", null, st.t("space_reorganize_scope_all")));
      bar.appendChild(allLbl);

      if (st.reorgPlan && Array.isArray(st.reorgPlan.actions) && st.reorgPlan.actions.length) {
        const pickedIndices = st.reorgPlan.actions
          .map((_, i) => i)
          .filter(i => st.reorgSelected[i]);
        const applyBtn = button(
          doc, "xv1-button xv1-button--primary",
          st.t(st.reorgApplying ? "space_reorganize_applying" : "space_reorganize_apply", { count: pickedIndices.length }),
          "reorg-apply-btn",
        );
        applyBtn.disabled = st.reorgApplying || !pickedIndices.length;
        applyBtn.addEventListener("click", () => {
          const actions = pickedIndices.map(i => {
            const a = st.reorgPlan.actions[i];
            const clean = {};
            for (const k of ["kind", "entity_id", "new_kind", "new_name", "document_name", "matter_title", "folder", "attributes", "keep_id", "merge_id", "reason"]) {
              if (a[k] !== undefined && a[k] !== null) clean[k] = a[k];
            }
            return clean;
          });
          st.reorgApplying = true;
          st.reorgError = "";
          st.reorgMessage = "";
          renderBody();
          report((async () => {
            try {
              const res = await st.api.post("/v2/memory/reorganize/apply", { actions });
              await loadAllData(st);
              if (!st.alive) return;
              const okN = (res && Array.isArray(res.applied)) ? res.applied.length : 0;
              const failN = (res && Array.isArray(res.failed)) ? res.failed.length : 0;
              st.reorgApplying = false;
              st.reorgPlan = null;
              st.reorgSelected = {};
              st.reorgMessage = failN
                ? st.t("space_reorganize_done_partial", { applied: okN, failed: failN })
                : st.t("space_reorganize_done", { applied: okN });
              renderTabs();
              renderBody();
            } catch (err) {
              if (!st.alive) return;
              st.reorgApplying = false;
              st.reorgError = errorText(st, err);
              renderBody();
            }
          })());
        });
        bar.appendChild(applyBtn);
      }
      card.appendChild(bar);

      if (st.reorgError) card.appendChild(el(doc, "p", "xv1-error", st.reorgError));
      if (st.reorgMessage) card.appendChild(el(doc, "p", "xv1-muted", st.reorgMessage));

      if (st.reorgPlan) {
        if (st.reorgPlan.summary) card.appendChild(el(doc, "p", null, st.reorgPlan.summary));
        const actions = Array.isArray(st.reorgPlan.actions) ? st.reorgPlan.actions : [];
        if (!actions.length) {
          card.appendChild(el(doc, "p", "xv1-muted", st.t("space_reorganize_empty")));
        } else {
          const ul = el(doc, "ul", "xv1-sp-reorg-list");
          actions.forEach((a, idx) => {
            const li = el(doc, "li", "xv1-sp-reorg-item");
            const chk = el(doc, "input", "xv1-check");
            chk.type = "checkbox";
            chk.checked = !!st.reorgSelected[idx];
            chk.setAttribute("data-role", "reorg-check");
            chk.addEventListener("change", () => { st.reorgSelected[idx] = chk.checked; renderBody(); });

            const info = el(doc, "div", "xv1-sp-reorg-item-body");
            const actLabel = st.t("space_reorganize_act_" + a.kind);
            const parts = [actLabel];
            if (a.kind === "promote_to_document") {
              const fromName = a.current_name || a.entity_id;
              const destPath = a.matter_title + (a.folder ? " / " + a.folder : "") + " / " + a.document_name;
              const attrPairs = a.attributes ? Object.entries(a.attributes).map(([k, v]) => k + "=" + v).join(", ") : "";
              parts.push(fromName + " -> " + destPath + (attrPairs ? " [" + attrPairs + "]" : ""));
            } else if (a.kind === "reclassify") {
              const fromName = a.current_name || a.entity_id;
              parts.push(fromName + " -> " + entityKindLabel(st.t, a.new_kind) + (a.new_name ? " (" + a.new_name + ")" : ""));
            } else if (a.kind === "deactivate") {
              parts.push(a.current_name || a.entity_id);
            } else if (a.kind === "merge") {
              parts.push((a.keep_name || a.keep_id) + " <- " + (a.merge_name || a.merge_id));
            }
            info.appendChild(el(doc, "strong", null, parts.join(" · ")));
            if (a.reason) info.appendChild(el(doc, "span", "xv1-muted", a.reason));
            li.append(chk, info);
            ul.appendChild(li);
          });
          card.appendChild(ul);
        }
      }
      main.appendChild(card);
    }

    // ---- TAB: 人物 / 组织（按实体分类严格分离） ----
    function renderEntityTab(entityKind) {
      const isOrgTab = entityKind === "organization";
      const selKey = isOrgTab ? "selectedOrgId" : "selectedPersonId";
      const split = el(doc, "div", "xv1-sp-split");
      const aside = el(doc, "aside", "xv1-sp-aside");

      const asideTools = el(doc, "div", "xv1-sp-aside-tools");
      const inactiveLbl = el(doc, "label", "xv1-sp-toggle");
      const inactiveChk = el(doc, "input", "xv1-check");
      inactiveChk.type = "checkbox";
      inactiveChk.checked = st.showInactive;
      inactiveChk.setAttribute("data-role", "toggle-inactive");
      inactiveChk.addEventListener("change", () => {
        st.showInactive = inactiveChk.checked;
        report((async () => {
          await loadAllData(st);
          if (!st.alive) return;
          renderTabs();
          renderBody();
        })());
      });
      inactiveLbl.append(inactiveChk, el(doc, "span", null, st.t("space_show_inactive")));
      asideTools.appendChild(inactiveLbl);
      aside.appendChild(asideTools);

      const entities = st.data.entities.filter(e => {
        if (e.kind !== entityKind) return false;
        if (!st.showInactive && e.state === "inactive") return false;
        if (st.search) {
          const hay = (String(e.name || "") + " " + (Array.isArray(e.aliases) ? e.aliases.join(" ") : "")).toLowerCase();
          if (!hay.includes(st.search)) return false;
        }
        return true;
      });

      const list = el(doc, "ul", "xv1-sp-list");
      for (const e of entities) {
        const isInactive = e.state === "inactive";
        const li = el(doc, "li");
        const b = button(doc, "xv1-sp-list-btn" + (e.id === st[selKey] ? " is-active" : "") + (isInactive ? " is-inactive" : ""));
        b.setAttribute("data-entity-id", e.id);
        const metaParts = [entityKindLabel(st.t, e.kind)];
        if (isInactive) metaParts.push(st.t("space_state_inactive"));
        b.append(
          el(doc, "span", "xv1-sp-list-name", e.name),
          el(doc, "span", "xv1-sp-list-meta", metaParts.join(" · ")),
        );
        b.addEventListener("click", () => {
          if (st[selKey] !== e.id) {
            st[selKey] = e.id;
            st.confirmDeleteEntityId = null;
            st.reorgOpen = false;
            st.reorgPlan = null;
            st.reorgSelected = {};
            st.reorgError = "";
            st.reorgMessage = "";
          }
          renderBody();
        });
        li.appendChild(b);
        list.appendChild(li);
      }
      aside.appendChild(list);

      const main = el(doc, "div", "xv1-sp-main xv1-sp-pad");
      const ent = entities.find(e => e.id === st[selKey]) || entities[0] || null;
      if (ent) st[selKey] = ent.id;
      if (!ent) {
        main.appendChild(el(doc, "p", "xv1-muted", st.t(isOrgTab ? "space_organizations_empty" : "space_people_empty")));
      } else {
        const entityById = new Map(st.data.entities.map(e => [e.id, e]));
        const isInactive = ent.state === "inactive";
        const head = el(doc, "div", "xv1-sp-detail-head");
        const left = el(doc, "div", "xv1-sp-detail-title-wrap");
        const titleNode = el(doc, "h2", "xv1-sp-doc-title", ent.name);
        if (isInactive) titleNode.appendChild(el(doc, "span", "xv1-sp-badge-inactive", st.t("space_state_inactive")));
        left.append(
          titleNode,
          el(doc, "p", "xv1-muted", entityKindLabel(st.t, ent.kind) + (ent.aliases && ent.aliases.length ? " · " + ent.aliases.join(" / ") : "")),
        );
        if (ent.matter_ref || ent.file_ref) {
          const linksRow = el(doc, "div", "xv1-sp-chips");
          if (ent.matter_ref) {
            const linkedMatter = st.data.matters.find(x => x.id === ent.matter_ref);
            const mb = button(doc, "xv1-sp-pill", linkedMatter ? linkedMatter.title : st.t("space_entity_open_matter"));
            mb.addEventListener("click", () => jumpTo("matters", ent.matter_ref));
            linksRow.appendChild(mb);
          }
          if (ent.file_ref) {
            const fb = button(doc, "xv1-sp-pill", st.t("space_entity_open_file"));
            fb.addEventListener("click", () => jumpTo("files", ent.file_ref));
            linksRow.appendChild(fb);
          }
          left.appendChild(linksRow);
        }

        const actions = el(doc, "div", "xv1-sp-detail-actions");
        const kindSel = el(doc, "select", "xv1-select");
        kindSel.setAttribute("data-role", "reclassify-entity");
        kindSel.setAttribute("aria-label", st.t("space_entity_reclassify"));
        for (const kOpt of ["person", "organization", "matter", "document"]) {
          const o = el(doc, "option", null, entityKindLabel(st.t, kOpt));
          o.value = kOpt;
          if (ent.kind === kOpt) o.selected = true;
          kindSel.appendChild(o);
        }
        kindSel.addEventListener("change", () => {
          const nextKind = kindSel.value;
          if (nextKind === ent.kind) return;
          kindSel.disabled = true;
          report((async () => {
            try {
              await runCommand(st, "memory.reclassify_entity", { entity_id: ent.id, kind: nextKind }, false);
              await loadAllData(st);
              if (!st.alive) return;
              if (nextKind === "organization") {
                jumpTo("organizations", ent.id);
              } else if (nextKind === "person") {
                jumpTo("people", ent.id);
              } else {
                renderTabs();
                renderBody();
              }
            } catch (err) {
              if (st.alive) { kindSel.disabled = false; kindSel.value = ent.kind; st.statusText = errorText(st, err); renderBody(); }
            }
          })());
        });
        actions.appendChild(kindSel);

        const stateBtn = button(
          doc, "xv1-button xv1-button--quiet",
          st.t(isInactive ? "space_entity_reactivate" : "space_entity_deactivate"),
          "toggle-entity-state",
        );
        stateBtn.addEventListener("click", () => {
          stateBtn.disabled = true;
          report((async () => {
            try {
              const cmd = isInactive ? "memory.reactivate_entity" : "memory.deactivate_entity";
              await runCommand(st, cmd, { entity_id: ent.id }, false);
              await loadAllData(st);
              if (!st.alive) return;
              st.confirmDeleteEntityId = null;
              renderTabs();
              renderBody();
            } catch (err) {
              if (st.alive) { stateBtn.disabled = false; st.statusText = errorText(st, err); renderBody(); }
            }
          })());
        });
        actions.appendChild(stateBtn);

        if (st.confirmDeleteEntityId === ent.id) {
          const confirmDel = button(doc, "xv1-button xv1-button--danger", st.t("space_entity_delete_confirm"), "confirm-delete-entity");
          confirmDel.addEventListener("click", () => {
            confirmDel.disabled = true;
            report((async () => {
              try {
                await runCommand(st, "memory.forget_entity", { entity_id: ent.id }, false);
                await loadAllData(st);
                if (!st.alive) return;
                st.confirmDeleteEntityId = null;
                st[selKey] = null;
                renderTabs();
                renderBody();
              } catch (err) {
                if (st.alive) { confirmDel.disabled = false; st.statusText = errorText(st, err); renderBody(); }
              }
            })());
          });
          const cancelDel = button(doc, "xv1-button xv1-button--quiet", st.t("space_cancel"));
          cancelDel.addEventListener("click", () => { st.confirmDeleteEntityId = null; renderBody(); });
          actions.append(confirmDel, cancelDel);
        } else {
          const delBtn = button(doc, "xv1-button xv1-button--danger", st.t("space_entity_delete"), "delete-entity");
          delBtn.addEventListener("click", () => { st.confirmDeleteEntityId = ent.id; renderBody(); });
          actions.appendChild(delBtn);
        }

        const reorgBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_reorganize_btn"), "open-reorganize");
        reorgBtn.addEventListener("click", () => { st.reorgOpen = !st.reorgOpen; renderBody(); });
        actions.appendChild(reorgBtn);

        const gBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_locate_in_graph"), "locate-in-graph");
        gBtn.addEventListener("click", () => jumpTo("graph", ent.id));
        actions.appendChild(gBtn);
        head.append(left, actions);
        main.appendChild(head);

        if (st.reorgOpen) renderReorganizePanel(main, ent);

        const mine = st.data.assertions.filter(a => a.subject === ent.id);
        const outgoingRels = mine.filter(a => entityById.has(a.value));
        const incomingRels = st.data.assertions.filter(a => a.value === ent.id && entityById.has(a.subject));
        const notes = mine.filter(a => !entityById.has(a.value) && String(a.predicate || "").startsWith("note."));
        const facts = mine.filter(a => !entityById.has(a.value) && !String(a.predicate || "").startsWith("note."));

        // 事实卡片
        const fSec = el(doc, "section", "xv1-card xv1-sp-card");
        fSec.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_person_facts")));
        if (!facts.length) fSec.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        else {
          const dl = el(doc, "dl", "xv1-sp-kv");
          for (const a of facts) {
            const valEl = el(doc, "dd", null, String(a.value || ""));
            if (a.provenance === "pending") {
              valEl.appendChild(el(doc, "span", "xv1-sp-badge-pending", st.t("space_fact_pending")));
            }
            dl.append(
              el(doc, "dt", "xv1-muted", a.predicate_text || a.predicate),
              valEl,
            );
          }
          fSec.appendChild(dl);
        }
        main.appendChild(fSec);

        // 关系连接（同时展示出边与入边，并按目标实体分类直达对应页签）
        const rSec = el(doc, "section", "xv1-card xv1-sp-card");
        rSec.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_person_relations")));
        if (!outgoingRels.length && !incomingRels.length) rSec.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        else {
          const chips = el(doc, "div", "xv1-sp-chips");
          for (const a of outgoingRels) {
            const target = entityById.get(a.value);
            if (!target) continue;
            const c = button(doc, "xv1-sp-pill", (a.predicate_text || a.predicate) + ": " + target.name);
            c.addEventListener("click", () => jumpTo(entityTabFor(target), target.id));
            chips.appendChild(c);
          }
          for (const a of incomingRels) {
            const source = entityById.get(a.subject);
            if (!source || source.kind === "self") continue;
            const c = button(doc, "xv1-sp-pill", source.name + " · " + (a.predicate_text || a.predicate));
            c.addEventListener("click", () => jumpTo(entityTabFor(source), source.id));
            chips.appendChild(c);
          }
          rSec.appendChild(chips);
        }
        main.appendChild(rSec);

        // 互动笔记与补记
        const nSec = el(doc, "section", "xv1-card xv1-sp-card");
        nSec.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_person_notes")));
        if (notes.length) {
          const ul = el(doc, "ul", "xv1-sp-note-list");
          for (const a of notes) {
            const li = el(doc, "li", "xv1-sp-note-item");
            const when = a.valid_from || a.recorded_at;
            if (when) li.appendChild(el(doc, "time", "xv1-muted xv1-sp-mono", st.formatDateTime(when)));
            li.appendChild(el(doc, "p", "xv1-sp-note-text", String(a.value || "")));
            ul.appendChild(li);
          }
          nSec.appendChild(ul);
        } else {
          nSec.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        }

        const noteForm = el(doc, "form", "xv1-sp-inline-form xv1-sp-note-form");
        const noteIn = el(doc, "input", "xv1-input");
        noteIn.type = "text";
        noteIn.required = true;
        noteIn.setAttribute("data-role", "person-note-input");
        noteIn.setAttribute("placeholder", st.t("space_note_placeholder"));
        const saveNote = el(doc, "button", "xv1-button xv1-button--primary", st.t("space_note_add"));
        saveNote.type = "submit";
        noteForm.append(noteIn, saveNote);
        noteForm.addEventListener("submit", ev => {
          ev.preventDefault();
          const val = noteIn.value.trim();
          if (!val) return;
          saveNote.disabled = true;
          report((async () => {
            try {
              await runCommand(st, "memory.record", { subject: ent.id, predicate: "note.interaction", value: val, provenance: "owner_said" }, false);
              await loadAllData(st);
              if (!st.alive) return;
              noteIn.value = "";
              saveNote.disabled = false;
              renderTabs();
              renderBody();
            } catch (err) {
              if (st.alive) { saveNote.disabled = false; st.statusText = errorText(st, err); renderBody(); }
            }
          })());
        });
        nSec.appendChild(noteForm);
        main.appendChild(nSec);
      }

      split.append(aside, main);
      body.replaceChildren(split);
    }

    // ---- TAB: 关系图谱（节点-边） ----
    function renderGraphTab() {
      if (st.graphHandle) { st.graphHandle.destroy(); st.graphHandle = null; }
      body.replaceChildren(el(doc, "p", "xv1-muted xv1-sp-pad", st.t("loading")));
      report((async () => {
        try {
          if (!XV1.spaceGraph) await st.loader.load("space-graph.js");
          if (!st.alive || st.tab !== "graph") return;
          st.graphHandle = XV1.spaceGraph.mount(body, {
            document: doc,
            t: st.t,
            data: st.data,
            selectedId: st.graphFocusId,
            onOpen: (tab, id) => jumpTo(tab, id),
          });
        } catch (err) {
          if (!st.alive || st.tab !== "graph") return;
          root.console.error(err);
          body.replaceChildren(el(doc, "p", "xv1-error xv1-sp-pad", st.t("space_action_failed")));
        }
      })());
    }

    function renderBody() {
      if (!st.alive) return;
      const sameTab = st.renderedTab === st.tab;
      const prevAside = sameTab ? body.querySelector(".xv1-sp-aside") : null;
      const prevAsideScroll = prevAside ? prevAside.scrollTop : 0;
      const prevWinY = sameTab && typeof root.scrollY === "number" ? root.scrollY : null;
      st.renderedTab = st.tab;
      if (st.tab !== "files") {
        destroyWysiwyg();
        st.guardHostEl = null;
      }
      if (st.tab !== "matters") {
        st.editingMatterId = null;
        st.editingMatterField = null;
      }
      if (st.tab !== "graph" && st.graphHandle) { st.graphHandle.destroy(); st.graphHandle = null; }
      if (st.tab === "files") renderFilesTab();
      else if (st.tab === "matters") renderMattersTab();
      else if (st.tab === "todos") renderTodosTab();
      else if (st.tab === "people") renderEntityTab("person");
      else if (st.tab === "organizations") renderEntityTab("organization");
      else renderGraphTab();
      if (sameTab) {
        const nextAside = body.querySelector(".xv1-sp-aside");
        if (nextAside && prevAsideScroll > 0) nextAside.scrollTop = prevAsideScroll;
        if (prevWinY !== null && typeof root.scrollTo === "function") root.scrollTo(0, prevWinY);
      }
    }

    body.replaceChildren(el(doc, "p", "xv1-muted xv1-sp-pad", st.t("loading")));
    renderTabs();
    const [, , editorMod] = await Promise.all([
      loadAllData(st),
      XV1.spaceMarkdown ? Promise.resolve() : st.loader.load("space-markdown.js").catch(err => root.console.warn("xv1: space-markdown load failed", err)),
      loadWysiwygEditor(doc),
    ]);
    if (!st.alive) {
      if (root.window && typeof root.window.removeEventListener === "function") {
        root.window.removeEventListener("beforeunload", onBeforeUnload);
      }
      return { unmount() {} };
    }
    st.editorMod = editorMod;
    renderTabs();
    renderBody();

    return {
      unmount() {
        st.alive = false;
        destroyWysiwyg();
        if (root.window && typeof root.window.removeEventListener === "function") {
          root.window.removeEventListener("beforeunload", onBeforeUnload);
        }
        if (st.graphHandle) { st.graphHandle.destroy(); st.graphHandle = null; }
      },
    };
  }

  XV1.pages.space = { mount };
})(globalThis);
