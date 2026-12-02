// 对话里的四种卡片：result（成果，点开走 artifact-viewer 槽位，槽位不在时给下载链接）、decision（同意 / 不同意）、concern（选项交给输入框发出）、undo（期限内可撤回）。
//
// XV1.cards.render(card, ctx) -> 元素（不认识的 kind 记一条错误并给 null）。
//   ctx = { api, t, document, formatDateTime(iso), now() -> 毫秒, sendText(text), viewer? }
//   viewer(container, artifact) -> bool：成果查看器的钩子。缺省依次看 XV1.cards.artifactViewer、
//   旧插件宿主 XuanpuPluginHost.renderArtifact（第一版页上还没加载它）；都画不了时退回 /v2/files/{file_id} 的链接。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};

  /** 建一个带类名与文字的元素。 */
  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** 建一个按钮（type=button，不会误提交表单）。 */
  function button(doc, text, className) {
    const node = el(doc, "button", "xv1-button" + (className ? " " + className : ""), text);
    node.type = "button";
    return node;
  }

  /** 卡片外框：类名带上 kind，第一行是这类卡片的小标题。 */
  function frame(ctx, kind, labelKey) {
    const box = el(ctx.document, "div", "xv1-msg-card xv1-msg-card--" + kind);
    box.setAttribute("data-card", kind);
    box.append(el(ctx.document, "p", "xv1-msg-card-label", ctx.t(labelKey)));
    return box;
  }

  /** 卡片里的一行状态说明（role=status，读屏会念）。 */
  function statusLine(ctx, box) {
    const line = el(ctx.document, "p", "xv1-msg-card-status");
    line.setAttribute("role", "status");
    box.append(line);
    return line;
  }

  // 浏览器会当活内容执行的类型（与服务端 /v2/files 的规则一致：html、svg、xml、js 及 *+xml）。
  // 匠人产出的这类文件不交给任何查看器，只给下载链接（服务端以纯文本附件 + nosniff 发出）。
  const ACTIVE_TYPES = new Set([
    "text/html", "application/xhtml+xml", "image/svg+xml", "text/xml", "application/xml",
    "text/javascript", "application/javascript", "application/ecmascript", "text/ecmascript",
    "application/x-javascript", "text/xsl",
  ]);

  /** 这个类型能不能交给查看器：活内容（含 *+xml）与没写类型的都不行。 */
  function viewable(contentType) {
    const base = String(contentType || "").split(";", 1)[0].trim().toLowerCase();
    return base !== "" && !ACTIVE_TYPES.has(base) && !base.endsWith("+xml");
  }

  /** 成果查看器：注入的钩子优先，其次 XV1.cards.artifactViewer，再次旧插件宿主；都没有时给 null。 */
  function pickViewer(ctx) {
    if (typeof ctx.viewer === "function") return ctx.viewer;
    if (typeof XV1.cards.artifactViewer === "function") return XV1.cards.artifactViewer;
    const host = root.XuanpuPluginHost;
    if (host && typeof host.renderArtifact === "function") {
      return (container, artifact) => host.renderArtifact(container, { ...artifact, mime_type: artifact.content_type }, null);
    }
    return null;
  }

  /** 成果的下载链接：/v2/files/{file_id}?version=，文字是成果的名字。 */
  function fileLink(ctx, artifact) {
    const link = el(ctx.document, "a", "xv1-msg-card-file", artifact.name || artifact.id);
    const version = artifact.version === undefined || artifact.version === null ? "" : "?version=" + encodeURIComponent(artifact.version);
    link.setAttribute("href", "/v2/files/" + encodeURIComponent(artifact.file_id) + version);
    link.setAttribute("download", artifact.name || "");
    link.setAttribute("rel", "noopener");
    return link;
  }

  /** 打开一份成果：先取 /v2/artifacts/{id}，交给查看器；画不了就放一个下载链接。 */
  async function openArtifact(ctx, id, slot, status) {
    status.textContent = ctx.t("loading");
    let artifact;
    try {
      artifact = await ctx.api.get("/v2/artifacts/" + encodeURIComponent(id));
    } catch (err) {
      root.console.error("xv1: artifact failed to load: " + id, err);
      status.textContent = ctx.t("card_failed");
      return false;
    }
    status.textContent = "";
    slot.replaceChildren();
    const viewer = viewable(artifact.content_type) ? pickViewer(ctx) : null;
    if (viewer && viewer(slot, artifact) === true) return true;
    slot.append(fileLink(ctx, artifact));
    return true;
  }

  /** result：标题与每份成果一个「打开」；打开后按钮换成查看器或下载链接。 */
  function resultCard(card, ctx) {
    const box = frame(ctx, "result", "card_result_label");
    box.append(el(ctx.document, "p", "xv1-msg-card-title", card.title));
    const status = statusLine(ctx, box);
    for (const id of card.artifact_ids || []) {
      const slot = el(ctx.document, "div", "xv1-msg-card-artifact");
      slot.setAttribute("data-artifact-id", id);
      const open = button(ctx.document, ctx.t("card_result_open"), "xv1-button--quiet");
      open.addEventListener("click", () => {
        open.disabled = true;
        openArtifact(ctx, id, slot, status).then(done => { if (!done) open.disabled = false; });
      });
      slot.append(open);
      box.insertBefore(slot, status);
    }
    return box;
  }

  /** 拍板之后：按服务端结果说明已同意 / 已拒绝，或没办成的原因。 */
  function decisionOutcome(ctx, result, approved) {
    if (result && result.ok) return ctx.t(approved ? "decision_approved" : "decision_declined");
    const reason = result && result.reason ? String(result.reason) : ctx.t("card_failed");
    return ctx.t("decision_not_done", { reason });
  }

  /** decision：摘要与「同意」「不同意」；POST /v2/decisions/{id} {approved}，定了之后按钮收起。 */
  function decisionCard(card, ctx) {
    const box = frame(ctx, "decision", "card_decision_label");
    box.append(el(ctx.document, "p", "xv1-msg-card-title", card.summary));
    const actions = el(ctx.document, "div", "xv1-msg-card-actions");
    const yes = button(ctx.document, ctx.t("decision_approve"), "xv1-button--primary");
    const no = button(ctx.document, ctx.t("decision_decline"));
    yes.setAttribute("data-action", "approve");
    no.setAttribute("data-action", "decline");
    actions.append(yes, no);
    box.append(actions);
    const status = statusLine(ctx, box);
    const decide = async approved => {
      yes.disabled = true;
      no.disabled = true;
      let result;
      try {
        result = await ctx.api.post("/v2/decisions/" + encodeURIComponent(card.decision_id), { approved });
      } catch (err) {
        root.console.error("xv1: decision failed: " + card.decision_id, err);
        status.textContent = ctx.t("card_failed");
        yes.disabled = false;
        no.disabled = false;
        return;
      }
      status.textContent = decisionOutcome(ctx, result, approved);
      if (result && result.ok) { actions.remove(); box.setAttribute("data-decided", approved ? "approved" : "declined"); }
      else { yes.disabled = false; no.disabled = false; }
    };
    yes.addEventListener("click", () => { decide(true); });
    no.addEventListener("click", () => { decide(false); });
    return box;
  }

  /** concern：摘要与每个选项一个按钮；点了把选项作为一句话交给输入框发出。 */
  function concernCard(card, ctx) {
    const box = frame(ctx, "concern", "card_concern_label");
    box.append(el(ctx.document, "p", "xv1-msg-card-title", card.summary));
    const actions = el(ctx.document, "div", "xv1-msg-card-actions");
    const status = statusLine(ctx, box);
    for (const option of card.options || []) {
      const choice = button(ctx.document, option);
      choice.addEventListener("click", () => {
        for (const other of actions.querySelectorAll("button")) other.disabled = true;
        choice.setAttribute("aria-pressed", "true");
        try {
          ctx.sendText(option);
        } catch (err) {
          root.console.error("xv1: concern option could not be sent", err);
          status.textContent = ctx.t("card_failed");
          for (const other of actions.querySelectorAll("button")) other.disabled = false;
        }
      });
      actions.append(choice);
    }
    box.insertBefore(actions, status);
    return box;
  }

  /** 撤回的结果说明：成功、过期（409）、其他失败。 */
  function undoOutcome(ctx, result, err) {
    if (err) return err instanceof XV1.ApiError && err.status === 409 ? ctx.t("undo_expired") : ctx.t("card_failed");
    return result && result.ok ? ctx.t("undo_done") : ctx.t("decision_not_done", { reason: String((result && result.reason) || ctx.t("card_failed")) });
  }

  /** undo：摘要、期限，期限内给「撤回」→ POST /v2/undo/{undo_id}；过期了只说明不再给按钮。 */
  function undoCard(card, ctx) {
    const box = frame(ctx, "undo", "card_undo_label");
    box.append(el(ctx.document, "p", "xv1-msg-card-title", card.summary));
    const status = statusLine(ctx, box);
    const expires = Date.parse(card.expires_at);
    if (!(expires > ctx.now())) { status.textContent = ctx.t("undo_expired"); return box; }
    box.insertBefore(el(ctx.document, "p", "xv1-msg-card-meta", ctx.t("undo_until", { time: ctx.formatDateTime(card.expires_at) })), status);
    const undo = button(ctx.document, ctx.t("undo"));
    undo.setAttribute("data-action", "undo");
    undo.addEventListener("click", async () => {
      if (!(expires > ctx.now())) { undo.remove(); status.textContent = ctx.t("undo_expired"); return; }
      undo.disabled = true;
      let result = null;
      let error = null;
      try {
        result = await ctx.api.post("/v2/undo/" + encodeURIComponent(card.undo_id), {});
      } catch (err) {
        root.console.error("xv1: undo failed: " + card.undo_id, err);
        error = err;
      }
      status.textContent = undoOutcome(ctx, result, error);
      if (result && result.ok) { undo.remove(); box.setAttribute("data-undone", "true"); }
      else if (error && error.status === 409) undo.remove();
      else undo.disabled = false;
    });
    box.insertBefore(undo, status);
    return box;
  }

  const RENDERERS = { result: resultCard, decision: decisionCard, concern: concernCard, undo: undoCard };

  /** 按 kind 画一张卡片；不认识的 kind 记一条错误、不画。 */
  function render(card, ctx) {
    const fn = card && RENDERERS[card.kind];
    if (!fn) { root.console.error("xv1: unknown card kind", card); return null; }
    return fn(card, ctx);
  }

  XV1.cards = { viewable, render, artifactViewer: null };
})(globalThis);
