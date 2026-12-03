// 测试用假 DOM：节点树、选择器、事件冒泡、默认动作与一个极简 HTML 解析器；只实现第一版主壳用到的子集，用到别的先在这里补。
"use strict";

// 属性与 DOM 属性互相映射的字符串属性：[DOM 属性名, HTML 属性名]
const REFLECT = [
  ["id", "id"], ["type", "type"], ["name", "name"], ["href", "href"], ["src", "src"], ["placeholder", "placeholder"],
  ["title", "title"], ["alt", "alt"], ["role", "role"], ["rel", "rel"], ["lang", "lang"], ["min", "min"], ["max", "max"],
  ["step", "step"], ["accept", "accept"], ["action", "action"], ["method", "method"], ["target", "target"],
  ["autocomplete", "autocomplete"], ["htmlFor", "for"], ["download", "download"], ["tabIndex", "tabindex"],
  ["maxLength", "maxlength"], ["pattern", "pattern"], ["enctype", "enctype"], ["inputMode", "inputmode"],
];
// 布尔属性：有这个 HTML 属性即为真
const BOOLEAN = [["hidden", "hidden"], ["disabled", "disabled"], ["required", "required"], ["multiple", "multiple"],
  ["readOnly", "readonly"], ["open", "open"], ["selected", "selected"], ["autofocus", "autofocus"]];
const VOID = new Set(["meta", "link", "br", "img", "input", "hr", "source", "area", "base", "col", "wbr"]);
const RAW = new Set(["script", "style", "title", "textarea"]);

/** 事件：支持冒泡、取消、停止传播；init 里的其他字段（key、detail、dataTransfer……）原样挂上。
 *  与真浏览器一致：bubbles、cancelable 缺省都是 false（new Event("x") 上的 preventDefault 不生效）；
 *  click、submit 这类真浏览器里可取消的事件由 click()/requestSubmit() 显式带上 cancelable: true。 */
class FakeEvent {
  constructor(type, init = {}) {
    const { bubbles, cancelable, ...rest } = init;
    Object.assign(this, rest);
    this.type = type;
    this.bubbles = Boolean(bubbles);
    this.cancelable = Boolean(cancelable);
    this.defaultPrevented = false;
    this.target = null;
    this.currentTarget = null;
    this._stopped = false;
    this._immediate = false;
  }
  preventDefault() { if (this.cancelable) this.defaultPrevented = true; }
  stopPropagation() { this._stopped = true; }
  stopImmediatePropagation() { this._stopped = true; this._immediate = true; }
}

/** 事件目标：每种事件多个监听，支持 once。 */
class FakeEventTarget {
  constructor() { Object.defineProperty(this, "_listeners", { value: new Map(), enumerable: false }); }
  addEventListener(type, fn, opts) {
    if (typeof fn !== "function") return;
    const list = this._listeners.get(type) || [];
    if (list.some(l => l.fn === fn)) return;
    list.push({ fn, once: Boolean(opts && typeof opts === "object" && opts.once) });
    this._listeners.set(type, list);
  }
  removeEventListener(type, fn) {
    const list = this._listeners.get(type);
    if (list) this._listeners.set(type, list.filter(l => l.fn !== fn));
  }
  _fire(event) {
    event.currentTarget = this;
    for (const l of [...(this._listeners.get(event.type) || [])]) {
      if (l.once) this.removeEventListener(event.type, l.fn);
      l.fn.call(this, event);
      if (event._immediate) break;
    }
  }
  _parentTarget() { return null; }
  /** 派发：先目标本身，冒泡时依次向上到 document 与 window。 */
  dispatchEvent(event) {
    event.target = this;
    let node = this;
    while (node) {
      node._fire(event);
      if (!event.bubbles || event._stopped) break;
      node = node._parentTarget();
    }
    event.currentTarget = null;
    return !event.defaultPrevented;
  }
}

