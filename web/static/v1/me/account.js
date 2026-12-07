// 「我 · 导出与注销」：POST /v2/me/export（202 {export_id}）后用注入的计时器轮询 GET /v2/me/export/{id}，
// 到 ready 给下载链接 /v2/me/export/{id}?download=1；离开本页即停。
// 注销：输入的邮箱（去空白、不分大小写）与自己的一致才可点，二次确认后 POST /v2/me/delete {email_confirmation}，202 后整页去 /login；
// 400（如十分钟内没登录过）显示服务端的话。另有「退出登录」：POST /v2/auth/logout 后整页去 /login。
// 退出与注销调接口之前，先让推送忘掉本机（N6 的 XV1.push.forgetDevice，N8 稿第 5.9 节请求 6）：没有就跳过，抛错记一条警告、照常往下走。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.mePages = XV1.mePages || {};
  const POLL_MS = 2000;

  /** 邮箱比较用的样子：去空白、转小写。 */
  function normalEmail(value) {
    return String(value || "").trim().toLowerCase();
  }

  /** 问一次导出状态：ready 给链接，failed 说明，其余过一会儿再问。 */
  async function poll(view, exportId) {
    const { ctx, kit } = view;
    view.timer = null;
    let res;
    try {
      res = await ctx.api.get("/v2/me/export/" + encodeURIComponent(exportId));
    } catch (err) {
      if (ctx.alive()) { view.exportStatus.textContent = kit.errorText(ctx.t, err); view.exportBtn.disabled = false; }
      return;
    }
    if (!ctx.alive()) return;
    if (res.status === "ready") {
      const link = kit.el(ctx.doc, "a", "xv1-button xv1-button--primary", ctx.t("me_export_download"));
      link.setAttribute("href", "/v2/me/export/" + encodeURIComponent(exportId) + "?download=1");
      link.setAttribute("download", "");
      link.setAttribute("data-role", "export-download");
      view.exportStatus.textContent = ctx.t("me_export_ready");
      view.exportLink.replaceChildren(link);
      view.exportBtn.disabled = false;
      return;
    }
    if (res.status === "failed") { view.exportStatus.textContent = ctx.t("me_export_failed"); view.exportBtn.disabled = false; return; }
    view.exportStatus.textContent = ctx.t("me_export_pending");
    view.timer = ctx.setTimeout(() => kit.report(poll(view, exportId)), POLL_MS);
  }

  /** 开始导出：拿到导出号就开始轮询。 */
  async function startExport(view) {
    const { ctx, kit } = view;
    view.exportBtn.disabled = true;
    view.exportLink.replaceChildren();
    view.exportStatus.textContent = ctx.t("me_export_pending");
    let res;
    try {
      res = await ctx.api.post("/v2/me/export");
    } catch (err) {
      if (ctx.alive()) { view.exportStatus.textContent = kit.errorText(ctx.t, err); view.exportBtn.disabled = false; }
      return;
    }
    if (!ctx.alive()) return;
    await poll(view, res.export_id);
  }

  /** 让推送忘掉本机的订阅：没有 XV1.push 就跳过；失败只记警告，不挡退出。 */
  async function forgetDevice() {
    const push = XV1.push;
    if (!push || typeof push.forgetDevice !== "function") return;
    try {
      await push.forgetDevice();
    } catch (err) {
      root.console.warn("xv1: could not forget this device's push subscription", err);
    }
  }

  /** 注销（确认之后）：202 整页去登录页；没办成显示服务端的话。 */
  async function deleteAccount(view) {
    const { ctx, kit } = view;
    view.deleteStatus.textContent = ctx.t("more_submitting");
    view.deleteBtn.disabled = true;
    await forgetDevice();
    try {
      await ctx.api.post("/v2/me/delete", { email_confirmation: view.email.value.trim() });
    } catch (err) {
      if (!ctx.alive()) return;
      view.deleteStatus.textContent = kit.errorText(ctx.t, err);
      view.deleteBtn.disabled = !matches(view);
      return;
    }
    XV1.api.clearLocalState(root);
    ctx.assign("/login");
  }

  /** 退出登录：整页去登录页。 */
  async function logout(view) {
    const { ctx, kit } = view;
    await forgetDevice();
    try {
      await ctx.api.post("/v2/auth/logout");
    } catch (err) {
      if (ctx.alive()) view.logoutStatus.textContent = kit.errorText(ctx.t, err);
      return;
    }
    XV1.api.clearLocalState(root);
    ctx.assign("/login");
  }

  /** 输入的邮箱与自己的是否一致。 */
  function matches(view) {
    const own = normalEmail(view.ctx.me && view.ctx.me.email);
    return own !== "" && normalEmail(view.email.value) === own;
  }

  /** 导出一块。 */
  function exportBlock(view) {
    const { ctx, kit } = view;
    const block = kit.section(ctx.doc, ctx.t("me_export_title"), "export");
    view.exportBtn = kit.button(ctx.doc, "xv1-button--primary", ctx.t("me_export_start"), "export");
    view.exportStatus = kit.status(ctx.doc, "export-status");
    view.exportLink = kit.el(ctx.doc, "div", "xv1-me-actions");
    view.exportBtn.addEventListener("click", () => kit.report(startExport(view)));
    const foot = kit.el(ctx.doc, "div", "xv1-me-foot");
    foot.append(view.exportBtn, view.exportStatus, view.exportLink);
    block.append(kit.el(ctx.doc, "p", "xv1-muted", ctx.t("me_export_hint")), foot);
    return block;
  }

  /** 注销一块：输邮箱、按钮（对上才可点）、二次确认。 */
  function deleteBlock(view) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const block = kit.section(doc, t("me_delete_title"), "delete");
    view.email = kit.input(doc, "email", "email_confirmation");
    view.email.setAttribute("autocomplete", "off");
    view.deleteBtn = kit.button(doc, "xv1-button--danger", t("me_delete_submit"), "delete");
    view.deleteBtn.disabled = true;
    view.deleteStatus = kit.status(doc, "delete-status");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(view.deleteBtn, view.deleteStatus);
    const sync = () => { view.deleteBtn.disabled = !matches(view); };
    view.email.addEventListener("input", sync);
    view.email.addEventListener("change", sync);
    view.deleteBtn.addEventListener("click", () => {
      if (!matches(view)) return;
      kit.confirmPanel(ctx, foot, t("me_delete_confirm"), t("me_delete_confirm_yes"), () => deleteAccount(view));
    });
    block.append(kit.el(doc, "p", "xv1-muted", t("me_delete_hint")), kit.field(doc, "xv1-me-delete-email", t("me_delete_email"), view.email), foot);
    return block;
  }

  /** 退出登录一块。 */
  function logoutBlock(view) {
    const { ctx, kit } = view;
    const block = kit.section(ctx.doc, ctx.t("me_logout_title"), "logout");
    const out = kit.button(ctx.doc, null, ctx.t("me_logout"), "logout");
    view.logoutStatus = kit.status(ctx.doc, "logout-status");
    out.addEventListener("click", () => kit.report(logout(view)));
    block.append(out, view.logoutStatus);
    return block;
  }

  // 脱敏代号高亮匹配（[PERSON_1]、[ORG_1]、[EMAIL_1]、[PHONE_1]、[SECRET] 等）
  const REDACTED_TOKEN = /(\[[A-Z]+(?:_\d+)?\])/g;

  /** 用纯 DOM 切分脱敏文字并高亮代号标记。 */
  function appendRedactedText(doc, parent, text) {
    const parts = String(text || "").split(REDACTED_TOKEN);
    for (let i = 0; i < parts.length; i += 1) {
      if (!parts[i]) continue;
      if (i % 2 === 1) {
        const mark = doc.createElement("mark");
        mark.className = "xv1-v3-redacted";
        mark.textContent = parts[i];
        parent.appendChild(mark);
      } else {
        parent.appendChild(doc.createTextNode(parts[i]));
      }
    }
  }

  /** 第三版「主动分享一段对话帮助改进管家」一块：选消息 → 预览脱敏稿 → 确认分享。 */
  function shareBlock(view) {
    const { ctx, kit } = view;
    const { doc, t } = ctx;
    const block = kit.section(doc, t("v3_share_title"), "share");
    block.appendChild(kit.el(doc, "p", "xv1-muted", t("v3_share_hint")));
    const pickerBox = kit.el(doc, "div", null);
    pickerBox.setAttribute("data-role", "share-picker");
    const previewBox = kit.el(doc, "div", "xv1-v3-preview-box");
    previewBox.setAttribute("data-role", "share-preview-box");
    previewBox.hidden = true;
    const previewBtn = kit.button(doc, null, t("v3_share_preview_btn"), "share-preview");
    const confirmBtn = kit.button(doc, "xv1-button--primary", t("v3_share_confirm_btn"), "share-confirm");
    confirmBtn.disabled = true;
    const shareStatus = kit.status(doc, "share-status");
    const foot = kit.el(doc, "div", "xv1-me-foot");
    foot.append(previewBtn, confirmBtn, shareStatus);
    block.append(pickerBox, previewBox, foot);

    const selected = new Set();
    let currentPreviewId = null;

    const resetPreview = () => {
      currentPreviewId = null;
      confirmBtn.disabled = true;
      previewBox.hidden = true;
      previewBox.replaceChildren();
    };

    const loadRecent = async () => {
      pickerBox.replaceChildren(kit.el(doc, "p", "xv1-muted", t("loading")));
      let res;
      try {
        res = await ctx.api.get("/v2/conversation/messages", { limit: 20 });
      } catch (err) {
        if (!ctx.alive()) return;
        if (err instanceof XV1.ApiError && err.status === 404) { block.hidden = true; return; }
        pickerBox.replaceChildren(kit.el(doc, "p", "xv1-error", kit.errorText(t, err)));
        return;
      }
      if (!ctx.alive()) return;
      const items = Array.isArray(res && res.items) ? res.items : [];
      if (!items.length) {
        pickerBox.replaceChildren(kit.el(doc, "p", "xv1-muted", t("v3_share_empty")));
        return;
      }
      const ul = kit.el(doc, "ul", "xv1-v3-share-list");
      for (const msg of items) {
        const li = kit.el(doc, "li", "xv1-v3-share-item");
        const label = kit.el(doc, "label", "xv1-v3-radio-option");
        const box = doc.createElement("input");
        box.type = "checkbox";
        box.setAttribute("data-message-id", String(msg.id));
        box.addEventListener("change", () => {
          if (box.checked) selected.add(String(msg.id));
          else selected.delete(String(msg.id));
          resetPreview();
        });
        const roleLabel = t(msg.role === "owner" ? "role_owner" : "role_butler");
        const snippet = String(msg.text || "").slice(0, 100);
        label.append(box, doc.createTextNode(roleLabel + ": " + snippet));
        li.appendChild(label);
        ul.appendChild(li);
      }
      pickerBox.replaceChildren(ul);
    };

    previewBtn.addEventListener("click", async () => {
      const ids = [...selected];
      if (!ids.length) { shareStatus.textContent = t("v3_share_need_select"); return; }
      previewBtn.disabled = true;
      confirmBtn.disabled = true;
      shareStatus.textContent = t("loading");
      try {
        const res = await ctx.api.post("/v2/evolution/shares/preview", { message_ids: ids });
        if (!ctx.alive()) return;
        currentPreviewId = res && res.preview_id ? String(res.preview_id) : null;
        previewBox.replaceChildren();
        previewBox.appendChild(kit.el(doc, "p", "xv1-muted", t("v3_share_preview_summary", { count: Number((res && res.redacted_entities) || 0) })));
        for (const turn of (res && res.turns) || []) {
          const p = kit.el(doc, "p", null);
          p.setAttribute("data-role", "redacted-turn");
          p.appendChild(kit.el(doc, "strong", null, t(turn.role === "owner" ? "role_owner" : "role_butler") + ": "));
          appendRedactedText(doc, p, turn.redacted_text);
          previewBox.appendChild(p);
        }
        previewBox.hidden = false;
        confirmBtn.disabled = !currentPreviewId;
        shareStatus.textContent = "";
      } catch (err) {
        if (!ctx.alive()) return;
        if (err instanceof XV1.ApiError && err.status === 404) { block.hidden = true; return; }
        shareStatus.textContent = kit.errorText(t, err);
      } finally {
        previewBtn.disabled = false;
      }
    });

    confirmBtn.addEventListener("click", async () => {
      if (!currentPreviewId) return;
      confirmBtn.disabled = true;
      shareStatus.textContent = t("more_submitting");
      try {
        const res = await ctx.api.post("/v2/evolution/shares/confirm", { preview_id: currentPreviewId });
        if (!ctx.alive()) return;
        const id = (res && (res.trajectory_id || res.share_id || res.id)) || currentPreviewId;
        shareStatus.textContent = t("v3_share_confirmed", { id: String(id) });
        resetPreview();
      } catch (err) {
        if (!ctx.alive()) return;
        shareStatus.textContent = kit.errorText(t, err);
        confirmBtn.disabled = false;
      }
    });

    kit.report(loadRecent());
    return block;
  }

  /** 组织视角下的账号说明块：隐藏个人注销防误触。 */
  function orgNoticeBlock(view) {
    const { ctx, kit } = view;
    const block = kit.section(ctx.doc, ctx.t("v3_org_account_notice_title"), "org-notice");
    block.appendChild(kit.el(ctx.doc, "p", "xv1-muted", ctx.t("v3_org_account_notice_body")));
    return block;
  }

  /** 画导出与注销页；离开时停掉轮询。 */
  function mount(host, ctx) {
    const view = { ctx, kit: ctx.kit, timer: null };
    const isV3 = Boolean(ctx.me && typeof ctx.me.kind === "string");
    const isOrg = Boolean(ctx.me && ctx.me.kind === "organization");
    const blocks = [exportBlock(view), logoutBlock(view)];
    if (isV3) blocks.push(shareBlock(view));
    blocks.push(isOrg ? orgNoticeBlock(view) : deleteBlock(view));
    host.replaceChildren(...blocks);
    return {
      unmount() {
        if (view.timer !== null) ctx.clearTimeout(view.timer);
        view.timer = null;
      },
    };
  }

  XV1.mePages.account = { mount };
})(globalThis);
