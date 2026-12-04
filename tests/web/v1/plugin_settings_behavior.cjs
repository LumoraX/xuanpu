// 前端通用插件 Settings 表单行为测试：验证 integer/number/email/uri/pattern/secret 的实时与提交校验。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");

function buildEnv() {
  const env = h.createEnv();
  env.run(["v1/locales/zh.js", "v1/locales/en.js", "v1/i18n.js", "v1/plugin-settings.js"]);
  env.window.XV1.i18n.setLocale("zh");
  return { doc: env.document, XV1: env.window.XV1, t: env.window.XV1.i18n.t };
}

const SAMPLE_SCHEMA = {
  plugin_id: "affine-sync",
  title: "AFFiNE 同步设置",
  description: "配置连接与冷静期",
  fields: [
    {
      name: "affine_base_url",
      type: "string",
      label: "AFFiNE 地址",
      description: "实例根地址",
      group: "connection",
      env: "AFFINE_BASE_URL",
      required: true,
      secret: false,
      configured: false,
      default: null,
      value: null,
      format: "uri",
      pattern: "^https?://[^\\s/@]+(?::[0-9]{1,5})?(?:/[^\\s?#]*)?$",
      pattern_message: "地址不能包含凭据或空格",
      minimum: null,
      maximum: null,
      multiple_of: null,
      min_length: 8,
      max_length: 2048,
      enum: [],
      min_items: null,
      max_items: null,
      unique_items: false,
    },
    {
      name: "workspace_id",
      type: "string",
      label: "Workspace ID",
      description: "工作空间标识",
      group: "connection",
      env: "AFFINE_WORKSPACE_ID",
      required: true,
      secret: false,
      configured: false,
      default: null,
      value: null,
      format: null,
      pattern: "^[A-Za-z0-9_-]{1,128}$",
      pattern_message: "仅允许字母、数字、下划线和连字符",
      minimum: null,
      maximum: null,
      multiple_of: null,
      min_length: 1,
      max_length: 128,
      enum: [],
      min_items: null,
      max_items: null,
      unique_items: false,
    },
    {
      name: "affine_token",
      type: "string",
      label: "AFFiNE Token",
      description: "MCP Bearer Token",
      group: "connection",
      env: "AFFINE_TOKEN",
      required: true,
      secret: true,
      configured: true,
      default: null,
      value: null,
      format: null,
      pattern: null,
      pattern_message: null,
      minimum: null,
      maximum: null,
      multiple_of: null,
      min_length: 4,
      max_length: 4096,
      enum: [],
      min_items: null,
      max_items: null,
      unique_items: false,
    },
    {
      name: "min_quiet_seconds",
      type: "integer",
      label: "编辑冷静期（秒）",
      description: "文档停笔秒数",
      group: "sync",
      env: "AFFINE_MIN_QUIET_SECONDS",
      required: false,
      secret: false,
      configured: true,
      default: 300,
      value: 300,
      format: null,
      pattern: null,
      pattern_message: null,
      minimum: 0,
      maximum: 86400,
      multiple_of: null,
      min_length: null,
      max_length: null,
      enum: [],
      min_items: null,
      max_items: null,
      unique_items: false,
    },
    {
      name: "alert_email",
      type: "string",
      label: "通知邮箱",
      description: "告警收件箱",
      group: "advanced",
      env: "ALERT_EMAIL",
      required: true,
      secret: false,
      configured: false,
      default: null,
      value: null,
      format: "email",
      pattern: null,
      pattern_message: null,
      minimum: null,
      maximum: null,
      multiple_of: null,
      min_length: null,
      max_length: null,
      enum: [],
      min_items: null,
      max_items: null,
      unique_items: false,
    },
    {
      name: "rate_limit",
      type: "number",
      label: "速率上限",
      description: "每秒请求数",
      group: "advanced",
      env: "RATE_LIMIT",
      required: false,
      secret: false,
      configured: false,
      default: 2.5,
      value: 2.5,
      format: null,
      pattern: null,
      pattern_message: null,
      minimum: 0.5,
      maximum: 100,
      multiple_of: null,
      min_length: null,
      max_length: null,
      enum: [],
      min_items: null,
      max_items: null,
      unique_items: false,
    },
  ],
};

