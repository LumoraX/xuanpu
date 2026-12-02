// 第一版主壳的静态检查工具：去掉 JS 注释后找中日韩字符字面量；读出两份语言包的键。由 test_static.py 调用。
//
//   node static_check.cjs cjk <file.js...>   打印 JSON [{file, line, text}]：去掉注释后仍含中日韩字符的行
//   node static_check.cjs keys <zh.js> <en.js> 打印 JSON {zh: [键], en: [键]}
"use strict";
const fs = require("node:fs");
const vm = require("node:vm");

const CJK = /[　-鿿＀-￯]/;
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

/** 去掉 JS 的 // 与 /* *\/ 注释（换成等长空白，保留行号）；字符串、模板（含 ${} 嵌套）、正则原样保留。 */
function stripComments(src) {
  const out = [];
  const blank = s => out.push(s.replace(/[^\n]/g, " "));
  const templates = []; // 每层 ${ } 里的花括号深度
  let prev = "op"; // "op"：下一个 "/" 是正则；"val"：是除号
  let i = 0;
  const resumeTemplate = from => {
    const r = scanTemplate(src, from);
    out.push(src.slice(i, r.end));
    i = r.end;
    if (r.expr) { templates.push(0); prev = "op"; } else prev = "val";
  };
  while (i < src.length) {
    const c = src[i], d = src[i + 1];
    if (c === "/" && d === "/") { const j = src.indexOf("\n", i); const end = j === -1 ? src.length : j; blank(src.slice(i, end)); i = end; continue; }
    if (c === "/" && d === "*") { const j = src.indexOf("*/", i + 2); if (j === -1) throw new Error("unterminated comment at " + i); blank(src.slice(i, j + 2)); i = j + 2; continue; }
    if (c === "/" && prev === "op") { const j = scanRegex(src, i); out.push(src.slice(i, j)); i = j; prev = "val"; continue; }
    if (c === "'" || c === "\"") { const j = scanString(src, i, c); out.push(src.slice(i, j)); i = j; prev = "val"; continue; }
    if (c === "`") { resumeTemplate(i + 1); continue; }
    if (c === "}" && templates.length && templates[templates.length - 1] === 0) { templates.pop(); resumeTemplate(i + 1); continue; }
    if (/[A-Za-z0-9_$]/.test(c)) {
      let j = i; while (j < src.length && /[A-Za-z0-9_$]/.test(src[j])) j++;
      const word = src.slice(i, j);
      prev = REGEX_AFTER.has(word) ? "op" : "val";
      out.push(word); i = j; continue;
    }
    if (c === "{" && templates.length) templates[templates.length - 1]++;
    if (c === "}" && templates.length) templates[templates.length - 1]--;
    if (!/\s/.test(c)) prev = c === ")" || c === "]" || c === "}" ? "val" : "op";
    out.push(c); i++;
  }
  return out.join("");
}

/** 逐文件去注释后找含中日韩字符的行。 */
function findCjk(files) {
  const hits = [];
  for (const file of files) {
    stripComments(fs.readFileSync(file, "utf8")).split("\n").forEach((text, idx) => {
      if (CJK.test(text)) hits.push({ file, line: idx + 1, text: text.trim() });
    });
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
