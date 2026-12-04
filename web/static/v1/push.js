// 浏览器推送（N6 设计稿第 5.10 节）：判断这台浏览器能不能收、点按钮时请求权限并订阅、比对服务端钥匙、
// 删本机订阅。加载时什么都不做：不弹权限、不注册 Service Worker；只有主人点「在这台设备上收推送」时
// 才调 Notification.requestPermission()。XV1.push.forgetDevice() 给退出登录用（N8 调，失败不挡退出）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const SW_URL = "/v2/push/sw.js";
  const BASE32 = "abcdefghijklmnopqrstuvwxyz234567";
  // 防跨站请求伪造的头（同 api.js 的 REQUESTED_BY）
  const REQUESTED_BY = "xuanpu";

  /** 浏览器的 navigator（测试环境可能没有）。 */
  function nav() {
    return root.navigator || {};
  }

  /** iPhone、iPad（新 iPad 自称 Mac，但有触屏）。 */
  function isIos(n) {
    return /iPad|iPhone|iPod/.test(String(n.userAgent || "")) || (n.platform === "MacIntel" && n.maxTouchPoints > 1);
  }

  /** 从主屏打开的独立窗口。 */
  function standalone(n) {
    if (n.standalone === true) return true;
    return Boolean(root.matchMedia && root.matchMedia("(display-mode: standalone)").matches);
  }

  /** 这台浏览器本身能不能收推送：insecure、ios_home_screen、unsupported 或 ok（判断顺序照设计稿）。 */
  function environment() {
    const n = nav();
    if (!root.isSecureContext) return "insecure";
    if (isIos(n) && !standalone(n)) return "ios_home_screen";
    if (!n.serviceWorker || !root.PushManager || !root.Notification) return "unsupported";
    return "ok";
  }

  /** 「我 · 通知」该显示什么：environment 之外再看服务端开没开、通知权限是不是被拒过。 */
  function state(settings) {
    const env = environment();
    if (env !== "ok") return env;
    if (!settings || !settings.push_available) return "server_off";
    if (root.Notification.permission === "denied") return "denied";
    return "ready";
  }

  /** base64url 解成字节。 */
  function keyBytes(text) {
    const b64 = String(text).replace(/-/g, "+").replace(/_/g, "/");
    const raw = root.atob(b64 + "===".slice((b64.length + 3) % 4));
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  /** 这份订阅用的是不是服务端现在的钥匙。 */
  function sameKey(sub, key) {
    const have = sub && sub.options && sub.options.applicationServerKey;
    if (!have) return false;
    const a = new Uint8Array(have);
    const b = keyBytes(key);
    return a.length === b.length && a.every((x, i) => x === b[i]);
  }

  /** 订阅号：与服务端同一算法（"psub_" + base32(sha256(endpoint)) 的前 26 个字符，小写）。 */
  async function subscriptionId(endpoint) {
    const digest = new Uint8Array(await root.crypto.subtle.digest("SHA-256", new root.TextEncoder().encode(endpoint)));
    let bits = 0;
    let value = 0;
    let out = "";
    for (const byte of digest) {
      value = ((value << 8) | byte) & 0xffff;
      bits += 8;
      while (bits >= 5) { out += BASE32[(value >>> (bits - 5)) & 31]; bits -= 5; }
    }
    if (bits > 0) out += BASE32[(value << (5 - bits)) & 31];
    return "psub_" + out.slice(0, 26);
  }

  /** 设备列表里显示的名字：浏览器名加系统名（不超过 40 个字符，服务端再截一次）。 */
  function hint() {
    const ua = String(nav().userAgent || "");
    const browser = (ua.match(/Edg|Firefox|Chrome|Safari/) || ["Browser"])[0].replace("Edg", "Edge");
    const system = (ua.match(/Windows|Android|iPhone|iPad|Mac OS X|Linux/) || [""])[0].replace("Mac OS X", "macOS");
    return (system ? browser + " on " + system : browser).slice(0, 40);
  }

  /** 这台浏览器当前的推送订阅（没有为 null）。 */
  async function current() {
    const reg = await nav().serviceWorker.getRegistration("/");
    return reg ? reg.pushManager.getSubscription() : null;
  }

  /** 把浏览器里的这份订阅登记到服务端（同一 endpoint 再来服务端交回同一个号）。 */
  function register(api, sub) {
    const data = sub.toJSON();
    return api.post("/v2/push/subscriptions", {
      endpoint: data.endpoint, keys: { p256dh: data.keys.p256dh, auth: data.keys.auth }, ua_hint: hint(),
    });
  }

  /** 服务端删掉一份旧订阅的记录；没有（404）或删不掉只记警告——旧的在下次推送时也会因 410 被清理。 */
  async function dropOnServer(api, sub) {
    try {
      await api.del("/v2/push/subscriptions/" + encodeURIComponent(await subscriptionId(sub.endpoint)));
    } catch (err) {
      if (!(err instanceof XV1.ApiError && err.status === 404)) root.console.warn("xv1: old push device not removed on the server", err);
    }
  }

  /** 注册 Service Worker、先退掉旧订阅（连同服务端的记录）再新订，登记到服务端。 */
  async function subscribe(api, key) {
    const reg = await nav().serviceWorker.register(SW_URL, { scope: "/" });
    const old = await reg.pushManager.getSubscription();
    if (old) {
      await dropOnServer(api, old);
      await old.unsubscribe();
    }
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
    return register(api, sub);
  }

  /** 主人点按钮时调（必须在点击的处理函数里同步调到这里）：请求权限，给了就订阅。 */
  async function enable(api) {
    const permission = await root.Notification.requestPermission();
    if (permission !== "granted") return { ok: false, permission };
    const key = await api.get("/v2/push/key");
    const got = await subscribe(api, key.public_key);
    return { ok: true, id: got.id };
  }

  /** 进「我 · 通知」时：已允许且这台订阅着，就比对钥匙，不同则退订重订；交回这台的订阅号（没有为 null）。不请求权限。 */
  async function syncKey(api) {
    if (environment() !== "ok" || root.Notification.permission !== "granted") return null;
    const sub = await current();
    if (!sub) return null;
    const key = await api.get("/v2/push/key");
    if (sameKey(sub, key.public_key)) return subscriptionId(sub.endpoint);
    const got = await subscribe(api, key.public_key);
    return got.id;
  }

  /** 这台订阅着、服务端却没有它（被别处删了、被挤掉或清理了）：已允许通知时把它重新登记，不请求权限。 */
  async function reattach(api) {
    if (environment() !== "ok" || root.Notification.permission !== "granted") return null;
    const sub = await current();
    if (!sub) return null;
    const got = await register(api, sub);
    return got.id;
  }

  /** 删一台（设备列表里的「删掉」）；删的是这台就顺便退掉浏览器里的订阅。 */
  async function removeDevice(api, id, mine) {
    await api.del("/v2/push/subscriptions/" + encodeURIComponent(id));
    if (id !== mine) return;
    const sub = await current();
    if (sub) await sub.unsubscribe();
  }

  /** 退出登录时删本机订阅：先告诉服务端，再退掉浏览器里的；任何一步失败只记警告，不挡退出。 */
  async function forgetDevice() {
    if (environment() !== "ok") return;
    let sub = null;
    try {
      sub = await current();
      if (!sub) return;
      const id = await subscriptionId(sub.endpoint);
      await root.fetch("/v2/push/subscriptions/" + encodeURIComponent(id), {
        method: "DELETE", credentials: "same-origin", headers: { "X-Requested-By": REQUESTED_BY },
      });
    } catch (err) {
      root.console.warn("xv1: push device not removed on the server", err);
    }
    try {
      if (sub) await sub.unsubscribe();
    } catch (err) {
      root.console.warn("xv1: push subscription not dropped in this browser", err);
    }
  }

  XV1.push = { environment, state, enable, syncKey, reattach, removeDevice, forgetDevice, subscriptionId };
})(globalThis);
