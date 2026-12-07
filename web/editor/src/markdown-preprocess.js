/** 安全预处理 Markdown：先转义原始 HTML 标签防 XSS，再将 Callout、==高亮== 与 @提及 转为编辑器受控节点标记。 */

import { CALLOUT_KINDS } from "./callout.js";

const FENCE_RE = /^(\s*)(`{3,}|~{3,})/;
const CALLOUT_HEAD_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s+(.*))?$/i;
const EMAIL_PREV_RE = /[A-Za-z0-9._%+-]/;
const MENTION_BODY_RE = /^@([^\s,.;:!?()[\]{}<>"'*`~\u3000-\u303f\uff00-\uffef]+)/;

function escapeAttr(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** 处理单行中的原始 HTML 转义、==高亮== 与 @提及（跳过行内反引号代码与链接 URL）。 */
function processInline(line) {
  let out = "";
  let i = 0;
  const s = String(line || "");

  while (i < s.length) {
    // 1. 跳过行内代码 `...`
    if (s[i] === "`") {
      let ticks = 1;
      while (s[i + ticks] === "`") ticks++;
      const close = s.indexOf("`".repeat(ticks), i + ticks);
      if (close !== -1) {
        out += s.slice(i, close + ticks);
        i = close + ticks;
        continue;
      }
    }

    // 2. 转义危险的原始 HTML 标签（<tag、</tag、<!...），保留数学比较如 a < b
    if (s[i] === "<" && i + 1 < s.length && /[A-Za-z/!]/.test(s[i + 1])) {
      // 允许自动链接 <https://...>
      if (/^<https?:\/\/[^>\s]+>/i.test(s.slice(i))) {
        const end = s.indexOf(">", i);
        out += s.slice(i, end + 1);
        i = end + 1;
        continue;
      }
      out += "&lt;";
      i++;
      continue;
    }

    // 3. ==高亮== -> <mark>...</mark>
    if (s[i] === "=" && s[i + 1] === "=" && s[i + 2] !== "=") {
      const close = s.indexOf("==", i + 2);
      if (close > i + 2) {
        const inner = s.slice(i + 2, close);
        if (inner.trim()) {
          out += `<mark>${processInline(inner)}</mark>`;
          i = close + 2;
          continue;
        }
      }
    }

    // 4. @提及（跳过邮箱与链接内）-> <span data-xuanpu-mention="...">@Name</span>
    if (s[i] === "@" && (i === 0 || !EMAIL_PREV_RE.test(s[i - 1]))) {
      const m = MENTION_BODY_RE.exec(s.slice(i));
      if (m) {
        const name = m[1];
        out += `<span data-xuanpu-mention="${escapeAttr(name)}">@${escapeAttr(name)}</span>`;
        i += m[0].length;
        continue;
      }
    }

    out += s[i];
    i++;
  }
  return out;
}

/** 预处理整篇 Markdown 正文（不含 Frontmatter）。 */
export function preprocessMarkdown(text) {
  const lines = String(text || "").split(/\r?\n/);
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const raw = lines[i];

    // 1. 围栏代码块原样保留
    const fence = FENCE_RE.exec(raw);
    if (fence) {
      const marker = fence[2];
      const closeRe = new RegExp(`^\\s*${marker[0]}{${marker.length},}\\s*$`);
      out.push(raw);
      i++;
      while (i < lines.length) {
        out.push(lines[i]);
        if (closeRe.test(lines[i])) { i++; break; }
        i++;
      }
      continue;
    }

    // 2. Callout 引用块 > [!TIP] Title
    if (/^\s*>/.test(raw)) {
      const qLines = [];
      let j = i;
      while (j < lines.length && /^\s*>/.test(lines[j])) {
        qLines.push(lines[j].replace(/^\s*>\s?/, ""));
        j++;
      }
      const headMatch = CALLOUT_HEAD_RE.exec((qLines[0] || "").trim());
      if (headMatch && CALLOUT_KINDS.includes(headMatch[1].toLowerCase())) {
        const kind = headMatch[1].toLowerCase();
        const title = (headMatch[2] || "").trim();
        const bodyMd = preprocessMarkdown(qLines.slice(1).join("\n"));
        const titleAttr = title ? ` data-callout-title="${escapeAttr(title)}"` : "";
        out.push(`<div data-callout="${kind}"${titleAttr}>`);
        out.push("");
        out.push(bodyMd || "");
        out.push("");
        out.push("</div>");
        i = j;
        continue;
      }
    }

    out.push(processInline(raw));
    i++;
  }

  return out.join("\n");
}
