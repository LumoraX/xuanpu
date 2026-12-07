/** AFFiNE 风格划词浮动格式工具条（Bubble Menu）：标题切换、加粗/斜体/删除线/行内代码/高亮与安全链接编辑。 */

import { Extension } from "@tiptap/core";
import { Plugin, PluginKey } from "@tiptap/pm/state";

const BUBBLE_KEY = new PluginKey("xuanpu-bubble-bar");
const SAFE_URL = /^(?:https?:\/\/|mailto:|\/|#)/i;

export function createBubbleExtension(getLabel) {
  return Extension.create({
    name: "xuanpuBubble",

    addProseMirrorPlugins() {
      const editor = this.editor;
      let bar = null;
      let linkMode = false;

      const hide = () => {
        linkMode = false;
        if (bar) bar.hidden = true;
      };

      const ensureBar = () => {
        if (bar) return bar;
        bar = document.createElement("div");
        bar.className = "xp-bubble-bar";
        bar.setAttribute("data-role", "editor-bubble-bar");
        bar.hidden = true;
        document.body.appendChild(bar);
        return bar;
      };

      const renderBar = () => {
        const el = ensureBar();
        el.replaceChildren();

        if (linkMode) {
          const form = document.createElement("form");
          form.className = "xp-bubble-link-form";
          const input = document.createElement("input");
          input.type = "url";
          input.className = "xp-bubble-link-input";
          input.placeholder = "https://...";
          input.value = editor.getAttributes("link").href || "";
          const okBtn = document.createElement("button");
          okBtn.type = "submit";
          okBtn.className = "xp-bubble-btn is-active";
          okBtn.textContent = getLabel("save", "Apply");
          const rmBtn = document.createElement("button");
          rmBtn.type = "button";
          rmBtn.className = "xp-bubble-btn";
          rmBtn.textContent = "×";
          rmBtn.addEventListener("mousedown", ev => {
            ev.preventDefault();
            editor.chain().focus().unsetLink().run();
            linkMode = false;
            renderBar();
          });
          form.addEventListener("submit", ev => {
            ev.preventDefault();
            const href = input.value.trim();
            if (!href) {
              editor.chain().focus().unsetLink().run();
            } else if (SAFE_URL.test(href)) {
              editor.chain().focus().setLink({ href }).run();
            }
            linkMode = false;
            renderBar();
          });
          form.append(input, okBtn, rmBtn);
          el.appendChild(form);
          setTimeout(() => input.focus(), 0);
          return;
        }

        const buttons = [
          {
            id: "h1",
            glyph: "H1",
            tip: getLabel("fmt_h1", "Heading 1"),
            active: () => editor.isActive("heading", { level: 1 }),
            run: () => editor.chain().focus().toggleHeading({ level: 1 }).run(),
          },
          {
            id: "h2",
            glyph: "H2",
            tip: getLabel("fmt_h2", "Heading 2"),
            active: () => editor.isActive("heading", { level: 2 }),
            run: () => editor.chain().focus().toggleHeading({ level: 2 }).run(),
          },
          {
            id: "bold",
            glyph: "B",
            tip: getLabel("fmt_bold", "Bold"),
            active: () => editor.isActive("bold"),
            run: () => editor.chain().focus().toggleBold().run(),
          },
          {
            id: "italic",
            glyph: "I",
            tip: getLabel("fmt_italic", "Italic"),
            active: () => editor.isActive("italic"),
            run: () => editor.chain().focus().toggleItalic().run(),
          },
          {
            id: "strike",
            glyph: "S",
            tip: getLabel("fmt_strike", "Strikethrough"),
            active: () => editor.isActive("strike"),
            run: () => editor.chain().focus().toggleStrike().run(),
          },
          {
            id: "code",
            glyph: "</>",
            tip: getLabel("fmt_code", "Code"),
            active: () => editor.isActive("code"),
            run: () => editor.chain().focus().toggleCode().run(),
          },
          {
            id: "highlight",
            glyph: "==",
            tip: getLabel("fmt_highlight", "Highlight"),
            active: () => editor.isActive("highlight"),
            run: () => editor.chain().focus().toggleHighlight().run(),
          },
          {
            id: "link",
            glyph: "🔗",
            tip: getLabel("fmt_link", "Link"),
            active: () => editor.isActive("link"),
            run: () => {
              linkMode = true;
              renderBar();
            },
          },
        ];

        for (const item of buttons) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "xp-bubble-btn" + (item.active() ? " is-active" : "");
          btn.textContent = item.glyph;
          btn.title = item.tip;
          btn.setAttribute("data-bubble-cmd", item.id);
          btn.addEventListener("mousedown", ev => {
            ev.preventDefault();
            item.run();
            if (!linkMode) renderBar();
          });
          el.appendChild(btn);
        }
      };

      const update = view => {
        if (!editor.isEditable) { hide(); return; }
        const { selection } = view.state;
        if (selection.empty || editor.isActive("codeBlock") || editor.isActive("image")) {
          if (!linkMode) hide();
          return;
        }
        const selectedText = view.state.doc.textBetween(selection.from, selection.to, " ").trim();
        if (!selectedText) {
          if (!linkMode) hide();
          return;
        }

        const el = ensureBar();
        if (!linkMode) renderBar();
        el.hidden = false;

        try {
          const start = view.coordsAtPos(selection.from);
          const end = view.coordsAtPos(selection.to);
          const midX = (start.left + end.left) / 2;
          const width = el.offsetWidth || 280;
          const left = Math.max(12, Math.min(midX - width / 2, window.innerWidth - width - 12));
          const top = Math.max(12, Math.min(start.top, end.top) - 46);
          el.style.left = `${left}px`;
          el.style.top = `${top}px`;
        } catch (_) {
          hide();
        }
      };

      return [
        new Plugin({
          key: BUBBLE_KEY,
          view() {
            const onDocMouseDown = ev => {
              if (bar && !bar.hidden && !bar.contains(ev.target)) {
                if (linkMode) hide();
              }
            };
            document.addEventListener("mousedown", onDocMouseDown);
            return {
              update,
              destroy() {
                document.removeEventListener("mousedown", onDocMouseDown);
                if (bar) { bar.remove(); bar = null; }
              },
            };
          },
        }),
      ];
    },
  });
}
