// 推送的中文文案（N6）：键与 push.en.js 完全一致。主壳在 zh.js 之后加载它（并进 XV1.locales.zh）；
// Service Worker 用 importScripts 加载它，只用到 push_sw_* 两个键。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.locales = XV1.locales || {};
  XV1.locales.zh = Object.assign(XV1.locales.zh || {}, {
    me_notify_push_enabled: "页面关着时推送到浏览器",
    push_title: "浏览器推送",
    push_hint: "页面关着时，要紧的事推到你登记过的浏览器；推送里只有一句话，不带内容，点开回到玄圃。",
    push_state_insecure: "推送需要 https。",
    push_state_ios_home_screen: "在 iPhone、iPad 上，先用 Safari 的「分享 → 添加到主屏幕」，再从主屏打开玄圃。",
    push_state_unsupported: "这个浏览器不支持推送，页面关着时会发邮件。",
    push_state_server_off: "服务器还没开推送。",
    push_state_denied: "你在浏览器里拒绝过通知，要在浏览器的网站设置里重新允许。",
    push_enable: "在这台设备上收推送",
    push_enabling: "正在打开……",
    push_on_here: "这台设备在收推送。",
    push_not_granted: "没有拿到通知权限，这台设备收不到推送。",
    push_devices: "收推送的设备",
    push_no_devices: "还没有设备在收推送。",
    push_this_device: "这台",
    push_unknown_device: "一台浏览器",
    push_remove: "删掉",
    push_removed: "删掉了。",
    push_sw_title: "玄圃",
    push_sw_fallback: "玄圃有新消息",
  });
})(globalThis);
