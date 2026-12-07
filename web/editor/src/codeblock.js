/** 彩色语法高亮代码块（基于 @tiptap/extension-code-block-lowlight + lowlight）：顶部语言切换下拉与一键复制。 */

import CodeBlockLowlight from "@tiptap/extension-code-block-lowlight";
import { common, createLowlight } from "lowlight";

const lowlight = createLowlight(common);

const LANGUAGES = [
  ["", "Plain text"],
  ["python", "Python"],
  ["javascript", "JavaScript"],
  ["typescript", "TypeScript"],
  ["json", "JSON"],
  ["yaml", "YAML"],
  ["bash", "Bash / Shell"],
  ["sql", "SQL"],
  ["html", "HTML"],
  ["css", "CSS"],
  ["go", "Go"],
  ["rust", "Rust"],
  ["java", "Java"],
  ["c", "C"],
  ["cpp", "C++"],
  ["markdown", "Markdown"],
  ["diff", "Diff"],
];

export function createCodeBlockExtension(getLabel) {
  return CodeBlockLowlight.configure({
    lowlight,
    defaultLanguage: null,
  }).extend({
    addNodeView() {
      return ({ node, editor, getPos }) => {
        let currentNode = node;
        const dom = document.createElement("div");
        dom.className = "xp-codeblock";
        dom.setAttribute("data-role", "editor-codeblock");

        const head = document.createElement("div");
        head.className = "xp-codeblock-head";
        head.contentEditable = "false";

        const select = document.createElement("select");
        select.className = "xp-codeblock-lang";
        select.setAttribute("data-role", "codeblock-lang");
        for (const [val, label] of LANGUAGES) {
          const opt = document.createElement("option");
          opt.value = val;
          opt.textContent = label;
          select.appendChild(opt);
        }

        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "xp-codeblock-copy";
        const copyText = getLabel("code_copy", "Copy");
        const copiedText = getLabel("code_copied", "Copied");
        copyBtn.textContent = copyText;
        copyBtn.addEventListener("click", ev => {
          ev.preventDefault();
          const text = currentNode.textContent || "";
          if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            Promise.resolve(navigator.clipboard.writeText(text)).then(() => {
              copyBtn.textContent = copiedText;
              setTimeout(() => { copyBtn.textContent = copyText; }, 1600);
            }).catch(() => {});
          }
        });

        head.append(select, copyBtn);

        const pre = document.createElement("pre");
        pre.className = "xp-codeblock-pre";
        const code = document.createElement("code");
        code.className = "xp-codeblock-code";
        pre.appendChild(code);

        dom.append(head, pre);

        const syncLang = lang => {
          const val = String(lang || "").toLowerCase();
          if (val && ![...select.options].some(o => o.value === val)) {
            const extra = document.createElement("option");
            extra.value = val;
            extra.textContent = val;
            select.appendChild(extra);
          }
          select.value = val;
          select.disabled = !editor.isEditable;
          code.className = val ? `xp-codeblock-code language-${val}` : "xp-codeblock-code";
        };

        select.addEventListener("change", () => {
          if (!editor.isEditable) return;
          const pos = typeof getPos === "function" ? getPos() : null;
          if (typeof pos === "number") {
            editor.chain().focus().command(({ tr }) => {
              tr.setNodeMarkup(pos, undefined, { ...currentNode.attrs, language: select.value || null });
              return true;
            }).run();
          }
        });

        syncLang(node.attrs.language);

        return {
          dom,
          contentDOM: code,
          update(updated) {
            if (updated.type.name !== currentNode.type.name) return false;
            currentNode = updated;
            syncLang(updated.attrs.language);
            return true;
          },
        };
      };
    },

    addStorage() {
      return {
        markdown: {
          serialize(state, node) {
            state.write("```" + (node.attrs.language || "") + "\n");
            state.text(node.textContent, false);
            state.ensureNewLine();
            state.write("```");
            state.closeBlock(node);
          },
          parse: {},
        },
      };
    },
  });
}
