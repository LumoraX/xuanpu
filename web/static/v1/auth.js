// 注册与登录（首屏脚本）：/login（邮箱密码、Google、飞书、找回密码）、/signup（注册，可带邀请令牌）、
// /setup（首位主人的开通链接）、/verify-email（验证邮件里的链接）、/reset-password（重设邮件里的链接）；文字全部经 t()。
//
// 令牌：服务端发出的链接都是 {public_url}/<页>#token=<令牌>，令牌在片段里（浏览器不会发给服务端）。页面挂载时经
// deps.takeToken() 取出并立即从地址栏去掉，之后只留在这一页的内存里；令牌永远不进查询串。
// /login?next=<站内路径> 是会话失效时主壳记下的原路径：登录成功（含第三方登录的 return_to）后回到那里，
// 只认本站相对路径（XV1.shell.safeNext），其余回首页。
// 已登录时打开 /login、/signup（不带令牌）直接去 next（缺省首页）；登录成功后经 deps.refresh(next) 重取 /v2/me 再过去。
// 登录接口成功但重取 /v2/me 仍是未登录（浏览器没存下会话）时留在原页并说明，不悄悄退回空表单。
// 第三方登录是按钮：POST /v2/auth/oauth/<提供方>/start（体 {intent, return_to, setup_token?}）拿到授权页地址，
// 再经 deps.assign 整页跳过去；回调由服务端 302 回 return_to。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.pages = XV1.pages || {};
  // 第三方登录：提供方与按钮文案的键
  const OAUTH = [["google", "oauth_google"], ["feishu", "oauth_feishu"]];
  // 口令至少几位（与服务端 MIN_PASSWORD_LENGTH 一致）；短了不发请求，当场说明
  const MIN_PASSWORD = 10;
  // 各请求认得的错误码到文案键；不在表里的错误记进控制台并给通用说明
  const LOGIN_ERRORS = { unauthenticated: "login_failed", session_missing: "login_no_session" };
  const SIGNUP_ERRORS = { invalid_request: "signup_invalid", signup_closed: "signup_closed", rate_limited: "auth_throttled", session_missing: "login_no_session" };
  // 带令牌注册时 400 多半是链接用不了（失效、用过、不是给这个邮箱的）
  const TOKEN_SIGNUP_ERRORS = { ...SIGNUP_ERRORS, invalid_request: "signup_link_invalid" };
  const RESET_ERRORS = { invalid_request: "reset_invalid" };
  const VERIFY_ERRORS = { invalid_request: "verify_invalid", signup_closed: "signup_closed", session_missing: "login_no_session" };
  const OAUTH_ERRORS = { not_found: "oauth_unavailable", signup_closed: "signup_closed" };
  // 跨页的一次性提示（重设密码成功后转到 /login 时带过去）；只在内存里
  let flash = null;

  /** 登录后要去的地址：取查询参数 next，只认本站相对路径。 */
  function nextOf(deps) {
    return XV1.shell.safeNext((deps.route.query || {}).next);
  }

  /** 建一个带类名与文字的元素。 */
  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** 按错误码查文案键；401 没有码时视同 table 里的 unauthenticated 项。 */
  function knownError(err, table) {
    if (!(err instanceof XV1.ApiError)) return null;
    if (Object.prototype.hasOwnProperty.call(table, err.code)) return table[err.code];
    if (err.status === 401 && table.unauthenticated) return table.unauthenticated;
    return null;
  }

  /** 口令太短时给文案键，否则 null。 */
  function weakPassword(values) {
    return String(values.password || "").length < MIN_PASSWORD ? "password_weak" : null;
  }

  /** 一个带标签的输入框：spec = {name, type, label, autocomplete, hint, required, value}。 */
  function field(ctx, spec) {
    const wrap = el(ctx.doc, "label", "xv1-auth-field");
    const input = el(ctx.doc, "input", "xv1-input");
    input.name = spec.name;
    input.type = spec.type;
    input.autocomplete = spec.autocomplete;
    if (spec.required !== false) input.required = true;
    if (spec.value) input.value = spec.value;
    wrap.append(el(ctx.doc, "span", "xv1-auth-label", ctx.t(spec.label)), input);
    if (spec.hint) wrap.append(el(ctx.doc, "span", "xv1-muted xv1-auth-hint", ctx.t(spec.hint)));
    return wrap;
  }

  /** 错误行（默认隐藏）。 */
  function errorLine(ctx, role) {
    const error = el(ctx.doc, "p", "xv1-error xv1-auth-error");
    error.setAttribute("data-role", role);
    error.setAttribute("role", "alert");
    error.hidden = true;
    return error;
  }

  /** 一张表单：字段、错误行（默认隐藏）与提交按钮。 */
  function makeForm(ctx, role, fields, submitKey) {
    const form = el(ctx.doc, "form", "xv1-auth-form");
    form.setAttribute("data-role", role);
    form.setAttribute("novalidate", "");
    const submit = el(ctx.doc, "button", "xv1-button xv1-button--primary", ctx.t(submitKey));
    submit.type = "submit";
    form.append(...fields.map(spec => field(ctx, spec)), errorLine(ctx, "error"), submit);
    return form;
  }

  /** 读表单里各输入框的值；邮箱与名字去掉首尾空白，密码原样。 */
  function readForm(form) {
    const values = {};
    for (const input of form.querySelectorAll("input")) {
      values[input.name] = input.type === "password" ? input.value : input.value.trim();
    }
    return values;
  }

  /**
   * 把表单接到一次请求。opts：required（必填字段名）、check(values) → 文案键或 null（发请求前的本地检查）、
   * send(values) → Promise、errors（错误码 → 文案键）、done(result, values)。提交期间按钮禁用并显示「请稍候」；
   * 认得的错误给对应说明，不认得的记控制台并给通用说明。
   */
  function bindForm(ctx, form, opts) {
    const error = form.querySelector('[data-role="error"]');
    const submit = form.querySelector('button[type="submit"]');
    const label = submit.textContent;
    const say = key => { error.textContent = ctx.t(key); error.hidden = false; };
    let busy = false;
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (busy) return;
      const values = readForm(form);
      if (opts.required.some(name => !values[name])) { say("auth_missing"); return; }
      const local = opts.check ? opts.check(values) : null;
      if (local) { say(local); return; }
      busy = true;
      error.hidden = true;
      submit.disabled = true;
      submit.textContent = ctx.t("auth_pending");
      try {
        const result = await opts.send(values);
        if (ctx.alive) await opts.done(result, values);
      } catch (err) {
        const key = knownError(err, opts.errors);
        if (!key) root.console.error("xv1: auth request failed", err);
        if (ctx.alive) say(key || "auth_failed");
      } finally {
        busy = false;
        submit.disabled = false;
        submit.textContent = label;
      }
    });
  }

  /** 换一屏：清空页面，画标题、可选的提示行（notice = {key, error}），返回内容容器。 */
  function screen(ctx, titleKey, notice) {
    const box = el(ctx.doc, "section", "xv1-auth xv1-card");
    box.append(el(ctx.doc, "h1", null, ctx.t(titleKey)), el(ctx.doc, "p", "xv1-muted xv1-auth-tagline", ctx.t("auth_tagline")));
    if (notice) {
      const line = el(ctx.doc, "p", notice.error ? "xv1-error xv1-auth-notice" : "xv1-auth-notice", ctx.t(notice.key));
      line.setAttribute("data-role", "notice");
      line.setAttribute("role", notice.error ? "alert" : "status");
      box.append(line);
    }
    ctx.root.replaceChildren(box);
    return box;
  }

  /** 页内切换用的按钮（不改地址）。 */
  function switchButton(ctx, role, key, onClick) {
    const button = el(ctx.doc, "button", "xv1-button xv1-button--quiet", ctx.t(key));
    button.type = "button";
    button.setAttribute("data-role", role);
    button.addEventListener("click", onClick);
    return button;
  }

  /** 站内链接（由主壳拦截，不整页跳转）。 */
  function innerLink(ctx, href, key) {
    const link = el(ctx.doc, "a", "xv1-auth-switch", ctx.t(key));
    link.setAttribute("href", href);
    link.setAttribute("data-xv1-link", "");
    return link;
  }

  /** 登录接口成功之后：重取 /v2/me 并去 next；浏览器没存下会话时抛 session_missing。 */
  async function enter(ctx, next) {
    const me = await ctx.deps.refresh(next);
    if (!me) throw new XV1.ApiError(401, "session_missing", "signed in but /v2/me still answers 401");
  }

  /** 第三方登录的请求体：注册、开通页带上内存里的令牌，回来落在首页；登录页回到 next。 */
  function oauthBody(ctx, token) {
    const body = { intent: "login", return_to: token ? "/" : nextOf(ctx.deps) };
    if (token) body.setup_token = token;
    return body;
  }

  // 第三方登录只跳到各家的授权页主机（与 server/kernel/owner/google.py、identity 配置的缺省一致；飞书含 Lark 国际版）。
  // 自托管改了飞书 accounts_base 的，要在这里加上对应主机。
  const OAUTH_HOSTS = {
    google: ["accounts.google.com"],
    feishu: [
      "accounts.feishu.cn", "open.feishu.cn", "passport.feishu.cn",
      "accounts.larksuite.com", "open.larksuite.com", "passport.larksuite.com",
    ],
  };

  /** 点一个第三方登录按钮：POST start 拿授权页地址，再整页跳过去；出错写在 error 行。 */
  async function startOAuth(ctx, provider, token, error) {
    try {
      const res = await ctx.api.post("/v2/auth/oauth/" + provider + "/start", oauthBody(ctx, token));
      const location = res && res.location;
      const target = XV1.api.safeRedirect(location, OAUTH_HOSTS[provider] || []);
      if (!target) {
        // 没给地址，或不是这家提供方的授权页（白名单外的主机、javascript:、http: 等）：不跳。
        // 日志只记主机名——start 的响应里可能带 state，不整段记。
        root.console.error("xv1: oauth start refused a redirect to host " + (location ? XV1.api.hostOf(location) : "(none)"));
        if (ctx.alive) { error.textContent = ctx.t("auth_failed"); error.hidden = false; }
        return;
      }
      if (ctx.alive) ctx.deps.assign(target);
    } catch (err) {
      const key = knownError(err, OAUTH_ERRORS);
      if (!key) root.console.error("xv1: oauth start failed", err);
      if (ctx.alive) { error.textContent = ctx.t(key || "auth_failed"); error.hidden = false; }
    }
  }

  /** 「或者」分隔与 Google、飞书两个第三方登录按钮（令牌只进请求体，不进任何地址）。 */
  function oauthBlock(ctx, token) {
    const block = el(ctx.doc, "div", "xv1-auth-alt");
    block.append(el(ctx.doc, "p", "xv1-muted xv1-auth-or", ctx.t("auth_or")));
    const error = errorLine(ctx, "oauth-error");
    let busy = false;
    for (const [provider, key] of OAUTH) {
      const button = el(ctx.doc, "button", "xv1-button xv1-auth-oauth", ctx.t(key));
      button.type = "button";
      button.setAttribute("data-role", "oauth-" + provider);
      button.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        error.hidden = true;
        try { await startOAuth(ctx, provider, token, error); } finally { busy = false; }
      });
      block.append(button);
    }
    block.append(error);
    return block;
  }

  /** 登录屏：邮箱密码表单、忘了密码、第三方登录、去注册；成功后重取 /v2/me 并进 next。 */
  function showLogin(ctx, notice) {
    const box = screen(ctx, "login_title", notice);
    const form = makeForm(ctx, "login-form", [
      { name: "email", type: "email", label: "field_email", autocomplete: "email" },
      { name: "password", type: "password", label: "field_password", autocomplete: "current-password" },
    ], "login_submit");
    bindForm(ctx, form, {
      required: ["email", "password"],
      errors: LOGIN_ERRORS,
      send: v => ctx.api.post("/v2/auth/login", { email: v.email, password: v.password }),
      done: () => enter(ctx, nextOf(ctx.deps)),
    });
    const forgot = switchButton(ctx, "to-forgot", "forgot_link", () => {
      showForgot(ctx, form.querySelector('input[name="email"]').value.trim());
    });
    box.append(form, forgot, oauthBlock(ctx, null), innerLink(ctx, "/signup", "login_to_signup"));
  }

  /** 找回密码屏：填邮箱发重设链接；不论邮箱是否注册过都给同一句说明。 */
  function showForgot(ctx, email, notice) {
    const box = screen(ctx, "forgot_title", notice);
    box.append(el(ctx.doc, "p", "xv1-muted", ctx.t("forgot_hint")));
    const form = makeForm(ctx, "forgot-form", [
      { name: "email", type: "email", label: "field_email", autocomplete: "email", value: email },
    ], "forgot_submit");
    bindForm(ctx, form, {
      required: ["email"],
      errors: {},
      send: v => ctx.api.post("/v2/auth/password/forgot", { email: v.email }),
      done: () => {
        const sent = el(ctx.doc, "p", "xv1-auth-notice", ctx.t("forgot_sent"));
        sent.setAttribute("role", "status");
        form.replaceWith(sent);
      },
    });
    box.append(form, switchButton(ctx, "to-login", "back_to_login", () => showLogin(ctx)));
  }

  /** 重设密码屏（来自 /reset-password#token=）：设新密码，成功后转到 /login 并说明。 */
  function showReset(ctx, token) {
    const box = screen(ctx, "reset_title");
    const form = makeForm(ctx, "reset-form", [
      { name: "password", type: "password", label: "field_new_password", autocomplete: "new-password", hint: "password_hint" },
    ], "reset_submit");
    bindForm(ctx, form, {
      required: ["password"],
      check: weakPassword,
      errors: RESET_ERRORS,
      send: v => ctx.api.post("/v2/auth/password/reset", { token, password: v.password }),
      done: () => {
        flash = { key: "reset_done" };
        return ctx.deps.navigate("/login", { replace: true });
      },
    });
    box.append(form, switchButton(ctx, "to-forgot", "reset_request_new", () => showForgot(ctx, "")),
      switchButton(ctx, "to-login", "back_to_login", () => showLogin(ctx)));
  }

  /** 验证邮箱（来自 /verify-email#token=）：先说「正在验证」；服务端建好主人并登录后进首页，失败回登录屏说明。 */
  async function verifyEmail(ctx, token) {
    screen(ctx, "verify_title", { key: "verify_pending" });
    try {
      await ctx.api.post("/v2/auth/verify-email", { token });
      if (ctx.alive) await enter(ctx, "/");
    } catch (err) {
      const key = knownError(err, VERIFY_ERRORS);
      if (!key) root.console.error("xv1: email verification failed", err);
      if (ctx.alive) showLogin(ctx, { key: key || "auth_failed", error: true });
    }
  }

  /**
   * 注册屏（/signup，或带开通令牌的 /setup）。opts：token（内存里的邀请或开通令牌，没有为 null）、titleKey、hintKey。
   * 201（带有效令牌，已登录）进首页；202 换成「去邮箱看看」。
   */
  function showSignup(ctx, opts) {
    const box = screen(ctx, opts.titleKey);
    if (opts.hintKey) box.append(el(ctx.doc, "p", "xv1-muted", ctx.t(opts.hintKey)));
    const form = makeForm(ctx, "signup-form", [
      { name: "email", type: "email", label: "field_email", autocomplete: "email" },
      { name: "password", type: "password", label: "field_password", autocomplete: "new-password", hint: "password_hint" },
      { name: "display_name", type: "text", label: "field_name", autocomplete: "nickname", required: false },
    ], "signup_submit");
    bindForm(ctx, form, {
      required: ["email", "password"],
      check: weakPassword,
      errors: opts.token ? TOKEN_SIGNUP_ERRORS : SIGNUP_ERRORS,
      send: v => ctx.api.post("/v2/auth/signup", signupBody(ctx, v, opts.token)),
      done: (result, v) => (result && result.owner_id ? enter(ctx, "/") : showSignupSent(ctx, v.email)),
    });
    box.append(form, oauthBlock(ctx, opts.token), innerLink(ctx, "/login", "signup_to_login"));
  }

  /** 注册请求体：称呼留空时不发；时区取浏览器的（取不到就不发，由服务端用缺省）；有令牌带上 setup_token。 */
  function signupBody(ctx, values, token) {
    const body = { email: values.email, password: values.password, locale: XV1.i18n.tag(ctx.deps.locale) };
    if (values.display_name) body.display_name = values.display_name;
    const zone = new root.Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone) body.timezone = zone;
    if (token) body.setup_token = token;
    return body;
  }

  /** 注册成功：请主人去邮箱点验证链接，并给回登录的链接。 */
  function showSignupSent(ctx, email) {
    const box = screen(ctx, "signup_sent_title");
    const note = el(ctx.doc, "div", "xv1-auth-sent");
    note.setAttribute("data-role", "signup-sent");
    note.append(el(ctx.doc, "p", null, ctx.t("signup_sent", { email })), innerLink(ctx, "/login", "back_to_login"));
    box.append(note);
  }

  /** 链接不完整（没有令牌）：说明，并给回登录的链接。 */
  function showLinkBroken(ctx, titleKey, noticeKey) {
    const box = screen(ctx, titleKey, { key: noticeKey, error: true });
    box.append(innerLink(ctx, "/login", "back_to_login"));
  }

  /** 已登录又打开登录、注册页（不带令牌）时去 next（缺省首页）；返回是否已转走。 */
  function leaveIfSignedIn(deps) {
    if (!deps.me) return false;
    deps.navigate(nextOf(deps), { replace: true }).catch(err => { root.console.error("xv1: leaving the sign-in page failed", err); });
    return true;
  }

  /** 建页面上下文：卸载后 alive 为假，迟到的响应不再动页面。 */
  function context(el_, deps) {
    return { root: el_, doc: el_.ownerDocument || deps.document, t: deps.t, api: deps.api, deps, alive: true };
  }

  /** 页面句柄：卸载时让迟到的响应不再动页面。 */
  function handle(ctx) {
    return { unmount() { ctx.alive = false; } };
  }

  /** /login：登录表单（重设密码成功转来时带一行说明）。 */
  function mountLogin(el_, deps) {
    if (leaveIfSignedIn(deps)) return null;
    const ctx = context(el_, deps);
    const notice = flash;
    flash = null;
    showLogin(ctx, notice);
    return handle(ctx);
  }

  /** /signup：注册表单；带 #token= 的是邀请链接，已登录也照样显示。 */
  function mountSignup(el_, deps) {
    const token = deps.takeToken();
    if (!token && leaveIfSignedIn(deps)) return null;
    const ctx = context(el_, deps);
    showSignup(ctx, { token, titleKey: "signup_title", hintKey: token ? "signup_invite_hint" : null });
    return handle(ctx);
  }

  /** /setup：首位主人的开通链接，表单同注册，带上开通令牌。 */
  function mountSetup(el_, deps) {
    const token = deps.takeToken();
    const ctx = context(el_, deps);
    if (token) showSignup(ctx, { token, titleKey: "setup_title", hintKey: "setup_hint" });
    else showLinkBroken(ctx, "setup_title", "link_incomplete");
    return handle(ctx);
  }

  /** /verify-email：兑现验证链接。 */
  function mountVerify(el_, deps) {
    const token = deps.takeToken();
    const ctx = context(el_, deps);
    if (token) verifyEmail(ctx, token).catch(err => { root.console.error("xv1: email verification view failed", err); });
    else showLogin(ctx, { key: "verify_invalid", error: true });
    return handle(ctx);
  }

  /** /reset-password：设新密码；链接不完整时直接给找回表单。 */
  function mountReset(el_, deps) {
    const token = deps.takeToken();
    const ctx = context(el_, deps);
    if (token) showReset(ctx, token);
    else showForgot(ctx, "", { key: "reset_invalid", error: true });
    return handle(ctx);
  }

  XV1.pages.login = { mount: mountLogin };
  XV1.pages.signup = { mount: mountSignup };
  XV1.pages.setup = { mount: mountSetup };
  XV1.pages.verify = { mount: mountVerify };
  XV1.pages.reset = { mount: mountReset };
  XV1.auth = { oauthBody, MIN_PASSWORD };
})(globalThis);
