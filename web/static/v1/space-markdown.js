// 纯 DOM Markdown 渲染器（按需加载）：支持 Frontmatter 属性提取、标题（H1–H6）、加粗/斜体/删除线/高亮/行内代码、
// 链接与图片（安全协议白名单）、代码块（含语言标签与复制按钮）、GFM 表格（含对齐）、有序/无序/嵌套/任务列表、
// 分组引用与 Callout 提示框、水平分割线与 @人物/@项目 可点击芯片；全程纯 DOM 构建，不拼接 HTML 字符串。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};

  const CALLOUT_KINDS = new Set(["note", "tip", "important", "warning", "caution"]);
  const ESCAPABLE = new Set(["\\", "`", "*", "_", "{", "}", "[", "]", "(", ")", "#", "+", "-", ".", "!", "|", "~", "=", "@"]);
  const WORD_CHAR = /[A-Za-z0-9_]/;
  const EMAIL_PREV = /[A-Za-z0-9._%+-]/;
  const SAFE_LINK = /^(?:https?:\/\/|mailto:|\/|#)/i;
  const SAFE_IMG = /^(?:https?:\/\/|\/)/i;
  const HR_RE = /^\s*(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$/;
  const FENCE_RE = /^(\s*)(`{3,}|~{3,})(.*)$/;
  const HEADING_RE = /^(#{1,6})\s+(.+?)(?:\s+#+\s*)?$/;
  const TABLE_SEP_RE = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$/;
  const UL_RE = /^(\s*)[-*+]\s+(.*)$/;
  const OL_RE = /^(\s*)(\d+)[.)]\s+(.*)$/;
  const TASK_RE = /^\[([ xX])\]\s+(.*)$/;
  const CALLOUT_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s+(.*))?$/i;
  const FM_KEY_RE = /^([A-Za-z0-9_\u00C0-\u024F\u4e00-\u9fff.-]+)\s*:\s*(.*)$/;
  const CJK_RE = /[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]/g;

  /** 建一个带可选类名与纯文本的元素。 */
  function el(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 解析文档开头的 YAML Frontmatter（仅当第一行为 --- 且中间有合法 key: value 行时生效）。 */
  function parseFrontmatter(text) {
    const src = String(text || "");
    const lines = src.split(/\r?\n/);
    if (lines.length < 3 || lines[0].trim() !== "---") {
      return { properties: [], body: src };
    }
    let closeIdx = -1;
    for (let i = 1; i < lines.length; i++) {
      const trimmed = lines[i].trim();
      if (trimmed === "---" || trimmed === "...") {
        closeIdx = i;
        break;
      }
    }
    if (closeIdx <= 1) return { properties: [], body: src };

    const props = [];
    for (let i = 1; i < closeIdx; i++) {
      const raw = lines[i];
      const trimmed = raw.trim();
      if (!trimmed || trimmed.startsWith("#")) continue;
      if (/^\s*-\s+(.+)$/.test(raw) && props.length > 0) {
        const item = raw.replace(/^\s*-\s+/, "").trim().replace(/^["']|["']$/g, "");
        const prev = props[props.length - 1];
        prev.value = prev.value ? prev.value + ", " + item : item;
        continue;
      }
      const m = FM_KEY_RE.exec(trimmed);
      if (!m) return { properties: [], body: src };
      let val = m[2].trim();
      if ((val.startsWith("\"") && val.endsWith("\"")) || (val.startsWith("'") && val.endsWith("'"))) {
        val = val.slice(1, -1);
      } else if (val.startsWith("[") && val.endsWith("]")) {
        val = val.slice(1, -1).split(",").map(s => s.trim().replace(/^["']|["']$/g, "")).filter(Boolean).join(", ");
      }
      props.push({ key: m[1], value: val });
    }
    if (!props.length) return { properties: [], body: src };
    return { properties: props, body: lines.slice(closeIdx + 1).join("\n") };
  }

  /** 计算文档统计信息（字数/词数、行数、预计阅读分钟数）。 */
  function computeStats(text) {
    const parsed = parseFrontmatter(text);
    const body = parsed.body.trim();
    if (!body) return { words: 0, lines: 0, readingMinutes: 0 };
    const lines = body.split(/\r?\n/).length;
    const plain = body
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/`[^`]*`/g, " ")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
      .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/[#>*_~|-]/g, " ");
    const cjkMatches = plain.match(CJK_RE) || [];
    const withoutCjk = plain.replace(CJK_RE, " ").trim();
    const latinWords = withoutCjk ? withoutCjk.split(/\s+/).filter(Boolean).length : 0;
    const words = cjkMatches.length + latinWords;
    const readingMinutes = words > 0 ? Math.max(1, Math.ceil(words / 300)) : 0;
    return { words, lines, readingMinutes };
  }

  /** 判断表格行是否合法并拆分单元格（尊重转义 \| 与行内反引号）。 */
  function splitTableRow(line) {
    const trimmed = line.trim();
    if (!trimmed.includes("|")) return null;
    let s = trimmed;
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
    const cells = [];
    let buf = "";
    let inCode = false;
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (ch === "\\" && i + 1 < s.length && s[i + 1] === "|") {
        buf += "|";
        i++;
      } else if (ch === "`") {
        inCode = !inCode;
        buf += ch;
      } else if (ch === "|" && !inCode) {
        cells.push(buf.trim());
        buf = "";
      } else {
        buf += ch;
      }
    }
    cells.push(buf.trim());
    return cells;
  }

  /** 解析表格分隔行的列对齐方式。 */
  function parseTableAligns(sepLine) {
    if (!TABLE_SEP_RE.test(sepLine) || !sepLine.includes("|")) return null;
    const cells = splitTableRow(sepLine);
    if (!cells || !cells.length) return null;
    const aligns = [];
    for (const c of cells) {
      if (!/^:?-{3,}:?$/.test(c)) return null;
      const left = c.startsWith(":");
      const right = c.endsWith(":");
      aligns.push(left && right ? "center" : right ? "right" : "left");
    }
    return aligns;
  }

  /** 找匹配关闭标记的位置（跳过转义字符与行内反引号）。 */
  function findClosing(str, start, delim, requireWordBoundary) {
    const len = delim.length;
    for (let i = start; i <= str.length - len; i++) {
      if (str[i] === "\\") { i++; continue; }
      if (str[i] === "`") {
        let ticks = 1;
        while (str[i + ticks] === "`") ticks++;
        const end = str.indexOf("`".repeat(ticks), i + ticks);
        if (end !== -1) { i = end + ticks - 1; continue; }
      }
      if (str.slice(i, i + len) === delim) {
        if (len === 1 && str[i + 1] === delim) { i++; continue; }
        if (requireWordBoundary && i + len < str.length && WORD_CHAR.test(str[i + len])) continue;
        const inner = str.slice(start, i);
        if (inner.length > 0 && inner.trim().length > 0) return i;
      }
    }
    return -1;
  }

  /** 解析 [label](url) 或 ![alt](url)，返回 { label, url, next } 或 null。 */
  function parseBracketLink(str, openBracketIdx) {
    let depth = 0;
    let closeBracket = -1;
    for (let i = openBracketIdx; i < str.length; i++) {
      if (str[i] === "\\") { i++; continue; }
      if (str[i] === "[") depth++;
      else if (str[i] === "]") {
        depth--;
        if (depth === 0) { closeBracket = i; break; }
      }
    }
    if (closeBracket === -1 || str[closeBracket + 1] !== "(") return null;
    let pDepth = 0;
    let closeParen = -1;
    for (let i = closeBracket + 1; i < str.length; i++) {
      if (str[i] === "\\") { i++; continue; }
      if (str[i] === "(") pDepth++;
      else if (str[i] === ")") {
        pDepth--;
        if (pDepth === 0) { closeParen = i; break; }
      }
    }
    if (closeParen === -1) return null;
    const label = str.slice(openBracketIdx + 1, closeBracket);
    let url = str.slice(closeBracket + 2, closeParen).trim();
    if (url.startsWith("<") && url.endsWith(">")) url = url.slice(1, -1).trim();
    const titleSpace = url.search(/\s+["']/);
    if (titleSpace !== -1) url = url.slice(0, titleSpace).trim();
    return { label, url, next: closeParen + 1 };
  }

  /** 递归渲染行内 Markdown 元素（纯 DOM）。 */
  function appendInline(doc, parent, text, opts) {
    const str = String(text || "");
    const entities = (opts && opts.entities) || [];
    const matters = (opts && opts.matters) || [];
    const onJump = opts && opts.onJump;
    let buf = "";
    let i = 0;

    function flush() {
      if (buf) {
        parent.appendChild(doc.createTextNode(buf));
        buf = "";
      }
    }

    while (i < str.length) {
      const ch = str[i];

      // 1. 反斜杠转义
      if (ch === "\\" && i + 1 < str.length && ESCAPABLE.has(str[i + 1])) {
        buf += str[i + 1];
        i += 2;
        continue;
      }

      // 2. 行内代码 `code` 或 ``code``
      if (ch === "`") {
        let ticks = 1;
        while (str[i + ticks] === "`") ticks++;
        const close = str.indexOf("`".repeat(ticks), i + ticks);
        if (close !== -1) {
          flush();
          let codeText = str.slice(i + ticks, close);
          if (ticks > 1 && codeText.startsWith(" ") && codeText.endsWith(" ") && codeText.trim()) {
            codeText = codeText.slice(1, -1);
          }
          parent.appendChild(el(doc, "code", "xv1-sp-md-inline-code", codeText));
          i = close + ticks;
          continue;
        }
      }

      // 3. 图片 ![alt](url)
      if (ch === "!" && str[i + 1] === "[") {
        const parsed = parseBracketLink(str, i + 1);
        if (parsed && SAFE_IMG.test(parsed.url)) {
          flush();
          const img = el(doc, "img", "xv1-sp-md-img");
          img.setAttribute("src", parsed.url);
          img.setAttribute("alt", parsed.label);
          parent.appendChild(img);
          i = parsed.next;
          continue;
        }
      }

      // 4. 链接 [label](url)
      if (ch === "[") {
        const parsed = parseBracketLink(str, i);
        if (parsed && SAFE_LINK.test(parsed.url)) {
          flush();
          const a = el(doc, "a", "xv1-sp-md-link");
          a.setAttribute("href", parsed.url);
          if (/^https?:\/\//i.test(parsed.url)) {
            a.setAttribute("target", "_blank");
            a.setAttribute("rel", "noopener noreferrer");
          }
          appendInline(doc, a, parsed.label || parsed.url, opts);
          parent.appendChild(a);
          i = parsed.next;
          continue;
        }
      }

      // 5. 粗斜体 ***text*** 或 ___text___
      if ((str.startsWith("***", i) || (str.startsWith("___", i) && (i === 0 || !WORD_CHAR.test(str[i - 1]))))) {
        const delim = str.slice(i, i + 3);
        const close = findClosing(str, i + 3, delim, delim[0] === "_");
        if (close !== -1) {
          flush();
          const strong = el(doc, "strong");
          const em = el(doc, "em");
          appendInline(doc, em, str.slice(i + 3, close), opts);
          strong.appendChild(em);
          parent.appendChild(strong);
          i = close + 3;
          continue;
        }
      }

      // 6. 粗体 **text** 或 __text__
      if (str.startsWith("**", i) || (str.startsWith("__", i) && (i === 0 || !WORD_CHAR.test(str[i - 1])))) {
        const delim = str.slice(i, i + 2);
        const close = findClosing(str, i + 2, delim, delim[0] === "_");
        if (close !== -1) {
          flush();
          const strong = el(doc, "strong");
          appendInline(doc, strong, str.slice(i + 2, close), opts);
          parent.appendChild(strong);
          i = close + 2;
          continue;
        }
      }

      // 7. 删除线 ~~text~~
      if (str.startsWith("~~", i)) {
        const close = findClosing(str, i + 2, "~~", false);
        if (close !== -1) {
          flush();
          const del = el(doc, "del");
          appendInline(doc, del, str.slice(i + 2, close), opts);
          parent.appendChild(del);
          i = close + 2;
          continue;
        }
      }

      // 8. 高亮 ==text==
      if (str.startsWith("==", i)) {
        const close = findClosing(str, i + 2, "==", false);
        if (close !== -1) {
          flush();
          const mark = el(doc, "mark", "xv1-sp-md-mark");
          appendInline(doc, mark, str.slice(i + 2, close), opts);
          parent.appendChild(mark);
          i = close + 2;
          continue;
        }
      }

      // 9. 斜体 *text* 或 _text_
      if ((ch === "*" && str[i + 1] !== "*" && str[i + 1] !== " ") ||
          (ch === "_" && str[i + 1] !== "_" && str[i + 1] !== " " && (i === 0 || !WORD_CHAR.test(str[i - 1])))) {
        const close = findClosing(str, i + 1, ch, ch === "_");
        if (close !== -1 && str[close - 1] !== " ") {
          flush();
          const em = el(doc, "em");
          appendInline(doc, em, str.slice(i + 1, close), opts);
          parent.appendChild(em);
          i = close + 1;
          continue;
        }
      }

      // 10. 自动链接 https://... / http://...
      if ((str.startsWith("https://", i) || str.startsWith("http://", i)) && (i === 0 || !WORD_CHAR.test(str[i - 1]))) {
        const urlMatch = /^https?:\/\/[^\s<>"{}|\\^`[\]]+/.exec(str.slice(i));
        if (urlMatch) {
          let url = urlMatch[0];
          while (/[.,;:!?)]$/.test(url)) {
            if (url.endsWith(")") && (url.match(/\(/g) || []).length >= (url.match(/\)/g) || []).length) break;
            url = url.slice(0, -1);
          }
          flush();
          const a = el(doc, "a", "xv1-sp-md-link", url);
          a.setAttribute("href", url);
          a.setAttribute("target", "_blank");
          a.setAttribute("rel", "noopener noreferrer");
          parent.appendChild(a);
          i += url.length;
          continue;
        }
      }

      // 11. @人物 / @项目 引用芯片（跳过邮箱地址，且不吞掉中文/全角标点）
      if (ch === "@" && (i === 0 || !EMAIL_PREV.test(str[i - 1]))) {
        const mMatch = /^@([^\s,.;:!?()[\]{}<>"'*`~\u3000-\u303f\uff00-\uffef]+)/.exec(str.slice(i));
        if (mMatch) {
          flush();
          const name = mMatch[1];
          const ent = entities.find(e => e.name === name);
          const mat = matters.find(m => m.title === name);
          if ((ent || mat) && typeof onJump === "function") {
            const chip = el(doc, "button", "xv1-sp-mention", "@" + name);
            chip.type = "button";
            chip.addEventListener("click", () => onJump(ent ? "people" : "matters", ent ? ent.id : mat.id));
            parent.appendChild(chip);
          } else {
            parent.appendChild(el(doc, "span", "xv1-sp-mention-static", "@" + name));
          }
          i += mMatch[0].length;
          continue;
        }
      }

      buf += ch;
      i++;
    }
    flush();
  }

  /** 渲染围栏代码块（带语言标签与复制按钮）。 */
  function renderCodeBlock(doc, lang, codeLines, opts) {
    const codeText = codeLines.join("\n");
    const box = el(doc, "div", "xv1-sp-md-codeblock");
    const head = el(doc, "div", "xv1-sp-md-codehead");
    head.appendChild(el(doc, "span", "xv1-sp-md-codelang", lang || "text"));
    const t = opts && opts.t;
    const copyLabel = t ? t("space_code_copy") : "Copy";
    const copiedLabel = t ? t("space_code_copied") : "Copied";
    const copyBtn = el(doc, "button", "xv1-sp-md-codecopy", copyLabel);
    copyBtn.type = "button";
    copyBtn.addEventListener("click", () => {
      const nav = root.navigator;
      if (nav && nav.clipboard && typeof nav.clipboard.writeText === "function") {
        Promise.resolve(nav.clipboard.writeText(codeText)).then(() => {
          copyBtn.textContent = copiedLabel;
          if (typeof root.setTimeout === "function") {
            root.setTimeout(() => { copyBtn.textContent = copyLabel; }, 1600);
          }
        }).catch(() => {});
      }
    });
    head.appendChild(copyBtn);
    const pre = el(doc, "pre", "xv1-sp-md-pre");
    const code = el(doc, "code", "xv1-sp-md-code", codeText);
    if (lang) code.setAttribute("data-lang", lang);
    pre.appendChild(code);
    box.append(head, pre);
    return box;
  }

  /** 判断当前行是否为块级结构的开头（用于终止段落采集）。 */
  function isBlockStart(lines, idx) {
    const line = lines[idx];
    const trimmed = line.trim();
    if (!trimmed) return true;
    if (FENCE_RE.test(line)) return true;
    if (HR_RE.test(line)) return true;
    if (HEADING_RE.test(trimmed)) return true;
    if (/^\s*>/.test(line)) return true;
    if (UL_RE.test(line) || OL_RE.test(line)) return true;
    if (idx + 1 < lines.length && splitTableRow(line) && parseTableAligns(lines[idx + 1])) return true;
    return false;
  }

  /** 渲染一组连续的列表行（支持有序、无序、任务复选框与缩进嵌套）。 */
  function renderListBlock(doc, lines, startIdx, opts) {
    const rootFrag = doc.createDocumentFragment();
    const stack = [];
    let i = startIdx;

    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) break;
      const uMatch = UL_RE.exec(line);
      const oMatch = !uMatch ? OL_RE.exec(line) : null;
      if (!uMatch && !oMatch) break;

      const indent = (uMatch ? uMatch[1] : oMatch[1]).replace(/\t/g, "  ").length;
      const type = uMatch ? "ul" : "ol";
      const content = uMatch ? uMatch[2] : oMatch[3];

      while (stack.length > 0 && indent < stack[stack.length - 1].indent) {
        stack.pop();
      }
      if (stack.length > 0 && indent === stack[stack.length - 1].indent && stack[stack.length - 1].type !== type) {
        stack.pop();
      }
      if (stack.length === 0 || indent > stack[stack.length - 1].indent) {
        const listEl = el(doc, type, type === "ul" ? "xv1-sp-md-list" : "xv1-sp-md-olist");
        if (type === "ol" && oMatch && Number(oMatch[2]) !== 1) {
          listEl.setAttribute("start", oMatch[2]);
        }
        if (stack.length > 0 && stack[stack.length - 1].lastLi) {
          stack[stack.length - 1].lastLi.appendChild(listEl);
        } else {
          rootFrag.appendChild(listEl);
        }
        stack.push({ indent, type, listEl, lastLi: null });
      }

      const top = stack[stack.length - 1];
      const taskMatch = type === "ul" ? TASK_RE.exec(content) : null;
      const li = el(doc, "li", taskMatch ? "xv1-sp-md-task" : null);
      if (taskMatch) {
        const checked = taskMatch[1].toLowerCase() === "x";
        li.setAttribute("data-checked", checked ? "true" : "false");
        const box = el(doc, "input", "xv1-sp-md-task-box");
        box.type = "checkbox";
        box.checked = checked;
        box.disabled = true;
        const span = el(doc, "span", "xv1-sp-md-task-text");
        appendInline(doc, span, taskMatch[2], opts);
        li.append(box, span);
      } else {
        appendInline(doc, li, content, opts);
      }
      top.listEl.appendChild(li);
      top.lastLi = li;
      i++;
    }
    return { node: rootFrag, nextIdx: i };
  }

  /** 渲染一组 Markdown 文本行（供正文与引用块复用）。 */
  function renderLines(doc, lines, opts) {
    const frag = doc.createDocumentFragment();
    let i = 0;

    while (i < lines.length) {
      const raw = lines[i];
      const trimmed = raw.trim();

      if (!trimmed) { i++; continue; }

      // 1. 围栏代码块
      const fence = FENCE_RE.exec(raw);
      if (fence) {
        const marker = fence[2];
        const lang = fence[3].trim().split(/\s+/)[0] || "";
        const codeLines = [];
        i++;
        const closeRe = new RegExp("^\\s*" + marker[0] + "{" + marker.length + ",}\\s*$");
        while (i < lines.length && !closeRe.test(lines[i])) {
          codeLines.push(lines[i]);
          i++;
        }
        if (i < lines.length) i++;
        frag.appendChild(renderCodeBlock(doc, lang, codeLines, opts));
        continue;
      }

      // 2. 水平分割线
      if (HR_RE.test(raw)) {
        frag.appendChild(el(doc, "hr", "xv1-sp-md-hr"));
        i++;
        continue;
      }

      // 3. 标题 H1–H6
      const heading = HEADING_RE.exec(trimmed);
      if (heading) {
        const level = heading[1].length;
        const tag = "h" + String(Math.min(6, level));
        const h = el(doc, tag, "xv1-sp-md-h" + String(level));
        appendInline(doc, h, heading[2], opts);
        frag.appendChild(h);
        i++;
        continue;
      }

      // 4. GFM 表格
      if (i + 1 < lines.length) {
        const headerCells = splitTableRow(raw);
        const aligns = headerCells ? parseTableAligns(lines[i + 1]) : null;
        if (headerCells && aligns) {
          const wrap = el(doc, "div", "xv1-sp-md-table-wrap");
          const table = el(doc, "table", "xv1-sp-md-table");
          const thead = el(doc, "thead");
          const hr = el(doc, "tr");
          for (let c = 0; c < headerCells.length; c++) {
            const th = el(doc, "th");
            if (aligns[c] && aligns[c] !== "left") th.setAttribute("data-align", aligns[c]);
            appendInline(doc, th, headerCells[c], opts);
            hr.appendChild(th);
          }
          thead.appendChild(hr);
          table.appendChild(thead);

          const tbody = el(doc, "tbody");
          i += 2;
          while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
            const rowCells = splitTableRow(lines[i]);
            if (!rowCells) break;
            const tr = el(doc, "tr");
            const cols = Math.max(headerCells.length, rowCells.length);
            for (let c = 0; c < cols; c++) {
              const td = el(doc, "td");
              if (aligns[c] && aligns[c] !== "left") td.setAttribute("data-align", aligns[c]);
              appendInline(doc, td, rowCells[c] || "", opts);
              tr.appendChild(td);
            }
            tbody.appendChild(tr);
            i++;
          }
          table.appendChild(tbody);
          wrap.appendChild(table);
          frag.appendChild(wrap);
          continue;
        }
      }

      // 5. 引用块与 Callout 提示框
      if (/^\s*>/.test(raw)) {
        const qLines = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) {
          qLines.push(lines[i].replace(/^\s*>\s?/, ""));
          i++;
        }
        const firstLine = (qLines[0] || "").trim();
        const calloutMatch = CALLOUT_RE.exec(firstLine);
        if (calloutMatch && CALLOUT_KINDS.has(calloutMatch[1].toLowerCase())) {
          const kind = calloutMatch[1].toLowerCase();
          const box = el(doc, "div", "xv1-sp-md-callout xv1-sp-md-callout--" + kind);
          const t = opts && opts.t;
          const titleText = calloutMatch[2] || (t ? t("space_callout_" + kind) : kind.toUpperCase());
          box.appendChild(el(doc, "div", "xv1-sp-md-callout-title", titleText));
          const rest = qLines.slice(1);
          if (rest.length) {
            const body = el(doc, "div", "xv1-sp-md-callout-body");
            body.appendChild(renderLines(doc, rest, opts));
            box.appendChild(body);
          }
          frag.appendChild(box);
        } else {
          const bq = el(doc, "blockquote", "xv1-sp-md-quote");
          bq.appendChild(renderLines(doc, qLines, opts));
          frag.appendChild(bq);
        }
        continue;
      }

      // 6. 列表（无序、有序、任务列表与嵌套）
      if (UL_RE.test(raw) || OL_RE.test(raw)) {
        const listRes = renderListBlock(doc, lines, i, opts);
        frag.appendChild(listRes.node);
        i = listRes.nextIdx;
        continue;
      }

      // 7. 普通段落（连续非空非块级行合并为一段，行间保留换行）
      const pLines = [];
      while (i < lines.length && !isBlockStart(lines, i)) {
        pLines.push(lines[i]);
        i++;
      }
      if (pLines.length) {
        const p = el(doc, "p", "xv1-sp-md-p");
        for (let k = 0; k < pLines.length; k++) {
          if (k > 0) p.appendChild(el(doc, "br"));
          appendInline(doc, p, pLines[k].replace(/\s{2,}$/, ""), opts);
        }
        frag.appendChild(p);
      } else {
        i++;
      }
    }
    return frag;
  }

  /** 渲染完整 Markdown 文档（自动剥离 Frontmatter，只输出正文 DOM 片段）。 */
  function render(doc, text, opts) {
    const parsed = parseFrontmatter(text);
    const lines = parsed.body.split(/\r?\n/);
    return renderLines(doc, lines, opts || {});
  }

  /** 将单个 YAML 标量安全格式化。 */
  function formatYamlScalar(key, rawValue) {
    const val = String(rawValue === undefined || rawValue === null ? "" : rawValue).trim();
    if (!val) return "\"\"";
    if (/^tags$/i.test(key) && val.includes(",")) {
      const items = val.split(",").map(s => s.trim()).filter(Boolean).map(item =>
        /[:#[\]{},"'\n]/.test(item) ? JSON.stringify(item) : item
      );
      return "[" + items.join(", ") + "]";
    }
    if (/[:#[\]{},"'\n]|^\s|\s$/.test(val) || /^(true|false|null|yes|no)$/i.test(val)) {
      return JSON.stringify(val);
    }
    return val;
  }

  /** 将属性数组写回 Markdown 文本（更新或移除 Frontmatter 头）。 */
  function applyFrontmatter(text, properties) {
    const parsed = parseFrontmatter(text);
    const body = parsed.body.replace(/^\r?\n/, "");
    const clean = (properties || [])
      .map(p => ({ key: String(p.key || "").trim().replace(/[:\s]/g, "_"), value: String(p.value === undefined || p.value === null ? "" : p.value) }))
      .filter(p => p.key.length > 0);
    if (!clean.length) return body;
    const lines = ["---"];
    for (const prop of clean) {
      lines.push(prop.key + ": " + formatYamlScalar(prop.key, prop.value));
    }
    lines.push("---");
    return lines.join("\n") + "\n\n" + body;
  }

  XV1.spaceMarkdown = {
    parseFrontmatter,
    applyFrontmatter,
    computeStats,
    render,
  };
})(globalThis);
