// 输入：打字、选文件、拖放、粘贴图片；单次至多 8 个文件、单个至多 25 MB，超了当场说明、不发送；
// 发出后立即交给对话画「发送中」，输入框清空且仍可接着说；响应到了由对话换成服务端的原话与回执（页面不编「在办」）。
//
// XV1.composer.mount(el, deps) -> { send(text, files), prefill(text), unmount() }；首页挂载名 XV1.home.composer。
//   prefill(text)：填进输入框并聚焦，不发（经 XV1.conversation.channel(document).composer 交给卡片）。
//   deps：主壳给的 { api, t, document }；可选 newRequestId()（缺省 crypto.randomUUID）。
//   send(text, files) -> Promise<回执 | null>：卡片里 concern 的选项也经它发出；永不拒绝，失败由对话里那一句说明并给「重试」。
//   重试用同一个 request_id（服务端据此回同一份回执，不会重复办）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const MAX_FILES = 8;
  const MAX_BYTES = 25 * 1024 * 1024;
  const MAX_LABEL = "25 MB";
  // 这些状态码说明请求本身被拒（入参不合法等），同一个 request_id 重发也没用，不给重试
  const NO_RETRY = new Set([400, 401, 403, 404, 413, 415, 422]);

  /** 建一个带类名与文字的元素。 */
  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** 文件大小的简短写法（只给主人看个大概）。 */
  function sizeLabel(bytes) {
    if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + " MB";
    if (bytes >= 1024) return Math.round(bytes / 1024) + " KB";
    return bytes + " B";
  }

  /**
   * 检查一批文件能不能放进待发列表：总数超过 8 个整批不收；单个超过 25 MB 的不收。
   * 返回 { accepted: File[], problem: 说明文字 | null }。
   */
  function checkFiles(t, staged, incoming) {
    if (staged.length + incoming.length > MAX_FILES) return { accepted: [], problem: t("files_too_many", { max: MAX_FILES }) };
    const tooLarge = incoming.filter(f => Number(f.size) > MAX_BYTES);
    if (tooLarge.length) {
      const names = tooLarge.map(f => f.name).join(", ");
      return { accepted: incoming.filter(f => !tooLarge.includes(f)), problem: t("file_too_large", { name: names, max: MAX_LABEL }) };
    }
    return { accepted: incoming, problem: null };
  }

  /** 一次发送的表单体：request_id、文字、每个文件一个 files[] 字段（W0b 第 9 节）。每次尝试新建一份，request_id 不变。 */
  function buildBody(requestId, text, files) {
    const body = new FormData();
    body.append("request_id", requestId);
    if (text) body.append("text", text);
    for (const file of files) body.append("files[]", file, file.name);
    return body;
  }

  /** 发送失败时的处理：服务端明确拒了就只说明；断网、超时、服务端出错给「重试」。 */
  function failSend(state, pending, err, attempt) {
    const { t } = state.deps;
    root.console.error("xv1: message failed to send", err);
    if (err instanceof XV1.ApiError && NO_RETRY.has(err.status)) {
      const reason = err.code === "too_many_files" ? t("files_too_many", { max: MAX_FILES })
        : err.code === "file_too_large" ? t("file_too_large", { name: err.message, max: MAX_LABEL })
          : t("send_rejected");
      pending.fail(null, reason);
      return;
    }
    pending.fail(attempt);
  }

  /** 发一句话：先让对话画「发送中」，再 POST；响应到了交给对话换成服务端的两条消息。 */
  function send(state, text, files) {
    const view = XV1.conversation.channel(state.deps.document).view;
    if (!view) throw new Error("composer: no conversation on this page");
    const requestId = state.newRequestId();
    const pending = view.addPending({ text, files });
    let resolveDone;
    const done = new Promise(r => { resolveDone = r; });
    const attempt = () => {
      state.deps.api.form("/v2/conversation/messages", buildBody(requestId, text, files)).then(receipt => {
        if (state.disposed) { resolveDone(null); return; }
        pending.resolve(receipt);
        resolveDone(receipt);
      }, err => {
        if (state.disposed) { resolveDone(null); return; }
        failSend(state, pending, err, attempt);
        if (err instanceof XV1.ApiError && NO_RETRY.has(err.status)) resolveDone(null);
      });
    };
    attempt();
    return done;
  }

  /** 说明一行（超限之类）：空字符串时隐藏。 */
  function note(state, text) {
    state.note.textContent = text || "";
    state.note.hidden = !text;
  }

  /** 画待发文件：名字、大小、去掉按钮。 */
  function drawStaged(state) {
    const { doc, deps } = state;
    state.stagedList.replaceChildren();
    state.staged.forEach((file, index) => {
      const item = el(doc, "li", "xv1-composer-file");
      item.append(el(doc, "span", "xv1-composer-file-name", file.name), el(doc, "span", "xv1-muted xv1-composer-file-size", sizeLabel(Number(file.size) || 0)));
      const remove = el(doc, "button", "xv1-button xv1-button--quiet", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", deps.t("remove_file", { name: file.name }));
      remove.addEventListener("click", () => { state.staged.splice(index, 1); drawStaged(state); });
      item.append(remove);
      state.stagedList.append(item);
    });
    state.stagedList.hidden = state.staged.length === 0;
  }

  /** 收进一批文件（选的、拖进来的、粘贴的）：按限额检查，收得下的进待发列表，超了说明。 */
  function addFiles(state, list) {
    const incoming = Array.from(list || []).filter(Boolean);
    if (!incoming.length) return;
    const { accepted, problem } = checkFiles(state.deps.t, state.staged, incoming);
    state.staged.push(...accepted);
    drawStaged(state);
    note(state, problem);
  }

  /** 提交：没有文字也没有文件不发；文件再查一次限额；发出后清空输入框与待发文件，焦点留在输入框。 */
  function submit(state) {
    const text = String(state.input.value || "").trim();
    const files = state.staged.slice();
    if (!text && !files.length) return null;
    const { problem } = checkFiles(state.deps.t, [], files);
    if (problem) { note(state, problem); return null; }
    state.input.value = "";
    state.staged = [];
    drawStaged(state);
    note(state, "");
    const sent = send(state, text, files);
    state.input.focus();
    return sent;
  }

  /** 拖放与粘贴：拖进来的文件、粘贴里的图片都收进待发列表。 */
  function wireDrop(state, rootEl) {
    rootEl.addEventListener("dragover", event => {
      event.preventDefault();
      rootEl.classList.add("is-dragging");
    });
    rootEl.addEventListener("dragleave", () => { rootEl.classList.remove("is-dragging"); });
    rootEl.addEventListener("drop", event => {
      event.preventDefault();
      rootEl.classList.remove("is-dragging");
      if (event.dataTransfer) addFiles(state, event.dataTransfer.files);
    });
    state.input.addEventListener("paste", event => {
      const items = event.clipboardData && event.clipboardData.items ? Array.from(event.clipboardData.items) : [];
      const files = items.filter(item => item.kind === "file").map(item => item.getAsFile()).filter(Boolean);
      if (!files.length) return;
      event.preventDefault();
      addFiles(state, files);
    });
  }

  /** 搭输入框：待发文件、「附件」按钮与隐藏的文件选择、文本框、发送按钮、说明行。 */
  function build(state, rootEl) {
    const { doc, deps } = state;
    const t = deps.t;
    const form = el(doc, "form", "xv1-composer-form");
    form.setAttribute("data-role", "composer");
    state.stagedList = el(doc, "ul", "xv1-composer-files");
    state.stagedList.hidden = true;
    const picker = el(doc, "input");
    picker.type = "file";
    picker.multiple = true;
    picker.hidden = true;
    picker.setAttribute("data-role", "file-input");
    picker.addEventListener("change", () => { addFiles(state, picker.files); picker.value = ""; });
    const attach = el(doc, "button", "xv1-button xv1-button--quiet xv1-composer-attach", t("attach"));
    attach.type = "button";
    attach.setAttribute("data-role", "attach");
    attach.addEventListener("click", () => { picker.click(); });
    state.input = el(doc, "textarea", "xv1-textarea xv1-composer-input");
    state.input.setAttribute("rows", "1");
    state.input.setAttribute("data-role", "composer-input");
    state.input.setAttribute("placeholder", t("composer_placeholder"));
    state.input.setAttribute("aria-label", t("composer_label"));
    state.input.addEventListener("keydown", event => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      form.requestSubmit();
    });
    const go = el(doc, "button", "xv1-button xv1-button--primary xv1-composer-send", t("send"));
    go.type = "submit";
    go.setAttribute("data-role", "send");
    form.addEventListener("submit", event => { event.preventDefault(); submit(state); });
    const row = el(doc, "div", "xv1-composer-row");
    row.append(attach, picker, state.input, go);
    state.note = el(doc, "p", "xv1-composer-note xv1-error");
    state.note.setAttribute("role", "status");
    state.note.setAttribute("data-role", "composer-note");
    state.note.hidden = true;
    form.append(state.stagedList, row, state.note);
    rootEl.replaceChildren(form);
    wireDrop(state, rootEl);
  }

  /** 首页挂载：搭输入框，登记到对话的联络点，供卡片里的选项发出。 */
  function mount(rootEl, deps) {
    const state = {
      deps, doc: deps.document, staged: [], disposed: false,
      newRequestId: typeof deps.newRequestId === "function" ? deps.newRequestId : () => root.crypto.randomUUID(),
    };
    build(state, rootEl);
    const link = XV1.conversation.channel(deps.document);
    const handle = {
      send: (text, files) => send(state, String(text || ""), Array.from(files || [])),
      /** 把一句话填进输入框并聚焦，不发出（会诊卡「我来定」之类）；光标放到末尾。 */
      prefill(text) {
        state.input.value = String(text || "");
        state.input.focus();
        const end = state.input.value.length;
        if (typeof state.input.setSelectionRange === "function") state.input.setSelectionRange(end, end);
      },
      /** 卸下：迟到的响应不再画，从联络点撤下。 */
      unmount() {
        state.disposed = true;
        if (link.composer === handle) link.composer = null;
      },
    };
    link.composer = handle;
    return handle;
  }

  XV1.composer = { mount, MAX_FILES, MAX_BYTES };
  XV1.home = XV1.home || {};
  XV1.home.composer = { mount };
})(globalThis);
