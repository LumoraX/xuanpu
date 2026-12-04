// 第二版四种面板（拟稿、授权、查证、会诊）共用的机制。XV1.v2.panel 的函数都收面板状态
// p = { kind（XV1.v2.live 的种类）, id, ctx, t, doc, box, offs, status, confirm（确认槽位）, redraw(), view, phase, busy, noLive? }：
//   live、follow(p, refetch)（只开一次；取到写 view/phase 并 redraw）、dispose、say(p, text, alert)、failText、
//   run(p, request, onOk, stay)（stay 为假时办完作废重取；返回结果或 null）、confirm(p, origin, textKey, onYes)、newKey、
//   keepFocus(p, draw)（重画会换掉按钮：焦点原在卡内按钮上，画完还给同 data-action / data-target 的新按钮）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v2 = XV1.v2 || {};
  const kit = () => XV1.cards.kit;

  /** 卡片上下文里的现时取用实例。 */
  function live(p) {
    if (!p.live) p.live = p.ctx.live || XV1.v2.live.of({ api: p.ctx.api, stream: p.ctx.stream || null, document: p.doc });
    return p.live;
  }

  /** 撤下全部订阅。 */
  function dispose(p) {
    p.disposed = true;
    for (const off of p.offs.splice(0)) off();
  }

  /** 面板到过页面、现在又不在了：撤下订阅，之后的回调不再画。 */
  function detached(p) {
    if (p.box.isConnected) { p.seen = true; return false; }
    if (p.seen) { dispose(p); return true; }
    return false;
  }

  /** 开始现取（只开一次）；refetch 时缓存里那份是旧的才作废（免得和事件流的作废重复取）。 */
  function follow(p, refetch) {
    if (p.disposed || p.noLive) return;
    const l = live(p);
    if (refetch && (p.watching || l.peek(p.kind, p.id))) l.invalidate(p.kind, p.id);
    if (p.watching) return;
    p.watching = true;
    p.offs.push(l.watch(p.kind, p.id, view => {
      if (detached(p)) return;
      p.view = view;
      p.phase = "ok";
      p.redraw();
    }, reason => {
      if (detached(p)) return;
      p.phase = reason === "gone" ? "gone" : "failed";
      p.redraw();
    }));
  }

  /** 把一行结果写进状态行（role=status）或告警行（role=alert）。 */
  function say(p, text, alert) {
    p.status.textContent = alert ? "" : text;
    if (alert) {
      if (!p.alert) {
        p.alert = kit().el(p.doc, "p", "xv1-msg-card-status xv1-draft-alert");
        p.alert.setAttribute("role", "alert");
        p.status.before(p.alert);
      }
      p.alert.textContent = text;
    } else if (p.alert) { p.alert.remove(); p.alert = null; }
  }

  /** 接口错误说给主人听：4xx 带理由，其余「没办成」。 */
  function failText(p, err) {
    if (err instanceof XV1.ApiError && err.status < 500 && err.message) return p.t("decision_not_done", { reason: err.message });
    return p.t("card_failed");
  }

  /** 办一件事（期间 p.busy）；ok=false 照理由说，抛错按 failText 说。 */
  async function run(p, request, onOk, stay) {
    p.busy = true;
    p.redraw();
    say(p, "");
    let result = null;
    let error = null;
    try { result = await request(); } catch (err) { error = err; }
    p.busy = false;
    if (error) {
      if (!(error instanceof XV1.ApiError)) root.console.warn("xv1: " + p.kind + " action failed: " + p.id, error);
      say(p, failText(p, error), true);
    } else if (result && result.ok === false) say(p, p.t("decision_not_done", { reason: String(result.reason || p.t("card_failed")) }), true);
    else if (onOk) onOk(result);
    p.redraw();
    if (!error && !stay) follow(p, true);
    return error ? null : result;
  }

  /** 焦点给卡里 data-action 与 data-target 都对得上的按钮。 */
  function focusAction(box, action, target) {
    const b = [...box.querySelectorAll('[data-action="' + action + '"]')].find(x => x.getAttribute("data-target") === target);
    if (b) b.focus();
  }

  /** 见文件头。 */
  function keepFocus(p, draw) {
    const a = p.doc.activeElement;
    const action = a && a !== p.box && p.box.contains(a) ? a.getAttribute("data-action") : null;
    draw();
    if (action && !a.isConnected) focusAction(p.box, action, a.getAttribute("data-target"));
  }

  /** 卡内二次确认：焦点进「确定」，取消或 Esc 回到原按钮。 */
  function confirm(p, origin, textKey, onYes) {
    const back = () => { focusAction(p.box, origin.getAttribute("data-action"), origin.getAttribute("data-target")); };
    const box = kit().el(p.doc, "div", "xv1-draft-confirm");
    box.setAttribute("data-role", "confirm");
    const text = kit().el(p.doc, "p", "xv1-msg-card-meta", p.t(textKey));
    text.setAttribute("data-role", "confirm-text");
    const yes = kit().button(p.doc, p.t("v2_confirm_ok"), "xv1-button--primary");
    const no = kit().button(p.doc, p.t("v2_confirm_cancel"));
    yes.setAttribute("data-action", "confirm");
    no.setAttribute("data-action", "confirm-cancel");
    yes.addEventListener("click", () => { box.remove(); onYes(); });
    no.addEventListener("click", () => { box.remove(); back(); });
    box.addEventListener("keydown", event => { if (event.key === "Escape") { box.remove(); back(); } });
    box.append(text, yes, no);
    p.confirm.replaceChildren(box);
    yes.focus();
  }

  /** 新的 Idempotency-Key：有 randomUUID 用它，没有（非安全上下文）用随机字节拼。 */
  function newKey() {
    const c = root.crypto;
    if (c && typeof c.randomUUID === "function") return c.randomUUID();
    return Array.from(c.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
  }

  XV1.v2.panel = { live, follow, dispose, detached, say, failText, run, confirm, newKey, keepFocus };
})(globalThis);
