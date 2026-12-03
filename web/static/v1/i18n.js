// 语言：选定界面语言、按键取文案（带 {name} 插值，缺键即报错）、按主人时区本地化日期时间。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  // 界面语言到 BCP 47 标签：用于 <html lang>、Accept-Language 与 Intl
  const TAGS = { zh: "zh-CN", en: "en" };
  let current = "en";

  /** 一个语言标签归到 zh / en；都不是时给 null。 */
  function normalize(tag) {
    const value = String(tag || "").toLowerCase();
    if (value.startsWith("zh")) return "zh";
    if (value.startsWith("en")) return "en";
    return null;
  }

  /** 先看主人设置的 locale，再看浏览器语言，都不是中英文时用英文。 */
  function pickLocale(me, navigatorLanguage) {
    return normalize(me && me.locale) || normalize(navigatorLanguage) || "en";
  }

  /** 切换当前语言；不认识的语言直接报错。 */
  function setLocale(locale) {
    if (!TAGS[locale]) throw new Error("i18n: unsupported locale " + locale);
    const table = XV1.locales && XV1.locales[locale];
    if (!table) throw new Error("i18n: locale table not loaded: " + locale);
    current = locale;
    return current;
  }

  /** 按键取当前语言的文案，{name} 由 params 填；缺键或缺参数都抛错，开发期就暴露。 */
  function t(key, params) {
    const table = XV1.locales && XV1.locales[current];
    if (!table || !Object.prototype.hasOwnProperty.call(table, key)) throw new Error("i18n: missing key " + key + " (" + current + ")");
    return String(table[key]).replace(/\{(\w+)\}/g, (_, name) => {
      if (!params || !Object.prototype.hasOwnProperty.call(params, name)) throw new Error("i18n: missing param " + name + " for " + key);
      return String(params[name]);
    });
  }

  /** 按时区与语言格式化 ISO 时间；时间不合法时抛错，不画一个错的时间。 */
  function formatDateTime(iso, timezone, locale) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) throw new RangeError("i18n: invalid date " + iso);
    const tag = TAGS[locale || current];
    if (!tag) throw new Error("i18n: unsupported locale " + locale);
    return new Intl.DateTimeFormat(tag, { dateStyle: "medium", timeStyle: "short", timeZone: timezone || undefined }).format(date);
  }

  XV1.i18n = {
    pickLocale,
    setLocale,
    t,
    formatDateTime,
    /** 当前语言（zh / en）。 */
    locale: () => current,
    /** 语言对应的 BCP 47 标签（缺省取当前语言）。 */
    tag: locale => TAGS[locale || current],
  };
})(globalThis);