/** 节点基类：子节点、父节点、插入与移除。 */
class FakeNode extends FakeEventTarget {
  constructor(doc, nodeType) {
    super();
    this.ownerDocument = doc;
    this.nodeType = nodeType;
    this.parentNode = null;
    this.childNodes = [];
  }
  _parentTarget() { return this.parentNode || (this.nodeType === 9 ? this.defaultView : null); }
  get parentElement() { return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null; }
  get children() { return this.childNodes.filter(n => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get lastElementChild() { const c = this.children; return c[c.length - 1] || null; }
  get childElementCount() { return this.children.length; }
  _sibling(step, elementsOnly) {
    if (!this.parentNode) return null;
    const list = elementsOnly ? this.parentNode.children : this.parentNode.childNodes;
    return list[list.indexOf(this) + step] || null;
  }
  get nextSibling() { return this._sibling(1, false); }
  get previousSibling() { return this._sibling(-1, false); }
  get nextElementSibling() { return this._sibling(1, true); }
  get previousElementSibling() { return this._sibling(-1, true); }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n.nodeType === 9; }
  contains(other) { for (let n = other; n; n = n.parentNode) if (n === this) return true; return false; }
  /** 把字符串转成文本节点、把片段展开成它的子节点。 */
  _normalize(items) {
    const out = [];
    for (const item of items) {
      if (item === null || item === undefined) throw new TypeError("harness: append 了 null/undefined");
      if (typeof item !== "object") out.push(this.ownerDocument.createTextNode(String(item)));
      else if (item.nodeType === 11) out.push(...item.childNodes);
      else out.push(item);
    }
    return out;
  }
  insertBefore(child, ref) {
    for (const node of this._normalize([child])) {
      if (node.contains(this)) throw new Error("harness: 不能把祖先插进自己");
      if (node.parentNode) node.parentNode.removeChild(node);
      const idx = ref ? this.childNodes.indexOf(ref) : -1;
      if (idx === -1) this.childNodes.push(node); else this.childNodes.splice(idx, 0, node);
      node.parentNode = this;
      if (this.isConnected && this.ownerDocument) this.ownerDocument._inserted(node);
    }
    return child;
  }
  appendChild(child) { return this.insertBefore(child, null); }
  append(...items) { for (const n of this._normalize(items)) this.insertBefore(n, null); }
  prepend(...items) { const first = this.firstChild; for (const n of this._normalize(items)) this.insertBefore(n, first); }
  replaceChildren(...items) { for (const c of [...this.childNodes]) this.removeChild(c); this.append(...items); }
  removeChild(child) {
    const idx = this.childNodes.indexOf(child);
    if (idx === -1) throw new Error("harness: removeChild 的节点不是子节点");
    this.childNodes.splice(idx, 1);
    child.parentNode = null;
    return child;
  }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  before(...items) { if (this.parentNode) for (const n of this._normalize(items)) this.parentNode.insertBefore(n, this); }
  after(...items) {
    if (!this.parentNode) return;
    const next = this.nextSibling;
    for (const n of this._normalize(items)) this.parentNode.insertBefore(n, next);
  }
  replaceWith(...items) { if (this.parentNode) { this.before(...items); this.remove(); } }
  get textContent() { return this.childNodes.map(c => c.textContent).join(""); }
  set textContent(value) {
    for (const c of [...this.childNodes]) this.removeChild(c);
    const text = value === null || value === undefined ? "" : String(value);
    if (text) this.appendChild(this.ownerDocument.createTextNode(text));
  }
  querySelectorAll(selector) {
    const groups = parseSelector(selector);
    const found = [];
    walk(this, el => { if (groups.some(g => matchComplex(el, g, g.length - 1))) found.push(el); });
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

/** 文本节点。 */
class FakeText extends FakeNode {
  constructor(doc, data) { super(doc, 3); this.data = String(data); this.nodeName = "#text"; }
  get textContent() { return this.data; }
  set textContent(v) { this.data = String(v); }
  get nodeValue() { return this.data; }
}

/** 元素：属性、类名、dataset、样式、表单值、焦点与滚动、默认动作。 */
/** HTMLCollection 式的只读集合：length、下标、item(i)、可迭代；故意没有数组方法。 */
function collection(items) {
  const out = Object.create({ item(i) { return items[i] || null; }, [Symbol.iterator]() { return items[Symbol.iterator](); } });
  items.forEach((node, i) => { out[i] = node; });
  Object.defineProperty(out, "length", { value: items.length });
  return out;
}

class FakeElement extends FakeNode {
  constructor(doc, tag) {
    super(doc, 1);
    this.localName = String(tag).toLowerCase();
    this.attributes = new Map();
    this.style = { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; }, getPropertyValue(k) { return this[k] || ""; } };
    this.scrollTop = 0; this.scrollLeft = 0; this.scrollHeight = 0; this.clientHeight = 0; this.clientWidth = 0;
    this.scrolledIntoView = 0;
    this.files = null;
    this._value = null;
    this._checked = null;
    const el = this;
    this.dataset = new Proxy({}, {
      get: (_, k) => (typeof k === "string" ? el.getAttribute("data-" + kebab(k)) ?? undefined : undefined),
      set: (_, k, v) => { el.setAttribute("data-" + kebab(k), v); return true; },
      deleteProperty: (_, k) => { el.removeAttribute("data-" + kebab(k)); return true; },
      has: (_, k) => el.hasAttribute("data-" + kebab(k)),
      ownKeys: () => [...el.attributes.keys()].filter(a => a.startsWith("data-")).map(a => camel(a.slice(5))),
      getOwnPropertyDescriptor: (_, k) => (el.hasAttribute("data-" + kebab(k)) ? { enumerable: true, configurable: true, value: el.getAttribute("data-" + kebab(k)) } : undefined),
    });
    this.classList = {
      _get: () => (el.getAttribute("class") || "").split(/\s+/).filter(Boolean),
      _set: list => el.setAttribute("class", [...new Set(list)].join(" ")),
      add(...c) { this._set([...this._get(), ...c]); },
      remove(...c) { this._set(this._get().filter(x => !c.includes(x))); },
      contains(c) { return this._get().includes(c); },
      toggle(c, force) { const on = force === undefined ? !this.contains(c) : Boolean(force); if (on) this.add(c); else this.remove(c); return on; },
      replace(a, b) { if (!this.contains(a)) return false; this._set(this._get().map(x => (x === a ? b : x))); return true; },
      get length() { return this._get().length; },
      [Symbol.iterator]() { return this._get()[Symbol.iterator](); },
    };
  }
  get tagName() { return this.localName.toUpperCase(); }
  get nodeName() { return this.tagName; }
  get tag() { return this.localName; }
  get className() { return this.getAttribute("class") || ""; }
  set className(v) { this.setAttribute("class", v); }
  getAttribute(name) { const v = this.attributes.get(String(name).toLowerCase()); return v === undefined ? null : v; }
  setAttribute(name, value) { this.attributes.set(String(name).toLowerCase(), String(value)); }
  removeAttribute(name) { this.attributes.delete(String(name).toLowerCase()); }
  hasAttribute(name) { return this.attributes.has(String(name).toLowerCase()); }
  toggleAttribute(name, force) {
    const on = force === undefined ? !this.hasAttribute(name) : Boolean(force);
    if (on) this.setAttribute(name, ""); else this.removeAttribute(name);
    return on;
  }
  getAttributeNames() { return [...this.attributes.keys()]; }
  /** 表单值：input/textarea 的 value 是属性之外的独立状态；select 未设值时取选中的或第一个 option。 */
  get value() {
    if (this._value !== null) return this._value;
    if (this.localName === "select") {
      const opts = this.querySelectorAll("option");
      const chosen = opts.find(o => o.selected) || opts[0];
      return chosen ? chosen.value : "";
    }
    if (this.localName === "option") return this.getAttribute("value") ?? this.textContent;
    if (this.localName === "textarea") return this.textContent;
    return this.getAttribute("value") ?? "";
  }
  set value(v) { this._value = v === null || v === undefined ? "" : String(v); }
  get checked() { return this._checked === null ? this.hasAttribute("checked") : this._checked; }
  set checked(v) { this._checked = Boolean(v); }
  /** 单选：同一表单（或同一文档）里同名的其他单选取消选中。 */
  _checkRadio() {
    const scope = this.form || this.ownerDocument;
    for (const other of scope.querySelectorAll("input")) {
      if (other !== this && other.type === "radio" && other.name === this.name) other.checked = false;
    }
    this.checked = true;
  }
  /** select 的全部 option 与选中的 option。 */
  // 与真浏览器一样给 HTMLCollection 式的集合（有 length、下标、item、可迭代，没有 map/forEach），
  // 页面脚本必须先 Array.from 再用数组方法。
  get options() { return collection(this.localName === "select" ? this.querySelectorAll("option") : []); }
  get selectedOptions() {
    if (this.localName !== "select") return collection([]);
    const all = Array.from(this.options);
    if (!this.multiple) { const v = this.value; return collection(all.filter(o => o.value === v).slice(0, 1)); }
    return collection(all.filter(o => o.selected));
  }
  set innerHTML(_) { throw new Error("harness: 第一版不用 innerHTML，请用 createElement/textContent"); }
  get innerHTML() { throw new Error("harness: 第一版不用 innerHTML"); }
  matches(selector) { return parseSelector(selector).some(g => matchComplex(this, g, g.length - 1)); }
  closest(selector) { for (let n = this; n && n.nodeType === 1; n = n.parentNode) if (n.matches(selector)) return n; return null; }
  focus() { this.ownerDocument.activeElement = this; this.dispatchEvent(new FakeEvent("focus")); }
  blur() { if (this.ownerDocument.activeElement === this) this.ownerDocument.activeElement = this.ownerDocument.body; }
  scrollIntoView() { this.scrolledIntoView += 1; this.ownerDocument.scrolledIntoView.push(this); }
  scrollTo(opts) { if (opts && typeof opts.top === "number") this.scrollTop = opts.top; }
  getBoundingClientRect() { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0 }; }
  get form() { return this.closest("form"); }
  /** 点击：派发 click，未被取消时执行默认动作（复选框翻转、提交按钮提交表单、链接整页跳转）。 */
  click() {
    if (this.disabled) return;
    const isCheck = this.localName === "input" && (this.type === "checkbox" || this.type === "radio");
    if (isCheck && this.type === "radio") this._checkRadio();
    else if (isCheck) this.checked = !this.checked;
    const event = new FakeEvent("click", { bubbles: true, cancelable: true, button: 0 });
    const ok = this.dispatchEvent(event);
    if (!ok) { if (isCheck && this.type === "checkbox") this.checked = !this.checked; return; }
    if (isCheck) { this.dispatchEvent(new FakeEvent("input", { bubbles: true })); this.dispatchEvent(new FakeEvent("change", { bubbles: true })); return; }
    const link = this.closest("a[href]");
    const button = this.closest("button");
    if (button && button.form && (button.getAttribute("type") || "submit") === "submit") { button.form.requestSubmit(button); return; }
    if (link) this.ownerDocument._navigate(link.getAttribute("href"), link);
  }
  /** 表单提交：派发 submit（可取消），不做整页提交。 */
  requestSubmit(submitter) { if (this.localName === "form") this.dispatchEvent(new FakeEvent("submit", { bubbles: true, cancelable: true, submitter: submitter || null })); }
  /** canvas 的绘图上下文由环境提供（默认没有，模拟设备画不了）。 */
  getContext(kind) { return this.localName === "canvas" ? this.ownerDocument._canvasContext(kind, this) : null; }
}
for (const [prop, attr] of REFLECT) {
  Object.defineProperty(FakeElement.prototype, prop, {
    get() { return this.getAttribute(attr) ?? ""; },
    set(v) { this.setAttribute(attr, v); },
  });
}
for (const [prop, attr] of BOOLEAN) {
  Object.defineProperty(FakeElement.prototype, prop, {
    get() { return this.hasAttribute(attr); },
    set(v) { this.toggleAttribute(attr, Boolean(v)); },
  });
}

/** 文档：html/head/body 三层、按 id 查、建节点、焦点、按需脚本的插入钩子与整页跳转钩子。 */
class FakeDocument extends FakeNode {
  constructor(hooks = {}) {
    super(null, 9);
    this.ownerDocument = this;
    this._hooks = hooks;
    this.defaultView = null;
    this.scrolledIntoView = [];
    this.visibilityState = "visible";
    this.documentElement = this.createElement("html");
    this.head = this.createElement("head");
    this.body = this.createElement("body");
    this.documentElement.append(this.head, this.body);
    this.childNodes.push(this.documentElement);
    this.documentElement.parentNode = this;
    this.activeElement = this.body;
  }
  get title() { const t = this.head.querySelector("title"); return t ? t.textContent : ""; }
  set title(v) { let t = this.head.querySelector("title"); if (!t) { t = this.createElement("title"); this.head.append(t); } t.textContent = v; }
  createElement(tag) { return new FakeElement(this, tag); }
  createElementNS(_ns, tag) { return new FakeElement(this, tag); }
  createTextNode(text) { return new FakeText(this, text); }
  createDocumentFragment() { const f = new FakeNode(this, 11); return f; }
  getElementById(id) { let hit = null; walk(this, el => { if (!hit && el.getAttribute("id") === id) hit = el; }); return hit; }
  _inserted(node) { if (this._hooks.inserted) walk(node, el => this._hooks.inserted(el), true); }
  _navigate(href, link) { if (this._hooks.navigate) this._hooks.navigate(href, link); }
  _canvasContext(kind, canvas) { return this._hooks.canvasContext ? this._hooks.canvasContext(kind, canvas) : null; }
}

/** 深度遍历元素（includeSelf 时含自己）。 */
function walk(root, fn, includeSelf = false) {
  if (includeSelf && root.nodeType === 1) fn(root);
  for (const child of root.childNodes) { if (child.nodeType === 1) { fn(child); walk(child, fn); } }
}

const kebab = s => String(s).replace(/[A-Z]/g, c => "-" + c.toLowerCase());
const camel = s => String(s).replace(/-([a-z])/g, (_, c) => c.toUpperCase());

/** 选择器：逗号分组、后代与子代组合、tag/#id/.cls/[attr]/[attr="v"]（含 ^= $= *= ~=）；其余写法直接报错。 */
function parseSelector(selector) {
  return splitTop(String(selector), ",").map(part => {
    const steps = [];
    let combinator = " ";
    for (const token of tokenize(part.trim())) {
      if (token === ">" || token === " ") { combinator = token === ">" ? ">" : (combinator === ">" ? ">" : " "); continue; }
      steps.push({ combinator, compound: parseCompound(token) });
      combinator = " ";
    }
    if (!steps.length) throw new Error("harness: 空选择器 " + selector);
    return steps;
  });
}
function splitTop(s, sep) {
  const out = []; let depth = 0, quote = null, cur = "";
  for (const ch of s) {
    if (quote) { if (ch === quote) quote = null; cur += ch; continue; }
    if (ch === "\"" || ch === "'") quote = ch;
    else if (ch === "[") depth++;
    else if (ch === "]") depth--;
    if (ch === sep && depth === 0) { out.push(cur); cur = ""; continue; }
    cur += ch;
  }
  out.push(cur);
  return out;
}
function tokenize(s) {
  const out = []; let depth = 0, quote = null, cur = "";
  const flush = () => { if (cur) out.push(cur); cur = ""; };
  for (const ch of s) {
    if (quote) { if (ch === quote) quote = null; cur += ch; continue; }
    if (ch === "\"" || ch === "'") { quote = ch; cur += ch; continue; }
    if (ch === "[") depth++;
    if (ch === "]") depth--;
    if (depth === 0 && (ch === ">" || /\s/.test(ch))) { flush(); out.push(ch === ">" ? ">" : " "); continue; }
    cur += ch;
  }
  flush();
  return out;
}
function parseCompound(token) {
  const c = { tag: null, ids: [], classes: [], attrs: [] };
  const re = /^(\*|[a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[\s*([\w-]+)\s*(?:([~^$*]?=)\s*(?:"([^"]*)"|'([^']*)'|([^\]\s]+)))?\s*\]/y;
  let pos = 0;
  while (pos < token.length) {
    re.lastIndex = pos;
    const m = re.exec(token);
    if (!m || m.index !== pos) throw new Error("harness: 不支持的选择器写法 " + token);
    if (m[1] && pos === 0) c.tag = m[1] === "*" ? null : m[1].toLowerCase();
    else if (m[2]) c.ids.push(m[2]);
    else if (m[3]) c.classes.push(m[3]);
    else if (m[4]) c.attrs.push({ name: m[4].toLowerCase(), op: m[5] || null, value: m[6] ?? m[7] ?? m[8] ?? null });
    pos = re.lastIndex;
  }
  return c;
}
function matchCompound(el, c) {
  if (c.tag && el.localName !== c.tag) return false;
  if (c.ids.some(id => el.getAttribute("id") !== id)) return false;
  if (c.classes.some(cls => !el.classList.contains(cls))) return false;
  return c.attrs.every(({ name, op, value }) => {
    const v = el.getAttribute(name);
    if (v === null) return false;
    if (!op) return true;
    if (op === "=") return v === value;
    if (op === "^=") return v.startsWith(value);
    if (op === "$=") return v.endsWith(value);
    if (op === "*=") return v.includes(value);
    return v.split(/\s+/).includes(value);
  });
}
function matchComplex(el, steps, i) {
  if (!el || el.nodeType !== 1 || !matchCompound(el, steps[i].compound)) return false;
  if (i === 0) return true;
  if (steps[i].combinator === ">") return matchComplex(el.parentNode, steps, i - 1);
  for (let p = el.parentNode; p && p.nodeType === 1; p = p.parentNode) if (matchComplex(p, steps, i - 1)) return true;
  return false;
}

const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: "\"", apos: "'", nbsp: " " };
const decode = s => s.replace(/&(#x?[0-9a-f]+|\w+);/gi, (m, e) => {
  if (e[0] === "#") return String.fromCodePoint(e[1].toLowerCase() === "x" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
  return ENTITIES[e.toLowerCase()] ?? m;
});

/** 极简 HTML 解析：把一份完整页面装进文档（html 的属性、head、body），不执行任何脚本；只含空白的文本节点丢掉。 */
function parseHtmlInto(doc, html) {
  const root = doc.createElement("template-root");
  const stack = [root];
  const token = /<!--[\s\S]*?-->|<![^>]*>|<\/([a-zA-Z][\w-]*)\s*>|<([a-zA-Z][\w-]*)((?:\s+[^\s=>/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>|[^<]+/g;
  let m;
  while ((m = token.exec(html))) {
    const top = stack[stack.length - 1];
    if (m[0].startsWith("<!")) continue;
    if (m[1]) { const tag = m[1].toLowerCase(); const at = stack.map(n => n.localName).lastIndexOf(tag); if (at > 0) stack.length = at; continue; }
    if (m[2]) {
      const el = doc.createElement(m[2]);
      for (const a of (m[3] || "").matchAll(/([^\s=/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) el.setAttribute(a[1], decode(a[2] ?? a[3] ?? a[4] ?? ""));
      top.childNodes.push(el); el.parentNode = top;
      const tag = el.localName;
      if (RAW.has(tag)) {
        const end = html.toLowerCase().indexOf("</" + tag, token.lastIndex);
        const raw = html.slice(token.lastIndex, end === -1 ? html.length : end);
        if (raw) { const t = doc.createTextNode(tag === "textarea" || tag === "title" ? decode(raw) : raw); el.childNodes.push(t); t.parentNode = el; }
        token.lastIndex = end === -1 ? html.length : html.indexOf(">", end) + 1;
      } else if (!VOID.has(tag) && !m[4]) stack.push(el);
      continue;
    }
    if (m[0].trim()) { const t = doc.createTextNode(decode(m[0])); top.childNodes.push(t); t.parentNode = top; }
  }
  adoptParsed(doc, root);
}
/** 把解析出的树挂到文档上：html 的属性挪到 documentElement，head/body 的子节点各归其位。 */
function adoptParsed(doc, root) {
  const html = root.children.find(n => n.localName === "html") || root;
  if (html !== root) for (const [k, v] of html.attributes) doc.documentElement.setAttribute(k, v);
  const move = (from, to) => { for (const c of [...from.childNodes]) { c.parentNode = null; to.childNodes.push(c); c.parentNode = to; } };
  for (const part of [...html.childNodes]) {
    if (part.localName === "head") { for (const [k, v] of part.attributes) doc.head.setAttribute(k, v); move(part, doc.head); }
    else if (part.localName === "body") { for (const [k, v] of part.attributes) doc.body.setAttribute(k, v); move(part, doc.body); }
    else { part.parentNode = null; doc.body.childNodes.push(part); part.parentNode = doc.body; }
  }
}

module.exports = { FakeEvent, FakeEventTarget, FakeNode, FakeText, FakeElement, FakeDocument, parseHtmlInto, walk };