function findInput(form, name) {
  return form.querySelector('[name="' + name + '"]');
}

function findError(form, name) {
  return form.querySelector('[data-field="' + name + '"] [data-role="field-error"]');
}

// 1. 验证控件类型属性（integer -> number step=1, email -> email, uri -> url, secret -> password）
{
  const { doc, XV1, t } = buildEnv();
  const view = XV1.pluginSettings.render(doc, SAMPLE_SCHEMA, t, 0);
  assert.equal(findInput(view.node, "min_quiet_seconds").type, "number");
  assert.equal(findInput(view.node, "min_quiet_seconds").getAttribute("step"), "1");
  assert.equal(findInput(view.node, "min_quiet_seconds").getAttribute("inputmode"), "numeric");
  assert.equal(findInput(view.node, "alert_email").type, "email");
  assert.equal(findInput(view.node, "affine_base_url").type, "url");
  assert.equal(findInput(view.node, "affine_token").type, "password");
  assert.equal(findInput(view.node, "affine_token").value, "");
}

// 2. 验证非法输入拦截：整数框填文字/小数、数字框填文字、邮箱填普通文本、正则失败显示友好提示
{
  const { doc, XV1, t } = buildEnv();
  const view = XV1.pluginSettings.render(doc, SAMPLE_SCHEMA, t, 0);

  findInput(view.node, "affine_base_url").value = "plain-text";
  findInput(view.node, "workspace_id").value = "bad space!";
  findInput(view.node, "min_quiet_seconds").value = "abc";
  findInput(view.node, "alert_email").value = "hello-not-email";
  findInput(view.node, "rate_limit").value = "not-a-float";

  const bad = view.read();
  assert.equal(bad.ok, false);
  const byName = Object.fromEntries(bad.errors.map(e => [e.name, e.message]));
  assert.ok(byName.affine_base_url);
  assert.equal(byName.workspace_id, "仅允许字母、数字、下划线和连字符");
  assert.ok(byName.min_quiet_seconds.includes("整数"));
  assert.ok(byName.alert_email.includes("邮箱"));
  assert.ok(byName.rate_limit);

  // 整数框输入小数（12.5）同样被拒绝
  findInput(view.node, "min_quiet_seconds").value = "12.5";
  const badFloat = view.read();
  assert.equal(badFloat.ok, false);
  assert.ok(findError(view.node, "min_quiet_seconds").textContent.includes("整数"));

  // 整数框超出上限（90000 > 86400）被拒绝
  findInput(view.node, "min_quiet_seconds").value = "90000";
  const badRange = view.read();
  assert.equal(badRange.ok, false);
  assert.ok(findError(view.node, "min_quiet_seconds").textContent.includes("86400"));
}

// 3. 验证合法输入放行、已配置密钥可留空保持不变、clearSecrets 立即清框、applyServerErrors 精确回填
{
  const { doc, XV1, t } = buildEnv();
  const view = XV1.pluginSettings.render(doc, SAMPLE_SCHEMA, t, 0);

  findInput(view.node, "affine_base_url").value = "https://app.affine.pro";
  findInput(view.node, "workspace_id").value = "ws_team_1";
  findInput(view.node, "min_quiet_seconds").value = "180";
  findInput(view.node, "alert_email").value = "ops@example.com";
  findInput(view.node, "rate_limit").value = "5.5";
  // affine_token 已 configured=true，留空允许通过且不出现在 values 中
  const ok = view.read();
  assert.equal(ok.ok, true);
  assert.deepEqual(JSON.parse(JSON.stringify(ok.values)), {
    affine_base_url: "https://app.affine.pro",
    workspace_id: "ws_team_1",
    min_quiet_seconds: 180,
    alert_email: "ops@example.com",
    rate_limit: 5.5,
  });

  findInput(view.node, "affine_token").value = "aff_mcp_v1.new-token";
  view.clearSecrets();
  assert.equal(findInput(view.node, "affine_token").value, "");

  view.applyServerErrors({ workspace_id: "服务端拒绝此标识" });
  assert.equal(findError(view.node, "workspace_id").textContent, "服务端拒绝此标识");
}

process.stdout.write("plugin_settings_behavior: ok\n");
