// 舞台宿主：先 GET /v2/stage 取最近一批与 last_seq，再吃共用事件流帧里的 stage 字段（seq 大于 last_seq 的）；
// 没有 event_ref 的事件不画，每条记一条 console.warn（舞台不编造，只画接口给的）。
//
// - 皮肤经旧入口的 XuanpuStage 注册表挂（stage-skins.js，原样复用），默认小院；选中的皮肤没注册、这台设备画不了
//   或挂载抛错时退回小院，并在角上写明原因。
// - 画质三档：high（要 WebGL 2，选中的皮肤带动画）→ low（小院，只对齐不播动画）→ flat（宿主自己列一串动作文字）。
//   没有 WebGL 2 直接 low 并在角上说明；开场 5 秒内平均帧时间超过 50 毫秒降一档并说明（帧经注入的 raf 与时钟量）。
// - 右上角两个控件：「画面」选皮肤、「天眼」开关。偏好经 XuanpuStage.configure 注入：读 /v2/me 的 preferences{skin, tianyan}，
//   写 PUT /v2/me/preferences {skin?, tianyan?}；皮肤自己的偏好（skinPrefs）只存本机 localStorage（不是秘密），存不了就只在内存。
// - 天眼打开时按需加载 tianyan.js（XV1.tianyan.open），交给它舞台区域里的一个容器与回放接口；关掉时容器整个移除。
//
// 测试可在挂载前设 XV1.stageHost.env = { webgl2: () => bool, raf(fn), now() } 替换设备探测、帧回调与时钟。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const COURTYARD = "builtin:courtyard";
  const BUILTIN = "builtin:";
  const PREFS_KEY = "xv1.stage.skin_prefs";
  const SKIN_NAME = /^[a-z][a-z0-9._:-]{0,62}$/;
  const MEASURE_MS = 5000;
  const SLOW_FRAME_MS = 50;
  const MAX_MEASURED_GAP_MS = 500;
  const WORLD_THROTTLE_MS = 1000;
  const EMPTY_WORLD = { todos: [], events: [], reminders: [], matters: [], booksCount: 0 };
  const STATION_ROUTES = {
    tv: "/space/todos", todos: "/space/todos",
    books: "/space/files", cabinet: "/space/matters", matters: "/space/matters",
    reminders: "/more/reminders", calendar: "/more/calendar",
  };
  const FLAT_LIMIT = 30;
  const NEXT_TIER = { high: "low", low: "flat", flat: "flat" };
  const SKIN_LABELS = { "builtin:courtyard": "stage_skin_courtyard", "builtin:control-center": "stage_skin_control_center" };

  /** 建一个带类名与文字的元素。 */
  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** 这台设备有没有 WebGL 2；探测出错记一条警告并当作没有。 */
  function detectWebGL2(doc) {
    try {
      if (!root.WebGL2RenderingContext) return false;
      const canvas = doc.createElement("canvas");
      return Boolean(typeof canvas.getContext === "function" && canvas.getContext("webgl2"));
    } catch (err) {
      root.console.warn("xv1: stage cannot probe WebGL 2; treating it as unavailable", err);
      return false;
    }
  }

  /** 设备探测、帧回调与时钟：测试注入的优先，否则用浏览器的。 */
  function deviceEnv(doc) {
    const injected = XV1.stageHost.env || {};
    return {
      webgl2: injected.webgl2 || (() => detectWebGL2(doc)),
      raf: injected.raf || (fn => root.requestAnimationFrame(fn)),
      now: injected.now || (() => root.performance.now()),
    };
  }

  /** 读本机记的皮肤偏好；取不到记一条警告并从空的开始（只在内存）。 */
  function readSkinPrefs() {
    try {
      const raw = root.localStorage.getItem(PREFS_KEY);
      if (raw === null || raw === undefined) return {};
      const value = JSON.parse(raw);
      if (value && typeof value === "object" && !Array.isArray(value)) return value;
      root.console.warn("xv1: stage ignores malformed skin preferences in local storage");
      return {};
    } catch (err) {
      root.console.warn("xv1: stage cannot read skin preferences; keeping them in memory", err);
      return {};
    }
  }

  /** 记下皮肤偏好；存不下记一条警告（本次打开期间仍在内存里有效）。 */
  function writeSkinPrefs(value) {
    // 退出登录、注销清掉本机状态之后不再写回
    if (XV1.api && XV1.api.localWritesAllowed === false) return;
    try {
      root.localStorage.setItem(PREFS_KEY, JSON.stringify(value || {}));
    } catch (err) {
      root.console.warn("xv1: stage cannot store skin preferences; they last only for this visit", err);
    }
  }

  /** 皮肤插件 id → 服务端的皮肤名：builtin:<名> 存 <名>，小院存 courtyard；存不下的名字抛错（由 XuanpuStage 记控制台）。 */
  function serverSkin(id) {
    if (!id || id === COURTYARD) return "courtyard";
    const name = id.startsWith(BUILTIN) ? id.slice(BUILTIN.length) : id;
    if (!SKIN_NAME.test(name)) throw new Error("xv1: skin id cannot be saved to the account: " + id);
    return name;
  }

  /** 服务端的皮肤名 → 皮肤插件 id；没有时给 null（即小院）。 */
  function pluginSkin(name) {
    if (typeof name !== "string" || !name || name === "courtyard") return null;
    if (name.includes(":") || name.includes(".")) return name;
    return BUILTIN + name;
  }

  /** 服务端是否启用了第三版。 */
  function isV3(view) {
    return Boolean(view.deps && view.deps.me && typeof view.deps.me.kind === "string");
  }

  /** 注入 XuanpuStage 的偏好读写：跟着账号走（/v2/me 与 PUT /v2/me/preferences）；第三版同步 skin_prefs 并保留本机回退。 */
  function accountPrefs(view) {
    return {
      async load() {
        const prefs = view.preferences || {};
        const local = readSkinPrefs();
        const remote = isV3(view) && prefs.skin_prefs && typeof prefs.skin_prefs === "object" ? prefs.skin_prefs : {};
        return { skin: pluginSkin(prefs.skin), mode: prefs.tianyan === true ? "dev" : "normal", skinPrefs: { ...local, ...remote } };
      },
      async save(patch) {
        const body = {};
        if ("skin" in patch) body.skin = serverSkin(patch.skin);
        if ("mode" in patch) body.tianyan = patch.mode === "dev";
        if ("skinPrefs" in patch) {
          writeSkinPrefs(patch.skinPrefs);
          if (isV3(view)) body.skin_prefs = patch.skinPrefs || {};
        }
        if (!Object.keys(body).length) return;
        try {
          const res = await view.deps.api.put("/v2/me/preferences", body);
          if (res && res.preferences) view.preferences = res.preferences;
        } catch (err) {
          // 后端暂未放开 skin_prefs 时静默退回本机 localStorage，仍保存 skin / tianyan
          if ("skin_prefs" in body && err instanceof XV1.ApiError && (err.status === 400 || err.status === 422)) {
            delete body.skin_prefs;
            if (Object.keys(body).length) {
              const res = await view.deps.api.put("/v2/me/preferences", body);
              if (res && res.preferences) view.preferences = res.preferences;
            }
            return;
          }
          throw err;
        }
      },
    };
  }

  /** 皮肤在选择框里的名字：内置的按语言，其余用注册时的标题（只当文字）。 */
  function skinLabel(view, id, title) {
    return SKIN_LABELS[id] ? view.t(SKIN_LABELS[id]) : String(title || id);
  }

  /** 角上的说明：画质、皮肤、取数三类，各至多一句。 */
  function drawNotes(view) {
    const lines = [view.notes.tier, view.notes.skin, view.notes.data].filter(Boolean);
    view.note.replaceChildren(...lines.map(line => el(view.doc, "p", null, line)));
    view.note.hidden = !lines.length;
  }

  /** 右上角的「画面」选择框：列出注册的皮肤，画不了的置灰。 */
  function drawPicker(view) {
    const Stage = root.XuanpuStage;
    const chosen = Stage.chosen();
    const options = Stage.skins().map(skin => {
      const option = el(view.doc, "option", null, skinLabel(view, skin.id, skin.title));
      option.value = skin.id;
      option.disabled = !skin.available;
      option.selected = skin.id === chosen;
      return option;
    });
    view.picker.replaceChildren(...options);
    view.picker.value = chosen;
  }

  /** 搭舞台骨架：控件、画布、平铺列表、角上说明。 */
  function buildDom(view) {
    const { doc, t } = view;
    const controls = el(doc, "div", "xv1-stage-controls");
    const pick = el(doc, "label", "xv1-stage-pick");
    view.picker = el(doc, "select");
    view.picker.setAttribute("data-role", "skin-picker");
    view.picker.addEventListener("change", () => root.XuanpuStage.choose(view.picker.value));
    pick.append(el(doc, "span", null, t("stage_picture")), view.picker);
    view.toggle = el(doc, "button", "xv1-button xv1-stage-tianyan", t("tianyan"));
    view.toggle.type = "button";
    view.toggle.setAttribute("data-role", "tianyan-toggle");
    view.toggle.setAttribute("aria-pressed", "false");
    view.toggle.addEventListener("click", () => {
      root.XuanpuStage.setMode(root.XuanpuStage.mode() === "dev" ? "normal" : "dev");
    });
    controls.append(pick, view.toggle);
    view.canvas = el(doc, "div", "xv1-stage-canvas");
    view.canvas.setAttribute("data-role", "stage-canvas");
    view.flat = el(doc, "ol", "xv1-stage-flat");
    view.flat.setAttribute("data-role", "stage-flat");
    view.flat.hidden = true;
    view.note = el(doc, "div", "xv1-stage-note");
    view.note.setAttribute("data-role", "stage-note");
    view.note.setAttribute("aria-live", "polite");
    view.note.hidden = true;
    view.el.replaceChildren(view.canvas, view.flat, view.note, controls);
  }

  /** 平铺档：宿主自己列出最近的动作文字；等主人定的标「等你定」。 */
  function drawFlat(view, scene) {
    const items = scene.events.slice(-FLAT_LIMIT).map(event => {
      const item = el(view.doc, "li", event.waiting_for_owner === true ? "xv1-stage-step is-waiting" : "xv1-stage-step");
      item.setAttribute("data-event-ref", event.event_ref);
      item.append(el(view.doc, "span", null, String(event.action)));
      if (event.waiting_for_owner === true) item.append(el(view.doc, "span", "xv1-stage-ask", view.t("waiting_for_you")));
      return item;
    });
    if (!items.length) items.push(el(view.doc, "li", "xv1-muted", view.t("stage_empty")));
    view.flat.replaceChildren(...items);
  }

  /** 皮肤画出错：选中的不是小院就把它标坏、退回小院；小院也坏了就降到平铺。重画放到下一个微任务，避免嵌套。 */
  function skinFailed(view, err) {
    root.console.error("xv1: stage skin failed while drawing", view.activeId, err);
    if (view.tier === "high" && view.activeId && view.activeId !== COURTYARD) {
      view.broken.add(view.activeId);
      root.XuanpuStage.fail(view.activeId, "");
    } else {
      view.tier = "flat";
      view.notes.tier = view.t("stage_note_skin_broken");
    }
    schedule(view);
  }

  /** 把当前已取到的世界状态（待办/日程/提醒/事项/资料数）同步给已挂载的皮肤。 */
  function applyWorld(view) {
    if (!view.scene || typeof view.scene.setWorld !== "function" || !view.world) return;
    try {
      view.scene.setWorld(view.world);
    } catch (err) {
      skinFailed(view, err);
    }
  }

  /** 按当前状态（或天眼回放的状态）画：平铺档列文字；否则交给皮肤 cast / play / settle 并同步世界状态。fresh 时不补播旧动作。 */
  function drawNow(view, fresh) {
    const scene = view.replaying ? view.replayScene : XV1.stageModel.toScene(view.state, view.t);
    view.flat.hidden = view.tier !== "flat";
    if (view.tier === "flat" || !view.scene) { drawFlat(view, scene); return; }
    try {
      view.scene.cast(scene.cast);
      const unseen = scene.beats.filter(beat => !view.played.has(beat.event_ref));
      for (const beat of unseen) view.played.add(beat.event_ref);
      if (!fresh && !view.replaying && view.tier === "high" && unseen.length && typeof view.scene.play === "function") view.scene.play(unseen);
      view.scene.settle(scene.poses);
      if (typeof view.scene.setWorld === "function" && view.world) view.scene.setWorld(view.world);
    } catch (err) {
      skinFailed(view, err);
    }
  }

  /** 点舞台上的看板/书架/档案柜或大屏按钮时跳到对应页面。 */
  function openTarget(view, key) {
    const path = STATION_ROUTES[key];
    if (path && view.deps && typeof view.deps.navigate === "function") view.deps.navigate(path);
  }

  /** 给皮肤的宿主回调：角色外观用小院的画法（有就用），站点与大屏点击跳对应视图。 */
  function hostCallbacks(view) {
    const art = root.Courtyard && root.Courtyard.art;
    return {
      look: key => (art ? art.resolveLook(art.loadLooks(), key) : {}),
      onSelect: () => {},
      onStationClick: key => openTarget(view, key),
      open: target => openTarget(view, target),
    };
  }

  /** low 档：不论选的是哪个，直接挂小院。 */
  function mountCourtyard(view) {
    const def = root.XuanpuPluginHost && root.XuanpuPluginHost.get(COURTYARD);
    if (!def || !def.skin || typeof def.skin.create !== "function") throw new Error("xv1: courtyard skin is not registered");
    const scene = def.skin.create(view.canvas, hostCallbacks(view));
    if (!scene) throw new Error("xv1: courtyard skin returned no scene");
    view.activeId = COURTYARD;
    view.notes.skin = "";
    return scene;
  }

  /** 第三方皮肤安全沙盒挂载：强制 sandbox="allow-scripts"（绝无 allow-same-origin）与 no-referrer。 */
  function createSandboxScene(view, def) {
    const frame = el(view.doc, "iframe", "xv1-stage-sandbox-frame");
    frame.setAttribute("sandbox", "allow-scripts");
    frame.setAttribute("referrerpolicy", "no-referrer");
    frame.setAttribute("title", skinLabel(view, def.plugin_id, def.title));
    frame.setAttribute("src", String(def.entry_url || ""));
    frame.setAttribute("data-skin-id", String(def.plugin_id));
    view.canvas.appendChild(frame);
    const post = (op, data) => {
      if (frame.contentWindow && typeof frame.contentWindow.postMessage === "function") {
        frame.contentWindow.postMessage({ type: "xuanpu:stage", op, data }, "*");
      }
    };
    return {
      cast: keys => { post("cast", keys || []); },
      settle: poses => { post("settle", poses || {}); },
      play: beats => { post("play", beats || []); },
      setMode: mode => { post("mode", mode); },
      destroy: () => { if (typeof frame.remove === "function") frame.remove(); },
    };
  }

  /** high 档：挂本人选的皮肤（第三方皮肤强制走 sandbox_iframe，其余走 XuanpuStage），并说明为什么没用上选的那个。 */
  function mountChosen(view) {
    const Stage = root.XuanpuStage;
    const chosen = Stage.chosen();
    const listed = Stage.skins().find(skin => skin.id === chosen);
    const def = root.XuanpuPluginHost && root.XuanpuPluginHost.get(chosen);
    if (def && def.mode === "sandbox_iframe" && def.entry_url && !view.broken.has(chosen)) {
      view.activeId = def.plugin_id;
      view.notes.skin = "";
      return createSandboxScene(view, def);
    }
    let reason = "";
    if (chosen !== COURTYARD) {
      if (!listed) reason = "stage_skin_missing";
      else if (!listed.available) reason = "stage_skin_unsupported";
      else if (view.broken.has(chosen)) reason = "stage_skin_failed";
    }
    const scene = Stage.createScene(view.canvas, hostCallbacks(view));
    if (!scene) throw new Error("xv1: no stage skin could be mounted");
    view.activeId = Stage.activeId();
    if (!reason && view.activeId !== chosen) reason = "stage_skin_failed";
    view.notes.skin = reason ? view.t(reason, { name: skinLabel(view, chosen, listed && listed.title) }) : "";
    return scene;
  }

  /** 卸下当前皮肤。 */
  function destroyScene(view) {
    const scene = view.scene;
    view.scene = null;
    view.activeId = null;
    if (scene && typeof scene.destroy === "function") {
      try { scene.destroy(); } catch (err) { root.console.error("xv1: stage skin failed to unmount", err); }
    }
    view.canvas.replaceChildren();
  }

  /** 按当前档位重挂皮肤并画一遍；挂不上就降到平铺并说明。之后开始量帧。 */
  function render(view) {
    if (view.disposed) return;
    const gen = ++view.gen;
    destroyScene(view);
    if (view.tier !== "flat") {
      try {
        const chosenId = root.XuanpuStage && root.XuanpuStage.chosen();
        const chosenDef = chosenId && root.XuanpuPluginHost && root.XuanpuPluginHost.get(chosenId);
        const sandboxChosen = Boolean(chosenDef && chosenDef.mode === "sandbox_iframe" && chosenDef.entry_url && !view.broken.has(chosenId));
        view.scene = view.tier === "low" && !sandboxChosen ? mountCourtyard(view) : mountChosen(view);
      } catch (err) {
        root.console.error("xv1: stage skin failed to mount; listing actions instead", err);
        destroyScene(view);
        view.tier = "flat";
        view.notes.tier = view.t("stage_note_skin_broken");
      }
    }
    if (view.tier === "flat") view.notes.skin = "";
    view.el.setAttribute("data-tier", view.tier);
    if (view.activeId) view.el.setAttribute("data-skin", view.activeId);
    else view.el.removeAttribute("data-skin");
    view.played = new Set();
    drawNow(view, true);
    drawPicker(view);
    drawNotes(view);
    if (view.tier !== "flat" && gen === view.gen) measure(view, gen);
  }

  /** 下一个微任务里重挂（皮肤切换、注册变化、画出错之后）。 */
  function schedule(view) {
    if (view.renderQueued) return;
    view.renderQueued = true;
    root.queueMicrotask(() => { view.renderQueued = false; render(view); });
  }

  /** 舞台此刻可见（标签页在前台且首页没被切页隐藏）；不可见时不量帧，免得节流误判成卡顿。 */
  function isStageVisible(view) {
    if (view.doc.visibilityState === "hidden") return false;
    if (view.el && typeof view.el.closest === "function" && view.el.closest("[hidden]")) return false;
    return true;
  }

  /** 量开场 5 秒可见期间的平均帧时间；超过 50 毫秒降一档并说明。隐藏、后台或单次长停顿（如切标签、下载模块）不计入。 */
  function measure(view, gen) {
    let last = null;
    let activeMs = 0;
    let frames = 0;
    const step = () => {
      if (view.disposed || gen !== view.gen) return;
      const now = view.env.now();
      if (!isStageVisible(view)) { last = null; view.env.raf(step); return; }
      if (last !== null) {
        const dt = now - last;
        if (dt > 0 && dt < MAX_MEASURED_GAP_MS) { activeMs += dt; frames += 1; }
      }
      last = now;
      if (activeMs < MEASURE_MS) { view.env.raf(step); return; }
      if (frames && activeMs / frames > SLOW_FRAME_MS) {
        view.tier = NEXT_TIER[view.tier];
        view.notes.tier = view.t("stage_note_slow");
        render(view);
      }
    };
    view.env.raf(step);
  }

  /** 收一条舞台事件：缺 event_ref 的丢弃并警告一次；其余归并进状态，redraw 时立即画。 */
  function accept(view, event, redraw) {
    if (!event || typeof event.event_ref !== "string" || !event.event_ref) {
      root.console.warn("xv1: stage dropped an event without event_ref", event);
      return;
    }
    view.state = XV1.stageModel.reduce(view.state, event);
    if (redraw) drawNow(view, false);
  }

  /** 收到事务或资料变更事件后节流重拉舞台世界状态，让看板实时更新。 */
  async function refreshWorld(view) {
    if (view.disposed) return;
    try {
      const body = await view.deps.api.get("/v2/stage");
      if (view.disposed) return;
      view.world = body && body.world && typeof body.world === "object" ? body.world : EMPTY_WORLD;
      applyWorld(view);
    } catch (err) {
      if (!view.disposed) root.console.warn("xv1: stage could not refresh world", err);
    }
  }

  function queueWorldRefresh(view) {
    if (view.disposed) return;
    if (view.worldTimer) { view.worldPending = true; return; }
    refreshWorld(view);
    view.worldTimer = root.setTimeout(() => {
      view.worldTimer = null;
      if (view.worldPending && !view.disposed) {
        view.worldPending = false;
        refreshWorld(view);
      }
    }, WORLD_THROTTLE_MS);
  }

  /** 流帧：首批取回之前先攒着；之后只吃 seq 大于 last_seq 的（带 stage 的画动作，agenda/vault 刷新看板）。 */
  function onFrame(view, envelope) {
    if (!view.loaded) { view.pending.push(envelope); return; }
    const seq = Number(envelope && envelope.seq);
    if (!(seq > view.lastSeq)) return;
    const type = typeof (envelope && envelope.type) === "string" ? envelope.type : "";
    const worldChanged = type.startsWith("agenda.") || type.startsWith("vault.");
    if (!envelope.stage && !worldChanged) return;
    view.lastSeq = seq;
    if (envelope.stage) accept(view, envelope.stage, true);
    if (worldChanged) queueWorldRefresh(view);
  }

  /**
   * 共用事件流由舞台定起点：取到 last_seq 时先 seed 再开读（之前的事件已在首批里，不必重放）；
   * 取不到时照样开读（从流已记住的位置起，只会多补发，不会漏）。流不支持这两个方法时什么也不做。
   */
  function startSharedStream(view, lastSeq) {
    const stream = view.deps.stream;
    if (!stream) return;
    if (lastSeq !== null && typeof stream.seed === "function") stream.seed(lastSeq);
    if (typeof stream.start === "function") stream.start();
  }

  /** 首批：GET /v2/stage；取不到就在角上说明，之后照样接流。 */
  async function loadInitial(view) {
    let head = null;
    try {
      const body = await view.deps.api.get("/v2/stage");
      if (view.disposed) return;
      for (const event of Array.isArray(body.events) ? body.events : []) accept(view, event, false);
      if (body && body.world && typeof body.world === "object") view.world = body.world;
      view.lastSeq = Number(body.last_seq) || 0;
      head = view.lastSeq;
    } catch (err) {
      if (view.disposed) return;
      root.console.error("xv1: stage could not load /v2/stage", err);
      view.notes.data = view.t("stage_unavailable");
      drawNotes(view);
    }
    startSharedStream(view, head);
    view.loaded = true;
    const pending = view.pending;
    view.pending = [];
    drawNow(view, true);
    for (const envelope of pending) onFrame(view, envelope);
  }

  /** 天眼回放：画回放出来的状态（不播动画）；live 回到实时。 */
  function replay(view, state) {
    view.replaying = true;
    view.replayScene = XV1.stageModel.toScene(state, view.t);
    drawNow(view, true);
  }
  function live(view) {
    if (!view.replaying) return;
    view.replaying = false;
    view.replayScene = null;
    drawNow(view, true);
  }

  /** 关天眼：容器整个移除、它的流由它自己关掉，舞台回到实时。 */
  function closeTianyan(view) {
    view.tianyanGen += 1;
    const handle = view.tianyan;
    view.tianyan = null;
    if (handle && typeof handle.close === "function") {
      try { handle.close(); } catch (err) { root.console.error("xv1: tianyan failed to close", err); }
    }
    if (view.tianyanBox) { view.tianyanBox.remove(); view.tianyanBox = null; }
    live(view);
  }

  /** 开天眼：按需加载 tianyan.js，在舞台区域里给它一个容器。 */
  function openTianyan(view) {
    const gen = ++view.tianyanGen;
    view.tianyan = { pending: true };
    view.tianyanBox = el(view.doc, "div", "xv1-stage-tianyan-box");
    view.tianyanBox.setAttribute("data-role", "tianyan");
    view.el.append(view.tianyanBox);
    view.deps.loader.load("tianyan.js").then(() => {
      if (gen !== view.tianyanGen || view.disposed) return;
      view.tianyan = XV1.tianyan.open(view.tianyanBox, {
        api: view.deps.api, t: view.t, document: view.doc, formatDateTime: view.deps.formatDateTime,
        stage: { replay: state => replay(view, state), live: () => live(view) },
      });
    }).catch(err => {
      if (gen !== view.tianyanGen) return;
      root.console.error("xv1: tianyan failed to open", err);
      view.tianyan = null;
      if (view.tianyanBox) view.tianyanBox.replaceChildren(el(view.doc, "p", "xv1-error", view.t("tianyan_load_failed")));
    });
  }

  /** 天眼开关跟着视图：按钮状态、舞台标记、开或关。 */
  function syncTianyan(view) {
    const on = root.XuanpuStage.mode() === "dev";
    view.toggle.setAttribute("aria-pressed", on ? "true" : "false");
    view.el.setAttribute("data-tianyan", on ? "on" : "off");
    if (on && !view.tianyan) openTianyan(view);
    else if (!on && view.tianyan) closeTianyan(view);
  }

  /** 第三版：从 GET /v2/plugins/ui 拉取主人已启用的第三方舞台皮肤，强制以 sandbox_iframe 注册进 XuanpuPluginHost；404 静默退回内置。 */
  async function loadThirdPartySkins(view) {
    if (!isV3(view) || !root.XuanpuPluginHost) return;
    let res;
    try {
      res = await view.deps.api.get("/v2/plugins/ui");
    } catch (err) {
      if (view.disposed) return;
      if (err instanceof XV1.ApiError && err.status === 404) return;
      root.console.warn("xv1: stage could not load third-party skins", err);
      return;
    }
    if (view.disposed) return;
    const items = Array.isArray(res && res.items) ? res.items : (Array.isArray(res && res.plugins) ? res.plugins : []);
    let added = false;
    for (const item of items) {
      if (!item || !item.plugin_id || !item.entry_url) continue;
      const slots = Array.isArray(item.slots) ? item.slots : (item.slot ? [item.slot] : []);
      if (!slots.includes("stage-skin")) continue;
      const perms = Array.isArray(item.bridge_permissions) ? [...item.bridge_permissions] : ["stage.observe"];
      if (!perms.includes("stage.observe")) perms.push("stage.observe");
      root.XuanpuPluginHost.register({
        plugin_id: String(item.plugin_id),
        title: String(item.title || item.display_name || item.plugin_id),
        slot: "stage-skin",
        mode: "sandbox_iframe",
        source_layer: "L1_artisan",
        version: String(item.version || "1.0.0"),
        entry_url: String(item.entry_url),
        bridge_permissions: perms,
      });
      view.remoteSkins.push(String(item.plugin_id));
      added = true;
    }
    if (added && root.XuanpuStage) {
      root.XuanpuStage.pluginsChanged();
      drawPicker(view);
      if (view.remoteSkins.includes(root.XuanpuStage.chosen())) schedule(view);
    }
  }

  /** 读偏好、挂皮肤、接视图变化。 */
  async function boot(view) {
    const Stage = root.XuanpuStage;
    await loadThirdPartySkins(view);
    if (view.disposed) return;
    await Stage.load();
    if (view.disposed) return;
    view.offChange = Stage.onChange(reason => {
      if (view.disposed) return;
      if (reason === "mode") { syncTianyan(view); return; }
      if (reason === "skin" && view.hasWebgl2 && view.tier !== "high") {
        view.tier = "high";
        view.notes.tier = "";
      }
      schedule(view);
    });
    render(view);
    syncTianyan(view);
  }

  /** 卸下：关天眼、停接流、卸皮肤、忘掉这位主人的选择与动态注册的第三方皮肤。 */
  function unmount(view) {
    view.disposed = true;
    view.gen += 1;
    closeTianyan(view);
    if (view.unsubscribe) view.unsubscribe();
    if (view.worldTimer) { root.clearTimeout(view.worldTimer); view.worldTimer = null; }
    if (view.offChange) view.offChange();
    if (view.offResize) view.offResize();
    destroyScene(view);
    if (root.XuanpuPluginHost) {
      for (const id of view.remoteSkins.splice(0)) root.XuanpuPluginHost.unregister(id);
    }
    if (root.XuanpuStage) root.XuanpuStage.forget();
    view.el.replaceChildren();
  }

  /** 窗口尺寸变化时刷新皮肤可选状态；原先因窗口偏窄没挂上的皮肤变得可用时自动切上。 */
  function onResize(view) {
    if (view.disposed || !root.XuanpuStage) return;
    drawPicker(view);
    const chosen = root.XuanpuStage.chosen();
    const listed = root.XuanpuStage.skins().find(skin => skin.id === chosen);
    if (view.tier === "high" && chosen && chosen !== view.activeId && listed && listed.available && !view.broken.has(chosen)) {
      schedule(view);
    }
  }

  /** 挂到 #xv1-stage（见文件头）；返回 {unmount}。 */
  function mount(rootEl, deps) {
    const doc = deps.document || root.document;
    const view = {
      deps, doc, t: deps.t, el: rootEl, env: deviceEnv(doc), preferences: (deps.me && deps.me.preferences) || {},
      state: XV1.stageModel.empty(), world: null, worldTimer: null, worldPending: false, loaded: false, pending: [], lastSeq: 0, played: new Set(), broken: new Set(),
      hasWebgl2: true, tier: "high", notes: { tier: "", skin: "", data: "" }, scene: null, activeId: null, gen: 0,
      renderQueued: false, replaying: false, replayScene: null, tianyan: null, tianyanBox: null, tianyanGen: 0,
      disposed: false, unsubscribe: null, offChange: null, offResize: null, remoteSkins: [],
    };
    rootEl.classList.add("xv1-stage-host");
    buildDom(view);
    view.hasWebgl2 = Boolean(view.env.webgl2());
    if (!view.hasWebgl2) { view.tier = "low"; view.notes.tier = view.t("stage_note_no_webgl2"); }
    if (typeof root.addEventListener === "function") {
      const handler = () => onResize(view);
      root.addEventListener("resize", handler);
      view.offResize = () => { if (typeof root.removeEventListener === "function") root.removeEventListener("resize", handler); };
    }
    const Stage = root.XuanpuStage;
    if (!Stage) throw new Error("xv1: stage-skins.js (XuanpuStage) is not loaded");
    Stage.configure({ prefs: accountPrefs(view) });
    const stream = deps.stream;
    if (stream && typeof stream.subscribe === "function") view.unsubscribe = stream.subscribe("*", envelope => onFrame(view, envelope));
    loadInitial(view);
    boot(view).catch(err => {
      root.console.error("xv1: stage failed to start", err);
      view.tier = "flat";
      view.notes.tier = view.t("stage_note_skin_broken");
      render(view);
    });
    return { unmount: () => unmount(view) };
  }

  XV1.stageHost = { mount, serverSkin, pluginSkin, env: null, COURTYARD };
  XV1.home = XV1.home || {};
  XV1.home.stage = { mount };
})(globalThis);
