/** 玄圃 AFFiNE 风格所见即所得块级 Markdown 编辑器入口（基于 TipTap / ProseMirror）。 */

import { Editor } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import Highlight from "@tiptap/extension-highlight";
import Image from "@tiptap/extension-image";
import Link from "@tiptap/extension-link";
import Placeholder from "@tiptap/extension-placeholder";
import Table from "@tiptap/extension-table";
import TableCell from "@tiptap/extension-table-cell";
import TableHeader from "@tiptap/extension-table-header";
import TableRow from "@tiptap/extension-table-row";
import TaskItem from "@tiptap/extension-task-item";
import TaskList from "@tiptap/extension-task-list";
import Typography from "@tiptap/extension-typography";
import { Markdown } from "tiptap-markdown";

import { attachBlockHandle } from "./block-handle.js";
import { createBubbleExtension } from "./bubble.js";
import { createCalloutExtension } from "./callout.js";
import { createCodeBlockExtension } from "./codeblock.js";
import { joinFrontmatter, serializeFrontmatter, splitFrontmatter } from "./frontmatter.js";
import { preprocessMarkdown } from "./markdown-preprocess.js";
import { createMentionExtension } from "./mention.js";
import { createSlashExtension } from "./slash.js";
import { createTableControlsExtension } from "./table-controls.js";

