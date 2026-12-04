// 玄圃的 Service Worker（N6 设计稿第 5.10 节），由 GET /v2/push/sw.js 发出、作用域整站。
// 只处理 push、notificationclick、pushsubscriptionchange：不拦请求（没有 fetch 处理器）、不缓存页面。
// 推送正文只有按种类定死的一句话（服务端白名单），这里原样显示，再带凭据回一张到达回执（只为度量）。
"use strict";
importScripts("/assets/v1/locales/push.zh.js", "/assets/v1/locales/push.en.js");

const REQUESTED_BY = "xuanpu";

/** 按浏览器语言取文案表（只用 push_sw_* 两个键）。 */
function texts() {
  const lang = String((self.navigator && self.navigator.language) || "en").toLowerCase();
  const locales = (self.XV1 && self.XV1.locales) || {};
  return locales[lang.startsWith("zh") ? "zh" : "en"] || {};
}

/** 点开去哪：只认本站的相对路径（单个 "/" 开头、没有反斜杠），别的一律回首页。 */
function safeUrl(url) {
  if (typeof url !== "string" || !url.startsWith("/") || url.startsWith("//") || url.includes("\\")) return "/";
  return url;
}

/** 解推送正文；解不开交回 null（照样要显示一条，浏览器要求每次推送都可见）。 */
function readPayload(event) {
  try {
    const data = event.data ? event.data.json() : null;
    return data && typeof data.b === "string" && typeof data.t === "string" ? data : null;
  } catch (err) {
    console.warn("xv1: push payload unreadable", err);
    return null;
  }
}

/** 到达回执：带凭据 POST /v2/push/receipts；失败只记警告（不影响送达）。 */
async function sendReceipt(data) {
  try {
    await fetch("/v2/push/receipts", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-By": REQUESTED_BY },
      body: JSON.stringify({ d: data.d, s: data.s }),
    });
  } catch (err) {
    console.warn("xv1: push receipt not sent", err);
  }
}

/** 显示一条系统通知，再回回执。 */
async function onPush(event) {
  const data = readPayload(event);
  if (!data) {
    const t = texts();
    await self.registration.showNotification(t.push_sw_title || "Xuanpu", { body: t.push_sw_fallback || "", data: { url: "/" } });
    return;
  }
  const options = { body: data.b, data: { url: safeUrl(data.u) } };
  if (typeof data.g === "string" && data.g) {
    options.tag = data.g;
    options.renotify = Boolean(data.r);
  }
  await self.registration.showNotification(data.t, options);
  if (data.d && data.s) await sendReceipt(data);
}

/** 点开通知：有本站的窗口就聚焦并跳过去，没有就开一个。 */
async function onClick(event) {
  const url = safeUrl(event.notification.data && event.notification.data.url);
  const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  for (const win of windows) {
    if (new URL(win.url).origin !== self.location.origin) continue;
    await win.focus();
    try {
      if (typeof win.navigate === "function" && await win.navigate(url)) return;
    } catch (err) {
      // 这扇窗还不受本 Service Worker 控制时 navigate 会被拒：另开一扇
      console.warn("xv1: could not navigate the open window", err);
    }
    await self.clients.openWindow(url);
    return;
  }
  await self.clients.openWindow(url);
}

/** 服务端现在的公钥（base64url 解成字节）。 */
async function serverKey() {
  const res = await fetch("/v2/push/key", { credentials: "same-origin", headers: { Accept: "application/json" } });
  if (!res.ok) throw new Error("push key unavailable: " + res.status);
  const b64 = String((await res.json()).public_key).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(b64 + "===".slice((b64.length + 3) % 4));
  return Uint8Array.from(raw, c => c.charCodeAt(0));
}

/** 推送服务换了订阅：用旧订阅的钥匙（没给旧订阅时取服务端的）重订并登记；旧的由推送时的 410 清理。 */
async function onChange(event) {
  const old = event.oldSubscription;
  const key = (old && old.options && old.options.applicationServerKey) || await serverKey();
  const sub = await self.registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
  const data = sub.toJSON();
  await fetch("/v2/push/subscriptions", {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Requested-By": REQUESTED_BY },
    body: JSON.stringify({ endpoint: data.endpoint, keys: { p256dh: data.keys.p256dh, auth: data.keys.auth } }),
  });
}

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("push", event => event.waitUntil(onPush(event)));
self.addEventListener("notificationclick", event => {
  event.notification.close();
  event.waitUntil(onClick(event));
});
self.addEventListener("pushsubscriptionchange", event => event.waitUntil(onChange(event)));
