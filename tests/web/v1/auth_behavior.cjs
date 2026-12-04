// 注册与登录的真脚本行为：邮箱登录、Google 与飞书按钮（POST start 再整页跳转）、注册后去邮箱、邀请与开通链接、验证邮箱、
// 找回与重设密码（链接令牌在 #token= 片段里，取出后立即离开地址栏，不进任何请求地址）、已登录跳首页、页面不出现组织后台式称呼；
// 会话中途失效时回登录页并在登录后回到原路径（next），换了会话不留上一位的首页模块与事件流。
// 每个用例结束时检查：没有发出没人接的请求（env.assertNoUnmatched），没有没人接的 Promise 拒绝。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");

const ME = h.loadFixture("me");
const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const FORBIDDEN = /企业|租户|员工|enterprise|tenant|employee/i;

/**
 * 建环境并启动主壳。signedIn 为假时 /v2/me 先回 401，登录接口成功后再回 ME（与假服务的会话 cookie 一致）。
 * opts.routes 是额外的路由（会覆盖默认的）；也可以是函数 state => 路由表（路由里要改会话状态时用）。
 */
async function boot(url, opts = {}) {
  const state = { session: Boolean(opts.signedIn) };
  const routes = {
    // 首页对话与事件流（Task 4 起首页挂对话与输入）：空对话、立即结束的流
    "GET /v2/conversation/messages": { items: [], next_before: null },
    "GET /v2/stream": () => h.text("", { headers: { "content-type": "text/event-stream" } }),
    // 首页概览（Task 5 起首页挂概览）：四块都空
    "GET /v2/overview": { today: [], waiting: [], in_progress: [], notifications: [] },
    "GET /v2/decisions": { decisions: [] },
    // 首页舞台（Task 6 起首页挂舞台）：没有事件
    "GET /v2/stage": { events: [], last_seq: 0 },
    // 「更多」（Task 8 起按表单生成）：没有表单
    "GET /v2/forms": { forms: [] },
    // 「我 · 用量」（Task 9 起取真数据）：夹具里的这个月
    "GET /v2/usage": () => h.loadFixture("usage"),
    "GET /v2/me": () => (state.session ? ME : h.apiError(401, "unauthenticated", "not signed in")),
    "POST /v2/auth/login": req => {
      if (req.body.email === ME.email && req.body.password === "right-password") { state.session = true; return { owner_id: ME.owner_id }; }
      return h.apiError(401, "unauthenticated", "email or password is wrong");
    },
    ...(typeof opts.routes === "function" ? opts.routes(state) : opts.routes || {}),
  };
  const env = h.createEnv({ url, language: opts.language || "zh-CN", routes });
  envs.push(env);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  if (opts.before) opts.before(env);
  const shell = await h.startShell(env);
  return { env, shell, state, L: env.window.XV1.locales[opts.language && opts.language.startsWith("en") ? "en" : "zh"] };
}
const $ = (env, sel) => env.document.querySelector(sel);
const page = env => $(env, "#xv1-page");
const text = env => h.allText(page(env), { visibleOnly: true });

/** 填表并提交：values 的键是输入框的 name。 */
async function fill(env, formSel, values) {
  const form = $(env, formSel);
  assert.ok(form, "form " + formSel);
  for (const [name, value] of Object.entries(values)) {
    const input = form.querySelector('input[name="' + name + '"]');
    assert.ok(input, formSel + " has input " + name);
    input.value = value;
    input.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  }
  form.querySelector('button[type="submit"]').click();
  await env.flush();
}

