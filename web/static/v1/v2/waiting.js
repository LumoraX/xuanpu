// 「等我」的等待行与依据行（N8 稿第 5.4 节）：等到几点、到时打算、已到点、一直等；卡片与概览共用。
//
// XV1.v2.waiting：
//   isV2(decision) -> bool：是不是第二版的形状（带 wait_until / on_silence / basis / draft_ref / action 任一个键）。
//     /v2/decisions 在第二版下五个键总在（空为 null）；卡片上为空不出键，所以五个都没有的卡当第一版、不画等待行。
//   text(decision, opts) -> 文字 | null：opts = { t, now(毫秒，缺省 Date.now()), timezone, locale(zh/en，缺省当前语言), held }；
//     held 为真（久不回的盯守已改成 held）写「已改成一直等你定」；第一版形状给 null。24 小时以内的加「（还有 N 小时 / 分钟）」。
//   basisText(basis, t) -> 文字 | null：「依据：你亲口说的 / 长期授权 / 久不回的规则」。
//   line(doc, decision, opts) -> <p data-role="wait-line"> | null：一行等待说明，登记进全页计时器；aria-live="off"，倒计时不打扰读屏。
//     opts 同 text（now 可以是函数）；行从页面上拿掉后计时器自动不再管它。
//   basisLine(doc, basis, t) -> <p data-role="basis-line"> | null。
//   holdButton(doc, decisionId, opts) -> <button data-action="hold">「到点也别自己办」：opts = { t, api, onHeld(), onFail(文字) }；
//     点了发 POST /v2/commands/silence.hold {decision_id, reason}（reason 取语言包，≤ 80 字），成功调 onHeld，被拒或出错调 onFail 并放开按钮。
//   named(t, key, text) -> 文字：按钮可读名带上对象，t(key, {name})，name 是 text 截到 40 字（超出加「…」）。
//   refresh()：立刻重算所有还在页面上的等待行；stats() -> { ticks, lines }（测试用：计时器跑了几次、现在管着几行）。
//   全页只有一个 60 秒的计时器，有等待行时才开；页面隐藏（visibilitychange）时停，回来时先重算一次再接着走。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v2 = XV1.v2 || {};
  const KEYS = ["wait_until", "on_silence", "basis", "draft_ref", "action"];
  const TAGS = { zh: "zh-CN", en: "en" };
  const MINUTE = 60000;
  const HOUR = 60 * MINUTE;
  const DAY = 24 * HOUR;
  const BASIS_KEYS = { owner_said: "v2_basis_owner_said", grant: "v2_basis_grant", silence_rule: "v2_basis_silence_rule" };
  const entries = new Set();
  const state = { timer: null, ticks: 0, doc: null, onVisibility: null };

  /** 是不是第二版的形状。 */
  function isV2(decision) {
    return Boolean(decision) && KEYS.some(key => Object.prototype.hasOwnProperty.call(decision, key));
  }

  /** 按主人时区写「12月9日 15:00」/「Dec 9, 15:00」；时间不合法时抛错。 */
  function formatWhen(t, iso, timezone, locale) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) throw new RangeError("waiting: invalid time " + iso);
    const tag = TAGS[locale];
    const zone = timezone || undefined;
    const day = new Intl.DateTimeFormat(tag, { month: locale === "en" ? "short" : "long", day: "numeric", timeZone: zone }).format(date);
    const time = new Intl.DateTimeFormat(tag, { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: zone }).format(date);
    return t("v2_wait_time", { date: day, time });
  }

  /** 还剩多久（24 小时以内才写）：满一小时按小时向下取整，不满按分钟（至少 1 分钟）。 */
  function leftText(t, ms) {
    if (!(ms > 0) || ms >= DAY) return null;
    if (ms >= HOUR) { const count = Math.floor(ms / HOUR); return count === 1 ? t("v2_wait_left_hour") : t("v2_wait_left_hours", { count }); }
    const count = Math.max(1, Math.floor(ms / MINUTE));
    return count === 1 ? t("v2_wait_left_minute") : t("v2_wait_left_minutes", { count });
  }

  /** 等待行的文字（规则见文件头）。 */
  function text(decision, opts) {
    const o = opts || {};
    const t = o.t || XV1.i18n.t;
    if (!isV2(decision)) return null;
    if (o.held) return t("v2_wait_held");
    if (!decision.wait_until) return t("v2_wait_none");
    const now = typeof o.now === "function" ? o.now() : (o.now ?? Date.now());
    const due = Date.parse(decision.wait_until);
    if (Number.isNaN(due)) throw new RangeError("waiting: invalid wait_until " + decision.wait_until);
    if (due <= now) return t("v2_wait_due");
    const time = formatWhen(t, decision.wait_until, o.timezone, o.locale || XV1.i18n.locale());
    // on_silence 不是 do 的（skip，或结果不明时的空）一律按「先不办」说，不替主人许诺会办
    const main = t(decision.on_silence === "do" ? "v2_wait_do" : "v2_wait_skip", { time });
    const left = leftText(t, due - now);
    return left ? t("v2_wait_with_left", { text: main, left }) : main;
  }

  /** 依据行的文字；没有依据或不认识的给 null。 */
  function basisText(basis, t) {
    const key = BASIS_KEYS[basis];
    if (!key) return null;
    const tr = t || XV1.i18n.t;
    return tr("v2_basis", { basis: tr(key) });
  }

  /** 重算一行；行不在页面上了就撤下登记。 */
  function redraw(entry) {
    if (!entry.node.isConnected) { entries.delete(entry); return; }
    entry.node.textContent = text(entry.decision, entry.opts);
  }

  /** 重算全部还在页面上的等待行；一行也没有了就停计时器。 */
  function refresh() {
    for (const entry of [...entries]) redraw(entry);
    if (!entries.size) stop();
  }

  /** 页面是不是隐藏着。 */
  function hidden() {
    return Boolean(state.doc && state.doc.visibilityState === "hidden");
  }

  /** 停计时器。 */
  function stop() {
    if (state.timer !== null) { root.clearInterval(state.timer); state.timer = null; }
  }

  /** 开计时器（已开、页面隐藏、没有行时不开）。 */
  function start() {
    if (state.timer !== null || hidden() || !entries.size) return;
    state.timer = root.setInterval(() => { state.ticks += 1; refresh(); }, MINUTE);
  }

  /** 第一次登记时挂上 visibilitychange：隐藏就停，回来先重算再开。 */
  function watchVisibility(doc) {
    if (state.doc === doc) return;
    if (state.doc && state.onVisibility) state.doc.removeEventListener("visibilitychange", state.onVisibility);
    state.doc = doc;
    state.onVisibility = () => {
      if (hidden()) { stop(); return; }
      refresh();
      start();
    };
    doc.addEventListener("visibilitychange", state.onVisibility);
  }

  /** 一行等待说明（见文件头）。 */
  function line(doc, decision, opts) {
    const value = text(decision, opts);
    if (value === null) return null;
    const node = doc.createElement("p");
    node.className = "xv1-wait-line";
    node.setAttribute("data-role", "wait-line");
    node.setAttribute("aria-live", "off");
    node.textContent = value;
    // 有截止时间且没改成一直等的，才需要按分钟重算
    if (decision.wait_until && !(opts && opts.held)) {
      entries.add({ node, decision, opts: opts || {} });
      watchVisibility(doc);
      start();
    }
    return node;
  }

  /** 一行依据；没有依据给 null。 */
  function basisLine(doc, basis, t) {
    const value = basisText(basis, t);
    if (value === null) return null;
    const node = doc.createElement("p");
    node.className = "xv1-msg-card-meta xv1-basis-line";
    node.setAttribute("data-role", "basis-line");
    node.textContent = value;
    return node;
  }

  /** 「到点也别自己办」按钮（见文件头）。 */
  function holdButton(doc, decisionId, opts) {
    const t = opts.t;
    const node = doc.createElement("button");
    node.type = "button";
    node.className = "xv1-button";
    node.textContent = t("v2_wait_hold");
    node.setAttribute("data-action", "hold");
    node.addEventListener("click", async () => {
      node.disabled = true;
      let result;
      try {
        result = await opts.api.post("/v2/commands/silence.hold", { decision_id: decisionId, reason: t("v2_wait_hold_reason") });
      } catch (err) {
        root.console.error("xv1: silence.hold failed: " + decisionId, err);
        node.disabled = false;
        opts.onFail(t("card_failed"));
        return;
      }
      if (!result || result.ok === false) {
        node.disabled = false;
        opts.onFail(t("decision_not_done", { reason: String(result && result.reason ? result.reason : t("card_failed")) }));
        return;
      }
      opts.onHeld();
    });
    return node;
  }

  /** 见文件头。 */
  function named(t, key, text) {
    const chars = [...String(text || "").trim()];
    return t(key, { name: chars.length > 40 ? chars.slice(0, 40).join("") + "\u2026" : chars.join("") });
  }

  XV1.v2.waiting = {
    isV2, text, basisText, line, basisLine, holdButton, refresh, formatWhen, named,
    stats: () => ({ ticks: state.ticks, lines: entries.size }),
  };
})(globalThis);
