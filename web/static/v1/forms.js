// 声明式表单（按需加载）：按 spec/forms/v1.schema.json 的一份表单画控件、校验必填、收集入参（JSON 或 multipart）。
// 不认识任何具体命令；密钥只在输入框里，读出后由调用方立即 clearSecrets()，本模块不留任何入参。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  // 规范第 6 节的十一种控件
  const KINDS = ["text", "textarea", "number", "bool", "date", "datetime", "select", "multiselect", "file", "secret", "ref"];
  // 用 <input type=...> 画的控件
  const INPUT_TYPES = { text: "text", number: "number", date: "date", datetime: "datetime-local", file: "file", secret: "password", ref: "text" };

  /** 建一个元素，可带类名与文字。 */
  function el(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 下拉框加一个选项。 */
  function option(doc, select, value, text) {
    const node = el(doc, "option", null, text);
    node.setAttribute("value", value);
    select.appendChild(node);
    return node;
  }

  /**
   * 一个字段的控件。bool：必填画勾选框（不勾即「否」）；选填画三态下拉（不改 / 是 / 否），
   * 免得没碰过的勾选框把「否」写进去。select 先放一个空选项，必填时要主人自己选。
   */
  function control(doc, field, t) {
    let node;
    if (field.kind === "textarea") node = el(doc, "textarea", "xv1-textarea");
    else if (field.kind === "bool" && field.required) {
      node = el(doc, "input", "xv1-check");
      node.type = "checkbox";
    } else if (field.kind === "bool") {
      node = el(doc, "select", "xv1-select");
      option(doc, node, "", t("more_bool_unset"));
      option(doc, node, "true", t("more_bool_yes"));
      option(doc, node, "false", t("more_bool_no"));
    } else if (field.kind === "select" || field.kind === "multiselect") {
      node = el(doc, "select", "xv1-select");
      if (field.kind === "multiselect") node.multiple = true;
      else option(doc, node, "", t("more_choose"));
      for (const value of field.options || []) option(doc, node, value, value);
    } else {
      node = el(doc, "input", "xv1-input");
      node.type = INPUT_TYPES[field.kind] || "text";
      if (field.kind === "secret") node.setAttribute("autocomplete", "new-password");
      if (field.kind === "number") node.setAttribute("step", "any");
      if (field.kind === "ref") node.setAttribute("data-ref", field.ref || "");
    }
    node.setAttribute("name", field.name);
    node.setAttribute("data-kind", field.kind);
    if (field.required) node.setAttribute("aria-required", "true");
    return node;
  }

  /** 一个字段：标签、控件、字段级错误说明。 */
  function fieldRow(doc, field, t, index) {
    const row = el(doc, "div", "xv1-field");
    row.setAttribute("data-field", field.name);
    const id = "xv1-f-" + index + "-" + field.name;
    const label = el(doc, "label", "xv1-field-label" + (field.required ? " xv1-field-label--required" : ""), field.label);
    label.setAttribute("for", id);
    const input = control(doc, field, t);
    input.setAttribute("id", id);
    const error = el(doc, "p", "xv1-error xv1-field-error");
    error.setAttribute("data-role", "field-error");
    if (field.kind === "bool" && field.required) {
      row.classList.add("xv1-field--check");
      row.append(input, label, error);
    } else {
      row.append(label, input, error);
    }
    return { row, input, error, field };
  }

  /** 读一个字段：{empty, value, error}。value 已转成要交给服务端的类型（JSON 用）。 */
  function readField(entry, t) {
    const { field, input } = entry;
    const label = field.label;
    if (field.kind === "file") {
      const file = input.files && input.files.length ? input.files[0] : null;
      return { empty: !file, value: file };
    }
    if (field.kind === "multiselect") {
      const chosen = Array.from(input.selectedOptions, o => o.value);
      return { empty: chosen.length === 0, value: chosen };
    }
    if (field.kind === "bool" && field.required) return { empty: false, value: Boolean(input.checked) };
    const raw = String(input.value || "");
    // 密钥与多行文字原样交出；其余只用来判空，值照填的交出
    if (raw.trim() === "") return { empty: true, value: null };
    if (field.kind === "bool") return { empty: false, value: raw === "true" };
    if (field.kind === "number") {
      const number = Number(raw);
      if (!Number.isFinite(number)) return { empty: false, error: t("more_invalid_number", { label }) };
      return { empty: false, value: number };
    }
    if (field.kind === "datetime") {
      // datetime-local 没有时区：按浏览器当地时间解释，转成带时区的 ISO（服务端要求有时区）
      const at = new Date(raw);
      if (Number.isNaN(at.getTime())) return { empty: false, error: t("more_invalid_datetime", { label }) };
      return { empty: false, value: at.toISOString() };
    }
    return { empty: false, value: raw };
  }

  /** 把读出的值放进 multipart：多选逐项重复，布尔与数字写成文字，文件原样。 */
  function appendPart(data, name, value) {
    if (Array.isArray(value)) value.forEach(v => data.append(name, v));
    else data.append(name, typeof value === "object" ? value : String(value));
  }

  /**
   * 画一份表单。返回 {node, read(), clearSecrets(), reset()}：
   *   read() 校验并收集入参，给 {ok, errors, body, multipart}；含 file 字段时 body 是 FormData，否则是普通对象；
   *          选填留空的字段不交（让服务端用默认值）。
   *   clearSecrets() 清空全部密钥输入框；reset() 清空全部控件。
   */
  function render(doc, form, t, index) {
    const node = el(doc, "form", "xv1-form");
    node.setAttribute("novalidate", "");
    const entries = (form.fields || []).map(field => fieldRow(doc, field, t, index || 0));
    entries.forEach(e => node.appendChild(e.row));
    const multipart = entries.some(e => e.field.kind === "file");

    function read() {
      const errors = [];
      const values = [];
      for (const entry of entries) {
        const got = readField(entry, t);
        let message = got.error || "";
        if (!message && got.empty && entry.field.required) message = t("more_required", { label: entry.field.label });
        entry.error.textContent = message;
        if (message) errors.push({ name: entry.field.name, message });
        else if (!got.empty) values.push([entry.field.name, got.value]);
      }
      if (errors.length) return { ok: false, errors, body: null, multipart };
      let body;
      if (multipart) {
        body = new FormData();
        values.forEach(([name, value]) => appendPart(body, name, value));
      } else {
        body = {};
        values.forEach(([name, value]) => { body[name] = value; });
      }
      return { ok: true, errors, body, multipart };
    }

    function clearSecrets() {
      entries.filter(e => e.field.kind === "secret").forEach(e => { e.input.value = ""; });
    }

    function reset() {
      for (const { field, input, error } of entries) {
        error.textContent = "";
        if (field.kind === "file") { input.value = ""; input.files = null; } else if (field.kind === "bool" && field.required) input.checked = false;
        else if (field.kind === "multiselect") Array.from(input.options).forEach(o => { o.selected = false; });
        else input.value = "";
      }
    }

    return { node, read, clearSecrets, reset };
  }

  /** 这份表单里 secret 字段的名字（列表里同名键不显示值）。 */
  function secretNames(form) {
    return (form.fields || []).filter(f => f.kind === "secret").map(f => f.name);
  }

  XV1.forms = { KINDS, render, secretNames };
})(globalThis);
