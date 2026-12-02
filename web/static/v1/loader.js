// 按需加载：按 index.html 内嵌的指纹清单拼出 /assets/v1/<路径>?v=<指纹>，插 <script> 加载，同一脚本只加载一次。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const BASE = "/assets/v1/";

  /** 读页面里 id=xv1-manifest 的清单（键是相对 v1/ 的路径，值是指纹）。 */
  function readManifest(document) {
    const node = document.getElementById("xv1-manifest");
    if (!node) throw new Error("loader: manifest #xv1-manifest not found");
    return JSON.parse(node.textContent);
  }

  /**
   * 建一个加载器。opts：document（必填）、manifest（缺省从页面读）。
   * load(name) 返回 Promise：脚本执行完成时兑现；不在清单里或加载失败时拒绝（错误里带脚本名）。
   */
  function create(opts) {
    const document = opts.document;
    const manifest = opts.manifest || readManifest(document);
    const pending = new Map();

    /** 加载一个按需脚本（已加载或正在加载的直接复用）。 */
    function load(name) {
      if (pending.has(name)) return pending.get(name);
      if (!Object.prototype.hasOwnProperty.call(manifest, name)) return Promise.reject(new Error("loader: " + name + " is not in the manifest"));
      const promise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = BASE + name + "?v=" + manifest[name];
        script.addEventListener("load", () => resolve(name), { once: true });
        script.addEventListener("error", () => {
          pending.delete(name);
          script.remove();
          reject(new Error("loader: failed to load " + name));
        }, { once: true });
        document.head.appendChild(script);
      });
      pending.set(name, promise);
      return promise;
    }

    return { load, manifest };
  }

  XV1.loader = { create, readManifest };
})(globalThis);
