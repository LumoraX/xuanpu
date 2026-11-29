// 控制中心皮肤的注册（入口页常驻加载，很小）。本人选用它时才下载三维引擎与场景模块（/assets/skins/control-center/main.js）。
// 这台设备画不了（没有 WebGL 2、窗口太窄）时 supported() 为假，舞台宿主会改挂小院；模块下载失败同样退回小院。
"use strict";

(function registerControlCenter() {
  const ID = "builtin:control-center";
  const BASE = "/assets/skins/control-center/";
  let can = null;

  // WebGL 2 + 能渲染到半浮点贴图（后期管线要用）+ 窗口不太窄
  function supported() {
    if ((globalThis.innerWidth || 1024) < 720) return false;
    if (can !== null) return can;
    can = false;
    try {
      if (typeof document === "undefined" || !globalThis.WebGL2RenderingContext) return can;
      const gl = document.createElement("canvas").getContext("webgl2");
      if (!gl) return can;
      can = Boolean(gl.getExtension("EXT_color_buffer_float") || gl.getExtension("EXT_color_buffer_half_float"));
      const lose = gl.getExtension("WEBGL_lose_context");
      if (lose) lose.loseContext();
    } catch {
      can = false;
    }
    return can;
  }

  function ensureCss() {
    if (document.querySelector('link[data-skin="control-center"]')) return;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = BASE + "skin.css";
    link.dataset.skin = "control-center";
    document.head.append(link);
  }

  // 模块还没下载好时先把宿主的调用排队，下载好以后按顺序补上
  function create(host, ctx) {
    ensureCss();
    host.classList.add("cc-on");
    const loading = document.createElement("div");
    loading.className = "cc-loading";
    loading.textContent = "正在点亮控制中心…";
    host.append(loading);
    const queue = [];
    let real = null, dead = false;
    import(BASE + "main.js").then(mod => {
      if (dead) return;
      loading.remove();
      real = mod.createControlCenter(host, ctx);
      for (const [name, args] of queue.splice(0)) real[name](...args);
    }).catch(error => {
      if (dead) return;
      console.error("控制中心没能加载，退回小院", error);
      loading.remove();
      if (globalThis.XuanpuStage && typeof XuanpuStage.fail === "function") XuanpuStage.fail(ID, "控制中心没能加载，先用小院。");
    });
    const call = name => (...args) => { if (real) return real[name](...args); queue.push([name, args]); return undefined; };
    return {
      cast: call("cast"), settle: call("settle"), play: call("play"), select: call("select"),
      setWorld: call("setWorld"), setFeed: call("setFeed"), setMode: call("setMode"), restyle: call("restyle"),
      idle: () => (real ? real.idle() : Promise.resolve()),
      _call: (name, ...args) => (real && typeof real[name] === "function" ? real[name](...args) : undefined),
      destroy: () => { dead = true; host.classList.remove("cc-on"); loading.remove(); if (real) real.destroy(); },
    };
  }

  const pluginHost = globalThis.XuanpuPluginHost;
  if (!pluginHost || pluginHost.get(ID)) return;
  pluginHost.register({ plugin_id: ID, title: "控制中心", slot: "stage-skin", source_layer: "L2_builtin", skin: { supported, create } });
})();
