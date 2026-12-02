// 注册与登录的真脚本行为：邮箱登录、Google 与飞书链接、注册后去邮箱、验证邮箱、找回与重设密码、已登录跳首页、页面不出现组织后台式称呼；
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
 * extra 是额外的路由（会覆盖默认的）。
 */
async function boot(url, opts = {}) {
  const state = { session: Boolean(opts.signedIn) };
  const routes = {
    "GET /v2/me": () => (state.session ? ME : h.apiError(401, "unauthenticated", "not signed in")),
    "POST /v2/auth/login": req => {
      if (req.body.email === ME.email && req.body.password === "right-password") { state.session = true; return { owner_id: ME.owner_id }; }
      return h.apiError(401, "invalid_credentials", "email or password is wrong");
    },
    ...(opts.routes || {}),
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
  assert.equal(call.headers["x-requested-by"], "xuanpu-web");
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

test("Google and Feishu are plain links to the OAuth start, followed by a full page load", async () => {
  for (const url of ["/login", "/signup"]) {
    for (const provider of ["google", "feishu"]) {
      const { env, L } = await boot(url);
      const link = $(env, '[data-role="oauth-' + provider + '"]');
      assert.ok(link, url + " " + provider);
      assert.equal(link.localName, "a");
      assert.equal(link.getAttribute("href"), "/v2/auth/oauth/" + provider + "/start?intent=login&return_to=%2F");
      assert.equal(link.hasAttribute("data-xv1-link"), false, "the shell must not intercept it");
      assert.equal(link.textContent, L["oauth_" + provider]);
      link.click();
      await env.flush();
      assert.deepEqual(h.plain(env.pageLoads), [{ kind: "assign", url: "http://xuanpu.test/v2/auth/oauth/" + provider + "/start?intent=login&return_to=%2F" }]);
      assert.equal(env.callsTo("POST /v2/auth/login").length, 0);
    }
  }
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
  assert.equal(typeof body.timezone, "string");
  assert.ok(body.timezone.length > 0);
  assert.equal($(env, '[data-role="signup-form"]'), null, "the form is replaced by the check-your-email note");
  const note = $(env, '[data-role="signup-sent"]');
  assert.ok(note);
  assert.ok(h.allText(note).includes(L.signup_sent.replace("{email}", "new@example.com")));
  assert.ok(note.querySelector('a[href="/login"][data-xv1-link]'));
  assert.equal(env.location.pathname, "/signup");
});

test("signup errors: taken email, weak password; empty name is not sent", async () => {
  const replies = [h.apiError(409, "email_taken", "taken"), h.apiError(422, "weak_password", "short")];
  const { env, L } = await boot("/signup", { routes: { "POST /v2/auth/signup": () => replies.shift() } });
  await fill(env, '[data-role="signup-form"]', { email: ME.email, password: "long-enough-1", display_name: "" });
  assert.equal(h.plain(env.callsTo("POST /v2/auth/signup")[0].body).display_name, undefined);
  const error = () => $(env, '[data-role="signup-form"] [data-role="error"]').textContent;
  assert.equal(error(), L.signup_email_taken);
  await fill(env, '[data-role="signup-form"]', { email: "x@example.com", password: "short" });
  assert.equal(error(), L.password_weak);
  assert.equal(env.logsAt("error").length, 0);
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

test("verify link: /login?verify=<token> posts the token and then offers the login form", async () => {
  const { env, L } = await boot("/login?verify=tok-1", { routes: { "POST /v2/auth/verify-email": { status: "verified" } } });
  assert.deepEqual(h.plain(env.callsTo("POST /v2/auth/verify-email")[0].body), { token: "tok-1" });
  assert.equal($(env, '[data-role="notice"]').textContent, L.verify_done);
  assert.ok($(env, '[data-role="login-form"]'));
  await fill(env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
  assert.equal(env.location.pathname, "/");
});

test("verify link expired: explained, login form still there", async () => {
  const { env, L } = await boot("/login?verify=expired", { routes: { "POST /v2/auth/verify-email": h.apiError(410, "token_expired", "expired") } });
  const notice = $(env, '[data-role="notice"]');
  assert.equal(notice.textContent, L.verify_expired);
  assert.ok(notice.classList.contains("xv1-error"));
  assert.ok($(env, '[data-role="login-form"]'));
  assert.equal(env.logsAt("error").length, 0);
});

test("forgot password: always says the same thing, whether or not the email is registered", async () => {
  const { env, L } = await boot("/login", { routes: { "POST /v2/auth/password/forgot": h.json({ status: "email_sent_if_registered" }, { status: 202 }) } });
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

test("reset link: /login?reset=<token> sets a new password and offers the login form", async () => {
  const { env, L } = await boot("/login?reset=tok-r", { routes: { "POST /v2/auth/password/reset": { status: "password_reset" } } });
  assert.ok(text(env).includes(L.reset_title));
  assert.equal($(env, '[data-role="login-form"]'), null);
  await fill(env, '[data-role="reset-form"]', { password: "brand-new-pass" });
  assert.deepEqual(h.plain(env.callsTo("POST /v2/auth/password/reset")[0].body), { token: "tok-r", password: "brand-new-pass" });
  assert.equal($(env, '[data-role="notice"]').textContent, L.reset_done);
  assert.ok($(env, '[data-role="login-form"]'));
});

test("reset errors: weak password, expired link offers a new one", async () => {
  const replies = [h.apiError(422, "weak_password", "short"), h.apiError(410, "token_expired", "expired")];
  const { env, L } = await boot("/login?reset=tok-r", { routes: { "POST /v2/auth/password/reset": () => replies.shift() } });
  await fill(env, '[data-role="reset-form"]', { password: "short" });
  assert.equal($(env, '[data-role="reset-form"] [data-role="error"]').textContent, L.password_weak);
  await fill(env, '[data-role="reset-form"]', { password: "long-enough-2" });
  assert.equal($(env, '[data-role="reset-form"] [data-role="error"]').textContent, L.reset_expired);
  $(env, '[data-role="to-forgot"]').click();
  await env.flush();
  assert.ok($(env, '[data-role="forgot-form"]'));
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
    const reset = await boot("/login?reset=t", { language });
    views.push(["reset", h.allText(reset.env.document, { visibleOnly: true })]);
    const verify = await boot("/login?verify=t", { language, routes: { "POST /v2/auth/verify-email": { status: "verified" } } });
    views.push(["verify", h.allText(verify.env.document, { visibleOnly: true })]);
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
  assert.equal($(env, '[data-role="oauth-google"]').getAttribute("href"), "/v2/auth/oauth/google/start?intent=login&return_to=%2Fme%2Fusage%3Fmonth%3D2026-11");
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
    assert.equal($(env, '[data-role="oauth-feishu"]').getAttribute("href"), "/v2/auth/oauth/feishu/start?intent=login&return_to=%2F", next);
    await fill(env, '[data-role="login-form"]', { email: ME.email, password: "right-password" });
    assert.equal(env.location.href, "http://xuanpu.test/", next);
    assert.deepEqual(env.pageLoads, []);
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
