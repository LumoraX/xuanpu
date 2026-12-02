// 测试替身：旧入口的小院场景（courtyard-scene.js）用 innerHTML 拼常量插画，假 DOM 不支持；
// harness.coreScripts() 用这份替身顶替它，记下宿主对场景的每次调用（小院自身的画法由 tests/web/courtyard_behavior.cjs 覆盖）。
// 记录：globalThis.__courtyard.scenes[i] = { host, calls: [[方法, 参数]…], destroyed }；create 可被 __courtyard.failCreate 置为抛错。
"use strict";
(function () {
  const record = globalThis.__courtyard = globalThis.__courtyard || { scenes: [], failCreate: false };
  /** 建一个记账的假场景：在宿主里放一个占位元素。 */
  function create(host) {
    if (record.failCreate) throw new Error("stub courtyard: create failed on purpose");
    const node = host.ownerDocument.createElement("div");
    node.setAttribute("data-role", "courtyard-stub");
    host.appendChild(node);
    const scene = { host, calls: [], destroyed: false };
    record.scenes.push(scene);
    const log = name => (...args) => { scene.calls.push([name, JSON.parse(JSON.stringify(args))]); };
    return {
      cast: log("cast"), settle: log("settle"), play: log("play"), select: log("select"), setWorld: log("setWorld"), restyle: log("restyle"),
      idle: () => Promise.resolve(),
      destroy: () => { scene.destroyed = true; node.remove(); },
    };
  }
  globalThis.Courtyard = globalThis.Courtyard || {};
  globalThis.Courtyard.scene = { create, THEMES: {}, THEME_ORDER: [] };
})();
