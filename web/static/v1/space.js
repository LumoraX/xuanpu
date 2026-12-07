// 「空间」工作台（按需加载）：把第一版 /v2 里的文件（双栏阅读/Markdown 编辑/版本链）、项目聚合、
// 待办与提醒（直接勾选与快捷新建）、人物与关系档案（带出处与补记笔记）以及全域节点-边关系图谱
// 整合为面向真人的统一工作空间；所有写操作走 /v2/commands/*（带 Idempotency-Key），纯 DOM 构建。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.pages = XV1.pages || {};

  const TABS = ["files", "matters", "todos", "people", "graph"];
  const TEXT_MIME = /^(text\/|application\/(json|xml|javascript|x-yaml))/i;
  const IMAGE_MIME = /^image\/(png|jpeg|jpg|gif|webp)$/i;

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

  /** 纯 DOM 渲染 Markdown（标题、列表、引用、段落，以及可点击的 @实体/@项目 引用）。 */
  function renderMarkdown(doc, text, st, onJump) {
    const frag = doc.createDocumentFragment();
    const lines = String(text || "").split(/\r?\n/);
    let ul = null;

    function flushList() {
      if (ul) { frag.appendChild(ul); ul = null; }
    }

    function appendInline(parent, line) {
      const re = /@([^\s,.;:!?()[\]{}<>"']+)/g;
      let cursor = 0;
      let match;
      while ((match = re.exec(line)) !== null) {
        if (match.index > cursor) parent.appendChild(doc.createTextNode(line.slice(cursor, match.index)));
        const name = match[1];
        const ent = st.data.entities.find(e => e.name === name);
        const mat = st.data.matters.find(m => m.title === name);
        if (ent || mat) {
          const chip = button(doc, "xv1-sp-mention", "@" + name);
          chip.addEventListener("click", () => onJump(ent ? "people" : "matters", ent ? ent.id : mat.id));
          parent.appendChild(chip);
        } else {
          parent.appendChild(el(doc, "span", "xv1-sp-mention-static", "@" + name));
        }
        cursor = match.index + match[0].length;
      }
      if (cursor < line.length) parent.appendChild(doc.createTextNode(line.slice(cursor)));
    }

    for (const raw of lines) {
      const line = raw.trim();
      if (!line) { flushList(); continue; }
      if (line.startsWith("# ")) {
        flushList();
        const h = el(doc, "h2", "xv1-sp-md-h1");
        appendInline(h, line.slice(2));
        frag.appendChild(h);
      } else if (line.startsWith("## ")) {
        flushList();
        const h = el(doc, "h3", "xv1-sp-md-h2");
        appendInline(h, line.slice(3));
        frag.appendChild(h);
      } else if (line.startsWith("### ")) {
        flushList();
        const h = el(doc, "h4", "xv1-sp-md-h3");
        appendInline(h, line.slice(4));
        frag.appendChild(h);
      } else if (line.startsWith("> ")) {
        flushList();
        const bq = el(doc, "blockquote", "xv1-sp-md-quote");
        appendInline(bq, line.slice(2));
        frag.appendChild(bq);
      } else if (line.startsWith("- ") || line.startsWith("* ")) {
        if (!ul) ul = el(doc, "ul", "xv1-sp-md-list");
        const li = el(doc, "li");
        appendInline(li, line.slice(2));
        ul.appendChild(li);
      } else {
        flushList();
        const p = el(doc, "p", "xv1-sp-md-p");
        appendInline(p, raw);
        frag.appendChild(p);
      }
    }
    flushList();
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
      selectedMatterId: null,
      matterFilter: "active",
      confirmDeleteMatterId: null,
      todoFilter: "all",
      kindFilter: "all",
      showInactive: false,
      selectedEntityId: null,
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

    function jumpTo(tab, id) {
      st.tab = TABS.includes(tab) ? tab : "files";
      st.editingFile = false;
      st.creatingFile = false;
      let fileToLoad = null;
      if (st.tab === "files" && id) {
        st.selectedFileId = id;
        st.selectedFileVersion = null;
        st.fileText = null;
        fileToLoad = st.data.files.find(f => f.id === id) || null;
        if (fileToLoad) st.selectedFileVersion = fileToLoad.version;
      }
      if (st.tab === "matters" && id) st.selectedMatterId = id;
      if (st.tab === "people" && id) st.selectedEntityId = id;
      if (st.tab === "graph" && id) st.graphFocusId = id;
      syncTabUrl(st.tab);
      renderTabs();
      if (fileToLoad) report(loadFileDetail(fileToLoad, fileToLoad.version));
      else renderBody();
    }

    function renderTabs() {
      const counts = {
        files: st.data.files.length,
        matters: st.data.matters.length,
        todos: st.data.todos.filter(x => x.status !== "done").length,
        people: st.data.entities.filter(e => e.kind !== "self").length,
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
      const split = el(doc, "div", "xv1-sp-split");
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

      const newBtn = button(doc, "xv1-button xv1-button--primary", st.t("space_file_new"), "new-file");
      newBtn.addEventListener("click", () => { st.creatingFile = true; st.editingFile = false; renderBody(); });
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
          const metaParts = [];
          if (f.folder) metaParts.push(f.folder);
          metaParts.push("v" + String(f.version));
          metaParts.push(formatSize(f.size));
          item.append(
            el(doc, "span", "xv1-sp-list-name", f.name),
            el(doc, "span", "xv1-sp-list-meta", metaParts.join(" · ")),
          );
          item.addEventListener("click", () => {
            st.creatingFile = false;
            st.editingFile = false;
            st.selectedFileId = f.id;
            st.selectedFileVersion = f.version;
            report(loadFileDetail(f, f.version));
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

    function renderFileViewer(main, file) {
      const ver = st.selectedFileVersion || file.version;
      const isLatest = ver === file.version;
      const verObj = st.fileVersions.find(v => v.version === ver) || file;
      const mime = String(verObj.content_type || file.content_type || "");
      const isText = TEXT_MIME.test(mime);
      const isImage = IMAGE_MIME.test(mime);
      const matter = st.data.matters.find(m => m.id === file.matter_id) || null;

      const toolbar = el(doc, "div", "xv1-sp-toolbar");
      const meta = el(doc, "div", "xv1-sp-toolbar-meta");
      if (matter) {
        const mBtn = button(doc, "xv1-sp-pill", matter.title);
        mBtn.addEventListener("click", () => jumpTo("matters", matter.id));
        meta.appendChild(mBtn);
      }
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
      meta.appendChild(folderForm);
      meta.appendChild(el(doc, "span", "xv1-muted xv1-sp-mono", mime + " · " + formatSize(verObj.size || file.size)));

      const ctrls = el(doc, "div", "xv1-sp-toolbar-actions");
      const verSel = el(doc, "select", "xv1-select xv1-sp-ver-select");
      verSel.setAttribute("data-role", "file-version-select");
      const versions = st.fileVersions.length ? st.fileVersions : [{ version: file.version, name: file.name, size: file.size, content_type: file.content_type }];
      for (const v of versions) {
        const o = el(doc, "option", null, "v" + String(v.version) + (v.version === file.version ? " (" + st.t("space_latest") + ")" : ""));
        o.value = String(v.version);
        if (v.version === ver) o.selected = true;
        verSel.appendChild(o);
      }
      verSel.addEventListener("change", () => {
        st.editingFile = false;
        st.selectedFileVersion = Number(verSel.value);
        report(loadFileDetail(file, st.selectedFileVersion));
      });
      ctrls.appendChild(verSel);

      if (!isLatest) {
        const restoreBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_restore_version"), "restore-version");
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
        ctrls.appendChild(restoreBtn);
      }

      if (isText && isLatest) {
        const editBtn = button(doc, "xv1-button xv1-button--primary", st.t(st.editingFile ? "space_preview" : "space_edit"), "toggle-edit");
        editBtn.addEventListener("click", () => { st.editingFile = !st.editingFile; renderBody(); });
        ctrls.appendChild(editBtn);
      }

      const dl = el(doc, "a", "xv1-button xv1-button--quiet", st.t("space_download"));
      dl.setAttribute("href", "/v2/files/" + encodeURIComponent(file.id) + "?version=" + encodeURIComponent(String(ver)));
      dl.setAttribute("download", file.name);
      ctrls.appendChild(dl);

      toolbar.append(meta, ctrls);
      main.appendChild(toolbar);

      const content = el(doc, "div", "xv1-sp-doc");
      content.setAttribute("data-role", "file-viewer");
      content.appendChild(el(doc, "h2", "xv1-sp-doc-title", file.name));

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
        const form = el(doc, "form", "xv1-form");
        const nameInput = el(doc, "input", "xv1-input");
        nameInput.type = "text";
        nameInput.value = file.name;
        const area = el(doc, "textarea", "xv1-textarea xv1-sp-textarea");
        area.rows = 15;
        area.value = st.fileText || "";
        area.setAttribute("data-role", "file-editor");
        const status = el(doc, "p", "xv1-muted");
        const actions = el(doc, "div", "xv1-sp-actions");
        const saveBtn = el(doc, "button", "xv1-button xv1-button--primary", st.t("space_save_new_version"));
        saveBtn.type = "submit";
        const cancelBtn = button(doc, "xv1-button xv1-button--quiet", st.t("space_cancel"));
        cancelBtn.addEventListener("click", () => { st.editingFile = false; renderBody(); });
        actions.append(saveBtn, cancelBtn, status);
        form.append(el(doc, "label", "xv1-field-label", st.t("space_file_name")), nameInput, area, actions);
        form.addEventListener("submit", ev => {
          ev.preventDefault();
          saveBtn.disabled = true;
          status.textContent = st.t("space_saving");
          const fd = new root.FormData();
          const nextName = nameInput.value.trim() || file.name;
          fd.append("file_id", file.id);
          fd.append("name", nextName);
          const filename = /\.[a-z0-9]+$/i.test(nextName) ? nextName : nextName + ".md";
          fd.append("file", makeTextFile(area.value, filename, mime || "text/markdown"), filename);
          report((async () => {
            try {
              const res = await runCommand(st, "vault.replace_file", fd, true);
              await loadAllData(st);
              if (!st.alive) return;
              const updated = st.data.files.find(f => f.id === file.id);
              const nextVer = (res && res.data && res.data.version) || (updated && updated.version) || file.version + 1;
              st.editingFile = false;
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
      } else if (isText) {
        const prose = el(doc, "div", "xv1-sp-prose");
        prose.appendChild(renderMarkdown(doc, st.fileText || "", st, jumpTo));
        content.appendChild(prose);
      } else if (isImage) {
        const img = el(doc, "img", "xv1-sp-img");
        img.setAttribute("src", "/v2/files/" + encodeURIComponent(file.id) + "?version=" + encodeURIComponent(String(ver)));
        img.setAttribute("alt", file.name);
        content.appendChild(img);
      } else {
        const box = el(doc, "div", "xv1-card xv1-sp-binary");
        box.append(
          el(doc, "p", "xv1-muted", st.t("space_binary_preview_hint")),
          dl.cloneNode(true),
        );
        content.appendChild(box);
      }

      main.appendChild(content);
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
        fb.addEventListener("click", () => { st.matterFilter = mk; st.confirmDeleteMatterId = null; renderBody(); });
        mFilters.appendChild(fb);
      }
      aside.appendChild(mFilters);

      const visible = st.data.matters.filter(m => {
        const mStatus = m.status || "active";
        if (st.matterFilter !== "all" && mStatus !== st.matterFilter) return false;
        if (st.search && !(String(m.title || "") + " " + String(m.description || "")).toLowerCase().includes(st.search)) return false;
        return true;
      });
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
        btn.addEventListener("click", () => { st.selectedMatterId = m.id; st.confirmDeleteMatterId = null; renderBody(); });
        li.appendChild(btn);
        list.appendChild(li);
      }
      aside.appendChild(list);

      const main = el(doc, "div", "xv1-sp-main xv1-sp-pad");
      const m = visible.find(x => x.id === st.selectedMatterId) || visible[0] || null;
      if (m) st.selectedMatterId = m.id;
      if (!m) {
        main.appendChild(el(doc, "p", "xv1-muted", st.t("space_matters_empty")));
      } else {
        const mStatus = m.status || "active";
        const head = el(doc, "div", "xv1-sp-detail-head");
        const headLeft = el(doc, "div");
        const titleEl = el(doc, "h2", "xv1-sp-doc-title", m.title);
        if (mStatus !== "active") {
          titleEl.appendChild(el(doc, "span", "xv1-sp-badge-inactive", st.t("space_matter_status_" + mStatus)));
        }
        headLeft.append(titleEl, el(doc, "p", "xv1-muted", m.description || st.t("space_no_description")));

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

        // 相关人物
        const pCard = el(doc, "section", "xv1-card xv1-sp-card");
        const relPeople = st.data.entities.filter(e => {
          if (e.kind === "self") return false;
          const hitDesc = (String(m.description || "") + " " + String(m.title || "")).includes(e.name);
          const hitAssert = st.data.assertions.some(a => a.subject === e.id && String(a.value || "").includes(m.title));
          return hitDesc || hitAssert;
        });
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
        main.appendChild(pCard);
      }

      split.append(aside, main);
      body.replaceChildren(split);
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

    // ---- TAB: 人物与关系 ----
    function renderPeopleTab() {
      const split = el(doc, "div", "xv1-sp-split");
      const aside = el(doc, "aside", "xv1-sp-aside");

      const filters = el(doc, "div", "xv1-sp-chips xv1-sp-aside-chips");
      for (const k of ["all", "person", "organization", "matter", "document"]) {
        const b = button(doc, "xv1-sp-pill" + (st.kindFilter === k ? " is-active" : ""), st.t("space_people_filter_" + k));
        b.setAttribute("data-kind-filter", k);
        b.addEventListener("click", () => { st.kindFilter = k; st.confirmDeleteEntityId = null; renderBody(); });
        filters.appendChild(b);
      }
      aside.appendChild(filters);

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
        if (e.kind === "self") return false;
        if (!st.showInactive && e.state === "inactive") return false;
        if (st.kindFilter !== "all" && e.kind !== st.kindFilter) return false;
        if (st.search && !String(e.name || "").toLowerCase().includes(st.search)) return false;
        return true;
      });

      const list = el(doc, "ul", "xv1-sp-list");
      for (const e of entities) {
        const isInactive = e.state === "inactive";
        const li = el(doc, "li");
        const b = button(doc, "xv1-sp-list-btn" + (e.id === st.selectedEntityId ? " is-active" : "") + (isInactive ? " is-inactive" : ""));
        b.setAttribute("data-entity-id", e.id);
        const meta = entityKindLabel(st.t, e.kind) + (isInactive ? " · " + st.t("space_state_inactive") : "");
        b.append(
          el(doc, "span", "xv1-sp-list-name", e.name),
          el(doc, "span", "xv1-sp-list-meta", meta),
        );
        b.addEventListener("click", () => {
          if (st.selectedEntityId !== e.id) {
            st.selectedEntityId = e.id;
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
      const ent = entities.find(e => e.id === st.selectedEntityId) || entities[0] || null;
      if (ent) st.selectedEntityId = ent.id;
      if (!ent) {
        main.appendChild(el(doc, "p", "xv1-muted", st.t("space_people_empty")));
      } else {
        const entityById = new Map(st.data.entities.map(e => [e.id, e]));
        const isInactive = ent.state === "inactive";
        const head = el(doc, "div", "xv1-sp-detail-head");
        const left = el(doc, "div");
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
              renderTabs();
              renderBody();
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
                st.selectedEntityId = null;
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
        const rels = mine.filter(a => entityById.has(a.value));
        const notes = mine.filter(a => !entityById.has(a.value) && String(a.predicate || "").startsWith("note."));
        const facts = mine.filter(a => !entityById.has(a.value) && !String(a.predicate || "").startsWith("note."));

        // 事实卡片
        const fSec = el(doc, "section", "xv1-card xv1-sp-card");
        fSec.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_person_facts")));
        if (!facts.length) fSec.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        else {
          const dl = el(doc, "dl", "xv1-sp-kv");
          for (const a of facts) {
            dl.append(
              el(doc, "dt", "xv1-muted", a.predicate_text || a.predicate),
              el(doc, "dd", null, String(a.value || "")),
            );
          }
          fSec.appendChild(dl);
        }
        main.appendChild(fSec);

        // 关系连接
        const rSec = el(doc, "section", "xv1-card xv1-sp-card");
        rSec.appendChild(el(doc, "h3", "xv1-sp-card-title", st.t("space_person_relations")));
        if (!rels.length) rSec.appendChild(el(doc, "p", "xv1-muted", st.t("space_none")));
        else {
          const chips = el(doc, "div", "xv1-sp-chips");
          for (const a of rels) {
            const target = entityById.get(a.value);
            if (!target) continue;
            const c = button(doc, "xv1-sp-pill", (a.predicate_text || a.predicate) + ": " + target.name);
            c.addEventListener("click", () => { st.selectedEntityId = target.id; renderBody(); });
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
      if (st.tab !== "graph" && st.graphHandle) { st.graphHandle.destroy(); st.graphHandle = null; }
      if (st.tab === "files") renderFilesTab();
      else if (st.tab === "matters") renderMattersTab();
      else if (st.tab === "todos") renderTodosTab();
      else if (st.tab === "people") renderPeopleTab();
      else renderGraphTab();
      if (sameTab) {
        const nextAside = body.querySelector(".xv1-sp-aside");
        if (nextAside && prevAsideScroll > 0) nextAside.scrollTop = prevAsideScroll;
        if (prevWinY !== null && typeof root.scrollTo === "function") root.scrollTo(0, prevWinY);
      }
    }

    body.replaceChildren(el(doc, "p", "xv1-muted xv1-sp-pad", st.t("loading")));
    renderTabs();
    await loadAllData(st);
    if (!st.alive) return { unmount() {} };
    renderTabs();
    renderBody();

    return {
      unmount() {
        st.alive = false;
        if (st.graphHandle) { st.graphHandle.destroy(); st.graphHandle = null; }
      },
    };
  }

  XV1.pages.space = { mount };
})(globalThis);