const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("email login: posts credentials, refreshes /v2/me and lands on home without a page load", async () => {
  const { env, shell, L } = await boot("/login");
  assert.equal(env.location.pathname, "/login");
  assert.ok(text(env).includes(L.login_title));
  await fill(env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
  const [call] = env.callsTo("POST /v2/auth/login");
  assert.deepEqual(h.plain(call.body), { email: ME.email, password: "right-password" });
  assert.equal(call.headers["x-requested-by"], "xuanpu");
  assert.equal(env.location.pathname, "/");
  assert.equal(env.history.length, 1, "login is replaced by home, back does not return to the form");
  assert.equal(env.callsTo("GET /v2/me").length, 2);
  assert.equal(shell.me.owner_id, ME.owner_id);
  assert.equal($(env, "#xv1-home").hidden, false);
  assert.equal(page(env).hidden, true);
  assert.equal($(env, "#xv1-topbar .xv1-nav").hidden, false);
  assert.deepEqual(env.pageLoads, []);
  assert.deepEqual(env.unmatched, []);
});

test("email login failure: says so, stays on /login, does not redirect, button usable again", async () => {
  const { env, L } = await boot("/login");
  await fill(env, '[data-role="login-form"]', { email: ME.email, password: "wrong-password" });
  assert.equal(env.location.pathname, "/login");
  const error = $(env, '[data-role="login-form"] [data-role="error"]');
  assert.equal(error.hidden, false);
  assert.equal(error.textContent, L.login_failed);
  assert.equal($(env, '[data-role="login-form"] button[type="submit"]').disabled, false);
  assert.equal(env.callsTo("GET /v2/me").length, 1);
});

test("empty fields are explained without sending a request", async () => {
  const { env, L } = await boot("/login");
  await fill(env, '[data-role="login-form"]', { email: "  ", password: "" });
  assert.equal(env.callsTo("POST /v2/auth/login").length, 0);
  assert.equal($(env, '[data-role="login-form"] [data-role="error"]').textContent, L.auth_missing);
});

test("unexpected server error: generic message and an error in the console, not swallowed", async () => {
  const { env, L } = await boot("/login", { routes: { "POST /v2/auth/login": h.apiError(500, "internal", "boom") } });
  await fill(env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
  assert.equal($(env, '[data-role="login-form"] [data-role="error"]').textContent, L.auth_failed);
  assert.equal(env.logsAt("error").length, 1);
  assert.equal(env.location.pathname, "/login");
});

/** 第三方登录：假的 start 接口，回一个授权页地址（像真服务那样不是本站地址）。 */
const AUTH_PAGE = { google: "https://accounts.google.com/o/oauth2/v2/auth?state=s-1", feishu: "https://accounts.feishu.cn/open-apis/authen/v1/authorize?state=s-1" };
const oauthStart = req => ({ location: AUTH_PAGE[req.params.provider] });

/** 页面发出的全部请求地址、地址栏历史与当前地址里都不带令牌。 */
function assertTokenNowhereInUrls(env, token) {
  for (const call of env.calls) assert.ok(!String(call.url || call.path).includes(token), "request url carries the token: " + (call.url || call.path));
  for (const entry of env.history.entries) assert.ok(!entry.url.includes(token), "history entry keeps the token: " + entry.url);
  assert.ok(!env.location.href.includes(token), "address bar keeps the token");
}

test("Google and Feishu buttons POST the OAuth start and then load the returned page", async () => {
  for (const url of ["/login", "/signup"]) {
    for (const provider of ["google", "feishu"]) {
      const { env, L } = await boot(url, { routes: { "POST /v2/auth/oauth/:provider/start": oauthStart } });
      const button = $(env, '[data-role="oauth-' + provider + '"]');
      assert.ok(button, url + " " + provider);
      assert.equal(button.localName, "button");
      assert.equal(button.textContent, L["oauth_" + provider]);
      assert.equal(env.document.querySelectorAll("#xv1-page a[href*='/v2/']").length, 0, "no link straight to an API url");
      button.click();
      await env.flush();
      const [call] = env.callsTo("POST /v2/auth/oauth/:provider/start");
      assert.equal(call.params.provider, provider);
      assert.deepEqual(h.plain(call.body), { intent: "login", return_to: "/" });
      assert.equal(call.headers["x-requested-by"], "xuanpu");
      assert.deepEqual(h.plain(env.pageLoads), [{ kind: "assign", url: AUTH_PAGE[provider] }]);
      assert.equal(env.callsTo("POST /v2/auth/login").length, 0);
    }
  }
});

test("OAuth start failures are explained next to the buttons; unexpected ones go to the console", async () => {
  const replies = [h.apiError(404, "not_found", "not configured"), h.apiError(500, "internal_error", "boom"), {}];
  const { env, L } = await boot("/login", { routes: { "POST /v2/auth/oauth/:provider/start": () => replies.shift() } });
  const error = () => $(env, '[data-role="oauth-error"]');
  $(env, '[data-role="oauth-feishu"]').click();
  await env.flush();
  assert.equal(error().hidden, false);
  assert.equal(error().textContent, L.oauth_unavailable);
  assert.equal(env.logsAt("error").length, 0);
  $(env, '[data-role="oauth-google"]').click();
  await env.flush();
  assert.equal(error().textContent, L.auth_failed);
  $(env, '[data-role="oauth-google"]').click();
  await env.flush();
  assert.equal(error().textContent, L.auth_failed, "an answer without a location is not followed");
  const unsafe = ["javascript:alert(1)", "http://evil.example/x", "//evil.example/x",
    "https://evil.example/o/oauth2/v2/auth?state=secret-state", "https://accounts.feishu.cn/authorize?state=secret-state"];
  for (const location of unsafe) {
    replies.push({ location });
    $(env, '[data-role="oauth-google"]').click();
    await env.flush();
    assert.equal(error().textContent, L.auth_failed, "unsafe location is not followed: " + location);
  }
  // 另一家的授权页主机也不认（google 按钮回了飞书地址）；日志只有主机名，不带 state
  assert.equal(env.logsAt("error").length, 7);
  const logged = JSON.stringify(env.logsAt("error"));
  assert.ok(!logged.includes("secret-state"), "the rejected start response is not logged in full");
  assert.ok(logged.includes("evil.example"), "the rejected host is logged");
  assert.deepEqual(env.pageLoads, []);
});

test("already signed in: /login and /signup go home", async () => {
  for (const url of ["/login", "/signup"]) {
    const { env } = await boot(url, { signedIn: true });
    assert.equal(env.location.pathname, "/", url);
    assert.equal(env.history.length, 1);
    assert.equal($(env, "#xv1-home").hidden, false);
  }
});

test("signup: posts email, password, name, locale and timezone; 202 asks to check the email", async () => {
  const { env, L } = await boot("/signup", { routes: { "POST /v2/auth/signup": h.json({ status: "verification_sent" }, { status: 202 }) } });
  assert.ok(text(env).includes(L.signup_title));
  await fill(env, '[data-role="signup-form"]', { email: "new@example.com", password: "long-enough-1", display_name: "Lin" });
  const [call] = env.callsTo("POST /v2/auth/signup");
  const body = h.plain(call.body);
  assert.equal(body.email, "new@example.com");
  assert.equal(body.password, "long-enough-1");
  assert.equal(body.display_name, "Lin");
  assert.equal(body.locale, "zh-CN");
  assert.equal(body.setup_token, undefined, "no token on a plain signup");
  assert.equal(typeof body.timezone, "string");
  assert.ok(body.timezone.length > 0);
  assert.equal($(env, '[data-role="signup-form"]'), null, "the form is replaced by the check-your-email note");
  const note = $(env, '[data-role="signup-sent"]');
  assert.ok(note);
  assert.ok(h.allText(note).includes(L.signup_sent.replace("{email}", "new@example.com")));
  assert.ok(note.querySelector('a[href="/login"][data-xv1-link]'));
  assert.equal(env.location.pathname, "/signup");
});

test("signup errors: weak password is caught locally; bad email, closed sign-up and throttling are explained", async () => {
  const replies = [h.apiError(400, "invalid_request", "bad email"), h.apiError(403, "signup_closed", "closed"), h.apiError(429, "rate_limited", "slow down")];
  const { env, L } = await boot("/signup", { routes: { "POST /v2/auth/signup": () => replies.shift() } });
  const error = () => $(env, '[data-role="signup-form"] [data-role="error"]').textContent;
  await fill(env, '[data-role="signup-form"]', { email: "x@example.com", password: "short-pw1" });
  assert.equal(error(), L.password_weak);
  assert.equal(env.callsTo("POST /v2/auth/signup").length, 0, "a too-short password is not sent");
  await fill(env, '[data-role="signup-form"]', { email: "not-an-email", password: "long-enough-1", display_name: "" });
  assert.equal(h.plain(env.callsTo("POST /v2/auth/signup")[0].body).display_name, undefined);
  assert.equal(error(), L.signup_invalid);
  await fill(env, '[data-role="signup-form"]', { email: "x@example.com", password: "long-enough-1" });
  assert.equal(error(), L.signup_closed);
  await fill(env, '[data-role="signup-form"]', { email: "x@example.com", password: "long-enough-1" });
  assert.equal(error(), L.auth_throttled);
  assert.equal(env.logsAt("error").length, 0);
});

test("invite link /signup#token=: token leaves the address bar, goes in the body as setup_token; 201 lands home", async () => {
  const { env, L } = await boot("/signup#token=inv-secret-1", { routes: state => ({
    "POST /v2/auth/signup": () => { state.session = true; return h.json({ owner_id: ME.owner_id }, { status: 201 }); },
  }) });
  assert.equal(env.location.hash, "", "the fragment is dropped right away");
  assert.equal(env.location.pathname, "/signup");
  assert.ok(text(env).includes(L.signup_invite_hint));
  await fill(env, '[data-role="signup-form"]', { email: "new@example.com", password: "long-enough-1" });
  assert.equal(h.plain(env.callsTo("POST /v2/auth/signup")[0].body).setup_token, "inv-secret-1");
  assert.equal(env.location.pathname, "/");
  assert.equal($(env, "#xv1-home").hidden, false);
  assertTokenNowhereInUrls(env, "inv-secret-1");
});

test("invite link while signed in still shows the signup form; a used link is explained", async () => {
  const { env, L } = await boot("/signup#token=inv-2", { signedIn: true, routes: { "POST /v2/auth/signup": h.apiError(400, "invalid_request", "link") } });
  assert.equal(env.location.pathname, "/signup");
  await fill(env, '[data-role="signup-form"]', { email: "new@example.com", password: "long-enough-1" });
  assert.equal($(env, '[data-role="signup-form"] [data-role="error"]').textContent, L.signup_link_invalid);
});

test("setup link /setup#token=: signup form carrying the token; OAuth there passes it in the body, never in a url", async () => {
  const { env, L } = await boot("/setup#token=setup-secret-9", { routes: state => ({
    "POST /v2/auth/signup": () => { state.session = true; return h.json({ owner_id: ME.owner_id }, { status: 201 }); },
    "POST /v2/auth/oauth/:provider/start": oauthStart,
  }) });
  assert.equal(env.location.href, "http://xuanpu.test/setup");
  assert.ok(text(env).includes(L.setup_title));
  assert.ok(text(env).includes(L.setup_hint));
  $(env, '[data-role="oauth-google"]').click();
  await env.flush();
  assert.deepEqual(h.plain(env.callsTo("POST /v2/auth/oauth/:provider/start")[0].body), { intent: "login", return_to: "/", setup_token: "setup-secret-9" });
  assertTokenNowhereInUrls(env, "setup-secret-9");
  const second = await boot("/setup#token=setup-secret-9", { routes: state => ({
    "POST /v2/auth/signup": () => { state.session = true; return h.json({ owner_id: ME.owner_id }, { status: 201 }); },
  }) });
  await fill(second.env, '[data-role="signup-form"]', { email: ME.email, password: "long-enough-1", display_name: "Lin" });
  assert.equal(h.plain(second.env.callsTo("POST /v2/auth/signup")[0].body).setup_token, "setup-secret-9");
  assert.equal(second.env.location.pathname, "/");
  assert.equal(second.shell.me.owner_id, ME.owner_id);
  assertTokenNowhereInUrls(second.env, "setup-secret-9");
});

test("setup link without a token: says the link is incomplete and sends nothing", async () => {
  const { env, L } = await boot("/setup");
  assert.equal($(env, '[data-role="notice"]').textContent, L.link_incomplete);
  assert.equal($(env, '[data-role="signup-form"]'), null);
  assert.equal(env.calls.filter(c => c.method !== "GET").length, 0);
});

test("signup page links back to login in place", async () => {
  const { env, L } = await boot("/signup");
  const link = $(env, '#xv1-page a[href="/login"][data-xv1-link]');
  assert.ok(link);
  link.click();
  await env.flush();
  assert.equal(env.location.pathname, "/login");
  assert.ok(text(env).includes(L.login_title));
  $(env, '#xv1-page a[href="/signup"][data-xv1-link]').click();
  await env.flush();
  assert.equal(env.location.pathname, "/signup");
  assert.deepEqual(env.pageLoads, []);
});

test("verify link /verify-email#token=: posts the token, is signed in and lands home", async () => {
  const { env, shell } = await boot("/verify-email#token=ver-secret-1", { routes: state => ({
    "POST /v2/auth/verify-email": () => { state.session = true; return { owner_id: ME.owner_id }; },
  }) });
  await env.flush();
  assert.deepEqual(h.plain(env.callsTo("POST /v2/auth/verify-email")[0].body), { token: "ver-secret-1" });
  assert.equal(env.location.pathname, "/");
  assert.equal(shell.me.owner_id, ME.owner_id);
  assert.equal(env.history.length, 1);
  assertTokenNowhereInUrls(env, "ver-secret-1");
});

test("verify link invalid or missing: explained, login form offered", async () => {
  const { env, L } = await boot("/verify-email#token=used", { routes: { "POST /v2/auth/verify-email": h.apiError(400, "invalid_request", "link invalid") } });
  await env.flush();
  const notice = $(env, '[data-role="notice"]');
  assert.equal(notice.textContent, L.verify_invalid);
  assert.ok(notice.classList.contains("xv1-error"));
  assert.ok($(env, '[data-role="login-form"]'));
  assert.equal(env.logsAt("error").length, 0);
  const bare = await boot("/verify-email");
  assert.equal($(bare.env, '[data-role="notice"]').textContent, L.verify_invalid);
  assert.equal(bare.env.callsTo("POST /v2/auth/verify-email").length, 0);
});

test("forgot password: always says the same thing, whether or not the email is registered", async () => {
  const { env, L } = await boot("/login", { routes: { "POST /v2/auth/password/forgot": h.json({ status: "sent_if_registered" }, { status: 202 }) } });
  const login = $(env, '[data-role="login-form"]');
  login.querySelector('input[name="email"]').value = "typed@example.com";
  $(env, '[data-role="to-forgot"]').click();
  await env.flush();
  assert.ok(text(env).includes(L.forgot_title));
  assert.equal($(env, '[data-role="forgot-form"] input[name="email"]').value, "typed@example.com", "carries over the typed email");
  await fill(env, '[data-role="forgot-form"]', { email: "nobody@example.com" });
  assert.deepEqual(h.plain(env.callsTo("POST /v2/auth/password/forgot")[0].body), { email: "nobody@example.com" });
  assert.ok(text(env).includes(L.forgot_sent));
  assert.equal($(env, '[data-role="forgot-form"]'), null);
  $(env, '[data-role="to-login"]').click();
  await env.flush();
  assert.ok($(env, '[data-role="login-form"]'));
  assert.equal(env.location.pathname, "/login");
});

test("reset link /reset-password#token=: sets a new password, then /login says it is done", async () => {
  const { env, L } = await boot("/reset-password#token=rst-secret-1", { routes: { "POST /v2/auth/password/reset": { ok: true } } });
  assert.equal(env.location.hash, "");
  assert.ok(text(env).includes(L.reset_title));
  assert.equal($(env, '[data-role="login-form"]'), null);
  await fill(env, '[data-role="reset-form"]', { password: "brand-new-pass" });
  assert.deepEqual(h.plain(env.callsTo("POST /v2/auth/password/reset")[0].body), { token: "rst-secret-1", password: "brand-new-pass" });
  assert.equal(env.location.pathname, "/login");
  assert.equal(env.history.length, 1);
  assert.equal($(env, '[data-role="notice"]').textContent, L.reset_done);
  assert.ok($(env, '[data-role="login-form"]'));
  assertTokenNowhereInUrls(env, "rst-secret-1");
});

test("reset errors: weak password is caught locally, an invalid link offers a new one; no token gives the forgot form", async () => {
  const { env, L } = await boot("/reset-password#token=tok-r", { routes: { "POST /v2/auth/password/reset": h.apiError(400, "invalid_request", "link invalid") } });
  await fill(env, '[data-role="reset-form"]', { password: "short" });
  assert.equal($(env, '[data-role="reset-form"] [data-role="error"]').textContent, L.password_weak);
  assert.equal(env.callsTo("POST /v2/auth/password/reset").length, 0);
  await fill(env, '[data-role="reset-form"]', { password: "long-enough-2" });
  assert.equal($(env, '[data-role="reset-form"] [data-role="error"]').textContent, L.reset_invalid);
  $(env, '[data-role="to-forgot"]').click();
  await env.flush();
  assert.ok($(env, '[data-role="forgot-form"]'));
  const bare = await boot("/reset-password");
  assert.equal($(bare.env, '[data-role="notice"]').textContent, L.reset_invalid);
  assert.ok($(bare.env, '[data-role="forgot-form"]'));
});

test("no organization words in any auth view, in either language", async () => {
  for (const language of ["zh-CN", "en-US"]) {
    const views = [];
    const login = await boot("/login", { language });
    views.push(["login", h.allText(login.env.document, { visibleOnly: true })]);
    $(login.env, '[data-role="to-forgot"]').click();
    await login.env.flush();
    views.push(["forgot", h.allText(login.env.document, { visibleOnly: true })]);
    const signup = await boot("/signup", { language, routes: { "POST /v2/auth/signup": h.json({ status: "verification_sent" }, { status: 202 }) } });
    views.push(["signup", h.allText(signup.env.document, { visibleOnly: true })]);
    await fill(signup.env, '[data-role="signup-form"]', { email: "a@example.com", password: "long-enough-1" });
    views.push(["signup-sent", h.allText(signup.env.document, { visibleOnly: true })]);
    const reset = await boot("/reset-password#token=t", { language });
    views.push(["reset", h.allText(reset.env.document, { visibleOnly: true })]);
    const verify = await boot("/verify-email", { language });
    views.push(["verify", h.allText(verify.env.document, { visibleOnly: true })]);
    const setup = await boot("/setup#token=t", { language });
    views.push(["setup", h.allText(setup.env.document, { visibleOnly: true })]);
    const invite = await boot("/signup#token=t", { language });
    views.push(["invite", h.allText(invite.env.document, { visibleOnly: true })]);
    for (const [name, all] of views) {
      assert.ok(all.trim().length > 20, language + " " + name + " renders text");
      assert.doesNotMatch(all, FORBIDDEN, language + " " + name);
    }
    if (language === "en-US") assert.doesNotMatch(views[0][1], /[一-鿿]/, "english login view has no chinese");
  }
});

test("mid-session 401: me cleared, nav hidden, stream and home dropped; login returns to the original page", async () => {
  const events = [];
  let streams = 0;
  const { env, shell, state } = await boot("/", {
    signedIn: true,
    routes: { "GET /v2/overview": () => (state.session ? { ok: true } : h.apiError(401, "unauthenticated", "expired")) },
    before: e => {
      e.window.XV1.stream = { create: () => { const id = ++streams; events.push("stream+" + id); return { close() { events.push("stream-" + id); } }; } };
      e.window.XV1.home = { overview: { mount: (el, deps) => { events.push("mount"); el.append(e.document.createTextNode("private " + deps.me.owner_id)); return { unmount() { events.push("unmount"); } }; } } };
    },
  });
  assert.deepEqual(events, ["stream+1", "mount"]);
  await shell.navigate("/me/usage?month=2026-11");
  await env.flush();
  state.session = false; // 会话在服务端过期
  await assert.rejects(shell.api.get("/v2/overview"), err => err.status === 401);
  await env.flush();
  assert.equal(env.location.pathname, "/login");
  assert.equal(env.location.search, "?next=%2Fme%2Fusage%3Fmonth%3D2026-11");
  assert.equal(shell.me, null);
  assert.equal($(env, "#xv1-topbar .xv1-nav").hidden, true, "top bar entries are hidden once signed out");
  assert.deepEqual(events, ["stream+1", "mount", "stream-1", "unmount"]);
  assert.equal($(env, "#xv1-overview").childNodes.length, 0, "nothing of the previous session stays in the DOM");
  assert.doesNotMatch(h.allStrings(env.document), /private owner/);
  assert.ok($(env, '[data-role="login-form"]'), "the login form is shown, not bounced home by the stale me");
  await fill(env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
  assert.equal(env.location.pathname + env.location.search, "/me/usage?month=2026-11");
  assert.equal(shell.me.owner_id, ME.owner_id);
  assert.equal($(env, "#xv1-topbar .xv1-nav").hidden, false);
  assert.deepEqual(events, ["stream+1", "mount", "stream-1", "unmount", "stream+2"], "a new stream after signing in again");
  await shell.navigate("/");
  assert.deepEqual(events.slice(-1), ["mount"], "home modules are mounted afresh for the new session");
});

test("deep link while signed out: login lands on the original page; a hostile next goes home", async () => {
  const first = await boot("/more/todos");
  assert.equal(first.env.location.pathname + first.env.location.search, "/login?next=%2Fmore%2Ftodos");
  await fill(first.env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
  assert.equal(first.env.location.pathname, "/more/todos");
  assert.equal(first.env.history.length, 1, "no history entry for the login form");
  for (const next of ["//evil.example/x", "https://evil.example/", "/signup"]) {
    const { env } = await boot("/login?next=" + encodeURIComponent(next));
    await fill(env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
    assert.equal(env.location.href, "http://xuanpu.test/", next);
    assert.deepEqual(env.pageLoads, []);
  }
});

test("OAuth from /login?next=…: return_to is the original page; a hostile next becomes /", async () => {
  const cases = [["/me/usage?month=2026-11", "/me/usage?month=2026-11"], ["//evil.example/x", "/"], ["https://evil.example/", "/"], ["/signup", "/"]];
  for (const [next, expected] of cases) {
    const { env } = await boot("/login?next=" + encodeURIComponent(next), { routes: { "POST /v2/auth/oauth/:provider/start": oauthStart } });
    $(env, '[data-role="oauth-feishu"]').click();
    await env.flush();
    assert.equal(h.plain(env.callsTo("POST /v2/auth/oauth/:provider/start")[0].body).return_to, expected, next);
  }
});

test("already signed in at /login?next=…: goes straight to next", async () => {
  const { env } = await boot("/login?next=%2Fmore%2Ffiles", { signedIn: true });
  assert.equal(env.location.pathname, "/more/files");
  assert.equal(env.history.length, 1);
});

test("login accepted but /v2/me still 401 (session not kept): explained on the form, no silent loop", async () => {
  const { env, shell, L } = await boot("/login", { routes: { "POST /v2/auth/login": { owner_id: ME.owner_id } } });
  await fill(env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
  assert.equal(env.location.pathname, "/login");
  assert.equal(shell.me, null);
  const error = $(env, '[data-role="login-form"] [data-role="error"]');
  assert.equal(error.hidden, false);
  assert.equal(error.textContent, L.login_no_session);
  assert.equal($(env, '[data-role="login-form"] button[type="submit"]').disabled, false);
});

(async () => {
  for (const [name, fn] of cases) {
    try {
      await fn();
      await new Promise(r => setImmediate(r));
      for (const env of envs.splice(0)) env.assertNoUnmatched();
      assert.deepEqual(unhandled.splice(0).map(String), [], "no unhandled promise rejections");
    } catch (err) { console.error("FAIL: " + name); throw err; }
  }
  console.log("auth behavior passed");
})().catch(err => { console.error(err); process.exit(1); });
