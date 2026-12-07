// 请求：同源、带 X-Requested-By: xuanpu 与 Accept-Language；JSON 与 FormData 两种体；错误信封转 ApiError；401 转登录（登录、注册页除外）。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  // 这些页面本身就是登录入口（含邮件里的验证、重设、开通链接）：401 在这里是正常结果，不再跳转
  const AUTH_PATHS = ["/login", "/signup", "/setup", "/verify-email", "/reset-password"];
  // 防跨站请求伪造：服务端要求用登录 cookie 的写请求带这个头，值必须正好是 "xuanpu"
  const REQUESTED_BY = "xuanpu";

  /** 接口错误：HTTP 状态、错误码与说明（取自 {"error": {code, message}} 信封）。 */
  class ApiError extends Error {
    constructor(status, code, message, body) {
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.code = code;
      this.body = body === undefined ? null : body;
    }
  }

  /** 当前路径是不是登录、注册一类的入口页。 */
  function isAuthPath(pathname) {
    return AUTH_PATHS.includes(String(pathname || "").replace(/\/+$/, "") || "/");
  }

  /** 拼查询串：null / undefined 的参数不发，数组逐项重复。 */
  function withQuery(path, query) {
    if (!query) return path;
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value === null || value === undefined) continue;
      if (Array.isArray(value)) value.forEach(v => params.append(key, String(v)));
      else params.append(key, String(value));
    }
    const text = params.toString();
    return text ? path + (path.includes("?") ? "&" : "?") + text : path;
  }

  /** 读 JSON 体：解析不了时抛 ApiError{status, code: "bad_response"}，保留状态码与原文，不让 SyntaxError 冒出去。 */
  async function readJson(res) {
    const copy = res.clone();
    try {
      return await res.json();
    } catch (err) {
      // 只把解析失败换成 ApiError；读体本身失败（断网、中止）照常抛出
      if (!err || err.name !== "SyntaxError") throw err;
      const text = await copy.text();
      const shown = text.length > 200 ? text.slice(0, 200) + "..." : text;
      throw new ApiError(res.status, "bad_response", "malformed JSON response (HTTP " + res.status + "): " + shown, text);
    }
  }

  /** 读成功响应：无体给 null，JSON 解析，其余给文本。 */
  async function readOk(res) {
    if (res.status === 204 || res.status === 205) return null;
    const type = res.headers.get("content-type") || "";
    if (type.includes("json")) return readJson(res);
    const text = await res.text();
    return text === "" ? null : text;
  }

  /** 把失败响应变成 ApiError：有信封用信封，没有就用 http_<状态码> 与原文；JSON 坏了给 bad_response。 */
  async function toError(res) {
    const type = res.headers.get("content-type") || "";
    if (type.includes("json")) {
      let body;
      try {
        body = await readJson(res);
      } catch (err) {
        // 坏 JSON 的 ApiError 当作这次的错误返回；读体本身失败（断网等）照常抛出
        if (err instanceof ApiError) return err;
        throw err;
      }
      const err = body && body.error;
      if (err && typeof err.code === "string") return new ApiError(res.status, err.code, String(err.message || err.code), body);
      return new ApiError(res.status, "http_" + res.status, res.statusText || "HTTP " + res.status, body);
    }
    const text = await res.text();
    return new ApiError(res.status, "http_" + res.status, text || res.statusText || "HTTP " + res.status, text);
  }

  /**
   * 建一个请求客户端。opts：fetch（必填）、locale（"zh"/"en" 或返回它的函数）、onUnauthorized（401 时调用）、
   * location（判断是否在登录页，缺省取全局）。返回 {get, post, put, patch, del, form, raw}。
   */
  function create(opts) {
    if (!opts || typeof opts.fetch !== "function") throw new Error("api: fetch is required");
    const currentLocale = typeof opts.locale === "function" ? opts.locale : () => opts.locale || "en";
    const location = opts.location || root.location;

    /** 发一次请求，返回原生 Response（已检查状态）。 */
    async function raw(method, path, options) {
      const o = options || {};
      const extra = typeof opts.extraHeaders === "function" && String(path || "").startsWith("/v2/") ? opts.extraHeaders() : null;
      const headers = { "X-Requested-By": REQUESTED_BY, "Accept-Language": XV1.i18n.tag(currentLocale()), ...(extra || {}), ...(o.headers || {}) };
      const init = { method, headers, credentials: "same-origin" };
      if (o.signal) init.signal = o.signal;
      if (o.body !== undefined && o.body !== null) {
        if (typeof FormData !== "undefined" && o.body instanceof FormData) init.body = o.body;
        else { init.body = JSON.stringify(o.body); headers["Content-Type"] = "application/json"; }
      }
      if (!headers.Accept && !headers.accept) headers.Accept = "application/json";
      const res = await opts.fetch(withQuery(path, o.query), init);
      if (res.ok) return res;
      if (res.status === 401 && opts.onUnauthorized && !isAuthPath(location && location.pathname)) opts.onUnauthorized();
      throw await toError(res);
    }

    /** 发请求并读出结果。 */
    async function call(method, path, options) {
      return readOk(await raw(method, path, options));
    }

    return {
      raw,
      get: (path, query, o) => call("GET", path, { ...(o || {}), query }),
      post: (path, body, o) => call("POST", path, { ...(o || {}), body }),
      put: (path, body, o) => call("PUT", path, { ...(o || {}), body }),
      patch: (path, body, o) => call("PATCH", path, { ...(o || {}), body }),
      del: (path, o) => call("DELETE", path, o || {}),
      /** 提交 FormData（multipart，由浏览器写 boundary）；o.method 缺省 POST。 */
      form: (path, formData, o) => call((o && o.method) || "POST", path, { ...(o || {}), body: formData }),
    };
  }

  /**
   * 服务端给的跳转地址（授权页等）只认两种：https 的绝对地址，或本站路径（单个 "/" 开头、没有反斜杠）。
   * 别的（javascript:、http:、//别站）一律不跳。给了 hosts（主机名白名单）时，https 地址的主机还必须在其中。
   * 合格时返回原地址，否则 null。
   */
  function safeRedirect(raw, hosts) {
    if (typeof raw !== "string" || raw === "" || raw.includes("\\")) return null;
    if (raw.startsWith("/")) return raw.startsWith("//") ? null : raw;
    let url;
    try { url = new URL(raw); } catch (err) { return null; }
    if (url.protocol !== "https:") return null;
    if (hosts && !hosts.includes(url.hostname.toLowerCase())) return null;
    return raw;
  }

  /** 地址的主机名（记日志用，不带路径与查询串）；认不出时给 "?"。 */
  function hostOf(raw) {
    try { return new URL(String(raw), "https://invalid.invalid").hostname; } catch (err) { return "?"; }
  }

  // 本页在本机存储里放的全部键（都不是秘密）；退出登录、注销时一并清掉，不留给下一个人。
  const LOCAL_KEYS = ["xv1.overview.left_at", "xv1.stage.skin_prefs"];

  /**
   * 清掉本页在本机存储里的键；存储不可用时记一条警告（没什么可清）。
   * 之后本页不再往本机存储写（localWritesAllowed 为假）：整页跳走时的 pagehide 不会把键又写回来。
   */
  function clearLocalState(win) {
    XV1.api.localWritesAllowed = false;
    try {
      for (const key of LOCAL_KEYS) win.localStorage.removeItem(key);
    } catch (err) {
      root.console.warn("xv1: local storage unavailable, nothing to clear", err);
    }
    try {
      if (win.sessionStorage) win.sessionStorage.removeItem("xv1.active_org");
    } catch (err) {
      root.console.warn("xv1: session storage unavailable, nothing to clear", err);
    }
  }

  XV1.ApiError = ApiError;
  XV1.api = { create, isAuthPath, withQuery, safeRedirect, hostOf, clearLocalState, localWritesAllowed: true, LOCAL_KEYS, ApiError, REQUESTED_BY };
})(globalThis);
