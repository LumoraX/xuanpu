// 第一版主壳的静态检查工具：去掉 JS 注释后找中日韩字符字面量；读出两份语言包的键。由 test_static.py 调用。
//
//   node static_check.cjs cjk <file.js...>   打印 JSON [{file, line, text}]：去掉注释后仍含中日韩字符的行，
//                                            以及字符串、模板字面量里用 \uXXXX / \u{…} 转义写出中日韩字符的行
//   node static_check.cjs keys <zh.js> <en.js> 打印 JSON {zh: [键], en: [键]}
//
// 词法要点：「/」是正则开头还是除号，看前一个记号——值（标识符、字面量、「)」「]」）之后是除号；
// 但 if/for/while/with 的条件括号「)」与语句块的「}」之后是语句开头，「/」是正则（不然 `if (a) /[//]/.test(s)`
// 会把后半行当成注释吞掉，藏在那里的中文就漏查了）。
"use strict";
const fs = require("node:fs");
const vm = require("node:vm");

// 中日韩字符：CJK 标点与假名到基本汉字（U+3000–9FFF）、兼容汉字（U+F900–FAFF）、全角形式（U+FF00–FFEF）、扩展 B 起的增补平面汉字
const CJK = /[\u3000-\u9fff\uf900-\ufaff\uff00-\uffef\u{20000}-\u{3ffff}]/u;
// 条件括号关闭后跟的是语句，「/」是正则开头
const CONTROL_HEADS = new Set(["if", "for", "while", "with"]);
// 这些关键字之后的 "/" 是正则字面量的开头，不是除号
const REGEX_AFTER = new Set(["return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "instanceof", "yield", "await"]);

/** 扫字符串字面量（'…' 或 "…"），返回结束位置（不含）。 */
function scanString(src, i, quote) {
  for (let j = i + 1; j < src.length; j++) {
    if (src[j] === "\\") { j++; continue; }
    if (src[j] === quote) return j + 1;
    if (src[j] === "\n") break;
  }
  throw new Error("unterminated string at " + i);
}

/** 扫模板字符串的一段（从反引号或 "}" 之后开始）：遇到结尾反引号或 "${" 停下。 */
function scanTemplate(src, start) {
  for (let j = start; j < src.length; j++) {
    if (src[j] === "\\") { j++; continue; }
    if (src[j] === "`") return { end: j + 1, expr: false };
    if (src[j] === "$" && src[j + 1] === "{") return { end: j + 2, expr: true };
  }
  throw new Error("unterminated template at " + start);
}

/** 扫正则字面量（含字符类里的 "/"）与其标志位。 */
function scanRegex(src, i) {
  let inClass = false;
  for (let j = i + 1; j < src.length; j++) {
    const c = src[j];
    if (c === "\\") { j++; continue; }
    if (c === "\n") break;
    if (c === "[") inClass = true;
    else if (c === "]") inClass = false;
    else if (c === "/" && !inClass) { let k = j + 1; while (k < src.length && /[a-z]/i.test(src[k])) k++; return k; }
  }
  throw new Error("unterminated regex at " + i);
}

/**
 * 去掉 JS 的 // 与 /* *\/ 注释（换成等长空白，保留行号）；字符串、模板（含 ${} 嵌套）、正则原样保留。
 * 返回 {code, literals}：literals 是每个字符串字面量与模板文字段的 {start, text}（含引号），供查转义用。
 */
function lex(src) {
  const out = [];
  const literals = [];
  const blank = s => out.push(s.replace(/[^\n]/g, " "));
  const templates = []; // 每层 ${ } 里的花括号深度
  const parens = []; // 每层「(」是不是 if/for/while/with 的条件括号
  let prev = "op"; // "op"：下一个 "/" 是正则；"val"：是除号
  let lastWord = null; // 紧挨着的上一个记号若是标识符或关键字，记下它
  let i = 0;
  const resumeTemplate = from => {
    const r = scanTemplate(src, from);
    literals.push({ start: i, text: src.slice(i, r.end) });
    out.push(src.slice(i, r.end));
    i = r.end;
    lastWord = null;
    if (r.expr) { templates.push(0); prev = "op"; } else prev = "val";
  };
  while (i < src.length) {
    const c = src[i], d = src[i + 1];
    if (c === "/" && d === "/") { const j = src.indexOf("\n", i); const end = j === -1 ? src.length : j; blank(src.slice(i, end)); i = end; continue; }
    if (c === "/" && d === "*") { const j = src.indexOf("*/", i + 2); if (j === -1) throw new Error("unterminated comment at " + i); blank(src.slice(i, j + 2)); i = j + 2; continue; }
    if (c === "/" && prev === "op") { const j = scanRegex(src, i); out.push(src.slice(i, j)); i = j; prev = "val"; lastWord = null; continue; }
    if (c === "'" || c === "\"") {
      const j = scanString(src, i, c);
      literals.push({ start: i, text: src.slice(i, j) });
      out.push(src.slice(i, j)); i = j; prev = "val"; lastWord = null; continue;
    }
    if (c === "`") { resumeTemplate(i + 1); continue; }
    if (c === "}" && templates.length && templates[templates.length - 1] === 0) { templates.pop(); resumeTemplate(i + 1); continue; }
    if (/[A-Za-z0-9_$]/.test(c)) {
      let j = i; while (j < src.length && /[A-Za-z0-9_$]/.test(src[j])) j++;
      const word = src.slice(i, j);
      prev = REGEX_AFTER.has(word) ? "op" : "val";
      lastWord = word;
      out.push(word); i = j; continue;
    }
    if (c === "{" && templates.length) templates[templates.length - 1]++;
    if (c === "}" && templates.length) templates[templates.length - 1]--;
    if (!/\s/.test(c)) {
      if (c === "(") parens.push(CONTROL_HEADS.has(lastWord));
      // 「)」：条件括号之后是语句（正则），其余括号之后是值（除号）；「}」之后按语句开头算；「]」之后是值
      if (c === ")") prev = parens.pop() ? "op" : "val";
      else prev = c === "]" ? "val" : "op";
      lastWord = null;
    }
    out.push(c); i++;
  }
  return { code: out.join(""), literals };
}

/** 只去注释，返回代码文本（行号不变）。 */
function stripComments(src) {
  return lex(src).code;
}

/** 字面量里的 \uXXXX、\u{…} 转义还原成字符（「\\u」是转义的反斜杠加字母 u，不算）。 */
function decodeUnicodeEscapes(text) {
  let out = "";
  for (let k = 0; k < text.length; k++) {
    if (text[k] !== "\\") { out += text[k]; continue; }
    const rest = text.slice(k + 1);
    const m = /^u\{([0-9a-fA-F]+)\}|^u([0-9a-fA-F]{4})/.exec(rest);
    if (m) { out += String.fromCodePoint(parseInt(m[1] || m[2], 16)); k += m[0].length; continue; }
    k++; // 其他转义：跳过被转义的那个字符
  }
  return out;
}

/** 行号：src 里 offset 之前有几个换行，加一。 */
function lineAt(src, offset) {
  let line = 1;
  for (let k = 0; k < offset; k++) if (src[k] === "\n") line++;
  return line;
}

/** 逐文件去注释后找含中日韩字符的行，再找字面量里用转义写出的中日韩字符（同一行只报一次）。 */
function findCjk(files) {
  const hits = [];
  for (const file of files) {
    const src = fs.readFileSync(file, "utf8");
    const { code, literals } = lex(src);
    const lines = code.split("\n");
    const seen = new Set();
    lines.forEach((text, idx) => {
      if (CJK.test(text)) { hits.push({ file, line: idx + 1, text: text.trim() }); seen.add(idx + 1); }
    });
    for (const lit of literals) {
      if (!lit.text.includes("\\") || !CJK.test(decodeUnicodeEscapes(lit.text))) continue;
      const line = lineAt(src, lit.start);
      if (!seen.has(line)) { hits.push({ file, line, text: lines[line - 1].trim() }); seen.add(line); }
    }
    hits.sort((a, b) => (a.file === b.file ? a.line - b.line : a.file < b.file ? -1 : 1));
  }
  return hits;
}

/** 在空的 vm 上下文里跑两份语言包，读出各自的键（排好序）。 */
function localeKeys(zhFile, enFile) {
  const context = vm.createContext({});
  for (const file of [zhFile, enFile]) vm.runInContext(fs.readFileSync(file, "utf8"), context, { filename: file });
  const locales = context.XV1 && context.XV1.locales;
  if (!locales || !locales.zh || !locales.en) throw new Error("locale files must define XV1.locales.zh and XV1.locales.en");
  return { zh: Object.keys(locales.zh).sort(), en: Object.keys(locales.en).sort() };
}

const [mode, ...args] = process.argv.slice(2);
if (mode === "cjk") process.stdout.write(JSON.stringify(findCjk(args)));
else if (mode === "keys") process.stdout.write(JSON.stringify(localeKeys(args[0], args[1])));
else { console.error("usage: static_check.cjs cjk <files...> | keys <zh.js> <en.js>"); process.exit(2); }