const SAFE_LINK_RE = /^(?:https?:\/\/|mailto:|\/|#)/i;
const CJK_RE = /[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]/g;

const MarkdownHighlight = Highlight.extend({
  addStorage() {
    return {
      markdown: {
        serialize: {
          open: "==",
          close: "==",
          expelEnclosingWhitespace: true,
        },
        parse: {},
      },
    };
  },
});

/** 计算文档字数与预计阅读时间。 */
export function computeStats(text) {
  const { body } = splitFrontmatter(text);
  const trimmed = body.trim();
  if (!trimmed) return { words: 0, readingMinutes: 0 };
  const plain = trimmed
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`[^`]*`/g, " ")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[#>*_~|-]/g, " ");
  const cjk = (plain.match(CJK_RE) || []).length;
  const latin = plain.replace(CJK_RE, " ").trim().split(/\s+/).filter(Boolean).length;
  const words = cjk + latin;
  return { words, readingMinutes: words > 0 ? Math.max(1, Math.ceil(words / 300)) : 0 };
}

/** 从 ProseMirror 文档提取标题目录（H1–H4）。 */
function extractHeadings(doc) {
  const list = [];
  doc.descendants((node, pos) => {
    if (node.type.name === "heading" && node.attrs.level <= 4) {
      const text = node.textContent.trim();
      if (text) list.push({ level: node.attrs.level, text, pos });
    }
  });
  return list;
}

/** 挂载所见即所得块级编辑器。 */
export function mountEditor(host, opts = {}) {
  const labels = opts.labels || {};
  const getLabel = (key, fallback) => (Object.prototype.hasOwnProperty.call(labels, key) ? labels[key] : fallback);
  let entities = opts.entities || [];
  let matters = opts.matters || [];
  let rawFrontmatter = "";
  let suppressChange = false;

  const parsed = splitFrontmatter(opts.markdown || "");
  rawFrontmatter = parsed.rawHeader;

  const wrapper = document.createElement("div");
  wrapper.className = "xp-editor-root";
  wrapper.setAttribute("data-role", "wysiwyg-editor");
  host.replaceChildren(wrapper);

  const editor = new Editor({
    element: wrapper,
    editable: opts.editable !== false,
    content: preprocessMarkdown(parsed.body),
    editorProps: {
      attributes: {
        class: "xp-editor-content xv1-sp-prose",
        spellcheck: "false",
      },
      handleKeyDown(_view, event) {
        if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
          event.preventDefault();
          if (typeof opts.onSave === "function") opts.onSave();
          return true;
        }
        return false;
      },
    },
    extensions: [
      StarterKit.configure({
        heading: { levels: [1, 2, 3, 4, 5, 6] },
        codeBlock: false,
      }),
      createCodeBlockExtension(getLabel),
      MarkdownHighlight,
      Link.configure({
        openOnClick: "whenNotEditable",
        autolink: true,
        HTMLAttributes: {
          class: "xv1-sp-md-link",
          rel: "noopener noreferrer",
          target: "_blank",
        },
        validate: href => SAFE_LINK_RE.test(href),
      }),
      Image.configure({
        allowBase64: false,
        HTMLAttributes: { class: "xv1-sp-md-img" },
      }),
      TaskList.configure({
        HTMLAttributes: { class: "xp-task-list" },
      }),
      TaskItem.configure({
        nested: true,
        HTMLAttributes: { class: "xp-task-item" },
      }),
      Table.configure({
        resizable: false,
        HTMLAttributes: { class: "xv1-sp-md-table" },
      }),
      TableRow,
      TableHeader,
      TableCell,
      createTableControlsExtension(getLabel),
      Placeholder.configure({
        placeholder: getLabel("placeholder", "Type '/' for commands, '@' to mention…"),
      }),
      Typography,
      createCalloutExtension(getLabel),
      createMentionExtension({
        getEntities: () => entities,
        getMatters: () => matters,
        onJump: opts.onJump,
        getLabel,
      }),
      createSlashExtension(getLabel),
      createBubbleExtension(getLabel),
      Markdown.configure({
        html: true,
        tightLists: true,
        breaks: true,
        linkify: false,
        transformPastedText: true,
        transformCopiedText: true,
      }),
    ],
    onUpdate({ editor: ed }) {
      if (suppressChange) return;
      const md = joinFrontmatter(rawFrontmatter, ed.storage.markdown.getMarkdown());
      if (typeof opts.onChange === "function") opts.onChange(md, computeStats(md));
      if (typeof opts.onHeadings === "function") opts.onHeadings(extractHeadings(ed.state.doc));
    },
  });

  const handle = attachBlockHandle(editor, wrapper, getLabel);

  if (typeof opts.onHeadings === "function") {
    opts.onHeadings(extractHeadings(editor.state.doc));
  }

  return {
    getMarkdown() {
      return joinFrontmatter(rawFrontmatter, editor.storage.markdown.getMarkdown());
    },
    getFrontmatterProperties() {
      return splitFrontmatter(this.getMarkdown()).properties;
    },
    setFrontmatterProperties(properties) {
      rawFrontmatter = serializeFrontmatter(properties);
      const md = joinFrontmatter(rawFrontmatter, editor.storage.markdown.getMarkdown());
      if (typeof opts.onChange === "function") opts.onChange(md, computeStats(md));
      return md;
    },
    setMarkdown(md) {
      const next = splitFrontmatter(md || "");
      rawFrontmatter = next.rawHeader;
      suppressChange = true;
      editor.commands.setContent(preprocessMarkdown(next.body), false);
      suppressChange = false;
      if (typeof opts.onHeadings === "function") {
        opts.onHeadings(extractHeadings(editor.state.doc));
      }
    },
    setEditable(flag) {
      editor.setEditable(Boolean(flag));
    },
    setContext(nextEntities, nextMatters) {
      entities = nextEntities || [];
      matters = nextMatters || [];
    },
    scrollToPos(pos) {
      try {
        const domInfo = editor.view.domAtPos(Math.min(pos + 1, editor.state.doc.content.size));
        const node = domInfo.node.nodeType === 1 ? domInfo.node : domInfo.node.parentElement;
        if (node && typeof node.scrollIntoView === "function") {
          node.scrollIntoView({ behavior: "smooth", block: "center" });
          node.classList.add("xp-heading-flash");
          setTimeout(() => node.classList.remove("xp-heading-flash"), 900);
        }
      } catch (_) {}
    },
    focus() {
      editor.commands.focus();
    },
    destroy() {
      handle.destroy();
      editor.destroy();
      wrapper.remove();
    },
  };
}

export { splitFrontmatter, serializeFrontmatter, joinFrontmatter };
