// 第二版界面（N8）的英文文案：键与 v2.zh.js 完全一致；加载时并入主语言包 XV1.locales.en，重名的记错误、以主语言包为准。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.locales = XV1.locales || {};
  const table = {
    v2_wait_time: "{date}, {time}",
    v2_wait_do: "If you haven't replied by {time}, I'll go ahead (anything sent will say you haven't confirmed)",
    v2_wait_skip: "If you haven't replied by {time}, I'll hold off",
    v2_wait_due: "Time's up — acting on what we agreed",
    v2_wait_held: "Waiting for your call — no deadline",
    v2_wait_none: "This waits for your call",
    v2_wait_with_left: "{text} {left}",
    v2_wait_left_hour: "(1 hour left)",
    v2_wait_left_hours: "({count} hours left)",
    v2_wait_left_minute: "(1 minute left)",
    v2_wait_left_minutes: "({count} minutes left)",
    v2_basis: "Basis: {basis}",
    v2_basis_owner_said: "you said so",
    v2_basis_grant: "a standing grant",
    v2_basis_silence_rule: "the no-reply rule",
    v2_decision_settled_done: "You didn't reply, so I went ahead as agreed.",
    v2_decision_settled_skipped: "You didn't reply, so I held off.",
    v2_decision_withdrawn: "This was withdrawn.",
    v2_live_gone: "This is no longer here.",
    v2_live_failed: "Couldn't get the latest state just now.",
    v2_live_retry: "Retry",
  };
  const main = XV1.locales.en = XV1.locales.en || {};
  for (const key of Object.keys(table)) {
    if (Object.prototype.hasOwnProperty.call(main, key)) { root.console.error("xv1: v2 locale key clashes with the main en table: " + key); continue; }
    main[key] = table[key];
  }
})(globalThis);
