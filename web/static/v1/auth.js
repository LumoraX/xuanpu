// 注册与登录（首屏脚本）：/login（邮箱密码、Google、飞书、验证邮箱链接、找回与重设密码）与 /signup；文字全部经 t()。
//
// 地址约定：/login?verify=<令牌> 是验证邮件里的链接，/login?reset=<令牌> 是重设密码邮件里的链接。
// /login?next=<站内路径> 是会话失效时主壳记下的原路径：登录成功（含第三方登录的 return_to）后回到那里，
// 只认本站相对路径（XV1.shell.safeNext），其余回首页。
// 已登录时打开 /login、/signup（不带令牌）直接去 next（缺省首页）；登录成功后经 deps.refresh(next) 重取 /v2/me 再过去。
// 登录接口成功但重取 /v2/me 仍是未登录（浏览器没存下会话）时留在登录页并说明，不悄悄退回空表单。
// 第三方登录是普通链接（整页跳转到 /v2/auth/oauth/<提供方>/start），回调由服务端 302 回 return_to。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.pages = XV1.pages || {};
  // 第三方登录：提供方与按钮文案的键
  const OAUTH = [["google", "oauth_google"], ["feishu", "oauth_feishu"]];
  // 各请求认得的错误码到文案键；不在表里的错误记进控制台并给通用说明
  const LOGIN_ERRORS = { invalid_credentials: "login_failed", session_missing: "login_no_session" };
  const SIGNUP_ERRORS = { email_taken: "signup_email_taken", weak_password: "password_weak" };
  const RESET_ERRORS = { token_expired: "reset_expired", weak_password: "password_weak" };
  const VERIFY_ERRORS = { token_expired: "verify_expired" };

  /** 第三方登录起点地址：登录意图，回来落在 next（缺省首页）。 */
  function oauthHref(provider, next) {
    return "/v2/auth/oauth/" + provider + "/start?intent=login&return_to=" + encodeURIComponent(next || "/");
  }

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

  /** 按错误码查文案键；401 视同 table 里的 401 项（登录口令不对时服务端可能不给码）。 */
  function knownError(err, table) {
    if (!(err instanceof XV1.ApiError)) return null;
    if (Object.prototype.hasOwnProperty.call(table, err.code)) return table[err.code];
    if (err.status === 401 && table.invalid_credentials) return table.invalid_credentials;
    return null;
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

  /** 一张表单：字段、错误行（默认隐藏）与提交按钮。 */
  function makeForm(ctx, role, fields, submitKey) {
    const form = el(ctx.doc, "form", "xv1-auth-form");
    form.setAttribute("data-role", role);
    form.setAttribute("novalidate", "");
    const error = el(ctx.doc, "p", "xv1-error xv1-auth-error");
    error.setAttribute("data-role", "error");
    error.setAttribute("role", "alert");
    error.hidden = true;
    const submit = el(ctx.doc, "button", "xv1-button xv1-button--primary", ctx.t(submitKey));
    submit.type = "submit";
    form.append(...fields.map(spec => field(ctx, spec)), error, submit);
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
   * 把表单接到一次请求。opts：required（必填字段名）、send(values) → Promise、errors（错误码 → 文案键）、
   * done(result, values)。提交期间按钮禁用并显示「请稍候」；认得的错误给对应说明，不认得的记控制台并给通用说明。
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

  /** 「或者」分隔与 Google、飞书两个第三方登录链接（普通链接，整页跳转）。 */
  function oauthBlock(ctx) {
    const block = el(ctx.doc, "div", "xv1-auth-alt");
    block.append(el(ctx.doc, "p", "xv1-muted xv1-auth-or", ctx.t("auth_or")));
    for (const [provider, key] of OAUTH) {
      const link = el(ctx.doc, "a", "xv1-button xv1-auth-oauth", ctx.t(key));
      link.setAttribute("href", oauthHref(provider, nextOf(ctx.deps)));
      link.setAttribute("data-role", "oauth-" + provider);
      block.append(link);
    }
    return block;
  }

  /** 登录屏：邮箱密码表单、忘了密码、第三方登录、去注册；成功后重取 /v2/me 并进首页。 */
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
      done: async () => {
        const me = await ctx.deps.refresh(nextOf(ctx.deps));
        if (!me) throw new XV1.ApiError(401, "session_missing", "signed in but /v2/me still answers 401");
      },
    });
    const forgot = switchButton(ctx, "to-forgot", "forgot_link", () => {
      showForgot(ctx, form.querySelector('input[name="email"]').value.trim());
    });
    box.append(form, forgot, oauthBlock(ctx), innerLink(ctx, "/signup", "login_to_signup"));
  }

  /** 找回密码屏：填邮箱发重设链接；不论邮箱是否注册过都给同一句说明。 */
  function showForgot(ctx, email) {
    const box = screen(ctx, "forgot_title");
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

  /** 重设密码屏（来自邮件里的 ?reset=<令牌>）：设新密码，成功后回登录屏并说明。 */
  function showReset(ctx, token) {
    const box = screen(ctx, "reset_title");
    const form = makeForm(ctx, "reset-form", [
      { name: "password", type: "password", label: "field_new_password", autocomplete: "new-password", hint: "password_hint" },
    ], "reset_submit");
    bindForm(ctx, form, {
      required: ["password"],
      errors: RESET_ERRORS,
      send: v => ctx.api.post("/v2/auth/password/reset", { token, password: v.password }),
      done: () => showLogin(ctx, { key: "reset_done" }),
    });
    box.append(form, switchButton(ctx, "to-forgot", "reset_request_new", () => showForgot(ctx, "")),
      switchButton(ctx, "to-login", "back_to_login", () => showLogin(ctx)));
  }

  /** 验证邮箱（来自邮件里的 ?verify=<令牌>）：先说「正在验证」，有结果后回登录屏并说明结果。 */
  async function verifyEmail(ctx, token) {
    screen(ctx, "login_title", { key: "verify_pending" });
    try {
      await ctx.api.post("/v2/auth/verify-email", { token });
      if (ctx.alive) showLogin(ctx, { key: "verify_done" });
    } catch (err) {
      const key = knownError(err, VERIFY_ERRORS);
      if (!key) root.console.error("xv1: email verification failed", err);
      if (ctx.alive) showLogin(ctx, { key: key || "auth_failed", error: true });
    }
  }

  /** 注册屏：邮箱、密码、称呼；带上当前语言与浏览器时区；202 后换成「去邮箱看看」。 */
  function showSignup(ctx) {
    const box = screen(ctx, "signup_title");
    const form = makeForm(ctx, "signup-form", [
      { name: "email", type: "email", label: "field_email", autocomplete: "email" },
      { name: "password", type: "password", label: "field_password", autocomplete: "new-password", hint: "password_hint" },
      { name: "display_name", type: "text", label: "field_name", autocomplete: "nickname", required: false },
    ], "signup_submit");
    bindForm(ctx, form, {
      required: ["email", "password"],
      errors: SIGNUP_ERRORS,
      send: v => ctx.api.post("/v2/auth/signup", signupBody(ctx, v)),
      done: (_, v) => showSignupSent(ctx, v.email),
    });
    box.append(form, oauthBlock(ctx), innerLink(ctx, "/login", "signup_to_login"));
  }

  /** 注册请求体：称呼留空时不发；时区取浏览器的（取不到就不发，由服务端用缺省）。 */
  function signupBody(ctx, values) {
    const body = { email: values.email, password: values.password, locale: XV1.i18n.tag(ctx.deps.locale) };
    if (values.display_name) body.display_name = values.display_name;
    const zone = new root.Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone) body.timezone = zone;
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

  /** 已登录又打开登录、注册页（不带邮件令牌）时去 next（缺省首页）；返回是否已转走。 */
  function leaveIfSignedIn(deps, query) {
    if (!deps.me || query.verify || query.reset) return false;
    deps.navigate(nextOf(deps), { replace: true }).catch(err => { root.console.error("xv1: leaving the sign-in page failed", err); });
    return true;
  }

  /** 建页面上下文：卸载后 alive 为假，迟到的响应不再动页面。 */
  function context(el_, deps) {
    return { root: el_, doc: el_.ownerDocument || deps.document, t: deps.t, api: deps.api, deps, alive: true };
  }

  /** /login：按查询参数决定先显示验证结果、重设密码还是登录表单。 */
  function mountLogin(el_, deps) {
    const query = deps.route.query || {};
    if (leaveIfSignedIn(deps, query)) return null;
    const ctx = context(el_, deps);
    if (query.verify) verifyEmail(ctx, query.verify).catch(err => { root.console.error("xv1: email verification view failed", err); });
    else if (query.reset) showReset(ctx, query.reset);
    else showLogin(ctx);
    return { unmount() { ctx.alive = false; } };
  }

  /** /signup：注册表单。 */
  function mountSignup(el_, deps) {
    if (leaveIfSignedIn(deps, deps.route.query || {})) return null;
    const ctx = context(el_, deps);
    showSignup(ctx);
    return { unmount() { ctx.alive = false; } };
  }

  XV1.pages.login = { mount: mountLogin };
  XV1.pages.signup = { mount: mountSignup };
  XV1.auth = { oauthHref };
})(globalThis);
