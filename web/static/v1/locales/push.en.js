// English strings for push (N6): same keys as push.zh.js. The shell loads this after en.js (merged into
// XV1.locales.en); the Service Worker loads it with importScripts and only uses the two push_sw_* keys.
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.locales = XV1.locales || {};
  XV1.locales.en = Object.assign(XV1.locales.en || {}, {
    me_notify_push_enabled: "Push to my browsers when the page is closed",
    push_title: "Browser push",
    push_hint: "When the page is closed, urgent things are pushed to the browsers you registered. A push only says one sentence, never the content; tap it to come back.",
    push_state_insecure: "Push needs https.",
    push_state_ios_home_screen: "On iPhone or iPad, use Safari's Share → Add to Home Screen first, then open Xuanpu from the home screen.",
    push_state_unsupported: "This browser can't receive push; you'll get email when the page is closed.",
    push_state_server_off: "Push isn't turned on on the server yet.",
    push_state_denied: "You blocked notifications for this site; allow them again in the browser's site settings.",
    push_enable: "Receive push on this device",
    push_enabling: "Turning on…",
    push_on_here: "This device receives push.",
    push_not_granted: "Notification permission wasn't granted, so this device won't receive push.",
    push_devices: "Devices receiving push",
    push_no_devices: "No device receives push yet.",
    push_this_device: "this device",
    push_unknown_device: "A browser",
    push_remove: "Remove",
    push_removed: "Removed.",
    push_sw_title: "Xuanpu",
    push_sw_fallback: "Something new in Xuanpu",
  });
})(globalThis);
