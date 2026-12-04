// 对话里的卡片：result（成果，点开走 artifact-viewer 槽位，槽位不在时给下载链接）、decision（同意 / 不同意）、concern（选项交给输入框发出）、undo（期限内可撤回），
// 以及管家的两种提议卡（L8）：soul_proposal（改魂，「照这样改」→ PUT /v2/soul {text}，即命令 steward.update_soul）、
// profile_proposal（改名字与 / 或对外名义，「照这样改」→ PUT /v2/butler/profile，只带提议了的那几项，即 steward.set_butler_name / set_outward_name）。
// 提议卡点「不用了」只在本页收起按钮，不发任何请求，魂与名字都不变。
//
// XV1.cards.render(card, ctx) -> 元素（不认识的 kind 记一条错误并给 null）。
// XV1.cards.renderAll(cards, ctx) -> 元素数组：一条消息的全部卡片；有订阅的卡（第二版）挂 xv1Dispose()，卸下页面时调用。同一判定的 draft 卡与 decision 卡
//   （decision.draft_ref == draft.draft_id 或 draft.decision_id == decision.decision_id）合成一张：
//   只调 draft 的渲染器 fn(draft, ctx, decision)，不再单独画那张 decision 卡；draft 没有登记渲染器时照旧逐张画。
// XV1.cards.register(kind, fn, {replace}) 登记一种卡片的渲染器 fn(card, ctx, paired?)（第二版的 v2/*.js 加载时登记）；
//   已有同名渲染器时抛错，除非 replace 为真。
// XV1.cards.kit：给 v2/*.js 用的帮手 { el, button, frame, groupFrame, statusLine, watchDecision, settledText, openArtifact(ctx, id, slot, status) }。
//   ctx = { api, t, document, formatDateTime(iso), now() -> 毫秒, sendText(text), viewer?,
//           stream, live（XV1.v2.live 的实例）, prefill(text), ownerName, timezone }
// decision 卡是第二版形状（带 wait_until / on_silence / basis / draft_ref 任一个键）时：外框 role=group 带 aria-labelledby，
//   加等待行与依据行（XV1.v2.waiting），订阅 governance.DecisionMade / SilenceSettled / DecisionWithdrawn（载荷 decision_id），
//   到了就收起按钮并写结果。第一版形状的 decision 卡与其余旧卡的 DOM 与以前逐字相同。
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

  let cardSeq = 0;
  /** 第二版卡片外框：同 frame，另加 role=group，以小标题 aria-labelledby（小标题带一个全页唯一的 id）。 */
  function groupFrame(ctx, kind, labelKey) {
    const box = frame(ctx, kind, labelKey);
    const id = "xv1-card-" + (++cardSeq);
    box.firstChild.setAttribute("id", id);
    box.setAttribute("role", "group");
    box.setAttribute("aria-labelledby", id);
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

  const DECISION_EVENTS = ["governance.DecisionMade", "governance.SilenceSettled", "governance.DecisionWithdrawn"];
  // 判定收尾的五种结果与文案键
  const SETTLED = {
    approved: "decision_approved", declined: "decision_declined", settled_done: "v2_decision_settled_done",
    settled_skipped: "v2_decision_settled_skipped", withdrawn: "v2_decision_withdrawn",
  };

  /** 一条收尾事件归成哪种结果。 */
  function outcomeOf(envelope) {
    const payload = envelope.payload || {};
    if (envelope.type === "governance.DecisionMade") return payload.resolution === "approved" ? "approved" : "declined";
    if (envelope.type === "governance.SilenceSettled") return payload.act ? "settled_done" : "settled_skipped";
    return "withdrawn";
  }

  /** 收尾结果的说明文字。 */
  function settledText(ctx, outcome) {
    return ctx.t(SETTLED[outcome]);
  }

  /**
   * 订阅一件判定的收尾事件（经 ctx.live.listen，没有时经 ctx.stream.subscribe）：本判定的到了就调 onSettled(outcome)，只调一次。
   * 返回取消订阅的函数；两者都没有时什么也不订。
   */
  function watchDecision(ctx, decisionId, onSettled) {
    const live = ctx.live && typeof ctx.live.listen === "function" ? ctx.live : null;
    const stream = ctx.stream && typeof ctx.stream.subscribe === "function" ? ctx.stream : null;
    if (!live && !stream) return () => {};
    let offs = [];
    const stop = () => { for (const off of offs) off(); offs = []; };
    const onEvent = envelope => {
      if (!envelope || !envelope.payload || envelope.payload.decision_id !== decisionId) return;
      stop();
      onSettled(outcomeOf(envelope));
    };
    offs = DECISION_EVENTS.map(type => (live ? live.listen(type, onEvent) : stream.subscribe(type, onEvent)));
    return stop;
  }

  /** 第二版判定卡的等待行与依据行；返回等待行（收尾时拿掉），没有时 null。 */
  function waitingLines(card, ctx, box) {
    const waiting = XV1.v2.waiting;
    const wait = waiting.line(ctx.document, card, { t: ctx.t, now: ctx.now, timezone: ctx.timezone });
    if (wait) box.append(wait);
    const basis = waiting.basisLine(ctx.document, card.basis, ctx.t);
    if (basis) box.append(basis);
    return wait;
  }

  /**
   * decision：摘要与「同意」「不同意」；POST /v2/decisions/{id} {approved}，定了之后按钮收起。
   * 第二版形状另有等待行、依据行与事件流收尾（见文件头）。
   */
  function decisionCard(card, ctx) {
    const v2 = Boolean(XV1.v2 && XV1.v2.waiting && XV1.v2.waiting.isV2(card));
    const box = v2 ? groupFrame(ctx, "decision", "card_decision_label") : frame(ctx, "decision", "card_decision_label");
    box.append(el(ctx.document, "p", "xv1-msg-card-title", card.summary));
    const wait = v2 ? waitingLines(card, ctx, box) : null;
    const actions = el(ctx.document, "div", "xv1-msg-card-actions");
    const yes = button(ctx.document, ctx.t("decision_approve"), "xv1-button--primary");
    const no = button(ctx.document, ctx.t("decision_decline"));
    yes.setAttribute("data-action", "approve");
    no.setAttribute("data-action", "decline");
    // 第二版：可读名带上对象（摘要）；第一版形状不加，DOM 与以前逐字相同
    if (v2) for (const [b, key] of [[yes, "v2_decision_approve_named"], [no, "v2_decision_decline_named"]]) b.setAttribute("aria-label", XV1.v2.waiting.named(ctx.t, key, card.summary));
    actions.append(yes, no);
    box.append(actions);
    const status = statusLine(ctx, box);
    const stop = v2 ? watchDecision(ctx, card.decision_id, outcome => {
      actions.remove();
      if (wait) wait.remove();
      box.setAttribute("data-decided", outcome);
      status.textContent = settledText(ctx, outcome);
    }) : () => {};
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
      if (result && result.ok) {
        stop();
        actions.remove();
        if (wait) wait.remove();
        box.setAttribute("data-decided", approved ? "approved" : "declined");
      } else { yes.disabled = false; no.disabled = false; }
    };
    yes.addEventListener("click", () => { decide(true); });
    no.addEventListener("click", () => { decide(false); });
    if (v2) box.xv1Dispose = stop;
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

  /** 提议没办成时的说明：接口错误带的理由，其余一律「没办成」。 */
  function proposalError(ctx, err) {
    if (err instanceof XV1.ApiError && err.message) return ctx.t("decision_not_done", { reason: err.message });
    return ctx.t("card_failed");
  }

  /**
   * 提议卡的两个按钮：「照这样改」调 apply()（发请求），办成后收起按钮；「不用了」只收起按钮、不发请求。
   * 没办成时说明理由，按钮恢复可点。
   */
  function proposalActions(ctx, box, apply) {
    const actions = el(ctx.document, "div", "xv1-msg-card-actions");
    const yes = button(ctx.document, ctx.t("proposal_apply"), "xv1-button--primary");
    const no = button(ctx.document, ctx.t("proposal_dismiss"));
    yes.setAttribute("data-action", "apply");
    no.setAttribute("data-action", "dismiss");
    actions.append(yes, no);
    box.append(actions);
    const status = statusLine(ctx, box);
    yes.addEventListener("click", async () => {
      yes.disabled = true;
      no.disabled = true;
      try {
        await apply();
      } catch (err) {
        root.console.error("xv1: proposal could not be applied", err);
        status.textContent = proposalError(ctx, err);
        yes.disabled = false;
        no.disabled = false;
        return;
      }
      actions.remove();
      box.setAttribute("data-applied", "true");
      status.textContent = ctx.t("proposal_applied");
    });
    no.addEventListener("click", () => {
      actions.remove();
      box.setAttribute("data-dismissed", "true");
      status.textContent = ctx.t("proposal_dismissed");
    });
  }

  /** soul_proposal：摘要与提议的魂全文（只当文字）；「照这样改」→ PUT /v2/soul {text}。 */
  function soulProposalCard(card, ctx) {
    const box = frame(ctx, "soul_proposal", "card_soul_proposal_label");
    box.append(el(ctx.document, "p", "xv1-msg-card-title", card.summary));
    box.append(el(ctx.document, "pre", "xv1-msg-card-quote", card.text));
    proposalActions(ctx, box, () => ctx.api.put("/v2/soul", { text: card.text }));
    return box;
  }

  /** profile_proposal：摘要，提议了的名字、对外名义各一行（null 的不显示）；「照这样改」只发提议了的那几项。 */
  function profileProposalCard(card, ctx) {
    const box = frame(ctx, "profile_proposal", "card_profile_proposal_label");
    box.append(el(ctx.document, "p", "xv1-msg-card-title", card.summary));
    const body = {};
    if (card.name !== null && card.name !== undefined) {
      body.name = card.name;
      box.append(el(ctx.document, "p", "xv1-msg-card-meta", ctx.t("card_profile_name", { name: card.name })));
    }
    if (card.outward_mode !== null && card.outward_mode !== undefined) {
      body.outward_mode = card.outward_mode;
      const mode = ctx.t(OUTWARD_KEYS[card.outward_mode] || "outward_unknown");
      box.append(el(ctx.document, "p", "xv1-msg-card-meta", ctx.t("card_profile_outward", { mode })));
    }
    proposalActions(ctx, box, () => ctx.api.put("/v2/butler/profile", body));
    return box;
  }

  // 对外名义三种取值的文案键（与 server/contexts/steward/domain/soul.py 的 OUTWARD_MODES 一致）
  const OUTWARD_KEYS = {
    "owner_confirmed_as_owner;grant_as_butler": "outward_confirmed_or_granted",
    always_as_owner: "outward_always_as_owner",
    always_as_butler: "outward_always_as_butler",
  };

  const RENDERERS = {
    result: resultCard, decision: decisionCard, concern: concernCard, undo: undoCard,
    soul_proposal: soulProposalCard, profile_proposal: profileProposalCard,
  };

  /** 登记一种卡片的渲染器；同名已有时抛错（replace 为真时换掉）。 */
  function register(kind, fn, opts) {
    if (typeof kind !== "string" || !kind) throw new TypeError("cards: register needs a kind");
    if (typeof fn !== "function") throw new TypeError("cards: register needs a function");
    if (Object.prototype.hasOwnProperty.call(RENDERERS, kind) && !(opts && opts.replace)) throw new Error("cards: renderer already registered: " + kind);
    RENDERERS[kind] = fn;
  }

  /** 按 kind 画一张卡片；不认识的 kind 记一条错误、不画。 */
  function render(card, ctx) {
    const fn = card && Object.prototype.hasOwnProperty.call(RENDERERS, card.kind) ? RENDERERS[card.kind] : null;
    if (!fn) { root.console.error("xv1: unknown card kind", card); return null; }
    return fn(card, ctx);
  }

  /** 一条消息里同一判定的拟稿卡与判定卡配对：返回 Map(拟稿卡下标 -> 判定卡下标)。 */
  function pairDrafts(cards) {
    const pairs = new Map();
    const taken = new Set();
    cards.forEach((card, i) => {
      if (!card || card.kind !== "draft") return;
      const j = cards.findIndex((other, k) => !taken.has(k) && other && other.kind === "decision"
        && ((other.draft_ref && other.draft_ref === card.draft_id) || (card.decision_id && card.decision_id === other.decision_id)));
      if (j >= 0) { pairs.set(i, j); taken.add(j); }
    });
    return pairs;
  }

  /** 画一条消息的全部卡片（合成规则见文件头）；返回画出来的元素（不含 null）。 */
  function renderAll(cards, ctx) {
    const list = Array.isArray(cards) ? cards : [];
    const draftFn = Object.prototype.hasOwnProperty.call(RENDERERS, "draft") ? RENDERERS.draft : null;
    const pairs = draftFn ? pairDrafts(list) : new Map();
    const merged = new Set(pairs.values());
    const out = [];
    list.forEach((card, i) => {
      if (merged.has(i)) return;
      const node = pairs.has(i) ? draftFn(card, ctx, list[pairs.get(i)]) : render(card, ctx);
      if (node) out.push(node);
    });
    return out;
  }

  XV1.cards = {
    viewable, render, renderAll, register, artifactViewer: null,
    kit: { el, button, frame, groupFrame, statusLine, watchDecision, settledText, openArtifact },
  };
})(globalThis);
