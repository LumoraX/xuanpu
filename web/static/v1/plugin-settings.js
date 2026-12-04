// 独立插件声明式 Settings 表单渲染与前端强校验（遵循 spec/forms/plugin_settings.v1.schema.json）。
// 支持 integer/number/string/boolean/array 严格类型、email/uri/hostname/ipv4/uuid/date/date-time 格式、
// 数值上下界、长度与安全 pattern 正则校验；敏感字段只写不回显，读取后由调用方立即 clearSecrets()。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};

  const INT_RE = /^-?\d+$/;
  const NUM_RE = /^-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/;
  const EMAIL_RE = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;
  const HOSTNAME_RE = /^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
  const IPV4_RE = /^(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;
  const UUID_RE = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
  const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
  const CONTROL_RE = /[\x00-\x1f\x7f]/;

  /** 建元素，可带类名与纯文本（只用 textContent 设文本）。 */
  function el(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 下拉选项。 */
  function option(doc, select, value, text, selected) {
    const node = el(doc, "option", null, text);
    node.setAttribute("value", value);
    if (selected) node.selected = true;
    select.appendChild(node);
    return node;
  }

  /** 校验 http/https URL。 */
  function isValidUri(raw) {
    if (!raw || CONTROL_RE.test(raw) || /\s/.test(raw)) return false;
    try {
      const parsed = new URL(raw);
      return (parsed.protocol === "http:" || parsed.protocol === "https:") && Boolean(parsed.hostname);
    } catch {
      return false;
    }
  }

  /** 校验合法日历日期 YYYY-MM-DD。 */
  function isValidDate(raw) {
    if (!DATE_RE.test(raw)) return false;
    const parts = raw.split("-").map(Number);
    const d = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    return d.getUTCFullYear() === parts[0] && d.getUTCMonth() === parts[1] - 1 && d.getUTCDate() === parts[2];
  }

  /** 校验语义 format，不通过返回本地化错误文案。 */
  function checkFormat(field, raw, t) {
    const fmt = field.format;
    const label = field.label;
    if (!fmt) return "";
    if (fmt === "email") return (!CONTROL_RE.test(raw) && EMAIL_RE.test(raw)) ? "" : t("plugin_settings_invalid_email", { label });
    if (fmt === "uri") return isValidUri(raw) ? "" : t("plugin_settings_invalid_uri", { label });
    if (fmt === "hostname") return HOSTNAME_RE.test(raw) ? "" : t("plugin_settings_invalid_hostname", { label });
    if (fmt === "ipv4") return IPV4_RE.test(raw) ? "" : t("plugin_settings_invalid_ipv4", { label });
    if (fmt === "uuid") return UUID_RE.test(raw) ? "" : t("plugin_settings_invalid_uuid", { label });
    if (fmt === "date") return isValidDate(raw) ? "" : t("plugin_settings_invalid_date", { label });
    if (fmt === "date-time") {
      const d = new Date(raw);
      return Number.isNaN(d.getTime()) ? t("plugin_settings_invalid_datetime", { label }) : "";
    }
    return "";
  }

  /** 校验数字边界（minimum / maximum / multiple_of）。 */
  function checkNumericBounds(field, num, t) {
    const label = field.label;
    if (typeof field.minimum === "number" && num < field.minimum) return t("plugin_settings_min_value", { label, min: String(field.minimum) });
    if (typeof field.maximum === "number" && num > field.maximum) return t("plugin_settings_max_value", { label, max: String(field.maximum) });
    if (typeof field.multiple_of === "number" && field.multiple_of > 0) {
      const ratio = num / field.multiple_of;
      if (Math.abs(ratio - Math.round(ratio)) > 1e-9) return t("plugin_settings_multiple_of", { label, step: String(field.multiple_of) });
    }
    return "";
  }

  /** 校验字符串长度、枚举、语义格式与正则规则。 */
  function checkStringRules(field, raw, t) {
    const label = field.label;
    if (field.secret && CONTROL_RE.test(raw)) return t("plugin_settings_invalid_control", { label });
    if (typeof field.min_length === "number" && raw.length < field.min_length) {
      return t("plugin_settings_min_length", { label, min: String(field.min_length) });
    }
    if (typeof field.max_length === "number" && raw.length > field.max_length) {
      return t("plugin_settings_max_length", { label, max: String(field.max_length) });
    }
    if (Array.isArray(field.enum) && field.enum.length > 0 && !field.enum.includes(raw)) {
      return t("plugin_settings_invalid_enum", { label });
    }
    const fmtErr = checkFormat(field, raw, t);
    if (fmtErr) return fmtErr;
    if (field.pattern) {
      let matched = true;
      try {
        matched = new RegExp(field.pattern).test(raw);
      } catch {
        matched = false;
      }
      if (!matched) return field.pattern_message || t("plugin_settings_invalid_pattern", { label });
    }
    return "";
  }

  /** 根据字段类型与格式构造原生 HTML 控件及约束属性。 */
  function buildControl(doc, field, t) {
    let node;
    if (field.type === "boolean" && field.required) {
      node = el(doc, "input", "xv1-check");
      node.type = "checkbox";
      node.checked = Boolean(field.value !== null && field.value !== undefined ? field.value : field.default);
    } else if (field.type === "boolean") {
      node = el(doc, "select", "xv1-select");
      const cur = field.value === true ? "true" : field.value === false ? "false" : "";
      option(doc, node, "", t("more_bool_unset"), cur === "");
      option(doc, node, "true", t("more_bool_yes"), cur === "true");
      option(doc, node, "false", t("more_bool_no"), cur === "false");
    } else if (field.type === "array" || (field.type === "string" && Array.isArray(field.enum) && field.enum.length > 0)) {
      node = el(doc, "select", "xv1-select");
      const multi = field.type === "array";
      if (multi) node.multiple = true;
      else option(doc, node, "", t("more_choose"), !field.value);
      const selectedSet = new Set(multi ? (Array.isArray(field.value) ? field.value : []) : (field.value ? [String(field.value)] : []));
      for (const val of field.enum || []) option(doc, node, val, val, selectedSet.has(val));
    } else {
      node = el(doc, "input", "xv1-input");
      if (field.secret) {
        node.type = "password";
        node.setAttribute("autocomplete", "new-password");
        if (field.configured) node.setAttribute("placeholder", t("plugin_settings_secret_kept"));
      } else if (field.type === "integer") {
        node.type = "number";
        node.setAttribute("step", "1");
        node.setAttribute("inputmode", "numeric");
      } else if (field.type === "number") {
        node.type = "number";
        node.setAttribute("step", "any");
        node.setAttribute("inputmode", "decimal");
      } else if (field.format === "email") {
        node.type = "email";
        node.setAttribute("inputmode", "email");
      } else if (field.format === "uri") {
        node.type = "url";
        node.setAttribute("inputmode", "url");
      } else if (field.format === "date") {
        node.type = "date";
      } else if (field.format === "date-time") {
        node.type = "datetime-local";
      } else {
        node.type = "text";
      }
      if (typeof field.minimum === "number") node.setAttribute("min", String(field.minimum));
      if (typeof field.maximum === "number") node.setAttribute("max", String(field.maximum));
      if (typeof field.min_length === "number") node.setAttribute("minlength", String(field.min_length));
      if (typeof field.max_length === "number") node.setAttribute("maxlength", String(field.max_length));
      if (field.pattern) node.setAttribute("pattern", field.pattern);
      if (!field.secret && field.value !== null && field.value !== undefined) node.value = String(field.value);
    }
    node.setAttribute("name", field.name);
    node.setAttribute("data-type", field.type);
    if (field.format) node.setAttribute("data-format", field.format);
    if (field.required && !(field.secret && field.configured)) node.setAttribute("aria-required", "true");
    return node;
  }

  /** 读取并校验单个字段：返回 {empty, value, error}。 */
  function readField(entry, t) {
    const { field, input } = entry;
    const label = field.label;
    if (field.type === "boolean" && field.required) return { empty: false, value: Boolean(input.checked), error: "" };
    if (field.type === "array") {
      const chosen = Array.from(input.selectedOptions || [], o => o.value);
      if (chosen.length === 0) return { empty: true, value: null, error: "" };
      if (typeof field.min_items === "number" && chosen.length < field.min_items) {
        return { empty: false, value: null, error: t("plugin_settings_min_items", { label, min: String(field.min_items) }) };
      }
      if (typeof field.max_items === "number" && chosen.length > field.max_items) {
        return { empty: false, value: null, error: t("plugin_settings_max_items", { label, max: String(field.max_items) }) };
      }
      return { empty: false, value: chosen, error: "" };
    }
    const raw = String(input.value === undefined || input.value === null ? "" : input.value);
    if (raw.trim() === "") return { empty: true, value: null, error: "" };
    if (field.type === "boolean") return { empty: false, value: raw === "true", error: "" };
    if (field.type === "integer") {
      const trimmed = raw.trim();
      if (!INT_RE.test(trimmed)) return { empty: false, value: null, error: t("plugin_settings_invalid_integer", { label }) };
      const num = Number(trimmed);
      if (!Number.isSafeInteger(num)) return { empty: false, value: null, error: t("plugin_settings_invalid_integer", { label }) };
      const boundErr = checkNumericBounds(field, num, t);
      return boundErr ? { empty: false, value: null, error: boundErr } : { empty: false, value: num, error: "" };
    }
    if (field.type === "number") {
      const trimmed = raw.trim();
      if (!NUM_RE.test(trimmed)) return { empty: false, value: null, error: t("more_invalid_number", { label }) };
      const num = Number(trimmed);
      if (!Number.isFinite(num)) return { empty: false, value: null, error: t("more_invalid_number", { label }) };
      const boundErr = checkNumericBounds(field, num, t);
      return boundErr ? { empty: false, value: null, error: boundErr } : { empty: false, value: num, error: "" };
    }
    const strErr = checkStringRules(field, raw, t);
    if (strErr) return { empty: false, value: null, error: strErr };
    if (field.format === "date-time") {
      const at = new Date(raw);
      return { empty: false, value: at.toISOString(), error: "" };
    }
    return { empty: false, value: raw, error: "" };
  }

  /** 校验单行并立刻回填字段错误提示。 */
  function validateEntry(entry, t) {
    const got = readField(entry, t);
    let message = got.error || "";
    const needRequired = entry.field.required && !(entry.field.secret && entry.field.configured);
    if (!message && got.empty && needRequired) message = t("more_required", { label: entry.field.label });
    entry.error.textContent = message;
    if (message) entry.input.setAttribute("aria-invalid", "true");
    else entry.input.removeAttribute("aria-invalid");
    return { got, message };
  }

  /**
   * 渲染一份插件 Settings 表单，返回 {node, read(), clearSecrets(), applyServerErrors(map)}。
   * 实时绑定 input/change/blur 事件进行字段类型、格式与正则拦截。
   */
  function render(doc, schema, t, index) {
    const form = el(doc, "form", "xv1-form xv1-plugin-settings-form");
    form.setAttribute("novalidate", "");
    form.setAttribute("data-plugin-id", String(schema.plugin_id || ""));
    const entries = [];
    const byName = new Map();
    const fields = schema.fields || [];
    for (let i = 0; i < fields.length; i++) {
      const field = fields[i];
      const row = el(doc, "div", "xv1-field");
      row.setAttribute("data-field", field.name);
      const id = "xv1-ps-" + (index || 0) + "-" + field.name;
      const label = el(doc, "label", "xv1-field-label" + (field.required ? " xv1-field-label--required" : ""), field.label);
      label.setAttribute("for", id);
      const input = buildControl(doc, field, t);
      input.setAttribute("id", id);
      const error = el(doc, "p", "xv1-error xv1-field-error");
      error.setAttribute("data-role", "field-error");
      const hint = field.description ? el(doc, "p", "xv1-muted xv1-me-hint", field.description) : null;
      const badge = field.secret && field.configured ? el(doc, "span", "xv1-muted xv1-ps-configured", t("plugin_settings_configured_badge")) : null;
      if (field.type === "boolean" && field.required) {
        row.classList.add("xv1-field--check");
        row.append(input, label);
      } else {
        row.append(label);
        if (badge) row.append(badge);
        row.append(input);
      }
      if (hint) row.append(hint);
      row.append(error);
      const entry = { row, input, error, field };
      const onValidate = () => validateEntry(entry, t);
      input.addEventListener("input", onValidate);
      input.addEventListener("change", onValidate);
      input.addEventListener("blur", onValidate);
      entries.push(entry);
      byName.set(field.name, entry);
      form.appendChild(row);
    }

    function read() {
      const errors = [];
      const values = {};
      for (const entry of entries) {
        const { got, message } = validateEntry(entry, t);
        if (message) errors.push({ name: entry.field.name, message });
        else if (!got.empty) values[entry.field.name] = got.value;
      }
      if (errors.length) return { ok: false, errors, values: null };
      return { ok: true, errors: [], values };
    }

    function clearSecrets() {
      entries.filter(e => e.field.secret).forEach(e => { e.input.value = ""; });
    }

    function applyServerErrors(fieldErrors) {
      if (!fieldErrors || typeof fieldErrors !== "object") return;
      for (const [name, msg] of Object.entries(fieldErrors)) {
        const entry = byName.get(name);
        if (!entry) continue;
        entry.error.textContent = String(msg);
        entry.input.setAttribute("aria-invalid", "true");
      }
    }

    return { node: form, read, clearSecrets, applyServerErrors };
  }

  XV1.pluginSettings = { render, checkFormat, checkStringRules };
})(globalThis);
