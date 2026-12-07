// 主壳：启动（取 /v2/me、定语言）、顶栏、路由（/、/login、/signup、/setup、/verify-email、/reset-password、/more/<栏>、/me/<页>）、首页四个挂载点与按需页面、拒绝被嵌入。
//
// 模块契约（后续任务照这里写）：
//   页面：XV1.pages.<name> = { mount(el, deps) }。el 是 #xv1-page；mount 可返回 { unmount() }，离开该页时调用。
//         name 取自路由：login、signup、setup、verify、reset（首屏脚本 auth.js 登记）、more（按需加载 more.js）、me（按需加载 me/index.js）。
//   首页：XV1.home.<part> = { mount(el, deps) }，part 为 stage / overview / conversation / composer，el 是 #xv1-<part>。
//         第一次显示首页时各挂一次，之后切页只显隐、不重挂；模块缺席时挂载点留空。
//   deps：{ api, t, me, locale, navigate(path, {replace}), refresh(path), reloadMe(), route, stream, badge, formatDateTime(iso), loader, document,
//           takeToken(), assign(url) }
//         takeToken() 取地址片段里的 #token=<令牌>（邮件与开通链接把令牌放在片段里，浏览器不会发给服务端），
//         取后立即用 history.replaceState 把片段从地址栏去掉，令牌只留在调用方的内存里；没有时给 null。
//         令牌永远不进查询串。assign(url) 整页跳转（第三方授权页这类不归主壳管的地址）。
//         route = { name, path, rest: [路径余下的段], query: {参数} }；stream 是 XV1.stream.create({api, fetch, root}) 的实例
//         （XV1.stream 不在时为 null，接口由事件流模块定义）；badge.set(count) 设顶栏通知计数（0 隐藏）；
//         formatDateTime 按主人时区与当前语言格式化；refresh(path) 重取 /v2/me 并重画（给了 path 时先换到该地址，
//         不留历史，登录成功后用 refresh(next) 回到原来想去的页），resolve 为新的 me；给了 path 却仍未登录时
//         不换地址、不重画，resolve 为 null，由调用方说明。reloadMe() 只重取 /v2/me、不重画当前页，
//         同一位主人时调首页模块句柄上的 meChanged(me)（可选），resolve 为新的 me。
//         mount 可以是 async（返回 Promise）；mount 抛错或 Promise 拒绝时页面上显示 page_load_failed 并记控制台。
//   事件流：stream 实例若有 close()，会话失效或换了主人时调用它并丢弃，下次登录后重建。
//   会话失效：任何请求回 401（登录、注册页除外）时清掉 me、事件流、首页模块（有 unmount 的调用它）与当前页，
//         顶栏收起入口，转到 /login?next=<原路径>；登录成功后回到 next（只认本站相对路径，见 safeNext）。
//   站内链接：<a href="/..." data-xv1-link> 点击时不整页跳转，改走 navigate。
//   启动：页面里由 DOMContentLoaded 自动调用 XV1.shell.start({ root: window })；测试里直接调 start 并注入 root。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const HOME_PARTS = ["stage", "overview", "conversation", "composer"];
  // 路由表：path 精确匹配，prefix 匹配自身与其下的子路径；lazy 是按需脚本在清单里的名字；auth 表示未登录也能看
  const ROUTES = [
    { name: "home", path: "/" },
    { name: "login", path: "/login", auth: true },
    { name: "signup", path: "/signup", auth: true },
    // 邮件与开通链接落在这三页，令牌在片段（#token=）里，见 takeToken
    { name: "setup", path: "/setup", auth: true },
    { name: "verify", path: "/verify-email", auth: true },
    { name: "reset", path: "/reset-password", auth: true },
    { name: "space", prefix: "/space", lazy: "space.js" },
    { name: "more", prefix: "/more", lazy: "more.js" },
    { name: "me", prefix: "/me", lazy: "me/index.js" },
  ];

  /** 把地址解析成路由：{name, path, rest, query, spec}；不认识的路径给 not_found。 */
  function parseRoute(location) {
    const path = String(location.pathname).replace(/\/+$/, "") || "/";
    const query = Object.fromEntries(new URLSearchParams(location.search).entries());
    for (const spec of ROUTES) {
      if (spec.path && path === spec.path) return { name: spec.name, path, rest: [], query, spec };
      if (spec.prefix && (path === spec.prefix || path.startsWith(spec.prefix + "/"))) {
        const rest = path.slice(spec.prefix.length).split("/").filter(Boolean).map(decodeURIComponent);
        return { name: spec.name, path, rest, query, spec };
      }
    }
    return { name: "not_found", path, rest: [], query, spec: null };
  }

  /** 建一个带类名与文字的元素。 */
  function el(document, tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** 定语言：设当前语言、<html lang> 与标题。 */
  function applyLocale(env, me) {
    const locale = XV1.i18n.setLocale(XV1.i18n.pickLocale(me, env.navigator && env.navigator.language));
    env.document.documentElement.setAttribute("lang", XV1.i18n.tag(locale));
    env.document.title = XV1.i18n.t("brand");
    return locale;
  }

  /** 被嵌入时：只显示一句说明，不发任何请求。 */
  function refuse(env) {
    applyLocale(env, null);
    env.document.body.replaceChildren(el(env.document, "p", "xv1-refused", XV1.i18n.t("embedded_refused")));
  }

  /** 画顶栏：品牌、通知计数徽标占位、「更多」「我」两个入口（未登录时不显示入口）。 */
  function drawTopbar(env, me) {
    const doc = env.document;
    const t = XV1.i18n.t;
    const brand = el(doc, "a", "xv1-brand", t("brand"));
    brand.setAttribute("href", "/");
    brand.setAttribute("data-xv1-link", "");
    const badge = el(doc, "span", "xv1-badge");
    badge.setAttribute("data-role", "notify-count");
    badge.hidden = true;
    const line = el(doc, "div", "xv1-brandline");
    line.append(brand, badge);
    const nav = el(doc, "nav", "xv1-nav");
    for (const [href, key] of [["/space", "nav_space"], ["/more", "nav_more"], ["/me", "nav_me"]]) {
      const link = el(doc, "a", null, t(key));
      link.setAttribute("href", href);
      link.setAttribute("data-xv1-link", "");
      nav.append(link);
    }
    nav.hidden = !me;
    doc.getElementById("xv1-topbar").replaceChildren(line, nav);
    return badge;
  }

  /** 顶栏里与当前路由对应的入口标上 aria-current。 */
  function markNav(env, route) {
    for (const link of env.document.querySelectorAll("#xv1-topbar .xv1-nav a")) {
      if (link.getAttribute("href") === "/" + route.name) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  }

  /** 通知计数徽标：大于 0 时显示数字，否则隐藏。 */
  function makeBadge(shell) {
    return {
      set(count) {
        const node = shell.badgeNode;
        if (!node) return;
        const n = Number(count) || 0;
        node.hidden = n <= 0;
        node.textContent = n > 0 ? String(n) : "";
        if (n > 0) node.setAttribute("aria-label", XV1.i18n.t("notify_count_label", { count: n }));
        else node.removeAttribute("aria-label");
      },
    };
  }

  /** 取地址片段里的 token 并立即把片段从地址栏去掉（不留历史）；没有给 null。 */
  function takeToken(env) {
    const hash = String(env.location.hash || "");
    if (!hash || hash === "#") return null;
    const token = new URLSearchParams(hash.slice(1)).get("token");
    env.history.replaceState(env.history.state, "", String(env.location.pathname) + String(env.location.search || ""));
    return token || null;
  }

  /** 当前地址的站内路径（含查询与锚点）。 */
  function currentPath(location) {
    return String(location.pathname) + String(location.search || "") + String(location.hash || "");
  }

  /**
   * 登录后要回去的地址：只认本站相对路径（单个 "/" 开头、不含反斜杠、解析后仍在本站）；
   * 登录、注册页本身与其余一切都回首页。
   */
  function safeNext(raw) {
    if (typeof raw !== "string" || !raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) return "/";
    const base = "http://xv1.invalid";
    const url = new URL(raw, base);
    if (url.origin !== base || XV1.api.isAuthPath(url.pathname)) return "/";
    return url.pathname + url.search + url.hash;
  }

  /** 去登录页的地址：带上登录后要回去的站内路径（回首页时不带）。 */
  function loginPath(next) {
    const target = safeNext(next);
    return target === "/" ? "/login" : "/login?next=" + encodeURIComponent(target);
  }

  /** 异步动作（点链接、前进后退、会话失效跳转）出错时记控制台，不让 Promise 拒绝没人接。 */
  function report(promise, what) {
    return Promise.resolve(promise).catch(err => { root.console.error("xv1: " + what + " failed", err); });
  }

  /** 取 /v2/me：401 视为未登录（api 已负责转 /login）；组织头失效（403 not_org_admin）时清掉组织态并重试个人身份。 */
  async function loadMe(api, env) {
    try {
      return await api.get("/v2/me");
    } catch (err) {
      if (err instanceof XV1.ApiError && err.status === 401) return null;
      const orgSwitch = XV1.v3 && XV1.v3.orgSwitch;
      if (err instanceof XV1.ApiError && err.status === 403 && err.code === "not_org_admin" && orgSwitch && orgSwitch.getActive(env && env.win)) {
        orgSwitch.setActive(env.win, null);
        return loadMe(api, env);
      }
      throw err;
    }
  }

  /** 首页：显示四个挂载点，第一次显示时挂各模块；单个模块挂载出错只影响它自己，并记一条错误。 */
  function showHome(shell, route) {
    const doc = shell.env.document;
    doc.getElementById("xv1-page").hidden = true;
    doc.getElementById("xv1-home").hidden = false;
    if (shell.homeMounted) return;
    shell.homeMounted = true;
    shell.homeHandles = [];
    let stageMounted = false;
    for (const part of HOME_PARTS) {
      const mod = XV1.home && XV1.home[part];
      if (!mod || typeof mod.mount !== "function") continue;
      const mount = doc.getElementById("xv1-" + part);
      try {
        const handle = mod.mount(mount, shell.deps(route));
        if (handle && typeof handle.unmount === "function") shell.homeHandles.push(handle);
        if (part === "stage") stageMounted = true;
      } catch (err) {
        root.console.error("xv1: home module failed to mount: " + part, err);
        mount.replaceChildren(el(doc, "p", "xv1-error", XV1.i18n.t("page_load_failed")));
      }
    }
    // 舞台在时由它定起点再开流；舞台没挂上时这里直接从头开（只会多补发，不会漏）。
    if (!stageMounted && shell.stream && typeof shell.stream.start === "function") shell.stream.start();
    if (XV1.v3 && XV1.v3.orgSwitch) XV1.v3.orgSwitch.syncComposer(doc, shell.me);
  }

  /** 卸下首页模块（会话失效、换了主人时）：有 unmount 的调用它，清空挂载点，下次显示首页时重挂。 */
  function unmountHome(shell) {
    const doc = shell.env.document;
    for (const handle of shell.homeHandles) {
      try { handle.unmount(); } catch (err) { root.console.error("xv1: home module failed to unmount", err); }
    }
    shell.homeHandles = [];
    shell.homeMounted = false;
    for (const part of HOME_PARTS) doc.getElementById("xv1-" + part).replaceChildren();
    doc.getElementById("xv1-home").hidden = true;
  }

  /** 丢掉与上一位主人有关的一切：事件流、首页模块、当前页。 */
  function dropSession(shell) {
    const stream = shell.stream;
    shell.stream = null;
    if (stream && typeof stream.close === "function") stream.close();
    unmountHome(shell);
    shell.unmountPage();
  }

  /** 挂单页模块：同步或异步的 mount 都接住错误；挂好时路由已经变了就立即卸下。 */
  async function mountPage(shell, route, seq, page) {
    const mod = XV1.pages[route.name];
    let handle = null;
    try {
      handle = mod.mount(page, shell.deps(route));
      if (handle && typeof handle.then === "function") handle = await handle;
    } catch (err) {
      root.console.error("xv1: page failed to mount: " + route.name, err);
      if (seq === shell.renderSeq) page.replaceChildren(el(shell.env.document, "p", "xv1-error", XV1.i18n.t("page_load_failed")));
      return;
    }
    if (seq !== shell.renderSeq) {
      if (handle && typeof handle.unmount === "function") handle.unmount();
      return;
    }
    shell.pageHandle = handle || null;
  }

  /** 单页：先按需加载脚本，再交给 XV1.pages.<name> 挂载；加载期间路由变了就放弃这次。 */
  async function showPage(shell, route, seq) {
    const doc = shell.env.document;
    const page = doc.getElementById("xv1-page");
    const t = XV1.i18n.t;
    doc.getElementById("xv1-home").hidden = true;
    page.hidden = false;
    shell.unmountPage();
    if (route.name === "not_found") {
      const home = el(doc, "a", "xv1-button", t("nav_home"));
      home.setAttribute("href", "/");
      home.setAttribute("data-xv1-link", "");
      page.replaceChildren(el(doc, "p", "xv1-empty", t("page_not_found")), home);
      return;
    }
    page.replaceChildren(el(doc, "p", "xv1-muted", t("loading")));
    if (route.spec.lazy) {
      try {
        await shell.loader.load(route.spec.lazy);
      } catch (err) {
        if (seq !== shell.renderSeq) return;
        root.console.error(err);
        page.replaceChildren(el(doc, "p", "xv1-error", t("page_load_failed")));
        return;
      }
      if (seq !== shell.renderSeq) return;
    }
    const mod = XV1.pages && XV1.pages[route.name];
    if (!mod || typeof mod.mount !== "function") {
      page.replaceChildren(el(doc, "p", "xv1-empty", t("page_unavailable")));
      return;
    }
    page.replaceChildren();
    await mountPage(shell, route, seq, page);
  }

  /** 拦截站内链接的点击：不整页跳转，改走 navigate（带修饰键的点击留给浏览器）。 */
  function linkHandler(shell) {
    return event => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const link = event.target && event.target.closest ? event.target.closest("a[data-xv1-link]") : null;
      if (!link) return;
      event.preventDefault();
      report(shell.navigate(link.getAttribute("href")), "navigation");
    };
  }

  /** 交给模块的依赖：请求客户端、文案、me、语言、跳转、共用事件流、徽标、加载器等。 */
  function shellDeps(shell, route) {
    const env = shell.env;
    return {
      api: shell.api, t: XV1.i18n.t, me: shell.me, locale: shell.locale, navigate: shell.navigate, route,
      refresh: path => shell.refresh(path),
      reloadMe: () => shell.reloadMe(),
      stream: shell.stream, badge: shell.badge, loader: shell.loader, document: env.document,
      formatDateTime: iso => XV1.i18n.formatDateTime(iso, shell.me && shell.me.timezone, shell.locale),
      takeToken: () => takeToken(env),
      assign: url => env.location.assign(url),
    };
  }

  /** 建主壳实例：持有 me、语言、请求客户端、加载器与当前页面。 */
  function createShell(env) {
    const shell = {
      env, me: null, locale: XV1.i18n.locale(), api: null, loader: null, stream: null,
      booted: false, homeMounted: false, homeHandles: [], pageHandle: null, renderSeq: 0, badgeNode: null,
      route: () => parseRoute(env.location),
      /** 站内跳转：改地址（replace 时不留历史），启动完成后立即重画。 */
      navigate(path, options) {
        const url = new URL(path, env.location.href);
        const target = url.pathname + url.search + url.hash;
        if (options && options.replace) env.history.replaceState(null, "", target);
        else env.history.pushState(null, "", target);
        return shell.booted ? shell.render() : Promise.resolve();
      },
      /** 按当前地址重画；未登录访问需要登录的页时转 /login。 */
      render() {
        const route = parseRoute(env.location);
        const seq = ++shell.renderSeq;
        markNav(env, route);
        if (!shell.me && !(route.spec && route.spec.auth)) return shell.navigate(loginPath(currentPath(env.location)), { replace: true });
        if (route.name === "home") { shell.unmountPage(); showHome(shell, route); return Promise.resolve(); }
        return showPage(shell, route, seq);
      },
      /** 离开当前单页时让它收尾。 */
      unmountPage() {
        const handle = shell.pageHandle;
        shell.pageHandle = null;
        if (handle && typeof handle.unmount === "function") handle.unmount();
      },
      /** 交给模块的依赖（见 shellDeps）。 */
      deps: route => shellDeps(shell, route),
      /**
       * 重新取 /v2/me、定语言、重画顶栏与当前页（登录成功、改语言后调用），resolve 为新的 me。
       * 给了 path 时先换到该地址且不留历史；给了 path 却仍未登录时原地不动、resolve 为 null。换了主人时先丢掉旧会话。
       */
      async refresh(path) {
        const before = shell.me;
        shell.me = await loadMe(shell.api, env);
        if (before && (!shell.me || shell.me.owner_id !== before.owner_id)) dropSession(shell);
        shell.locale = applyLocale(env, shell.me);
        shell.badgeNode = drawTopbar(env, shell.me);
        if (XV1.v3 && XV1.v3.orgSwitch) XV1.v3.orgSwitch.sync(env, shell.me, () => report(shell.refresh(), "org switch"));
        ensureStream(shell);
        if (path && !shell.me) return null;
        if (path) {
          const url = new URL(path, env.location.href);
          env.history.replaceState(null, "", url.pathname + url.search + url.hash);
        }
        await shell.render();
        return shell.me;
      },
      /**
       * 只重取 /v2/me、不重画当前页（「我」里改了模型密钥之后用）：同一位主人时换上新的 me，
       * 并告诉首页模块（有 meChanged(me) 的调用它，如概览收起密钥提示）；换了主人或没登录时退回 refresh()。
       */
      async reloadMe() {
        const me = await loadMe(shell.api, env);
        if (!me || !shell.me || me.owner_id !== shell.me.owner_id) return shell.refresh();
        shell.me = me;
        if (XV1.v3 && XV1.v3.orgSwitch) XV1.v3.orgSwitch.sync(env, shell.me, () => report(shell.refresh(), "org switch"));
        for (const handle of shell.homeHandles) {
          if (typeof handle.meChanged !== "function") continue;
          try { handle.meChanged(me); } catch (err) { root.console.error("xv1: home module failed to take the new me", err); }
        }
        return me;
      },
      /** 会话失效（请求回 401）：丢掉旧会话、收起顶栏入口，转登录页并记下原路径。 */
      lostSession() {
        const target = loginPath(currentPath(env.location));
        if (!shell.booted) return shell.navigate(target, { replace: true });
        shell.me = null;
        dropSession(shell);
        shell.badgeNode = drawTopbar(env, null);
        if (XV1.v3 && XV1.v3.orgSwitch) XV1.v3.orgSwitch.clearBanner(env.document);
        return shell.navigate(target, { replace: true });
      },
    };
    shell.badge = makeBadge(shell);
    return shell;
  }

  /** 已登录且事件流模块在时建一次事件流（启动时已登录，或登录成功后 refresh 时）。 */
  function ensureStream(shell) {
    if (shell.stream || !shell.me || !XV1.stream || typeof XV1.stream.create !== "function") return;
    // 不随第一次订阅自动开读：首页的舞台取回 /v2/stage 的 last_seq 后从那里开（seed + start），
    // 免得每次打开页面都把这位主人的全部历史事件重放给概览、对话与舞台。舞台不在时由 showHome 直接开。
    shell.stream = XV1.stream.create({ api: shell.api, fetch: shell.env.fetch, root: shell.env.win, autoStart: false });
  }

  /** 启动：建请求客户端与加载器，取 /v2/me，画顶栏，按当前地址渲染。 */
  async function boot(shell) {
    const env = shell.env;
    shell.api = XV1.api.create({
      fetch: env.fetch, locale: () => XV1.i18n.locale(), location: env.location,
      extraHeaders: () => (XV1.v3 && XV1.v3.orgSwitch ? XV1.v3.orgSwitch.headers(env.win) : null),
      onUnauthorized: () => { report(shell.lostSession(), "sign-in redirect"); },
    });
    shell.loader = XV1.loader.create({ document: env.document });
    XV1.load = shell.loader.load;
    try {
      shell.me = await loadMe(shell.api, env);
    } catch (err) {
      // 服务不可用等：页面上说明，并把错误原样抛给调用方
      const page = env.document.getElementById("xv1-page");
      page.hidden = false;
      page.replaceChildren(el(env.document, "p", "xv1-error", XV1.i18n.t("page_load_failed")));
      throw err;
    }
    shell.locale = applyLocale(env, shell.me);
    shell.badgeNode = drawTopbar(env, shell.me);
    if (XV1.v3 && XV1.v3.orgSwitch) XV1.v3.orgSwitch.sync(env, shell.me, () => report(shell.refresh(), "org switch"));
    ensureStream(shell);
    env.win.addEventListener("popstate", () => { report(shell.render(), "history navigation"); });
    env.document.addEventListener("click", linkHandler(shell));
    shell.booted = true;
    await shell.render();
    return shell;
  }

  /**
   * 启动主壳。opts：root（window，必填于测试）、可选覆盖 document / location / history / navigator / fetch。
   * 被嵌入（window.top 不是自己）时只显示拒绝说明并返回 null。
   */
  async function start(opts) {
    const o = opts || {};
    const win = o.root || root;
    const env = {
      win,
      document: o.document || win.document,
      location: o.location || win.location,
      history: o.history || win.history,
      navigator: o.navigator || win.navigator,
      fetch: o.fetch || win.fetch.bind(win),
    };
    if (win.top !== win.self) { refuse(env); return null; }
    applyLocale(env, null);
    const shell = createShell(env);
    XV1.shell.current = shell;
    return boot(shell);
  }

  XV1.shell = { start, parseRoute, safeNext, loginPath, routes: ROUTES, current: null };

  // 真页面里：脚本在解析期间执行，等 DOM 就绪、其余脚本都登记好后再启动
  const doc = root.document;
  if (doc && doc.readyState === "loading") {
    doc.addEventListener("DOMContentLoaded", () => {
      start({ root }).catch(err => { root.console.error("xv1: shell failed to start", err); });
    }, { once: true });
  }
})(globalThis);
