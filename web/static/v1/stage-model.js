// 舞台模型：把 /v2/stage 与流帧里的 StageEvent 归并成状态，再算成皮肤要的 {cast, poses, beats}。纯函数，不碰 DOM、不发请求。
//
// 接口：
//   XV1.stageModel.empty() -> state
//   XV1.stageModel.reduce(state, stageEvent) -> state：没有 event_ref 的、重复的（同一 event_ref）原样返回 state（不编造）；
//     其余按 at 排序插入（同一时刻按到达顺序），最多留 MAX_EVENTS 条（丢最早的）。
//   XV1.stageModel.toScene(state, t) -> {cast, poses, beats, groups, events}：
//     cast：["butler", "artisan:<id>"…]（匠人按首次出场排）；poses[key] 是皮肤 settle 的形状；
//     waiting_for_owner 的角色 pose="asking"、red=true、气泡 t("waiting_for_you")；其余气泡是 action 原文（只当文字）；
//     beats：每条事件一个 {type: "step", actor, text, event_ref, waiting}（皮肤画不出可以忽略）；
//     groups：按 commission_id 归组（无委托的 commission_id 为 null），组按首条事件的时间排。
//   XV1.stageModel.actorKey(actor)：butler → "butler"，artisan → "artisan:<id>"，其余（主人、连接、系统）不上场给 null。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const MAX_EVENTS = 500;

  /** 空状态。 */
  function empty() {
    return { events: [], arrivals: 0 };
  }

  /** 事件的时间（毫秒）；解析不了的排在最前并记一条警告（不改原文）。 */
  function timeOf(event) {
    const time = Date.parse(event.at);
    if (Number.isNaN(time)) {
      root.console.warn("xv1: stage event has an unreadable time", event.event_ref, event.at);
      return -Infinity;
    }
    return time;
  }

  /** 归并一条舞台事件（见文件头）；不改传入的 state。 */
  function reduce(state, event) {
    const base = state || empty();
    if (!event || typeof event.event_ref !== "string" || !event.event_ref) return base;
    if (base.events.some(entry => entry.event.event_ref === event.event_ref)) return base;
    const entry = { event, time: timeOf(event), order: base.arrivals };
    const events = [...base.events, entry].sort((a, b) => a.time - b.time || a.order - b.order);
    return { events: events.slice(-MAX_EVENTS), arrivals: base.arrivals + 1 };
  }

  /** 角色键：只有管家与匠人上场。 */
  function actorKey(actor) {
    if (!actor || typeof actor !== "object") return null;
    if (actor.kind === "butler") return "butler";
    if (actor.kind === "artisan" && actor.id) return "artisan:" + actor.id;
    return null;
  }

  /** 一个角色此刻的样子：等主人定的举手、标红、气泡「等你定」；其余在干活，气泡是动作原文。 */
  function poseFor(key, event, t) {
    if (event.waiting_for_owner === true) {
      return { at: "home", pose: "asking", face: "open", red: true, bubble: t("waiting_for_you"), waiting: true, event_ref: event.event_ref };
    }
    const where = key === "butler" ? { at: "home" } : { at: "station", station: "bench" };
    return { ...where, pose: "working", face: "open", red: false, bubble: String(event.action), waiting: false, event_ref: event.event_ref };
  }

  /** 按委托归组，组按首条事件的时间排（事件已按时间排好）。 */
  function groupsOf(events) {
    const groups = new Map();
    for (const event of events) {
      const id = typeof event.commission_id === "string" && event.commission_id ? event.commission_id : null;
      if (!groups.has(id)) groups.set(id, { commission_id: id, events: [] });
      groups.get(id).events.push(event);
    }
    return [...groups.values()];
  }

  /** 算场景（见文件头）。t 是注入的翻译函数。 */
  function toScene(state, t) {
    if (typeof t !== "function") throw new TypeError("stageModel.toScene needs t");
    const events = (state || empty()).events.map(entry => entry.event);
    const cast = ["butler"];
    const poses = {};
    const beats = [];
    for (const event of events) {
      const key = actorKey(event.actor);
      if (!key) continue;
      if (!cast.includes(key)) cast.push(key);
      poses[key] = poseFor(key, event, t);
      beats.push({ type: "step", actor: key, text: String(event.action), event_ref: event.event_ref, waiting: event.waiting_for_owner === true });
    }
    return { cast, poses, beats, groups: groupsOf(events), events };
  }

  XV1.stageModel = { empty, reduce, toScene, actorKey, MAX_EVENTS };
})(globalThis);
