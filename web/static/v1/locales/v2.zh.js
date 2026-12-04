// 第二版界面（N8）的中文文案：键一律以 v2_ 开头，与 v2.en.js 完全一致；加载时并入主语言包 XV1.locales.zh，
// 与主语言包重名的键记一条错误、以主语言包为准（主语言包不动）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.locales = XV1.locales || {};
  const table = {
    v2_wait_time: "{date} {time}",
    v2_wait_do: "到 {time} 你还没回，我就照这份办（发出的话署名注明你还没确认）",
    v2_wait_skip: "到 {time} 你还没回，这件我就先不办了",
    v2_wait_due: "已到约定时间，正在按说好的办",
    v2_wait_held: "已改成一直等你定",
    v2_wait_none: "这件一直等你定",
    v2_wait_with_left: "{text}{left}",
    v2_wait_left_hour: "（还有 1 小时）",
    v2_wait_left_hours: "（还有 {count} 小时）",
    v2_wait_left_minute: "（还有 1 分钟）",
    v2_wait_left_minutes: "（还有 {count} 分钟）",
    v2_basis: "依据：{basis}",
    v2_basis_owner_said: "你亲口说的",
    v2_basis_grant: "长期授权",
    v2_basis_silence_rule: "久不回的规则",
    v2_decision_settled_done: "你没回，按说好的办了。",
    v2_decision_settled_skipped: "你没回，这件先没办。",
    v2_decision_withdrawn: "这件已收回。",
    v2_live_gone: "这份已经不在了。",
    v2_live_failed: "现在取不到最新的状态。",
    v2_live_retry: "重试",
  };
  const main = XV1.locales.zh = XV1.locales.zh || {};
  for (const key of Object.keys(table)) {
    if (Object.prototype.hasOwnProperty.call(main, key)) { root.console.error("xv1: v2 locale key clashes with the main zh table: " + key); continue; }
    main[key] = table[key];
  }
})(globalThis);
